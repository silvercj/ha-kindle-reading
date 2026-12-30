"""Kindle Reading: Whispersync reading progress in Home Assistant."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .amazon_auth import async_deregister
from .api import KindleClient, KindleError
from .const import CONF_COOKIES, CONF_DEVICE_TOKEN, CONF_REFRESH_TOKEN, CONF_REGION, REGIONS
from .coordinator import KindleCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR]

type KindleConfigEntry = ConfigEntry[KindleCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: KindleConfigEntry) -> bool:
    """Set up Kindle Reading from a config entry."""
    client = KindleClient(
        REGIONS[entry.data[CONF_REGION]],
        entry.data[CONF_COOKIES],
        entry.data.get(CONF_DEVICE_TOKEN, ""),
    )
    coordinator = KindleCoordinator(hass, entry, client)
    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await client.async_close()
        raise
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: KindleConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.client.async_close()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: KindleConfigEntry) -> None:
    """Remove the Home Assistant device from the Amazon account."""
    refresh_token = entry.data.get(CONF_REFRESH_TOKEN)
    if not refresh_token:
        return
    try:
        await async_deregister(entry.data[CONF_REGION], refresh_token)
    except KindleError as err:
        _LOGGER.warning(
            "Could not remove the device from your Amazon account (%s). "
            "Remove it under Manage Your Content and Devices.", err
        )
