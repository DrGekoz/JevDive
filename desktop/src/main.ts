import { app, BrowserWindow, ipcMain, Menu, nativeImage, nativeTheme, screen, session, shell, Tray, type IpcMainEvent, type IpcMainInvokeEvent } from 'electron';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import started from 'electron-squirrel-startup';
import { Engine, engineCommand } from './engine';
import { Updater, AUTO_CHECK_MS } from './updates';
import {
  BAR_MODES,
  CHANNELS,
  ENGINE_COMMANDS,
  ENGINE_REQUESTS,
  LOCAL_REQUESTS,
  includes,
  UI_ACTIONS,
  type BarMode,
  type EngineEvent,
  type Payload,
} from './shared/ipc';

if (started || !app.requestSingleInstanceLock()) app.quit();

const BAR_WIDTH = 720;
const PILL = { width: 520, height: 72 };
const BAR_HEIGHT = { min: 72, max: 600 };
const MAX_TEXT = 20_000;
const GEOMETRY_KEYS = ['x', 'y', 'x2', 'y2', 'w', 'h'];

type Page = 'bar' | 'overlay' | 'settings' | 'beacon' | 'updates';
let bar: BrowserWindow | null = null;
let beacon: BrowserWindow | null = null;
let overlay: BrowserWindow | null = null;
let settings: BrowserWindow | null = null;
let updatesWindow: BrowserWindow | null = null;
let tray: Tray | null = null;
let barMode: BarMode = 'idle';
let barEditing = false; // the user has text in the bar's box: the bar never hides itself while that is true
let barListening = false; // the microphone is on: the bar never takes focus off the user's app
let quitting = false; // only Quit, or "Quit JevDive", ends the app; nothing else closes its windows
let theme = 'paper'; // the engine owns config.theme; this is the last value it sent, for window backgrounds
const PAPER_BG = '#fbf8f1';
const NIGHT_BG = '#1a1614';

/** The colour a window paints before its page loads, so a dark theme never flashes paper white. */
function themeBg(): string {
  const night = theme === 'night' || (theme === 'system' && nativeTheme.shouldUseDarkColors);
  return night ? NIGHT_BG : PAPER_BG;
}
const engine = new Engine(engineCommand());
const hideFromCapture = !process.env.JEVDIVE_SHOW_IN_CAPTURE; // set it to take screenshots of JevDive itself

const asset = (name: string) =>
  path.join(app.isPackaged ? path.join(process.resourcesPath, 'assets') : path.join(app.getAppPath(), 'assets'), name);

function load(win: BrowserWindow, page: Page): void {
  if (MAIN_WINDOW_VITE_DEV_SERVER_URL) void win.loadURL(`${MAIN_WINDOW_VITE_DEV_SERVER_URL}/${page}.html`);
  else void win.loadFile(path.join(__dirname, `../renderer/${MAIN_WINDOW_VITE_NAME}/${page}.html`));
}

function trusted(url: string | undefined): boolean {
  if (!url) return false;
  if (MAIN_WINDOW_VITE_DEV_SERVER_URL) return url.startsWith(MAIN_WINDOW_VITE_DEV_SERVER_URL);
  return url.startsWith('file://');
}

function harden(win: BrowserWindow): void {
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('https://')) void shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (event) => event.preventDefault());
}

function create(options: Electron.BrowserWindowConstructorOptions, page: Page): BrowserWindow {
  const win = new BrowserWindow({
    ...options,
    show: false,
    icon: asset('icon.ico'),
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, sandbox: true, nodeIntegration: false },
  });
  harden(win);
  load(win, page);
  win.webContents.on('render-process-gone', (_event, details) => {
    if (details.reason === 'clean-exit' || win.isDestroyed()) return;
    console.error(`[${page}] renderer ${details.reason}; reloading`);
    load(win, page);
  });
  if (page !== 'settings') {
    win.on('close', (event) => {
      if (quitting) return;
      event.preventDefault(); // Alt+F4 on the bar hides it; JevDive keeps listening
      if (page === 'bar') win.hide();
    });
  }
  return win;
}

