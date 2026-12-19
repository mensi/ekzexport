import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from ekzexport import cli as cli_mod
from ekzexport.exporters.csv import HEADER, SEP, Datapoint, merge_datapoints, read_csv, write_csv
from ekzexport.session import Session
from ekzexport.timeutil import UTC_TZ, ZRH_TZ, parse_api_timestamp
from tests.conftest import LoopbackServer


def _dp(dt_str: str, ht: float | None, nt: float | None, *, fold: int = 0) -> Datapoint:
    dt = datetime.strptime(dt_str, "%d.%m.%Y %H:%M").replace(tzinfo=ZRH_TZ, fold=fold)
    return {"time": dt, "ht": ht, "nt": nt}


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
        # Alternate HT/NT availability synthetically while keeping Sunday-style NT valid
        nt_values.append({"value": val, "timestamp": ts, "date": date_str, "time": time_str, "status": "VALID"})
        ht_values.append({"value": 0.0, "timestamp": ts, "date": date_str, "time": time_str, "status": "NOT_AVAILABLE"})
    return {"seriesHt": {"values": ht_values}, "seriesNt": {"values": nt_values}}


def test_read_csv_missing_file(tmp_path: Path):
    assert read_csv(str(tmp_path / "does_not_exist.csv")) == []


def test_read_csv_invalid_headers(tmp_path: Path):
    bad_sep = tmp_path / "bad_sep.csv"
    bad_sep.write_text("sep=,\n", encoding="utf-8")
    with pytest.raises(Exception, match="Expected CSV file to start with"):
        read_csv(str(bad_sep))

    bad_header = tmp_path / "bad_header.csv"
    bad_header.write_text(f"{SEP}\nWrong;Header\n", encoding="utf-8")
    with pytest.raises(Exception, match="Expected CSV file to have a header"):
        read_csv(str(bad_header))


def test_write_and_read_csv_preserves_zero_and_none(tmp_path: Path):
    path = tmp_path / "out.csv"
    data = [
        _dp("01.04.2024 00:00", 0.0, 1.5),
        _dp("01.04.2024 00:15", None, 0.0),
        _dp("01.04.2024 00:30", 2.25, None),
    ]
    write_csv(str(path), data)

    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines == [
        SEP,
        HEADER,
        "01.04.2024 00:00;0.0;1.5",
        "01.04.2024 00:15;;0.0",
        "01.04.2024 00:30;2.25;",
    ]
    assert read_csv(str(path)) == data


def test_merge_datapoints_before_overlap_after_and_dst_fold():
    existing = [
        _dp("02.04.2024 00:00", 1.0, 2.0),
        _dp("04.04.2024 00:00", 3.0, 4.0),
    ]
    new = [
        _dp("01.04.2024 00:00", 0.5, 0.6),  # before existing
        _dp("02.04.2024 00:00", 1.1, 2.1),  # overwrites existing
        _dp("05.04.2024 00:00", 5.0, 6.0),  # after existing
    ]

    merged = merge_datapoints(existing, new)
    assert merged == [
        _dp("01.04.2024 00:00", 0.5, 0.6),
        _dp("02.04.2024 00:00", 1.1, 2.1),
        _dp("04.04.2024 00:00", 3.0, 4.0),  # must not be dropped!
        _dp("05.04.2024 00:00", 5.0, 6.0),
    ]

    # DST fall-back hour repeats 02:00 local time; both fold=0 and fold=1 must survive
    dst_existing = [_dp("29.10.2023 02:00", 1.0, None, fold=0)]
    dst_new = [_dp("29.10.2023 02:00", 2.0, None, fold=1)]
    dst_merged = merge_datapoints(dst_existing, dst_new)
    assert len(dst_merged) == 2
    assert [dp["ht"] for dp in dst_merged] == [1.0, 2.0]


