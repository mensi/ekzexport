import json
import logging
import os
import os.path
import traceback

import click
from platformdirs import site_config_dir, user_config_dir
from rich import box
from rich.console import Console
from rich.table import Table

from .apitypes import GpartData, LegMeteringPointStatus, Value
from .exceptions import AuthenticationError
from .exporters import ALL_EXPORT_COMMANDS
from .session import Session
from .timeutil import format_api_date
from .util import DataSelection, Installation, Leg, pass_data, pass_installation, pass_leg, pass_session


class _TariffValue(Value):
    tariff: str


@click.group()
@click.option("--user", default=None, help="Username")
@click.option("--password", default=None, help="Password")
@click.option("--otp", default=None, help="OTP Secret")
@click.option("--debug", is_flag=True, default=False, help="Enable debug logging.")
@click.pass_context
def cli(ctx: click.Context, user: str | None, password: str | None, otp: str | None, debug: bool):
    """EKZ API client.

    The client only supports user/password login; 3rd party login providers are not supported.
    All dates are expected to be in Y-m-d notation, e.g. 2000-06-30."""
    if debug:
        logging.basicConfig(level=logging.DEBUG, format="%(levelname)s %(name)s: %(message)s")
    locations = [
        os.curdir,
        os.path.expanduser("~"),
        user_config_dir("ekzexport", roaming=True),
        site_config_dir("ekzexport"),
    ]

    if user is None or password is None or otp is None:
        for location in locations:
            try:
                with open(os.path.join(location, "ekzexport.json")) as f:
                    config = json.load(f)
                if not isinstance(config, dict):
                    continue
                if user is None:
                    user = config.get("user")
                if password is None:
                    password = config.get("password")
                if otp is None:
                    otp = config.get("otp")
                break
            except (OSError, json.JSONDecodeError):
                pass

    if user is None or password is None:
        click.echo(
            "Unable to determine username and password. Either use the --user and --password options "
            "or place them in a JSON file at one of these locations:",
            err=True,
        )
        for location in locations:
            click.echo("  " + os.path.join(location, "ekzexport.json"), err=True)
        raise click.UsageError("Missing username or password")

    ctx.obj = ctx.with_resource(Session(user, password, otp or ""))


@cli.command("totp")
@pass_session
def totp_code(session: Session):
    """Generate the current 6-digit TOTP code from the configured OTP secret."""
    try:
        code, remaining = session.generate_totp()
    except AuthenticationError as e:
        raise click.ClickException(str(e)) from e
    click.echo(code)
    click.echo(f"Valid for {remaining}s", err=True)


@cli.command()
@pass_session
def overview(session: Session):
    """Get an overview over available contracts."""
    contracts = Table(title="Contracts", box=box.MINIMAL_HEAVY_HEAD)
    contracts.add_column("Installation ID")
    contracts.add_column("Address")
    contracts.add_column("Move-in Date")
    contracts.add_column("Move-out Date")

    for c in session.installation_selection_data["contracts"]:
        address = "N/A"
        for s in session.installation_selection_data["evbs"]:
            if s["vstelle"] == c["vstelle"]:
                address = (
                    f"{s['address']['street']} {s['address']['houseNumber']}, "
                    f"{s['address']['postalCode']} {s['address']['city']}"
                )
                break
        contracts.add_row(c["anlage"], address, c["einzdat"], c["auszdat"])

    console = Console()
    console.print(contracts)


@cli.group("installation")
@click.argument("installation_id")
@click.pass_context
def installation_group(ctx: click.Context, installation_id: str):
    """Installation-specific actions."""
    ctx.obj = Installation(installation_id)


@installation_group.command("properties")
@pass_installation
@pass_session
def installation_properties(session: Session, installation: Installation):
    """List installation properties."""
    table = Table(title="Properties", box=box.MINIMAL_HEAVY_HEAD)
    table.add_column("Property")
    table.add_column("From")
    table.add_column("Until")

    for p in session.get_installation_data(installation.id)["status"]:
        table.add_row(p["property"], p["ab"], p["bis"])

    console = Console()
    console.print(table)


