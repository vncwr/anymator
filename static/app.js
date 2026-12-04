const PRESETS = {
  student:
    "Undergraduate students answering a campus survey with realistic, consistent major, year level, and open comments.",
  positive:
    "Satisfied respondents giving high ratings (4-5/5) with concise, concrete positive comments.",
  balanced:
    "Diverse respondents mixing positive, neutral, and mildly critical views with natural variation.",
  qa:
    "QA verification profiles exercising varied valid options, dates/times, and boundary numbers inside validation rules.",
};

const state = {
  providers: [],
  ollamaModels: [],
  inspectedForms: [],
  overridesByUrl: {},
  distributionsByUrl: {},
  apiPool: [],
  accessKey: "",
  keyRecord: null,
  running: false,
  stopRequested: false,
  abortControllers: [],
  runRecords: [],
};

const els = {
  brandHomeBtn: document.getElementById("brandHomeBtn"),
  heroSection: document.getElementById("heroSection"),
  workspaceMain: document.getElementById("workspaceMain"),
  heroKeyNote: document.getElementById("heroKeyNote"),
  openWorkspaceBtn: document.getElementById("openWorkspaceBtn"),
  heroRequestKeyBtn: document.getElementById("heroRequestKeyBtn"),
  healthBadge: document.getElementById("healthBadge"),
  authHeaderPill: document.getElementById("authHeaderPill"),
  themeToggleBtn: document.getElementById("themeToggleBtn"),
  accessKeyInput: document.getElementById("accessKeyInput"),
  toggleShowKeyBtn: document.getElementById("toggleShowKeyBtn"),
  clearTabKeysBtn: document.getElementById("clearTabKeysBtn"),
  verifyKeyBtn: document.getElementById("verifyKeyBtn"),
  toggleKeyReqBtn: document.getElementById("toggleKeyReqBtn"),
  requestKeyDrawer: document.getElementById("requestKeyDrawer"),
  requestKeyLabel: document.getElementById("requestKeyLabel"),
  requestKeyBtn: document.getElementById("requestKeyBtn"),
  generatedKeyBox: document.getElementById("generatedKeyBox"),
  keyStatusBanner: document.getElementById("keyStatusBanner"),
  keyQuotaBarWrap: document.getElementById("keyQuotaBarWrap"),
  keyQuotaBarFill: document.getElementById("keyQuotaBarFill"),
  checkStepKey: document.getElementById("checkStepKey"),
  checkStepUrl: document.getElementById("checkStepUrl"),
  checkStepInspect: document.getElementById("checkStepInspect"),
  formUrls: document.getElementById("formUrls"),
  runsPerForm: document.getElementById("runsPerForm"),
  concurrency: document.getElementById("concurrency"),
  delaySeconds: document.getElementById("delaySeconds"),
  jitterSeconds: document.getElementById("jitterSeconds"),
  dryRunToggle: document.getElementById("dryRunToggle"),
  userInput: document.getElementById("userInput"),
  diversityMode: document.getElementById("diversityMode"),
  batchSize: document.getElementById("batchSize"),
  aiProvider: document.getElementById("aiProvider"),
  providerDesc: document.getElementById("providerDesc"),
  providerExtraGroup: document.getElementById("providerExtraGroup"),
  aiModel: document.getElementById("aiModel"),
  ollamaModelsList: document.getElementById("ollamaModelsList"),
  aiApiKey: document.getElementById("aiApiKey"),
  apiKeyGroup: document.getElementById("apiKeyGroup"),
  aiBaseUrl: document.getElementById("aiBaseUrl"),
  baseUrlGroup: document.getElementById("baseUrlGroup"),
  apiPoolGroup: document.getElementById("apiPoolGroup"),
  poolRows: document.getElementById("poolRows"),
  addPoolApiBtn: document.getElementById("addPoolApiBtn"),
  hybridModeToggle: document.getElementById("hybridModeToggle"),
  identitySource: document.getElementById("identitySource"),
  allowFallbackToggle: document.getElementById("allowFallbackToggle"),
  testAiBtn: document.getElementById("testAiBtn"),
  aiTestResult: document.getElementById("aiTestResult"),
  inspectBtn: document.getElementById("inspectBtn"),
  previewBtn: document.getElementById("previewBtn"),
  startBtn: document.getElementById("startBtn"),
  stopBtn: document.getElementById("stopBtn"),
  inspectorEmpty: document.getElementById("inspectorEmpty"),
  inspectorContent: document.getElementById("inspectorContent"),
  previewEmpty: document.getElementById("previewEmpty"),
  previewContent: document.getElementById("previewContent"),
  jobStatus: document.getElementById("jobStatus"),
  jobProgressText: document.getElementById("jobProgressText"),
  jobSuccessCount: document.getElementById("jobSuccessCount"),
  jobFailCount: document.getElementById("jobFailCount"),
  progressBar: document.getElementById("progressBar"),
  liveLog: document.getElementById("liveLog"),
  runRecords: document.getElementById("runRecords"),
  exportJsonBtn: document.getElementById("exportJsonBtn"),
  exportCsvBtn: document.getElementById("exportCsvBtn"),
  lockNote: document.getElementById("lockNote"),
  dryRunHint: document.getElementById("dryRunHint"),
  miniProgress: document.getElementById("miniProgress"),
  miniProgressLabel: document.getElementById("miniProgressLabel"),
  miniProgressText: document.getElementById("miniProgressText"),
  miniProgressFill: document.getElementById("miniProgressFill"),
  toastRegion: document.getElementById("toastRegion"),
  runConfirmDialog: document.getElementById("runConfirmDialog"),
  runConfirmBadge: document.getElementById("runConfirmBadge"),
  runConfirmTitle: document.getElementById("runConfirmTitle"),
  runConfirmSub: document.getElementById("runConfirmSub"),
  runConfirmSummary: document.getElementById("runConfirmSummary"),
  runConfirmWarn: document.getElementById("runConfirmWarn"),
  runConfirmBtn: document.getElementById("runConfirmBtn"),
  inspectorToolbar: document.getElementById("inspectorToolbar"),
  inspectorSearch: document.getElementById("inspectorSearch"),
  inspectorFilter: document.getElementById("inspectorFilter"),
  inspectorFilterNote: document.getElementById("inspectorFilterNote"),
  toggleAllPagesBtn: document.getElementById("toggleAllPagesBtn"),
};

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function applyTheme(theme) {
  const mode = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = mode;
  els.themeToggleBtn.textContent = mode === "light" ? "Dark" : "Light";
  try {
    localStorage.setItem("gform_theme", mode);
  } catch {
    // Ignore storage errors
  }
}

function initTheme() {
  let saved = "";
  try {
    saved = localStorage.getItem("gform_theme") || "";
  } catch {
    saved = "";
  }
  if (!saved) {
    const prefersLight =
      window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
    saved = prefersLight ? "light" : "dark";
  }
  applyTheme(saved);
}

function parseUrls() {
  return els.formUrls.value
    .split(/\r?\n/)
    .map((u) => u.trim())
    .filter(Boolean);
}

function setHealth(ok, label) {
  els.healthBadge.className = `status-tag ${ok ? "is-ok" : "is-err"}`;
  const txt = els.healthBadge.querySelector(".status-text");
  if (txt) txt.textContent = label;
}