// -- start with Windows --------------------------------------------------------

/** An installed JevDive starts through Squirrel's Update.exe, which runs the newest version. */
// An uncaught error in the main process used to pop Electron's error dialog and quit the app.
// Keep the app alive, say what happened, and leave the stack in %LOCALAPPDATA%\JevDiveData\main-error.log.
function logMainError(kind: string, error: unknown): void {
  const stack = error instanceof Error ? (error.stack ?? error.message) : String(error);
  console.error(`[main] ${kind}:`, stack);
  try {
    const data = process.env.JEVDIVE_DATA || path.join(process.env.LOCALAPPDATA ?? os.homedir(), 'JevDiveData');
    fs.mkdirSync(data, { recursive: true });
    fs.appendFileSync(path.join(data, 'main-error.log'), `${new Date().toISOString()} ${kind}: ${stack}\n`);
  } catch {
    // the log is a courtesy, never a reason to crash
  }
}

process.on('uncaughtException', (error) => logMainError('uncaughtException', error));
process.on('unhandledRejection', (reason) => logMainError('unhandledRejection', reason));

const updateExe = path.resolve(path.dirname(process.execPath), '..', 'Update.exe');
// Only an installed copy can start with Windows: a build run from its folder has no Update.exe to point at.
const installed = app.isPackaged && fs.existsSync(updateExe);

function loginItem(openAtLogin?: boolean): Electron.Settings {
  return { openAtLogin, path: updateExe, args: ['--processStart', `"${path.basename(process.execPath)}"`] };
}

function startsWithWindows(): boolean {
  return installed && app.getLoginItemSettings(loginItem()).openAtLogin;
}

function setStartWithWindows(on: boolean): void {
  if (installed) app.setLoginItemSettings(loginItem(on));
}

/** On by default: the first run of an installed JevDive turns it on; after that the tray switch decides. */
function startWithWindowsOnFirstRun(): void {
  if (!installed) return;
  const marker = path.join(app.getPath('userData'), 'start-with-windows-set');
  if (fs.existsSync(marker)) return;
  setStartWithWindows(true);
  fs.writeFileSync(marker, '');
}

// -- windows ------------------------------------------------------------------

/** A window can be gone between two engine events (closed, or its renderer crashed); skip it then. */
function deliver(win: BrowserWindow | null, event: EngineEvent | Record<string, unknown>): void {
  if (win && !win.isDestroyed()) win.webContents.send(CHANNELS.event, event);
}

function createOverlay(): void {
  const { bounds } = screen.getPrimaryDisplay();
  overlay = create(
    { ...bounds, frame: false, transparent: true, focusable: false, resizable: false, skipTaskbar: true, hasShadow: false, enableLargerThanScreen: true },
    'overlay',
  );
  overlay.setIgnoreMouseEvents(true);
  overlay.setAlwaysOnTop(true, 'screen-saver');
  overlay.setContentProtection(hideFromCapture); // the model never sees its own drawings
  overlay.once('ready-to-show', () => overlay?.showInactive());
  overlay.on('closed', () => {
    overlay = null;
    if (!quitting) createOverlay(); // however it went, JevDive keeps its overlay until Quit
  });
}

const BEACON = { size: 40, top: 4 }; // a small dot, top middle of the screen by default, wherever you drag it after
const BEACON_PLACE = () => path.join(app.getPath('userData'), 'beacon-position.json'); // lazy: only after ready

/** Where the user last dragged the beacon, clamped to a display that still exists. */
function beaconPlace(): { x: number; y: number } | null {
  try {
    const saved = JSON.parse(fs.readFileSync(BEACON_PLACE(), 'utf8')) as { x?: number; y?: number };
    if (typeof saved.x !== 'number' || typeof saved.y !== 'number') return null;
    const area = screen.getDisplayNearestPoint({ x: Math.round(saved.x), y: Math.round(saved.y) }).workArea;
    const x = Math.min(Math.max(Math.round(saved.x), area.x), area.x + area.width - BEACON.size);
    const y = Math.min(Math.max(Math.round(saved.y), area.y), area.y + area.height - BEACON.size);
    return { x, y };
  } catch {
    return null;
  }
}

