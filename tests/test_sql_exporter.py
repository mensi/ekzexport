import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from ekzexport import cli as cli_mod
from ekzexport.exporters import sql as sql_mod
from ekzexport.session import Session
from ekzexport.timeutil import UTC_TZ, ZRH_TZ, parse_api_timestamp
from ekzexport.util import DataSelection, Installation
from tests.conftest import LoopbackServer


def _build_synthetic_day_payload(start_utc: datetime, intervals: int) -> dict:
    """Generate synthetic EKZ consumption-data payload in the style of the real API."""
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


@pytest.fixture
def patched_session(mock_server: LoopbackServer, monkeypatch: pytest.MonkeyPatch) -> LoopbackServer:
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )
    return mock_server


def _consumption_request_count(server: LoopbackServer, since: int = 0) -> int:
    return sum(
        1 for r in server.requests[since:] if r.path == "/api/portal-services/consumption-view/v1/consumption-data"
    )


def test_sql_missing_dependency_error(patched_session: LoopbackServer, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sql_mod, "_HAVE_SQLALCHEMY", False)

    result = CliRunner().invoke(
        cli_mod.cli,
        ["--user", "u", "--password", "p", "installation", "456", "data", "export", "sql", "-u", "sqlite:///:memory:"],
    )
    assert result.exit_code != 0
    assert "ekzexport[sql]" in result.output


def test_sql_validation_errors(patched_session: LoopbackServer, monkeypatch: pytest.MonkeyPatch):
    sa = pytest.importorskip("sqlalchemy")
    runner = CliRunner()
    base = ["--user", "u", "--password", "p", "installation", "456", "data", "export", "sql"]

    res_empty_table = runner.invoke(cli_mod.cli, [*base, "-u", "sqlite:///:memory:", "-t", "   "])
    assert res_empty_table.exit_code != 0
    assert "--table cannot be empty" in res_empty_table.output

    res_empty_col = runner.invoke(cli_mod.cli, [*base, "-u", "sqlite:///:memory:", "--ht-col", ""])
    assert res_empty_col.exit_code != 0
    assert "--ht-col cannot be empty" in res_empty_col.output

    res_dup_col = runner.invoke(cli_mod.cli, [*base, "-u", "sqlite:///:memory:", "--ht-col", "time"])
    assert res_dup_col.exit_code != 0
    assert "must all be distinct" in res_dup_col.output

    res_bad_url = runner.invoke(cli_mod.cli, [*base, "-u", "not-a-valid-url://supersecretpass"])
    assert res_bad_url.exit_code != 0
    assert "Invalid SQLAlchemy database URL" in res_bad_url.output
    assert "supersecretpass" not in res_bad_url.output

    def _missing_driver(_url):
        raise ModuleNotFoundError("No module named 'fakedbapi'", name="fakedbapi")

    monkeypatch.setattr(sa, "create_engine", _missing_driver)
    res_no_driver = runner.invoke(
        cli_mod.cli,
        [*base, "-u", "mysql+pymysql://alice:supersecretpass@db.example/ekz"],
    )
    assert res_no_driver.exit_code != 0
    assert "Database driver not installed (fakedbapi)" in res_no_driver.output
    assert "supersecretpass" not in res_no_driver.output


def test_sql_fails_fast_when_table_missing_without_create_table(patched_session: LoopbackServer, tmp_path: Path):
    pytest.importorskip("sqlalchemy")
    db_file = tmp_path / "missing.db"

    result = CliRunner().invoke(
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
            "sql",
            "-u",
            f"sqlite:///{db_file}",
        ],
    )
    assert result.exit_code != 0
    assert "--create-table" in result.output
    assert _consumption_request_count(patched_session) == 0


def test_sql_fails_when_existing_table_missing_columns(patched_session: LoopbackServer, tmp_path: Path):
    sa = pytest.importorskip("sqlalchemy")
    db_file = tmp_path / "bad_schema.db"
    engine = sa.create_engine(f"sqlite:///{db_file}")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE TABLE ekz_energy (time DATETIME PRIMARY KEY, wrong_col DOUBLE)"))
    finally:
        engine.dispose()

    result = CliRunner().invoke(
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
            "sql",
            "-u",
            f"sqlite:///{db_file}",
        ],
    )
    assert result.exit_code != 0
    assert "missing required column(s): ht, nt" in result.output
    assert _consumption_request_count(patched_session) == 0


