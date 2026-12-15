const adminState = {
  filterStatus: "all",
  search: "",
  filterKeyId: "",
  logFilter: "all",
  logLimit: 40,
  keys: [],
  logs: [],
  presence: null,
  liveFilter: "online",
  alertKeyIds: new Set(),
  storage: "",
  lastLoadedAt: 0,
  sheetKeyId: "",
  deleteArmedUntil: 0,
  refreshTimer: null,
  loading: false,
  ragScope: "all",
  ragHistory: [],
  ragBusy: false,
};

const $ = (id) => document.getElementById(id);

const aels = {
  themeToggleBtn: $("themeToggleBtn"),
  logoutBtn: $("logoutBtn"),
  loginCard: $("loginCard"),
  loginForm: $("loginForm"),
  adminDashboard: $("adminDashboard"),
  adminPasswordInput: $("adminPasswordInput"),
  adminConfigWarn: $("adminConfigWarn"),
  loginError: $("loginError"),
  loginBtn: $("loginBtn"),
  ephemeralWarn: $("ephemeralWarn"),
  admMeta: $("admMeta"),
  statPending: $("statPending"),
  statActive: $("statActive"),
  statRevoked: $("statRevoked"),
  statRuns: $("statRuns"),
  statIpAlerts: $("statIpAlerts"),
  statIpAlertsLabel: $("statIpAlertsLabel"),
  autoRefreshToggle: $("autoRefreshToggle"),
  refreshAdminBtn: $("refreshAdminBtn"),
  newKeyBtn: $("newKeyBtn"),
  keysCount: $("keysCount"),
  logsCount: $("logsCount"),
  panelKeys: $("admPanelKeys"),
  panelLogs: $("admPanelLogs"),
  panelLive: $("admPanelLive"),
  panelAssistant: $("admPanelAssistant"),
  assistantScopes: $("assistantScopes"),
  assistantCorpusMeta: $("assistantCorpusMeta"),
  assistantClearBtn: $("assistantClearBtn"),
  assistantMessages: $("assistantMessages"),
  assistantForm: $("assistantForm"),
  assistantInput: $("assistantInput"),
  assistantSendBtn: $("assistantSendBtn"),
  statOnline: $("statOnline"),
  liveCount: $("liveCount"),
  liveOnline: $("liveOnline"),
  liveOnlineSub: $("liveOnlineSub"),
  liveRunning: $("liveRunning"),
  liveToday: $("liveToday"),
  liveChart: $("liveChart"),
  liveChartPeak: $("liveChartPeak"),
  liveFilters: $("liveFilters"),
  liveList: $("liveList"),
  keySearch: $("keySearch"),
  statusFilters: $("statusFilters"),
  keysList: $("keysList"),
  logFilters: $("logFilters"),
  logKeyFilter: $("logKeyFilter"),
  logFilterLabel: $("logFilterLabel"),
  clearLogFilterBtn: $("clearLogFilterBtn"),
  logsList: $("logsList"),
  toastRegion: $("toastRegion"),
  keySheet: $("keySheet"),
  keySheetAvatar: $("keySheetAvatar"),
  keySheetTitle: $("keySheetTitle"),
  keySheetSub: $("keySheetSub"),
  keySheetStatus: $("keySheetStatus"),
  keySheetPrimary: $("keySheetPrimary"),
  keySheetDetails: $("keySheetDetails"),
  keySheetIps: $("keySheetIps"),
  sheetMaxRuns: $("sheetMaxRuns"),
  sheetMaxIps: $("sheetMaxIps"),
  sheetSaveBtn: $("sheetSaveBtn"),
  sheetResetIpsBtn: $("sheetResetIpsBtn"),
  sheetLogsBtn: $("sheetLogsBtn"),
  sheetRevokeBtn: $("sheetRevokeBtn"),
  sheetDeleteBtn: $("sheetDeleteBtn"),
  sheetDeleteHint: $("sheetDeleteHint"),
  newKeySheet: $("newKeySheet"),
  newKeyForm: $("newKeyForm"),
  newKeyFields: $("newKeyFields"),
  newKeyLabel: $("newKeyLabel"),
  newKeyMaxIps: $("newKeyMaxIps"),
  newKeyMaxRuns: $("newKeyMaxRuns"),
  issueKeyBtn: $("issueKeyBtn"),
  issuedKeyResult: $("issuedKeyResult"),
  issuedKeyValue: $("issuedKeyValue"),
  copyIssuedKeyBtn: $("copyIssuedKeyBtn"),
};

const STATUS_ORDER = { pending: 0, active: 1, revoked: 2 };
const STATUS_PILL = { active: "pill-ok", pending: "pill-warn", revoked: "pill-err" };

// ---------- Utilities ----------

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtTime(ts) {
  if (!ts) return "-";
  return new Date(ts * 1000).toLocaleString();
}

function relTime(ts) {
  if (!ts) return "Never";
  const diff = Math.max(0, Date.now() / 1000 - ts);
  if (diff < 45) return "Just now";
  if (diff < 3600) return `${Math.round(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)}h ago`;
  if (diff < 86400 * 7) return `${Math.round(diff / 86400)}d ago`;
  return new Date(ts * 1000).toLocaleDateString();
}

