import { escapeHtml, get, post } from "./api.js";

const KINDS = ["person", "organization", "project", "product", "place", "topic", "other"];

/**
 * Knowledge graph page: ask a question, browse people and topics, read one entity.
 * @param {HTMLElement} outlet
 * @param {{ i18n: { t: (key: string) => string, getLang: () => string }, report: (message: string) => void }} ctx
 * @param {string} entityId
 */
export async function renderGraph(outlet, ctx, entityId) {
  const t = ctx.i18n.t;
  const lang = ctx.i18n.getLang();
  outlet.innerHTML = `
    <section class="ask">
      <form id="ask-form" class="ask-form">
        <label class="field">${escapeHtml(t("askLabel"))}
          <input id="question" type="search" autocomplete="off" placeholder="${escapeHtml(t("askPlaceholder"))}">
        </label>
        <button type="submit" class="action">${escapeHtml(t("ask"))}</button>
      </form>
      <div id="answer" class="answer" hidden aria-live="polite"></div>
    </section>
    <p id="graph-stats" class="meta graph-stats"></p>
    <div class="graph-layout">
      <aside class="graph-side">
        <label class="field">${escapeHtml(t("entitySearch"))}
          <input id="entity-query" type="search" autocomplete="off" placeholder="${escapeHtml(t("entityPlaceholder"))}">
        </label>
        <div class="kinds" role="group" aria-label="${escapeHtml(t("kind"))}">
          <button type="button" class="chip kind-filter" data-kind="" aria-pressed="true">${escapeHtml(t("all"))}</button>
          ${KINDS.slice(0, 4)
            .map((kind) => `<button type="button" class="chip kind-filter" data-kind="${kind}" aria-pressed="false">${escapeHtml(t(`kind.${kind}`))}</button>`)
            .join("")}
        </div>
        <ul id="entities" class="entity-list"></ul>
      </aside>
      <div id="graph-main" class="graph-main"></div>
    </div>
  `;
  const question = /** @type {HTMLInputElement} */ (outlet.querySelector("#question"));
  const answer = /** @type {HTMLElement} */ (outlet.querySelector("#answer"));
  const stats = /** @type {HTMLElement} */ (outlet.querySelector("#graph-stats"));
  const list = /** @type {HTMLElement} */ (outlet.querySelector("#entities"));
  const main = /** @type {HTMLElement} */ (outlet.querySelector("#graph-main"));
  const query = /** @type {HTMLInputElement} */ (outlet.querySelector("#entity-query"));
  let kind = "";
  let timer = 0;

  outlet.querySelector("#ask-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = question.value.trim();
    if (!text) return;
    answer.hidden = false;
    answer.innerHTML = `<p class="meta">${escapeHtml(t("thinking"))}</p>`;
    try {
      const result = await post("/ask", { question: text });
      answer.innerHTML = renderAnswer(/** @type {Record<string, unknown>} */ (result), t, lang);
    } catch (error) {
      answer.innerHTML = `<p class="empty">${escapeHtml(error instanceof Error ? error.message : String(error))}</p>`;
    }
  });

  query.addEventListener("input", () => {
    window.clearTimeout(timer);
    timer = window.setTimeout(loadList, 200);
  });
  outlet.querySelectorAll(".kind-filter").forEach((button) => {
    button.addEventListener("click", () => {
      kind = button.getAttribute("data-kind") || "";
      outlet.querySelectorAll(".kind-filter").forEach((other) => other.setAttribute("aria-pressed", String(other === button)));
      loadList();
    });
  });

  const overview = /** @type {Record<string, unknown>} */ (await get("/graph?limit=60"));
  stats.innerHTML = statsLine(overview, t);
  stats.querySelector("#build-graph")?.addEventListener("click", () => buildPending(stats, t, ctx));
  await loadList();
  if (entityId) await showEntity(main, entityId, t, lang, ctx);
  else main.innerHTML = drawOverview(overview, t);

  async function loadList() {
    try {
      const params = new URLSearchParams({ limit: "200" });
      if (query.value.trim()) params.set("q", query.value.trim());
      if (kind) params.set("kind", kind);
      const payload = /** @type {Record<string, unknown>} */ (await get(`/graph/entities?${params}`));
      const entities = Array.isArray(payload.entities) ? payload.entities : [];
      list.innerHTML = entities.length
        ? entities.map((entity) => entityRow(entity, entityId, t)).join("")
        : `<li class="empty">${escapeHtml(t("noEntities"))}</li>`;
    } catch (error) {
      ctx.report(error instanceof Error ? error.message : String(error));
    }
  }

  return () => window.clearTimeout(timer);
}

