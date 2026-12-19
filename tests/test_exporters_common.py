import datetime

from ekzexport.apitypes import ConsumptionData, Value
from ekzexport.exporters.common import (
    Datapoint,
    compute_missing_ranges,
    extract_valid_datapoints,
    merge_datapoint,
    merge_datapoints,
    select_weeks_to_fetch,
)
from ekzexport.timeutil import UTC_TZ, ZRH_TZ, parse_api_timestamp
from ekzexport.util import DayRange, DayRangeSet


def _consumption(ht: list[Value] | None, nt: list[Value] | None) -> ConsumptionData:
    return {
        "series": None,
        "seriesHt": None
        if ht is None
        else {
            "level": "",
            "energyType": None,
            "sourceType": None,
            "tariffType": "HT",
            "ab": "",
            "bis": "",
            "values": ht,
        },
        "seriesNetz": None,
        "seriesNetzHt": None,
        "seriesNetzNt": None,
        "seriesNt": None
        if nt is None
        else {
            "level": "",
            "energyType": None,
            "sourceType": None,
            "tariffType": "NT",
            "ab": "",
            "bis": "",
            "values": nt,
        },
    }


def _dp(dt: datetime.datetime, ht: float | None, nt: float | None) -> Datapoint:
    return {"time": dt, "ht": ht, "nt": nt}


def test_extract_valid_datapoints_combines_filters_and_sorts():
    consumption = _consumption(
        ht=[
            {"value": 0.0, "timestamp": 20240401121500, "date": "2024-04-01", "time": "14:15", "status": "VALID"},
            {"value": 9.9, "timestamp": 20240401123000, "date": "2024-04-01", "time": "14:30", "status": "ESTIMATED"},
            {"value": 1.5, "timestamp": 20240401120000, "date": "2024-04-01", "time": "14:00", "status": "VALID"},
        ],
        nt=[
            {"value": 2.5, "timestamp": 20240401120000, "date": "2024-04-01", "time": "14:00", "status": "VALID"},
            {"value": 0.0, "timestamp": 20240401123000, "date": "2024-04-01", "time": "14:30", "status": "VALID"},
            {
                "value": 7.7,
                "timestamp": 20240401124500,
                "date": "2024-04-01",
                "time": "14:45",
                "status": "NOT_AVAILABLE",
            },
        ],
    )

    result = extract_valid_datapoints(consumption)
    assert result == [
        _dp(parse_api_timestamp(20240401120000), 1.5, 2.5),
        _dp(parse_api_timestamp(20240401121500), 0.0, None),
        _dp(parse_api_timestamp(20240401123000), None, 0.0),
    ]

    assert extract_valid_datapoints(_consumption(None, None)) == []


def test_extract_valid_datapoints_dst_autumn_fallback():
    # 2026-10-25 00:00 UTC (02:00 CEST) and 01:00 UTC (02:00 CET) must stay distinct
    consumption = _consumption(
        ht=[
            {"value": 1.0, "timestamp": 20261025000000, "date": "2026-10-25", "time": "02:00", "status": "VALID"},
            {"value": 2.0, "timestamp": 20261025010000, "date": "2026-10-25", "time": "02:00", "status": "VALID"},
        ],
        nt=None,
    )
    result = extract_valid_datapoints(consumption)
    assert len(result) == 2
    assert [r["ht"] for r in result] == [1.0, 2.0]
    assert result[0]["time"].astimezone(ZRH_TZ).fold == 0
    assert result[1]["time"].astimezone(ZRH_TZ).fold == 1


def test_merge_datapoint_and_merge_datapoints_coalesce():
    ts = datetime.datetime(2024, 4, 1, 12, 0, tzinfo=UTC_TZ)
    assert merge_datapoint(_dp(ts, 1.0, 2.0), _dp(ts, None, 3.0)) == _dp(ts, 1.0, 3.0)
    assert merge_datapoint(_dp(ts, 1.0, 2.0), _dp(ts, 4.0, None)) == _dp(ts, 4.0, 2.0)
    assert merge_datapoint(_dp(ts, 1.0, 2.0), _dp(ts, 0.0, 0.0)) == _dp(ts, 0.0, 0.0)

    ts0 = datetime.datetime(2026, 10, 25, 2, 0, tzinfo=ZRH_TZ, fold=0)
    ts1 = datetime.datetime(2026, 10, 25, 2, 0, tzinfo=ZRH_TZ, fold=1)
    merged = merge_datapoints(
        [_dp(ts, 1.0, 2.0), _dp(ts0, 5.0, None)],
        [_dp(ts, None, 2.5), _dp(ts1, 6.0, 0.0)],
    )
    assert merged == [
        _dp(ts, 1.0, 2.5),
        _dp(ts0, 5.0, None),
        _dp(ts1, 6.0, 0.0),
    ]


