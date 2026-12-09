/* Compare page: a donut per build, the pass rate per day between them, and the test list's tools. */
(function () {
  "use strict";
  var data = JSON.parse(document.getElementById("cmp-data").textContent);
  var css = getComputedStyle(document.documentElement), c = function (n) { return css.getPropertyValue(n).trim(); };
  var C = { P: c("--pass"), F: c("--fail"), I: c("--inc"), W: c("--wait"), ink: c("--ink"), ink2: c("--ink2"),
            ink3: c("--ink3"), line: c("--line"), card: c("--card"), a: c("--cmp-a"), b: c("--cmp-b") };
  var NAMES = { P: "Passed", F: "Failed", I: "Incomplete", W: "Not run" };
  var tip = { backgroundColor: C.card, borderColor: C.line, textStyle: { color: C.ink },
              extraCssText: "border-radius:10px;box-shadow:0 6px 20px rgba(0,0,0,.12)" };
  var pct = function (r) { return r === null ? "—" : r.toFixed(r >= 99 && r < 100 ? 1 : 0) + "%"; };
  var charts = [];

  if (window.echarts) {
    data.sides.forEach(function (s, i) {
      var el = document.getElementById("donut-" + i);
      if (!el) return;
      var k = s.counts, total = k.P + k.F + k.I + k.W, ch = echarts.init(el, null, { renderer: "svg" });
      ch.setOption(total ? {
        tooltip: Object.assign({ trigger: "item", formatter: "{b}: <b>{c}</b> ({d}%)" }, tip),
        title: { text: pct(s.rate), subtext: total + " tests" + (s.p1 ? " · P1 failed" : ""), left: "center", top: "36%",
                 textStyle: { fontSize: 26, fontWeight: 700, color: C.ink },
                 subtextStyle: { fontSize: 11, color: s.p1 ? C.F : C.ink3 } },
        series: [{ type: "pie", radius: ["64%", "86%"], padAngle: 2, itemStyle: { borderRadius: 6 }, label: { show: false },
                   animationType: "expansion", animationDuration: 800,
                   data: ["P", "F", "I", "W"].filter(function (x) { return k[x]; }).map(function (x) {
                     return { name: NAMES[x], value: k[x], itemStyle: { color: C[x] } }; }) }]
      } : { graphic: { type: "text", left: "center", top: "middle", style: { text: "No results", fill: C.ink3 } } });
      charts.push(ch);
    });

    var el = document.getElementById("history"), h = data.history;
    if (el && h.length) {
      var ch = echarts.init(el, null, { renderer: "svg" });
      var line = function (name, key, color, dashed) {
        return { name: name, type: "line", connectNulls: true, symbol: "circle", symbolSize: 8, smooth: 0.25,
                 lineStyle: { width: dashed ? 1.5 : 3, color: color, type: dashed ? "dashed" : "solid" },
                 itemStyle: { color: color, borderColor: C.card, borderWidth: 2 },
                 data: h.map(function (p) { return p[key] === null ? "-" : p[key]; }) };
      };
      var series = [line(data.a, "a", C.a)];
      if (data.b) series.push(line(data.b, "b", C.b));
      if (h.some(function (p) { return p.rest !== null; })) series.push(line("Other builds", "rest", C.ink3, true));
      ch.setOption({
        legend: { top: 0, right: 0, textStyle: { color: C.ink2 }, itemWidth: 16, itemHeight: 8 },
        grid: { left: 6, right: 16, top: 30, bottom: 4, containLabel: true },
        tooltip: Object.assign({ trigger: "axis", formatter: function (ps) {
          var p = h[ps[0].dataIndex];
          return "<b>" + p.label + "</b><br>" + ps.map(function (s) {
            var v = s.value === "-" || s.value === undefined ? "no run" : s.value + "%";
            var extra = s.seriesName === "Other builds" && p.rest_builds ? " <small>(" + p.rest_builds.join(", ") + ")</small>" : "";
            return s.marker + s.seriesName + ": <b>" + v + "</b>" + extra;
          }).join("<br>");
        } }, tip),
        xAxis: { type: "category", data: h.map(function (p) { return p.label; }), axisTick: { show: false },
                 axisLine: { lineStyle: { color: C.line } }, axisLabel: { color: C.ink2, fontSize: 11 } },
        yAxis: { type: "value", min: function (v) { return Math.max(0, Math.floor((v.min - 5) / 10) * 10); }, max: 100,
                 axisLabel: { color: C.ink3, formatter: "{value}%" }, splitLine: { lineStyle: { color: C.line, type: "dashed" } } },
        series: series
      });
      ch.on("click", function (p) { window.location.href = "/?d=" + h[p.dataIndex].day + "#release"; });
      charts.push(ch);
    }
    window.addEventListener("resize", function () { charts.forEach(function (x) { x.resize(); }); });
  }

  // test list: only changes, open/close all, a feature row in the table opens its section
  var list = document.getElementById("cmp-list"), only = document.getElementById("cmp-changed");
  function apply() {
    list.querySelectorAll("details").forEach(function (d) {
      var shown = 0;
      d.querySelectorAll("tr[data-change]").forEach(function (tr) {
        var keep = !only.checked || tr.dataset.bad || ["broken", "fixed", "still"].indexOf(tr.dataset.change) >= 0;
        tr.hidden = !keep;
        if (keep) shown++;
      });
      d.hidden = !shown;
    });
  }
  if (only) only.addEventListener("change", apply);
  document.querySelectorAll("[data-all]").forEach(function (b) {
    b.addEventListener("click", function () {
      list.querySelectorAll("details").forEach(function (d) { d.open = b.dataset.all === "1"; });
    });
  });
  document.querySelectorAll("[data-open]").forEach(function (a) {
    a.addEventListener("click", function () {
      var d = document.getElementById(a.dataset.open);
      if (d) { d.hidden = false; d.open = true; }
    });
  });
})();
