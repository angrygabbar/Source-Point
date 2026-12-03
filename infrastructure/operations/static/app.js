"use strict";

const byId = id => document.getElementById(id);
let model;
let selectedApp;
let pendingOperation;
let toastTimer;
let polling = false;

function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== undefined && text !== null) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function add(parent, ...children) {
  parent.append(...children);
  return parent;
}

function link(text, url) {
  const item = node("a", text);
  item.href = url;
  item.target = "_blank";
  item.rel = "noopener";
  return item;
}

function actionButton(text, handler, disabled = false, className) {
  const item = node("button", text, className);
  item.disabled = disabled;
  item.type = "button";
  item.addEventListener("click", handler);
  return item;
}

function titleCase(value) {
  value = value.replaceAll("_", " ");
  return value.charAt(0).toUpperCase() + value.slice(1);
}

function status(text) {
  const tones = {
    Healthy: "good", Online: "good", Running: "good", Verified: "good",
    Maintenance: "warn", Idle: "warn", Busy: "pending", Verifying: "pending",
    Queued: "pending", Dispatching: "pending", Requested: "pending", "Awaiting approval": "pending",
    Degraded: "bad", Offline: "bad", Failed: "bad", "Needs attention": "bad", Unavailable: "bad",
    Critical: "bad", Warning: "warn", "Out of memory": "bad",
  };
  return node("span", text, "status " + (tones[text] || ""));
}

function number(value, digits = 0) {
  return Number.isFinite(value) ? value.toFixed(digits) : "—";
}

function unit(value, suffix, digits = 0) {
  return Number.isFinite(value) ? number(value, digits) + suffix : "—";
}

function date(value) {
  return new Intl.DateTimeFormat(undefined, {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
  }).format(new Date(typeof value === "number" ? value * 1000 : value));
}

function uptime(seconds) {
  if (!Number.isFinite(seconds)) return "—";
  const hours = Math.floor(seconds / 3600);
  return hours >= 24 ? Math.floor(hours / 24) + "d " + hours % 24 + "h" : hours + "h " + Math.floor(seconds / 60) % 60 + "m";
}

function volume(bytes) {
  if (!Number.isFinite(bytes)) return "—";
  if (bytes >= 1073741824) return unit(bytes / 1073741824, " GiB", 1);
  if (bytes >= 1048576) return unit(bytes / 1048576, " MiB", 1);
  return unit(bytes, " B");
}

function hostCard(label, value, detail, critical = false) {
  return add(node("div", null, critical ? "metric critical" : "metric"),
    node("p", label, "metric-label"), node("strong", value), node("p", detail));
}

function hostMetrics() {
  const h = model.host;
  const checks = model.applications.flatMap(app => app.probes);
  const passing = checks.filter(probe => probe.passed).length;
  const healthy = model.applications.filter(app => app.status === "Healthy").length;
  const total = model.applications.length;
  byId("host-metrics").replaceChildren(
    hostCard("Applications healthy", model.sampled_at ? healthy + " / " + total : "—",
      checks.length ? passing + " of " + checks.length + " route checks passing" : "Waiting for telemetry"),
    hostCard("Docker VM memory", unit(h.vm_memory_used_pct, "%", 1),
      Number.isFinite(h.vm_ram_available_gib) ? unit(h.vm_ram_available_gib, " GiB", 2) + " available" : "Availability unknown",
      h.vm_memory_used_pct >= 93),
    hostCard("Mac CPU busy", unit(100 - h.host_cpu_idle_pct, "%", 1),
      Number.isFinite(h.host_macos_memory_free_pct) ? unit(h.host_macos_memory_free_pct, "%") + " memory headroom" : "Headroom unknown"),
    hostCard("Mac SSD free", unit(h.host_disk_free_gib, " GiB", 1),
      h.host_thermal_warning_reported === 1 ? "macOS thermal warning" :
        h.host_thermal_warning_reported === 0 ? "No macOS thermal warning" : "Thermal status unknown",
      h.host_thermal_warning_reported === 1)
  );
}