function switchTab(tabName, scrollMobile = false) {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    const isActive = btn.dataset.tab === tabName;
    btn.classList.toggle("active", isActive);
    btn.setAttribute("aria-selected", isActive ? "true" : "false");
    btn.tabIndex = isActive ? 0 : -1;
  });
  document.querySelectorAll(".tab-pane").forEach((pane) => {
    pane.classList.toggle("active", pane.id === `tab-${tabName}`);
  });
  if (scrollMobile && window.innerWidth < 900) {
    const contentEl = document.querySelector(".content");
    if (contentEl) contentEl.scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

// ---------- Feedback helpers ----------

function toast(message, tone = "info", ms = 3600) {
  if (!els.toastRegion) return;
  const item = document.createElement("div");
  item.className = `toast toast-${tone}`;
  item.textContent = message;
  els.toastRegion.appendChild(item);
  while (els.toastRegion.children.length > 3) {
    els.toastRegion.removeChild(els.toastRegion.firstElementChild);
  }
  const dismiss = () => {
    item.classList.add("is-leaving");
    setTimeout(() => item.remove(), 200);
  };
  item.addEventListener("click", dismiss);
  setTimeout(dismiss, tone === "error" ? Math.max(ms, 6000) : ms);
}

function setBusy(btn, busy, busyLabel = "") {
  if (!btn) return;
  if (busy) {
    if (!btn.dataset.idleLabel) btn.dataset.idleLabel = btn.textContent;
    if (busyLabel) btn.textContent = busyLabel;
    btn.classList.add("is-loading");
    btn.setAttribute("aria-busy", "true");
    btn.disabled = true;
  } else {
    if (btn.dataset.idleLabel) btn.textContent = btn.dataset.idleLabel;
    delete btn.dataset.idleLabel;
    btn.classList.remove("is-loading");
    btn.removeAttribute("aria-busy");
    btn.disabled = false;
  }
}

function isUnlocked() {
  return Boolean(state.keyRecord && state.keyRecord.status === "active");
}

function applyLockState() {
  const locked = !isUnlocked();
  document.querySelectorAll(".sidebar-section.gated").forEach((section) => {
    section.classList.toggle("is-locked", locked);
    section.inert = locked;
  });
  if (els.lockNote) {
    els.lockNote.classList.toggle("hidden", !locked);
    const span = els.lockNote.querySelector("span");
    if (span) {
      span.textContent =
        state.keyRecord?.status === "pending"
          ? "Your key is waiting for admin approval. Select Verify once it's approved."
          : "Verify an approved access key to unlock form setup and runs.";
    }
  }
  [els.inspectBtn, els.previewBtn, els.startBtn].forEach((btn) => {
    if (!btn) return;
    btn.classList.toggle("is-locked", locked);
    btn.setAttribute("aria-disabled", locked ? "true" : "false");
  });
}

function requireUnlocked() {
  if (isUnlocked()) return true;
  toast(
    state.keyRecord?.status === "pending"
      ? "Your key is pending admin approval."
      : "Verify an approved access key first.",
    "warn"
  );
  els.accessKeyInput.focus();
  els.accessKeyInput.scrollIntoView({ behavior: "smooth", block: "center" });
  return false;
}

function updateDryRunUI() {
  const dry = els.dryRunToggle.checked;
  if (els.startBtn && !els.startBtn.classList.contains("is-loading")) {
    els.startBtn.textContent = dry ? "Start dry run" : "Run automation";
  }
  els.startBtn?.classList.toggle("is-live", !dry);
  if (els.dryRunHint) {
    els.dryRunHint.textContent = dry ? "Safe mode: nothing is submitted" : "Live: responses will be submitted";
    els.dryRunHint.classList.toggle("is-live", !dry);
  }
}

function updateMiniProgress(completed, total, label) {
  if (!els.miniProgress) return;
  const pct = total ? Math.round((completed / total) * 100) : 0;
  els.miniProgressFill.style.width = `${pct}%`;
  els.miniProgressText.textContent = `${completed} / ${total}`;
  if (label) els.miniProgressLabel.textContent = label;
}

function authHeaders(extra = {}) {
  const headers = { ...extra };
  if (state.accessKey) {
    headers["X-Access-Key"] = state.accessKey;
  }
  return headers;
}

async function readJsonSafe(res) {
  const raw = await res.text();
  try {
    return JSON.parse(raw);
  } catch {
    const snippet = raw.replace(/\s+/g, " ").trim().slice(0, 180);
    return {
      ok: false,
      _nonJson: true,
      error: snippet
        ? `Server returned non-JSON HTTP ${res.status}: ${snippet}`
        : `Server returned empty HTTP ${res.status} response.`,
    };
  }
}

function showHero() {
  if (!els.heroSection) return;
  els.workspaceMain.classList.add("hidden");
  els.heroSection.classList.remove("hidden");
  window.scrollTo({ top: 0 });
}

function enterWorkspace(openKeyRequest = false) {
  if (els.heroSection) els.heroSection.classList.add("hidden");
  if (els.workspaceMain) els.workspaceMain.classList.remove("hidden");
  if (openKeyRequest) {
    els.requestKeyDrawer.classList.remove("hidden");
    els.requestKeyLabel.focus();
  }
  window.scrollTo({ top: 0 });
}

if (els.openWorkspaceBtn) els.openWorkspaceBtn.addEventListener("click", () => enterWorkspace(false));
if (els.heroRequestKeyBtn) els.heroRequestKeyBtn.addEventListener("click", () => enterWorkspace(true));
if (els.brandHomeBtn) {
  els.brandHomeBtn.addEventListener("click", () => {
    if (!state.running) showHero();
  });
}

function updateChecklist() {
  applyLockState();
  const keyOk = Boolean(state.keyRecord && state.keyRecord.status === "active");
  const hasUrl = parseUrls().length > 0;
  const hasInspected = Array.isArray(state.inspectedForms) && state.inspectedForms.some((f) => f && f.ok);
  if (els.checkStepKey) els.checkStepKey.classList.toggle("is-done", keyOk);
  if (els.checkStepUrl) els.checkStepUrl.classList.toggle("is-done", hasUrl);
  if (els.checkStepInspect) els.checkStepInspect.classList.toggle("is-done", hasInspected);
}

function updateKeyUI(rec, errorMsg = "") {
  state.keyRecord = rec || null;
  if (els.keyQuotaBarWrap && els.keyQuotaBarFill) {
    if (rec && rec.status === "active" && rec.max_runs > 0) {
      const pct = Math.min(100, Math.round((Number(rec.runs_used || 0) / rec.max_runs) * 100));
      els.keyQuotaBarFill.style.width = `${pct}%`;
      els.keyQuotaBarWrap.classList.remove("hidden");
    } else {
      els.keyQuotaBarWrap.classList.add("hidden");
    }
  }
  if (!state.accessKey) {
    els.authHeaderPill.className = "pill";
    els.authHeaderPill.textContent = "Locked";
    els.keyStatusBanner.className = "micro-note";
    els.keyStatusBanner.textContent = errorMsg || "Enter an authorized key or request one for admin approval.";
    if (els.heroKeyNote) els.heroKeyNote.textContent = "Access key required to inspect & run";
    updateChecklist();
    return;
  }
  if (!rec) {
    els.authHeaderPill.className = "pill pill-err";
    els.authHeaderPill.textContent = "Invalid Key";
    els.keyStatusBanner.className = "inline-note is-err";
    els.keyStatusBanner.textContent = errorMsg || "Invalid access key.";
    if (els.heroKeyNote) els.heroKeyNote.textContent = errorMsg || "Saved key is invalid";
    updateChecklist();
    updateDocumentTitle();
    return;
  }

  const quotaStr = rec.max_runs > 0 ? `${rec.runs_used}/${rec.max_runs} runs` : `${rec.runs_used} runs`;
  if (rec.status === "active") {
    els.authHeaderPill.className = "pill pill-ok";
    els.authHeaderPill.textContent = `${rec.key_prefix} · ${quotaStr}`;
    els.keyStatusBanner.className = "inline-note is-ok";
    els.keyStatusBanner.textContent = `Authorized (${rec.label || rec.key_prefix}) · ${quotaStr} · max ${rec.max_ips || "∞"} IP(s) · Tab isolated`;
    if (els.heroKeyNote) els.heroKeyNote.textContent = `Key ready (${quotaStr})`;
  } else if (rec.status === "pending") {
    els.authHeaderPill.className = "pill pill-warn";
    els.authHeaderPill.textContent = "Pending Approval";
    els.keyStatusBanner.className = "inline-note is-warn";
    els.keyStatusBanner.textContent = `Key ${rec.key_prefix} is pending admin authorization. Ask admin to approve it, then click Verify.`;
    if (els.heroKeyNote) els.heroKeyNote.textContent = `Key ${rec.key_prefix} pending admin approval`;
  } else {
    els.authHeaderPill.className = "pill pill-err";
    els.authHeaderPill.textContent = "Revoked";
    els.keyStatusBanner.className = "inline-note is-err";
    els.keyStatusBanner.textContent = `Key ${rec.key_prefix} was revoked by admin.`;
    if (els.heroKeyNote) els.heroKeyNote.textContent = `Key ${rec.key_prefix} revoked`;
  }
  updateChecklist();
  updateDocumentTitle();
}

function updateDocumentTitle(progressLabel = "") {
  const keyBadge =
    state.keyRecord?.key_prefix || (state.accessKey ? `${state.accessKey.slice(0, 11)}...` : "No Key");
  const formTitle = state.inspectedForms?.[0]?.schema?.title || "";
  const parts = [keyBadge];
  if (progressLabel) parts.push(progressLabel);
  if (formTitle) parts.push(formTitle.slice(0, 32));
  parts.push("GForm Automator");
  document.title = parts.join(" · ");
}

async function verifyCurrentKey(silent = false) {
  const k = els.accessKeyInput.value.trim();
  state.accessKey = k;
  saveLocalSettings();
  if (!k) {
    updateKeyUI(null);
    return false;
  }
  try {
    const res = await fetch("/api/keys/status", { headers: authHeaders() });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) {
      updateKeyUI(null, data.error || "Invalid key.");
      return false;
    }
    updateKeyUI(data.record);
    return Boolean(data.authorized);
  } catch (err) {
    if (!silent) {
      updateKeyUI(null, `Network error: ${err}`);
    }
    return false;
  }
}

function getAiPayload() {
  return {
    provider: els.aiProvider.value,
    model: els.aiModel.value.trim(),
    api_key: els.aiApiKey.value.trim(),
    base_url: els.aiBaseUrl.value.trim(),
    diversity: els.diversityMode.value,
    batch_size: Number(els.batchSize.value || 4),
    allow_heuristic_fallback: els.allowFallbackToggle.checked,
    hybrid_mode: Boolean(els.hybridModeToggle && els.hybridModeToggle.checked),
    identity_source: (els.identitySource && els.identitySource.value) || "roster",
    api_pool: state.apiPool,
  };
}

const TAB_STORAGE_KEY = "gform_automator_tab_prefs_v1";
const DEFAULT_STORAGE_KEY = "gform_automator_prefs";

function saveLocalSettings(syncDefault = true) {
  const tabPayload = {
    access_key: els.accessKeyInput.value.trim(),
    provider: els.aiProvider.value,
    model: els.aiModel.value,
    base_url: els.aiBaseUrl.value,
    api_key: els.aiApiKey.value,
    concurrency: els.concurrency.value,
    diversity: els.diversityMode.value,
    batch_size: els.batchSize.value,
    allow_fallback: els.allowFallbackToggle.checked,
    hybrid_mode: Boolean(els.hybridModeToggle && els.hybridModeToggle.checked),
    identity_source: (els.identitySource && els.identitySource.value) || "roster",
    api_pool: state.apiPool,
    form_urls: els.formUrls.value,
    runs_per_form: els.runsPerForm.value,
    delay_seconds: els.delaySeconds.value,
    jitter_seconds: els.jitterSeconds.value,
    dry_run: els.dryRunToggle.checked,
    user_input: els.userInput.value,
    overrides_by_url: state.overridesByUrl,
    distributions_by_url: state.distributionsByUrl,
  };
  try {
    // Authoritative per-tab storage so separate tabs in one browser never overwrite each other's keys/forms.
    sessionStorage.setItem(TAB_STORAGE_KEY, JSON.stringify(tabPayload));
  } catch {
    // Ignore storage errors
  }
  if (syncDefault) {
    try {
      localStorage.setItem(
        DEFAULT_STORAGE_KEY,
        JSON.stringify({
          access_key: tabPayload.access_key,
          provider: tabPayload.provider,
          model: tabPayload.model,
          base_url: tabPayload.base_url,
          api_key: tabPayload.api_key,
          concurrency: tabPayload.concurrency,
          diversity: tabPayload.diversity,
          batch_size: tabPayload.batch_size,
          allow_fallback: tabPayload.allow_fallback,
          hybrid_mode: tabPayload.hybrid_mode,
          identity_source: tabPayload.identity_source,
          api_pool: tabPayload.api_pool,
        })
      );
    } catch {
      // Ignore storage errors
    }
  }
}

