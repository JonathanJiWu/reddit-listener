"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const zlib = require("node:zlib");
const Package = require("../tools/package.cjs");

const EXT_DIR = path.resolve(__dirname, "..");
const SOURCE = JSON.parse(fs.readFileSync(path.join(EXT_DIR, "manifest.json"), "utf8"));

/** Reads a zip back: name -> contents. Checks each entry's sizes and CRC on the way. */
function readZip(file) {
  const buf = fs.readFileSync(file);
  const end = buf.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  assert.ok(end >= 0, "end of central directory");
  const count = buf.readUInt16LE(end + 10);
  let p = buf.readUInt32LE(end + 16);
  const entries = new Map();
  for (let i = 0; i < count; i += 1) {
    assert.equal(buf.readUInt32LE(p), 0x02014b50);
    const method = buf.readUInt16LE(p + 10);
    const crc = buf.readUInt32LE(p + 16);
    const compressed = buf.readUInt32LE(p + 20);
    const size = buf.readUInt32LE(p + 24);
    const nameLength = buf.readUInt16LE(p + 28);
    const name = buf.toString("utf8", p + 46, p + 46 + nameLength);
    const local = buf.readUInt32LE(p + 42);
    assert.equal(buf.readUInt32LE(local), 0x04034b50, name);
    const start = local + 30 + buf.readUInt16LE(local + 26) + buf.readUInt16LE(local + 28);
    const body = buf.subarray(start, start + compressed);
    const data = method === 8 ? zlib.inflateRawSync(body) : Buffer.from(body);
    assert.equal(data.length, size, name);
    assert.equal(Package.crc32(data), crc, name);
    entries.set(name, data);
    p += 46 + nameLength + buf.readUInt16LE(p + 30) + buf.readUInt16LE(p + 32);
  }
  return entries;
}

const made = [];
test.after(() => {
  for (const dir of made) fs.rmSync(dir, { recursive: true, force: true });
});

function tempDir() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "listener-package-"));
  made.push(dir);
  return dir;
}

function buildPackages(extDir) {
  const written = Package.build(tempDir(), extDir);
  return Object.fromEntries(written.map((w) => [w.browser, Object.assign(w, { entries: readZip(w.file) })]));
}

const manifestOf = (pkg) => JSON.parse(pkg.entries.get("manifest.json").toString("utf8"));

test("the source manifest works unpacked in both Chrome and Firefox", () => {
  // Firefox runs the background as an event page: the same libraries background.js imports in
  // Chrome's service worker, then background.js itself.
  assert.equal(SOURCE.background.service_worker, "background.js");
  const imports = /importScripts\(([^)]*)\)/.exec(fs.readFileSync(path.join(EXT_DIR, "background.js"), "utf8"));
  const libs = [...imports[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(SOURCE.background.scripts, [...libs, "background.js"]);
  assert.ok(Number(SOURCE.minimum_chrome_version) >= 121, "older Chrome rejects background.scripts in Manifest V3");

  const gecko = SOURCE.browser_specific_settings.gecko;
  assert.match(gecko.id, /^[\w.-]+@[\w.-]+$/);
  assert.ok(Number.parseFloat(gecko.strict_min_version) >= 140, "Firefox shows its own data consent from 140");
  assert.deepEqual(gecko.data_collection_permissions, { required: ["websiteContent"] });
  // An empty gecko_android would list the add-on for Firefox for Android, where it's untested.
  assert.equal(SOURCE.browser_specific_settings.gecko_android, undefined);

  assert.ok(SOURCE.description.length <= 132, "the Chrome Web Store's limit");
  assert.doesNotMatch(SOURCE.name, /reddit/i, "the name stays clear of Reddit's trademark");
});

test("each store gets a package with only the manifest keys its browser uses", () => {
  const { chrome, firefox } = buildPackages();
  assert.equal(path.basename(chrome.file), `forum-listener-${SOURCE.version}-chrome.zip`);
  assert.equal(path.basename(firefox.file), `forum-listener-${SOURCE.version}-firefox.zip`);

  const c = manifestOf(chrome);
  assert.deepEqual(c.background, { service_worker: "background.js" });
  assert.equal(c.browser_specific_settings, undefined);
  assert.equal(c.minimum_chrome_version, SOURCE.minimum_chrome_version);

  const f = manifestOf(firefox);
  assert.deepEqual(f.background, { scripts: SOURCE.background.scripts });
  assert.deepEqual(f.browser_specific_settings, SOURCE.browser_specific_settings);
  assert.equal(f.minimum_chrome_version, undefined);

  // Everything else is the source manifest as it is.
  for (const m of [c, f]) {
    for (const key of ["name", "version", "description", "permissions", "host_permissions", "optional_host_permissions", "content_scripts", "action", "icons"]) {
      assert.deepEqual(m[key], SOURCE[key], key);
    }
  }
});

test("the packages hold the extension's files unchanged, without tests, tools or docs", () => {
  const { chrome, firefox } = buildPackages();
  const names = [...chrome.entries.keys()];
  assert.deepEqual(names, [...firefox.entries.keys()]);
  assert.deepEqual(names, [...names].sort());
  assert.ok(names.includes("background.js") && names.includes("lib/capture-core.js") && names.includes("icons/icon-128.png"));
  for (const name of names) {
    assert.doesNotMatch(name, /^(tests|tools)\/|\.md$|(^|\/)\./, name);
    if (name !== "manifest.json") assert.ok(chrome.entries.get(name).equals(fs.readFileSync(path.join(EXT_DIR, name))), name);
  }
  for (const ref of Package.referencedFiles(SOURCE)) assert.ok(names.includes(ref), ref);
});

test("the same files always make the same zip", () => {
  const first = buildPackages();
  const second = buildPackages();
  for (const browser of ["chrome", "firefox"]) {
    assert.ok(fs.readFileSync(first[browser].file).equals(fs.readFileSync(second[browser].file)), browser);
    assert.equal(first[browser].sha256, second[browser].sha256);
  }
});

test("a manifest that names a missing file stops the build", () => {
  const copy = tempDir();
  fs.cpSync(EXT_DIR, copy, { recursive: true, filter: (src) => !src.includes(`${path.sep}tests`) });
  const manifest = JSON.parse(fs.readFileSync(path.join(copy, "manifest.json"), "utf8"));
  manifest.icons["256"] = "icons/icon-256.png";
  fs.writeFileSync(path.join(copy, "manifest.json"), JSON.stringify(manifest));
  assert.throws(() => Package.build(tempDir(), copy), /names files that aren't in the package: icons\/icon-256\.png/);
});
