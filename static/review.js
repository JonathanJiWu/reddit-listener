/* Edit mode on the digest page: click a sentence to change or delete it in a dialog. */
"use strict";

(() => {
  const toggle = document.getElementById("edit-mode");
  const dialog = document.getElementById("edit-dialog");
  const text = document.getElementById("digest-text");
  if (!toggle || !dialog || !text) return;
  const $ = (id) => document.getElementById(id);
  const KEY = "listener:edit-mode";

  function setMode(on) {
    text.classList.toggle("editing", on);
    text.querySelectorAll(".s").forEach((s) => {
      if (on) { s.tabIndex = 0; s.setAttribute("role", "button"); }
      else { s.removeAttribute("tabindex"); s.removeAttribute("role"); }
    });
    try { localStorage.setItem(KEY, on ? "1" : ""); } catch (_) { /* storage off */ }
  }

  function open(sentence) {
    $("edit-sid").value = sentence.dataset.sid;
    $("edit-anchor").value = "s-" + sentence.dataset.sid;
    $("edit-text").value = sentence.dataset.text || "";
    $("edit-preview").textContent = sentence.textContent.trim();
    const flags = JSON.parse(sentence.dataset.flags || "[]");
    const list = $("edit-flags");
    list.replaceChildren(...flags.map((message) => {
      const li = document.createElement("li");
      li.textContent = message;
      return li;
    }));
    list.hidden = !flags.length;
    dialog.showModal();
    $("edit-text").focus();
  }

  text.addEventListener("click", (event) => {
    if (!text.classList.contains("editing")) return;
    const sentence = event.target.closest(".s");
    if (!sentence || event.target.closest("a")) return;
    event.preventDefault();
    open(sentence);
  });
  text.addEventListener("keydown", (event) => {
    if (!text.classList.contains("editing") || (event.key !== "Enter" && event.key !== " ")) return;
    const sentence = event.target.closest(".s");
    if (sentence) { event.preventDefault(); open(sentence); }
  });
  $("edit-cancel").addEventListener("click", () => dialog.close());
  $("edit-delete").addEventListener("click", (event) => {
    if (!window.confirm("Delete this sentence?")) event.preventDefault();
  });

  toggle.addEventListener("change", () => setMode(toggle.checked));
  let saved = "";
  try { saved = localStorage.getItem(KEY) || ""; } catch (_) { /* storage off */ }
  if (saved || window.location.hash.startsWith("#s-")) { toggle.checked = true; setMode(true); }
  const target = window.location.hash.startsWith("#s-") && document.getElementById(window.location.hash.slice(1));
  if (target) target.style.outline = "2px solid var(--focus)";
})();
