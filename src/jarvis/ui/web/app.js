"use strict";
// JARVIS desktop UI. Talks only to the local server (same origin) with the per-launch token.

const $ = (id) => document.getElementById(id);
const TOKEN = (() => {
  const url = new URL(location.href);
  const t = url.searchParams.get("t") || sessionStorage.getItem("jarvis-token") || "";
  if (url.searchParams.has("t")) {
    sessionStorage.setItem("jarvis-token", t);
    history.replaceState(null, "", "/"); // keep the token out of the visible URL
  }
  return t;
})();

const STATE_TEXT = {
  idle: "En espera",
  listening: "Escuchando…",
  thinking: "Pensando…",
  executing: "Ejecutando…",
  speaking: "Hablando…",
  waiting_confirmation: "Esperando tu confirmación",
  error: "Error",
};
const TOOL_TEXT = {
  search_vault: "Buscando en tus notas", list_tasks: "Revisando tus tareas", read_note: "Leyendo una nota",
  list_folder: "Explorando la Vault", remember: "Guardando en memoria", create_note: "Creando una nota",
  append_to_note: "Editando una nota", get_current_time: "Consultando la hora",
  add_task: "Anotando la tarea", complete_task: "Marcando como hecha",
  get_calendar: "Revisando tu agenda", create_calendar_event: "Creando un evento",
  move_calendar_event: "Moviendo un evento", delete_calendar_event: "Borrando un evento",
  search_email: "Buscando en tu correo", read_email: "Leyendo un correo", send_email: "Enviando un correo",
  spotify_play: "Poniendo música", spotify_control: "Controlando Spotify", spotify_now_playing: "Mirando qué suena",
};

let snapshot = null;
let state = "idle";
let idleHint = "En espera";
let streamingEl = null;
let streamingText = "";
let turnTools = [];
let turnNotes = 0;

// ---------- API ----------
async function api(path, body) {
  const opts = { headers: { "X-Jarvis-Token": TOKEN } };
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  if (!res.ok) throw new Error(`${path}: ${res.status}`);
  const type = res.headers.get("Content-Type") || "";
  return type.includes("json") ? res.json() : res.text();
}

