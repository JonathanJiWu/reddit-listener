/* Voice previews on the settings page. */
"use strict";

(() => {
  const audio = document.getElementById("preview-audio");
  const status = document.getElementById("preview-status");
  if (!audio) return;
  document.querySelectorAll("[data-preview]").forEach((button) => {
    button.addEventListener("click", async () => {
      const select = document.querySelector(button.dataset.preview);
      const speed = document.getElementById("speed")?.value || "1";
      const engine = document.querySelector('input[name="tts"]:checked')?.value || "";
      const params = new URLSearchParams({ voice: select.value, speed, engine: engine === "auto" ? "" : engine });
      status.textContent = "Making a sample…";
      button.disabled = true;
      try {
        const res = await fetch(`/settings/voice-preview?${params}`, { credentials: "same-origin" });
        if (!res.ok) throw new Error((await res.json()).detail || `HTTP ${res.status}`);
        const blob = await res.blob();
        if (audio.src) URL.revokeObjectURL(audio.src);
        audio.src = URL.createObjectURL(blob);
        await audio.play();
        status.textContent = "";
      } catch (err) {
        status.textContent = `Couldn't make a sample: ${err.message}`;
      } finally {
        button.disabled = false;
      }
    });
  });
})();
