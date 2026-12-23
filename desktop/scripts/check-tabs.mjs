// Look at the settings pages I changed: the LLM tab's sidebar order and the Voice tab's Speaking
// back panel. Boots the built renderer with a stand-in API, clicks each tab, writes PNGs.
//
//   node scripts/check-tabs.mjs   (from desktop/, after npm run build)
import { app, BrowserWindow, ipcMain } from 'electron';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const SCALE = 2;
const SIZE = { width: 900, height: 900 };
const here = path.dirname(fileURLToPath(import.meta.url));
const desktop = path.resolve(here, '..');
const pages = path.join(desktop, '.vite', 'renderer', 'main_window');
const out = path.join(desktop, '.vite', 'check');

app.commandLine.appendSwitch('force-device-scale-factor', String(SCALE));
if (process.env.CAPTURE_NO_GPU) app.disableHardwareAcceleration();

const PROVIDERS = [
  { id: 'openai', label: 'OpenAI Codex', kind: 'plan', installed: true, has_key: false, help: 'codex', sign_in: 'codex login', default_model: '', base_url: '' },
  { id: 'opencode', label: 'OpenCode', kind: 'plan', installed: false, has_key: false, help: 'opencode.ai', sign_in: 'opencode auth', default_model: '', base_url: '' },
  { id: 'magnitude', label: 'JevDive Inference', kind: 'local', installed: true, has_key: false, help: 'drgekoz.github.io', sign_in: '', default_model: '', base_url: 'http://127.0.0.1:8080' },
  { id: 'ollama', label: 'Ollama', kind: 'local', installed: false, has_key: false, help: 'ollama.com', sign_in: '', default_model: '', base_url: 'http://127.0.0.1:11434' },
  { id: 'anthropic', label: 'Anthropic', kind: 'api', installed: false, has_key: true, help: 'anthropic.com', sign_in: '', default_model: 'claude-sonnet-4', base_url: 'https://api.anthropic.com' },
  { id: 'openai-api', label: 'OpenAI (API key)', kind: 'api', installed: false, has_key: false, help: 'openai.com', sign_in: '', default_model: 'gpt-5', base_url: 'https://api.openai.com' },
];

const CONFIG = {
  provider: 'openai', model: '', base_url: '', mouse_speed: 0.4, confirm_all_actions: true, grab_selection: false,
  wake_word: true, instructions: '', microphone: '', speak_captions: true, speaker_voice: 'af_heart',
  stop_key: 'Esc', theme: 'paper', voice_allow_words: '', voice_deny_words: '', gate_threshold: 0.6,
};

const SPEECH = {
  installed: true, ready: true, model: 'Kokoro v1.0 (small)',
  note: '≈350 MB · CPU (onnxruntime) · 24 kHz · 28 English voices in the pack',
  hardware: 'AMD Ryzen 9 · 24 cores · CPU only', bytes: 354_250_444, total: 354_250_444,
  dir: 'C:\\Users\\josep\\AppData\\Roaming\\JevDive\\models\\kokoro', voice: 'af_heart', voices: 28,
  state: 'active', hushed: false, error: '',
};

const VOICES = [
  { id: 'af_heart', name: 'Heart', language: 'en-US', gender: 'female', english: true },
  { id: 'af_alloy', name: 'Alloy', language: 'en-US', gender: 'female', english: true },
  { id: 'am_adam', name: 'Adam', language: 'en-US', gender: 'male', english: true },
  { id: 'bm_george', name: 'George', language: 'en-GB', gender: 'male', english: true },
];

const preload = path.join(os.tmpdir(), 'jevdive-check-preload.cjs');
fs.writeFileSync(
  preload,
  `const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('jevdive', {
  request: (type, payload) => ipcRenderer.invoke('check:request', type, payload),
  command: () => {},
  layout: () => {},
  ui: () => {},
  onEvent: (callback) => { ipcRenderer.on('check:event', (_e, event) => callback(event)); return () => {}; },
});`,
);

