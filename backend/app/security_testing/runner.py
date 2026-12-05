"""Inject supplied Cookie/Token and run an authenticated scan without manual login."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from sqlalchemy import update

from app.config import settings
from app.database import SyncSessionLocal
from app.models import SecurityTestRun
from app.security_testing import credentials
from app.security_testing.rules import origin
from app.security_testing.zap import ZapAPI, ZapError, ZapScan, exclusive_scanner, resolve_target, site_root
from app.services.schedule_timing import shanghai_now

# Retain legacy login status so old tasks can still be expired or cancelled.
ACTIVE = ("queued", "login", "scanning")


class Stopped(Exception):
    pass


def _save(run_id, **values):
    with SyncSessionLocal() as db:
        changed = db.execute(update(SecurityTestRun).where(SecurityTestRun.id == run_id,
            SecurityTestRun.status.in_(ACTIVE)).values(heartbeat_at=shanghai_now(), **values)).rowcount
        db.commit()
    if not changed:
        raise Stopped()


def verify_authentication(target, auth):
    """Validate supplied auth before a scan starts. Returns (valid, message).

    Runs a short-lived browser without the ZAP proxy so a pre-check never
    touches the shared ZAP session or its scan lease.
    """
    from playwright.sync_api import sync_playwright
    resolved = resolve_target(target)
    scope = origin(resolved)
    # Cookie-type auth headers are injected as browser cookies instead.
    supplied = {k: v for k, v in auth.headers().items() if k.lower() != "cookie"}
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            context = browser.new_context(ignore_https_errors=True, service_workers="block", accept_downloads=False)
            try:
                credentials.apply_to_browser(context, resolved, auth)
                # Only same-origin requests carry the auth header; never leak it to
                # third-party resources loaded by the page.
                if supplied:
                    def scoped_headers(route):
                        headers = dict(route.request.headers)
                        headers.update(supplied)
                        route.continue_(headers=headers)
                    context.route("**/*", lambda route: scoped_headers(route) if origin(route.request.url) == scope
                                  else route.continue_())
                page = context.new_page()
                response = page.goto(resolved, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(1000)
                if response and response.status >= 500 and page.locator("body").inner_text(timeout=5000).lstrip().startswith("ZAP Error"):
                    return False, "目标网址无法连接，请确认网站服务已启动且地址和端口正确"
                login_path = re.search(r"(?:^|/)(?:login|signin|sign-in|sso)(?:/|$)", urlsplit(page.url).path, re.I)
                if (response and response.status in {401, 403}) or origin(page.url) != scope or page.locator('input[type="password"]:visible').count() or login_path:
                    return False, "鉴权无效或已失效：目标页面仍要求登录或拒绝访问，请重新填写鉴权 Header 的 key 和 value"
                if auth.verification_url:
                    check_url = resolve_target(auth.verification_url)
                    check = context.request.get(check_url, headers=auth.headers(), max_redirects=0, timeout=20000)
                    if not 200 <= check.status < 300:
                        return False, "鉴权无效或已失效：登录态验证地址未通过，请提供有效的鉴权 Header"
                return True, "鉴权有效"
            finally:
                context.close()
                browser.close()
    except Exception:
        return False, "目标网址无法连接，请确认网站服务已启动且扫描服务可以访问该地址"


def _browser(run_id, target, zap, heartbeat, auth):
    from playwright.sync_api import sync_playwright
    scope, captured = origin(target), {}
    supplied = auth.headers()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, proxy={"server": settings.security_zap_url},
                                             args=["--proxy-bypass-list=<-loopback>"])
        context = browser.new_context(ignore_https_errors=True, service_workers="block", accept_downloads=False)
        try:
            credentials.apply_to_browser(context, target, auth)
            # Scope-bound ZAP rules also inject into the very first navigation and
            # every subsequent spider/scanner request, including custom token headers.
            zap.install_session(context.cookies([site_root(target), target]), supplied,
                                {"local_storage": auth.local_storage, "session_storage": auth.session_storage})
            def capture(request):
                if origin(request.url) == scope:
                    for name, value in request.all_headers().items():
                        if re.search(r"auth|csrf|xsrf|token|api[-_]?key", name, re.I):
                            captured[name] = value
            def verification(response):
                request = response.request
                if (origin(response.url) == scope and request.method == "GET" and request.resource_type in {"xhr", "fetch"}
                        and 200 <= response.status < 300 and len(zap.verification_urls) < 3 and response.url not in zap.verification_urls):
                    zap.verification_urls.append(response.url)
            context.on("request", capture)
            context.on("response", verification)
            heartbeat(status="scanning", progress="正在应用可选鉴权 Header 并验证目标页面")
            page = context.new_page()
            try:
                response = page.goto(target, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(1000)
                if origin(page.url) == scope and page.locator('input[type="password"]:visible').count() and target != site_root(target):
                    response = page.goto(site_root(target), wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(700)
            except Exception as exc:
                raise ZapError("目标网址无法连接，请确认网站服务已启动且扫描服务可以访问该地址") from exc
            if response and response.status >= 500 and page.locator("body").inner_text(timeout=5000).lstrip().startswith("ZAP Error"):
                raise ZapError("目标网址无法连接，请确认网站服务已启动且地址和端口正确")
            login_path = re.search(r"(?:^|/)(?:login|signin|sign-in|sso)(?:/|$)", urlsplit(page.url).path, re.I)
            if (response and response.status in {401, 403}) or origin(page.url) != scope or page.locator('input[type="password"]:visible').count() or login_path:
                raise ZapError("目标页面仍要求登录或拒绝访问，请检查鉴权 Header 的 key 和 value")
            if auth.verification_url:
                check_url = resolve_target(auth.verification_url)
                check = context.request.get(check_url, headers=supplied, max_redirects=0, timeout=20000)
                if not 200 <= check.status < 300:
                    raise ZapError("登录态验证地址未通过，请提供有效的鉴权 Header")
                zap.verification_urls.insert(0, check_url)
            headers = {**captured, **{name.lower(): value for name, value in supplied.items()}}
            result = zap.run(page, headers)
            _save(run_id, status="failed" if result["partial"] else "completed",
                  progress="扫描未完成，已保留部分结果" if result["partial"] else "全站扫描完成", result=result,
                  error="部分 ZAP 扫描阶段未完成，请查看阶段详情" if result["partial"] else None, finished_at=shanghai_now())
        finally:
            context.close()
            browser.close()


def execute(run_id):
    with SyncSessionLocal() as db:
        row = db.get(SecurityTestRun, run_id)
        if row is None or row.status != "queued":
            return
        display_target = row.target_url
        target = resolve_target(display_target)
    api, zap = None, None
    try:
        try:
            auth = credentials.take(run_id)
        except ValueError as exc:
            raise ZapError(str(exc)) from exc
        api = ZapAPI()
        with exclusive_scanner(lambda **values: _save(run_id, **values)) as heartbeat:
            zap = ZapScan(api, run_id, target, heartbeat, display_target=display_target)
            zap.auth_method = auth.method()
            try:
                heartbeat(progress="正在初始化 OWASP ZAP，自动准备认证会话")
                zap.prepare()
                _browser(run_id, target, zap, heartbeat, auth)
            finally:
                zap.close()
    except Stopped:
        pass
    except Exception as exc:
        error = str(exc) if isinstance(exc, ZapError) else "ZAP 或浏览器执行失败，请确认扫描服务和目标网址可访问后重试"
        try:
            values = {"status": "failed", "progress": "扫描未完成", "error": error, "finished_at": shanghai_now()}
            if zap and zap.stages:
                for stage in zap.stages:
                    if stage["status"] == "running": stage.update(status="failed", error=error)
                result = zap.report()
                result["partial"] = True
                values["result"] = result
            _save(run_id, **values)
        except Stopped:
            pass
    finally:
        if api: api.close()
        credentials.discard(run_id)
