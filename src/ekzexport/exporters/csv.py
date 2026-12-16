import itertools
import os.path
from datetime import datetime
from typing import TypedDict

import click

from ..session import Session
from ..timeutil import ZRH_TZ, convert_zrh_datetime_sequence, format_api_date, parse_api_timestamp
from ..util import DataSelection, DayRange, DayRangeSet, Installation, pass_data, pass_installation, pass_session

SEP = "sep=;"
HEADER = "Zeitraum;HT [kWh];NT [kWh]"


class Datapoint(TypedDict):
    time: datetime
    ht: float | None
    nt: float | None


def read_csv(filename: str) -> list[Datapoint]:
    if not os.path.exists(filename):
        return []

    with open(filename, newline="\n") as f:
        if f.readline().strip() != SEP:
            raise Exception(f"Expected CSV file to start with {SEP}")

        if f.readline().strip() != HEADER:
            raise Exception(f'Expected CSV file to have a header like "{HEADER}"')

        return list(
            convert_zrh_datetime_sequence(
                (line.strip().split(";") for line in f),  # Each row is dd.mm.yyyy hh:mm;ht;nt
                lambda x: x[0],
                lambda dt, line_parts: {
                    "time": dt,
                    "ht": float(line_parts[1]) if line_parts[1] else None,
                    "nt": float(line_parts[2]) if line_parts[2] else None,
                },
            )
        )


def write_csv(filename: str, data: list[Datapoint]):
    with open(filename, "w", newline="\n") as f:
        f.write(f"{SEP}\n")
        f.write(f"{HEADER}\n")

        for dp in data:
            time = dp["time"].astimezone(ZRH_TZ).strftime("%d.%m.%Y %H:%M")  # CSV always contains local time.
            ht = str(dp["ht"]) if dp["ht"] is not None else ""
            nt = str(dp["nt"]) if dp["nt"] is not None else ""
            f.write(f"{time};{ht};{nt}\n")


def merge_datapoints(existing: list[Datapoint], new: list[Datapoint]) -> list[Datapoint]:
    """Merge new datapoints into existing ones, overwriting matching timestamps in chronological order."""
    merged: dict[float, Datapoint] = {dp["time"].timestamp(): dp for dp in existing}
    for dp in new:
        merged[dp["time"].timestamp()] = dp
    return [merged[ts] for ts in sorted(merged)]


@click.command("csv")
@click.option("-f", "--file", "filename", type=str, required=True)
@pass_data
@pass_installation
@pass_session
def cli(session: Session, installation: Installation, data: DataSelection, filename: str):
    """Export data to a CSV file formatted the same as EKZ's CSV export.

    If the file already exists, only data for weeks not already present will be retrieved
    and added to the file."""
    ranges_with_data = []
    datapoints = read_csv(filename)
    current_range = None
    for dp in datapoints:
        day = dp["time"].date()
        if dp["ht"] is not None or dp["nt"] is not None:
            if current_range is None:
                current_range = DayRange(day, day)
            elif not current_range.append_consecutive(day):
                ranges_with_data.append(current_range)
                current_range = DayRange(day, day)
    if current_range is not None:
        ranges_with_data.append(current_range)

    present_set = DayRangeSet(ranges_with_data)
    new_datapoints: dict[int, Datapoint] = {}
    for week in itertools.islice(data.requested_ranges.subtract(present_set).get_covering_weeks(), data.limit):
        d = session.get_consumption_data(
            installation.id,
            data.data_type,
            format_api_date(week.start),
            format_api_date(week.end),
        )
        if d["seriesHt"] is not None:
            for v in d["seriesHt"]["values"]:
                if v["status"] == "VALID":
                    ts = parse_api_timestamp(v["timestamp"])
                    key = int(ts.timestamp())
                    dp = new_datapoints.setdefault(key, {"time": ts, "ht": None, "nt": None})
                    dp["ht"] = float(v["value"])
        if d["seriesNt"] is not None:
            for v in d["seriesNt"]["values"]:
                if v["status"] == "VALID":
                    ts = parse_api_timestamp(v["timestamp"])
                    key = int(ts.timestamp())
                    dp = new_datapoints.setdefault(key, {"time": ts, "ht": None, "nt": None})
                    dp["nt"] = float(v["value"])
        click.echo(f"Retrieved: {week.start} - {week.end}", err=True)

    if not new_datapoints:
        click.echo("No new valid datapoints found", err=True)
        return

    new: list[Datapoint] = sorted(new_datapoints.values(), key=lambda x: x["time"].timestamp())
    result = merge_datapoints(datapoints, new)
    write_csv(filename, result)