/**
 * @param {Record<string, unknown>} overview
 * @param {(key: string) => string} t
 */
function statsLine(overview, t) {
  const stats = /** @type {Record<string, number>} */ (overview.stats || {});
  const pending = Number(overview.pending) || 0;
  const parts = [
    `${stats.entities || 0} ${t("statEntities")}`,
    `${stats.facts || 0} ${t("statFacts")}`,
    `${stats.sessions || 0} ${t("statCalls")}`,
  ];
  let tail = "";
  if (pending > 0 && overview.enabled) {
    tail = ` · ${pending} ${t("statPending")} <button type="button" id="build-graph" class="linkish">${escapeHtml(t("buildNow"))}</button>`;
  } else if (!overview.enabled) {
    tail = ` · ${escapeHtml(t("graphOff"))}`;
  }
  return escapeHtml(parts.join(" · ")) + tail;
}

/**
 * @param {HTMLElement} stats
 * @param {(key: string) => string} t
 * @param {{ report: (message: string) => void }} ctx
 */
async function buildPending(stats, t, ctx) {
  const button = stats.querySelector("#build-graph");
  if (button instanceof HTMLButtonElement) {
    button.disabled = true;
    button.textContent = t("building");
  }
  try {
    const sessions = /** @type {Record<string, unknown>} */ (await get("/sessions?limit=200"));
    const all = Array.isArray(sessions.sessions) ? sessions.sessions : [];
    for (const session of all) {
      if (!session || !session.has_transcript) continue;
      await post(`/sessions/${encodeURIComponent(String(session.id))}/graph`);
    }
    location.reload();
  } catch (error) {
    ctx.report(error instanceof Error ? error.message : String(error));
  }
}

/**
 * @param {Record<string, unknown>} entity
 * @param {string} current
 * @param {(key: string) => string} t
 */
function entityRow(entity, current, t) {
  const id = String(entity.id);
  const selected = id === current ? ' aria-current="true"' : "";
  return `
    <li>
      <a href="#/graph/${encodeURIComponent(id)}"${selected}>
        <span class="dot kind-${escapeHtml(entity.kind)}" aria-hidden="true"></span>
        <span class="entity-name">${escapeHtml(entity.name)}</span>
        <span class="meta">${Number(entity.sessions) || 0} ${escapeHtml(t("callsShort"))}</span>
      </a>
    </li>`;
}

/**
 * @param {HTMLElement} main
 * @param {string} entityId
 * @param {(key: string) => string} t
 * @param {string} lang
 * @param {{ report: (message: string) => void }} ctx
 */
async function showEntity(main, entityId, t, lang, ctx) {
  try {
    const payload = /** @type {Record<string, any>} */ (await get(`/graph/entities/${encodeURIComponent(entityId)}`));
    const entity = payload.entity;
    const sessions = payload.sessions || {};
    const facts = Array.isArray(payload.facts) ? payload.facts : [];
    const neighbors = Array.isArray(payload.neighbors) ? payload.neighbors : [];
    main.innerHTML = `
      <article class="entity-card">
        <p class="meta"><a href="#/graph">${escapeHtml(t("graphBack"))}</a></p>
        <h2><span class="dot kind-${escapeHtml(entity.kind)}" aria-hidden="true"></span>${escapeHtml(entity.name)}</h2>
        <p class="meta">${escapeHtml(t(`kind.${entity.kind}`))} · ${Number(entity.sessions) || 0} ${escapeHtml(t("callsShort"))}${
          entity.aliases.length ? ` · ${escapeHtml(t("aliases"))}: ${escapeHtml(entity.aliases.join(", "))}` : ""
        }</p>
        ${entity.description ? `<p>${escapeHtml(entity.description)}</p>` : ""}
        ${
          neighbors.length
            ? `<div class="neighbors">${neighbors
                .map(
                  (/** @type {Record<string, unknown>} */ other) =>
                    `<a class="chip" href="#/graph/${encodeURIComponent(String(other.id))}">${escapeHtml(other.name)} <span class="meta">${Number(other.shared) || 0}</span></a>`,
                )
                .join("")}</div>`
            : ""
        }
        <h3>${escapeHtml(t("facts"))}</h3>
        <ol class="facts">${facts.map((/** @type {Record<string, unknown>} */ fact) => factItem(fact, sessions, t, lang)).join("")}</ol>
      </article>`;
  } catch (error) {
    main.innerHTML = `<p class="empty">${escapeHtml(t("noEntities"))}</p>`;
    ctx.report(error instanceof Error ? error.message : String(error));
  }
}

