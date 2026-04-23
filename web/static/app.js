"use strict";

const PLATFORM_LABELS = {
  twitch: "Twitch",
  youtube: "YouTube",
  tiktok: "TikTok",
};

const STATE_LABELS = {
  idle: "Waiting",
  live: "Live",
  recording: "Recording",
  error: "Error",
  stopped: "Stopped",
};

const el = (id) => document.getElementById(id);
const healthPill = el("health-pill");
const streamersTbody = el("streamers-table").querySelector("tbody");
const streamersEmpty = el("streamers-empty");
const streamersCount = el("streamers-count");
const recordingsTbody = el("recordings-table").querySelector("tbody");
const recordingsEmpty = el("recordings-empty");
const recordingsCount = el("recordings-count");
const addForm = el("add-form");
const addButton = el("add-button");
const addMessage = el("add-message");
const inputField = el("input");
const platformSelect = el("platform");

function escapeHtml(text) {
  if (text === null || text === undefined) return "";
  return String(text)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatBytes(bytes) {
  if (!bytes && bytes !== 0) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = bytes;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(v >= 10 || i === 0 ? 0 : 1)} ${units[i]}`;
}

function formatTimeAgo(ts) {
  if (!ts) return "—";
  const now = Date.now() / 1000;
  const diff = Math.max(0, now - ts);
  if (diff < 60) return `${Math.floor(diff)}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

function formatDate(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return d.toLocaleString();
}

function stateBadge(state) {
  const label = STATE_LABELS[state] || state;
  const cls = `state-badge state-${state}`;
  return `<span class="${cls}"><span class="dot"></span>${escapeHtml(label)}</span>`;
}

function platformChip(platform) {
  const label = PLATFORM_LABELS[platform] || platform;
  return `<span class="platform-chip ${escapeHtml(platform)}">${escapeHtml(label)}</span>`;
}

async function api(method, path, body) {
  const opts = { method, headers: { "Content-Type": "application/json" } };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const resp = await fetch(path, opts);
  const text = await resp.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch (_) {
    // ignore parse errors
  }
  if (!resp.ok) {
    const msg = (data && data.error) || resp.statusText || `HTTP ${resp.status}`;
    throw new Error(msg);
  }
  return data;
}

async function refreshStreamers() {
  try {
    const data = await api("GET", "/api/streamers");
    renderStreamers(data.streamers || []);
    setHealth(true);
  } catch (exc) {
    setHealth(false, exc.message);
  }
}

async function refreshRecordings() {
  try {
    const data = await api("GET", "/api/recordings");
    renderRecordings(data.recordings || []);
  } catch (_) {
    // Non-fatal: recordings view just won't update.
  }
}

function setHealth(ok, message) {
  if (ok) {
    healthPill.textContent = "connected";
    healthPill.classList.add("ok");
    healthPill.classList.remove("err");
  } else {
    healthPill.textContent = message ? `offline: ${message}` : "offline";
    healthPill.classList.add("err");
    healthPill.classList.remove("ok");
  }
}

function renderStreamers(items) {
  streamersCount.textContent = `${items.length} watched`;
  if (items.length === 0) {
    streamersTbody.innerHTML = "";
    streamersEmpty.hidden = false;
    return;
  }
  streamersEmpty.hidden = true;
  streamersTbody.innerHTML = items
    .map((s) => {
      const displayTitle = s.state === "recording"
        ? (s.title ? escapeHtml(s.title) : "<em class='muted'>Recording…</em>")
        : s.last_recording_at
          ? `<span class="muted">last: ${formatTimeAgo(s.last_recording_at)}</span>`
          : '<span class="muted">—</span>';
      const checkInfo = s.last_check_at
        ? `<div class="muted" style="font-size:11px;margin-top:3px">checked ${formatTimeAgo(s.last_check_at)}</div>`
        : "";
      const errorLine = s.last_error
        ? `<div class="muted" style="font-size:11px;margin-top:3px;color:var(--danger)">${escapeHtml(s.last_error)}</div>`
        : "";
      return `
        <tr data-id="${escapeHtml(s.id)}">
          <td>
            <div class="streamer-cell">
              ${platformChip(s.platform)}
              <span class="streamer-name">${escapeHtml(s.username)}</span>
            </div>
          </td>
          <td>
            ${stateBadge(s.state)}
            ${checkInfo}
            ${errorLine}
          </td>
          <td>${displayTitle}</td>
          <td>${s.recordings_count || 0}</td>
          <td style="text-align:right">
            <button class="btn-icon" data-remove="${escapeHtml(s.id)}">Remove</button>
          </td>
        </tr>`;
    })
    .join("");
}

function renderRecordings(items) {
  recordingsCount.textContent = `${items.length} file${items.length === 1 ? "" : "s"}`;
  if (items.length === 0) {
    recordingsTbody.innerHTML = "";
    recordingsEmpty.hidden = false;
    return;
  }
  recordingsEmpty.hidden = true;
  recordingsTbody.innerHTML = items
    .map(
      (r) => `
        <tr>
          <td><a href="${escapeHtml(r.download_url)}" target="_blank" rel="noopener">${escapeHtml(r.name)}</a></td>
          <td>${r.platform ? platformChip(r.platform) : "—"}</td>
          <td>${escapeHtml(r.streamer || "—")}</td>
          <td>${formatBytes(r.size_bytes)}</td>
          <td title="${escapeHtml(formatDate(r.modified_at))}">${formatTimeAgo(r.modified_at)}</td>
          <td style="text-align:right">
            <a class="btn-icon" href="${escapeHtml(r.download_url)}" download>Download</a>
          </td>
        </tr>`
    )
    .join("");
}

streamersTbody.addEventListener("click", async (ev) => {
  const target = ev.target;
  if (!(target instanceof HTMLElement)) return;
  const sid = target.getAttribute("data-remove");
  if (!sid) return;
  if (!confirm(`Stop watching ${sid}?`)) return;
  target.disabled = true;
  try {
    await api("DELETE", `/api/streamers/${encodeURIComponent(sid)}`);
    await refreshStreamers();
  } catch (exc) {
    alert(`Failed to remove: ${exc.message}`);
    target.disabled = false;
  }
});

addForm.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const input = inputField.value.trim();
  const platform = platformSelect.value;
  if (!input) return;
  addMessage.textContent = "";
  addMessage.className = "message";
  addButton.disabled = true;
  try {
    const entry = await api("POST", "/api/streamers", { input, platform });
    addMessage.textContent = `Now watching ${entry.platform}/${entry.username}.`;
    addMessage.className = "message ok";
    inputField.value = "";
    await refreshStreamers();
  } catch (exc) {
    addMessage.textContent = exc.message;
    addMessage.className = "message error";
  } finally {
    addButton.disabled = false;
  }
});

async function tick() {
  await Promise.all([refreshStreamers(), refreshRecordings()]);
}

tick();
setInterval(tick, 5000);
