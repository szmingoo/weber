"""Fresh/recording tasks stay visible; real local-platform recording preserves its URL."""
import asyncio
from contextlib import ExitStack
from pathlib import Path
import secrets
import sys
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import verify_design_automation as f
from app.business_automation import live
from app.business_automation.steps import _script
from app.services.redis_locks import redis_client


async def main():
    schema='verify_task_menu_'+secrets.token_hex(5)
    with f.sync_engine.begin() as c:c.execute(f.text(f'CREATE SCHEMA "{schema}"'))
    bind=f.sync_engine.execution_options(schema_translate_map={None:schema})
    sessions=f.sessionmaker(bind,expire_on_commit=False)
    async_sessions=f.async_sessionmaker(f.engine.execution_options(schema_translate_map={None:schema}),expire_on_commit=False)
    case_id=None
    try:
        with bind.begin() as c:
            f.Base.metadata.create_all(c,tables=[m.__table__ for m in (f.BusinessAutomationCase,f.BusinessAutomationRun,f.DesignComparison,f.PlatformUser,f.PlatformRoleModuleVisibility)])
            c.execute(f.text("SELECT setval(pg_get_serial_sequence(:table,'id'),:start,false)"),{'table':schema+'.business_automation_cases','start':100000000+secrets.randbelow(1000000000)})
        with sessions() as db:
            db.add(f.PlatformUser(id=1,username='fixture_menu',phone='19900000001',role='admin',password_hash='unused',created_at=f.shanghai_now()))
            db.commit()
        app=f.FastAPI();app.include_router(f.api.router);app.include_router(f.automation_api.router)
        async def dependency():
            async with async_sessions() as db:yield db
        app.dependency_overrides[f.get_db]=dependency
        with ExitStack() as stack:
            stack.enter_context(patch.object(f.settings,'auth_secret_key','fixture-menu-key'))
            stack.enter_context(patch.object(live,'SyncSessionLocal',sessions))
            async with f.httpx.AsyncClient(transport=f.httpx.ASGITransport(app=app),base_url='http://test',cookies={f.settings.auth_cookie_name:f.issue_session('fixture_menu')}) as client:
                created=await client.post('/api/business-automation/tasks',json={'title':'Fresh local platform task','steps':'打开 http://127.0.0.1:4173/#MR-20261106-002'})
                assert created.status_code==201,created.text
                case_id=created.json()['id']
                listed=(await client.get(f.ROOT+'/automation/tasks')).json()['items']
                item=next(t for t in listed if t['id']==case_id)
                assert item['ready'] is False and item['record_status']=='idle' and item['unavailable_reason']
                with sessions() as db:
                    row=db.get(f.BusinessAutomationCase,case_id);row.record_status='recording';db.commit()
                item=(await client.get(f.ROOT+'/automation/tasks?keyword=Fresh')).json()['items'][0]
                assert item['record_status']=='recording' and item['ready'] is False
                sid=live.begin_live(case_id)
                worker=asyncio.create_task(asyncio.to_thread(live.run_live,case_id,'http://127.0.0.1:4173/#MR-20261106-002',[],sid))
                for _ in range(100):
                    state=await asyncio.to_thread(live.live_state,case_id)
                    if state.get('ready'):break
                    await asyncio.sleep(.2)
                assert state.get('ready') and not state.get('error'),state
                assert state['url']=='http://127.0.0.1:4173/#MR-20261106-002',state['url']
                await asyncio.to_thread(live.stop_live,case_id)
                await asyncio.wait_for(worker,25)
                item=next(t for t in (await client.get(f.ROOT+'/automation/tasks')).json()['items'] if t['id']==case_id)
                assert item['ready'] and item['steps'][0]['kind']=='goto',item
                # Invalid scripts remain listed with a reason; other users remain isolated.
                with sessions() as db:
                    db.add(f.BusinessAutomationCase(owner_key='user:1',title='Invalid script',steps_text='fixture',script='invalid!',actions=[],record_status='recorded',created_at=f.shanghai_now(),updated_at=f.shanghai_now(),heartbeat_at=f.shanghai_now()))
                    db.add(f.BusinessAutomationCase(owner_key='user:99',title='Other user',steps_text='fixture',script=_script([]),actions=[],record_status='idle',created_at=f.shanghai_now(),updated_at=f.shanghai_now(),heartbeat_at=f.shanghai_now()))
                    db.commit()
                listed=(await client.get(f.ROOT+'/automation/tasks')).json()['items']
                assert any(t['title']=='Invalid script' and not t['ready'] for t in listed)
                assert all(t['title']!='Other user' for t in listed)
                print('PASS: fresh/recording/invalid tasks visible, owner isolation, real localhost:4173 recording and saved script selectable')
    finally:
        if case_id:redis_client().delete(*live._keys(case_id).values())
        with f.sync_engine.begin() as c:c.execute(f.text(f'DROP SCHEMA "{schema}" CASCADE'))
        await f.engine.dispose()


if __name__=='__main__':asyncio.run(main())