function loadLocalSettings() {
  try {
    let raw = null;
    try {
      raw = sessionStorage.getItem(TAB_STORAGE_KEY);
    } catch {
      raw = null;
    }
    const fromTab = Boolean(raw);
    if (!raw) {
      raw = localStorage.getItem(DEFAULT_STORAGE_KEY);
    }
    if (!raw) return;
    const saved = JSON.parse(raw);
    if (saved.access_key !== undefined) {
      els.accessKeyInput.value = saved.access_key;
      state.accessKey = saved.access_key;
    }
    if (saved.provider) els.aiProvider.value = saved.provider;
    if (saved.model !== undefined) els.aiModel.value = saved.model;
    if (saved.base_url !== undefined) els.aiBaseUrl.value = saved.base_url;
    if (saved.api_key !== undefined) els.aiApiKey.value = saved.api_key;
    if (saved.concurrency) els.concurrency.value = saved.concurrency;
    if (saved.diversity) els.diversityMode.value = saved.diversity;
    if (saved.batch_size) els.batchSize.value = saved.batch_size;
    if (saved.allow_fallback !== undefined) {
      els.allowFallbackToggle.checked = Boolean(saved.allow_fallback);
    }
    if (saved.hybrid_mode !== undefined && els.hybridModeToggle) {
      els.hybridModeToggle.checked = Boolean(saved.hybrid_mode);
    }
    if (saved.identity_source && els.identitySource) {
      els.identitySource.value = saved.identity_source === "ai" ? "ai" : "roster";
    }
    if (Array.isArray(saved.api_pool)) {
      state.apiPool = saved.api_pool;
    }
    if (fromTab) {
      if (saved.form_urls !== undefined) els.formUrls.value = saved.form_urls;
      if (saved.runs_per_form) els.runsPerForm.value = saved.runs_per_form;
      if (saved.delay_seconds !== undefined) els.delaySeconds.value = saved.delay_seconds;
      if (saved.jitter_seconds !== undefined) els.jitterSeconds.value = saved.jitter_seconds;
      if (saved.dry_run !== undefined) els.dryRunToggle.checked = Boolean(saved.dry_run);
      if (saved.user_input !== undefined) els.userInput.value = saved.user_input;
      updateChecklist();
      if (saved.overrides_by_url && typeof saved.overrides_by_url === "object") {
        state.overridesByUrl = saved.overrides_by_url;
      }
      if (saved.distributions_by_url && typeof saved.distributions_by_url === "object") {
        state.distributionsByUrl = saved.distributions_by_url;
      }
    } else {
      // Pin initial values into this tab's sessionStorage immediately so edits in other tabs never alter it.
      saveLocalSettings(false);
    }
  } catch {
    // Ignore malformed prefs
  }
}

function defaultModelFor(providerId) {
  const found = state.providers.find((p) => p.id === providerId);
  return found ? found.default_model || "" : "";
}

function renderPoolRows() {
  const poolOptions = state.providers.filter((p) => p.id !== "auto" && p.id !== "pool");
  els.poolRows.innerHTML = "";
  state.apiPool.forEach((entry, idx) => {
    const row = document.createElement("div");
    row.className = "pool-row";
    const needsKey = !["devtoolbox", "ollama"].includes(entry.provider);
    const needsUrl = ["ollama", "custom"].includes(entry.provider);
    const optsHtml = poolOptions
      .map(
        (p) =>
          `<option value="${esc(p.id)}" ${entry.provider === p.id ? "selected" : ""}>${esc(
            p.name
          )}</option>`
      )
      .join("");
    row.innerHTML = `
      <div class="pool-row-head">
        <input type="checkbox" class="pool-enabled" ${entry.enabled !== false ? "checked" : ""} title="Enable entry">
        <select class="pool-provider">${optsHtml}</select>
        <button type="button" class="pool-icon-btn pool-test" title="Test this API">Test</button>
        <button type="button" class="pool-icon-btn pool-remove" title="Remove">×</button>
      </div>
      <div class="pool-row-grid">
        <input type="text" class="pool-model" value="${esc(entry.model || "")}" placeholder="${esc(
      defaultModelFor(entry.provider) || "model"
    )}">
        <input type="password" class="pool-key" value="${esc(entry.api_key || "")}" placeholder="${
      needsKey ? "API key" : "No key needed"
    }" ${needsKey ? "" : "disabled"}>
      </div>
      ${
        needsUrl
          ? `<input type="text" class="pool-url" value="${esc(
              entry.base_url || (entry.provider === "ollama" ? "http://localhost:11434" : "")
            )}" placeholder="${
              entry.provider === "ollama"
                ? "http://localhost:11434"
                : "https://.../openai/v1/responses or .../v1"
            }">`
          : ""
      }
    `;

    row.querySelector(".pool-enabled").addEventListener("change", (e) => {
      state.apiPool[idx].enabled = e.target.checked;
      saveLocalSettings();
    });
    row.querySelector(".pool-provider").addEventListener("change", (e) => {
      state.apiPool[idx].provider = e.target.value;
      if (e.target.value === "ollama" && !state.apiPool[idx].base_url) {
        state.apiPool[idx].base_url = "http://localhost:11434";
      }
      renderPoolRows();
      saveLocalSettings();
    });
    row.querySelector(".pool-model").addEventListener("input", (e) => {
      state.apiPool[idx].model = e.target.value.trim();
      saveLocalSettings();
    });
    row.querySelector(".pool-key").addEventListener("input", (e) => {
      state.apiPool[idx].api_key = e.target.value.trim();
      saveLocalSettings();
    });
    const urlInput = row.querySelector(".pool-url");
    if (urlInput) {
      urlInput.addEventListener("input", (e) => {
        state.apiPool[idx].base_url = e.target.value.trim();
        saveLocalSettings();
      });
    }
    row.querySelector(".pool-remove").addEventListener("click", () => {
      state.apiPool.splice(idx, 1);
      renderPoolRows();
      saveLocalSettings();
    });
    row.querySelector(".pool-test").addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = "...";
      try {
        const res = await fetch("/api/providers/test", {
          method: "POST",
          headers: authHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify(state.apiPool[idx]),
        });
        const data = await readJsonSafe(res);
        els.aiTestResult.className = `inline-note ${data.ok ? "is-ok" : "is-err"}`;
        els.aiTestResult.textContent = data.ok
          ? `Connected: ${data.provider} (${data.model})`
          : `Failed: ${data.error}`;
        els.aiTestResult.classList.remove("hidden");
      } catch (err) {
        els.aiTestResult.className = "inline-note is-err";
        els.aiTestResult.textContent = `Error: ${err}`;
        els.aiTestResult.classList.remove("hidden");
      } finally {
        btn.disabled = false;
        btn.textContent = "Test";
      }
    });
    els.poolRows.appendChild(row);
  });
}

function updateProviderUI(syncDefault = true) {
  const pid = els.aiProvider.value;
  const info = state.providers.find((p) => p.id === pid);
  if (info) {
    let desc = info.description;
    if (pid === "ollama") {
      desc = state.ollamaModels.length
        ? `Local models detected: ${state.ollamaModels.join(", ")}`
        : "Ollama not detected on localhost:11434.";
    }
    els.providerDesc.textContent = desc;
    els.aiModel.placeholder = info.default_model || "default";
  }

  const isPool = pid === "pool";
  els.apiPoolGroup.classList.toggle("hidden", !isPool);
  if (isPool && state.apiPool.length === 0) {
    state.apiPool = [
      { provider: "groq", model: "llama-3.1-8b-instant", api_key: "", base_url: "", enabled: true },
      { provider: "gemini", model: "gemini-2.5-flash", api_key: "", base_url: "", enabled: true },
      { provider: "devtoolbox", model: "llama-3.2-3b-instruct", api_key: "", base_url: "", enabled: true },
    ];
  }
  if (isPool) {
    renderPoolRows();
  }

  const showExtras = pid !== "auto" && !isPool;
  els.providerExtraGroup.classList.toggle("hidden", !showExtras);

  const showBaseUrl = !isPool && (pid === "ollama" || pid === "custom");
  els.baseUrlGroup.classList.toggle("hidden", !showBaseUrl);
  if (pid === "ollama") {
    els.aiBaseUrl.placeholder = "http://localhost:11434";
    if (!els.aiBaseUrl.value) {
      els.aiBaseUrl.value = "http://localhost:11434";
    }
  } else if (pid === "custom") {
    els.aiBaseUrl.placeholder = "https://.../openai/v1/responses or .../v1";
    if (els.aiBaseUrl.value.trim() === "http://localhost:11434") {
      els.aiBaseUrl.value = "";
    }
  }

  const hideKey = isPool || pid === "devtoolbox" || pid === "ollama" || pid === "auto";
  els.apiKeyGroup.classList.toggle("hidden", hideKey);
  saveLocalSettings(syncDefault);
}

async function initBackend() {
  initTheme();
  try {
    const [provRes, healthRes] = await Promise.all([fetch("/api/providers"), fetch("/api/health")]);
    const [data, health] = await Promise.all([readJsonSafe(provRes), readJsonSafe(healthRes)]);
    if (!provRes.ok || !healthRes.ok || !Array.isArray(data.providers)) {
      setHealth(false, "Offline");
      return;
    }
    state.providers = data.providers || [];
    state.ollamaModels = data.ollama_models || [];

    els.aiProvider.innerHTML = state.providers
      .map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`)
      .join("");

    els.ollamaModelsList.innerHTML = state.ollamaModels
      .map((m) => `<option value="${esc(m)}"></option>`)
      .join("");

    loadLocalSettings();
    updateDryRunUI();
    updateProviderUI(false);
    await verifyCurrentKey(true);
    updateDocumentTitle();
    setHealth(true, health.vercel ? `Ready · ${health.storage}` : state.ollamaModels.length ? "Ready · Ollama" : "Ready");
  } catch {
    setHealth(false, "Offline");
  }
}

function setOverride(url, key, val) {
  if (!state.overridesByUrl[url]) state.overridesByUrl[url] = {};
  if (val === "") {
    delete state.overridesByUrl[url][key];
  } else {
    state.overridesByUrl[url][key] = val;
  }
  saveLocalSettings(false);
}

function getFieldDistributions(url, key) {
  const byUrl = state.distributionsByUrl[url];
  if (!byUrl || !Array.isArray(byUrl[key])) return [];
  return byUrl[key];
}

