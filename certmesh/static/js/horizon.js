import { html, useEffect, useRef, useState } from "../vendor/preact-htm.js";
import { STATUS, lifetime, num } from "./core.js";

const COLORS = { valid: "#4d7c5a", expiring: "#c9930f", critical: "#c4561f", expired: "#b3172f", invalid: "#6b4c8a", pending: "#a09080" };
const INK = "#2b1a1c";
const FIRST = -42;
const LAST = 186;
const AXIS = 30;
const TICKS = [-30, 0, 30, 60, 90, 120, 150, 180];
const still = matchMedia("(prefers-reduced-motion: reduce)");

/** Stack one dot per certificate on its expiry day, using the largest dot that fits. */
function arrange(points, width, height) {
  const room = height - AXIS - 34;
  const span = LAST - FIRST;
  let layout;
  for (const size of [6, 5, 4.5, 4, 3.5, 3, 2.5, 2]) {
    const columns = Math.floor(width / size);
    const stacks = new Uint16Array(columns);
    const cells = points.map(([, days]) => {
      const clamped = Math.min(LAST - 0.01, Math.max(FIRST, days));
      const column = Math.min(columns - 1, Math.floor(((clamped - FIRST) / span) * columns));
      return [column, stacks[column]++];
    });
    layout = { size, cells, stacks };
    // Ignore the few tallest days (a batch renewal, say) so they don't shrink everything else.
    const typical = Uint16Array.from(stacks).sort()[Math.floor(columns * 0.985)];
    if (typical * size <= room) break;
  }
  const floor = height - AXIS;
  return {
    size: layout.size,
    // A column too tall for the plot overlaps its dots rather than spilling into other days.
    spots: layout.cells.map(([column, row]) => {
      const tall = layout.stacks[column];
      const step = Math.min(layout.size, room / tall);
      return [(column + 0.5) * layout.size, floor - 4 - (row + 0.5) * step];
    }),
  };
}

