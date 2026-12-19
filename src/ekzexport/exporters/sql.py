from __future__ import annotations

import datetime

import click

from ..session import Session
from ..timeutil import UTC_TZ, ZRH_TZ
from ..util import DataSelection, DayRangeSet, Installation, pass_data, pass_installation, pass_session
from .common import (
    Datapoint,
    compute_missing_ranges,
    extract_valid_datapoints,
    iter_consumption_weeks,
    merge_datapoint,
    select_weeks_to_fetch,
)

try:
    import sqlalchemy as sa
    from sqlalchemy.engine import Connection, Dialect, Engine, make_url
    from sqlalchemy.exc import ArgumentError

    _HAVE_SQLALCHEMY = True
except ImportError:
    _HAVE_SQLALCHEMY = False


if _HAVE_SQLALCHEMY:

    class UTCDateTime(sa.TypeDecorator[datetime.datetime]):
        """Stores datetimes as naive UTC in a standard DATETIME column and restores UTC tzinfo on read."""

        impl = sa.DateTime
        cache_ok = True

        def process_bind_param(
            self,
            value: datetime.datetime | None,
            dialect: Dialect,
        ) -> datetime.datetime | None:
            if value is None:
                return None
            if value.tzinfo is None:
                return value
            return value.astimezone(UTC_TZ).replace(tzinfo=None)

        def process_result_value(
            self,
            value: datetime.datetime | None,
            dialect: Dialect,
        ) -> datetime.datetime | None:
            if value is None:
                return None
            if value.tzinfo is None:
                return value.replace(tzinfo=UTC_TZ)
            return value.astimezone(UTC_TZ)


def build_energy_table(
    table_name: str,
    *,
    schema: str | None = None,
    time_col: str = "time",
    ht_col: str = "ht",
    nt_col: str = "nt",
) -> sa.Table:
    """Build the SQLAlchemy Table definition for storing energy datapoints."""
    metadata = sa.MetaData()
    return sa.Table(
        table_name,
        metadata,
        sa.Column(time_col, UTCDateTime(), primary_key=True, nullable=False),
        sa.Column(ht_col, sa.Double(), nullable=True),
        sa.Column(nt_col, sa.Double(), nullable=True),
        schema=schema,
    )


def ensure_table(
    conn: Connection,
    table: sa.Table,
    *,
    create_table: bool,
    time_col: str = "time",
    ht_col: str = "ht",
    nt_col: str = "nt",
) -> None:
    """Verify the target table exists with required columns, optionally creating it."""
    inspector = sa.inspect(conn)
    qualified_name = f"{table.schema}.{table.name}" if table.schema else table.name

    if not inspector.has_table(table.name, schema=table.schema):
        if create_table:
            table.create(conn, checkfirst=True)
            click.echo(f"Created table {qualified_name}", err=True)
            return
        raise click.UsageError(f'Table "{qualified_name}" does not exist. Run again with --create-table to create it.')

    existing_cols = {c["name"] for c in inspector.get_columns(table.name, schema=table.schema)}
    missing_cols = [c for c in (time_col, ht_col, nt_col) if c not in existing_cols]
    if missing_cols:
        raise click.UsageError(f'Table "{qualified_name}" is missing required column(s): {", ".join(missing_cols)}')


def get_existing_timestamps(
    conn: Connection,
    table: sa.Table,
    requested: DayRangeSet,
    *,
    time_col: str = "time",
    ht_col: str = "ht",
    nt_col: str = "nt",
) -> list[datetime.datetime]:
    """Fetch existing UTC timestamps with non-null HT or NT values starting at the requested range."""
    if requested.start is None:
        return []

    start_utc = datetime.datetime(
        requested.start.year,
        requested.start.month,
        requested.start.day,
        0,
        0,
        tzinfo=ZRH_TZ,
    ).astimezone(UTC_TZ)
    stmt = sa.select(table.c[time_col]).where(
        table.c[time_col] >= start_utc,
        sa.or_(table.c[ht_col].is_not(None), table.c[nt_col].is_not(None)),
    )
    return [row[0] for row in conn.execute(stmt)]