function placeBeacon(): void {
  const area = screen.getPrimaryDisplay().workArea;
  const saved = beaconPlace();
  beacon?.setBounds({
    width: BEACON.size,
    height: BEACON.size,
    x: saved ? saved.x : Math.round(area.x + (area.width - BEACON.size) / 2),
    y: saved ? saved.y : area.y + BEACON.top,
  });
}

let beaconDragTimer: NodeJS.Timeout | undefined;
let beaconDragOffset = { x: 0, y: 0 };

/** Follow the mouse cursor until the beacon renderer says the drag ended (a click never starts one). */
function dragBeacon(pointer: { x?: number; y?: number }): void {
  if (!beacon || beaconDragTimer) return;
  const cursor = screen.getCursorScreenPoint();
  const at = beacon.getBounds();
  const start = typeof pointer.x === 'number' && typeof pointer.y === 'number' ? { x: pointer.x, y: pointer.y } : cursor;
  beaconDragOffset = { x: start.x - at.x, y: start.y - at.y };
  // setBounds, never setPosition: on Windows setPosition re-derives the size from the DPI-scaled
  // rect and rounds it up on every call, so a 16 ms follow loop swells the window while it is held.
  const size = { width: at.width, height: at.height };
  beaconDragTimer = setInterval(() => {
    if (!beacon || beacon.isDestroyed()) return stopBeaconDrag();
    const now = screen.getCursorScreenPoint();
    beacon.setBounds({
      x: Math.round(now.x - beaconDragOffset.x),
      y: Math.round(now.y - beaconDragOffset.y),
      ...size,
    });
  }, 16);
}

function stopBeaconDrag(): void {
  if (beaconDragTimer) clearInterval(beaconDragTimer);
  beaconDragTimer = undefined;
  if (!beacon || beacon.isDestroyed()) return;
  const at = beacon.getBounds();
  try {
    fs.writeFileSync(BEACON_PLACE(), JSON.stringify({ x: at.x, y: at.y }));
  } catch {
    // A read-only userData folder only costs us the remembered place.
  }
}

function createBeacon(): void {
  beacon = create(
    { width: BEACON.size, height: BEACON.size, frame: false, transparent: true, focusable: false, resizable: false, skipTaskbar: true, hasShadow: false },
    'beacon',
  );
  placeBeacon();
  beacon.setAlwaysOnTop(true, 'screen-saver');
  beacon.setContentProtection(hideFromCapture); // never in the model's screenshots
  beacon.once('ready-to-show', () => beacon?.showInactive());
  beacon.on('closed', () => {
    beacon = null;
    if (!quitting) createBeacon(); // however it went, JevDive keeps its beacon until Quit
  });
}

// -- where the bar sits ------------------------------------------------------------

const BAR_PLACE = () => path.join(app.getPath('userData'), 'bar-position.json'); // lazy: only after ready
let barPlace: { x: number; y: number } | null = null; // the corner the user last dragged the bar to
let barDragging = false; // the renderer has the pointer: layoutBar leaves the window where the drag put it
let barDragOffset = { x: 0, y: 0 };
let barDragSize = { width: BAR_WIDTH, height: BAR_HEIGHT.min };

/** The remembered corner, kept inside a display that still exists. */
function barPlaceLoad(): { x: number; y: number } | null {
  try {
    const saved = JSON.parse(fs.readFileSync(BAR_PLACE(), 'utf8')) as { x?: number; y?: number };
    if (typeof saved.x !== 'number' || typeof saved.y !== 'number') return null;
    return { x: Math.round(saved.x), y: Math.round(saved.y) };
  } catch {
    return null; // never dragged, or the file went missing: the default place stands
  }
}