function setFieldDistributions(url, key, rules) {
  if (!state.distributionsByUrl[url]) state.distributionsByUrl[url] = {};
  if (!rules || !rules.length) {
    delete state.distributionsByUrl[url][key];
  } else {
    state.distributionsByUrl[url][key] = rules;
  }
  saveLocalSettings(false);
}

function findInspectedField(url, key) {
  for (const item of state.inspectedForms || []) {
    if (!item || !item.ok || !item.schema) continue;
    if (item.url !== url && item.schema.resolved_url !== url) continue;
    const match = (item.schema.fields || []).find((f) => f.key === key);
    if (match) return match;
  }
  return null;
}

function computeQuotaCount(rule, totalRuns) {
  const amt = Math.max(0, Number(rule.amount || 0));
  if (!amt) return 0;
  if (rule.mode === "percent") return Math.round((amt / 100) * totalRuns);
  return Math.round(amt);
}

function buildRunOverridesSchedule(url, schema, totalRuns, baseOverrides) {
  if (!totalRuns || totalRuns < 1) return null;
  const distMap =
    state.distributionsByUrl[url] ||
    (schema?.resolved_url ? state.distributionsByUrl[schema.resolved_url] : null) ||
    {};
  const entries = Object.entries(distMap).filter(
    ([, rules]) =>
      Array.isArray(rules) &&
      rules.some((r) => r && String(r.value || "").trim() !== "" && Number(r.amount) > 0)
  );
  if (!entries.length) return null;

  const schedule = Array.from({ length: totalRuns }, () => ({ ...(baseOverrides || {}) }));
  entries.forEach(([fieldKey, rules]) => {
    const slots = [];
    let remaining = totalRuns;
    for (const r of rules) {
      const val = String(r?.value || "").trim();
      if (!val || remaining <= 0) continue;
      const wanted = Math.min(remaining, computeQuotaCount(r, totalRuns));
      for (let i = 0; i < wanted; i++) slots.push(val);
      remaining -= wanted;
    }
    while (slots.length < totalRuns) slots.push(null);
    for (let i = slots.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      const tmp = slots[i];
      slots[i] = slots[j];
      slots[j] = tmp;
    }
    for (let i = 0; i < totalRuns; i++) {
      if (slots[i] !== null) schedule[i][fieldKey] = slots[i];
    }
  });
  return schedule;
}

function renderQuotaBody(url, field) {
  const rules = getFieldDistributions(url, field.key);
  if (!rules.length) return "";
  const selectable = (field.options || []).filter((o) => !o.is_other && o.label);
  const totalRuns = Math.max(1, Number(els.runsPerForm?.value || 1));
  let allocated = 0;
  const rowsHtml = rules
    .map((rule, idx) => {
      const cnt = computeQuotaCount(rule, totalRuns);
      allocated += cnt;
      const valControl =
        selectable.length > 0
          ? `<select class="quota-val" data-url="${esc(url)}" data-key="${esc(field.key)}" data-idx="${idx}">
              ${selectable
                .map(
                  (opt) =>
                    `<option value="${esc(opt.label)}" ${rule.value === opt.label ? "selected" : ""}>${esc(
                      opt.label
                    )}</option>`
                )
                .join("")}
            </select>`
          : `<input class="quota-val" type="text" placeholder="Exact value..." value="${esc(
              rule.value || ""
            )}" data-url="${esc(url)}" data-key="${esc(field.key)}" data-idx="${idx}" />`;
      return `
        <div class="quota-rule">
          ${valControl}
          <input class="quota-amt" type="number" min="0" step="1" value="${esc(
            String(rule.amount ?? 1)
          )}" data-url="${esc(url)}" data-key="${esc(field.key)}" data-idx="${idx}" />
          <select class="quota-mode" data-url="${esc(url)}" data-key="${esc(field.key)}" data-idx="${idx}">
            <option value="count" ${rule.mode !== "percent" ? "selected" : ""}># Count</option>
            <option value="percent" ${rule.mode === "percent" ? "selected" : ""}>% Pct</option>
          </select>
          <button type="button" class="btn btn-ghost btn-xs quota-del-btn" data-url="${esc(
            url
          )}" data-key="${esc(field.key)}" data-idx="${idx}" title="Remove quota">×</button>
        </div>
      `;
    })
    .join("");
  const over = allocated > totalRuns;
  const rem = Math.max(0, totalRuns - allocated);
  const summaryText = over
    ? `Allocated ${allocated} / ${totalRuns} runs (exceeds total runs; clamped to ${totalRuns})`
    : `Allocated ${allocated} / ${totalRuns} runs (${rem} AI-varied)`;
  return `
    <div class="quota-list">${rowsHtml}</div>
    <div class="quota-summary ${over ? "quota-warn" : ""}">${esc(summaryText)}</div>
  `;
}

function renderOverrideInput(url, field) {
  const existing = (state.overridesByUrl[url] && state.overridesByUrl[url][field.key]) || "";
  const selectable = (field.options || []).filter((o) => !o.is_other);

  if (
    [2, 3, 5, 18].includes(field.raw_type) ||
    (field.raw_type === 7 && !field.is_checkbox_grid)
  ) {
    const opts = selectable
      .map(
        (o) =>
          `<option value="${esc(o.label)}" ${existing === o.label ? "selected" : ""}>${esc(
            o.label
          )}</option>`
      )
      .join("");
    const skipOpt = !field.required
      ? `<option value="__SKIP__" ${existing === "__SKIP__" ? "selected" : ""}>Skip optional</option>`
      : "";
    return `
      <select class="override-input" data-url="${esc(url)}" data-key="${esc(field.key)}">
        <option value="">Auto (AI)</option>
        ${skipOpt}
        ${opts}
      </select>
    `;
  }

  return `
    <input
      type="text"
      class="override-input"
      data-url="${esc(url)}"
      data-key="${esc(field.key)}"
      value="${esc(existing)}"
      placeholder="${
        field.raw_type === 4 || (field.raw_type === 7 && field.is_checkbox_grid)
          ? "Auto (AI) or comma-separated"
          : "Auto (AI) or fixed value"
      }"
    >
  `;
}

const inspectorUi = { query: "", filter: "all" };

function isFieldCustomized(url, key) {
  const ovr = state.overridesByUrl[url] && state.overridesByUrl[url][key];
  return Boolean(ovr) || getFieldDistributions(url, key).length > 0;
}

function updateToggleAllLabel() {
  if (!els.toggleAllPagesBtn) return;
  const pages = [...els.inspectorContent.querySelectorAll(".page-block")];
  const anyOpen = pages.some((p) => p.open);
  els.toggleAllPagesBtn.textContent = anyOpen ? "Collapse all" : "Expand all";
}

function applyInspectorFilter() {
  const q = inspectorUi.query.trim().toLowerCase();
  const mode = inspectorUi.filter;
  const active = Boolean(q) || mode !== "all";
  let shown = 0;
  let total = 0;
  els.inspectorContent.querySelectorAll(".page-block").forEach((page) => {
    let pageShown = 0;
    let pageCustom = 0;
    const items = page.querySelectorAll(".field-item");
    items.forEach((it) => {
      total++;
      const custom = isFieldCustomized(it.dataset.url, it.dataset.key);
      it.classList.toggle("is-custom", custom);
      if (custom) pageCustom++;
      let match = true;
      if (q && !(it.dataset.search || "").includes(q)) match = false;
      if (mode === "required" && it.dataset.required !== "1") match = false;
      if (mode === "custom" && !custom) match = false;
      it.classList.toggle("hidden", !match);
      if (match) {
        pageShown++;
        shown++;
      }
    });
    const badge = page.querySelector(".page-custom");
    if (badge) {
      badge.textContent = `${pageCustom} customized`;
      badge.classList.toggle("hidden", !pageCustom);
    }
    page.classList.toggle("hidden", active && pageShown === 0);
    if (active && pageShown > 0) page.open = true;
  });
  if (els.inspectorFilterNote) {
    els.inspectorFilterNote.textContent = active
      ? shown
        ? `Showing ${shown} of ${total} fields`
        : "No fields match this filter."
      : "";
  }
  updateToggleAllLabel();
}

