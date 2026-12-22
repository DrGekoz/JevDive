// The always-visible dot at the top of the screen: grey when muted, blue while listening,
// amber while working; it swells with the voice it hears. A click opens the bar.
import type { EngineEvent } from '../shared/ipc';

const api = window.jevdive;
const beacon = document.querySelector<HTMLButtonElement>('.beacon')!;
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
beacon.addEventListener('click', () => api.ui('bar:show'));
void api.request('hello').then((hello) => handlers.recording({ type: 'recording', on: (hello as { listening?: boolean }).listening }));