/** Where the bar goes: the place it was dragged to, else the default spot the caller asks for. */
function barSpot(size: { width: number; height: number }, fallback: { x: number; y: number }): { x: number; y: number } {
  if (!barPlace) return fallback;
  const area = screen.getDisplayNearestPoint(barPlace).workArea;
  const x = Math.min(Math.max(barPlace.x, area.x), area.x + area.width - size.width);
  const y = Math.min(Math.max(barPlace.y, area.y), area.y + area.height - size.height);
  return { x: Math.round(x), y: Math.round(y) };
}

// Drag the bar by its card: the renderer reports every pointer move, the window is moved to match the
// cursor on the spot, and the place it was left is remembered. Moving on the event itself (rather than
// polling on a timer) is what keeps the card under the pointer instead of fighting it.
function barDragStart(pointer: { x?: number; y?: number }): void {
  if (!bar || barDragging) return;
  const cursor = screen.getCursorScreenPoint();
  const at = bar.getBounds();
  const start = typeof pointer.x === 'number' && typeof pointer.y === 'number' ? { x: pointer.x, y: pointer.y } : cursor;
  barDragOffset = { x: start.x - at.x, y: start.y - at.y };
  barDragSize = { width: at.width, height: at.height }; // pinned: setPosition alone grows the window
  barDragging = true;
}

function barDragMove(pointer: { x?: number; y?: number }): void {
  if (!bar || !barDragging) return;
  const now =
    typeof pointer.x === 'number' && typeof pointer.y === 'number' ? { x: pointer.x, y: pointer.y } : screen.getCursorScreenPoint();
  bar.setBounds({
    x: Math.round(now.x - barDragOffset.x),
    y: Math.round(now.y - barDragOffset.y),
    ...barDragSize,
  });
}

function stopBarDrag(): void {
  if (!barDragging) return;
  barDragging = false;
  if (!bar || bar.isDestroyed()) return;
  const at = bar.getBounds();
  barPlace = { x: at.x, y: at.y };
  try {
    fs.writeFileSync(BAR_PLACE(), JSON.stringify(barPlace));
  } catch {
    // A read-only userData folder only costs us the remembered place.
  }
}

function createBar(): void {
  bar = create(
    {
      width: BAR_WIDTH,
      height: BAR_HEIGHT.min,
      frame: false,
      transparent: true,
      resizable: false,
      maximizable: false,
      minimizable: false,
      fullscreenable: false,
      skipTaskbar: true,
      hasShadow: false,
    },
    'bar',
  );
  bar.setAlwaysOnTop(true, 'screen-saver');
  bar.setContentProtection(hideFromCapture);
  bar.on('closed', () => {
    bar = null;
    if (!quitting) createBar(); // however it went, JevDive keeps its bar until Quit
  });
  bar.on('blur', () => {
    // Clicking anywhere off the bar hides it: it is a summons, not a window to leave lying around.
    // A running task (the pill) and the Allow gate keep their place; nothing else survives the click away.
    // While the user is typing in the box the bar stays: a long prompt can outlast any focus hop.
    if (barMode === 'working' || barMode === 'confirm') return;
    // A screenshot tool takes the focus before it captures, so the bar waits a moment before stepping aside.
    clearTimeout(blurTimer);
    blurTimer = setTimeout(() => {
      blurTimer = undefined;
      if (barEditing) return; // still composing: never hide under a half-typed prompt
      if ((barMode === 'idle' || barMode === 'done') && bar && !bar.isFocused()) bar.hide();
    }, BLUR_GRACE_MS);
  });
  bar.on('focus', () => clearTimeout(blurTimer));
}

const BAR_LINGER_MS = 12_000; // an idle or finished bar steps aside on its own
const BLUR_GRACE_MS = 600; // how long a blurred bar stays while a screenshot tool takes its frame
let hideTimer: NodeJS.Timeout | undefined;
let blurTimer: NodeJS.Timeout | undefined;

