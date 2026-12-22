// The one contract between the main process, the preload and the windows.

export const CHANNELS = {
  request: 'engine:request', // renderer -> main, answered by the engine
  command: 'engine:command', // renderer -> main, fire and forget
  event: 'engine:event', // main -> renderer
  layout: 'bar:layout', // bar -> main: its mode and the height it needs
  ui: 'ui:action', // renderer -> main: window actions
} as const;

export const ENGINE_REQUESTS = ['hello', 'settings.get', 'settings.save', 'models.list', 'microphones.list', 'setup.status'] as const;
export const ENGINE_COMMANDS = ['task.run', 'task.stop', 'task.confirm', 'chat.new', 'voice.start', 'voice.stop', 'voice.preview', 'setup.install'] as const;
export const UI_ACTIONS = ['bar:show', 'bar:hide', 'settings:open', 'settings:close'] as const;
export const BAR_MODES = ['idle', 'working', 'confirm', 'done'] as const;

export type EngineRequest = (typeof ENGINE_REQUESTS)[number];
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
  kind: 'zip' | 'venv' | 'later';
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

export interface JevDiveApi {
  request(type: EngineRequest, payload?: Payload): Promise<unknown>;
  command(type: EngineCommand, payload?: Payload): void;
  layout(mode: BarMode, height: number): void;
  ui(action: UiAction): void;
  onEvent(callback: (event: EngineEvent) => void): () => void;
}

export const includes = <T extends string>(list: readonly T[], value: unknown): value is T =>
  typeof value === 'string' && (list as readonly string[]).includes(value);