@installation_group.group("data")
@click.option(
    "--type",
    "data_type",
    default=None,
    metavar="TYPE",
    help="Type of consumption data to fetch. Defaults to PK_VERB_15MIN if available, PK_VERB_TAG_EDM otherwise.",
)
@click.option(
    "--from",
    "date_from",
    default=None,
    metavar="YYYY-MM-DD",
    help="Date from which to start fetching data. Defaults to 7 days before to.",
)
@click.option(
    "--to",
    "date_to",
    default=None,
    metavar="YYYY-MM-DD",
    help="Date until which to fetch data. Defaults to the latest date with data available.",
)
@click.option("-l", "--limit", type=int, default=4, help="Maximum number of weeks to download.")
@pass_installation
@pass_session
@click.pass_context
def installation_data(
    ctx: click.Context,
    session: Session,
    installation: Installation,
    data_type: str | None,
    date_from: str | None,
    date_to: str | None,
    limit: int,
):
    """Data retrieval actions.

    You can control the time window of data to be downloaded with the --from and --to options. If they are not
    explicitly specified, the bounds of available data reported by the API will be used. The number of weeks
    worth of data is limited to prevent unintended large downloads. Use --limit to override."""
    ctx.obj = DataSelection(session, installation.id, data_type, date_from, date_to, limit)


@installation_data.command("show")
@pass_data
@pass_installation
@pass_session
def show_installation_data(session: Session, installation: Installation, data: DataSelection):
    """Show consumption data."""
    table = Table(title="Consumption Data", box=box.MINIMAL_HEAVY_HEAD)
    table.add_column("Time")
    table.add_column("kWh")
    table.add_column("Tariff")
    table.add_column("Status")

    values: list[_TariffValue] = []
    for week in data.requested_weeks():
        d = session.get_consumption_data(
            installation.id,
            data.data_type,
            format_api_date(week.start),
            format_api_date(week.end),
        )
        if d["seriesNt"] is not None:
            values.extend(
                {
                    "value": x["value"],
                    "timestamp": x["timestamp"],
                    "date": x["date"],
                    "time": x["time"],
                    "status": x["status"],
                    "tariff": "NT",
                }
                for x in d["seriesNt"]["values"]
            )
        if d["seriesHt"] is not None:
            values.extend(
                {
                    "value": x["value"],
                    "timestamp": x["timestamp"],
                    "date": x["date"],
                    "time": x["time"],
                    "status": x["status"],
                    "tariff": "HT",
                }
                for x in d["seriesHt"]["values"]
            )

    values.sort(key=lambda x: x["timestamp"])
    for v in values:
        table.add_row(f"{v['date']} {v['time']}", str(v["value"]), v["tariff"], v["status"])

    console = Console()
    console.print(table)


@installation_data.group("export")
def export_group():
    """Export consumption data."""
    pass


for cmd in ALL_EXPORT_COMMANDS:
    export_group.add_command(cmd)


@cli.command("legs")
@click.option("--trafo", is_flag=True, help="Try to resolve the Trafo(s) for each LEG.")
@pass_session
def show_legs(session: Session, trafo: bool):
    """Shows a list of LEGs managed by this account."""
    legs = Table(title="Legs", box=box.MINIMAL_HEAVY_HEAD)
    legs.add_column("LEG ID")
    legs.add_column("Leg Name")
    if trafo:
        legs.add_column("Trafo")

    for leg in session.get_legs():
        if trafo:
            trafos = set()
            details = session.get_leg_detail(leg["legId"])
            for detail in details["meteringPointList"]:
                trafos.add(detail["specifications"]["trafostation"])
            legs.add_row(leg["legId"], leg["description"], ", ".join(trafos))
        else:
            legs.add_row(leg["legId"], leg["description"])

    console = Console()
    console.print(legs)


@cli.group("leg")
@click.argument("leg_id")
@click.pass_context
def leg_group(ctx: click.Context, leg_id: str):
    """LEG-specific actions."""
    ctx.obj = Leg(leg_id)


