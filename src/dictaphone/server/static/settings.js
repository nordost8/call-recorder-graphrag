import { escapeHtml, get, put } from "./api.js";

/**
 * @param {HTMLElement} outlet
 * @param {{ i18n: { t: (key: string) => string }, report: (message: string) => void }} ctx
 */
export async function renderSettings(outlet, ctx) {
  const t = ctx.i18n.t;
  const [settings, info] = await Promise.all([get("/settings"), get("/info")]);
  const transcription = objectOf(settings, "transcription");
  const audio = objectOf(settings, "audio");
  const dialogue = objectOf(settings, "dialogue");
  const webhooks = objectOf(settings, "webhooks");
  const summary = objectOf(settings, "summary");
  const modelSource = info && typeof info === "object" && Array.isArray(info.models) ? info.models : ["auto", "tiny", "small", "medium", "large-v3", "large-v3-turbo"];
  const models = modelSource.map(String);
  const urls = Array.isArray(webhooks.urls) ? webhooks.urls.map(String).join("\n") : "";

  outlet.innerHTML = `
    <form id="settings" class="stack">
      <fieldset>
        <legend>${escapeHtml(t("sectionTranscription"))}</legend>
        <div class="stack">
          ${selectField("model", t("model"), models, String(transcription.model || "auto"))}
          ${selectField("device", t("device"), ["auto", "cpu", "cuda"], String(transcription.device || "auto"))}
          ${selectField("compute_type", t("compute"), ["auto", "int8", "int8_float16", "float16", "float32"], String(transcription.compute_type || "auto"))}
          ${numberField("beam_size", t("beam"), transcription.beam_size ?? 5, 1, 10, 1)}
          ${checkField("vad_filter", t("vad"), Boolean(transcription.vad_filter))}
          ${numberField("vad_min_silence_ms", t("vadSilence"), transcription.vad_min_silence_ms ?? 500, 0, 5000, 50)}
          ${checkField("word_timestamps", t("words"), Boolean(transcription.word_timestamps))}
          ${textArea("initial_prompt", t("prompt"), String(transcription.initial_prompt || ""))}
          ${langField("language_mic", t("langMic"), String(transcription.language_mic || "uk"))}
          ${langField("language_system", t("langSystem"), String(transcription.language_system || "auto"))}
          <datalist id="langs"><option value="auto"><option value="uk"><option value="en"><option value="ru"><option value="pl"><option value="de"></datalist>
          <p class="fine">${escapeHtml(t("langHint"))}</p>
          ${checkField("auto_transcribe", t("autoTranscribe"), Boolean(transcription.auto_transcribe))}
        </div>
      </fieldset>
      <fieldset>
        <legend>${escapeHtml(t("sectionAudio"))}</legend>
        <div class="stack">
          ${checkField("auto_compress", t("autoCompress"), Boolean(audio.auto_compress))}
          ${checkField("keep_wav", t("keepWav"), Boolean(audio.keep_wav))}
          ${textField("opus_bitrate", t("bitrate"), String(audio.opus_bitrate || "32k"))}
          ${numberField("auto_stop_silence_min", t("autoStop"), audio.auto_stop_silence_min ?? 15, 0, 600, 1)}
        </div>
      </fieldset>
      <fieldset>
        <legend>${escapeHtml(t("sectionDialogue"))}</legend>
        <div class="stack">
          ${numberField("merge_gap_s", t("gap"), dialogue.merge_gap_s ?? 0.8, 0, 10, 0.1)}
          ${checkField("drop_mic_bleed", t("dropBleed"), dialogue.drop_mic_bleed !== false)}
          <p class="fine">${escapeHtml(t("dropBleedHint"))}</p>
        </div>
      </fieldset>
      <fieldset>
        <legend>${escapeHtml(t("sectionWebhooks"))}</legend>
        <div class="stack">
          ${textArea("webhook_urls", t("webhookUrls"), urls)}
          <p class="fine">${escapeHtml(t("webhookHint"))}</p>
          ${secretField("webhook_secret", t("webhookSecret"), String(webhooks.secret || ""))}
        </div>
      </fieldset>
      <fieldset>
        <legend>${escapeHtml(t("sectionSummary"))}</legend>
        <div class="stack">
          ${selectField("summary_provider", t("summaryProvider"), [
            ["off", t("providerOff")],
            ["ollama", "Ollama"],
            ["anthropic", "Anthropic"],
          ], String(summary.provider || "off"))}
          ${textField("summary_model", t("summaryModel"), String(summary.model || ""))}
          ${checkField("summary_graph", t("summaryGraph"), summary.graph !== false)}
          ${textArea("summary_prompt", t("summaryPrompt"), String(summary.prompt || ""))}
          <p class="fine">${escapeHtml(t("summaryPromptHint"))}</p>
        </div>
      </fieldset>
      <div class="save-row">
        <button class="play" type="submit">${escapeHtml(t("save"))}</button>
        <p class="saved" id="saved" aria-live="polite"></p>
      </div>
    </form>
  `;

  const form = outlet.querySelector("#settings");
  if (!(form instanceof HTMLFormElement)) return () => {};
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    ctx.report("");
    const data = new FormData(form);
    const body = {
      transcription: {
        model: String(data.get("model") || ""),
        device: String(data.get("device") || ""),
        compute_type: String(data.get("compute_type") || ""),
        beam_size: Number(data.get("beam_size") || 5),
        vad_filter: data.get("vad_filter") === "on",
        vad_min_silence_ms: Number(data.get("vad_min_silence_ms") || 0),
        word_timestamps: data.get("word_timestamps") === "on",
        initial_prompt: String(data.get("initial_prompt") || ""),
        language_mic: String(data.get("language_mic") || "auto"),
        language_system: String(data.get("language_system") || "auto"),
        auto_transcribe: data.get("auto_transcribe") === "on",
      },
      audio: {
        auto_compress: data.get("auto_compress") === "on",
        keep_wav: data.get("keep_wav") === "on",
        opus_bitrate: String(data.get("opus_bitrate") || "32k"),
        auto_stop_silence_min: Math.round(Number(data.get("auto_stop_silence_min") ?? 15)),
      },
      dialogue: {
        merge_gap_s: Number(data.get("merge_gap_s") || 0.8),
        drop_mic_bleed: data.get("drop_mic_bleed") === "on",
      },
      webhooks: {
        urls: String(data.get("webhook_urls") || "")
          .split("\n")
          .map((line) => line.trim())
          .filter(Boolean),
        secret: String(data.get("webhook_secret") || ""),
      },
      summary: {
        provider: String(data.get("summary_provider") || "off"),
        model: String(data.get("summary_model") || ""),
        prompt: String(data.get("summary_prompt") || ""),
        graph: data.get("summary_graph") === "on",
      },
    };
    try {
      await put("/settings", body);
      const saved = outlet.querySelector("#saved");
      if (saved) saved.textContent = t("saved");
    } catch (error) {
      ctx.report(error instanceof Error ? error.message : String(error));
    }
  });
  return () => {};
}

