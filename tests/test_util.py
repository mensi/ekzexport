import datetime
from unittest.mock import MagicMock

from ekzexport.timeutil import format_api_date, parse_zrh_day
from ekzexport.util import DataSelection, DayRange, DayRangeSet, normalize_ranges


def _r(r: str) -> DayRange:
    """Test helper to create range from 'YYYY-MM-DD YYYY-MM-DD' strings."""
    start, end = r.split(" ")
    return DayRange(parse_zrh_day(start), parse_zrh_day(end))


def test_dayrange_disjoint_aligned():
    range1 = _r("2000-01-03 2000-01-09")
    range2 = _r("2000-01-17 2000-01-23")

    both = DayRangeSet([range1, range2])
    assert list(both.get_covering_weeks()) == [range1, range2]

    # The order should not matter
    both = DayRangeSet([range2, range1])
    assert list(both.get_covering_weeks()) == [range1, range2]


def test_dayrange_disjoint_unaligned():
    range1 = _r("2000-01-04 2000-01-09")
    range2 = _r("2000-01-17 2000-01-22")
    expected_range1 = _r("2000-01-03 2000-01-09")
    expected_range2 = _r("2000-01-17 2000-01-23")

    both = DayRangeSet([range1, range2])
    assert list(both.get_covering_weeks()) == [expected_range1, expected_range2]

    # The order should not matter
    both = DayRangeSet([range2, range1])
    assert list(both.get_covering_weeks()) == [expected_range1, expected_range2]


def test_dayrange_consecutive():
    range1 = _r("2000-01-03 2000-01-09")
    range2 = _r("2000-01-10 2000-01-16")

    both = DayRangeSet([range1, range2])
    assert list(both.get_covering_weeks()) == [range1, range2]

    # The order should not matter
    both = DayRangeSet([range2, range1])
    assert list(both.get_covering_weeks()) == [range1, range2]


def test_dayrange_consecutive_single_week():
    range1 = _r("2000-01-03 2000-01-05")
    range2 = _r("2000-01-06 2000-01-09")
    expected_range = _r("2000-01-03 2000-01-09")

    both = DayRangeSet([range1, range2])
    assert list(both.get_covering_weeks()) == [expected_range]

    # The order should not matter
    both = DayRangeSet([range2, range1])
    assert list(both.get_covering_weeks()) == [expected_range]


def test_dayrange_overlapping():
    range1 = _r("2000-01-04 2000-01-08")
    range2 = _r("2000-01-07 2000-01-14")
    expected_range1 = _r("2000-01-03 2000-01-09")
    expected_range2 = _r("2000-01-10 2000-01-16")

    both = DayRangeSet([range1, range2])
    assert list(both.get_covering_weeks()) == [expected_range1, expected_range2]

    # The order should not matter
    both = DayRangeSet([range2, range1])
    assert list(both.get_covering_weeks()) == [expected_range1, expected_range2]


def test_dayrange_covering():
    range1 = _r("2000-01-04 2000-01-08")
    range2 = _r("2000-01-05 2000-01-06")
    expected_range1 = _r("2000-01-03 2000-01-09")

    both = DayRangeSet([range1, range2])
    assert list(both.get_covering_weeks()) == [expected_range1]

    # The order should not matter
    both = DayRangeSet([range2, range1])
    assert list(both.get_covering_weeks()) == [expected_range1]


def test_dayrange_intersection_disjoint():
    range1 = _r("2000-01-01 2000-01-05")
    range2 = _r("2000-01-06 2000-01-10")

    intersection = DayRangeSet([range1]).intersect(DayRangeSet([range2]))
    assert len(intersection.ranges) == 0

    intersection = DayRangeSet([range2]).intersect(DayRangeSet([range1]))
    assert len(intersection.ranges) == 0


def test_dayrange_intersection_covering():
    range1 = _r("2000-01-01 2000-01-05")
    range2 = _r("2000-01-06 2000-01-10")

    range3 = _r("2000-01-01 2000-01-10")
    range4 = _r("2000-01-11 2000-01-20")

    expected_range = _r("2000-01-01 2000-01-10")

    intersection = DayRangeSet([range1, range2]).intersect(DayRangeSet([range3]))
    assert intersection.ranges == [expected_range]

    # The order shouldn't matter
    intersection = DayRangeSet([range3]).intersect(DayRangeSet([range1, range2]))
    assert intersection.ranges == [expected_range]

    # A random extra range shouldn't matter either
    intersection = DayRangeSet([range4, range3]).intersect(DayRangeSet([range1, range2]))
    assert intersection.ranges == [expected_range]


def test_dayrange_intersection_overlap_single_day():
    range1 = _r("2000-01-01 2000-01-05")
    range2 = _r("2000-01-05 2000-01-10")

    intersection = DayRangeSet([range1]).intersect(DayRangeSet([range2]))
    assert intersection.ranges == [_r("2000-01-05 2000-01-05")]


def test_dayrange_intersection_overlap():
    range1 = _r("2000-01-01 2000-01-05")
    range2 = _r("2000-01-06 2000-01-10")
    range3 = _r("2000-01-03 2000-01-08")

    intersection = DayRangeSet([range1, range2]).intersect(DayRangeSet([range3]))
    assert intersection.ranges == [range3]


