// The LLM tab's text chain: the active provider writes the text first, then these in order.
// Reordering changes only who composes text; the LLM never clicks or dispatches anything.

import type { EngineEvent, JevDiveApi } from '../shared/ipc';

interface LlmVision {
  provider: string;
  model: string;
  capable: boolean;
  reason: string;
}

interface LlmChainStatus {
  chain: string[];
  choices: string[];
  active: string;
  vision?: LlmVision;
}

const api = window.jevdive as JevDiveApi;
let say: (text: string, tone?: 'ok' | 'error' | '') => void = () => undefined;
let chain: string[] = [];
let choices: string[] = [];
let active = '';
let vision: LlmVision | undefined;

const LABEL: Record<string, string> = {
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
    ...chain.map((id, index) => {
      const row = el('li', 'dp__link');
      row.dataset.id = id;
      const position = el('span', 'dp__pos', String(index + 1));
      const label = el('span', 'dp__name', index === 0 && id === active ? `${name(id)} (active)` : name(id));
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
        down.disabled = index === chain.length - 1;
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

  const pick = $<HTMLSelectElement>('.llm-chain__pick');
  const rest = choices.filter((id) => !chain.includes(id));
  pick.replaceChildren(
    ...(rest.length ? rest.map((id) => el('option', undefined, name(id))) : [el('option', undefined, 'Every provider is in the chain')]),
  );
  rest.forEach((id, index) => {
    pick.options[index].value = id;
  });
  pick.disabled = rest.length === 0;
  const add = $<HTMLButtonElement>('[data-action="llm-add"]');
  add.disabled = rest.length === 0;
  renderVision();
}

async function setChain(next: string[]): Promise<void> {
  try {
    const result = (await api.request('llm.chain.set', { providers: next.join(',') })) as LlmChainStatus;
    chain = result.chain;
    choices = result.choices;
    active = result.active;
    vision = result.vision ?? vision;
    render();
    say(`Text chain: ${chain.map(name).join(' → ')}`, 'ok');
  } catch (error) {
    say((error as Error).message.replace(/^Error invoking remote method '[^']+': (Error: )?/, ''), 'error');
  }
}

export async function loadLlmChain(): Promise<void> {
  try {
    const result = (await api.request('llm.status', {})) as LlmChainStatus;
    chain = result.chain;
    choices = result.choices;
    active = result.active;
    vision = result.vision ?? vision;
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
    if (action === 'llm-add') {
      const pick = $<HTMLSelectElement>('.llm-chain__pick');
      if (pick.value) void setChain([...chain, pick.value]);
      return;
    }
    const index = chain.indexOf(id);
    if (index < 1) return;
    if (action === 'llm-remove') {
      void setChain(chain.filter((name_) => name_ !== id));
      return;
    }
    const swap = action === 'llm-up' ? index - 1 : action === 'llm-down' ? index + 1 : -1;
    if (swap < 1 || swap >= chain.length) return;
    const next = [...chain];
    [next[index], next[swap]] = [next[swap], next[index]];
    void setChain(next);
  });
}
