import { html, useEffect, useState } from "../vendor/preact-htm.js";
import { Dialog, Empty, Failed, ago, call, num, plural, useAction, usePoll } from "./core.js";

const pretty = (v) => JSON.stringify(v, null, 2);

/** Line diff by longest common subsequence. Configurations are small, so quadratic is fine. */
function diff(before, after) {
  const a = before.split("\n");
  const b = after.split("\n");
  const best = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      best[i][j] = a[i] === b[j] ? best[i + 1][j + 1] + 1 : Math.max(best[i + 1][j], best[i][j + 1]);
  const out = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) { out.push(["same", a[i++]]); j++; }
    else if (i < a.length && (j >= b.length || best[i + 1][j] >= best[i][j + 1])) out.push(["gone", a[i++]]);
    else out.push(["new", b[j++]]);
  }
  return out;
}

const Diff = ({ before, after }) => html`<pre class="diff">${diff(before, after).map(([kind, line]) =>
  html`<span class=${kind}><i>${{ same: " ", gone: "−", new: "+" }[kind]}</i>${line}${"\n"}</span>`)}</pre>`;

export function Configs({ query, navigate, openNode }) {
  const list = usePoll("/configs", 3000);
  const [creating, setCreating] = useState(false);
  const chosen = Number(query.get("id")) || list.data?.[0]?.id;
  return html`
    <div class="page-head"><div class="wrap"><h1>Configurations</h1>
      <div class="actions"><button class="button primary" onClick=${() => setCreating(true)}>New configuration</button></div>
    </div></div>
    <div class="wrap page split">
      <nav class="config-list" aria-label="Configurations">
        ${list.error && !list.data && html`<${Failed} error=${list.error} retry=${list.reload} />`}
        ${list.data?.length === 0 && html`<${Empty} title="No configurations yet">Create one to send it to the edge fleet.<//>`}
        ${list.data?.map((c) => html`<a key=${c.id} href="#/configurations?id=${c.id}" aria-current=${c.id === chosen ? "true" : null}>
          <strong>${c.name}</strong><span>${c.region ?? "All regions"}, version ${c.current_version}</span>
          <${Rollout} nodes=${c.nodes} synced=${c.synced} failed=${c.failed} /></a>`)}
      </nav>
      ${chosen && html`<${Config} key=${chosen} id=${chosen} openNode=${openNode} refresh=${list.reload} />`}
    </div>
    ${creating && html`<${NewConfig} onClose=${() => setCreating(false)} onDone=${(id) => { setCreating(false); list.reload(); navigate(`/configurations?id=${id}`); }} />`}`;
}

const Rollout = ({ nodes, synced, failed }) => html`<div class="rollout" role="img"
    aria-label=${`${synced} of ${nodes} nodes in sync, ${failed} failed`}>
  ${synced > 0 && html`<i class="done" style=${{ flex: synced }}></i>`}
  ${failed > 0 && html`<i class="bad" style=${{ flex: failed }}></i>`}
  ${nodes - synced - failed > 0 && html`<i style=${{ flex: nodes - synced - failed }}></i>`}
</div>`;

function Config({ id, openNode, refresh }) {
  const { data: c, error, reload } = usePoll(`/configs/${id}`, 1500);
  const [picked, setPicked] = useState(null);
  const [editing, setEditing] = useState(false);
  const [busy, run] = useAction();
  if (!c) return html`<section class="config">${error ? html`<${Failed} error=${error} retry=${reload} />` : html`<p class="muted">Loading configuration</p>`}</section>`;
  const synced = c.nodes.filter((n) => n.state === "synced").length;
  const failed = c.nodes.filter((n) => n.state === "failed").length;
  const version = c.versions.find((v) => v.version === picked) ?? c.versions[0];
  const before = c.versions.find((v) => v.version === version.version - 1);
  const current = version.version === c.current_version;
  return html`<section class="config">
    <div class="config-head"><div><h2>${c.name}</h2><p>${c.description}</p></div>
      <button class="button primary" onClick=${() => setEditing(true)}>Edit and publish</button></div>
    <div class="config-status"><strong>${synced === c.nodes.length ? `All ${plural(c.nodes.length, "node")} run version ${c.current_version}` : `${num(synced)} of ${num(c.nodes.length)} nodes run version ${c.current_version}`}</strong>
      <${Rollout} nodes=${c.nodes.length} synced=${synced} failed=${failed} />
      <div class="node-strip">${c.nodes.map((n) => html`<button key=${n.node_id} class="cell n-${n.health === "offline" ? "offline" : n.state}"
        title=${`${n.node_id}: version ${n.applied_version}${n.last_error ? `, ${n.last_error}` : ""}`}
        aria-label=${`${n.node_id}, version ${n.applied_version}`} onClick=${() => openNode(n.node_id)}></button>`)}</div></div>
    <div class="versions">
      <ol>${c.versions.map((v) => html`<li key=${v.version}><button aria-pressed=${v === version} onClick=${() => setPicked(v.version)}>
        <b>${v.version}</b><span><strong>${v.note || "No note"}</strong><small>${ago(v.created_at)}${v.version === c.current_version ? ", current" : ""}</small></span></button></li>`)}</ol>
      <div class="version">
        <header><h3>${before ? `What version ${version.version} changed` : `Version ${version.version}`}</h3>
          ${!current && html`<button class="button" disabled=${busy} onClick=${() => run(async () => {
            const r = await call(`/configs/${id}/rollback`, { method: "POST", body: { version: version.version } });
            setPicked(null); reload(); refresh(); return r;
          }, (r) => `Restored version ${version.version} as version ${r.version}`)}>Restore this version</button>`}</header>
        <${Diff} before=${before ? pretty(before.content) : pretty(version.content)} after=${pretty(version.content)} />
        <p class="muted code">Checksum ${version.checksum.slice(0, 16)}</p>
      </div>
    </div>
    ${editing && html`<${Editor} config=${c} onClose=${() => setEditing(false)} onDone=${() => { setEditing(false); setPicked(null); reload(); refresh(); }} />`}
  </section>`;
}

function parseObject(text) {
  let value;
  try { value = JSON.parse(text); } catch (e) { throw new Error(`Not valid JSON: ${e.message}`); }
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new Error("The top level must be an object, like { }");
  return value;
}

function Editor({ config, onClose, onDone }) {
  // Freeze what we started from: publishing is refused if someone else got there first.
  const [base] = useState(() => config.versions[0]);
  const [text, setText] = useState(() => pretty(base.content));
  const [note, setNote] = useState("");
  const [busy, run] = useAction();
  let next = null;
  let problem = "";
  try { next = parseObject(text); } catch (e) { problem = e.message; }
  const changed = next && pretty(next) !== pretty(base.content);
  const publish = (event) => {
    event.preventDefault();
    run(() => call(`/configs/${config.id}/versions`, { method: "POST", body: { content: next, note, expected_version: base.version } }),
      (r) => `Published version ${r.version} to ${plural(config.nodes.length, "node")}`).then((ok) => ok && onDone());
  };
  return html`<${Dialog} label=${`Edit ${config.name}`} onClose=${onClose}>
    <h2>Edit ${config.name}</h2>
    <form class="editor" onSubmit=${publish}>
      <div class="editor-panes">
        <label>Content (JSON)<textarea rows="14" spellcheck="false" value=${text} onInput=${(e) => setText(e.target.value)}></textarea></label>
        <div><span class="label">Changes from version ${base.version}</span>
          ${problem ? html`<p class="form-error">${problem}</p>` : changed ? html`<${Diff} before=${pretty(base.content)} after=${pretty(next)} />` : html`<p class="muted">No changes yet. Edits appear here as you type.</p>`}</div>
      </div>
      <label>What changed<input value=${note} maxlength="200" placeholder="Shorten cache time during the sale" onInput=${(e) => setNote(e.target.value)} /></label>
      <div class="form-actions"><button type="button" class="button" onClick=${onClose}>Cancel</button>
        <button class="button primary" disabled=${busy || !changed}>Publish to ${plural(config.nodes.length, "node")}</button></div>
    </form>
  <//>`;
}

