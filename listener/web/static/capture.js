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

  function startCapture() {
    if (capturing) return;
    capturing = true;
    startButton.disabled = true;
    progressEl.hidden = false;
    progressEl.removeAttribute("value");
    setStatus("Capturing… keep this tab open.", "The extension opens the thread in a background tab.");
    try { sessionStorage.setItem("captured:" + panel.dataset.url, "1"); } catch (_) { /* private mode */ }
    const requestId = send("capture", {
      url: panel.dataset.url,
      options: { maxComments: Number(maxSelect.value) || 2000, mode: "full" },
    });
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
          setStatus("The capture didn't work.", msg.error || "Unknown error.");
          startButton.disabled = false;
          startButton.textContent = "Try again";
        }
      }
    });
  }

  startButton.addEventListener("click", startCapture);
  ping();
})();
