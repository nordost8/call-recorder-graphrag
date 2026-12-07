import { escapeHtml, get } from "./api.js";

/**
 * @param {HTMLElement} outlet
 * @param {{ i18n: { t: (key: string) => string, getLang: () => string }, report: (message: string) => void }} ctx
 */
export async function renderLibrary(outlet, ctx) {
  const t = ctx.i18n.t;
  outlet.innerHTML = `
    <form class="toolbar" id="search-form" role="search">
      <label class="field">${t("search")}
        <input id="query" name="q" type="search" placeholder="${escapeHtml(t("searchPlaceholder"))}" autocomplete="off">
      </label>
    </form>
    <p class="empty" id="empty" hidden></p>
    <ul class="rows" id="rows"></ul>
  `;
  const input = outlet.querySelector("#query");
  const rows = outlet.querySelector("#rows");
  const empty = outlet.querySelector("#empty");
  if (!(input instanceof HTMLInputElement) || !(rows instanceof HTMLElement) || !(empty instanceof HTMLElement)) {
    return () => {};
  }
  const params = new URLSearchParams(location.hash.split("?")[1] || "");
  input.value = params.get("q") || "";

  let timer = 0;
  input.addEventListener("input", () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => load(input.value.trim()), 200);
  });
  outlet.querySelector("#search-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    load(input.value.trim());
  });

  await load(input.value.trim());

  /** @param {string} query */
  async function load(query) {
    ctx.report("");
    try {
      const listed = await get(`/sessions?limit=50&q=${encodeURIComponent(query)}`);
      const found = query ? await get(`/search?q=${encodeURIComponent(query)}&limit=50`) : { hits: [] };
      const sessions = arrayOf(listed, "sessions");
      const hits = arrayOf(found, "hits");
      /** @type {Map<string, Record<string, unknown>[]>} */
      const bySession = new Map();
      for (const hit of hits) {
        const id = String(hit.session_id || "");
        const bucket = bySession.get(id) || [];
        bucket.push(hit);
        bySession.set(id, bucket);
      }
      rows.innerHTML = sessions.map((session) => row(session, bySession.get(String(session.id)) || [], t, ctx.i18n.getLang())).join("");
      const showEmpty = sessions.length === 0;
      empty.hidden = !showEmpty;
      empty.textContent = query ? t("nothing") : t("emptyLibrary");
      const next = query ? `#/library?q=${encodeURIComponent(query)}` : "#/library";
      if (location.hash !== next) history.replaceState(null, "", next);
    } catch (error) {
      ctx.report(error instanceof Error ? error.message : String(error));
    }
  }

  return () => window.clearTimeout(timer);
}

/**
 * @param {Record<string, unknown>} session
 * @param {Record<string, unknown>[]} hits
 * @param {(key: string) => string} t
 * @param {string} lang
 */
function row(session, hits, t, lang) {
  const id = String(session.id || "");
  const status = String(session.status || "recorded");
  const snippets = hits
    .slice(0, 3)
    .map((hit) => `<li>${highlight(String(hit.snippet || hit.text || ""))}</li>`)
    .join("");
  return `
    <li class="row">
      <div>
        <a href="#/session/${encodeURIComponent(id)}">${escapeHtml(session.title || id)}</a>
        ${snippets ? `<ul class="snippets">${snippets}</ul>` : ""}
      </div>
      <span class="chip chip-${escapeHtml(status)}">${escapeHtml(t(`status.${status}`))}</span>
      <span class="meta">${escapeHtml(when(session.started_at, lang))} · ${escapeHtml(clock(Number(session.duration_s) || 0))}</span>
    </li>
  `;
}

/** @param {string} snippet */
function highlight(snippet) {
  return escapeHtml(snippet).replaceAll(/\[([^\]]*)\]/g, "<mark>$1</mark>");
}

/** @param {unknown} value @param {string} lang */
function when(value, lang) {
  if (typeof value !== "string" || !value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(lang === "uk" ? "uk" : "en", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

/** @param {number} seconds */
function clock(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return `${minutes}:${String(rest).padStart(2, "0")}`;
}

/** @param {unknown} payload @param {string} key */
function arrayOf(payload, key) {
  if (!payload || typeof payload !== "object" || !(key in payload)) return [];
  const value = /** @type {Record<string, unknown>} */ (payload)[key];
  if (!Array.isArray(value)) return [];
  return value.filter((item) => item && typeof item === "object");
}