function cap(str) {
  const s = String(str || "");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

function initial(label) {
  const ch = String(label || "?").trim().charAt(0);
  return ch ? ch.toUpperCase() : "?";
}

async function readJsonSafe(res) {
  const raw = await res.text();
  try {
    return JSON.parse(raw);
  } catch {
    const snippet = raw.replace(/\s+/g, " ").trim().slice(0, 180);
    return {
      ok: false,
      error: snippet
        ? `Server returned non-JSON HTTP ${res.status}: ${snippet}`
        : `Server returned empty HTTP ${res.status} response.`,
    };
  }
}

function toast(message, tone = "info", ms = 3200) {
  const item = document.createElement("div");
  item.className = `toast toast-${tone}`;
  item.textContent = message;
  aels.toastRegion.appendChild(item);
  while (aels.toastRegion.children.length > 3) {
    aels.toastRegion.removeChild(aels.toastRegion.firstElementChild);
  }
  const dismiss = () => {
    item.classList.add("is-leaving");
    setTimeout(() => item.remove(), 200);
  };
  item.addEventListener("click", dismiss);
  setTimeout(dismiss, tone === "error" ? 6000 : ms);
}

function setBusy(btn, busy, label = "") {
  if (!btn) return;
  if (busy) {
    if (!btn.dataset.idleLabel) btn.dataset.idleLabel = btn.innerHTML;
    if (label) btn.textContent = label;
    btn.classList.add("is-loading");
    btn.disabled = true;
  } else {
    if (btn.dataset.idleLabel) btn.innerHTML = btn.dataset.idleLabel;
    delete btn.dataset.idleLabel;
    btn.classList.remove("is-loading");
    btn.disabled = false;
  }
}

function anyDialogOpen() {
  return Boolean(document.querySelector("dialog[open]"));
}

// ---------- Theme ----------

function applyTheme(theme) {
  const mode = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = mode;
  aels.themeToggleBtn.textContent = mode === "light" ? "Dark" : "Light";
  try {
    localStorage.setItem("gform_theme", mode);
  } catch {
    // Ignore
  }
}

aels.themeToggleBtn.addEventListener("click", () => {
  applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
});

try {
  let savedTheme = localStorage.getItem("gform_theme");
  if (!savedTheme) {
    const prefersLight = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
    savedTheme = prefersLight ? "light" : "dark";
  }
  applyTheme(savedTheme);
} catch {
  applyTheme("dark");
}

// ---------- API ----------

async function patchKey(keyId, payload, successMsg, btn) {
  setBusy(btn, true);
  try {
    const res = await fetch(`/api/admin/keys/${encodeURIComponent(keyId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await readJsonSafe(res);
    if (res.status === 401) {
      showLoggedOut();
      return false;
    }
    if (!res.ok || !data.ok) {
      toast(data.error || "Update failed.", "error");
      return false;
    }
    if (successMsg) toast(successMsg, "ok");
    await loadOverview();
    return true;
  } catch (err) {
    toast(`Network error: ${err}`, "error");
    return false;
  } finally {
    setBusy(btn, false);
  }
}

async function loadOverview() {
  if (adminState.loading) return;
  adminState.loading = true;
  aels.refreshAdminBtn.classList.add("is-spinning");
  try {
    const qs = adminState.filterKeyId ? `?key_id=${encodeURIComponent(adminState.filterKeyId)}` : "";
    const res = await fetch(`/api/admin/overview${qs}`);
    if (res.status === 401) {
      showLoggedOut();
      return;
    }
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) {
      toast(data.error || "Could not load dashboard.", "error");
      return;
    }

    aels.ephemeralWarn.classList.toggle("hidden", !data.ephemeral_warning);
    aels.statPending.textContent = String(data.stats.pending_keys);
    aels.statActive.textContent = String(data.stats.active_keys);
    aels.statRevoked.textContent = String(data.stats.revoked_keys);
    aels.statRuns.textContent = Number(data.stats.total_runs_used || 0).toLocaleString();
    aels.statIpAlerts.textContent = String(data.stats.ip_violations);
    aels.statIpAlertsLabel.textContent = data.stats.ip_violations === 1 ? "IP alert" : "IP alerts";
    aels.statPending.parentElement.classList.toggle("is-attention", data.stats.pending_keys > 0);
    aels.statIpAlerts.parentElement.classList.toggle("is-attention", data.stats.ip_violations > 0);

    adminState.keys = data.keys || [];
    adminState.logs = data.logs || [];
    adminState.presence = data.presence && !data.presence.error ? data.presence : null;
    adminState.storage = data.storage || "";
    adminState.lastLoadedAt = Date.now();
    if (!adminState.filterKeyId) {
      adminState.alertKeyIds = new Set(
        adminState.logs.filter((lg) => lg.status === "blocked_ip_mismatch").map((lg) => lg.key_id)
      );
    }
    aels.keysCount.textContent = String(adminState.keys.length);
    aels.logsCount.textContent = String(adminState.logs.length);
    if (aels.assistantCorpusMeta) {
      const onCnt = adminState.presence ? Number(adminState.presence.online || 0) : 0;
      aels.assistantCorpusMeta.textContent = `${adminState.keys.length} keys · ${adminState.logs.length} logs · ${onCnt} online · ${adminState.storage || "-"}`;
    }
    renderMeta();
    renderKeys();
    renderLogs();
    renderLive();
    if (aels.keySheet.open) renderKeySheet();
  } catch (err) {
    toast(`Network error: ${err}`, "error");
  } finally {
    adminState.loading = false;
    aels.refreshAdminBtn.classList.remove("is-spinning");
  }
}

function renderMeta() {
  const time = adminState.lastLoadedAt
    ? new Date(adminState.lastLoadedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : "-";
  aels.admMeta.textContent = `${adminState.storage || "-"} · Updated ${time}`;
}

// ---------- Keys ----------

function filteredKeys() {
  const q = adminState.search.trim().toLowerCase();
  return adminState.keys
    .filter((k) => adminState.filterStatus === "all" || k.status === adminState.filterStatus)
    .filter((k) => {
      if (!q) return true;
      const hay = [k.label, k.key_prefix, k.key_id, k.last_ip, k.requested_ip, ...(k.bound_ips || [])]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    })
    .sort((a, b) => {
      const so = (STATUS_ORDER[a.status] ?? 9) - (STATUS_ORDER[b.status] ?? 9);
      if (so) return so;
      return (b.last_used_at || b.created_at || 0) - (a.last_used_at || a.created_at || 0);
    });
}

function renderKeys() {
  const keys = filteredKeys();
  if (!keys.length) {
    const msg = adminState.keys.length
      ? "No keys match this filter."
      : "No keys yet. Users can request one from the app, or issue one with New key.";
    aels.keysList.innerHTML = `<div class="adm-empty">${esc(msg)}</div>`;
    return;
  }
  aels.keysList.innerHTML = keys
    .map((k) => {
      const runsPct = k.max_runs > 0 ? Math.min(100, Math.round((k.runs_used / k.max_runs) * 100)) : 0;
      const runsText = k.max_runs > 0 ? `${k.runs_used} / ${k.max_runs}` : `${k.runs_used} / ∞`;
      const ipsText = `${(k.bound_ips || []).length} / ${k.max_ips > 0 ? k.max_ips : "∞"}`;
      const hasAlert = adminState.alertKeyIds.has(k.key_id);
      const seenTs = k.last_used_at || 0;
      const actions =
        k.status === "pending"
          ? `<button type="button" class="btn btn-primary btn-sm" data-act="approve">Approve</button>
             <button type="button" class="btn btn-ghost btn-sm" data-act="reject">Reject</button>`
          : "";
      return `
        <article class="key-item is-${esc(k.status)} ${hasAlert ? "has-alert" : ""}" data-id="${esc(k.key_id)}">
          <button type="button" class="key-main" data-act="manage" aria-label="Manage ${esc(k.label || k.key_prefix)}">
            <span class="adm-avatar" aria-hidden="true">${esc(initial(k.label))}</span>
            <span class="key-name">
              <strong>${esc(k.label || "(unnamed)")}</strong>
              <span class="mono">${esc(k.key_prefix)}</span>
            </span>
            <span class="key-chev" aria-hidden="true"></span>
          </button>
          <div class="key-status">
            <span class="pill ${STATUS_PILL[k.status] || ""}">${esc(cap(k.status))}</span>
            ${hasAlert ? '<span class="pill pill-err">IP alert</span>' : ""}
          </div>
          <div class="key-stat key-runs">
            <span class="key-k">Runs</span>
            <span class="key-v">${esc(runsText)}</span>
            ${k.max_runs > 0 ? `<span class="mini-bar ${runsPct >= 90 ? "is-high" : ""}"><i style="width:${runsPct}%"></i></span>` : ""}
          </div>
          <div class="key-stat">
            <span class="key-k">IPs</span>
            <span class="key-v">${esc(ipsText)}</span>
          </div>
          <div class="key-stat">
            <span class="key-k">Seen</span>
            <span class="key-v" title="${esc(seenTs ? fmtTime(seenTs) : "Never used")}">${esc(relTime(seenTs))}</span>
          </div>
          <div class="key-actions">
            ${actions}
            <button type="button" class="btn btn-ghost btn-sm key-manage" data-act="manage">Manage</button>
          </div>
        </article>`;
    })
    .join("");
}

aels.keysList.addEventListener("click", (e) => {
  const item = e.target.closest(".key-item");
  if (!item) return;
  // Tapping anywhere on a card (outside its buttons) opens the manage sheet.
  const btn = e.target.closest("[data-act]") || item.querySelector('.key-main[data-act="manage"]');
  const key = adminState.keys.find((k) => k.key_id === item?.dataset.id);
  if (!key) return;
  const act = btn.dataset.act;
  if (act === "manage") openKeySheet(key.key_id);
  if (act === "approve") patchKey(key.key_id, { status: "active" }, `Approved ${key.label || key.key_prefix}.`, btn);
  if (act === "reject") patchKey(key.key_id, { status: "revoked" }, `Rejected ${key.label || key.key_prefix}.`, btn);
});

aels.keySearch.addEventListener("input", () => {
  adminState.search = aels.keySearch.value;
  renderKeys();
});

function setStatusFilter(status) {
  adminState.filterStatus = status;
  aels.statusFilters.querySelectorAll("[data-status]").forEach((b) => {
    const on = b.dataset.status === status;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
  renderKeys();
}

aels.statusFilters.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-status]");
  if (btn) setStatusFilter(btn.dataset.status);
});

// ---------- Key sheet ----------

function sheetKey() {
  return adminState.keys.find((k) => k.key_id === adminState.sheetKeyId) || null;
}

function openKeySheet(keyId) {
  adminState.sheetKeyId = keyId;
  adminState.deleteArmedUntil = 0;
  const k = sheetKey();
  if (!k) return;
  aels.sheetMaxRuns.value = String(k.max_runs ?? 0);
  aels.sheetMaxIps.value = String(k.max_ips ?? 0);
  renderKeySheet();
  aels.keySheet.showModal();
}

function renderKeySheet() {
  const k = sheetKey();
  if (!k) {
    if (aels.keySheet.open) aels.keySheet.close();
    return;
  }
  aels.keySheetAvatar.textContent = initial(k.label);
  aels.keySheetTitle.textContent = k.label || "(unnamed)";
  aels.keySheetSub.textContent = `${k.key_prefix} · ${k.key_id}`;
  aels.keySheetStatus.className = `pill ${STATUS_PILL[k.status] || ""}`;
  aels.keySheetStatus.textContent = cap(k.status);

  if (k.status === "pending") {
    aels.keySheetPrimary.innerHTML =
      '<button type="button" class="btn btn-primary btn-full" data-sheet="approve">Approve access</button>';
  } else if (k.status === "revoked") {
    aels.keySheetPrimary.innerHTML =
      '<button type="button" class="btn btn-primary btn-full" data-sheet="approve">Restore access</button>';
  } else {
    aels.keySheetPrimary.innerHTML = "";
  }
  aels.keySheetPrimary.classList.toggle("hidden", k.status === "active");

  const runsText = k.max_runs > 0 ? `${k.runs_used} of ${k.max_runs}` : `${k.runs_used} (unlimited)`;
  const rows = [
    ["Runs used", runsText],
    ["Last used", k.last_used_at ? `${relTime(k.last_used_at)} · ${fmtTime(k.last_used_at)}` : "Never"],
    ["Last IP", k.last_ip || "-"],
    ["Requested from", k.requested_ip || "-"],
    ["Created", fmtTime(k.created_at)],
  ];
  if (k.admin_note) rows.push(["Note", k.admin_note]);
  if (k.last_ua) rows.push(["Device", String(k.last_ua).slice(0, 90)]);
  aels.keySheetDetails.innerHTML = rows
    .map(([a, b]) => `<div class="summary-row"><dt>${esc(a)}</dt><dd>${esc(b)}</dd></div>`)
    .join("");

  const ips = k.bound_ips || [];
  aels.keySheetIps.innerHTML = ips.length
    ? ips.map((ip) => `<span class="pill mono">${esc(ip)}</span>`).join("")
    : '<span class="muted-note">No IPs bound yet. The first IP to use this key gets locked in.</span>';
  aels.sheetResetIpsBtn.disabled = !ips.length;

  aels.sheetRevokeBtn.classList.toggle("hidden", k.status === "revoked");
  const armed = Date.now() < adminState.deleteArmedUntil;
  aels.sheetDeleteBtn.textContent = armed ? "Confirm delete" : "Delete";
  aels.sheetDeleteBtn.classList.toggle("is-armed", armed);
  aels.sheetDeleteHint.classList.toggle("hidden", !armed);
}

aels.keySheetPrimary.addEventListener("click", (e) => {
  const btn = e.target.closest('[data-sheet="approve"]');
  const k = sheetKey();
  if (!btn || !k) return;
  patchKey(
    k.key_id,
    { status: "active", max_runs: Number(aels.sheetMaxRuns.value || 0), max_ips: Number(aels.sheetMaxIps.value || 0) },
    k.status === "pending" ? "Access approved." : "Access restored.",
    btn
  );
});

aels.sheetSaveBtn.addEventListener("click", () => {
  const k = sheetKey();
  if (!k) return;
  patchKey(
    k.key_id,
    { max_runs: Math.max(0, Number(aels.sheetMaxRuns.value || 0)), max_ips: Math.max(0, Number(aels.sheetMaxIps.value || 0)) },
    "Limits saved.",
    aels.sheetSaveBtn
  );
});

aels.sheetResetIpsBtn.addEventListener("click", () => {
  const k = sheetKey();
  if (k) patchKey(k.key_id, { clear_bound_ips: true }, "Bound IPs reset.", aels.sheetResetIpsBtn);
});

aels.sheetRevokeBtn.addEventListener("click", () => {
  const k = sheetKey();
  if (k) patchKey(k.key_id, { status: "revoked" }, "Key revoked.", aels.sheetRevokeBtn);
});

aels.sheetLogsBtn.addEventListener("click", () => {
  const k = sheetKey();
  if (!k) return;
  aels.keySheet.close();
  adminState.filterKeyId = k.key_id;
  adminState.logLimit = 40;
  aels.logFilterLabel.textContent = `Showing ${k.label || k.key_prefix}`;
  aels.logKeyFilter.classList.remove("hidden");
  switchView("logs");
  loadOverview();
});

aels.sheetDeleteBtn.addEventListener("click", async () => {
  const k = sheetKey();
  if (!k) return;
  if (Date.now() >= adminState.deleteArmedUntil) {
    adminState.deleteArmedUntil = Date.now() + 5000;
    renderKeySheet();
    setTimeout(() => aels.keySheet.open && renderKeySheet(), 5100);
    return;
  }
  setBusy(aels.sheetDeleteBtn, true, "Deleting");
  try {
    const res = await fetch(`/api/admin/keys/${encodeURIComponent(k.key_id)}`, { method: "DELETE" });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) {
      toast(data.error || "Delete failed.", "error");
      return;
    }
    aels.keySheet.close();
    toast(`Deleted ${k.label || k.key_prefix}.`, "ok");
    await loadOverview();
  } catch (err) {
    toast(`Network error: ${err}`, "error");
  } finally {
    setBusy(aels.sheetDeleteBtn, false);
    adminState.deleteArmedUntil = 0;
  }
});

// ---------- New key sheet ----------

aels.newKeyBtn.addEventListener("click", () => {
  aels.newKeyFields.classList.remove("hidden");
  aels.issuedKeyResult.classList.add("hidden");
  aels.newKeyLabel.value = "";
  aels.newKeySheet.showModal();
  setTimeout(() => aels.newKeyLabel.focus(), 50);
});

aels.newKeyForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  setBusy(aels.issueKeyBtn, true, "Creating");
  try {
    const res = await fetch("/api/admin/keys", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        label: aels.newKeyLabel.value.trim(),
        max_ips: Math.max(0, Number(aels.newKeyMaxIps.value || 0)),
        max_runs: Math.max(0, Number(aels.newKeyMaxRuns.value || 0)),
      }),
    });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) {
      toast(data.error || "Could not create key.", "error");
      return;
    }
    aels.issuedKeyValue.textContent = data.key;
    aels.newKeyFields.classList.add("hidden");
    aels.issuedKeyResult.classList.remove("hidden");
    aels.copyIssuedKeyBtn.textContent = "Copy";
    await loadOverview();
  } catch (err) {
    toast(`Network error: ${err}`, "error");
  } finally {
    setBusy(aels.issueKeyBtn, false);
  }
});

aels.copyIssuedKeyBtn.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(aels.issuedKeyValue.textContent);
    aels.copyIssuedKeyBtn.textContent = "Copied";
    toast("Key copied to clipboard.", "ok");
  } catch {
    const range = document.createRange();
    range.selectNodeContents(aels.issuedKeyValue);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    toast("Select and copy the key manually.", "warn");
  }
});

// ---------- Shared sheet behavior ----------

document.addEventListener("click", (e) => {
  const closeBtn = e.target.closest("[data-close]");
  if (closeBtn) {
    closeBtn.closest("dialog")?.close();
    return;
  }
  const step = e.target.closest(".stepper-btn");
  if (step) {
    const input = $(step.dataset.for);
    if (!input) return;
    const next = Math.max(0, Number(input.value || 0) + Number(step.dataset.step));
    input.value = String(next);
  }
});

[aels.keySheet, aels.newKeySheet].forEach((dlg) => {
  // Tap on the dimmed backdrop closes the sheet.
  dlg.addEventListener("click", (e) => {
    if (e.target === dlg) dlg.close();
  });
});

// ---------- Activity ----------

function logIsAlert(lg) {
  return !["ok", "pending"].includes(lg.status);
}

function filteredLogs() {
  return adminState.logs.filter((lg) => {
    if (adminState.logFilter === "alerts") return logIsAlert(lg);
    if (adminState.logFilter === "runs") return /run|chunk/i.test(lg.action || "");
    return true;
  });
}

function logTone(status) {
  if (status === "ok") return "ok";
  if (status === "pending" || status === "partial") return "warn";
  return "err";
}

function renderLogs() {
  const logs = filteredLogs();
  if (!logs.length) {
    aels.logsList.innerHTML = `<div class="adm-empty">${
      adminState.logs.length ? "No activity matches this filter." : "No activity yet."
    }</div>`;
    return;
  }
  const shown = logs.slice(0, adminState.logLimit);
  const html = shown
    .map((lg) => {
      const tone = logTone(lg.status);
      const okCnt = Number(lg.succeeded_runs || 0);
      const errCnt = Number(lg.failed_runs || 0);
      const total = Number(lg.requested_runs || okCnt + errCnt);
      const runs = total
        ? errCnt > 0
          ? `${okCnt}/${total} ok · ${errCnt} err`
          : `${okCnt}/${total} ok`
        : errCnt > 0
          ? `${errCnt} err`
          : "";
      return `
        <details class="log-item tone-${tone}">
          <summary>
            <span class="log-dot" aria-hidden="true"></span>
            <span class="log-main">
              <span class="log-title"><strong>${esc(lg.label || lg.key_prefix || "Unknown")}</strong> · <span class="mono">${esc(
        lg.action
      )}</span></span>
              <span class="log-sub"><span class="mono">${esc(lg.client_ip || "-")}</span> · <span title="${esc(
        fmtTime(lg.created_at)
      )}">${esc(relTime(lg.created_at))}</span>${runs ? ` · ${esc(runs)}` : ""}</span>
            </span>
            <span class="pill pill-${tone === "err" ? "err" : tone === "warn" ? "warn" : "ok"}">${esc(
        String(lg.status || "").replace(/_/g, " ")
      )}</span>
          </summary>
          <dl class="summary-list log-detail">
            <div class="summary-row"><dt>Time</dt><dd>${esc(fmtTime(lg.created_at))}</dd></div>
            <div class="summary-row"><dt>Key</dt><dd class="mono">${esc(lg.key_prefix || "-")}</dd></div>
            ${lg.target_url ? `<div class="summary-row"><dt>Target</dt><dd class="mono">${esc(lg.target_url)}</dd></div>` : ""}
            ${lg.detail ? `<div class="summary-row"><dt>Detail</dt><dd>${esc(lg.detail)}</dd></div>` : ""}
            ${lg.user_agent ? `<div class="summary-row"><dt>Device</dt><dd>${esc(String(lg.user_agent).slice(0, 120))}</dd></div>` : ""}
          </dl>
        </details>`;
    })
    .join("");
  const more =
    logs.length > shown.length
      ? `<button type="button" id="moreLogsBtn" class="btn btn-ghost btn-full">Show ${Math.min(
          40,
          logs.length - shown.length
        )} more</button>`
      : "";
  aels.logsList.innerHTML = html + more;
}

aels.logsList.addEventListener("click", (e) => {
  if (e.target.closest("#moreLogsBtn")) {
    adminState.logLimit += 40;
    renderLogs();
  }
});

function setLogFilter(filter) {
  adminState.logFilter = filter;
  adminState.logLimit = 40;
  aels.logFilters.querySelectorAll("[data-log]").forEach((b) => {
    const on = b.dataset.log === filter;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
  renderLogs();
}

aels.logFilters.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-log]");
  if (btn) setLogFilter(btn.dataset.log);
});

aels.clearLogFilterBtn.addEventListener("click", () => {
  adminState.filterKeyId = "";
  aels.logFilterLabel.textContent = "";
  aels.logKeyFilter.classList.add("hidden");
  loadOverview();
});

// ---------- Live users ----------

function deviceLabel(ua) {
  const s = String(ua || "");
  if (!s) return "Unknown device";
  const browser = /Edg\//.test(s)
    ? "Edge"
    : /OPR\/|Opera/.test(s)
      ? "Opera"
      : /SamsungBrowser/.test(s)
        ? "Samsung Internet"
        : /Firefox\//.test(s)
          ? "Firefox"
          : /Chrome\//.test(s)
            ? "Chrome"
            : /Safari\//.test(s)
              ? "Safari"
              : "Browser";
  const os = /iPhone|iPad|iPod/.test(s)
    ? "iOS"
    : /Android/.test(s)
      ? "Android"
      : /Windows/.test(s)
        ? "Windows"
        : /Mac OS X|Macintosh/.test(s)
          ? "macOS"
          : /Linux/.test(s)
            ? "Linux"
            : "";
  return os ? `${browser} · ${os}` : browser;
}

const LIVE_STATE = {
  running: { pill: "pill-accent", text: "Running" },
  online: { pill: "pill-ok", text: "Online" },
  away: { pill: "", text: "Away" },
};

function renderLive() {
  const p = adminState.presence;
  const online = p ? Number(p.online || 0) : 0;
  aels.statOnline.textContent = String(online);
  aels.statOnline.parentElement.classList.toggle("is-attention", online > 0);
  aels.liveCount.textContent = String(online);
  aels.liveCount.classList.toggle("is-on", online > 0);
  if (!p) {
    aels.liveOnline.textContent = "-";
    aels.liveRunning.textContent = "-";
    aels.liveToday.textContent = "-";
    aels.liveChart.innerHTML = "";
    aels.liveList.innerHTML = '<div class="adm-empty">Live data is unavailable right now.</div>';
    return;
  }
  aels.liveOnline.textContent = String(online);
  aels.liveOnlineSub.textContent = `${p.online_keys || 0} with a key`;
  aels.liveRunning.textContent = String(p.running || 0);
  aels.liveToday.textContent = String(p.today || 0);

  const hourly = Array.isArray(p.hourly) ? p.hourly : [];
  const peak = Math.max(0, ...hourly.map((h) => Number(h.count || 0)));
  aels.liveChartPeak.textContent = peak ? `Peak ${peak}` : "No visits yet";
  aels.liveChart.innerHTML = hourly
    .map((h, i) => {
      const n = Number(h.count || 0);
      const pct = peak ? Math.max(n ? 6 : 0, Math.round((n / peak) * 100)) : 0;
      const label = new Date(h.hour * 1000).toLocaleTimeString([], { hour: "numeric" });
      const isNow = i === hourly.length - 1;
      return `<span class="live-bar ${isNow ? "is-now" : ""}" title="${esc(label)}: ${n} user${n === 1 ? "" : "s"}"><i style="height:${pct}%"></i></span>`;
    })
    .join("");

  const sessions = (p.sessions || []).filter((x) => adminState.liveFilter === "all" || x.state !== "away");
  if (!sessions.length) {
    aels.liveList.innerHTML = `<div class="adm-empty">${
      adminState.liveFilter === "all" ? "No visitors in the last 24 hours." : "Nobody is online right now."
    }</div>`;
    return;
  }
  const order = { running: 0, online: 1, away: 2 };
  aels.liveList.innerHTML = sessions
    .slice()
    .sort((a, b) => (order[a.state] ?? 9) - (order[b.state] ?? 9) || b.last_seen - a.last_seen)
    .map((x) => {
      const st = LIVE_STATE[x.state] || LIVE_STATE.away;
      const name = x.label || (x.key_prefix ? "(unnamed)" : "Guest");
      const keyBit = x.key_prefix ? `<span class="mono">${esc(x.key_prefix)}</span> · ` : "";
      return `
        <article class="live-item is-${esc(x.state)}" ${x.key_id ? `data-key="${esc(x.key_id)}"` : ""}>
          <span class="adm-avatar ${x.key_prefix ? "" : "is-guest"}" aria-hidden="true">${esc(initial(name))}<i class="live-presence"></i></span>
          <span class="live-main">
            <strong>${esc(name)}</strong>
            <span class="live-sub">${keyBit}${esc(deviceLabel(x.user_agent))} · <span class="mono">${esc(x.client_ip || "-")}</span></span>
          </span>
          <span class="live-side">
            <span class="pill ${st.pill}">${st.text}</span>
            <span class="live-seen" title="${esc(fmtTime(x.last_seen))}">${esc(relTime(x.last_seen))}</span>
          </span>
        </article>`;
    })
    .join("");
}

aels.liveFilters.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-live]");
  if (!btn) return;
  adminState.liveFilter = btn.dataset.live;
  aels.liveFilters.querySelectorAll("[data-live]").forEach((b) => {
    const on = b === btn;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
  renderLive();
});

aels.liveList.addEventListener("click", (e) => {
  const item = e.target.closest(".live-item[data-key]");
  if (item && adminState.keys.some((k) => k.key_id === item.dataset.key)) openKeySheet(item.dataset.key);
});

aels.statOnline.parentElement.addEventListener("click", () => switchView("live"));

// ---------- Views & stats ----------

function switchView(view) {
  document.querySelectorAll(".adm-tab").forEach((tab) => {
    const on = tab.dataset.view === view;
    tab.classList.toggle("active", on);
    tab.setAttribute("aria-selected", on ? "true" : "false");
    tab.tabIndex = on ? 0 : -1;
  });
  aels.panelKeys.classList.toggle("hidden", view !== "keys");
  aels.panelLogs.classList.toggle("hidden", view !== "logs");
  aels.panelLive.classList.toggle("hidden", view !== "live");
  if (aels.panelAssistant) aels.panelAssistant.classList.toggle("hidden", view !== "assistant");
}

// ---------- Technical RAG Assistant ----------

function formatRagMarkdown(raw) {
  const escaped = esc(raw || "");
  const blocks = [];
  let text = escaped.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_m, _lang, code) => {
    const idx = blocks.length;
    blocks.push(`<pre class="rag-code"><code>${code.trimEnd()}</code></pre>`);
    return `__RAG_CODE_${idx}__`;
  });
  text = text
    .replace(/`([^`\n]+)`/g, '<code class="rag-inline-code">$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(?:^|\n)[-*]\s+([^\n]+)/g, '<div class="rag-bullet">• $1</div>')
    .replace(/\n/g, "<br>");
  blocks.forEach((html, idx) => {
    text = text.replace(`__RAG_CODE_${idx}__`, html);
  });
  return text;
}

function appendRagMessage(role, content, meta = null) {
  if (!aels.assistantMessages) return;
  const wrap = document.createElement("div");
  wrap.className = `rag-msg ${role === "user" ? "is-user" : "is-assistant"}`;
  const badge =
    meta && meta.provider
      ? `<span class="pill">${esc(meta.provider)}${meta.model ? ` / ${esc(meta.model)}` : ""}</span>`
      : "";
  const sources = Array.isArray(meta?.sources) ? meta.sources : [];
  const sourcesHtml = sources.length
    ? `<details class="rag-sources">
        <summary>Retrieved sources (${sources.length})</summary>
        <div class="rag-source-list">
          ${sources
            .map(
              (s) => `
              <div class="rag-source-item">
                <div class="rag-source-top">
                  <span class="pill">${esc(s.kind)}</span>
                  <strong>${esc(s.title)}</strong>
                  <span class="mono muted-note">score ${esc(s.score)}</span>
                </div>
                <div class="mono rag-source-preview">${esc(s.preview)}</div>
              </div>`
            )
            .join("")}
        </div>
      </details>`
    : "";

  wrap.innerHTML = `
    <div class="rag-msg-head">
      <span class="rag-role">${role === "user" ? "You" : "Admin RAG"}</span>
      ${badge}
    </div>
    <div class="rag-msg-body">${formatRagMarkdown(content)}</div>
    ${sourcesHtml}
  `;
  aels.assistantMessages.appendChild(wrap);
  aels.assistantMessages.scrollTop = aels.assistantMessages.scrollHeight;
}

async function submitRagQuestion(rawQuestion) {
  const q = String(rawQuestion || "").trim();
  if (!q || adminState.ragBusy) return;
  adminState.ragBusy = true;
  if (aels.assistantInput) aels.assistantInput.value = "";
  appendRagMessage("user", q);
  setBusy(aels.assistantSendBtn, true, "Thinking");

  const pendingEl = document.createElement("div");
  pendingEl.className = "rag-msg is-assistant is-thinking";
  pendingEl.innerHTML = '<div class="rag-msg-body muted-note">Retrieving live telemetry, audit logs, keys &amp; source context...</div>';
  aels.assistantMessages?.appendChild(pendingEl);
  if (aels.assistantMessages) aels.assistantMessages.scrollTop = aels.assistantMessages.scrollHeight;

  try {
    const res = await fetch("/api/admin/assistant", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question: q,
        scope: adminState.ragScope,
        history: adminState.ragHistory.slice(-8),
      }),
    });
    pendingEl.remove();
    if (res.status === 401) {
      showLoggedOut();
      return;
    }
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) {
      appendRagMessage("assistant", `Error: ${data.error || "Assistant request failed."}`);
      return;
    }
    adminState.ragHistory.push({ role: "user", content: q });
    adminState.ragHistory.push({ role: "assistant", content: data.answer });
    if (adminState.ragHistory.length > 16) {
      adminState.ragHistory = adminState.ragHistory.slice(-16);
    }
    if (data.snapshot && aels.assistantCorpusMeta) {
      const s = data.snapshot;
      aels.assistantCorpusMeta.textContent = `${s.keys} keys · ${s.audit_logs} logs · ${s.online} online · ${s.storage}`;
    }
    appendRagMessage("assistant", data.answer, {
      provider: data.provider,
      model: data.model,
      sources: data.sources,
    });
  } catch (err) {
    pendingEl.remove();
    appendRagMessage("assistant", `Network error: ${err}`);
  } finally {
    adminState.ragBusy = false;
    setBusy(aels.assistantSendBtn, false);
    aels.assistantInput?.focus();
  }
}

