// H-218 C-G1-14 (SG1-F): Preload des abgeschotteten Reporting-Fensters.
// Bewusst KEIN Zugriff auf Token, Refresh-Token oder andere Desktop-Funktionen:
// nur gepruefte Anfragen an das eigene Backend (reporting-bridge.js im Main-Prozess).
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('aresReporting', {
  request: (request) => ipcRenderer.invoke('reporting:request', request),
});
