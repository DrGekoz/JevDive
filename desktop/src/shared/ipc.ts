// The one contract between the main process, the preload and the windows.

export const CHANNELS = {
  request: 'engine:request', // renderer -> main, answered by the engine
  command: 'engine:command', // renderer -> main, fire and forget
  event: 'engine:event', // main -> renderer
  layout: 'bar:layout', // bar -> main: its mode and the height it needs
  ui: 'ui:action', // renderer -> main: window actions
} as const;

export const ENGINE_REQUESTS = [
  'hello',
  'settings.get',
  'settings.save',
  'models.list',
  'microphones.list',
  'setup.status',
  'decision.status',
  'decision.chain.set',
  'llm.status',
  'llm.chain.set',
  'llm.vision',
  'llm.compose',
  'decision.test',
  'kev.models',
  'kev.status',
  'key.set',
  'hf.search',
  'hf.files',
  'models.download',
  'models.downloads',
  'models.download.cancel',
  'magnitude.status',
  'magnitude.explore',
  'magnitude.installed',
  'magnitude.plan',
  'magnitude.pull',
  'magnitude.stop',
  'magnitude.load',
  'magnitude.recommend',
  'magnitude.start',
  'stt.status',
  'stt.catalog',
  'stt.download',
  'stt.start',
  'stt.stop',
  'stt.select',
  'stt.hf_search',
  'stt.hf_files',
  'stt.hf_download',
  'speech.status',
  'speech.install',
  'speech.voices',
  'speech.use',
  'call.status',
] as const;
export const ENGINE_COMMANDS = [
  'task.run',
  'task.stop',
  'task.confirm',
  'chat.new',
  'voice.start',
  'voice.stop',
  'voice.preview',
  'setup.install',
  'kev.select',
  'kev.stop',
  'kev.download',
  'call.start',
  'call.stop',
] as const;
export const UI_ACTIONS = [
  'bar:show',
  'bar:hide',
  'bar:editing',
  'settings:open',
  'settings:close',
  'beacon:drag-start',
  'beacon:drag-end',
  'bar:drag-start',
  'bar:drag-move',
  'bar:drag-end',
  'updates:open',
  'updates:close',
] as const;
export const BAR_MODES = ['idle', 'working', 'confirm', 'done'] as const;

// Requests the main process answers itself: the GitHub update checker, no engine involved.
export const LOCAL_REQUESTS = ['updates.status', 'updates.check', 'updates.install', 'updates.never'] as const;

export type EngineRequest = (typeof ENGINE_REQUESTS)[number];
export type LocalRequest = (typeof LOCAL_REQUESTS)[number];
export type EngineCommand = (typeof ENGINE_COMMANDS)[number];
export type UiAction = (typeof UI_ACTIONS)[number];
export type BarMode = (typeof BAR_MODES)[number];

export type Payload = Record<string, string | number | boolean | null>;
export type EngineEvent = { type: string; [field: string]: unknown };

export interface Provider {
  id: string;
  label: string;
  kind: 'plan' | 'api' | 'local';
  default_model: string;
  base_url?: string;
  installed: boolean;
  sign_in: string;
  help: string;
  has_key: boolean;
}

export interface Settings {
  config: {
    provider: string;
    model: string | null;
    base_url: string | null;
    mouse_speed: number;
    confirm_all_actions: boolean;
    grab_selection: boolean;
    wake_word: boolean;
    instructions: string;
    microphone: string;
    speak_captions: boolean;
    speaker_voice: string;
    stop_key: string;
    theme: string;
    voice_allow_words: string;
    voice_deny_words: string;
    gate_threshold: number;
    llm_vision: boolean;
    decision_images: boolean;
    modelless_actions: boolean;
    annotate_answers: boolean;
  };
  hotkey: string;
  can_speak: boolean;
  voices: string[];
  providers: Provider[];
  ready: boolean;
}

export interface SetupComponent {
  id: string;
  label: string;
  what: string;
  kind: 'zip' | 'bundled' | 'venv' | 'kev-python' | 'torch' | 'kev' | 'later';
  version: string;
  installed_version: string | null;
  state: 'installed' | 'missing' | 'busy' | 'error' | 'later';
  error: string;
  download_bytes: number;
  disk_bytes: number;
  path: string;
  needs: string[];
}

export interface SetupStatus {
  root: string;
  components: SetupComponent[];
  total_bytes: number;
  ready: boolean;
  busy: string | null;
}

export interface DecisionProviderRow {
  id: string;
  label: string;
  kind: 'api' | 'local' | 'builtin';
  model: string;
  in_chain: boolean;
  position: number;
  has_key: boolean;
  status: string;
  detail: string;
}

export interface DecisionStatus {
  chain: string[];
  providers: DecisionProviderRow[];
  vram_gb: number | null;
}

export interface DecisionTestResult {
  ok: boolean;
  provider: string;
  selected?: string;
  confidence?: number;
  probabilities?: Record<string, number>;
  model?: string;
  kind?: string;
  ms: number;
  reason?: string;
  error?: string;
}

