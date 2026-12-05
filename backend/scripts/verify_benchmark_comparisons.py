"""Isolated task CRUD, real source lists, pagination, permissions and reference protection."""
import asyncio
from contextlib import ExitStack
from pathlib import Path
import secrets
import sys
import tempfile
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from app.auth import issue_session
from app.config import settings
from app.database import Base, engine, get_db, sync_engine
from app.models import BenchmarkComparisonTask, BenchmarkData, BusinessAutomationCase, BusinessAutomationRun, PlatformRoleModuleVisibility, PlatformUser
from app.routers import benchmark_comparisons as api, benchmark_data as data_api, business_automation as automation_api
from app.services import benchmark_data as storage
from app.services.platform_modules import has_module
from app.services.schedule_timing import shanghai_now


async def main():
    schema = 'verify_benchmark_tasks_' + secrets.token_hex(5)
    with sync_engine.begin() as connection: connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    bind = sync_engine.execution_options(schema_translate_map={None:schema})
    sessions = async_sessionmaker(engine.execution_options(schema_translate_map={None:schema}), expire_on_commit=False)
    app = FastAPI(); app.include_router(api.router); app.include_router(data_api.router); app.include_router(automation_api.router)
    async def dependency():
        async with sessions() as db: yield db
    app.dependency_overrides[get_db] = dependency
    try:
        with bind.begin() as connection:
            Base.metadata.create_all(connection, tables=[model.__table__ for model in (BenchmarkData, BusinessAutomationCase, BusinessAutomationRun, BenchmarkComparisonTask, PlatformUser, PlatformRoleModuleVisibility)])
        async with sessions() as db:
            db.add_all([PlatformUser(id=i, username=name, phone=f'1999988010{i}',password_hash='unused',role='user',created_at=shanghai_now()) for i,name in [(1,'comparison_fixture'),(2,'comparison_other')]])
            db.add(PlatformRoleModuleVisibility(role='user',modules=['/benchmark','/business-tests/automation']))
            await db.commit()
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            stack.enter_context(patch.object(settings,'auth_secret_key','benchmark-comparison-isolated'))
            stack.enter_context(patch.object(settings,'benchmark_data_dir',directory))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                root='/api/benchmark-comparisons'
                assert (await client.get(root)).status_code==401
                client.cookies.set(settings.auth_cookie_name,issue_session('comparison_fixture'))
                data=(await client.post('/api/benchmark-data',data={'name':'Original baseline'},files={'file':('fixture.json',b'{"baseline":true}','application/json')})).json()
                automation=(await client.post('/api/business-automation/tasks',json={'title':'Fresh automation','steps':'打开 https://example.test/'})).json()
                base_id,auto_id=data['id'],automation['id']
                assert automation['record_status']=='idle'
                assert (await client.get(root+'/options/data')).json()['items'][0]['id']==base_id
                assert (await client.get(root+'/options/automation')).json()['items'][0]['id']==auto_id
                payload={'name':'  Comparison TASK  ','benchmark_data_id':base_id,'automation_case_id':auto_id}
                created=await client.post(root,json=payload)
                assert created.status_code==201,created.text
                task=created.json();identifier=task['id']
                assert task['name']=='Comparison TASK' and task['benchmark_data']['name']=='Original baseline' and task['automation_task']['title']=='Fresh automation'
                assert 'script' not in str(task) and 'file_key' not in str(task)
                assert (await client.post(root,json={**payload,'name':'comparison task'})).status_code==409
                for bad in ({**payload,'name':'  '},{**payload,'name':'x'*129},{**payload,'benchmark_data_id':0},{**payload,'automation_case_id':auto_id+999}):
                    assert (await client.post(root,json=bad)).status_code==422
                listing=(await client.get(root+'?name=TASK')).json()
                assert listing['total']==1 and listing['items'][0]['id']==identifier
                assert (await client.get(root+'?name=%25')).json()['total']==0
                assert (await client.get(root+'?page=99')).json()['items']==[]
                async with sessions() as db:
                    assert await db.scalar(select(func.count()).select_from(BusinessAutomationRun))==0
                    key=(await db.get(BenchmarkData,base_id)).file_key
                assert (await client.delete(f'/api/benchmark-data/{base_id}')).status_code==409
                assert storage.file_path(key).is_file()
                assert (await client.delete(f'/api/business-automation/tasks/{auto_id}')).status_code==409
                edited=await client.put(f'{root}/{identifier}',json={**payload,'name':'Edited comparison','version':1})
                assert edited.status_code==200 and edited.json()['version']==2
                assert (await client.put(f'{root}/{identifier}',json={**payload,'version':1})).status_code==409
                print('PASS task creation/edit/search, source relationships, pending automation selectable, no automatic execution, duplicate/stale validation and referenced-source deletion protection')

                client.cookies.set(settings.auth_cookie_name,issue_session('comparison_other'))
                assert (await client.get(root)).json()['total']==0
                assert (await client.get(root+'/options/data')).json()['total']==0
                assert (await client.get(root+'/options/automation')).json()['total']==0
                assert (await client.post(root,json=payload)).status_code==422
                assert (await client.delete(f'{root}/{identifier}')).status_code==404
                assert (await client.put(f'{root}/{identifier}',json={**payload,'version':2})).status_code==404
                client.cookies.set(settings.auth_cookie_name,issue_session('comparison_fixture'))
                async with sessions() as db:
                    visibility=await db.get(PlatformRoleModuleVisibility,'user');visibility.modules=['/benchmark/comparisons'];await db.commit()
                assert (await client.get(root)).status_code==200
                assert (await client.get(root+'/options/data')).status_code==403
                assert (await client.post(root,json=payload)).status_code==403
                async with sessions() as db:
                    visibility=await db.get(PlatformRoleModuleVisibility,'user');visibility.modules=['/benchmark','/business-tests/automation'];await db.commit()
                    now=shanghai_now()
                    for i in range(55):
                        db.add(BenchmarkData(owner_key='user:1',name=f'Extra baseline {i:02}',filename='fixture.json',file_key=uuid.uuid4().hex,kind='json',content_type='application/json',size=2,created_at=now))
                        db.add(BusinessAutomationCase(owner_key='user:1',title=f'Extra automation {i:02}',steps_text='fixture',script='',actions=[],record_status='idle',created_at=now,updated_at=now,heartbeat_at=now))
                    await db.commit()
                for source in ('data','automation'):
                    first=(await client.get(root+f'/options/{source}')).json()
                    second=(await client.get(root+f'/options/{source}?page=2')).json()
                    assert first['total']==56 and len(first['items'])==50 and len(second['items'])==6
                    assert len({row['id'] for row in first['items']+second['items']})==56
                    assert (await client.get(root+f'/options/{source}?keyword=Extra')).json()['total']==55
                async with sessions() as db:
                    (await db.get(BenchmarkData,base_id)).name='Renamed baseline'
                    (await db.get(BusinessAutomationCase,auto_id)).title='Renamed automation'
                    await db.commit()
                renamed=(await client.get(root)).json()['items'][0]
                assert renamed['benchmark_data']['name']=='Renamed baseline' and renamed['automation_task']['title']=='Renamed automation'
                assert (await client.delete(f'{root}/{identifier}')).status_code==204
                assert (await client.delete(f'/api/benchmark-data/{base_id}')).status_code==204
                assert not storage.file_path(key).exists()
                assert (await client.delete(f'/api/business-automation/tasks/{auto_id}')).status_code==204
                assert has_module(['/benchmark'],'/benchmark/comparisons')
                print('PASS live source names, >50-item option pagination/search, module and owner isolation, task deletion releases source references')
    finally:
        with sync_engine.begin() as connection: connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()


if __name__=='__main__':asyncio.run(main())