aels.assistantScopes?.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-scope]");
  if (!btn) return;
  adminState.ragScope = btn.dataset.scope || "all";
  aels.assistantScopes.querySelectorAll("[data-scope]").forEach((b) => {
    const on = b === btn;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
});

document.querySelectorAll("[data-rag-prompt]").forEach((btn) => {
  btn.addEventListener("click", () => {
    submitRagQuestion(btn.dataset.ragPrompt);
  });
});

aels.assistantClearBtn?.addEventListener("click", () => {
  adminState.ragHistory = [];
  if (aels.assistantMessages) {
    aels.assistantMessages.innerHTML = `
      <div class="rag-msg is-assistant">
        <div class="rag-msg-head"><span class="rag-role">Admin RAG</span></div>
        <div class="rag-msg-body">Chat cleared. Ask anything about access keys, audit errors, IP alerts, live users, or the codebase.</div>
      </div>`;
  }
});

aels.assistantForm?.addEventListener("submit", (e) => {
  e.preventDefault();
  submitRagQuestion(aels.assistantInput?.value);
});

aels.assistantInput?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    submitRagQuestion(aels.assistantInput.value);
  }
});

document.querySelector(".adm-tabs").addEventListener("click", (e) => {
  const tab = e.target.closest(".adm-tab");
  if (tab) switchView(tab.dataset.view);
});

