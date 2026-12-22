const state = {
  config: null,
  todayPreview: "",
  running: false,
  pollTimer: null,
};

const el = (id) => document.getElementById(id);

function showBanner(kind, text) {
  const banner = el("banner");
  banner.className = `banner ${kind}`;
  banner.textContent = text;
  banner.classList.remove("hidden");
}

function hideBanner() {
  el("banner").classList.add("hidden");
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatDateLocal(mode) {
  const now = new Date();
  const dd = String(now.getDate()).padStart(2, "0");
  const mm = String(now.getMonth() + 1).padStart(2, "0");
  const yyyy = String(now.getFullYear());
  if (mode === "DD/MM/YYYY") return `${dd}/${mm}/${yyyy}`;
  if (mode === "YYYY-MM-DD") return `${yyyy}-${mm}-${dd}`;
  if (mode === "DD-MM-YYYY") return `${dd}-${mm}-${yyyy}`;
  return "";
}

function syncDateInput() {
  const mode = el("date-format").value;
  const dateInput = el("custom-date");
  if (mode === "custom") {
    dateInput.disabled = false;
    dateInput.value = state.config.custom_date || formatDateLocal("DD/MM/YYYY");
  } else if (mode === "blank") {
    dateInput.disabled = true;
    dateInput.value = "";
  } else {
    dateInput.disabled = true;
    dateInput.value = formatDateLocal(mode);
  }
}

function syncLayoutButtons(activeLayout) {
  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.layout === activeLayout);
  });
}

function syncWorkflowControls() {
  const workflow = el("workflow-mode").value;
  const layoutGroup = el("layout-group");
  const hint = el("workflow-hint");
  const browserSelect = el("browser-mode");

  if (workflow === "sequential") {
    layoutGroup.style.opacity = "0.5";
    hint.classList.add("hidden");
    browserSelect.disabled = false;
  } else if (workflow === "simultaneous_profiles") {
    layoutGroup.style.opacity = "1";
    browserSelect.disabled = true;
    hint.textContent =
      "Separate Chrome Profiles mode opens one Chrome window per intern. Sign into a different Google account in Window 2 to keep both open simultaneously without Google Forms draft conflicts.";
    hint.classList.remove("hidden");
  } else {
    layoutGroup.style.opacity = "1";
    browserSelect.disabled = false;
    hint.textContent =
      "Warning: Opening two tabs of this form in the same Google account triggers Google Forms 'Update progress' prompts and clears inputs because Google only saves one draft per account. Switch to 'One-by-one' to avoid this.";
    hint.classList.remove("hidden");
  }

  const enabledCount = (state.config?.profiles || []).filter((p) => p.enabled).length;
  const btn = el("fill-both-btn");
  if (workflow === "sequential") {
    btn.textContent =
      enabledCount > 1
        ? `Start Attendance (1 -> ${enabledCount})`
        : `Open & Fill ${enabledCount} Form`;
  } else {
    btn.textContent =
      enabledCount === 2
        ? "Open & Fill Both Forms"
        : `Open & Fill ${enabledCount} Form${enabledCount === 1 ? "" : "s"}`;
  }
}

function to24hTime(raw) {
  const m = String(raw || "").match(/^\s*(\d{1,2})\s*(?::\s*(\d{1,2}))?\s*([ap]\.?m\.?)?\s*$/i);
  if (!m) return "08:00";
  let h = parseInt(m[1], 10);
  const min = String(parseInt(m[2] || "0", 10)).padStart(2, "0");
  const per = (m[3] || "").replace(/\./g, "").toUpperCase();
  if (per === "AM") h = h === 12 ? 0 : h;
  else if (per === "PM") h = h === 12 ? 12 : h + 12;
  return `${String(h).padStart(2, "0")}:${min}`;
}

