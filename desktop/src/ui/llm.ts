// The LLM tab's text chain: the active provider writes the text first, then these in order.
// Each step is a provider plus the model its Model field held when "Add to chain" was pressed
// on that provider's page. Reordering changes only who composes text; the LLM never clicks.

import type { EngineEvent, JevDiveApi } from '../shared/ipc';

interface LlmVision {
  provider: string;
  model: string;
  capable: boolean;
  reason: string;
}

interface LlmEntry {
  provider: string;
  model: string;
}

interface LlmChainStatus {
  chain: string[];
  entries?: LlmEntry[];
  choices: string[];
  active: string;
  vision?: LlmVision;
}

const api = window.jevdive as JevDiveApi;
let say: (text: string, tone?: 'ok' | 'error' | '') => void = () => undefined;
let entries: LlmEntry[] = [];
let choices: string[] = [];
let active = '';
let vision: LlmVision | undefined;

const LABEL: Record<string, string> = {
  chatgpt: 'ChatGPT',
  opencode: 'OpenCode',
  'gemini-cli': 'Gemini CLI',
  openai: 'OpenAI',
  anthropic: 'Anthropic',
  gemini: 'Gemini',
  xai: 'xAI',
  groq: 'Groq',
  mistral: 'Mistral',
  together: 'Together',
  openrouter: 'OpenRouter',
  magnitude: 'JevDive Inference',
  ollama: 'Ollama',
  lmstudio: 'LM Studio',
  fireworks: 'Fireworks',
  deepinfra: 'DeepInfra',
  github: 'GitHub Models',
  nvidia: 'NVIDIA',
};

const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;

function el<K extends keyof HTMLElementTagNameMap>(tag: K, className?: string, text?: string): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function name(id: string): string {
  return LABEL[id] ?? id.replace(/(^|[-_])([a-z])/g, (_, __, letter: string) => ` ${letter.toUpperCase()}`).trim();
}

function shortModel(model: string): string {
  if (!model) return '';
  const leaf = model.split(/[/\\]/).pop() ?? model;
  return leaf.length > 34 ? `${leaf.slice(0, 31)}…` : leaf;
}

/** "provider" or "provider=model": the same spelling composer.set_chain reads. */
function wire(list: LlmEntry[]): string {
  return list.map((entry) => (entry.model ? `${entry.provider}=${entry.model}` : entry.provider)).join(',');
}

/** The vision verdict line, made in JS so the HTML template keeps its shape. */
function renderVision(): void {
  const block = $<HTMLElement>('.llm-chain');
  let line = block.querySelector<HTMLParagraphElement>('.llm-chain__vision');
  if (!line) {
    line = el('p', 'field__help mag__message llm-chain__vision');
    line.setAttribute('role', 'status');
    const list = $<HTMLOListElement>('.llm-chain__list');
    list.before(line);
  }
  if (!vision) {
    line.hidden = true;
    return;
  }
  line.hidden = false;
  const who = vision.model || name(vision.provider);
  line.textContent = vision.capable ? `Vision: ${who} reads images` : vision.reason;
  line.dataset.tone = vision.capable ? '' : 'error';
}

function render(): void {
  const list = $<HTMLOListElement>('.llm-chain__list');
  list.replaceChildren(
    ...entries.map((entry, index) => {
      const id = entry.provider;
      const row = el('li', 'dp__link');
      row.dataset.id = id;
      const position = el('span', 'dp__pos', String(index + 1));
      const parts = [name(id)];
      if (entry.model) parts.push(shortModel(entry.model));
      if (index === 0 && id === active) parts.push('(active)');
      const label = el('span', 'dp__name', parts.join(' · '));
      if (entry.model) label.title = `${name(id)} writes with ${entry.model}`;
      row.append(position, label);
      if (index > 0) {
        const actions = el('span', 'dp__actions');
        const up = el('button', 'btn btn--small', '↑');
        up.type = 'button';
        up.dataset.action = 'llm-up';
        up.dataset.id = id;
        up.disabled = index === 1;
        up.setAttribute('aria-label', `Write with ${name(id)} earlier`);
        const down = el('button', 'btn btn--small', '↓');
        down.type = 'button';
        down.dataset.action = 'llm-down';
        down.dataset.id = id;
        down.disabled = index === entries.length - 1;
        down.setAttribute('aria-label', `Write with ${name(id)} later`);
        const remove = el('button', 'btn btn--small', 'Remove');
        remove.type = 'button';
        remove.dataset.action = 'llm-remove';
        remove.dataset.id = id;
        remove.setAttribute('aria-label', `Remove ${name(id)} from the chain`);
        actions.append(up, down, remove);
        row.append(actions);
      }
      return row;
    }),
  );
  renderVision();
  syncAddButton();
}

