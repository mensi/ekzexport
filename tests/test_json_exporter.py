import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from ekzexport import cli as cli_mod
from ekzexport.session import Session
from tests.conftest import LoopbackServer


@pytest.fixture
def patched_session(mock_server: LoopbackServer, monkeypatch: pytest.MonkeyPatch) -> LoopbackServer:
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )
    return mock_server


def test_json_export_stdout_and_dash_file(patched_session: LoopbackServer):
    payload = {
        "seriesHt": {
            "values": [
                {"value": 1.5, "timestamp": 20240401000000, "date": "2024-04-01", "time": "00:00", "status": "VALID"}
            ]
        },
        "seriesNt": None,
    }
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-01"}]},
    )
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data=payload,
    )

    runner = CliRunner()
    for extra_args in ([], ["-f", "-"]):
        result = runner.invoke(
            cli_mod.cli,
            [
                "--user",
                "u",
                "--password",
                "p",
                "installation",
                "456",
                "data",
                "--from",
                "2024-04-01",
                "--to",
                "2024-04-01",
                "export",
                "json",
                *extra_args,
            ],
        )
        assert result.exit_code == 0, result.output
        assert "Retrieved: 2024-04-01 - 2024-04-01" in result.stderr
        parsed = json.loads(result.stdout)
        assert parsed == [
            {
                "from": "2024-04-01",
                "to": "2024-04-01",
                "type": "PK_VERB_15MIN",
                "data": payload,
            }
        ]
        assert "\n" in result.stdout.strip()


def test_json_export_to_file_and_compact_multi_week(patched_session: LoopbackServer, tmp_path: Path):
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-14"}]},
    )
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data={"seriesHt": None, "seriesNt": None},
    )

    out_file = tmp_path / "raw.json"
    runner = CliRunner()
    res_file = runner.invoke(
        cli_mod.cli,
        [
            "--user",
            "u",
            "--password",
            "p",
            "installation",
            "456",
            "data",
            "--from",
            "2024-04-01",
            "--to",
            "2024-04-10",
            "export",
            "json",
            "-f",
            str(out_file),
        ],
    )
    assert res_file.exit_code == 0, res_file.output
    assert res_file.stdout == ""
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert len(data) == 2
    assert [(entry["from"], entry["to"]) for entry in data] == [
        ("2024-04-01", "2024-04-07"),
        ("2024-04-08", "2024-04-14"),
    ]

    res_compact = runner.invoke(
        cli_mod.cli,
        [
            "--user",
            "u",
            "--password",
            "p",
            "installation",
            "456",
            "data",
            "--from",
            "2024-04-01",
            "--to",
            "2024-04-01",
            "export",
            "json",
            "--compact",
        ],
    )
    assert res_compact.exit_code == 0, res_compact.output
    lines = res_compact.stdout.strip().splitlines()
    assert len(lines) == 1
    assert len(json.loads(lines[0])) == 1
