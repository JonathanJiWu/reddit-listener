/* The listening page: synced transcript, chapters, speed, sleep timer, resume, lock-screen controls. */
"use strict";

(() => {
  const player = document.getElementById("player");
  const audio = document.getElementById("audio");
  if (!player || !audio) return;
  const episode = player.dataset.episode;
  const sentences = [...document.querySelectorAll("#transcript .t")].map((el) => ({
    el, start: Number(el.dataset.start), end: Number(el.dataset.end),
  }));
  const chapterButtons = [...document.querySelectorAll("#chapters button[data-seek]")];
  const chapters = chapterButtons.map((b) => ({ button: b, start: Number(b.dataset.seek), title: b.querySelector("span").textContent }));
  const nowPlaying = document.getElementById("now-playing");
  const follow = document.getElementById("follow");
  const speed = document.getElementById("speed");
  const sleep = document.getElementById("sleep");
  const store = {
    get(key) { try { return localStorage.getItem(key); } catch (_) { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch (_) { /* storage off */ } },
  };
  let current = -1;
  let currentChapter = -1;
  let userScrolledAt = 0;
  let sleepAt = null;
  let sleepChapter = null;

  // ------------------------------------------------------------ position
  const saved = Number(store.get(`listener:pos:${episode}`) || 0);
  audio.addEventListener("loadedmetadata", () => {
    if (saved > 5 && saved < audio.duration - 10) audio.currentTime = saved;
  }, { once: true });
  let lastSave = 0;
  audio.addEventListener("timeupdate", () => {
    const now = Date.now();
    if (now - lastSave > 4000) {
      lastSave = now;
      store.set(`listener:pos:${episode}`, String(Math.floor(audio.currentTime)));
    }
    sync();
  });
  audio.addEventListener("ended", () => store.set(`listener:pos:${episode}`, "0"));

  // --------------------------------------------------------------- speed
  const savedRate = Number(store.get("listener:rate") || 1) || 1;
  const rateOption = [...speed.options].find((o) => Number(o.value) === savedRate)
    || [...speed.options].find((o) => Number(o.value) === 1);
  if (rateOption) speed.value = rateOption.value;
  audio.playbackRate = Number(speed.value) || 1;
  speed.addEventListener("change", () => {
    audio.playbackRate = Number(speed.value) || 1;
    store.set("listener:rate", speed.value);
  });
  audio.addEventListener("ratechange", () => {
    if (Number(speed.value) !== audio.playbackRate) audio.playbackRate = Number(speed.value) || 1;
  });

  // ---------------------------------------------------------- transcript
  function indexAt(time) {
    let lo = 0, hi = sentences.length - 1, found = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (sentences[mid].start <= time) { found = mid; lo = mid + 1; } else { hi = mid - 1; }
    }
    return found;
  }

  function chapterAt(time) {
    let found = -1;
    chapters.forEach((c, i) => { if (c.start <= time + 0.05) found = i; });
    return found;
  }

  function sync() {
    const t = audio.currentTime;
    const i = indexAt(t);
    if (i !== current) {
      if (current >= 0) sentences[current].el.classList.remove("current");
      current = i;
      if (i >= 0) {
        const el = sentences[i].el;
        el.classList.add("current");
        if (follow.checked && !audio.paused && Date.now() - userScrolledAt > 6000) {
          el.scrollIntoView({ block: "center", behavior: "smooth" });
        }
      }
    }
    const c = chapterAt(t);
    if (c !== currentChapter) {
      if (currentChapter >= 0) chapters[currentChapter].button.removeAttribute("aria-current");
      if (sleepChapter !== null && c !== sleepChapter && c > sleepChapter) {
        audio.pause();
        sleep.value = "";
        sleepChapter = null;
      }
      currentChapter = c;
      if (c >= 0) {
        chapters[c].button.setAttribute("aria-current", "true");
        nowPlaying.textContent = chapters[c].title;
        updateMediaSession();
      }
    }
    if (sleepAt && Date.now() >= sleepAt) {
      audio.pause();
      sleepAt = null;
      sleep.value = "";
    }
  }

  ["wheel", "touchmove"].forEach((type) => window.addEventListener(type, () => { userScrolledAt = Date.now(); }, { passive: true }));
  window.addEventListener("keydown", (e) => { if (["ArrowUp", "ArrowDown", "PageUp", "PageDown"].includes(e.key)) userScrolledAt = Date.now(); });

  document.getElementById("transcript").addEventListener("click", (event) => {
    const span = event.target.closest(".t");
    if (!span) return;
    audio.currentTime = Number(span.dataset.start) + 0.01;
    userScrolledAt = 0;
    audio.play();
  });
  chapterButtons.forEach((button) => button.addEventListener("click", () => {
    audio.currentTime = Number(button.dataset.seek) + 0.01;
    userScrolledAt = 0;
    audio.play();
  }));
  document.querySelectorAll("[data-skip]").forEach((button) => button.addEventListener("click", () => skip(Number(button.dataset.skip))));

  function skip(seconds) {
    audio.currentTime = Math.max(0, Math.min((audio.duration || Infinity) - 0.5, audio.currentTime + seconds));
  }

  function jumpChapter(direction) {
    const t = audio.currentTime;
    let c = chapterAt(t);
    if (direction < 0 && c >= 0 && t - chapters[c].start > 3) {
      audio.currentTime = chapters[c].start;  // restart the current chapter first
      return;
    }
    c = Math.max(0, Math.min(chapters.length - 1, c + direction));
    if (chapters[c]) audio.currentTime = chapters[c].start + 0.01;
  }

  // --------------------------------------------------------------- sleep
  sleep.addEventListener("change", () => {
    sleepAt = null;
    sleepChapter = null;
    if (sleep.value === "chapter") sleepChapter = chapterAt(audio.currentTime);
    else if (sleep.value) sleepAt = Date.now() + Number(sleep.value) * 60_000;
  });

  // ---------------------------------------------------------- keyboard
  window.addEventListener("keydown", (event) => {
    if (event.target.closest("input, select, textarea, button, audio") || event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.key === " " || event.key === "k") { event.preventDefault(); audio.paused ? audio.play() : audio.pause(); }
    else if (event.key === "ArrowLeft" || event.key === "j") { event.preventDefault(); skip(-15); }
    else if (event.key === "ArrowRight" || event.key === "l") { event.preventDefault(); skip(30); }
    else if (event.key === "[") jumpChapter(-1);
    else if (event.key === "]") jumpChapter(1);
  });

  // ------------------------------------------------------- media session
  function updateMediaSession() {
    if (!("mediaSession" in navigator)) return;
    const chapter = currentChapter >= 0 ? chapters[currentChapter].title : "";
    navigator.mediaSession.metadata = new MediaMetadata({
      title: player.dataset.title + (chapter ? ` — ${chapter}` : ""),
      artist: "Reddit Listener",
      album: player.dataset.subreddit || "Reddit Listener",
      artwork: [{ src: "/static/cover.png", sizes: "1400x1400", type: "image/png" }],
    });
  }
  if ("mediaSession" in navigator) {
    updateMediaSession();
    const handlers = {
      play: () => audio.play(),
      pause: () => audio.pause(),
      seekbackward: (d) => skip(-(d.seekOffset || 15)),
      seekforward: (d) => skip(d.seekOffset || 30),
      previoustrack: () => jumpChapter(-1),
      nexttrack: () => jumpChapter(1),
      seekto: (d) => { if (d.seekTime != null) audio.currentTime = d.seekTime; },
    };
    for (const [action, handler] of Object.entries(handlers)) {
      try { navigator.mediaSession.setActionHandler(action, handler); } catch (_) { /* unsupported */ }
    }
  }
  sync();
})();