/**
 * @param {Record<string, unknown>} fact
 * @param {Record<string, { title?: string, started_at?: string }>} sessions
 * @param {(key: string) => string} t
 * @param {string} lang
 */
function factItem(fact, sessions, t, lang) {
  const sid = String(fact.session_id || "");
  const info = sessions[sid] || {};
  const kindLabel = fact.kind && fact.kind !== "statement" ? `<span class="chip fact-kind">${escapeHtml(t(`fact.${fact.kind}`))}</span>` : "";
  const due = fact.due ? ` <span class="meta">${escapeHtml(t("due"))}: ${escapeHtml(fact.due)}</span>` : "";
  return `
    <li>
      ${kindLabel}${escapeHtml(fact.text)}${due}
      <a class="source" href="#/session/${encodeURIComponent(sid)}?t=${Math.floor(Number(fact.at) || 0)}">
        ${escapeHtml(day(info.started_at || String(fact.said_on || ""), lang))} · ${escapeHtml(info.title || sid)} · ${escapeHtml(clock(Number(fact.at) || 0))}
      </a>
    </li>`;
}

/**
 * @param {Record<string, any>} result
 * @param {(key: string) => string} t
 * @param {string} lang
 */
function renderAnswer(result, t, lang) {
  const context = Array.isArray(result.context) ? result.context : [];
  const sessions = result.sessions || {};
  const linkFor = (/** @type {Record<string, unknown>} */ item) =>
    `#/session/${encodeURIComponent(String(item.session_id))}?t=${Math.floor(Number(item.at) || 0)}`;
  const byNumber = new Map(context.map((/** @type {Record<string, unknown>} */ item) => [Number(item.n), item]));
  let body = "";
  if (result.answer) {
    const text = escapeHtml(result.answer).replace(/\[(\d+)\]/g, (match, number) => {
      const item = byNumber.get(Number(number));
      return item ? `<a class="cite" href="${linkFor(item)}">[${number}]</a>` : match;
    });
    body = `<div class="answer-text">${text.replace(/\n/g, "<br>")}</div>`;
  } else if (result.error) {
    body = `<p class="meta">${escapeHtml(result.error)}</p>`;
  } else {
    body = `<p class="meta">${escapeHtml(t("contextOnly"))}</p>`;
  }
  const sources = context
    .map((/** @type {Record<string, unknown>} */ item) => {
      const info = sessions[String(item.session_id)] || {};
      const who = item.kind === "line" ? `${t(item.speaker === "me" ? "me" : "them")}: ` : "";
      return `<li value="${Number(item.n)}"><a href="${linkFor(item)}">${escapeHtml(day(info.started_at || String(item.said_on || ""), lang))} · ${escapeHtml(info.title || item.session_id)} · ${escapeHtml(clock(Number(item.at) || 0))}</a> ${escapeHtml(who)}${escapeHtml(item.text)}</li>`;
    })
    .join("");
  return `${body}${sources ? `<details class="sources"${result.answer ? "" : " open"}><summary>${escapeHtml(t("sources"))} (${context.length})</summary><ol>${sources}</ol></details>` : ""}`;
}

/**
 * Force-directed layout, computed once (no animation), rendered as SVG.
 * @param {Record<string, any>} overview
 * @param {(key: string) => string} t
 */