function buildPrefillLink(profile) {
  const base = (state.config?.form_url || "").split("?")[0];
  const dateVal = el("custom-date").value.trim();
  const params = new URLSearchParams({
    usp: "pp_url",
    "entry.1229001317": profile.register_number.trim(),
    "entry.1750006130": profile.name.trim(),
    "entry.1658021481": dateVal,
    "entry.906814969": profile.company_name.trim(),
    "entry.453167029": to24hTime(profile.reporting_time),
    "entry.1218878544": profile.designation.trim(),
    "entry.528179338": profile.supervisor_name.trim(),
    "entry.1388574936": profile.supervisor_contact.trim(),
  });
  return `${base}?${params.toString()}`;
}

function renderProfiles() {
  const grid = el("profiles-grid");
  const profiles = state.config.profiles || [];
  grid.innerHTML = "";

  profiles.forEach((profile, idx) => {
    const card = document.createElement("article");
    card.className = `person-card ${profile.enabled ? "" : "disabled-card"}`;
    card.dataset.profileId = profile.id;

    card.innerHTML = `
      <div class="card-head">
        <div class="card-title-wrap">
          <span class="slot-badge">FORM ${idx + 1}</span>
          <strong>${escapeHtml(profile.name || "New Intern")}</strong>
        </div>
        <div class="card-head-actions">
          <label class="toggle-label">
            <input type="checkbox" data-field="enabled" ${profile.enabled ? "checked" : ""} />
            Include
          </label>
          <button type="button" class="btn-ghost btn-copy-link" data-index="${idx}" title="Copy pre-filled Google Form URL for phone">
            Copy Link
          </button>
          <button type="button" class="btn-ghost btn-single-fill" data-id="${escapeHtml(profile.id)}">
            Fill Only This
          </button>
          ${
            profiles.length > 1
              ? `<button type="button" class="btn-danger-ghost btn-remove" data-index="${idx}">Remove</button>`
              : ""
          }
        </div>
      </div>

      <div class="fields-two-col">
        <div class="field-row">
          <label>Register Number</label>
          <input type="text" class="mono-input" data-field="register_number" value="${escapeHtml(profile.register_number)}" />
        </div>
        <div class="field-row">
          <label>Name</label>
          <input type="text" data-field="name" value="${escapeHtml(profile.name)}" />
        </div>
      </div>

      <div class="fields-two-col">
        <div class="field-row">
          <label>Company Name</label>
          <input type="text" data-field="company_name" value="${escapeHtml(profile.company_name)}" />
        </div>
        <div class="field-row">
          <label>Reporting Time</label>
          <input type="text" class="mono-input" data-field="reporting_time" value="${escapeHtml(profile.reporting_time)}" />
        </div>
      </div>

      <div class="field-row">
        <label>Designation</label>
        <input type="text" data-field="designation" value="${escapeHtml(profile.designation)}" />
      </div>

      <div class="fields-two-col">
        <div class="field-row">
          <label>Internship Supervisor Name</label>
          <input type="text" data-field="supervisor_name" value="${escapeHtml(profile.supervisor_name)}" />
        </div>
        <div class="field-row">
          <label>Supervisor Contact No</label>
          <input type="text" class="mono-input" data-field="supervisor_contact" value="${escapeHtml(profile.supervisor_contact)}" />
        </div>
      </div>

      <div class="field-row">
        <label>Geo Tag Photo Folder / File (auto-uploads newest image)</label>
        <input type="text" class="mono-input" data-field="photo_folder" placeholder="e.g. assets/dhanush" value="${escapeHtml(profile.photo_folder || "")}" />
      </div>
    `;

    card.querySelectorAll("input").forEach((input) => {
      const eventName = input.type === "checkbox" ? "change" : "input";
      input.addEventListener(eventName, (ev) => {
        const field = ev.target.dataset.field;
        if (!field) return;
        if (ev.target.type === "checkbox") {
          state.config.profiles[idx][field] = ev.target.checked;
          card.classList.toggle("disabled-card", !ev.target.checked);
          syncWorkflowControls();
        } else {
          state.config.profiles[idx][field] = ev.target.value;
          if (field === "name") {
            card.querySelector(".card-title-wrap strong").textContent = ev.target.value || "New Intern";
          }
        }
      });
    });

    const removeBtn = card.querySelector(".btn-remove");
    if (removeBtn) {
      removeBtn.addEventListener("click", () => {
        state.config.profiles.splice(idx, 1);
        renderProfiles();
      });
    }

    card.querySelector(".btn-copy-link").addEventListener("click", async (ev) => {
      const url = buildPrefillLink(state.config.profiles[idx]);
      await navigator.clipboard.writeText(url);
      ev.target.textContent = "Copied!";
      setTimeout(() => {
        ev.target.textContent = "Copy Link";
      }, 1400);
    });

    card.querySelector(".btn-single-fill").addEventListener("click", () => {
      startRun([profile.id]);
    });

    grid.appendChild(card);
  });

  syncWorkflowControls();
}

