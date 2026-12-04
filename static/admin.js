const adminState = {
  filterStatus: "all",
  filterKeyId: "",
  keys: [],
  logs: [],
  refreshTimer: null,
};

const aels = {
  themeToggleBtn: document.getElementById("themeToggleBtn"),
  logoutBtn: document.getElementById("logoutBtn"),
  loginCard: document.getElementById("loginCard"),
  adminDashboard: document.getElementById("adminDashboard"),
  adminPasswordInput: document.getElementById("adminPasswordInput"),
  adminConfigWarn: document.getElementById("adminConfigWarn"),
  loginError: document.getElementById("loginError"),
  loginBtn: document.getElementById("loginBtn"),
  ephemeralWarn: document.getElementById("ephemeralWarn"),
  statPending: document.getElementById("statPending"),
  statActive: document.getElementById("statActive"),
  statRevoked: document.getElementById("statRevoked"),
  statRuns: document.getElementById("statRuns"),
  statIpAlerts: document.getElementById("statIpAlerts"),
  statStorage: document.getElementById("statStorage"),
  autoRefreshToggle: document.getElementById("autoRefreshToggle"),
  refreshAdminBtn: document.getElementById("refreshAdminBtn"),
  newKeyLabel: document.getElementById("newKeyLabel"),
  newKeyMaxIps: document.getElementById("newKeyMaxIps"),
  newKeyMaxRuns: document.getElementById("newKeyMaxRuns"),
  issueKeyBtn: document.getElementById("issueKeyBtn"),
  issuedKeyResult: document.getElementById("issuedKeyResult"),
  keysTableBody: document.getElementById("keysTableBody"),
  logsTableBody: document.getElementById("logsTableBody"),
  logFilterLabel: document.getElementById("logFilterLabel"),
  clearLogFilterBtn: document.getElementById("clearLogFilterBtn"),
};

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
    const prefersLight =
      window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
    savedTheme = prefersLight ? "light" : "dark";
  }
  applyTheme(savedTheme);
} catch {
  applyTheme("dark");
}