// ---------- rendering helpers ----------
function escapeHtml(s) {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function renderMarkdown(text) {
  // Minimal, safe subset: escape first, then bold/italic/code/headings/bullets.
  let html = escapeHtml(text.trim());
  html = html.replace(/^#{1,6}\s*(.+)$/gm, "<strong>$1</strong>");
  html = html.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
  html = html.replace(/^\s*[-*+]\s+/gm, "• ");
  return html;
}
function timeLabel(ts) {
  return new Date((ts || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
function addMessage(role, text, opts = {}) {
  const el = document.createElement("div");
  el.className = `msg ${role}`;
  el.innerHTML = role === "assistant" ? renderMarkdown(text) : escapeHtml(text);
  const meta = document.createElement("div");
  meta.className = "meta";
  meta.textContent = timeLabel(opts.ts) + (opts.channel === "voice" ? " · 🎙" : "") + (opts.channel === "telegram" ? " · 📱" : "");
  el.appendChild(meta);
  $("messages").appendChild(el);
  scrollChat();
  return el;
}
function addTags(el, tools, notes, remembered) {
  const meta = el.querySelector(".meta");
  if (!meta) return;
  if (notes) meta.insertAdjacentHTML("beforeend", `<span class="tag">📚 ${notes} ${notes === 1 ? "nota" : "notas"}</span>`);
  for (const tool of [...new Set(tools || [])]) {
    if (tool === "remember") continue;
    meta.insertAdjacentHTML("beforeend", `<span class="tag">${escapeHtml(TOOL_TEXT[tool] || tool)}</span>`);
  }
  if (remembered) meta.insertAdjacentHTML("beforeend", `<span class="tag mem">🧠 Guardado en memoria</span>`);
}
function scrollChat() {
  const box = $("messages");
  box.scrollTop = box.scrollHeight;
}
function toast(title, body, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = `<b>${escapeHtml(title)}</b>${escapeHtml(body || "")}`;
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), kind === "high" ? 12000 : 6000);
}

// ---------- state ----------
function setState(next, detail) {
  state = next;
  $("orb").dataset.state = next;
  const pill = $("state-pill");
  pill.dataset.state = next;
  $("state-text").textContent = next === "idle" ? idleHint : (detail || STATE_TEXT[next] || next);
  $("btn-mic").classList.toggle("active", next === "listening");
  $("stop").hidden = !["thinking", "executing", "speaking"].includes(next);
  if (next !== "listening" && next !== "speaking") setLevel(0);
}
function setLevel(level) {
  document.documentElement.style.setProperty("--level", level.toFixed(3));
  if (state === "listening" || state === "speaking") {
    const bars = document.querySelectorAll(".bars i");
    bars.forEach((bar, i) => {
      const wobble = 0.55 + 0.45 * Math.abs(Math.sin(Date.now() / 140 + i * 1.3));
      bar.style.height = `${12 + Math.round(level * 46 * wobble)}px`;
    });
  } else {
    document.querySelectorAll(".bars i").forEach((bar) => (bar.style.height = ""));
  }
}

// ---------- events (SSE) ----------
function connectEvents() {
  const es = new EventSource(`/api/events?t=${encodeURIComponent(TOKEN)}`);
  es.onopen = () => setOnline(true);
  es.onerror = () => setOnline(false);
  es.onmessage = (msg) => {
    let ev;
    try { ev = JSON.parse(msg.data); } catch { return; }
    handleEvent(ev);
  };
}
function setOnline(on) {
  $("online").classList.toggle("off", !on);
  $("online-text").textContent = on ? "En línea" : "Sin conexión";
}
function handleEvent(ev) {
  switch (ev.type) {
    case "state_changed": setState(ev.state); break;
    case "tool_called":
      turnTools.push(ev.tool);
      setState("executing", TOOL_TEXT[ev.tool] ? `${TOOL_TEXT[ev.tool]}…` : `Ejecutando ${ev.tool}…`);
      break;
    case "context_retrieved": turnNotes = (ev.paths || []).length; break;
    case "level": setLevel(Math.max(ev.mic || 0, ev.speaker || 0)); break;
    case "transcript":
      if (!ev.text) toast("No te escuché", "Mantén pulsado el micrófono mientras hablas.");
      break;
    case "user":
      addMessage("user", ev.text, { channel: ev.channel, ts: ev.ts });
      break;
    case "assistant_start":
      streamingText = "";
      turnTools = [];
      streamingEl = addMessage("assistant", "");
      streamingEl.classList.add("streaming");
      break;
    case "delta":
      if (!streamingEl) { streamingEl = addMessage("assistant", ""); streamingEl.classList.add("streaming"); }
      streamingText += ev.text;
      streamingEl.firstChild.nodeType === 3
        ? (streamingEl.firstChild.textContent = streamingText)
        : streamingEl.insertBefore(document.createTextNode(streamingText), streamingEl.firstChild);
      scrollChat();
      break;
    case "assistant": {
      const el = streamingEl || addMessage("assistant", "");
      el.classList.remove("streaming");
      const meta = el.querySelector(".meta");
      el.innerHTML = renderMarkdown(ev.text);
      el.appendChild(meta);
      addTags(el, ev.tools, turnNotes, ev.remembered);
      streamingEl = null;
      turnNotes = 0;
      scrollChat();
      refreshStats();
      break;
    }
    case "confirm": showConfirm(ev); break;
    case "confirm_done": $("confirm").hidden = true; break;
    case "notification": toast(ev.title, ev.body, ev.priority === "high" ? "high" : ""); break;
    case "error": toast("Aviso", ev.message, "error"); break;
    case "cleared": $("messages").innerHTML = ""; break;
    case "settings": applySettings(ev); break;
    case "wakeword": setState("listening", "Te escucho…"); break;
  }
}

// ---------- confirmation ----------
let confirmId = null;
function showConfirm(ev) {
  confirmId = ev.id;
  $("confirm-summary").textContent = ev.summary;
  $("confirm-tool").textContent = ev.tool;
  $("confirm-risk").textContent = ev.risk;
  $("confirm").hidden = false;
  $("confirm-yes").focus();
}
async function answerConfirm(approved) {
  $("confirm").hidden = true;
  if (confirmId) await api("/api/confirm", { id: confirmId, approved });
  confirmId = null;
}

// ---------- clock / stats / weather ----------
function tickClock() {
  const now = new Date();
  $("clock-time").textContent = now.toLocaleTimeString("es", { hour12: true });
  const date = now.toLocaleDateString("es", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
  $("clock-date").textContent = date.charAt(0).toUpperCase() + date.slice(1);
}
function fmtDuration(s) {
  const h = String(Math.floor(s / 3600)).padStart(2, "0");
  const m = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const sec = String(s % 60).padStart(2, "0");
  return `${h}:${m}:${sec}`;
}
let uptimeBase = 0, uptimeAt = Date.now();
async function refreshStats() {
  try {
    const s = await api("/api/stats");
    $("s-cpu").textContent = `${Math.round(s.cpu)}%`;
    $("b-cpu").style.width = `${s.cpu}%`;
    $("s-ram").textContent = `${s.ram_used_gb} GB`;
    $("b-ram").style.width = `${s.ram_percent}%`;
    $("t-cpu").textContent = `${Math.round(s.cpu)}%`;
    $("t-mem").textContent = `${Math.round(s.ram_percent)}%`;
    $("t-disk").textContent = `${s.disk_used_gb}/${s.disk_total_gb} GB`;
    $("u-session").textContent = s.sessions;
    $("u-commands").textContent = s.commands;
    const load = Math.round((s.cpu + s.ram_percent) / 2);
    $("b-load").style.width = `${load}%`;
    $("load-value").textContent = `${load}%`;
    const label = $("load-label");
    label.textContent = load < 35 ? "Baja" : load < 70 ? "Moderada" : "Alta";
    label.style.color = load < 35 ? "var(--ok)" : load < 70 ? "var(--warn)" : "var(--bad)";
    uptimeBase = s.uptime_s; uptimeAt = Date.now();
  } catch { /* server restarting */ }
}
function tickUptime() {
  const s = uptimeBase + Math.floor((Date.now() - uptimeAt) / 1000);
  $("u-big").textContent = fmtDuration(s);
  $("u-small").textContent = fmtDuration(s);
}
const WEATHER_ICON = { sun: "i-sun", "cloud-sun": "i-cloud-fill", cloud: "i-cloud-fill", fog: "i-cloud-fill",
  drizzle: "i-rain", rain: "i-rain", snow: "i-cloud-fill", storm: "i-storm" };
async function refreshWeather() {
  try {
    const w = await api("/api/weather");
    if (!w.configured) {
      $("w-city").textContent = "Sin ubicación";
      $("wp-city").textContent = "Configura tu ciudad";
      return;
    }
    if (w.error) { $("w-desc").textContent = "Sin conexión con el servicio del clima"; return; }
    const temp = `${w.temperature.toFixed(1)}°C`;
    $("w-temp").textContent = temp;
    $("wp-temp").textContent = temp;
    $("w-city").textContent = w.place;
    $("wp-city").textContent = w.place.split(",")[0];
    $("w-desc").textContent = w.description;
    $("w-hum").textContent = `${w.humidity}%`;
    $("w-wind").textContent = `${w.wind} m/s`;
    $("w-feels").textContent = `${w.feels_like.toFixed(1)}°C`;
    $("w-icon").innerHTML = `<use href="#${WEATHER_ICON[w.icon] || "i-cloud-fill"}"/>`;
  } catch { /* offline */ }
}

// ---------- microphone (hold to talk, click to toggle) ----------
let micDownAt = 0, micToggled = false;
async function micDown(ev) {
  ev.preventDefault();
  if (micToggled) { micToggled = false; await api("/api/voice/stop", {}); return; }
  micDownAt = Date.now();
  await api("/api/voice/start", {});
}
async function micUp(ev) {
  ev.preventDefault();
  if (!micDownAt) return;
  const held = Date.now() - micDownAt;
  micDownAt = 0;
  if (held < 350) { micToggled = true; setState("listening", "Escuchando… pulsa de nuevo para terminar"); return; }
  await api("/api/voice/stop", {});
}

// ---------- camera (local preview only) ----------
let cameraStream = null;
async function toggleCamera() {
  if (cameraStream) {
    cameraStream.getTracks().forEach((t) => t.stop());
    cameraStream = null;
    $("camera-video").hidden = true;
    $("camera-off").hidden = false;
    $("camera-snap").disabled = true;
    $("camera-hint").textContent = "La cámara está inactiva. Pulsa el botón de encendido para iniciarla. La imagen no sale de tu PC.";
    $("btn-camera").classList.remove("active");
    return;
  }
  try {
    cameraStream = await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
    $("camera-video").srcObject = cameraStream;
    $("camera-video").hidden = false;
    $("camera-off").hidden = true;
    $("camera-snap").disabled = false;
    $("camera-hint").textContent = "Cámara activa (solo vista previa local).";
    $("btn-camera").classList.add("active");
  } catch (err) {
    toast("Cámara", "No pude acceder a la cámara: " + err.name, "error");
  }
}
function snapCamera() {
  const video = $("camera-video");
  if (!cameraStream) return;
  const canvas = document.createElement("canvas");
  canvas.width = video.videoWidth; canvas.height = video.videoHeight;
  canvas.getContext("2d").drawImage(video, 0, 0);
  const a = document.createElement("a");
  a.href = canvas.toDataURL("image/png");
  a.download = `jarvis-captura-${Date.now()}.png`;
  a.click();
}

// ---------- settings ----------
function applySettings(s) {
  $("set-speak").checked = !!s.speak;
  $("set-muted").checked = !!s.muted;
  $("set-wakeword").checked = !!s.wakeword;
}
async function openSettings() {
  $("drawer").hidden = false;
  const list = $("health");
  list.innerHTML = "<li>Comprobando…</li>";
  try {
    const checks = await api("/api/health");
    list.innerHTML = checks.map((c) =>
      `<li><span class="${c.status}">${c.status === "ok" ? "✓" : c.status === "warn" ? "⚠" : "✗"}</span>` +
      `<span>${escapeHtml(c.name)}</span><span class="muted">${escapeHtml(c.detail)}</span></li>`).join("");
  } catch { list.innerHTML = "<li>No disponible</li>"; }
}
async function saveSetting(key, value) {
  const s = await api("/api/settings", { [key]: value });
  applySettings(s);
}

// ---------- boot ----------
async function boot() {
  try {
    snapshot = await api("/api/state");
  } catch {
    document.body.innerHTML = "<p style='padding:40px'>No autorizado. Abre JARVIS desde el icono de la bandeja o con <code>jarvis app</code>.</p>";
    return;
  }
  const hotkey = (snapshot.hotkey || "").replace(/\+/g, " + ").toUpperCase();
  idleHint = hotkey ? `En espera · mantén ${hotkey} para hablar` : "En espera";
  $("hotkey-info").textContent = hotkey ? `Atajo global: mantén ${hotkey} para hablar desde cualquier ventana.` : "";
  applySettings(snapshot.settings);
  for (const entry of snapshot.transcript) addMessage(entry.role, entry.text, { ts: entry.ts, channel: entry.channel });
  if (!snapshot.transcript.length) {
    const greet = snapshot.llm.ok
      ? "Hola, soy JARVIS. Pregúntame por tus notas, tareas o lo que necesites. Puedes escribir o mantener pulsado el micrófono."
      : `Hola, soy JARVIS. Mi modelo de lenguaje no está disponible (${snapshot.llm.detail}). Revisa los ajustes.`;
    addMessage("assistant", greet);
  }
  if (snapshot.voice_error) toast("Voz no disponible", snapshot.voice_error, "error");
  for (const p of snapshot.pending) showConfirm(p);
  setState(snapshot.state);
  connectEvents();
  tickClock(); setInterval(tickClock, 1000);
  refreshStats(); setInterval(refreshStats, 3000);
  tickUptime(); setInterval(tickUptime, 1000);
  refreshWeather(); setInterval(refreshWeather, 15 * 60 * 1000);
}

$("composer").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("input").value.trim();
  if (!text) return;
  $("input").value = "";
  await api("/api/message", { text });
});
$("stop").addEventListener("click", () => api("/api/interrupt", {}));
$("btn-mic").addEventListener("pointerdown", micDown);
$("btn-mic").addEventListener("pointerup", micUp);
$("btn-mic").addEventListener("pointerleave", (e) => { if (micDownAt) micUp(e); });
$("btn-keyboard").addEventListener("click", () => $("input").focus());
$("btn-camera").addEventListener("click", toggleCamera);
$("camera-power").addEventListener("click", toggleCamera);
$("camera-snap").addEventListener("click", snapCamera);
$("clear-chat").addEventListener("click", () => api("/api/clear", {}));
$("export-chat").addEventListener("click", async () => {
  const md = await api("/api/export");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([md], { type: "text/markdown" }));
  a.download = `jarvis-conversacion-${new Date().toISOString().slice(0, 10)}.md`;
  a.click();
});
$("refresh-stats").addEventListener("click", refreshStats);
$("refresh-weather").addEventListener("click", refreshWeather);
$("weather-pill").addEventListener("click", refreshWeather);
$("open-settings").addEventListener("click", openSettings);
$("close-settings").addEventListener("click", () => ($("drawer").hidden = true));
$("set-speak").addEventListener("change", (e) => saveSetting("speak", e.target.checked));
$("set-muted").addEventListener("change", (e) => saveSetting("muted", e.target.checked));
$("set-wakeword").addEventListener("change", (e) => saveSetting("wakeword", e.target.checked));
$("confirm-yes").addEventListener("click", () => answerConfirm(true));
$("confirm-no").addEventListener("click", () => answerConfirm(false));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!$("confirm").hidden) answerConfirm(false);
    else if (!$("drawer").hidden) $("drawer").hidden = true;
    else api("/api/interrupt", {});
  }
});

boot();
