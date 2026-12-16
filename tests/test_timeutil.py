import datetime

from ekzexport.timeutil import (
    UTC_TZ,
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


def test_parse_api_timestamp_utc_and_dst():
    dt = parse_api_timestamp(20240401123000)
    assert dt == datetime.datetime(2024, 4, 1, 12, 30, 0, tzinfo=UTC_TZ)
    assert dt.tzinfo == UTC_TZ

    # Spring forward (2026-03-29): 01:45 CET -> 03:00 CEST
    before_spring = parse_api_timestamp(20260329004500).astimezone(ZRH_TZ)
    after_spring = parse_api_timestamp(20260329010000).astimezone(ZRH_TZ)
    assert (before_spring.hour, before_spring.minute) == (1, 45)
    assert (after_spring.hour, after_spring.minute) == (3, 0)

    # Autumn fall-back (2026-10-25): 02:00 CEST (fold=0) -> 02:00 CET (fold=1) -> 03:00 CET
    first_two = parse_api_timestamp(20261025000000).astimezone(ZRH_TZ)
    second_two = parse_api_timestamp(20261025010000).astimezone(ZRH_TZ)
    three = parse_api_timestamp(20261025020000).astimezone(ZRH_TZ)
    assert (first_two.hour, first_two.minute, first_two.fold) == (2, 0, 0)
    assert (second_two.hour, second_two.minute, second_two.fold) == (2, 0, 1)
    assert (three.hour, three.minute, three.fold) == (3, 0, 0)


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
