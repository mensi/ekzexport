import binascii
import logging
import time
from collections.abc import Sequence
from datetime import datetime, timedelta
from functools import cached_property
from urllib.parse import urljoin

import pyotp
import requests
from bs4 import BeautifulSoup, Tag

from .apitypes import (
    ConsumptionData,
    InstallationData,
    InstallationSelectionData,
    LegDetails,
    LegHeader,
)
from .exceptions import AuthenticationError, MaintenanceError

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://my.ekz.ch"
DEFAULT_TIMEOUT = 90.0
HTML_HEADERS = {"Accept": "text/html,application/xhtml+xml,application/xml"}
JSON_HEADERS = {"Accept": "application/json, text/plain, */*"}


def _get_form_action(form: Tag) -> str:
    action = form.get("action")
    if not isinstance(action, str) or not action:
        raise AuthenticationError("Form action attribute missing or invalid")
    return action


def _summarize_forms(html: str) -> list[dict[str, object]]:
    """Build a credential-safe summary of HTML forms for debug logging."""
    soup = BeautifulSoup(html, "html.parser")
    summaries: list[dict[str, object]] = []
    for form in soup.select("form"):
        fields: list[dict[str, object]] = []
        for elem in form.select("input, button"):
            field_type = elem.get("type")
            entry: dict[str, object] = {
                "tag": elem.name,
                "type": field_type,
                "name": elem.get("name"),
            }
            if field_type != "password" and elem.get("value") is not None:
                entry["value"] = elem.get("value")
            if elem.name == "button":
                text = elem.get_text(strip=True)
                if text:
                    entry["text"] = text
            fields.append(entry)
        summaries.append(
            {
                "id": form.get("id"),
                "action": form.get("action"),
                "method": form.get("method"),
                "fields": fields,
            }
        )
    return summaries


