// Data root selection (#158). The selection lives in the URL as repeated `root=<name>` (none = all roots) and
// in localStorage, which fills in when the URL has none. Loaded in <head>, so the redirect from the saved
// selection happens before the body renders. A saved name that is no longer a root is ignored.
(function () {
  var KEY = "claude-cost.roots";
  var params = new URLSearchParams(location.search);

  function saved() {
    try { return JSON.parse(localStorage.getItem(KEY) || "[]"); } catch (e) { return []; }
  }
  function save(names) { // names = [] means all roots
    try { localStorage.setItem(KEY, JSON.stringify(names)); } catch (e) {}
  }
  // Every configured root has a checkbox in the panel; that is where the names come from.
  function names() {
    return Array.prototype.map.call(document.querySelectorAll("#root-select input[data-root]"), function (b) { return b.dataset.root; });
  }
  function go(selected, all) { // selected: the names to count; all: that is every root
    var p = new URLSearchParams(location.search);
    p.delete("root");
    if (!all) selected.forEach(function (n) { p.append("root", n); });
    save(all ? [] : selected);
    var q = p.toString();
    location.assign(location.pathname + (q ? "?" + q : "") + location.hash);
  }

  document.addEventListener("DOMContentLoaded", function () {
    var host = document.getElementById("root-select");
    if (!host) return;
    var every = names();
    if (!params.has("root")) {
      var want = saved().filter(function (n) { return every.indexOf(n) >= 0; });
      if (want.length && want.length < every.length) {
        var p = new URLSearchParams(location.search);
        want.forEach(function (n) { p.append("root", n); });
        location.replace(location.pathname + "?" + p.toString() + location.hash);
        return;
      }
    } else { // the URL wins; remember what it picked
      var inUrl = every.filter(function (n) { return params.getAll("root").indexOf(n) >= 0; });
      save(inUrl.length && inUrl.length < every.length ? inUrl : []);
    }

    var trigger = host.querySelector("[data-root-trigger]"), panel = host.querySelector("[data-root-panel]");
    function setOpen(open) { panel.hidden = !open; trigger.setAttribute("aria-expanded", String(open)); }
    function checked() {
      return every.filter(function (n) { return host.querySelector('input[data-root="' + CSS.escape(n) + '"]').checked; });
    }
    trigger.addEventListener("click", function () { setOpen(panel.hidden); });
    document.addEventListener("click", function (e) { if (!panel.hidden && !host.contains(e.target)) setOpen(false); });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !panel.hidden) { setOpen(false); trigger.focus(); }
    });
    host.addEventListener("change", function (e) {
      if (!e.target.matches("input[data-root]")) return;
      var on = checked();
      if (!on.length) { e.target.checked = true; return; } // the last selected root stays
      go(on, on.length === every.length);
    });
    host.addEventListener("click", function (e) {
      var only = e.target.closest("[data-root-only]");
      if (only) go([only.dataset.rootOnly], every.length === 1);
      else if (e.target.closest("[data-root-all]")) go(every, true);
    });
  });
})();
