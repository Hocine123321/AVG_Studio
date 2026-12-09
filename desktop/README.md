# desktop/ - Electron shell

A window plus the Python server. All app logic stays in `avg/` and `web/`.

Dev (from the repo root; needs `.venv-linux` or `AVG_PYTHON`, and `web/dist` built):

    (cd web && npm install && npm run build)
    (cd desktop && npm install && npm start)

Contract with the server: `avg/server.py` (handshake line on stdout, exits when stdin closes).
The only JS bridge is `window.avgDesktop.pickFolder` (`src/preload.ts`, consumed via `web/src/desktop.ts`).
Under Xvfb / as root add `--no-sandbox`.
