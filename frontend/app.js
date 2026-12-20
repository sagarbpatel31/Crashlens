const state = {
  originalRawText: null,
  originalMeta: null,
  originalReport: null,
  currentReport: null,
  removed: [],
  counterfactual: null,
  savedDigest: null,
  apiKey: sessionStorage.getItem("crashlens-api-key") || "",
  briefing: null,
  aiAvailable: false,
  compare: null,
};

const $ = (selector) => document.querySelector(selector);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = text;
  return node;
}

function showToast(message, isError = false) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.className = `toast${isError ? " error" : ""}`;
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => toast.classList.add("hidden"), 3600);
}

function showError(message) {
  const banner = $("#error-banner");
  if (!message) {
    banner.classList.add("hidden");
    banner.textContent = "";
    return;
  }
  banner.textContent = message;
  banner.classList.remove("hidden");
}

function withAuthHeaders(options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.apiKey) headers["X-API-Key"] = state.apiKey;
  return { ...options, headers };
}

async function api(path, options = {}) {
  const response = await fetch(path, withAuthHeaders(options));
  const text = await response.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }
  if (!response.ok) {
    let detail = body && body.detail ? body.detail : body || `Request failed (${response.status})`;
    if (Array.isArray(detail)) {
      detail = detail.map((item) => `${(item.loc || []).join(".")}: ${item.msg}`).join("; ");
    } else if (typeof detail !== "string") {
      detail = JSON.stringify(detail);
    }
    throw new Error(detail);
  }
  return body;
}

async function apiText(path, options = {}) {
  const response = await fetch(path, withAuthHeaders({ cache: "no-store", ...options }));
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return response.text();
}

const ARRAY_EVIDENCE = new Set(["worker", "supervisor", "signals", "oom_events", "clock_probes", "collection_issues"]);

function removablePointer(pointer) {
  if (!pointer || typeof pointer !== "string") return null;
  const parts = pointer.split("/").slice(1);
  const arrays = ARRAY_EVIDENCE;
  if (parts.length === 3 && arrays.has(parts[0]) && /^(0|[1-9][0-9]*)$/.test(parts[1])) {
    return `/${parts[0]}/${parts[1]}`;
  }
  if (parts.length === 2 && arrays.has(parts[0]) && /^(0|[1-9][0-9]*)$/.test(parts[1])) return pointer;
  if (parts.length === 2 && parts[0] === "runtime" &&
      ["StartedAt", "FinishedAt", "ExitCode", "OOMKilled"].includes(parts[1])) return pointer;
  if (pointer === "/runtime" || pointer === "/input" || pointer === "/provenance") return pointer;
  if (parts.length === 2 && parts[0] === "provenance" &&
      ["capture_sha256", "image_id", "environment"].includes(parts[1])) return pointer;
  return null;
}

function toOriginalPointer(pointer, removed) {
  const parts = pointer.split("/").slice(1);
  if (parts.length === 2 && ARRAY_EVIDENCE.has(parts[0]) && /^[0-9]+$/.test(parts[1])) {
    const removedIndices = removed
      .filter((item) => item.startsWith(`/${parts[0]}/`))
      .map((item) => item.split("/")[2])
      .filter((index) => /^[0-9]+$/.test(index))
      .map(Number)
      .sort((a, b) => a - b);
    let original = Number(parts[1]);
    for (const index of removedIndices) {
      if (index <= original) original += 1;
    }
    return `/${parts[0]}/${original}`;
  }
  return pointer;
}

function formatStamp(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toISOString().replace("T", " ").replace("Z", " UTC");
}

function formatExactStamp(value) {
  if (!value) return "—";
  return value.replace("T", " ").replace("Z", " UTC");
}

function verdictLabel(verdict) {
  return {
    oom: "OOM",
    deadline: "Deadline",
    conflicting_evidence: "Conflicting",
    insufficient_evidence: "Insufficient",
    healthy: "Healthy",
  }[verdict] || verdict || "Unknown";
}

