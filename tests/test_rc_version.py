"""Tests for the release-candidate numbering used by the nightly workflow."""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))

from rc_version import next_rc_version  # noqa: E402

REAL_TAGS = [
    "v0.2.0-beta.1",
    "v0.3.0-beta.1",
    "v0.3.0-beta.7",
    "v0.4.0",
    "v0.4.0-beta.1",
    "v0.5.0",
    "v0.6.0",
    "v0.6.1",
]


def test_first_candidate_after_a_stable_release():
    assert next_rc_version(REAL_TAGS, "0.6.1") == "0.6.2-rc.1"


def test_candidates_count_up():
    tags = [*REAL_TAGS, "v0.6.2-rc.1", "v0.6.2-rc.2"]
    assert next_rc_version(tags, "0.6.1") == "0.6.2-rc.3"
    assert next_rc_version(tags, "0.6.2-rc.2") == "0.6.2-rc.3"


def test_counting_ignores_higher_numbers_of_other_bases():
    tags = [*REAL_TAGS, "v0.7.0-rc.9"]
    assert next_rc_version(tags, "0.6.1") == "0.6.2-rc.1"


def test_a_manifest_ahead_of_the_tags_sets_the_base():
    assert next_rc_version(REAL_TAGS, "0.7.0") == "0.7.0-rc.1"
    assert next_rc_version([*REAL_TAGS, "v0.7.0-rc.1"], "0.7.0") == "0.7.0-rc.2"


def test_a_stable_release_resets_the_numbering():
    tags = [*REAL_TAGS, "v0.6.2-rc.1", "v0.6.2-rc.2", "v0.6.2"]
    assert next_rc_version(tags, "0.6.2") == "0.6.3-rc.1"


def test_old_beta_tags_do_not_become_the_base():
    # v0.4.0-beta.1 must not be read as a stable 0.4.0 release: with only beta
    # tags there is no stable release, so the manifest version sets the base.
    assert next_rc_version(["v0.4.0-beta.1", "v0.3.0-beta.7"], "0.3.0") == "0.3.0-rc.1"
    assert next_rc_version(["v0.4.0-beta.1", "v0.4.0"], "0.4.0") == "0.4.1-rc.1"


def test_unrelated_and_malformed_tags_are_ignored():
    tags = [*REAL_TAGS, "latest", "v0.6", "release-2026", "", "v1.2.3.4"]
    assert next_rc_version(tags, "0.6.1") == "0.6.2-rc.1"


def test_no_tags_at_all():
    assert next_rc_version([], "0.0.0") == "0.0.1-rc.1"