function NewConfig({ onClose, onDone }) {
  const nodes = usePoll("/nodes", 60000).data ?? [];
  const regions = [...new Set(nodes.map((n) => n.region))];
  const [error, setError] = useState("");
  const submit = async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    try {
      const { id } = await call("/configs", { method: "POST", body: { name: form.get("name"), description: form.get("description"), region: form.get("region") || null, content: parseObject(form.get("content")) } });
      onDone(id);
    } catch (e) { setError(e.message); }
  };
  return html`<${Dialog} label="New configuration" onClose=${onClose}>
    <h2>New configuration</h2>
    <form onSubmit=${submit}>
      <div class="pair"><label>Name<input name="name" required autofocus pattern="[a-z0-9][a-z0-9\\-]+" title="Lowercase letters, numbers and hyphens" placeholder="compression" /></label>
        <label>Send to<select name="region"><option value="">All regions</option>${regions.map((r) => html`<option key=${r}>${r}</option>`)}</select></label></div>
      <label>Description<input name="description" maxlength="200" /></label>
      <label>Content (JSON)<textarea name="content" rows="8" spellcheck="false" required defaultValue=${'{\n  "enabled": true\n}'}></textarea></label>
      ${error && html`<p class="form-error" role="alert">${error}</p>`}
      <div class="form-actions"><button type="button" class="button" onClick=${onClose}>Cancel</button><button class="button primary">Publish configuration</button></div>
    </form><//>`;
}
