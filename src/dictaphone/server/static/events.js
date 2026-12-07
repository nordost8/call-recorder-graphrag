/** One EventSource for levels, jobs, and session changes. */

export function openEvents() {
  const source = new EventSource("/api/v1/events");
  /** @type {Map<string, { fns: Set<(data: Record<string, unknown>) => void>, bound: boolean }>} */
  const handlers = new Map();

  /**
   * @param {string} type
   * @param {(data: Record<string, unknown>) => void} fn
   */
  function on(type, fn) {
    let bucket = handlers.get(type);
    if (!bucket) {
      bucket = { fns: new Set(), bound: false };
      handlers.set(type, bucket);
    }
    if (!bucket.bound) {
      bucket.bound = true;
      source.addEventListener(type, (event) => {
        /** @type {Record<string, unknown>} */
        let data = {};
        try {
          const parsed = JSON.parse(/** @type {MessageEvent} */ (event).data);
          if (parsed && typeof parsed === "object") data = parsed;
        } catch {
          data = {};
        }
        const current = handlers.get(type);
        if (!current) return;
        for (const handler of current.fns) handler(data);
      });
    }
    bucket.fns.add(fn);
    return () => bucket.fns.delete(fn);
  }

  return { on, source };
}
