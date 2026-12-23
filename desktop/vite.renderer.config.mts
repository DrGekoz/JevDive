import { defineConfig } from 'vite';
import { resolve } from 'node:path';

const page = (name: string) => resolve(import.meta.dirname, `${name}.html`);

export default defineConfig({
  build: {
    rollupOptions: {
      input: { bar: page('bar'), overlay: page('overlay'), settings: page('settings'), beacon: page('beacon'), updates: page('updates') },
    },
  },
});
