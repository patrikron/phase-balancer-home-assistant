"""Fasbalanserare – keeps every phase under the main fuse and shares what is left by priority."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import DOMAIN, VERSION
from .hub import PhaseBalancerHub

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.SWITCH]
CARD_URL = "/phase_balancer/phase-balancer-card.js"


async def _async_register_card(hass: HomeAssistant) -> None:
    """Serve the Lovelace card from the integration folder and load it on every dashboard."""
    if hass.data.get(f"{DOMAIN}_card"):
        return
    path = Path(__file__).parent / "www" / "phase-balancer-card.js"
    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(path), False)])
    add_extra_js_url(hass, f"{CARD_URL}?v={VERSION}")
    hass.data[f"{DOMAIN}_card"] = True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if getattr(hass, "http", None) is not None and "frontend" in hass.config.components:
        await _async_register_card(hass)
    hub = PhaseBalancerHub(hass, entry)
    await hub.async_load()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = hub
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hub.async_start()
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    hub: PhaseBalancerHub = hass.data[DOMAIN].pop(entry.entry_id)
    hub.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
