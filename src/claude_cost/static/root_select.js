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
    document.addEventListener("click", function (e) { // a button the panel just replaced (Rename) is not outside it
      if (!panel.hidden && e.target.isConnected && !host.contains(e.target)) setOpen(false);
    });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && !panel.hidden) { setOpen(false); trigger.focus(); }
    });
    host.addEventListener("change", function (e) {
      if (!e.target.matches("input[data-root]")) return;
      var on = checked();
      if (!on.length) { e.target.checked = true; return; } // the last selected root stays
      go(on, on.length === every.length);
    });
    // Managing Data roots (#172): each change is a POST; on success the page reloads with the selection fixed up.
    var form = host.querySelector("[data-root-form]"), links = host.querySelector("[data-root-links]");
    function current() { // the names in the selection, [] when it is every root
      var c = every.filter(function (n) { return params.getAll("root").indexOf(n) >= 0; });
      return c.length === every.length ? [] : c;
    }
    function post(url, data, onError, done) {
      fetch(url, { method: "POST", body: new URLSearchParams(data) }).then(function (r) {
        return r.json().then(function (j) { return [r.ok, j]; });
      }).then(function (res) { if (res[0]) done(res[1].name, res[1].warning); else onError(res[1].error); },
              function () { onError("The dashboard did not answer."); });
    }
    function showAdd(on) {
      form.hidden = !on; links.hidden = on; setError(form.querySelector("[data-root-error]"), "");
      if (on) form.elements.path.focus();
    }
    function setError(box, text) { box.textContent = text; box.hidden = !text; }
    function startRename(name) {
      var actions = host.querySelector('[data-root-rename="' + CSS.escape(name) + '"]').closest("[data-root-actions]");
      var f = document.createElement("form"); f.className = "root-rename";
      f.innerHTML = '<input name="name" required><button class="small">Save</button>'
        + '<button type="button" class="ghost small" data-rename-cancel>Cancel</button><span class="root-error" role="alert" hidden></span>';
      f.elements.name.value = name;
      var before = Array.prototype.slice.call(actions.childNodes);
      function cancel() { actions.replaceChildren.apply(actions, before); } // the row as it was, no reload
      actions.replaceChildren(f); f.elements.name.focus(); f.elements.name.select();
      f.querySelector("[data-rename-cancel]").addEventListener("click", cancel);
      f.addEventListener("keydown", function (e) {
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancel(); }
      });
      f.addEventListener("submit", function (e) {
        e.preventDefault();
        post("/roots/rename", { root: name, name: f.elements.name.value }, function (m) { setError(f.lastChild, m); },
          function (newName) { // keep the root selected under its new name
            var now = current();
            go(now.map(function (n) { return n === name ? newName : n; }), !now.length);
          });
      });
    }
    if (links) host.addEventListener("click", function (e) {
      var t = e.target.closest("button");
      if (!t) return;
      if (t.hasAttribute("data-root-manage")) {
        t.textContent = host.classList.toggle("managing") ? "Done" : "Manage";
      } else if (t.hasAttribute("data-root-add")) showAdd(true);
      else if (t.hasAttribute("data-root-cancel")) showAdd(false);
      else if (t.dataset.rootRename) startRename(t.dataset.rootRename);
      else if (t.dataset.rootRemove) {
        var name = t.dataset.rootRemove;
        if (!confirm("Remove Data root " + name + "?\n\nIts data is deleted from the store. It comes back if you add the root again.")) return;
        post("/roots/remove", { root: name }, function (m) { alert(m); }, function () {
          var now = current().filter(function (n) { return n !== name; });
          go(now, !now.length);
        });
      }
    });
    if (form) form.addEventListener("submit", function (e) {
      e.preventDefault();
      post("/roots/add", new FormData(form), function (m) { setError(form.querySelector("[data-root-error]"), m); },
        function (name, warning) { // the new root is selected; a failed first read is shown first
          if (warning) alert(warning);
          go([name], false);
        });
    });
    host.addEventListener("click", function (e) {
      var only = e.target.closest("[data-root-only]");
      if (only) go([only.dataset.rootOnly], every.length === 1);
      else if (e.target.closest("[data-root-all]")) go(every, true);
    });
  });
})();
