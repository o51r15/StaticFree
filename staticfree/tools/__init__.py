"""Tool registry. Each tool is a Flask blueprint mounted at /<slug> with an entry in the sidebar.

Adding a tool: create staticfree/tools/<name>/ with a blueprint, then add it to TOOLS below.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from flask import Blueprint


@dataclass(frozen=True)
class Tool:
    slug: str
    name: str
    icon: str          # name of an inline svg icon in templates/_icons.html
    blueprint: Blueprint
    home_endpoint: str
    start: Callable[[], None] | None = None   # called once at startup, after the database is ready


def _load() -> list[Tool]:
    from .playlists import bp as playlists_bp
    from .playlists import start as playlists_start
    return [
        Tool(slug="playlists", name="Playlists", icon="playlist", blueprint=playlists_bp,
             home_endpoint="playlists.index", start=playlists_start),
    ]


TOOLS: list[Tool] = _load()
