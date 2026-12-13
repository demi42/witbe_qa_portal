/* Planner: the search box, status chips, version suggestions and the ⋯ menu. The pages work as links without it. */
(function () {
  "use strict";
  var q = document.getElementById("pl-q"), drop = document.getElementById("pl-drop");
  var items = JSON.parse((document.getElementById("pl-items") || { textContent: "[]" }).textContent);
  var filter = null, hits = [], at = 0, SHOWN = 8;

  function esc(t) { var d = document.createElement("div"); d.textContent = t == null ? "" : String(t); return d.innerHTML; }
  function close() { if (drop) { drop.classList.remove("open"); q.setAttribute("aria-expanded", "false"); } }
  function mark() { drop.querySelectorAll("[role=option]").forEach(function (o, i) { o.setAttribute("aria-selected", i === at); }); }

  function search() {
    var words = q.value.toLowerCase().split(/\s+/).filter(Boolean);
    var found = items.filter(function (x) {
      var text = (x.name + " " + x.detail + " " + x.id).toLowerCase();
      return (!filter || filter.indexOf(x.status) >= 0) && words.every(function (w) { return text.indexOf(w) >= 0; });
    });
    hits = found.slice(0, SHOWN); at = 0;
    drop.innerHTML = hits.length ? hits.map(function (x, i) {
      return '<a role="option" href="?id=' + x.id + '" aria-selected="' + (i === 0) + '"><b>' + esc(x.name) + "</b><small>" + esc(x.detail) + "</small></a>";
    }).join("") + (found.length > SHOWN ? '<div class="pl-more">' + (found.length - SHOWN) + " more: type to narrow</div>" : "")
      : '<div class="pl-more">No ' + esc(q.dataset.one) + ' matches. <a href="?new=1">Make a new one?</a></div>';
    drop.classList.add("open"); q.setAttribute("aria-expanded", "true");
  }

  if (q) {
    q.addEventListener("input", search);
    q.addEventListener("focus", function () { if (q.value || filter) search(); });
    q.addEventListener("keydown", function (e) {
      if ((e.key === "ArrowDown" || e.key === "ArrowUp") && hits.length) {
        e.preventDefault(); at = (at + (e.key === "ArrowDown" ? 1 : hits.length - 1)) % hits.length; mark();
      } else if (e.key === "Enter" && hits[at] && drop.classList.contains("open")) {
        e.preventDefault(); window.location.href = "?id=" + hits[at].id;
      } else if (e.key === "Escape") close();
    });
  }

  document.querySelectorAll("[data-filter]").forEach(function (b) {
    b.addEventListener("click", function () {
      var on = b.getAttribute("aria-pressed") !== "true";
      document.querySelectorAll("[data-filter]").forEach(function (o) { o.setAttribute("aria-pressed", "false"); });
      b.setAttribute("aria-pressed", on);
      filter = on ? b.dataset.filter.split(" ") : null;
      q.placeholder = on ? b.textContent.replace(/\d+$/, "").trim() + " " + q.dataset.one + "s: type to narrow" : "Find a " + q.dataset.one + "…";
      q.focus(); search();
    });
  });

  // a suggested value fills the field next to it
  document.querySelectorAll("[data-fill]").forEach(function (b) {
    b.addEventListener("click", function () { var f = document.getElementById(b.dataset.fill); f.value = b.dataset.value; f.focus(); });
  });

  // ticked scripts or tests: All / None, and how many tests the cycle gets
  document.querySelectorAll("[data-pick]").forEach(function (box) {
    var form = box.closest("form"), runs = form.querySelector("[data-runs]"), out = form.querySelector("[data-count]");
    var boxes = Array.prototype.slice.call(box.querySelectorAll("input[type=checkbox]"));
    function count() {
      var n = boxes.filter(function (b) { return b.checked; }).length, each = runs ? Number(runs.value) || 1 : 1;
      out.textContent = n + " of " + boxes.length + " ticked" + (each > 1 ? " × " + each + " = " + n * each + " runs" : "");
    }
    box.querySelectorAll("[data-all]").forEach(function (b) {
      b.addEventListener("click", function () { boxes.forEach(function (x) { x.checked = !!b.dataset.all; }); count(); });
    });
    form.addEventListener("input", count);
    count();
  });

  // clicks elsewhere close the search list and an open ⋯ menu
  document.addEventListener("click", function (e) {
    if (drop && !e.target.closest(".pl-box,[data-filter]")) close();
    document.querySelectorAll("details.pl-menu[open]").forEach(function (d) { if (!d.contains(e.target)) d.open = false; });
  });
})();