function drawOverview(overview, t) {
  const nodes = (Array.isArray(overview.nodes) ? overview.nodes : []).map((/** @type {Record<string, any>} */ node, index) => ({
    ...node,
    x: Math.cos(index * 2.399) * (60 + index * 6),
    y: Math.sin(index * 2.399) * (60 + index * 6),
    vx: 0,
    vy: 0,
  }));
  if (!nodes.length) return `<p class="empty">${escapeHtml(t("graphEmpty"))}</p>`;
  const index = new Map(nodes.map((node, position) => [node.id, position]));
  const edges = (Array.isArray(overview.edges) ? overview.edges : []).filter(
    (/** @type {Record<string, any>} */ edge) => index.has(edge.source) && index.has(edge.target),
  );
  for (let step = 0; step < 400; step += 1) {
    const cooling = 1 - step / 400;
    for (let a = 0; a < nodes.length; a += 1) {
      for (let b = a + 1; b < nodes.length; b += 1) {
        const dx = nodes[a].x - nodes[b].x;
        const dy = nodes[a].y - nodes[b].y;
        const dist2 = Math.max(dx * dx + dy * dy, 25);
        const force = 2600 / dist2;
        const dist = Math.sqrt(dist2);
        nodes[a].vx += (dx / dist) * force;
        nodes[a].vy += (dy / dist) * force;
        nodes[b].vx -= (dx / dist) * force;
        nodes[b].vy -= (dy / dist) * force;
      }
    }
    for (const edge of edges) {
      const a = nodes[index.get(edge.source)];
      const b = nodes[index.get(edge.target)];
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.max(Math.sqrt(dx * dx + dy * dy), 1);
      const force = (dist - 90) * 0.02 * Math.min(3, edge.weight || 1);
      a.vx += (dx / dist) * force;
      a.vy += (dy / dist) * force;
      b.vx -= (dx / dist) * force;
      b.vy -= (dy / dist) * force;
    }
    for (const node of nodes) {
      node.vx -= node.x * 0.01;
      node.vy -= node.y * 0.01;
      node.x += Math.max(-20, Math.min(20, node.vx)) * cooling;
      node.y += Math.max(-20, Math.min(20, node.vy)) * cooling;
      node.vx *= 0.5;
      node.vy *= 0.5;
    }
  }
  const xs = nodes.map((node) => node.x);
  const ys = nodes.map((node) => node.y);
  const pad = 70;
  const minX = Math.min(...xs) - pad;
  const minY = Math.min(...ys) - pad;
  const width = Math.max(...xs) - minX + pad;
  const height = Math.max(...ys) - minY + pad;
  const radius = (/** @type {Record<string, any>} */ node) => 5 + Math.min(14, Math.sqrt(Number(node.facts) || 1) * 2.2);
  const lines = edges
    .map((/** @type {Record<string, any>} */ edge) => {
      const a = nodes[index.get(edge.source)];
      const b = nodes[index.get(edge.target)];
      return `<line x1="${a.x.toFixed(1)}" y1="${a.y.toFixed(1)}" x2="${b.x.toFixed(1)}" y2="${b.y.toFixed(1)}" stroke-width="${Math.min(4, 0.8 + (edge.weight || 1) * 0.5)}"><title>${escapeHtml(edge.label || "")}</title></line>`;
    })
    .join("");
  const circles = nodes
    .map(
      (node) => `
      <a href="#/graph/${encodeURIComponent(String(node.id))}">
        <circle class="kind-${escapeHtml(node.kind)}" cx="${node.x.toFixed(1)}" cy="${node.y.toFixed(1)}" r="${radius(node).toFixed(1)}"><title>${escapeHtml(node.name)}</title></circle>
        <text x="${(node.x + radius(node) + 4).toFixed(1)}" y="${(node.y + 4).toFixed(1)}">${escapeHtml(node.name)}</text>
      </a>`,
    )
    .join("");
  const legend = KINDS.slice(0, 6)
    .map((kind) => `<span><span class="dot kind-${kind}" aria-hidden="true"></span>${escapeHtml(t(`kind.${kind}`))}</span>`)
    .join("");
  return `
    <figure class="graph-figure">
      <svg viewBox="${minX.toFixed(0)} ${minY.toFixed(0)} ${width.toFixed(0)} ${height.toFixed(0)}" role="img" aria-label="${escapeHtml(t("graphTitle"))}">
        <g class="edges">${lines}</g>
        <g class="nodes">${circles}</g>
      </svg>
      <figcaption class="legend">${legend}</figcaption>
    </figure>`;
}

/** @param {number} seconds */
function clock(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const secs = total % 60;
  const mm = String(minutes).padStart(2, "0");
  const ss = String(secs).padStart(2, "0");
  return hours ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

/**
 * @param {string} value
 * @param {string} lang
 */
function day(value, lang) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value.slice(0, 10);
  return date.toLocaleDateString(lang === "uk" ? "uk-UA" : "en-GB", { day: "numeric", month: "short", year: "numeric" });
}
