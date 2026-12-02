#!/usr/bin/env node
/*
 * Generates the toolbar icons (icons/icon-{16,32,48,128}.png): a speech bubble with a sound
 * wave on an indigo rounded square. No dependencies: shapes are rasterized with 4x4
 * supersampling and written as RGBA PNGs with node:zlib.
 *
 *   node extension/tools/make-icons.cjs
 */
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const zlib = require("node:zlib");

const SIZES = [16, 32, 48, 128];
const OUT_DIR = path.join(__dirname, "..", "icons");
const SAMPLES = 4;

const TOP = [79, 70, 229]; // #4f46e5
const BOTTOM = [55, 48, 163]; // #3730a3
const WHITE = [255, 255, 255];
const WAVE = [67, 56, 202]; // #4338ca

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(buf) {
  let c = 0xffffffff;
  for (const byte of buf) c = CRC_TABLE[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([len, body, crc]);
}

function encodePng(size, rgba) {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header[8] = 8; // bit depth
  header[9] = 6; // RGBA
  const raw = Buffer.alloc((size * 4 + 1) * size);
  for (let y = 0; y < size; y += 1) {
    raw[y * (size * 4 + 1)] = 0; // filter: none
    rgba.copy(raw, y * (size * 4 + 1) + 1, y * size * 4, (y + 1) * size * 4);
  }
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", header),
    chunk("IDAT", zlib.deflateSync(raw, { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

function inRoundedRect(u, v, x0, y0, x1, y1, r) {
  const cx = Math.max(x0 + r, Math.min(u, x1 - r));
  const cy = Math.max(y0 + r, Math.min(v, y1 - r));
  return u >= x0 && u <= x1 && v >= y0 && v <= y1 && (u - cx) ** 2 + (v - cy) ** 2 <= r * r;
}

function inTriangle(u, v, a, b, c) {
  const side = (p, q) => (u - q[0]) * (p[1] - q[1]) - (p[0] - q[0]) * (v - q[1]);
  const d1 = side(a, b);
  const d2 = side(b, c);
  const d3 = side(c, a);
  return !((d1 < 0 || d2 < 0 || d3 < 0) && (d1 > 0 || d2 > 0 || d3 > 0));
}

function inCapsule(u, v, x, yTop, yBottom, halfWidth) {
  const cy = Math.max(yTop, Math.min(v, yBottom));
  return (u - x) ** 2 + (v - cy) ** 2 <= halfWidth * halfWidth;
}

function waveBars(size) {
  // Fewer, thicker bars at 16 px so the wave stays readable.
  if (size <= 16) return { halfWidth: 0.05, bars: [[0.36, 0.07], [0.5, 0.13], [0.64, 0.07]] };
  return { halfWidth: 0.03, bars: [[0.32, 0.05], [0.41, 0.11], [0.5, 0.15], [0.59, 0.11], [0.68, 0.05]] };
}

function colorAt(u, v, size) {
  if (!inRoundedRect(u, v, 0, 0, 1, 1, 0.22)) return null;
  const t = v;
  let color = TOP.map((top, i) => Math.round(top + (BOTTOM[i] - top) * t));
  const inBubble =
    inRoundedRect(u, v, 0.16, 0.2, 0.84, 0.66, 0.14) || inTriangle(u, v, [0.28, 0.6], [0.46, 0.6], [0.25, 0.84]);
  if (inBubble) {
    color = WHITE;
    const { halfWidth, bars } = waveBars(size);
    for (const [x, half] of bars) {
      if (inCapsule(u, v, x, 0.43 - half, 0.43 + half, halfWidth)) color = WAVE;
    }
  }
  return color;
}

function render(size) {
  const rgba = Buffer.alloc(size * size * 4);
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      let r = 0;
      let g = 0;
      let b = 0;
      let a = 0;
      for (let sy = 0; sy < SAMPLES; sy += 1) {
        for (let sx = 0; sx < SAMPLES; sx += 1) {
          const color = colorAt((x + (sx + 0.5) / SAMPLES) / size, (y + (sy + 0.5) / SAMPLES) / size, size);
          if (!color) continue;
          r += color[0];
          g += color[1];
          b += color[2];
          a += 1;
        }
      }
      const i = (y * size + x) * 4;
      if (a) {
        rgba[i] = Math.round(r / a);
        rgba[i + 1] = Math.round(g / a);
        rgba[i + 2] = Math.round(b / a);
        rgba[i + 3] = Math.round((255 * a) / (SAMPLES * SAMPLES));
      }
    }
  }
  return rgba;
}

fs.mkdirSync(OUT_DIR, { recursive: true });
for (const size of SIZES) {
  const file = path.join(OUT_DIR, "icon-" + size + ".png");
  fs.writeFileSync(file, encodePng(size, render(size)));
  console.log("wrote " + path.relative(process.cwd(), file));
}
