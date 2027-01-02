"""Tests for the gate that keeps this public repository free of house data."""

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))

from check_no_house_data import (  # noqa: E402
    SELF_TEST,
    main,
    read_tree,
    scan,
    tracked_files,
)

REPO = pathlib.Path(__file__).parent.parent

# Comfortably over the gate's ENTITY_ID_LIMIT.
ENTITY_EXPORT_SIZE = 12


def test_this_repository_is_publishable():
    # The gate running in the release workflows, against the real tree. A
    # failure here is the finding itself: something that belongs to the house
    # has been committed to a public repository.
    assert scan(read_tree(REPO, tracked_files(REPO))) == []


def test_main_passes_on_this_repository(capsys):
    assert main(["--root", str(REPO)]) == 0
    assert "No house data" in capsys.readouterr().out


def test_documentation_examples_are_allowed():
    # Every entity ID the README and the tests use is invented, and there are
    # many of them. Banning these would mean banning the documentation.
    readme = "\n".join(
        [
            "Pick `switch.boiler` as the relay.",
            "Rooms: `climate.living_room`, `climate.bedroom`, `climate.hall`,",
            "`climate.bathroom`, `climate.kitchen`, `climate.study`, `climate.loft`,",
            "`sensor.hall_temp`, `sensor.living_room_temp`, `binary_sensor.window`,",
            "`input_boolean.boiler_request`, `button.boiler_on`.",
            "Reach the demo instance on http://127.0.0.1:8123.",
        ]
    )
    assert scan({"README.md": readme}) == []


def test_a_binding_file_is_refused_by_name():
    findings = scan({"custom_components/boiler_heat_demand/ha_binding.json": "{}"})
    assert len(findings) == 1
    assert "ha_binding.json" in findings[0]


def test_storage_entries_and_databases_are_refused():
    findings = scan(
        {
            "fixtures/.storage/core.entity_registry": "{}",
            "backup/home-assistant_v2.db": None,
            "house/model.glb": None,
            "certs/client.pem": None,
        }
    )
    assert len(findings) == 4
    assert any(".storage" in finding for finding in findings)
    assert any("home-assistant_v2.db" in finding for finding in findings)


def test_controller_addresses_are_refused():
    findings = scan(
        {
            "docs/setup.md": "\n".join(
                [
                    "Controller at 192.168.1.42, relay bridge on 10.0.0.4.",
                    "Over tailscale: 100.84.12.9.",
                    "Also https://homeassistant.local:8123 and",
                    "https://my-house.duckdns.org.",
                ]
            )
        }
    )
    assert len(findings) == 5
    assert "docs/setup.md:1: a controller address (192.168.1.42)" in findings
    assert "docs/setup.md:1: a controller address (10.0.0.4)" in findings
    assert "docs/setup.md:2: a controller address (100.84.12.9)" in findings
    assert any("homeassistant.local" in finding for finding in findings)
    assert any("duckdns.org" in finding for finding in findings)


def test_loopback_and_version_numbers_are_not_addresses():
    text = "\n".join(
        [
            "Serve the dashboard on 127.0.0.1:8123 or 0.0.0.0:8123.",
            "Needs Home Assistant 2026.11.1 and Python 3.14.",
            "Tested against 10.0 of the valve firmware.",
        ]
    )
    assert scan({"docs/x.md": text}) == []


def test_credentials_are_refused():
    token = "eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJhYmNkZWZnaGlqa2xtbm9w"
    findings = scan(
        {
            "tools/pull.py": f'HEADERS = {{"Authorization": "Bearer {token}"}}\n',
            "tools/env.sh": "SUPERVISOR_TOKEN=b1d9f0c4a7e25836f1a0c9d4e7b3\n",
        }
    )
    assert len(findings) >= 2
    assert any("JWT" in finding for finding in findings)
    assert any("tools/env.sh" in finding for finding in findings)


def test_placeholders_are_not_credentials():
    text = "\n".join(
        [
            "          GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}",
            'headers = {"Authorization": f"Bearer {token}"}',
            "SUPERVISOR_TOKEN=<your token>",
            'long_lived_token: "***"',
        ]
    )
    assert scan({".github/workflows/release.yml": text}) == []


def test_an_entity_export_is_refused():
    export = json.dumps(
        {
            "valves": [
                f"climate.room_{index}_valve" for index in range(ENTITY_EXPORT_SIZE)
            ]
        }
    )
    findings = scan({"fixtures/valves.json": export})
    assert len(findings) == 1
    assert "distinct entity IDs in a data file" in findings[0]


def test_a_small_instance_export_is_refused():
    export = json.dumps(
        {
            "relay": "switch.boiler",
            "valves": ["climate.lounge", "climate.hall", "climate.kitchen"],
            "outdoor": "sensor.outdoor_temperature",
        }
    )
    findings = scan({"fixtures/export.json": export})
    assert len(findings) == 1
    assert "distinct entity IDs in a data file" in findings[0]


def test_a_small_data_fixture_is_allowed():
    fixture = json.dumps(
        {"valves": ["climate.a", "climate.b"], "relay": "switch.boiler"}
    )
    assert scan({"tests/fixtures/valves.json": fixture}) == []


def test_a_state_pull_is_refused_even_when_it_is_short():
    pull = json.dumps(
        [
            {
                "entity_id": "climate.hall",
                "state": "heat",
                "last_changed": "2026-11-30T08:00:00+00:00",
            }
        ]
    )
    findings = scan({"fixtures/states.json": pull})
    assert findings == [
        "fixtures/states.json: the shape of a Home Assistant state pull"
    ]


def test_python_tests_may_build_states_freely():
    # The rule above is about data files. Test code constructs states by the
    # hundred and must not be caught by it.
    source = "\n".join(
        [
            'hass.states.async_set("climate.hall", "heat", {"temperature": 21})',
            'state = hass.states.get("climate.hall")',
            "assert state.last_changed is not None",
        ]
    )
    assert scan({"tests/test_ha_glue.py": source}) == []


def test_this_file_is_the_only_content_exemption():
    # These fixtures are the things the gate refuses, so this file has to be
    # exempt from the content rules or it would fail the gate it tests. The
    # exemption is one exact path and nothing else.
    assert SELF_TEST == "tests/test_no_house_data.py"
    leak = "Controller at 192.168.1.42.\n"
    assert scan({SELF_TEST: leak}) == []
    assert len(scan({"tests/test_no_house_data_extra.py": leak})) == 1
    assert len(scan({"scripts/check_no_house_data.py": leak})) == 1


def test_binary_files_are_not_read_as_text():
    # read_tree() hands None for bytes that are not UTF-8; the path is still
    # checked, which is how a recorder database or a house model is caught.
    assert scan({"docs/screenshot.png": None}) == []
    assert len(scan({"docs/house.glb": None})) == 1
