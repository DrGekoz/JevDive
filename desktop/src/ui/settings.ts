import './fonts';
import './settings.css';
import logo from '../logo.png';
import { applyTheme } from './theme';
import { initDecisionTab, loadDecision, onDecisionEvent } from './decision';
import { initLlmChain, loadLlmChain, onLlmEvent } from './llm';
import { initVoiceTab, loadVoice, onVoiceEvent } from './voice';
import type { EngineEvent, MagnitudeInstalled, MagnitudeRecommendation, MagnitudeRow, MagnitudeStatus, Provider, Settings, SetupComponent, SetupStatus, UpdateStatus } from '../shared/ipc';

const INSTALL: Record<string, string> = {
  chatgpt: 'https://github.com/openai/codex',
  opencode: 'https://opencode.ai',
  'gemini-cli': 'https://github.com/google-gemini/gemini-cli',
};
const LEAD: Record<Provider['kind'], string> = {
  plan: 'Uses the subscription you already pay for through its official command-line tool. No API key and no extra bill. Slower per step than an API key.',
  api: 'Pay per use with an API key from the provider. The fastest option.',
  local: 'Runs on this PC with no account. Needs a vision model and a decent GPU.',
};
const GROUPS: [Provider['kind'], string][] = [
  ['plan', 'A plan you already have'],
  ['local', 'On this PC'],
  ['api', 'API key'],
];
const TABS = ['general', 'decision', 'llm', 'voice'] as const;
type Tab = (typeof TABS)[number];
const TAB_KEY = 'jevdive.settings.tab';

const api = window.jevdive;
const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
const form = $<HTMLFormElement>('.layout');
const nav = $('.providers');
const keyInput = $<HTMLInputElement>('#api_key');
const modelInput = $<HTMLInputElement>('#model');
const baseInput = $<HTMLInputElement>('#base_url');
const speed = $<HTMLInputElement>('#mouse_speed');
const hotkey = $<HTMLInputElement>('#hotkey');
const stopKey = $<HTMLInputElement>('#stop_key');
const microphone = $<HTMLSelectElement>('#microphone');
const message = $('.message');
const providerDetail = $<HTMLElement>('#panel-llm .detail');
const magBox = $<HTMLElement>('.mag');
const setupList = $<HTMLUListElement>('.setup__list');
const setupTotal = $<HTMLElement>('.setup__total');
const setupAll = $<HTMLButtonElement>('[data-action="setup-all"]');
const updateChip = $<HTMLButtonElement>('#update-chip');
const updateChipVersion = $('#update_chip_version');
const updateChipState = $('#update_chip_state');
const tabButtons = [...document.querySelectorAll<HTMLButtonElement>('.tab')];
const panels = [...document.querySelectorAll<HTMLElement>('.panel')];
$<HTMLImageElement>('.top__logo').src = logo;

let settings: Settings | null = null;
let setup: SetupStatus | null = null;
let selected: Provider;

const STATE_LABEL: Record<SetupComponent['state'], string> = {
  installed: 'Installed',
  missing: 'Not installed',
  busy: 'Installing',
  error: 'Failed',
  later: 'Later',
};

