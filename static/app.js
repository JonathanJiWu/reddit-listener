/* Shared helpers for every page: confirmations, copy buttons, live job rows. No dependencies. */
"use strict";

window.Listener = (() => {
  const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || "";

  async function getJson(url) {
    const res = await fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" });
    if (!res.ok) {
      let detail = "";
      try { detail = (await res.json()).detail || ""; } catch (_) { /* not JSON */ }
      throw new Error(detail || `HTTP ${res.status}`);
    }
    return res.json();
  }

  function formatTime(seconds) {
    seconds = Math.max(0, Math.floor(seconds || 0));
    const h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = seconds % 60;
    const mm = h ? String(m).padStart(2, "0") : String(m);
    return (h ? h + ":" : "") + mm + ":" + String(s).padStart(2, "0");
  }

  return { csrf, getJson, formatTime };
})();

document.addEventListener("submit", (event) => {
  const form = event.target;
  const message = form.dataset.confirm || event.submitter?.dataset.confirm;
  if (message && !window.confirm(message)) event.preventDefault();
});

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const source = document.querySelector(button.dataset.copy);
  if (!source) return;
  const details = source.closest("details");
  if (details) details.open = true;
  try {
    await navigator.clipboard.writeText(source.textContent.trim());
    const label = button.textContent;
    button.textContent = "Copied";
    setTimeout(() => { button.textContent = label; }, 1500);
  } catch (_) {
    const range = document.createRange();
    range.selectNodeContents(source);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }
});

/* Keep "in progress" rows (home page) up to date without reloading. */
(() => {
  const rows = [...document.querySelectorAll(".job-row[data-job]")]
    .filter((row) => ["queued", "running", "cancelling"].includes(row.dataset.status));
  if (!rows.length) return;
  const timer = setInterval(async () => {
    let active = 0;
    for (const row of rows) {
      if (row.dataset.status && !["queued", "running", "cancelling"].includes(row.dataset.status)) continue;
      try {
        const { job } = await Listener.getJson(`/ui/jobs/${row.dataset.job}`);
        row.dataset.status = job.status;
        const progress = row.querySelector('[data-role="progress"]');
        if (progress) progress.value = job.progress;
        const message = row.querySelector('[data-role="message"]');
        if (message) message.textContent = job.error || job.message;
        const status = row.querySelector('[data-role="status"]');
        if (status) status.textContent = job.status;
        if (job.finished) {
          progress?.remove();
          if (job.redirect && job.status === "done") {
            const link = document.createElement("a");
            link.href = job.redirect;
            link.textContent = " Open →";
            message?.after(link);
          }
        } else {
          active += 1;
        }
      } catch (_) { active += 1; }
    }
    if (!active) clearInterval(timer);
  }, 3000);
})();