function renderRemoved() {
  const list = $("#removed-list");
  list.replaceChildren();
  if (!state.removed.length) {
    list.append(el("p", "empty", "None. Remove an evidence pointer to test whether the conclusion still holds."));
    return;
  }
  state.removed.forEach((pointer) => {
    const chip = el("div", "removed-chip");
    chip.append(el("span", "", pointer));
    const restore = el("button", "chip-btn", "Restore");
    restore.title = `Restore ${pointer}`;
    restore.addEventListener("click", () => restoreEvidence(pointer));
    chip.append(restore);
    list.append(chip);
  });
}

function renderTimeline(report) {
  const list = $("#timeline-list");
  list.replaceChildren();
  if (!report.timeline.length) {
    list.append(el("p", "empty", "No timestamped records were captured."));
    return;
  }
  report.timeline.forEach((entry) => {
    const item = el("div", `timeline-item ${entry.kind}`);
    item.append(el("div", "timeline-time", formatExactStamp(entry.at)));
    item.append(el("div", "clock-badge", entry.clock.replace("_", " ")));
    const main = el("div");
    main.append(el("div", "timeline-kind", entry.kind.replaceAll("_", " ")));
    main.append(el("div", "timeline-pointer", entry.pointer));
    item.append(main);
    const pointer = removablePointer(entry.pointer);
    if (pointer) {
      const button = el("button", "ghost", "Remove");
      button.title = `Re-analyze without ${pointer}`;
      button.addEventListener("click", () => removeEvidence(pointer));
      item.append(button);
    } else {
      item.append(el("span"));
    }
    list.append(item);
  });
}

function renderProof(checks) {
  const list = $("#proof-list");
  list.replaceChildren();
  if (!checks || !checks.length) {
    list.append(el("p", "empty", "No rule trace was produced."));
    return;
  }
  checks.forEach((check) => {
    const item = el("div", "proof-item");
    const head = el("div", "proof-head");
    head.append(el("span", `proof-status ${check.status}`, check.status));
    head.append(el("span", "proof-label", check.label));
    item.append(head);
    item.append(el("div", "proof-observation", check.observation));
    if (check.pointers && check.pointers.length) {
      const pointers = el("div", "pointer-chips");
      check.pointers.forEach((pointer) => pointers.append(el("span", "pointer-chip", pointer)));
      item.append(pointers);
    }
    list.append(item);
  });
}

function renderCitations(report, target, className, emptyText) {
  const list = $(target);
  list.replaceChildren();
  if (!report.length) {
    list.append(el("p", "empty", emptyText));
    return;
  }
  report.forEach((citation) => {
    const item = el("div", `citation-item ${className}`);
    item.append(el("div", "citation-pointer", citation.pointer));
    item.append(el("div", "citation-observation", citation.observation));
    const pointer = removablePointer(citation.pointer);
    if (pointer) {
      const button = el("button", "ghost", "Remove");
      button.title = `Re-analyze without ${pointer}`;
      button.addEventListener("click", () => removeEvidence(pointer));
      item.append(button);
    } else {
      item.append(el("span"));
    }
    list.append(item);
  });
}

