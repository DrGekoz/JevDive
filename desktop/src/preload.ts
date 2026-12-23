import { contextBridge, ipcRenderer, type IpcRendererEvent } from 'electron';
import { CHANNELS, type EngineEvent, type JevDiveApi } from './shared/ipc';

const api: JevDiveApi = {
  request: (type, payload = {}) => ipcRenderer.invoke(CHANNELS.request, type, payload),
  command: (type, payload = {}) => ipcRenderer.send(CHANNELS.command, type, payload),
  layout: (mode, height) => ipcRenderer.send(CHANNELS.layout, mode, height),
  ui: (action, payload = {}) => ipcRenderer.send(CHANNELS.ui, action, payload),
  onEvent: (callback) => {
    const listener = (_: IpcRendererEvent, event: EngineEvent) => callback(event);
    ipcRenderer.on(CHANNELS.event, listener);
    return () => ipcRenderer.removeListener(CHANNELS.event, listener);
  },
};

contextBridge.exposeInMainWorld('jevdive', api);