def test_sql_export_schema_filters_and_upsert_coalescing(mock_server: LoopbackServer):
    sa = pytest.importorskip("sqlalchemy")
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-01"}]},
    )
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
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
                        "value": 1.25,
                        "timestamp": 20240401120000,
                        "date": "2024-04-01",
                        "time": "14:00",
                        "status": "VALID",
                    },
                    {
                        "value": 0.0,
                        "timestamp": 20240401214500,
                        "date": "2024-04-01",
                        "time": "23:45",
                        "status": "VALID",
                    },
                ]
            },
        },
    )

    engine = sa.create_engine("sqlite:///:memory:")
    try:
        with Session("u", "p", base_url=mock_server.base_url) as sess:
            data = DataSelection(sess, "456", None, None, None, limit=4)
            ins, upd = sql_mod.export_to_engine(engine, sess, Installation("456"), data, create_table=True)
            assert (ins, upd) == (2, 0)

        inspector = sa.inspect(engine)
        assert inspector.has_table("ekz_energy")
        cols = {c["name"]: c for c in inspector.get_columns("ekz_energy")}
        assert list(cols) == ["time", "ht", "nt"]
        assert cols["time"]["nullable"] is False
        assert cols["ht"]["nullable"] is True
        assert cols["nt"]["nullable"] is True
        assert inspector.get_pk_constraint("ekz_energy")["constrained_columns"] == ["time"]

        table = sql_mod.build_energy_table("ekz_energy")
        with engine.begin() as conn:
            rows = conn.execute(sa.select(table).order_by(table.c.time)).all()
            assert rows == [
                (datetime(2024, 4, 1, 12, 0, tzinfo=UTC_TZ), 0.0, 1.25),
                (datetime(2024, 4, 1, 21, 45, tzinfo=UTC_TZ), None, 0.0),
            ]

            # Coalescing upsert: incoming None preserves existing non-null; changed value updates; identical is no-op
            ins2, upd2 = sql_mod.upsert_datapoints(
                conn,
                table,
                [
                    {"time": datetime(2024, 4, 1, 12, 0, tzinfo=UTC_TZ), "ht": None, "nt": 2.5},
                    {"time": datetime(2024, 4, 1, 21, 45, tzinfo=UTC_TZ), "ht": None, "nt": 0.0},
                    {"time": datetime(2024, 4, 1, 21, 45, tzinfo=UTC_TZ), "ht": 3.0, "nt": None},  # duplicate in batch
                ],
            )
            assert (ins2, upd2) == (0, 2)

            ins3, upd3 = sql_mod.upsert_datapoints(
                conn,
                table,
                [{"time": datetime(2024, 4, 1, 12, 0, tzinfo=UTC_TZ), "ht": 0.0, "nt": 2.5}],
            )
            assert (ins3, upd3) == (0, 0)

            rows_after = conn.execute(sa.select(table).order_by(table.c.time)).all()
            assert rows_after == [
                (datetime(2024, 4, 1, 12, 0, tzinfo=UTC_TZ), 0.0, 2.5),
                (datetime(2024, 4, 1, 21, 45, tzinfo=UTC_TZ), 3.0, 0.0),
            ]
    finally:
        engine.dispose()


def test_sql_incremental_sync_partial_day_gap_and_explicit_range(mock_server: LoopbackServer):
    sa = pytest.importorskip("sqlalchemy")
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-03"}]},
    )
    # First payload has day 1 complete, day 2 missing (gap), day 3 partial (only 14:00 ZRH)
    mock_server.add_rule(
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
                        "value": 3.0,
                        "timestamp": 20240403120000,
                        "date": "2024-04-03",
                        "time": "14:00",
                        "status": "VALID",
                    },
                ]
            },
            "seriesNt": None,
        },
    )

    engine = sa.create_engine("sqlite:///:memory:")
    try:
        with Session("u", "p", base_url=mock_server.base_url) as sess:
            data1 = DataSelection(sess, "456", None, None, None, limit=4)
            assert sql_mod.export_to_engine(engine, sess, Installation("456"), data1, create_table=True) == (2, 0)

            # Second run must re-fetch because day 2 is missing and day 3 is incomplete (< 23:45 ZRH)
            mock_server.add_rule(
                "GET",
                "/api/portal-services/consumption-view/v1/consumption-data",
                once=True,
                json_data={
                    "seriesHt": {
                        "values": [
                            {
                                "value": 2.0,
                                "timestamp": 20240402214500,
                                "date": "2024-04-02",
                                "time": "23:45",
                                "status": "VALID",
                            },
                            {
                                "value": 3.5,
                                "timestamp": 20240403214500,
                                "date": "2024-04-03",
                                "time": "23:45",
                                "status": "VALID",
                            },
                        ]
                    },
                    "seriesNt": None,
                },
            )
            data2 = DataSelection(sess, "456", None, None, None, limit=4)
            assert sql_mod.export_to_engine(engine, sess, Installation("456"), data2) == (2, 0)

            # Third run with everything complete must make 0 API consumption requests
            before = len(mock_server.requests)
            data3 = DataSelection(sess, "456", None, None, None, limit=4)
            assert sql_mod.export_to_engine(engine, sess, Installation("456"), data3) == (0, 0)
            assert _consumption_request_count(mock_server, before) == 0

            # Explicit --from/--to forces re-fetch and updates existing row
            mock_server.add_rule(
                "GET",
                "/api/portal-services/consumption-view/v1/consumption-data",
                once=True,
                json_data={
                    "seriesHt": {
                        "values": [
                            {
                                "value": 9.0,
                                "timestamp": 20240401214500,
                                "date": "2024-04-01",
                                "time": "23:45",
                                "status": "VALID",
                            },
                        ]
                    },
                    "seriesNt": None,
                },
            )
            data4 = DataSelection(sess, "456", None, "2024-04-01", "2024-04-01", limit=4)
            assert sql_mod.export_to_engine(engine, sess, Installation("456"), data4) == (0, 1)

        table = sql_mod.build_energy_table("ekz_energy")
        with engine.connect() as conn:
            rows = conn.execute(sa.select(table).order_by(table.c.time)).all()
            assert rows == [
                (datetime(2024, 4, 1, 21, 45, tzinfo=UTC_TZ), 9.0, None),
                (datetime(2024, 4, 2, 21, 45, tzinfo=UTC_TZ), 2.0, None),
                (datetime(2024, 4, 3, 12, 0, tzinfo=UTC_TZ), 3.0, None),
                (datetime(2024, 4, 3, 21, 45, tzinfo=UTC_TZ), 3.5, None),
            ]
    finally:
        engine.dispose()


