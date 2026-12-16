import datetime

from ekzexport.timeutil import (
    ZRH_TZ,
    convert_zrh_datetime_sequence,
    format_api_date,
    parse_api_timestamp,
    parse_zrh_datetime,
    parse_zrh_day,
)


def test_parse_zrh_day_formats():
    assert parse_zrh_day("2024-04-01") == datetime.date(2024, 4, 1)
    assert parse_zrh_day("01.04.2024") == datetime.date(2024, 4, 1)


def test_parse_zrh_datetime():
    dt = parse_zrh_datetime("01.04.2024 14:30")
    assert dt == datetime.datetime(2024, 4, 1, 14, 30, tzinfo=ZRH_TZ)


def test_format_api_date():
    assert format_api_date(datetime.date(2024, 4, 1)) == "2024-04-01"


def test_parse_api_timestamp_characterization():
    # Characterization test: parse_api_timestamp currently returns a naive datetime
    # pending verification against live EKZ API responses around DST transitions.
    dt = parse_api_timestamp(20240401123000)
    assert dt == datetime.datetime(2024, 4, 1, 12, 30, 0)
    assert dt.tzinfo is None


def test_convert_zrh_datetime_sequence():
    times = [
        "29.10.2023 01:59",
        "29.10.2023 02:00",
        "29.10.2023 02:01",
        "29.10.2023 02:00",
        "29.10.2023 02:01",
        "29.10.2023 03:00",
    ]
    output = convert_zrh_datetime_sequence(times, lambda x: x, lambda dt, x: dt.timestamp())
    assert list(output) == [
        1698537540.0,
        1698537600.0,  # + 60
        1698537660.0,  # + 60
        1698541200.0,  # + 59*60
        1698541260.0,  # + 60
        1698544800.0,  # + 59*60
    ]


def test_convert_zrh_datetime_sequence_normal_day():
    times = ["01.04.2024 00:00", "01.04.2024 00:15", "01.04.2024 00:30"]
    dts = list(convert_zrh_datetime_sequence(times, lambda x: x, lambda dt, _: dt))
    assert [dt.fold for dt in dts] == [0, 0, 0]
    assert [dt.minute for dt in dts] == [0, 15, 30]
