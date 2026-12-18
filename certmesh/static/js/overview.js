import { html, useState } from "../vendor/preact-htm.js";
import { Empty, Failed, STATUS, ago, call, num, plural, useAction, usePoll } from "./core.js";
import { Horizon } from "./horizon.js";

const ORDER = ["expired", "critical", "expiring", "valid", "invalid"];

export function Overview({ openCertificate, openNode }) {
  const overview = usePoll("/overview", 3000);
  const horizon = usePoll("/horizon", 6000);
  const [focus, setFocus] = useState(null);
  const certs = overview.data?.certificates;
  const urgent = certs ? certs.expired + certs.critical + certs.invalid : 0;

  return html`
    <section class="hero">
      <div class="wrap">
        <h1>${!certs ? "Loading certificates" : certs.total === 0 ? "No certificates yet"
          : urgent ? `${num(urgent)} certificates need attention` : "Every certificate is in good shape"}</h1>
        <p class="lede">${certs && `Watching ${num(certs.total)} certificates on ${plural(overview.data.nodes.online + overview.data.nodes.offline + overview.data.nodes.unknown, "edge node")}. ${num(overview.data.renewing)} close to expiry will renew on their own.`}</p>
        ${overview.error && !certs && html`<${Failed} error=${overview.error} retry=${overview.reload} />`}
        <div class="legend" role="group" aria-label="Highlight by status">
          ${certs && ORDER.map((s) => html`<button key=${s} class="key" aria-pressed=${focus === s}
              onClick=${() => setFocus(focus === s ? null : s)}>
            <i class="mark s-${s}"></i>${STATUS[s]}<b>${num(certs[s])}</b>
          </button>`)}
          ${focus && html`<a class="key-link" href="#/certificates?status=${focus}">Open as a list</a>`}
        </div>
        <${Horizon} data=${horizon.data} focus=${focus} onOpen=${openCertificate} />
      </div>
    </section>
    <div class="wrap columns">
      <${Attention} total=${overview.data?.alerts.unacknowledged} openCertificate=${openCertificate}
        refresh=${overview.reload} />
      <div class="stack">
        <${Fleet} sync=${overview.data?.sync} openNode=${openNode} />
        <${Throughput} data=${overview.data} />
      </div>
      <${Activity} />
    </div>`;
}

