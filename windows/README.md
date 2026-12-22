# Windows

`StaticFree.exe` is the same app as the Docker image, in one file, served by
waitress, with an icon in the tray. Each release has it attached as
`StaticFree-<version>-windows.exe`.

It isn't code-signed yet, so Windows SmartScreen warns on first run
(**More info → Run anyway**), and some antivirus tools are wary of one-file
Python exes.

## Running it

1. Download the exe from the
   [latest release](https://github.com/o51r15/StaticFree/releases/latest)
   and put it wherever you like. It can keep its versioned name.
2. Run it. Your browser opens to StaticFree, and an icon appears in the tray.
3. Press **Sign in with Plex** with the account that owns your Plex server, and
   pick the server.

Right-click the tray icon for **Open StaticFree**, **Open data folder** and
**Quit**. Running the exe again while it's already running just opens the
browser.

Settings and data are kept in `%APPDATA%\StaticFree`, not next to the exe, so
replacing the exe with a newer one keeps everything. To start it with Windows,
put a shortcut to it in `shell:startup`.

## From a phone or another computer

The exe only listens on the computer it runs on. To reach it from elsewhere,
set `SF_HOST=0.0.0.0` (System Properties → Environment Variables, or
`setx SF_HOST 0.0.0.0` in a command prompt), quit and start it again, and allow
it through Windows Firewall on private networks when asked. Then open
`http://<this-pc>:8711`.

Settings, all optional:

| Variable | Default | |
|---|---|---|
| `SF_HOST` | `127.0.0.1` | Address to listen on |
| `SF_PORT` | `8711` | Port to listen on |
| `SF_CONFIG_DIR` | `%APPDATA%\StaticFree` | Where the data is kept |
| `SF_LOG_LEVEL` | `INFO` | `DEBUG` for more detail in `logs\staticfree.log` |
| `SF_NO_BROWSER` | | Set to `1` to not open the browser on start |

## Building it

`windows\build.bat`, with Python 3.12 or later on PATH, or
`set PYTHON=<path to python.exe>` first to pick one (avoid the Microsoft Store
Python). It makes a venv in `windows\.venv`, runs the tests, and writes
`windows\dist\StaticFree.exe`.
