import base64
import gzip
import json
import time
from datetime import datetime, timedelta

import pytest
from click.testing import CliRunner

from ekzexport import cli as cli_mod
from ekzexport.exporters import victoriametrics as vm_mod
from ekzexport.session import Session
from ekzexport.timeutil import UTC_TZ, ZRH_TZ, parse_api_timestamp
from tests.conftest import LoopbackServer


@pytest.fixture
def patched_session(mock_server: LoopbackServer, monkeypatch: pytest.MonkeyPatch) -> LoopbackServer:
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )
    return mock_server


@pytest.fixture
def vm_server():
    server = LoopbackServer()
    server.start()
    yield server
    server.stop()


@pytest.fixture
def vm_query_server():
    server = LoopbackServer()
    server.start()
    yield server
    server.stop()


def _decode_import_lines(body: bytes) -> list[dict]:
    raw = gzip.decompress(body).decode("utf-8")
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def _ts_ms(iso_utc: datetime) -> int:
    return round(iso_utc.timestamp() * 1000)


def _consumption_count(server: LoopbackServer, since: int = 0) -> int:
    return sum(
        1 for r in server.requests[since:] if r.path == "/api/portal-services/consumption-view/v1/consumption-data"
    )


def _build_synthetic_day_payload(start_utc: datetime, intervals: int) -> dict:
    ht_values = []
    nt_values = []
    for idx in range(intervals):
        utc_dt = start_utc + timedelta(minutes=15 * idx)
        zrh_dt = utc_dt.astimezone(ZRH_TZ)
        ts = int(utc_dt.strftime("%Y%m%d%H%M%S"))
        date_str = zrh_dt.strftime("%Y-%m-%d")
        time_str = zrh_dt.strftime("%H:%M:%S")
        val = round(0.1 + idx * 0.01, 3)
        nt_values.append({"value": val, "timestamp": ts, "date": date_str, "time": time_str, "status": "VALID"})
        ht_values.append({"value": 0.0, "timestamp": ts, "date": date_str, "time": time_str, "status": "NOT_AVAILABLE"})
    return {"seriesHt": {"values": ht_values}, "seriesNt": {"values": nt_values}}


def test_vm_validation_errors(patched_session: LoopbackServer):
    runner = CliRunner()
    base = ["--user", "u", "--password", "p", "installation", "456", "data", "export", "victoriametrics"]

    res_bad_metric = runner.invoke(cli_mod.cli, [*base, "-u", "http://localhost:8428", "-m", "123bad"])
    assert res_bad_metric.exit_code != 0
    assert "Invalid metric name" in res_bad_metric.output

    res_bad_metric_dash = runner.invoke(cli_mod.cli, [*base, "-u", "http://localhost:8428", "-m", "has-dash"])
    assert res_bad_metric_dash.exit_code != 0
    assert "Invalid metric name" in res_bad_metric_dash.output

    res_no_eq = runner.invoke(cli_mod.cli, [*base, "-u", "http://localhost:8428", "-L", "noequals"])
    assert res_no_eq.exit_code != 0
    assert "Expected KEY=VALUE" in res_no_eq.output

    res_bad_key = runner.invoke(cli_mod.cli, [*base, "-u", "http://localhost:8428", "-L", "bad-key=1"])
    assert res_bad_key.exit_code != 0
    assert "Invalid label name" in res_bad_key.output

    for reserved in ("__name__=foo", "niedertarif=true"):
        res_res = runner.invoke(cli_mod.cli, [*base, "-u", "http://localhost:8428", "-L", reserved])
        assert res_res.exit_code != 0
        assert "reserved" in res_res.output

    res_dup = runner.invoke(cli_mod.cli, [*base, "-u", "http://localhost:8428", "-L", "loc=a", "-L", "loc=b"])
    assert res_dup.exit_code != 0
    assert "Duplicate label" in res_dup.output

    res_bad_url = runner.invoke(cli_mod.cli, [*base, "-u", "ftp://user:supersecretpass@example.com"])
    assert res_bad_url.exit_code != 0
    assert "--url must be a valid http(s) URL" in res_bad_url.output
    assert "supersecretpass" not in res_bad_url.output

    res_bad_qurl = runner.invoke(
        cli_mod.cli,
        [*base, "-u", "http://localhost:8428", "--query-url", "not-a-url://supersecretpass"],
    )
    assert res_bad_qurl.exit_code != 0
    assert "--query-url must be a valid http(s) URL" in res_bad_qurl.output
    assert "supersecretpass" not in res_bad_qurl.output

    res_mix_auth = runner.invoke(
        cli_mod.cli,
        [*base, "-u", "http://localhost:8428", "--token", "t", "--vm-user", "alice", "--vm-password", "pw"],
    )
    assert res_mix_auth.exit_code != 0
    assert "Cannot combine --token" in res_mix_auth.output

    for unpaired in (("--vm-user", "alice"), ("--vm-password", "pw")):
        res_unpaired = runner.invoke(cli_mod.cli, [*base, "-u", "http://localhost:8428", *unpaired])
        assert res_unpaired.exit_code != 0
        assert "must be provided together" in res_unpaired.output