document.querySelector(".adm-tabs").addEventListener("keydown", (e) => {
  if (!["ArrowLeft", "ArrowRight"].includes(e.key)) return;
  const tabs = [...document.querySelectorAll(".adm-tab")];
  const idx = tabs.indexOf(document.activeElement);
  if (idx < 0) return;
  e.preventDefault();
  const next = tabs[(idx + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
  next.focus();
  switchView(next.dataset.view);
});

aels.refreshAdminBtn.addEventListener("click", async () => {
  await loadOverview();
  toast("Dashboard refreshed.");
});

// ---------- Session ----------

function startAutoRefresh() {
  if (adminState.refreshTimer) return;
  adminState.refreshTimer = setInterval(() => {
    const visible = !aels.adminDashboard.classList.contains("hidden");
    // Skip while a sheet is open or the user is typing, so edits are never wiped.
    const typing = document.activeElement && document.activeElement.matches("input, textarea, select");
    if (aels.autoRefreshToggle.checked && visible && !document.hidden && !anyDialogOpen() && !typing) {
      loadOverview();
    }
  }, 10000);
}

function showLoggedIn() {
  aels.loginCard.classList.add("hidden");
  aels.adminDashboard.classList.remove("hidden");
  aels.logoutBtn.classList.remove("hidden");
  loadOverview();
  startAutoRefresh();
}

function showLoggedOut() {
  aels.loginCard.classList.remove("hidden");
  aels.adminDashboard.classList.add("hidden");
  aels.logoutBtn.classList.add("hidden");
  document.querySelectorAll("dialog[open]").forEach((d) => d.close());
}

aels.loginForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  aels.loginError.classList.add("hidden");
  if (!aels.adminPasswordInput.value) {
    aels.loginError.textContent = "Enter the admin password.";
    aels.loginError.classList.remove("hidden");
    aels.adminPasswordInput.focus();
    return;
  }
  setBusy(aels.loginBtn, true, "Signing in");
  try {
    const res = await fetch("/api/admin/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: aels.adminPasswordInput.value }),
    });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) {
      aels.loginError.textContent = data.error || "Login failed.";
      aels.loginError.classList.remove("hidden");
      return;
    }
    aels.adminPasswordInput.value = "";
    showLoggedIn();
  } catch (err) {
    aels.loginError.textContent = `Network error: ${err}`;
    aels.loginError.classList.remove("hidden");
  } finally {
    setBusy(aels.loginBtn, false);
  }
});

aels.logoutBtn.addEventListener("click", async () => {
  await fetch("/api/admin/logout", { method: "POST" });
  showLoggedOut();
  toast("Signed out.");
});

async function initAdmin() {
  try {
    const res = await fetch("/api/admin/session");
    const data = await readJsonSafe(res);
    if (!data.admin_configured) {
      aels.adminConfigWarn.textContent = "Admin sign-in is disabled until GFORM_ADMIN_PASSWORD is configured.";
      aels.adminConfigWarn.classList.remove("hidden");
      aels.loginBtn.disabled = true;
      return;
    }
    if (data.authenticated) showLoggedIn();
    else showLoggedOut();
  } catch (err) {
    aels.loginError.textContent = `Network error: ${err}`;
    aels.loginError.classList.remove("hidden");
  }
}

initAdmin();
