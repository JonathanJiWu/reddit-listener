/*
 * Reddit Listener for Android: what the app evaluates in the Reddit page to start a capture.
 * CaptureProtocol.startScript fills in the three placeholders with the capture core
 * (extension/lib/capture-core.js), the runner (android-runner.js) and the capture's options.
 *
 * The core and the runner each run in a private scope, where `globalThis` is a local object and
 * `module` is undefined, so nothing is added to the page's own globals. The script evaluates to
 * "started", or to "no-bridge" when the page has no RedditListenerBridge (the app only injects it
 * into reddit.com pages).
 */
(function () {
  "use strict";
  var bridge = window.RedditListenerBridge;
  if (!bridge) return "no-bridge";
  var scope = {};
  (function (globalThis, module) {
/*@CORE@*/
  })(scope, undefined);
  (function (globalThis, module) {
/*@RUNNER@*/
  })(scope, undefined);
  var runner = scope.RedditListenerAndroid.createRunner({
    Core: scope.RedditListenerCapture,
    bridge: bridge,
    fetch: function (url, init) { return window.fetch(url, init); },
    setTimeout: function (fn, ms) { return window.setTimeout(fn, ms); },
    clearTimeout: function (t) { window.clearTimeout(t); },
    setInterval: function (fn, ms) { return window.setInterval(fn, ms); },
    clearInterval: function (t) { window.clearInterval(t); },
    now: function () { return Date.now(); },
    document: window.document,
    location: window.location
  });
  runner.start(/*@OPTIONS@*/);
  return "started";
})();
