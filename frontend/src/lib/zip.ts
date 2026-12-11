/**
 * Pack a folder the user picked into a .zip in the browser (ADR 0020), so "Upload folder" can use the zip upload.
 *
 * Plain zip (no zip64): at most 65,535 files and 4 GB, far above the upload limit. Each file is compressed with the
 * browser's own deflate (CompressionStream "deflate-raw") when that makes it smaller, otherwise stored. Folders the
 * server skips anyway (.git, node_modules, virtual environments, caches) and secret files (.env) are left out.
 */

export const SKIP_DIRS = new Set([
  ".git",
  "node_modules",
  ".venv",
  "venv",
  "__pycache__",
  ".next",
  ".mypy_cache",
  ".pytest_cache",
  ".ruff_cache",
  ".tox",
  "__MACOSX",
]);
const MAX_FILES = 65_535;

export interface ZipInput {
  path: string;
  data: Uint8Array;
}

/** True when a picked file should go into the zip: not in a skipped folder, not a secret file. */
export function keepPath(path: string): boolean {
  const parts = path.split("/").filter(Boolean);
  if (parts.length === 0 || parts.some((p) => SKIP_DIRS.has(p))) return false;
  const name = parts[parts.length - 1];
  if (name === ".DS_Store" || name === "Thumbs.db") return false;
  if (name === ".env" || (name.startsWith(".env.") && !/^\.env\.(example|sample|template)$/.test(name))) return false;
  return true;
}

const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c >>> 0;
  }
  return t;
})();

export function crc32(data: Uint8Array): number {
  let c = 0xffffffff;
  for (let i = 0; i < data.length; i++) c = CRC_TABLE[(c ^ data[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

async function deflateRaw(data: Uint8Array): Promise<Uint8Array | null> {
  if (typeof CompressionStream === "undefined" || data.length < 64) return null;
  try {
    const stream = new Blob([data as BlobPart]).stream().pipeThrough(new CompressionStream("deflate-raw"));
    return new Uint8Array(await new Response(stream).arrayBuffer());
  } catch {
    return null;
  }
}

/** Build a zip from files; `path` uses forward slashes. */
export async function makeZip(files: ZipInput[]): Promise<Blob> {
  if (files.length > MAX_FILES) throw new Error(`The folder has more than ${MAX_FILES} files.`);
  const enc = new TextEncoder();
  const parts: BlobPart[] = [];
  const central: Uint8Array[] = [];
  let offset = 0;
  for (const f of files) {
    const name = enc.encode(f.path.replace(/^\/+/, ""));
    const crc = crc32(f.data);
    const packed = await deflateRaw(f.data);
    const useDeflate = packed !== null && packed.length < f.data.length;
    const body = useDeflate ? packed : f.data;
    const method = useDeflate ? 8 : 0;

    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true);
    local.setUint16(4, 20, true); // version needed
    local.setUint16(6, 0x0800, true); // UTF-8 names
    local.setUint16(8, method, true);
    local.setUint16(10, 0, true); // time 00:00
    local.setUint16(12, 0x21, true); // date 1980-01-01
    local.setUint32(14, crc, true);
    local.setUint32(18, body.length, true);
    local.setUint32(22, f.data.length, true);
    local.setUint16(26, name.length, true);
    local.setUint16(28, 0, true);
    parts.push(local.buffer, name as BlobPart, body as BlobPart);

    const cd = new DataView(new ArrayBuffer(46));
    cd.setUint32(0, 0x02014b50, true);
    cd.setUint16(4, 20, true); // made by
    cd.setUint16(6, 20, true); // needed
    cd.setUint16(8, 0x0800, true);
    cd.setUint16(10, method, true);
    cd.setUint16(12, 0, true);
    cd.setUint16(14, 0x21, true);
    cd.setUint32(16, crc, true);
    cd.setUint32(20, body.length, true);
    cd.setUint32(24, f.data.length, true);
    cd.setUint16(28, name.length, true);
    cd.setUint32(42, offset, true); // the rest (extra, comment, disk, attributes) stays 0
    const entry = new Uint8Array(46 + name.length);
    entry.set(new Uint8Array(cd.buffer), 0);
    entry.set(name, 46);
    central.push(entry);
    offset += 30 + name.length + body.length;
  }
  const cdSize = central.reduce((n, c) => n + c.length, 0);
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, files.length, true);
  end.setUint16(10, files.length, true);
  end.setUint32(12, cdSize, true);
  end.setUint32(16, offset, true);
  return new Blob([...parts, ...(central as BlobPart[]), end.buffer], { type: "application/zip" });
}

/** Zip the files of a picked folder (`<input webkitdirectory>`), keeping their paths inside the folder. */
export async function zipFolder(picked: File[]): Promise<{ blob: Blob; name: string; count: number; skipped: number }> {
  const kept = picked.filter((f) => keepPath(f.webkitRelativePath || f.name));
  const name = (picked[0]?.webkitRelativePath || "").split("/")[0] || "folder";
  const inputs: ZipInput[] = [];
  for (const f of kept) inputs.push({ path: f.webkitRelativePath || f.name, data: new Uint8Array(await f.arrayBuffer()) });
  return { blob: await makeZip(inputs), name, count: kept.length, skipped: picked.length - kept.length };
}
