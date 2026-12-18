import { html, useMemo } from "../vendor/preact-htm.js";

const round = (n) => Math.round(n * 10) / 10;

/** A closed rosette like the ones engraved on banknotes. */
function rosette({ petals, inner, depth, ripple, phase }) {
  const points = [];
  const steps = 540;
  for (let i = 0; i <= steps; i++) {
    const t = (i / steps) * Math.PI * 2;
    const r = inner + depth * Math.cos(petals * t + phase) + ripple * Math.cos(petals * 3 * t - phase);
    points.push(`${round(Math.cos(t) * r)} ${round(Math.sin(t) * r)}`);
  }
  return `M${points.join("L")}Z`;
}

/**
 * Draws a certificate's SHA-256 fingerprint as a seal. Same fingerprint, same seal: a renewed
 * certificate visibly becomes a different one.
 */
export function Seal({ fingerprint, size = 120 }) {
  const bands = useMemo(() => {
    const byte = (i) => parseInt(fingerprint.slice(i * 2, i * 2 + 2), 16);
    const strands = size < 60 ? 3 : 7;
    return [0, 1, 2].map((band) => {
      const at = band * 5;
      const petals = 5 + (byte(at) % 12);
      const inner = [76, 48, 23][band];
      const depth = [12, 10, 7][band] + (byte(at + 1) % 8);
      const ripple = 1 + (byte(at + 2) % 5);
      const turn = (byte(at + 3) / 255) * Math.PI;
      return Array.from({ length: strands }, (_, k) =>
        rosette({ petals, inner, depth, ripple, phase: turn + (k / strands) * Math.PI * 2 }));
    });
  }, [fingerprint, size]);
  return html`<svg class="seal" width=${size} height=${size} viewBox="-102 -102 204 204" role="img"
      aria-label="Seal drawn from this certificate's fingerprint">
    ${bands.map((paths, i) => html`<g class="band-${i}">${paths.map((d) => html`<path d=${d} />`)}</g>`)}
  </svg>`;
}
