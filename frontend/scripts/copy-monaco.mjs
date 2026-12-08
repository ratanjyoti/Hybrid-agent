// Copy Monaco's AMD build into public/monaco/vs so the editor loads from this app, not a CDN (plan 7.10).
import { cpSync, existsSync, readFileSync, writeFileSync } from "node:fs";

const src = "node_modules/monaco-editor/min/vs";
const dest = "public/monaco/vs";
const version = JSON.parse(readFileSync("node_modules/monaco-editor/package.json", "utf8")).version;
const stamp = "public/monaco/.version";
if (existsSync(stamp) && readFileSync(stamp, "utf8") === version) process.exit(0);
cpSync(src, dest, { recursive: true });
writeFileSync(stamp, version);
console.log(`monaco ${version} copied to ${dest}`);
