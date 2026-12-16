import json

import click

from ..session import Session
from ..timeutil import format_api_date
from ..util import DataSelection, Installation, pass_data, pass_installation, pass_session


@click.command("json")
@click.option(
    "-f",
    "--file",
    "filename",
    type=str,
    default=None,
    help="Output file path. Writes to stdout if omitted or '-'.",
)
@click.option("--compact", is_flag=True, default=False, help="Write compact JSON without indentation.")
@pass_data
@pass_installation
@pass_session
def cli(
    session: Session,
    installation: Installation,
    data: DataSelection,
    filename: str | None,
    compact: bool,
) -> None:
    """Export raw consumption API responses as JSON."""
    results = []
    for week in data.requested_weeks():
        date_from = format_api_date(week.start)
        date_to = format_api_date(week.end)
        d = session.get_consumption_data(installation.id, data.data_type, date_from, date_to)
        results.append(
            {
                "from": date_from,
                "to": date_to,
                "type": data.data_type,
                "data": d,
            }
        )
        click.echo(f"Retrieved: {week.start} - {week.end}", err=True)

    serialized = json.dumps(results, indent=None if compact else 2, ensure_ascii=False)
    if filename is None or filename == "-":
        click.echo(serialized)
    else:
        with open(filename, "w", encoding="utf-8") as f:
            f.write(serialized + "\n")
