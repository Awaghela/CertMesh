import { html } from "../vendor/preact-htm.js";
import { Empty, Failed, JOB_KIND, num, plural, usePoll } from "./core.js";

// Never round up to 100% while anything failed.
const pct = (part, whole) => (whole ? `${Math[part < whole ? "floor" : "round"]((part / whole) * 1000) / 10}%` : "None yet");
const span = (s) => (s == null ? "None yet" : s < 1 ? `${Math.round(s * 1000)} ms` : `${s.toFixed(1)} s`);
const sentence = (text) => text[0].toUpperCase() + text.slice(1);

function Figures({ items }) {
  return html`<dl class="figures-grid">${items.map(([value, label, note]) => html`<div key=${label}>
    <dt>${label}</dt><dd>${value}</dd>${note && html`<small>${note}</small>`}</div>`)}</dl>`;
}

const MIX = ["certificate checks", "renewals", "configuration syncs"];

function Benchmark({ run }) {
  if (!run) return html`<section class="metrics-block"><header class="metrics-head"><h2>Benchmark</h2></header>
    <${Empty} title="No benchmark run yet">Run "python -m bench.benchmark" to measure this installation.<//></section>`;
  const reads = run.api_reads;
  return html`<section class="metrics-block">
    <header class="metrics-head"><h2>Benchmark</h2></header>
    <${Figures} items=${[
      [num(run.certificates), "Certificates checked", `${run.checks["every certificate got the correct status"] ? "None" : "Some"} given the wrong status`],
      [num(run.operations), "Operations", `${pct(run.job_states.succeeded ?? 0, run.operations)} finished successfully`],
      [num(run.operations_per_second), "Operations per second", `${run.seconds} s for the whole run`],
      [num(run.retries), "Retries", `${Math.round(run.injected_edge_failure_rate * 100)}% of edge requests failed on purpose`],
      [num(run.jobs_recovered_from_killed_workers), "Jobs recovered", `from ${plural(run.workers_killed, "worker")} killed mid-run`],
      [`${reads.p95_ms} ms`, "Slowest 5% of reads", `Median ${reads.p50_ms} ms, ${pct(reads.cache_hit_rate, 1)} served from cache`],
    ]} />
    <div class="mix">
      <h3>What the ${num(run.operations)} operations were</h3>
      <div class="mix-bar" role="img" aria-label=${MIX.map((k) => `${num(run.breakdown[k])} ${k}`).join(", ")}>
        ${MIX.map((k, i) => html`<i key=${k} class=${`m${i}`} style=${{ flex: run.breakdown[k] }}></i>`)}</div>
      <div class="mix-key">${MIX.map((k, i) => html`<span key=${k}><i class=${`m${i}`}></i><b>${num(run.breakdown[k])}</b> ${k}</span>`)}</div>
    </div>
    <ul class="verdicts">${Object.entries(run.checks).map(([name, ok]) => html`<li key=${name} class=${ok ? "pass" : "fail"}>
      <svg viewBox="0 0 16 16" role="img" aria-label=${ok ? "Passed" : "Failed"}><path d=${ok ? "M3.5 8.5l3 3 6-7" : "M4 4l8 8M12 4l-8 8"} /></svg>${sentence(name)}</li>`)}</ul>
  </section>`;
}

function Live({ live }) {
  const hour = live.last_hour;
  const finished = hour.succeeded + hour.failed;
  const cacheReads = live.cache.hits + live.cache.misses;
  return html`<section class="metrics-block">
    <header class="metrics-head"><h2>Right now</h2><span class="count">Jobs counted over the last hour</span></header>
    <${Figures} items=${[
      [num(hour.succeeded), "Jobs finished", `${num(hour.failed)} gave up`],
      [pct(hour.succeeded, finished), "Success rate", `${pct(hour.retried, hour.succeeded)} needed a retry`],
      [span(hour.p50), "Queued to finished", `Median. Slowest 5% took ${span(hour.p95)}`],
      [num(live.waiting), "Jobs waiting or running", `${plural(live.workers, "worker")} reporting`],
      [live.cache.up ? pct(live.cache.hits, cacheReads) : "Offline", "Reads served from cache", live.cache.up ? `${num(cacheReads)} reads so far` : "Reading from PostgreSQL"],
      [live.api ? `${live.api.p95_ms} ms` : "None yet", "Slowest 5% of API calls", live.api ? `Median ${live.api.p50_ms} ms over ${num(live.api.requests)} calls` : "Measured by this API process"],
    ]} />
    <div class="table-wrap kinds"><table class="static">
      <thead><tr><th>Job</th><th>Finished</th><th>Gave up</th><th>Retries</th><th>Slowest 5%</th></tr></thead>
      <tbody>${live.by_kind.map((k) => html`<tr key=${k.kind}><td>${JOB_KIND[k.kind]}</td><td class="figures">${num(k.succeeded)}</td>
        <td class="figures">${num(k.failed)}</td><td class="figures">${num(k.retries)}</td><td class="figures">${span(k.p95)}</td></tr>`)}</tbody>
    </table>${live.by_kind.length === 0 && html`<${Empty} title="No jobs in the last hour">Check certificates or publish a configuration to see numbers here.<//>`}</div>
  </section>`;
}

export function Metrics() {
  const { data, error, reload } = usePoll("/metrics", 5000);
  return html`
    <div class="page-head"><div class="wrap"><h1>Metrics</h1>
      <p class="head-note">How the platform performs under test and right now</p></div></div>
    <div class="wrap page">
      ${error && !data && html`<${Failed} error=${error} retry=${reload} />`}
      ${data && html`<${Benchmark} run=${data.benchmark} /><${Live} live=${data.live} />`}
    </div>`;
}
