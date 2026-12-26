"""Config flow: one entry for the house, one subentry per controllable device."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry, ConfigFlow, ConfigFlowResult, ConfigSubentryFlow, OptionsFlow, SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from .balancer import CLASSES
from .const import (
    CONF_CLASS, CONF_CONTROL_ENTITY, CONF_FUSE_A, CONF_GRID_POWER, CONF_HOLD_S, CONF_KIND, CONF_MARGIN_A, CONF_MAX_KW,
    CONF_MIN_INTERVAL_S, CONF_MIN_KW, CONF_MIN_ON_S, CONF_OVERLOAD_A, CONF_PHASE_L1, CONF_PHASE_L2, CONF_PHASE_L3, CONF_PHASES,
    CONF_POWER_SENSOR, CONF_PRIORITY, CONF_RECOVER_S, CONF_REQUEST_SENSOR, CONF_SETBACK_C, CONF_STALE_S, CONF_CLIMATE_OFF,
    DEFAULT_SETBACK_C, DEFAULTS, DOMAIN,
    KIND_DEFAULTS, KINDS, PHASE_NAMES, SUBENTRY_DEVICE,
)


def _num(lo: float, hi: float, step: float, unit: str | None = None) -> selector.NumberSelector:
    cfg: dict[str, Any] = {"min": lo, "max": hi, "step": step, "mode": selector.NumberSelectorMode.BOX}
    if unit:
        cfg["unit_of_measurement"] = unit
    return selector.NumberSelector(selector.NumberSelectorConfig(**cfg))


def _sensor(device_class: str | None = None) -> selector.EntitySelector:
    cfg = selector.EntitySelectorConfig(domain="sensor", device_class=device_class) if device_class \
        else selector.EntitySelectorConfig(domain="sensor")
    return selector.EntitySelector(cfg)


def house_schema(d: dict[str, Any]) -> vol.Schema:
    d = {**DEFAULTS, **d}

    def opt(key: str) -> vol.Marker:
        return vol.Required(key, default=d[key]) if d.get(key) is not None else vol.Required(key)

    return vol.Schema({
        opt(CONF_FUSE_A): _num(6, 63, 1, "A"),
        opt(CONF_MARGIN_A): _num(0, 5, 0.5, "A"),
        opt(CONF_PHASE_L1): _sensor("current"),
        opt(CONF_PHASE_L2): _sensor("current"),
        opt(CONF_PHASE_L3): _sensor("current"),
        vol.Optional(CONF_GRID_POWER, description={"suggested_value": d.get(CONF_GRID_POWER) or None}): _sensor("power"),
        opt(CONF_OVERLOAD_A): _num(0, 5, 0.5, "A"),
        opt(CONF_HOLD_S): _num(0, 600, 5, "s"),
        opt(CONF_RECOVER_S): _num(0, 1800, 10, "s"),
        opt(CONF_STALE_S): _num(10, 600, 5, "s"),
    })


def _errors(user_input: dict[str, Any]) -> dict[str, str]:
    phases = [user_input.get(k) for k in (CONF_PHASE_L1, CONF_PHASE_L2, CONF_PHASE_L3)]
    return {"base": "same_phase_sensor"} if len(set(phases)) != 3 else {}


class PhaseBalancerConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _errors(user_input)
            if not errors:
                return self.async_create_entry(title="Fasbalanserare", data=user_input)
        return self.async_show_form(step_id="user", data_schema=house_schema(user_input or {}), errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return PhaseBalancerOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry: ConfigEntry) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_DEVICE: DeviceSubentryFlow}


class PhaseBalancerOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _errors(user_input)
            # An emptied field is left out of the form's answer: store that it is empty, or the
            # value from the first setup would come back
            user_input = {CONF_GRID_POWER: "", **user_input}
            if not errors:
                return self.async_create_entry(data=user_input)
        current = {**self.config_entry.data, **self.config_entry.options, **(user_input or {})}
        return self.async_show_form(step_id="init", data_schema=house_schema(current), errors=errors)


def device_schema(d: dict[str, Any]) -> vol.Schema:
    def opt(key: str, default: Any = None) -> vol.Marker:
        value = d.get(key, default)
        return vol.Optional(key, description={"suggested_value": value}) if value not in (None, "") \
            else vol.Optional(key)

    return vol.Schema({
        vol.Required(CONF_PHASES, default=d.get(CONF_PHASES, PHASE_NAMES)): selector.SelectSelector(
            selector.SelectSelectorConfig(options=PHASE_NAMES, multiple=True)),
        vol.Required(CONF_POWER_SENSOR, default=d.get(CONF_POWER_SENSOR)) if d.get(CONF_POWER_SENSOR)
        else vol.Required(CONF_POWER_SENSOR): _sensor("power"),
        opt(CONF_CONTROL_ENTITY): selector.EntitySelector(selector.EntitySelectorConfig(
            domain=["number", "climate", "switch", "select"])),
        opt(CONF_REQUEST_SENSOR): _sensor(),
        vol.Required(CONF_MAX_KW, default=d.get(CONF_MAX_KW, 1.0)): _num(0.1, 50, 0.01, "kW"),
        vol.Required(CONF_MIN_KW, default=d.get(CONF_MIN_KW, 0.0)): _num(0, 50, 0.01, "kW"),
        vol.Required(CONF_PRIORITY, default=d.get(CONF_PRIORITY, 5)): _num(1, 10, 1),
        vol.Required(CONF_CLASS, default=d.get(CONF_CLASS, "komfort")): selector.SelectSelector(
            selector.SelectSelectorConfig(options=list(CLASSES), translation_key="klass")),
        vol.Required(CONF_MIN_INTERVAL_S, default=d.get(CONF_MIN_INTERVAL_S, 60)): _num(0, 3600, 5, "s"),
        vol.Required(CONF_MIN_ON_S, default=d.get(CONF_MIN_ON_S, KIND_DEFAULTS.get(d.get(CONF_KIND), {}).get(CONF_MIN_ON_S, 0))): _num(0, 3600, 30, "s"),
        vol.Required(CONF_SETBACK_C, default=d.get(CONF_SETBACK_C, DEFAULT_SETBACK_C)): _num(0.5, 10, 0.5, "°C"),
        vol.Required(CONF_CLIMATE_OFF, default=bool(d.get(CONF_CLIMATE_OFF, False))): selector.BooleanSelector(),
    })


def _clean(data: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in data.items() if v not in (None, "")}
    out[CONF_PRIORITY] = int(out.get(CONF_PRIORITY, 5))
    return out


class DeviceSubentryFlow(ConfigSubentryFlow):
    """Add or change a controllable device."""

    def __init__(self) -> None:
        self._name = ""
        self._kind = ""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._name, self._kind = user_input["name"].strip(), user_input[CONF_KIND]
            return await self.async_step_details()
        schema = vol.Schema({
            vol.Required("name"): selector.TextSelector(),
            vol.Required(CONF_KIND): selector.SelectSelector(
                selector.SelectSelectorConfig(options=KINDS, translation_key="kind")),
        })
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_details(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _device_errors(user_input)
            if not errors:
                return self.async_create_entry(title=self._name, data={CONF_KIND: self._kind, **_clean(user_input)})
        start = {**KIND_DEFAULTS.get(self._kind, {}), **(user_input or {})}
        return self.async_show_form(step_id="details", data_schema=device_schema(start), errors=errors,
                                    description_placeholders={"name": self._name})

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        sub = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _device_errors(user_input)
            if not errors:
                return self.async_update_and_abort(
                    self._get_entry(), sub, data={CONF_KIND: sub.data.get(CONF_KIND), **_clean(user_input)})
        current = {**sub.data, **(user_input or {})}
        return self.async_show_form(step_id="reconfigure", data_schema=device_schema(current), errors=errors,
                                    description_placeholders={"name": sub.title})


def _device_errors(user_input: dict[str, Any]) -> dict[str, str]:
    if not user_input.get(CONF_PHASES):
        return {CONF_PHASES: "no_phase"}
    if float(user_input.get(CONF_MIN_KW, 0)) > float(user_input.get(CONF_MAX_KW, 0)):
        return {CONF_MIN_KW: "min_over_max"}
    return {}
