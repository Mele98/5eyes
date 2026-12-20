import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import App from './App';
import { installDesktopTransport } from './api/desktopTransport';
import { sessionToken } from './api/session';
import './styles/globals.css';

// H-218 C-G1-14 (SG1-F): kein Token im URL-Fragment mehr. Im abgeschotteten
// Desktop-Fenster laufen alle Anfragen ueber den Main-Prozess (kein Token im
// Renderer); im Browser-Betrieb wird der Token frueh vom Opener erbeten und nur
// im Speicher gehalten (api/session.ts).
if (!installDesktopTransport()) {
  void sessionToken();
}

// H-217 C-G1-05: React Router 7 -- die frueheren v6-Future-Flags (seit U-20
// alle aktiv) sind in v7 das Standardverhalten; kein future-Prop mehr.

// Sprint U-87 (2026-06-05): Top-Level Error Boundary.
import { ErrorBoundary } from './components/ErrorBoundary';

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ErrorBoundary>
      {/* Bug-#6 (2026-06-07): basename muss mit Backend-Static-Mount
          (/reporting/) und vite.config base uebereinstimmen, sonst
          springen Routen wie /mandates/:id/report ins 404. */}
      <BrowserRouter basename="/reporting">
        <App />
      </BrowserRouter>
    </ErrorBoundary>
  </React.StrictMode>,
);
