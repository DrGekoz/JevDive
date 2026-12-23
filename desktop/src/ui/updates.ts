// The update popup: every release's changelog, newest at the top, and one button that downloads
// the installer, closes JevDive and lets Squirrel put the new version in place and start it again.
import './fonts';
import './updates.css';
import logo from '../logo.png';
import type { EngineEvent, UpdateRelease, UpdateStatus } from '../shared/ipc';
import { applyTheme } from './theme';

const api = window.jevdive;
const $ = <T extends HTMLElement>(selector: string) =>
  document.querySelector<T>(selector)!;

const title = $('.up-title');
const sub = $('.up-sub');
const actions = $('.up-actions');
const list = $('.up-list');
const progress = $('p.up-progress');
const errorLine = $('p.up-error');
const install = $<HTMLButtonElement>('[data-action="install"]');
const check = $<HTMLButtonElement>('[data-action="check"]');
const never = $<HTMLInputElement>('input[data-action="never"]');
const page = $<HTMLAnchorElement>('[data-action="page"]');
$<HTMLImageElement>('.up-top__logo').src = logo;

let status: UpdateStatus | null = null;

/** Markdown, escaped first: GitHub release notes and CHANGELOG sections are rendered, never injected. */
function markdown(text: string): string {
  const escaped = escape(text.trim());
  const lines = escaped.split(/\r?\n/);
  const out: string[] = [];
  let inList = false;
  const closeList = () => {
    if (inList) out.push('</ul>');
    inList = false;
  };
  for (const line of lines) {
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      closeList();
      const level = Math.min(Math.max(heading[1].length, 3), 5); // never a second <h1> inside the popup
      out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
      continue;
    }
    const bullet = line.match(/^\s*(?:[-*•]|\d+\.)\s+(.*)$/);
    if (bullet) {
      if (!inList) {
        out.push('<ul>');
        inList = true;
      }
      out.push(`<li>${inline(bullet[1])}</li>`);
      continue;
    }
    closeList();
    if (!line.trim()) continue;
    if (/^---+$/.test(line.trim())) {
      out.push('<hr />');
      continue;
    }
    out.push(`<p>${inline(line)}</p>`);
  }
  closeList();
  return out.join('\n');
}

function inline(text: string): string {
  return text
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*([^*]+)\*/g, '<em>$1</em>')
    .replace(
      /\[([^\]]+)\]\((https:\/\/[^)\s]+)\)/g,
      '<a href="$2" target="_blank" rel="noreferrer">$1</a>',
    )
    .replace(
      /(^|\s)(https:\/\/[^\s<]+)/g,
      '$1<a href="$2" target="_blank" rel="noreferrer">$2</a>',
    );
}

function escape(text: string): string {
  return text
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
}

function when(value: string): string {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  });
}

function renderReleases(releases: UpdateRelease[]): void {
  if (!releases.length) {
    list.innerHTML = '<p class="up-empty">No release notes yet.</p>';
    return;
  }
  const newest = status?.latest;
  list.innerHTML = releases
    .map((release, index) => {
      const version = escape(release.version);
      const badge = release.prerelease
        ? '<span class="up-badge">pre-release</span>'
        : '';
      const here =
        release.version === newest && index === 0
          ? '<span class="up-badge up-badge--new">newest</span>'
          : '';
      const date = when(release.published);
      const notes = release.body
        ? markdown(release.body)
        : '<p class="up-empty">No notes for this release.</p>';
      return `<article class="up-release" ${index === 0 ? 'data-open="true"' : ''}>
  <header class="up-release__head">
    <h2 class="up-release__version">v${version}${here}${badge}</h2>
    <p class="up-release__meta">${escape(release.name !== release.tag ? release.name : '')}${release.name !== release.tag && date ? ' · ' : ''}${escape(date)}</p>
  </header>
  <div class="up-release__body">${notes}</div>
</article>`;
    })
    .join('\n');
  // Every release is open; the newest sits first, so the changelog reads from the top down.
  for (const article of list.querySelectorAll<HTMLElement>('.up-release'))
    article.dataset.open = 'true';
}

function render(): void {
  if (!status) return;
  const { available, latest, current, state } = status;
  title.textContent = available
    ? 'Update available'
    : state === 'checking'
      ? 'Checking for updates'
      : 'JevDive is up to date';
  const parts: string[] = [];
  if (available && latest)
    parts.push(`JevDive ${latest} is ready — you have ${current}.`);
  else if (state === 'checking')
    parts.push('Asking GitHub for the newest release…');
  else parts.push(`This copy is ${current}.`);
  if (status.checked_at) parts.push(`Checked ${when(status.checked_at)}.`);
  sub.textContent = parts.join(' ');
  actions.hidden = false;
  never.checked = status.never;
  install.hidden = !available;
  install.disabled = state === 'download' || state === 'install';
  check.disabled =
    state === 'checking' || state === 'download' || state === 'install';
  install.textContent =
    state === 'download' || state === 'install' ? 'Updating…' : 'Update now';
  page.href =
    status.releases[0]?.url ?? 'https://github.com/DrGekoz/JevDive/releases';
  page.hidden = false; // the GitHub link stays whether or not there is something to install
  progress.hidden = !status.text;
  progress.textContent = status.text;
  if (status.state === 'download' && status.total) {
    const percent = Math.min(
      100,
      Math.round((status.done / status.total) * 100),
    );
    progress.textContent = `${status.text} (${percent}%)`;
  }
  errorLine.hidden = !status.error;
  errorLine.textContent = status.error;
  if (!available && status.state !== 'download' && status.state !== 'install') {
    // Nothing to install: an honest hint for a copy that cannot replace itself.
    if (!status.supported) {
      errorLine.hidden = false;
      errorLine.textContent =
        'This build cannot install the update itself — use View on GitHub to download it.';
    } else if (errorLine.hidden) {
      errorLine.hidden = true;
    }
  }
  renderReleases(status.releases);
}

async function ask(
  type: 'updates.status' | 'updates.check' | 'updates.install',
): Promise<void> {
  try {
    const answer = (await api.request(type)) as UpdateStatus;
    status = answer;
    render();
  } catch (error) {
    errorLine.hidden = false;
    errorLine.textContent =
      error instanceof Error ? error.message : String(error);
  }
}

install.addEventListener('click', () => void ask('updates.install'));
check.addEventListener('click', () => void ask('updates.check'));
page.addEventListener('click', (event) => event.stopPropagation()); // the main process opens https links itself
$('[data-action="close"]').addEventListener('click', () =>
  api.ui('updates:close'),
);
never.addEventListener('change', async () => {
  try {
    const answer = (await api.request('updates.never', {
      never: never.checked,
    })) as UpdateStatus;
    status = answer;
    render();
  } catch {
    never.checked = !never.checked;
  }
});

api.onEvent((event: EngineEvent) => {
  if (event.type === 'updates') {
    status = event as unknown as UpdateStatus;
    render();
  }
  if (event.type === 'theme') applyTheme(event.theme);
});

void ask('updates.status');