/** The "Add to chain" button beside Fetch models: off when this provider is already a step. */
function syncAddButton(): void {
  const add = document.querySelector<HTMLButtonElement>('[data-action="llm-add-current"]');
  if (!add) return;
  const current = String(add.dataset.provider ?? '');
  add.hidden = false;
  add.disabled = Boolean(current) && entries.some((entry) => entry.provider === current);
  add.title = add.disabled ? `${name(current)} is already in the text chain` : 'Add the model in the Model field to the text chain';
}

/** Settings tells this module which provider page is open so the Add to chain button knows. */
export function setChainProvider(provider: string): void {
  const add = document.querySelector<HTMLButtonElement>('[data-action="llm-add-current"]');
  if (!add) return;
  add.dataset.provider = provider;
  syncAddButton();
}

/** "Add to chain" on a provider page: adds that provider with the model its Model field holds. */
export async function addChainEntry(provider: string, model: string): Promise<void> {
  if (!provider) return;
  if (provider === active) {
    say(`${name(provider)} is the active provider - it is always first in the chain.`, 'ok');
    return;
  }
  if (entries.some((entry) => entry.provider === provider)) {
    say(`${name(provider)} is already in the chain - remove it first to change its model.`, 'error');
    return;
  }
  await setChain([...entries, { provider, model }]);
}

async function setChain(next: LlmEntry[]): Promise<void> {
  try {
    const result = (await api.request('llm.chain.set', { providers: wire(next) })) as LlmChainStatus;
    apply(result);
    render();
    say(
      `Text chain: ${entries.map((entry) => (entry.model ? `${name(entry.provider)} (${shortModel(entry.model)})` : name(entry.provider))).join(' → ')}`,
      'ok',
    );
  } catch (error) {
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

function apply(result: LlmChainStatus): void {
  choices = result.choices ?? choices;
  active = result.active;
  vision = result.vision ?? vision;
  entries = result.entries ?? result.chain.map((provider) => ({ provider, model: '' }));
}

export async function loadLlmChain(): Promise<void> {
  try {
    const result = (await api.request('llm.status', {})) as LlmChainStatus;
    apply(result);
    render();
  } catch {
    // the tab still works without the chain block; nothing to say here
  }
}

export function onLlmEvent(event: EngineEvent): boolean {
  if (event.type !== 'llm') return false;
  const phase = String(event.phase ?? '');
  if (phase === 'chain') void loadLlmChain();
  if (phase === 'composed') {
    // the vision planner wrote the text: surface it through the same notify line as the rest of the tab
    const text = String(event.text ?? '').trim();
    if (text) say(text, 'ok');
    return true;
  }
  if (phase === 'compose_error') {
    const text = String(event.text ?? '').trim();
    say(text || 'the LLM chain could not read the image', 'error');
    return true;
  }
  return true;
}

export function initLlmChain(notify: (text: string, tone?: 'ok' | 'error' | '') => void): void {
  say = notify;
  const block = $<HTMLElement>('.llm-chain');
  block.addEventListener('click', (event) => {
    const button = (event.target as HTMLElement).closest<HTMLButtonElement>('button[data-action]');
    if (!button) return;
    const action = button.dataset.action;
    const id = button.dataset.id ?? '';
    const index = entries.findIndex((entry) => entry.provider === id);
    if (index < 1) return;
    if (action === 'llm-remove') {
      void setChain(entries.filter((entry) => entry.provider !== id));
      return;
    }
    const swap = action === 'llm-up' ? index - 1 : action === 'llm-down' ? index + 1 : -1;
    if (swap < 1 || swap >= entries.length) return;
    const next = [...entries];
    [next[index], next[swap]] = [next[swap], next[index]];
    void setChain(next);
  });
}
