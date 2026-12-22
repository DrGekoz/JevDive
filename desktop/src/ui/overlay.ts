// Draws what the agent points at. Coordinates arrive in DIPs of this window.
import '@fontsource/funnel-sans/600.css';
import type { EngineEvent } from '../shared/ipc';

const ACCENT = '#ff3b6b';
const GLOW = 'rgba(92, 160, 255, ALPHA)';
const PULSE_MS = 600;
const POINTER_MS = 6000;
const CAPTION_MS = 7000;
const MS_PER_CHARACTER = 80; // a long caption stays for as long as it takes to say
const FONT = '"Funnel Sans", "Segoe UI", sans-serif';

type Point = { x: number; y: number };
type Item =
  | { kind: 'pulse'; at: Point; t: number }
  | { kind: 'pointer'; at: Point; label: string; t: number }
  | { kind: 'circle' | 'box' | 'arrow' | 'text'; at: Point; to?: Point; w?: number; h?: number; text: string; color: string; t: number };

const canvas = document.querySelector('canvas')!;
const ctx = canvas.getContext('2d')!;
let items: Item[] = [];
let caption: { text: string; t: number } | null = null;
let captionBg = 'rgba(12, 14, 28, 0.9)';
let captionFg = '#ffffff';
let working = false;
let frame = 0;

const num = (value: unknown, fallback = 0) => (typeof value === 'number' && Number.isFinite(value) ? value : fallback);
const str = (value: unknown) => (typeof value === 'string' ? value : '');
const isColor = (value: string) => value !== '' && CSS.supports('color', value);

function resize(): void {
  const dpr = window.devicePixelRatio;
  canvas.width = Math.round(innerWidth * dpr);
  canvas.height = Math.round(innerHeight * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}

const ops: Record<string, (args: Record<string, unknown>) => void> = {
  pulse: (a) => items.push({ kind: 'pulse', at: { x: num(a.x), y: num(a.y) }, t: performance.now() }),
  point: (a) => items.push({ kind: 'pointer', at: { x: num(a.x), y: num(a.y) }, label: str(a.label), t: performance.now() }),
  annotate: (a) => {
    const geom = (a.geom ?? {}) as Record<string, unknown>;
    const shape = str(a.shape);
    if (!['circle', 'box', 'arrow', 'text'].includes(shape)) return;
    const color = isColor(str(a.color)) ? str(a.color) : ACCENT;
    items.push({
      kind: shape as 'circle',
      at: { x: num(geom.x), y: num(geom.y) },
      to: 'x2' in geom ? { x: num(geom.x2), y: num(geom.y2) } : undefined,
      w: 'w' in geom ? num(geom.w) : 'h' in geom ? num(geom.h) : undefined,
      h: 'h' in geom ? num(geom.h) : 'w' in geom ? num(geom.w) : undefined,
      text: str(a.text),
      color,
      t: performance.now(),
    });
  },
  say: (a) => (caption = { text: str(a.text), t: performance.now() }),
  clear: () => {
    items = [];
    caption = null;
  },
  style: (a) => {
    if (isColor(str(a.background))) captionBg = str(a.background);
    if (isColor(str(a.color))) captionFg = str(a.color);
  },
};

window.jevdive.onEvent((event: EngineEvent) => {
  if (event.type === 'working') working = Boolean(event.on);
  if (event.type === 'overlay') ops[str(event.op)]?.((event.args ?? {}) as Record<string, unknown>);
  wake();
});

function wake(): void {
  if (!frame) frame = requestAnimationFrame(draw);
}

function draw(now: number): void {
  frame = 0;
  items = items.filter(
    (i) => !(i.kind === 'pulse' && now - i.t > PULSE_MS) && !(i.kind === 'pointer' && now - i.t > POINTER_MS),
  );
  if (caption && now - caption.t > Math.max(CAPTION_MS, caption.text.length * MS_PER_CHARACTER)) caption = null;
  ctx.clearRect(0, 0, innerWidth, innerHeight);
  if (working) drawFrame(now);
  for (const item of items) drawItem(item, now);
  if (caption) drawCaption(caption.text);
  if (working || items.length || caption) wake();
}

function drawFrame(now: number): void {
  const breathe = 0.55 + 0.25 * Math.sin(now / 520);
  ctx.save();
  ctx.lineWidth = 4;
  ctx.strokeStyle = GLOW.replace('ALPHA', String(breathe));
  ctx.shadowColor = GLOW.replace('ALPHA', '0.9');
  ctx.shadowBlur = 24;
  roundRect(2, 2, innerWidth - 4, innerHeight - 4, 10);
  ctx.stroke();
  ctx.restore();
}

function drawItem(item: Item, now: number): void {
  const age = now - item.t;
  ctx.save();
  if (item.kind === 'pulse') {
    const p = age / PULSE_MS;
    ctx.globalAlpha = Math.max(0, 1 - p);
    ctx.strokeStyle = ACCENT;
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.arc(item.at.x, item.at.y, 8 + 28 * p, 0, Math.PI * 2);
    ctx.stroke();
  } else if (item.kind === 'pointer') {
    const enter = Math.min(1, age / 220);
    const bob = 6 * Math.abs(((age / 500) % 2) - 1);
    const tip = { x: item.at.x, y: item.at.y - bob - (1 - enter) * 24 };
    ctx.globalAlpha = enter;
    ctx.fillStyle = ACCENT;
    ctx.beginPath();
    ctx.moveTo(tip.x, tip.y);
    ctx.lineTo(tip.x - 10, tip.y - 26);
    ctx.lineTo(tip.x + 10, tip.y - 26);
    ctx.closePath();
    ctx.fill();
    ctx.strokeStyle = 'rgba(255, 59, 107, 0.5)';
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.arc(item.at.x, item.at.y, 18, 0, Math.PI * 2);
    ctx.stroke();
    label(item.label, { x: tip.x, y: tip.y - 46 }, ACCENT);
  } else if (item.kind === 'circle') {
    const w = item.w ?? 80;
    const h = item.h ?? 80;
    ctx.strokeStyle = item.color;
    ctx.lineWidth = 4;
    ctx.beginPath();
    ctx.ellipse(item.at.x, item.at.y, w / 2, h / 2, 0, 0, Math.PI * 2);
    ctx.stroke();
    label(item.text, { x: item.at.x, y: item.at.y + h / 2 + 18 }, item.color);
  } else if (item.kind === 'box') {
    const w = item.w ?? 120;
    const h = item.h ?? 60;
    ctx.strokeStyle = item.color;
    ctx.lineWidth = 4;
    roundRect(item.at.x - w / 2, item.at.y - h / 2, w, h, 8);
    ctx.stroke();
    label(item.text, { x: item.at.x, y: item.at.y + h / 2 + 18 }, item.color);
  } else if (item.kind === 'arrow') {
    arrow(item.at, item.to ?? { x: item.at.x + 80, y: item.at.y }, item.color);
    label(item.text, { x: item.at.x, y: item.at.y - 16 }, item.color);
  } else {
    label(item.text, item.at, item.color);
  }
  ctx.restore();
}

function roundRect(x: number, y: number, w: number, h: number, r: number): void {
  ctx.beginPath();
  ctx.roundRect(x, y, w, h, r);
}

function label(text: string, at: Point, color: string): void {
  if (!text) return;
  ctx.font = `600 15px ${FONT}`;
  const w = ctx.measureText(text).width + 22;
  const h = 30;
  ctx.fillStyle = color;
  roundRect(at.x - w / 2, at.y - h / 2, w, h, h / 2);
  ctx.fill();
  ctx.fillStyle = '#ffffff';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text, at.x, at.y + 1);
}

