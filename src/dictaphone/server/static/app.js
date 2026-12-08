import { escapeHtml, get } from "./api.js";
import { openEvents } from "./events.js";
import { createI18n } from "./i18n.js";
import { renderGraph } from "./graph.js";
import { renderLibrary } from "./library.js";
import { renderRecord } from "./record.js";
import { renderSession } from "./session.js";
import { renderSettings } from "./settings.js";

const i18n = createI18n();
const events = openEvents();
/** @type {Map<string, Record<string, unknown>>} */
const jobs = new Map();
const app = document.querySelector("#app");
let cleanup = () => {};
let drawing = 0;

function route() {
  const raw = (location.hash.replace(/^#/, "") || "/").split("?")[0];
  const parts = raw.split("/").filter(Boolean);
  if (parts[0] === "library") return { name: "library" };
  if (parts[0] === "settings") return { name: "settings" };
  if (parts[0] === "graph") return { name: "graph", id: parts[1] ? decodeURIComponent(parts[1]) : "" };
  if (parts[0] === "session" && parts[1]) {
    return { name: "session", id: decodeURIComponent(parts[1]) };
  }
  return { name: "record" };
}

function shell(page) {
  const t = i18n.t;
  const lang = i18n.getLang();
  const item = (name, href) => {
    const current = page.name === name ? ' aria-current="page"' : "";
    return `<a href="${href}"${current}>${escapeHtml(t(name))}</a>`;
  };
  return `
    <div class="shell">
      <header class="top">
        <a class="brand" href="#/record">
          <span class="brand-bars" aria-hidden="true"><i></i><i></i></span>
          Dictaphone
        </a>
        <nav class="nav" aria-label="Dictaphone">
          ${item("record", "#/record")}
          ${item("library", "#/library")}
          ${item("graph", "#/graph")}
          ${item("settings", "#/settings")}
        </nav>
        <div class="lang" role="group" aria-label="${escapeHtml(t("settings"))}">
          <button type="button" data-lang="uk" aria-pressed="${lang === "uk"}">Українська</button>
          <button type="button" data-lang="en" aria-pressed="${lang === "en"}">English</button>
        </div>
      </header>
      <div id="jobs" class="jobs" aria-live="polite"></div>
      <p id="banner" class="banner" hidden></p>
      <main id="outlet"></main>
    </div>
  `;
}

function renderJobs() {
  const host = document.querySelector("#jobs");
  if (!host) return;
  const t = i18n.t;
  const active = [...jobs.values()].filter((job) => job.status === "queued" || job.status === "running");
  host.innerHTML = active
    .map((job) => {
      const progress = Number(job.progress) || 0;
      const label = job.status === "failed" ? t("failed") : t("job");
      return `<div class="job"><span>${escapeHtml(label)} ${escapeHtml(job.session_id || "")}</span><progress max="1" value="${progress}"></progress></div>`;
    })
    .join("");
}

/** @param {string} message */
function report(message) {
  const banner = document.querySelector("#banner");
  if (!banner) return;
  if (!message) {
    banner.hidden = true;
    banner.textContent = "";
    return;
  }
  banner.hidden = false;
  banner.textContent = message;
}

async function draw() {
  if (!app) return;
  const token = ++drawing;
  cleanup();
  cleanup = () => {};
  const page = route();
  document.title = `Dictaphone — ${i18n.t(page.name === "session" ? "library" : page.name)}`;
  app.innerHTML = shell(page);
  app.querySelectorAll("[data-lang]").forEach((button) => {
    button.addEventListener("click", () => {
      const value = button.getAttribute("data-lang");
      i18n.setLang(value === "uk" ? "uk" : "en");
      draw();
    });
  });
  renderJobs();
  const outlet = document.querySelector("#outlet");
  if (!outlet) return;
  const ctx = { i18n, events, jobs, report, noteJob, redraw: draw };
  try {
    let next = () => {};
    if (page.name === "library") next = await renderLibrary(outlet, ctx);
    else if (page.name === "settings") next = await renderSettings(outlet, ctx);
    else if (page.name === "graph") next = await renderGraph(outlet, ctx, page.id || "");
    else if (page.name === "session") next = await renderSession(outlet, ctx, page.id);
    else next = await renderRecord(outlet, ctx);
    if (token === drawing) cleanup = next || (() => {});
  } catch (error) {
    outlet.textContent = error instanceof Error ? error.message : String(error);
  }
}

/** @param {Record<string, unknown>} job */
function noteJob(job) {
  if (!job || typeof job.id !== "string") return;
  if (job.status === "queued" || job.status === "running") jobs.set(job.id, job);
  else jobs.delete(job.id);
  renderJobs();
}

events.on("job", (data) => {
  noteJob(data);
  if (data.status === "done") {
    window.setTimeout(() => {
      if (typeof data.id === "string") jobs.delete(data.id);
      renderJobs();
    }, 1200);
  }
});

window.addEventListener("hashchange", () => {
  draw();
});

window.addEventListener("keydown", (event) => {
  const audio = document.querySelector("audio#player");
  if (!(audio instanceof HTMLAudioElement)) return;
  const target = event.target;
  if (target instanceof HTMLElement) {
    const tag = target.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable) return;
    if (target.closest("button, a, summary")) return;
  }
  if (event.code === "Space") {
    event.preventDefault();
    if (audio.paused) audio.play().catch(() => {});
    else audio.pause();
  } else if (event.code === "ArrowLeft") {
    event.preventDefault();
    audio.currentTime = Math.max(0, audio.currentTime - 5);
  } else if (event.code === "ArrowRight") {
    event.preventDefault();
    const end = Number.isFinite(audio.duration) ? audio.duration : audio.currentTime + 5;
    audio.currentTime = Math.min(end, audio.currentTime + 5);
  }
});

get("/jobs?limit=20")
  .then((payload) => {
    const list = payload && typeof payload === "object" && "jobs" in payload ? payload.jobs : [];
    if (!Array.isArray(list)) return;
    for (const job of list) {
      if (job && typeof job === "object") noteJob(/** @type {Record<string, unknown>} */ (job));
    }
  })
  .catch(() => {});

if (!location.hash) location.hash = "#/record";
draw();
