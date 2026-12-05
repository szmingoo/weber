"""Isolated PostgreSQL/filesystem acceptance of benchmark-data CRUD and authorization."""
import asyncio
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
import secrets
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from app.auth import issue_session
from app.config import settings
from app.database import Base, engine, get_db, sync_engine
from app.models import BenchmarkData, PlatformRoleModuleVisibility, PlatformUser
from app.routers import benchmark_data as api
from app.services import benchmark_data as storage
from app.services.platform_modules import has_module, normalize_modules
from app.services.schedule_timing import shanghai_now


async def main():
    schema = 'verify_benchmark_' + secrets.token_hex(5)
    with sync_engine.begin() as connection: connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    bind = sync_engine.execution_options(schema_translate_map={None:schema})
    sessions = async_sessionmaker(engine.execution_options(schema_translate_map={None:schema}), expire_on_commit=False)
    app = FastAPI(); app.include_router(api.router)
    async def dependency():
        async with sessions() as db: yield db
    app.dependency_overrides[get_db] = dependency
    try:
        with bind.begin() as connection:
            Base.metadata.create_all(connection, tables=[model.__table__ for model in (BenchmarkData, PlatformUser, PlatformRoleModuleVisibility)])
        async with sessions() as db:
            db.add_all([PlatformUser(id=i,username=name,phone=f'1999988000{i}',password_hash='unused',role=role,created_at=shanghai_now())
                        for i,name,role in [(1,'benchmark_fixture','user'),(2,'benchmark_other','user'),(3,'benchmark_admin','admin')]])
            db.add(PlatformRoleModuleVisibility(role='user', modules=['/benchmark']))
            await db.commit()
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            stack.enter_context(patch.object(settings,'auth_secret_key','isolated-benchmark-fixture'))
            stack.enter_context(patch.object(settings,'benchmark_data_dir',directory))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                root='/api/benchmark-data'
                assert (await client.get(root)).status_code == 401
                client.cookies.set(settings.auth_cookie_name,issue_session('benchmark_fixture'))
                content='{"message":"基准测试","html":"<script>unsafe()</script>","items":[1,2]}'.encode()
                async def upload(name='基准 JSON',filename='sample.json',body=content):
                    return await client.post(root,data={'name':name},files={'file':(filename,body,'application/octet-stream')})
                created=await upload('  基准 JSON  ')
                assert created.status_code == 201,created.text
                record=created.json();identifier=record['id']
                assert record['name']=='基准 JSON' and record['size']==len(content) and record['kind']=='json'
                assert 'file_key' not in record and 'owner_key' not in record
                listing=(await client.get(root)).json()
                assert listing['total']==1 and listing['items'][0]['id']==identifier
                assert (await client.get(root+'?kind=image')).json()['total']==0
                assert (await client.get(root+'?name=基准')).json()['total']==1
                assert (await client.get(root+'?name=%25')).json()['total']==0
                assert (await client.get(root+'?page=100')).json()['total']==1
                detail=await client.get(f'{root}/{identifier}')
                assert detail.json()['preview_text']==content.decode() and detail.headers['cache-control']=='no-store'
                downloaded=await client.get(f'{root}/{identifier}/file')
                assert downloaded.content==content and downloaded.headers['content-disposition'].startswith('attachment;')
                assert downloaded.headers['x-content-type-options']=='nosniff'
                files_before=set(Path(directory).iterdir())
                assert (await upload('基准 json')).status_code==409
                assert set(Path(directory).iterdir())==files_before,'Failed creates must not leave orphan files'
                for filename,body in [('broken.json',b'{bad'),('nan.json',b'{"x":NaN}'),('infinity.json',b'Infinity'),('empty.json',b''),('binary.json',b'\xff'),('fake.png',b'not an image'),('active.svg',b'<svg/>'),('wrong.txt',b'{}')]:
                    assert (await upload('invalid',filename,body)).status_code==422,filename
                assert (await upload('   ')).status_code==422
                with patch.object(storage,'MAX_BYTES',4):
                    assert (await upload('large','large.json',b'{"x":12}')).status_code==422
                assert set(Path(directory).iterdir())==files_before
                png=BytesIO();Image.new('RGB',(18,12),'#12abcd').save(png,'PNG')
                image=await upload('基准图片','截图.png',png.getvalue())
                assert image.status_code==201,image.text
                image_id=image.json()['id']
                assert image.json()['width']==18 and image.json()['height']==12
                inline=await client.get(f'{root}/{image_id}/file?download=false')
                assert inline.content==png.getvalue() and inline.headers['content-type']=='image/png' and inline.headers['content-disposition'].startswith('inline;')
                assert (await upload('mismatch','bad.jpg',png.getvalue())).status_code==422
                assert (await upload('path','../../safe.json',b'{}')).json()['filename']=='safe.json'
                print('PASS JSON/image upload, original-byte persistence, preview/download, search/filter/pagination, duplicate names and file validation')

                client.cookies.set(settings.auth_cookie_name,issue_session('benchmark_other'))
                assert (await client.get(root)).json()['total']==0
                for suffix in ('','/file'):
                    assert (await client.get(f'{root}/{identifier}{suffix}')).status_code==404
                assert (await client.delete(f'{root}/{identifier}')).status_code==404
                # Same data name is independent between users.
                assert (await upload()).status_code==201
                async with sessions() as db:
                    (await db.get(PlatformRoleModuleVisibility,'user')).modules=[];await db.commit()
                assert (await client.get(root)).status_code==403
                assert (await upload('forbidden')).status_code==403
                client.cookies.set(settings.auth_cookie_name,issue_session('benchmark_admin'))
                assert (await client.get(root)).status_code==200
                async with sessions() as db:
                    (await db.get(PlatformRoleModuleVisibility,'user')).modules=['/benchmark/data'];await db.commit()
                client.cookies.set(settings.auth_cookie_name,issue_session('benchmark_fixture'))
                assert (await client.delete(f'{root}/{identifier}')).status_code==204
                assert (await client.get(f'{root}/{identifier}/file')).status_code==404
                async with sessions() as db:
                    row=await db.get(BenchmarkData,image_id)
                    storage.remove_file(row.file_key)
                assert (await client.get(f'{root}/{image_id}/file')).status_code==410
                assert (await client.delete(f'{root}/{image_id}')).status_code==204
                for row in (await client.get(root)).json()['items']:
                    await client.delete(f"{root}/{row['id']}")
                assert (await client.get(root)).json()['total']==0
                assert has_module(['/benchmark'],'/benchmark/data')
                assert '/benchmark' in normalize_modules(['/benchmark/data'])
                print('PASS owner isolation, module permissions, parent/child navigation compatibility, physical deletion and missing-file recovery')
    finally:
        with sync_engine.begin() as connection: connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()


if __name__=='__main__':asyncio.run(main())
