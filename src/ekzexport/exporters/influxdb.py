import datetime

import click

from ..session import Session
from ..timeutil import format_api_date
from ..util import DataSelection, DayRange, DayRangeSet, Installation, pass_data, pass_installation, pass_session
from .common import extract_valid_datapoints, iter_consumption_weeks, select_weeks_to_fetch

try:
    from influxdb_client import InfluxDBClient, Point

    _HAVE_INFLUXDB = True
except ImportError:
    _HAVE_INFLUXDB = False


@click.command("influxdb")
@click.option("-c", "--config", type=str)
@click.option("-u", "--url", type=str)
@click.option("-t", "--token", type=str)
@click.option("-o", "--org", type=str, default="default")
@click.option("-b", "--bucket", type=str, required=True)
@click.option("-m", "--measurement", type=str, default="ekz_energy")
@click.option("-f", "--field", type=str, default="energy_15min")
@pass_data
@pass_installation
@pass_session
def cli(
    session: Session,
    installation: Installation,
    data: DataSelection,
    config: str | None,
    url: str | None,
    token: str | None,
    org: str,
    bucket: str,
    measurement: str,
    field: str,
):
    """Export to InfluxDB.

    You can configure the InfluxDB client either via config file by passing --config=filename.ini,
    via environment variables by passing --config=ENV or directly with the --url, --token and --org options.

    --measurement and --field can be used to control the measurement and field name of the inserted points.

    Only data after the latest existing measurement will be exported. If none is found, the complete range is exported.
    """
    if not _HAVE_INFLUXDB:
        raise click.UsageError('InfluxDB client is not installed. Install with `pip install "ekzexport[influx]"`.')

    try:
        if config:
            if config == "ENV":
                client = InfluxDBClient.from_env_properties()
            else:
                client = InfluxDBClient.from_config_file(config)
        else:
            if not url:
                raise click.UsageError("--url cannot be empty if --config is not used")
            if not token:
                raise click.UsageError("--token cannot be empty if --config is not used")
            client = InfluxDBClient(url=url, token=token, org=org)
    except Exception as e:
        if isinstance(e, click.ClickException):
            raise
        raise click.BadOptionUsage("config", "Supplied options insufficient for connecting to InfluxDB") from e

    with client:
        query_api = client.query_api()
        latest_table = query_api.query(
            f'from(bucket:"{bucket}") |> range(start: 0, stop: now()) '
            f'|> filter(fn: (r) => r["_measurement"] == "{measurement}" and r["_field"] == "{field}")'
            "|> tail(n: 1)"
        )

        requested_range = data.requested_ranges
        if latest_table and latest_table[0].records:
            latest_time: datetime.datetime = latest_table[0].records[0].values["_time"]
            click.echo(f"Already got data until: {format_api_date(latest_time)}", err=True)
            requested_range = requested_range.intersect(
                DayRangeSet([DayRange(latest_time.date(), datetime.date.today())])
            )

        if requested_range.empty:
            end_str = format_api_date(data.requested_ranges.end) if data.requested_ranges.end is not None else "N/A"
            click.echo(f"Requested data until {end_str} leaves nothing to get", err=True)
            return

        weeks = select_weeks_to_fetch(requested_range, limit=data.limit, explicit_daterange=False)
        for _week, d in iter_consumption_weeks(session, installation, data, weeks):
            with client.write_api() as writer:
                for dp in extract_valid_datapoints(d):
                    if dp["ht"] is not None:
                        writer.write(
                            bucket,
                            org,
                            Point(measurement).time(dp["time"]).field(field, dp["ht"]).field("niedertarif", False),
                        )
                    if dp["nt"] is not None:
                        writer.write(
                            bucket,
                            org,
                            Point(measurement).time(dp["time"]).field(field, dp["nt"]).field("niedertarif", True),
                        )
