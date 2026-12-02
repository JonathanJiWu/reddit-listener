/* Update the cost and time estimate as the options change. */
"use strict";

(() => {
  const form = document.getElementById("options-form");
  if (!form) return;
  const url = form.dataset.estimateUrl;
  const $ = (id) => document.getElementById(id);
  let timer = null;

  function money(value) { return "$" + Number(value || 0).toFixed(2); }

  async function refresh() {
    const params = new URLSearchParams();
    for (const [key, value] of new FormData(form)) {
      if (key !== "csrf") params.append(key, value);
    }
    try {
      const est = await Listener.getJson(`${url}?${params}`);
      if ($("est-cost")) $("est-cost").textContent = `${money(est.low_usd)}–${money(est.high_usd)}`;
      if ($("est-over")) $("est-over").hidden = !est.over_limit;
      $("est-selected").textContent = Number(est.comments_selected).toLocaleString();
      $("est-skipped").textContent = `${Number(est.comments_skipped).toLocaleString()} by the limit, ` +
        `${Number(est.comments_noise).toLocaleString()} as noise`;
      $("est-minutes").textContent = est.total_label;
    } catch (_) { /* keep the last estimate */ }
  }

  form.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(refresh, 300);
  });
})();
