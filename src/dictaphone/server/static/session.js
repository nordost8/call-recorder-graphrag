import { ApiError, del, escapeHtml, get, patch, post } from "./api.js";

/**
 * @param {HTMLElement} outlet
 * @param {{
 *   i18n: { t: (key: string) => string },
 *   events: { on: Function },
 *   report: (message: string) => void,
 *   noteJob: (job: Record<string, unknown>) => void,
 * }} ctx
 * @param {string} id
 */
export async function renderSession(outlet, ctx, id) {
  const t = ctx.i18n.t;
  let session;
  try {
    session = await get(`/sessions/${encodeURIComponent(id)}`);
  } catch (error) {
    outlet.innerHTML = `<p class="empty">${escapeHtml(error instanceof ApiError && error.status === 404 ? t("missing") : error instanceof Error ? error.message : String(error))}</p>`;
    return () => {};
  }
  const [micPeaks, systemPeaks, transcript, summary] = await Promise.all([
    get(`/sessions/${encodeURIComponent(id)}/peaks?track=mic&buckets=240`).catch(() => null),
    get(`/sessions/${encodeURIComponent(id)}/peaks?track=system&buckets=240`).catch(() => null),
    get(`/sessions/${encodeURIComponent(id)}/transcript`).catch((error) => (error instanceof ApiError && error.status === 404 ? null : Promise.reject(error))),
    get(`/sessions/${encodeURIComponent(id)}/summary`).catch(() => null),
  ]);
  let settings = null;
  try {
    settings = await get("/settings");
  } catch {
    settings = null;
  }

  const turns = dialogueOf(transcript);
  const tags = Array.isArray(session.tags) ? session.tags.join(", ") : "";
  const summaryText = summary && typeof summary === "object" ? String(summary.text || "") : "";
  const provider = settings && typeof settings === "object" && settings.summary && typeof settings.summary === "object"
    ? String(settings.summary.provider || "off")
    : "off";

  outlet.innerHTML = `
    <article class="session">
      <div>
        <canvas class="wave" id="wave" aria-hidden="true"></canvas>
        <div class="transport">
          <button class="play" id="play" type="button">${escapeHtml(t("play"))}</button>
          <span class="time" id="time">0:00 / 0:00</span>
          <label class="field" style="width:auto">${escapeHtml(t("speed"))}
            <select id="speed" class="speed">
              <option value="0.75">0.75</option>
              <option value="1" selected>1</option>
              <option value="1.25">1.25</option>
              <option value="1.5">1.5</option>
              <option value="2">2</option>
            </select>
          </label>
        </div>
        <p class="keys">${escapeHtml(t("keys"))}</p>
        <audio id="player" preload="metadata" src="/api/v1/sessions/${encodeURIComponent(id)}/audio/mix"></audio>
        <div class="dialogue" id="dialogue"></div>
        <div class="actions">
          <button class="action" id="again" type="button">${escapeHtml(t("transcribe"))}</button>
          <details class="menu">
            <summary>${escapeHtml(t("export"))}</summary>
            <div class="menu-items">
              ${["txt", "md", "srt", "vtt", "json"].map((format) => `<button type="button" data-format="${format}">${format}</button>`).join("")}
            </div>
          </details>
          <button class="action" id="compress" type="button">${escapeHtml(t("compress"))}</button>
          <button class="action danger" id="remove" type="button">${escapeHtml(t("delete"))}</button>
        </div>
        ${summaryText ? `<h2>${escapeHtml(t("summary"))}</h2><div class="summary" id="summary">${escapeHtml(summaryText)}</div>` : `<div id="summary-slot"></div>`}
        ${provider !== "off" ? `<button class="action" id="summarize" type="button">${escapeHtml(t("summarize"))}</button>` : ""}
      </div>
      <form class="stack" id="meta">
        <label class="field">${escapeHtml(t("title"))}
          <input id="title" name="title" value="${escapeHtml(session.title || "")}">
        </label>
        <label class="field">${escapeHtml(t("notes"))}
          <textarea id="notes" name="notes">${escapeHtml(session.notes || "")}</textarea>
        </label>
        <label class="field">${escapeHtml(t("tags"))}
          <input id="tags" name="tags" value="${escapeHtml(tags)}" autocomplete="off">
        </label>
        <p class="fine">${escapeHtml(t("tagsHint"))}</p>
        <p class="saved" id="saved" aria-live="polite"></p>
      </form>
    </article>
  `;

  const audio = must(outlet, "#player", HTMLAudioElement);
  const play = must(outlet, "#play", HTMLButtonElement);
  const time = must(outlet, "#time", HTMLElement);
  const speed = must(outlet, "#speed", HTMLSelectElement);
  const canvas = must(outlet, "#wave", HTMLCanvasElement);
  const dialogue = must(outlet, "#dialogue", HTMLElement);
  const mic = peaksOf(micPeaks);
  const system = peaksOf(systemPeaks);
  let active = -1;

  dialogue.innerHTML = turns.length
    ? turns.map((turn, index) => line(turn, index, t)).join("")
    : `<p class="empty">${escapeHtml(t("noTranscript"))}</p>`;

  const paint = () => drawWave(canvas, mic, system, progressOf(audio));
  paint();
  const onResize = () => paint();
  window.addEventListener("resize", onResize);

  play.addEventListener("click", () => {
    if (audio.paused) audio.play().catch((error) => ctx.report(error instanceof Error ? error.message : String(error)));
    else audio.pause();
  });
  const syncPlay = () => {
    play.textContent = audio.paused ? t("play") : t("pause");
  };
  audio.addEventListener("play", syncPlay);
  audio.addEventListener("pause", syncPlay);
  speed.addEventListener("change", () => {
    audio.playbackRate = Number(speed.value) || 1;
  });
  canvas.addEventListener("click", (event) => {
    const rect = canvas.getBoundingClientRect();
    const ratio = rect.width ? (event.clientX - rect.left) / rect.width : 0;
    const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
    audio.currentTime = Math.max(0, Math.min(duration || 0, ratio * (duration || 0)));
    paint();
    follow(false);
  });

  const onTime = () => {
    const duration = Number.isFinite(audio.duration) ? audio.duration : 0;
    time.textContent = `${clock(audio.currentTime)} / ${clock(duration)}`;
    paint();
    follow(true);
  };
  audio.addEventListener("timeupdate", onTime);
  audio.addEventListener("loadedmetadata", onTime);

  // Deep link from the graph page: #/session/<id>?t=<seconds>
  const startAt = Number(new URLSearchParams(location.hash.split("?")[1] || "").get("t"));
  if (Number.isFinite(startAt) && startAt > 0) {
    const jump = () => {
      audio.currentTime = startAt;
      paint();
      const index = activeIndex(turns, startAt);
      follow(false);
      if (index >= 0) dialogue.querySelectorAll(".line")[index]?.scrollIntoView({ block: "center" });
    };
    if (audio.readyState >= 1) jump();
    else audio.addEventListener("loadedmetadata", jump, { once: true });
  }

  dialogue.addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target.closest("[data-start]") : null;
    if (!(target instanceof HTMLElement)) return;
    audio.currentTime = Number(target.dataset.start) || 0;
    paint();
    follow(false);
  });

  function follow(scroll) {
    const index = activeIndex(turns, audio.currentTime);
    if (index === active) return;
    active = index;
    dialogue.querySelectorAll(".line").forEach((node, lineIndex) => {
      node.classList.toggle("active", lineIndex === index);
      if (lineIndex === index) node.setAttribute("aria-current", "true");
      else node.removeAttribute("aria-current");
    });
    if (scroll && index >= 0) {
      dialogue.querySelectorAll(".line")[index]?.scrollIntoView({ block: "nearest" });
    }
  }

  const offJob = ctx.events.on("job", (data) => {
    if (data.session_id === id && data.status === "done") location.reload();
  });

  must(outlet, "#again", HTMLButtonElement).addEventListener("click", async () => {
    ctx.report("");
    try {
      const job = await post(`/sessions/${encodeURIComponent(id)}/transcribe`, {});
      if (job && typeof job === "object") ctx.noteJob(/** @type {Record<string, unknown>} */ (job));
    } catch (error) {
      ctx.report(error instanceof Error ? error.message : String(error));
    }
  });

  outlet.querySelectorAll("[data-format]").forEach((button) => {
    button.addEventListener("click", () => {
      const format = button.getAttribute("data-format") || "txt";
      download(id, format).catch((error) => ctx.report(error instanceof Error ? error.message : String(error)));
    });
  });

  must(outlet, "#compress", HTMLButtonElement).addEventListener("click", async () => {
    const button = must(outlet, "#compress", HTMLButtonElement);
    button.disabled = true;
    ctx.report("");
    try {
      await post(`/sessions/${encodeURIComponent(id)}/compress`, {});
      location.reload();
    } catch (error) {
      button.disabled = false;
      ctx.report(error instanceof Error ? error.message : String(error));
    }
  });

  must(outlet, "#remove", HTMLButtonElement).addEventListener("click", async () => {
    if (!window.confirm(t("confirmDelete"))) return;
    try {
      await del(`/sessions/${encodeURIComponent(id)}`);
      location.hash = "#/library";
    } catch (error) {
      ctx.report(error instanceof Error ? error.message : String(error));
    }
  });

  const summarize = outlet.querySelector("#summarize");
  if (summarize instanceof HTMLButtonElement) {
    summarize.addEventListener("click", async () => {
      summarize.disabled = true;
      ctx.report("");
      try {
        const result = await post(`/sessions/${encodeURIComponent(id)}/summarize`, {});
        const text = result && typeof result === "object" ? String(result.text || "") : "";
        let slot = outlet.querySelector("#summary");
        if (!(slot instanceof HTMLElement)) {
          slot = document.createElement("div");
          slot.id = "summary";
          slot.className = "summary";
          summarize.before(slot);
        }
        slot.textContent = text;
      } catch (error) {
        ctx.report(error instanceof Error ? error.message : String(error));
      } finally {
        summarize.disabled = false;
      }
    });
  }

  const title = must(outlet, "#title", HTMLInputElement);
  const notes = must(outlet, "#notes", HTMLTextAreaElement);
  const tagInput = must(outlet, "#tags", HTMLInputElement);
  const saved = must(outlet, "#saved", HTMLElement);
  let saveTimer = 0;
  const save = () => {
    window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(async () => {
      try {
        await patch(`/sessions/${encodeURIComponent(id)}`, {
          title: title.value,
          notes: notes.value,
          tags: tagInput.value.split(",").map((part) => part.trim()).filter(Boolean),
        });
        saved.textContent = t("saved");
      } catch (error) {
        ctx.report(error instanceof Error ? error.message : String(error));
      }
    }, 350);
  };
  for (const field of [title, notes, tagInput]) {
    field.addEventListener("change", save);
    field.addEventListener("blur", save);
  }

  return () => {
    offJob();
    window.removeEventListener("resize", onResize);
    window.clearTimeout(saveTimer);
    audio.pause();
  };
}

