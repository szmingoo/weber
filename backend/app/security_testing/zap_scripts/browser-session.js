function browserLaunched(utils) {
    var raw = Java.type("org.zaproxy.zap.extension.script.ScriptVars").getGlobalVar("autotest.session");
    if (!raw) return;
    var cfg = JSON.parse(raw);
    var driver = utils.getWebDriver();
    driver.get(cfg.bootstrap);
    var CookieBuilder = Java.type("org.openqa.selenium.Cookie$Builder");
    var DateType = Java.type("java.util.Date");
    for (var cookie of (cfg.cookies || [])) {
        var builder = new CookieBuilder(cookie.name, cookie.value)
            .path(cookie.path || "/").isSecure(Boolean(cookie.secure)).isHttpOnly(Boolean(cookie.httpOnly));
        if (cookie.expires > 0) builder.expiresOn(new DateType(Math.floor(cookie.expires * 1000)));
        driver.manage().addCookie(builder.build());
    }
    if (driver.manage().getCookies().size() < (cfg.cookies || []).length) {
        throw new Error("Browser session cookies were not installed");
    }
    driver.executeScript("const c=JSON.parse(arguments[0]); for(const [k,v] of Object.entries(c.local_storage)) localStorage.setItem(k,v); for(const [k,v] of Object.entries(c.session_storage)) sessionStorage.setItem(k,v);", raw);
    Java.type("org.zaproxy.zap.extension.script.ScriptVars").setGlobalVar("autotest.browser.ready", "ready");
}
