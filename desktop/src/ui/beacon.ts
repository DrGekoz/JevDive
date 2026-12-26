// The always-visible JevDive key: dim when muted, bright while listening, breathing while working;
// it swells with the voice it hears. Drag it anywhere (the main process moves the window with the
// mouse and remembers where you left it); a click without a drag opens the bar.
import beaconImage from '../beacon.png';
import type { EngineEvent } from '../shared/ipc';

const api = window.jevdive;
const beacon = document.querySelector<HTMLButtonElement>('.beacon')!;
document.querySelector<HTMLImageElement>('.beacon__mark')!.src = beaconImage;
let listening = false;
let working = false;

function show(): void {
  beacon.dataset.state = working ? 'working' : listening ? 'listening' : 'muted';
  beacon.title = working ? 'JevDive is working' : listening ? 'JevDive is listening' : 'JevDive: the microphone is off';
  if (!listening) beacon.style.setProperty('--level', '0');
}

const handlers: Record<string, (event: EngineEvent) => void> = {
  recording: (event) => {
    listening = Boolean(event.on);
    show();
  },
  working: (event) => {
    working = Boolean(event.on);
    show();
  },
  level: (event) => {
    if (listening) beacon.style.setProperty('--level', String(Math.min(Number(event.value) || 0, 0.2)));
  },
};

api.onEvent((event) => handlers[event.type]?.(event));

// -- drag to move -------------------------------------------------------------

const DRAG_START = 3; // px of movement before a press counts as a drag, so a click still opens the bar
let downX = 0;
let downY = 0;
let dragging = false;

beacon.addEventListener('pointerdown', (event) => {
  if (event.button !== 0) return;
  downX = event.screenX;
  downY = event.screenY;
  dragging = false;
  beacon.setPointerCapture(event.pointerId);
});

beacon.addEventListener('pointermove', (event) => {
  if (!beacon.hasPointerCapture(event.pointerId) || dragging) return;
  if (Math.abs(event.screenX - downX) < DRAG_START && Math.abs(event.screenY - downY) < DRAG_START) return;
  dragging = true;
  api.ui('beacon:drag-start', { x: event.screenX, y: event.screenY });
});

function release(event: PointerEvent): void {
  if (beacon.hasPointerCapture(event.pointerId)) beacon.releasePointerCapture(event.pointerId);
  if (dragging) api.ui('beacon:drag-end');
  const wasDrag = dragging;
  dragging = false;
  if (!wasDrag) api.ui('bar:show');
}

beacon.addEventListener('pointerup', release);
beacon.addEventListener('pointercancel', release);
// A drag that ends outside the orb still lands here.
window.addEventListener('pointerup', (event) => {
  if (dragging) release(event);
});

void api.request('hello').then((hello) => handlers.recording({ type: 'recording', on: (hello as { listening?: boolean }).listening }));
