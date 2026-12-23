// Screenshot of the update popup with the real release list from GitHub.
//
//   npm run capture:updates        (from desktop/; writes .captures/updates.png)
//
// The page is the built renderer in Electron with a stand-in preload, fed live GitHub data, so the
// changelogs in the picture are the ones users will see.
import { app, BrowserWindow, ipcMain } from 'electron';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const SCALE = 2;
const SIZE = { width: 640, height: 740 };
const here = path.dirname(fileURLToPath(import.meta.url));
const desktop = path.resolve(here, '..');
const repo = path.resolve(desktop, '..');
const pages = path.join(desktop, '.vite', 'renderer', 'main_window');
const out = path.join(desktop, '.captures');

app.commandLine.appendSwitch('force-device-scale-factor', String(SCALE));
if (process.env.CAPTURE_NO_GPU) app.disableHardwareAcceleration();

const preload = path.join(os.tmpdir(), 'jevdive-capture-preload.cjs');
fs.writeFileSync(
  preload,
  `const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('jevdive', {
  request: (type, payload) => ipcRenderer.invoke('capture:request', type, payload),
  command: () => {},
  layout: () => {},
  ui: () => {},
  onEvent: (callback) => { ipcRenderer.on('capture:event', (_e, event) => callback(event)); return () => {}; },
});`,
);

/** The real releases, as the update checker sees them. */
async function liveStatus() {
  const response = await fetch(
    'https://api.github.com/repos/DrGekoz/JevDive/releases?per_page=20',
    {
      headers: {
        Accept: 'application/vnd.github+json',
        'User-Agent': 'jevdive-capture',
      },
    },
  );
  if (!response.ok) throw new Error(`GitHub answered ${response.status}`);
  const releases = await response.json();
  const rows = releases.map((release) => ({
    version: String(release.tag_name).replace(/^v/, ''),
    tag: release.tag_name,
    name: release.name || release.tag_name,
    published: release.published_at,
    url: release.html_url,
    body: release.body || '',
    setup: null,
    sums: null,
    prerelease: Boolean(release.prerelease),
  }));
  return {
    supported: false,
    current: '0.6.0',
    latest: rows[0]?.version ?? null,
    available: true,
    never: false,
    checked_at: new Date().toISOString(),
    releases: rows,
    state: 'idle',
    error: '',
    done: 0,
    total: 0,
    text: '',
  };
}

const settle = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function main() {
  if (!fs.existsSync(path.join(pages, 'updates.html')))
    throw new Error(`build the pages first: ${pages} is missing`);
  const status = await liveStatus();
  console.log(
    `live releases: ${status.releases.length}, newest ${status.latest}`,
  );
  ipcMain.handle('capture:request', (_event, type) => {
    if (type === 'updates.status') return status;
    if (type === 'updates.check') return status;
    return {};
  });
  fs.mkdirSync(out, { recursive: true });
  const win = new BrowserWindow({
    x: 0,
    y: 0,
    width: SIZE.width,
    height: SIZE.height,
    useContentSize: true,
    frame: false,
    focusable: false,
    skipTaskbar: true,
    backgroundColor: '#fbf8f1',
    webPreferences: { preload, contextIsolation: true, sandbox: true },
  });
  win.setOpacity(Number(process.env.CAPTURE_OPACITY ?? '0'));
  await win.loadFile(path.join(pages, 'updates.html'));
  await win.webContents.executeJavaScript(
    'document.fonts.ready.then(() => true)',
  );
  win.webContents.send('capture:event', { type: 'updates', ...status });
  await settle(900);
  const image = await win.webContents.capturePage({
    x: 0,
    y: 0,
    width: SIZE.width,
    height: SIZE.height,
  });
  fs.writeFileSync(path.join(out, 'updates.png'), image.toPNG());
  const size = image.getSize();
  console.log(
    `updates.png ${size.width}x${size.height} -> ${path.join(out, 'updates.png')}`,
  );
  const shape = await win.webContents.executeJavaScript(
    `(() => ({ releases: document.querySelectorAll('.up-release').length,
               title: document.querySelector('.up-title').textContent,
               sub: document.querySelector('.up-sub').textContent,
               scroll: document.querySelector('.up-list').scrollHeight,
               first: document.querySelector('.up-release__version').textContent }))()`,
  );
  console.log(JSON.stringify(shape));
  win.destroy();
}

app
  .whenReady()
  .then(main)
  .then(
    () => app.exit(0),
    (error) => {
      console.error(error);
      app.exit(1);
    },
  );