def test_dayrange_subtraction_complete_cover():
    range1 = _r("2000-01-01 2000-01-03")
    range2 = _r("2000-01-07 2000-01-10")
    range3 = _r("2000-01-01 2000-01-10")

    remainder = DayRangeSet([range1, range2]).subtract(DayRangeSet([range3]))
    assert not remainder.ranges


def test_dayrange_subtraction_disjoint():
    range1 = _r("2000-01-05 2000-01-05")
    range2 = _r("2000-01-07 2000-01-10")

    pre_range = _r("2000-01-01 2000-01-04")
    mid_range = _r("2000-01-06 2000-01-06")
    post_range = _r("2000-01-11 2000-01-12")

    assert DayRangeSet([range1, range2]).subtract(DayRangeSet([pre_range])).ranges == [range1, range2]
    assert DayRangeSet([range1, range2]).subtract(DayRangeSet([mid_range])).ranges == [range1, range2]
    assert DayRangeSet([range1, range2]).subtract(DayRangeSet([post_range])).ranges == [range1, range2]

    assert DayRangeSet([range1, range2]).subtract(DayRangeSet([pre_range, mid_range, post_range])).ranges == [
        range1,
        range2,
    ]


def test_dayrange_subtraction_overlap():
    range1 = _r("2000-01-01 2000-01-06")
    range2 = _r("2000-01-07 2000-01-10")
    range3 = _r("2000-01-05 2000-01-08")

    expected_range1 = _r("2000-01-01 2000-01-04")
    expected_range2 = _r("2000-01-09 2000-01-10")

    remainder = DayRangeSet([range1, range2]).subtract(DayRangeSet([range3]))
    assert remainder.ranges == [expected_range1, expected_range2]


def test_large_intersection():
    range1 = _r("2000-01-01 2020-01-10")
    range2 = _r("1990-01-01 1995-01-01")
    range3 = _r("2020-01-01 2020-01-10")

    intersection = DayRangeSet([range1, range2]).intersect(DayRangeSet([range3]))
    assert intersection.ranges == [range3]
    assert list(intersection.get_covering_weeks()) == [_r("2019-12-30 2020-01-05"), _r("2020-01-06 2020-01-12")]


def test_normalize_ranges_preserves_contained_range_end():
    outer = _r("2000-01-04 2000-01-08")
    inner = _r("2000-01-05 2000-01-06")
    assert normalize_ranges([outer, inner]) == [outer]
    assert DayRangeSet([inner, outer]).ranges == [outer]


def test_dayrange_append_consecutive_and_eq():
    r = _r("2024-01-01 2024-01-03")
    assert r.append_consecutive(datetime.date(2024, 1, 2)) is True
    assert r == _r("2024-01-01 2024-01-03")
    assert r.append_consecutive(datetime.date(2024, 1, 4)) is True
    assert r == _r("2024-01-01 2024-01-04")
    assert r.append_consecutive(datetime.date(2024, 1, 6)) is False
    assert (r == "not-a-range") is False


def test_dayrangeset_properties_and_get_days():
    empty = DayRangeSet([])
    assert empty.empty is True
    assert empty.start is None
    assert empty.end is None
    assert list(empty.get_days()) == []

    rs = DayRangeSet([_r("2024-01-01 2024-01-02"), _r("2024-01-05 2024-01-06")])
    assert rs.empty is False
    assert rs.start == datetime.date(2024, 1, 1)
    assert rs.end == datetime.date(2024, 1, 6)
    assert list(rs.get_days()) == [
        datetime.date(2024, 1, 1),
        datetime.date(2024, 1, 2),
        datetime.date(2024, 1, 5),
        datetime.date(2024, 1, 6),
    ]


def test_data_selection_auto_type_and_explicit_range():
    mock_session = MagicMock()
    mock_session.get_installation_data.return_value = {
        "status": [
            {"property": "VERB_TAG_EDM", "ab": "2023-01-01", "bis": "2024-01-01"},
            {"property": "VERB_15MIN", "ab": "2024-01-01", "bis": "2024-02-01"},
        ]
    }

    ds = DataSelection(mock_session, "456", None, None, None, limit=2)
    assert ds.data_type == "PK_VERB_15MIN"
    assert ds.property_key == "VERB_15MIN"
    assert ds.earliest_day == "2024-01-01"
    assert ds.latest_day == "2024-02-01"
    assert ds.date_to == "2024-02-01"
    assert ds.date_from == "2024-01-25"
    assert ds.explicit_daterange is False
    assert len(list(ds.requested_weeks())) == 2

    explicit = DataSelection(mock_session, "456", "PK_VERB_TAG_EDM", "2024-01-01", "2024-01-05", limit=4)
    assert explicit.explicit_daterange is True
    assert list(explicit.requested_weeks()) == [_r("2024-01-01 2024-01-05")]


def test_data_selection_fallback_type_and_recent_rounding():
    mock_session = MagicMock()
    yesterday = format_api_date(datetime.date.today() - datetime.timedelta(days=1))
    today = format_api_date(datetime.date.today())
    mock_session.get_installation_data.return_value = {
        "status": [{"property": "VERB_TAG_EDM", "ab": "2023-01-01", "bis": yesterday}]
    }

    ds = DataSelection(mock_session, "456", None, None, None, limit=4)
    assert ds.data_type == "PK_VERB_TAG_EDM"
    assert ds.date_to == today
