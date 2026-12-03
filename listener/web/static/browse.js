/* The Browse page: say whether the capture extension will put a "Digest this thread" button on Reddit. */
"use strict";

(() => {
  const panel = document.getElementById("browse-extension");
  const status = document.getElementById("browse-ext-status");
  if (!panel || !status) return;
  const requestId = crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random();
  let answered = false;

  window.addEventListener("message", (event) => {
    if (event.source !== window || event.origin !== window.location.origin) return;
    const msg = event.data;
    if (!msg || msg.source !== "reddit-listener-extension" || msg.type !== "pong" || msg.requestId !== requestId) return;
    answered = true;
    if (!msg.configured) {
      status.textContent = "The extension is installed but not connected. Open its settings and paste the server " +
        "address and device token from Settings → Capture extension.";
    } else if (!msg.backendMatches) {
      status.textContent = `The extension is connected to a different Listener server. Set its server address to ${panel.dataset.server}.`;
    } else {
      status.textContent = "The extension is ready: open any thread on Reddit and press “Digest this thread”.";
    }
  });
  window.postMessage({ source: "reddit-listener-app", type: "ping", requestId }, window.location.origin);
  setTimeout(() => {
    if (!answered) {
      status.textContent = "The capture extension isn't installed in this browser (Settings → Capture extension " +
        "explains how). Without it, copy a thread's link into the box on the home page.";
    }
  }, 1500);
})();