function arrow(a: Point, b: Point, color: string): void {
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = 5;
  ctx.lineCap = 'round';
  ctx.beginPath();
  ctx.moveTo(a.x, a.y);
  ctx.lineTo(b.x, b.y);
  ctx.stroke();
  const len = Math.max(Math.hypot(b.x - a.x, b.y - a.y), 1);
  const ux = (b.x - a.x) / len;
  const uy = (b.y - a.y) / len;
  ctx.beginPath();
  ctx.moveTo(b.x, b.y);
  ctx.lineTo(b.x - ux * 18 + uy * 10, b.y - uy * 18 - ux * 10);
  ctx.lineTo(b.x - ux * 18 - uy * 10, b.y - uy * 18 + ux * 10);
  ctx.closePath();
  ctx.fill();
}

function wrap(text: string, maxWidth: number): string[] {
  const lines: string[] = [];
  let line = '';
  for (const word of text.split(/\s+/)) {
    const next = line ? `${line} ${word}` : word;
    if (ctx.measureText(next).width > maxWidth && line) {
      lines.push(line);
      line = word;
    } else line = next;
  }
  if (line) lines.push(line);
  return lines.slice(0, 6);
}

function drawCaption(text: string): void {
  ctx.save();
  ctx.font = `600 19px ${FONT}`;
  const maxWidth = Math.min(innerWidth - 120, 860);
  const lines = wrap(text, maxWidth);
  if (!lines.length) {
    ctx.restore();
    return;
  }
  const lineHeight = 27;
  const w = Math.max(...lines.map((l) => ctx.measureText(l).width)) + 48;
  const h = lines.length * lineHeight + 28;
  const x = (innerWidth - w) / 2;
  const y = innerHeight - h - 96;
  ctx.fillStyle = captionBg;
  ctx.shadowColor = 'rgba(0, 0, 0, 0.25)';
  ctx.shadowBlur = 24;
  roundRect(x, y, w, h, 18);
  ctx.fill();
  ctx.shadowBlur = 0;
  ctx.fillStyle = captionFg;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  lines.forEach((l, i) => ctx.fillText(l, innerWidth / 2, y + 14 + lineHeight * (i + 0.5)));
  ctx.restore();
}

addEventListener('resize', () => {
  resize();
  wake();
});
resize();