function bytes(count: number): string {
  if (count < 1024) return `${count} B`;
  const units = ['KB', 'MB', 'GB'];
  let value = count / 1024;
  let unit = 0;
  while (value >= 999.5 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(1)} ${units[unit]}`;
}

function say(text: string, tone: 'ok' | 'error' | '' = ''): void {
  message.textContent = text;
  message.dataset.tone = tone;
}

function speedLabel(value: number): string {
  if (value === 0) return 'instant';
  return value < 0.25 ? 'quick' : value < 0.5 ? 'easy to follow' : 'slow';
}

/** bill_boerst -> Bill Boerst */
const voiceLabel = (name: string) => name.replace(/(^|_)(\w)/g, (_, gap: string, letter: string) => (gap && ' ') + letter.toUpperCase());
export { voiceLabel };

// -- the update chip in the footer ----------------------------------------------

/** The bottom-left chip: this build's version and whether a newer release is on GitHub. */
function renderUpdateChip(status: UpdateStatus): void {
  updateChipVersion.textContent = `v${status.current}`;
  if (status.available && status.latest) {
    updateChipState.textContent = `Update available — v${status.latest}`;
    updateChipState.dataset.tone = 'available';
  } else if (status.state === 'checking' && !status.checked_at) {
    updateChipState.textContent = 'Checking for updates…';
    updateChipState.dataset.tone = '';
  } else {
    updateChipState.textContent = 'Up to date';
    updateChipState.dataset.tone = '';
  }
  updateChip.title = status.available
    ? `JevDive ${status.latest} is ready to install — click to update`
    : 'Up to date — click for the release changelogs';
}

// -- tabs ---------------------------------------------------------------------

function showTab(tab: Tab, focus = false): void {
  for (const button of tabButtons) {
    const on = button.dataset.tab === tab;
    button.setAttribute('aria-selected', String(on));
    button.tabIndex = on ? 0 : -1;
    if (on && focus) button.focus();
  }
  for (const panel of panels) panel.hidden = panel.id !== `panel-${tab}`;
  try {
    localStorage.setItem(TAB_KEY, tab);
  } catch {
    // A locked-down storage only costs us the remembered tab.
  }
}

function storedTab(): Tab | null {
  try {
    const value = localStorage.getItem(TAB_KEY);
    return TABS.includes(value as Tab) ? (value as Tab) : null;
  } catch {
    return null;
  }
}

tabButtons.forEach((button, index) => {
  button.addEventListener('click', () => showTab(button.dataset.tab as Tab));
  button.addEventListener('keydown', (event) => {
    const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = tabButtons[(index + step + tabButtons.length) % tabButtons.length];
    showTab(next.dataset.tab as Tab, true);
  });
});

// -- LLM providers ------------------------------------------------------------

function renderNav(): void {
  if (!settings) return;
  nav.replaceChildren();
  for (const [kind, title] of GROUPS) {
    const heading = document.createElement('h3');
    heading.textContent = title;
    nav.append(heading);
    // JevDive Inference heads the On this PC group: it is the engine the other local rows are judged against.
    const group = settings.providers
      .filter((p) => p.kind === kind)
      .sort((a, b) => Number(b.id === 'magnitude') - Number(a.id === 'magnitude'));
    for (const provider of group) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'provider';
      button.dataset.id = provider.id;
      button.setAttribute('aria-current', String(provider.id === selected.id));
      const name = document.createElement('span');
      name.className = 'provider__name';
      name.textContent = provider.label;
      button.append(name);
      const ready = provider.kind === 'plan' ? provider.installed : provider.kind === 'api' ? provider.has_key : false;
      if (provider.kind !== 'local') {
        const mark = document.createElement('span');
        mark.className = ready ? 'provider__mark' : 'provider__mark provider__mark--off';
        mark.textContent = ready ? (provider.kind === 'plan' ? 'installed' : 'key saved') : provider.kind === 'plan' ? 'not installed' : '';
        button.append(mark);
      }
      nav.append(button);
    }
  }
}

function select(provider: Provider): void {
  selected = provider;
  const current = provider.id === settings?.config.provider;
  form.dataset.kind = provider.kind;
  providerDetail.querySelector<HTMLElement>('.detail__title')!.textContent = provider.label;
  providerDetail.querySelector<HTMLElement>('.detail__lead')!.textContent = LEAD[provider.kind];
  modelInput.value = current ? (settings?.config.model ?? '') : '';
  modelInput.placeholder = provider.default_model || 'Default model';
  baseInput.value = current ? (settings?.config.base_url ?? '') : '';
  baseInput.placeholder = provider.base_url || 'https://';
  keyInput.value = '';
  keyInput.placeholder = provider.has_key ? 'Saved in your credential store. Paste a new key to replace it.' : 'Paste your key';
  $<HTMLDataListElement>('#models').replaceChildren();

  const help = providerDetail.querySelector<HTMLElement>('.key-help')!;
  help.replaceChildren();
  const site = provider.help.split(/\s+/)[0];
  if (site && site.includes('.')) {
    const link = document.createElement('a');
    link.href = `https://${site}`;
    link.target = '_blank';
    link.rel = 'noreferrer';
    link.textContent = site;
    help.append('Get a key at ', link, provider.help.slice(site.length));
  } else help.textContent = provider.help;

  if (provider.kind === 'plan') {
    const badge = providerDetail.querySelector<HTMLElement>('.badge')!;
    badge.textContent = provider.installed ? 'Installed' : 'Not installed';
    badge.className = provider.installed ? 'badge' : 'badge badge--off';
    providerDetail.querySelector<HTMLAnchorElement>('.detail__install')!.href = INSTALL[provider.id] ?? 'https://drgekoz.github.io/JevDive/';
    providerDetail.querySelector<HTMLElement>('.sign-in')!.textContent = provider.sign_in;
  }
  magBox.hidden = provider.id !== 'magnitude';
  if (provider.id === 'magnitude') void loadMagnitude();
  renderNav();
  say('');
}