def upsert_datapoints(
    conn: Connection,
    table: sa.Table,
    datapoints: list[Datapoint],
    *,
    time_col: str = "time",
    ht_col: str = "ht",
    nt_col: str = "nt",
) -> tuple[int, int]:
    """Upsert datapoints dialect-agnostically within the active transaction.

    Preserves existing non-null HT/NT values when incoming values are None.
    Returns (inserted_count, updated_count).
    """
    if not datapoints:
        return (0, 0)

    deduped: dict[int, Datapoint] = {}
    for dp in datapoints:
        key = int(dp["time"].timestamp())
        if key in deduped:
            deduped[key] = merge_datapoint(deduped[key], dp)
        else:
            deduped[key] = dp

    ordered = [deduped[k] for k in sorted(deduped)]
    min_ts = ordered[0]["time"]
    max_ts = ordered[-1]["time"]

    select_stmt = sa.select(table.c[time_col], table.c[ht_col], table.c[nt_col]).where(
        table.c[time_col] >= min_ts,
        table.c[time_col] <= max_ts,
    )
    existing_by_ts: dict[int, Datapoint] = {}
    for row_time, row_ht, row_nt in conn.execute(select_stmt):
        existing_by_ts[int(row_time.timestamp())] = {"time": row_time, "ht": row_ht, "nt": row_nt}

    to_insert: list[dict[str, object]] = []
    to_update: list[dict[str, object]] = []
    for dp in ordered:
        key = int(dp["time"].timestamp())
        existing = existing_by_ts.get(key)
        if existing is None:
            to_insert.append({time_col: dp["time"], ht_col: dp["ht"], nt_col: dp["nt"]})
            continue
        merged = merge_datapoint(existing, dp)
        if merged["ht"] != existing["ht"] or merged["nt"] != existing["nt"]:
            to_update.append({"_target_time": dp["time"], "_ht": merged["ht"], "_nt": merged["nt"]})

    if to_insert:
        conn.execute(table.insert(), to_insert)
    if to_update:
        update_stmt = (
            table.update()
            .where(table.c[time_col] == sa.bindparam("_target_time"))
            .values({ht_col: sa.bindparam("_ht"), nt_col: sa.bindparam("_nt")})
        )
        conn.execute(update_stmt, to_update)

    return (len(to_insert), len(to_update))


def export_to_engine(
    engine: Engine,
    session: Session,
    installation: Installation,
    data: DataSelection,
    *,
    table_name: str = "ekz_energy",
    schema: str | None = None,
    create_table: bool = False,
    time_col: str = "time",
    ht_col: str = "ht",
    nt_col: str = "nt",
) -> tuple[int, int]:
    """Export consumption data to a SQLAlchemy Engine. Returns (inserted_count, updated_count)."""
    table = build_energy_table(
        table_name,
        schema=schema,
        time_col=time_col,
        ht_col=ht_col,
        nt_col=nt_col,
    )

    with engine.begin() as conn:
        ensure_table(
            conn,
            table,
            create_table=create_table,
            time_col=time_col,
            ht_col=ht_col,
            nt_col=nt_col,
        )

    if data.requested_ranges.empty:
        click.echo("No new valid datapoints found", err=True)
        return (0, 0)

    if data.explicit_daterange:
        ranges_to_fetch = data.requested_ranges
    else:
        with engine.connect() as conn:
            existing_ts = get_existing_timestamps(
                conn,
                table,
                data.requested_ranges,
                time_col=time_col,
                ht_col=ht_col,
                nt_col=nt_col,
            )
        ranges_to_fetch = compute_missing_ranges(
            data.requested_ranges,
            existing_ts,
            data_type=data.data_type,
            explicit_daterange=False,
        )

    weeks = select_weeks_to_fetch(
        ranges_to_fetch,
        limit=data.limit,
        explicit_daterange=data.explicit_daterange,
    )
    if not weeks:
        click.echo("No new valid datapoints found", err=True)
        return (0, 0)

    total_inserted = 0
    total_updated = 0
    saw_valid = False
    for _week, consumption in iter_consumption_weeks(session, installation, data, weeks):
        datapoints = extract_valid_datapoints(consumption)
        if datapoints:
            saw_valid = True
            with engine.begin() as conn:
                ins, upd = upsert_datapoints(
                    conn,
                    table,
                    datapoints,
                    time_col=time_col,
                    ht_col=ht_col,
                    nt_col=nt_col,
                )
            total_inserted += ins
            total_updated += upd

    if not saw_valid:
        click.echo("No new valid datapoints found", err=True)

    return (total_inserted, total_updated)


