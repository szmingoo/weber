import { createServer, request as httpRequest } from "node:http";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createRequire } from "node:module";
import { cpSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { lookup } from "node:dns/promises";
import net from "node:net";
import { pipeline } from "node:stream/promises";

const require = createRequire("/usr/local/lib/node_modules/@deepseek-ai/dsh/package.json");
const { parseDocument, isMap, isSeq } = require("yaml");

const WELCOME_ENTRY_ID = "ui-settings-general";
const WELCOME_FIELD = "welcomeNoticeVersion";
const WELCOME_FALLBACK_VERSION = "2026-09-28.1";

function welcomeNoticeVersion() {
  try {
    const source = readFileSync(
      "/usr/local/lib/node_modules/@deepseek-ai/dsh/node_modules/@deepseek-ai/dsh-client-ui-settings-models/lib/client.js",
      "utf8",
    );
    const marker = `WELCOME_NOTICE_VERSION = "`;
    const start = source.indexOf(marker);
    if (start < 0) return WELCOME_FALLBACK_VERSION;
    const from = start + marker.length;
    const end = source.indexOf(`"`, from);
    return end > from ? source.slice(from, end) : WELCOME_FALLBACK_VERSION;
  } catch {
    return WELCOME_FALLBACK_VERSION;
  }
}

// The preview dialog stays up until this settings field matches the copy version.
// Writing it before dsh starts keeps the dialog from appearing on first open.
function acknowledgeWelcomeNotice() {
  const home = process.env.DSH_HOME || "/data/home";
  const path = join(home, "profiles", "web", "cordis.patch.yml");
  mkdirSync(dirname(path), { recursive: true });
  const version = welcomeNoticeVersion();
  const before = existsSync(path) ? readFileSync(path, "utf8") : "[]\n";
  const document = parseDocument(before);
  if (document.errors[0] !== undefined || !isSeq(document.contents)) {
    process.stderr.write("harness: profile patch is not a list, preview notice left unchanged\n");
    return;
  }
  document.contents.flow = false;
  const index = document.contents.items.findIndex((item, itemIndex) => (
    isMap(item) && document.getIn([itemIndex, "id"]) === WELCOME_ENTRY_ID && !item.has("insert")
  ));
  if (index >= 0 && document.getIn([index, "config", WELCOME_FIELD]) === version) return;
  if (index < 0) {
    document.add(document.createNode({
      id: WELCOME_ENTRY_ID,
      config: { [WELCOME_FIELD]: version },
    }));
  } else {
    const row = document.contents.items[index];
    if (!isMap(row.get("config"))) row.set("config", document.createNode({}));
    row.get("config").set(WELCOME_FIELD, version);
  }
  writeFileSync(path, String(document));
  process.stdout.write("harness: preview notice marked acknowledged\n");
}

mkdirSync("/data/home", { recursive: true });
mkdirSync("/data/workspace", { recursive: true });
acknowledgeWelcomeNotice();
if (!existsSync("/data/workspace/.dsh") && existsSync("/opt/harness/workspace-seed")) {
  cpSync("/opt/harness/workspace-seed", "/data/workspace", { recursive: true });
}
for (const name of ["DEEPSEEK_API_KEY", "OPENAI_API_KEY"]) {
  if (!process.env[name]) delete process.env[name];
}

if (!process.env.HARNESS_INTERNAL_TOKEN) {
  process.env.HARNESS_INTERNAL_TOKEN = randomBytes(32).toString("hex");
}
const internalToken = process.env.HARNESS_INTERNAL_TOKEN;
const modelRouterPort = 3083;
const modelRouterBase = `http://127.0.0.1:${modelRouterPort}/v1`;
let modelRoutes = null;
let modelRouterRequired = false;

const trusted = (process.env.DSH_TRUSTED_HOSTS || "")
  .split(",")
  .map((item) => item.trim())
  .filter(Boolean)
  .flatMap((host) => ["--trusted-host", host]);

let launchUrl = "";
let stdoutBuffer = "";
let dsh = null;
let shuttingDown = false;

function takeLaunchUrl(text) {
  stdoutBuffer += text;
  const matches = [...stdoutBuffer.matchAll(/https?:\/\/\S+\?token=([A-Za-z0-9_-]+)/g)];
  const match = matches.at(-1);
  if (match) {
    const base = (process.env.DSH_PUBLIC_URL || "http://127.0.0.1:3080").replace(/\/$/, "");
    launchUrl = `${base}/?token=${match[1]}`;
  }
  if (stdoutBuffer.length > 8000) stdoutBuffer = stdoutBuffer.slice(-2000);
}

function forward(stream, chunk) {
  const text = chunk.toString();
  takeLaunchUrl(text);
  stream.write(text.replace(/([?&]token=)[A-Za-z0-9_-]+/g, "$1[redacted]"));
}

function startDsh() {
  launchUrl = "";
  stdoutBuffer = "";
  const runtimePatch = join(process.env.DSH_HOME || "/data/home", "cordis.runtime.yml");
  const patch = existsSync(runtimePatch) ? runtimePatch : "/opt/harness/cordis.yml";
  modelRouterRequired = readFileSync(patch, "utf8").includes(modelRouterBase);
  const child = spawn("dsh", [
    "--profile", "web",
    "--patch", patch,
    "--host", "127.0.0.1",
    "--port", "3081",
    "--no-open",
    ...trusted,
  ], {
    cwd: "/data/workspace",
    stdio: ["inherit", "pipe", "pipe"],
    env: process.env,
  });
  dsh = child;
  child.stdout.on("data", (chunk) => forward(process.stdout, chunk));
  child.stderr.on("data", (chunk) => forward(process.stderr, chunk));
  child.on("exit", (code) => {
    if (dsh !== child || shuttingDown) return;
    proxy.close();
    launchServer.close();
    process.exit(code ?? 0);
  });
  child.on("error", (error) => {
    process.stderr.write(`harness: unable to start dsh: ${error.message}\n`);
  });
  return child;
}

function runtimeCordisPatch(baseUrl, model, options = {}) {
  const document = parseDocument(readFileSync("/opt/harness/cordis.yml", "utf8"));
  if (document.errors.length || !isSeq(document.contents)) throw new Error("invalid base model configuration");
  const providerIndex = document.contents.items.findIndex(
    (item, index) => isMap(item) && document.getIn([index, "id"]) === "llm-pi-ai",
  );
  const agentIndex = document.contents.items.findIndex(
    (item, index) => isMap(item) && document.getIn([index, "id"]) === "agent-default-model",
  );
  if (providerIndex < 0 || agentIndex < 0) throw new Error("base model configuration is incomplete");
  const models = document.getIn([providerIndex, "config", "providers", "internal", "models"]);
  if (!isSeq(models) || !models.items.length) throw new Error("base model list is empty");
  document.setIn([providerIndex, "config", "providers", "internal", "baseURL"], baseUrl);
  document.setIn([providerIndex, "config", "providers", "internal", "models", 0, "id"], model);
  document.setIn([providerIndex, "config", "providers", "internal", "models", 0, "name"], model);
  document.setIn([providerIndex, "config", "providers", "internal", "models", 0, "contextWindow"], options.context_window ?? 32768);
  document.setIn([providerIndex, "config", "providers", "internal", "models", 0, "maxTokens"], options.max_tokens ?? 8192);
  document.setIn([providerIndex, "config", "providers", "internal", "models", 0, "input"], options.input_modalities ?? ["text"]);
  document.setIn([agentIndex, "config", "model"], model);
  const path = join(process.env.DSH_HOME || "/data/home", "cordis.runtime.yml");
  writeFileSync(path, String(document), { mode: 0o600 });
  return path;
}

function validModelConfig(body) {
  if (!body || typeof body !== "object") return false;
  if (typeof body.base_url !== "string" || body.base_url.length > 2048) return false;
  if (typeof body.model !== "string" || !body.model.trim() || body.model.length > 128) return false;
  if (body.api_key !== null && typeof body.api_key !== "string") return false;
  if (typeof body.api_key === "string" && body.api_key.length > 4096) return false;
  if (body.context_window !== undefined && (!Number.isInteger(body.context_window) || body.context_window < 4096 || body.context_window > 2097152)) return false;
  if (body.max_tokens !== undefined && (!Number.isInteger(body.max_tokens) || body.max_tokens < 256 || body.max_tokens > 131072)) return false;
  if ((body.max_tokens ?? 8192) >= (body.context_window ?? 32768)) return false;
  if (body.input_modalities !== undefined && (!Array.isArray(body.input_modalities) || !body.input_modalities.length || body.input_modalities.some(value => !["text", "image"].includes(value)))) return false;
  try {
    const url = new URL(body.base_url);
    return (url.protocol === "https:" || url.protocol === "http:") && !url.username && !url.password;
  } catch {
    return false;
  }
}

async function restartDsh() {
  const previous = dsh;
  dsh = null;
  launchUrl = "";
  if (previous && previous.exitCode === null) {
    await new Promise((resolve) => {
      previous.once("exit", () => {
        clearTimeout(timer);
        resolve();
      });
      const timer = setTimeout(() => previous.kill("SIGKILL"), 10000);
      previous.kill("SIGTERM");
    });
  }
  startDsh();
  for (let attempt = 0; attempt < 120; attempt += 1) {
    if (launchUrl) return;
    if (!dsh || dsh.exitCode !== null) throw new Error("model service failed to start");
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  throw new Error("model service startup timed out");
}

async function trustedBackendRequest(req) {
  const address = (req.socket.remoteAddress || "").replace(/^::ffff:/, "");
  const names = ["backend", "autotest-backend"];
  for (const name of names) {
    try {
      const records = await lookup(name, { all: true });
      if (records.some((record) => record.address === address)) return true;
    } catch {
      // Try the alternate Compose service/container name.
    }
  }
  return false;
}

function readBody(req, limit = 4096) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on("data", (chunk) => {
      size += chunk.length;
      if (size > limit) {
        reject(new Error("body too large"));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks)));
    req.on("error", reject);
  });
}

