import './fonts';
import './settings.css';
import logo from '../logo.png';
import { applyTheme } from './theme';
import { initDecisionTab, loadDecision, onDecisionEvent } from './decision';
import { addChainEntry, initLlmChain, loadLlmChain, onLlmEvent, setChainProvider } from './llm';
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
// A local model being loaded right now: its row shows a chip, a bar and a percentage until it is Ready.
const magLoading = new Map<string, { percent: number; stage: string }>();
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
let kevActive = false; // the Kev decision server is running: the Kev row's chip reads Active
let selected: Provider;
let baseModels: string[] = []; // models downloaded through JevDive Inference: the default Model list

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

/** True when the Base URL box holds something other than this provider's own endpoint. */
function isCustomEndpoint(provider: Provider): boolean {
  const value = baseInput.value.trim().replace(/\/+$/, '');
  const preset = (provider.base_url || '').trim().replace(/\/+$/, '');
  return Boolean(value) && (!preset || value !== preset);
}

function setModelOptions(ids: string[]): void {
  const list = $<HTMLDataListElement>('#models');
  list.replaceChildren(...ids.map((id) => Object.assign(document.createElement('option'), { value: id })));
}

function modelNote(text: string): void {
  const note = $<HTMLElement>('#model_note');
  note.textContent = text;
  note.hidden = !text;
}

/** The Model list without a custom endpoint: what JevDive Inference has downloaded on this PC. */
async function loadDownloadedModels(provider: Provider): Promise<void> {
  if (provider.id !== 'magnitude') {
    baseModels = [];
    setModelOptions([]);
    modelNote('');
    return;
  }
  try {
    const state = (await api.request('magnitude.status')) as MagnitudeStatus;
    if (state.running) {
      const installed = (await api.request('magnitude.installed')) as MagnitudeInstalled[];
      baseModels = installed.map((model) => model.id);
    } else {
      baseModels = [];
    }
  } catch {
    baseModels = [];
  }
  if (selected.id === provider.id && !isCustomEndpoint(provider)) {
    setModelOptions(baseModels);
    modelNote(
      baseModels.length
        ? `${baseModels.length} model${baseModels.length === 1 ? '' : 's'} downloaded in JevDive Inference - pick one.`
        : stateHint(),
    );
  }
}

