"use strict";
/*
 * A very small DOM for the visible-mode tests (Node has none, and the suite has no
 * dependencies): an HTML parser that is good enough for well-formed snippets, plus
 * querySelector(All), closest and matches for the selectors capture-core uses: tag, *, #id,
 * .class, [attr], [attr="value"] (also ^= $= *= ~=), :not(...), descendant and child
 * combinators, and comma-separated lists.
 */

const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);
const RAW_TEXT = new Set(["script", "style"]);
const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };

function decode(text) {
  return text.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (whole, name) => {
    if (name[0] === "#") {
      const code = name[1] === "x" || name[1] === "X" ? parseInt(name.slice(2), 16) : parseInt(name.slice(1), 10);
      return Number.isFinite(code) ? String.fromCodePoint(code) : whole;
    }
    const key = name.toLowerCase();
    return Object.prototype.hasOwnProperty.call(ENTITIES, key) ? ENTITIES[key] : whole;
  });
}

class Node {
  constructor(nodeType, nodeName) {
    this.nodeType = nodeType;
    this.nodeName = nodeName;
    this.parentNode = null;
    this.childNodes = [];
  }

  get parentElement() {
    return this.parentNode && this.parentNode.nodeType === 1 ? this.parentNode : null;
  }

  get children() {
    return this.childNodes.filter((n) => n.nodeType === 1);
  }

  get textContent() {
    // Like the DOM: the text of all descendant text nodes (comments excluded).
    return this.childNodes.map((n) => (n.nodeType === 8 ? "" : n.textContent)).join("");
  }

  appendChild(node) {
    node.parentNode = this;
    this.childNodes.push(node);
    return node;
  }

  querySelectorAll(selector) {
    const groups = parseSelectorList(selector);
    const found = [];
    const visit = (node) => {
      for (const child of node.childNodes) {
        if (child.nodeType !== 1) continue;
        if (groups.some((steps) => matchComplex(child, steps, steps.length - 1))) found.push(child);
        visit(child);
      }
    };
    visit(this);
    return found;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
}

class Text extends Node {
  constructor(value) {
    super(3, "#text");
    this.nodeValue = value;
  }

  get textContent() {
    return this.nodeValue;
  }
}

class Comment extends Node {
  constructor(value) {
    super(8, "#comment");
    this.nodeValue = value;
  }

  get textContent() {
    return this.nodeValue;
  }
}

class Element extends Node {
  constructor(name, attributes) {
    super(1, name.toUpperCase());
    this.localName = name.toLowerCase();
    this.tagName = this.localName.toUpperCase();
    this.attributes = new Map(attributes || []);
  }

  getAttribute(name) {
    const key = String(name).toLowerCase();
    return this.attributes.has(key) ? this.attributes.get(key) : null;
  }

  hasAttribute(name) {
    return this.attributes.has(String(name).toLowerCase());
  }

  get id() {
    return this.getAttribute("id") || "";
  }

  get className() {
    return this.getAttribute("class") || "";
  }

  get classList() {
    const names = this.className.split(/\s+/).filter(Boolean);
    return { length: names.length, contains: (name) => names.includes(name) };
  }

  matches(selector) {
    return parseSelectorList(selector).some((steps) => matchComplex(this, steps, steps.length - 1));
  }

  closest(selector) {
    const groups = parseSelectorList(selector);
    for (let el = this; el; el = el.parentElement) {
      if (groups.some((steps) => matchComplex(el, steps, steps.length - 1))) return el;
    }
    return null;
  }
}

class Document extends Node {
  constructor(url) {
    super(9, "#document");
    this.location = { href: url || "about:blank" };
    this.readyState = "complete";
  }

  get textContent() {
    return null;
  }

  get documentElement() {
    return this.children[0] || null;
  }

  get body() {
    return this.querySelector("body");
  }