def _validate_identifiers(table: str, time_col: str, ht_col: str, nt_col: str) -> None:
    if not table.strip():
        raise click.UsageError("--table cannot be empty.")
    cols = {"--time-col": time_col, "--ht-col": ht_col, "--nt-col": nt_col}
    for flag, value in cols.items():
        if not value.strip():
            raise click.UsageError(f"{flag} cannot be empty.")
    if len({time_col, ht_col, nt_col}) != 3:
        raise click.UsageError("--time-col, --ht-col, and --nt-col must all be distinct.")


@click.command("sql")
@click.option(
    "-u",
    "--url",
    type=str,
    required=True,
    envvar="EKZEXPORT_SQL_URL",
    help="SQLAlchemy database URL (can also be supplied via EKZEXPORT_SQL_URL).",
)
@click.option("-t", "--table", type=str, default="ekz_energy", show_default=True, help="Target table name.")
@click.option("--schema", type=str, default=None, help="Optional database schema name.")
@click.option(
    "--create-table",
    is_flag=True,
    default=False,
    help="Create the target table if it does not exist yet.",
)
@click.option(
    "--time-col",
    type=str,
    default="time",
    show_default=True,
    help="Column name for UTC timestamps.",
)
@click.option(
    "--ht-col",
    type=str,
    default="ht",
    show_default=True,
    help="Column name for HT kWh values.",
)
@click.option(
    "--nt-col",
    type=str,
    default="nt",
    show_default=True,
    help="Column name for NT kWh values.",
)
@pass_data
@pass_installation
@pass_session
def cli(
    session: Session,
    installation: Installation,
    data: DataSelection,
    url: str,
    table: str,
    schema: str | None,
    create_table: bool,
    time_col: str,
    ht_col: str,
    nt_col: str,
) -> None:
    """Export consumption data to a SQL database using SQLAlchemy Core.

    Supports any RDBMS supported by SQLAlchemy (SQLite, MariaDB/MySQL, PostgreSQL, etc.).
    Timestamps are stored as UTC in a DATETIME primary-key column. By default the export
    fails if the target table does not exist; pass --create-table to create it.

    Only missing days (and an incomplete latest day for 15-minute data) are fetched unless
    --from/--to are explicitly specified.
    """
    if not _HAVE_SQLALCHEMY:
        raise click.UsageError('SQLAlchemy is not installed. Install with `pip install "ekzexport[sql]"`.')

    _validate_identifiers(table, time_col, ht_col, nt_col)

    try:
        parsed_url = make_url(url)
    except ArgumentError:
        raise click.UsageError("Invalid SQLAlchemy database URL.") from None

    try:
        engine = sa.create_engine(parsed_url)
    except ModuleNotFoundError as e:
        safe_url = parsed_url.render_as_string(hide_password=True)
        raise click.UsageError(
            f"Database driver not installed ({e.name}) for {safe_url}. "
            "Install the appropriate driver or extra (e.g. ekzexport[mariadb], ekzexport[postgres])."
        ) from e

    try:
        export_to_engine(
            engine,
            session,
            installation,
            data,
            table_name=table,
            schema=schema,
            create_table=create_table,
            time_col=time_col,
            ht_col=ht_col,
            nt_col=nt_col,
        )
    finally:
        engine.dispose()
