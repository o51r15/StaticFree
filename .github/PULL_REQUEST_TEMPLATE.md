<!--
Thanks for sending this. Delete any section that doesn't apply —
a three-line fix doesn't need a filled-in form.
-->

## What this changes

<!-- One or two sentences. What was wrong, or what's new. -->

## The symptom it fixes

<!--
For a bug fix: what you actually saw. A wrong playlist in Plex, an Activity
entry, a log line — whatever made you go looking. Skip for a new feature.
-->

## How you reproduced it

<!--
Enough that I can see it too: the kind of playlist (music, video, smart),
roughly how big, what you pressed, the Plex version.
-->

## Checklist

- [ ] `python -m ruff check .` and `python -m pytest` pass
- [ ] A test was added that fails without this change, if it's a bug fix
- [ ] No new runtime dependency, or the PR says why one is needed
- [ ] Anything that writes to a playlist still takes a snapshot first
- [ ] Plex tokens still never reach a page, a log line or the database (other than the owner's)
- [ ] Docs updated if behaviour or settings changed — the wiki is a separate
      repository, so note here what needs changing there

## Anything else

<!--
Trade-offs you made, things you weren't sure about, anything you'd like
a second opinion on. "I don't love this but it works" is a useful thing
to say.
-->