function stateHint(): string {
  return 'No models downloaded yet: download one under JevDive Inference above, or type a model name.';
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
  modelNote('');
  setModelOptions([]);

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
  setChainProvider(provider.id);
  if (provider.id === 'magnitude') void loadMagnitude();
  else void loadDownloadedModels(provider);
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

interface MagPeaks {
  size: number;
  speed: number;
  context: number;
  params: number;
}

/** One dot-point stat: label, a bar at value/peak of the page's best, and the value. */
function statRow(label: string, value: string, share: number | null): HTMLLIElement {
  const item = document.createElement('li');
  item.className = share === null ? 'stat stat--plain' : 'stat';
  const name = document.createElement('span');
  name.className = 'stat__label';
  name.textContent = label;
  item.append(name);
  if (share !== null) {
    const track = document.createElement('span');
    track.className = 'stat__track';
    const fill = document.createElement('span');
    fill.className = 'stat__fill';
    fill.style.width = `${Math.max(4, Math.min(100, Math.round(share * 100)))}%`;
    track.append(fill);
    item.append(track);
  }
  const worth = document.createElement('span');
  worth.className = 'stat__value';
  worth.textContent = value;
  item.append(worth);
  return item;
}

function shareOf(value: number | null | undefined, peak: number): number | null {
  const amount = Number(value || 0);
  return peak > 0 && amount > 0 ? amount / peak : null;
}

/** How the bytes of a model sit: VRAM, RAM, SSD - each a share of the model's own bytes. */
function placementStats(item: { device_bytes?: number; host_bytes?: number; disk_bytes?: number }): HTMLLIElement[] {
  const vram = Number(item.device_bytes || 0);
  const ram = Number(item.host_bytes || 0);
  const ssd = Number(item.disk_bytes || 0);
  const total = vram + ram + ssd;
  if (!total) return [];
  const rows: [string, number][] = [
    ['VRAM', vram],
    ['RAM', ram],
    ['SSD', ssd],
  ];
  return rows
    .filter(([, bytesHere]) => bytesHere > 0)
    .map(([label, bytesHere]) => statRow(label, `${bytes(bytesHere)} · ${Math.round((bytesHere / total) * 100)}%`, bytesHere / total));
}

function statList(items: HTMLLIElement[]): HTMLUListElement | null {
  if (!items.length) return null;
  const list = document.createElement('ul');
  list.className = 'stats';
  list.append(...items);
  return list;
}

function magInstalledRow(model: MagnitudeInstalled, free: number | null = null, peaks: MagPeaks | null = null): HTMLLIElement {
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
  } else if (magLoading.has(model.id)) {
    const chip = document.createElement('span');
    chip.className = 'badge mag__load';
    chip.textContent = `Loading ${Math.round(magLoading.get(model.id)!.percent)}%`;
    head.append(chip);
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
  const stats = statList([
    ...(model.size_bytes ? [statRow('Size', bytes(model.size_bytes), shareOf(model.size_bytes, peaks?.size ?? 0))] : []),
    ...(model.tok_s ? [statRow('Speed', `${Math.round(model.tok_s)} tok/s`, shareOf(model.tok_s, peaks?.speed ?? 0))] : []),
    ...(model.context_tokens ? [statRow('Context', contextLabel(model.context_tokens), shareOf(model.context_tokens, peaks?.context ?? 0))] : []),
    ...placementStats(model),
  ]);
  if (stats) row.append(stats);
  const loading = magLoading.get(model.id);
  if (loading) {
    const share = Math.max(0, Math.min(100, Math.round(loading.percent)));
    const bar = document.createElement('progress');
    bar.className = 'dp__bar mag__bar';
    bar.max = 100;
    bar.value = share;
    row.append(bar);
    const text = document.createElement('p');
    text.className = 'field__help mag__pct';
    text.textContent = `${share}% — ${loading.stage}`;
    row.append(text);
  }
  return row;
}

function magCatalogRow(entry: MagnitudeRow, free: number | null = null, peaks: MagPeaks | null = null): HTMLLIElement {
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
  const stats = statList([
    ...(entry.params_b
      ? [statRow('Params', entry.active_params_b ? `${entry.active_params_b}B active / ${entry.params_b}B` : `${entry.params_b}B`, shareOf(entry.params_b, peaks?.params ?? 0))]
      : []),
    ...(entry.download_bytes ? [statRow('Size', bytes(entry.download_bytes), shareOf(entry.download_bytes, peaks?.size ?? 0))] : []),
    ...(entry.tok_s ? [statRow('Speed', `${Math.round(entry.tok_s)} tok/s`, shareOf(entry.tok_s, peaks?.speed ?? 0))] : []),
    ...(entry.context_tokens ? [statRow('Context', contextLabel(entry.context_tokens), shareOf(entry.context_tokens, peaks?.context ?? 0))] : []),
    ...placementStats(entry),
    ...(entry.quant ? [statRow('Quant', entry.quant, null)] : []),
    ...(entry.license ? [statRow('License', entry.license, null)] : []),
    ...(entry.residency === 'Streamed' ? [statRow('Residency', 'streams from RAM and SSD', null)] : []),
  ]);
  if (stats) row.append(stats);
  return row;
}

/** A running JevDive Inference download: its own card gets the bar and the percentage. */
function showMagDownload(id: string, done: number, total: number): void {
  const rows = [...magBox.querySelectorAll<HTMLElement>('.mag__catalog li[data-id], .mag__installed li[data-id]')];
  const row = rows.find((item) => item.dataset.id === id);
  if (!row) return;
  let bar = row.querySelector<HTMLProgressElement>('.mag__bar');
  let text = row.querySelector<HTMLElement>('.mag__pct');
  if (!bar) {
    bar = document.createElement('progress');
    bar.className = 'dp__bar mag__bar';
    bar.max = 100;
    row.append(bar);
    text = document.createElement('p');
    text.className = 'field__help mag__pct';
    row.append(text);
  }
  const share = total ? Math.min(100, Math.round((done / total) * 100)) : 0;
  bar.hidden = !total;
  bar.value = share;
  if (text) text.textContent = total ? `${share}% — ${bytes(done)} of ${bytes(total)}` : bytes(done);
}

/** A local model loading into JevDive Inference: its card gets the chip, the bar and the percentage. */
function showMagLoad(id: string, percent: number, stage: string): void {
  const live = magLoading.get(id);
  if (live) {
    live.percent = percent;
    live.stage = stage;
  }
  const row = [...magBox.querySelectorAll<HTMLElement>('.mag__installed li[data-id]')].find((item) => item.dataset.id === id);
  if (!row) return;
  const share = Math.max(0, Math.min(100, Math.round(percent)));
  let chip = row.querySelector<HTMLElement>('.mag__load');
  if (!chip) {
    chip = document.createElement('span');
    chip.className = 'badge mag__load';
    row.querySelector<HTMLElement>('.dp__head')?.append(chip);
    row.querySelector<HTMLButtonElement>('[data-action="mag-load"]')?.remove();
  }
  chip.textContent = `Loading ${share}%`;
  let bar = row.querySelector<HTMLProgressElement>('.mag__bar');
  let text = row.querySelector<HTMLElement>('.mag__pct');
  if (!bar) {
    bar = document.createElement('progress');
    bar.className = 'dp__bar mag__bar';
    bar.max = 100;
    row.append(bar);
    text = document.createElement('p');
    text.className = 'field__help mag__pct';
    row.append(text);
  }
  bar.hidden = false;
  bar.value = share;
  if (text) text.textContent = `${share}% — ${stage}`;
}

/** The count line under "Recommended for this PC": what was assessed, or that a check is running. */
function magCount(fits: MagnitudeRecommendation): string {
  const rows = fits.recommended.length;
  if (!rows) return '';
  if (fits.seed) return `${rows} paired with a drafter · checking this PC…`;
  const line = `${rows} fit this PC, ${fits.does_not_fit} do not · fastest first`;
  return fits.scanning ? `${line} · checking again…` : line;
}

async function loadMagnitude(): Promise<void> {
  const statusLine = magBox.querySelector<HTMLElement>('.mag__status')!;
  try {
    const state = (await api.request('magnitude.status')) as MagnitudeStatus;
    const starting = statusLine.dataset.state === 'starting';
    if (!starting) statusLine.dataset.state = state.running ? 'active' : '';
    statusLine.textContent = starting
      ? 'starting…'
      : state.running
        ? `Active · engine ${state.version || '?'} · ${state.active_model || 'no model loaded'}`
        : 'not running';
    let installed: MagnitudeInstalled[] = [];
    let fits: MagnitudeRecommendation = { recommended: [], does_not_fit: 0 };
    if (state.running) {
      // The list no longer waits on the engine's full assessment: `magnitude.recommend` answers
      // from the snapshot on disk (the static seed list on a first run) and scans in the
      // background, pushing an `assessed` event when the fresh rows land. The starting state on
      // the status line stays only while this one quick pair of calls is pending.
      statusLine.dataset.state = 'starting';
      statusLine.textContent = 'loading recommendations…';
      const answer = await Promise.all([
        api.request('magnitude.recommend', { vision: true }) as Promise<MagnitudeRecommendation>,
        (api.request('magnitude.installed') as Promise<MagnitudeInstalled[]>).catch(
          () => [] as MagnitudeInstalled[], // the recommended list still draws if this one fails
        ),
      ]);
      fits = answer[0];
      installed = answer[1];
      statusLine.dataset.state = 'active';
      statusLine.textContent = `Active · engine ${state.version || '?'} · ${state.active_model || 'no model loaded'}`;
    }
    if (selected.id === 'magnitude') {
      baseModels = installed.map((model) => model.id);
      if (!isCustomEndpoint(selected)) {
        setModelOptions(baseModels);
        modelNote(
          baseModels.length ? `${baseModels.length} downloaded in JevDive Inference - pick one.` : 'No models downloaded yet: download one above, or type a model name.',
        );
      }
    }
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
    const peaks: MagPeaks = {
      size: Math.max(0, ...installed.map((m) => m.size_bytes || 0), ...fits.recommended.map((r) => r.download_bytes || 0)),
      speed: Math.max(0, ...installed.map((m) => m.tok_s || 0), ...fits.recommended.map((r) => r.tok_s || 0)),
      context: Math.max(0, ...installed.map((m) => m.context_tokens || 0), ...fits.recommended.map((r) => r.context_tokens || 0)),
      params: Math.max(0, ...fits.recommended.map((r) => r.params_b || 0)),
    };
    const installedList = magBox.querySelector<HTMLUListElement>('.mag__installed')!;
    installedList.replaceChildren(
      ...installed.map((model) => magInstalledRow(model, free, peaks)),
      ...(installed.length ? [] : [Object.assign(document.createElement('li'), { className: 'dp__empty', textContent: state.running ? 'No models installed yet.' : 'Start the engine to see its models.' })]),
    );
    const catalogList = magBox.querySelector<HTMLUListElement>('.mag__catalog')!;
    catalogList.replaceChildren(
      ...fits.recommended.map((entry) => magCatalogRow(entry, free, peaks)),
      ...(fits.recommended.length
        ? []
        : [Object.assign(document.createElement('li'), { className: 'dp__empty', textContent: state.running ? 'No vision model with a drafter yet: the engine is still assessing this PC.' : 'Start the engine to see what fits this PC.' })]),
    );
    const count = magBox.querySelector<HTMLElement>('.mag__count')!;
    count.textContent = magCount(fits);
  } catch (error) {
    magLine((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

async function startMagnitude(): Promise<void> {
  const button = magBox.querySelector<HTMLButtonElement>('[data-action="mag-start"]')!;
  const statusLine = magBox.querySelector<HTMLElement>('.mag__status')!;
  if (button.disabled) return;
  const label = button.textContent ?? 'Start engine';
  button.disabled = true;
  button.classList.add('btn--busy');
  button.textContent = 'Starting…';
  button.setAttribute('aria-busy', 'true');
  statusLine.dataset.state = 'starting';
  statusLine.textContent = 'starting…';
  magLine('Starting the engine…');
  say('Starting the JevDive Inference engine…');
  try {
    const result = (await api.request('magnitude.start')) as { ok?: boolean; error?: string };
    statusLine.dataset.state = '';
    if (!result?.ok) throw new Error(result?.error || 'the engine did not start');
    await loadMagnitude();
    const state = (await api.request('magnitude.status')) as MagnitudeStatus;
    if (!state.running) throw new Error('the engine started but is not answering yet');
    statusLine.dataset.state = 'active';
    statusLine.textContent = `Active · engine ${state.version || '?'} · ${state.active_model || 'no model loaded'}`;
    await loadMagnitude(); // recommendations for this PC, filled as soon as the engine answers
    magLine(state.active_model ? 'Active. Models recommended for this PC are below.' : 'Active. Pick a model below to load.', 'ok');
    say(`JevDive Inference is Active${state.vram_gb ? ` - ${state.vram_gb.toFixed(0)} GB VRAM` : ''}. Recommended models are below.`, 'ok');
  } catch (error) {
    statusLine.dataset.state = '';
    statusLine.textContent = 'not running';
    magLine((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  } finally {
    button.disabled = false;
    button.classList.remove('btn--busy');
    button.removeAttribute('aria-busy');
    button.textContent = label;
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
  const running = c.id === 'kev' && c.state === 'installed' && kevActive;
  const badge = document.createElement('span');
  badge.className = c.state === 'installed' || running ? 'badge' : 'badge badge--off';
  badge.textContent = running ? 'Active' : STATE_LABEL[c.state];
  head.append(name, badge);
  if (c.state === 'missing' || c.state === 'error') {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'btn btn--small';
    button.dataset.action = 'setup-install';
    button.dataset.id = c.id;
    // PyTorch is a 3.5 GB download: the button says so
    button.textContent = c.state === 'error' ? 'Retry' : c.kind === 'torch' ? 'Download' : 'Install';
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
  else if (running) detail.textContent = 'the local decision server is running';
  else if (c.state === 'installed') detail.textContent = c.disk_bytes ? `${bytes(c.disk_bytes)} on disk` : 'in the Kev environment (Python 3.13)';
  else if (c.kind === 'zip' || c.kind === 'torch') detail.textContent = `${bytes(c.download_bytes)} download`;
  else if (c.kind === 'kev-python') detail.textContent = 'Python 3.13, fetched by uv';
  else if (c.kind === 'kev') detail.textContent = 'fetched from github.com/jaredpalmer/kev';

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

/** The component's name as its row shows it, for the footer line ("jevdive-stt" -> "Speech to text (jevdive-stt)"). */
function setupName(row: HTMLElement, id: string): string {
  const name = row.querySelector<HTMLElement>('.setup__name')?.firstChild?.textContent?.trim() ?? '';
  return name || id;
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
    const share = total ? Math.floor((done * 100) / total) : 0;
    row.dataset.state = 'busy';
    badge.textContent = total ? `${share}%` : 'Downloading';
    bar.hidden = false;
    bar.value = share;
    detail.textContent = total ? `${share}% — ${bytes(done)} of ${bytes(total)}` : bytes(done);
    say(`${id}: ${total ? `${share}% — ${bytes(done)} of ${bytes(total)}` : bytes(done)}`);
  } else if (state === 'verifying' || state === 'extracting' || state === 'installing' || state === 'starting') {
    row.dataset.state = 'busy';
    badge.textContent = state[0].toUpperCase() + state.slice(1);
    bar.hidden = true;
    detail.textContent = String(event.text ?? '');
    say(`${id}: ${state}…`);
  } else if (state === 'done' || state === 'installed') {
    row.dataset.state = 'installed';
    badge.className = 'badge';
    badge.textContent = 'Installed';
    bar.hidden = true;
    detail.textContent = '';
    // The footer still said "jevdive-stt: installing…" once the row went Installed:
    // the completion has to replace that line with the finished state.
    say(`${setupName(row, id)} installed.`, 'ok');
    void loadSetup();
  } else if (state === 'error') {
    row.dataset.state = 'error';
    badge.textContent = 'Failed';
    bar.hidden = true;
    detail.textContent = String(event.text ?? 'Failed');
    say(`${setupName(row, id)} did not install.`, 'error');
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
    setModelOptions(models);
    modelNote(models.length ? `${models.length} model${models.length === 1 ? '' : 's'} from this endpoint - pick one.` : 'The endpoint listed no models.');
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
  $<HTMLInputElement>('#llm_vision').checked = Boolean(config.llm_vision);
  $<HTMLInputElement>('#decision_images').checked = Boolean(config.decision_images);
  $<HTMLInputElement>('#modelless_actions').checked = config.modelless_actions !== false;
  $<HTMLInputElement>('#annotate_answers').checked = config.annotate_answers !== false;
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
      llm_vision: $<HTMLInputElement>('#llm_vision').checked,
      decision_images: $<HTMLInputElement>('#decision_images').checked,
      modelless_actions: $<HTMLInputElement>('#modelless_actions').checked,
      annotate_answers: $<HTMLInputElement>('#annotate_answers').checked,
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
  if (event.type === 'kev') {
    const running = event.state === 'running';
    if (running !== kevActive) {
      kevActive = running;
      renderSetup(); // the Kev row: Installed → Active while the local decision server runs
    }
    if (!magBox.hidden) void loadMagnitude(); // a decision model started or stopped: refit the VRAM badge
  }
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
    if (event.state === 'downloading') {
      const id = String(event.model ?? '');
      const done = Number(event.done ?? 0);
      const total = Number(event.total ?? 0);
      showMagDownload(id, done, total);
      const share = total ? ` ${Math.min(100, Math.round((done / total) * 100))}%` : '';
      const leaf = id.split('/').pop() || id;
      say(`Downloading ${leaf}${share}${total ? ` — ${bytes(done)} of ${bytes(total)}` : ''}`);
    }
    if (event.state === 'loading') {
      const id = String(event.model ?? '');
      const percent = Number(event.percent ?? 0);
      const stage = String(event.stage ?? 'loading');
      if (id) showMagLoad(id, percent, stage);
      if (!magBox.hidden) say(String(event.text ?? `Loading ${id.split('/').pop() || id}…`));
    }
    if (event.state === 'loaded' || event.state === 'done' || event.state === 'error' || event.state === 'stopped') {
      const id = String(event.model ?? '');
      if (id) magLoading.delete(id);
    }
    if (event.state === 'done' || event.state === 'downloaded' || event.state === 'loaded' || event.state === 'stopped' || event.state === 'assessed') void loadMagnitude();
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
  if (action === 'mag-start') void startMagnitude();
  if (action === 'llm-add-current') {
    const model = modelInput.value.trim();
    if (!model) {
      say('Pick a model first: choose one in the Model field (or press Fetch models), then Add to chain.', 'error');
      return;
    }
    void addChainEntry(selected.id, model);
  }
  if (action === 'mag-stop') void api.request('magnitude.stop').then(() => loadMagnitude());
  if (action === 'mag-refresh') void loadMagnitude();
  if (action === 'mag-pull') {
    const id = (event.target as HTMLElement).closest<HTMLElement>('[data-id]')?.dataset.id ?? '';
    void api.request('magnitude.pull', { model_id: id }).then(() => magLine(`Downloading ${id}…`));
  }
  if (action === 'mag-load') {
    const id = (event.target as HTMLElement).closest<HTMLElement>('[data-id]')?.dataset.id ?? '';
    if (!id) return;
    (event.target as HTMLButtonElement).disabled = true;
    showMagLoad(id, 0, 'queued'); // the chip and bar appear at once; the engine's events move them
    say(`Loading ${id.split('/').pop() || id}…`);
    void api.request('magnitude.load', { model_id: id }).catch((error: Error) => {
      magLoading.delete(id);
      magLine((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
    });
  }
  if (action === 'setup-install') installComponent((event.target as HTMLElement).closest<HTMLElement>('[data-id]')?.dataset.id ?? 'all');
});

baseInput.addEventListener('input', () => {
  if (selected?.id !== 'magnitude') return;
  if (!isCustomEndpoint(selected)) void loadDownloadedModels(selected);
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