export interface KevModel {
  id: string;
  label: string;
  kind: string;
  port: number;
  context: number;
  min_vram_gb: number;
  fits: boolean;
  downloaded: boolean;
  filename: string;
  repo: string;
  repo_file: string;
  running: boolean;
  state: string;
}

export interface HfModel {
  id: string;
  downloads: number;
  likes: number;
  gated: boolean;
  pipeline: string;
  tags: string[];
  updated: string;
}

export interface HfFile {
  path: string;
  size_bytes: number;
  sha256: string;
  quant: string;
}

export interface DownloadState {
  repo: string;
  filename: string;
  done: number;
  total: number;
  state: string;
  error: string;
  path: string;
}

export interface MagnitudeStatus {
  installed: boolean;
  running: boolean;
  version: string;
  engine: string;
  active_model: string;
  loaded_id: string;
  models: number;
  address: string;
  vram_gb: number;
  free_vram_gb: number | null;
  decision_vram_gb: number;
}

export interface MagnitudeRow {
  id: string;
  name: string;
  variant: string;
  description: string;
  params_b: number | null;
  active_params_b: number | null;
  architecture: string;
  quant: string;
  download_bytes: number;
  repository: string;
  license: string;
  tok_s: number | null;
  has_drafter: boolean;
  drafter: string;
  peak_tok_s?: number | null;
  assessed?: boolean;
  fits?: boolean;
  installed?: boolean;
  context_tokens?: number;
  device_bytes?: number;
  host_bytes?: number;
  disk_bytes?: number;
  residency?: string;
  reasoning?: boolean;
  vision?: boolean;
  tools?: boolean;
}

export interface MagnitudeInstalled {
  id: string;
  name: string;
  variant?: string;
  description: string;
  state: string;
  size_bytes: number;
  tok_s: number | null;
  context_tokens?: number;
  device_bytes?: number;
  host_bytes?: number;
  disk_bytes?: number;
  residency?: string;
  fits?: boolean | null;
  loaded: boolean;
}

export interface MagnitudeRecommendation {
  recommended: MagnitudeRow[];
  does_not_fit: number;
  /** True when the rows are the snapshot on disk, not a scan made for this request. */
  cached?: boolean;
  /** True when these are the static first answer and this PC has not been assessed yet. */
  seed?: boolean;
  /** True when a fresh scan is running behind this answer. */
  scanning?: boolean;
  /** When the snapshot was written (epoch seconds; 0 for the static seed). */
  saved_at?: number;
}

export interface SttFile {
  quant: string;
  filename: string;
  size: number;
  sha256: string;
}

export interface SttModel {
  id: string;
  name: string;
  description: string;
  repository: string;
  revision: string;
  family: string;
  parameters: string;
  languages: string[];
  quant: string;
  curated: boolean;
  role: string;
  license: string;
  streaming: boolean;
  streaming_mode: string;
  language_detection: boolean;
  timestamps: boolean;
  file: SttFile | Record<string, never>;
  files: SttFile[];
  speed: Record<string, number>;
  accuracy: Record<string, number>;
  rank: number;
}

export interface SttInstalled {
  id: string;
  name: string;
  file: string;
  size: number;
  streaming: boolean | null;
  custom: boolean;
}

export interface SttHfRepo {
  id: string;
  downloads: number;
  likes: number;
  gated: boolean;
  pipeline: string;
  tags: string[];
  updated: string;
}

export interface SttHfFile {
  path: string;
  size_bytes: number;
  sha256: string;
  quant: string;
  architecture: string;
  compatible: boolean;
  reason: string;
  streaming: boolean | null;
}

export interface SttStatus {
  installed: boolean;
  running: boolean;
  model: string;
  exit_code: number | null;
  error: string;
  selected: string;
  models: SttInstalled[];
}

export interface SpeechVoice {
  id: string;
  name: string;
  language: string;
  gender: string;
  english: boolean;
}

export interface SpeechStatus {
  installed: boolean;
  ready: boolean;
  model: string;
  note: string;
  hardware: string;
  bytes: number;
  total: number;
  dir: string;
  voice: string;
  voices: number;
  state: 'missing' | 'active' | 'error';
  hushed: boolean;
  error: string;
}

export interface UpdateRelease {
  version: string;
  tag: string;
  name: string;
  published: string;
  url: string;
  body: string;
  setup: string | null;
  sums: string | null;
  prerelease: boolean;
}

export interface UpdateStatus {
  supported: boolean;
  current: string;
  latest: string | null;
  available: boolean;
  never: boolean;
  checked_at: string;
  releases: UpdateRelease[];
  state: 'idle' | 'checking' | 'download' | 'install' | 'error';
  error: string;
  done: number;
  total: number;
  text: string;
}

export interface JevDiveApi {
  request(type: EngineRequest | LocalRequest, payload?: Payload): Promise<unknown>;
  command(type: EngineCommand, payload?: Payload): void;
  layout(mode: BarMode, height: number): void;
  ui(action: UiAction, payload?: Payload): void;
  onEvent(callback: (event: EngineEvent) => void): () => void;
}

export const includes = <T extends string>(list: readonly T[], value: unknown): value is T =>
  typeof value === 'string' && (list as readonly string[]).includes(value);
