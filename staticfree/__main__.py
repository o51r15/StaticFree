"""Run StaticFree with Waitress. `python -m staticfree`"""
from __future__ import annotations

import logging

from . import APP_NAME, __version__
from .config import load_env_config


def main() -> None:
    from waitress import serve

    from .app import create_app
    from .core import jobs, scheduler

    env = load_env_config()
    app = create_app(env)
    jobs.mark_interrupted()
    scheduler.start()
    log = logging.getLogger("staticfree")
    log.info("%s %s listening on http://%s:%s (config: %s)", APP_NAME, __version__, env.host, env.port, env.config_dir)
    serve(app, host=env.host, port=env.port, threads=8, ident=APP_NAME)


if __name__ == "__main__":
    main()