def test_csv_cli_export_and_incremental_skip(
    mock_server: LoopbackServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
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
    ht_values = [
        {
            "value": 0.0 if day == 1 else float(day),
            "timestamp": 20240407214500 if day == 7 else int(f"2024040{day}120000"),
            "date": f"2024-04-0{day}",
            "time": "23:45" if day == 7 else "14:00",
            "status": "VALID",
        }
        for day in range(1, 8)
    ]
    ht_values.append(
        {
            "value": 9.9,
            "timestamp": 20240401121500,
            "date": "2024-04-01",
            "time": "12:15",
            "status": "ESTIMATED",
        }
    )
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        query={
            "installationId": ["456"],
            "from": ["2024-04-01"],
            "to": ["2024-04-07"],
            "type": ["PK_VERB_15MIN"],
        },
        json_data={"seriesHt": {"values": ht_values}, "seriesNt": None},
    )

    csv_file = tmp_path / "energy.csv"
    runner = CliRunner()
    result = runner.invoke(
        cli_mod.cli,
        ["--user", "u", "--password", "p", "installation", "456", "data", "export", "csv", "-f", str(csv_file)],
    )
    assert result.exit_code == 0, result.output
    assert "Retrieved: 2024-04-01 - 2024-04-07" in result.output

    # 2024-04-01 12:00:00 UTC is 14:00 in Europe/Zurich (CEST), independent of host timezone
    content = csv_file.read_text(encoding="utf-8").splitlines()
    assert len(content) == 9  # SEP + HEADER + 7 VALID days (ESTIMATED excluded)
    assert content[:3] == [SEP, HEADER, "01.04.2024 14:00;0.0;"]

    # Running a second time for the exact same week should skip fetching
    req_count_before = len(mock_server.requests)
    result2 = runner.invoke(
        cli_mod.cli,
        ["--user", "u", "--password", "p", "installation", "456", "data", "export", "csv", "-f", str(csv_file)],
    )
    assert result2.exit_code == 0, result2.output
    assert "No new valid datapoints found" in result2.output
    assert (
        sum(
            1
            for r in mock_server.requests[req_count_before:]
            if r.path == "/api/portal-services/consumption-view/v1/consumption-data"
        )
        == 0
    )


def test_csv_export_dst_spring_forward(
    mock_server: LoopbackServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )
    # 2026-03-29 in Europe/Zurich starts at 2026-03-28 23:00 UTC and has 92 15-min intervals (23 hours)
    payload = _build_synthetic_day_payload(datetime(2026, 3, 28, 23, 0, tzinfo=UTC_TZ), 92)
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2026-03-29", "bis": "2026-03-29"}]},
    )
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data=payload,
    )

    csv_file = tmp_path / "spring.csv"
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
            "--from",
            "2026-03-29",
            "--to",
            "2026-03-29",
            "export",
            "csv",
            "-f",
            str(csv_file),
        ],
    )
    assert result.exit_code == 0, result.output

    rows = csv_file.read_text(encoding="utf-8").splitlines()[2:]
    assert len(rows) == 92
    times = [r.split(";")[0] for r in rows]
    assert times[0] == "29.03.2026 00:00"
    assert times[7] == "29.03.2026 01:45"
    assert times[8] == "29.03.2026 03:00"
    assert times[-1] == "29.03.2026 23:45"
    assert not any(" 02:" in t for t in times)

    roundtrip = read_csv(str(csv_file))
    expected_timestamps = [parse_api_timestamp(v["timestamp"]).timestamp() for v in payload["seriesNt"]["values"]]
    assert [dp["time"].timestamp() for dp in roundtrip] == expected_timestamps


def test_csv_export_dst_autumn_fallback_and_merge(
    mock_server: LoopbackServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )
    # 2026-10-25 in Europe/Zurich starts at 2026-10-24 22:00 UTC and has 100 15-min intervals (25 hours)
    payload = _build_synthetic_day_payload(datetime(2026, 10, 24, 22, 0, tzinfo=UTC_TZ), 100)
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2026-10-25", "bis": "2026-10-25"}]},
    )
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data=payload,
    )

    csv_file = tmp_path / "autumn.csv"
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
            "--from",
            "2026-10-25",
            "--to",
            "2026-10-25",
            "export",
            "csv",
            "-f",
            str(csv_file),
        ],
    )
    assert result.exit_code == 0, result.output

    rows = csv_file.read_text(encoding="utf-8").splitlines()[2:]
    assert len(rows) == 100
    # Intervals 8..11 are first 02:00..02:45 (CEST); intervals 12..15 are second 02:00..02:45 (CET)
    assert rows[8] == "25.10.2026 02:00;;0.18"
    assert rows[11] == "25.10.2026 02:45;;0.21"
    assert rows[12] == "25.10.2026 02:00;;0.22"
    assert rows[15] == "25.10.2026 02:45;;0.25"
    assert rows[16] == "25.10.2026 03:00;;0.26"

    existing = read_csv(str(csv_file))
    expected_timestamps = [parse_api_timestamp(v["timestamp"]).timestamp() for v in payload["seriesNt"]["values"]]
    assert [dp["time"].timestamp() for dp in existing] == expected_timestamps
    assert (existing[8]["time"].fold, existing[12]["time"].fold) == (0, 1)

    # Re-merging fresh API datapoints with read_csv output preserves all 100 points without duplicates
    fresh: list[Datapoint] = [
        {"time": parse_api_timestamp(v["timestamp"]), "ht": None, "nt": float(v["value"])}
        for v in payload["seriesNt"]["values"]
    ]
    merged = merge_datapoints(existing, fresh)
    assert len(merged) == 100
    assert [dp["nt"] for dp in merged] == [float(v["value"]) for v in payload["seriesNt"]["values"]]


