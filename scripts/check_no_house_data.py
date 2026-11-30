"""Refuse to publish anything of the house from this public repository.

This repository is public, and a GitHub release asset on a public repository is
world-readable permanently: deleting the release does not unpublish what people
already fetched. A candidate published here must therefore contain the product
and nothing of the home it was developed against.

For a HACS integration the release asset is the source archive of the tag, so
"what gets published" is exactly the tracked tree. This script scans that tree
and fails on the things that would leak a specific house:

* **house data files** — a Home Assistant binding, registry, state or recorder
  file, a `.storage` entry, a key or a certificate, by path;
* **controller addresses** — private, link-local or CGNAT IPv4 addresses and the
  hostnames a Home Assistant instance is reached on (`*.local`, `*.duckdns.org`,
  `*.nabu.casa`). Loopback is fine; documentation needs it;
* **credentials** — JWT-shaped tokens (which is what a Home Assistant long-lived
  access token is), bearer headers with a literal value, supervisor tokens;
* **entity exports and state pulls** — a *data* file carrying many entity IDs,
  or the key shape of a real state pull (`entity_id` next to `last_changed`,
  `last_updated`, `last_reported` or `context`).

The last family deliberately only looks at data files (`.json`, `.yaml`, `.csv`,
`.txt`). The README and the tests are full of entity IDs on purpose — invented
ones such as `switch.boiler` and `climate.living_room` — and banning those would
mean banning the documentation. The leak this gates against is a copied data
file, which is the form house data actually travels in.

`tests/test_no_house_data.py` is the one file exempt from the content rules,
because testing them means containing exactly what they refuse. Everything in it
is invented; see `SELF_TEST` below.

Used by `.github/workflows/release-rc.yml`, `release.yml` and `validate.yml`.
Like `rc_version.py` it imports nothing beyond the standard library, and its
logic is unit-tested in `tests/test_no_house_data.py`.

Run it by hand before pushing anything that carries data:

    python scripts/check_no_house_data.py
"""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping

# A data file with at least this many distinct entity IDs is an export of
# somebody's instance, not an example. The documentation files are exempt from
# this rule entirely; see the module docstring.
ENTITY_ID_LIMIT = 10

DATA_SUFFIXES = frozenset({".json", ".yaml", ".yml", ".csv", ".txt"})

# The gate's own tests have to contain the things the gate refuses — an address,
# a token, a state pull — or they would not be testing anything. That one file
# is therefore exempt from the content rules (never from the path rules), and it
# is the only exemption there is. Read it as the specification of what is
# refused, and keep invented values in it: nothing real belongs there either.
SELF_TEST = "tests/test_no_house_data.py"

# Files that are house data whatever they contain, matched on the file name.
FORBIDDEN_NAMES = frozenset(
    {
        "automations.yaml",
        "configuration.yaml",
        "core.config_entries",
        "core.device_registry",
        "core.entity_registry",
        "core.restore_state",
        "ha_binding.json",
        "home-assistant_v2.db",
        "known_devices.yaml",
        "rooms.json",
        "scenes.yaml",
        "scripts.yaml",
        "secrets.yaml",
    }
)

FORBIDDEN_SUFFIXES = (
    ".db",
    ".glb",
    ".key",
    ".p12",
    ".pem",
    ".sqlite",
    ".sqlite3",
)

_ENTITY_ID = re.compile(
    r"\b(?:air_quality|alarm_control_panel|binary_sensor|button|camera|climate|"
    r"cover|device_tracker|fan|humidifier|input_boolean|input_number|light|lock|"
    r"number|person|select|sensor|switch|vacuum|valve|water_heater|zone)"
    r"\.[a-z0-9_]{2,}\b"
)

_STATE_PULL_KEYS = ("last_changed", "last_updated", "last_reported", "context")

# 10/8, 172.16/12, 192.168/16, 169.254/16 and the CGNAT range tailnets use.
_PRIVATE_IPV4 = re.compile(
    r"\b(?:"
    r"10(?:\.\d{1,3}){3}"
    r"|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}"
    r"|192\.168(?:\.\d{1,3}){2}"
    r"|169\.254(?:\.\d{1,3}){2}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2}"
    r")\b"
)

_INSTANCE_HOST = re.compile(
    r"\b[a-z0-9][a-z0-9-]*\.(?:local|duckdns\.org|nabu\.casa)\b", re.IGNORECASE
)

