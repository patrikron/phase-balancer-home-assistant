"""Binary sensor per device: on when the device gets less than it asked for, or while the hub holds it
(switched off, lowered or set back) so that a planner can see that its device is not running as planned."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, SUBENTRY_DEVICE
from .hub import PhaseBalancerHub
from .sensor import _Entity


class LimitedSensor(_Entity, BinarySensorEntity):
    def __init__(self, hub: PhaseBalancerHub, subentry_id: str) -> None:
        super().__init__(hub, "begransad", "Begränsad", subentry_id)

    @property
    def is_on(self) -> bool:
        return self.hub.balancer.devices[self._subentry_id].limited or self.hub.held(self._subentry_id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        act = self.hub.actuators.get(self._subentry_id)
        return {"lastbalanserad": self.hub.held(self._subentry_id), "styrning": act.note if act else ""}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    hub: PhaseBalancerHub = hass.data[DOMAIN][entry.entry_id]
    for sid, sub in entry.subentries.items():
        if sub.subentry_type == SUBENTRY_DEVICE:
            async_add_entities([LimitedSensor(hub, sid)], config_subentry_id=sid)
