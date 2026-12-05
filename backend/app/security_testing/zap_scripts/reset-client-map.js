// ZAP 2.17 clears this map through its GUI panel on newSession. In daemon
// mode the panel is absent, so visited SPA routes can survive into another
// user's scan. Clear the pinned add-on's map explicitly while holding the lease.
var Control = Java.type("org.parosproxy.paros.control.Control");
var ext = Control.getSingleton().getExtensionLoader().getExtension("ExtensionClientIntegration");
if (ext !== null) {
    var field = ext.getClass().getDeclaredField("clientTree");
    field.setAccessible(true);
    field.get(ext).clear();
}
Java.type("org.zaproxy.zap.extension.script.ScriptVars").setGlobalVar("autotest.client.reset", "ready");
