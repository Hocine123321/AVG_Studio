# Building the desktop app

One codebase, one command, per OS:

    pip install -e ".[dev,media,build]"
    python tools/build_desktop.py          # installers for THIS os -> release/

| Host    | Output                                              |
|---------|-----------------------------------------------------|
| Linux   | `AVG-Studio-<v>-x86_64.AppImage`, `avg-studio_<v>_amd64.deb` |
| Windows | `AVG-Studio-Setup-<v>.exe` (NSIS)                   |

Each OS builds its own: the Python server is frozen with PyInstaller
(`tools/avg_server.spec`), and a frozen binary is not portable. CI
(`.github/workflows/desktop.yml`) runs the matrix and, on a `v*` tag, attaches
the installers to a GitHub release.

## Releasing

    git tag v0.2.0 && git push origin v0.2.0

`.github/workflows/release.yml` then builds both OSes (it reuses `desktop.yml`,
stamping the tag's version on the installers), runs every test and smoke test,
and only if all pass publishes a GitHub release whose assets are **separate
files**, one per choice - a person needs exactly one:

| File | For |
|---|---|
| `AVG-Studio-Setup-<v>.exe` | Windows |
| `AVG-Studio-<v>-x86_64.AppImage` | any Linux, no install |
| `avg-studio_<v>_amd64.deb` | Debian / Ubuntu / Mint |
| `SHA256SUMS.txt` | verifying a download |

A tag with a suffix (`v0.2.0-rc.1`) is published as a prerelease. CI runs also
upload each installer as its own artifact (never a zip holding several).
Pushing a change to `release.yml` on a development branch runs a **dry run**:
everything except the publish step, reporting the assets it would attach.

## Layout of the packaged app

    <install>/AVG Studio[.exe]        Electron (desktop/src/main.ts)
    <install>/resources/avg-server/   frozen Python server + web/dist + ffmpeg
    <install>/resources/app.asar      compiled shell

`main.ts` spawns `avg-server`, reads `AVG_READY {port, token}` from its stdout,
then loads `http://127.0.0.1:<port>/?token=...`. The server exits when Electron
closes its stdin (POSIX) or its parent process exits (Windows, via `--parent-pid`), so it can
never be orphaned. The Windows server must never block reading a stdin pipe: that deadlocks
numpy's DLL load. Contract: `avg/server.py`.

## Dev loop

    (cd web && npm install && npm run build)
    (cd desktop && npm install && npm start)   # uses .venv-linux / .venv or $AVG_PYTHON

Add `--no-sandbox` when running as root or under Xvfb.

## Where data lives

`avg/config/platform_paths.py`: `%APPDATA%` etc. on Windows (same folders the
old Windows build used), XDG on Linux, `~/Library` on macOS. `XDG_*` variables
override everywhere (the test suite relies on it).

## Not done yet

- **Flathub.** Needs a hermetic source build (no network in the build), a
  license file, and an Electron BaseApp manifest. The AppImage/deb are the
  Linux channels until then.
- **Windows secrets migration.** The old Windows build encrypted API keys with
  DPAPI; this code uses `keyring` + Fernet everywhere. An existing Windows
  `secrets.dat` will not be read - users re-enter keys until a one-time
  migration is written.
- **Code signing / auto-update.**
- Windows has never been built or tested from this code; CI is the first run.
