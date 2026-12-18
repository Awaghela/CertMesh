import { html, useEffect, useState } from "../vendor/preact-htm.js";
import { Dialog, Empty, Failed, STATUS, Status, Switch, ago, call, date, daysLeft, lifetime, num, plural, useAction, usePoll } from "./core.js";
import { Seal } from "./seal.js";

const TABS = ["valid", "expiring", "critical", "expired", "invalid"];

export function Certificates({ query, navigate, openCertificate }) {
  const status = STATUS[query.get("status")] ? query.get("status") : "";
  const [text, setText] = useState("");
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState("expiry");
  const [page, setPage] = useState(1);
  const [adding, setAdding] = useState(false);
  const [busy, run] = useAction();
  useEffect(() => {
    const timer = setTimeout(() => { setSearch(text.trim()); setPage(1); }, 250);
    return () => clearTimeout(timer);
  }, [text]);
  useEffect(() => setPage(1), [status, sort]);

  const params = new URLSearchParams({ sort, page, size: 20 });
  if (status) params.set("status", status);
  if (search) params.set("search", search);
  const list = usePoll(`/certificates?${params}`, 5000);
  const counts = usePoll("/overview", 5000).data?.certificates;
  const [last, setLast] = useState(null);
  useEffect(() => { if (list.data) setLast(list.data); }, [list.data]);
  const data = list.data ?? last;
  const pages = data ? Math.max(1, Math.ceil(data.total / data.size)) : 1;
  const header = (key, label) => {
    const active = sort.replace("-", "") === key;
    return html`<th aria-sort=${active ? (sort[0] === "-" ? "descending" : "ascending") : "none"}>
      <button onClick=${() => setSort(sort === key ? `-${key}` : key)}>${label}
        <svg viewBox="0 0 10 10" class=${active ? (sort[0] === "-" ? "down" : "up") : "off"} aria-hidden="true"><path d="M2 6.5L5 3.5L8 6.5" /></svg>
      </button></th>`;
  };

  return html`
    <div class="page-head"><div class="wrap">
      <h1>Certificates</h1>
      <div class="actions">
        <button class="button on-dark" disabled=${busy} onClick=${() => run(
          () => call("/certificates/validate-all", { method: "POST" }),
          (r) => `Checking ${num(r.queued)} certificates`)}>Check all now</button>
        <button class="button primary" onClick=${() => setAdding(true)}>Add certificate</button>
      </div>
    </div></div>
    <div class="wrap page">
      <div class="filters">
        <nav class="tabs" aria-label="Filter by status">
          <a href="#/certificates" aria-current=${status ? null : "true"}>All<b>${num(counts?.total)}</b></a>
          ${TABS.map((s) => html`<a key=${s} href="#/certificates?status=${s}" aria-current=${status === s ? "true" : null}>
            <i class="mark s-${s}"></i>${STATUS[s]}<b>${num(counts?.[s])}</b></a>`)}
        </nav>
        <input type="search" placeholder="Search hostname or owner" aria-label="Search hostname or owner"
          value=${text} onInput=${(e) => setText(e.target.value)} />
      </div>
      ${list.error && !list.data ? html`<${Failed} error=${list.error} retry=${list.reload} />` : html`
      <div class="table-wrap ${list.data ? "" : "loading"}"><table>
        <thead><tr>${header("hostname", "Hostname")}<th>Status</th>${header("expiry", "Expires")}<th>Key</th><th>Owner</th><th>Renewal</th>${header("checked", "Last checked")}</tr></thead>
        <tbody>${data?.items.map((c) => html`<tr key=${c.id} onClick=${() => openCertificate(c.id)}>
          <td><button class="row-link" onClick=${(e) => { e.stopPropagation(); openCertificate(c.id); }}>${c.hostname}</button></td>
          <td><${Status} value=${c.status} /></td>
          <td class="figures"><strong>${lifetime(daysLeft(c.not_after))}</strong><small>${date(c.not_after)}</small></td>
          <td>${c.key_algorithm}</td><td>${c.owner}</td>
          <td>${c.auto_renew ? "Automatic" : html`<span class="muted">Manual</span>`}</td>
          <td class="muted">${ago(c.last_checked_at)}</td>
        </tr>`)}</tbody>
      </table>
      ${data?.items.length === 0 && html`<${Empty} title="No certificates match">Try a different search or status.<//>`}
      </div>`}
      <div class="pager"><span>${data ? plural(data.total, "certificate") : ""}</span>
        <button class="button" disabled=${page <= 1} onClick=${() => setPage(page - 1)}>Previous</button>
        <span>Page ${num(page)} of ${num(pages)}</span>
        <button class="button" disabled=${page >= pages} onClick=${() => setPage(page + 1)}>Next</button>
      </div>
    </div>
    ${adding && html`<${AddCertificate} onClose=${() => setAdding(false)}
      onAdded=${(c) => { setAdding(false); list.reload(); openCertificate(c.id); }} />`}`;
}

