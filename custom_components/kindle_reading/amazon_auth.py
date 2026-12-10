"""Long-lived Amazon sign-in through device registration.

Pasted browser cookies stop working after about two weeks. Apps that stay
signed in (the Audible and Alexa apps, and Home Assistant's Alexa Media
Player through alexapy) instead register a device on the Amazon account
once. Registration returns a refresh token that lasts until the device is
removed from the account, and that token can be swapped for fresh website
cookies whenever they are needed.

The flow here:

1. ``build_login_url`` makes an Amazon sign-in link. The person signs in in
   their own browser (password and 2FA never pass through Home Assistant).
   Amazon then lands on a ``/ap/maplanding`` page whose address holds a
   one-time authorization code.
2. ``async_register_device`` swaps that code for a refresh token plus a
   first set of website cookies.
3. ``async_exchange_cookies`` mints fresh cookies from the refresh token.
4. ``async_deregister`` removes the device again.

The device profile is the one the Audible iPhone app uses, as the
open-source audible library does, because Amazon is known to accept it.
The device shows up in the account's device list as an Audible app.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import logging
import secrets
import string
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

from curl_cffi.requests import AsyncSession

from .api import KindleAuthError, KindleError

_LOGGER = logging.getLogger(__name__)

TIMEOUT = 30

DEVICE_TYPE = "A2CZJZGLK2JJVM"
APP_NAME = "Audible"
APP_VERSION = "4.60"
OS_VERSION = "26.2"
SOFTWARE_VERSION = "46000856"

# region -> (Amazon top-level domain, sign-in country code, marketplace id)
MARKETPLACES: dict[str, tuple[str, str, str]] = {
    "uk": ("co.uk", "uk", "A2I9A3Q2GNFNGQ"),
    "us": ("com", "us", "AF2M0KC94RCEA"),
    "ca": ("ca", "ca", "A2CQZ5RBY40XE"),
    "de": ("de", "de", "AN7V1F1VY261K"),
    "fr": ("fr", "fr", "A2728XDNODOQ8T"),
    "es": ("es", "es", "ALMIKO4SZCSAR"),
    "it": ("it", "it", "A2N7FU2W2BU2ZC"),
    "au": ("com.au", "au", "AN7EY7DTAW63G"),
    "in": ("in", "in", "AJO3FBRUE6J4S"),
    "jp": ("co.jp", "jp", "A1QAP3MOU4173J"),
}


@dataclass
class LoginRequest:
    """What is needed to finish a sign-in started with build_login_url."""

    url: str
    code_verifier: str
    serial: str


@dataclass
class Registration:
    """Result of registering Home Assistant as a device."""

    refresh_token: str
    cookies: dict[str, str]
    device_name: str | None


def _tld(region: str) -> str:
    return MARKETPLACES[region][0]


def _new_serial() -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(40))


def _client_id(serial: str) -> str:
    return f"{serial}#{DEVICE_TYPE}".encode().hex()


def build_login_url(region: str) -> LoginRequest:
    """A sign-in link for the person to open in their own browser."""
    tld, country, marketplace = MARKETPLACES[region]
    serial = _new_serial()
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    params = {
        "openid.oa2.response_type": "code",
        "openid.oa2.code_challenge_method": "S256",
        "openid.oa2.code_challenge": challenge,
        "openid.return_to": f"https://www.amazon.{tld}/ap/maplanding",
        "openid.assoc_handle": f"amzn_audible_ios_{country}",
        "openid.identity": "http://specs.openid.net/auth/2.0/identifier_select",
        "pageId": "amzn_audible_ios",
        "accountStatusPolicy": "P1",
        "openid.claimed_id": "http://specs.openid.net/auth/2.0/identifier_select",
        "openid.mode": "checkid_setup",
        "openid.ns.oa2": "http://www.amazon.com/ap/ext/oauth/2",
        "openid.oa2.client_id": f"device:{_client_id(serial)}",
        "openid.ns.pape": "http://specs.openid.net/extensions/pape/1.0",
        "marketPlaceId": marketplace,
        "openid.oa2.scope": "device_auth_access",
        "forceMobileLayout": "true",
        "openid.ns": "http://specs.openid.net/auth/2.0",
        "openid.pape.max_auth_age": "0",
    }
    return LoginRequest(
        url=f"https://www.amazon.{tld}/ap/signin?{urlencode(params)}",
        code_verifier=verifier,
        serial=serial,
    )


def parse_authorization_code(pasted: str) -> str | None:
    """Pull the authorization code out of the pasted maplanding address."""
    text = pasted.strip()
    if not text:
        return None
    query = urlparse(text).query if "?" in text else text
    codes = parse_qs(query).get("openid.oa2.authorization_code")
    return codes[0] if codes else None


def _cookie_dict(raw: Any) -> dict[str, str]:
    """[{"Name": "x", "Value": "\\"y\\""}, ...] (or {domain: [...]}) -> {"x": "y"}."""
    items: list[Any] = []
    if isinstance(raw, dict):
        for value in raw.values():
            if isinstance(value, list):
                items.extend(value)
    elif isinstance(raw, list):
        items = raw
    cookies: dict[str, str] = {}
    for item in items:
        if isinstance(item, dict) and item.get("Name") and item.get("Value") is not None:
            cookies[item["Name"]] = str(item["Value"]).replace('"', "")
    return cookies


async def _post(url: str, **kwargs: Any) -> tuple[int, Any]:
    async with AsyncSession() as session:
        try:
            resp = await session.post(url, timeout=TIMEOUT, **kwargs)
        except Exception as err:  # curl_cffi raises its own error types
            raise KindleError(f"Request failed: {type(err).__name__}") from err
    try:
        body = resp.json()
    except ValueError:
        body = None
    return resp.status_code, body


async def async_register_device(region: str, code: str, login: LoginRequest) -> Registration:
    """Swap the one-time code for a refresh token and first cookies."""
    tld = _tld(region)
    body = {
        "requested_token_type": [
            "bearer",
            "mac_dms",
            "website_cookies",
            "store_authentication_cookie",
        ],
        "cookies": {"website_cookies": [], "domain": f".amazon.{tld}"},
        "registration_data": {
            "domain": "Device",
            "app_version": APP_VERSION,
            "device_serial": login.serial,
            "device_type": DEVICE_TYPE,
            "device_name": (
                "%FIRST_NAME%%FIRST_NAME_POSSESSIVE_STRING%%DUPE_STRATEGY_1ST%"
                "Audible for iPhone"
            ),
            "os_version": OS_VERSION,
            "software_version": SOFTWARE_VERSION,
            "device_model": "iPhone",
            "app_name": APP_NAME,
        },
        "auth_data": {
            "client_id": _client_id(login.serial),
            "authorization_code": code,
            "code_verifier": login.code_verifier,
            "code_algorithm": "SHA-256",
            "client_domain": "DeviceLegacy",
        },
        "requested_extensions": ["device_info", "customer_info"],
    }
    status, data = await _post(f"https://api.amazon.{tld}/auth/register", json=body)
    try:
        success = data["response"]["success"]
        tokens = success["tokens"]
        refresh_token = tokens["bearer"]["refresh_token"]
    except (KeyError, TypeError) as err:
        _LOGGER.debug("Device registration failed: HTTP %s", status)
        raise KindleAuthError(f"Device registration failed (HTTP {status})") from err
    device_name = (success.get("extensions") or {}).get("device_info", {}).get("device_name")
    return Registration(
        refresh_token=refresh_token,
        cookies=_cookie_dict(tokens.get("website_cookies")),
        device_name=device_name,
    )


async def async_exchange_cookies(region: str, refresh_token: str) -> dict[str, str]:
    """Fresh website cookies for the store, minted from the refresh token."""
    tld = _tld(region)
    form = {
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "source_token": refresh_token,
        "requested_token_type": "auth_cookies",
        "source_token_type": "refresh_token",
        "domain": f".amazon.{tld}",
    }
    status, data = await _post(f"https://www.amazon.{tld}/ap/exchangetoken/cookies", data=form)
    if status in (400, 401, 403):
        # The device was removed from the account, or the token was revoked.
        raise KindleAuthError(f"Cookie exchange refused (HTTP {status})")
    try:
        cookies = _cookie_dict(data["response"]["tokens"]["cookies"])
    except (KeyError, TypeError) as err:
        raise KindleError(f"Cookie exchange failed (HTTP {status})") from err
    if not cookies:
        raise KindleError("Cookie exchange returned no cookies")
    return cookies


async def _async_access_token(region: str, refresh_token: str) -> str:
    form = {
        "app_name": APP_NAME,
        "app_version": APP_VERSION,
        "source_token": refresh_token,
        "requested_token_type": "access_token",
        "source_token_type": "refresh_token",
    }
    status, data = await _post(f"https://api.amazon.{_tld(region)}/auth/token", data=form)
    if status != 200 or not isinstance(data, dict) or "access_token" not in data:
        raise KindleAuthError(f"Access token refresh failed (HTTP {status})")
    return data["access_token"]


async def async_deregister(region: str, refresh_token: str) -> None:
    """Remove this device from the Amazon account (only this one)."""
    access_token = await _async_access_token(region, refresh_token)
    status, _ = await _post(
        f"https://api.amazon.{_tld(region)}/auth/deregister",
        json={"deregister_all_existing_accounts": False},
        headers={"x-amz-access-token": access_token},
    )
    if status != 200:
        raise KindleError(f"Deregister failed (HTTP {status})")