def test_sql_export_dst_spring_and_autumn_across_timezones(
    mock_server: LoopbackServer,
    monkeypatch: pytest.MonkeyPatch,
):
    sa = pytest.importorskip("sqlalchemy")
    spring_payload = _build_synthetic_day_payload(datetime(2026, 3, 28, 23, 0, tzinfo=UTC_TZ), 92)
    autumn_payload = _build_synthetic_day_payload(datetime(2026, 10, 24, 22, 0, tzinfo=UTC_TZ), 100)

    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2026-03-29", "bis": "2026-10-25"}]},
    )

    try:
        for tz in ("UTC", "Europe/Zurich", "America/New_York"):
            monkeypatch.setenv("TZ", tz)
            time.tzset()

            for day, payload, expected_count in (
                ("2026-03-29", spring_payload, 92),
                ("2026-10-25", autumn_payload, 100),
            ):
                mock_server.add_rule(
                    "GET",
                    "/api/portal-services/consumption-view/v1/consumption-data",
                    once=True,
                    json_data=payload,
                )
                engine = sa.create_engine("sqlite:///:memory:")
                try:
                    with Session("u", "p", base_url=mock_server.base_url) as sess:
                        data = DataSelection(sess, "456", None, day, day, limit=4)
                        ins, upd = sql_mod.export_to_engine(engine, sess, Installation("456"), data, create_table=True)
                        assert (ins, upd) == (expected_count, 0)

                    table = sql_mod.build_energy_table("ekz_energy")
                    with engine.connect() as conn:
                        rows = conn.execute(sa.select(table).order_by(table.c.time)).all()
                    expected_ts = [parse_api_timestamp(v["timestamp"]) for v in payload["seriesNt"]["values"]]
                    assert [r[0] for r in rows] == expected_ts
                    assert all(r[0].tzinfo == UTC_TZ for r in rows)
                finally:
                    engine.dispose()
    finally:
        monkeypatch.undo()
        time.tzset()


def test_sql_cli_file_sqlite_envvar_and_custom_columns(patched_session: LoopbackServer, tmp_path: Path):
    sa = pytest.importorskip("sqlalchemy")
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
                        "value": 4.2,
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

    db_file = tmp_path / "ekz.db"
    url = f"sqlite:///{db_file}"
    runner = CliRunner()

    # First run with --create-table, custom table and column names, and EKZEXPORT_SQL_URL env var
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
            "sql",
            "-t",
            "meter_readings",
            "--time-col",
            "ts_utc",
            "--ht-col",
            "high_kwh",
            "--nt-col",
            "low_kwh",
            "--create-table",
        ],
        env={"EKZEXPORT_SQL_URL": url},
    )
    assert res1.exit_code == 0, res1.output
    assert "Created table meter_readings" in res1.output
    assert "Retrieved: 2024-04-01 - 2024-04-07" in res1.output

    # Second run without --create-table succeeds and skips fetching
    before = len(patched_session.requests)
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
            "sql",
            "-u",
            url,
            "-t",
            "meter_readings",
            "--time-col",
            "ts_utc",
            "--ht-col",
            "high_kwh",
            "--nt-col",
            "low_kwh",
        ],
    )
    assert res2.exit_code == 0, res2.output
    assert "No new valid datapoints found" in res2.output
    assert _consumption_request_count(patched_session, before) == 0

    engine = sa.create_engine(url)
    try:
        table = sql_mod.build_energy_table(
            "meter_readings",
            time_col="ts_utc",
            ht_col="high_kwh",
            nt_col="low_kwh",
        )
        with engine.connect() as conn:
            rows = conn.execute(sa.select(table)).all()
            assert rows == [(datetime(2024, 4, 1, 21, 45, tzinfo=UTC_TZ), 4.2, None)]
    finally:
        engine.dispose()

    # Smoke test sqlite:///:memory: via CLI
    res_mem = runner.invoke(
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
            "sql",
            "-u",
            "sqlite:///:memory:",
            "--create-table",
        ],
    )
    assert res_mem.exit_code == 0, res_mem.output
    assert "Created table ekz_energy" in res_mem.output