function renderAttention() {
  const h = model.host;
  const issues = [];
  function addIssue(level, title, detail, target) {
    issues.push({ level, title, detail, target });
  }
  if (!model.sampled_at) addIssue("Unknown", "No recent telemetry", "The console has not received a fresh host sample", "infrastructure");
  if (h.vm_memory_used_pct >= 85) {
    const level = h.vm_memory_used_pct >= 93 ? "Critical" : "Warning";
    addIssue(level, "Docker VM memory pressure", unit(h.vm_memory_used_pct, "% used", 1) + " · " +
      unit(h.vm_ram_available_gib, " GiB RAM free", 2), "infrastructure");
  }
  if (h.host_disk_used_pct >= 80) addIssue(h.host_disk_used_pct >= 92 ? "Critical" : "Warning",
    "Mac data volume capacity", unit(h.host_disk_free_gib, " GiB available", 1), "infrastructure");
  if (h.host_macos_memory_free_pct <= 10) addIssue("Warning", "Mac memory headroom",
    unit(h.host_macos_memory_free_pct, "% estimated headroom"), "infrastructure");
  if (h.host_thermal_warning_reported === 1) addIssue("Warning", "macOS thermal warning",
    "The Mac is reporting a thermal limit", "infrastructure");
  if (model.sampled_at && h.docker_snapshot_available === 0) addIssue("Critical", "Container snapshot unavailable",
    "The collector could not read the Docker engine", "infrastructure");
  for (const app of model.applications) {
    const failures = app.probes.filter(probe => !probe.passed);
    if (app.status === "Needs attention") addIssue("Critical", app.name,
      app.last_operation?.detail || "Maintenance requires a follow-up check", app.id);
    else if (app.status === "Degraded") addIssue("Warning", app.name,
      failures.map(probe => probe.name).join(", ") + " failed", app.id);
    else if (app.runner === "Offline") addIssue("Warning", app.name + " runner offline", "The local runner process is absent", app.id);
  }
  const order = { Critical: 0, Warning: 1, Unknown: 2 };
  issues.sort((a, b) => order[a.level] - order[b.level]);
  byId("attention-count").textContent = String(issues.length);
  const list = byId("attention-list");
  if (!issues.length) {
    list.replaceChildren(add(node("div", null, "issue"),
      status("Healthy"), node("p", "No active alerts from the console’s health checks", "subtext")));
    return;
  }
  list.replaceChildren(...issues.map(({ level, title, detail, target }) => {
    const show = actionButton(title, () => {
      if (target === "infrastructure") location.hash = "infrastructure";
      else openDetails(target);
    }, false, "issue-link");
    return add(node("div", null, "issue"), status(level), show, node("p", detail, "subtext"));
  }));
}

function renderFleet() {
  const holding = document.activeElement?.dataset.fleet;
  const rows = model.applications.map(app => {
    const detail = actionButton(app.name, () => openDetails(app.id), false, "fleet-name");
    detail.dataset.fleet = app.id;
    const passing = app.probes.filter(probe => probe.passed).length;
    return add(node("div", null, "fleet-row"), detail, status(app.status),
      node("span", app.probes.length ? passing + " / " + app.probes.length : "—", "fleet-checks"));
  });
  byId("fleet-readiness").replaceChildren(...rows);
  if (holding) byId("fleet-readiness").querySelector('[data-fleet="' + holding + '"]')?.focus({ preventScroll: true });
}

function applicationActions(app) {
  const actions = node("div", null, "actions");
  if (!app.can_operate) return add(actions, node("span", "Controls disabled", "subtext"));
  ["start", "stop", "restart"].forEach(action => {
    const stopped = Boolean(app.maintenance);
    const disabled = Boolean(app.operation) || (action === "restart" && stopped) ||
      (action === "stop" && app.maintenance === "stopped") || (action === "start" && app.status === "Healthy");
    const button = actionButton(titleCase(action), () => openAction(app, action), disabled, action === "stop" ? "danger" : "");
    button.dataset.focus = app.id + "-" + action;
    actions.append(button);
  });
  return actions;
}

