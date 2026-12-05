"""Record real wheel commands through HTTP, save/parse the script and replay in Chromium."""
import asyncio
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import sys
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_design_automation as f
from app.business_automation import live
from app.business_automation.runner import _perform
from app.business_automation.steps import parse_script, StepError
from app.services.redis_locks import redis_client

HTML = b'''<style>html{scroll-behavior:auto}body{margin:0;height:3600px}#panel{position:absolute;top:80px;left:80px;width:500px;height:450px;overflow:auto}#content{height:2400px;width:1800px;background:linear-gradient(red,blue)}</style><div id="panel"><div id="content">Nested scrolling</div></div>'''


class Site(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        self.send_response(200); self.send_header('Content-Type', 'text/html'); self.end_headers(); self.wfile.write(HTML)


def offsets(page):
    return page.evaluate('''() => ({window:scrollY,top:document.querySelector('#panel').scrollTop,left:document.querySelector('#panel').scrollLeft})''')


async def main():
    schema = 'verify_scroll_' + secrets.token_hex(5)
    server = ThreadingHTTPServer(('0.0.0.0', 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f'http://autotest-worker-ai:{server.server_port}/'
    with f.sync_engine.begin() as c: c.execute(f.text(f'CREATE SCHEMA "{schema}"'))
    bind = f.sync_engine.execution_options(schema_translate_map={None: schema})
    sessions = f.sessionmaker(bind, expire_on_commit=False)
    async_sessions = f.async_sessionmaker(f.engine.execution_options(schema_translate_map={None: schema}), expire_on_commit=False)
    case_id, worker = None, None
    try:
        with bind.begin() as c:
            f.Base.metadata.create_all(c, tables=[m.__table__ for m in (f.BusinessAutomationCase, f.BusinessAutomationRun)])
            c.execute(f.text("SELECT setval(pg_get_serial_sequence(:table,'id'),:start,false)"), {'table': schema + '.business_automation_cases', 'start': 100000000 + secrets.randbelow(1000000000)})
        with sessions() as db:
            case = f.BusinessAutomationCase(owner_key='scroll-fixture', title='Wheel regression', steps_text='fixture', script='', actions=[], record_status='recording', created_at=f.shanghai_now(), updated_at=f.shanghai_now(), heartbeat_at=f.shanghai_now())
            db.add(case); db.commit(); case_id = case.id
        app = f.FastAPI(); app.include_router(f.automation_api.router)
        async def dependency():
            async with async_sessions() as db: yield db
        app.dependency_overrides[f.get_db] = dependency
        app.dependency_overrides[f.automation_api.require_automation] = lambda: 'scroll-fixture'
        publish = live._publish
        def capture(case_id, page, actions, extra=None):
            publish(case_id, page, actions, {**(extra or {}), 'test_offsets': offsets(page)})
        with ExitStack() as stack:
            stack.enter_context(patch.object(live, 'SyncSessionLocal', sessions))
            stack.enter_context(patch.object(live, '_publish', capture))
            sid = live.begin_live(case_id)
            worker = asyncio.create_task(asyncio.to_thread(live.run_live, case_id, url, [], sid))
            async def wait(expected):
                for _ in range(140):
                    state = await asyncio.to_thread(live.live_state, case_id)
                    if state.get('test_offsets') == expected: return
                    assert not state.get('error'), state
                    await asyncio.sleep(.1)
                raise AssertionError((expected, state))
            await wait({'window': 0, 'top': 0, 'left': 0})
            async with f.httpx.AsyncClient(transport=f.httpx.ASGITransport(app=app), base_url='http://test') as client:
                async def wheel(x, y, dx, dy):
                    response = await client.post(f'/api/business-automation/tasks/{case_id}/live/input', json={'op':'wheel','x':x,'y':y,'delta_x':dx,'delta_y':dy})
                    assert response.status_code == 200, response.text
                await wheel(200, 200, 0, 360); await wait({'window':0,'top':360,'left':0})
                await wheel(200, 200, 0, -160); await wait({'window':0,'top':200,'left':0})
                await wheel(200, 200, 0, 120); await wheel(200, 200, 0, 120); await wait({'window':0,'top':440,'left':0})
                await wheel(200, 200, 150, 0); await wait({'window':0,'top':440,'left':150})
                await wheel(1000, 300, 0, 500); await wait({'window':500,'top':440,'left':150})
                await wheel(1000, 300, 0, -300); await wait({'window':200,'top':440,'left':150})
                invalid = await client.post(f'/api/business-automation/tasks/{case_id}/live/input', json={'op':'wheel','delta_y':10001})
                assert invalid.status_code == 422
                assert (await client.post(f'/api/business-automation/tasks/{case_id+1}/live/input', json={'op':'wheel','delta_y':100})).status_code == 404
                assert (await client.post(f'/api/business-automation/tasks/{case_id}/live/stop')).status_code == 200
            await asyncio.wait_for(worker, 20)
        with sessions() as db:
            case = db.get(f.BusinessAutomationCase, case_id)
            assert case.record_status == 'recorded', case.record_error
            actions, script = case.actions, case.script
        parsed = parse_script(script)
        assert [s['action'] for s in parsed] == [s['action'] for s in actions]
        assert sum(s['action'].get('delta_y',0) for s in parsed if s['action']['kind']=='scroll') == 640
        assert any(s['action'].get('delta_y',0)<0 for s in parsed)
        print('PASS real HTTP wheel recording: up/down, nested container, horizontal input, repeated deltas and ownership/limits')
        def replay():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                page = browser.new_page(viewport={'width':1440,'height':900})
                for step in parsed: _perform(page, step['action'])
                assert offsets(page) == {'window':200,'top':440,'left':150}, offsets(page)
                # Exported standalone script has the same result as the application runner.
                page.goto(url)
                module = {'__name__':'fixture'}; exec(script, module); module['replay'](page)
                assert offsets(page) == {'window':200,'top':440,'left':150}, offsets(page)
                browser.close()
        await asyncio.to_thread(replay)
        for value in ('"120"', 'float("inf")', '10001', '-True'):
            try: parse_script('def replay(page):\n    page.mouse.wheel(0, '+value+')')
            except StepError: pass
            else: raise AssertionError(value)
        assert parse_script('def replay(page):\n    page.mouse.wheel(delta_x=-40, delta_y=120)')[0]['action']['delta_x'] == -40
        print('PASS saved script round-trip, parser validation, application replay and exported Playwright replay preserve scroll positions')
    finally:
        if worker and not worker.done():
            live.stop_live(case_id, cancel=True)
            await asyncio.wait_for(worker, 20)
        if case_id: redis_client().delete(*live._keys(case_id).values())
        server.shutdown(); server.server_close()
        with f.sync_engine.begin() as c: c.execute(f.text(f'DROP SCHEMA "{schema}" CASCADE'))
        await f.engine.dispose()


if __name__ == '__main__': asyncio.run(main())
