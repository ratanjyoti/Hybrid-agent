// @vitest-environment node
import { writeFileSync } from "node:fs";
import { inflateRawSync } from "node:zlib";

import { describe, expect, it } from "vitest";

import { crc32, keepPath, makeZip, zipFolder } from "@/lib/zip";

/** A small zip reader for the test: central directory, then each entry's data (stored or deflated). */
function readZip(buf: Uint8Array): Map<string, Uint8Array> {
  const v = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  const eocd = buf.length - 22;
  expect(v.getUint32(eocd, true)).toBe(0x06054b50);
  const count = v.getUint16(eocd + 10, true);
  let p = v.getUint32(eocd + 16, true);
  const out = new Map<string, Uint8Array>();
  for (let i = 0; i < count; i++) {
    expect(v.getUint32(p, true)).toBe(0x02014b50);
    const method = v.getUint16(p + 10, true);
    const crc = v.getUint32(p + 16, true);
    const csize = v.getUint32(p + 20, true);
    const usize = v.getUint32(p + 24, true);
    const nlen = v.getUint16(p + 28, true);
    const local = v.getUint32(p + 42, true);
    const name = new TextDecoder().decode(buf.subarray(p + 46, p + 46 + nlen));
    expect(v.getUint32(local, true)).toBe(0x04034b50);
    const start = local + 30 + v.getUint16(local + 26, true) + v.getUint16(local + 28, true);
    const raw = buf.subarray(start, start + csize);
    const data = method === 8 ? new Uint8Array(inflateRawSync(raw)) : raw;
    expect(data.length).toBe(usize);
    expect(crc32(data)).toBe(crc);
    out.set(name, data);
    p += 46 + nlen;
  }
  return out;
}

describe("zip", () => {
  it("crc32 matches the known value", () => {
    expect(crc32(new TextEncoder().encode("123456789"))).toBe(0xcbf43926);
  });

  it("packs files that a zip reader gets back unchanged", async () => {
    const enc = new TextEncoder();
    const files = [
      { path: "app/main.py", data: enc.encode("print('hi')\n".repeat(200)) }, // compresses
      { path: "app/ünïcode name.txt", data: enc.encode("ok") }, // stored (tiny), UTF-8 name
      { path: "bin/data.bin", data: Uint8Array.from({ length: 300 }, (_, i) => (i * 7919) % 256) },
      { path: "empty.txt", data: new Uint8Array() },
    ];
    const blob = await makeZip(files);
    const buf = new Uint8Array(await blob.arrayBuffer());
    if (process.env.ZIP_OUT) writeFileSync(process.env.ZIP_OUT, buf);
    const back = readZip(buf);
    expect([...back.keys()]).toEqual(files.map((f) => f.path));
    for (const f of files) expect(Buffer.from(back.get(f.path)!).equals(Buffer.from(f.data))).toBe(true);
    expect(buf.length).toBeLessThan(1500); // 2.7 kB of input: the repeated text was deflated
  });

  it("leaves out skipped folders and secret files", () => {
    expect(keepPath("proj/src/a.ts")).toBe(true);
    expect(keepPath("proj/.env.example")).toBe(true);
    for (const p of ["proj/node_modules/x/index.js", "proj/.git/HEAD", "proj/.venv/bin/python", "proj/.env", "proj/.env.local", "proj/.DS_Store"]) {
      expect(keepPath(p)).toBe(false);
    }
  });

  it("zips a picked folder with paths inside it", async () => {
    const pick = (path: string, text: string) => Object.assign(new File([text], path.split("/").pop()!), { webkitRelativePath: path });
    const res = await zipFolder([pick("my-app/README.md", "# hi"), pick("my-app/node_modules/a.js", "x"), pick("my-app/.env", "SECRET=1")]);
    expect(res.name).toBe("my-app");
    expect(res.count).toBe(1);
    expect(res.skipped).toBe(2);
    const back = readZip(new Uint8Array(await res.blob.arrayBuffer()));
    expect([...back.keys()]).toEqual(["my-app/README.md"]);
  });
});