function Attention({ total, openCertificate, refresh }) {
  const alerts = usePoll("/alerts?limit=7", 5000);
  const [busy, run] = useAction();
  const dismiss = (a) => run(async () => {
    await call(`/alerts/${a.id}/acknowledge`, { method: "POST" });
    alerts.reload();
    refresh();
  }, `${a.hostname} marked as seen`);
  return html`<section class="panel">
    <header><h2>Needs attention</h2>${total > 0 && html`<span class="count">${num(total)} open</span>`}</header>
    ${alerts.error && !alerts.data && html`<${Failed} error=${alerts.error} retry=${alerts.reload} />`}
    ${alerts.data?.length === 0 && html`<${Empty} title="Nothing needs attention">Expiring, expired and invalid certificates show up here.<//>`}
    <ul class="alerts">
      ${alerts.data?.map((a) => html`<li key=${a.id}>
        <i class="mark s-${a.status}"></i>
        <button class="alert-main" onClick=${() => openCertificate(a.certificate_id)}>
          <strong>${a.hostname}</strong><span>${a.message}. Owned by ${a.owner}.</span>
        </button>
        <button class="button quiet" disabled=${busy} onClick=${() => dismiss(a)}
          aria-label=${`Mark ${a.hostname} as seen`}>Mark seen</button>
      </li>`)}
    </ul>
  </section>`;
}

export function nodeState(n) {
  if (n.health === "offline") return "offline";
  if (Number(n.failed)) return "failed";
  return Number(n.synced) === Number(n.configs) ? "synced" : "pending";
}
export const NODE_STATE = { synced: "In sync", pending: "Updating", failed: "Sync failed", offline: "Offline" };

function Fleet({ sync, openNode }) {
  const nodes = usePoll("/nodes", 4000);
  const regions = Object.entries(Object.groupBy ? Object.groupBy(nodes.data ?? [], (n) => n.region)
    : (nodes.data ?? []).reduce((all, n) => ((all[n.region] ??= []).push(n), all), {}));
  const total = sync ? sync.synced + sync.pending + sync.failed : 0;
  return html`<section class="panel">
    <header><h2>Edge fleet</h2>${total > 0 && html`<span class="count">${num(sync.synced)} of ${num(total)} configurations in sync</span>`}</header>
    <div class="fleet">
      ${regions.map(([region, members]) => html`<div class="fleet-row" key=${region}>
        <span>${region}</span>
        <div>${members.map((n) => html`<button key=${n.id} class="cell n-${nodeState(n)}"
          title=${`${n.id}: ${NODE_STATE[nodeState(n)].toLowerCase()}`}
          aria-label=${`${n.id}, ${NODE_STATE[nodeState(n)]}`} onClick=${() => openNode(n.id)}></button>`)}</div>
      </div>`)}
    </div>
    <div class="cell-key">${Object.entries(NODE_STATE).map(([k, label]) =>
      html`<span><i class="cell n-${k}"></i>${label}</span>`)}</div>
  </section>`;
}

function Throughput({ data }) {
  const rows = usePoll("/throughput", 6000).data;
  const [at, setAt] = useState(null);
  const total = (r) => r.validated + r.renewed + r.synced;
  const peak = Math.max(1, ...(rows ?? []).map(total));
  const scale = 10 ** Math.floor(Math.log10(peak));
  const top = [1, 2, 5, 10].map((m) => m * scale).find((v) => v >= peak);
  const shown = at != null && rows?.[at];
  const time = (r) => new Date(r.minute).toLocaleTimeString("en", { hour: "2-digit", minute: "2-digit", hour12: false });
  const cache = data?.cache;
  const reads = cache ? cache.hits + cache.misses : 0;
  return html`<section class="panel">
    <header><h2>Jobs finished per minute</h2><span class="count">${
      !data ? "" : !cache.up ? "Cache unavailable, reading from the database"
      : reads ? `${Math.round((cache.hits / reads) * 100)}% of reads served from cache` : ""}</span></header>
    <div class="chart" onPointerLeave=${() => setAt(null)}>
      <span class="grid-label" style="top:0">${num(top)}</span><span class="grid-label" style="top:50%">${num(top / 2)}</span>
      <div class="bars" role="img" aria-label=${rows ? `${num(rows.reduce((s, r) => s + total(r), 0))} jobs finished in the last hour` : "Loading"}>
        ${rows?.map((r, i) => html`<div class="slot" key=${r.minute} onPointerEnter=${() => setAt(i)}>
          <div class="bar" style=${{ height: total(r) ? `max(2px, ${(total(r) / top) * 100}%)` : 0 }}></div></div>`)}
      </div>
      ${shown && html`<div class="tip" style=${{ left: `clamp(90px, ${((at + 0.5) / rows.length) * 100}%, calc(100% - 90px))`, top: "-6px" }}>
        <strong>${time(shown)}</strong>
        <span>${num(shown.validated)} checked</span><span>${num(shown.renewed)} renewed</span>
        <span>${num(shown.synced)} synced</span><span>${plural(shown.retries, "retry", "retries")}</span>
      </div>`}
    </div>
    <div class="chart-axis"><span>1 hour ago</span><span>Now</span></div>
  </section>`;
}

function Activity() {
  const { data } = usePoll("/events?limit=8", 4000);
  return html`<section class="panel wide">
    <header><h2>Recent activity</h2></header>
    ${data?.length === 0 && html`<${Empty} title="No activity yet">Renewals, status changes and rollouts are recorded here.<//>`}
    <ul class="activity">${data?.map((e) => html`<li key=${e.id}>
      <time datetime=${e.created_at}>${ago(e.created_at)}</time><strong>${e.subject}</strong><span>${e.message}</span>
    </li>`)}</ul>
  </section>`;
}
