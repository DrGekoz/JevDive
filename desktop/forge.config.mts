import type { ForgeConfig } from '@electron-forge/shared-types';
import { MakerSquirrel } from '@electron-forge/maker-squirrel';
import { MakerZIP } from '@electron-forge/maker-zip';
import { VitePlugin } from '@electron-forge/plugin-vite';
import { FusesPlugin } from '@electron-forge/plugin-fuses';
import { FuseV1Options, FuseVersion } from '@electron/fuses';
import { existsSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import path from 'node:path';

// The Python engine, built by packaging/build_engine.ps1, ships beside the app.
const engine = '../dist/jevdive-engine';

const config: ForgeConfig = {
  packagerConfig: {
    asar: true,
    name: 'JevDive',
    executableName: 'jevdive',
    icon: './assets/icon',
    extendInfo: { NSMicrophoneUsageDescription: 'JevDive listens for spoken commands when the microphone is enabled.' },
    // Packaging changes Electron's fuses and Info.plist, so local macOS builds need a new signature.
    osxSign: {
      identity: '-',
      identityValidation: false,
      preAutoEntitlements: false,
      continueOnError: false,
      optionsForFile: () => ({ hardenedRuntime: false }),
    },
    appCopyright: 'JevDive contributors, MIT licence',
    extraResource: ['./assets', ...(existsSync(engine) ? [engine] : [])],
  },
  rebuildConfig: {},
  makers: [
    new MakerSquirrel({
      name: 'JevDive',
      setupExe: 'JevDiveSetup.exe',
      setupIcon: './assets/icon.ico',
      iconUrl: 'https://raw.githubusercontent.com/DrGekoz/JevDive/main/packaging/jevdive.ico',
    }),
    new MakerZIP({}, ['win32']),
  ],
  hooks: {
    // Squirrel's own Setup.exe embeds its payload with a 32-bit helper that fails silently
    // above about a gigabyte, so a release with the bundled toolchain would get an empty stub.
    // packaging/make_setup.ps1 wraps the same payload (Update.exe + nupkg + RELEASES) in a
    // 64-bit stub and replaces JevDiveSetup.exe in the make output.
    postMake: async (_forgeConfig, makeResults) => {
      if (process.platform === 'win32') {
        execFileSync(
          'powershell',
          ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', path.resolve('../packaging/make_setup.ps1')],
          { stdio: 'inherit' },
        );
      }
      return makeResults;
    },
  },
  plugins: [
    new VitePlugin({
      build: [
        { entry: 'src/main.ts', config: 'vite.main.config.mts', target: 'main' },
        { entry: 'src/preload.ts', config: 'vite.preload.config.mts', target: 'preload' },
      ],
      renderer: [{ name: 'main_window', config: 'vite.renderer.config.mts' }],
    }),
    new FusesPlugin({
      version: FuseVersion.V1,
      [FuseV1Options.RunAsNode]: false,
      [FuseV1Options.EnableCookieEncryption]: true,
      [FuseV1Options.EnableNodeOptionsEnvironmentVariable]: false,
      [FuseV1Options.EnableNodeCliInspectArguments]: false,
      [FuseV1Options.EnableEmbeddedAsarIntegrityValidation]: true,
      [FuseV1Options.OnlyLoadAppFromAsar]: true,
    }),
  ],
};

export default config;
