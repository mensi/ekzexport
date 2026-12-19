import json
from pathlib import Path

import pyotp
import pytest
from click.testing import CliRunner

from ekzexport import cli as cli_mod
from ekzexport.session import Session
from tests.conftest import LoopbackServer


@pytest.fixture
def patched_session(mock_server: LoopbackServer, monkeypatch: pytest.MonkeyPatch) -> LoopbackServer:
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setattr(
        cli_mod,
        "Session",
        lambda user, password, otp="": Session(user, password, otp, base_url=mock_server.base_url),
    )
    return mock_server


def test_cli_missing_credentials_and_json_config_discovery(
    patched_session: LoopbackServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli_mod, "user_config_dir", lambda *_a, **_kw: str(tmp_path / "uconf"))
    monkeypatch.setattr(cli_mod, "site_config_dir", lambda *_a, **_kw: str(tmp_path / "sconf"))

    runner = CliRunner()
    res_missing = runner.invoke(cli_mod.cli, ["overview"])
    assert res_missing.exit_code != 0
    assert "Missing username or password" in res_missing.output

    # Now write ekzexport.json in current directory
    (tmp_path / "ekzexport.json").write_text(json.dumps({"user": "u1", "password": "p1"}), encoding="utf-8")
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-selection-data",
        json_data={
            "contracts": [{"anlage": "456", "vstelle": "V1", "einzdat": "2020-01-01", "auszdat": None}],
            "evbs": [
                {
                    "vstelle": "V1",
                    "address": {"street": "Bahnhofstrasse", "houseNumber": "1", "postalCode": "8001", "city": "Zurich"},
                }
            ],
        },
    )

    res_ok = runner.invoke(cli_mod.cli, ["overview"])
    assert res_ok.exit_code == 0, res_ok.output
    assert "456" in res_ok.output
    assert "Bahnhofstrasse 1, 8001 Zurich" in res_ok.output


def test_cli_installation_properties_and_data_show(patched_session: LoopbackServer):
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["456"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-04-01", "bis": "2024-04-02"}]},
    )
    patched_session.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        json_data={
            "seriesNt": {
                "values": [
                    {
                        "value": 1.2,
                        "timestamp": 20240401000000,
                        "date": "2024-04-01",
                        "time": "00:00",
                        "status": "VALID",
                    }
                ]
            },
            "seriesHt": {
                "values": [
                    {
                        "value": 2.3,
                        "timestamp": 20240401001500,
                        "date": "2024-04-01",
                        "time": "00:15",
                        "status": "VALID",
                    }
                ]
            },
        },
    )

    runner = CliRunner()
    props = runner.invoke(cli_mod.cli, ["--user", "u", "--password", "p", "installation", "456", "properties"])
    assert props.exit_code == 0, props.output
    assert "VERB_15MIN" in props.output

    shown = runner.invoke(
        cli_mod.cli,
        [
            "--user",
            "u",
            "--password",
            "p",
            "installation",
            "456",
            "data",
            "--from",
            "2024-04-01",
            "--to",
            "2024-04-02",
            "show",
        ],
    )
    assert shown.exit_code == 0, shown.output
    assert "1.2" in shown.output
    assert "2.3" in shown.output


def test_cli_leg_commands(patched_session: LoopbackServer):
    leg_detail = {
        "legId": "leg-1",
        "basisInfo": {"description": "Solar LEG"},
        "kpi": {
            "numberOfParticipants": 2,
            "sumModulePower": 30.0,
            "sumConnectionPower": 50.0,
            "qualified": True,
            "reductionRateOfGridFees": 40.0,
        },
        "meteringPointStatusList": [
            {"meteringPointId": "CH1", "businessPartnerId": "BP1", "participantStatus": "AUSSTEHENDE_GENEHMIGUNG"},
            {"meteringPointId": "CH2", "businessPartnerId": "BP2", "participantStatus": "AKTIV"},
        ],
        "meteringPointList": [
            {
                "meteringPointId": "CH1",
                "businessPartnerId": "BP1",
                "specifications": {"producer": True, "modulePower": 12.5, "connectionPower": 0.0, "trafostation": "T1"},
                "ort": {"locationStreet": "Sonnenweg", "locationHousenumber": "5"},
            }
        ],
        "gpartCommonData": [
            {
                "gpart": "BP1",
                "name": {"namePerson": {"firstNamePerson1": "Ada", "lastNamePerson1": "Lovelace"}},
                "communicationData": {"email": "ada@example.ch"},
            }
        ],
        "invitations": [
            {"email": "a@example.ch", "createdAt": "2024-01-01", "redeemedAt": "2024-01-02"},
            {"email": "b@example.ch", "createdAt": "2024-01-03", "revokedAt": "2024-01-04"},
            {"email": "c@example.ch", "createdAt": "2024-01-05", "declinedAt": "2024-01-06"},
            {"email": "d@example.ch", "createdAt": "2024-01-07"},
        ],
    }
    patched_session.add_rule(
        "GET",
        "/api/portal-services/leg-manager-dashboard/v1/leg-headers",
        json_data={"legHeaders": [{"legId": "leg-1", "description": "Solar LEG"}]},
    )
    patched_session.add_rule(
        "GET",
        "/api/portal-services/leg-manager-dashboard/v1/leg-details/leg-1",
        json_data={"legDetails": leg_detail},
    )
    patched_session.add_rule("GET", "/api/portal-services/csrf/v1/token", json_data={"token": "csrf"})
    patched_session.add_rule(
        "POST",
        "/api/portal-services/leg-manager-dashboard/v1/leg-accept-meteringpoint",
        status=204,
    )
    patched_session.add_rule("POST", "/api/portal-services/leg-manager-dashboard/v1/invitation/submit", status=204)

    runner = CliRunner()
    base = ["--user", "u", "--password", "p"]

    res_legs = runner.invoke(cli_mod.cli, [*base, "legs", "--trafo"])
    assert res_legs.exit_code == 0, res_legs.output
    assert "Solar LEG" in res_legs.output
    assert "T1" in res_legs.output

    res_show = runner.invoke(cli_mod.cli, [*base, "leg", "leg-1", "show"])
    assert res_show.exit_code == 0, res_show.output
    assert "Ada Lovelace" in res_show.output

    res_accept_ok = runner.invoke(cli_mod.cli, [*base, "leg", "leg-1", "accept", "CH1"])
    assert res_accept_ok.exit_code == 0, res_accept_ok.output
    assert "Metering point accepted!" in res_accept_ok.output

    res_accept_wrong_state = runner.invoke(cli_mod.cli, [*base, "leg", "leg-1", "accept", "CH2"])
    assert res_accept_wrong_state.exit_code != 0
    assert "AUSSTEHENDE_GENEHMIGUNG" in res_accept_wrong_state.output

    res_accept_missing = runner.invoke(cli_mod.cli, [*base, "leg", "leg-1", "accept", "CH999"])
    assert res_accept_missing.exit_code != 0
    assert "not found" in res_accept_missing.output

    res_invites_show = runner.invoke(cli_mod.cli, [*base, "leg", "leg-1", "invites", "show"])
    assert res_invites_show.exit_code == 0, res_invites_show.output
    for status in ("Redeemed", "Revoked", "Declined", "Unknown"):
        assert status in res_invites_show.output

    res_invites_send = runner.invoke(
        cli_mod.cli,
        [*base, "leg", "leg-1", "invites", "send", "--subject", "Hi", "--body", "Join", "x@example.ch"],
    )
    assert res_invites_send.exit_code == 0, res_invites_send.output
    assert "Invitations sent" in res_invites_send.output