function renderApps() {
  const filter = byId("filter").value.trim().toLowerCase();
  const apps = model.applications.filter(app => app.name.toLowerCase().includes(filter));
  byId("fleet-summary").textContent = filter
    ? "Showing " + apps.length + " of " + model.applications.length + " applications"
    : model.applications.length + " applications";
  const table = node("table");
  const head = node("tr");
  ["Application", "State", "Runner", "Readiness", "Last deployment", "Operations"].forEach(label => {
    const cell = node("th", label);
    cell.scope = "col";
    head.append(cell);
  });
  table.append(add(node("thead"), head));
  const body = node("tbody");
  apps.forEach(app => {
    const title = actionButton(app.name, () => openDetails(app.id), false, "app-link");
    title.dataset.focus = app.id + "-details";
    const passing = app.probes.filter(probe => probe.passed).length;
    const checks = app.probes.length ? passing + " / " + app.probes.length + " passing" : "—";
    const release = app.deploy ? link("#" + app.deploy.number + " · " + date(app.deploy.time), app.deploy.url)
      : node("span", "—", "subtext");
    body.append(add(node("tr"), add(node("td"), title), add(node("td"), status(app.status)),
      add(node("td"), status(app.runner)), node("td", checks, "numeric"), add(node("td"), release),
      add(node("td"), applicationActions(app))));
  });
  const focus = document.activeElement?.dataset.focus;
  byId("applications-list").replaceChildren(apps.length ? add(table, body) : node("div", "No matching applications.", "panel"));
  if (focus) {
    const button = Array.from(body.querySelectorAll("[data-focus]")).find(item => item.dataset.focus === focus);
    if (button && !button.disabled) button.focus({ preventScroll: true });
  }
}

function definition(items) {
  return add(node("dl"), ...items.map(([label, value]) =>
    add(node("div"), node("dt", label), typeof value === "string" ? node("dd", value) : add(node("dd"), value))));
}

function renderInfrastructure() {
  const h = model.host;
  const mac = add(node("article", null, "panel"), node("h3", "Physical Mac mini"), definition([
    ["CPU busy", unit(100 - h.host_cpu_idle_pct, "%", 1)],
    ["User / system CPU", unit(h.host_cpu_user_pct, "%", 1) + " / " + unit(h.host_cpu_system_pct, "%", 1)],
    ["Load averages (1m · 5m · 15m)", [h.host_load_1m, h.host_load_5m, h.host_load_15m].map(value => number(value, 2)).join(" · ")],
    ["Installed memory", unit(h.host_ram_total_gib, " GiB", 1)],
    ["Memory headroom", unit(h.host_macos_memory_free_pct, "%")],
    ["Active / wired / compressed", [h.host_ram_active_gib, h.host_ram_wired_gib, h.host_ram_compressed_gib].map(value => unit(value, " GiB", 1)).join(" / ")],
    ["Swap used / available", unit(h.host_swap_used_gib, " GiB", 1) + " / " + unit(h.host_swap_free_gib, " GiB", 1)],
    ["Data volume available", unit(h.host_disk_free_gib, " GiB", 1) + " of " + unit(h.host_disk_total_gib, " GiB", 1)],
    ["SSD throughput", unit(h.host_ssd_io_mib_per_second, " MiB/s", 2)],
    ["Processes running / total", number(h.host_processes_running) + " / " + number(h.host_processes)],
    ["Uptime", uptime(h.host_uptime_seconds)],
    ["Thermal warnings", Number.isFinite(h.host_thermal_warning_reported) ? (h.host_thermal_warning_reported ? "Reported" : "None") : "Unknown"],
  ]));
  const vm = add(node("article", null, "panel"), node("h3", "OrbStack Docker VM"), definition([
    ["Runtime sample", status(h.vm_sample_available === 1 ? "Running" : "Unavailable")],
    ["Container snapshot", status(h.docker_snapshot_available === 1 ? "Running" : "Unavailable")],
    ["Resource samples", status(h.docker_resources_available === 1 ? "Running" : "Unavailable")],
    ["Memory used", unit(h.vm_memory_used_pct, "%", 1)],
    ["RAM available / allocated", unit(h.vm_ram_available_gib, " GiB", 2) + " / " + unit(h.vm_ram_total_gib, " GiB", 2)],
    ["Swap used / available", unit(h.vm_swap_used_gib, " GiB", 2) + " / " + unit(h.vm_swap_free_gib, " GiB", 2)],
    ["Swap writes", unit(h.vm_swap_out_mib_per_second, " MiB/s", 2)],
    ["Load average (1m)", number(h.vm_load_1m, 2)], ["Uptime", uptime(h.vm_uptime_seconds)],
  ]));
  const native = add(node("article", null, "panel"), node("h3", "Native services"));
  model.platform.forEach(item => {
    const right = add(node("div", null, "actions"), status(item.operation ? titleCase(item.operation.status) : item.status));
    if (item.can_operate) right.append(actionButton("Restart", () => openAction(item, "restart"), Boolean(item.operation)));
    native.append(add(node("div", null, "service-row"), node("span", item.name), right));
  });
  byId("infrastructure-list").replaceChildren(mac, vm, native);
}

