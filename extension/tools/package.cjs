#!/usr/bin/env node
/*
 * Builds the store packages for the extension:
 *
 *   dist/forum-listener-<version>-chrome.zip    Chrome Web Store (and Edge Add-ons)
 *   dist/forum-listener-<version>-firefox.zip   addons.mozilla.org
 *
 * manifest.json works unpacked in both browsers: Chrome runs `background.service_worker` and
 * ignores `background.scripts`; Firefox does the opposite and reads `browser_specific_settings`.
 * Each package keeps only the keys its browser uses, so neither store's checks warn about the
 * other's. Tests, tools and Markdown files are left out. Entries are sorted and dated 1980-01-01,
 * so the same files always make the same zip.
 *
 * Usage: node extension/tools/package.cjs [--out DIR]     (default: dist/ in the repository)
 */
"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const zlib = require("node:zlib");

const EXT_DIR = path.resolve(__dirname, "..");
const DEFAULT_OUT = path.resolve(EXT_DIR, "..", "dist");
const SKIPPED_DIRS = new Set(["tests", "tools", "node_modules"]);

/** The extension's files, as sorted paths with forward slashes. */
function listFiles(dir = EXT_DIR, prefix = "") {
  const files = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name.startsWith(".")) continue;
    const rel = prefix + entry.name;
    if (entry.isDirectory()) {
      if (!(prefix === "" && SKIPPED_DIRS.has(entry.name))) files.push(...listFiles(path.join(dir, entry.name), rel + "/"));
    } else if (entry.isFile() && !entry.name.endsWith(".md")) {
      files.push(rel);
    }
  }
  return files.sort();
}

/** Chrome: the service worker only; no Firefox settings. */
function chromeManifest(manifest) {
  const m = structuredClone(manifest);
  delete m.browser_specific_settings;
  m.background = { service_worker: manifest.background.service_worker };
  return m;
}

/** Firefox: background scripts (an event page) only; no Chrome minimum version. */
function firefoxManifest(manifest) {
  const m = structuredClone(manifest);
  delete m.minimum_chrome_version;
  m.background = { scripts: manifest.background.scripts };
  return m;
}

const BROWSERS = { chrome: chromeManifest, firefox: firefoxManifest };

/** Every file the manifest names, so a package can't silently miss one. */
function referencedFiles(manifest) {
  const refs = new Set();
  const add = (value) => {
    if (typeof value === "string") refs.add(value);
    else if (Array.isArray(value)) value.forEach(add);
    else if (value && typeof value === "object") Object.values(value).forEach(add);
  };
  add(manifest.icons);
  if (manifest.action) add([manifest.action.default_popup, manifest.action.default_icon]);
  if (manifest.background) add([manifest.background.service_worker, manifest.background.scripts]);
  for (const script of manifest.content_scripts || []) add([script.js, script.css]);
  return [...refs].filter(Boolean).sort();
}

// ---------------------------------------------------------------------------------------------
// A minimal zip writer: deflate (or store, when that is smaller), UTF-8 names, no directories.
// ---------------------------------------------------------------------------------------------

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(data) {
  let c = 0xffffffff;
  for (const byte of data) c = CRC_TABLE[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

const DOS_DATE_1980 = (1 << 5) | 1; // 1980-01-01; the time field is 00:00:00
const UTF8_NAMES = 0x0800;

function zip(entries) {
  const parts = [];
  const central = [];
  let offset = 0;
  for (const { name, data } of entries) {
    const nameBytes = Buffer.from(name, "utf8");
    const deflated = zlib.deflateRawSync(data, { level: 9 });
    const method = deflated.length < data.length ? 8 : 0;
    const body = method === 8 ? deflated : data;
    const crc = crc32(data);

    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4); // version needed: 2.0
    local.writeUInt16LE(UTF8_NAMES, 6);
    local.writeUInt16LE(method, 8);
    local.writeUInt16LE(0, 10);
    local.writeUInt16LE(DOS_DATE_1980, 12);
    local.writeUInt32LE(crc, 14);
    local.writeUInt32LE(body.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(nameBytes.length, 26);
    local.writeUInt16LE(0, 28);
    parts.push(local, nameBytes, body);

    const header = Buffer.alloc(46);
    header.writeUInt32LE(0x02014b50, 0);
    header.writeUInt16LE(20, 4); // made by: 2.0
    header.writeUInt16LE(20, 6);
    header.writeUInt16LE(UTF8_NAMES, 8);
    header.writeUInt16LE(method, 10);
    header.writeUInt16LE(0, 12);
    header.writeUInt16LE(DOS_DATE_1980, 14);
    header.writeUInt32LE(crc, 16);
    header.writeUInt32LE(body.length, 20);
    header.writeUInt32LE(data.length, 24);
    header.writeUInt16LE(nameBytes.length, 28);
    header.writeUInt32LE(offset, 42); // extra, comment, disk and attributes stay 0
    central.push(header, nameBytes);

    offset += local.length + nameBytes.length + body.length;
  }
  const centralSize = central.reduce((sum, b) => sum + b.length, 0);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(entries.length, 8);
  end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(centralSize, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...parts, ...central, end]);
}

// ---------------------------------------------------------------------------------------------

function slug(name) {
  return String(name).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

/** Builds both packages into `outDir` and returns what it wrote. */
function build(outDir = DEFAULT_OUT, extDir = EXT_DIR) {
  const manifest = JSON.parse(fs.readFileSync(path.join(extDir, "manifest.json"), "utf8"));
  const files = listFiles(extDir).filter((f) => f !== "manifest.json");
  const missing = referencedFiles(manifest).filter((f) => !files.includes(f));
  if (missing.length) throw new Error("manifest.json names files that aren't in the package: " + missing.join(", "));

  fs.mkdirSync(outDir, { recursive: true });
  const written = [];
  for (const [browser, transform] of Object.entries(BROWSERS)) {
    const entries = [{ name: "manifest.json", data: Buffer.from(JSON.stringify(transform(manifest), null, 2) + "\n") }]
      .concat(files.map((f) => ({ name: f, data: fs.readFileSync(path.join(extDir, f)) })))
      .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
    const bytes = zip(entries);
    const file = path.join(outDir, `${slug(manifest.name)}-${manifest.version}-${browser}.zip`);
    fs.writeFileSync(file, bytes);
    written.push({ browser, file, size: bytes.length, files: entries.length, sha256: crypto.createHash("sha256").update(bytes).digest("hex") });
  }
  return written;
}

module.exports = { build, listFiles, chromeManifest, firefoxManifest, referencedFiles, zip, crc32 };

if (require.main === module) {
  const args = process.argv.slice(2);
  const outIndex = args.indexOf("--out");
  if ((outIndex !== -1 && !args[outIndex + 1]) || args.some((a, i) => a !== "--out" && i !== outIndex + 1)) {
    console.error("Usage: node extension/tools/package.cjs [--out DIR]");
    process.exit(2);
  }
  try {
    for (const p of build(outIndex === -1 ? DEFAULT_OUT : path.resolve(args[outIndex + 1]))) {
      console.log(`${p.browser.padEnd(8)} ${path.relative(process.cwd(), p.file)}  ${(p.size / 1024).toFixed(0)} KB, ${p.files} files`);
      console.log(`         sha256 ${p.sha256}`);
    }
  } catch (err) {
    console.error(err.message);
    process.exit(1);
  }
}
