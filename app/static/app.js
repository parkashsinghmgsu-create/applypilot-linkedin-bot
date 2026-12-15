const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const state = {
  botState: "idle",
  ws: null,
  needsSetup: false,
  superAdminEmail: "ravirko@gmail.com",
  currentUser: null,
};

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  if (res.status === 401 && !path.startsWith("/api/auth/")) {
    showAuthGate();
    throw new Error("Authentication required");
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Request failed");
  }
  return res.json();
}

function showAuthGate() {
  if (state.ws) {
    state.ws.close();
    state.ws = null;
  }
  $("#app-shell").classList.add("hidden");
  $("#auth-gate").classList.remove("hidden");

  const emailInput = $("#auth-email");
  const subtitle = $("#auth-subtitle");
  const submitBtn = $("#auth-submit-btn");
  if (state.needsSetup) {
    emailInput.value = state.superAdminEmail;
    emailInput.readOnly = true;
    subtitle.textContent = `First-time setup: create the Super Admin password for ${state.superAdminEmail}`;
    submitBtn.textContent = "Create Super Admin password";
  } else {
    emailInput.readOnly = false;
    subtitle.textContent = "Sign in to access your LinkedIn Easy Apply dashboard";
    submitBtn.textContent = "Sign in";
  }
}

function showDashboard(user) {
  state.currentUser = user;
  $("#auth-gate").classList.add("hidden");
  $("#app-shell").classList.remove("hidden");

  const isSuperAdmin = user?.role === "super_admin";
  const roleLabel = isSuperAdmin ? "Super Admin" : "Viewer";
  $("#user-pill").textContent = `${user.email} (${roleLabel})`;
  $("#access-tab-btn").classList.toggle("hidden", !isSuperAdmin);
}

function appendLog(level, message, timestamp = new Date().toISOString()) {
  const feed = $("#logs-feed");
  const line = document.createElement("div");
  line.className = `log-line ${level || "info"}`;
  const timePart = timestamp.split("T")[1]?.slice(0, 8) || "";
  line.textContent = `[${timePart}] ${message}`;
  feed.appendChild(line);
  feed.scrollTop = feed.scrollHeight;
}

