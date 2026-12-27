import './fonts';
import './bar.css';
import logo from '../logo.png';
import type { BarMode, EngineEvent } from '../shared/ipc';
import { applyTheme } from './theme';

// JevDive is driven by voice: the microphone is always on, and the bar shows what it heard,
// what it is doing and what it found. There is nothing to type.

const FEED_LINES = 400; // the transcript stays until New Chat; the feed scrolls when it gets long
const api = window.jevdive;
const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;

const root = $('.bar');
const card = $('.card');
const heard = $('.heard');
const typeBox = $<HTMLInputElement>('.ask__type');
const context = $('.context');
const feed = $('.feed');
const confirmBox = $('.confirm');
const confirmText = $('.confirm__text');
const confirmEdit = $<HTMLTextAreaElement>('.confirm__edit');
const answer = $('.answer');
const answerText = $('.answer__text');
const pillStatus = $('.pill__status');
const pillProvider = $('.pill__provider');
$<HTMLImageElement>('.ask__logo').src = logo;

const mics = [...document.querySelectorAll<HTMLButtonElement>('.mic')]; // the bar's and the pill's
const HINTS = { listening: 'Say “Jev” and what you want', muted: 'The microphone is off' };

let mode: BarMode = 'idle';
let listening = false;
let callActive = false;

function setListening(on: boolean): void {
  listening = on;
  root.dataset.listening = String(on);
  for (const mic of mics) {
    mic.setAttribute('aria-pressed', String(on));
    mic.setAttribute('aria-label', on ? 'Turn the microphone off' : 'Turn the microphone on');
    if (!on) mic.style.setProperty('--level', '0');
  }
  heard.dataset.hint = on ? HINTS.listening : HINTS.muted;
  // typing is the quiet way in: the box shows while the microphone is off, and takes the keys
  typeBox.hidden = on;
  if (!on) setTimeout(() => typeBox.focus(), 0);
}

function submitTyped(): void {
  const text = typeBox.value.trim();
  if (!text) return;
  typeBox.value = '';
  api.ui('bar:editing', { editing: false });
  api.command('task.run', { text }); // the same path the microphone feeds: the task starts at once
}

// The bar must never vanish under a half-typed prompt: the main process holds it open while this is true.
typeBox.addEventListener('input', () => api.ui('bar:editing', { editing: typeBox.value.trim().length > 0 }));

typeBox.addEventListener('keydown', (event) => {
  if (event.key !== 'Enter') return;
  event.preventDefault();
  submitTyped();
});

function startWorking(): void {
  clearRun();
  context.hidden = true;
  pillStatus.textContent = 'Looking at the screen';
  setMode('working');
}

function setMode(next: BarMode): void {
  mode = next;
  root.dataset.mode = next;
  confirmBox.hidden = next !== 'confirm';
  answer.hidden = next !== 'done';
  sendLayout();
  if (next === 'confirm') $<HTMLButtonElement>('[data-action="allow"]').focus();
}

function sendLayout(): void {
  api.layout(mode, Math.ceil(card.getBoundingClientRect().height) + 28);
}

function note(kind: string, text: string): void {
  if (!text || feed.lastElementChild?.textContent === text) return;
  const line = document.createElement('li');
  line.dataset.kind = kind;
  line.textContent = text;
  const atBottom = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 24;
  feed.append(line);
  while (feed.children.length > FEED_LINES) feed.firstElementChild?.remove();
  if (atBottom) feed.scrollTop = feed.scrollHeight; // follow the newest line unless the user scrolled up
  pillStatus.textContent = text;
}

function clearRun(): void {
  feed.replaceChildren();
  answerText.textContent = '';
}

function decide(ok: boolean): void {
  const payload: Record<string, string | boolean> = { ok };
  if (!confirmEdit.hidden) payload.text = confirmEdit.value; // the edited text from the Allow gate
  api.command('task.confirm', payload);
  setMode('working');
}