function readControlsIntoConfig() {
  state.config.date_format = el("date-format").value;
  if (state.config.date_format === "custom") {
    state.config.custom_date = el("custom-date").value.trim();
  }
  state.config.workflow_mode = el("workflow-mode").value;
  state.config.browser_mode = el("browser-mode").value;
  state.config.form_url = el("form-url").value.trim();
  state.config.photo_folder = el("photo-folder").value.trim();
  state.config.chrome_path = el("chrome-path").value.trim();
}

async function loadConfig() {
  const res = await fetch("/api/config");
  const data = await res.json();
  state.config = data.config;
  state.todayPreview = data.today_preview;

  el("form-subtitle").textContent = state.config.form_title;
  el("date-format").value = state.config.date_format;
  el("workflow-mode").value = state.config.workflow_mode || "sequential";
  el("browser-mode").value = state.config.browser_mode;
  el("form-url").value = state.config.form_url;
  el("photo-folder").value = state.config.photo_folder || "";
  el("chrome-path").value = state.config.chrome_path || "";

  syncDateInput();
  syncLayoutButtons(state.config.layout);
  renderProfiles();
}

function formatSchedule12h(hhmm) {
  const m = String(hhmm || "11:00").match(/^(\d{1,2}):(\d{2})$/);
  if (!m) return hhmm || "11:00 AM";
  const h = parseInt(m[1], 10);
  const per = h < 12 ? "AM" : "PM";
  const h12 = h % 12 === 0 ? 12 : h % 12;
  return `${h12}:${m[2]} ${per}`;
}

async function loadLiveHostStatus() {
  try {
    const res = await fetch("/api/live-host");
    if (res.status === 401) {
      showAuthOverlay();
      return;
    }
    if (!res.ok) return;
    const data = await res.json();
    applyLiveHostState(data);
  } catch {
    // ignore transient status failures
  }
}

function applyLiveHostState(data) {
  const badge = el("live-host-badge");
  const urlInput = el("live-public-url");
  const passInput = el("live-passcode");
  const startBtn = el("live-start-btn");
  const stopBtn = el("live-stop-btn");
  const lockBtn = el("lock-dashboard-btn");
  if (!badge) return;

  urlInput.value = data.public_url || "";
  passInput.value = data.passcode || "";
  if (data.tunnel_running && data.public_url) {
    badge.textContent = "Live HTTPS Active";
    startBtn.classList.add("hidden");
    stopBtn.classList.remove("hidden");
  } else {
    badge.textContent = data.cloudflared_installed ? "Offline" : "Install cloudflared";
    startBtn.classList.remove("hidden");
    stopBtn.classList.add("hidden");
  }
  if (lockBtn) {
    lockBtn.classList.toggle("hidden", !data.passcode_enabled);
  }
}

function showAuthOverlay(message = "") {
  const overlay = el("auth-overlay");
  const errEl = el("auth-error");
  if (!overlay) return;
  overlay.classList.remove("hidden");
  if (errEl) {
    errEl.textContent = message;
    errEl.classList.toggle("hidden", !message);
  }
  const input = el("auth-passcode-input");
  if (input) setTimeout(() => input.focus(), 50);
}

