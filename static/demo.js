/* The read-only demo: what needs the server says so, instead of failing. */
"use strict";

(() => {
  const HOW = "https://github.com/JonathanJiWu/reddit-listener#quick-start";
  const MESSAGES = {
    "": "This is a read-only demo, so this needs your own copy of Reddit Listener.",
    reddit: "The threads in this demo are made up, so there's no Reddit page to open.",
  };
  let toast = null;
  let timer = 0;

  function say(kind) {
    if (!toast) {
      toast = document.createElement("div");
      toast.className = "demo-toast";
      toast.setAttribute("role", "status");
      document.body.append(toast);
    }
    toast.replaceChildren(MESSAGES[kind] || MESSAGES[""]);
    if (kind !== "reddit") {
      const how = document.createElement("a");
      how.href = HOW;
      how.textContent = "How to run it";
      toast.append(" ", how);
    }
    toast.hidden = false;
    clearTimeout(timer);
    timer = setTimeout(() => { toast.hidden = true; }, 6000);
  }

  function stop(event, kind) {
    event.preventDefault();
    event.stopImmediatePropagation();
    say(kind);
  }

  // Capturing, so these run before the app's own handlers (confirmations, dialogs).
  document.addEventListener("click", (event) => {
    const off = event.target.closest("a[data-demo-off]");
    if (off) { stop(event, off.dataset.demoOff); return; }
    const button = event.target.closest("button, input");
    if (button && button.type === "submit" && button.form) stop(event, "");
  }, true);
  document.addEventListener("submit", (event) => stop(event, ""), true);

  // There's no server, so every call gets this answer; the scripts show its detail as the reason.
  window.fetch = () => Promise.resolve(new Response(JSON.stringify({ detail: MESSAGES[""] }),
    { status: 403, headers: { "Content-Type": "application/json" } }));
})();
