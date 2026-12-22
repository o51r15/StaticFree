"""Windows entry point: StaticFree.exe.

Starts the same app the Docker image runs, served by waitress, opens it in the browser and sits in
the tray (Open StaticFree, Open data folder, Quit). Starting it while it's already running just
opens the browser.

Settings are the same environment variables as Docker (SF_PORT, SF_HOST and so on). It listens on
127.0.0.1 unless SF_HOST says otherwise, and keeps its data in %APPDATA%\\StaticFree.
SF_NO_BROWSER=1 stops it opening the browser on start.
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import webbrowser


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((host, port)) != 0


def main() -> None:
    # Single instance: if it's already running, just open the browser.
    from staticfree.config import load_env_config
    env = load_env_config()
    url_host = "127.0.0.1" if env.host in ("0.0.0.0", "127.0.0.1") else env.host
    url = f"http://{url_host}:{env.port}/"
    if not _port_free("127.0.0.1", env.port):
        webbrowser.open(url)
        return

    from waitress import create_server

    from staticfree.app import create_app
    from staticfree.core import jobs, scheduler

    app = create_app(env)
    jobs.mark_interrupted()
    scheduler.start()
    server = create_server(app, host=env.host, port=env.port, threads=8)
    threading.Thread(target=server.run, daemon=True).start()
    if not any(os.environ.get(f"{p}_NO_BROWSER") for p in ("SF", "PL", "PM")):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()

    import pystray
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 62, 62), radius=14, fill=(229, 160, 13, 255))     # Plex gold, like the favicon
    for y, w in ((18, 34), (30, 34), (42, 20)):
        d.rounded_rectangle((12, y, 12 + w, y + 6), radius=3, fill=(28, 28, 28, 255))

    def quit_app(icon, _item):
        icon.stop()
        scheduler.shutdown()
        server.close()
        os._exit(0)

    menu = pystray.Menu(
        pystray.MenuItem("Open StaticFree", lambda *_: webbrowser.open(url), default=True),
        pystray.MenuItem("Open data folder", lambda *_: os.startfile(env.config_dir)),
        pystray.MenuItem("Quit", quit_app),
    )
    pystray.Icon("staticfree", img, "StaticFree", menu).run()


if __name__ == "__main__":
    sys.exit(main())