function renderInspector(forms) {
  updateChecklist();
  els.inspectorContent.innerHTML = "";
  const hasFields = forms.some((f) => f && f.ok && f.schema && f.schema.field_count > 0);
  els.inspectorToolbar?.classList.toggle("hidden", !hasFields);
  if (!forms.length) {
    els.inspectorEmpty.classList.remove("hidden");
    return;
  }
  els.inspectorEmpty.classList.add("hidden");
  const openAllByDefault = window.innerWidth >= 640;

  for (const [formIdx, item] of forms.entries()) {
    const card = document.createElement("div");
    card.className = "form-card";

    if (!item.ok) {
      card.innerHTML = `
        <div class="form-card-head">
          <div>
            <h3>Unable to parse form</h3>
            <div class="mono muted-note">${esc(item.url)}</div>
          </div>
          <span class="pill pill-err">Error</span>
        </div>
        <div class="banner banner-err">${esc(item.error)}</div>
      `;
      els.inspectorContent.appendChild(card);
      continue;
    }

    const s = item.schema;
    const blockersHtml = s.blockers.length
      ? `<div class="banner banner-err"><strong>Blocked:</strong> ${esc(s.blockers.join(" | "))}</div>`
      : "";
    const warningsHtml = s.warnings.length
      ? `<div class="banner banner-warn">${esc(s.warnings.join(" | "))}</div>`
      : "";

    const pagesHtml = s.pages
      .map((p) => {
        const nextLabel =
          p.default_next_page < 0 ? "Submit" : `Next → P${p.default_next_page + 1}`;
        const fieldsHtml = p.fields
          .map((f) => {
            const optsHtml = f.options.length
              ? `<div class="options-wrap">${f.options
                  .map(
                    (o) =>
                      `<span class="option-chip">${
                        o.is_other ? "Other" : esc(o.label)
                      }${
                        o.next_page_index !== null && o.next_page_index !== undefined
                          ? o.next_page_index < 0
                            ? " → Submit"
                            : ` → P${o.next_page_index + 1}`
                          : ""
                      }</span>`
                  )
                  .join("")}</div>`
              : "";
            const valHtml = f.validation
              ? `<span class="pill pill-warn">${esc(f.validation.description)}</span>`
              : "";
            const searchText = `${f.display_title} ${f.key} ${f.type_name}`.toLowerCase();
            return `
              <div class="field-item" data-url="${esc(item.url)}" data-key="${esc(f.key)}" data-required="${
                f.required ? "1" : "0"
              }" data-search="${esc(searchText)}">
                <div class="field-top">
                  <div class="field-title">${esc(f.display_title)}</div>
                  <div class="badges">
                    <span class="pill pill-accent">${esc(f.type_name)}</span>
                    ${f.required ? '<span class="pill pill-err">Required</span>' : ""}
                    ${valHtml}
                    <span class="pill mono">${esc(f.key)}</span>
                  </div>
                </div>
                ${f.description ? `<div class="muted-note">${esc(f.description)}</div>` : ""}
                ${optsHtml}
                <div class="override-row">
                  <span class="muted-note">Override</span>
                  ${renderOverrideInput(item.url, f)}
                </div>
                <div class="quota-box" data-url="${esc(item.url)}" data-key="${esc(f.key)}">
                  <div class="quota-header">
                    <span class="muted-note">Distribution / Quotas</span>
                    <button type="button" class="btn btn-ghost btn-xs quota-add-btn" data-url="${esc(
                      item.url
                    )}" data-key="${esc(f.key)}">+ Quota</button>
                  </div>
                  <div class="quota-body">${renderQuotaBody(item.url, f)}</div>
                </div>
              </div>
            `;
          })
          .join("");

        const isOpen = openAllByDefault || p.index === 0;
        return `
          <details class="page-block" id="insp-f${formIdx}-p${p.index}" ${isOpen ? "open" : ""}>
            <summary class="page-head">
              <span class="page-chev" aria-hidden="true"></span>
              <span class="page-title">
                <strong>Page ${p.index + 1} · ${esc(p.title)}</strong>
                <span class="muted-note">${p.fields.length} field(s)</span>
              </span>
              <span class="page-meta">
                <span class="pill pill-accent page-custom hidden"></span>
                <span class="pill">${esc(nextLabel)}</span>
              </span>
            </summary>
            <div class="page-body">
              ${p.description ? `<p class="micro-note">${esc(p.description)}</p>` : ""}
              ${fieldsHtml || '<div class="muted-note">No inputs in this section.</div>'}
            </div>
          </details>
        `;
      })
      .join("");
    const jumpHtml =
      s.pages.length > 1
        ? `<nav class="page-jump" aria-label="Jump to page">${s.pages
            .map(
              (p) =>
                `<button type="button" class="text-chip page-jump-btn" data-target="insp-f${formIdx}-p${p.index}" title="${esc(
                  p.title
                )}">P${p.index + 1}</button>`
            )
            .join("")}</nav>`
        : "";

    card.innerHTML = `
      <div class="form-card-head">
        <div>
          <h3>${esc(s.title)}</h3>
          <div class="mono muted-note">${esc(s.resolved_url)}</div>
        </div>
        <div class="badges">
          <span class="pill pill-ok">${s.page_count} page(s)</span>
          <span class="pill">${s.field_count} field(s)</span>
          <span class="pill">${esc(s.email_mode_name)}</span>
          <button type="button" class="btn btn-ghost btn-xs form-clear-rules-btn" data-url="${esc(item.url)}">Reset rules</button>
        </div>
      </div>
      ${s.description ? `<p class="micro-note">${esc(s.description)}</p>` : ""}
      ${blockersHtml}
      ${warningsHtml}
      ${jumpHtml}
      ${pagesHtml}
    `;
    els.inspectorContent.appendChild(card);
  }

  els.inspectorContent.querySelectorAll(".override-input").forEach((input) => {
    input.addEventListener("change", (e) => {
      setOverride(e.target.dataset.url, e.target.dataset.key, e.target.value.trim());
      applyInspectorFilter();
    });
  });
  els.inspectorContent.querySelectorAll(".page-block").forEach((page) => {
    page.addEventListener("toggle", updateToggleAllLabel);
  });
  applyInspectorFilter();
}

els.inspectorSearch?.addEventListener("input", (e) => {
  inspectorUi.query = e.target.value;
  applyInspectorFilter();
});

els.inspectorFilter?.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-filter]");
  if (!btn) return;
  inspectorUi.filter = btn.dataset.filter;
  els.inspectorFilter.querySelectorAll("[data-filter]").forEach((b) => {
    const on = b === btn;
    b.classList.toggle("active", on);
    b.setAttribute("aria-pressed", on ? "true" : "false");
  });
  applyInspectorFilter();
});

els.toggleAllPagesBtn?.addEventListener("click", () => {
  const pages = [...els.inspectorContent.querySelectorAll(".page-block")];
  const open = !pages.some((p) => p.open);
  pages.forEach((p) => (p.open = open));
  updateToggleAllLabel();
});

function refreshQuotaBoxEl(url, key) {
  const field = findInspectedField(url, key);
  if (!field) return;
  const boxes = els.inspectorContent.querySelectorAll(".quota-box");
  for (const box of boxes) {
    if (box.dataset.url === url && box.dataset.key === key) {
      const body = box.querySelector(".quota-body");
      if (body) body.innerHTML = renderQuotaBody(url, field);
      break;
    }
  }
  applyInspectorFilter();
}

els.inspectorContent.addEventListener("click", (e) => {
  const jumpBtn = e.target.closest(".page-jump-btn");
  if (jumpBtn) {
    const target = document.getElementById(jumpBtn.dataset.target);
    if (target) {
      target.open = true;
      target.scrollIntoView({ behavior: "smooth", block: "start" });
    }
    return;
  }
  const clearBtn = e.target.closest(".form-clear-rules-btn");
  if (clearBtn) {
    const url = clearBtn.dataset.url;
    delete state.overridesByUrl[url];
    delete state.distributionsByUrl[url];
    saveLocalSettings(false);
    renderInspector(state.inspectedForms);
    return;
  }
  const addBtn = e.target.closest(".quota-add-btn");
  if (addBtn) {
    const url = addBtn.dataset.url;
    const key = addBtn.dataset.key;
    const field = findInspectedField(url, key);
    const selectable = (field?.options || []).filter((o) => !o.is_other && o.label);
    const rules = getFieldDistributions(url, key).slice();
    rules.push({
      value: (selectable[0] && selectable[0].label) || "",
      mode: "count",
      amount: 1,
    });
    setFieldDistributions(url, key, rules);
    refreshQuotaBoxEl(url, key);
    return;
  }
  const delBtn = e.target.closest(".quota-del-btn");
  if (delBtn) {
    const url = delBtn.dataset.url;
    const key = delBtn.dataset.key;
    const idx = Number(delBtn.dataset.idx);
    const rules = getFieldDistributions(url, key).slice();
    if (!Number.isNaN(idx) && idx >= 0 && idx < rules.length) {
      rules.splice(idx, 1);
      setFieldDistributions(url, key, rules);
      refreshQuotaBoxEl(url, key);
    }
  }
});

els.inspectorContent.addEventListener("change", (e) => {
  const target = e.target;
  if (
    !target.classList.contains("quota-val") &&
    !target.classList.contains("quota-amt") &&
    !target.classList.contains("quota-mode")
  ) {
    return;
  }
  const url = target.dataset.url;
  const key = target.dataset.key;
  const idx = Number(target.dataset.idx);
  const rules = getFieldDistributions(url, key).slice();
  if (Number.isNaN(idx) || idx < 0 || idx >= rules.length) return;
  const updated = { ...rules[idx] };
  if (target.classList.contains("quota-val")) updated.value = target.value.trim();
  if (target.classList.contains("quota-amt")) updated.amount = Math.max(0, Number(target.value || 0));
  if (target.classList.contains("quota-mode")) updated.mode = target.value === "percent" ? "percent" : "count";
  rules[idx] = updated;
  setFieldDistributions(url, key, rules);
  refreshQuotaBoxEl(url, key);
});

els.runsPerForm?.addEventListener("input", () => {
  els.inspectorContent.querySelectorAll(".quota-box").forEach((box) => {
    const url = box.dataset.url;
    const key = box.dataset.key;
    if (getFieldDistributions(url, key).length) {
      refreshQuotaBoxEl(url, key);
    }
  });
});

function renderPreviews(data) {
  els.previewEmpty.classList.add("hidden");
  els.previewContent.innerHTML = "";

  const header = document.createElement("div");
  header.className = "banner";
  header.innerHTML = `Generated ${data.previews.length} preview(s) for <strong>${esc(
    data.schema.title
  )}</strong> via <strong>${esc(data.provider)}</strong> (<span class="mono">${esc(
    data.model
  )}</span>)${data.is_ai ? "" : " · Heuristic fallback"}.`;
  els.previewContent.appendChild(header);

  data.previews.forEach((p, idx) => {
    const card = document.createElement("details");
    card.className = "run-card";
    card.open = true;
    const rows = Object.entries(p.readable_answers)
      .map(
        ([k, v]) =>
          `<tr><th>${esc(k)}</th><td>${esc(
            Array.isArray(v) ? v.join(", ") : String(v)
          )}</td></tr>`
      )
      .join("");
    card.innerHTML = `
      <summary>
        <strong>Sample #${idx + 1}</strong>
        <span class="pill mono">pages: ${esc(p.page_history.join(","))}</span>
      </summary>
      <table class="kv-table"><tbody>${rows}</tbody></table>
    `;
    els.previewContent.appendChild(card);
  });
}

function appendLog(level, message) {
  const line = document.createElement("div");
  line.className = `log-line log-${level || "info"}`;
  const ts = new Date().toLocaleTimeString();
  line.textContent = `[${ts}] ${message}`;
  els.liveLog.appendChild(line);
  while (els.liveLog.children.length > 300) {
    els.liveLog.removeChild(els.liveLog.firstElementChild);
  }
  els.liveLog.scrollTop = els.liveLog.scrollHeight;
}

function appendRunRecord(rec) {
  const card = document.createElement("details");
  card.className = "run-card";

  const badgeClass =
    rec.status === "submitted" || rec.status === "preview"
      ? "pill-ok"
      : rec.status === "blocked"
      ? "pill-warn"
      : "pill-err";

  const rows = Object.entries(rec.readable_answers || {})
    .map(
      ([k, v]) =>
        `<tr><th>${esc(k)}</th><td>${esc(
          Array.isArray(v) ? v.join(", ") : String(v)
        )}</td></tr>`
    )
    .join("");

  const errorsHtml =
    rec.errors && rec.errors.length
      ? `<div class="banner banner-err" style="margin-top:8px">${esc(rec.errors.join(" | "))}</div>`
      : "";

  card.innerHTML = `
    <summary>
      <div>
        <strong>#${rec.run_index}</strong>
        <span class="muted-note">· ${esc(rec.form_title)}</span>
      </div>
      <div class="badges">
        <span class="pill ${badgeClass}">${esc(rec.status)}</span>
        <span class="pill">${esc(rec.provider)} / ${esc(rec.model)}</span>
        <span class="pill mono">P:${esc((rec.page_history || []).join(","))}</span>
      </div>
    </summary>
    <div class="micro-note" style="margin-top:6px">${esc(rec.message)}</div>
    ${errorsHtml}
    ${rows ? `<table class="kv-table"><tbody>${rows}</tbody></table>` : ""}
  `;
  els.runRecords.prepend(card);
  // Cap rendered DOM cards for 500-2000 run jobs while keeping every record in state.runRecords for JSON/CSV export.
  while (els.runRecords.children.length > 120) {
    els.runRecords.removeChild(els.runRecords.lastElementChild);
  }
}

function setRunningState(running) {
  state.running = running;
  els.startBtn.classList.toggle("hidden", running);
  els.stopBtn.classList.toggle("hidden", !running);
  els.inspectBtn.disabled = running;
  els.previewBtn.disabled = running;
  els.miniProgress?.classList.toggle("hidden", !running);
  document.querySelector(".actions")?.classList.toggle("is-running", running);
}

const LIKERT_OPT_RE =
  /^(?:\d+(?:\s*[-–:.]\s*.*)?|always|often|sometimes|seldom|rarely|never|strongly\s+agree|agree|neutral|undecided|disagree|strongly\s+disagree|very\s+satisfied|satisfied|dissatisfied|very\s+dissatisfied|excellent|good|fair|poor|very\s+good|high|medium|low|moderate|yes|no|maybe|true|false)$/i;

function isHybridLocalField(f) {
  const opts = f.options || [];
  if (!opts.length) return false;
  if (opts.some((o) => o.next_page_index !== null && o.next_page_index !== undefined)) return false;
  const selectable = opts.filter((o) => !o.is_other).map((o) => String(o.label || "").trim());
  if (!selectable.length) return false;
  if ([5, 7, 18].includes(f.raw_type)) return true;
  if (f.raw_type === 2 && selectable.length >= 2) {
    return selectable.every((lbl) => LIKERT_OPT_RE.test(lbl));
  }
  return false;
}

function computeClientBatchSize(schema, aiCfg) {
  const req = Math.max(1, Math.min(8, Number(aiCfg.batch_size || 4)));
  const fields = Array.isArray(schema.fields) ? schema.fields : [];
  const nFields =
    aiCfg.hybrid_mode && fields.length
      ? Math.max(1, fields.filter((f) => !isHybridLocalField(f)).length)
      : schema.field_count || fields.length || 10;
  if (aiCfg.provider === "pool") {
    const active = (aiCfg.api_pool || []).filter((p) => p.enabled !== false);
    if (active.length && active.every((p) => ["groq", "gemini", "openrouter", "custom"].includes(p.provider))) {
      return nFields <= 25 ? req : Math.min(req, 3);
    }
    if (active.length && active.every((p) => p.provider === "devtoolbox") && nFields > 20) {
      return 1;
    }
    return nFields > 12 ? Math.min(req, 2) : req;
  }
  if (["groq", "gemini", "openrouter", "custom"].includes(aiCfg.provider)) {
    return nFields <= 25 ? req : Math.min(req, 3);
  }
  if (nFields > 20) return 1;
  if (nFields > 12) return Math.min(req, 2);
  return req;
}

function sleepAbortable(ms, signal) {
  return new Promise((resolve) => {
    if (ms <= 0) return resolve();
    const timer = setTimeout(resolve, ms);
    if (signal) {
      signal.addEventListener(
        "abort",
        () => {
          clearTimeout(timer);
          resolve();
        },
        { once: true }
      );
    }
  });
}

els.themeToggleBtn.addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  applyTheme(next);
});

els.toggleKeyReqBtn.addEventListener("click", () => {
  els.requestKeyDrawer.classList.toggle("hidden");
});

if (els.toggleShowKeyBtn) {
  els.toggleShowKeyBtn.addEventListener("click", () => {
    const showing = els.accessKeyInput.type === "text";
    els.accessKeyInput.type = showing ? "password" : "text";
    els.toggleShowKeyBtn.textContent = showing ? "Show key" : "Hide key";
  });
}

if (els.clearTabKeysBtn) {
  els.clearTabKeysBtn.addEventListener("click", () => {
    if (state.running) {
      toast("Stop the active job in this tab before clearing its keys.", "warn");
      return;
    }
    els.accessKeyInput.value = "";
    state.accessKey = "";
    els.aiApiKey.value = "";
    state.apiPool = state.apiPool.map((entry) => ({ ...entry, api_key: "" }));
    renderPoolRows();
    saveLocalSettings(false);
    updateKeyUI(null, "Tab keys cleared. Enter or generate a key for this tab only.");
    toast("Keys cleared for this tab.");
    els.accessKeyInput.focus();
  });
}

els.verifyKeyBtn.addEventListener("click", async () => {
  if (!els.accessKeyInput.value.trim()) {
    toast("Enter an access key to verify.", "warn");
    els.accessKeyInput.focus();
    return;
  }
  setBusy(els.verifyKeyBtn, true, "Verifying");
  const ok = await verifyCurrentKey(false);
  setBusy(els.verifyKeyBtn, false);
  if (ok) toast("Access key verified.", "ok");
  else if (state.keyRecord?.status === "pending") toast("Key is still pending admin approval.", "warn");
  else toast("Key could not be verified.", "error");
});
els.accessKeyInput.addEventListener("input", () => {
  state.accessKey = els.accessKeyInput.value.trim();
  saveLocalSettings(true);
});
els.accessKeyInput.addEventListener("change", () => verifyCurrentKey(false));

els.requestKeyBtn.addEventListener("click", async () => {
  setBusy(els.requestKeyBtn, true, "Requesting");
  try {
    const res = await fetch("/api/keys/request", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ label: els.requestKeyLabel.value.trim() }),
    });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) {
      els.generatedKeyBox.className = "inline-note is-err";
      els.generatedKeyBox.textContent = data.error || "Could not request key.";
      els.generatedKeyBox.classList.remove("hidden");
      return;
    }
    state.accessKey = data.key;
    els.accessKeyInput.value = data.key;
    saveLocalSettings();
    els.generatedKeyBox.className = "inline-note is-warn";
    els.generatedKeyBox.innerHTML = `Save this key now: <span class="mono">${esc(
      data.key
    )}</span> <button type="button" id="copyGenKeyBtn" class="text-chip">Copy</button>`;
    els.generatedKeyBox.classList.remove("hidden");
    const copyBtn = document.getElementById("copyGenKeyBtn");
    if (copyBtn) {
      copyBtn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(data.key);
          copyBtn.textContent = "Copied";
          toast("Key copied to clipboard.", "ok");
        } catch {
          copyBtn.textContent = "Select & Copy";
        }
      });
    }
    updateKeyUI(data.record);
    toast("Key requested. Save it, then wait for admin approval.", "ok");
  } catch (err) {
    els.generatedKeyBox.className = "inline-note is-err";
    els.generatedKeyBox.textContent = `Network error: ${err}`;
    els.generatedKeyBox.classList.remove("hidden");
  } finally {
    setBusy(els.requestKeyBtn, false);
  }
});

els.aiProvider.addEventListener("change", () => {
  if (els.aiProvider.value === "pool" && Number(els.concurrency.value || 1) === 1) {
    els.concurrency.value = "3";
  }
  updateProviderUI();
});

els.addPoolApiBtn.addEventListener("click", () => {
  state.apiPool.push({
    provider: "groq",
    model: "llama-3.1-8b-instant",
    api_key: "",
    base_url: "",
    enabled: true,
  });
  renderPoolRows();
  saveLocalSettings();
});

[els.aiModel, els.aiBaseUrl, els.aiApiKey, els.concurrency, els.diversityMode, els.batchSize, els.allowFallbackToggle, els.hybridModeToggle, els.identitySource].forEach(
  (el) => el && el.addEventListener("change", () => saveLocalSettings(true))
);

[els.formUrls, els.runsPerForm, els.delaySeconds, els.jitterSeconds, els.dryRunToggle, els.userInput].forEach(
  (el) => el.addEventListener("change", () => saveLocalSettings(false))
);
els.formUrls.addEventListener("input", () => updateChecklist());
els.dryRunToggle.addEventListener("change", updateDryRunUI);

document.querySelectorAll(".text-chip[data-preset]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".text-chip[data-preset]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    els.userInput.value = PRESETS[btn.dataset.preset] || "";
    saveLocalSettings(false);
  });
});

els.userInput.addEventListener("input", () => {
  const val = els.userInput.value;
  document.querySelectorAll(".text-chip[data-preset]").forEach((b) => {
    b.classList.toggle("active", PRESETS[b.dataset.preset] === val);
  });
});

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

document.querySelector(".tabbar")?.addEventListener("keydown", (e) => {
  const tabs = [...document.querySelectorAll(".tab-btn")];
  const idx = tabs.indexOf(document.activeElement);
  if (idx < 0) return;
  let next = -1;
  if (e.key === "ArrowRight") next = (idx + 1) % tabs.length;
  else if (e.key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
  else if (e.key === "Home") next = 0;
  else if (e.key === "End") next = tabs.length - 1;
  if (next < 0) return;
  e.preventDefault();
  tabs[next].focus();
  switchTab(tabs[next].dataset.tab);
});

els.testAiBtn.addEventListener("click", async () => {
  setBusy(els.testAiBtn, true, "Testing");
  els.aiTestResult.className = "inline-note";
  els.aiTestResult.textContent = "Testing connection...";
  els.aiTestResult.classList.remove("hidden");
  try {
    const res = await fetch("/api/providers/test", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(getAiPayload()),
    });
    const data = await readJsonSafe(res);
    if (res.ok && data.ok) {
      els.aiTestResult.className = "inline-note is-ok";
      const details = Array.isArray(data.results)
        ? " · " + data.results.map((r) => `${r.name}: ${r.ok ? "ok" : "fail"}`).join(", ")
        : "";
      els.aiTestResult.textContent = `Connected: ${data.provider} (${data.model})${details}`;
      toast("AI connection OK.", "ok");
    } else {
      els.aiTestResult.className = "inline-note is-err";
      els.aiTestResult.textContent = `Failed: ${data.error}`;
      toast("AI connection failed.", "error");
      if (res.status === 401 || res.status === 403) verifyCurrentKey(true);
    }
  } catch (err) {
    els.aiTestResult.className = "inline-note is-err";
    els.aiTestResult.textContent = `Network error: ${err}`;
  } finally {
    setBusy(els.testAiBtn, false);
  }
});

els.inspectBtn.addEventListener("click", async () => {
  if (!requireUnlocked()) return;
  const urls = parseUrls();
  if (!urls.length) {
    toast("Add at least one form URL.", "warn");
    els.formUrls.focus();
    return;
  }
  setBusy(els.inspectBtn, true, "Inspecting");
  switchTab("inspector", true);
  try {
    const res = await fetch("/api/inspect", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ urls }),
    });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) {
      if (res.status === 401 || res.status === 403) updateKeyUI(state.keyRecord, data.error);
      toast(data.error || "Failed to inspect forms.", "error");
      return;
    }
    if (data.key) updateKeyUI(data.key);
    state.inspectedForms = data.forms || [];
    renderInspector(state.inspectedForms);
    updateDocumentTitle();
    const okCount = state.inspectedForms.filter((f) => f && f.ok).length;
    const badCount = state.inspectedForms.length - okCount;
    toast(
      badCount ? `Inspected ${okCount} form(s), ${badCount} failed.` : `Inspected ${okCount} form(s).`,
      badCount ? "warn" : "ok"
    );
  } catch (err) {
    toast(`Error inspecting forms: ${err}`, "error");
  } finally {
    setBusy(els.inspectBtn, false);
  }
});

els.previewBtn.addEventListener("click", async () => {
  if (!requireUnlocked()) return;
  const urls = parseUrls();
  if (!urls.length) {
    toast("Add at least one form URL.", "warn");
    els.formUrls.focus();
    return;
  }
  const targetUrl = urls[0];
  const previewCount = Math.min(2, Number(els.runsPerForm.value || 1));
  const inspectedMatch = (state.inspectedForms || []).find(
    (f) => f && f.ok && (f.url === targetUrl || f.schema?.resolved_url === targetUrl)
  );
  const basePreviewOvr = state.overridesByUrl[targetUrl] || {};
  const previewSchedule = inspectedMatch
    ? buildRunOverridesSchedule(targetUrl, inspectedMatch.schema, previewCount, basePreviewOvr)
    : null;
  setBusy(els.previewBtn, true, "Generating");
  switchTab("preview", true);
  try {
    const res = await fetch("/api/preview", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        url: targetUrl,
        user_input: els.userInput.value,
        overrides: basePreviewOvr,
        overrides_list: previewSchedule || undefined,
        count: previewCount,
        ai: getAiPayload(),
      }),
    });
    const data = await readJsonSafe(res);
    if (!res.ok || !data.ok) {
      if (res.status === 401 || res.status === 403) updateKeyUI(state.keyRecord, data.error);
      els.previewEmpty.classList.add("hidden");
      els.previewContent.innerHTML = `<div class="banner banner-err">${esc(data.error)}</div>`;
      return;
    }
    if (data.key) updateKeyUI(data.key);
    renderPreviews(data);
    toast(`Generated ${data.previews.length} preview(s).`, "ok");
  } catch (err) {
    toast(`Preview error: ${err}`, "error");
  } finally {
    setBusy(els.previewBtn, false);
  }
});

function formatDuration(totalSec) {
  if (totalSec < 60) return `${Math.max(5, Math.round(totalSec / 5) * 5)} sec`;
  const mins = Math.round(totalSec / 60);
  if (mins < 60) return `${mins} min`;
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

function buildRunSummary() {
  const urls = parseUrls();
  const runsPerForm = Math.max(1, Math.min(2000, Number(els.runsPerForm.value || 1)));
  const concurrency = Math.max(1, Math.min(8, Number(els.concurrency.value || 1)));
  const delaySec = Math.max(0, Number(els.delaySeconds.value || 0));
  const jitterSec = Math.max(0, Number(els.jitterSeconds.value || 0));
  const batch = Math.max(1, Math.min(8, Number(els.batchSize.value || 4)));
  const dryRun = els.dryRunToggle.checked;
  const total = urls.length * runsPerForm;
  const chunks = urls.length * Math.ceil(runsPerForm / batch);
  // Rough planning estimate: ~6s per AI batch call plus inter-batch pacing for live runs.
  const perChunkSec = 6 + (dryRun ? 0 : delaySec + jitterSec / 2);
  const estSec = Math.ceil(chunks / Math.min(concurrency, chunks || 1)) * perChunkSec;
  const providerOpt = els.aiProvider.selectedOptions?.[0];
  const providerName = providerOpt ? providerOpt.textContent : els.aiProvider.value;
  const model = els.aiModel.value.trim();
  const poolCount = state.apiPool.filter((p) => p.enabled !== false).length;
  return { urls, runsPerForm, concurrency, delaySec, jitterSec, dryRun, total, estSec, providerName, model, poolCount };
}

function openRunConfirm() {
  const sum = buildRunSummary();
  const ai =
    els.aiProvider.value === "pool"
      ? `${sum.providerName} · ${sum.poolCount} API(s)`
      : `${sum.providerName}${sum.model ? ` · ${sum.model}` : ""}`;
  const rows = [
    ["Mode", sum.dryRun ? "Dry run (nothing submitted)" : "Live submissions"],
    ["Forms", String(sum.urls.length)],
    ["Runs per form", String(sum.runsPerForm)],
    ["Total responses", String(sum.total)],
    ["Workers", String(sum.concurrency)],
    ["AI", ai],
    ["Pacing", sum.dryRun ? "Skipped in dry run" : `${sum.delaySec}s delay + up to ${sum.jitterSec}s jitter`],
    ["Estimated time", `~${formatDuration(sum.estSec)}`],
  ];
  els.runConfirmSummary.innerHTML = rows
    .map(([k, v]) => `<div class="summary-row"><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`)
    .join("");
  els.runConfirmBadge.className = `pill ${sum.dryRun ? "pill-ok" : "pill-warn"}`;
  els.runConfirmBadge.textContent = sum.dryRun ? "Dry run" : "Live";
  els.runConfirmTitle.textContent = sum.dryRun ? "Start dry run?" : "Start live run?";
  els.runConfirmSub.textContent = sum.dryRun
    ? "Responses are generated and validated, but not submitted."
    : "Responses will be submitted to the target form(s).";
  els.runConfirmBtn.textContent = sum.dryRun ? "Start dry run" : `Submit ${sum.total} response(s)`;
  els.runConfirmBtn.classList.toggle("is-live", !sum.dryRun);

  const keyRec = state.keyRecord;
  const remaining = keyRec && keyRec.max_runs > 0 ? keyRec.max_runs - Number(keyRec.runs_used || 0) : Infinity;
  const warnings = [];
  if (!sum.dryRun && sum.total >= 100) warnings.push(`This is a large live job (${sum.total} responses).`);
  if (sum.total > remaining) warnings.push(`Your key has ${remaining} run(s) left; the job may stop early.`);
  els.runConfirmWarn.textContent = warnings.join(" ");
  els.runConfirmWarn.classList.toggle("hidden", !warnings.length);

  if (typeof els.runConfirmDialog.showModal === "function") {
    els.runConfirmDialog.returnValue = "";
    els.runConfirmDialog.showModal();
  } else if (window.confirm(`${els.runConfirmTitle.textContent} ${sum.total} response(s).`)) {
    startRun();
  }
}

els.runConfirmDialog?.addEventListener("close", () => {
  if (els.runConfirmDialog.returnValue === "confirm") startRun();
});

els.startBtn.addEventListener("click", () => {
  if (!requireUnlocked()) return;
  if (!parseUrls().length) {
    toast("Add at least one form URL.", "warn");
    els.formUrls.focus();
    return;
  }
  openRunConfirm();
});

async function startRun() {
  const urls = parseUrls();
  if (!urls.length) return;

  const runsPerForm = Math.max(1, Math.min(2000, Number(els.runsPerForm.value || 1)));
  const concurrency = Math.max(1, Math.min(8, Number(els.concurrency.value || 1)));
  const delaySec = Math.max(0, Number(els.delaySeconds.value || 0));
  const jitterSec = Math.max(0, Number(els.jitterSeconds.value || 0));
  const dryRun = els.dryRunToggle.checked;
  const aiPayload = getAiPayload();
  const totalTarget = urls.length * runsPerForm;
  saveLocalSettings(false);

  state.stopRequested = false;
  state.abortControllers = [];
  state.runRecords = [];
  els.liveLog.innerHTML = "";
  els.runRecords.innerHTML = "";
  els.jobStatus.textContent = dryRun ? "Dry run" : "Running";
  els.jobProgressText.textContent = `0 / ${totalTarget}`;
  els.jobSuccessCount.textContent = "0";
  els.jobFailCount.textContent = "0";
  els.progressBar.style.width = "0%";
  els.exportJsonBtn.disabled = true;
  els.exportCsvBtn.disabled = true;
  setRunningState(true);
  updateMiniProgress(0, totalTarget, dryRun ? "Dry run" : "Submitting");
  switchTab("runner", true);

  let completed = 0;
  let succeeded = 0;
  let failed = 0;
  let globalIndex = 1;

  function updateProgressUI() {
    const pct = totalTarget ? Math.round((completed / totalTarget) * 100) : 100;
    els.progressBar.style.width = `${pct}%`;
    els.jobProgressText.textContent = `${completed} / ${totalTarget}`;
    els.jobSuccessCount.textContent = String(succeeded);
    els.jobFailCount.textContent = String(failed);
    updateDocumentTitle(`${completed}/${totalTarget}`);
    updateMiniProgress(completed, totalTarget);
    if (state.runRecords.length > 0) {
      els.exportJsonBtn.disabled = false;
      els.exportCsvBtn.disabled = false;
    }
  }

  try {
    appendLog("info", `Inspecting ${urls.length} form(s)...`);
    const inspRes = await fetch("/api/inspect", {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ urls }),
    });
    const inspData = await readJsonSafe(inspRes);
    if (!inspRes.ok || !inspData.ok) {
      appendLog("error", inspData.error || "Failed to inspect forms.");
      if (inspRes.status === 401 || inspRes.status === 403) {
        updateKeyUI(state.keyRecord, inspData.error);
        verifyCurrentKey(true);
      }
      els.jobStatus.textContent = "failed";
      setRunningState(false);
      return;
    }
    if (inspData.key) updateKeyUI(inspData.key);

    const inspectedList = inspData.forms || [];
    state.inspectedForms = inspectedList;
    renderInspector(inspectedList);

    const tasks = [];
    inspectedList.forEach((item, idx) => {
      const formIndex = idx + 1;
      if (!item.ok) {
        appendLog("error", `[Form ${formIndex}] Parse failed: ${item.error}`);
        for (let i = 0; i < runsPerForm; i++) {
          const rec = {
            run_index: globalIndex++,
            form_index: formIndex,
            form_url: item.url,
            form_title: "Unparsed Form",
            status: "failed",
            provider: "none",
            model: "none",
            is_ai: false,
            page_history: [],
            readable_answers: {},
            raw_tuples: [],
            message: item.error,
            errors: [item.error],
          };
          state.runRecords.push(rec);
          appendRunRecord(rec);
          completed++;
          failed++;
        }
        updateProgressUI();
        return;
      }

      const schema = item.schema;
      appendLog("info", `[Form ${formIndex}] Parsed "${schema.title}" (${schema.page_count} pages, ${schema.field_count} fields)`);
      if (schema.is_blocked) {
        const msg = schema.blockers.join("; ");
        appendLog("warn", `[Form ${formIndex}] Blocked: ${msg}`);
        for (let i = 0; i < runsPerForm; i++) {
          const rec = {
            run_index: globalIndex++,
            form_index: formIndex,
            form_url: item.url,
            form_title: schema.title,
            status: "blocked",
            provider: "none",
            model: "none",
            is_ai: false,
            page_history: [],
            readable_answers: {},
            raw_tuples: [],
            message: msg,
            errors: schema.blockers,
          };
          state.runRecords.push(rec);
          appendRunRecord(rec);
          completed++;
          failed++;
        }
        updateProgressUI();
        return;
      }

      const chunkSz = computeClientBatchSize(schema, aiPayload);
      const baseOverrides = state.overridesByUrl[item.url] || state.overridesByUrl[schema.resolved_url] || {};
      const runSchedule = buildRunOverridesSchedule(item.url, schema, runsPerForm, baseOverrides);
      let rem = runsPerForm;
      let offset = 0;
      while (rem > 0) {
        const c = Math.min(chunkSz, rem);
        const chunkOverridesList = runSchedule ? runSchedule.slice(offset, offset + c) : null;
        tasks.push({
          url: item.url,
          formIndex,
          schema,
          count: c,
          startRunIndex: globalIndex,
          overrides: baseOverrides,
          overridesList: chunkOverridesList,
        });
        globalIndex += c;
        offset += c;
        rem -= c;
      }
    });

    if (tasks.length > 0) {
      const workerCount = Math.min(concurrency, tasks.length);
      appendLog("info", `Running ${tasks.length} batch chunk(s) across ${workerCount} parallel worker(s)...`);
      let nextTaskIdx = 0;
      const haltedForms = new Set();

      async function workerLoop() {
        while (!state.stopRequested) {
          const myIdx = nextTaskIdx++;
          if (myIdx >= tasks.length) break;
          const task = tasks[myIdx];
          if (haltedForms.has(task.formIndex)) continue;

          const ctrl = new AbortController();
          state.abortControllers.push(ctrl);

          const maxChunkAttempts = 2;
          let aborted = false;
          for (let attempt = 1; attempt <= maxChunkAttempts && !state.stopRequested; attempt++) {
            try {
              const res = await fetch("/api/run-chunk", {
                method: "POST",
                headers: authHeaders({ "Content-Type": "application/json" }),
                signal: ctrl.signal,
                body: JSON.stringify({
                  url: task.url,
                  form_index: task.formIndex,
                  schema: task.schema,
                  count: task.count,
                  start_run_index: task.startRunIndex,
                  dry_run: dryRun,
                  user_input: els.userInput.value,
                  overrides: task.overrides,
                  overrides_list: task.overridesList || undefined,
                  ai: aiPayload,
                }),
              });
              const data = await readJsonSafe(res);
              const isTransientHttp =
                res.status === 502 || res.status === 503 || res.status === 504 || Boolean(data._nonJson);
              if ((!res.ok || !data.ok) && isTransientHttp && attempt < maxChunkAttempts && !state.stopRequested) {
                appendLog(
                  "warn",
                  `[Runs #${task.startRunIndex}..#${task.startRunIndex + task.count - 1}] Transient gateway response (HTTP ${res.status}); retrying once...`
                );
                await sleepAbortable(1500 + Math.round(Math.random() * 2000), ctrl.signal);
                continue;
              }
              if (!res.ok || !data.ok) {
                appendLog("error", `[Runs #${task.startRunIndex}..#${task.startRunIndex + task.count - 1}] ${data.error || "Chunk error"}`);
                if (res.status === 401 || res.status === 403) {
                  state.stopRequested = true;
                  updateKeyUI(state.keyRecord, data.error);
                  verifyCurrentKey(true);
                }
                for (let i = 0; i < task.count; i++) {
                  const rec = {
                    run_index: task.startRunIndex + i,
                    form_index: task.formIndex,
                    form_url: task.url,
                    form_title: task.schema.title,
                    status: "failed",
                    provider: aiPayload.provider,
                    model: aiPayload.model || "auto",
                    is_ai: false,
                    page_history: [],
                    readable_answers: {},
                    raw_tuples: [],
                    message: data.error || "Request failed",
                    errors: [data.error || "Request failed"],
                  };
                  state.runRecords.push(rec);
                  appendRunRecord(rec);
                  completed++;
                  failed++;
                }
                updateProgressUI();
                break;
              }

              if (data.key) updateKeyUI(data.key);
              if (Array.isArray(data.notes)) {
                data.notes.forEach((n) => appendLog("warn", n));
              }
              for (const rec of data.records || []) {
                state.runRecords.push(rec);
                appendRunRecord(rec);
                completed++;
                if (rec.status === "submitted" || rec.status === "preview") {
                  succeeded++;
                } else {
                  failed++;
                }
              }
              if (data.halted) {
                haltedForms.add(task.formIndex);
                appendLog("warn", `[Form ${task.formIndex}] Halted remaining batches due to target block.`);
              }
              updateProgressUI();
              break;
            } catch (err) {
              if (err.name === "AbortError") {
                aborted = true;
                break;
              }
              if (attempt < maxChunkAttempts && !state.stopRequested) {
                appendLog("warn", `[Runs #${task.startRunIndex}] Transient network error (${err}); retrying once...`);
                await sleepAbortable(1500 + Math.round(Math.random() * 2000), ctrl.signal);
                continue;
              }
              appendLog("error", `[Runs #${task.startRunIndex}] Network error: ${err}`);
              for (let i = 0; i < task.count; i++) {
                const rec = {
                  run_index: task.startRunIndex + i,
                  form_index: task.formIndex,
                  form_url: task.url,
                  form_title: task.schema.title,
                  status: "failed",
                  provider: aiPayload.provider,
                  model: aiPayload.model || "auto",
                  is_ai: false,
                  page_history: [],
                  readable_answers: {},
                  raw_tuples: [],
                  message: String(err),
                  errors: [String(err)],
                };
                state.runRecords.push(rec);
                appendRunRecord(rec);
                completed++;
                failed++;
              }
              updateProgressUI();
            }
          }
          if (aborted) break;

          if (!dryRun && !state.stopRequested && (delaySec > 0 || jitterSec > 0)) {
            const waitMs = Math.round((delaySec + Math.random() * jitterSec) * 1000);
            if (waitMs > 0) await sleepAbortable(waitMs, ctrl.signal);
          }
        }
      }

      await Promise.all(Array.from({ length: workerCount }, () => workerLoop()));
    }

    els.jobStatus.textContent = state.stopRequested ? "stopped" : "completed";
    appendLog("info", `Finished (${els.jobStatus.textContent}): ${succeeded} ok, ${failed} failed.`);
    toast(
      `${state.stopRequested ? "Run stopped" : "Run complete"}: ${succeeded} ok, ${failed} failed.`,
      failed && !succeeded ? "error" : failed ? "warn" : "ok",
      6000
    );
  } finally {
    setRunningState(false);
    updateProgressUI();
  }
}