def test_vm_http_errors_and_secret_redaction(patched_session: LoopbackServer, vm_server: LoopbackServer):
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-01"}]},
    )
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data={
            "seriesHt": {
                "values": [
                    {
                        "value": 1.0,
                        "timestamp": 20240401214500,
                        "date": "2024-04-01",
                        "time": "23:45",
                        "status": "VALID",
                    }
                ]
            },
            "seriesNt": None,
        },
    )

    secret_url = f"http://alice:supersecretpass@127.0.0.1:{vm_server.port}"
    vm_server.add_rule("GET", "/api/v1/export", status=401, once=True)
    res_export_err = CliRunner().invoke(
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
            "victoriametrics",
            "-u",
            secret_url,
            "-t",
            "supersecrettoken",
        ],
    )
    assert res_export_err.exit_code != 0
    assert "HTTP 401" in res_export_err.output
    assert "supersecretpass" not in res_export_err.output
    assert "supersecrettoken" not in res_export_err.output

    vm_server.add_rule("GET", "/api/v1/export", status=200, body=b"", once=True)
    vm_server.add_rule("POST", "/api/v1/import", status=500, once=True)
    res_import_err = CliRunner().invoke(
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
            "victoriametrics",
            "-u",
            secret_url,
        ],
    )
    assert res_import_err.exit_code != 0
    assert "HTTP 500" in res_import_err.output
    assert "supersecretpass" not in res_import_err.output


def test_vm_auth_headers_and_envvars(patched_session: LoopbackServer, vm_server: LoopbackServer):
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-01"}]},
    )
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data={
            "seriesHt": {
                "values": [
                    {
                        "value": 1.0,
                        "timestamp": 20240401214500,
                        "date": "2024-04-01",
                        "time": "23:45",
                        "status": "VALID",
                    }
                ]
            },
            "seriesNt": None,
        },
    )
    vm_server.add_rule("GET", "/api/v1/export", status=200, body=b"")
    vm_server.add_rule("POST", "/api/v1/import", status=204)

    runner = CliRunner()
    res_bearer = runner.invoke(
        cli_mod.cli,
        ["--user", "u", "--password", "p", "installation", "456", "data", "export", "victoriametrics"],
        env={"EKZEXPORT_VM_URL": vm_server.base_url, "EKZEXPORT_VM_TOKEN": "tok-123"},
    )
    assert res_bearer.exit_code == 0, res_bearer.output
    assert [r.headers.get("Authorization") for r in vm_server.requests] == [
        "Bearer tok-123",
        "Bearer tok-123",
    ]

    vm_server.requests.clear()
    res_basic = runner.invoke(
        cli_mod.cli,
        ["--user", "u", "--password", "p", "installation", "456", "data", "export", "victoriametrics"],
        env={
            "EKZEXPORT_VM_URL": vm_server.base_url,
            "EKZEXPORT_VM_USER": "alice",
            "EKZEXPORT_VM_PASSWORD": "pw",
        },
    )
    assert res_basic.exit_code == 0, res_basic.output
    expected_basic = "Basic " + base64.b64encode(b"alice:pw").decode("ascii")
    assert [r.headers.get("Authorization") for r in vm_server.requests] == [expected_basic, expected_basic]


