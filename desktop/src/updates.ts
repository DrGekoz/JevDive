// The update checker: reads JevDive's GitHub releases, compares the newest tag with this build,
// keeps the changelog of every release for the popup, and (on an installed Windows build) downloads
// the Squirrel installer, runs it and steps aside: Squirrel replaces app-<version> and starts the
// new copy itself.
import { createHash } from 'node:crypto';
import fs from 'node:fs';
import https from 'node:https';
import path from 'node:path';
import { spawn } from 'node:child_process';
import type { UpdateRelease, UpdateStatus } from './shared/ipc';

const REPO = 'DrGekoz/JevDive';
const API = `https://api.github.com/repos/${REPO}/releases?per_page=60`;
const CHANGELOG = `https://raw.githubusercontent.com/${REPO}/main/CHANGELOG.md`;
const USER_AGENT = 'JevDive';
const TIMEOUT_MS = 15_000;
const AUTO_EVERY_MS = 6 * 60 * 60 * 1000; // an installed JevDive asks GitHub again every six hours

interface Saved {
  never?: boolean;
  seen?: string; // the version the popup was closed on: it does not reopen by itself for that version
  checked_at?: string;
  releases?: UpdateRelease[];
  latest?: string | null;
}

interface Context {
  current: string;
  dir: () => string; // app.getPath('userData'), only called once the app is ready
  emit: (status: UpdateStatus) => void; // push to the open update window
  open: (status: UpdateStatus) => void; // show the window (the updater decides when)
  canInstall: boolean; // this build can replace itself: an installed Windows copy
  quit: () => void; // close JevDive so the installer can replace files it is holding open
  onState: () => void; // tray label refresh
}

/** Digits only, so 0.10.0 sorts above 0.9.9: "v0.7.0" -> [0, 7, 0]. */
function parts(version: string): number[] {
  return version
    .replace(/^v/i, '')
    .trim()
    .split('.')
    .map((piece) => Number.parseInt(piece, 10) || 0);
}

export function newer(a: string, b: string): boolean {
  const left = parts(a);
  const right = parts(b);
  for (let i = 0; i < Math.max(left.length, right.length); i += 1) {
    const one = left[i] ?? 0;
    const two = right[i] ?? 0;
    if (one !== two) return one > two;
  }
  return false;
}

function get(
  url: string,
  redirects = 0,
): Promise<{
  body: string;
  headers: Record<string, string | string[] | undefined>;
}> {
  return new Promise((resolve, reject) => {
    if (redirects > 5) return reject(new Error('too many redirects'));
    const request = https.get(
      url,
      {
        headers: {
          'User-Agent': USER_AGENT,
          Accept: 'application/vnd.github+json',
        },
        timeout: TIMEOUT_MS,
      },
      (response) => {
        const code = response.statusCode ?? 0;
        const location = response.headers.location;
        if (code >= 300 && code < 400 && typeof location === 'string') {
          response.resume();
          resolve(get(new URL(location, url).toString(), redirects + 1));
          return;
        }
        if (code !== 200) {
          response.resume();
          reject(
            new Error(code === 404 ? 'not found' : `GitHub answered ${code}`),
          );
          return;
        }
        let body = '';
        response.setEncoding('utf8');
        response.on('data', (chunk: string) => {
          body += chunk;
        });
        response.on('end', () => resolve({ body, headers: response.headers }));
      },
    );
    request.on('timeout', () =>
      request.destroy(new Error('GitHub took too long to answer')),
    );
    request.on('error', reject);
  });
}