// -- Magnitude (this PC) ------------------------------------------------------

function magLine(text: string, tone: 'ok' | 'error' | '' = ''): void {
  const line = magBox.querySelector<HTMLElement>('.mag__message')!;
  line.textContent = text;
  line.dataset.tone = tone;
}

function contextLabel(tokens?: number): string {
  return tokens ? `${Math.round(tokens / 1024)}k ctx` : '';
}

/** Where a model sits while it runs: GPU, RAM (offload) and disk (streaming). */
function placementLabel(entry: { device_bytes?: number; host_bytes?: number; disk_bytes?: number }): string {
  const parts: string[] = [];
  if (entry.device_bytes) parts.push(`GPU ${bytes(entry.device_bytes)}`);
  if (entry.host_bytes) parts.push(`RAM ${bytes(entry.host_bytes)}`);
  if (entry.disk_bytes) parts.push(`disk ${bytes(entry.disk_bytes)}`);
  return parts.join(' + ');
}

function fitsNowBadge(entry: { device_bytes?: number; loaded?: boolean }, free: number | null): HTMLElement | null {
  if (entry.loaded || free === null) return null;
  const needed = (entry.device_bytes ?? 0) / 1024 ** 3;
  if (needed <= free) return null;
  const badge = document.createElement('span');
  badge.className = 'badge badge--off mag__tight';
  badge.textContent = `needs ${needed.toFixed(1)} GB, ${free.toFixed(1)} GB free`;
  badge.title = 'Not enough free VRAM for this model right now (the local decision model or another JevDive Inference model is using it)';
  return badge;
}

function magInstalledRow(model: MagnitudeInstalled, free: number | null = null): HTMLLIElement {
  const row = document.createElement('li');
  row.className = 'dp__row';
  row.dataset.id = model.id;
  const head = document.createElement('div');
  head.className = 'dp__head';
  const name = document.createElement('span');
  name.className = 'dp__name';
  name.textContent = model.variant ? `${model.name} · ${model.variant}` : model.name;
  head.append(name);
  if (model.tok_s) {
    const speed = document.createElement('span');
    speed.className = 'badge';
    speed.textContent = `${Math.round(model.tok_s)} tok/s`;
    speed.title = 'Estimated decode speed on this PC at about 25k tokens of context';
    head.append(speed);
  }
  const state = document.createElement('span');
  state.className = model.state === 'Ready' ? 'badge' : 'badge badge--off';
  state.textContent = model.state || 'Unknown';
  head.append(state);
  if (model.loaded) {
    const loaded = document.createElement('span');
    loaded.className = 'badge mag__loaded';
    loaded.textContent = 'Loaded';
    head.append(loaded);
  } else if (model.state === 'Ready') {
    const use = document.createElement('button');
    use.type = 'button';
    use.className = 'btn btn--small';
    use.dataset.action = 'mag-load';
    use.dataset.id = model.id;
    use.textContent = 'Load';
    use.disabled = fitsNowBadge(model, free) !== null;
    head.append(use);
  }
  const tight = fitsNowBadge(model, free);
  if (tight) head.append(tight);
  row.append(head);
  const facts: string[] = [];
  if (model.size_bytes) facts.push(bytes(model.size_bytes));
  const where = placementLabel(model);
  if (where) facts.push(where);
  const ctx = contextLabel(model.context_tokens);
  if (ctx) facts.push(ctx);
  if (facts.length) {
    const note = document.createElement('p');
    note.className = 'dp__model';
    note.textContent = facts.join(' · ');
    row.append(note);
  }
  return row;
}

