"""Switch per controllable device: "Styrning". Off by default; off means shadow mode for that device."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import DOMAIN, SUBENTRY_DEVICE
from .hub import PhaseBalancerHub
from .sensor import _Entity


class ControlSwitch(_Entity, SwitchEntity, RestoreEntity):
    _attr_translation_key = "styrning"
    _attr_icon = "mdi:tune-variant"

    def __init__(self, hub: PhaseBalancerHub, subentry_id: str) -> None:
        super().__init__(hub, "styrning", "Styrning", subentry_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state == STATE_ON:
            self.hub.set_control(self._subentry_id, True)

    @property
    def is_on(self) -> bool:
        return self.hub.control_on.get(self._subentry_id, False)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        act = self.hub.actuators[self._subentry_id]
        return {"styrentitet": act.entity_id, "atgard": act.note, "aterstalls_till": act.saved}

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.hub.set_control(self._subentry_id, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.hub.set_control(self._subentry_id, False)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    hub: PhaseBalancerHub = hass.data[DOMAIN][entry.entry_id]
    for sid, sub in entry.subentries.items():
        if sub.subentry_type == SUBENTRY_DEVICE and sid in hub.actuators:
            async_add_entities([ControlSwitch(hub, sid)], config_subentry_id=sid)
