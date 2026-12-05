"""ZAP orchestration: authenticated discovery, dynamic spider and full active scan."""
from __future__ import annotations

from contextlib import contextmanager
import html
import ipaddress
import json
import re
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.config import settings
from app.security_testing.rules import LEVELS, origin, public_url
from app.services.redis_locks import redis_client


class ZapError(ValueError):
    pass


class ZapAPI:
    def __init__(self):
        if not settings.security_zap_api_key:
            raise ZapError("OWASP ZAP 尚未配置，请设置 SECURITY_ZAP_API_KEY 并启动 zap 服务")
        self.client = httpx.Client(base_url=settings.security_zap_url.rstrip("/"), timeout=30, trust_env=False,
                                   headers={"X-ZAP-API-Key": settings.security_zap_api_key})

    def call(self, component, kind, action, **params):
        path = f"/JSON/{component}/{kind}/{action}/"
        try:
            response = (self.client.post(path, data=params, headers={"Content-Type": "application/x-www-form-urlencoded"})
                        if kind == "action" else self.client.get(path, params=params))
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ZapError(f"ZAP {component}.{action} 无法连接或响应无效") from exc
        if isinstance(data, dict) and "code" in data:
            raise ZapError(f"ZAP {component}.{action} 执行失败（{str(data['code'])[:50]}）")
        if not response.is_success:
            raise ZapError(f"ZAP {component}.{action} 返回 HTTP {response.status_code}")
        return data

    def action(self, component, action, **params):
        return self.call(component, "action", action, **params)

    def view(self, component, action, **params):
        return self.call(component, "view", action, **params)

    def close(self):
        self.client.close()


@contextmanager
def exclusive_scanner(heartbeat):
    """ZAP history/cookie jar are global: never mix two users' authenticated runs."""
    redis, key, token = redis_client(), "autotest:security:zap-lease", uuid.uuid4().hex
    deadline = time.monotonic() + 900
    while not redis.set(key, token, nx=True, ex=90):
        heartbeat(progress="等待上一项 ZAP 测试结束")
        if time.monotonic() >= deadline:
            raise ZapError("ZAP 扫描服务繁忙，请稍后重试")
        time.sleep(2)

    def refresh():
        return bool(redis.eval("if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('expire',KEYS[1],90) else return 0 end", 1, key, token))

    def renew(**values):
        if not refresh():
            raise ZapError("ZAP 扫描会话已失效，请重新测试")
        heartbeat(**values)

    renew.refresh = refresh

    try:
        yield renew
    finally:
        redis.eval("if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('del',KEYS[1]) else return 0 end", 1, key, token)


def site_root(url):
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))


def resolve_target(url):
    """Loopback targets refer to the user's host, rather than the ZAP container."""
    parsed = urlsplit(url)
    local = (parsed.hostname or "").lower() == "localhost"
    try:
        address = ipaddress.ip_address(parsed.hostname or "")
        local = local or address.is_loopback or address.is_unspecified
    except ValueError:
        pass
    if local and settings.security_localhost_host:
        host = settings.security_localhost_host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return urlunsplit(parsed._replace(netloc=host + (f":{parsed.port}" if parsed.port else "")))
    return url


