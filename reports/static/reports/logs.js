// Steps page: search, "only failures", open/close all, and a picture viewer.
(function () {
  var root = document.getElementById("lg");
  if (!root) return;
  var q = document.getElementById("lg-q"), onlyFail = document.getElementById("lg-fail"), hits = document.getElementById("lg-hits");
  var folds = Array.prototype.slice.call(root.querySelectorAll("details.ph, details.blk, details.pc"));
  var pieces = Array.prototype.slice.call(root.querySelectorAll(".pc"));
  var was = null;  // what was open before the search

  function has(el, text) { return el.textContent.toLowerCase().indexOf(text) >= 0; }

  function apply() {
    var text = q.value.trim().toLowerCase(), failOnly = onlyFail.checked, on = !!text || failOnly, found = 0;
    if (on && !was) was = folds.map(function (d) { return d.open; });
    pieces.forEach(function (p) {
      var match = !text || has(p, text), bad = p.matches(".bad, .warn");
      p.hidden = !match || (failOnly && !bad);
      p.classList.toggle("hit", !!text && match);
      if (text && !p.hidden) {
        found++;
        // the words are inside: open it
        if (p.open !== undefined) p.open = !has(p.querySelector(".pc-h"), text);
      }
    });
    // innermost first, so a step knows whether something inside it still shows
    folds.slice().reverse().forEach(function (d) {
      if (d.classList.contains("pc")) return;
      var inner = !!d.querySelector(".pc:not([hidden]), .blk:not([hidden])");
      var self = d.classList.contains("blk") && (!text || has(d.querySelector("summary"), text)) &&
                 (!failOnly || d.matches(".bad, .warn"));
      d.hidden = on && !inner && !self;
      if (on && inner) d.open = true;
    });
    if (!on && was) {
      folds.forEach(function (d, i) { d.open = was[i]; });
      was = null;
    }
    hits.textContent = text ? found + " found" : "";
  }
  [q, onlyFail].forEach(function (el) { el.addEventListener("input", apply); });

  // Open all: the steps, not every piece in them. Close all: everything but the parts of the run.
  document.querySelectorAll("[data-all]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var open = btn.dataset.all === "open";
      folds.forEach(function (d) { if (!open || !d.classList.contains("pc")) d.open = open || d.classList.contains("ph"); });
    });
  });
  document.querySelectorAll("[data-ph]").forEach(function (a) {
    a.addEventListener("click", function () { document.getElementById(a.dataset.ph).open = true; });
  });

  // a link to a line opens the steps around it
  function go(id) {
    var line = document.getElementById("line-" + id);
    if (!line) return;
    for (var d = line.closest("details"); d; d = d.parentElement.closest("details")) d.open = true;
    line.scrollIntoView({ block: "center" });
    line.classList.add("flash");
    setTimeout(function () { line.classList.remove("flash"); }, 1600);
  }
  document.querySelectorAll("[data-go]").forEach(function (a) {
    a.addEventListener("click", function (e) { e.preventDefault(); go(a.dataset.go); });
  });
  if (/^#line-\d+$/.test(location.hash)) go(location.hash.slice(6));

  // picture viewer: every screenshot of the run in order, arrows to step through
  var lb = document.getElementById("lb"), img = lb.querySelector("img"), cap = lb.querySelector("figcaption"), at = 0;
  function shots() {  // a picture can stand on a piece and again inside it
    var seen = {};
    return Array.prototype.filter.call(document.querySelectorAll("a.shot-a"), function (a) {
      return seen[a.href] ? false : (seen[a.href] = true);
    });
  }
  function show(a) {
    var all = shots();
    at = all.findIndex(function (x) { return x.href === a.href; });
    img.src = a.href;
    cap.textContent = a.dataset.cap + "  (" + (at + 1) + "/" + all.length + ")";
    lb.hidden = false;
  }
  function step(n) {
    var all = shots();
    if (all.length) show(all[(at + n + all.length) % all.length]);
  }
  root.addEventListener("click", function (e) {
    var a = e.target.closest("a.shot-a");
    if (!a || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    show(a);
  });
  lb.querySelector(".lb-x").onclick = function () { lb.hidden = true; };
  lb.querySelector(".lb-p").onclick = function () { step(-1); };
  lb.querySelector(".lb-n").onclick = function () { step(1); };
  lb.addEventListener("click", function (e) { if (e.target === lb) lb.hidden = true; });
  document.addEventListener("keydown", function (e) {
    if (lb.hidden) return;
    if (e.key === "Escape") lb.hidden = true;
    if (e.key === "ArrowLeft") step(-1);
    if (e.key === "ArrowRight") step(1);
  });
})();
