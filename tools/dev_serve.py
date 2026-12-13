"""Dev API server for working on the web UI in a browser (`npm run dev` in web/).

Fixed port and a fixed, well-known token so Vite's proxy (web/vite.config.ts)
can reach it and the page can be opened by hand. Binds loopback only, but the
token is public knowledge: never use this for anything but development.

    python tools/dev_serve.py            # then:  cd web && npm run dev
    open  http://localhost:5173/?token=devtoken   (Vite's port)

The shipped app does not use this: Electron spawns `avg.server` instead.
Use `cd desktop && npm start` to run the real thing.
"""

from __future__ import annotations

import uvicorn

from avg.api.app import create_app
from avg.bootstrap import resolve_output_root

PORT = 8756
TOKEN = "devtoken"

if __name__ == "__main__":
    app = create_app(token=TOKEN, output_root=resolve_output_root())
    print(f"API on http://127.0.0.1:{PORT}  (token: {TOKEN})")
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