// JevDive is driven by voice, so the bar never takes focus: keys go on reaching the user's app.
function showBar(label = ''): void {
  if (!bar) return;
  deliver(bar, { type: 'summon', label });
  if (!barListening) {
    // The microphone is off: the bar takes focus so the task can be typed into it.
    bar.show();
    bar.moveTop();
    bar.focus();
    return;
  }
  bar.showInactive();
  bar.moveTop();
}

function layoutBar(mode: BarMode, height: number): void {
  if (!bar) return;
  barMode = mode;
  clearTimeout(hideTimer);
  // A typed bar stays until Esc or a task runs; only the voice-driven one lingers and hides itself.
  if (!barEditing && (mode === 'done' || (mode === 'idle' && barListening))) hideTimer = setTimeout(() => bar?.hide(), BAR_LINGER_MS);
  // Mid-drag the window is wherever the pointer put it: reshaping it now would snap it back to its
  // old spot and make the bar flicker under the cursor.
  if (barDragging) return;
  const area = screen.getPrimaryDisplay().workArea;
  if (mode === 'working') {
    // A small pill at the bottom: the user can stop the task or change it from here.
    // It never takes focus on its own, so the agent's typing still reaches the user's app.
    bar.setIgnoreMouseEvents(false);
    bar.setBounds({
      width: PILL.width,
      height: PILL.height,
      ...barSpot(
        { width: PILL.width, height: PILL.height },
        { x: Math.round(area.x + (area.width - PILL.width) / 2), y: area.y + area.height - PILL.height - 12 },
      ),
    });
    if (!bar.isVisible()) bar.showInactive();
    return;
  }
  bar.setIgnoreMouseEvents(false);
  const h = Math.round(Math.min(Math.max(height, BAR_HEIGHT.min), BAR_HEIGHT.max));
  bar.setBounds({
    width: BAR_WIDTH,
    height: h,
    ...barSpot(
      { width: BAR_WIDTH, height: h },
      { x: Math.round(area.x + (area.width - BAR_WIDTH) / 2), y: Math.round(area.y + area.height * 0.18) },
    ),
  });
  if (mode === 'confirm' || mode === 'done') {
    bar.show();
    bar.moveTop();
    bar.focus();
  }
}

function openSettings(): void {
  if (settings) {
    settings.show();
    settings.focus();
    return;
  }
  settings = create(
    { width: 880, height: 680, minWidth: 760, minHeight: 560, title: 'JevDive settings', autoHideMenuBar: true, backgroundColor: themeBg() },
    'settings',
  );
  settings.once('ready-to-show', () => settings?.show());
  settings.on('closed', () => {
    settings = null;
    if (!quitting) engine.send('voice.hush'); // a voice being tried out stops with the window
  });
}

function trayMenu(): Menu {
  const status = updater.status();
  return Menu.buildFromTemplate([
    { label: 'Open JevDive', click: () => showBar() },
    { label: 'Settings', click: openSettings },
    {
      label: updater.label(),
      click: () => {
        openUpdates(); // the window shows the saved changelogs straight away
        if (!status.available && status.state !== 'checking') void updater.check(false);
      },
    },
    {
      label: 'Start with Windows',
      type: 'checkbox',
      checked: startsWithWindows(),
      enabled: installed, // a copy that is not installed has nothing to start
      click: (item) => setStartWithWindows(item.checked),
    },
    { type: 'separator' },
    { label: 'Quit JevDive', click: () => app.quit() },
  ]);
}

/** The update item's label follows the check: "Check for updates…" or "Update available — v0.7.0". */
function refreshTray(): void {
  tray?.setContextMenu(trayMenu());
}

function createTray(): void {
  const image = nativeImage.createFromPath(asset('tray.png')).resize({ width: 16, height: 16 });
  tray = new Tray(image);
  tray.setToolTip('JevDive');
  refreshTray();
  tray.on('click', () => showBar());
}

// -- engine events --------------------------------------------------------------