_CREDENTIALS = (
    # A Home Assistant long-lived access token is a JWT.
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "a JWT-shaped token"),
    (
        re.compile(r"\bBearer\s+(?!\$)[A-Za-z0-9._~+/-]{20,}"),
        "a bearer header with a literal token",
    ),
    (
        re.compile(
            r"(?i)\b(?:supervisor|long[-_ ]?lived(?:[-_ ]?access)?|llat)[-_ ]?token\s*"
            r"[:=]\s*['\"]?(?!\$|\{\{|<|\*)[A-Za-z0-9._-]{16,}"
        ),
        "a token with a literal value",
    ),
)


def _is_forbidden_path(path: str) -> str | None:
    """Return why `path` must not be published, or None if it may be."""
    parts = pathlib.PurePosixPath(path).parts
    name = parts[-1] if parts else path
    if ".storage" in parts:
        return "a Home Assistant .storage entry"
    if name in FORBIDDEN_NAMES:
        return "a Home Assistant configuration or registry file"
    for suffix in FORBIDDEN_SUFFIXES:
        if name.endswith(suffix):
            return f"a {suffix} file (house model, database or private key)"
    return None


def _scan_lines(path: str, text: str) -> Iterable[str]:
    """Findings that are about one line of one file."""
    for number, line in enumerate(text.splitlines(), start=1):
        for match in _PRIVATE_IPV4.finditer(line):
            yield f"{path}:{number}: a controller address ({match.group(0)})"
        for match in _INSTANCE_HOST.finditer(line):
            yield f"{path}:{number}: an instance hostname ({match.group(0)})"
        for pattern, what in _CREDENTIALS:
            if pattern.search(line):
                yield f"{path}:{number}: {what}"


def _scan_data_file(path: str, text: str) -> Iterable[str]:
    """Findings that only make sense for a data file; see the docstring."""
    if pathlib.PurePosixPath(path).suffix.lower() not in DATA_SUFFIXES:
        return
    entity_ids = set(_ENTITY_ID.findall(text))
    if len(entity_ids) >= ENTITY_ID_LIMIT:
        sample = ", ".join(sorted(entity_ids)[:3])
        yield (
            f"{path}: {len(entity_ids)} distinct entity IDs in a data file "
            f"({sample}, ...) — this looks like an export of an instance"
        )
    if "entity_id" in text and any(key in text for key in _STATE_PULL_KEYS):
        yield f"{path}: the shape of a Home Assistant state pull"


def scan(files: Mapping[str, str | None]) -> list[str]:
    """Return every reason the given tree may not be published.

    `files` maps a repository-relative POSIX path to its text, or to None for a
    file whose bytes are not text. Binary files still get their path checked —
    that is how a recorder database or a house model would arrive.
    """
    findings: list[str] = []
    for path in sorted(files):
        reason = _is_forbidden_path(path)
        if reason is not None:
            findings.append(f"{path}: {reason}")
        text = files[path]
        if text is None or path == SELF_TEST:
            continue
        findings.extend(_scan_lines(path, text))
        findings.extend(_scan_data_file(path, text))
    return findings


def tracked_files(root: pathlib.Path) -> list[str]:
    """The paths the source archive of a tag contains."""
    out = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [path for path in out.split("\0") if path]


def read_tree(root: pathlib.Path, paths: Iterable[str]) -> dict[str, str | None]:
    tree: dict[str, str | None] = {}
    for path in paths:
        full = root / path
        if not full.is_file():
            # A submodule or a path removed in the working tree; nothing to read.
            continue
        try:
            tree[path] = full.read_text(encoding="utf-8")
        except (UnicodeDecodeError, ValueError):
            tree[path] = None
    return tree


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=pathlib.Path,
        default=pathlib.Path.cwd(),
        help="repository root to scan (default: the current directory)",
    )
    args = parser.parse_args(argv)

    root = args.root.resolve()
    findings = scan(read_tree(root, tracked_files(root)))
    if not findings:
        print("No house data in the publishable tree.")
        return 0

    prefix = "::error::" if os.environ.get("GITHUB_ACTIONS") == "true" else ""
    print(
        f"{prefix}This repository is public and its release assets are permanent, "
        "so a candidate may carry the product and nothing of the house. Found:",
        file=sys.stderr,
    )
    for finding in findings:
        print(f"{prefix}  {finding}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
