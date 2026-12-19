from __future__ import annotations

import datetime
import itertools
from collections.abc import Iterable, Iterator
from typing import TypedDict

import click

from ..apitypes import ConsumptionData
from ..session import Session
from ..timeutil import ZRH_TZ, format_api_date, parse_api_timestamp
from ..util import DataSelection, DayRange, DayRangeSet, Installation


class Datapoint(TypedDict):
    time: datetime.datetime
    ht: float | None
    nt: float | None


def merge_datapoint(existing: Datapoint, incoming: Datapoint) -> Datapoint:
    """Coalesce an incoming datapoint into an existing one, preserving non-null values."""
    return {
        "time": incoming["time"],
        "ht": incoming["ht"] if incoming["ht"] is not None else existing["ht"],
        "nt": incoming["nt"] if incoming["nt"] is not None else existing["nt"],
    }


def merge_datapoints(existing: list[Datapoint], new: list[Datapoint]) -> list[Datapoint]:
    """Merge new datapoints into existing ones, coalescing matching timestamps in chronological order."""
    merged: dict[float, Datapoint] = {dp["time"].timestamp(): dp for dp in existing}
    for dp in new:
        key = dp["time"].timestamp()
        if key in merged:
            merged[key] = merge_datapoint(merged[key], dp)
        else:
            merged[key] = dp
    return [merged[ts] for ts in sorted(merged)]


def extract_valid_datapoints(consumption: ConsumptionData) -> list[Datapoint]:
    """Extract VALID HT/NT readings from a ConsumptionData API response, sorted chronologically."""
    datapoints: dict[int, Datapoint] = {}
    if consumption["seriesHt"] is not None:
        for v in consumption["seriesHt"]["values"]:
            if v["status"] == "VALID":
                ts = parse_api_timestamp(v["timestamp"])
                key = int(ts.timestamp())
                dp = datapoints.setdefault(key, {"time": ts, "ht": None, "nt": None})
                dp["ht"] = float(v["value"])
    if consumption["seriesNt"] is not None:
        for v in consumption["seriesNt"]["values"]:
            if v["status"] == "VALID":
                ts = parse_api_timestamp(v["timestamp"])
                key = int(ts.timestamp())
                dp = datapoints.setdefault(key, {"time": ts, "ht": None, "nt": None})
                dp["nt"] = float(v["value"])
    return sorted(datapoints.values(), key=lambda x: x["time"].timestamp())


def compute_missing_ranges(
    requested: DayRangeSet,
    existing_timestamps: Iterable[datetime.datetime],
    *,
    data_type: str,
    explicit_daterange: bool,
) -> DayRangeSet:
    """Compute which requested day ranges still need to be fetched given existing timestamps.

    When explicit_daterange is True, the requested range is returned unchanged so users can force
    re-fetching or backfilling. For PK_VERB_15MIN, the latest stored day is treated as incomplete
    and re-fetched if its latest Europe/Zurich local timestamp is before 23:45.
    """
    if explicit_daterange or requested.empty:
        return requested

    days: set[datetime.date] = set()
    max_zrh_dt: datetime.datetime | None = None
    max_epoch: float | None = None

    for ts in existing_timestamps:
        zrh_dt = ts.astimezone(ZRH_TZ)
        days.add(zrh_dt.date())
        epoch = zrh_dt.timestamp()
        if max_epoch is None or epoch > max_epoch:
            max_epoch = epoch
            max_zrh_dt = zrh_dt

    if max_zrh_dt is None:
        return requested

    present_set = DayRangeSet(DayRange(d, d) for d in sorted(days))
    if data_type == "PK_VERB_15MIN" and (max_zrh_dt.hour, max_zrh_dt.minute) < (23, 45):
        latest_day = max_zrh_dt.date()
        present_set = present_set.subtract(DayRangeSet([DayRange(latest_day, latest_day)]))

    return requested.subtract(present_set)


def select_weeks_to_fetch(
    ranges: DayRangeSet,
    *,
    limit: int,
    explicit_daterange: bool,
) -> list[DayRange]:
    """Select week ranges to fetch from the API, honoring the configured limit."""
    if ranges.empty or limit <= 0:
        return []
    if explicit_daterange and len(ranges.ranges) == 1 and (ranges.ranges[0].end - ranges.ranges[0].start).days <= 7:
        return [ranges.ranges[0]]
    return list(itertools.islice(ranges.get_covering_weeks(), limit))


def iter_consumption_weeks(
    session: Session,
    installation: Installation,
    data: DataSelection,
    weeks: Iterable[DayRange],
) -> Iterator[tuple[DayRange, ConsumptionData]]:
    """Fetch consumption data for each requested week and log progress to stderr."""
    for week in weeks:
        consumption = session.get_consumption_data(
            installation.id,
            data.data_type,
            format_api_date(week.start),
            format_api_date(week.end),
        )
        yield week, consumption
        click.echo(f"Retrieved: {week.start} - {week.end}", err=True)
