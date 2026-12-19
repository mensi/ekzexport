from datetime import datetime

import pyotp
import pytest
import requests

from ekzexport import AuthenticationError, MaintenanceError, Session
from tests.conftest import LoopbackServer


def _add_login_flow(
    server: LoopbackServer,
    *,
    post_login_status: int = 302,
    post_login_location: str | None = None,
    post_login_html: str | None = None,
) -> None:
    server.add_rule(
        "GET",
        "/nutzerdaten/",
        status=200,
        html=f'<form id="kc-form-login" action="{server.base_url}/auth/login"></form>',
        once=True,
    )
    if post_login_location is not None:
        server.add_rule(
            "POST",
            "/auth/login",
            status=post_login_status,
            headers={"Location": post_login_location},
            once=True,
        )
    else:
        server.add_rule(
            "POST",
            "/auth/login",
            status=post_login_status,
            html=post_login_html or "",
            once=True,
        )


def test_login_success_and_logout_context_manager(mock_server: LoopbackServer):
    _add_login_flow(mock_server, post_login_location=f"{mock_server.base_url}/nutzerdaten/")
    mock_server.add_rule("GET", "/nutzerdaten/", status=200, html="<html>ok</html>")
    mock_server.add_rule("GET", "/api/portal-services/csrf/v1/token", json_data={"token": "csrf-logout"})
    mock_server.add_rule("POST", "/logout", status=200)

    with Session("testuser", "secret", login_immediately=True, base_url=mock_server.base_url) as s:
        assert s._logged_in is True

    logout_req = mock_server.requests[-1]
    assert logout_req.method == "POST"
    assert logout_req.path == "/logout"
    assert logout_req.form == {"_csrf": ["csrf-logout"]}


@pytest.mark.parametrize("marker", ["Es tut uns leid", "Systemunterbruch"])
def test_login_maintenance_detected(mock_server: LoopbackServer, marker: str):
    mock_server.add_rule("GET", "/nutzerdaten/", status=200, html=f"<html>{marker}</html>")

    s = Session("testuser", "secret", base_url=mock_server.base_url)
    with pytest.raises(MaintenanceError, match="offline for maintenance"):
        s._perform_login()


def test_login_missing_form_raises_authentication_error(mock_server: LoopbackServer):
    mock_server.add_rule("GET", "/nutzerdaten/", status=200, html="<html>unexpected page</html>")

    s = Session("testuser", "secret", base_url=mock_server.base_url)
    with pytest.raises(AuthenticationError, match="Login form not found"):
        s._perform_login()


def test_login_missing_form_action_raises_authentication_error(mock_server: LoopbackServer):
    mock_server.add_rule("GET", "/nutzerdaten/", status=200, html='<form id="kc-form-login"></form>')

    s = Session("testuser", "secret", base_url=mock_server.base_url)
    with pytest.raises(AuthenticationError, match="Form action attribute"):
        s._perform_login()


def test_login_skips_mobile_number_nag(mock_server: LoopbackServer):
    nag_url = f"{mock_server.base_url}/auth/required-action?execution=ensu_mobile_number_config"
    _add_login_flow(mock_server, post_login_location=nag_url)
    mock_server.add_rule(
        "GET",
        "/auth/required-action",
        status=200,
        html=f'<form action="{nag_url}"></form>',
    )
    mock_server.add_rule(
        "POST",
        "/auth/required-action",
        status=302,
        headers={"Location": f"{mock_server.base_url}/nutzerdaten/"},
    )
    mock_server.add_rule("GET", "/nutzerdaten/", status=200, html="<html>ok</html>")

    s = Session("testuser", "secret", base_url=mock_server.base_url)
    s._perform_login()
    assert s._logged_in is True

    nag_post = next(r for r in mock_server.requests if r.method == "POST" and r.path == "/auth/required-action")
    assert nag_post.form == {"mobile_number": [""], "cancel": ["Später einrichten"]}


