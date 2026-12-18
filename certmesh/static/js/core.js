import { html, useCallback, useEffect, useRef, useState } from "../vendor/preact-htm.js";

export const STATUS = {
  valid: "Valid",
  expiring: "Expiring",
  critical: "This week",
  expired: "Expired",
  invalid: "Invalid",
  pending: "Not checked",
};

export const JOB_KIND = {
  "cert.validate": "Check certificate",
  "cert.renew": "Renew certificate",
  "config.sync": "Sync configuration",
};

// Access key ------------------------------------------------------------------

let accessKey = "";
try { accessKey = sessionStorage.getItem("certmesh-key") || ""; } catch { /* storage blocked */ }

export function setAccessKey(value) {
  accessKey = value;
  try { sessionStorage.setItem("certmesh-key", value); } catch { /* keep it in memory */ }
}

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

function explain(detail) {
  if (Array.isArray(detail)) {
    const { loc = [], msg = "" } = detail[0] ?? {};
    const field = String(loc.at(-1) ?? "").replaceAll("_", " ");
    return `${field ? field[0].toUpperCase() + field.slice(1) + ": " : ""}${msg.replace(/^Value error, /, "")}`;
  }
  return detail;
}

export async function call(path, { method = "GET", body } = {}) {
  let response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: {
        ...(accessKey && { "X-API-Key": accessKey }),
        ...(body && { "Content-Type": "application/json" }),
      },
      body: body && JSON.stringify(body),
    });
  } catch {
    throw new ApiError("Can't reach the CertMesh server", 0);
  }
  if (response.status === 401) window.dispatchEvent(new Event("certmesh:locked"));
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new ApiError(explain(data.detail) || `The server answered ${response.status}`, response.status);
  }
  return response.status === 204 ? null : response.json();
}

/** Load `path` now and every `every` ms while the tab is visible. Pass null to skip. */
export function usePoll(path, every = 4000) {
  const [state, setState] = useState({ path: null, data: null, error: null });
  const latest = useRef(0);
  const load = useCallback(async () => {
    if (!path) return;
    const turn = ++latest.current;
    try {
      const data = await call(path);
      if (turn === latest.current) setState({ path, data, error: null });
    } catch (error) {
      if (turn === latest.current) {
        setState((old) => ({ path, data: old.path === path ? old.data : null, error }));
      }
    }
  }, [path]);
  useEffect(() => {
    load();
    const timer = setInterval(() => document.hidden || load(), every);
    return () => { latest.current++; clearInterval(timer); };
  }, [load, every]);
  return { data: state.data, error: state.error, stale: state.path !== path, reload: load };
}

// Toasts ----------------------------------------------------------------------

let toastId = 0;
const toastListeners = new Set();
export function toast(message, tone = "ok") {
  const item = { id: ++toastId, message, tone };
  toastListeners.forEach((fn) => fn(item));
}

export function Toasts() {
  const [items, setItems] = useState([]);
  useEffect(() => {
    const add = (item) => {
      setItems((all) => [...all.slice(-2), item]);
      setTimeout(() => setItems((all) => all.filter((i) => i !== item)), item.tone === "bad" ? 8000 : 4000);
    };
    toastListeners.add(add);
    return () => toastListeners.delete(add);
  }, []);
  // A popover sits in the top layer, so messages stay visible over an open dialog.
  const box = useRef();
  useEffect(() => {
    const el = box.current;
    if (!el?.showPopover) return;
    if (el.matches(":popover-open")) el.hidePopover();
    if (items.length) el.showPopover();
  }, [items]);
  return html`<div class="toasts" popover="manual" ref=${box} role="status" aria-live="polite">
    ${items.map((i) => html`<div key=${i.id} class="toast ${i.tone}">${i.message}</div>`)}
  </div>`;
}

/** Wrap a server action: tracks whether it is running and reports the outcome. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const run = async (action, done) => {
    setBusy(true);
    try {
      const result = await action();
      const message = typeof done === "function" ? done(result) : done;
      if (message) toast(message);
      return result ?? true;
    } catch (error) {
      toast(error.message, "bad");
      return undefined;
    } finally {
      setBusy(false);
    }
  };
  return [busy, run];
}

// Formatting ------------------------------------------------------------------

const DAY = 86_400_000;
export const num = (n) => Number(n ?? 0).toLocaleString("en");
export const plural = (n, one, many = one + "s") => `${num(n)} ${Number(n) === 1 ? one : many}`;
export const date = (v) =>
  new Date(v).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
export const daysLeft = (v) => (new Date(v) - Date.now()) / DAY;

export function lifetime(days) {
  const n = Math.floor(Math.abs(days));
  if (n === 0) return days < 0 ? "Expired today" : "Less than a day";
  return days < 0 ? `${plural(n, "day")} ago` : plural(n, "day");
}

export function ago(v) {
  if (!v) return "Never";
  const s = Math.max(0, (Date.now() - new Date(v)) / 1000);
  if (s < 10) return "Just now";
  if (s < 60) return `${Math.floor(s)} sec ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} hr ago`;
  return `${plural(Math.floor(s / 86400), "day")} ago`;
}

// Shared pieces ---------------------------------------------------------------

export const Status = ({ value }) =>
  html`<span class="status"><i class="mark s-${value}"></i>${STATUS[value]}</span>`;

export const Failed = ({ error, retry }) => html`<div class="notice">
  <p>${error.message}.</p><button class="button" onClick=${retry}>Try again</button>
</div>`;

export const Empty = ({ title, children }) =>
  html`<div class="empty"><strong>${title}</strong><p>${children}</p></div>`;

/** Modal dialog. `side` docks it to the right edge as a drawer. */
export function Dialog({ label, side = false, onClose, children }) {
  const ref = useRef();
  useEffect(() => {
    const opener = document.activeElement;
    ref.current.showModal();
    return () => opener?.focus?.({ preventScroll: true });
  }, []);
  const press = useRef(false);
  return html`<dialog ref=${ref} class=${side ? "drawer" : "modal"} aria-label=${label}
      onCancel=${(e) => { e.preventDefault(); onClose(); }}
      onPointerDown=${(e) => { press.current = e.target === ref.current; }}
      onClick=${(e) => { if (press.current && e.target === ref.current) onClose(); }}>
    <div class="dialog-body">
      <button class="close" aria-label="Close" onClick=${onClose}>
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 3l10 10M13 3L3 13" /></svg>
      </button>
      ${children}
    </div>
  </dialog>`;
}

export function Switch({ checked, onChange, disabled, children }) {
  return html`<label class="switch">
    <input type="checkbox" role="switch" checked=${checked} disabled=${disabled}
      onChange=${(e) => onChange(e.target.checked)} />
    <span class="track"></span><span>${children}</span>
  </label>`;
}
