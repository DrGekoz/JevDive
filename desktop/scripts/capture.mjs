// Screenshots of the real bar and settings pages for the website, with scripted engine events.
//
//   npm run capture            (from desktop/; writes ../site/public/captures)
//
// Each page is the built renderer, loaded in Electron with a stand-in for the preload API,
// so it looks exactly like the app. Images are 2x; captures.json records CSS pixels and,
// for settings, where the fields the site points at sit.
import { app, BrowserWindow, ipcMain } from 'electron';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const SCALE = 2;
const BAR_SIZE = { width: 720, height: 600 }; // the bar window, as main.ts sizes it
const PILL_SIZE = { width: 520, height: 72 };
const SETTINGS_SIZE = { width: 760, height: 560 }; // its smallest size, the closest to a dialog
const here = path.dirname(fileURLToPath(import.meta.url));
const desktop = path.resolve(here, '..');
const repo = path.resolve(desktop, '..');
const pages = path.join(desktop, '.vite', 'renderer', 'main_window');
const out = path.resolve(process.argv.at(-1)?.endsWith('captures') ? process.argv.at(-1) : path.join(repo, 'site', 'public', 'captures'));

app.commandLine.appendSwitch('force-device-scale-factor', String(SCALE));
// Software compositing when the GPU refuses a surface for capture (CAPTURE_NO_GPU=1).
if (process.env.CAPTURE_NO_GPU) app.disableHardwareAcceleration();

/** What the settings page asks the engine for: the real provider list, as on a fresh install with OpenAI picked. */
function settingsFixture() {
  const python = process.env.JEVDIVE_PYTHON || path.join(repo, '.venv', 'Scripts', 'python.exe');
  const code = [
    'import json',
    'from jevdive import bridges, engine, secrets',
    'from jevdive.config import Config',
    'from jevdive.speech import KOKORO_VOICES',
    'secrets.get_key = lambda provider: None',
    'bridges.shutil.which = lambda exe: exe',
    'cfg = Config(provider="openai")',
    'print(json.dumps({"config": {k: getattr(cfg, k) for k in engine.SETTABLE}, "hotkey": cfg.hotkey,',
    '                  "can_speak": False, "voices": list(KOKORO_VOICES),',
    '                  "providers": engine.providers(), "ready": False}))',
  ].join('\n');
  return JSON.parse(execFileSync(python, ['-c', code], { cwd: repo, encoding: 'utf8' }));
}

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

const BAR = [
  {
    name: 'bar-ask',
    selector: '.card',
    events: [{ type: 'recording', on: true }, { type: 'transcript', text: 'Where do I paste my API key?' }],
  },
  {
    name: 'bar-running',
    selector: '.pill',
    events: [
      { type: 'recording', on: true },
      { type: 'working', on: true },
      { type: 'tool', text: 'Opening Wi-Fi settings' },
    ],
  },
  {
    name: 'bar-review',
    selector: '.card',
    events: [
      { type: 'recording', on: true },
      { type: 'transcript', text: "Reply to Alex that I'll be there at 3" },
      { type: 'working', on: true },
      { type: 'tool', text: 'Writing the reply to Alex' },
      { type: 'confirm', text: 'press(element=12) on button "Send" — sends the email to Alex' },
    ],
  },
  {
    name: 'bar-done',
    selector: '.card',
    events: [
      { type: 'recording', on: true },
      { type: 'transcript', text: 'Connect me to the home Wi-Fi' },
      { type: 'working', on: true },
      { type: 'tool', text: 'Opening Wi-Fi settings' },
      { type: 'finished', answer: "Done. Wi-Fi settings are open and you're connected to Home-5G." },
    ],
  },
  {
    name: 'bar-sorted',
    selector: '.card',
    events: [
      { type: 'recording', on: true },
      { type: 'transcript', text: 'Sort my Downloads folder' },
      { type: 'working', on: true },
      { type: 'tool', text: 'Moving 214 files into folders' },
      { type: 'finished', answer: 'Done. 214 files moved into Documents, Images, Installers and Archives.' },
    ],
  },
];

function window(width, height, transparent) {
  // Shown but see-through: a hidden or off-screen window does not paint, and offscreen rendering ignores the 2x scale.
  const win = new BrowserWindow({
    x: 0,
    y: 0,
    width,
    height,
    useContentSize: true,
    frame: false,
    transparent,
    focusable: false,
    skipTaskbar: true,
    backgroundColor: transparent ? '#00000000' : '#fbf8f1',
    webPreferences: { preload, contextIsolation: true, sandbox: true },
  });
  win.setOpacity(Number(process.env.CAPTURE_OPACITY ?? '0')); // 0 is see-through; some GPUs skip painting it, so CAPTURE_OPACITY=0.02 for a real surface
  return win;
}

async function load(win, page) {
  await win.loadFile(path.join(pages, `${page}.html`));
  await win.webContents.executeJavaScript('document.fonts.ready.then(() => true)');
}

const settle = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function rect(win, selector) {
  return win.webContents.executeJavaScript(
    `(() => { const r = document.querySelector(${JSON.stringify(selector)}).getBoundingClientRect();
      return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) }; })()`,
  );
}

async function save(win, name, area) {
  await settle(400); // fonts, layout and transitions
  const image = await win.webContents.capturePage({ x: area.x, y: area.y, width: area.w, height: area.h });
  fs.writeFileSync(path.join(out, `${name}.png`), image.toPNG());
  const size = image.getSize();
  console.log(`${name}.png  ${size.width}x${size.height} (${area.w}x${area.h} CSS px)`);
}

async function main() {
  if (!fs.existsSync(path.join(pages, 'bar.html'))) throw new Error(`build the pages first: ${pages} is missing`);
  const settings = settingsFixture();
  ipcMain.handle('capture:request', (_event, type) => {
    if (type === 'hello') return { listening: true, ready: true };
    if (type === 'settings.get') return settings;
    if (type === 'models.list') return [];
    if (type === 'microphones.list') return ['USB headset', 'Laptop microphone'];
    return {};
  });
  const manifest = {};

  const win = window(BAR_SIZE.width, BAR_SIZE.height, true);
  for (const scene of BAR) {
    win.setContentSize(BAR_SIZE.width, BAR_SIZE.height);
    await load(win, 'bar');
    for (const event of scene.events) {
      win.webContents.send('capture:event', event);
      await settle(60);
    }
    if (scene.selector === '.pill') win.setContentSize(PILL_SIZE.width, PILL_SIZE.height); // the app's working pill window
    await settle(500); // the bar's entrance animation
    const area = await rect(win, scene.selector);
    await save(win, scene.name, area);
    manifest[scene.name] = { width: area.w, height: area.h };
  }

  // The same window for settings: a second window would not load the page from file://.
  win.setContentSize(SETTINGS_SIZE.width, SETTINGS_SIZE.height);
  await load(win, 'settings');
  const area = { x: 0, y: 0, w: SETTINGS_SIZE.width, h: SETTINGS_SIZE.height };
  await save(win, 'settings', area);
  manifest.settings = {
    width: area.w,
    height: area.h,
    key: await rect(win, '#api_key'),
    save: await rect(win, 'button[type="submit"]'),
    fetch: await rect(win, '[data-action="fetch"]'),
  };
  win.destroy();

  fs.writeFileSync(path.join(out, 'captures.json'), `${JSON.stringify(manifest, null, 2)}\n`);
  console.log(`captures.json written to ${out}`);
}

app.whenReady().then(main).then(
  () => app.exit(0),
  (error) => {
    console.error(error);
    app.exit(1);
  },
);
