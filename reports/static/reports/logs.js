// Steps page: search, "only failures", debug lines, open/close all, and a picture viewer.
(function () {
  var root = document.getElementById("lg");
  if (!root) return;
  var q = document.getElementById("lg-q"), onlyFail = document.getElementById("lg-fail"),
      debug = document.getElementById("lg-debug"), hits = document.getElementById("lg-hits");
  var blocks = Array.prototype.slice.call(root.querySelectorAll("details.blk"));

  function lines(block) {  // its own lines, not those of the steps inside it
    return Array.prototype.filter.call(block.querySelectorAll(".ln"), function (l) {
      return l.closest("details.blk") === block;
    });
  }

  function apply() {
    var text = q.value.trim().toLowerCase(), failOnly = onlyFail.checked, found = 0;
    root.classList.toggle("show-debug", debug.checked);
    // innermost first, so a step knows whether a step inside it still shows
    blocks.slice().reverse().forEach(function (b) {
      var any = false;
      lines(b).forEach(function (l) {
        var match = !text || l.textContent.toLowerCase().indexOf(text) >= 0;
        var show = match && (!failOnly || l.classList.contains("bad"));
        l.classList.toggle("hit", !!text && match);
        l.hidden = !show;
        if (show && (debug.checked || !l.classList.contains("dbg"))) any = true;
        if (show && text) found++;
      });
      var inner = Array.prototype.some.call(b.querySelectorAll("details.blk"), function (c) { return !c.hidden; });
      var title = b.querySelector("summary").textContent.toLowerCase();
      var keep = !text && !failOnly ? true : any || inner || (!!text && title.indexOf(text) >= 0 && !failOnly);
      b.hidden = !keep;
      if ((text || failOnly) && keep) b.open = true;
    });
    root.querySelectorAll("section.ph").forEach(function (p) {
      p.hidden = !p.querySelector("details.blk:not([hidden])");
    });
    hits.textContent = text ? found + " line" + (found === 1 ? "" : "s") : "";
  }
  [q, onlyFail, debug].forEach(function (el) { el.addEventListener("input", apply); });

  document.querySelectorAll("[data-all]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      blocks.forEach(function (b) { b.open = btn.dataset.all === "open"; });
    });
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
  function shots() { return Array.prototype.slice.call(document.querySelectorAll("a.shot-a")); }
  function show(a) {
    var all = shots();
    at = all.indexOf(a);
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
