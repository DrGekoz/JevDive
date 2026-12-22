// The look of every window: "paper" (light), "night" (dark), or "system" to follow Windows.
// The engine owns the choice (config.theme); windows only paint it onto <html data-theme>.
import type { EngineEvent } from '../shared/ipc';

export type Theme = 'paper' | 'night' | 'system';

const windowsDark = matchMedia('(prefers-color-scheme: dark)');
let chosen: Theme = 'paper';

function paint(): void {
  const night = chosen === 'night' || (chosen === 'system' && windowsDark.matches);
  document.documentElement.dataset.theme = night ? 'night' : 'paper';
}

/** Call with the theme from hello() and with every { type: 'theme' } event. */
export function applyTheme(value: unknown): void {
  chosen = value === 'night' || value === 'system' ? value : 'paper';
  paint();
}

// Follow Windows live while "system" is chosen.
windowsDark.addEventListener('change', () => {
  if (chosen === 'system') paint();
});

export const themeEvent = (event: EngineEvent): void => {
  if (event.type === 'theme') applyTheme(event.theme);
};
