from datetime import timedelta

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service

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


def _charger(control="number.goe_amp"):
    return ConfigSubentryData(
        data={"kind": "charger", "phases": ["L1", "L2", "L3"], "power_sensor": "sensor.goe_effekt",
              "control_entity": control, "max_kw": 11.0, "min_kw": 4.1, "priority": 7,
              "default_class": "planerad", "min_interval_s": 30},
        subentry_type="device", title="Laddbox", unique_id=None)


async def _setup(hass, subs):
    entry = _entry(subs)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_shadow_mode_never_writes(hass: HomeAssistant):
    calls = async_mock_service(hass, "number", "set_value")
    hass.states.async_set("number.goe_amp", "16", {"min": 6, "max": 16})
    hass.states.async_set("sensor.goe_effekt", "11000", W)
    _phases(hass, 16, 17, 16)
    await _setup(hass, [_charger()])
    assert hass.states.get("switch.laddbox_styrning").state == "off"
    assert hass.states.get("binary_sensor.laddbox_begransad").state == "on"
    assert calls == []


async def test_charger_current_is_lowered_and_given_back(hass: HomeAssistant, freezer):
    calls = async_mock_service(hass, "number", "set_value")
    hass.states.async_set("number.goe_amp", "16", {"min": 6, "max": 16})
    hass.states.async_set("sensor.goe_effekt", str(16 * 230 * 3), W)
    _phases(hass, 16, 20, 16)             # L2: 4 A of house load over the car's 16 A
    await _setup(hass, [_charger()])
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.laddbox_styrning"}, blocking=True)
    await hass.async_block_till_done()
    assert calls and calls[-1].data == {"entity_id": "number.goe_amp", "value": 11.0}   # 15 A target − 4 A
    hass.states.async_set("number.goe_amp", "11", {"min": 6, "max": 16})
    hass.states.async_set("sensor.goe_effekt", str(11 * 230 * 3), W)
    for _ in range(50):                   # the house load is gone: up after recover_s 180 + min_interval 30
        freezer.tick(timedelta(seconds=5))
        hass.states.async_set("number.goe_amp", str(calls[-1].data["value"]), {"min": 6, "max": 16})
        _phases(hass, 11, 11, 11)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert calls[-1].data == {"entity_id": "number.goe_amp", "value": 15.0}   # the 15 A target, not the 16 A fuse
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.laddbox_styrning"}, blocking=True)
    await hass.async_block_till_done()
    assert calls[-1].data == {"entity_id": "number.goe_amp", "value": 16.0}   # given back


async def test_thermostat_is_set_back_and_restored_when_control_turns_off(hass: HomeAssistant):
    calls = async_mock_service(hass, "climate", "set_temperature")
    hass.states.async_set("climate.toa", "heat", {"temperature": 21, "target_temp_step": 0.5, "min_temp": 5})
    hass.states.async_set("sensor.el_l2", "1000", W)
    sub = _element("Element Lilla Toa", "L2", "sensor.el_l2")
    sub["data"] = dict(sub["data"]) | {"control_entity": "climate.toa"}
    _phases(hass, 6, 16.5, 4)
    await _setup(hass, [sub])
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.element_lilla_toa_styrning"}, blocking=True)
    await hass.async_block_till_done()
    assert calls[-1].data == {"entity_id": "climate.toa", "temperature": 18.0}
    hass.states.async_set("climate.toa", "heat", {"temperature": 18, "target_temp_step": 0.5, "min_temp": 5})
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.element_lilla_toa_styrning"}, blocking=True)
    await hass.async_block_till_done()
    assert calls[-1].data == {"entity_id": "climate.toa", "temperature": 21.0}


async def test_thermostat_is_switched_off_and_mode_restored(hass: HomeAssistant):
    calls = async_mock_service(hass, "climate", "set_hvac_mode")
    temps = async_mock_service(hass, "climate", "set_temperature")
    hass.states.async_set("climate.toa", "heat", {"temperature": 21, "target_temp_step": 0.5, "min_temp": 5})
    hass.states.async_set("sensor.el_l2", "1000", W)
    sub = _element("Element Lilla Toa", "L2", "sensor.el_l2")
    sub["data"] = dict(sub["data"]) | {"control_entity": "climate.toa", "climate_off": True}
    _phases(hass, 6, 16.5, 4)
    await _setup(hass, [sub])
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.element_lilla_toa_styrning"}, blocking=True)
    await hass.async_block_till_done()
    assert calls[-1].data == {"entity_id": "climate.toa", "hvac_mode": "off"}
    assert not temps
    hass.states.async_set("climate.toa", "off", {"temperature": 21, "target_temp_step": 0.5, "min_temp": 5})
    await hass.services.async_call("switch", "turn_off", {"entity_id": "switch.element_lilla_toa_styrning"}, blocking=True)
    await hass.async_block_till_done()
    assert calls[-1].data == {"entity_id": "climate.toa", "hvac_mode": "heat"}


