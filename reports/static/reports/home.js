/* Home page: one tab at a time, three charts. Numbers come from the page (#tab-data); colours from style.css. */
(function () {
  "use strict";
  var data = JSON.parse(document.getElementById("tab-data").textContent);
  var TABS = [].concat.apply([], data);
  var bar = document.getElementById("tabs");
  if (!TABS.length || !bar) return;

  var css = getComputedStyle(document.documentElement), c = function (n) { return css.getPropertyValue(n).trim(); };
  var C = { P: c("--pass"), F: c("--fail"), I: c("--inc"), W: c("--wait"), ink: c("--ink"), ink2: c("--ink2"),
            ink3: c("--ink3"), line: c("--line"), card: c("--card"), accent: c("--accent") };
  var NAMES = { P: "Passed", F: "Failed", I: "Incomplete", W: "Not run" };
  var tip = { backgroundColor: C.card, borderColor: C.line, textStyle: { color: C.ink },
              extraCssText: "border-radius:10px;box-shadow:0 6px 20px rgba(0,0,0,.12)" };
  var pct = function (r) { return r === null ? "—" : r.toFixed(r >= 99 && r < 100 ? 1 : 0) + "%"; };
  var empty = function (text) {
    return { graphic: { type: "text", left: "center", top: "middle", style: { text: text, fill: C.ink3, fontSize: 13 } } };
  };
  var pill = document.getElementById("pill"), view = document.getElementById("view");
  var charts = {}, current = null;

  if (window.echarts) {
    ["donut", "diff", "trend"].forEach(function (id) {
      var ch = echarts.init(document.getElementById(id), null, { renderer: "svg" });
      ch.on("click", function (p) { if (p.data && p.data.url) window.location.href = p.data.url; });
      charts[id] = ch;
    });
  }

  function draw(tab) {
    var k = tab.counts, total = k.P + k.F + k.I + k.W;
    document.getElementById("when").textContent = tab.when;
    document.getElementById("difftitle").innerHTML = (tab.vs ? "Change vs " + tab.vs : "Change") + " <span>per feature, pts</span>";
    document.getElementById("trendtitle").innerHTML = (tab.matrix ? "PIN matrix" : "Pass rate per day") + (tab.details ? ' <a href="' + tab.details + '">' + (tab.id === "release" && tab.vs ? "Compare builds ›" : "Details ›") + '</a>' : "");
    // Watershed: its PIN matrix (server-rendered, each cell opens its run) in place of the trend
    var matrix = document.getElementById("matrix"), trendBox = document.getElementById("trend");
    matrix.innerHTML = tab.matrix || "";
    matrix.hidden = !tab.matrix;
    trendBox.hidden = !!tab.matrix;
    // the build picker only steers Release; every other tab compares days, weeks or runs
    var picker = document.getElementById("build");
    if (picker) picker.hidden = tab.id !== "release";
    document.getElementById("nums").innerHTML = ["P", "F", "I", "W"].map(function (s) {
      var inner = '<small><i style="background:' + C[s] + '"></i>' + NAMES[s] + "</small><b>" + k[s] + "</b>";
      return tab.urls[s] ? '<a class="num" href="' + tab.urls[s] + '">' + inner + "</a>" : '<span class="num">' + inner + "</span>";
    }).join("") + (tab.flaky ? '<span class="num"><small>Flaky</small><b>' + tab.flaky + "</b></span>" : "");
    if (!window.echarts) return;

    charts.donut.setOption(!total ? empty("No results " + (tab.when ? "on " + tab.when : "yet")) : {
      tooltip: Object.assign({ trigger: "item", formatter: "{b}: <b>{c}</b> ({d}%)" }, tip),
      title: { text: pct(tab.rate), subtext: total + " tests" + (tab.p1 ? " · P1 failed" : ""), left: "center", top: "39%",
               textStyle: { fontSize: 34, fontWeight: 700, color: C.ink },
               subtextStyle: { fontSize: 12, color: tab.p1 ? C.F : C.ink3, fontWeight: tab.p1 ? 700 : 400 } },
      series: [{ type: "pie", radius: ["62%", "84%"], center: ["50%", "50%"], padAngle: 2, itemStyle: { borderRadius: 7 },
                 label: { show: false }, emphasis: { scale: true, scaleSize: 5 }, animationType: "expansion",
                 animationDuration: 900, animationEasing: "cubicOut",
                 data: ["P", "F", "I", "W"].filter(function (s) { return k[s]; }).map(function (s) {
                   return { name: NAMES[s], value: k[s], url: tab.urls[s], itemStyle: { color: C[s] } };
                 }) }]
    }, true);

    var diff = tab.diff;
    // room for the value label beside the longest bar
    var maxAbs = diff.reduce(function (m, x) { return Math.max(m, Math.abs(x.value) * 1.4 + 3); }, 5);
    charts.diff.setOption(diff.length ? {
      grid: { left: 8, right: 40, top: 8, bottom: 8, containLabel: true },
      tooltip: Object.assign({ trigger: "item", formatter: function (p) {
        return p.name + ": <b>" + (p.value > 0 ? "+" : "") + p.value + " pts</b>"; } }, tip),
      xAxis: { type: "value", min: -maxAbs, max: maxAbs, axisLabel: { show: false }, splitLine: { show: false }, axisLine: { show: false } },
      yAxis: { type: "category", data: diff.map(function (x) { return x.name; }), axisTick: { show: false },
               axisLine: { lineStyle: { color: C.line } }, axisLabel: { color: C.ink2, fontSize: 12, width: 150, overflow: "truncate" } },
      series: [{ type: "bar", barMaxWidth: 22, animationDuration: 800, animationDelay: function (j) { return j * 60; },
                 label: { show: true, color: C.ink, fontWeight: 600, fontSize: 12,
                          formatter: function (p) { return (p.value > 0 ? "+" : "") + p.value; } },
                 markLine: { silent: true, symbol: "none", lineStyle: { color: C.ink3, width: 1 }, label: { show: false }, data: [{ xAxis: 0 }] },
                 data: diff.map(function (x) {
                   var v = x.value;
                   return { value: v, url: x.url, label: { position: v < 0 ? "left" : "right" },
                            itemStyle: { color: v > 0 ? C.P : v < 0 ? C.F : C.W, borderRadius: v >= 0 ? [0, 6, 6, 0] : [6, 0, 0, 6] } };
                 }) }]
    } : empty(tab.vs ? "Nothing to compare with " + tab.vs : "No earlier run to compare with yet"), true);

    if (tab.matrix) return;
    var trend = tab.trend;
    var rates = trend.map(function (p) { return p.rate; }).filter(function (r) { return r !== null; });
    var low = Math.max(0, Math.floor(Math.min.apply(null, rates.concat([100])) / 5) * 5 - 5);
    var step = 100 - low > 40 ? 20 : 100 - low > 20 ? 10 : 5;
    low = Math.floor(low / step) * step;
    // a day without a result is a gap; the picked day is the big dot; a dot opens that day
    charts.trend.resize();
    charts.trend.setOption(trend.some(function (p) { return p.rate !== null; }) ? {
      grid: { left: 8, right: 30, top: 24, bottom: 6, containLabel: true },
      tooltip: Object.assign({ trigger: "axis", valueFormatter: function (v) { return v === null || v === "-" || v === undefined ? "no result" : v + "%"; } }, tip),
      xAxis: { type: "category", data: trend.map(function (p) { return p.build ? p.label + "\n{b|" + p.build + "}" : p.label; }),
               boundaryGap: trend.length < 2, axisTick: { show: false }, axisLine: { lineStyle: { color: C.line } },
               axisLabel: { color: C.ink2, interval: 0, fontSize: 11, lineHeight: 16, rich: { b: { color: C.ink3, fontSize: 11 } } } },
      yAxis: { type: "value", min: low, max: 100, interval: step,
               axisLabel: { color: C.ink3, formatter: "{value}%" }, splitLine: { lineStyle: { color: C.line, type: "dashed" } } },
      series: [{ type: "line", smooth: 0.35, symbol: "circle", symbolSize: 9,
                 data: trend.map(function (p) {
                   return p.rate === null ? "-" : { value: p.rate, url: p.url, symbolSize: p.selected ? 16 : 9 };
                 }),
                 lineStyle: { width: 3, color: C.accent }, itemStyle: { color: C.accent, borderColor: C.card, borderWidth: 2 },
                 areaStyle: { color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [{ offset: 0, color: C.accent + "55" }, { offset: 1, color: C.accent + "00" }]) },
                 label: { show: true, position: "top", color: C.ink, fontWeight: 600, fontSize: 11, formatter: function (p) { return p.value === "-" || p.value == null ? "" : p.value + "%"; } },
                 animationDuration: 1100, animationEasing: "cubicOut",
                 markLine: { silent: true, symbol: "none", data: [{ yAxis: 95 }], lineStyle: { color: C.P, type: "dashed" },
                             label: { formatter: "95%", color: C.P, position: "insideEndTop" } } }]
    } : empty("No result in these 10 days"), true);
  }

  function place(b) { pill.style.left = b.offsetLeft + "px"; pill.style.width = b.offsetWidth + "px"; }

  function show(id, focus) {
    var tab = TABS.filter(function (t) { return t.id === id; })[0] || TABS[0];
    current = tab.id;
    bar.querySelectorAll("button").forEach(function (b) {
      var on = b.dataset.id === tab.id;
      b.setAttribute("aria-selected", on);
      b.tabIndex = on ? 0 : -1;
      if (on) { place(b); if (focus) b.focus(); b.scrollIntoView({ block: "nearest", inline: "nearest" }); }
    });
    view.classList.remove("fade"); void view.offsetWidth; view.classList.add("fade");
    draw(tab);
    history.replaceState(null, "", location.pathname + location.search + "#" + tab.id);
  }

  bar.querySelectorAll("button").forEach(function (b) { b.addEventListener("click", function () { show(b.dataset.id, true); }); });
  bar.addEventListener("keydown", function (e) {
    var ids = TABS.map(function (t) { return t.id; }), i = ids.indexOf(current);
    if (e.key === "ArrowRight") show(ids[(i + 1) % ids.length], true);
    if (e.key === "ArrowLeft") show(ids[(i - 1 + ids.length) % ids.length], true);
  });
  // scope links, "Latest" and the build picker keep the open tab
  document.querySelectorAll("#scope a, #latest").forEach(function (a) {
    a.addEventListener("click", function () { a.href = a.href.split("#")[0] + "#" + current; });
  });
  document.querySelectorAll(".hm-build select").forEach(function (s) {
    s.addEventListener("change", function () { s.form.action = "#" + current; }, true);
  });
  // the Compare menu closes on a click outside it or Escape
  var cmp = document.getElementById("cmp");
  if (cmp) {
    document.addEventListener("click", function (e) { if (cmp.open && !cmp.contains(e.target)) cmp.open = false; });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && cmp.open) { cmp.open = false; cmp.querySelector("summary").focus(); } });
  }
  // resizing only re-fits the charts and the pill; it doesn't replay the animation
  window.addEventListener("resize", function () {
    Object.keys(charts).forEach(function (k) { charts[k].resize(); });
    var on = bar.querySelector("[aria-selected=true]");
    if (on) place(on);
  });

  show(location.hash.slice(1));
})();
