import { get, post } from "./api.js";

/**
 * @param {HTMLElement} outlet
 * @param {{ i18n: { t: (key: string) => string }, events: { on: Function }, report: (message: string) => void }} ctx
 */
export async function renderRecord(outlet, ctx) {
  const t = ctx.i18n.t;
  outlet.innerHTML = `
    <section class="record">
      <div class="record-main">
        <p class="timer" id="timer">00:00</p>
        <button class="rec" id="rec" type="button" aria-pressed="false">
          <span class="rec-dot" aria-hidden="true"></span>
          <span class="rec-label" id="rec-label">${t("record")}</span>
        </button>
        <p class="hint" id="hint">${t("idleHint")}</p>
      </div>
      <div class="stack">
        <label class="field">${t("title")}
          <input id="title" name="title" autocomplete="off">
        </label>
        <label class="field">${t("recorder")}
          <select id="agent" name="agent"></select>
        </label>
        <div class="meters">
          ${meter("me", t("me"))}
          ${meter("them", t("them"))}
        </div>
      </div>
    </section>
  `;

  const button = must(outlet, "#rec", HTMLButtonElement);
  const label = must(outlet, "#rec-label", HTMLElement);
  const hint = must(outlet, "#hint", HTMLElement);
  const timer = must(outlet, "#timer", HTMLElement);
  const title = must(outlet, "#title", HTMLInputElement);
  const agent = must(outlet, "#agent", HTMLSelectElement);
  /** @type {number | null} */
  let started = null;
  let ticking = 0;
  let state = "idle";

  const agentsPayload = await get("/agents");
  const status = await get("/record/status");
  const agents = arrayOf(agentsPayload, "agents");
  if (agents.length === 0) {
    agent.innerHTML = `<option value="">${t("noAgent")}</option>`;
    button.disabled = true;
    hint.textContent = t("noAgent");
  } else {
    agent.innerHTML = agents
      .map((item) => `<option value="${attr(item.id)}">${text(item.name)} · ${text(item.backend)}</option>`)
      .join("");
    const current = status && typeof status === "object" ? status.agent_id : "";
    if (typeof current === "string" && current) agent.value = current;
  }

  if (status && typeof status === "object" && status.state === "recording") {
    setState("recording");
    const levels = status.levels;
    if (levels && typeof levels === "object") applyLevels(/** @type {Record<string, unknown>} */ (levels));
  }

  button.addEventListener("click", async () => {
    button.disabled = true;
    ctx.report("");
    try {
      if (state === "recording" || state === "starting") {
        await post("/record/stop", { agent_id: agent.value || null });
        setState("idle");
      } else {
        setState("starting");
        await post("/record/start", {
          title: title.value.trim(),
          agent_id: agent.value || null,
        });
      }
    } catch (error) {
      ctx.report(error instanceof Error ? error.message : String(error));
      setState("idle");
    } finally {
      button.disabled = agents.length === 0;
    }
  });

  const offLevels = ctx.events.on("levels", (data) => {
    if (agent.value && data.agent_id && data.agent_id !== agent.value) return;
    applyLevels(data);
  });
  const offSession = ctx.events.on("session", (data) => {
    if (data.change === "recording") setState("recording");
    if (data.change === "idle") setState("idle");
  });

  function setState(next) {
    state = next;
    const on = next === "recording" || next === "starting";
    button.setAttribute("aria-pressed", on ? "true" : "false");
    label.textContent = on ? t("stop") : t("record");
    hint.textContent = next === "starting" ? t("starting") : next === "recording" ? t("recording") : t("idleHint");
    if (next === "recording") {
      if (started === null) started = Date.now();
      if (!ticking) ticking = window.setInterval(paintTimer, 200);
    } else if (next === "idle") {
      started = null;
      timer.textContent = "00:00";
      if (ticking) window.clearInterval(ticking);
      ticking = 0;
    }
  }

  function paintTimer() {
    if (started === null) return;
    timer.textContent = formatElapsed((Date.now() - started) / 1000);
  }

  /** @param {Record<string, unknown>} data */
  function applyLevels(data) {
    setMeter(outlet, "me", numberOf(data.mic_peak));
    setMeter(outlet, "them", numberOf(data.system_peak));
  }

  return () => {
    offLevels();
    offSession();
    if (ticking) window.clearInterval(ticking);
  };
}

/** @param {string} kind @param {string} name */
function meter(kind, name) {
  return `
    <div class="meter ${kind}">
      <div class="meter-head">
        <span class="meter-name">${name}</span>
        <span class="meter-value" id="value-${kind}">0%</span>
      </div>
      <div class="meter-track" id="track-${kind}" role="meter" aria-label="${name}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
        <div class="meter-fill" id="fill-${kind}"></div>
      </div>
    </div>
  `;
}

/** @param {HTMLElement} root @param {string} kind @param {number} fraction */
function setMeter(root, kind, fraction) {
  const value = Math.max(0, Math.min(1, fraction));
  const percent = Math.round(value * 100);
  const fill = root.querySelector(`#fill-${kind}`);
  const track = root.querySelector(`#track-${kind}`);
  const label = root.querySelector(`#value-${kind}`);
  if (fill instanceof HTMLElement) fill.style.width = `${percent}%`;
  if (track instanceof HTMLElement) track.setAttribute("aria-valuenow", String(percent));
  if (label) label.textContent = `${percent}%`;
}

/** @param {number} seconds */
function formatElapsed(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return `${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
}

/** @param {unknown} payload @param {string} key */
function arrayOf(payload, key) {
  if (!payload || typeof payload !== "object" || !(key in payload)) return [];
  const value = /** @type {Record<string, unknown>} */ (payload)[key];
  return Array.isArray(value) ? value.filter((item) => item && typeof item === "object") : [];
}

/** @param {unknown} value */
function text(value) {
  return escapeText(value == null ? "" : String(value));
}

/** @param {unknown} value */
function attr(value) {
  return escapeText(value == null ? "" : String(value));
}

/** @param {string} value */
function escapeText(value) {
  return value
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/** @param {unknown} value */
function numberOf(value) {
  return typeof value === "number" ? value : 0;
}

/**
 * @template T
 * @param {ParentNode} root
 * @param {string} selector
 * @param {new (...args: never[]) => T} type
 * @returns {T}
 */
function must(root, selector, type) {
  const node = root.querySelector(selector);
  if (!(node instanceof type)) throw new Error(`Missing ${selector}`);
  return node;
}