/** The macOS engine already reports screen points; scale physical pixels on other platforms. */
function toDip(event: EngineEvent): EngineEvent {
  if (process.platform === 'darwin') return event;
  const scale = screen.getPrimaryDisplay().scaleFactor;
  const args = { ...(event.args as Record<string, unknown>) };
  for (const key of GEOMETRY_KEYS) if (typeof args[key] === 'number') args[key] = (args[key] as number) / scale;
  if (args.geom && typeof args.geom === 'object') {
    const geom = { ...(args.geom as Record<string, unknown>) };
    for (const key of GEOMETRY_KEYS) if (typeof geom[key] === 'number') geom[key] = (geom[key] as number) / scale;
    args.geom = geom;
  }
  return { ...event, args };
}

/** The GitHub release check: main answers this itself, so it works with the engine down. */
const updater = new Updater({
  current: app.getVersion(),
  dir: () => app.getPath('userData'),
  canInstall: process.platform === 'win32' && installed,
  emit: (status) => {
    deliver(updatesWindow, { type: 'updates', ...status });
    deliver(settings, { type: 'updates', ...status }); // the footer chip follows every check and install step
  },
  open: () => openUpdates(),
  quit: () => {
    quitting = true; // the installer takes over: windows close for real this time
    app.quit();
  },
  onState: () => refreshTray(),
});

function openUpdates(): void {
  if (updatesWindow) {
    updatesWindow.show();
    updatesWindow.focus();
    deliver(updatesWindow, { type: 'updates', ...updater.status() });
    return;
  }
  updatesWindow = create(
    { width: 640, height: 740, minWidth: 520, minHeight: 480, title: 'JevDive update', autoHideMenuBar: true, backgroundColor: themeBg() },
    'updates',
  );
  updatesWindow.once('ready-to-show', () => {
    updatesWindow?.show();
    updatesWindow?.focus();
    deliver(updatesWindow, { type: 'updates', ...updater.status() });
  });
  updatesWindow.on('closed', () => {
    updatesWindow = null;
    updater.markSeen(); // closing the popup stops it reopening by itself for that version
  });
}

function route(event: EngineEvent): void {
  switch (event.type) {
    case 'overlay':
      deliver(overlay, toDip(event));
      return;
    case 'summon':
      showBar(String(event.label ?? ''));
      return;
    case 'jev_reply': // addressed with no task: the bar shows the line JevDive says back
      deliver(bar, event);
      bar?.showInactive();
      bar?.moveTop();
      return;
    case 'working':
      deliver(overlay, event);
      deliver(bar, event);
      deliver(beacon, event);
      return;
    case 'level':
    case 'recording':
      if (event.type === 'recording') barListening = Boolean(event.on);
      deliver(bar, event);
      deliver(beacon, event);
      return;
    case 'theme': // the engine's saved theme: every window that paints with the shared tokens follows it
      theme = String(event.theme ?? 'paper');
      settings?.setBackgroundColor(themeBg());
      updatesWindow?.setBackgroundColor(themeBg());
      deliver(bar, event);
      deliver(settings, event);
      deliver(updatesWindow, event);
      return;
    case 'ready':
      if (!event.ready) openSettings();
      return;
    case 'quit': // the user said "Quit JevDive"
      app.quit();
      return;
    default:
      deliver(bar, event);
      deliver(settings, event);
  }
}

// -- IPC from the windows -------------------------------------------------------

// settings.save alone carries 21 flat fields; the cap is headroom, not a target.
const MAX_FIELDS = 64;

function payload(value: unknown): Payload {
  if (value === undefined) return {};
  if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new Error('payload must be an object');
  const entries = Object.entries(value);
  if (entries.length > MAX_FIELDS) throw new Error('payload has too many fields');
  for (const [, v] of entries) {
    const ok =
      v === null ||
      typeof v === 'boolean' ||
      (typeof v === 'number' && Number.isFinite(v)) ||
      (typeof v === 'string' && v.length <= MAX_TEXT);
    if (!ok) throw new Error('payload values must be short strings, numbers or booleans');
  }
  return value as Payload;
}

function fromApp(event: IpcMainEvent | IpcMainInvokeEvent): boolean {
  return trusted(event.senderFrame?.url);
}