function hideAuthOverlay() {
  const overlay = el("auth-overlay");
  const errEl = el("auth-error");
  if (overlay) overlay.classList.add("hidden");
  if (errEl) errEl.classList.add("hidden");
}

async function initializeDashboard() {
  await loadConfig();
  await Promise.all([
    refreshChromeStatus(),
    loadScheduleAndNotifications(),
    loadLiveHostStatus(),
  ]);

  try {
    const runRes = await fetch("/api/run");
    if (runRes.status === 401) {
      showAuthOverlay();
      return;
    }
    const snap = await runRes.json();
    if (snap && snap.state && snap.state !== "idle") {
      renderRunSnapshot(snap);
      if (isRunActive(snap)) {
        startPollingRun();
      }
    }
  } catch {
    // ignore initial probe errors
  }
}

async function loadScheduleAndNotifications() {
  try {
    const [schedRes, notifRes] = await Promise.all([
      fetch("/api/schedule"),
      fetch("/api/notifications"),
    ]);
    if (schedRes.ok) {
      const sched = await schedRes.json();
      const timeVal = sched.schedule_time || "11:00";
      el("schedule-time").value = timeVal;
      el("schedule-slot-badge").textContent = formatSchedule12h(timeVal);
      el("schedule-next-run").value = sched.next_run_time || (sched.installed ? "Scheduled" : "Not scheduled");
      el("schedule-badge").textContent = sched.installed
        ? `Active @ ${formatSchedule12h(timeVal)}`
        : sched.supported
          ? "Not scheduled"
          : "Windows only";
      el("schedule-desc").textContent = sched.message || el("schedule-desc").textContent;
    }
    if (notifRes.ok) {
      const n = await notifRes.json();
      el("notify-sender").value = n.sender_email || "";
      el("notify-recipients").value = (n.recipients || []).join(", ");
      el("notify-mobiles").value = (n.mobile_numbers || []).join(", ");
      el("smtp-badge").textContent = n.password_configured
        ? "App Password saved"
        : "Needs App Password";
      el("notify-app-password").placeholder = n.password_configured
        ? "Saved in .env (enter new password to replace)"
        : "16-char Google App Password";
    }
  } catch {
    // ignore transient load failures
  }
}

async function saveConfig(silent = false) {
  readControlsIntoConfig();
  const res = await fetch("/api/config", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(state.config),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    const detail = Array.isArray(err.detail)
      ? err.detail.map((d) => `${(d.loc || []).slice(-1)[0] || "field"}: ${d.msg}`).join("; ")
      : err.detail || res.statusText;
    showBanner("error", `Failed to save settings: ${detail}`);
    return false;
  }
  const data = await res.json();
  state.config = data.config;
  renderProfiles();
  if (!silent) {
    showBanner("success", "Saved attendance profiles and run settings.");
  }
  return true;
}

async function refreshChromeStatus() {
  const dot = el("chrome-dot");
  const label = el("chrome-status-text");
  try {
    const res = await fetch("/api/status");
    const status = await res.json();
    if (status.running_chrome_cdp_ready) {
      dot.className = "dot ready";
      label.textContent = "Running Chrome ready";
    } else if (status.dedicated_chrome_cdp_ready) {
      dot.className = "dot ready";
      label.textContent = "Dedicated Chrome active";
    } else if (status.chrome_executable) {
      dot.className = "dot warn";
      label.textContent = status.dedicated_chrome_signed_in_hint
        ? "Dedicated Chrome ready to launch"
        : "Chrome found (1-time sign-in in Dedicated mode)";
    } else {
      dot.className = "dot";
      label.textContent = "Chrome not found";
    }
  } catch {
    dot.className = "dot";
    label.textContent = "Status unavailable";
  }
}

function stopPolling() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

function isRunActive(snapshot) {
  return [
    "starting",
    "waiting_for_submit",
    "waiting_for_email_approval",
    "submitting",
    "advancing",
    "needs_login",
  ].includes(snapshot.state);
}

