# Security

## Reporting

Open a [private security advisory](https://github.com/o51r15/StaticFree/security/advisories/new),
or a normal issue if the problem is not sensitive.

## Keep it on your LAN

StaticFree holds the Plex sign-in of your server's owner, and with it can read
and change every playlist on the server for every user. It is built for your own
network. Don't publish it through a port forward. If you need it from outside,
put it behind a VPN, or a reverse proxy with HTTPS and its own authentication.

Who can use it is controlled by Plex sign-in: the server owner, and the people
the owner allows under Settings. Plex Home profiles sign in with their Plex Home
PIN. A profile without a PIN can be opened by anyone who can reach StaticFree,
so set one for every profile you allow; the Settings page warns about any that
have none. Five wrong PINs lock a profile for five minutes.

## What it keeps, and where

Everything is in the data folder (`/config` in Docker, `%APPDATA%\StaticFree`
on Windows):

- `staticfree.db` holds the owner's Plex token, settings, and saved versions of
  playlists. Treat it like a password: keep backups of it private.
- Backup zips made from the Playlists page are deleted after a day.

Only the owner's token is stored. The tokens of the other people who sign in
are not kept, and the server tokens used to reach their playlists are fetched
from plex.tv when needed and held in memory only. A log at `DEBUG` level can be
very detailed, so check one before posting it anywhere.

## Requests it makes

To your Plex server, to plex.tv (sign-in, the server list, and the tokens of
the users on your server), and to another Plex server you own only when you
import from one. No analytics and no update checks.

The one exception is a problem report, and only when the admin presses **Send**
on the Help page: the report (shown before sending) goes to
`report.sickbot.org` and is filed privately with the maintainer under a report
ID. Its summary is also posted as an issue on this repository, unless the admin
unticks **Open a public GitHub issue** before sending. Plex tokens, PINs, the
webhook key and the app's secret key are removed from it by value, public IP
addresses are replaced, and titles, people's names and file paths can be hidden. **Download instead** keeps it on your computer.

## The webhook

The optional Sonarr/Radarr/Lidarr webhook URL carries its own random key, and
the only thing it can do is start a playlist repair check. **New key** on the
Automation page makes the old URL stop working.
