import { html, useState } from "../vendor/preact-htm.js";
import { Dialog, Empty, Failed, JOB_KIND, ago, call, num, plural, useAction, usePoll } from "./core.js";
import { NODE_STATE, nodeState } from "./overview.js";

export function Nodes({ openNode }) {
  const { data, error, reload } = usePoll("/nodes", 2500);
  const regions = (data ?? []).reduce((all, n) => ((all[n.region] ??= []).push(n), all), {});
  const online = (data ?? []).filter((n) => n.health === "online").length;
  return html`
    <div class="page-head"><div class="wrap"><h1>Edge nodes</h1>
      <p class="head-note">${data && `${num(online)} of ${num(data.length)} online`}</p></div></div>
    <div class="wrap page">
      ${error && !data && html`<${Failed} error=${error} retry=${reload} />`}
      ${data?.length === 0 && html`<${Empty} title="No edge nodes yet">Run "python -m certmesh seed" to create a simulated fleet.<//>`}
      ${Object.entries(regions).map(([region, nodes]) => html`<section class="region" key=${region}>
        <h2>${region}<span class="count">${num(nodes.filter((n) => nodeState(n) === "synced").length)} of ${num(nodes.length)} in sync</span></h2>
        <div class="node-grid">${nodes.map((n) => { const state = nodeState(n); return html`<button key=${n.id} class="node ${state}" onClick=${() => openNode(n.id)}>
          <i class="cell n-${state}"></i><strong>${n.id.replace(`${region}-`, "")}</strong><span>${NODE_STATE[state]}${n.mode === "flaky" ? ", unreliable" : ""}</span></button>`; })}</div>
      </section>`)}
    </div>`;
}

const MODES = { healthy: "Healthy", flaky: "Unreliable", offline: "Offline" };

export function NodeDrawer({ id, onClose }) {
  const { data: n, error, reload } = usePoll(`/nodes/${id}`, 1500);
  const [busy, run] = useAction();
  if (!n) return html`<${Dialog} side label="Edge node" onClose=${onClose}>${error ? html`<${Failed} error=${error} retry=${reload} />` : html`<p class="muted">Loading node</p>`}<//>`;
  return html`<${Dialog} side label=${`Edge node ${id}`} onClose=${onClose}>
    <h2>${id}</h2>
    <p class="muted">${n.health === "online" ? `Online, seen ${ago(n.last_seen_at).toLowerCase()}` : n.health === "offline" ? `Offline. ${n.last_error ?? ""}` : "Not contacted yet"}</p>
    <div class="drawer-actions"><button class="button primary" disabled=${busy} onClick=${() => run(async () => {
      const r = await call(`/nodes/${id}/sync`, { method: "POST" }); setTimeout(reload, 500); return r;
    }, (r) => `Syncing ${plural(r.queued, "configuration")}`)}>Sync now</button></div>
    <h3>Configurations</h3>
    <table class="plain"><thead><tr><th>Name</th><th>Running</th><th>Wanted</th><th>State</th></tr></thead>
      <tbody>${n.configs.map((c) => html`<tr key=${c.config_id}><td>${c.name}</td><td class="figures">${c.applied_version || "None"}</td><td class="figures">${c.desired_version}</td>
        <td><span class="status"><i class="cell n-${c.state}"></i>${NODE_STATE[c.state]}</span></td></tr>`)}</tbody></table>
    ${n.configs.find((c) => c.last_error) && html`<p class="form-error">Last error: ${n.configs.find((c) => c.last_error).last_error}</p>`}
    <h3>Simulate a fault</h3>
    <div class="segments" role="group" aria-label="Simulated condition">${Object.entries(MODES).map(([mode, label]) =>
      html`<button key=${mode} aria-pressed=${n.mode === mode} disabled=${busy} onClick=${() => run(async () => {
        await call(`/nodes/${id}/mode`, { method: "POST", body: { mode } }); reload();
      }, `${id} set to ${label.toLowerCase()}`)}>${label}</button>`)}</div>
    <p class="muted">Takes effect within about 20 seconds, on the next health probe. Unreliable nodes fail 40% of syncs. When an offline node returns, anything it missed is sent again.</p>
  <//>`;
}

const STATES = { "": "All", queued: "Waiting", running: "Running", succeeded: "Finished", dead: "Failed" };
const LABEL = { ...STATES, superseded: "Replaced by newer" };

export function Jobs() {
  const [state, setState] = useState("");
  const { data, error, reload } = usePoll(`/jobs?limit=60${state && `&state=${state}`}`, 2000);
  const [busy, run] = useAction();
  const dead = data?.counts.dead ?? 0;
  const all = data ? Object.values(data.counts).reduce((a, b) => a + b, 0) : 0;
  return html`
    <div class="page-head"><div class="wrap"><h1>Jobs</h1>
      <p class="head-note">${data && `${plural(data.retries, "retry", "retries")} and ${plural(data.recoveries, "recovery", "recoveries")} from lost workers`}</p>
      ${dead > 0 && html`<div class="actions"><button class="button primary" disabled=${busy} onClick=${() => run(async () => {
        const r = await call("/jobs/retry-failed", { method: "POST" }); reload(); return r;
      }, (r) => `Retrying ${plural(r.queued, "job")}`)}>Retry failed jobs</button></div>`}</div></div>
    <div class="wrap page">
      ${error && !data && html`<${Failed} error=${error} retry=${reload} />`}
      <section class="workers" aria-label="Workers">
        ${data?.workers.length === 0 && html`<div class="notice"><p>No workers are reporting. Start one with "python -m certmesh worker".</p></div>`}
        ${data?.workers.map((w) => html`<div class="worker" key=${w.id}><strong>${w.id}</strong>
          <div class="slots" role="img" aria-label=${`${w.busy} of ${w.slots} slots busy`}>${Array.from({ length: w.slots }, (_, i) => html`<i class=${i < w.busy ? "on" : ""}></i>`)}</div>
          <span class="muted">${num(w.done)} finished, up ${ago(w.started * 1000).replace(" ago", "").toLowerCase()}</span></div>`)}
      </section>
      <div class="filters"><nav class="tabs" aria-label="Filter by state">${Object.entries(STATES).map(([s, label]) =>
        html`<button key=${s} aria-current=${state === s ? "true" : null} onClick=${() => setState(s)}>${label}<b>${num(s ? data?.counts[s] : all)}</b></button>`)}</nav></div>
      <div class="table-wrap"><table class="static"><thead><tr><th>Job</th><th>For</th><th>State</th><th>Attempts</th><th>Last error</th><th>Created</th></tr></thead>
        <tbody>${data?.items.map((j) => html`<tr key=${j.id}><td>${JOB_KIND[j.kind]}</td><td><strong>${j.subject}</strong></td>
          <td><span class="status"><i class="mark j-${j.state}"></i>${LABEL[j.state]}</span></td>
          <td class="figures">${j.attempts} of ${j.max_attempts}</td><td class="muted">${j.last_error ?? ""}</td><td class="muted">${ago(j.created_at)}</td></tr>`)}</tbody></table>
        ${data?.items.length === 0 && html`<${Empty} title="No jobs here">Jobs appear when certificates are checked or configurations published.<//>`}
      </div>
    </div>`;
}
