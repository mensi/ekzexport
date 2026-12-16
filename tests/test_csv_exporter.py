from datetime import datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from ekzexport import cli as cli_mod
from ekzexport.exporters.csv import HEADER, SEP, Datapoint, merge_datapoints, read_csv, write_csv
from ekzexport.session import Session
from ekzexport.timeutil import ZRH_TZ, parse_api_timestamp
from tests.conftest import LoopbackServer


def _dp(dt_str: str, ht: float | None, nt: float | None, *, fold: int = 0) -> Datapoint:
    dt = datetime.strptime(dt_str, "%d.%m.%Y %H:%M").replace(tzinfo=ZRH_TZ, fold=fold)
    return {"time": dt, "ht": ht, "nt": nt}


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
            "timestamp": int(f"2024040{day}120000"),
            "date": f"2024-04-0{day}",
            "time": "12:00",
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

    expected_first_time = parse_api_timestamp(20240401120000).astimezone(ZRH_TZ).strftime("%d.%m.%Y %H:%M")
    content = csv_file.read_text(encoding="utf-8").splitlines()
    assert len(content) == 9  # SEP + HEADER + 7 VALID days (ESTIMATED excluded)
    assert content[:3] == [SEP, HEADER, f"{expected_first_time};0.0;"]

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