function renderStatus(status) {
  state.botState = status.bot_state;

  const badge = $("#bot-state-badge");
  badge.className = `state-badge state-${status.bot_state}`;
  if (status.bot_state === "sleeping" && status.next_run_at) {
    const nextLocal = new Date(status.next_run_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    badge.textContent = `sleeping (next ${nextLocal})`;
  } else {
    badge.textContent = status.bot_state.replaceAll("_", " ");
  }

  const dot = $("#ai-dot");
  dot.className = `status-dot ${status.ai_configured ? "online" : "offline"}`;
  dot.title = status.ai_configured
    ? `Gemini active (${status.model})`
    : "Gemini API key not set (fallback mode)";

  const running = status.bot_state === "running";
  const sleeping = status.bot_state === "sleeping";
  const paused = status.bot_state === "paused" || status.bot_state === "paused_for_user";
  $("#start-btn").classList.toggle("hidden", running || paused || sleeping);
  $("#pause-btn").classList.toggle("hidden", !running && !sleeping);
  $("#resume-btn").classList.toggle("hidden", !paused && !sleeping);
  $("#resume-btn").textContent = sleeping ? "Run Now" : "Resume";
  $("#stop-btn").classList.toggle("hidden", !running && !paused && !sleeping);

  const banner = $("#challenge-banner");
  banner.classList.toggle("hidden", status.bot_state !== "paused_for_user");
  if (status.pause_reason) {
    $("#challenge-text").textContent = status.pause_reason;
  }

  if (status.stats) {
    const dailyCap = status.config?.max_applications_per_day ?? 25;
    $("#stat-today").textContent = `${status.applied_today ?? 0}/${dailyCap}`;
    $("#stat-applied").textContent = status.stats.applied ?? 0;
    $("#stat-dry").textContent = status.stats.dry_run ?? 0;
    $("#stat-skipped").textContent = status.stats.skipped ?? 0;
    $("#stat-failed").textContent = status.stats.failed ?? 0;
  }

  if (status.config) {
    fillConfigForm(status.config);
  }
  if (status.profile) {
    fillProfileForm(status.profile, status.has_resume);
  }
}

function fillConfigForm(cfg) {
  $("#cfg-keywords").value = cfg.keywords || "";
  $("#cfg-location").value = cfg.location || "";
  $("#cfg-date-posted").value = cfg.date_posted || "past_week";
  $("#cfg-max-apps").value = cfg.max_applications ?? 15;
  $("#cfg-max-daily").value = cfg.max_applications_per_day ?? 25;
  $("#cfg-poll-mins").value = cfg.poll_interval_minutes ?? 30;
  $("#cfg-min-score").value = cfg.min_match_score ?? 60;
  $("#cfg-min-delay").value = cfg.min_delay_seconds ?? 4;
  $("#cfg-max-delay").value = cfg.max_delay_seconds ?? 10;
  $("#cfg-excluded-companies").value = (cfg.excluded_companies || []).join(", ");
  $("#cfg-excluded-titles").value = (cfg.excluded_title_keywords || []).join(", ");
  $("#cfg-prioritize-remote").checked = cfg.prioritize_remote !== false;
  $("#cfg-247").checked = Boolean(cfg.continuous_24_7);
  $("#cfg-dry-run").checked = Boolean(cfg.dry_run);

  const remoteSet = new Set(cfg.remote_types || []);
  $$("#cfg-remote-group input[type='checkbox']").forEach((cb) => {
    cb.checked = remoteSet.has(cb.value);
  });
}

function fillProfileForm(prof, hasResume) {
  $("#prof-name").value = prof.full_name || "";
  $("#prof-email").value = prof.email || "";
  $("#prof-phone").value = prof.phone || "";
  $("#prof-location").value = prof.location || "";
  $("#prof-years").value = prof.years_of_experience ?? 3;
  $("#prof-salary").value = prof.salary_expectation || "";
  $("#prof-notice").value = prof.notice_period_days ?? 14;
  $("#prof-skills").value = (prof.skills || []).join(", ");
  $("#prof-authorized").checked = Boolean(prof.work_authorized);
  $("#prof-sponsorship").checked = Boolean(prof.requires_sponsorship);
  $("#prof-notes").value = prof.custom_qa_notes || "";
  $("#resume-status").textContent = hasResume
    ? `Loaded (${prof.resume_path ? prof.resume_path.split(/[\\/]/).pop() : "resume text"})`
    : "No resume uploaded yet.";
}

function renderChatMessages(messages) {
  const container = $("#chat-messages");
  if (!messages.length) return;
  container.innerHTML = "";
  for (const m of messages) {
    appendChatBubble(m.role, m.content, m.tool_events || []);
  }
}

function appendChatBubble(role, content, toolEvents = []) {
  const container = $("#chat-messages");
  const empty = container.querySelector(".empty-chat");
  if (empty) empty.remove();

  const div = document.createElement("div");
  div.className = `msg msg-${role}`;
  div.textContent = content;

  if (toolEvents.length) {
    const chips = document.createElement("div");
    chips.className = "tool-chips";
    for (const ev of toolEvents) {
      const chip = document.createElement("span");
      chip.className = "tool-chip";
      chip.textContent = `tool: ${ev.tool}`;
      chips.appendChild(chip);
    }
    div.appendChild(chips);
  }

  container.appendChild(div);
  container.scrollTop = container.scrollHeight;
}

async function refreshJobs() {
  const data = await api("/api/jobs");
  const list = $("#jobs-list");
  list.innerHTML = "";

  if (!data.jobs.length) {
    list.innerHTML = '<p class="muted">No jobs processed yet. Start the Easy Apply loop when ready.</p>';
    return;
  }

  for (const job of data.jobs) {
    const card = document.createElement("div");
    card.className = "job-card";
    const head = document.createElement("div");
    head.className = "job-card-head";

    const link = document.createElement("a");
    link.className = "job-card-title";
    link.href = job.job_url || "#";
    link.target = "_blank";
    link.rel = "noreferrer";
    link.textContent = `${job.title} — ${job.company}`;

    const statusBadge = document.createElement("span");
    statusBadge.className = "state-badge";
    const wp = job.workplace_type ? `${job.workplace_type} • ` : "";
    statusBadge.textContent = `${wp}${job.status} (${job.match_score}/100)`;

    head.append(link, statusBadge);
    card.appendChild(head);

    const meta = document.createElement("div");
    meta.className = "job-card-meta";
    meta.textContent = [job.location, job.match_reason, job.error_message]
      .filter(Boolean)
      .join(" • ");
    card.appendChild(meta);

    if (job.answers_json && job.answers_json.length) {
      const details = document.createElement("details");
      details.className = "job-card-answers";
      const sum = document.createElement("summary");
      sum.textContent = `Answered ${job.answers_json.length} form field(s)`;
      details.appendChild(sum);
      for (const qa of job.answers_json) {
        const line = document.createElement("div");
        line.textContent = `${qa.question}: ${qa.answer}`;
        details.appendChild(line);
      }
      card.appendChild(details);
    }

    list.appendChild(card);
  }
}

async function refreshUsers() {
  if (state.currentUser?.role !== "super_admin") return;
  const users = await api("/api/auth/users");
  const list = $("#users-list");
  list.innerHTML = "";
  for (const u of users) {
    const row = document.createElement("div");
    row.className = "switch-card";
    const info = document.createElement("div");
    const strong = document.createElement("strong");
    strong.textContent = u.email;
    const sub = document.createElement("p");
    sub.textContent = `${u.role}${u.has_password ? "" : " (password pending)"}`;
    info.append(strong, sub);
    row.appendChild(info);

    if (u.email !== state.superAdminEmail) {
      const delBtn = document.createElement("button");
      delBtn.className = "btn btn-ghost btn-sm";
      delBtn.type = "button";
      delBtn.textContent = "Remove";
      delBtn.addEventListener("click", async () => {
        await api(`/api/auth/users/${encodeURIComponent(u.email)}`, { method: "DELETE" });
        await refreshUsers();
      });
      row.appendChild(delBtn);
    }
    list.appendChild(row);
  }
}

function connectWebSocket() {
  if (state.ws) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws/events`);
  state.ws = ws;

  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "state") {
      renderStatus(msg.payload);
    } else if (msg.type === "log") {
      appendLog(msg.payload.level, msg.payload.message, msg.timestamp);
    } else if (msg.type === "job_update") {
      refreshJobs();
    } else if (msg.type === "chat_system") {
      appendChatBubble("system", msg.payload.content);
    } else if (msg.type === "challenge") {
      $("#challenge-text").textContent = msg.payload.message;
      $("#challenge-banner").classList.remove("hidden");
    }
  };

  ws.onclose = (ev) => {
    state.ws = null;
    if (ev.code === 4401) {
      showAuthGate();
      return;
    }
    setTimeout(() => {
      if (state.currentUser) connectWebSocket();
    }, 2500);
  };
}

function wireTabs() {
  $$(".rail-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(".rail-tab").forEach((b) => b.classList.remove("active"));
      $$(".rail-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(`#rail-${btn.dataset.rail}`).classList.add("active");
      if (btn.dataset.rail === "access") refreshUsers();
    });
  });

  $$(".view-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$(".view-tab").forEach((b) => b.classList.remove("active"));
      $$(".stage-view").forEach((v) => v.classList.remove("active"));
      btn.classList.add("active");
      $(`#view-${btn.dataset.view}`).classList.add("active");
      if (btn.dataset.view === "jobs") refreshJobs();
    });
  });
}

