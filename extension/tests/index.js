"use strict";
/*
 * Entry point for `node --test extension/tests/`.
 *
 * On Node 22, `node --test <dir>` does not search a directory argument for test files: the
 * argument is treated as a module path, so Node loads `<dir>/index.js`. This file loads every
 * `*.test.cjs` next to it, so that exact command runs the whole suite. Plain `node --test`
 * (no argument) or `node --test extension/tests/*.test.cjs` also work and find the same files.
 */

const fs = require("node:fs");
const path = require("node:path");

for (const name of fs.readdirSync(__dirname).filter((n) => n.endsWith(".test.cjs")).sort()) {
  require(path.join(__dirname, name));
}