function renderReport() {
  const report = state.currentReport;
  if (!report || !state.originalRawText) return;
  $("#empty-state").classList.add("hidden");
  $("#compare-view").classList.add("hidden");
  $("#report-view").classList.remove("hidden");

  const badge = $("#verdict-badge");
  badge.className = `verdict-badge ${report.verdict}`;
  badge.textContent = verdictLabel(report.verdict);

  const meta = $("#run-meta");
  meta.replaceChildren();
  meta.append(el("div", "", "Run "), el("code", "", report.run_id));
  meta.append(el("div", "", "Container "), el("code", "", report.container_id));

  const scenario = state.originalMeta && state.originalMeta.scenario;
  const synthetic = typeof scenario === "string" && scenario.toLowerCase().includes("synthetic");
  $("#synthetic-banner").classList.toggle("hidden", !synthetic);

  $("#verdict-reason").textContent = report.reason;
  $("#next-check").textContent = report.next_check;
  renderRemoved();

  const banner = $("#counterfactual-banner");
  if (state.removed.length && state.counterfactual) {
    banner.classList.remove("hidden");
    banner.classList.toggle("unchanged", !state.counterfactual.verdict_changed);
    banner.replaceChildren();
    banner.append(el("strong", "", state.counterfactual.verdict_changed ? "Conclusion changed. " : "Conclusion unchanged. "));
    banner.append(document.createTextNode(state.counterfactual.summary));
  } else {
    banner.classList.add("hidden");
  }

  $("#reset-counterfactual").classList.toggle("hidden", !state.removed.length);
  $("#save-run").disabled = Boolean(state.savedDigest);
  $("#save-run").textContent = state.savedDigest ? "Saved" : "Save run";

  renderTimeline(report);
  renderProof(report.checks);
  renderCitations(report.citations, "#citation-list", "", "No citations were produced.");
  renderCitations(report.limitations, "#limitation-list", "limitation", "No limitations were reported.");
  $("#raw-bundle").textContent = state.originalRawText;
  renderBriefing();
}

function renderBriefing() {
  const empty = $("#briefing-empty");
  const button = $("#generate-briefing");
  const content = $("#briefing-content");
  if (!state.briefing) {
    content.classList.add("hidden");
    empty.classList.remove("hidden");
    if (state.aiAvailable) {
      empty.textContent = "Generate a grounded operator summary and remediation checklist. Fireworks explains the evidence; it cannot change the verdict.";
      button.textContent = "Generate briefing";
      button.disabled = false;
    } else {
      empty.textContent = "Fireworks briefing is not configured on this server. Set FIREWORKS_API_KEY to enable grounded operator briefings.";
      button.textContent = "Fireworks not configured";
      button.disabled = true;
    }
    return;
  }
  const briefing = state.briefing;
  empty.classList.add("hidden");
  content.classList.remove("hidden");
  button.textContent = "Regenerate briefing";
  button.disabled = false;
  const metaParts = [
    "Fireworks",
    briefing.served_model || briefing.model,
    `${briefing.latency_ms} ms`,
    `Verdict fixed: ${verdictLabel(briefing.verdict)}`,
  ];
  if (briefing.usage && briefing.usage.total_tokens !== null && briefing.usage.total_tokens !== undefined) {
    metaParts.push(`${briefing.usage.total_tokens} tokens`);
  }
  if (briefing.removed_pointers && briefing.removed_pointers.length) {
    metaParts.push(`Counterfactual: ${briefing.removed_pointers.join(", ")}`);
  }
  $("#briefing-meta").textContent = metaParts.join(" · ");
  $("#briefing-summary").textContent = briefing.summary;
  $("#briefing-impact").textContent = briefing.impact;
  const steps = $("#briefing-steps");
  steps.replaceChildren();
  briefing.remediation_steps.forEach((step) => steps.append(el("li", "", step)));
  const caveats = $("#briefing-caveats");
  caveats.replaceChildren();
  if (briefing.caveats.length) {
    briefing.caveats.forEach((caveat) => caveats.append(el("li", "", caveat)));
  } else {
    caveats.append(el("li", "", "No additional caveats reported."));
  }
  const pointers = $("#briefing-pointers");
  pointers.replaceChildren();
  if (briefing.cited_pointers.length) {
    briefing.cited_pointers.forEach((pointer) => pointers.append(el("span", "pointer-chip", pointer)));
  } else {
    pointers.append(el("span", "empty", "No evidence pointers cited."));
  }
}

function setBundleAndReport(rawText, report, savedDigest = null) {
  state.originalRawText = rawText;
  state.originalMeta = JSON.parse(rawText);
  state.originalReport = report;
  state.currentReport = report;
  state.removed = [];
  state.counterfactual = null;
  state.savedDigest = savedDigest;
  state.briefing = null;
  showError("");
  renderReport();
}

