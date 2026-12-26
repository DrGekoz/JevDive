// The Decision Model tab: provider rows with keys and live status, the ordered
// fallback chain, the Test button, the local Kev models and a GGUF finder.

import type {
  DecisionProviderRow,
  DecisionStatus,
  DecisionTestResult,
  DownloadState,
  EngineEvent,
  HfFile,
  HfModel,
  JevDiveApi,
  KevModel,
} from '../shared/ipc';

const STATUS_LABEL: Record<string, string> = {
  ready: 'Ready',
  missing_key: 'Missing key',
  missing_sdk: 'SDK not installed',
  unreachable: 'Unreachable',
  out_of_credits: 'Out of credits',
  rate_limited: 'Rate limited',
  server_running: 'Running',
  server_starting: 'Starting',
  server_unhealthy: 'Unhealthy',
  server_stopped: 'Stopped',
};
const STATUS_GOOD = new Set(['ready', 'server_running']);
const STATUS_BUSY = new Set(['server_starting']);
const KIND_LABEL: Record<DecisionProviderRow['kind'], string> = {
  api: 'API key',
  local: 'On this PC',
  builtin: 'Built in',
};

const api = window.jevdive as JevDiveApi;
let say: (text: string, tone?: 'ok' | 'error' | '') => void = () => undefined;
let status: DecisionStatus | null = null;
let local: KevModel[] = [];
let chain: string[] = [];
let downloads: DownloadState[] = [];
let lastSearch: HfModel[] = [];
const filesByRepo = new Map<string, HfFile[]>();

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