function magCatalogRow(entry: MagnitudeRow, free: number | null = null): HTMLLIElement {
  const row = document.createElement('li');
  row.className = 'dp__row';
  row.dataset.id = entry.id;
  const head = document.createElement('div');
  head.className = 'dp__head';
  const name = document.createElement('span');
  name.className = 'dp__name';
  name.textContent = entry.variant ? `${entry.name} · ${entry.variant}` : entry.name;
  if (entry.description) name.title = entry.description;
  head.append(name);
  if (entry.tok_s) {
    const speed = document.createElement('span');
    speed.className = 'badge';
    speed.textContent = `${Math.round(entry.tok_s)} tok/s`;
    speed.title = 'Estimated decode speed on this PC at about 25k tokens of context';
    head.append(speed);
  }
  const tight = fitsNowBadge(entry, free);
  if (tight) head.append(tight);
  if (entry.installed) {
    const installed = document.createElement('span');
    installed.className = 'badge badge--off';
    installed.textContent = 'Installed';
    head.append(installed);
  } else {
    const download = document.createElement('button');
    download.type = 'button';
    download.className = 'btn btn--small';
    download.dataset.action = 'mag-pull';
    download.dataset.id = entry.id;
    download.textContent = 'Download';
    download.disabled = tight !== null; // it would not fit beside what is already loaded
    download.title = tight ? 'Not enough free VRAM right now' : '';
    head.append(download);
  }
  row.append(head);
  const facts: string[] = [];
  if (entry.params_b) facts.push(entry.active_params_b ? `${entry.active_params_b}B active / ${entry.params_b}B` : `${entry.params_b}B`);
  if (entry.download_bytes) facts.push(bytes(entry.download_bytes));
  const where = placementLabel(entry);
  if (where) facts.push(where);
  const ctx = contextLabel(entry.context_tokens);
  if (ctx) facts.push(ctx);
  if (entry.residency === 'Streamed') facts.push('streams from RAM and disk');
  if (facts.length) {
    const note = document.createElement('p');
    note.className = 'dp__model';
    note.textContent = facts.join(' · ');
    row.append(note);
  }
  return row;
}