class ZapScan:
    def __init__(self, api, run_id, target, heartbeat, *, display_target=None):
        self.api, self.id, self.target, self.heartbeat = api, run_id, target, heartbeat
        self.root = site_root(target)
        self.display_root = site_root(display_target or target)
        self.name = f"autotest-security-{run_id}"
        self.pattern = "(?i)" + re.escape(self.root.rstrip("/")) + r"(?:/.*)?$"
        self.rules, self.scripts, self.secrets, self.stages = [], [], set(), []
        self.warnings, self.failures = [], []
        self.client_spider_id = None
        self.verification_urls = []
        self.version = ""

    def prepare(self):
        self.version = self.api.view("core", "version")["version"]
        # Recover credentials and scans left behind by a killed worker before a
        # different account uses this shared ZAP process.
        self.api.action("spider", "stopAllScans")
        self.api.action("ascan", "stopAllScans")
        try: self.api.action("ajaxSpider", "stop")
        except ZapError: pass
        try:
            previous = self.api.view("script", "globalVar", varKey="autotest.client.id")
            previous_id = str(next(iter(previous.values())))
            if previous_id: self.api.action("clientSpider", "stop", scanId=previous_id)
        except ZapError: pass
        for rule in self.api.view("replacer", "rules").get("rules", []):
            if rule.get("description", "").startswith("autotest-security-"):
                self.api.action("replacer", "removeRule", description=rule["description"])
        for script in self.api.view("script", "listScripts").get("listScripts", []):
            if script.get("name", "").startswith("autotest-security-"):
                self.api.action("script", "remove", scriptName=script["name"])
        self.api.action("script", "setGlobalVar", varKey="autotest.session", varValue="")
        self.api.action("core", "newSession", overwrite="true")
        self._reset_client_map()
        self.api.action("core", "setMode", mode="protect")
        self.context_id = self.api.action("context", "newContext", contextName=self.name)["contextId"]
        self.api.action("context", "includeInContext", contextName=self.name, regex=self.pattern)
        self.api.action("context", "setContextInScope", contextName=self.name, booleanInScope="true")
        # Preserve the login session while the crawler explores the whole origin.
        self.exclude = self.root.rstrip("/") + r"/.*(?i:logout|logoff|signout|sign-out).*"
        self.api.action("context", "excludeFromContext", contextName=self.name, regex=self.exclude)
        self.api.action("pscan", "setScanOnlyInScope", onlyInScope="true")

    def _reset_client_map(self):
        # A daemon has no ClientMapPanel to clear visited SPA nodes when ZAP
        # changes sessions. Without this, repeat scans can silently miss routes.
        self.api.action("script", "setGlobalVar", varKey="autotest.client.reset", varValue="pending")
        reset_name = self.name + "-reset"
        self.api.action("script", "load", scriptName=reset_name, scriptType="standalone", scriptEngine=self._script_engine(),
                        fileName=settings.security_zap_script_dir.rstrip("/") + "/reset-client-map.js")
        self.scripts.append(reset_name)
        try:
            self.api.action("script", "runStandAloneScript", scriptName=reset_name)
            reset = self.api.view("script", "globalVar", varKey="autotest.client.reset")
            if str(next(iter(reset.values()))) != "ready":
                raise ZapError("ZAP 动态爬虫会话未正确重置，请检查扫描服务版本")
        finally:
            self.api.action("script", "remove", scriptName=reset_name)
            self.scripts.remove(reset_name)
            self.api.action("script", "setGlobalVar", varKey="autotest.client.reset", varValue="")

    def _header(self, name, value, pattern=None):
        if not value or "\r" in value or "\n" in value:
            return
        description = f"{self.name}-{len(self.rules)}"
        self.api.action("replacer", "addRule", description=description, enabled="true", matchType="REQ_HEADER",
                        matchRegex="false", matchString=name, replacement=value, initiators="", url=pattern or self.pattern)
        self.rules.append(description)
        self.secrets.add(value)
        if value.lower().startswith("bearer "):
            self.secrets.add(value[7:])

    def _script_engine(self):
        engines = self.api.view("script", "listEngines").get("listEngines", [])
        names = [entry.get("name", "") if isinstance(entry, dict) else str(entry) for entry in engines]
        engine = next((name for name in names if "graal" in name.lower()), None)
        if not engine:
            raise ZapError("ZAP 缺少 GraalJS 脚本引擎，无法将认证信息传入动态爬虫")
        return engine

    def transfer_session(self, page, headers):
        cookies = page.context.cookies([self.root, page.url])
        storage = page.evaluate("""() => ({local_storage: Object.fromEntries(Object.entries(localStorage)),
                                             session_storage: Object.fromEntries(Object.entries(sessionStorage))})""")
        # Replace the initial supplied session with any refreshed cookies/storage.
        for name in self.rules:
            self.api.action("replacer", "removeRule", description=name)
        for name in self.scripts:
            self.api.action("script", "remove", scriptName=name)
        self.rules.clear()
        self.scripts.clear()
        self.install_session(cookies, headers, storage)

    def install_session(self, cookies, headers, storage):
        self.secrets.update(cookie["value"] for cookie in cookies if cookie["value"])
        # More specific cookie paths override the general root rule.
        for path in sorted({cookie["path"] for cookie in cookies}, key=len):
            applicable = [cookie for cookie in cookies if path.startswith(cookie["path"].rstrip("/") + "/") or path == cookie["path"]]
            value = "; ".join(f"{cookie['name']}={cookie['value']}" for cookie in sorted(applicable, key=lambda cookie: -len(cookie["path"])))
            prefix = self.root.rstrip("/") + path
            pattern = "(?i)" + re.escape(prefix.rstrip("/")) + r"(?:[/?].*)?$"
            self._header("Cookie", value, pattern)
        for name, value in headers.items():
            self._header(name, value)
        self.secrets.update(value for values in storage.values() for value in values.values() if value)
        bootstrap = self.root + ".autotest-zap-session-" + uuid.uuid4().hex
        self.api.action("context", "excludeFromContext", contextName=self.name, regex=re.escape(bootstrap))
        self.api.action("script", "setGlobalVar", varKey="autotest.session", varValue=json.dumps({
            **storage, "cookies": cookies, "bootstrap": bootstrap, "origin": self.root.rstrip("/")}, ensure_ascii=False))
        engine = self._script_engine()
        for filename, script_type in (("session-bootstrap.js", "proxy"), ("browser-session.js", "selenium")):
            name = f"{self.name}-{script_type}"
            self.api.action("script", "load", scriptName=name, scriptType=script_type, scriptEngine=engine,
                            fileName=settings.security_zap_script_dir.rstrip("/") + "/" + filename)
            self.scripts.append(name)
            self.api.action("script", "enable", scriptName=name)

    def _policy(self):
        self.api.action("ascan", "addScanPolicy", scanPolicyName=self.name, alertThreshold="MEDIUM", attackStrength="MEDIUM")
        self.api.action("ascan", "enableAllScanners", scanPolicyName=self.name)
        self.api.action("ascan", "setOptionHandleAntiCSRFTokens", Boolean="true")

    def _wait(self, component, scan_id, deadline, stage, status_action="status", complete="100"):
        last_collect = time.monotonic()
        while True:
            status = self.api.view(component, status_action, **({"scanId": scan_id} if scan_id is not None else {}))
            value = str(next(iter(status.values())))
            stage["progress"] = int(value) if value.isdigit() else 0
            if time.monotonic() - last_collect > 10:
                self.collect()
                last_collect = time.monotonic()
            self.heartbeat(progress=f"{stage['label']} · {value if value.isdigit() else '执行中'}{'%' if value.isdigit() else ''}",
                           result=self.report())
            if value.lower() == complete:
                break
            if time.monotonic() >= deadline:
                raise ZapError("达到全站扫描时间上限，结果为部分覆盖，请增加扫描时限后重试")
            time.sleep(2)

    def run(self, page, headers):
        self.transfer_session(page, headers)
        deadline = time.monotonic() + settings.security_scan_timeout_seconds
        self._policy()
        for name, label in (("spider", "全站链接爬取"), ("dynamic", "浏览器动态爬取"), ("active", "主动漏洞扫描"), ("passive", "被动扫描收尾")):
            stage = {"key": name, "label": label, "status": "running", "progress": 0}
            self.stages.append(stage)
            self.heartbeat(progress=label, result=self.report())
            try:
                if self.verification_urls:
                    with httpx.Client(proxy=settings.security_zap_url, verify=False, timeout=20, trust_env=False) as client:
                        for url in self.verification_urls:
                            check = client.get(url)
                            if check.status_code in {401, 403}:
                                raise ZapError("认证验证接口返回未授权，鉴权 Header 可能已失效，请更新后重新扫描")
                if name == "spider":
                    for option in ("MaxDepth", "MaxChildren", "MaxDuration"):
                        self.api.action("spider", "setOption" + option, Integer="0")
                    # Start from the origin root and seed the authenticated landing page too.
                    self.api.action("core", "accessUrl", url=self.root, followRedirects="true")
                    self.api.action("core", "accessUrl", url=page.url, followRedirects="true")
                    scan_id = self.api.action("spider", "scan", url=self.root, recurse="true", contextName=self.name, subtreeOnly="false")["scan"]
                    self._wait("spider", scan_id, deadline, stage)
                elif name == "dynamic":
                    self.api.action("script", "setGlobalVar", varKey="autotest.browser.ready", varValue="pending")
                    # Modern ZAP installs use Client Spider; older stable builds retain AJAX Spider.
                    try:
                        data = self.api.action("clientSpider", "scan", browser="firefox-headless", url=page.url,
                            contextName=self.name, subtreeOnly="false", maxCrawlDepth="0", numberOfBrowsers="1", scopeCheck="STRICT")
                    except ZapError as exc:
                        if not any(code in str(exc).lower() for code in ("does_not_exist", "bad_action", "bad_other")):
                            raise
                        data = None
                    if data is not None:
                        self.client_spider_id = str(next(iter(data.values())))
                        self.api.action("script", "setGlobalVar", varKey="autotest.client.id", varValue=self.client_spider_id)
                        self._wait("clientSpider", self.client_spider_id, deadline, stage)
                    else:
                        self.api.action("ajaxSpider", "setOptionBrowserId", String="firefox-headless")
                        for option in ("MaxCrawlDepth", "MaxCrawlStates", "MaxDuration"):
                            self.api.action("ajaxSpider", "setOption" + option, Integer="0")
                        self.api.action("ajaxSpider", "scan", url=page.url, contextName=self.name, inScope="true", subtreeOnly="false")
                        self._wait("ajaxSpider", None, deadline, stage, complete="stopped")
                    ready = self.api.view("script", "globalVar", varKey="autotest.browser.ready")
                    if str(next(iter(ready.values()))) != "ready":
                        raise ZapError("动态爬虫浏览器未成功启动或认证会话注入失败，动态页面未完整覆盖")
                    scripts = self.api.view("script", "listScripts").get("listScripts", [])
                    if any(entry.get("name") in self.scripts and str(entry.get("error")).lower() == "true" for entry in scripts):
                        raise ZapError("动态爬虫认证脚本执行失败，动态页面未完整覆盖")
                elif name == "active":
                    scan_id = self.api.action("ascan", "scan", url=self.root, recurse="true", inScopeOnly="true",
                                              contextId=self.context_id, scanPolicyName=self.name)["scan"]
                    self._wait("ascan", scan_id, deadline, stage)
                else:
                    self._wait("pscan", None, deadline, stage, status_action="recordsToScan", complete="0")
                stage.update(status="completed", progress=100)
            except ZapError as exc:
                stage.update(status="failed", error=str(exc))
                self.failures.append(str(exc))
                if time.monotonic() >= deadline:
                    break
            except httpx.HTTPError:
                stage.update(status="failed", error="登录会话验证请求失败，请检查目标站点连接")
                self.failures.append(stage["error"])
            self.collect()
        self.collect()
        return self.report()

    def clean_text(self, value, limit=6000, *, markup=True):
        text = html.unescape(str(value or ""))
        if markup:
            text = re.sub(r"<[^>]+>", " ", text)
        for secret in sorted(self.secrets, key=len, reverse=True):
            if len(secret) >= 4:
                text = text.replace(secret, "[已隐藏]")
        return re.sub(r"(?i)((?:token|password|secret|authorization|session|api[-_]?key)[\w-]*\s*[:=]\s*)[^\s&<>]+", r"\1[已隐藏]", text)[:limit]

    def safe_url(self, value):
        for secret in sorted(self.secrets, key=len, reverse=True):
            if len(secret) >= 4:
                value = value.replace(secret, "[已隐藏]")
        if origin(value) == origin(self.root):
            parsed, display = urlsplit(value), urlsplit(self.display_root)
            value = urlunsplit(parsed._replace(scheme=display.scheme, netloc=display.netloc))
        return public_url(value)

    def collect(self):
        raw_urls = self.api.view("core", "urls", baseurl=self.root).get("urls", [])
        self.urls = sorted({self.safe_url(url) for url in raw_urls if origin(url) == origin(self.root) and not re.search(self.exclude, url) and ".autotest-zap-session-" not in url})
        self.findings = []
        start = 0
        while True:
            alerts = self.api.view("core", "alerts", baseurl=self.root, start=str(start), count="500").get("alerts", [])
            for alert in alerts:
                if origin(alert.get("url", "")) != origin(self.root):
                    continue
                level = {"0": "info", "1": "low", "2": "medium", "3": "high"}.get(str(alert.get("riskcode")),
                    {"informational": "info", "low": "low", "medium": "medium", "high": "high"}.get(str(alert.get("risk", "")).lower(), "info"))
                self.findings.append({"id": len(self.findings) + 1, "rule": "zap-" + str(alert.get("pluginId", "")),
                    "severity": level, "title": self.clean_text(alert.get("alert")), "url": self.safe_url(alert.get("url", "")),
                    "evidence": self.clean_text(alert.get("evidence"), markup=False) or "ZAP 已报告该风险，参见描述与参数。",
                    "suggestion": self.clean_text(alert.get("solution")), "description": self.clean_text(alert.get("description")),
                    "parameter": self.clean_text(alert.get("param")), "method": alert.get("method", ""),
                    "confidence": alert.get("confidence", ""), "cwe_id": alert.get("cweid", ""),
                    "reference": self.clean_text(alert.get("reference"))})
            start += len(alerts)
            if len(alerts) < 500:
                break
        self.message_count = int(self.api.view("core", "numberOfMessages", baseurl=self.root).get("numberOfMessages", 0))

    def report(self):
        findings = getattr(self, "findings", [])
        return {"engine": "OWASP ZAP", "engine_version": self.version, "scope": self.display_root,
            "auth_method": getattr(self, "auth_method", ""),
            "stages": self.stages, "findings": sorted(findings, key=lambda item: LEVELS.index(item["severity"])),
            "counts": {level: sum(item["severity"] == level for item in findings) for level in LEVELS},
            "pages": getattr(self, "urls", []), "response_count": getattr(self, "message_count", 0),
            "coverage": ["全站链接爬取（不限页面数与深度）", "浏览器动态爬取", "ZAP 被动扫描", "ZAP 全部已安装主动扫描规则"],
            "limitations": ["范围为目标网址的整个源站，包括所有可发现路径、页面及接口；外部域名不在此次范围内，退出登录地址会跳过。",
                "主动扫描会发送攻击测试请求，可能修改数据。单账号扫描无法保证覆盖越权、多角色、业务逻辑或爬虫无法到达的隐藏入口。",
                f"全站扫描时限为 {settings.security_scan_timeout_seconds // 60} 分钟；超时或任一阶段失败会标记未完成并保留部分结果。",
                "认证信息过期后需更新鉴权 Header 并重新提交；扫描结果和风险等级来自 ZAP，需要结合证据复核。"],
            "warnings": list(dict.fromkeys(self.warnings + self.failures)), "partial": bool(self.failures)}

    def close(self):
        # Best effort on each endpoint: a missing legacy crawler must not skip cleanup.
        calls = [("spider", "stopAllScans", {}), ("ascan", "stopAllScans", {}), ("ajaxSpider", "stop", {})]
        if self.client_spider_id is not None:
            calls.append(("clientSpider", "stop", {"scanId": self.client_spider_id}))
        calls += [("replacer", "removeRule", {"description": name}) for name in self.rules]
        calls += [("script", "remove", {"scriptName": name}) for name in self.scripts]
        calls += [("script", "setGlobalVar", {"varKey": "autotest.session", "varValue": ""}),
                  ("script", "setGlobalVar", {"varKey": "autotest.browser.ready", "varValue": ""}),
                  ("script", "setGlobalVar", {"varKey": "autotest.client.id", "varValue": ""}),
                  ("script", "setGlobalVar", {"varKey": "autotest.client.reset", "varValue": ""}),
                  ("ascan", "removeScanPolicy", {"scanPolicyName": self.name}),
                  ("core", "newSession", {"overwrite": "true"})]
        for component, action, params in calls:
            if not getattr(self.heartbeat, "refresh", lambda: True)():
                return
            try: self.api.action(component, action, **params)
            except ZapError: pass
        if getattr(self.heartbeat, "refresh", lambda: True)():
            try: self._reset_client_map()
            except ZapError: pass