class Session:
    """Represents a session with the EKZ API."""

    def __init__(
        self,
        username: str,
        password: str,
        token: str = "",
        login_immediately: bool = False,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        self._base_url = base_url
        self._timeout = timeout
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "ekzexport"})
        self._username = username
        self._password = password
        self._token = token.strip().replace(" ", "")
        self._login_immediately = login_immediately
        self._logged_in = False
        # Start with a last successful login far in the past, so any invalidation triggers.
        self._last_successful_login = datetime.now() - timedelta(days=1000)

    def __enter__(self):
        if self._login_immediately:
            self._ensure_logged_in()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        try:
            if self._logged_in:
                r = self._session.post(
                    f"{self._base_url}/logout",
                    headers=HTML_HEADERS,
                    data={"_csrf": self.get_csrf_token()},
                    timeout=self._timeout,
                )
                r.raise_for_status()
        finally:
            self._session.close()

    def _ensure_logged_in(self):
        if self._logged_in:
            return
        self._perform_login()

    def _perform_login(self):
        # Reset the login status to ensure we're not marked as logged in if we bail out early in this function
        self._logged_in = False

        # We need to use a page that works for everyone and is reasonably fast to load.
        # /startseite appears to be really slow for some accounts, so that is not a good choice.
        # /verbrauch used to be what we used but for pure LEG managers without a metering point that returns 403
        # so /nutzerdaten it is, even if we don't actually care about the user data.
        r = self._session.get(f"{self._base_url}/nutzerdaten/", headers=HTML_HEADERS, timeout=self._timeout)
        r.raise_for_status()

        # Find the login form and get the action URL, so we can submit credentials.
        soup = BeautifulSoup(r.text, "html.parser")
        loginform = soup.select("form[id=kc-form-login]")
        if not loginform:
            if "Es tut uns leid" in r.text or "Systemunterbruch" in r.text:
                raise MaintenanceError("myEKZ appears to be offline for maintenance")
            raise AuthenticationError("Login form not found on page")
        authurl = urljoin(r.url, _get_form_action(loginform[0]))
        logger.debug("Submitting credentials to %s", authurl)

        r = self._session.post(
            authurl,
            data={"username": self._username, "password": self._password},
            timeout=self._timeout,
        )
        r.raise_for_status()

        # There are a few options what can happen at this point:
        # - If 2FA is enabled, we will have been redirected to a page which will ask for the second factor
        # - If 2FA is disabled, every once in a while myEKZ will ask for our mobile number on:
        #   https://login.ekz.ch/auth/realms/myEKZ/login-actions/required-action?
        #     execution=ensu_mobile_number_config&client_id=cos-myekz-webapp&tab_id=<alnum>
        #   To skip, mobile_number=&cancel=Sp%C3%A4ter+einrichten is POSTed to
        #   https://login.ekz.ch/auth/realms/myEKZ/login-actions/required-action?
        #     session_code=<alnum>&execution=ensu_mobile_number_config&client_id=cos-myekz-webapp&tab_id=<alnum>
        target_url = f"{self._base_url}/nutzerdaten/"
        if r.url != target_url:
            logger.debug("Login step landed at %s (status=%s)", r.url, r.status_code)

        if "ensu_mobile_number_config" in r.url:
            # Just get the form action and submit the cancellation to skip...
            soup = BeautifulSoup(r.text, "html.parser")
            mobileform = soup.select("form")
            if not mobileform:
                raise AuthenticationError("Didn't find mobile phone number entry on: " + r.url)
            mobileurl = urljoin(r.url, _get_form_action(mobileform[0]))
            if "ensu_mobile_number_config" not in mobileurl:
                raise AuthenticationError("Unexpected mobile phone number entry URL: " + mobileurl)
            logger.debug("Skipping mobile number config via POST to %s", mobileurl)
            r = self._session.post(
                mobileurl,
                data={"mobile_number": "", "cancel": "Später einrichten"},
                timeout=self._timeout,
            )
            r.raise_for_status()

        elif "auth/realms/myEKZ/login-actions/authenticate" in r.url:
            # If we did not get redirected away now, we're being asked for
            # a second factor, either SMS code or OTP.
            soup = BeautifulSoup(r.text, "html.parser")
            smsform = soup.select("form[id=kc-sms-code-login-form]")
            otpform = soup.select("form[id=kc-otp-login-form]")
            if smsform:
                authurl = urljoin(r.url, _get_form_action(smsform[0]))
                logger.debug("Submitting SMS 2FA code to %s", authurl)
                code = input("Enter 2FA code (wait for SMS): ")
                r = self._session.post(authurl, data={"code": code}, timeout=self._timeout)
                r.raise_for_status()
            elif otpform:
                code, _ = self.generate_totp()
                authurl = urljoin(r.url, _get_form_action(otpform[0]))
                logger.debug("Submitting OTP 2FA code to %s", authurl)
                r = self._session.post(
                    authurl,
                    data={"otp": code},
                    timeout=self._timeout,
                )
                r.raise_for_status()
            elif "Es tut uns leid" in r.text or "Systemunterbruch" in r.text:
                raise MaintenanceError("myEKZ appears to be offline for maintenance")
            else:
                logger.debug("Unhandled auth page forms at %s: %s", r.url, _summarize_forms(r.text))
                raise AuthenticationError("myEKZ auth expects something we can't handle.")

        # Finally, if we're successfully logged in, we should be back at the original URL we requested
        if r.url != target_url:
            logger.debug("Unhandled login page at %s (forms=%s)", r.url, _summarize_forms(r.text))
            raise AuthenticationError(f"Unable to login. Ended up at {r.url} instead of {target_url}")

        self._logged_in = True
        self._last_successful_login = datetime.now()

    def _call_with_autologin(self, func, *args, **kwargs) -> requests.Response:
        """Call func while handling redirects to the login flow.

        Using this function makes the request more robust regarding session timeouts, as it
        transparently logs in again when encountering a redirect to the login form or an error."""
        # Do not follow redirects, otherwise we can't detect the login
        kwargs["allow_redirects"] = False
        kwargs.setdefault("timeout", self._timeout)
        response = func(*args, **kwargs)
        if response.status_code == 302 and "login" in response.headers.get("Location", ""):
            self._perform_login()
            return func(*args, **kwargs)
        elif response.status_code == 500 and self._last_successful_login < datetime.now() - timedelta(minutes=10):
            # It looks like API methods just return a 500 with an invalid login state in the session,
            # so make sure we're logged in. We however do not want to blindly log in and retry if we do
            # have a valid, logged-in session, as there could also be genuine 500 errors, and we don't want
            # to hammer the API in that case.
            self._perform_login()
            return func(*args, **kwargs)
        return response

    def get(self, *args, **kwargs) -> requests.Response:
        return self._call_with_autologin(self._session.get, *args, **kwargs)

    def post(self, *args, **kwargs) -> requests.Response:
        return self._call_with_autologin(self._session.post, *args, **kwargs)

    def _get_portal_services_json(self, suffix: str):
        r = self.get(f"{self._base_url}/api/portal-services/{suffix}", headers=JSON_HEADERS)
        r.raise_for_status()
        return r.json()

    def get_csrf_token(self) -> str:
        return self._get_portal_services_json("csrf/v1/token")["token"]

    def _post_portal_services_json(self, suffix: str, data: dict):
        csrf = self.get_csrf_token()
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "X-CSRF-TOKEN": csrf,
        }
        r = self.post(f"{self._base_url}/api/portal-services/{suffix}", headers=headers, json=data)
        r.raise_for_status()
        if r.content:
            return r.json()
        return None

    @cached_property
    def installation_selection_data(self) -> InstallationSelectionData:
        return self._get_portal_services_json(
            "consumption-view/v1/installation-selection-data?installationVariant=CONSUMPTION"
        )

    def get_installation_data(self, installation_id: str) -> InstallationData:
        return self._get_portal_services_json(f"consumption-view/v1/installation-data?installationId={installation_id}")

    def get_consumption_data(
        self,
        installation_id: str,
        data_type: str,
        date_from: str,
        date_to: str,
    ) -> ConsumptionData:
        return self._get_portal_services_json(
            f"consumption-view/v1/consumption-data"
            f"?installationId={installation_id}&from={date_from}&to={date_to}&type={data_type}"
        )

    def get_legs(self) -> list[LegHeader]:
        return self._get_portal_services_json("leg-manager-dashboard/v1/leg-headers")["legHeaders"]

    def get_leg_detail(self, leg_id: str) -> LegDetails:
        return self._get_portal_services_json(f"leg-manager-dashboard/v1/leg-details/{leg_id}")["legDetails"]

    def accept_leg_meteringpoint(self, leg_id: str, meteringpoint_id: str, businesspartner_id: str) -> None:
        self._post_portal_services_json(
            "leg-manager-dashboard/v1/leg-accept-meteringpoint",
            {
                "legId": leg_id,
                "businessPartnerId": businesspartner_id,
                "meteringPointId": meteringpoint_id,
            },
        )

    def send_leg_invites(self, leg_id: str, emails: Sequence[str], subject: str, body: str) -> None:
        emails_str = "; ".join(e.strip() for e in emails)
        self._post_portal_services_json(
            "leg-manager-dashboard/v1/invitation/submit",
            {
                "legId": leg_id,
                "emailAddresses": emails_str,
                "subject": subject,
                "body": body,
            },
        )

    def generate_totp(self, at_time: float | None = None) -> tuple[str, int]:
        """Generate the current 6-digit TOTP code and remaining validity in seconds."""
        if not self._token:
            raise AuthenticationError("OTP is enabled but no token was provided")
        now = time.time() if at_time is None else at_time
        try:
            totp = pyotp.TOTP(self._token)
            code = totp.at(int(now))
        except (binascii.Error, ValueError) as e:
            raise AuthenticationError(f"Invalid OTP secret: {e}") from e
        remaining = int(totp.interval - (now % totp.interval))
        return code, remaining