def test_vm_export_jsonl_gzip_labels_and_empty_series_omitted(
    patched_session: LoopbackServer,
    vm_server: LoopbackServer,
):
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-01"}]},
    )
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        once=True,
        json_data={
            "seriesHt": {
                "values": [
                    {
                        "value": 0.0,
                        "timestamp": 20240401120000,
                        "date": "2024-04-01",
                        "time": "14:00",
                        "status": "VALID",
                    },
                    {
                        "value": 9.9,
                        "timestamp": 20240401121500,
                        "date": "2024-04-01",
                        "time": "14:15",
                        "status": "ESTIMATED",
                    },
                ]
            },
            "seriesNt": {
                "values": [
                    {
                        "value": 2.5,
                        "timestamp": 20240401120000,
                        "date": "2024-04-01",
                        "time": "14:00",
                        "status": "VALID",
                    },
                    {
                        "value": 7.7,
                        "timestamp": 20240401123000,
                        "date": "2024-04-01",
                        "time": "14:30",
                        "status": "NOT_AVAILABLE",
                    },
                ]
            },
        },
    )
    vm_server.add_rule("GET", "/api/v1/export", status=200, body=b"")
    vm_server.add_rule("POST", "/api/v1/import", status=204)

    res = CliRunner().invoke(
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
            "victoriametrics",
            "-u",
            vm_server.base_url,
            "-L",
            "location=home",
            "-L",
            'note=a"b\\c',
        ],
    )
    assert res.exit_code == 0, res.output

    export_req = vm_server.requests[0]
    assert export_req.path == "/api/v1/export"
    assert export_req.query_params["match[]"] == [
        'ekz_energy{niedertarif=~"true|false",location="home",note="a\\"b\\\\c"}'
    ]

    import_req = vm_server.requests[1]
    assert import_req.path == "/api/v1/import"
    assert import_req.headers.get("Content-Encoding") == "gzip"
    assert import_req.headers.get("Content-Type") == "application/x-ndjson"

    lines = _decode_import_lines(import_req.body)
    expected_ts_ms = _ts_ms(datetime(2024, 4, 1, 12, 0, tzinfo=UTC_TZ))
    assert lines == [
        {
            "metric": {"__name__": "ekz_energy", "location": "home", "note": 'a"b\\c', "niedertarif": "false"},
            "values": [0.0],
            "timestamps": [expected_ts_ms],
        },
        {
            "metric": {"__name__": "ekz_energy", "location": "home", "note": 'a"b\\c', "niedertarif": "true"},
            "values": [2.5],
            "timestamps": [expected_ts_ms],
        },
    ]

    # When only NT has datapoints, only 1 JSON line should be emitted
    only_nt = vm_mod.format_import_lines(
        "ekz_energy",
        [{"time": datetime(2024, 4, 1, 12, 0, tzinfo=UTC_TZ), "ht": None, "nt": 1.2}],
    )
    assert len(only_nt) == 1
    assert json.loads(only_nt[0])["metric"]["niedertarif"] == "true"