function AddCertificate({ onClose, onAdded }) {
  const [mode, setMode] = useState("issue");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const body = { hostname: form.get("hostname"), owner: form.get("owner"), environment: form.get("environment"), auto_renew: form.has("auto_renew") };
    if (mode === "issue") body.days = Number(form.get("days"));
    else body.pem = form.get("pem");
    setBusy(true);
    setError("");
    try { onAdded(await call(`/certificates/${mode}`, { method: "POST", body })); }
    catch (e) { setError(e.message); setBusy(false); }
  };
  return html`<${Dialog} label="Add certificate" onClose=${onClose}>
    <h2>Add certificate</h2>
    <div class="segments" role="group" aria-label="How to add it">
      <button aria-pressed=${mode === "issue"} onClick=${() => setMode("issue")}>Issue a new one</button>
      <button aria-pressed=${mode === "import"} onClick=${() => setMode("import")}>Track an existing one</button>
    </div>
    <form onSubmit=${submit}>
      <label>Hostname<input name="hostname" required autofocus placeholder="api.example.com" autocomplete="off" spellcheck="false" /></label>
      <div class="pair">
        <label>Owner<input name="owner" required value="platform" maxlength="60" /></label>
        <label>Environment<select name="environment"><option value="production">Production</option><option value="staging">Staging</option><option value="development">Development</option></select></label>
      </div>
      ${mode === "issue"
        ? html`<label key="days">Valid for (days)<input name="days" type="number" min="1" max="397" value="90" required /></label>`
        : html`<label key="pem">Certificate (PEM)<textarea name="pem" required rows="7" spellcheck="false" placeholder="-----BEGIN CERTIFICATE-----"></textarea>
            <small>Paste the certificate only, never its private key.</small></label>`}
      <label class="check"><input type="checkbox" name="auto_renew" defaultChecked=${mode === "issue"} key=${mode} />Renew automatically 14 days before it expires</label>
      ${error && html`<p class="form-error" role="alert">${error}</p>`}
      <div class="form-actions"><button type="button" class="button" onClick=${onClose}>Cancel</button>
        <button class="button primary" disabled=${busy}>${mode === "issue" ? "Issue certificate" : "Track certificate"}</button></div>
    </form>
  <//>`;
}

export function CertificateDrawer({ id, onClose }) {
  const { data: c, error, reload } = usePoll(`/certificates/${id}`, 2500);
  const [busy, run] = useAction();
  const [removing, setRemoving] = useState(false);
  if (!c) return html`<${Dialog} side label="Certificate" onClose=${onClose}>
    ${error ? html`<${Failed} error=${error} retry=${reload} />` : html`<p class="muted">Loading certificate</p>`}<//>`;
  const start = new Date(c.not_before);
  const end = new Date(c.not_after);
  const used = Math.min(1, Math.max(0, (Date.now() - start) / (end - start)));
  const left = daysLeft(c.not_after);
  const act = (path, message, body, method = "POST") => run(async () => {
    await call(`/certificates/${id}${path}`, { method, body });
    setTimeout(reload, 700);
  }, message);
  return html`<${Dialog} side label=${`Certificate for ${c.hostname}`} onClose=${onClose}>
    <div class="paper t-${c.status}">
      <${Seal} fingerprint=${c.fingerprint} size=${148} />
      <h2>${c.hostname}</h2>
      <p>Issued by ${c.issuer}</p>
      <div class="life">
        <div class="life-track"><div style=${{ width: `${used * 100}%` }}></div></div>
        <div class="life-ends"><span>${date(start)}</span><strong>${left < 0 ? `Expired ${lifetime(left)}`.replace("Expired Expired", "Expired") : `${lifetime(left)} left`}</strong><span>${date(end)}</span></div>
      </div>
    </div>
    <div class="drawer-actions">
      <button class="button primary" disabled=${busy} onClick=${() => act("/renew", `Renewing ${c.hostname}`)}>Renew now</button>
      <button class="button" disabled=${busy} onClick=${() => act("/validate", `Checking ${c.hostname}`)}>Check now</button>
      <${Switch} checked=${c.auto_renew} disabled=${busy} onChange=${(v) => act("", v ? "Automatic renewal is on" : "Automatic renewal is off", { auto_renew: v }, "PATCH")}>Renew automatically<//>
    </div>
    <h3>Checks <span class="muted">${ago(c.last_checked_at)}</span></h3>
    ${c.checks.length === 0 && html`<p class="muted">Waiting for the first check.</p>`}
    <ul class="checks">${c.checks.map((k) => html`<li key=${k.name} class=${k.ok ? "pass" : "fail"}>
      <svg viewBox="0 0 16 16" role="img" aria-label=${k.ok ? "Passed" : "Failed"}><path d=${k.ok ? "M3.5 8.5l3 3 6-7" : "M4 4l8 8M12 4l-8 8"} /></svg>
      <strong>${k.name}</strong><span>${k.detail}</span></li>`)}</ul>
    <h3>Details</h3>
    <dl class="details">
      <dt>Covers</dt><dd>${c.names.join(", ") || "No names"}</dd>
      <dt>Key</dt><dd>${c.key_algorithm}</dd>
      <dt>Owner</dt><dd>${c.owner}, ${c.environment}</dd>
      <dt>Serial</dt><dd class="code">${c.serial}</dd>
      <dt>SHA-256</dt><dd class="code">${c.fingerprint.match(/.{4}/g).join(" ")}</dd>
    </dl>
    ${c.history.length > 0 && html`<h3>Earlier certificates</h3>
      <ul class="history">${c.history.map((h) => html`<li key=${h.generation}><${Seal} fingerprint=${h.fingerprint} size=${44} />
        <div><strong>${date(h.not_before)} to ${date(h.not_after)}</strong><span class="muted">Replaced ${ago(h.replaced_at).toLowerCase()}</span></div></li>`)}</ul>`}
    <div class="drawer-foot">${removing
      ? html`<p>Stop tracking ${c.hostname}? Its history will be deleted.</p>
        <button class="button" onClick=${() => setRemoving(false)}>Keep tracking</button>
        <button class="button danger" disabled=${busy} onClick=${async () => {
          if (await run(() => call(`/certificates/${id}`, { method: "DELETE" }), `Stopped tracking ${c.hostname}`)) onClose();
        }}>Stop tracking</button>`
      : html`<button class="button quiet" onClick=${() => setRemoving(true)}>Stop tracking</button>`}</div>
  <//>`;
}