async function analyzeRaw(rawText) {
  try {
    JSON.parse(rawText);
  } catch (error) {
    showError(`Invalid JSON: ${error.message}`);
    return;
  }
  try {
    const report = await api("/api/v1/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: rawText,
    });
    setBundleAndReport(rawText, report);
    showToast(`Analyzed ${report.run_id.slice(0, 12)} — ${verdictLabel(report.verdict)}`);
  } catch (error) {
    showError(error.message);
  }
}

async function applyRemovals(pointers) {
  const unique = [...new Set(pointers)];
  if (!unique.length) {
    resetCounterfactual();
    return;
  }
  const params = new URLSearchParams();
  unique.forEach((pointer) => params.append("without", pointer));
  try {
    const result = await api(`/api/v1/counterfactual?${params.toString()}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: state.originalRawText,
    });
    state.removed = result.removed_pointers;
    state.counterfactual = result;
    state.currentReport = result.counterfactual;
    state.savedDigest = null;
    state.briefing = null;
    renderReport();
    showToast(result.verdict_changed ? "Verdict changed" : "Verdict unchanged");
  } catch (error) {
    showError(error.message);
  }
}

async function removeEvidence(pointer) {
  if (!state.originalRawText) return;
  const original = toOriginalPointer(pointer, state.removed);
  if (state.removed.includes(original)) {
    showToast("Evidence already removed");
    return;
  }
  await applyRemovals([...state.removed, original]);
}

async function restoreEvidence(pointer) {
  await applyRemovals(state.removed.filter((item) => item !== pointer));
}

function resetCounterfactual() {
  if (!state.originalReport) return;
  state.currentReport = state.originalReport;
  state.removed = [];
  state.counterfactual = null;
  state.briefing = null;
  renderReport();
}

async function generateBriefing() {
  if (!state.originalRawText || !state.aiAvailable) return;
  const params = new URLSearchParams();
  state.removed.forEach((pointer) => params.append("without", pointer));
  const suffix = params.toString() ? `?${params.toString()}` : "";
  const button = $("#generate-briefing");
  button.disabled = true;
  button.textContent = "Generating briefing…";
  try {
    state.briefing = await api(`/api/v1/briefing${suffix}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: state.originalRawText,
    });
    renderBriefing();
    showToast("Fireworks briefing generated");
  } catch (error) {
    state.briefing = null;
    renderBriefing();
    showError(error.message);
  }
}

