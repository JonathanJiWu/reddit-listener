/* Follow a job with server-sent events (falls back to polling), then continue to the result. */
"use strict";

(() => {
  const root = document.getElementById("job");
  if (!root) return;
  const $ = (id) => document.getElementById(id);
  const logEl = $("job-log");
  let lastLog = Number(root.dataset.lastLog || 0);
  let finished = ["done", "failed", "cancelled"].includes(root.dataset.status);

  function addLog(row) {
    if (row.id <= lastLog) return;
    lastLog = row.id;
    const li = document.createElement("li");
    li.className = row.level;
    const time = document.createElement("time");
    time.dateTime = row.ts;
    time.textContent = (row.ts || "").slice(11, 19);
    const body = document.createElement(row.message.includes("\n") ? "pre" : "span");
    body.textContent = row.message;
    li.append(time, " ", body);
    logEl.append(li);
    logEl.scrollTop = logEl.scrollHeight;
  }

  function update(job) {
    $("job-progress").value = job.progress || 0;
    $("job-status").textContent = job.status.charAt(0).toUpperCase() + job.status.slice(1);
    $("job-message").textContent = job.error || job.message || "";
    const cost = $("job-cost");
    if (job.cost_usd > 0) {
      cost.hidden = false;
      cost.textContent = `· $${job.cost_usd.toFixed(2)} so far`;
    }
    document.title = `${Math.round((job.progress || 0) * 100)}% · ${job.message || job.status}`;
    if (job.finished && !finished) {
      finished = true;
      if (job.status === "done" && job.redirect) {
        const next = $("job-next");
        next.href = job.redirect;
        next.hidden = false;
        setTimeout(() => window.location.assign(job.redirect), 900);
      } else {
        setTimeout(() => window.location.reload(), 600);  // show the retry button
      }
    }
  }

  function poll() {
    const tick = async () => {
      try {
        const data = await Listener.getJson(`/ui/jobs/${root.dataset.job}?after=${lastLog}`);
        data.logs.forEach(addLog);
        update(data.job);
        if (!data.job.finished) setTimeout(tick, 1500);
      } catch (_) { setTimeout(tick, 4000); }
    };
    tick();
  }

  if (finished) return;
  if (!window.EventSource) { poll(); return; }
  const source = new EventSource(`${root.dataset.events}?after=${lastLog}`);
  source.addEventListener("log", (e) => addLog(JSON.parse(e.data)));
  source.addEventListener("job", (e) => update(JSON.parse(e.data)));
  source.addEventListener("end", () => source.close());
  source.onerror = () => {
    if (finished) source.close();
  };
})();