def test_vm_incremental_sync_dedup_partial_day_and_per_tariff(
    patched_session: LoopbackServer,
    vm_server: LoopbackServer,
):
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-07"}]},
    )

    mon_dt = datetime(2024, 4, 1, 21, 45, tzinfo=UTC_TZ)  # Mon 23:45 CEST (complete)
    sun_early = datetime(2024, 4, 7, 10, 0, tzinfo=UTC_TZ)  # Sun 12:00 CEST (incomplete latest day!)
    sun_end = datetime(2024, 4, 7, 21, 45, tzinfo=UTC_TZ)  # Sun 23:45 CEST

    # Existing VM state: Mon has HT+NT, Sun 12:00 has HT only (NT missing!)
    export_body = "\n".join(
        [
            json.dumps(
                {
                    "metric": {"__name__": "ekz_energy", "niedertarif": "false"},
                    "values": [1.0, 2.0],
                    "timestamps": [_ts_ms(mon_dt), _ts_ms(sun_early)],
                }
            ),
            json.dumps(
                {
                    "metric": {"__name__": "ekz_energy", "niedertarif": "true"},
                    "values": [1.5],
                    "timestamps": [_ts_ms(mon_dt)],
                }
            ),
        ]
    ).encode("utf-8")
    vm_server.add_rule("GET", "/api/v1/export", status=200, body=export_body, once=True)
    vm_server.add_rule("POST", "/api/v1/import", status=204)

    # EKZ returns Mon (already present!), Sun 12:00 (HT already present, NT new!), and Sun 23:45 (new!)
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        once=True,
        json_data={
            "seriesHt": {
                "values": [
                    {
                        "value": 1.0,
                        "timestamp": 20240401214500,
                        "date": "2024-04-01",
                        "time": "23:45",
                        "status": "VALID",
                    },
                    {
                        "value": 2.0,
                        "timestamp": 20240407100000,
                        "date": "2024-04-07",
                        "time": "12:00",
                        "status": "VALID",
                    },
                    {
                        "value": 3.0,
                        "timestamp": 20240407214500,
                        "date": "2024-04-07",
                        "time": "23:45",
                        "status": "VALID",
                    },
                ]
            },
            "seriesNt": {
                "values": [
                    {
                        "value": 1.5,
                        "timestamp": 20240401214500,
                        "date": "2024-04-01",
                        "time": "23:45",
                        "status": "VALID",
                    },
                    {
                        "value": 2.5,
                        "timestamp": 20240407100000,
                        "date": "2024-04-07",
                        "time": "12:00",
                        "status": "VALID",
                    },
                ]
            },
        },
    )

    runner = CliRunner()
    res1 = runner.invoke(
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
            "victoriametrics",
            "-u",
            vm_server.base_url,
        ],
    )
    assert res1.exit_code == 0, res1.output

    # Verify /api/v1/export window aligns to Mon 00:00 ZRH .. next Mon 00:00 ZRH
    exp_req = vm_server.requests[0]
    expected_start = str(int(datetime(2024, 4, 1, 0, 0, tzinfo=ZRH_TZ).astimezone(UTC_TZ).timestamp()))
    expected_end = str(int(datetime(2024, 4, 8, 0, 0, tzinfo=ZRH_TZ).astimezone(UTC_TZ).timestamp()))
    assert exp_req.query_params["start"] == [expected_start]
    assert exp_req.query_params["end"] == [expected_end]

    # Only Sun 23:45 HT and Sun 12:00 NT should be posted — Mon and Sun 12:00 HT are filtered out!
    imp_lines = _decode_import_lines(vm_server.requests[1].body)
    assert imp_lines == [
        {
            "metric": {"__name__": "ekz_energy", "niedertarif": "false"},
            "values": [3.0],
            "timestamps": [_ts_ms(sun_end)],
        },
        {
            "metric": {"__name__": "ekz_energy", "niedertarif": "true"},
            "values": [2.5],
            "timestamps": [_ts_ms(sun_early)],
        },
    ]

    # Complete range in VM -> 0 EKZ consumption requests and 0 POST /api/v1/import requests
    complete_export = "\n".join(
        json.dumps(
            {
                "metric": {"__name__": "ekz_energy", "niedertarif": "false"},
                "values": [1.0] * 7,
                "timestamps": [_ts_ms(datetime(2024, 4, day, 21, 45, tzinfo=UTC_TZ)) for day in range(1, 8)],
            }
        )
        for _ in range(1)
    ).encode("utf-8")
    vm_server.requests.clear()
    vm_server.add_rule("GET", "/api/v1/export", status=200, body=complete_export, once=True)
    before_ekz = len(patched_session.requests)
    res2 = runner.invoke(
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
            "victoriametrics",
            "-u",
            vm_server.base_url,
        ],
    )
    assert res2.exit_code == 0, res2.output
    assert "No new valid datapoints found" in res2.output
    assert _consumption_count(patched_session, before_ekz) == 0
    assert [r.path for r in vm_server.requests] == ["/api/v1/export"]