els.stopBtn.addEventListener("click", () => {
  state.stopRequested = true;
  state.abortControllers.forEach((c) => {
    try {
      c.abort();
    } catch {
      // Ignore
    }
  });
  appendLog("warn", "Stopping active requests...");
});

function downloadBlob(filename, content, mime) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

els.exportJsonBtn.addEventListener("click", () => {
  const sorted = [...state.runRecords].sort((a, b) => a.run_index - b.run_index);
  downloadBlob(
    `gform-results-${Date.now()}.json`,
    JSON.stringify({ records: sorted }, null, 2),
    "application/json;charset=utf-8"
  );
});

els.exportCsvBtn.addEventListener("click", () => {
  const sorted = [...state.runRecords].sort((a, b) => a.run_index - b.run_index);
  const csvEsc = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const lines = [
    ["run_index", "form_index", "form_title", "form_url", "status", "provider", "model", "page_history", "message", "answers_json", "errors"].join(","),
    ...sorted.map((r) =>
      [
        r.run_index,
        r.form_index,
        csvEsc(r.form_title),
        csvEsc(r.form_url),
        r.status,
        r.provider,
        csvEsc(r.model),
        csvEsc((r.page_history || []).join(",")),
        csvEsc(r.message),
        csvEsc(JSON.stringify(r.readable_answers || {})),
        csvEsc((r.errors || []).join(" | ")),
      ].join(",")
    ),
  ];
  downloadBlob(`gform-results-${Date.now()}.csv`, lines.join("\n"), "text/csv;charset=utf-8");
});

updateDryRunUI();
applyLockState();
initBackend();