def test_login_mobile_nag_missing_form_and_bad_url(mock_server: LoopbackServer):
    nag_url = f"{mock_server.base_url}/auth/required-action?execution=ensu_mobile_number_config"
    _add_login_flow(mock_server, post_login_location=nag_url)
    mock_server.add_rule("GET", "/auth/required-action", status=200, html="<html>no form</html>", once=True)

    s = Session("testuser", "secret", base_url=mock_server.base_url)
    with pytest.raises(AuthenticationError, match="Didn't find mobile phone number entry"):
        s._perform_login()

    _add_login_flow(mock_server, post_login_location=nag_url)
    mock_server.add_rule("GET", "/auth/required-action", status=200, html='<form action="/other"></form>', once=True)
    with pytest.raises(AuthenticationError, match="Unexpected mobile phone number entry URL"):
        s._perform_login()


def test_login_totp_2fa(mock_server: LoopbackServer):
    secret = pyotp.random_base32()
    spaced_secret = " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))
    auth_page = f"{mock_server.base_url}/auth/realms/myEKZ/login-actions/authenticate"

    _add_login_flow(mock_server, post_login_location=auth_page)
    mock_server.add_rule(
        "GET",
        "/auth/realms/myEKZ/login-actions/authenticate",
        status=200,
        html=f'<form id="kc-otp-login-form" action="{mock_server.base_url}/auth/otp"></form>',
    )
    mock_server.add_rule(
        "POST",
        "/auth/otp",
        status=302,
        headers={"Location": f"{mock_server.base_url}/nutzerdaten/"},
    )
    mock_server.add_rule("GET", "/nutzerdaten/", status=200, html="<html>ok</html>")

    s = Session("testuser", "secret", token=spaced_secret, base_url=mock_server.base_url)
    s._perform_login()
    assert s._logged_in is True

    otp_post = next(r for r in mock_server.requests if r.path == "/auth/otp")
    assert otp_post.form["otp"][0].isdigit()
    assert len(otp_post.form["otp"][0]) == 6


def test_login_debug_logs_sanitized_forms(
    mock_server: LoopbackServer,
    caplog: pytest.LogCaptureFixture,
):
    auth_page = f"{mock_server.base_url}/auth/realms/myEKZ/login-actions/authenticate"
    _add_login_flow(mock_server, post_login_location=auth_page)
    mock_server.add_rule(
        "GET",
        "/auth/realms/myEKZ/login-actions/authenticate",
        status=200,
        html=(
            '<form id="unknown" action="/x">'
            '<input type="password" name="pw" value="topsecret">'
            '<button name="go">Continue</button>'
            "</form>"
        ),
    )

    s = Session("testuser", "secret", base_url=mock_server.base_url)
    with (
        caplog.at_level("DEBUG", logger="ekzexport.session"),
        pytest.raises(AuthenticationError, match="can't handle"),
    ):
        s._perform_login()

    assert "Continue" in caplog.text
    assert "topsecret" not in caplog.text


def test_login_totp_without_token_raises(mock_server: LoopbackServer):
    auth_page = f"{mock_server.base_url}/auth/realms/myEKZ/login-actions/authenticate"
    _add_login_flow(mock_server, post_login_location=auth_page)
    mock_server.add_rule(
        "GET",
        "/auth/realms/myEKZ/login-actions/authenticate",
        status=200,
        html='<form id="kc-otp-login-form" action="/auth/otp"></form>',
    )

    s = Session("testuser", "secret", token="", base_url=mock_server.base_url)
    with pytest.raises(AuthenticationError, match="no token was provided"):
        s._perform_login()


def test_login_sms_2fa(mock_server: LoopbackServer, monkeypatch: pytest.MonkeyPatch):
    auth_page = f"{mock_server.base_url}/auth/realms/myEKZ/login-actions/authenticate"
    _add_login_flow(mock_server, post_login_location=auth_page)
    mock_server.add_rule(
        "GET",
        "/auth/realms/myEKZ/login-actions/authenticate",
        status=200,
        html=f'<form id="kc-sms-code-login-form" action="{mock_server.base_url}/auth/sms"></form>',
    )
    mock_server.add_rule(
        "POST",
        "/auth/sms",
        status=302,
        headers={"Location": f"{mock_server.base_url}/nutzerdaten/"},
    )
    mock_server.add_rule("GET", "/nutzerdaten/", status=200, html="<html>ok</html>")
    monkeypatch.setattr("builtins.input", lambda _prompt: "654321")

    s = Session("testuser", "secret", base_url=mock_server.base_url)
    s._perform_login()

    sms_post = next(r for r in mock_server.requests if r.path == "/auth/sms")
    assert sms_post.form == {"code": ["654321"]}


