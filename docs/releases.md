# Releases

Two channels, one repository.

| Channel | Who gets it | Tag | GitHub release |
| --- | --- | --- | --- |
| **Stable** | everyone, by default | `vX.Y.Z` | normal release |
| **Candidate** | only controllers with *Pre-release* switched on | `vX.Y.Z-rc.N` | pre-release |

A candidate is a real, installable version of the integration, published to the
same repository. It is simply marked as a pre-release, which Home Assistant's
Marketplace (and HACS before it) hides unless a controller opts in. That is what
makes it possible to run a test version on a second controller while the boiler
at home stays on the stable release.

## Putting a controller on the candidate channel

On the controller you want to test with:

1. **Settings → Devices & services → Marketplace**, open the device page for
   *Boiler Heat Demand*.
2. Enable the **Pre-release** entity (it is disabled by default), then turn the
   switch **on**.
3. Update the integration. From now on this controller sees candidates as
   available updates; **restart Home Assistant** after each update so the
   dashboard card is re-registered.

To move the controller back to stable, turn the switch off and reinstall the
latest stable version. Candidate versions sort below the stable release that
follows them (`0.6.2-rc.3` < `0.6.2`), so the next stable release always shows
up as an update.

Controllers that never touch the switch are unaffected: they only ever see
`vX.Y.Z` releases.

## How a candidate is cut

`.github/workflows/release-rc.yml` runs **when Validate finishes successfully on
main** — in practice a couple of minutes after a merge. It can also be started by
hand from the Actions tab, and a nightly cron at 02:41 UTC is kept as a backstop.
It publishes a candidate **only** when both of these hold:

- **main has moved** since the last release. The check is simply whether main's
  tip already carries a `v*` tag; after a candidate is published its tip does,
  so a merge that changes nothing releasable publishes nothing. This is also the
  loop guard — the bump commit tags main's tip, so a run triggered after it
  publishes nothing.
- **Validate is green for that exact commit** — the full suite including
  `hassfest` and the HACS validation. The check is re-run against main's tip
  rather than inherited from the triggering event, because the tip can already
  be newer. A red or unfinished Validate means the run is skipped with a notice,
  not a failure, and the next Validate to finish triggers another attempt.

It then computes the next version with `scripts/rc_version.py` (the next patch
of the newest stable tag, or the manifest version when that is already ahead),
bumps `manifest.json`, commits that bump to main as `github-actions[bot]`, tags
it and publishes the pre-release with the commit subjects since the last tag.

Two consequences worth knowing:

- Between releases, `manifest.json` on main carries a candidate version such as
  `0.6.2-rc.1`. That is the version Home Assistant reports for a candidate
  install, and `tests/test_manifest.py` already allows the suffix.
- Pushes made with the built-in `GITHUB_TOKEN` do not trigger workflows, so
  Validate does not re-run on the bump commit itself. Its parent passed, and the
  bump only rewrites the version string.

### Why the trigger is not a clock

It was a nightly cron to begin with, and that is not dependable on a quiet
repository. GitHub queues scheduled runs at low priority, and this repository's
own `Validate` history makes the cost measurable: against a midnight cron, the
twelve scheduled runs from 2026-11-19 to 2026-11-30 started between 3 h 55 m and
7 h 29 m late — twelve for twelve, median about 4 h 50 m. On 2026-12-01 both
scheduled runs were dropped outright; other public repositories' crons fired
normally that morning, so it was this repository's place in the queue rather than
an outage.

A `workflow_run` event is push-driven and arrives in seconds, so a candidate now
appears a couple of minutes after a merge. It also matches the original intent
more closely than a clock did: only a new commit produces a new green `Validate`,
so a candidate is still cut only when something changed. The trade-off is one
candidate per green merge to main rather than at most one per night, which for a
test channel is the useful direction. The cron is kept as a backstop for the day
the event is missed.

## Nothing of the house goes into a release

This repository is public, and a GitHub release asset published from it is
world-readable permanently: deleting the release does not unpublish what has
already been fetched. A release — candidate or stable — therefore carries the
integration and nothing of the home it was developed against.

`scripts/check_no_house_data.py` enforces that on the tracked tree, which for a
HACS integration is exactly what the release asset contains. It refuses:

- **house data files** by path — a Home Assistant binding, registry, state or
  recorder file, a `.storage` entry, a key or a certificate, a house model;
- **controller addresses** — private, link-local and CGNAT IPv4 addresses, and
  the hostnames an instance is reached on (`*.local`, `*.duckdns.org`,
  `*.nabu.casa`). Loopback stays allowed, because documentation needs it;
- **credentials** — JWT-shaped tokens, which is what a Home Assistant long-lived
  access token is, bearer headers with a literal value, supervisor tokens;
- **entity exports and state pulls** — a *data* file (`.json`, `.yaml`, `.csv`,
  `.txt`) with ten or more distinct entity IDs, or one with the key shape of a
  real state pull (`entity_id` beside `last_changed`, `last_updated`,
  `last_reported` or `context`).

The last rule looks at data files only, on purpose. The README and the tests use
entity IDs by the dozen — invented ones such as `switch.boiler` and
`climate.living_room` — and the leak worth gating against is a copied data file,
which is the form house data actually travels in.

`tests/test_no_house_data.py` is the single exemption from the content rules,
and only from those: testing them means containing exactly what they refuse.
Everything in it is invented, and it is worth reading as the specification of
what may not be published.

It runs in three places: in Validate, so a pull request fails rather than a
release; and in both release workflows on the exact tree being published,
because an automated run cannot be allowed to infer this from an earlier commit.
`release.yml` takes the checker from `main` rather than from the tag, so tags
older than the gate are still checked. Run it by hand before pushing anything
that carries data:

```sh
python scripts/check_no_house_data.py
```

## Cutting a stable release

1. Decide the version, bump `manifest.json` to it (no suffix).
2. Add `RELEASE_NOTES_X.Y.Z.md` if the release deserves written notes; the
   release body falls back to commit subjects without it.
3. Commit as `Release X.Y.Z`, tag `vX.Y.Z`, push both.

`.github/workflows/release.yml` publishes the GitHub release for any pushed
`v*` tag, checking first that `manifest.json` matches the tag. Before it existed
`v0.6.1` sat tagged in the repository for weeks with no release, so no
Marketplace or HACS user could install it.

### Publishing a tag that has no release

Re-pushing an existing tag triggers nothing, so for a tag pushed before this
workflow existed — or on a day the run failed — publish it by hand:
**Actions → Release → Run workflow**, and give it the tag (for example
`v0.6.1`). It checks out that tag's own tree, so the manifest check and the
release notes come from the released commit rather than from whatever main
carries today, and it leaves the release alone if one already exists.

## Why not a private repository

A separate private repository for candidates does not work with the normal
install path. Home Assistant's Marketplace requires a custom repository to be
"a public repository on GitHub", and HACS states that "private GitHub
repositories can not be used with HACS at all". Installing from a private
repository means a third-party integration that holds a GitHub token in every
test controller, or copying files in by hand — strictly more fragile than a
pre-release in this repository, which no stable user ever sees.

- <https://www.home-assistant.io/integrations/marketplace/>
- <https://hacs.xyz/faq/private_repositories/>
