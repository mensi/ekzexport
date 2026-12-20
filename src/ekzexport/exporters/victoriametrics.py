from __future__ import annotations

import datetime
import gzip
import json
import math
import re
from collections.abc import Iterable
from urllib.parse import urlsplit, urlunsplit

import click
import requests

from ..session import Session
from ..timeutil import UTC_TZ, ZRH_TZ
from ..util import DataSelection, Installation, pass_data, pass_installation, pass_session
from .common import (
    Datapoint,
    compute_missing_ranges,
    extract_valid_datapoints,
    iter_consumption_weeks,
    select_weeks_to_fetch,
)

_METRIC_NAME_RE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
_LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_RESERVED_LABELS = frozenset({"__name__", "niedertarif"})
_DEFAULT_TIMEOUT = 30.0


def _sanitize_url(url: str) -> str:
    """Return URL with any embedded password masked."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<invalid-url>"
    if parts.password is None:
        return url
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port is not None else ""
    user = f"{parts.username}:***" if parts.username is not None else "***"
    netloc = f"{user}@{host}{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _validate_url(url: str, option_name: str) -> str:
    cleaned = url.strip().rstrip("/")
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        raise click.UsageError(f"{option_name} must be a valid http(s) URL.") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise click.UsageError(f"{option_name} must be a valid http(s) URL.")
    return cleaned


def _validate_metric(metric: str) -> None:
    if not _METRIC_NAME_RE.match(metric):
        raise click.UsageError(f'Invalid metric name "{metric}".')


def parse_labels(raw_labels: Iterable[str]) -> dict[str, str]:
    """Parse and validate repeatable KEY=VALUE label options."""
    labels: dict[str, str] = {}
    for item in raw_labels:
        key, sep, value = item.partition("=")
        if not sep:
            raise click.UsageError(f'Invalid label "{item}". Expected KEY=VALUE format.')
        if not _LABEL_NAME_RE.match(key):
            raise click.UsageError(f'Invalid label name "{key}".')
        if key in _RESERVED_LABELS:
            raise click.UsageError(f'Label "{key}" is reserved and cannot be overridden.')
        if key in labels:
            raise click.UsageError(f'Duplicate label "{key}".')
        labels[key] = value
    return labels


def _validate_auth(token: str | None, vm_user: str | None, vm_password: str | None) -> None:
    if token and (vm_user is not None or vm_password is not None):
        raise click.UsageError("Cannot combine --token with --vm-user/--vm-password.")
    if (vm_user is None) != (vm_password is None):
        raise click.UsageError("Both --vm-user and --vm-password must be provided together.")


def _escape_promql_label_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def build_match_selector(metric: str, labels: dict[str, str] | None = None) -> str:
    """Build a PromQL selector matching HT/NT series for the metric and custom labels."""
    parts = ['niedertarif=~"true|false"']
    if labels:
        for key in sorted(labels):
            parts.append(f'{key}="{_escape_promql_label_value(labels[key])}"')
    return f"{metric}{{{','.join(parts)}}}"


def _zurich_day_start_utc_seconds(day: datetime.date) -> int:
    return int(datetime.datetime(day.year, day.month, day.day, 0, 0, tzinfo=ZRH_TZ).astimezone(UTC_TZ).timestamp())


def _request_error(action: str, url: str, exc: requests.RequestException) -> click.ClickException:
    safe_url = _sanitize_url(url)
    response = exc.response
    if response is not None:
        return click.ClickException(f"VictoriaMetrics {action} failed with HTTP {response.status_code} ({safe_url}).")
    return click.ClickException(f"VictoriaMetrics {action} failed ({type(exc).__name__}) for {safe_url}.")


def get_existing_timestamps(
    vm_session: requests.Session,
    query_url: str,
    metric: str,
    start_day: datetime.date,
    end_day_exclusive: datetime.date,
    *,
    labels: dict[str, str] | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
) -> tuple[set[int], set[int]]:
    """Query /api/v1/export for existing UTC millisecond timestamps, split by (HT, NT)."""
    selector = build_match_selector(metric, labels)
    endpoint = f"{query_url}/api/v1/export"
    params = {
        "match[]": selector,
        "start": str(_zurich_day_start_utc_seconds(start_day)),
        "end": str(_zurich_day_start_utc_seconds(end_day_exclusive)),
    }
    try:
        resp = vm_session.get(endpoint, params=params, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException as e:
        raise _request_error("export query", query_url, e) from None

    existing_ht_ms: set[int] = set()
    existing_nt_ms: set[int] = set()
    for line in resp.text.splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        niedertarif = obj.get("metric", {}).get("niedertarif")
        if niedertarif == "false":
            target = existing_ht_ms
        elif niedertarif == "true":
            target = existing_nt_ms
        else:
            continue

        timestamps = obj.get("timestamps") or []
        values = obj.get("values")
        if values is not None:
            for val, ts_ms in zip(values, timestamps, strict=False):
                if val is None or (isinstance(val, float) and math.isnan(val)):
                    continue
                target.add(int(ts_ms))
        else:
            for ts_ms in timestamps:
                target.add(int(ts_ms))

    return existing_ht_ms, existing_nt_ms


def filter_new_datapoints(
    datapoints: list[Datapoint],
    existing_ht_ms: set[int],
    existing_nt_ms: set[int],
) -> list[Datapoint]:
    """Filter out HT/NT samples whose UTC millisecond timestamps already exist in VictoriaMetrics."""
    filtered: list[Datapoint] = []
    for dp in datapoints:
        ts_ms = round(dp["time"].timestamp() * 1000)
        ht = None if (dp["ht"] is None or ts_ms in existing_ht_ms) else dp["ht"]
        nt = None if (dp["nt"] is None or ts_ms in existing_nt_ms) else dp["nt"]
        if ht is not None or nt is not None:
            filtered.append({"time": dp["time"], "ht": ht, "nt": nt})
    return filtered


def format_import_lines(
    metric: str,
    datapoints: list[Datapoint],
    *,
    labels: dict[str, str] | None = None,
) -> list[str]:
    """Format datapoints as VictoriaMetrics /api/v1/import JSONL lines, omitting empty series."""
    ht_values: list[float] = []
    ht_timestamps: list[int] = []
    nt_values: list[float] = []
    nt_timestamps: list[int] = []

    for dp in datapoints:
        ts_ms = round(dp["time"].timestamp() * 1000)
        if dp["ht"] is not None:
            ht_values.append(dp["ht"])
            ht_timestamps.append(ts_ms)
        if dp["nt"] is not None:
            nt_values.append(dp["nt"])
            nt_timestamps.append(ts_ms)

    base_labels = {"__name__": metric, **(labels or {})}
    lines: list[str] = []
    if ht_values:
        lines.append(
            json.dumps(
                {
                    "metric": {**base_labels, "niedertarif": "false"},
                    "values": ht_values,
                    "timestamps": ht_timestamps,
                },
                separators=(",", ":"),
            )
        )
    if nt_values:
        lines.append(
            json.dumps(
                {
                    "metric": {**base_labels, "niedertarif": "true"},
                    "values": nt_values,
                    "timestamps": nt_timestamps,
                },
                separators=(",", ":"),
            )
        )
    return lines


def import_datapoints(
    vm_session: requests.Session,
    url: str,
    metric: str,
    datapoints: list[Datapoint],
    *,
    labels: dict[str, str] | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
) -> int:
    """POST gzip-compressed JSONL datapoints to /api/v1/import. Returns number of samples written."""
    lines = format_import_lines(metric, datapoints, labels=labels)
    if not lines:
        return 0

    payload = gzip.compress(("\n".join(lines) + "\n").encode("utf-8"))
    endpoint = f"{url}/api/v1/import"
    headers = {
        "Content-Type": "application/x-ndjson",
        "Content-Encoding": "gzip",
    }
    try:
        resp = vm_session.post(endpoint, data=payload, headers=headers, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException as e:
        raise _request_error("import", url, e) from None

    return sum((dp["ht"] is not None) + (dp["nt"] is not None) for dp in datapoints)


def export_to_victoriametrics(
    session: Session,
    installation: Installation,
    data: DataSelection,
    *,
    url: str,
    query_url: str | None = None,
    metric: str = "ekz_energy",
    labels: dict[str, str] | None = None,
    token: str | None = None,
    vm_user: str | None = None,
    vm_password: str | None = None,
    force: bool = False,
    timeout: float = _DEFAULT_TIMEOUT,
) -> int:
    """Export consumption data to VictoriaMetrics. Returns total samples imported."""
    effective_query_url = query_url or url
    if data.requested_ranges.empty:
        click.echo("No new valid datapoints found", err=True)
        return 0

    with requests.Session() as vm_session:
        if token:
            vm_session.headers["Authorization"] = f"Bearer {token}"
        elif vm_user is not None and vm_password is not None:
            vm_session.auth = (vm_user, vm_password)

        if force:
            existing_ht_ms: set[int] = set()
            existing_nt_ms: set[int] = set()
            weeks = select_weeks_to_fetch(
                data.requested_ranges,
                limit=data.limit,
                explicit_daterange=data.explicit_daterange,
            )
        elif data.explicit_daterange:
            weeks = select_weeks_to_fetch(
                data.requested_ranges,
                limit=data.limit,
                explicit_daterange=True,
            )
            if weeks:
                start_day = min(w.start for w in weeks)
                end_day_excl = max(w.end for w in weeks) + datetime.timedelta(days=1)
                existing_ht_ms, existing_nt_ms = get_existing_timestamps(
                    vm_session,
                    effective_query_url,
                    metric,
                    start_day,
                    end_day_excl,
                    labels=labels,
                    timeout=timeout,
                )
            else:
                existing_ht_ms, existing_nt_ms = set(), set()
        else:
            req_start = data.requested_ranges.start
            req_end = data.requested_ranges.end
            assert req_start is not None and req_end is not None
            # Align /api/v1/export window to full Monday-Sunday covering weeks so dedup covers fetched samples.
            start_day = req_start - datetime.timedelta(days=req_start.weekday())
            end_day_excl = req_end + datetime.timedelta(days=7 - req_end.weekday())
            existing_ht_ms, existing_nt_ms = get_existing_timestamps(
                vm_session,
                effective_query_url,
                metric,
                start_day,
                end_day_excl,
                labels=labels,
                timeout=timeout,
            )
            existing_dts = [
                datetime.datetime.fromtimestamp(ts_ms / 1000, tz=UTC_TZ) for ts_ms in (existing_ht_ms | existing_nt_ms)
            ]
            ranges_to_fetch = compute_missing_ranges(
                data.requested_ranges,
                existing_dts,
                data_type=data.data_type,
                explicit_daterange=False,
            )
            weeks = select_weeks_to_fetch(
                ranges_to_fetch,
                limit=data.limit,
                explicit_daterange=False,
            )

        if not weeks:
            click.echo("No new valid datapoints found", err=True)
            return 0

        total_imported = 0
        for _week, consumption in iter_consumption_weeks(session, installation, data, weeks):
            datapoints = extract_valid_datapoints(consumption)
            to_import = datapoints if force else filter_new_datapoints(datapoints, existing_ht_ms, existing_nt_ms)
            if to_import:
                total_imported += import_datapoints(
                    vm_session,
                    url,
                    metric,
                    to_import,
                    labels=labels,
                    timeout=timeout,
                )
                for dp in to_import:
                    ts_ms = round(dp["time"].timestamp() * 1000)
                    if dp["ht"] is not None:
                        existing_ht_ms.add(ts_ms)
                    if dp["nt"] is not None:
                        existing_nt_ms.add(ts_ms)

        if total_imported == 0:
            click.echo("No new valid datapoints found", err=True)

        return total_imported


@click.command("victoriametrics")
@click.option(
    "-u",
    "--url",
    type=str,
    required=True,
    envvar="EKZEXPORT_VM_URL",
    help=(
        "VictoriaMetrics base URL (e.g. http://localhost:8428, or vminsert URL in cluster mode). "
        "Can also be set via EKZEXPORT_VM_URL."
    ),
)
@click.option(
    "--query-url",
    type=str,
    default=None,
    envvar="EKZEXPORT_VM_QUERY_URL",
    help=(
        "Optional separate base URL for /api/v1/export queries "
        "(only needed for cluster vmselect setups; defaults to --url). "
        "Can also be set via EKZEXPORT_VM_QUERY_URL."
    ),
)
@click.option(
    "-t",
    "--token",
    type=str,
    default=None,
    envvar="EKZEXPORT_VM_TOKEN",
    help="Bearer authentication token (can also be set via EKZEXPORT_VM_TOKEN).",
)
@click.option(
    "--vm-user",
    type=str,
    default=None,
    envvar="EKZEXPORT_VM_USER",
    help="Username for HTTP Basic Auth (can also be set via EKZEXPORT_VM_USER).",
)
@click.option(
    "--vm-password",
    type=str,
    default=None,
    envvar="EKZEXPORT_VM_PASSWORD",
    help="Password for HTTP Basic Auth (can also be set via EKZEXPORT_VM_PASSWORD).",
)
@click.option("-m", "--metric", type=str, default="ekz_energy", show_default=True, help="Metric name to export.")
@click.option(
    "-L",
    "--label",
    "raw_labels",
    type=str,
    multiple=True,
    metavar="KEY=VALUE",
    help="Extra label to attach to exported series (repeatable).",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Skip querying /api/v1/export and re-import all valid datapoints directly.",
)
@pass_data
@pass_installation
@pass_session
def cli(
    session: Session,
    installation: Installation,
    data: DataSelection,
    url: str,
    query_url: str | None,
    token: str | None,
    vm_user: str | None,
    vm_password: str | None,
    metric: str,
    raw_labels: tuple[str, ...],
    force: bool,
) -> None:
    """Export consumption data to VictoriaMetrics.

    Uses VictoriaMetrics' native HTTP JSON-lines APIs (/api/v1/export and /api/v1/import)
    with gzip-compressed imports. Tariff is stored in the niedertarif label ("false" for HT,
    "true" for NT) to match the InfluxDB exporter schema.

    Existing timestamps are queried via /api/v1/export to skip complete days and filter out
    already-imported samples before posting to /api/v1/import, preventing duplicate entries.
    Pass --force to skip querying /api/v1/export and import all valid datapoints directly.
    """
    validated_url = _validate_url(url, "--url")
    validated_query_url = _validate_url(query_url, "--query-url") if query_url is not None else None
    _validate_metric(metric)
    labels = parse_labels(raw_labels)
    _validate_auth(token, vm_user, vm_password)

    export_to_victoriametrics(
        session,
        installation,
        data,
        url=validated_url,
        query_url=validated_query_url,
        metric=metric,
        labels=labels,
        token=token,
        vm_user=vm_user,
        vm_password=vm_password,
        force=force,
    )
