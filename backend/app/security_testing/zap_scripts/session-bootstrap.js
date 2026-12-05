// Serve a synthetic same-origin document so the browser can receive its session
// before any application JavaScript runs. No credentials are written to disk.
function proxyRequest(msg) {
    var raw = Java.type("org.zaproxy.zap.extension.script.ScriptVars").getGlobalVar("autotest.session");
    if (!raw) return true;
    var cfg = JSON.parse(raw);
    if (String(msg.getRequestHeader().getURI()) === cfg.bootstrap) {
        msg.getResponseHeader().setMessage("HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n\r\n");
        msg.setResponseBody("<!doctype html><title>Session bootstrap</title>");
        msg.getResponseHeader().setContentLength(msg.getResponseBody().length());
    }
    return true;
}
function proxyResponse(msg) { return true; }