def test_vm_explicit_range_dedups_and_force_skips_export(
    patched_session: LoopbackServer,
    vm_server: LoopbackServer,
):
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-01"}]},
    )
    ts_dt = datetime(2024, 4, 1, 21, 45, tzinfo=UTC_TZ)
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data={
            "seriesHt": {
                "values": [
                    {
                        "value": 1.0,
                        "timestamp": 20240401214500,
                        "date": "2024-04-01",
                        "time": "23:45",
                        "status": "VALID",
                    }
                ]
            },
            "seriesNt": None,
        },
    )

    # Explicit range WITHOUT --force queries /api/v1/export and skips already-existing sample (no POST!)
    existing_body = json.dumps(
        {
            "metric": {"__name__": "ekz_energy", "niedertarif": "false"},
            "values": [1.0],
            "timestamps": [_ts_ms(ts_dt)],
        }
    ).encode("utf-8")
    vm_server.add_rule("GET", "/api/v1/export", status=200, body=existing_body, once=True)
    vm_server.add_rule("POST", "/api/v1/import", status=204)

    runner = CliRunner()
    res_dedup = runner.invoke(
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
            "victoriametrics",
            "-u",
            vm_server.base_url,
        ],
    )
    assert res_dedup.exit_code == 0, res_dedup.output
    assert "No new valid datapoints found" in res_dedup.output
    assert [r.path for r in vm_server.requests] == ["/api/v1/export"]

    # WITH --force skips /api/v1/export and posts all valid samples
    vm_server.requests.clear()
    res_force = runner.invoke(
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
            "victoriametrics",
            "-u",
            vm_server.base_url,
            "--force",
        ],
    )
    assert res_force.exit_code == 0, res_force.output
    assert [r.path for r in vm_server.requests] == ["/api/v1/import"]
    assert _decode_import_lines(vm_server.requests[0].body)[0]["timestamps"] == [_ts_ms(ts_dt)]


def test_vm_cluster_query_url_separates_reads_and_writes(
    patched_session: LoopbackServer,
    vm_server: LoopbackServer,
    vm_query_server: LoopbackServer,
):
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-01"}]},
    )
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data={
            "seriesHt": {
                "values": [
                    {
                        "value": 1.0,
                        "timestamp": 20240401214500,
                        "date": "2024-04-01",
                        "time": "23:45",
                        "status": "VALID",
                    }
                ]
            },
            "seriesNt": None,
        },
    )
    vm_query_server.add_rule("GET", "/api/v1/export", status=200, body=b"")
    vm_server.add_rule("POST", "/api/v1/import", status=204)

    res = CliRunner().invoke(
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
            "victoriametrics",
            "-u",
            vm_server.base_url,
            "--query-url",
            vm_query_server.base_url,
        ],
    )
    assert res.exit_code == 0, res.output
    assert [r.path for r in vm_query_server.requests] == ["/api/v1/export"]
    assert [r.path for r in vm_server.requests] == ["/api/v1/import"]


def test_vm_export_dst_spring_and_autumn_across_timezones(
    patched_session: LoopbackServer,
    vm_server: LoopbackServer,
    monkeypatch: pytest.MonkeyPatch,
):
    spring_payload = _build_synthetic_day_payload(datetime(2026, 3, 28, 23, 0, tzinfo=UTC_TZ), 92)
    autumn_payload = _build_synthetic_day_payload(datetime(2026, 10, 24, 22, 0, tzinfo=UTC_TZ), 100)

    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2026-03-29", "bis": "2026-10-25"}]},
    )
    vm_server.add_rule("GET", "/api/v1/export", status=200, body=b"")
    vm_server.add_rule("POST", "/api/v1/import", status=204)

    runner = CliRunner()
    try:
        for tz in ("UTC", "Europe/Zurich", "America/New_York"):
            monkeypatch.setenv("TZ", tz)
            time.tzset()

            for day, payload, expected_count in (
                ("2026-03-29", spring_payload, 92),
                ("2026-10-25", autumn_payload, 100),
            ):
                vm_server.requests.clear()
                patched_session.add_rule(
                    "GET",
                    "/api/portal-services/consumption-view/v1/consumption-data",
                    once=True,
                    json_data=payload,
                )
                res = runner.invoke(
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
                        day,
                        "--to",
                        day,
                        "export",
                        "victoriametrics",
                        "-u",
                        vm_server.base_url,
                    ],
                )
                assert res.exit_code == 0, res.output
                import_req = [r for r in vm_server.requests if r.path == "/api/v1/import"][0]
                lines = _decode_import_lines(import_req.body)
                assert len(lines) == 1
                assert lines[0]["metric"]["niedertarif"] == "true"
                expected_ts = [_ts_ms(parse_api_timestamp(v["timestamp"])) for v in payload["seriesNt"]["values"]]
                assert lines[0]["timestamps"] == expected_ts
                assert len(set(lines[0]["timestamps"])) == expected_count
    finally:
        monkeypatch.undo()
        time.tzset()
