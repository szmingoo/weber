"""Isolated DB + real browser acceptance: login, authenticated crawl, scope and report isolation."""
import asyncio
from contextlib import ExitStack
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import secrets
import sys
import threading
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm import sessionmaker
from app.auth import issue_session
from app.config import settings
from app.database import Base, engine, get_db, sync_engine
from app.models import PlatformRoleModuleVisibility, PlatformUser, SecurityTestRun
from app.routers import security_testing as api
from app.security_testing import runner, credentials
from app.services.redis_locks import redis_client
from app.security_testing.rules import public_url, normalize_url
from app.security_testing.zap import ZapScan
from app.security_testing.zap import ZapAPI
from app.services.schedule_timing import shanghai_now

COUNTS = {"api": 0, "post": 0, "danger": 0, "external": 0, "external_navigation": 0, "dynamic": 0, "search": 0}
SECRET = "fixture-credential-never-store"


class External(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        COUNTS["external"] += 1
        if self.path.startswith('/other'): COUNTS['external_navigation'] += 1
        self.send_response(200); self.end_headers(); self.wfile.write(b"external")


class Site(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def reply(self, content, content_type="text/html", status=200, headers=None):
        data = content.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items(): self.send_header(key, value)
        self.end_headers(); self.wfile.write(data)

    def do_POST(self):
        content = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/auth":
            if b"fixture-user" not in content or SECRET.encode() not in content:
                return self.reply("invalid fixture credentials", status=403)
            self.send_response(303)
            self.send_header("Set-Cookie", f"fixture_session={SECRET}; SameSite=Lax")
            self.send_header("Location", "/app"); self.end_headers()
        else:
            COUNTS["post"] += 1
            self.reply("{}", "application/json")

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/login":
            self.reply('<form method="post" action="/auth"><input name="user" autofocus><input type="password" name="password"><button>Login</button></form>')
        elif path == "/api/me":
            if not self.authenticated():
                return self.reply("denied", status=403)
            COUNTS["api"] += 1
            self.reply('{"error":"SQLSTATE[42000] fixture error"}', "application/json", headers={"X-Powered-By": "Fixture/1.2"})
        elif path == "/search":
            COUNTS["search"] += 1
            self.reply('<html><body>' + parse_qs(urlsplit(self.path).query).get('q', [''])[0] + '</body></html>')
        elif path == "/dynamic-only":
            if not self.authenticated(): return self.reply("denied", status=403)
            COUNTS["dynamic"] += 1
            self.reply('<h1>Dynamic authenticated route</h1><a href="/search?q=hello">Search</a>')
        elif path in {"/", "/app", "/details"}:
            if not self.authenticated(): return self.reply("denied", status=403)
            self.reply(f'''<h1>Authenticated fixture</h1><a href="/details?token={SECRET}">Details</a><a href="/search?q=hello">Search</a>
                <a href="/logout">Logout</a><a href="/delete">Delete</a><a href="{EXTERNAL}/other">Outside scope</a>
                <img src="{EXTERNAL}/pixel"><script>
                if(sessionStorage.getItem('auth_token') || document.cookie.includes('fixture_session=')) {{ let a=document.createElement('a'); a.href='/dynamic-only'; a.textContent='Dynamic'; document.body.appendChild(a); }}
                fetch('/api/me');
                fetch('/mutate', {{method:'POST'}}).catch(()=>{{}});
                </script>''')
        elif path in {"/logout", "/delete"}:
            COUNTS["danger"] += 1; self.reply("danger")
        else: self.reply("missing", status=404)

    def authenticated(self):
        return (f'fixture_session={SECRET}' in self.headers.get('Cookie', '') or
                self.headers.get('Authorization') == f'Bearer {SECRET}' or self.headers.get('X-Test-Token') == SECRET)


async def until(predicate, timeout=30):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        value = await asyncio.to_thread(predicate)
        if value: return value
        await asyncio.sleep(.2)
    raise AssertionError("fixture timed out")


def check_rules():
    assert SECRET not in public_url(f"https://example.test/?arbitrary={SECRET}#/page?token={SECRET}")
    for invalid in ["file:///etc/passwd", "javascript:alert(1)", "http://u:p@example.test", "http://x:bad", "http://x\\@y"]:
        try: normalize_url(invalid)
        except ValueError: pass
        else: raise AssertionError(invalid)


async def main():
    check_rules()
    schema = "verify_security_" + secrets.token_hex(5)
    with sync_engine.begin() as conn: conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    bind = sync_engine.execution_options(schema_translate_map={None: schema})
    sessions = sessionmaker(bind, expire_on_commit=False)
    def running(run_id):
        with sessions() as db:
            row = db.get(SecurityTestRun, run_id)
            if row and row.status == 'failed': raise AssertionError(row.error)
            return row and row.status == 'scanning'
    async_sessions = async_sessionmaker(engine.execution_options(schema_translate_map={None: schema}), expire_on_commit=False)
    server = ThreadingHTTPServer(("0.0.0.0", 0), Site)
    external = ThreadingHTTPServer(("0.0.0.0", 0), External)
    global EXTERNAL
    EXTERNAL = f"http://autotest-worker-ai:{external.server_port}"
    target = f"http://autotest-worker-ai:{server.server_port}/app"
    for service in (server, external): threading.Thread(target=service.serve_forever, daemon=True).start()
    runs = []
    try:
        with bind.begin() as conn:
            Base.metadata.create_all(conn, tables=[model.__table__ for model in (PlatformUser, PlatformRoleModuleVisibility, SecurityTestRun)])
            conn.execute(text("SELECT setval(pg_get_serial_sequence(:table, 'id'), :start, false)"),
                         {'table': schema + '.security_test_runs', 'start': 100000000 + secrets.randbelow(1000000000)})
        with sessions() as db:
            now = shanghai_now()
            for i, name in enumerate(("fixture_owner", "fixture_other", "fixture_denied"), 1):
                db.add(PlatformUser(id=i, phone=f"1880000000{i}", username=name, role="admin" if i < 3 else "user", password_hash="unused", created_at=now))
            db.add(PlatformRoleModuleVisibility(role="user", modules=[])); db.commit()
        app = FastAPI(); app.include_router(api.router)
        async def dependency():
            async with async_sessions() as db: yield db
        app.dependency_overrides[get_db] = dependency
        with ExitStack() as stack:
            stack.enter_context(patch.object(settings, "auth_secret_key", "fixture-security-signing-key"))
            stack.enter_context(patch.object(runner, "SyncSessionLocal", sessions))
            publish = stack.enter_context(patch.object(api, "publish_task"))
            # Production enables every installed active rule; acceptance uses reflected
            # XSS to prove an actual attack/result without running a lengthy full policy.
            def quick_policy(scan):
                scan.api.action('ascan', 'addScanPolicy', scanPolicyName=scan.name)
                scan.api.action('ascan', 'disableAllScanners', scanPolicyName=scan.name)
                scan.api.action('ascan', 'enableScanners', ids='40012', scanPolicyName=scan.name)
            stack.enter_context(patch.object(ZapScan, '_policy', quick_policy))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                root = "/api/security-tests"
                assert (await client.get(root)).status_code == 401
                client.cookies.set(settings.auth_cookie_name, issue_session("fixture_denied"))
                assert (await client.get(root)).status_code == 403
                client.cookies.set(settings.auth_cookie_name, issue_session("fixture_owner"))
                assert (await client.post(root, json={"url": "file:///etc/passwd"})).status_code == 422
                assert (await client.post(root, json={"url": target + "?token=" + SECRET})).status_code == 422
                for bad in [dict(cookie=SECRET+'\r\nInjected: yes'), dict(token=SECRET+'\n'), dict(token_header='Host',token=SECRET),
                            dict(local_storage={'secret':123}), dict(verification_url=EXTERNAL+'/api/me',token=SECRET),
                            dict(auth_header_key='Authorization'), dict(auth_header_value=SECRET),dict(auth_header_key='Authorization',auth_header_value=SECRET+'\n')]:
                    rejected = await client.post(root, json={'url':target, **bad})
                    assert rejected.status_code == 422 and SECRET not in rejected.text, rejected.text
                response = await client.post(root, json={"url": target, 'auth_header_key':'Cookie','auth_header_value':'fixture_session='+SECRET,
                    'session_storage':{'auth_token':SECRET}, 'verification_url':target.rsplit('/',1)[0]+'/api/me'})
                assert response.status_code == 201, response.text
                run_id = response.json()["id"]; runs.append(run_id)
                assert SECRET not in response.text
                raw = redis_client().get(credentials.key(run_id))
                assert raw and SECRET not in raw
                assert publish.call_args.args[1] == [run_id]
                assert (await client.post(root, json={"url": target})).status_code == 409
                client.cookies.set(settings.auth_cookie_name, issue_session("fixture_other"))
                for suffix in ("",):
                    assert (await client.get(f"{root}/{run_id}{suffix}")).status_code == 404
                assert (await client.post(f"{root}/{run_id}/cancel")).status_code == 404
                client.cookies.set(settings.auth_cookie_name, issue_session("fixture_owner"))
                worker = asyncio.create_task(asyncio.to_thread(runner.execute, run_id))
                before = dict(COUNTS)
                await asyncio.wait_for(worker, 300)
                report = (await client.get(f"{root}/{run_id}")).json()
                print({'status': report['status'], 'stages': report['result'].get('stages'), 'urls': report['result'].get('pages'), 'counts': COUNTS, 'alerts': report['result'].get('counts')}, flush=True)
                assert report["status"] == "completed", report
                assert len(report["result"]["pages"]) >= 4, report
                assert report["result"]["response_count"] >= 4
                assert COUNTS["api"] > before["api"], COUNTS
                assert COUNTS["post"] > before["post"] and COUNTS["external_navigation"] == 0, COUNTS
                assert COUNTS['dynamic'] > 0 and COUNTS['search'] > 1, COUNTS
                assert len(report['result']['stages']) == 4 and all(s['status'] == 'completed' for s in report['result']['stages']), report
                assert any(item['rule'] == 'zap-40012' and item['severity'] == 'high' for item in report['result']['findings']), report
                assert SECRET not in json.dumps(report)
                assert not redis_client().exists(credentials.key(run_id))
                zap_api = ZapAPI()
                assert not zap_api.view('core', 'urls').get('urls')
                assert not any(rule['description'].startswith('autotest-security-') for rule in zap_api.view('replacer', 'rules').get('rules', []))
                assert not any(script['name'].startswith('autotest-security-') for script in zap_api.view('script', 'listScripts').get('listScripts', []))
                zap_api.close()
                # Auth pre-check is the first step: valid credentials pass, invalid ones
                # are rejected immediately without creating a scan record.
                checked = await client.post(root + "/verify-auth", json={
                    "url": target, "auth_header_key": "Cookie", "auth_header_value": "fixture_session=" + SECRET})
                assert checked.status_code == 200 and checked.json()["valid"], checked.text
                rejected = await client.post(root + "/verify-auth", json={
                    "url": target, "auth_header_key": "Cookie", "auth_header_value": "fixture_session=invalid"})
                assert rejected.status_code == 400 and "鉴权" in rejected.json()["detail"], rejected.text
                assert SECRET not in rejected.text
                # Rescan reuses the encrypted credentials saved on the record.
                before_rescan = (await client.get(root)).json()["total"]
                rescanned = await client.post(f"{root}/{run_id}/rescan")
                assert rescanned.status_code == 201 and SECRET not in rescanned.text, rescanned.text
                new_id = rescanned.json()["id"]
                runs.append(new_id)
                assert new_id != run_id
                assert (await client.get(root)).json()["total"] == before_rescan + 1
                await asyncio.wait_for(asyncio.to_thread(runner.execute, new_id), 300)
                detail = (await client.get(f"{root}/{new_id}")).json()
                assert detail["status"] == "completed", detail
                assert any('/dynamic-only' in u for u in detail['result']['pages']), detail
                # A stale/invalid credential is refused at rescan, before a task is queued.
                stale = (await client.post(root, json={
                    "url": target, "auth_header_key": "Cookie", "auth_header_value": "fixture_session=invalid"})).json()
                stale_id = stale["id"]
                runs.append(stale_id)
                await asyncio.wait_for(asyncio.to_thread(runner.execute, stale_id), 45)
                assert (await client.get(f"{root}/{stale_id}")).json()["status"] == "failed"
                refused = await client.post(f"{root}/{stale_id}/rescan")
                assert refused.status_code == 400 and "鉴权" in refused.json()["detail"], refused.text
                # Cookie-only, token-only and custom-header sessions must each reach
                # authenticated dynamic pages without opening a manual login window.
                for supplied in [{'cookie':'fixture_session='+SECRET}, {'auth_header_key':'Authorization','auth_header_value':'Bearer '+SECRET, 'session_storage':{'auth_token':SECRET}},
                                 {'auth_header_key':'X-Test-Token','auth_header_value':SECRET,'session_storage':{'auth_token':SECRET}}]:
                    value = (await client.post(root,json={'url':target,**supplied})).json()
                    runs.append(value['id'])
                    await asyncio.wait_for(asyncio.to_thread(runner.execute,value['id']),300)
                    detail=(await client.get(f"{root}/{value['id']}")).json()
                    assert detail['status']=='completed', detail
                    assert any('/dynamic-only' in u for u in detail['result']['pages']), {'method': detail['result'].get('auth_method'), 'pages': detail['result']['pages']}
                    assert SECRET not in json.dumps(detail)
                # Invalid credentials fail instead of waiting for manual login.
                value=(await client.post(root,json={'url':target,'cookie':'fixture_session=invalid'})).json()
                runs.append(value['id'])
                await asyncio.wait_for(asyncio.to_thread(runner.execute,value['id']),45)
                assert (await client.get(f"{root}/{value['id']}")).json()['status']=='failed'
                # Cancellation releases queued and running credentials.
                queued=(await client.post(root,json={'url':target,'token':SECRET})).json()
                runs.append(queued['id'])
                assert (await client.post(f"{root}/{queued['id']}/cancel")).json()['status']=='cancelled'
                assert not redis_client().exists(credentials.key(queued['id']))
                value = (await client.post(root, json={"url": target,'cookie':'fixture_session='+SECRET})).json()
                cancelled = value["id"]; runs.append(cancelled)
                worker = asyncio.create_task(asyncio.to_thread(runner.execute, cancelled))
                await until(lambda: running(cancelled))
                assert (await client.post(f"{root}/{cancelled}/cancel")).json()["status"] == "cancelled"
                await asyncio.wait_for(worker, 20)
                assert not redis_client().exists(credentials.key(cancelled))
                assert (await client.get(f"{root}/{cancelled}")).json()["status"] == "cancelled"
                # Stale task recovery and unavailable broker must release the active-task slot.
                value = (await client.post(root, json={"url": target})).json()
                runs.append(value["id"])
                with sessions() as db:
                    row = db.get(SecurityTestRun, value["id"]); row.heartbeat_at = shanghai_now() - timedelta(minutes=6); db.commit()
                assert (await client.get(f"{root}/{value['id']}")).json()["status"] == "failed"
                publish.side_effect = RuntimeError("fixture broker outage")
                assert (await client.post(root, json={"url": target})).status_code == 503
                assert (await client.get(root)).json()["total"] == 11
                print("PASS: optional/exact auth Header (Authorization, Cookie, custom key), legacy payload compatibility; real ZAP crawlers + XSS; encrypted single-use credentials; invalid/expired auth, isolation, cancellation, stale recovery, broker failure; auth pre-check + rescan with persisted credentials")
    finally:
        for run_id in runs: credentials.discard(run_id)
        server.shutdown(); external.shutdown()
        with sync_engine.begin() as conn: conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await engine.dispose()


if __name__ == "__main__": asyncio.run(main())