function wireFormsAndButtons() {
  $("#auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("#auth-error");
    errEl.classList.add("hidden");
    const email = $("#auth-email").value.trim();
    const password = $("#auth-password").value;
    try {
      const endpoint = state.needsSetup ? "/api/auth/setup" : "/api/auth/login";
      const res = await api(endpoint, {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      state.needsSetup = false;
      $("#auth-password").value = "";
      await bootAuthenticatedDashboard(res.user);
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  });

  $("#logout-btn").addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST" });
    state.currentUser = null;
    showAuthGate();
  });

  $("#create-user-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    await api("/api/auth/users", {
      method: "POST",
      body: JSON.stringify({
        email: $("#new-user-email").value.trim(),
        password: $("#new-user-password").value,
        role: $("#new-user-role").value,
      }),
    });
    $("#new-user-email").value = "";
    $("#new-user-password").value = "";
    await refreshUsers();
  });

  $("#save-key-btn").addEventListener("click", async () => {
    const key = $("#gemini-key-input").value.trim();
    const res = await api("/api/settings/api-key", {
      method: "POST",
      body: JSON.stringify({ api_key: key }),
    });
    appendLog("success", res.ai_configured ? `Gemini key active (${res.model}).` : "Gemini key cleared.");
  });

  $("#open-browser-btn").addEventListener("click", async () => {
    await api("/api/browser/open", { method: "POST" });
  });
  $("#start-btn").addEventListener("click", async () => {
    await api("/api/bot/start", { method: "POST" });
  });
  $("#pause-btn").addEventListener("click", async () => {
    await api("/api/bot/pause", { method: "POST" });
  });
  $("#resume-btn").addEventListener("click", async () => {
    await api("/api/bot/resume", { method: "POST" });
  });
  $("#banner-resume-btn").addEventListener("click", async () => {
    await api("/api/bot/resume", { method: "POST" });
  });
  $("#stop-btn").addEventListener("click", async () => {
    await api("/api/bot/stop", { method: "POST" });
  });

  $("#sync-linkedin-btn").addEventListener("click", async () => {
    const btn = $("#sync-linkedin-btn");
    btn.disabled = true;
    btn.textContent = "Syncing...";
    try {
      const updated = await api("/api/profile/sync-linkedin", { method: "POST" });
      fillProfileForm(updated, Boolean(updated.resume_text));
      appendLog("success", `Synced LinkedIn profile (${(updated.skills || []).length} skills).`);
    } catch (err) {
      appendLog("error", `LinkedIn sync failed: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "Sync LinkedIn";
    }
  });

  $("#config-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const remoteTypes = $$("#cfg-remote-group input:checked").map((cb) => cb.value);
    const payload = {
      keywords: $("#cfg-keywords").value.trim(),
      location: $("#cfg-location").value.trim(),
      remote_types: remoteTypes,
      prioritize_remote: $("#cfg-prioritize-remote").checked,
      date_posted: $("#cfg-date-posted").value,
      max_applications: Number($("#cfg-max-apps").value || 15),
      max_applications_per_day: Number($("#cfg-max-daily").value || 25),
      poll_interval_minutes: Number($("#cfg-poll-mins").value || 30),
      continuous_24_7: $("#cfg-247").checked,
      min_match_score: Number($("#cfg-min-score").value || 60),
      min_delay_seconds: Number($("#cfg-min-delay").value || 4),
      max_delay_seconds: Number($("#cfg-max-delay").value || 10),
      excluded_companies: $("#cfg-excluded-companies").value.split(",").map((s) => s.trim()).filter(Boolean),
      excluded_title_keywords: $("#cfg-excluded-titles").value.split(",").map((s) => s.trim()).filter(Boolean),
      dry_run: $("#cfg-dry-run").checked,
    };
    await api("/api/config", { method: "PUT", body: JSON.stringify(payload) });
    appendLog("success", "Search settings saved.");
  });

  $("#profile-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const existing = await api("/api/profile");
    const payload = {
      ...existing,
      full_name: $("#prof-name").value.trim(),
      email: $("#prof-email").value.trim(),
      phone: $("#prof-phone").value.trim(),
      location: $("#prof-location").value.trim(),
      years_of_experience: Number($("#prof-years").value || 0),
      salary_expectation: $("#prof-salary").value.trim(),
      notice_period_days: Number($("#prof-notice").value || 14),
      skills: $("#prof-skills").value.split(",").map((s) => s.trim()).filter(Boolean),
      work_authorized: $("#prof-authorized").checked,
      requires_sponsorship: $("#prof-sponsorship").checked,
      custom_qa_notes: $("#prof-notes").value.trim(),
    };
    const saved = await api("/api/profile", { method: "PUT", body: JSON.stringify(payload) });
    fillProfileForm(saved, Boolean(saved.resume_text));
    appendLog("success", "Candidate profile saved.");
  });

  $("#resume-file-input").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const formData = new FormData();
    formData.append("file", file);
    const res = await fetch("/api/resume", { method: "POST", body: formData });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Upload failed" }));
      appendLog("error", err.detail);
      return;
    }
    const updated = await res.json();
    fillProfileForm(updated, Boolean(updated.resume_text));
    appendLog("success", `Resume '${file.name}' uploaded and parsed.`);
  });

  $("#chat-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = $("#chat-input");
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    appendChatBubble("user", text);

    $("#send-chat-btn").disabled = true;
    try {
      const resp = await api("/api/chat", {
        method: "POST",
        body: JSON.stringify({ message: text }),
      });
      appendChatBubble("assistant", resp.reply, resp.tool_events);
      fillConfigForm(resp.config);
      fillProfileForm(resp.profile, Boolean(resp.profile.resume_text));
    } catch (err) {
      appendChatBubble("system", `Error: ${err.message}`);
    } finally {
      $("#send-chat-btn").disabled = false;
    }
  });

  $("#chat-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      $("#chat-form").requestSubmit();
    }
  });

  $$(".prompt-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#chat-input").value = btn.textContent;
      $("#chat-form").requestSubmit();
    });
  });

  $("#clear-chat-btn").addEventListener("click", async () => {
    await api("/api/chat", { method: "DELETE" });
    location.reload();
  });

  $("#clear-dry-btn").addEventListener("click", async () => {
    await api("/api/jobs/dry-run", { method: "DELETE" });
    await refreshJobs();
  });
}

async function bootAuthenticatedDashboard(user) {
  showDashboard(user);
  const [status, chatHistory] = await Promise.all([
    api("/api/status"),
    api("/api/chat"),
  ]);
  renderStatus(status);
  renderChatMessages(chatHistory);
  await refreshJobs();
  connectWebSocket();
}

async function init() {
  wireTabs();
  wireFormsAndButtons();
  const me = await api("/api/auth/me");
  state.needsSetup = me.needs_setup;
  state.superAdminEmail = me.super_admin_email || "ravirko@gmail.com";
  if (!me.authenticated) {
    showAuthGate();
    return;
  }
  await bootAuthenticatedDashboard(me.user);
}

init().catch((err) => appendLog("error", err.message));
