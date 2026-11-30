"""Work out the next release-candidate version from the existing git tags.

Used by `.github/workflows/release-rc.yml`. It lives outside
`custom_components/` because it is release tooling, not integration code, and it
imports nothing beyond the standard library so the workflow needs no install
step. The logic is unit-tested in `tests/test_rc_version.py`.

The repository ships `X.Y.Z` stable tags and `X.Y.Z-rc.N` candidate tags (older
`-beta.N` / `-alpha.N` tags are ignored here). The next candidate is numbered
against a base version chosen like this:

* normally the next patch of the newest stable tag (`0.6.1` -> `0.6.2-rc.1`);
* the manifest version when it is already ahead of the newest stable tag, so a
  maintainer who bumps `manifest.json` to `0.7.0` gets `0.7.0-rc.1` instead.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from collections.abc import Iterable

Version = tuple[int, int, int]

_TAG = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")
_RC_SUFFIX = re.compile(r"^rc\.(\d+)$")


def _parse(tag: str) -> tuple[Version, str | None] | None:
    """Split a tag into its `X.Y.Z` core and its prerelease suffix.

    Returns None for anything that is not a version tag, so unrelated tags in
    the repository cannot influence the numbering.
    """
    match = _TAG.match(tag.strip())
    if match is None:
        return None
    core = (int(match[1]), int(match[2]), int(match[3]))
    return core, match[4]


def next_rc_version(tags: Iterable[str], manifest_version: str) -> str:
    """Return the next `X.Y.Z-rc.N` version string (no leading `v`)."""
    parsed = [entry for entry in (_parse(tag) for tag in tags) if entry is not None]

    stable = max((core for core, suffix in parsed if suffix is None), default=(0, 0, 0))
    base = (stable[0], stable[1], stable[2] + 1)

    manifest = _parse(manifest_version)
    if manifest is not None and manifest[0] > stable:
        # The maintainer has already declared the version this work is heading
        # for; number the candidates against that instead of guessing a patch.
        base = manifest[0]

    taken = []
    for core, suffix in parsed:
        if core != base or suffix is None:
            continue
        rc = _RC_SUFFIX.match(suffix)
        if rc is not None:
            taken.append(int(rc[1]))

    return f"{base[0]}.{base[1]}.{base[2]}-rc.{max(taken, default=0) + 1}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest",
        type=pathlib.Path,
        required=True,
        help="path to the integration manifest.json",
    )
    parser.add_argument(
        "--tags",
        type=argparse.FileType("r", encoding="utf-8"),
        default=sys.stdin,
        help="file with one git tag per line (default: stdin)",
    )
    args = parser.parse_args(argv)

    manifest_version = json.loads(args.manifest.read_text(encoding="utf-8"))["version"]
    print(next_rc_version(args.tags.read().splitlines(), manifest_version))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
