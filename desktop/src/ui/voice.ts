// The Voice & STT tab: the jevdive-stt sidecar, Handy's speech models from its
// vendored catalog, downloads, and the microphone level.

import type { EngineEvent, JevDiveApi, SttHfFile, SttHfRepo, SttModel, SttStatus } from '../shared/ipc';

const api = window.jevdive as JevDiveApi;
let say: (text: string, tone?: 'ok' | 'error' | '') => void = () => undefined;
let status: SttStatus | null = null;
let models: SttModel[] = [];
let query = '';
let hfRows: SttHfRepo[] = [];
const hfFilesByRepo = new Map<string, SttHfFile[]>();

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

function installedIds(): Set<string> {
  return new Set((status?.models ?? []).map((model) => model.id));
}

function renderStatus(): void {
  const badge = $<HTMLElement>('.stt__badge');
  const running = Boolean(status?.running);
  badge.textContent = running ? 'Listening' : status?.installed === false ? 'Sidecar not installed' : 'Stopped';
  badge.className = running ? 'badge' : 'badge badge--off';
  $<HTMLElement>('.stt__model').textContent = running && status?.model ? `running ${status.model}` : status?.selected ? `chosen ${status.selected}` : '';
  const note = $<HTMLElement>('.stt__note');
  if (status && status.installed === false) note.textContent = 'jevdive-stt is not installed yet: run Setup to add it.';
  else if (status?.error) note.textContent = status.error;
  else note.textContent = running ? 'Partials stream while you speak; a final lands at the pause.' : 'Start the sidecar to hear your voice.';
}

function modelRow(model: SttModel): HTMLLIElement {
  const row = el('li', 'dp__row');
  row.dataset.id = model.id;
  const head = el('div', 'dp__head');
  head.append(el('span', 'dp__name', model.name));
  if (model.parameters) head.append(el('span', 'dp__model', model.parameters));
  if (model.curated) head.append(el('span', 'badge', 'Handy pick'));
  head.append(el('span', model.streaming ? 'badge' : 'badge badge--off', model.streaming ? 'Streaming' : 'Batch'));
  if (installedIds().has(model.id)) head.append(el('span', 'badge', 'Downloaded'));
  if (status?.running && status.model === model.id) head.append(el('span', 'badge', 'Running'));
  row.append(head);

  const meta = el('p', 'field__help');
  const speed = model.speed?.accelerated || model.speed?.cpu;
  const parts = [
    model.file ? bytes(model.file.size) : '',
    model.quant ? model.quant : '',
    speed ? `${speed.toFixed(1)}× realtime` : '',
    model.languages.length ? `${model.languages.length} language${model.languages.length === 1 ? '' : 's'}` : '',
    model.license || '',
  ].filter(Boolean);
  meta.textContent = parts.join(' · ');
  if (model.description) meta.textContent = `${model.description} — ${meta.textContent}`;
  row.append(meta);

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

function renderModels(): void {
  const list = $<HTMLUListElement>('.stt__models');
  if (!models.length) {
    list.replaceChildren(el('li', 'dp__empty', query ? `No speech model matched “${query}”.` : 'The catalog is empty.'));
    return;
  }
  list.replaceChildren(...models.map(modelRow));
}

function count(value: number): string {
  if (value >= 1e6) return `${(value / 1e6).toFixed(1)}M`;
  if (value >= 1e3) return `${(value / 1e3).toFixed(1)}K`;
  return String(value);
}

function hfFileRow(repo: string, file: SttHfFile): HTMLLIElement {
  const item = el('li', 'dp__file');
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

function renderSttHf(): void {
  const list = $<HTMLUListElement>('.stt__hf');
  if (!hfRows.length) {
    list.replaceChildren();
    return;
  }
  list.replaceChildren(
    ...hfRows.map((repo) => {
      const row = el('li', 'dp__row');
      row.dataset.repo = repo.id;
      const head = el('div', 'dp__head');
      head.append(el('span', 'dp__name', repo.id), el('span', 'dp__model', `↓ ${count(repo.downloads)} · ♥ ${count(repo.likes)}`));
      if (repo.gated) head.append(el('span', 'badge badge--off', 'Gated'));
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
    }),
  );
}

async function searchSttHf(): Promise<void> {
  const text = $<HTMLInputElement>('#stt_hf_query').value.trim();
  if (!text) {
    say('Type a speech model name to search for.', 'error');
    return;
  }
  say(`Searching Hugging Face for “${text}”…`);
  try {
    hfRows = (await api.request('stt.hf_search', { query: text, limit: 15 })) as SttHfRepo[];
    hfFilesByRepo.clear();
    renderSttHf();
    say(hfRows.length ? `${hfRows.length} speech repositories. Check files to see the header verdict.` : 'Nothing matched.', hfRows.length ? 'ok' : '');
  } catch (error) {
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

async function checkSttHfFiles(repo: string): Promise<void> {
  try {
    const files = (await api.request('stt.hf_files', { repo })) as SttHfFile[];
    hfFilesByRepo.set(repo, files);
    renderSttHf();
    const ok = files.filter((file) => file.compatible).length;
    say(files.length ? `${ok} of ${files.length} files load in transcribe.cpp.` : `${repo} holds no GGUF files.`, files.length ? 'ok' : '');
  } catch (error) {
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

async function downloadSttHf(repo: string, file: string, sha: string, size: number): Promise<void> {
  try {
    await api.request('stt.hf_download', { repo, filename: file, sha256: sha, size });
    say(`Downloading ${file.split('/').pop()}…`);
  } catch (error) {
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

export async function loadVoice(): Promise<void> {
  try {
    status = (await api.request('stt.status')) as SttStatus;
    renderStatus();
    models = (await api.request('stt.catalog', { query, limit: 14 })) as SttModel[];
    renderModels();
  } catch (error) {
    say(`The voice tab could not load: ${(error as Error).message}`, 'error');
  }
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
    const name = String(event.filename ?? '');
    if (state === 'done') {
      say(`${name} is ready.`, 'ok');
      void loadVoice();
    } else if (state === 'error') {
      say(`Download failed: ${String(event.error ?? '')}`, 'error');
    } else if (state === 'downloading') {
      say(`Downloading ${name}…`);
    }
    return true;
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
      void api
        .request('stt.start', { model: status?.selected || '' })
        .then(() => loadVoice())
        .catch((error: Error) => say(error.message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error'));
    }
    if (action === 'stt-stop') void api.request('stt.stop').then(() => loadVoice());
    if (action === 'stt-use') void api.request('stt.select', { model: id }).then(() => loadVoice());
    if (action === 'stt-download') void api.request('stt.download', { model_id: id }).then(() => say(`Downloading ${id}…`));
    if (action === 'stt-search') {
      query = $<HTMLInputElement>('#stt_query').value.trim();
      void loadVoice();
    }
    if (action === 'stt-hf-search') void searchSttHf();
    if (action === 'stt-hf-files') void checkSttHfFiles(target!.dataset.repo ?? '');
    if (action === 'stt-hf-download') {
      void downloadSttHf(target!.dataset.repo ?? '', target!.dataset.file ?? '', target!.dataset.sha ?? '', Number(target!.dataset.size ?? 0));
    }
  });
  $<HTMLInputElement>('#stt_query').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      query = $<HTMLInputElement>('#stt_query').value.trim();
      void loadVoice();
    }
  });
  $<HTMLInputElement>('#stt_hf_query').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      void searchSttHf();
    }
  });
}