def test_login_auth_page_maintenance_and_unknown_form(mock_server: LoopbackServer):
    auth_page = f"{mock_server.base_url}/auth/realms/myEKZ/login-actions/authenticate"
    _add_login_flow(mock_server, post_login_location=auth_page)
    mock_server.add_rule(
        "GET",
        "/auth/realms/myEKZ/login-actions/authenticate",
        status=200,
        html="<html>Systemunterbruch</html>",
        once=True,
    )

    s = Session("testuser", "secret", base_url=mock_server.base_url)
    with pytest.raises(MaintenanceError):
        s._perform_login()

    _add_login_flow(mock_server, post_login_location=auth_page)
    mock_server.add_rule(
        "GET",
        "/auth/realms/myEKZ/login-actions/authenticate",
        status=200,
        html="<html><form id='unknown'></form></html>",
        once=True,
    )
    with pytest.raises(AuthenticationError, match="can't handle"):
        s._perform_login()


def test_login_unexpected_final_url_raises(mock_server: LoopbackServer):
    _add_login_flow(mock_server, post_login_location=f"{mock_server.base_url}/unexpected")
    mock_server.add_rule("GET", "/unexpected", status=200, html="<html>wrong</html>")

    s = Session("testuser", "secret", base_url=mock_server.base_url)
    with pytest.raises(AuthenticationError, match="Unable to login"):
        s._perform_login()


def test_autologin_on_302_redirect_to_login(session: Session, mock_server: LoopbackServer):
    mock_server.add_rule(
        "GET",
        "/api/portal-services/leg-manager-dashboard/v1/leg-headers",
        status=302,
        headers={"Location": f"{mock_server.base_url}/auth/login"},
        once=True,
    )
    _add_login_flow(mock_server, post_login_location=f"{mock_server.base_url}/nutzerdaten/")
    mock_server.add_rule("GET", "/nutzerdaten/", status=200, html="<html>ok</html>")
    mock_server.add_rule(
        "GET",
        "/api/portal-services/leg-manager-dashboard/v1/leg-headers",
        status=200,
        json_data={"legHeaders": [{"legId": "L1", "description": "Test LEG"}]},
    )

    legs = session.get_legs()
    assert legs[0]["legId"] == "L1"
    assert session._logged_in is True
    # Logout rule so session fixture __exit__ succeeds cleanly
    mock_server.add_rule("GET", "/api/portal-services/csrf/v1/token", json_data={"token": "t"})
    mock_server.add_rule("POST", "/logout", status=200)


def test_autologin_on_stale_500_but_not_fresh_500(mock_server: LoopbackServer):
    s = Session("testuser", "secret", base_url=mock_server.base_url)
    mock_server.add_rule(
        "GET",
        "/api/portal-services/leg-manager-dashboard/v1/leg-headers",
        status=500,
        once=True,
    )
    _add_login_flow(mock_server, post_login_location=f"{mock_server.base_url}/nutzerdaten/")
    mock_server.add_rule("GET", "/nutzerdaten/", status=200, html="<html>ok</html>")
    mock_server.add_rule(
        "GET",
        "/api/portal-services/leg-manager-dashboard/v1/leg-headers",
        status=200,
        json_data={"legHeaders": []},
        once=True,
    )

    # Initial login timestamp is 1000 days in the past -> retries after login
    assert s.get_legs() == []

    # Now _last_successful_login is recent -> 500 should NOT trigger re-login
    mock_server.add_rule(
        "GET",
        "/api/portal-services/leg-manager-dashboard/v1/leg-headers",
        status=500,
        once=True,
    )
    s._last_successful_login = datetime.now()
    with pytest.raises(requests.HTTPError):
        s.get_legs()
    assert sum(1 for r in mock_server.requests if r.path == "/auth/login") == 1