function handler(type) {
  if (type === 'hello') return { listening: false, ready: true, setup_ready: true, theme: 'paper', stop_key: 'Esc' };
  if (type === 'settings.get') return { config: CONFIG, hotkey: 'Ctrl+Shift+Space', providers: PROVIDERS, can_speak: true, voices: VOICES.map((v) => v.id), ready: true };
  if (type === 'models.list') return [];
  if (type === 'microphones.list') return ['USB headset', 'Laptop microphone'];
  if (type === 'decision.status') return { chain: [], providers: [], vram_gb: 24 };
  if (type === 'llm.status') return { chain: [], choices: PROVIDERS.map((p) => p.id), active: 'openai', vision: { provider: 'openai', model: 'gpt-5', capable: true, reason: 'vision capable' } };
  if (type === 'stt.status') return { installed: true, running: false, model: '', exit_code: null, error: '', selected: 'parakeet-unified-en-0.6b', models: [] };
  if (type === 'stt.catalog') return [];
  if (type === 'speech.status') return SPEECH;
  if (type === 'speech.voices') return { voice: 'af_heart', voices: VOICES };
  if (type === 'setup.status') return { components: [], total: 0, installed: 0 };
  if (type === 'kev.models') return [];
  if (type === 'models.downloads') return [];
  if (type === 'hf.search' || type === 'hf.files') return [];
  if (type === 'updates.status') return { supported: true, current: '0.8.0', latest: '0.8.0', available: false, never: false, checked_at: '2026-12-23T09:00:00Z', releases: [], state: 'idle', error: '', done: 0, total: 0, text: '' };
  return {};
}

const settle = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function main() {
  if (!fs.existsSync(path.join(pages, 'settings.html'))) throw new Error(`build the pages first: ${pages} is missing`);
  fs.mkdirSync(out, { recursive: true });
  ipcMain.handle('check:request', (_event, type) => handler(type));
  const win = new BrowserWindow({
    width: SIZE.width, height: SIZE.height, useContentSize: true, frame: false, focusable: false, skipTaskbar: true,
    backgroundColor: '#fbf8f1', webPreferences: { preload, contextIsolation: true, sandbox: true, offscreen: true },
  });
  win.setOpacity(Number(process.env.CAPTURE_OPACITY ?? '0'));
  await win.loadFile(path.join(pages, 'settings.html'));
  await win.webContents.executeJavaScript('document.fonts.ready.then(() => true)');
  await settle(600);

  for (const [tab, scroll] of [['general', 'top'], ['decision', 'top'], ['llm', 'top'], ['voice', 'top'], ['voice', 'speak']]) {
    await win.webContents.executeJavaScript(`document.querySelector('[data-tab="${tab}"]').click()`);
    await settle(700);
    if (scroll === 'speak') {
      // Talking back lives below the speech-to-text block: scroll the panel so it is on screen.
      await win.webContents.executeJavaScript(`(() => {
        const panel = document.querySelector('#panel-${tab}');
        const title = [...panel.querySelectorAll('.behaviour')].find((node) => /Speaking back/i.test(node.textContent));
        if (title) panel.scrollTop = title.getBoundingClientRect().top - panel.getBoundingClientRect().top + panel.scrollTop - 24;
      })()`);
      await settle(400);
    }
    const name = scroll === 'speak' ? `settings-${tab}-speak` : `settings-${tab}`;
    const image = await win.webContents.capturePage({ x: 0, y: 0, width: SIZE.width, height: SIZE.height });
    fs.writeFileSync(path.join(out, `${name}.png`), image.toPNG());
    console.log(`${name}.png`);
  }

  // The sidebar's own order, as text: the section headings and the providers under each.
  const nav = await win.webContents.executeJavaScript(`(() => {
    document.querySelector('[data-tab="llm"]').click();
    return [...document.querySelectorAll('#panel-llm .providers > *')].map((node) =>
      node.tagName === 'H3' ? '## ' + node.textContent.trim() : '   - ' + node.querySelector('.provider__name').textContent.trim());
  })()`);
  console.log(nav.join('\n'));
  win.destroy();
}

app.whenReady().then(main).then(() => app.exit(0), (error) => {
  console.error(error);
  app.exit(1);
});
