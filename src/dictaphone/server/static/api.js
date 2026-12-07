/** Same-origin calls to /api/v1. Loopback binds do not send a token. */

export class ApiError extends Error {
  /**
   * @param {string} message
   * @param {number} status
   */
  constructor(message, status) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/**
 * @param {string} path
 * @param {{ method?: string, body?: unknown, headers?: HeadersInit }} [options]
 */
export async function request(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (!headers.has("Accept")) headers.set("Accept", "application/json");
  let body = options.body;
  if (body !== undefined && typeof body !== "string" && !(body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(body);
  }
  const response = await fetch(`/api/v1${path}`, {
    method: options.method || "GET",
    headers,
    body: /** @type {BodyInit | undefined} */ (body),
  });
  if (response.status === 204) return null;
  const type = response.headers.get("content-type") || "";
  const isJson = type.includes("json");
  const payload = isJson ? await response.json().catch(() => null) : await response.text();
  if (!response.ok) {
    throw new ApiError(messageFrom(payload, response.status), response.status);
  }
  return payload;
}

/** @param {string} path */
export const get = (path) => request(path);

/**
 * @param {string} path
 * @param {unknown} [body]
 */
export const post = (path, body = {}) => request(path, { method: "POST", body });

/**
 * @param {string} path
 * @param {unknown} body
 */
export const put = (path, body) => request(path, { method: "PUT", body });

/**
 * @param {string} path
 * @param {unknown} body
 */
export const patch = (path, body) => request(path, { method: "PATCH", body });

/** @param {string} path */
export const del = (path) => request(path, { method: "DELETE" });

/** @param {unknown} value */
export function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/**
 * @param {unknown} payload
 * @param {number} status
 */
function messageFrom(payload, status) {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = /** @type {{ detail?: unknown }} */ (payload).detail;
    if (typeof detail === "string" && detail) return detail;
    if (Array.isArray(detail)) {
      const text = detail
        .map((item) => {
          if (item && typeof item === "object" && "msg" in item) {
            return String(/** @type {{ msg: unknown }} */ (item).msg);
          }
          return "";
        })
        .filter(Boolean)
        .join("; ");
      if (text) return text;
    }
  }
  if (typeof payload === "string" && payload.trim()) return payload.trim().slice(0, 300);
  return `Request failed (${status})`;
}