/** @param {string} id @param {string} format */
async function download(id, format) {
  const response = await fetch(`/api/v1/sessions/${encodeURIComponent(id)}/export?format=${encodeURIComponent(format)}`);
  if (!response.ok) {
    let detail = `Export failed (${response.status})`;
    try {
      const body = await response.json();
      if (body && typeof body.detail === "string") detail = body.detail;
    } catch {
      /* the body was not JSON */
    }
    throw new Error(detail);
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${id}.${format}`;
  link.click();
  URL.revokeObjectURL(url);
}

/**
 * @param {{ speaker?: string, start?: number, text?: string }} turn
 * @param {number} index
 * @param {(key: string) => string} t
 */
function line(turn, index, t) {
  const speaker = turn.speaker === "them" ? "them" : "me";
  const who = speaker === "me" ? t("me") : t("them");
  return `
    <button class="line ${speaker}" type="button" data-start="${Number(turn.start) || 0}" data-index="${index}">
      <span class="who">${escapeHtml(who)}</span>
      <span class="when">${escapeHtml(clock(Number(turn.start) || 0))}</span>
      <span class="text">${escapeHtml(turn.text || "")}</span>
    </button>
  `;
}

/** @param {unknown} transcript */
function dialogueOf(transcript) {
  if (!transcript || typeof transcript !== "object" || !("dialogue" in transcript)) return [];
  const value = /** @type {{ dialogue?: unknown }} */ (transcript).dialogue;
  if (!Array.isArray(value)) return [];
  return value.filter((item) => item && typeof item === "object");
}

/** @param {unknown} payload */
function peaksOf(payload) {
  if (!payload || typeof payload !== "object" || !("peaks" in payload)) return [];
  const peaks = /** @type {{ peaks?: unknown }} */ (payload).peaks;
  if (!Array.isArray(peaks)) return [];
  return peaks
    .map((pair) => (Array.isArray(pair) ? [Number(pair[0]) || 0, Number(pair[1]) || 0] : [0, 0]));
}

/** @param {HTMLAudioElement} audio */
function progressOf(audio) {
  if (!Number.isFinite(audio.duration) || audio.duration <= 0) return 0;
  return audio.currentTime / audio.duration;
}

/**
 * @param {{ speaker?: string, start?: number }[]} turns
 * @param {number} time
 */
function activeIndex(turns, time) {
  let index = -1;
  for (let i = 0; i < turns.length; i += 1) {
    if ((Number(turns[i].start) || 0) <= time + 0.05) index = i;
  }
  return index;
}

/**
 * @param {HTMLCanvasElement} canvas
 * @param {number[][]} mic
 * @param {number[][]} system
 * @param {number} progress
 */
function drawWave(canvas, mic, system, progress) {
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(1, canvas.clientWidth);
  const height = Math.max(1, canvas.clientHeight);
  canvas.width = Math.floor(width * ratio);
  canvas.height = Math.floor(height * ratio);
  const context = canvas.getContext("2d");
  if (!context) return;
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  const styles = getComputedStyle(document.documentElement);
  stroke(context, system, styles.getPropertyValue("--them").trim() || "#0c7f78", width, height, 1);
  stroke(context, mic, styles.getPropertyValue("--me").trim() || "#d85a24", width, height, 0);
  if (progress > 0) {
    context.fillStyle = styles.getPropertyValue("--ink").trim() || "#172228";
    context.fillRect(progress * width, 0, 1.5, height);
  }
}

/**
 * @param {CanvasRenderingContext2D} context
 * @param {number[][]} peaks
 * @param {string} color
 * @param {number} width
 * @param {number} height
 * @param {number} lane
 */
function stroke(context, peaks, color, width, height, lane) {
  if (!peaks.length) return;
  context.beginPath();
  const band = height / 2;
  const mid = (lane === 0 ? band : band * 3) / 2;
  const span = band / 2 - 4;
  for (let index = 0; index < peaks.length; index += 1) {
    const x = ((index + 0.5) / peaks.length) * width;
    const min = peaks[index][0];
    const max = peaks[index][1];
    context.moveTo(x, mid - max * span);
    context.lineTo(x, mid - min * span);
  }
  context.strokeStyle = color;
  context.lineWidth = Math.max(1, (width / peaks.length) * 0.72);
  context.stroke();
}

/** @param {number} seconds */
function clock(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return `${minutes}:${String(rest).padStart(2, "0")}`;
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
