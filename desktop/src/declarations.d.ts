/// <reference types="@electron-forge/plugin-vite/forge-vite-env" />

interface Window {
  jevdive: import('./shared/ipc').JevDiveApi;
}

declare module '*.css';
declare module '*.png' {
  const url: string;
  export default url;
}