function renderRunSnapshot(snapshot) {
  if (!snapshot || snapshot.state === "idle") return;

  const panel = el("results-panel");
  const grid = el("results-grid");
  const advBtn = el("advance-next-btn");
  const cancelBtn = el("cancel-run-btn");
  const approveLink = el("approve-submit-link");

  el("results-summary").textContent = snapshot.summary;
  el("results-meta").textContent =
    `${snapshot.workflow_used} · ${snapshot.mode_used || "-"} · Date: ${snapshot.date_used || "(blank)"}`;
  grid.innerHTML = "";

  const active = isRunActive(snapshot);
  const hasNext = snapshot.active_index + 1 < snapshot.total_profiles;
  if (snapshot.state === "waiting_for_email_approval" && snapshot.approval_url) {
    approveLink.href = snapshot.approval_url;
    approveLink.classList.remove("hidden");
  } else {
    approveLink.classList.add("hidden");
  }
  advBtn.classList.toggle("hidden", !(active && snapshot.state === "waiting_for_submit" && hasNext));
  cancelBtn.classList.toggle("hidden", !active);

  (snapshot.results || []).forEach((item) => {
    const card = document.createElement("div");
    card.className = "result-card";

    const rows = (item.fields || [])
      .map(
        (f) => `
        <tr>
          <td>${escapeHtml(f.label)}</td>
          <td class="mono-input">${escapeHtml(f.actual || "(blank)")}</td>
          <td class="${f.ok ? "check-ok" : "check-fail"}">${f.ok ? "OK" : "Mismatch"}</td>
        </tr>
      `
      )
      .join("");

    const statusLabel = item.status === "filled" ? "ready to submit" : item.status.replace("_", " ");

    card.innerHTML = `
      <div class="result-card-head">
        <strong>${escapeHtml(item.person_name)} (${escapeHtml(item.register_number)})</strong>
        <span class="pill-badge pill-${escapeHtml(item.status)}">${escapeHtml(statusLabel)}</span>
      </div>
      <p class="muted">${escapeHtml(item.message)}</p>
      ${
        rows
          ? `<table class="check-table">
              <thead><tr><th>Question</th><th>Filled Value</th><th>Check</th></tr></thead>
              <tbody>${rows}</tbody>
            </table>`
          : ""
      }
    `;
    grid.appendChild(card);
  });

  panel.classList.remove("hidden");

  if (snapshot.state === "completed") {
    showBanner("success", snapshot.summary);
  } else if (
    snapshot.state === "waiting_for_submit" ||
    snapshot.state === "waiting_for_email_approval" ||
    snapshot.state === "submitting" ||
    snapshot.state === "advancing"
  ) {
    showBanner("success", snapshot.summary);
  } else if (snapshot.state === "needs_login") {
    showBanner("warn", snapshot.summary);
  } else if (snapshot.state === "cancelled") {
    showBanner("warn", snapshot.summary);
  } else if (snapshot.state === "error") {
    showBanner("error", snapshot.summary || "Run encountered an error.");
  }
}

function startPollingRun() {
  stopPolling();
  state.pollTimer = setInterval(async () => {
    try {
      const res = await fetch("/api/run");
      const snap = await res.json();
      renderRunSnapshot(snap);
      if (!isRunActive(snap)) {
        stopPolling();
        await refreshChromeStatus();
      }
    } catch {
      stopPolling();
    }
  }, 900);
}

