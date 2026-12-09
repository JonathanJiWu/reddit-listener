/* Talk to the capture extension through window.postMessage (see docs/capture-format.md). */
"use strict";

(() => {
  const panel = document.getElementById("extension-capture");
  if (!panel) return;
  const APP = "reddit-listener-app";
  const EXT = "reddit-listener-extension";
  const statusEl = document.getElementById("ext-status");
  const detailEl = document.getElementById("ext-detail");
  const progressEl = document.getElementById("ext-progress");
  const startButton = document.getElementById("ext-start");
  const visibleButton = document.getElementById("ext-visible");
  const maxSelect = document.getElementById("ext-max");
  const pending = new Map();
  let extension = null;
  let capturing = false;

  const newId = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random());

  function send(type, extra = {}) {
    const requestId = newId();
    window.postMessage({ source: APP, type, requestId, ...extra }, window.location.origin);
    return requestId;
  }

  function setStatus(text, detail = "") {
    statusEl.textContent = text;
    detailEl.textContent = detail;
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || event.origin !== window.location.origin) return;
    const msg = event.data;
    if (!msg || msg.source !== EXT || !pending.has(msg.requestId)) return;
    const handler = pending.get(msg.requestId);
    handler(msg);
  });

  function ping() {
    const requestId = send("ping");
    const timeout = setTimeout(() => {
      pending.delete(requestId);
      if (!extension) {
        setStatus("The extension isn't installed in this browser, or it's turned off.",
          "Install it from Settings → Capture extension, then reload this page. Or use the steps below.");
      }
    }, 1500);
    pending.set(requestId, (msg) => {
      if (msg.type !== "pong") return;
      clearTimeout(timeout);
      pending.delete(requestId);
      extension = msg;
      if (!msg.configured) {
        setStatus("The extension is installed but not connected yet.",
          "Open its settings and paste the server address and device token from Settings in this app.");
      } else if (!msg.backendMatches) {
        setStatus("The extension is connected to a different Listener server.",
          `Open its settings and set the server address to ${panel.dataset.server}.`);
      } else {
        setStatus(`Extension ready (version ${msg.version}).`);
        startButton.disabled = false;
        if (!sessionStorage.getItem("captured:" + panel.dataset.url)) startCapture();
      }
    });
  }

  // mode "visible" reads only the comments the page shows; otherwise the extension's own
  // setting applies (full unless the user chose visible there).
  function startCapture(mode) {
    if (capturing) return;
    capturing = true;
    startButton.disabled = true;
    visibleButton.hidden = true;
    progressEl.hidden = false;
    progressEl.removeAttribute("value");
    setStatus("Capturing… keep this tab open.", "The extension opens the thread in a background tab.");
    try { sessionStorage.setItem("captured:" + panel.dataset.url, "1"); } catch (_) { /* private mode */ }
    const options = { maxComments: Number(maxSelect.value) || 2000 };
    if (mode === "visible") options.mode = "visible";
    const requestId = send("capture", { url: panel.dataset.url, options });
    pending.set(requestId, (msg) => {
      if (msg.type === "capture-progress") {
        const counts = [];
        if (msg.comments != null) counts.push(`${Number(msg.comments).toLocaleString()} comments`);
        if (msg.requests != null) counts.push(`${msg.requests} requests`);
        setStatus(msg.message || "Capturing…", counts.join(" · "));
        if (msg.phase === "uploading") progressEl.value = 0.95;
      } else if (msg.type === "capture-result") {
        pending.delete(requestId);
        capturing = false;
        progressEl.hidden = true;
        if (msg.ok && msg.preflightUrl) {
          setStatus("Captured. Opening the options…");
          const target = new URL(msg.preflightUrl, window.location.origin);
          window.location.assign(target.origin === window.location.origin ? target.href : "/snapshots/" + msg.snapshotId);
        } else {
          // Refused: not logged in, or blocked. The comments the page shows may still be readable.
          const offerVisible = msg.code === "refused" && mode !== "visible";
          setStatus("The capture didn't work.", (msg.error || "Unknown error.") + (offerVisible
            ? " Or capture only the comments the page shows: fewer, and without the hidden replies." : ""));
          startButton.disabled = false;
          startButton.textContent = "Try again";
          visibleButton.hidden = !offerVisible;
        }
      }
    });
  }

  startButton.addEventListener("click", () => startCapture());
  visibleButton.addEventListener("click", () => startCapture("visible"));
  ping();
})();
