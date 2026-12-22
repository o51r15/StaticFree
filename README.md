# StaticFree

A playlist manager for your Plex server, in the browser on a computer or a phone.

[![Build](https://img.shields.io/github/actions/workflow/status/o51r15/StaticFree/build.yml?label=build)](https://github.com/o51r15/StaticFree/actions)
[![GHCR](https://img.shields.io/badge/ghcr.io-staticfree-blue?logo=docker&logoColor=white)](https://github.com/o51r15/StaticFree/pkgs/container/staticfree)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

![The Playlists page](assets/screenshots/playlists.jpg)

## Why

Plex plays playlists well and is poor at editing them. You can't sort a playlist and keep that order, move a song to another playlist, or bring in a playlist from iTunes or Spotify. Rearranging a long playlist is one drag at a time, and nothing looks after the playlists of the people you share your server with.

StaticFree does those things through Plex's own API, so whatever it makes is an ordinary Plex playlist that every Plex app plays. Nothing changes in Plex until you press Save, and every save can be undone.

## What it does

The editor has your library on the left and the playlist on the right. Drag, sort, search, select several at once, and see the result before anything is saved. Sort by any column and keep that order, or keep a playlist sorted so new items move into place by themselves, even ones added from a Plex app. Right-click a row to move or copy it to another playlist. Suggestions under the list offer songs that sound alike (Plex's sonic analysis), the next episodes of shows already in the playlist, or similar movies.

Smart playlists are built from rules (genre, artist, year, rating, plays, date added, unwatched and more), with match all or any, a limit and an order. Save one as a real Plex smart playlist that keeps itself up to date, or as a regular playlist you can rearrange and refill later.

Playlists come in from m3u and m3u8 files, an iTunes or Apple Music library, CSV exports of Spotify and YouTube playlists, watch-order lists pasted as text (`DS9 5 8`, `Arrow S01E01`, `Iron Man (2008)`), and other Plex servers you own. Every match is shown before anything is saved. Playlists go out as m3u8 for music players, CSV or JSON, or as a zip of everything.

As the server owner you can work on anyone's playlists, copy a playlist to other people and keep their copies updated. Each person only gets what their own library access lets them play. The people you allow can sign in themselves, including Plex Home profiles with their PIN, and only ever see their own playlists.

In the background, StaticFree can keep playlists in step with a folder of m3u files, take watched items out of a playlist so play always starts at the next one, and put songs and episodes back after Sonarr, Radarr or Lidarr replace a file.

When something goes wrong, **Help → Report a problem** puts together a report with tokens and keys removed, shows you its summary, and sends it only if you press Send.

The full list is on the [wiki](https://github.com/o51r15/StaticFree/wiki).

## Quick start

```bash
mkdir -p ~/staticfree && cd ~/staticfree
curl -o docker-compose.yml \
  https://raw.githubusercontent.com/o51r15/StaticFree/main/docker-compose.yml
# set PUID, PGID and TZ in docker-compose.yml, then:
docker compose up -d
```

Open `http://your-server:8711`, press **Sign in with Plex** with the account that owns your server, and pick the server. There is no config file to prepare; everything else is set in the app. To update: `docker compose pull && docker compose up -d`.

On Windows, each release has a single-file `StaticFree.exe` that opens in your browser and sits in the tray, see [windows/README.md](windows/README.md). Running from source, image tags and ARM are on [Installation](https://github.com/o51r15/StaticFree/wiki/Installation).

Keep it on your own network. It holds the Plex sign-in for your server, and it's built for a LAN, not the open internet.

## Settings

Almost everything is set in the app. A few things are needed before it starts, so they're environment variables:

| Variable | Default | What it does |
|---|---|---|
| `SF_PORT` | `8711` | The web port |
| `SF_HOST` | `0.0.0.0` in Docker, `127.0.0.1` otherwise | The address to listen on |
| `SF_CONFIG_DIR` | `/config` in Docker, `%APPDATA%\StaticFree` on Windows | Where StaticFree keeps its data |
| `SF_LOG_LEVEL` | `INFO` | `DEBUG` for more detail in the log |
| `PUID` / `PGID` | `1000` | Docker only: the user and group StaticFree runs as |

The rest, and what's in the data folder, are on [Configuration](https://github.com/o51r15/StaticFree/wiki/Configuration).

## Documentation

- [Installation](https://github.com/o51r15/StaticFree/wiki/Installation): Docker, Windows, source, image tags
- [Getting Started](https://github.com/o51r15/StaticFree/wiki/Getting-Started): signing in and a first edit
- [The Editor](https://github.com/o51r15/StaticFree/wiki/The-Editor): ordering, sorting, suggestions, undo and history
- [Smart Playlists](https://github.com/o51r15/StaticFree/wiki/Smart-Playlists): rules, live or saved once
- [Import](https://github.com/o51r15/StaticFree/wiki/Import) and [Export and Backup](https://github.com/o51r15/StaticFree/wiki/Export-and-Backup): every format, and how matching works
- [Copying Playlists](https://github.com/o51r15/StaticFree/wiki/Copying-Playlists) and [Signing In and Access](https://github.com/o51r15/StaticFree/wiki/Signing-In-and-Access): the people on your server
- [Automation](https://github.com/o51r15/StaticFree/wiki/Automation): the playlist folder, progress mode, playlist repair and the Sonarr/Radarr/Lidarr webhook
- [Troubleshooting](https://github.com/o51r15/StaticFree/wiki/Troubleshooting) and [FAQ](https://github.com/o51r15/StaticFree/wiki/FAQ)

## Requirements

A Plex Media Server you own, and Docker (x86-64 or ARM64), Windows 10 or 11, or Python 3.12+. Sonic suggestions need Plex Pass; nothing else does.

## Related projects

[TheTVDB-Provider](https://github.com/o51r15/TheTVDB-Provider) and [TVmaze-Provider](https://github.com/o51r15/TVmaze-Provider) are Plex metadata providers for TheTVDB and TVmaze. [Backup Trigger for Plex](https://github.com/o51r15/Backup-Trigger-for-Plex) backs up your Plex database on your own schedule. On Unraid, StaticFree installs from the Apps tab through [unraid-templates](https://github.com/o51r15/unraid-templates).

More tools for Plex, Sonarr, Radarr and home servers are on [projects.sickbot.org](https://projects.sickbot.org/).

## Contributing

Bug reports help most. [CONTRIBUTING.md](CONTRIBUTING.md) covers issues and running the tests, and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) applies.

## License and credits

[MIT](LICENSE). Alpine.js, Tabulator and the Figtree font are bundled under their own licenses, listed in [NOTICE](NOTICE).

This is an independent project, not affiliated with or endorsed by Plex, Inc. Plex is a trademark of Plex, Inc.
