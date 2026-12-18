import { html, render, useEffect, useState } from "../vendor/preact-htm.js";
import { Toasts, call, setAccessKey } from "./core.js";
import { CertificateDrawer, Certificates } from "./certificates.js";
import { Configs } from "./configs.js";
import { Jobs, NodeDrawer, Nodes } from "./fleet.js";
import { Metrics } from "./metrics.js";
import { Overview } from "./overview.js";

const PAGES = [
  ["/", "Overview", Overview],
  ["/certificates", "Certificates", Certificates],
  ["/configurations", "Configurations", Configs],
  ["/nodes", "Edge nodes", Nodes],
  ["/jobs", "Jobs", Jobs],
  ["/metrics", "Metrics", Metrics],
];

const route = () => {
  const [path, query = ""] = (location.hash.slice(1) || "/").split("?");
  return { path, query: new URLSearchParams(query) };
};
const navigate = (to) => { location.hash = to; };

function Unlock({ onUnlock }) {
  const [error, setError] = useState("");
  const submit = async (event) => {
    event.preventDefault();
    setAccessKey(new FormData(event.target).get("key").trim());
    try { await call("/session"); onUnlock(); }
    catch (e) { setError(e.status === 401 ? "That key was not accepted" : e.message); }
  };
  return html`<div class="unlock"><form onSubmit=${submit}><${Brand} />
    <label>Access key<input name="key" type="password" required autofocus autocomplete="current-password" /></label>
    ${error && html`<p class="form-error" role="alert">${error}</p>`}
    <button class="button primary">Open dashboard</button>
    <small>This is the CERTMESH_API_KEY value your server was started with.</small></form></div>`;
}

const Brand = () => html`<a class="brand" href="#/"><img src="/static/favicon.svg" alt="" width="30" height="30" />CertMesh</a>`;

function App() {
  const [{ path, query }, setRoute] = useState(route);
  const [locked, setLocked] = useState(false);
  const [certificate, setCertificate] = useState(null);
  const [node, setNode] = useState(null);
  useEffect(() => {
    const change = () => { setRoute(route()); setCertificate(null); setNode(null); scrollTo(0, 0); };
    const lock = () => setLocked(true);
    addEventListener("hashchange", change);
    addEventListener("certmesh:locked", lock);
    return () => { removeEventListener("hashchange", change); removeEventListener("certmesh:locked", lock); };
  }, []);
  const [, title, Page] = PAGES.find(([p]) => p === path) ?? PAGES[0];
  useEffect(() => { document.title = title === "Overview" ? "CertMesh" : `${title} | CertMesh`; }, [title]);
  if (locked) return html`<${Unlock} onUnlock=${() => setLocked(false)} />`;
  return html`
    <header class="top"><div class="wrap"><${Brand} />
      <nav aria-label="Main">${PAGES.map(([p, label]) => html`<a key=${p} href="#${p}" aria-current=${label === title ? "page" : null}>${label}</a>`)}</nav>
    </div></header>
    <main><${Page} key=${title} query=${query} navigate=${navigate} openCertificate=${setCertificate} openNode=${setNode} /></main>
    ${certificate != null && html`<${CertificateDrawer} key=${certificate} id=${certificate} onClose=${() => setCertificate(null)} />`}
    ${node && html`<${NodeDrawer} key=${node} id=${node} onClose=${() => setNode(null)} />`}
    <${Toasts} />`;
}

render(html`<${App} />`, document.getElementById("app"));