/** The changelog headings ("## v0.6.0 — ...") split into one body per version, best effort. */
function changelogSections(text: string): Map<string, string> {
  const sections = new Map<string, string>();
  const pieces = text.split(/\n(?=##\s)/);
  for (const piece of pieces) {
    const heading = piece.match(/^##\s+[^\n]*?(v?\d+\.\d+(?:\.\d+)?)/i);
    if (!heading) continue;
    const version = heading[1].replace(/^v/i, '');
    sections.set(version, piece.trim());
  }
  return sections;
}

function assetFor(release: Record<string, unknown>): {
  setup: string | null;
  sums: string | null;
  page: string;
} {
  const assets = Array.isArray(release.assets)
    ? (release.assets as Array<Record<string, unknown>>)
    : [];
  const named = assets.filter(
    (entry) =>
      typeof entry.name === 'string' &&
      typeof entry.browser_download_url === 'string',
  );
  const setup = named.find(
    (entry) =>
      /\.exe$/i.test(String(entry.name)) && /setup/i.test(String(entry.name)),
  );
  const sums = named.find((entry) => /SHA256SUMS/i.test(String(entry.name)));
  const page =
    typeof release.html_url === 'string'
      ? release.html_url
      : `https://github.com/${REPO}/releases`;
  return {
    setup: setup ? String(setup.browser_download_url) : null,
    sums: sums ? String(sums.browser_download_url) : null,
    page,
  };
}

export class Updater {
  private saved: Saved = {};
  private releases: UpdateRelease[] = [];
  private latest: string | null = null;
  private checkedAt = '';
  private state: UpdateStatus['state'] = 'idle';
  private error = '';
  private done = 0;
  private total = 0;
  private text = '';
  private busy = false;

  constructor(private readonly ctx: Context) {}

  /** Read the saved state. Called once, after the app is ready and userData is known. */
  init(): UpdateStatus {
    this.load();
    this.push();
    return this.status();
  }

  private file(): string {
    return path.join(this.ctx.dir(), 'updates.json');
  }

  private load(): void {
    try {
      const data = JSON.parse(fs.readFileSync(this.file(), 'utf8')) as Saved;
      if (typeof data !== 'object' || data === null) return;
      this.saved = data;
      this.releases = Array.isArray(data.releases) ? data.releases : [];
      this.latest = typeof data.latest === 'string' ? data.latest : null;
      this.checkedAt =
        typeof data.checked_at === 'string' ? data.checked_at : '';
    } catch {
      // No file yet, or one we cannot read: the first check fills it in.
    }
  }

  private save(): void {
    const data: Saved = {
      never: Boolean(this.saved.never),
      seen: this.saved.seen,
      checked_at: this.checkedAt,
      releases: this.releases,
      latest: this.latest,
    };
    try {
      fs.writeFileSync(this.file(), JSON.stringify(data, null, 1));
    } catch {
      // A read-only user folder only costs the memory of "never show again".
    }
  }

  status(): UpdateStatus {
    const latest = this.latest;
    return {
      supported: this.ctx.canInstall,
      current: this.ctx.current,
      latest,
      available: Boolean(latest && newer(latest, this.ctx.current)),
      never: Boolean(this.saved.never),
      checked_at: this.checkedAt,
      releases: this.releases,
      state: this.state,
      error: this.error,
      done: this.done,
      total: this.total,
      text: this.text,
    };
  }

  /** What the tray says: nothing, or the newest version waiting. */
  label(): string {
    const status = this.status();
    if (status.available) return `Update available — v${status.latest}`;
    return 'Check for updates…';
  }

  private push(): void {
    this.ctx.emit(this.status());
    this.ctx.onState();
  }

  setNever(never: boolean): UpdateStatus {
    this.saved.never = never;
    this.save();
    this.push();
    return this.status();
  }

  /** Called once when the window closes: the same version does not reopen by itself. */
  markSeen(): void {
    if (!this.latest) return;
    this.saved.seen = this.latest;
    this.save();
  }

  /** Read GitHub's releases, keep the newest and every changelog, then say whether it is news. */
  async check(openWhenAvailable: boolean): Promise<UpdateStatus> {
    if (this.busy) return this.status();
    this.busy = true;
    this.state = 'checking';
    this.error = '';
    this.text = 'Asking GitHub for the newest release…';
    this.push();
    try {
      const { body } = await get(API);
      const list = JSON.parse(body) as Array<Record<string, unknown>>;
      if (!Array.isArray(list))
        throw new Error('GitHub sent something unexpected');
      const releases: UpdateRelease[] = [];
      for (const entry of list) {
        if (!entry || entry.draft === true) continue;
        const tag = String(entry.tag_name ?? '').trim();
        if (!tag) continue;
        const version = tag.replace(/^v/i, '');
        const assets = assetFor(entry);
        releases.push({
          version,
          tag,
          name: String(entry.name ?? tag).trim() || tag,
          published: String(entry.published_at ?? entry.created_at ?? ''),
          url: assets.page,
          body: String(entry.body ?? '').trim(),
          setup: assets.setup,
          sums: assets.sums,
          prerelease: entry.prerelease === true,
        });
      }
      releases.sort((a, b) =>
        newer(a.version, b.version) ? -1 : newer(b.version, a.version) ? 1 : 0,
      );
      this.releases = releases;
      this.latest = releases.length ? releases[0].version : null;
      this.checkedAt = new Date().toISOString();
      // The CHANGELOG is the curated story; a release without one keeps GitHub's own notes.
      try {
        const changelog = await get(CHANGELOG);
        const sections = changelogSections(changelog.body);
        for (const release of this.releases) {
          const section = sections.get(release.version);
          if (section) release.body = section;
        }
      } catch {
        // No changelog at that path: the release notes stand in for it.
      }
      this.save();
      this.state = 'idle';
      this.text = '';
      this.push();
      if (openWhenAvailable && this.shouldPrompt())
        this.ctx.open(this.status());
      return this.status();
    } catch (error) {
      this.state = 'error';
      this.error = error instanceof Error ? error.message : String(error);
      this.text = '';
      this.push();
      return this.status();
    } finally {
      this.busy = false;
    }
  }

  /** An update the user has not muted, has not closed, and has not already been told about. */
  private shouldPrompt(): boolean {
    const status = this.status();
    return (
      status.available && !status.never && this.saved.seen !== status.latest
    );
  }

  /** Download the installer, then hand over to it. Windows installed builds only. */
  async install(): Promise<UpdateStatus> {
    const status = this.status();
    if (!status.available || !this.latest)
      throw new Error('JevDive is already up to date');
    const release = this.releases.find(
      (entry) => entry.version === this.latest,
    );
    if (!release) throw new Error('That release is gone from GitHub');
    if (!this.ctx.canInstall || !release.setup) {
      // A build that cannot replace itself still opens the download page rather than pretending.
      return this.status();
    }
    const folder = path.join(this.ctx.dir(), 'updates', release.version);
    fs.mkdirSync(folder, { recursive: true });
    const installer = path.join(
      folder,
      path.basename(new URL(release.setup).pathname),
    );
    this.state = 'download';
    this.error = '';
    this.done = 0;
    this.total = 0;
    this.text = `Downloading ${path.basename(installer)}…`;
    this.push();
    try {
      await this.download(release.setup, installer, release.sums);
      this.state = 'install';
      this.text =
        'Starting the installer. JevDive closes and reopens when it finishes.';
      this.push();
      // Detached, so the installer outlives this process: Squirrel then replaces app-<version>,
      // makes the shortcuts and launches the new copy.
      spawn(installer, ['--silent=false'], {
        detached: true,
        stdio: 'ignore',
        cwd: folder,
      }).unref();
      // Give the spawned process a moment to start before the app exits, or Squirrel's setup
      // finds the running exe still holding its files and refuses to replace them.
      setTimeout(() => this.ctx.quit(), 1_500);
      return this.status();
    } catch (error) {
      this.state = 'error';
      this.error = error instanceof Error ? error.message : String(error);
      this.text = '';
      this.push();
      return this.status();
    }
  }

  private download(
    url: string,
    target: string,
    sumsUrl: string | null,
    redirects = 0,
  ): Promise<void> {
    return new Promise((resolve, reject) => {
      if (redirects > 5) return reject(new Error('too many redirects'));
      const request = https.get(
        url,
        { headers: { 'User-Agent': USER_AGENT }, timeout: TIMEOUT_MS },
        (response) => {
          const code = response.statusCode ?? 0;
          const location = response.headers.location;
          if (code >= 300 && code < 400 && typeof location === 'string') {
            response.resume();
            this.download(
              new URL(location, url).toString(),
              target,
              sumsUrl,
              redirects + 1,
            ).then(resolve, reject);
            return;
          }
          if (code !== 200) {
            response.resume();
            reject(new Error(`the download answered ${code}`));
            return;
          }
          const total = Number.parseInt(
            String(response.headers['content-length'] ?? '0'),
            10,
          );
          this.total = Number.isFinite(total) ? total : 0;
          let done = 0;
          let lastPush = 0;
          const digest = createHash('sha256');
          const part = `${target}.part`;
          const out = fs.createWriteStream(part);
          response.on('data', (chunk: Buffer) => {
            done += chunk.length;
            digest.update(chunk);
            out.write(chunk);
            const now = Date.now();
            if (now - lastPush > 250) {
              lastPush = now;
              this.done = done;
              this.text = `Downloading ${path.basename(target)} — ${human(done)} of ${this.total ? human(this.total) : 'the installer'}`;
              this.push();
            }
          });
          response.on('end', () => {
            out.end(() => {
              const sha = digest.digest('hex');
              try {
                fs.rmSync(target, { force: true });
                fs.renameSync(part, target);
              } catch (error) {
                reject(error);
                return;
              }
              this.done = done;
              this.total = this.total || done;
              // When the release publishes SHA256SUMS.txt, the installer must match it.
              if (sumsUrl) {
                get(sumsUrl)
                  .then(({ body }) => {
                    const line = body
                      .split(/\r?\n/)
                      .find((entry) =>
                        entry
                          .toLowerCase()
                          .includes(path.basename(target).toLowerCase()),
                      );
                    const expected = line
                      ?.trim()
                      .split(/\s+/)[0]
                      ?.toLowerCase();
                    if (expected && expected !== sha)
                      reject(
                        new Error(
                          'the download did not match its published SHA-256',
                        ),
                      );
                    resolve();
                  })
                  .catch(() => resolve()); // a missing sums file is not a reason to refuse a good download
                return;
              }
              resolve();
            });
          });
          response.on('error', reject);
        },
      );
      request.on('timeout', () =>
        request.destroy(new Error('the download stalled')),
      );
      request.on('error', reject);
    });
  }
}

function human(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(1)} ${units[unit]}`;
}

export const AUTO_CHECK_MS = AUTO_EVERY_MS;
