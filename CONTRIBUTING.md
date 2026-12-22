# Contributing

Bug reports are the most useful thing you can send. A lot of what StaticFree
knows about Plex's playlist API was learned from it misbehaving on a real
server, so if you see something the app gets wrong, I'd rather know than not.

## Before opening an issue

Check [Troubleshooting](https://github.com/o51r15/StaticFree/wiki/Troubleshooting)
first; it covers the common cases.

The quickest way to report a bug is **Help → Report a problem** inside
StaticFree. It gathers the version, the Plex server's state, recent jobs and
errors, and the log, removes every token and key, and shows you the summary.
When you press Send, the full report is kept privately under a report ID, and
an issue is opened here with the summary, unless you untick that box.

Otherwise, open an issue and include:

- the StaticFree version (`http://your-server:8711/health` shows it) and
  whether you run the Docker image, the Windows exe or source
- your Plex Media Server version
- what you did, what you expected, and what happened
- the **Activity** page entry for it, if there is one, and the lines from
  `logs/staticfree.log` around that time. Set `SF_LOG_LEVEL=DEBUG` for more
  detail, and look the log over before pasting it

Never paste your Plex token, or `staticfree.db`, which holds it.

## Development setup

```bash
git clone https://github.com/o51r15/StaticFree.git
cd StaticFree
python -m venv .venv
.venv/bin/pip install -e ".[dev]"     # .venv\Scripts\pip on Windows
.venv/bin/python -m staticfree        # http://127.0.0.1:8711
```

There's no frontend build step. Templates and static files are read from the
checkout, so a restart picks up changes.

## Tests

```bash
.venv/bin/python -m ruff check .
.venv/bin/python -m pytest
```

The unit tests need no Plex server. `pytest -m plex` runs the integration tests
against a real one; they're skipped unless `SF_TEST_TOKEN_FILE`,
`SF_TEST_SERVER_ID` and `SF_TEST_MUSIC_SECTION` are set (see
`tests/integration/helpers.py`). They only ever create and delete playlists whose
names start with `SFTEST-`, but use a server you don't mind testing on.

If you're fixing a bug, add the test that would have caught it, and make sure it
fails before your fix and passes after. A test that only restates what the code
already says isn't worth the maintenance.

## Things worth knowing before you change behaviour

- Nothing reaches Plex until the user saves. The editor works on a copy, and a
  save sends the fewest changes Plex needs. Keep it that way.
- Every save keeps the version before it. A change that writes to a playlist
  without a snapshot first can't be undone, so it doesn't go in.
- Other people's playlists are reached with their own server tokens, fetched
  from plex.tv and held in memory. Don't store them.
- One process. The scheduler that runs the background jobs lives in it, so a
  second process would run every job twice.
- Keep the interface plain. StaticFree is meant for anyone who can use Plex, so
  a new feature should read without a manual.

## Pull requests

Open against `main`. CI runs the lint and tests, and builds the image and the
Windows exe, on every pull request.

Say what broke and how you reproduced it, and keep each commit to one change.
A three-line fix for a real symptom is more welcome than a refactor.

## Scope

StaticFree edits playlists on a Plex server you own. Out of scope:

- Changing media files, metadata or libraries
- Servers other than Plex
- Anything that needs a cloud service of its own