function renderKeysTable() {
  const filtered = adminState.keys.filter((k) =>
    adminState.filterStatus === "all" ? true : k.status === adminState.filterStatus
  );

  if (!filtered.length) {
    aels.keysTableBody.innerHTML = '<tr><td colspan="6" class="muted-note">No keys in this filter.</td></tr>';
    return;
  }

  aels.keysTableBody.innerHTML = "";
  filtered.forEach((k) => {
    const tr = document.createElement("tr");
    const badgeCls =
      k.status === "active" ? "pill-ok" : k.status === "pending" ? "pill-warn" : "pill-err";
    const boundList = (k.bound_ips || []).map((ip) => `<span class="pill mono">${esc(ip)}</span>`).join(" ");
    const quotaText = k.max_runs > 0 ? `${k.runs_used} / ${k.max_runs}` : `${k.runs_used} / ∞`;

    tr.innerHTML = `
      <td data-label="User / Key">
        <div><strong>${esc(k.label || "(unnamed)")}</strong></div>
        <div class="mono muted-note">${esc(k.key_prefix)} · ${esc(k.key_id)}</div>
        <div class="muted-note">Req IP: <span class="mono">${esc(k.requested_ip || "-")}</span></div>
      </td>
      <td data-label="Status"><span class="pill ${badgeCls}">${esc(k.status)}</span></td>
      <td data-label="Runs">
        <div>${esc(quotaText)}</div>
        <div style="margin-top:4px;display:flex;gap:4px;align-items:center">
          <span class="muted-note">Cap:</span>
          <input type="number" min="0" class="num-mini k-max-runs" value="${esc(k.max_runs)}">
        </div>
      </td>
      <td data-label="IP Lock">
        <div class="badges">${boundList || '<span class="muted-note">Unbound</span>'}</div>
        <div style="margin-top:4px;display:flex;gap:4px;align-items:center">
          <span class="muted-note">Max IPs:</span>
          <input type="number" min="0" class="num-mini k-max-ips" value="${esc(k.max_ips)}">
        </div>
      </td>
      <td data-label="Last Seen">
        <div class="mono">${esc(k.last_ip || "-")}</div>
        <div class="muted-note">${esc(fmtTime(k.last_used_at || k.created_at))}</div>
      </td>
      <td data-label="Actions" class="td-actions">
        <div class="badges">
          ${
            k.status !== "active"
              ? '<button type="button" class="btn btn-xs btn-primary act-approve">Authorize</button>'
              : ""
          }
          ${
            k.status !== "revoked"
              ? '<button type="button" class="btn btn-xs btn-danger act-revoke">Revoke</button>'
              : ""
          }
          <button type="button" class="btn btn-xs btn-ghost act-save">Save Limits</button>
          <button type="button" class="btn btn-xs btn-ghost act-clear-ips">Reset IPs</button>
          <button type="button" class="btn btn-xs btn-ghost act-logs">Logs</button>
          <button type="button" class="btn btn-xs btn-ghost act-delete">Delete</button>
        </div>
      </td>
    `;

    const maxIpsEl = tr.querySelector(".k-max-ips");
    const maxRunsEl = tr.querySelector(".k-max-runs");

    async function patchKey(payload) {
      const res = await fetch(`/api/admin/keys/${k.key_id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      await readJsonSafe(res);
      await loadOverview();
    }

    const approveBtn = tr.querySelector(".act-approve");
    if (approveBtn) {
      approveBtn.addEventListener("click", () =>
        patchKey({
          status: "active",
          max_ips: Number(maxIpsEl.value || 0),
          max_runs: Number(maxRunsEl.value || 0),
        })
      );
    }

    const revokeBtn = tr.querySelector(".act-revoke");
    if (revokeBtn) {
      revokeBtn.addEventListener("click", () => patchKey({ status: "revoked" }));
    }

    tr.querySelector(".act-save").addEventListener("click", () =>
      patchKey({
        max_ips: Number(maxIpsEl.value || 0),
        max_runs: Number(maxRunsEl.value || 0),
      })
    );

    tr.querySelector(".act-clear-ips").addEventListener("click", () =>
      patchKey({ clear_bound_ips: true })
    );

    tr.querySelector(".act-logs").addEventListener("click", () => {
      adminState.filterKeyId = k.key_id;
      aels.logFilterLabel.textContent = `Filtered: ${k.label || k.key_prefix}`;
      aels.clearLogFilterBtn.classList.remove("hidden");
      loadOverview();
    });

    tr.querySelector(".act-delete").addEventListener("click", async () => {
      if (!confirm(`Delete key ${k.key_prefix} and its logs?`)) return;
      await fetch(`/api/admin/keys/${k.key_id}`, { method: "DELETE" });
      await loadOverview();
    });

    aels.keysTableBody.appendChild(tr);
  });
}

function renderLogsTable() {
  if (!adminState.logs.length) {
    aels.logsTableBody.innerHTML = '<tr><td colspan="7" class="muted-note">No usage logs yet.</td></tr>';
    return;
  }

  aels.logsTableBody.innerHTML = adminState.logs
    .map((lg) => {
      const statusCls =
        lg.status === "ok"
          ? "pill-ok"
          : lg.status === "pending"
          ? "pill-warn"
          : "pill-err";
      return `
        <tr>
          <td data-label="Time" class="muted-note">${esc(fmtTime(lg.created_at))}</td>
          <td data-label="User / Key">
            <div>${esc(lg.label || "-")}</div>
            <div class="mono muted-note">${esc(lg.key_prefix)}</div>
          </td>
          <td data-label="Client IP" class="mono">${esc(lg.client_ip)}</td>
          <td data-label="Action" class="mono">${esc(lg.action)}</td>
          <td data-label="Status"><span class="pill ${statusCls}">${esc(lg.status)}</span></td>
          <td data-label="Runs">${esc(lg.succeeded_runs)}/${esc(lg.requested_runs || lg.succeeded_runs + lg.failed_runs)}</td>
          <td data-label="Target & Details">
            <div class="mono muted-note">${esc(lg.target_url || "-")}</div>
            <div>${esc(lg.detail || "")}</div>
            <div class="muted-note">${esc((lg.user_agent || "").slice(0, 70))}</div>
          </td>
        </tr>
      `;
    })
    .join("");
}

async function loadOverview() {
  const qs = adminState.filterKeyId ? `?key_id=${encodeURIComponent(adminState.filterKeyId)}` : "";
  const res = await fetch(`/api/admin/overview${qs}`);
  if (res.status === 401) {
    showLoggedOut();
    return;
  }
  const data = await readJsonSafe(res);
  if (!res.ok || !data.ok) return;

  aels.ephemeralWarn.classList.toggle("hidden", !data.ephemeral_warning);
  aels.statPending.textContent = String(data.stats.pending_keys);
  aels.statActive.textContent = String(data.stats.active_keys);
  aels.statRevoked.textContent = String(data.stats.revoked_keys);
  aels.statRuns.textContent = String(data.stats.total_runs_used);
  aels.statIpAlerts.textContent = String(data.stats.ip_violations);
  aels.statStorage.textContent = data.storage;

  adminState.keys = data.keys || [];
  adminState.logs = data.logs || [];
  renderKeysTable();
  renderLogsTable();
}

function showLoggedIn() {
  aels.loginCard.classList.add("hidden");
  aels.adminDashboard.classList.remove("hidden");
  aels.logoutBtn.classList.remove("hidden");
  loadOverview();
  if (!adminState.refreshTimer) {
    adminState.refreshTimer = setInterval(() => {
      if (aels.autoRefreshToggle.checked && !aels.adminDashboard.classList.contains("hidden")) {
        loadOverview();
      }
    }, 10000);
  }
}

function showLoggedOut() {
  aels.loginCard.classList.remove("hidden");
  aels.adminDashboard.classList.add("hidden");
  aels.logoutBtn.classList.add("hidden");
}

aels.loginBtn.addEventListener("click", async () => {
  aels.loginError.classList.add("hidden");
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
  }
});

aels.adminPasswordInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") aels.loginBtn.click();
});

aels.logoutBtn.addEventListener("click", async () => {
  await fetch("/api/admin/logout", { method: "POST" });
  showLoggedOut();
});

aels.refreshAdminBtn.addEventListener("click", loadOverview);

aels.clearLogFilterBtn.addEventListener("click", () => {
  adminState.filterKeyId = "";
  aels.logFilterLabel.textContent = "";
  aels.clearLogFilterBtn.classList.add("hidden");
  loadOverview();
});

document.querySelectorAll("#statusFilters .text-chip").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#statusFilters .text-chip").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    adminState.filterStatus = btn.dataset.status;
    renderKeysTable();
  });
});

aels.issueKeyBtn.addEventListener("click", async () => {
  aels.issueKeyBtn.disabled = true;
  try {
    const res = await fetch("/api/admin/keys", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        label: aels.newKeyLabel.value.trim(),
        max_ips: Number(aels.newKeyMaxIps.value || 0),
        max_runs: Number(aels.newKeyMaxRuns.value || 0),
      }),
    });
    const data = await readJsonSafe(res);
    if (res.ok && data.ok) {
      aels.issuedKeyResult.innerHTML = `Issued active key (copy once): <span class="mono">${esc(
        data.key
      )}</span>`;
      aels.issuedKeyResult.classList.remove("hidden");
      aels.newKeyLabel.value = "";
      await loadOverview();
    }
  } finally {
    aels.issueKeyBtn.disabled = false;
  }
});

async function initAdmin() {
  const res = await fetch("/api/admin/session");
  const data = await readJsonSafe(res);
  if (!data.admin_configured) {
    aels.adminConfigWarn.textContent =
      "Set GFORM_ADMIN_PASSWORD in your environment variables before signing in.";
    aels.adminConfigWarn.classList.remove("hidden");
    aels.loginBtn.disabled = true;
    return;
  }
  if (data.authenticated) {
    showLoggedIn();
  } else {
    showLoggedOut();
  }
}

initAdmin();