async def test_status_lists_devices_in_the_order_they_get_room(hass: HomeAssistant):
    hass.states.async_set("sensor.goe_effekt", "0", W)
    hass.states.async_set("sensor.el_l1", "0", W)
    _phases(hass, 2, 2, 2)
    await _setup(hass, [_element("Element Tvättstuga", "L1", "sensor.el_l1", priority=9), _charger()])
    devs = hass.states.get("sensor.fasbalanserare_status").attributes["enheter"]
    assert [(d["ordning"], d["namn"], d["klass"], d["prioritet"]) for d in devs] == [
        (1, "Laddbox", "planerad", 7), (2, "Element Tvättstuga", "komfort", 9)]


async def test_switched_off_water_heater_stays_limited_until_its_phases_have_room(hass: HomeAssistant, freezer):
    """A relay we switched off draws nothing, but it still wants its power: it shows as limited,
    and is switched on again only when the phases have room for it, not blindly after min_interval."""
    hass.states.async_set("switch.vvb", "on")
    hass.states.async_set("sensor.vvb_effekt", "3100", W)
    sub = ConfigSubentryData(
        data={"kind": "relay", "phases": ["L2", "L3"], "power_sensor": "sensor.vvb_effekt",
              "control_entity": "switch.vvb", "max_kw": 3.1, "min_kw": 0.0, "priority": 10,
              "default_class": "planerad", "min_interval_s": 600},
        subentry_type="device", title="Varmvattenberedare", unique_id=None)
    _phases(hass, 3, 10, 11)
    await _setup(hass, [sub])
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.varmvattenberedare_styrning"}, blocking=True)
    await hass.async_block_till_done()
    offs = async_mock_service(hass, "switch", "turn_off")    # after the control switch is on
    ons = async_mock_service(hass, "switch", "turn_on")

    _phases(hass, 3, 10, 17.6)            # another load on L3: over the fuse
    await hass.async_block_till_done()
    assert offs[-1].data == {"entity_id": "switch.vvb"}
    hass.states.async_set("switch.vvb", "off")
    hass.states.async_set("sensor.vvb_effekt", "0", W)

    def tick(l3):
        freezer.tick(timedelta(seconds=5))
        _phases(hass, 3, 3.3, l3)
        async_fire_time_changed(hass)

    for _ in range(150):                  # 12.5 min, the other load still runs: 15 − 10.9 A < 6.7 A
        tick(10.9)
        await hass.async_block_till_done()
    assert hass.states.get("binary_sensor.varmvattenberedare_begransad").state == "on"
    assert hass.states.get("sensor.fasbalanserare_status").state == "begransar"
    assert not [c for c in ons if c.data["entity_id"] == "switch.vvb"]

    for _ in range(40):                   # the other load stops: on again after recover_s
        tick(4.1)
        await hass.async_block_till_done()
    assert [c.data for c in ons if c.data["entity_id"] == "switch.vvb"] == [{"entity_id": "switch.vvb"}]


async def test_held_device_is_shown_and_logged(hass: HomeAssistant):
    hass.states.async_set("switch.vvb", "on")
    hass.states.async_set("sensor.vvb_effekt", "3100", W)
    sub = ConfigSubentryData(
        data={"kind": "relay", "phases": ["L2", "L3"], "power_sensor": "sensor.vvb_effekt",
              "control_entity": "switch.vvb", "max_kw": 3.1, "min_kw": 0.0, "priority": 10,
              "default_class": "planerad", "min_interval_s": 600},
        subentry_type="device", title="Varmvattenberedare", unique_id=None)
    hass.states.async_set("sensor.el_l1", "0", W)
    _phases(hass, 3, 10, 11)
    await _setup(hass, [sub, _element("Element Tvättstuga", "L1", "sensor.el_l1")])
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.varmvattenberedare_styrning"}, blocking=True)
    await hass.async_block_till_done()
    offs = async_mock_service(hass, "switch", "turn_off")
    _phases(hass, 3, 10, 19)              # 3 A over the fuse: more than the 2 A allowed
    await hass.async_block_till_done()
    assert offs[-1].data == {"entity_id": "switch.vvb"}
    hass.states.async_set("switch.vvb", "off")
    hass.states.async_set("sensor.vvb_effekt", "0", W)
    hass.states.async_set("sensor.el_l1", "1000", W)      # an element we do not control, on a full L1
    _phases(hass, 16.5, 3, 12)
    await hass.async_block_till_done()

    lim = hass.states.get("binary_sensor.varmvattenberedare_begransad")
    assert lim.state == "on"
    assert lim.attributes["lastbalanserad"] is True
    assert lim.attributes["styrning"] == "stänger av"
    assert hass.states.get("sensor.varmvattenberedare_tilldelad").attributes["lastbalanserad"] is True
    status = hass.states.get("sensor.fasbalanserare_status").attributes
    assert [d["lastbalanserad"] for d in status["enheter"]] == [True, False]
    log = status["logg"]
    assert [(e["enhet"], e["handling"]) for e in log] == [
        ("Element Tvättstuga", "begränsad till 0.00 av 1.00 kW (styrs inte)"),
        ("Varmvattenberedare", "stänger av")]
    assert log[1]["faser_a"] == [3.0, 10.0, 19.0]