def test_csv_export_independent_of_host_timezone(
    mock_server: LoopbackServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )
    payload = _build_synthetic_day_payload(datetime(2026, 10, 24, 22, 0, tzinfo=UTC_TZ), 100)
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2026-10-25", "bis": "2026-10-25"}]},
    )
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data=payload,
    )

    outputs: list[str] = []
    try:
        for tz in ("UTC", "Europe/Zurich", "America/New_York"):
            monkeypatch.setenv("TZ", tz)
            time.tzset()
            out_file = tmp_path / f"out_{tz.replace('/', '_')}.csv"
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
                    "--from",
                    "2026-10-25",
                    "--to",
                    "2026-10-25",
                    "export",
                    "csv",
                    "-f",
                    str(out_file),
                ],
            )
            assert res.exit_code == 0, res.output
            outputs.append(out_file.read_text(encoding="utf-8"))
    finally:
        monkeypatch.undo()
        time.tzset()

    assert outputs[0] == outputs[1] == outputs[2]


def test_csv_partial_latest_day_refetched_and_explicit_range_coalesces(
    mock_server: LoopbackServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-01"}]},
    )

    csv_file = tmp_path / "partial.csv"
    write_csv(
        str(csv_file),
        [
            _dp("01.04.2024 14:00", 1.0, 2.0),  # before 23:45 ZRH -> latest day incomplete
        ],
    )

    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        once=True,
        json_data={
            "seriesHt": {
                "values": [
                    {
                        "value": 1.5,
                        "timestamp": 20240401120000,
                        "date": "2024-04-01",
                        "time": "14:00",
                        "status": "VALID",
                    },
                    {
                        "value": 3.0,
                        "timestamp": 20240401214500,
                        "date": "2024-04-01",
                        "time": "23:45",
                        "status": "VALID",
                    },
                ]
            },
            "seriesNt": None,  # NT is None -> must preserve existing 2.0 at 14:00!
        },
    )

    runner = CliRunner()
    res1 = runner.invoke(
        cli_mod.cli,
        ["--user", "u", "--password", "p", "installation", "456", "data", "export", "csv", "-f", str(csv_file)],
    )
    assert res1.exit_code == 0, res1.output
    assert "Retrieved: 2024-04-01 - 2024-04-07" in res1.output
    assert read_csv(str(csv_file)) == [
        _dp("01.04.2024 14:00", 1.5, 2.0),
        _dp("01.04.2024 23:45", 3.0, None),
    ]

    # Explicit --from/--to forces re-fetch even though day 1 now ends at 23:45
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        once=True,
        json_data={
            "seriesHt": None,
            "seriesNt": {
                "values": [
                    {
                        "value": 4.0,
                        "timestamp": 20240401214500,
                        "date": "2024-04-01",
                        "time": "23:45",
                        "status": "VALID",
                    },
                ]
            },
        },
    )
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
            "--from",
            "2024-04-01",
            "--to",
            "2024-04-01",
            "export",
            "csv",
            "-f",
            str(csv_file),
        ],
    )
    assert res2.exit_code == 0, res2.output
    assert read_csv(str(csv_file)) == [
        _dp("01.04.2024 14:00", 1.5, 2.0),
        _dp("01.04.2024 23:45", 3.0, 4.0),
    ]
