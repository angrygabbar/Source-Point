"use strict";

(() => {
  const chart = document.getElementById("capacity-chart");
  const context = chart.getContext("2d");
  const period = document.getElementById("trend-period");
  const info = document.getElementById("chart-detail");
  const heading = document.getElementById("trend-heading");
  const seriesButtons = document.querySelectorAll("[data-series]");
  const byTime = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" });
  const signals = {
    docker: { name: "Docker memory used", color: "#edb874", fill: "#edb87418", ticks: [75, 85, 93, 100] },
    mac: { name: "Mac CPU busy", color: "#89dbc7", fill: "#89dbc718", ticks: [0, 25, 50, 75, 100] },
  };
  let series = "docker";
  let report;
  let inspected = null;
  let requestCount = 0;
  let plot;

  function detail(points) {
    if (inspected !== null) {
      const [time, value] = points[inspected];
      info.textContent = byTime.format(new Date(time * 1000)) + " · " + value.toFixed(1) + "%";
      return;
    }
    const values = points.map(point => point[1]);
    info.textContent = "Low " + Math.min(...values).toFixed(1) + "% · High " + Math.max(...values).toFixed(1) + "%";
    if (series === "docker") info.textContent += " · Warning at 85% · Critical at 93%";
  }

  function render() {
    const signal = signals[series];
    heading.textContent = signal.name;
    const points = report?.series[series] ?? [];
    const width = chart.clientWidth;
    const height = chart.clientHeight;
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    if (!width || !height) return;
    chart.width = Math.round(width * ratio);
    chart.height = Math.round(height * ratio);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.font = "11px ui-monospace, monospace";
    if (!points.length) {
      context.fillStyle = "#a8b2bf";
      context.textAlign = "center";
      context.fillText(report ? "No samples in this period" : "Loading capacity history…", width / 2, height / 2);
      info.textContent = report?.available === false ? "The telemetry store is unavailable" : "";
      plot = undefined;
      return;
    }

    const left = 36;
    const right = width - 12;
    const top = 14;
    const bottom = height - 28;
    const min = Math.min(signal.ticks[0], Math.floor(Math.min(...points.map(point => point[1])) / 10) * 10);
    const timeWidth = Math.max(1, report.end - report.start);
    const x = timestamp => left + (timestamp - report.start) * (right - left) / timeWidth;
    const y = value => bottom - (value - min) * (bottom - top) / (100 - min);
    plot = { start: report.start, end: report.end, left, right };

    context.textAlign = "right";
    context.textBaseline = "middle";
    const ticks = min < signal.ticks[0] ? [min, ...signal.ticks] : signal.ticks;
    for (const tick of ticks) {
      const threshold = series === "docker" && (tick === 85 || tick === 93);
      context.strokeStyle = threshold ? "#796549" : "#333b44";
      context.setLineDash(threshold ? [4, 4] : []);
      context.beginPath();
      context.moveTo(left, y(tick));
      context.lineTo(right, y(tick));
      context.stroke();
      context.fillStyle = threshold ? "#e5bd8a" : "#a8b2bf";
      context.fillText(String(tick) + "%", left - 6, y(tick));
    }
    context.setLineDash([]);
    context.textBaseline = "alphabetic";
    context.fillStyle = "#a8b2bf";
    const axis = width > 440 ? [0, 0.25, 0.5, 0.75, 1] : [0, 0.5, 1];
    for (const share of axis) {
      context.textAlign = share === 0 ? "left" : share === 1 ? "right" : "center";
      const time = report.start + share * timeWidth;
      context.fillText(byTime.format(new Date(time * 1000)), x(time), height - 7);
    }

    const segments = [];
    for (const point of points) {
      const current = segments.at(-1);
      if (!current || point[0] - current.at(-1)[0] > report.step * 1.5) segments.push([point]);
      else current.push(point);
    }
    for (const segment of segments) {
      const first = segment[0];
      const last = segment.at(-1);
      context.beginPath();
      context.moveTo(x(first[0]), y(first[1]));
      for (const [ts, value] of segment.slice(1)) context.lineTo(x(ts), y(value));
      context.lineTo(x(last[0]), bottom);
      context.lineTo(x(first[0]), bottom);
      context.closePath();
      context.fillStyle = signal.fill;
      context.fill();
      context.beginPath();
      context.moveTo(x(first[0]), y(first[1]));
      for (const [ts, value] of segment.slice(1)) context.lineTo(x(ts), y(value));
      context.strokeStyle = signal.color;
      context.lineWidth = 2;
      context.stroke();
      if (segment.length === 1) {
        context.beginPath();
        context.arc(x(first[0]), y(first[1]), 3, 0, 2 * Math.PI);
        context.fillStyle = signal.color;
        context.fill();
      }
    }

    if (inspected !== null) {
      const [ts, value] = points[inspected];
      context.strokeStyle = "#8996a7";
      context.lineWidth = 1;
      context.beginPath();
      context.moveTo(x(ts), top);
      context.lineTo(x(ts), bottom);
      context.stroke();
      context.beginPath();
      context.arc(x(ts), y(value), 4, 0, 2 * Math.PI);
      context.fillStyle = signal.color;
      context.fill();
    }
    detail(points);
  }

  async function load() {
    const sequence = ++requestCount;
    try {
      const response = await fetch("/api/trends?" + new URLSearchParams({ period: period.value }));
      if (!response.ok) throw Error("History unavailable");
      const value = await response.json();
      if (sequence !== requestCount) return;
      report = value;
    } catch {
      if (sequence !== requestCount) return;
      report = { available: false, series: {} };
    }
    inspected = null;
    render();
  }

  function inspectPointer(event) {
    const points = report?.series[series] ?? [];
    if (!plot || !points.length) return;
    const offset = event.clientX - chart.getBoundingClientRect().left;
    const fraction = Math.max(0, Math.min(1, (offset - plot.left) / (plot.right - plot.left)));
    const time = plot.start + fraction * (plot.end - plot.start);
    let nearest = 0;
    for (let i = 1; i < points.length; i++) {
      if (Math.abs(points[i][0] - time) < Math.abs(points[nearest][0] - time)) nearest = i;
    }
    if (nearest === inspected) return;
    inspected = nearest;
    render();
  }

  for (const button of seriesButtons) {
    button.addEventListener("click", () => {
      series = button.dataset.series;
      inspected = null;
      for (const option of seriesButtons) option.setAttribute("aria-pressed", String(option === button));
      render();
    });
  }
  chart.addEventListener("pointerdown", inspectPointer);
  chart.addEventListener("pointermove", event => { if (event.pointerType === "mouse") inspectPointer(event); });
  chart.addEventListener("pointerleave", event => {
    if (event.pointerType === "mouse") { inspected = null; render(); }
  });
  chart.addEventListener("keydown", event => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    const points = report?.series[series] ?? [];
    if (!points.length) return;
    event.preventDefault();
    inspected = inspected === null ? points.length - 1
      : Math.max(0, Math.min(points.length - 1, inspected + (event.key === "ArrowLeft" ? -1 : 1)));
    render();
  });
  new ResizeObserver(render).observe(chart);
  period.addEventListener("change", load);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
  setInterval(() => { if (!document.hidden && !document.getElementById("overview").hidden && inspected === null) load(); }, 60000);
  render();
  load();
})();