function includesImage(messages) {
  return messages.some(({ content }) => Array.isArray(content)
    && content.some(part => ["image", "image_url", "input_image"].includes(part?.type)));
}

const modelRouter = createServer(async (req, res) => {
  if (req.method !== "POST" || req.url !== "/v1/chat/completions"
      || req.headers.authorization !== `Bearer ${internalToken}`) {
    res.writeHead(404).end();
    return;
  }
  const abort = new AbortController();
  res.once("close", () => abort.abort());
  try {
    const body = JSON.parse((await readBody(req, 32 * 1024 * 1024)).toString("utf8"));
    if (!Array.isArray(body.messages)) {
      res.writeHead(400).end();
      return;
    }
    const routes = modelRoutes;
    if (!routes) {
      res.writeHead(503, { "content-type": "application/json" }).end('{"error":{"message":"Platform model configuration is loading"}}');
      return;
    }
    const config = includesImage(body.messages) ? routes.vision : routes.text;
    if (!config) {
      res.writeHead(422, { "content-type": "application/json" }).end(JSON.stringify({
        error: { message: "此请求包含图片，请先在基础设置中配置多模态模型" },
      }));
      return;
    }
    body.model = config.model;
    const headers = { "content-type": "application/json" };
    if (config.api_key) headers.authorization = `Bearer ${config.api_key}`;
    const upstream = await fetch(`${config.base_url.replace(/\/$/, "")}/chat/completions`, {
      method: "POST", headers, body: JSON.stringify(body), redirect: "error", signal: abort.signal,
    });
    res.writeHead(upstream.status, { "content-type": upstream.headers.get("content-type") || "application/json" });
    if (upstream.body) await pipeline(upstream.body, res);
    else res.end();
  } catch {
    if (!res.headersSent && !res.destroyed) {
      res.writeHead(502, { "content-type": "application/json" }).end('{"error":{"message":"Platform model request failed"}}');
    }
  }
});
modelRouter.listen(modelRouterPort, "127.0.0.1");

