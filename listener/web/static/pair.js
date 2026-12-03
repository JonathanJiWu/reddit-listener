/* The pairing page: count down the code's lifetime and notice when the phone has paired. */
"use strict";

(() => {
  const box = document.getElementById("pairing");
  if (!box) return;
  const status = document.getElementById("pair-status");
  const expiry = document.getElementById("pair-expiry");
  const since = box.dataset.since;
  const expires = Date.parse(box.dataset.expires);
  let done = false;

  function left() {
    const ms = expires - Date.now();
    if (ms <= 0) return null;
    const m = Math.floor(ms / 60000), s = Math.floor((ms % 60000) / 1000);
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  async function poll() {
    if (done) return;
    const remaining = left();
    if (remaining === null) {
      done = true;
      expiry.textContent = "This code has expired.";
      status.textContent = "Go back to Settings and make a new code.";
      box.classList.add("expired");
      return;
    }
    expiry.textContent = `The code works once and expires in ${remaining}.`;
    try {
      const res = await fetch(`/ui/pairing?since=${encodeURIComponent(since)}`, { credentials: "same-origin" });
      if (res.ok) {
        const data = await res.json();
        if (data.paired && data.paired.length) {
          done = true;
          const names = data.paired.map((d) => d.name).join(", ");
          status.textContent = `Paired with ${names}. You can close this page.`;
          box.classList.add("paired");
          return;
        }
        if (!data.waiting) {
          done = true;
          status.textContent = "This code can't be used any more (too many wrong tries, or a newer code). Make a new one.";
          box.classList.add("expired");
          return;
        }
      }
    } catch (_) { /* the server is restarting: try again */ }
    setTimeout(poll, 2000);
  }
  poll();
})();
