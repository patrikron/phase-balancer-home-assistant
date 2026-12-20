"""Sensors: room left per phase, balancer status, and the limit per device."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfElectricCurrent, UnitOfPower
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_CLASS, CONF_KIND, CONF_PHASES, CONF_PRIORITY, DOMAIN, SUBENTRY_DEVICE, VERSION
from .hub import STATUS_FAILSAFE, STATUS_LIMITING, STATUS_OK, STATUS_STARTING, PhaseBalancerHub


class _Entity(Entity):
    """Common base: follows the hub's dispatcher signal."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: PhaseBalancerHub, key: str, name: str, subentry_id: str | None = None) -> None:
        self.hub = hub
        self._subentry_id = subentry_id
        base = hub.entry.entry_id if subentry_id is None else subentry_id
        self._attr_unique_id = f"{base}_{key}"
        self._attr_name = name
        if subentry_id is None:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, hub.entry.entry_id)}, name="Fasbalanserare",
                manufacturer="phase_balancer", sw_version=VERSION,
            )
        else:
            d = hub.devices[subentry_id]
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, subentry_id)}, name=d["name"], manufacturer="phase_balancer",
                model=d.get(CONF_KIND), via_device=(DOMAIN, hub.entry.entry_id),
            )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, self.hub.signal, self._handle))

    @callback
    def _handle(self) -> None:
        self.async_write_ha_state()


class _Sensor(_Entity, SensorEntity):
    pass


class LeftPhaseSensor(_Sensor):
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, hub: PhaseBalancerHub, phase: int) -> None:
        super().__init__(hub, f"kvar_l{phase + 1}", f"Kvar L{phase + 1}")
        self._phase = phase

    @property
    def available(self) -> bool:
        return self.hub.status not in (STATUS_FAILSAFE, STATUS_STARTING)

    @property
    def native_value(self) -> float:
        return round(self.hub.balancer.left_a[self._phase], 1)


class LeftPowerSensor(_Sensor):
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, hub: PhaseBalancerHub) -> None:
        super().__init__(hub, "kvar_effekt", "Kvar effekt")

    @property
    def available(self) -> bool:
        return self.hub.status not in (STATUS_FAILSAFE, STATUS_STARTING)

    @property
    def native_value(self) -> float:
        return round(self.hub.balancer.left_kw, 2)


class StatusSensor(_Sensor):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [STATUS_STARTING, STATUS_OK, STATUS_LIMITING, STATUS_FAILSAFE]

    def __init__(self, hub: PhaseBalancerHub) -> None:
        super().__init__(hub, "status", "Status")

    @property
    def native_value(self) -> str:
        return self.hub.status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.hub.info()


class AllocatedSensor(_Sensor):
    """The limit the balancer gives a device (what it would write, in control mode)."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, hub: PhaseBalancerHub, subentry_id: str) -> None:
        super().__init__(hub, "tilldelad", "Tilldelad", subentry_id)

    @property
    def available(self) -> bool:
        # In failsafe there is no allocation: a planner that follows it (Batteriplaneraren)
        # then falls back to its own fuse protection
        return self.hub.status not in (STATUS_FAILSAFE, STATUS_STARTING)

    @property
    def native_value(self) -> float:
        return round(self.hub.balancer.devices[self._subentry_id].limit_kw, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self.hub.devices[self._subentry_id]
        return {
            **self.hub.balancer.device_info(self._subentry_id),
            "drar_nu_kw": round(self.hub.draws.get(self._subentry_id, 0.0), 2),
            "faser": d.get(CONF_PHASES),
            "prioritet": d.get(CONF_PRIORITY),
            "standardklass": d.get(CONF_CLASS),
            "lastbalanserad": self.hub.held(self._subentry_id),
            "styrning": self.hub.note(self._subentry_id),
            "foljs_av_planeraren": self.hub.follows(self._subentry_id),
        }


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    hub: PhaseBalancerHub = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([LeftPhaseSensor(hub, 0), LeftPhaseSensor(hub, 1), LeftPhaseSensor(hub, 2),
                        LeftPowerSensor(hub), StatusSensor(hub)])
    for sid, sub in entry.subentries.items():
        if sub.subentry_type == SUBENTRY_DEVICE:
            async_add_entities([AllocatedSensor(hub, sid)], config_subentry_id=sid)