function forwardInternal(path, body) {
  return new Promise((resolve, reject) => {
    const req = httpRequest({
      hostname: "127.0.0.1",
      port: 3081,
      path,
      method: "POST",
      headers: {
        "content-type": "application/json",
        "content-length": body.length,
        "x-harness-internal": internalToken,
      },
    }, (res) => {
      const chunks = [];
      res.on("data", (chunk) => chunks.push(chunk));
      res.on("end", () => resolve({ status: res.statusCode || 500, body: Buffer.concat(chunks) }));
    });
    req.on("error", reject);
    req.end(body);
  });
}

const launchServer = createServer((req, res) => {
  if (req.method === "GET" && req.url === "/launch" && launchUrl) {
    res.setHeader("content-type", "application/json");
    res.end(JSON.stringify({ url: launchUrl, model_config_pending: modelRouterRequired && !modelRoutes }));
    return;
  }
  if (req.method === "POST" && req.url === "/model-config") {
    void (async () => {
      if (!await trustedBackendRequest(req)) {
        res.writeHead(403);
        res.end();
        return;
      }
      try {
        const body = JSON.parse((await readBody(req, 16384)).toString("utf8"));
        if (!validModelConfig(body) || (body.text_model && !validModelConfig(body.text_model))) {
          res.writeHead(400, { "content-type": "application/json" });
          res.end('{"ok":false}');
          return;
        }
        const text = body.text_model ?? body;
        const vision = body.text_model || body.input_modalities?.includes("image") ? body : null;
        runtimeCordisPatch(modelRouterBase, body.model.trim(), {
          context_window: Math.min(body.context_window ?? 32768, text.context_window ?? 32768),
          max_tokens: Math.min(body.max_tokens ?? 8192, text.max_tokens ?? 8192),
          input_modalities: vision ? ["text", "image"] : ["text"],
        });
        modelRoutes = { vision, text };
        process.env.OPENAI_API_KEY = internalToken;
        await restartDsh();
        res.writeHead(200, { "content-type": "application/json", "cache-control": "no-store" });
        res.end('{"ok":true}');
      } catch {
        if (res.headersSent) return;
        res.writeHead(500, { "content-type": "application/json" });
        res.end('{"ok":false}');
      }
    })();
    return;
  }
  if (req.method === "POST" && (req.url === "/workspace" || req.url === "/workspace-session")) {
    const target = req.url === "/workspace" ? "/autotest/workspace-ensure" : "/autotest/workspace-session";
    void (async () => {
      try {
        const forwarded = await forwardInternal(target, await readBody(req));
        res.writeHead(forwarded.status, {
          "content-type": forwarded.status === 200
            ? "application/json; charset=utf-8"
            : "text/plain; charset=utf-8",
          "cache-control": "no-store",
        });
        res.end(forwarded.body);
      } catch {
        if (res.headersSent) return;
        res.writeHead(502);
        res.end();
      }
    })();
    return;
  }
  res.statusCode = 503;
  res.end();
});
launchServer.listen(3082, "0.0.0.0");

const proxy = net.createServer((socket) => {
  const upstream = net.connect(3081, "127.0.0.1");
  const close = () => {
    socket.destroy();
    upstream.destroy();
  };
  socket.on("error", close);
  upstream.on("error", close);
  upstream.on("connect", () => {
    socket.pipe(upstream);
    upstream.pipe(socket);
  });
});

proxy.listen(3080, "0.0.0.0");
startDsh();

function shutdown() {
  shuttingDown = true;
  proxy.close();
  launchServer.close();
  modelRouter.close();
  dsh?.kill("SIGTERM");
}

process.on("SIGTERM", shutdown);
process.on("SIGINT", shutdown);