async function downloadReport() {
  if (!state.originalRawText || !state.currentReport) return;
  const params = new URLSearchParams();
  state.removed.forEach((pointer) => params.append("without", pointer));
  const suffix = params.toString() ? `?${params.toString()}` : "";
  try {
    const markdown = await apiText(`/api/v1/export${suffix}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: state.originalRawText,
    });
    const blob = new Blob([markdown], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `crashlens-${state.currentReport.run_id}.md`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    showToast("Markdown report downloaded");
  } catch (error) {
    showError(error.message);
  }
}

async function saveRun() {
  if (!state.originalRawText || state.savedDigest) return;
  try {
    const stored = await api("/api/v1/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: state.originalRawText,
    });
    state.savedDigest = stored.summary.bundle_sha256;
    renderReport();
    await refreshRuns();
    showToast("Saved run to history");
  } catch (error) {
    showError(error.message);
  }
}

async function openSavedRun(digest) {
  try {
    const stored = await api(`/api/v1/runs/${digest}`);
    const rawText = await apiText(`/api/v1/runs/${digest}/bundle`);
    setBundleAndReport(rawText, stored.report, digest);
    await refreshRuns();
  } catch (error) {
    showError(error.message);
  }
}

function populateCompareSelects(runs) {
  const leftSelect = $("#compare-left");
  const rightSelect = $("#compare-right");
  const previousLeft = leftSelect.value;
  const previousRight = rightSelect.value;
  leftSelect.replaceChildren();
  rightSelect.replaceChildren();
  runs.forEach((run) => {
    const label = `${run.run_id.slice(0, 12)} · ${verdictLabel(run.verdict)} · ${run.bundle_sha256.slice(0, 8)}`;
    const option = el("option", "", label);
    option.value = run.bundle_sha256;
    leftSelect.append(option);
    const option2 = el("option", "", label);
    option2.value = run.bundle_sha256;
    rightSelect.append(option2);
  });
  if (runs.some((run) => run.bundle_sha256 === previousLeft)) leftSelect.value = previousLeft;
  if (runs.some((run) => run.bundle_sha256 === previousRight)) rightSelect.value = previousRight;
  else if (runs.length > 1) rightSelect.selectedIndex = 1;
  $("#compare-runs").disabled = runs.length < 2;
}

function renderCompare(result) {
  $("#empty-state").classList.add("hidden");
  $("#report-view").classList.add("hidden");
  $("#compare-view").classList.remove("hidden");
  $("#compare-summary").textContent = result.summary;
  const cards = $("#compare-cards");
  cards.replaceChildren();
  [["Left", result.left], ["Right", result.right]].forEach(([label, side]) => {
    const card = el("article", "panel compare-card");
    const head = el("div", "compare-card-head");
    head.append(el("span", "pill", label));
    head.append(el("div", `verdict-badge ${side.verdict}`, verdictLabel(side.verdict)));
    card.append(head);
    const meta = el("div", "run-meta");
    meta.append(el("code", "", side.run_id));
    meta.append(el("span", "", ` · ${side.bundle_sha256.slice(0, 12)}`));
    card.append(meta);
    card.append(el("p", "lead", side.reason));
    const metrics = [
      ["Exit code", side.exit_code === null ? "—" : side.exit_code],
      ["OOMKilled", side.oom_killed === null ? "—" : String(side.oom_killed)],
      ["Duration", side.duration_ms === null ? "—" : `${side.duration_ms} ms`],
      ["Signals", side.signal_count],
      ["Supervisor", side.supervisor_kinds.length ? side.supervisor_kinds.join(", ") : "none"],
      ["OOM events", side.oom_event_count],
      ["Completion records", side.completion_records === null ? "none" : side.completion_records],
      ["Warnings", side.warning_messages.length ? side.warning_messages.join(" | ") : "none"],
      ["Limitations", side.limitations.length],
      ["Collection issues", side.collection_issue_count],
      ["Image ID", side.image_id || "—"],
    ];
    const dl = el("dl", "compare-metrics");
    metrics.forEach(([key, value]) => {
      dl.append(el("dt", "", key));
      dl.append(el("dd", "", String(value)));
    });
    card.append(dl);
    const open = el("button", "secondary", "Open incident");
    open.addEventListener("click", () => openSavedRun(side.bundle_sha256));
    card.append(open);
    cards.append(card);
  });
  const differences = $("#compare-differences");
  differences.replaceChildren();
  if (!result.differences.length) {
    differences.append(el("p", "empty", "No evidence differences were detected."));
  } else {
    result.differences.forEach((difference) => {
      const row = el("div", "diff-row");
      row.append(el("div", "diff-field", difference.field));
      row.append(el("div", "diff-side", `Left: ${difference.left}`));
      row.append(el("div", "diff-side", `Right: ${difference.right}`));
      differences.append(row);
    });
  }
}

async function compareRuns() {
  const left = $("#compare-left").value;
  const right = $("#compare-right").value;
  if (!left || !right) {
    showError("Select two saved runs to compare.");
    return;
  }
  try {
    const result = await api(`/api/v1/compare?left=${encodeURIComponent(left)}&right=${encodeURIComponent(right)}`);
    state.compare = result;
    renderCompare(result);
    showToast("Comparison ready");
  } catch (error) {
    showError(error.message);
  }
}

function closeCompare() {
  $("#compare-view").classList.add("hidden");
  if (state.currentReport && state.originalRawText) {
    $("#report-view").classList.remove("hidden");
  } else {
    $("#empty-state").classList.remove("hidden");
  }
}

async function refreshRuns() {
  const list = $("#run-list");
  try {
    const runs = await api("/api/v1/runs");
    list.replaceChildren();
    populateCompareSelects(runs);
    if (!runs.length) {
      list.append(el("p", "empty", "No saved runs yet."));
      return;
    }
    runs.forEach((run) => {
      const button = el("button", "run-item");
      if (run.bundle_sha256 === state.savedDigest) button.classList.add("active");
      const text = el("div");
      text.append(el("div", "", run.run_id.slice(0, 16)));
      text.append(el("small", "", `${formatStamp(run.created_at)} · ${run.bundle_sha256.slice(0, 12)}`));
      const verdict = el("span", `mini-verdict verdict-badge ${run.verdict}`, verdictLabel(run.verdict));
      verdict.style.padding = "4px 8px";
      verdict.style.fontSize = "9px";
      button.append(text, verdict);
      button.addEventListener("click", () => openSavedRun(run.bundle_sha256));
      list.append(button);
    });
  } catch (error) {
    list.replaceChildren(el("p", "empty", error.message));
  }
}

function bindEvents() {
  $("#bundle-file").addEventListener("change", async (event) => {
    const file = event.target.files[0];
    if (!file) return;
    if (file.size > 8 * 1024 * 1024) {
      showError("Bundle exceeds the 8 MiB limit.");
      return;
    }
    await analyzeRaw(await file.text());
    event.target.value = "";
  });

  $("#load-sample").addEventListener("click", async () => {
    try {
      const path = $("#demo-select").value;
      const response = await fetch(`${path}?t=${Date.now()}`, { cache: "no-store" });
      if (!response.ok) throw new Error("Could not load the synthetic demo.");
      await analyzeRaw(await response.text());
    } catch (error) {
      showError(error.message);
    }
  });

  $("#save-run").addEventListener("click", saveRun);
  $("#generate-briefing").addEventListener("click", generateBriefing);
  $("#download-report").addEventListener("click", downloadReport);
  $("#compare-runs").addEventListener("click", compareRuns);
  $("#close-compare").addEventListener("click", closeCompare);
  $("#reset-counterfactual").addEventListener("click", resetCounterfactual);
  $("#refresh-runs").addEventListener("click", refreshRuns);

  const saveApiKey = async () => {
    state.apiKey = $("#api-key").value.trim();
    if (state.apiKey) sessionStorage.setItem("crashlens-api-key", state.apiKey);
    else sessionStorage.removeItem("crashlens-api-key");
    showError("");
    await refreshRuns();
    showToast(state.apiKey ? "API key updated" : "API key cleared");
  };
  $("#save-api-key").addEventListener("click", saveApiKey);
  $("#api-key").addEventListener("keydown", (event) => {
    if (event.key === "Enter") saveApiKey();
  });

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((other) => {
        other.classList.toggle("active", other === tab);
        other.setAttribute("aria-selected", other === tab ? "true" : "false");
      });
      document.querySelectorAll(".tab-panel").forEach((panel) => {
        panel.classList.toggle("active", panel.id === `tab-${tab.dataset.tab}`);
      });
    });
  });
}

async function init() {
  bindEvents();
  const status = $("#api-status");
  try {
    const health = await api("/healthz");
    state.aiAvailable = Boolean(health.ai_briefing);
    status.textContent = "API online";
    status.classList.add("online");
    if (health.auth_required) {
      $("#auth-panel").classList.remove("hidden");
      $("#api-key").value = state.apiKey;
      if (!state.apiKey) {
        showError("This API requires an X-API-Key. Enter it under API access.");
        return;
      }
    }
  } catch (error) {
    status.textContent = "API offline";
    status.classList.add("offline");
    showError(error.message);
    return;
  }
  await refreshRuns();
}

init();