function count(value: number): string {
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}k`;
  return String(value);
}

interface DecPeaks {
  context: number;
  vram: number;
}

/** One dot-point stat: label, a bar at value/peak of the best row on the page, and the value. */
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

function statList(items: HTMLLIElement[]): HTMLUListElement | null {
  if (!items.length) return null;
  const list = document.createElement('ul');
  list.className = 'stats';
  list.append(...items);
  return list;
}

function contextLabel(tokens: number | undefined): string {
  if (!tokens) return '';
  return tokens >= 1024 ? `${Math.round(tokens / 1024)}k ctx` : `${tokens} ctx`;
}

function statusBadge(state: string): HTMLSpanElement {
  const badge = el('span', 'badge', STATUS_LABEL[state] ?? state);
  if (STATUS_GOOD.has(state)) return badge;
  badge.classList.add('badge--off');
  if (STATUS_BUSY.has(state)) badge.classList.add('badge--busy');
  return badge;
}

function providerName(id: string): string {
  return status?.providers.find((p) => p.id === id)?.label ?? id;
}

// -- providers and the chain ---------------------------------------------------

function renderProviders(): void {
  const list = $<HTMLUListElement>('.dp__list');
  if (!status) return;
  const steps = status.chain.length;
  list.replaceChildren(
    ...status.providers.map((provider) => {
      const row = el('li', 'dp__row');
      row.dataset.id = provider.id;
      row.dataset.kind = provider.kind;

      const head = el('div', 'dp__head');
      const name = el('span', 'dp__name', provider.label);
      const model = el('span', 'dp__model', provider.model);
      head.append(name, model, statusBadge(provider.status));
      row.append(head);

      const stats = statList([
        statRow('Model', provider.model || 'default', null),
        statRow(
          'Chain',
          provider.in_chain ? `step ${provider.position} of ${steps}` : 'not in chain',
          provider.in_chain && steps ? provider.position / steps : null,
        ),
        statRow('Kind', KIND_LABEL[provider.kind] ?? provider.kind, null),
        statRow('Key', provider.kind === 'api' ? (provider.has_key ? 'saved' : 'missing') : 'not needed', null),
      ]);
      if (stats) row.append(stats);

      const note = el('p', 'field__help');
      if (provider.status === 'missing_key') note.textContent = provider.kind === 'local' ? '' : 'Paste a key below. It is kept in your Windows credential store, never in config.json.';
      else if (provider.detail) note.textContent = provider.detail;
      else if (provider.kind === 'local') note.textContent = provider.in_chain ? 'In the chain. Start a model below to use it.' : 'Start a local Kev model below, then add it to the chain.';
      else if (provider.kind === 'api') note.textContent = provider.has_key ? 'Key saved.' : '';
      if (note.textContent) row.append(note);

      if (provider.kind === 'api') {
        const keyRow = el('div', 'dp__key');
        const input = el('input');
        input.type = 'password';
        input.autocomplete = 'off';
        input.spellcheck = false;
        input.dataset.key = provider.id;
        input.placeholder = provider.has_key ? 'Saved. Paste a new key to replace it.' : 'Paste your key';
        const save = el('button', 'btn btn--small', 'Save key');
        save.type = 'button';
        save.dataset.action = 'dp-key';
        save.dataset.id = provider.id;
        keyRow.append(input, save);
        row.append(keyRow);
      }

      const toggle = el('button', 'btn btn--small', provider.in_chain ? 'Remove from chain' : 'Add to chain');
      toggle.type = 'button';
      toggle.dataset.action = 'dp-toggle';
      toggle.dataset.id = provider.id;
      row.append(toggle);
      return row;
    }),
  );
}

function renderChain(): void {
  const list = $<HTMLOListElement>('.dp__chain');
  if (!chain.length) {
    list.replaceChildren(el('li', 'dp__empty', 'The chain is empty. Add a provider above.'));
    return;
  }
  list.replaceChildren(
    ...chain.map((id, index) => {
      const row = el('li', 'dp__link');
      row.dataset.id = id;
      const position = el('span', 'dp__pos', String(index + 1));
      const name = el('span', 'dp__name', providerName(id));
      const actions = el('span', 'dp__actions');
      const up = el('button', 'btn btn--small', '↑');
      up.type = 'button';
      up.dataset.action = 'dp-up';
      up.dataset.id = id;
      up.disabled = index === 0;
      up.setAttribute('aria-label', `Move ${providerName(id)} earlier`);
      const down = el('button', 'btn btn--small', '↓');
      down.type = 'button';
      down.dataset.action = 'dp-down';
      down.dataset.id = id;
      down.disabled = index === chain.length - 1;
      down.setAttribute('aria-label', `Move ${providerName(id)} later`);
      actions.append(up, down);
      row.append(position, name, actions);
      return row;
    }),
  );
}

async function setChain(next: string[]): Promise<void> {
  try {
    const result = (await api.request('decision.chain.set', { providers: next.join(',') })) as { chain: string[]; providers: DecisionProviderRow[] };
    chain = result.chain;
    if (status) status.providers = result.providers;
    renderProviders();
    renderChain();
    say(`Chain: ${chain.map(providerName).join(' → ')}`, 'ok');
  } catch (error) {
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

// -- Test ----------------------------------------------------------------------

async function testFirst(): Promise<void> {
  const out = $<HTMLParagraphElement>('.dp__test');
  const provider = chain[0] ?? 'mock';
  out.textContent = `Testing ${providerName(provider)}…`;
  out.dataset.tone = '';
  try {
    const result = (await api.request('decision.test', { provider })) as DecisionTestResult;
    if (result.ok) {
      const confidence = typeof result.confidence === 'number' ? ` confidence ${result.confidence.toFixed(2)}` : '';
      out.textContent = `${providerName(result.provider)} picked “${result.selected}”${confidence} in ${result.ms} ms (${result.model})`;
      out.dataset.tone = 'ok';
    } else {
      out.textContent = `${providerName(result.provider)} failed (${result.reason ?? 'error'}): ${result.error ?? ''}`;
      out.dataset.tone = 'error';
    }
    await refresh();
  } catch (error) {
    out.textContent = (error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, '');
    out.dataset.tone = 'error';
  }
}

// -- local Kev models ----------------------------------------------------------

function renderLocal(): void {
  const list = $<HTMLUListElement>('.dp__local');
  if (!local.length) {
    list.replaceChildren(el('li', 'dp__empty', 'No local decision models are set up.'));
    return;
  }
  const peaks: DecPeaks = {
    context: Math.max(0, ...local.map((model) => model.context || 0)),
    vram: Math.max(0, ...local.map((model) => model.min_vram_gb || 0)),
  };
  list.replaceChildren(
    ...local.map((model) => {
      const row = el('li', 'dp__row');
      row.dataset.id = model.id;

      const head = el('div', 'dp__head');
      head.append(el('span', 'dp__name', model.label));
      const fits = el('span', model.fits ? 'badge' : 'badge badge--off', model.fits ? 'Fits your GPU' : `Needs ${model.min_vram_gb} GB`);
      head.append(fits);
      if (model.running) head.append(el('span', 'badge', 'Running'));
      else if (model.state === 'starting' || model.state === 'restarting') head.append(el('span', 'badge badge--busy', 'Starting'));
      else if (model.state === 'unhealthy') head.append(el('span', 'badge badge--off', 'Unhealthy'));
      row.append(head);

      const stats = statList([
        statRow('Context', contextLabel(model.context) || 'default', shareOf(model.context, peaks.context)),
        statRow(
          'VRAM',
          model.min_vram_gb ? `${model.min_vram_gb} GB` : 'no VRAM (CPU)',
          shareOf(model.min_vram_gb, peaks.vram),
        ),
        statRow('Runtime', `${model.kind} · port ${model.port}`, null),
        statRow('File', model.downloaded ? model.filename || 'built in' : `${model.filename || 'no file name'} · not downloaded`, null),
      ]);
      if (stats) row.append(stats);

      if (!model.downloaded) {
        const note = el(
          'p',
          'field__help',
          `Not downloaded yet: ${model.filename || 'no file name'}.${model.repo ? ` Download it from ${model.repo}, or find it on Hugging Face below.` : ' Find it on Hugging Face below and download it into the Kev folder.'}`,
        );
        row.append(note);
      }

      // The row's own download: progress bar and percentage while it runs, the error if it failed.
      const active = model.repo ? downloads.find((item) => item.repo === model.repo && item.filename === model.repo_file) : undefined;
      if (active && (active.state === 'starting' || active.state === 'downloading')) {
        const share = active.total ? Math.min(100, Math.round((active.done * 100) / active.total)) : 0;
        const bar = el('progress', 'dp__bar');
        bar.max = 100;
        bar.value = share;
        row.append(bar);
        row.append(
          el('p', 'field__help dp__pct', active.total ? `${share}% — ${bytes(active.done)} of ${bytes(active.total)}` : `${bytes(active.done)} downloaded`),
        );
      } else if (active && active.state === 'error') {
        row.append(el('p', 'field__help dp__pct', active.error || 'The download failed.'));
      }

      const actions = el('span', 'dp__actions');
      if (!model.downloaded && model.repo && model.repo_file && !(active && (active.state === 'starting' || active.state === 'downloading'))) {
        const fetch = el('button', 'btn btn--small', active && active.state === 'error' ? 'Retry download' : 'Download');
        fetch.type = 'button';
        fetch.dataset.action = 'dp-download';
        fetch.dataset.id = model.id;
        actions.append(fetch);
      }
      if (model.running) {
        const stop = el('button', 'btn btn--small', 'Stop');
        stop.type = 'button';
        stop.dataset.action = 'dp-stop';
        actions.append(stop);
      } else {
        const start = el('button', 'btn btn--small', 'Start');
        start.type = 'button';
        start.dataset.action = 'dp-start';
        start.dataset.id = model.id;
        start.disabled = !model.downloaded || !model.fits;
        actions.append(start);
      }
      const chainId = model.id === 'cua-s1' ? 'cua-s1' : 'kev';
      const toggle = el('button', 'btn btn--small', chain.includes(chainId) ? 'Remove from chain' : 'Add to chain');
      toggle.type = 'button';
      toggle.dataset.action = 'dp-toggle';
      toggle.dataset.id = chainId;
      actions.append(toggle);
      row.append(actions);
      return row;
    }),
  );
}

// -- Hugging Face --------------------------------------------------------------

function renderHf(rows: HfModel[]): void {
  const list = $<HTMLUListElement>('.dp__hf');
  if (!rows.length) {
    list.replaceChildren(el('li', 'dp__empty', 'No GGUF repositories matched. Try another name.'));
    return;
  }
  list.replaceChildren(
    ...rows.map((repo) => {
      const row = el('li', 'dp__row');
      row.dataset.repo = repo.id;
      const head = el('div', 'dp__head');
      head.append(el('span', 'dp__name', repo.id), el('span', 'dp__model', `↓ ${count(repo.downloads)} · ♥ ${count(repo.likes)}`));
      if (repo.gated) head.append(el('span', 'badge badge--off', 'Gated'));
      for (const tag of repo.tags) head.append(el('span', 'dp__tag', tag));
      row.append(head);

      const files = el('button', 'btn btn--small', 'Files');
      files.type = 'button';
      files.dataset.action = 'hf-files';
      files.dataset.repo = repo.id;
      row.append(files);

      const cached = filesByRepo.get(repo.id);
      if (cached) {
        const fileList = el('ul', 'dp__files');
        for (const file of cached) {
          const item = el('li', 'dp__file');
          item.append(el('span', 'dp__file-name', file.path.split('/').pop() ?? file.path));
          if (file.quant) item.append(el('span', 'dp__tag', file.quant));
          item.append(el('span', 'dp__file-size', bytes(file.size_bytes)));
          const download = el('button', 'btn btn--small', 'Download');
          download.type = 'button';
          download.dataset.action = 'hf-download';
          download.dataset.repo = repo.id;
          download.dataset.file = file.path;
          download.dataset.sha = file.sha256;
          item.append(download);
          fileList.append(item);
        }
        row.append(fileList);
      }
      return row;
    }),
  );
}

async function searchHf(): Promise<void> {
  const query = $<HTMLInputElement>('#hf_query').value.trim();
  if (!query) {
    say('Type a model name to search for.', 'error');
    return;
  }
  say(`Searching Hugging Face for “${query}”…`);
  try {
    const rows = (await api.request('hf.search', { query, limit: 15 })) as HfModel[];
    filesByRepo.clear();
    lastSearch = rows;
    renderHf(rows);
    say(rows.length ? `${rows.length} GGUF repositories. Open Files to pick a quant.` : 'Nothing matched.', rows.length ? 'ok' : '');
  } catch (error) {
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

async function showFiles(repo: string): Promise<void> {
  try {
    const files = (await api.request('hf.files', { repo })) as HfFile[];
    filesByRepo.set(repo, files);
    const last = lastSearch;
    renderHf(last);
    say(files.length ? `${files.length} GGUF files in ${repo}.` : `${repo} holds no GGUF files.`, files.length ? 'ok' : '');
  } catch (error) {
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

async function download(repo: string, file: string, sha: string): Promise<void> {
  try {
    await api.request('models.download', { repo, filename: file, sha256: sha });
    say(`Downloading ${file.split('/').pop()}…`);
  } catch (error) {
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

function renderDownloads(): void {
  const list = $<HTMLUListElement>('.dp__downloads');
  list.replaceChildren(
    ...downloads.map((item) => {
      const row = el('li', 'dp__row');
      row.dataset.key = `${item.repo}/${item.filename}`;
      const head = el('div', 'dp__head');
      head.append(el('span', 'dp__name', `${item.repo.split('/').pop()} · ${item.filename.split('/').pop()}`));
      const badge = el('span', item.state === 'done' ? 'badge' : 'badge badge--off', item.state);
      head.append(badge);
      row.append(head);
      if (item.state === 'downloading' || item.state === 'starting') {
        const share = item.total ? Math.min(100, Math.round((item.done * 100) / item.total)) : 0;
        const bar = el('progress', 'dp__bar');
        bar.max = 100;
        bar.value = share;
        row.append(bar);
        row.append(
          el('p', 'field__help dp__pct', item.total ? `${share}% — ${bytes(item.done)} of ${bytes(item.total)}` : `${bytes(item.done)} downloaded`),
        );
      } else if (item.state === 'error') {
        row.append(el('p', 'field__help', item.error || 'The download failed.'));
      }
      return row;
    }),
  );
}

// -- wiring --------------------------------------------------------------------

async function refresh(): Promise<void> {
  status = (await api.request('decision.status')) as DecisionStatus;
  chain = [...status.chain];
  renderProviders();
  renderChain();
  $('#dp_vram').textContent = status.vram_gb ? `${status.vram_gb} GB VRAM` : '';
  local = (await api.request('kev.models')) as KevModel[];
  renderLocal();
  downloads = (await api.request('models.downloads')) as DownloadState[];
  renderDownloads();
}

export async function loadDecision(): Promise<void> {
  try {
    await refresh();
  } catch (error) {
    say(`The decision model tab could not load: ${(error as Error).message}`, 'error');
  }
}

export function onDecisionEvent(event: EngineEvent): boolean {
  if (event.type === 'kev') {
    void refresh();
    return true;
  }
  if (event.type === 'download') {
    const state = event as unknown as DownloadState;
    const key = `${state.repo}/${state.filename}`;
    downloads = [...downloads.filter((d) => `${d.repo}/${d.filename}` !== key), state];
    renderDownloads();
    renderLocal(); // the model's own row shows the same bar, percentage and error
    const leafName = state.filename.split('/').pop() ?? state.filename;
    if (state.state === 'downloading' || state.state === 'starting') {
      const share = state.total ? ` ${Math.min(100, Math.round((state.done * 100) / state.total))}%` : '';
      say(`Downloading ${leafName}${share}${state.total ? ` — ${bytes(state.done)} of ${bytes(state.total)}` : ''}`);
    } else if (state.state === 'done') {
      say(`${state.filename.split('/').pop()} is ready.`, 'ok');
      void refresh();
    } else if (state.state === 'error') {
      say(`Download failed: ${state.error}`, 'error');
    }
    return true;
  }
  if (event.type === 'decision' && event.phase === 'chain') {
    void refresh();
    return true;
  }
  return false;
}

export function initDecisionTab(notify: (text: string, tone?: 'ok' | 'error' | '') => void): void {
  say = notify;
  const panel = $('#panel-decision');
  panel.addEventListener('click', (event) => {
    const target = (event.target as HTMLElement).closest<HTMLElement>('[data-action]');
    const action = target?.dataset.action;
    if (!action) return;
    if (action === 'decision-test') void testFirst();
    if (action === 'dp-key') {
      const id = target!.dataset.id ?? '';
      const input = panel.querySelector<HTMLInputElement>(`input[data-key="${CSS.escape(id)}"]`);
      const key = input?.value.trim() ?? '';
      if (!key) {
        say('Paste a key first.', 'error');
        return;
      }
      void api
        .request('key.set', { provider: id, api_key: key })
        .then(() => {
          if (input) input.value = '';
          say(`${providerName(id)} key saved in your credential store.`, 'ok');
          return refresh();
        })
        .catch((error: Error) => say(error.message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error'));
    }
    if (action === 'dp-toggle') {
      const id = target!.dataset.id ?? '';
      const next = chain.includes(id) ? chain.filter((name) => name !== id) : [...chain, id];
      if (!next.length) {
        say('The chain needs at least one provider.', 'error');
        return;
      }
      void setChain(next);
    }
    if (action === 'dp-up' || action === 'dp-down') {
      const id = target!.dataset.id ?? '';
      const index = chain.indexOf(id);
      const swap = action === 'dp-up' ? index - 1 : index + 1;
      if (index < 0 || swap < 0 || swap >= chain.length) return;
      const next = [...chain];
      [next[index], next[swap]] = [next[swap], next[index]];
      void setChain(next);
    }
    if (action === 'dp-download') {
      const id = target!.dataset.id ?? '';
      api.command('kev.download', { model: id });
      const row = local.find((model) => model.id === id);
      say(`Downloading ${row?.label ?? id}…`);
    }
    if (action === 'dp-start') {
      api.command('kev.select', { model: target!.dataset.id ?? '' });
      say('Starting the local decision model…');
    }
    if (action === 'dp-stop') {
      api.command('kev.stop');
      say('Stopping the local decision model…');
    }
    if (action === 'hf-search') void searchHf();
    if (action === 'hf-files') void showFiles(target!.dataset.repo ?? '');
    if (action === 'hf-download') void download(target!.dataset.repo ?? '', target!.dataset.file ?? '', target!.dataset.sha ?? '');
  });
  $<HTMLInputElement>('#hf_query').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      void searchHf();
    }
  });
}
