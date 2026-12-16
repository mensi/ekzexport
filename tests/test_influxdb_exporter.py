import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from ekzexport import cli as cli_mod
from ekzexport.exporters import influxdb as influx_mod
from ekzexport.session import Session
from tests.conftest import LoopbackServer


def test_influxdb_missing_dependency_error(mock_server: LoopbackServer, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(influx_mod, "_HAVE_INFLUXDB", False)
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )

    runner = CliRunner()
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
            "export",
            "influxdb",
            "--bucket",
            "b",
            "--url",
            "http://localhost:8086",
            "--token",
            "tok",
        ],
    )
    assert result.exit_code != 0
    assert "ekzexport[influx]" in result.output


def test_influxdb_requires_url_and_token_without_config(
    mock_server: LoopbackServer,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(influx_mod, "_HAVE_INFLUXDB", True)
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )

    runner = CliRunner()
    res_no_url = runner.invoke(
        cli_mod.cli,
        ["--user", "u", "--password", "p", "installation", "456", "data", "export", "influxdb", "--bucket", "b"],
    )
    assert res_no_url.exit_code != 0
    assert "--url cannot be empty" in res_no_url.output

    res_no_token = runner.invoke(
        cli_mod.cli,
        [
            "--user",
            "u",
            "--password",
            "p",
            "installation",
            "456",
            "data",
            "export",
            "influxdb",
            "--bucket",
            "b",
            "--url",
            "http://localhost:8086",
        ],
    )
    assert res_no_token.exit_code != 0
    assert "--token cannot be empty" in res_no_token.output


def test_influxdb_export_writes_points_and_closes_client(
    mock_server: LoopbackServer,
    monkeypatch: pytest.MonkeyPatch,
):
    pytest.importorskip("influxdb_client")

    fake_writer = MagicMock()
    fake_writer.__enter__.return_value = fake_writer
    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.write_api.return_value = fake_writer
    fake_client.query_api.return_value.query.return_value = [
        SimpleNamespace(records=[SimpleNamespace(values={"_time": datetime.datetime(2024, 4, 3, 10, 0)})])
    ]

    fake_cls = MagicMock(return_value=fake_client)
    fake_cls.from_env_properties.return_value = fake_client
    fake_cls.from_config_file.return_value = fake_client
    monkeypatch.setattr(influx_mod, "InfluxDBClient", fake_cls)
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )

    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-07"}]},
    )
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data={
            "seriesHt": {
                "values": [
                    {
                        "value": 1.25,
                        "timestamp": 20240404000000,
                        "date": "2024-04-04",
                        "time": "00:00",
                        "status": "VALID",
                    }
                ]
            },
            "seriesNt": {
                "values": [
                    {
                        "value": 2.5,
                        "timestamp": 20240404001500,
                        "date": "2024-04-04",
                        "time": "00:15",
                        "status": "VALID",
                    }
                ]
            },
        },
    )

    runner = CliRunner()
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
            "2024-04-07",
            "export",
            "influxdb",
            "--bucket",
            "ekz",
            "--url",
            "http://localhost:8086",
            "--token",
            "secret",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Already got data until: 2024-04-03" in result.output
    assert fake_writer.write.call_count == 2
    assert fake_client.__exit__.called is True

    # Verify config=ENV and config=path routes construct client via factory methods
    res_env = runner.invoke(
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
            "2024-04-07",
            "export",
            "influxdb",
            "--bucket",
            "ekz",
            "--config",
            "ENV",
        ],
    )
    assert res_env.exit_code == 0, res_env.output
    fake_cls.from_env_properties.assert_called_once()