  getElementById(id) {
    return this.querySelectorAll("*").find((el) => el.getAttribute("id") === id) || null;
  }
}

// -- selectors ---------------------------------------------------------------------------------

/** Split at `separators` that are outside quotes, brackets and parentheses. */
function splitOutside(text, isSeparator) {
  const parts = [];
  let current = "";
  let depth = 0;
  let quote = null;
  for (const ch of text) {
    if (quote) {
      if (ch === quote) quote = null;
      current += ch;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === "(" || ch === "[") depth += 1;
    else if (ch === ")" || ch === "]") depth -= 1;
    if (depth === 0 && isSeparator(ch)) {
      parts.push({ text: current, separator: ch });
      current = "";
      continue;
    }
    current += ch;
  }
  parts.push({ text: current, separator: null });
  return parts;
}

function parseSelectorList(selector) {
  return splitOutside(String(selector), (ch) => ch === ",")
    .map((part) => part.text.trim())
    .filter(Boolean)
    .map(parseComplex);
}

// "a b > c" -> [{ combinator: null, compound: a }, { combinator: " ", ... b }, { combinator: ">", ... c }]
function parseComplex(text) {
  const steps = [];
  let combinator = null;
  for (const part of splitOutside(text, (ch) => /\s|>/.test(ch))) {
    const chunk = part.text.trim();
    if (chunk) {
      steps.push({ combinator: steps.length ? combinator || " " : null, compound: parseCompound(chunk) });
      combinator = null;
    }
    if (part.separator === ">") combinator = ">";
  }
  if (!steps.length) throw new Error("mini-dom: empty selector");
  return steps;
}

function parseCompound(text) {
  const compound = { tag: null, id: null, classes: [], attrs: [], nots: [] };
  let rest = text;
  let m = /^(\*|[a-zA-Z][\w-]*)/.exec(rest);
  if (m) {
    if (m[1] !== "*") compound.tag = m[1].toLowerCase();
    rest = rest.slice(m[0].length);
  }
  while (rest) {
    if ((m = /^#([\w-]+)/.exec(rest))) compound.id = m[1];
    else if ((m = /^\.([\w-]+)/.exec(rest))) compound.classes.push(m[1]);
    else if ((m = /^\[\s*([\w-]+)\s*(?:([~^$*]?=)\s*(?:"([^"]*)"|'([^']*)'|([^\]\s]+)))?\s*\]/.exec(rest))) {
      const value = m[3] !== undefined ? m[3] : m[4] !== undefined ? m[4] : m[5];
      compound.attrs.push({ name: m[1].toLowerCase(), op: m[2] || null, value });
    } else if ((m = /^:not\(([^()]*)\)/.exec(rest))) compound.nots.push(parseCompound(m[1].trim()));
    else throw new Error("mini-dom: unsupported selector: " + text);
    rest = rest.slice(m[0].length);
  }
  return compound;
}

function matchCompound(el, c) {
  if (c.tag && el.localName !== c.tag) return false;
  if (c.id && el.getAttribute("id") !== c.id) return false;
  for (const name of c.classes) if (!el.classList.contains(name)) return false;
  for (const a of c.attrs) {
    const v = el.getAttribute(a.name);
    if (v === null) return false;
    if (a.op === "=" && v !== a.value) return false;
    if (a.op === "^=" && !v.startsWith(a.value)) return false;
    if (a.op === "$=" && !v.endsWith(a.value)) return false;
    if (a.op === "*=" && !v.includes(a.value)) return false;
    if (a.op === "~=" && !v.split(/\s+/).includes(a.value)) return false;
  }
  for (const not of c.nots) if (matchCompound(el, not)) return false;
  return true;
}

function matchComplex(el, steps, index) {
  if (!matchCompound(el, steps[index].compound)) return false;
  if (index === 0) return true;
  if (steps[index].combinator === ">") {
    return Boolean(el.parentElement) && matchComplex(el.parentElement, steps, index - 1);
  }
  for (let up = el.parentElement; up; up = up.parentElement) {
    if (matchComplex(up, steps, index - 1)) return true;
  }
  return false;
}

// -- HTML ----------------------------------------------------------------------------------------

const TOKEN_RE =
  /<!--([\s\S]*?)-->|<![^>]*>|<\/([a-zA-Z][\w:-]*)\s*>|<([a-zA-Z][\w:-]*)((?:\s+[^\s"'>/=]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`]+))?)*)\s*(\/?)>|([^<]+|<)/g;
const ATTR_RE = /([^\s"'>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;

function parseHTML(html, url) {
  const doc = new Document(url);
  const stack = [doc];
  const top = () => stack[stack.length - 1];
  TOKEN_RE.lastIndex = 0;
  let m;
  while ((m = TOKEN_RE.exec(html))) {
    if (m[1] !== undefined) {
      top().appendChild(new Comment(m[1]));
    } else if (m[2] !== undefined) {
      const name = m[2].toLowerCase();
      for (let i = stack.length - 1; i > 0; i -= 1) {
        if (stack[i].localName === name) {
          stack.length = i;
          break;
        }
      }
    } else if (m[3] !== undefined) {
      const name = m[3].toLowerCase();
      const attrs = [];
      ATTR_RE.lastIndex = 0;
      let a;
      while ((a = ATTR_RE.exec(m[4]))) {
        const raw = a[2] !== undefined ? a[2] : a[3] !== undefined ? a[3] : a[4] !== undefined ? a[4] : "";
        attrs.push([a[1].toLowerCase(), decode(raw)]);
      }
      const el = top().appendChild(new Element(name, attrs));
      if (RAW_TEXT.has(name)) {
        const end = html.toLowerCase().indexOf("</" + name, TOKEN_RE.lastIndex);
        const stop = end < 0 ? html.length : end;
        el.appendChild(new Text(html.slice(TOKEN_RE.lastIndex, stop)));
        TOKEN_RE.lastIndex = stop;
      } else if (!VOID.has(name) && !m[5]) {
        stack.push(el);
      }
    } else if (m[6] !== undefined) {
      top().appendChild(new Text(decode(m[6])));
    }
    // <!doctype ...> and other declarations are skipped
  }
  return doc;
}

module.exports = { parseHTML, Document, Element, Text, Comment };