async function loadMagnitude(): Promise<void> {
  try {
    const state = (await api.request('magnitude.status')) as MagnitudeStatus;
    const installed = state.running ? ((await api.request('magnitude.installed')) as MagnitudeInstalled[]) : [];
    const fits = state.running ? ((await api.request('magnitude.recommend', { vision: true })) as MagnitudeRecommendation) : { recommended: [], does_not_fit: 0 };
    const statusLine = magBox.querySelector<HTMLElement>('.mag__status')!;
    statusLine.textContent = state.running
      ? `engine ${state.version || '?'} · ${state.active_model || 'no model loaded'}`
      : 'not running';
    const free = state.free_vram_gb ?? null;
    const loaded = installed.find((model) => model.loaded);
    const note = magBox.querySelector<HTMLElement>('.mag__note')!;
    note.replaceChildren();
    if (state.vram_gb) {
      note.append(`${state.vram_gb.toFixed(1)} GB VRAM`);
      if (free !== null) {
        const badge = document.createElement('span');
        badge.className = free < 1 ? 'badge badge--off mag__fits' : 'badge mag__fits';
        badge.textContent = `${free.toFixed(1)} GB free right now`;
        note.append(' · ', badge);
      }
      if (state.decision_vram_gb) note.append(` · local decision model using ${state.decision_vram_gb} GB`);
      else note.append(' · no local decision model running');
      if (loaded) note.append(` · ${loaded.name} loaded`);
    } else if (!state.installed) note.textContent = 'JevDive Inference is not installed yet: run Setup to add it.';
    const installedList = magBox.querySelector<HTMLUListElement>('.mag__installed')!;
    installedList.replaceChildren(
      ...installed.map((model) => magInstalledRow(model, free)),
      ...(installed.length ? [] : [Object.assign(document.createElement('li'), { className: 'dp__empty', textContent: state.running ? 'No models installed yet.' : 'Start the engine to see its models.' })]),
    );
    const catalogList = magBox.querySelector<HTMLUListElement>('.mag__catalog')!;
    catalogList.replaceChildren(
      ...fits.recommended.map((entry) => magCatalogRow(entry, free)),
      ...(fits.recommended.length
        ? []
        : [Object.assign(document.createElement('li'), { className: 'dp__empty', textContent: state.running ? 'The engine has not assessed the catalog for this PC yet.' : 'Start the engine to see what fits this PC.' })]),
    );
    const count = magBox.querySelector<HTMLElement>('.mag__count')!;
    count.textContent = fits.recommended.length
      ? `${fits.recommended.length} fit this PC, ${fits.does_not_fit} do not · fastest first`
      : '';
  } catch (error) {
    magLine((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

// -- Setup (General > This PC) ------------------------------------------------

function setupRow(c: SetupComponent): HTMLLIElement {
  const row = document.createElement('li');
  row.className = 'setup__row';
  row.dataset.id = c.id;
  row.dataset.state = c.state;

  const head = document.createElement('div');
  head.className = 'setup__head';
  const name = document.createElement('span');
  name.className = 'setup__name';
  name.textContent = c.label;
  if (c.version) {
    const version = document.createElement('span');
    version.className = 'setup__version';
    version.textContent = c.version;
    name.append(' ', version);
  }
  const badge = document.createElement('span');
  badge.className = c.state === 'installed' ? 'badge' : 'badge badge--off';
  badge.textContent = STATE_LABEL[c.state];
  head.append(name, badge);
  if (c.state === 'missing' || c.state === 'error') {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn btn--small';
    button.dataset.action = 'setup-install';
    button.dataset.id = c.id;
    button.textContent = c.state === 'error' ? 'Retry' : 'Install';
    head.append(button);
  }

  const what = document.createElement('p');
  what.className = 'setup__what';
  what.textContent = c.what;

  const bar = document.createElement('progress');
  bar.className = 'setup__bar';
  bar.max = 100;
  bar.value = 0;
  bar.hidden = true;

  const detail = document.createElement('p');
  detail.className = 'setup__detail';
  if (c.state === 'error') detail.textContent = c.error;
  else if (c.state === 'installed') detail.textContent = `${bytes(c.disk_bytes)} on disk`;
  else if (c.kind === 'zip') detail.textContent = `${bytes(c.download_bytes)} download`;

  row.append(head, what, bar, detail);
  return row;
}

function renderSetup(): void {
  if (!setup) return;
  setupList.replaceChildren(...setup.components.map(setupRow));
  setupTotal.textContent = `${bytes(setup.total_bytes)} in ${setup.root}`;
  setupAll.disabled = setup.busy !== null || setup.components.every((c) => c.kind === 'later' || c.state === 'installed');
}

async function loadSetup(): Promise<void> {
  try {
    setup = (await api.request('setup.status')) as SetupStatus;
    renderSetup();
  } catch (error) {
    say(`Setup is not answering: ${(error as Error).message}`, 'error');
  }
}

function installComponent(id: string): void {
  for (const button of setupList.querySelectorAll<HTMLButtonElement>('[data-action="setup-install"]')) button.disabled = true;
  setupAll.disabled = true;
  api.command('setup.install', { component: id });
  say(id === 'all' ? 'Installing everything JevDive needs…' : 'Installing…');
}

function onSetupEvent(event: EngineEvent): void {
  const id = String(event.id ?? '');
  const row = setupList.querySelector<HTMLElement>(`.setup__row[data-id="${CSS.escape(id)}"]`);
  if (!row) return;
  const state = String(event.state ?? '');
  const badge = row.querySelector<HTMLElement>('.badge')!;
  const bar = row.querySelector<HTMLProgressElement>('.setup__bar')!;
  const detail = row.querySelector<HTMLElement>('.setup__detail')!;
  if (state === 'downloading') {
    const total = Number(event.total) || 0;
    const done = Number(event.done) || 0;
    row.dataset.state = 'busy';
    badge.textContent = total ? `${Math.floor((done * 100) / total)}%` : 'Downloading';
    bar.hidden = false;
    bar.value = total ? (done * 100) / total : 0;
    detail.textContent = total ? `${bytes(done)} of ${bytes(total)}` : '';
  } else if (state === 'verifying' || state === 'extracting' || state === 'installing' || state === 'starting') {
    row.dataset.state = 'busy';
    badge.textContent = state[0].toUpperCase() + state.slice(1);
    bar.hidden = true;
    detail.textContent = String(event.text ?? '');
  } else if (state === 'done' || state === 'installed') {
    row.dataset.state = 'installed';
    badge.className = 'badge';
    badge.textContent = 'Installed';
    bar.hidden = true;
    detail.textContent = '';
    void loadSetup();
  } else if (state === 'error') {
    row.dataset.state = 'error';
    badge.textContent = 'Failed';
    bar.hidden = true;
    detail.textContent = String(event.text ?? 'Failed');
    void loadSetup();
  }
}

// -- fields -------------------------------------------------------------------

async function loadMicrophones(chosen: string): Promise<void> {
  let names: string[] = [];
  try {
    names = (await api.request('microphones.list')) as string[];
  } catch {
    names = []; // voice support missing: the default choice still saves fine
  }
  const options = [Object.assign(document.createElement('option'), { value: '', textContent: 'System default' })];
  for (const name of names) options.push(Object.assign(document.createElement('option'), { value: name, textContent: name }));
  if (chosen && !names.includes(chosen)) {
    // Keep a saved choice that is currently unplugged instead of silently dropping it.
    options.push(Object.assign(document.createElement('option'), { value: chosen, textContent: `${chosen} (not connected)` }));
  }
  microphone.replaceChildren(...options);
  microphone.value = chosen;
}

const MODIFIER_KEYS = new Set(['Control', 'Alt', 'Shift', 'Meta']);

/** pynput's form, <ctrl>+<alt>+o, shown as Ctrl + Alt + O. */
function setHotkey(value: string): void {
  hotkey.dataset.value = value;
  hotkey.value = value
    .split('+')
    .filter(Boolean)
    .map((part) => part.replace(/[<>]/g, ''))
    .map((part) => (part === 'cmd' ? 'Win' : part.length === 1 ? part.toUpperCase() : part[0].toUpperCase() + part.slice(1)))
    .join(' + ');
}

function keyName(event: KeyboardEvent): string | null {
  const { code } = event;
  if (/^Key[A-Z]$/.test(code)) return code.slice(3).toLowerCase();
  if (/^Digit\d$/.test(code)) return code.slice(5);
  if (/^F\d{1,2}$/.test(code)) return `<${code.toLowerCase()}>`;
  const named: Record<string, string> = { Space: '<space>', Enter: '<enter>', Tab: '<tab>', Backquote: '`', Slash: '/', Period: '.', Comma: ',' };
  return named[code] ?? null;
}

hotkey.addEventListener('keydown', (event) => {
  if (event.key === 'Tab') return;
  event.preventDefault();
  if (MODIFIER_KEYS.has(event.key)) return;
  const key = keyName(event);
  const mods = [event.ctrlKey && '<ctrl>', event.altKey && '<alt>', event.shiftKey && '<shift>', event.metaKey && '<cmd>'].filter(Boolean);
  if (!key || !mods.length) {
    say('Hold Ctrl, Alt, Shift or Win and press a letter, number, F-key or Space.', 'error');
    return;
  }
  setHotkey([...mods, key].join('+'));
  say('New shortcut. Save to use it.');
});

const STOP_NAMES: Record<string, string> = {
  Escape: 'esc',
  Tab: 'tab',
  ' ': 'space',
  Enter: 'enter',
  Backspace: 'backspace',
  Delete: 'delete',
  Insert: 'insert',
  Home: 'home',
  End: 'end',
  PageUp: 'page_up',
  PageDown: 'page_down',
  ArrowUp: 'up',
  ArrowDown: 'down',
  ArrowLeft: 'left',
  ArrowRight: 'right',
  Pause: 'pause',
  PrintScreen: 'print_screen',
  ScrollLock: 'scroll_lock',
  CapsLock: 'caps_lock',
  NumLock: 'num_lock',
  ContextMenu: 'menu',
};

/** The stop key is one key, pressed twice: Esc, an F-key, a letter or a digit. */
function stopKeyName(event: KeyboardEvent): string | null {
  if (/^F\d{1,2}$/.test(event.key)) return event.key.toLowerCase();
  if (STOP_NAMES[event.key]) return STOP_NAMES[event.key];
  if (event.key.length === 1 && !event.ctrlKey && !event.altKey && !event.metaKey) return event.key.toLowerCase();
  return null;
}

function prettyKey(key: string): string {
  if (/^f\d{1,2}$/.test(key)) return key.toUpperCase();
  if (key.length === 1) return key.toUpperCase();
  return key
    .split('_')
    .map((word) => word[0].toUpperCase() + word.slice(1))
    .join(' ');
}

function setStopKey(value: string): void {
  stopKey.dataset.value = value;
  stopKey.value = prettyKey(value);
}

stopKey.addEventListener('keydown', (event) => {
  if (event.key === 'Tab') return;
  event.preventDefault();
  if (MODIFIER_KEYS.has(event.key)) return;
  const key = stopKeyName(event);
  if (!key) {
    say('Press one key: Esc, an F-key, a letter or a digit.', 'error');
    return;
  }
  setStopKey(key);
  say('New stop key. Save to use it.');
});

async function fetchModels(): Promise<void> {
  // JevDive Inference cannot list anything until its engine is up: say so instead of the engine's own error.
  if (selected.id === 'magnitude') {
    const state = (await api.request('magnitude.status').catch(() => null)) as MagnitudeStatus | null;
    if (!state?.running) {
      say('Start Engine First', 'error');
      return;
    }
  }
  say('Asking the provider for its models…');
  try {
    const models = (await api.request('models.list', {
      provider: selected.id,
      api_key: keyInput.value,
      base_url: baseInput.value,
    })) as string[];
    const list = $<HTMLDataListElement>('#models');
    list.replaceChildren(...models.map((id) => Object.assign(document.createElement('option'), { value: id })));
    say(models.length ? `${models.length} models. Start typing to pick one.` : 'The provider listed no models.', models.length ? 'ok' : '');
  } catch (error) {
    say(`Could not list models: ${(error as Error).message}`, 'error');
  }
}

function currentTheme(): string {
  return document.querySelector<HTMLInputElement>('input[name="theme"]:checked')?.value ?? settings!.config.theme;
}

async function load(): Promise<void> {
  const loaded = (await api.request('settings.get')) as Settings;
  settings = loaded;
  const { config } = loaded;
  applyTheme(config.theme);
  speed.value = String(config.mouse_speed);
  $('#speed_out').textContent = speedLabel(config.mouse_speed);
  $<HTMLInputElement>('#confirm_all_actions').checked = config.confirm_all_actions;
  $<HTMLInputElement>('#grab_selection').checked = config.grab_selection;
  $<HTMLInputElement>('#wake_word').checked = config.wake_word;
  $<HTMLInputElement>('#speak_captions').checked = config.speak_captions;
  $<HTMLInputElement>('#speak_captions').disabled = !loaded.can_speak;
  $('#speak_missing').hidden = loaded.can_speak;
  $('.voices').hidden = !loaded.can_speak && !loaded.voices.length;
  $<HTMLTextAreaElement>('#instructions').value = config.instructions;
  $<HTMLInputElement>('#voice_allow_words').value = config.voice_allow_words ?? '';
  $<HTMLInputElement>('#voice_deny_words').value = config.voice_deny_words ?? '';
  $<HTMLInputElement>('#gate_threshold').value = String(config.gate_threshold ?? 0.6);
  await loadMicrophones(config.microphone ?? '');
  setHotkey(loaded.hotkey);
  setStopKey(config.stop_key);
  const themeRadio = document.querySelector<HTMLInputElement>(`input[name="theme"][value="${CSS.escape(config.theme)}"]`);
  if (themeRadio) themeRadio.checked = true;
  select(loaded.providers.find((p) => p.id === config.provider) ?? loaded.providers[0]);
  if (!loaded.ready) say('Pick a provider and save to get started.');
  await loadSetup();
  // Nothing installed yet: land on General so Install everything is the first thing in view.
  if (setup && setup.components.some((c) => c.kind !== 'later' && c.state !== 'installed')) showTab('general');
  void loadDecision();
  void loadLlmChain();
  void loadVoice();
}

async function save(): Promise<void> {
  const button = $<HTMLButtonElement>('button[type="submit"]');
  button.disabled = true;
  say('Saving…');
  try {
    const result = (await api.request('settings.save', {
      provider: selected.id,
      model: modelInput.value,
      base_url: baseInput.value,
      api_key: keyInput.value,
      mouse_speed: Number(speed.value),
      confirm_all_actions: $<HTMLInputElement>('#confirm_all_actions').checked,
      grab_selection: $<HTMLInputElement>('#grab_selection').checked,
      wake_word: $<HTMLInputElement>('#wake_word').checked,
      speak_captions: $<HTMLInputElement>('#speak_captions').checked,
      speaker_voice: document.querySelector<HTMLInputElement>('input[name="voice"]:checked')?.value ?? settings!.config.speaker_voice,
      instructions: $<HTMLTextAreaElement>('#instructions').value,
      microphone: microphone.value,
      hotkey: hotkey.dataset.value ?? '',
      stop_key: stopKey.dataset.value ?? '',
      theme: currentTheme(),
      voice_allow_words: $<HTMLInputElement>('#voice_allow_words').value,
      voice_deny_words: $<HTMLInputElement>('#voice_deny_words').value,
      gate_threshold: Number($<HTMLInputElement>('#gate_threshold').value),
    })) as { ready: boolean };
    await load();
    say(
      result.ready ? 'Saved. Press the hotkey and tell JevDive what to do.' : selected.kind === 'plan' ? 'Saved. Install the tool and sign in, then it is ready.' : 'Saved, but this provider still needs a key.',
      result.ready ? 'ok' : 'error',
    );
  } catch (error) {
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  } finally {
    button.disabled = false;
  }
}

// Voices are the Voice tab's own: voice.ts renders them and swapping one restarts the model there.

// The theme radio previews at once; Save keeps it.
document.querySelector('.themes__list')!.addEventListener('change', (event) => {
  const input = event.target as HTMLInputElement;
  if (input.name !== 'theme') return;
  applyTheme(input.value);
  say('Theme applied. Save to keep it.');
});

api.onEvent((event) => {
  if (event.type === 'updates') {
    renderUpdateChip(event as unknown as UpdateStatus);
    return;
  }
  if (event.type === 'kev' && !magBox.hidden) void loadMagnitude(); // a decision model started or stopped: refit the VRAM badge
  if (onDecisionEvent(event)) return;
  if (onLlmEvent(event)) return;
  if (onVoiceEvent(event)) return;
  if (event.type === 'setup') {
    onSetupEvent(event);
    return;
  }
  if (event.type === 'theme') {
    applyTheme(event.theme);
    return;
  }
  if (event.type === 'magnitude') {
    magLine(String(event.text ?? event.state ?? ''), event.state === 'error' ? 'error' : '');
    if (event.state === 'done' || event.state === 'downloaded' || event.state === 'loaded' || event.state === 'stopped') void loadMagnitude();
    return;
  }
  if (event.type !== 'preview') return;
  const voice = document.querySelector<HTMLElement>(`.voice[data-voice="${CSS.escape(String(event.voice))}"]`);
  if (voice) voice.dataset.state = String(event.state);
});

nav.addEventListener('click', (event) => {
  const id = (event.target as HTMLElement).closest<HTMLElement>('.provider')?.dataset.id;
  const provider = settings?.providers.find((p) => p.id === id);
  if (provider) select(provider);
});

document.addEventListener('click', (event) => {
  const action = (event.target as HTMLElement).closest<HTMLElement>('[data-action]')?.dataset.action;
  if (!settings && action !== 'close' && action !== 'update-chip') return;
  if (action === 'fetch') void fetchModels();
  if (action === 'close') api.ui('settings:close');
  if (action === 'update-chip') api.ui('updates:open'); // the update window: the update itself, or the changelogs when up to date
  if (action === 'forget') {
    api.command('chat.new');
    say('Forgotten. The next task starts a new conversation.', 'ok');
  }
  if (action === 'copy') void navigator.clipboard.writeText(selected.sign_in).then(() => say('Copied. Paste it in a terminal.', 'ok'));
  if (action === 'setup-all') {
    installComponent('all');
    // The button is at the top: bring the rows and their progress into view.
    setupList.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  if (action === 'mag-start') void api.request('magnitude.start').then(() => loadMagnitude());
  if (action === 'mag-stop') void api.request('magnitude.stop').then(() => loadMagnitude());
  if (action === 'mag-refresh') void loadMagnitude();
  if (action === 'mag-pull') {
    const id = (event.target as HTMLElement).closest<HTMLElement>('[data-id]')?.dataset.id ?? '';
    void api.request('magnitude.pull', { model_id: id }).then(() => magLine(`Downloading ${id}…`));
  }
  if (action === 'mag-load') {
    const id = (event.target as HTMLElement).closest<HTMLElement>('[data-id]')?.dataset.id ?? '';
    void api.request('magnitude.load', { model_id: id }).then(() => magLine(`Loading ${id}…`));
  }
  if (action === 'setup-install') installComponent((event.target as HTMLElement).closest<HTMLElement>('[data-id]')?.dataset.id ?? 'all');
});

speed.addEventListener('input', () => ($('#speed_out').textContent = speedLabel(Number(speed.value))));
form.addEventListener('submit', (event) => {
  event.preventDefault();
  if (settings) void save();
});

initDecisionTab(say);
initLlmChain(say);
initVoiceTab(say);
showTab(storedTab() ?? 'general');
void api
  .request('updates.status')
  .then((answer) => renderUpdateChip(answer as UpdateStatus))
  .catch(() => undefined);
void load().catch((error) => say(`The engine is not answering: ${(error as Error).message}`, 'error'));