def test_compute_missing_ranges_empty_and_explicit():
    req = DayRangeSet([DayRange(datetime.date(2024, 4, 1), datetime.date(2024, 4, 7))])
    assert compute_missing_ranges(req, [], data_type="PK_VERB_15MIN", explicit_daterange=False).ranges == req.ranges
    full_ts = [datetime.datetime(2024, 4, day, 21, 45, tzinfo=UTC_TZ) for day in range(1, 8)]
    assert compute_missing_ranges(req, full_ts, data_type="PK_VERB_15MIN", explicit_daterange=True).ranges == req.ranges
    assert compute_missing_ranges(DayRangeSet([]), full_ts, data_type="PK_VERB_15MIN", explicit_daterange=False).empty


def test_compute_missing_ranges_incomplete_latest_day_and_gaps():
    req = DayRangeSet([DayRange(datetime.date(2024, 4, 1), datetime.date(2024, 4, 5))])

    # Day 1 complete (23:45 ZRH = 21:45 UTC in CEST), day 2 historical partial, day 3 missing, day 4 partial latest
    partial_latest = [
        datetime.datetime(2024, 4, 1, 21, 45, tzinfo=UTC_TZ),
        datetime.datetime(2024, 4, 2, 10, 0, tzinfo=UTC_TZ),
        datetime.datetime(2024, 4, 4, 21, 30, tzinfo=UTC_TZ),  # 23:30 ZRH -> incomplete!
    ]
    missing = compute_missing_ranges(req, partial_latest, data_type="PK_VERB_15MIN", explicit_daterange=False)
    # Day 2 (historical outage) stays marked present; days 3..5 must be fetched.
    assert missing.ranges == [DayRange(datetime.date(2024, 4, 3), datetime.date(2024, 4, 5))]

    # Once day 4 reaches 23:45 ZRH (21:45 UTC), only day 3 and day 5 are missing.
    complete_latest = [
        datetime.datetime(2024, 4, 1, 21, 45, tzinfo=UTC_TZ),
        datetime.datetime(2024, 4, 2, 10, 0, tzinfo=UTC_TZ),
        datetime.datetime(2024, 4, 4, 21, 45, tzinfo=UTC_TZ),  # 23:45 ZRH -> complete!
    ]
    missing2 = compute_missing_ranges(req, complete_latest, data_type="PK_VERB_15MIN", explicit_daterange=False)
    assert missing2.ranges == [
        DayRange(datetime.date(2024, 4, 3), datetime.date(2024, 4, 3)),
        DayRange(datetime.date(2024, 4, 5), datetime.date(2024, 4, 5)),
    ]

    # For daily data (PK_VERB_TAG_EDM), any reading completes the latest day.
    daily_ts = [datetime.datetime(2024, 4, 1, 22, 0, tzinfo=UTC_TZ)]  # 2024-04-02 00:00 CEST
    daily_missing = compute_missing_ranges(
        DayRangeSet([DayRange(datetime.date(2024, 4, 2), datetime.date(2024, 4, 3))]),
        daily_ts,
        data_type="PK_VERB_TAG_EDM",
        explicit_daterange=False,
    )
    assert daily_missing.ranges == [DayRange(datetime.date(2024, 4, 3), datetime.date(2024, 4, 3))]


def test_compute_missing_ranges_utc_to_zurich_boundary():
    # 2026-03-28 23:00 UTC is 2026-03-29 00:00 CET (local day is March 29, NOT March 28)
    req = DayRangeSet([DayRange(datetime.date(2026, 3, 28), datetime.date(2026, 3, 29))])
    existing = [datetime.datetime(2026, 3, 28, 23, 0, tzinfo=UTC_TZ)]
    missing = compute_missing_ranges(req, existing, data_type="PK_VERB_TAG_EDM", explicit_daterange=False)
    assert missing.ranges == [DayRange(datetime.date(2026, 3, 28), datetime.date(2026, 3, 28))]


def test_select_weeks_to_fetch():
    empty = DayRangeSet([])
    assert select_weeks_to_fetch(empty, limit=4, explicit_daterange=False) == []

    short_range = DayRangeSet([DayRange(datetime.date(2024, 4, 2), datetime.date(2024, 4, 5))])
    assert select_weeks_to_fetch(short_range, limit=0, explicit_daterange=True) == []
    assert select_weeks_to_fetch(short_range, limit=4, explicit_daterange=True) == [
        DayRange(datetime.date(2024, 4, 2), datetime.date(2024, 4, 5))
    ]
    assert select_weeks_to_fetch(short_range, limit=4, explicit_daterange=False) == [
        DayRange(datetime.date(2024, 4, 1), datetime.date(2024, 4, 7))
    ]

    long_range = DayRangeSet([DayRange(datetime.date(2024, 4, 1), datetime.date(2024, 4, 28))])
    assert select_weeks_to_fetch(long_range, limit=2, explicit_daterange=True) == [
        DayRange(datetime.date(2024, 4, 1), datetime.date(2024, 4, 7)),
        DayRange(datetime.date(2024, 4, 8), datetime.date(2024, 4, 14)),
    ]