@leg_group.command("show")
@pass_leg
@pass_session
def show_leg(session: Session, leg: Leg):
    """Show details about a specific LEG."""
    leg_details = session.get_leg_detail(leg.id)

    stats = Table(title=f"LEG {leg_details['basisInfo']['description']} Stats", box=box.MINIMAL_HEAVY_HEAD)
    stats.add_column("Metric")
    stats.add_column("Value")
    stats.add_row("Participants", str(leg_details["kpi"]["numberOfParticipants"]))
    stats.add_row("Installed PV Power", str(leg_details["kpi"]["sumModulePower"]))
    stats.add_row("Connection Power", str(leg_details["kpi"]["sumConnectionPower"]))
    stats.add_row("Qualified for Registration", str(leg_details["kpi"]["qualified"]))
    stats.add_row("Grid fee reduction %", str(leg_details["kpi"]["reductionRateOfGridFees"]))

    # Let's create some helper mappings to quickly get associated info
    status_by_point: dict[str, LegMeteringPointStatus] = {}
    for point_status in leg_details["meteringPointStatusList"]:
        status_by_point[point_status["meteringPointId"]] = point_status
    data_by_gpart: dict[str, GpartData] = {}
    for data in leg_details["gpartCommonData"]:
        data_by_gpart[data["gpart"]] = data

    mpoints = Table(title="Participating Metering Points", box=box.MINIMAL_HEAVY_HEAD)
    mpoints.add_column("ID")
    mpoints.add_column("Status")
    mpoints.add_column("Role")
    mpoints.add_column("Power")
    mpoints.add_column("Location")
    mpoints.add_column("Name")
    mpoints.add_column("Contact Info")

    for point in leg_details["meteringPointList"]:
        status = "N/A"
        if point["meteringPointId"] in status_by_point:
            status = status_by_point[point["meteringPointId"]]["participantStatus"]
        role = "Producer" if point["specifications"]["producer"] else "Consumer"
        power = (
            str(point["specifications"]["modulePower"])
            if point["specifications"]["producer"]
            else str(point["specifications"]["connectionPower"])
        )
        location = f"{point['ort']['locationStreet']} {point['ort']['locationHousenumber']}"
        name = "N/A"
        if point["businessPartnerId"] in data_by_gpart:
            name = data_by_gpart[point["businessPartnerId"]]["name"]["namePerson"]["firstNamePerson1"] or "N/A"
            name += " "
            name += data_by_gpart[point["businessPartnerId"]]["name"]["namePerson"]["lastNamePerson1"] or "N/A"
        contact = "N/A"
        if point["businessPartnerId"] in data_by_gpart:
            contact = data_by_gpart[point["businessPartnerId"]]["communicationData"]["email"] or "N/A"
        mpoints.add_row(point["meteringPointId"], status, role, power, location, name, contact)

    console = Console()
    console.print(stats)
    console.print(mpoints)


@leg_group.command("accept")
@click.argument("meteringpoint_id")
@pass_leg
@pass_session
def leg_accept_meteringpoint(session: Session, leg: Leg, meteringpoint_id: str):
    """Accept a specific meteringpoint."""
    leg_details = session.get_leg_detail(leg.id)
    for mpoint in leg_details["meteringPointStatusList"]:
        if mpoint["meteringPointId"] != meteringpoint_id:
            continue
        if mpoint["participantStatus"] != "AUSSTEHENDE_GENEHMIGUNG":
            raise click.ClickException('Metering point is not in state "AUSSTEHENDE_GENEHMIGUNG".')

        session.accept_leg_meteringpoint(leg_details["legId"], meteringpoint_id, mpoint["businessPartnerId"])
        click.echo("Metering point accepted!")
        return
    raise click.ClickException("Metering point not found.")


@leg_group.group("invites")
def leg_invites_group():
    """Manage LEG invites."""
    pass


@leg_invites_group.command("show")
@pass_leg
@pass_session
def show_leg_invites(session: Session, leg: Leg):
    """List invites for the LEG."""
    leg_details = session.get_leg_detail(leg.id)

    invites = Table(title=f"LEG {leg_details['basisInfo']['description']} Invites", box=box.MINIMAL_HEAVY_HEAD)
    invites.add_column("E-Mail")
    invites.add_column("Created")
    invites.add_column("Status")

    for invite in leg_details.get("invitations", []):
        status = "Unknown"
        if invite.get("redeemedAt") is not None:
            status = "Redeemed"
        elif invite.get("revokedAt") is not None:
            status = "Revoked"
        elif invite.get("declinedAt") is not None:
            status = "Declined"
        invites.add_row(invite["email"], invite["createdAt"], status)

    console = Console()
    console.print(invites)


@leg_invites_group.command("send")
@click.argument("emails", nargs=-1)
@click.option("--body", required=True, help="Message body for the invitation email")
@click.option("--subject", required=True, help="Subject for the invitation email")
@pass_leg
@pass_session
def send_leg_invites(session: Session, leg: Leg, subject: str, body: str, emails: tuple[str, ...]):
    """Send invites for the LEG."""
    leg_details = session.get_leg_detail(leg.id)
    session.send_leg_invites(leg_details["legId"], emails, subject, body)
    click.echo("Invitations sent")


def main():
    try:
        cli()
    except Exception as e:
        click.echo(click.style("An unexpected error occurred during execution:", fg="red"), err=True)
        for line in traceback.format_exception(e):
            click.echo("  " + line, err=True)
        return 1