def test_api_wrappers(session: Session, mock_server: LoopbackServer):
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-selection-data",
        query={"installationVariant": ["CONSUMPTION"]},
        json_data={"contracts": [{"anlage": "A1"}], "eanl": [], "evbs": [], "fkkvkp": [], "commonData": None},
    )
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/installation-data",
        query={"installationId": ["A1"]},
        json_data={"status": [{"property": "VERB_15MIN", "ab": "2024-01-01", "bis": "2024-01-10"}]},
    )
    mock_server.add_rule(
        "GET",
        "/api/portal-services/consumption-view/v1/consumption-data",
        query={"installationId": ["A1"], "from": ["2024-01-01"], "to": ["2024-01-07"], "type": ["PK_VERB_15MIN"]},
        json_data={"seriesHt": None, "seriesNt": None},
    )
    mock_server.add_rule(
        "GET",
        "/api/portal-services/leg-manager-dashboard/v1/leg-details/leg-1",
        json_data={"legDetails": {"legId": "leg-1"}},
    )
    mock_server.add_rule("GET", "/api/portal-services/csrf/v1/token", json_data={"token": "csrf-1"})
    mock_server.add_rule("POST", "/api/portal-services/leg-manager-dashboard/v1/leg-accept-meteringpoint", status=204)

    # installation_selection_data is cached
    assert session.installation_selection_data["contracts"][0]["anlage"] == "A1"
    assert session.installation_selection_data["contracts"][0]["anlage"] == "A1"
    assert (
        sum(
            1
            for r in mock_server.requests
            if r.path == "/api/portal-services/consumption-view/v1/installation-selection-data"
        )
        == 1
    )

    assert session.get_installation_data("A1")["status"][0]["property"] == "VERB_15MIN"
    assert session.get_consumption_data("A1", "PK_VERB_15MIN", "2024-01-01", "2024-01-07")["seriesHt"] is None
    assert session.get_leg_detail("leg-1")["legId"] == "leg-1"

    session.accept_leg_meteringpoint("leg-1", "CH123", "bp-9")
    accept_req = mock_server.requests[-1]
    assert accept_req.json == {
        "legId": "leg-1",
        "businessPartnerId": "bp-9",
        "meteringPointId": "CH123",
    }


def test_send_leg_invites(session: Session, mock_server: LoopbackServer):
    mock_server.add_rule(
        method="GET",
        path="/api/portal-services/csrf/v1/token",
        status=200,
        json_data={"token": "csrf-xyz-123"},
    )
    mock_server.add_rule(
        method="POST",
        path="/api/portal-services/leg-manager-dashboard/v1/invitation/submit",
        status=200,
        json_data={"status": "success"},
    )

    session.send_leg_invites(
        leg_id="leg-101",
        emails=["  user1@example.ch ", "user2@example.ch  "],
        subject="LEG Invitation",
        body="Hello!\nJoin our energy community",
    )

    assert len(mock_server.requests) == 2
    csrf_req, post_req = mock_server.requests

    # Verify CSRF token request
    assert csrf_req.method == "GET"
    assert csrf_req.path == "/api/portal-services/csrf/v1/token"
    assert csrf_req.headers["Accept"] == "application/json, text/plain, */*"
    assert csrf_req.headers["User-Agent"] == "ekzexport"

    # Verify POST invite payload and headers
    assert post_req.method == "POST"
    assert post_req.path == "/api/portal-services/leg-manager-dashboard/v1/invitation/submit"
    assert post_req.headers["Accept"] == "application/json, text/plain, */*"
    assert post_req.headers["Content-Type"] == "application/json"
    assert post_req.headers["X-CSRF-TOKEN"] == "csrf-xyz-123"
    assert post_req.headers["User-Agent"] == "ekzexport"

    expected_payload = {
        "legId": "leg-101",
        "emailAddresses": "user1@example.ch; user2@example.ch",
        "subject": "LEG Invitation",
        "body": "Hello!\nJoin our energy community",
    }
    assert post_req.json == expected_payload


def test_generate_totp():
    secret = pyotp.random_base32(length=32)
    spaced_secret = " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))

    s = Session("u", "p", token=spaced_secret)
    code, remaining = s.generate_totp(at_time=1700000000.0)
    assert code == pyotp.TOTP(secret).at(1700000000)
    assert remaining == 10

    with pytest.raises(AuthenticationError, match="no token was provided"):
        Session("u", "p", token="").generate_totp()

    with pytest.raises(AuthenticationError, match="Invalid OTP secret"):
        Session("u", "p", token="NOT_VALID!!!").generate_totp()