export function Horizon({ data, focus, onOpen }) {
  const box = useRef();
  const canvas = useRef();
  const scene = useRef({ dots: new Map(), list: [], size: 4, hover: null });
  const [tip, setTip] = useState(null);
  const [width, setWidth] = useState(0);

  useEffect(() => {
    const watch = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    watch.observe(box.current);
    return () => watch.disconnect();
  }, []);

  const height = width < 640 ? 240 : 320;

  const draw = (progress = 1) => {
    const el = canvas.current;
    if (!el || !width) return;
    const ratio = window.devicePixelRatio || 1;
    if (el.width !== width * ratio || el.height !== height * ratio) {
      el.width = width * ratio;
      el.height = height * ratio;
    }
    const ctx = el.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const floor = height - AXIS;
    const x = (day) => ((day - FIRST) / (LAST - FIRST)) * width;
    ctx.font = "500 12.5px 'Red Hat Text', sans-serif";
    ctx.textBaseline = "alphabetic";

    // The next 30 days are where the work is, so they get their own ground.
    ctx.fillStyle = "rgba(183,168,154,.2)"; // cosmic latte marks the next 30 days
    ctx.fillRect(x(0), 26, x(30) - x(0), floor - 26);
    ctx.fillStyle = "rgba(43,26,28,.25)";
    ctx.fillRect(0, floor, width, 1);
    const ticks = width < 640 ? TICKS.filter((t) => t % 60 === 0 || t === -30) : TICKS;
    for (const day of ticks) {
      ctx.fillStyle = "rgba(43,26,28,.25)";
      ctx.fillRect(Math.round(x(day)), floor, 1, 5);
      ctx.fillStyle = day === 0 ? "#722f37" : "#6c5c55";
      ctx.textAlign = "center";
      const label = day === 0 ? "Today" : width < 640 ? `${day}` : day < 0 ? "30 days ago" : `${day} days`;
      ctx.fillText(label, x(day), height - 8);
    }

    const { dots, size, hover } = scene.current;
    const radius = Math.max(0.85, size / 2 - (size > 3 ? 0.6 : 0.25));
    const groups = {};
    for (const dot of dots.values()) (groups[dot.status] ??= []).push(dot);
    const ease = 1 - (1 - progress) ** 3;
    for (const [status, members] of Object.entries(groups)) {
      ctx.globalAlpha = focus && focus !== status ? 0.15 : 1;
      ctx.fillStyle = COLORS[status];
      ctx.beginPath();
      for (const dot of members) {
        dot.x = dot.fromX + (dot.toX - dot.fromX) * ease;
        dot.y = dot.fromY + (dot.toY - dot.fromY) * ease;
        ctx.moveTo(dot.x + radius, dot.y);
        ctx.arc(dot.x, dot.y, radius, 0, Math.PI * 2);
      }
      ctx.fill();
    }
    ctx.globalAlpha = 1;
    ctx.fillStyle = "#722f37";
    ctx.fillRect(Math.round(x(0)) - 1, 26, 2, floor - 26);
    if (hover) {
      ctx.strokeStyle = INK;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(hover.x, hover.y, radius + 3.5, 0, Math.PI * 2);
      ctx.stroke();
    }
  };

  // New data: dots glide from where they were, so a renewal is seen moving into the future.
  useEffect(() => {
    if (!data || !width) return;
    const { size, spots } = arrange(data.points, width, height);
    const before = scene.current.dots;
    const resized = scene.current.width !== width;
    const next = new Map();
    let moved = 0;
    data.points.forEach(([id, days, status, hostname], i) => {
      const [toX, toY] = spots[i];
      const old = before.get(id);
      const from = resized && before.size ? { x: toX, y: toY } : old ?? { x: toX, y: height - AXIS };
      if (Math.abs(from.x - toX) + Math.abs(from.y - toY) > 0.5) moved++;
      next.set(id, { id, days, status: data.statuses[status], hostname, fromX: from.x, fromY: from.y, toX, toY, x: from.x, y: from.y });
    });
    Object.assign(scene.current, { dots: next, size, width, hover: null });
    setTip(null);
    if (!moved || still.matches) return draw(1);
    let frame;
    const start = performance.now();
    const tick = (now) => {
      const progress = Math.min(1, Math.max(0, (now - start) / 900));
      draw(progress);
      if (progress < 1) frame = requestAnimationFrame(tick);
      else for (const d of next.values()) { d.fromX = d.toX; d.fromY = d.toY; }
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [data, width, height]);

  useEffect(() => draw(1), [focus]);
  useEffect(() => { document.fonts?.ready.then(() => draw(1)); }, []);

  const find = (event) => {
    const area = canvas.current.getBoundingClientRect();
    const px = event.clientX - area.left;
    const py = event.clientY - area.top;
    let best = null;
    let nearest = 144;
    for (const dot of scene.current.dots.values()) {
      if (focus && dot.status !== focus) continue;
      const gap = (dot.x - px) ** 2 + (dot.y - py) ** 2;
      if (gap < nearest) { nearest = gap; best = dot; }
    }
    return best;
  };
  const hover = (event) => {
    const dot = event.type === "pointerleave" ? null : find(event);
    if (dot === scene.current.hover) return;
    scene.current.hover = dot;
    setTip(dot && { ...dot });
    draw(1);
  };

  return html`<div class="horizon" ref=${box}>
    <canvas ref=${canvas} role="img" style=${{ height: `${height}px`, cursor: tip ? "pointer" : "default" }}
      aria-label=${data ? `Timeline of ${num(data.points.length)} certificates by expiry date. The Certificates page lists the same data as a table.` : "Loading timeline"}
      onPointerMove=${hover} onPointerLeave=${hover}
      onClick=${(e) => { const dot = find(e); if (dot) onOpen(dot.id); }}></canvas>
    ${tip && html`<div class="tip" style=${{ left: `${Math.min(Math.max(tip.x, 130), width - 130)}px`, top: `${tip.y - 14}px` }}>
      <strong>${tip.hostname}</strong>
      <span><i class="mark s-${tip.status}"></i>${STATUS[tip.status]}, ${tip.days < 0 ? "expired " : ""}${lifetime(tip.days).toLowerCase()}${tip.days < 0 ? "" : " left"}</span>
    </div>`}
  </div>`;
}