/** @param {unknown} payload @param {string} key */
function objectOf(payload, key) {
  if (!payload || typeof payload !== "object") return {};
  const value = /** @type {Record<string, unknown>} */ (payload)[key];
  return value && typeof value === "object" ? /** @type {Record<string, unknown>} */ (value) : {};
}

/**
 * @param {string} name
 * @param {string} label
 * @param {Array<string | [string, string]>} options
 * @param {string} current
 */
function selectField(name, label, options, current) {
  const items = options
    .map((option) => {
      const value = Array.isArray(option) ? option[0] : option;
      const text = Array.isArray(option) ? option[1] : option;
      const selected = value === current ? " selected" : "";
      return `<option value="${escapeHtml(value)}"${selected}>${escapeHtml(text)}</option>`;
    })
    .join("");
  return `<label class="field">${escapeHtml(label)}<select name="${escapeHtml(name)}">${items}</select></label>`;
}

/**
 * @param {string} name
 * @param {string} label
 * @param {unknown} value
 * @param {number} min
 * @param {number} max
 * @param {number} step
 */
function numberField(name, label, value, min, max, step) {
  return `<label class="field">${escapeHtml(label)}<input name="${escapeHtml(name)}" type="number" min="${min}" max="${max}" step="${step}" value="${escapeHtml(value)}"></label>`;
}

/** @param {string} name @param {string} label @param {string} value */
function textField(name, label, value) {
  return `<label class="field">${escapeHtml(label)}<input name="${escapeHtml(name)}" type="text" value="${escapeHtml(value)}"></label>`;
}

/** @param {string} name @param {string} label @param {string} value */
function secretField(name, label, value) {
  return `<label class="field">${escapeHtml(label)}<input name="${escapeHtml(name)}" type="password" value="${escapeHtml(value)}" autocomplete="off"></label>`;
}

/** @param {string} name @param {string} label @param {string} value */
function textArea(name, label, value) {
  return `<label class="field">${escapeHtml(label)}<textarea name="${escapeHtml(name)}">${escapeHtml(value)}</textarea></label>`;
}

/** @param {string} name @param {string} label @param {boolean} checked */
function checkField(name, label, checked) {
  return `<label class="field check"><input name="${escapeHtml(name)}" type="checkbox"${checked ? " checked" : ""}> ${escapeHtml(label)}</label>`;
}

/** @param {string} name @param {string} label @param {string} value */
function langField(name, label, value) {
  return `<label class="field">${escapeHtml(label)}<input name="${escapeHtml(name)}" type="text" list="langs" value="${escapeHtml(value)}" autocomplete="off"></label>`;
}