async def test_battery_planner_follows_the_allocation(hass: HomeAssistant, freezer):
    """Batteriplaneraren writes the charge rate from our allocation: the battery shows as controlled
    and as load balanced while limited, and its allocation is unavailable in failsafe."""
    hass.states.async_set("sensor.batteri_effekt", "2000", W)
    until = (dt_util.utcnow() + timedelta(minutes=30)).isoformat()
    hass.states.async_set("sensor.laddbegaran", "6", KW | {"klass": "planerad", "min_kw": 0.0, "giltig_till": until,
                                                          "skal": "laddar 6 kWh", "foljer_tilldelning": True})
    _phases(hass, 14, 14, 14)          # the battery's 2.9 A is part of it: 3.9 A free per phase = 2.69 kW
    sub = ConfigSubentryData(
        data={"kind": "battery", "phases": ["L1", "L2", "L3"], "power_sensor": "sensor.batteri_effekt",
              "request_sensor": "sensor.laddbegaran", "max_kw": 10.0, "min_kw": 0.0, "priority": 6,
              "default_class": "planerad", "min_interval_s": 60},
        subentry_type="device", title="Batteri", unique_id=None)
    entry = _entry([sub])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.batteri_tilldelad")
    assert abs(float(state.state) - 2.69) < 0.02
    assert state.attributes["foljs_av_planeraren"] is True
    assert state.attributes["lastbalanserad"] is True
    dev = hass.states.get("sensor.fasbalanserare_status").attributes["enheter"][0]
    assert dev["styrs"] is True and dev["lastbalanserad"] is True
    assert dev["styrning"] == "planeraren följer tilldelningen"
    logg = hass.states.get("sensor.fasbalanserare_status").attributes["logg"]
    assert logg and "planeraren följer" in logg[0]["handling"]

    # The planner stops following (its own guard or none): shown as not controlled again
    hass.states.async_set("sensor.laddbegaran", "6", KW | {"klass": "planerad", "giltig_till": until,
                                                          "foljer_tilldelning": False})
    await hass.async_block_till_done()
    dev = hass.states.get("sensor.fasbalanserare_status").attributes["enheter"][0]
    assert dev["styrs"] is False and dev["lastbalanserad"] is False

    # Failsafe: no allocation to follow
    freezer.tick(timedelta(seconds=90))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.batteri_tilldelad").state == "unavailable"


@pytest.mark.parametrize(("kind", "lage", "skydd", "text"), [
    ("battery", "styr", "eget", "sänks av batteriplaneraren"),
    ("battery", "styr", "eget_reserv", "sänks av batteriplaneraren"),
    ("battery", "styr", "ingen", "styrs inte"),
    ("battery", "skugga", "eget", "styrs inte"),
    ("heater", "styr", "eget", "styrs inte"),
])
async def test_log_says_when_the_battery_planner_guards_the_battery(hass: HomeAssistant, kind, lage, skydd, text):
    ent = er.async_get(hass).async_get_or_create("sensor", "battery_planner", "abc_charge_limit")
    hass.states.async_set(ent.entity_id, "36", {"lage": lage, "skydd": skydd})
    hass.states.async_set("sensor.batteri_effekt", "7000", W)
    _phases(hass, 12, 21, 14)
    await _setup(hass, [ConfigSubentryData(
        data={"kind": kind, "phases": ["L1", "L2", "L3"], "power_sensor": "sensor.batteri_effekt",
              "max_kw": 10.0, "min_kw": 0.0, "priority": 6, "default_class": "planerad", "min_interval_s": 60},
        subentry_type="device", title="Batteri", unique_id=None)])
    status = hass.states.get("sensor.fasbalanserare_status").attributes
    assert status["logg"][0]["handling"].endswith(f"({text})")
    assert status["enheter"][0]["styrs"] is False


async def test_charger_without_a_car_asks_for_nothing_and_is_given_back(hass: HomeAssistant, freezer):
    calls = async_mock_service(hass, "number", "set_value")
    hass.states.async_set("number.goe_amp", "10", {"min": 6, "max": 16})
    hass.states.async_set("sensor.goe_effekt", "6900", W)
    _phases(hass, 10, 20, 10)
    await _setup(hass, [_charger()])
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.laddbox_styrning"}, blocking=True)
    await hass.async_block_till_done()
    assert calls[-1].data["value"] == 6
    # The car is unplugged while the charger is held at 6 A
    hass.states.async_set("number.goe_amp", "6", {"min": 6, "max": 16})
    hass.states.async_set("sensor.goe_effekt", "0", W)

    def box():
        return hass.states.get("sensor.fasbalanserare_status").attributes["enheter"][0]

    for i in range(50):                   # L2 stays busy: no room for 10 A, but no car either
        freezer.tick(timedelta(seconds=5))
        _phases(hass, 1, 11, 2)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        if i == 0:
            assert box()["begart_kw"] == 0 and box()["begransad"] is False
            assert hass.states.get("sensor.fasbalanserare_kvar_l2").state == "4.0"
    assert calls[-1].data["value"] == 10
    assert box()["lastbalanserad"] is False
