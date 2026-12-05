import { readFileSync } from "node:fs";

const t = readFileSync(
  "/usr/local/lib/node_modules/@deepseek-ai/dsh/node_modules/@deepseek-ai/dsh-attachment-local/lib/index.js",
  "utf8",
);
const i = t.indexOf("mediaTypes");
console.log(t.slice(i, i + 800));
const j = t.indexOf("IMAGE_MEDIA");
console.log("\nIMAGE_MEDIA", j);
const k = t.indexOf("image/png");
console.log("png", k);
console.log(t.slice(Math.max(0, k - 200), k + 400));