const handlers: Record<string, (event: EngineEvent) => void> = {
  summon: (event) => {
    if (mode === 'working' || mode === 'confirm') return;
    const label = String(event.label ?? '');
    context.textContent = label;
    context.hidden = !label;
    heard.textContent = '';
    setMode('idle'); // the feed and the last answer stay until New Chat
  },
  status: (event) => note('status', String(event.text ?? '')),
  tool: (event) => note('tool', String(event.text ?? '')),
  say: (event) => note('say', String(event.text ?? '')),
  error: (event) => note('error', String(event.text ?? '')),
  confirm: (event) => {
    confirmText.textContent = String(event.text ?? '');
    const editable = Boolean(event.editable);
    confirmEdit.hidden = !editable;
    if (editable) {
      confirmEdit.value = String(event.draft ?? '');
      setTimeout(() => confirmEdit.focus(), 0);
    }
    setMode('confirm');
  },
  recording: (event) => setListening(Boolean(event.on)),
  level: (event) => {
    const level = String(Math.min(Number(event.value) || 0, 0.2));
    for (const mic of mics) mic.style.setProperty('--level', level);
  },
  transcript: (event) => {
    const text = String(event.text ?? '');
    if (event.muted) {
      note('ignored', text); // not meant for JevDive: kept in the context, dimmed here
      return;
    }
    if (mode === 'working' || mode === 'confirm') note('you', text && `“${text}”`); // a change, said mid-task
    else heard.textContent = text;
  },
  working: (event) => {
    if (event.on && mode !== 'working') startWorking();
    if (!event.on && (mode === 'working' || mode === 'confirm')) setMode('done'); // also covers an engine restart
  },
  finished: (event) => {
    const text = String(event.answer ?? '');
    // A reply the engine drew on screen (annotation: text/point/box/circle/arrow) is not printed here;
    // only annotation "none" (or none at all) lands in the bar.
    const onScreen = Boolean(event.annotation) && event.annotation !== 'none';
    answerText.textContent = onScreen ? '' : text;
    answerText.toggleAttribute('hidden', !answerText.textContent);
    setMode('done');
  },
  jev_reply: (event) => {
    const text = String(event.text ?? '');
    if (!text) return;
    if (mode === 'working' || mode === 'confirm') {
      note(event.ok === false ? 'error' : 'say', text); // a task owns the card: say it in the feed
      return;
    }
    answerText.textContent = text;
    answerText.toggleAttribute('hidden', false);
    setMode('done'); // the line being said back when no task was asked for
  },
  call: (event) => {
    callActive = Boolean(event.on);
    root.dataset.call = String(callActive);
    for (const mic of mics) mic.setAttribute('aria-label', callActive ? 'End the call' : listening ? 'Turn the microphone off' : 'Turn the microphone on');
  },
  stt: (event) => {
    const kind = String(event.event ?? '');
    if (kind === 'partial' || kind === 'final') heard.textContent = String(event.text ?? '');
  },
  theme: (event) => applyTheme(event.theme),
  decision: (event) => {
    const phase = String(event.phase ?? '');
    if (phase === 'provider') {
      showProvider(String(event.provider ?? ''));
    } else if (phase === 'provider_switched') {
      const from = PROVIDER_NAMES[String(event.from ?? '')] ?? String(event.from ?? '');
      const to = PROVIDER_NAMES[String(event.to ?? '')] ?? String(event.to ?? '');
      const reason = String(event.reason ?? '').replace(/_/g, ' ');
      showProvider(String(event.to ?? ''));
      note('status', `${from} failed (${reason}) - switched to ${to}`);
    }
  },
};

const PROVIDER_NAMES: Record<string, string> = {
  typesafe: 'Jev',
  drex: 'Drex',
  kev: 'Kev',
  'cua-s1': 'Cua-S1',
  openjev: 'OpenJev',
  mock: 'Mock',
};

function showProvider(id: string): void {
  pillProvider.textContent = id ? (PROVIDER_NAMES[id] ?? id) : '';
  pillProvider.hidden = !id;
}

api.onEvent((event) => handlers[event.type]?.(event));

document.addEventListener('click', (event) => {
  const action = (event.target as HTMLElement).closest<HTMLElement>('[data-action]')?.dataset.action;
  if (action === 'settings') api.ui('settings:open');
  if (action === 'mic') {
    if (callActive) api.command('call.stop'); // the mic button ends a call
    else if (listening) api.command('voice.stop', { cancel: true }); // mute
    else api.command('voice.start');
  }
  if (action === 'stop') api.command('task.stop');
  if (action === 'allow') decide(true);
  if (action === 'deny') decide(false);
  if (action === 'new-chat') {
    api.command('chat.new');
    clearRun();
    heard.textContent = '';
    setMode('idle');
  }
});

document.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape') return;
  if (mode === 'confirm') decide(false);
  else if (mode === 'idle' || mode === 'done') api.ui('bar:hide');
});

// -- drag the bar to move it --------------------------------------------------------
// A press on the card (not on a control) that travels 3 px moves the window with the mouse; the
// main process follows the cursor and remembers the spot for next time.
const DRAG_START = 3;
let downX = 0;
let downY = 0;
let dragging = false;

root.addEventListener('pointerdown', (event) => {
  if (event.button !== 0) return;
  if ((event.target as HTMLElement).closest('button, input, textarea, a')) return; // controls keep their clicks
  downX = event.screenX;
  downY = event.screenY;
  dragging = false;
  root.setPointerCapture(event.pointerId);
});

root.addEventListener('pointermove', (event) => {
  if (!root.hasPointerCapture(event.pointerId)) return;
  if (!dragging) {
    if (Math.abs(event.screenX - downX) < DRAG_START && Math.abs(event.screenY - downY) < DRAG_START) return;
    dragging = true;
    api.ui('bar:drag-start', { x: event.screenX, y: event.screenY });
    return;
  }
  // Every move is sent on: the window is moved to the cursor as it travels, so the card stays under it.
  api.ui('bar:drag-move', { x: event.screenX, y: event.screenY });
});

function release(event: PointerEvent): void {
  if (root.hasPointerCapture(event.pointerId)) root.releasePointerCapture(event.pointerId);
  if (dragging) api.ui('bar:drag-end');
  dragging = false;
}

root.addEventListener('pointerup', release);
root.addEventListener('pointercancel', release);
// A drag that ends outside the card still lands here.
window.addEventListener('pointerup', (event) => {
  if (dragging) release(event);
});
// A window that loses the pointer mid-drag must not leave the bar glued to the cursor.
window.addEventListener('blur', () => {
  if (!dragging) return;
  dragging = false;
  api.ui('bar:drag-end');
});

new ResizeObserver(sendLayout).observe(card);
setListening(false);
setMode('idle');
// The engine may have opened the microphone before this page loaded.
void api.request('hello').then((hello) => {
  const state = hello as { listening?: boolean; theme?: string };
  setListening(Boolean(state.listening));
  applyTheme(state.theme);
});
