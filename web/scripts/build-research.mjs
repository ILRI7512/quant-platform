// Build one portable, fully offline HTML document. Only the generated fixture
// can enter the bundle. Imported files are read locally by the browser.
import { execFileSync } from "node:child_process";
import { mkdir, writeFile } from "node:fs/promises";
import { URL, fileURLToPath } from "node:url";
import { build } from "vite";

const src = fileURLToPath(new URL("../../python/quant_runtime/src/", import.meta.url));
const bundle = execFileSync(process.env.PYTHON || "python",
  ["-B", "-m", "quant_runtime.experiment"], {
    cwd: src, env: { ...process.env, PYTHONPATH: src, QUANT_DATA_ROOT: "" },
    encoding: "utf8", maxBuffer: 24 * 1024 * 1024,
  }).trim();
const { snapshot, study } = JSON.parse(bundle);
if (JSON.parse(snapshot.payload).kind !== "demo" || snapshot.sha256 !== study.sha256) {
  throw Error("Expected matching synthetic fixture");
}
const demo = JSON.stringify(snapshot);

const built = await build({
  configFile: false,
  esbuild: { jsx: "automatic" },
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
  build: {
    write: false,
    lib: { entry: "src/research/main.tsx", formats: ["iife"], name: "Research" },
  },
});
const output = (Array.isArray(built) ? built[0] : built).output;
const script = output.find(f => f.type === "chunk").code;
const style = output.find(f => f.type === "asset" && f.fileName.endsWith(".css")).source;
const page = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>XAUUSDm · 离线预测研究 | Quant Platform</title>
<style>${style}</style></head><body><div id="root"></div>
<script id="sample" type="application/json">${demo.replaceAll("<", "\\u003c")}</script>
<script id="study" type="application/json">${JSON.stringify(study).replaceAll("<","\\u003c")}</script>
<script>${script.replace(/<\/script/gi, "<\\/script")}</script></body></html>`;
await mkdir("dist", { recursive: true });
await writeFile("dist/XAUUSDm.html", page);
console.log("Offline workbench ready: web/dist/XAUUSDm.html");
