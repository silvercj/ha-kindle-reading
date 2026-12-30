"""Long-lived Amazon sign-in (device registration), with Amazon mocked out."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

from freezegun.api import FrozenDateTimeFactory
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.kindle_reading import amazon_auth
from custom_components.kindle_reading.amazon_auth import (
    Registration,
    _cookie_dict,
    build_login_url,
    parse_authorization_code,
)
from custom_components.kindle_reading.api import KindleAuthError, KindleClient
from custom_components.kindle_reading.const import DOMAIN

from .test_integration import FakeClient, lib

FRESH = {"session-id": "260-1", "ubid-acbuk": "999", "at-acbuk": "Atza|new", "x-acbuk": "x"}
OLD = {"session-id": "260-0", "ubid-acbuk": "999", "at-acbuk": "Atza|old"}
LANDING = (
    "https://www.amazon.co.uk/ap/maplanding?openid.oa2.authorization_code=ANcode123"
    "&openid.mode=id_res"
)


def test_login_url_and_code():
    login = build_login_url("uk")
    query = parse_qs(urlparse(login.url).query)
    assert login.url.startswith("https://www.amazon.co.uk/ap/signin?")
    assert query["openid.return_to"] == ["https://www.amazon.co.uk/ap/maplanding"]
    assert query["openid.oa2.client_id"][0].startswith("device:")
    assert len(login.serial) == 40 and login.code_verifier
    assert parse_authorization_code(LANDING) == "ANcode123"
    assert parse_authorization_code(f"  {LANDING}\n") == "ANcode123"
    assert parse_authorization_code("https://www.amazon.co.uk/") is None
    assert _cookie_dict({".amazon.co.uk": [{"Name": "a", "Value": '"b"'}]}) == {"a": "b"}


async def _start_sign_in(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"region": "uk"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"method": "sign_in"})
    assert result["step_id"] == "amazon_login"
    assert "amazon.co.uk/ap/signin" in result["description_placeholders"]["url"]
    return result


async def test_sign_in_flow(hass: HomeAssistant):
    result = await _start_sign_in(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"login_url": "nonsense"})
    assert result["errors"] == {"login_url": "invalid_login_url"}

    register = AsyncMock(return_value=Registration("Atnr|refresh", FRESH, "Chris's Audible"))
    with (
        patch("custom_components.kindle_reading.config_flow.async_register_device", register),
        patch.object(KindleClient, "async_get_library", AsyncMock(return_value=lib(1))),
        patch.object(KindleClient, "async_get_progress", AsyncMock()),
        patch("custom_components.kindle_reading.async_setup_entry", AsyncMock(return_value=True)),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"login_url": LANDING})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert register.call_args.args[1] == "ANcode123"
    assert result["data"]["refresh_token"] == "Atnr|refresh"
    assert result["data"]["cookies"] == FRESH
    assert result["data"]["cookies_refreshed"]


async def test_sign_in_refused_gives_new_link(hass: HomeAssistant):
    result = await _start_sign_in(hass)
    first = result["description_placeholders"]["url"]
    with patch(
        "custom_components.kindle_reading.config_flow.async_register_device",
        AsyncMock(side_effect=KindleAuthError("x")),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"login_url": LANDING})
    assert result["errors"] == {"base": "login_failed"}
    assert result["description_placeholders"]["url"] != first


async def test_reconfigure_switches_cookie_entry_to_sign_in(hass: HomeAssistant):
    entry = MockConfigEntry(domain=DOMAIN, data={"region": "uk", "cookies": OLD, "device_token": ""})
    entry.add_to_hass(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "method"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"method": "sign_in"})
    with (
        patch(
            "custom_components.kindle_reading.config_flow.async_register_device",
            AsyncMock(return_value=Registration("Atnr|refresh", FRESH, None)),
        ),
        patch.object(KindleClient, "async_get_library", AsyncMock(return_value=lib(1))),
        patch.object(KindleClient, "async_get_progress", AsyncMock()),
        patch("custom_components.kindle_reading.async_setup_entry", AsyncMock(return_value=True)),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"login_url": LANDING})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["refresh_token"] == "Atnr|refresh"
    assert entry.data["cookies"] == FRESH


class RefreshingFake(FakeClient):
    """Fake whose cookies Amazon signs out until fresh ones arrive."""

    def __init__(self):
        super().__init__()
        self.replaced = []

    def replace_cookies(self, cookies):
        self.replaced.append(cookies)
        self.fail_auth = False


async def test_cookies_renewed_from_device_token(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    freezer.move_to("2026-12-10 08:00:00+00:00")
    fake = RefreshingFake()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "region": "uk",
            "cookies": OLD,
            "device_token": "",
            "refresh_token": "Atnr|refresh",
            "cookies_refreshed": "2026-12-09T08:00:00+00:00",
        },
    )
    entry.add_to_hass(hass)
    exchange = AsyncMock(return_value=FRESH)
    with (
        patch("custom_components.kindle_reading.KindleClient", return_value=fake),
        patch("custom_components.kindle_reading.coordinator.REQUEST_GAP", 0),
        patch("custom_components.kindle_reading.coordinator.async_exchange_cookies", exchange),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        # Fresh enough: no exchange yet.
        assert exchange.call_count == 0
        assert hass.states.get("sensor.kindle_current_book").state == "Book One"

        # Amazon signs the cookies out early: renewed and retried, no reauth.
        fake.fail_auth = True
        freezer.tick(timedelta(minutes=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert exchange.call_count == 1 and fake.replaced == [FRESH]
        assert entry.data["cookies"] == FRESH
        assert hass.states.get("sensor.kindle_current_book").state == "Book One"
        assert not [f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == "reauth"]

        # Five days on: renewed ahead of time.
        freezer.tick(timedelta(days=5, minutes=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert exchange.call_count == 2

        # Device removed from the account: now a reauth is needed.
        exchange.side_effect = KindleAuthError("HTTP 401")
        fake.fail_auth = True
        freezer.tick(timedelta(minutes=31))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert any(f["context"]["source"] == "reauth" for f in hass.config_entries.flow.async_progress())


async def test_remove_entry_deregisters(hass: HomeAssistant):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"region": "uk", "cookies": FRESH, "device_token": "", "refresh_token": "Atnr|refresh"},
    )
    entry.add_to_hass(hass)
    dereg = AsyncMock()
    with patch("custom_components.kindle_reading.async_deregister", dereg):
        await hass.config_entries.async_remove(entry.entry_id)
    dereg.assert_awaited_once_with("uk", "Atnr|refresh")


async def test_exchange_parses_amazon_reply():
    class Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"response": {"tokens": {"cookies": {".amazon.co.uk": [
                {"Name": "at-acbuk", "Value": '"Atza|z"'}, {"Name": "session-id", "Value": "1"}]}}}}

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **kw):
            assert url == "https://www.amazon.co.uk/ap/exchangetoken/cookies"
            assert kw["data"]["domain"] == ".amazon.co.uk"
            return Resp()

    with patch.object(amazon_auth, "AsyncSession", Session):
        cookies = await amazon_auth.async_exchange_cookies("uk", "Atnr|t")
    assert cookies == {"at-acbuk": "Atza|z", "session-id": "1"}
