import os.path

import click

from ..session import Session
from ..timeutil import ZRH_TZ, convert_zrh_datetime_sequence
from ..util import DataSelection, Installation, pass_data, pass_installation, pass_session
from .common import (
    Datapoint,
    compute_missing_ranges,
    extract_valid_datapoints,
    iter_consumption_weeks,
    merge_datapoints,
    select_weeks_to_fetch,
)

SEP = "sep=;"
HEADER = "Zeitraum;HT [kWh];NT [kWh]"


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


@click.command("csv")
@click.option("-f", "--file", "filename", type=str, required=True)
@pass_data
@pass_installation
@pass_session
def cli(session: Session, installation: Installation, data: DataSelection, filename: str):
    """Export data to a CSV file formatted the same as EKZ's CSV export.

    If the file already exists, only data for weeks not already present will be retrieved
    and added to the file."""
    datapoints = read_csv(filename)
    existing_timestamps = [dp["time"] for dp in datapoints if dp["ht"] is not None or dp["nt"] is not None]
    ranges_to_fetch = compute_missing_ranges(
        data.requested_ranges,
        existing_timestamps,
        data_type=data.data_type,
        explicit_daterange=data.explicit_daterange,
    )
    weeks = select_weeks_to_fetch(
        ranges_to_fetch,
        limit=data.limit,
        explicit_daterange=data.explicit_daterange,
    )
    new_datapoints: list[Datapoint] = []
    for _week, d in iter_consumption_weeks(session, installation, data, weeks):
        new_datapoints = merge_datapoints(new_datapoints, extract_valid_datapoints(d))

    if not new_datapoints:
        click.echo("No new valid datapoints found", err=True)
        return

    result = merge_datapoints(datapoints, new_datapoints)
    write_csv(filename, result)