function renderActivity() {
  const rows = model.history.map(item => {
    const left = add(node("div"), node("strong", titleCase(item.action) + " · " + item.name),
      node("p", item.reason), node("p", item.login + " · " + date(item.created_at), "subtext"));
    if (item.detail) left.append(node("p", item.detail, "subtext"));
    const right = add(node("div", null, "activity-result"), status(titleCase(item.status)));
    if (item.url) right.append(add(node("p"), link("View GitHub run ↗", item.url)));
    return add(node("article", null, "activity-row"), left, right);
  });
  byId("activity-list").replaceChildren(...(rows.length ? rows : [node("div", "No operations have been requested.", "panel subtext")]));
}

function openDetails(id) {
  selectedApp = id;
  renderDetails();
  byId("details-dialog").showModal();
}

function renderDetails() {
  const app = model.applications.find(item => item.id === selectedApp);
  if (!app) return;
  byId("details-title").textContent = app.name;
  const body = byId("app-details");
  const probes = app.probes.length ? definition(app.probes.map(probe => [
    probe.name,
    add(node("span", null, "probe-value"), status(probe.passed ? "Healthy" : "Failed"),
      node("span", probe.http_status > 0 ? "HTTP " + probe.http_status : "—", "subtext"),
      node("span", unit(probe.latency, " ms"), "numeric")),
  ])) : node("p", "No recent readiness data");
  const components = add(node("div", null, "components"), ...app.containers.map(component => {
    const state = component.running === 1 ? (component.health === 0 ? "Degraded" : "Running") : "Stopped";
    const stats = unit(component.cpu_pct, "% CPU", 1) + " · " + unit(component.memory_mib, " MiB RAM") +
      " · " + number(component.pids) + " processes · " + number(component.restarts) + " restarts";
    const card = add(node("div", null, "component-card"),
      add(node("div", null, "component-top"), node("strong", component.component), status(state)), node("p", stats, "subtext"));
    if (component.image_info) card.append(node("p", component.image_info, "subtext"));
    if (component.oom === 1) card.append(status("Out of memory"));
    if (component.running === 1) {
      card.append(node("p", "Network ↓ " + volume(component.network_rx_bytes_total) + " · ↑ " +
        volume(component.network_tx_bytes_total) + " · Disk read " + volume(component.block_read_bytes_total) +
        " · wrote " + volume(component.block_write_bytes_total), "subtext"));
    }
    return card;
  }));
  const last = app.last_operation;
  const latest = last ? add(node("span", null, "probe-value"), node("span", titleCase(last.action) + " · " + date(last.created_at)),
    status(titleCase(last.status)), last.url ? link("Run ↗", last.url) : node("span")) : "—";
  const controls = applicationActions(app);
  if (app.can_operate) {
    controls.append(actionButton("Verify runner", () => openAction(app, "verify"), Boolean(app.operation), "quiet"));
  }
  body.replaceChildren(definition([
    ["Application status", status(app.status)], ["Runner", app.runner_label + " · " + app.runner],
    ["Repository", link("Open GitHub ↗", app.repo)],
    ["Last successful deployment", app.deploy ? link("Run #" + app.deploy.number + " · " + date(app.deploy.time), app.deploy.url) : "—"],
    ["Last operation", latest],
  ]), controls, node("h3", "Readiness checks"), probes,
  node("h3", "Containers (" + app.containers.filter(item => item.running === 1).length + " running of " + app.containers.length + ")"),
  components);
}