function listen(): void {
  ipcMain.handle(CHANNELS.request, (event, type: unknown, body: unknown) => {
    if (!fromApp(event)) throw new Error('not allowed');
    // The update checker lives in this process; everything else is the engine's.
    if (includes(LOCAL_REQUESTS, type)) {
      if (type === 'updates.status') return updater.status();
      if (type === 'updates.check') return updater.check(true);
      if (type === 'updates.install') return updater.install();
      if (type === 'updates.never') return updater.setNever(payload(body).never === true);
      throw new Error('not allowed');
    }
    if (!includes(ENGINE_REQUESTS, type)) throw new Error('not allowed');
    return engine.request(type, payload(body));
  });
  ipcMain.on(CHANNELS.command, (event, type: unknown, body: unknown) => {
    if (!fromApp(event) || !includes(ENGINE_COMMANDS, type)) return;
    try {
      engine.send(type, payload(body));
    } catch (error) {
      console.error(error);
    }
  });
  ipcMain.on(CHANNELS.layout, (event, mode: unknown, height: unknown) => {
    if (!fromApp(event) || event.sender !== bar?.webContents) return;
    if (includes(BAR_MODES, mode) && typeof height === 'number' && Number.isFinite(height)) layoutBar(mode, height);
  });
  ipcMain.on(CHANNELS.ui, (event, action: unknown, payload: unknown) => {
    if (!fromApp(event) || !includes(UI_ACTIONS, action)) return;
    const data = (typeof payload === 'object' && payload ? payload : {}) as { x?: number; y?: number };
    if (action === 'bar:show') showBar();
    if (action === 'bar:hide') bar?.hide();
    if (action === 'bar:editing') {
      barEditing = Boolean((payload as { editing?: boolean } | null)?.editing);
      if (barEditing) clearTimeout(hideTimer); // a half-typed prompt keeps the bar open, even after a finished task
      else if (barMode === 'done' || (barMode === 'idle' && barListening)) hideTimer = setTimeout(() => bar?.hide(), BAR_LINGER_MS);
    }
    if (action === 'settings:open') openSettings();
    if (action === 'settings:close') settings?.close();
    if (action === 'updates:open') openUpdates();
    if (action === 'updates:close') updatesWindow?.close();
    if (action === 'beacon:drag-start' && event.sender === beacon?.webContents) dragBeacon(data);
    if (action === 'beacon:drag-end') stopBeaconDrag();
    if (action === 'bar:drag-start' && event.sender === bar?.webContents) barDragStart(data);
    if (action === 'bar:drag-move' && event.sender === bar?.webContents) barDragMove(data);
    if (action === 'bar:drag-end' && event.sender === bar?.webContents) stopBarDrag();
  });
}

// -- lifecycle -------------------------------------------------------------------

app.on('second-instance', () => showBar());
app.on('window-all-closed', () => undefined); // lives in the tray
app.on('before-quit', () => {
  quitting = true;
  engine.stop();
});

void app.whenReady().then(() => {
  const allowed = new Set(['clipboard-sanitized-write']); // the Copy button in settings
  session.defaultSession.setPermissionRequestHandler((_wc, permission, callback) => callback(allowed.has(permission)));
  session.defaultSession.setPermissionCheckHandler((_wc, permission) => allowed.has(permission));
  listen();
  barPlace = barPlaceLoad(); // the bar opens where it was last dragged to, if it ever was
  createOverlay();
  createBar();
  createBeacon();
  screen.on('display-metrics-changed', placeBeacon);
  startWithWindowsOnFirstRun();
  updater.init(); // saved changelogs and "never show again" before the tray draws its label
  createTray();
  engine.on('event', route);
  engine.start();
  // Ask GitHub shortly after start, then every six hours while the popup is not muted.
  setTimeout(() => void updater.check(true), 5_000);
  setInterval(() => {
    if (!updater.status().never) void updater.check(true);
  }, AUTO_CHECK_MS);
});