async function startRun(profileIds = null, requireEmailApproval = false) {
  if (state.running) return;
  state.running = true;
  const fillBtn = el("fill-both-btn");
  const emailBtn = el("email-approve-btn");
  fillBtn.disabled = true;
  emailBtn.disabled = true;
  fillBtn.textContent = "Opening Chrome...";
  hideBanner();
  stopPolling();

  try {
    const saved = await saveConfig(true);
    if (!saved) return;

    const payload = {
      date_format: state.config.date_format,
      custom_date: state.config.custom_date,
      browser_mode: state.config.browser_mode,
      layout: state.config.layout,
      workflow_mode: state.config.workflow_mode,
      profile_ids: profileIds,
      send_notifications: requireEmailApproval,
      require_email_approval: requireEmailApproval,
    };

    const res = await fetch("/api/run/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const snap = await res.json();
    renderRunSnapshot(snap);

    if (isRunActive(snap)) {
      startPollingRun();
    }
    await refreshChromeStatus();
  } catch (err) {
    showBanner("error", `Request failed: ${err.message || err}`);
  } finally {
    state.running = false;
    fillBtn.disabled = false;
    emailBtn.disabled = false;
    syncWorkflowControls();
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  const authForm = el("auth-form");
  if (authForm) {
    authForm.addEventListener("submit", async (evt) => {
      evt.preventDefault();
      const passcode = (el("auth-passcode-input")?.value || "").trim();
      const errEl = el("auth-error");
      try {
        const res = await fetch("/api/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ passcode }),
        });
        if (!res.ok) {
          const data = await res.json().catch(() => ({}));
          if (errEl) {
            errEl.textContent = data.detail || "Incorrect passcode.";
            errEl.classList.remove("hidden");
          }
          return;
        }
        el("auth-passcode-input").value = "";
        hideAuthOverlay();
        el("lock-dashboard-btn")?.classList.remove("hidden");
        await initializeDashboard();
      } catch (err) {
        if (errEl) {
          errEl.textContent = `Login failed: ${err.message || err}`;
          errEl.classList.remove("hidden");
        }
      }
    });
  }

  el("lock-dashboard-btn")?.addEventListener("click", async () => {
    stopPolling();
    await fetch("/api/auth/logout", { method: "POST" }).catch(() => {});
    showAuthOverlay();
  });

  try {
    const authRes = await fetch("/api/auth/status");
    const authInfo = authRes.ok ? await authRes.json() : { locked: false };
    if (authInfo.locked) {
      showAuthOverlay();
    } else {
      if (authInfo.passcode_enabled) {
        el("lock-dashboard-btn")?.classList.remove("hidden");
      }
      await initializeDashboard();
    }
  } catch {
    await initializeDashboard();
  }

  el("date-format").addEventListener("change", syncDateInput);
  el("workflow-mode").addEventListener("change", syncWorkflowControls);
  el("chrome-status-btn").addEventListener("click", refreshChromeStatus);

  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.config.layout = btn.dataset.layout;
      syncLayoutButtons(state.config.layout);
    });
  });

  el("save-config-btn").addEventListener("click", () => saveConfig(false));
  el("fill-both-btn").addEventListener("click", () => startRun(null, false));
  el("email-approve-btn").addEventListener("click", () => startRun(null, true));

  el("advance-next-btn").addEventListener("click", async () => {
    const res = await fetch("/api/run/next", { method: "POST" });
    const snap = await res.json();
    renderRunSnapshot(snap);
  });

  el("cancel-run-btn").addEventListener("click", async () => {
    stopPolling();
    const res = await fetch("/api/run/cancel", { method: "POST" });
    const snap = await res.json();
    renderRunSnapshot(snap);
  });

  el("install-schedule-btn").addEventListener("click", async () => {
    const schedule_time = el("schedule-time").value.trim() || "11:00";
    const res = await fetch("/api/schedule", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ schedule_time }),
    });
    const data = await res.json();
    if (!res.ok) {
      showBanner("error", data.detail || "Failed to install schedule.");
      return;
    }
    await loadScheduleAndNotifications();
    showBanner(data.installed ? "success" : "warn", data.message);
  });

  el("remove-schedule-btn").addEventListener("click", async () => {
    const res = await fetch("/api/schedule", { method: "DELETE" });
    const data = await res.json();
    await loadScheduleAndNotifications();
    showBanner("warn", data.message);
  });

  el("save-notify-btn").addEventListener("click", async () => {
    const payload = {
      sender_email: el("notify-sender").value.trim(),
      app_password: el("notify-app-password").value.trim(),
      recipients: el("notify-recipients")
        .value.split(",")
        .map((s) => s.trim())
        .filter(Boolean),
      mobile_numbers: el("notify-mobiles")
        .value.split(",")
        .map((s) => s.trim())
        .filter(Boolean),
      enabled: true,
      schedule_time: el("schedule-time").value.trim() || "11:00",
    };
    const res = await fetch("/api/notifications", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      showBanner("error", err.detail || "Could not save notification settings.");
      return;
    }
    el("notify-app-password").value = "";
    await loadConfig();
    await loadScheduleAndNotifications();
    showBanner("success", "Saved Gmail notification settings to config & local .env.");
  });

  el("test-notify-btn").addEventListener("click", async () => {
    const res = await fetch("/api/notifications/test", { method: "POST" });
    const data = await res.json();
    showBanner(data.ok ? "success" : "warn", data.message);
  });

  el("add-person-btn").addEventListener("click", () => {
    const nextIdx = state.config.profiles.length + 1;
    state.config.profiles.push({
      id: `person-${Date.now()}`,
      enabled: true,
      register_number: "",
      name: `Intern ${nextIdx}`,
      company_name: "Adventis Technologies",
      reporting_time: "8:00 AM",
      designation: "",
      supervisor_name: "Suganya",
      supervisor_contact: "+ 91 95516 06253",
      photo_folder: "",
    });
    renderProfiles();
  });

  el("reset-config-btn").addEventListener("click", async () => {
    const res = await fetch("/api/config/reset", { method: "POST" });
    const data = await res.json();
    state.config = data.config;
    el("date-format").value = state.config.date_format;
    el("workflow-mode").value = state.config.workflow_mode || "sequential";
    el("browser-mode").value = state.config.browser_mode;
    el("form-url").value = state.config.form_url;
    el("photo-folder").value = state.config.photo_folder || "";
    el("chrome-path").value = state.config.chrome_path || "";
    syncDateInput();
    syncLayoutButtons(state.config.layout);
    renderProfiles();
    await loadScheduleAndNotifications();
    showBanner("success", "Restored default Dhanush H & Vishal R profiles.");
  });

  el("live-start-btn")?.addEventListener("click", async () => {
    const btn = el("live-start-btn");
    btn.disabled = true;
    btn.textContent = "Starting HTTPS Tunnel...";
    try {
      const res = await fetch("/api/live-host/start", { method: "POST" });
      const data = await res.json();
      if (!res.ok) {
        showBanner("error", data.detail || "Could not start live HTTPS tunnel.");
        return;
      }
      applyLiveHostState(data);
      showBanner("success", `Live HTTPS URL ready: ${data.public_url}`);
    } catch (err) {
      showBanner("error", `Tunnel start failed: ${err.message || err}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "Start Live HTTPS Link";
    }
  });

  el("live-stop-btn")?.addEventListener("click", async () => {
    const res = await fetch("/api/live-host/stop", { method: "POST" });
    if (res.ok) {
      applyLiveHostState(await res.json());
      showBanner("warn", "Live HTTPS tunnel stopped.");
    }
  });

  el("rotate-passcode-btn")?.addEventListener("click", async () => {
    const res = await fetch("/api/live-host/rotate-passcode", { method: "POST" });
    if (res.ok) {
      await loadLiveHostStatus();
      showBanner("success", "Generated a fresh dashboard passcode in local .env.");
    }
  });

  el("copy-live-url-btn")?.addEventListener("click", async () => {
    const val = el("live-public-url")?.value || "";
    if (!val) return;
    await navigator.clipboard?.writeText(val).catch(() => {});
    showBanner("success", "Copied live HTTPS URL to clipboard.");
  });

  el("copy-passcode-btn")?.addEventListener("click", async () => {
    const val = el("live-passcode")?.value || "";
    if (!val) return;
    await navigator.clipboard?.writeText(val).catch(() => {});
    showBanner("success", "Copied dashboard passcode to clipboard.");
  });

  el("open-photo-folder-btn").addEventListener("click", async () => {
    const path = el("photo-folder").value.trim();
    const res = await fetch("/api/open-photo-folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      showBanner("warn", err.detail || "Could not open folder.");
    }
  });
});