function openAction(item, action) {
  pendingOperation = { target: item.id, action };
  byId("action-title").textContent = titleCase(action) + " " + item.name;
  const messages = {
    stop: "The selected app services will be stopped for maintenance. Its data volumes and shared services will stay online.",
    start: "The existing deployed containers will start. Maintenance clears after the readiness checks pass.",
    restart: "The selected services will restart using their current images. Expect a short interruption.",
    verify: "The assigned runner will inspect existing workloads and test readiness. This check makes no service changes.",
  };
  byId("action-impact").textContent = messages[action] + (item.impact ? " " + item.impact : "");
  byId("operation-form").reset();
  byId("action-error").hidden = true;
  const submit = byId("submit-action");
  submit.textContent = titleCase(action);
  submit.classList.toggle("danger", action === "stop");
  byId("action-dialog").showModal();
}

async function submit(event) {
  event.preventDefault();
  const submitButton = byId("submit-action");
  submitButton.disabled = true;
  byId("action-error").hidden = true;
  try {
    const response = await fetch("/api/operations", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": model.user.csrf },
      body: JSON.stringify({ ...pendingOperation, reason: byId("reason").value }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    byId("action-dialog").close();
    if (byId("details-dialog").open) byId("details-dialog").close();
    window.location.hash = "activity";
    byId("toast").textContent = "Operation requested. Follow its progress in Activity.";
    byId("toast").hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { byId("toast").hidden = true; }, 4500);
    await refresh();
  } catch (error) {
    byId("action-error").textContent = error.message || "The operation could not be requested.";
    byId("action-error").hidden = false;
  } finally {
    submitButton.disabled = false;
  }
}

function tabs() {
  const selected = ["overview", "applications", "infrastructure", "activity"].includes(location.hash.slice(1))
    ? location.hash.slice(1) : "overview";
  document.querySelectorAll(".views a").forEach(tab => {
    const id = tab.hash.slice(1);
    byId(id).hidden = id !== selected;
    if (id === selected) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  });
}

async function refresh() {
  if (polling) return;
  polling = true;
  try {
    const response = await fetch("/api/overview");
    if (response.status === 401 || response.status === 403) return window.location.replace("/");
    if (!response.ok) throw new Error("Live data is unavailable. The console will retry.");
    model = await response.json();
    byId("connection-error").hidden = true;
    byId("identity").textContent = model.demo ? "Admin preview" : model.user.login + " · " + model.user.role;
    byId("logout").hidden = model.demo;
    byId("environment").textContent = model.demo ? "Mac mini · Local preview" : "Mac mini · Production";
    byId("grafana").href = model.links.grafana;
    byId("new-relic").href = model.links.new_relic;
    hostMetrics();
    renderAttention();
    renderFleet();
    renderApps();
    renderInfrastructure();
    renderActivity();
    if (byId("details-dialog").open) renderDetails();
    byId("freshness").textContent = model.demo ? "Sample data · Operation simulator" :
      model.sampled_at ? "Sampled " + date(model.sampled_at) : "No fresh telemetry from the Mac mini";
  } catch (error) {
    byId("connection-error").textContent = error.message;
    byId("connection-error").hidden = false;
  } finally {
    polling = false;
  }
}

byId("filter").addEventListener("input", () => { if (model) renderApps(); });
byId("operation-form").addEventListener("submit", submit);
byId("close-details").addEventListener("click", () => byId("details-dialog").close());
byId("cancel-action").addEventListener("click", () => byId("action-dialog").close());
byId("dismiss-action").addEventListener("click", () => byId("action-dialog").close());
byId("logout").addEventListener("click", async () => {
  try {
    const response = await fetch("/auth/logout", { method: "POST", headers: { "X-CSRF-Token": model.user.csrf } });
    if (!response.ok && response.status !== 401) throw new Error("Could not sign out. Try again.");
    window.location.replace("/");
  } catch (error) {
    byId("connection-error").textContent = error.message;
    byId("connection-error").hidden = false;
  }
});
window.addEventListener("hashchange", () => {
  tabs();
  window.scrollTo(0, 0);
});
tabs();
refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 6000);
