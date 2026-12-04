from datetime import timedelta

from homeassistant import config_entries
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.phase_balancer.const import DOMAIN

HOUSE = {
    "fuse_a": 16, "margin_a": 1,
    "phase_l1": "sensor.fas1", "phase_l2": "sensor.fas2", "phase_l3": "sensor.fas3",
    "hold_s": 0, "recover_s": 180, "stale_s": 60,
}
A = {"unit_of_measurement": "A", "device_class": "current"}
W = {"unit_of_measurement": "W", "device_class": "power"}
KW = {"unit_of_measurement": "kW", "device_class": "power"}


def _entry(subentries):
    return MockConfigEntry(domain=DOMAIN, title="Fasbalanserare", data=HOUSE, unique_id=DOMAIN,
                           subentries_data=subentries)


def _element(title, phase, sensor, priority=5, kw=1.0):
    return ConfigSubentryData(
        data={"kind": "heater", "phases": [phase], "power_sensor": sensor, "max_kw": kw, "min_kw": 0.0,
              "priority": priority, "default_class": "komfort", "min_interval_s": 300},
        subentry_type="device", title=title, unique_id=None)


def _phases(hass, l1, l2, l3):
    hass.states.async_set("sensor.fas1", str(l1), A)
    hass.states.async_set("sensor.fas2", str(l2), A)
    hass.states.async_set("sensor.fas3", str(l3), A)


async def test_setup_publishes_room_per_phase(hass: HomeAssistant):
    _phases(hass, 5, 10, 3)
    entry = _entry([])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.fasbalanserare_kvar_l1").state == "10.0"
    assert hass.states.get("sensor.fasbalanserare_kvar_l2").state == "5.0"
    assert hass.states.get("sensor.fasbalanserare_status").state == "ok"
    assert float(hass.states.get("sensor.fasbalanserare_kvar_effekt").state) == round(5 * 230 * 3 / 1000, 2)   # L2 is the fullest: 5 A left


async def test_element_on_full_phase_is_limited_and_other_phase_is_not(hass: HomeAssistant):
    hass.states.async_set("sensor.el_l1", "1000", W)
    hass.states.async_set("sensor.el_l2", "1000", W)
    _phases(hass, 6, 16.5, 4)          # L2 over the 15 A target, the element there is part of it
    entry = _entry([_element("Element Tvättstuga", "L1", "sensor.el_l1"),
                    _element("Element Lilla Toa", "L2", "sensor.el_l2")])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.element_lilla_toa_tilldelad").state == "0.0"
    assert hass.states.get("binary_sensor.element_lilla_toa_begransad").state == "on"
    assert hass.states.get("sensor.element_tvattstuga_tilldelad").state == "1.0"
    assert hass.states.get("binary_sensor.element_tvattstuga_begransad").state == "off"
    assert hass.states.get("sensor.fasbalanserare_status").state == "begransar"


async def test_request_sensor_from_planner(hass: HomeAssistant):
    hass.states.async_set("sensor.batteri_effekt", "0", KW)
    until = (dt_util.utcnow() + timedelta(minutes=30)).isoformat()
    hass.states.async_set("sensor.begaran", "10", KW | {"klass": "planerad", "giltig_till": until, "skal": "billig timme"})
    _phases(hass, 12, 12, 12)          # 3 A left per phase = about 2 kW three-phase
    sub = ConfigSubentryData(
        data={"kind": "battery", "phases": ["L1", "L2", "L3"], "power_sensor": "sensor.batteri_effekt",
              "request_sensor": "sensor.begaran", "max_kw": 10.0, "min_kw": 0.0, "priority": 8,
              "default_class": "planerad", "min_interval_s": 60},
        subentry_type="device", title="Batteri", unique_id=None)
    entry = _entry([sub])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.batteri_tilldelad")
    assert state.state == str(round(3 * 230 * 3 / 1000, 2))
    assert state.attributes["skal"] == "billig timme"
    assert state.attributes["begart_kw"] == 10.0


async def test_stale_measurement_gives_failsafe(hass: HomeAssistant, freezer):
    _phases(hass, 5, 5, 5)
    entry = _entry([])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.fasbalanserare_status").state == "ok"
    freezer.tick(timedelta(seconds=90))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.fasbalanserare_status").state == "failsafe"
    assert hass.states.get("sensor.fasbalanserare_kvar_l1").state == "unavailable"


async def test_config_flow_and_device_subentry(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    bad = await hass.config_entries.flow.async_configure(result["flow_id"], HOUSE | {"phase_l2": "sensor.fas1"})
    assert bad["errors"] == {"base": "same_phase_sensor"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], HOUSE)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]

    result = await hass.config_entries.subentries.async_init((entry.entry_id, "device"),
                                                            context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {"name": "go-e", "kind": "charger"})
    assert result["step_id"] == "details"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {
        "phases": ["L1", "L2", "L3"], "power_sensor": "sensor.goe_effekt", "max_kw": 11.0, "min_kw": 4.1,
        "priority": 5, "default_class": "planerad", "min_interval_s": 30})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    sub = next(iter(entry.subentries.values()))
    assert sub.title == "go-e"
    assert sub.data["kind"] == "charger"
    assert sub.data["priority"] == 5
    await hass.async_block_till_done()
    assert hass.states.get("sensor.go_e_tilldelad") is not None    # the entry reloaded with the new device

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "device"), context={"source": config_entries.SOURCE_RECONFIGURE, "subentry_id": sub.subentry_id})
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {
        "phases": ["L1", "L2", "L3"], "power_sensor": "sensor.goe_effekt", "max_kw": 11.0, "min_kw": 4.1,
        "priority": 3, "default_class": "planerad", "min_interval_s": 30})
    assert result["reason"] == "reconfigure_successful"
    assert entry.subentries[sub.subentry_id].data["priority"] == 3