def test_cli_debug_flag(patched_session: LoopbackServer):
    patched_session.add_rule(
        "GET",
        "/api/portal-services/leg-manager-dashboard/v1/leg-headers",
        json_data={"legHeaders": []},
    )
    result = CliRunner().invoke(cli_mod.cli, ["--debug", "--user", "u", "--password", "p", "legs"])
    assert result.exit_code == 0, result.output


def test_cli_totp_from_flag_and_config(
    patched_session: LoopbackServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli_mod, "user_config_dir", lambda *_a, **_kw: str(tmp_path / "uconf"))
    monkeypatch.setattr(cli_mod, "site_config_dir", lambda *_a, **_kw: str(tmp_path / "sconf"))
    monkeypatch.setattr("ekzexport.session.time.time", lambda: 1700000000.0)

    runner = CliRunner()
    secret1 = pyotp.random_base32(length=32)
    spaced_secret1 = " ".join(secret1[i : i + 4] for i in range(0, len(secret1), 4))
    secret2 = pyotp.random_base32(length=32)

    # All 3 CLI flags skip reading ekzexport.json (even if it contains invalid JSON)
    # and never make HTTP requests.
    (tmp_path / "ekzexport.json").write_text("{not valid json", encoding="utf-8")
    res_all_flags = runner.invoke(cli_mod.cli, ["--user", "u", "--password", "p", "--otp", spaced_secret1, "totp"])
    assert res_all_flags.exit_code == 0, res_all_flags.output
    code1 = res_all_flags.stdout.strip()
    assert len(code1) == 6 and code1.isdigit()
    assert code1 == pyotp.TOTP(secret1).at(1700000000)
    assert "Valid for 10s" in res_all_flags.stderr
    assert patched_session.requests == []

    # Invalid base32 secret fails cleanly
    res_invalid = runner.invoke(cli_mod.cli, ["--user", "u", "--password", "p", "--otp", "NOT_VALID!!!", "totp"])
    assert res_invalid.exit_code != 0
    assert "Invalid OTP secret" in res_invalid.output

    # Missing OTP secret fails cleanly when user/password are supplied and config has no otp
    (tmp_path / "ekzexport.json").write_text(json.dumps({"user": "u", "password": "p"}), encoding="utf-8")
    res_missing = runner.invoke(cli_mod.cli, ["--user", "u", "--password", "p", "totp"])
    assert res_missing.exit_code != 0
    assert "no token was provided" in res_missing.output

    # Full config file works with no CLI flags
    (tmp_path / "ekzexport.json").write_text(
        json.dumps({"user": "u", "password": "p", "otp": secret2}),
        encoding="utf-8",
    )
    res_cfg = runner.invoke(cli_mod.cli, ["totp"])
    assert res_cfg.exit_code == 0, res_cfg.output
    assert res_cfg.stdout.strip() == pyotp.TOTP(secret2).at(1700000000)

    # CLI --otp merges with user/password from config and takes precedence over config otp
    res_override = runner.invoke(cli_mod.cli, ["--otp", spaced_secret1, "totp"])
    assert res_override.exit_code == 0, res_override.output
    assert res_override.stdout.strip() == pyotp.TOTP(secret1).at(1700000000)
    assert patched_session.requests == []
