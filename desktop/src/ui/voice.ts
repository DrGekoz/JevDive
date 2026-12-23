// The Voice & STT tab: the jevdive-stt sidecar, one search over Handy's speech catalog and
// Hugging Face, the microphone level, and speaking back (Kokoro, installed and voice-swapped here).

import type { EngineEvent, JevDiveApi, SpeechStatus, SpeechVoice, SttHfFile, SttHfRepo, SttModel, SttStatus } from '../shared/ipc';

const api = window.jevdive as JevDiveApi;
let say: (text: string, tone?: 'ok' | 'error' | '') => void = () => undefined;
let status: SttStatus | null = null;
let models: SttModel[] = [];
let query = '';
let hfRows: SttHfRepo[] = [];
const hfFilesByRepo = new Map<string, SttHfFile[]>();
let speech: SpeechStatus | null = null;
let voices: SpeechVoice[] = [];

const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;

function el<K extends keyof HTMLElementTagNameMap>(tag: K, className?: string, text?: string): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function bytes(count: number): string {
  if (count < 1024) return `${count} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = count / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return value >= 100 ? `${value.toFixed(0)} ${units[unit]}` : `${value.toFixed(1)} ${units[unit]}`;
}

function clean(error: unknown): string {
  return (error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, '');
}

function count(value: number): string {
  if (value >= 1e6) return `${(value / 1e6).toFixed(1)}M`;
  if (value >= 1e3) return `${(value / 1e3).toFixed(1)}K`;
  return String(value);
}

// -- listening: the sidecar and the models ------------------------------------

function installedIds(): Set<string> {
  return new Set((status?.models ?? []).map((model) => model.id));
}

function renderStatus(): void {
  const badge = document.querySelector<HTMLElement>('.stt__badge');
  if (!badge) {
    console.error('voice tab: .stt__badge is missing from the Voice & STT panel');
    return;
  }
  const running = Boolean(status?.running);
  badge.textContent = running ? 'Listening' : status?.installed === false ? 'Sidecar not installed' : 'Stopped';
  badge.className = running ? 'badge' : 'badge badge--off';
  $<HTMLElement>('.stt__model').textContent = running && status?.model ? `running ${status.model}` : status?.selected ? `chosen ${status.selected}` : '';
  const startBtn = document.querySelector<HTMLButtonElement>('[data-action="stt-start"]');
  if (startBtn) {
    startBtn.disabled = !status?.selected && !running; // the engine needs a chosen model to start
    startBtn.title = startBtn.disabled ? 'Choose a model first' : '';
  }
  const note = $<HTMLElement>('.stt__note');
  if (status && status.installed === false) note.textContent = 'jevdive-stt is not installed yet: run Setup to add it.';
  else if (status?.error) note.textContent = status.error;
  else note.textContent = running ? 'Partials stream while you speak; a final lands at the pause.' : 'Start the sidecar to hear your voice.';
}

/** Rough size order of a quant so the bars compare like with like: Q8_0 -> 8, F16 -> 16. */
function quantRank(quant: string | undefined): number {
  const q = String(quant ?? '').toUpperCase();
  if (!q) return 0;
  const match = /(?:Q|IQ)(\d+)/.exec(q);
  if (match) return Number(match[1]);
  if (/F16|BF16/.test(q)) return 16;
  if (/F32/.test(q)) return 32;
  return 0;
}

interface StatPeaks {
  size: number;
  speed: number;
  languages: number;
  quant: number;
}

/** One dot-point stat: a label, a bar at value/peak of the page's best, and the value. */
function statRow(label: string, value: string, share: number | null): HTMLLIElement {
  const item = el('li', share === null ? 'stat stat--plain' : 'stat');
  item.append(el('span', 'stat__label', label));
  if (share !== null) {
    const track = el('span', 'stat__track');
    const fill = el('span', 'stat__fill');
    fill.style.width = `${Math.max(4, Math.min(100, Math.round(share * 100)))}%`;
    track.append(fill);
    item.append(track);
  }
  item.append(el('span', 'stat__value', value));
  return item;
}

function shareOf(value: number, peak: number): number | null {
  return peak > 0 && value > 0 ? value / peak : null;
}

function modelRow(model: SttModel, peaks: StatPeaks): HTMLLIElement {
  const row = el('li', 'dp__row');
  row.dataset.id = model.id;
  if (model.file?.filename) row.dataset.file = model.file.filename;
  const head = el('div', 'dp__head');
  head.append(el('span', 'dp__name', model.name));
  if (model.parameters) head.append(el('span', 'dp__model', model.parameters));
  if (model.curated) head.append(el('span', 'badge', 'Handy pick'));
  head.append(el('span', model.streaming ? 'badge' : 'badge badge--off', model.streaming ? 'Streaming' : 'Batch'));
  if (installedIds().has(model.id)) head.append(el('span', 'badge', 'Downloaded'));
  if (status?.running && status.model === model.id) head.append(el('span', 'badge', 'Running'));
  row.append(head);

  if (model.description) row.append(el('p', 'field__help', model.description));
  const stats = el('ul', 'stats');
  const languages = model.languages ?? [];
  const speed = model.speed?.accelerated || model.speed?.cpu || 0;
  if (model.file) stats.append(statRow('Size', bytes(model.file.size), shareOf(model.file.size, peaks.size)));
  if (model.quant) stats.append(statRow('Quant', model.quant, shareOf(quantRank(model.quant), peaks.quant)));
  if (speed) stats.append(statRow('Speed', `${speed.toFixed(1)}× realtime`, shareOf(speed, peaks.speed)));
  if (languages.length) {
    stats.append(
      statRow(`Language${languages.length === 1 ? '' : 's'}`, `${languages.length}`, shareOf(languages.length, peaks.languages)),
    );
  }
  if (model.license) stats.append(statRow('License', model.license, null));
  if (stats.children.length) row.append(stats);

  const actions = el('span', 'dp__actions');
  if (installedIds().has(model.id)) {
    const use = el('button', 'btn btn--small', status?.running && status.model === model.id ? 'Running' : 'Use');
    use.type = 'button';
    use.dataset.action = 'stt-use';
    use.dataset.id = model.id;
    use.disabled = Boolean(status?.running && status.model === model.id);
    actions.append(use);
  } else {
    const download = el('button', 'btn btn--small', 'Download');
    download.type = 'button';
    download.dataset.action = 'stt-download';
    download.dataset.id = model.id;
    download.disabled = !model.file;
    actions.append(download);
  }
  row.append(actions);
  return row;
}

function hfFileRow(repo: string, file: SttHfFile): HTMLLIElement {
  const item = el('li', 'dp__file');
  item.dataset.file = file.path;
  item.append(el('span', 'dp__file-name', file.path.split('/').pop() ?? file.path));
  if (file.quant) item.append(el('span', 'dp__tag', file.quant));
  item.append(el('span', 'dp__file-size', bytes(file.size_bytes)));
  const verdict = el(
    'span',
    file.compatible ? 'badge' : 'badge badge--off',
    file.compatible ? `Compatible${file.architecture ? ` · ${file.architecture}` : ''}` : `Incompatible${file.architecture ? ` · ${file.architecture}` : ''}`,
  );
  if (!file.compatible && file.reason) verdict.title = file.reason;
  item.append(verdict);
  if (file.compatible && file.streaming) item.append(el('span', 'badge', 'Streaming'));
  const download = el('button', 'btn btn--small', file.compatible ? 'Download' : 'Refused');
  download.type = 'button';
  download.dataset.action = 'stt-hf-download';
  download.dataset.repo = repo;
  download.dataset.file = file.path;
  download.dataset.sha = file.sha256;
  download.dataset.size = String(file.size_bytes);
  download.disabled = !file.compatible;
  if (!file.compatible && file.reason) download.title = file.reason;
  item.append(download);
  return item;
}

/** One Hugging Face repository as a row of the same list, with the files it has already checked. */
function hfRow(repo: SttHfRepo): HTMLLIElement {
  const row = el('li', 'dp__row stt__hf-row');
  row.dataset.repo = repo.id;
  const head = el('div', 'dp__head');
  head.append(el('span', 'dp__name', repo.id), el('span', 'dp__model', `↓ ${count(repo.downloads)} · ♥ ${count(repo.likes)}`));
  if (repo.gated) head.append(el('span', 'badge badge--off', 'Gated'));
  else head.append(el('span', 'badge', 'Hugging Face'));
  row.append(head);
  const files = el('button', 'btn btn--small', 'Check files');
  files.type = 'button';
  files.dataset.action = 'stt-hf-files';
  files.dataset.repo = repo.id;
  row.append(files);
  const cached = hfFilesByRepo.get(repo.id);
  if (cached) {
    const fileList = el('ul', 'dp__files');
    fileList.replaceChildren(...cached.map((file) => hfFileRow(repo.id, file)));
    row.append(fileList);
  }
  return row;
}

/** The one list: Handy's catalog first (its picks at the top), then anything Hugging Face matched. */
function renderModels(): void {
  const list = document.querySelector<HTMLUListElement>('.stt__models');
  if (!list) {
    console.error('voice tab: .stt__models is missing from the Voice & STT panel');
    return;
  }
  const peaks: StatPeaks = {
    size: Math.max(0, ...models.map((m) => m.file?.size ?? 0)),
    speed: Math.max(0, ...models.map((m) => m.speed?.accelerated || m.speed?.cpu || 0)),
    languages: Math.max(0, ...models.map((m) => m.languages?.length ?? 0)),
    quant: Math.max(0, ...models.map((m) => quantRank(m.quant))),
  };
  const rows: HTMLLIElement[] = models.map((model) => modelRow(model, peaks));
  if (hfRows.length) {
    const heading = el('li', 'dp__group', query ? `Hugging Face — “${query}”` : 'Hugging Face');
    rows.push(heading, ...hfRows.map(hfRow));
  }
  if (!rows.length) {
    list.replaceChildren(el('li', 'dp__empty', query ? `Nothing matched “${query}”.` : 'The catalog is empty.'));
    return;
  }
  list.replaceChildren(...rows);
}

async function searchStt(): Promise<void> {
  query = $<HTMLInputElement>('#stt_query').value.trim();
  try {
    models = (await api.request('stt.catalog', { query, limit: query ? 14 : 8 })) as SttModel[];
  } catch (error) {
    say(clean(error), 'error');
  }
  hfRows = [];
  hfFilesByRepo.clear();
  if (!query) {
    renderModels();
    return;
  }
  say(`Searching Handy’s catalog and Hugging Face for “${query}”…`);
  renderModels();
  try {
    hfRows = (await api.request('stt.hf_search', { query, limit: 12 })) as SttHfRepo[];
    renderModels();
    say(hfRows.length ? `${models.length} catalog matches, ${hfRows.length} on Hugging Face.` : 'Nothing matched.', hfRows.length ? 'ok' : '');
  } catch (error) {
    say(clean(error), 'error');
  }
}

async function checkSttHfFiles(repo: string): Promise<void> {
  try {
    const files = (await api.request('stt.hf_files', { repo })) as SttHfFile[];
    hfFilesByRepo.set(repo, files);
    renderModels();
    const ok = files.filter((file) => file.compatible).length;
    say(files.length ? `${ok} of ${files.length} files load in transcribe.cpp.` : `${repo} holds no GGUF files.`, files.length ? 'ok' : '');
  } catch (error) {
    say(clean(error), 'error');
  }
}

async function downloadSttHf(repo: string, file: string, sha: string, size: number): Promise<void> {
  try {
    await api.request('stt.hf_download', { repo, filename: file, sha256: sha, size });
    say(`Downloading ${file.split('/').pop()}…`);
  } catch (error) {
    say(clean(error), 'error');
  }
}

// -- speaking back: the one voice model, and its voices -----------------------

function renderSpeech(): void {
  const badge = $<HTMLElement>('.speech__badge');
  const install = $<HTMLButtonElement>('[data-action="speech-install"]');
  const downloaded = Boolean(speech?.ready);
  const loaded = speech?.state === 'active';
  const hushed = Boolean(speech?.hushed);
  const live = downloaded && loaded && !hushed;
  // Not installed -> Install. Downloaded -> Available until "Say captions out loud" is ticked
  // and the model is loaded, then Active.
  badge.textContent = !downloaded ? 'Not installed' : live ? 'Active' : 'Available';
  badge.classList.toggle('badge--off', !live); // never rewrite className: it would drop speech__badge
  $<HTMLElement>('.speech__model').textContent = speech?.model || 'Kokoro v1.0 (small)';
  $<HTMLElement>('.speech__note').textContent = speech?.note || '';
  $<HTMLElement>('.speech__hardware').textContent = speech
    ? `${speech.hardware} · ${speech.ready ? bytes(speech.bytes) : bytes(speech.total)} on disk · ${speech.dir}`
    : '';
  // The Install button downloads Kokoro; once the files are here but the voice is not loaded
  // (or failed to load) it becomes "Load voice" and starts it from the same button.
  install.hidden = downloaded && loaded;
  install.disabled = false;
  install.textContent = downloaded ? 'Load voice' : 'Install';
  install.title = downloaded ? 'Load the voice into the engine now' : '';
  const bar = document.querySelector<HTMLProgressElement>('.speech__bar');
  if (bar && downloaded) bar.hidden = true;
  const caption = $<HTMLInputElement>('#speak_captions');
  caption.disabled = !downloaded;
  $<HTMLElement>('#speak_missing').hidden = downloaded;
  $<HTMLElement>('.speech__state').textContent = live
    ? 'the voice is live'
    : downloaded && hushed
      ? 'downloaded - tick "Say captions out loud" to speak'
      : downloaded
        ? loaded
          ? ''
          : `downloaded, not loaded${speech?.error ? ` (${speech.error})` : ''}`
        : '';
  renderVoices();
}

function renderVoices(): void {
  const list = $('.voices__list');
  const current = speech?.voice ?? 'af_heart';
  $<HTMLElement>('.voices__count').textContent = voices.length ? `${voices.length} in the pack` : '';
  if (!voices.length) {
    list.replaceChildren(el('p', 'field__help', 'Install the voice to choose one.'));
    return;
  }
  list.replaceChildren(
    ...voices.map((voice) => {
      const label = el('label', 'voice');
      label.dataset.voice = voice.id;
      const input = document.createElement('input');
      input.type = 'radio';
      input.name = 'voice';
      input.value = voice.id;
      input.checked = voice.id === current;
      input.disabled = !speech?.ready;
      const name = el('span', 'voice__name', voice.name);
      const meta = el('span', 'voice__meta', [voice.language, voice.gender].filter(Boolean).join(' · '));
      if (voice.id === current) label.dataset.current = 'true';
      label.append(input, name, meta);
      return label;
    }),
  );
}

async function loadSpeech(): Promise<void> {
  try {
    speech = (await api.request('speech.status')) as SpeechStatus;
    const pack = (await api.request('speech.voices')) as { voice: string; voices: SpeechVoice[] };
    speech.voice = pack.voice || speech.voice;
    voices = pack.voices ?? [];
    renderSpeech();
  } catch (error) {
    say(`Speaking back could not load: ${clean(error)}`, 'error');
  }
}

async function installSpeech(): Promise<void> {
  const install = $<HTMLButtonElement>('[data-action="speech-install"]');
  install.disabled = true;
  install.textContent = 'Downloading…';
  $<HTMLElement>('.speech__progress').textContent = 'Starting the download…';
  try {
    await api.request('speech.install');
    say('Downloading the voice model. It starts speaking when this finishes.');
  } catch (error) {
    install.disabled = false;
    install.textContent = 'Install';
    $<HTMLElement>('.speech__progress').textContent = '';
    say(clean(error), 'error');
  }
}

async function useVoice(voice: string): Promise<void> {
  $<HTMLElement>('.speech__state').textContent = 'restarting…';
  try {
    await api.request('speech.use', { voice });
    api.command('voice.preview', { voice });
  } catch (error) {
    $<HTMLElement>('.speech__state').textContent = '';
    say(clean(error), 'error');
  }
}

function renderInstallProgress(event: EngineEvent): void {
  const progress = $<HTMLElement>('.speech__progress');
  const bar = document.querySelector<HTMLProgressElement>('.speech__bar');
  const state = String(event.state ?? '');
  const file = String(event.file ?? '');
  const done = Number(event.done ?? 0);
  const total = Number(event.total ?? 0);
  if (state === 'downloading') {
    const share = total ? Math.min(100, Math.round((done / total) * 100)) : 0;
    progress.textContent = file ? `${file} — ${share}% (${bytes(done)} of ${bytes(total)})` : `Starting the download — ${bytes(total)} to go`;
    if (bar) {
      bar.hidden = false;
      bar.value = share;
    }
    say(`Downloading Kokoro: ${share}% — ${bytes(done)} of ${bytes(total)}`);
  } else if (state === 'installing') {
    progress.textContent = 'Downloaded. Loading the voice…';
    if (bar) bar.hidden = true;
    say('Kokoro downloaded. Loading the voice…');
  } else if (state === 'done') {
    progress.textContent = 'Installed. Speaking back is live.';
    if (bar) bar.hidden = true;
    say('The voice is ready: captions can be spoken now.', 'ok');
    void loadSpeech();
  } else if (state === 'error') {
    progress.textContent = '';
    if (bar) bar.hidden = true;
    const install = $<HTMLButtonElement>('[data-action="speech-install"]');
    install.disabled = false;
    install.textContent = 'Install';
    say(`The voice did not install: ${String(event.error ?? '')}`, 'error');
  }
}

// -- wiring -------------------------------------------------------------------

export async function loadVoice(): Promise<void> {
  try {
    status = (await api.request('stt.status')) as SttStatus;
    renderStatus();
    models = (await api.request('stt.catalog', { query, limit: query ? 14 : 8 })) as SttModel[];
    renderModels();
  } catch (error) {
    console.error('voice tab: the listening panel could not load', error);
    say(`The voice tab could not load: ${clean(error)}`, 'error');
  }
  await loadSpeech();
}

/** The card for a file being downloaded: its own progress bar and percentage text. */
function showDownload(filename: string, state: string, done: number, total: number): string {
  const leaf = filename.split(/[/\\]/).pop() ?? filename;
  const share = total ? Math.min(100, Math.round((done / total) * 100)) : 0;
  const percent = total ? `${share}% — ${bytes(done)} of ${bytes(total)}` : bytes(done);
  const rows = [...document.querySelectorAll<HTMLElement>('.stt__models li[data-file]')];
  const row = rows.find((item) => item.dataset.file === filename || (item.dataset.file ?? '').endsWith('/' + filename));
  if (row) {
    let bar = row.querySelector<HTMLProgressElement>('.stt__bar');
    let text = row.querySelector<HTMLElement>('.stt__progress');
    if (!bar) {
      bar = document.createElement('progress');
      bar.className = 'dp__bar stt__bar';
      bar.max = 100;
      row.append(bar);
      text = document.createElement('p');
      text.className = 'field__help stt__progress';
      row.append(text);
    }
    bar.hidden = state === 'done' || state === 'error' || state === 'cancelled';
    bar.value = share;
    if (text) text.textContent = state === 'error' ? `Failed: ${percent}` : percent;
  }
  return leaf;
}

export function onVoiceEvent(event: EngineEvent): boolean {
  if (event.type === 'stt') {
    if (event.event === 'partial' || event.event === 'final') {
      const heard = $<HTMLElement>('.stt__heard');
      heard.textContent = String(event.text ?? '');
      heard.dataset.kind = String(event.event);
    }
    return true;
  }
  if (event.type === 'stt_download') {
    const state = String(event.state ?? '');
    const filename = String(event.filename ?? '');
    const done = Number(event.done ?? 0);
    const total = Number(event.total ?? 0);
    const leaf = showDownload(filename, state, done, total);
    if (state === 'done') {
      say(`${leaf} is ready.`, 'ok');
      void loadVoice();
    } else if (state === 'error') {
      say(`Download failed: ${String(event.error ?? '')}`, 'error');
    } else if (state === 'downloading' || state === 'starting') {
      const share = total ? ` ${Math.min(100, Math.round((done / total) * 100))}%` : '';
      say(`Downloading ${leaf}${share}${total ? ` — ${bytes(done)} of ${bytes(total)}` : ''}`);
    }
    return true;
  }
  if (event.type === 'speech_install') {
    renderInstallProgress(event);
    return true;
  }
  if (event.type === 'speech') {
    const state = String(event.state ?? '');
    const label = $<HTMLElement>('.speech__state');
    if (state === 'restarting') label.textContent = 'restarting…';
    else if (state !== 'available') label.textContent = state === 'active' ? 'the voice is live' : 'the voice failed to load';
    if (state === 'active' || state === 'available') void loadSpeech();
    return true;
  }
  if (event.type === 'preview') {
    const state = String(event.state ?? '');
    if (state === 'speaking') say('Playing it…');
    return false;
  }
  if (event.type === 'level') {
    const value = Math.min(Number(event.value) || 0, 0.2);
    const bar = document.querySelector<HTMLElement>('.stt__level-bar');
    if (bar) bar.style.width = `${Math.round((value / 0.2) * 100)}%`;
    return false;
  }
  return false;
}

export function initVoiceTab(notify: (text: string, tone?: 'ok' | 'error' | '') => void): void {
  say = notify;
  const panel = $('#panel-voice');
  panel.addEventListener('click', (event) => {
    const target = (event.target as HTMLElement).closest<HTMLElement>('[data-action]');
    const action = target?.dataset.action;
    if (!action) return;
    const id = target!.dataset.id ?? '';
    if (action === 'stt-start') {
      const chosen = status?.selected || '';
      if (!chosen) {
        // Nothing chosen yet: say so here instead of letting the engine refuse with "model is required".
        say('Choose a model first — pick one from the list below.', 'error');
        return;
      }
      void api
        .request('stt.start', { model: chosen })
        .then(() => loadVoice())
        .catch((error: Error) => say(clean(error), 'error'));
    }
    if (action === 'stt-stop') void api.request('stt.stop').then(() => loadVoice());
    if (action === 'stt-use') void api.request('stt.select', { model: id }).then(() => loadVoice());
    if (action === 'stt-download') void api.request('stt.download', { model_id: id }).then(() => say(`Downloading ${id}…`));
    if (action === 'stt-search') void searchStt();
    if (action === 'stt-hf-files') void checkSttHfFiles(target!.dataset.repo ?? '');
    if (action === 'stt-hf-download') {
      void downloadSttHf(target!.dataset.repo ?? '', target!.dataset.file ?? '', target!.dataset.sha ?? '', Number(target!.dataset.size ?? 0));
    }
    if (action === 'speech-install') void installSpeech();
  });
  // A click on a voice swaps it in (the radio's change only fires when the choice actually differs).
  panel.addEventListener('click', (event) => {
    const label = (event.target as HTMLElement).closest<HTMLElement>('.voice');
    if (!label || !speech?.ready) return;
    void useVoice(label.dataset.voice ?? speech.voice);
  });
  $<HTMLInputElement>('#stt_query').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      void searchStt();
    }
  });
}
