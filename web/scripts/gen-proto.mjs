#!/usr/bin/env node
// Regenerates the TypeScript protobuf bindings from `proto/`.
//
// Run from anywhere:
//
//     npm run gen:proto            # inside web/
//     node web/scripts/gen-proto.mjs
//
// Why protoc and not buf: the Rust build already vendors `protoc` through
// `crates/proto-gen`, and the Python stubs come from `grpc_tools.protoc`. One
// compiler for all three languages means one interpretation of the `.proto`
// files, which is the whole point of a single contract.
//
// `target=ts` is deliberate: it emits plain TypeScript classes with no
// companion `.d.ts`, so `tsc` type-checks the generated code exactly like
// hand-written code. The default `target=js+dts` would hide it behind
// declarations and let a stale `.js` sit next to a fresh `.d.ts`.

import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const WEB_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const REPO_ROOT = resolve(WEB_ROOT, "..");
const PROTO_ROOT = join(REPO_ROOT, "proto");
const OUT_DIR = join(WEB_ROOT, "src", "gen");

const PROTO_FILES = [
  "quant/v1/common.proto",
  "quant/v1/system.proto",
  "quant/v1/events.proto",
];

/** Finds the `protoc-gen-es` launcher that matches this platform. */
function pluginPath() {
  // On Windows npm installs `.cmd` shims; passing the extension-less path to
  // protoc fails with "%1 is not a valid Win32 application".
  const candidates =
    process.platform === "win32"
      ? ["protoc-gen-es.cmd", "protoc-gen-es.exe", "protoc-gen-es"]
      : ["protoc-gen-es"];

  const binDir = join(WEB_ROOT, "node_modules", ".bin");
  for (const name of candidates) {
    const candidate = join(binDir, name);
    if (existsSync(candidate)) {
      return candidate;
    }
  }
  throw new Error(
    `protoc-gen-es not found in ${binDir}. Run "npm install" in web/ first.`,
  );
}

/** Picks the protoc to drive the plugin with. */
function protocCommand(plugin) {
  // `grpc_tools` ships a protoc binary and is already required by the Python
  // stubs, so the repository needs no separate protoc install. Override with
  // QUANT_PROTOC when a system protoc is preferred.
  if (process.env.QUANT_PROTOC) {
    return { command: process.env.QUANT_PROTOC, prefix: [] };
  }
  return {
    command: process.env.QUANT_PYTHON ?? "python",
    prefix: ["-m", "grpc_tools.protoc"],
  };
}

function main() {
  if (!existsSync(PROTO_ROOT)) {
    throw new Error(`proto directory not found: ${PROTO_ROOT}`);
  }
  mkdirSync(OUT_DIR, { recursive: true });

  const plugin = pluginPath();
  const { command, prefix } = protocCommand(plugin);
  const args = [
    ...prefix,
    `--proto_path=${PROTO_ROOT}`,
    `--plugin=protoc-gen-es=${plugin}`,
    "--es_opt=target=ts",
    `--es_out=${OUT_DIR}`,
    ...PROTO_FILES,
  ];

  const printable = [command, ...args].join(" ");
  console.log(printable);

  execFileSync(command, args, { cwd: REPO_ROOT, stdio: "inherit" });

  const emitted = walk(OUT_DIR).filter((path) => path.endsWith("_pb.ts"));
  if (emitted.length === 0) {
    throw new Error(`no *_pb.ts produced in ${OUT_DIR}`);
  }
  for (const path of emitted) {
    console.log(`generated ${path.slice(WEB_ROOT.length + 1)}`);
  }
}

/** Lists files below `dir` recursively. */
function walk(dir) {
  const found = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) {
      found.push(...walk(path));
    } else {
      found.push(path);
    }
  }
  return found;
}

main();
