"""The reserve measurement: phase currents estimated from the grid power when the phase sensors are silent."""

from datetime import datetime, timedelta, timezone

import pytest
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service

from custom_components.phase_balancer.const import DOMAIN
from custom_components.phase_balancer.reserve import ReserveMeter

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
ALL = (0, 1, 2)
HOUSE = {
    "fuse_a": 16, "margin_a": 1,
    "phase_l1": "sensor.fas1", "phase_l2": "sensor.fas2", "phase_l3": "sensor.fas3",
    "hold_s": 30, "recover_s": 60, "stale_s": 60, "grid_power": "sensor.nat",
}
A = {"unit_of_measurement": "A", "device_class": "current"}
W = {"unit_of_measurement": "W", "device_class": "power"}


def _amps(kw, phases=1):
    return kw * 1000 / 230 / phases


def _learned(devices=(), grid=2.3, currents=(2.0, 3.0, 5.0)):
    m = ReserveMeter()
    for i in range(9):
        t = T0 + timedelta(seconds=10 * i)
        m.observe(t, grid, list(devices))
        m.learn(t, list(currents), grid, list(devices))
    return m, T0 + timedelta(seconds=80)


def test_starts_from_the_last_phases():
    m, t = _learned()
    assert m.estimate(t, 2.3, []) == pytest.approx([2, 3, 5])


def test_a_device_counts_on_its_own_phases():
    m, t = _learned()
    dev = [(6.9, ALL), (1.0, (2,))]
    for s in range(0, 40, 5):
        m.observe(t + timedelta(seconds=s), 2.3 + 7.9, dev)
    est = m.estimate(t + timedelta(seconds=35), 2.3 + 7.9, dev)
    assert est == pytest.approx([12, 13, 15 + _amps(1.0)])


def test_unknown_load_counts_on_every_phase_once_it_has_lasted():
    m, t = _learned()
    m.observe(t + timedelta(seconds=5), 4.6, [])
    assert m.estimate(t + timedelta(seconds=5), 4.6, []) == pytest.approx([2, 3, 5])
    for s in range(10, 45, 5):
        m.observe(t + timedelta(seconds=s), 4.6, [])
    assert m.estimate(t + timedelta(seconds=40), 4.6, []) == pytest.approx([12, 13, 15])


def test_a_lagging_device_sensor_is_not_an_unknown_load():
    """The charger starts: the grid shows it a few seconds before its own sensor does."""
    m, t = _learned()
    for s in range(0, 30, 5):
        m.observe(t + timedelta(seconds=s), 2.3, [(0.0, ALL)])
    m.observe(t + timedelta(seconds=30), 9.2, [(0.0, ALL)])
    m.observe(t + timedelta(seconds=35), 9.2, [(6.9, ALL)])
    assert m.estimate(t + timedelta(seconds=35), 9.2, [(6.9, ALL)]) == pytest.approx([12, 13, 15])


def test_a_battery_that_stops_delivering_adds_a_third_per_phase():
    m, t = _learned(devices=[(-2.07, ALL)], grid=2.3)
    for s in range(5, 45, 5):
        m.observe(t + timedelta(seconds=s), 4.37, [(0.0, ALL)])
    assert m.estimate(t + timedelta(seconds=40), 4.37, [(0.0, ALL)]) == pytest.approx([5, 6, 8])


def test_without_samples_or_with_old_ones_the_mean_is_the_floor():
    m = ReserveMeter()
    m.observe(T0, 6.9, [])
    assert m.estimate(T0, 6.9, []) == pytest.approx([13, 13, 13])
    m, t = _learned(devices=[(4.6, (0,))], grid=6.9, currents=(22.0, 3.0, 5.0))
    late = t + timedelta(minutes=31)
    m.observe(late, 6.9, [(4.6, (0,))])
    assert m.estimate(late, 6.9, [(4.6, (0,))]) == pytest.approx([22, 13, 13])


# ---------- in Home Assistant ----------
def _phases(hass, *values):
    for i, v in enumerate(values, 1):
        hass.states.async_set(f"sensor.fas{i}", str(v), A, force_update=True)


async def _tick(hass, freezer, seconds, grid=None, phases=None, box=None):
    for _ in range(seconds // 5):
        freezer.tick(timedelta(seconds=5))
        if grid is not None:
            hass.states.async_set("sensor.nat", str(grid), W, force_update=True)
        if box is not None:
            hass.states.async_set("sensor.box", str(box), W, force_update=True)
        if phases is not None:
            _phases(hass, *phases)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


async def _setup(hass, house=HOUSE):
    hass.states.async_set("sensor.box", "6900", W)
    hass.states.async_set("number.box_a", "10", {"min": 6, "max": 16, "step": 1})
    sub = ConfigSubentryData(
        data={"kind": "charger", "phases": ["L1", "L2", "L3"], "power_sensor": "sensor.box", "max_kw": 11.0,
              "min_kw": 4.1, "priority": 5, "default_class": "planerad", "min_interval_s": 0, "min_on_s": 0,
              "control_entity": "number.box_a"},
        subentry_type="device", title="Laddbox", unique_id=None)
    entry = MockConfigEntry(domain=DOMAIN, title="Fasbalanserare", data=house, unique_id=DOMAIN, subentries_data=[sub])
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_charger_is_lowered_while_the_phase_sensors_are_silent(hass: HomeAssistant, freezer):
    calls = async_mock_service(hass, "number", "set_value")
    hass.states.async_set("sensor.nat", "8000", W)
    _phases(hass, 12, 12, 14)
    await _setup(hass)
    await hass.services.async_call("switch", "turn_on", {"entity_id": "switch.laddbox_styrning"}, blocking=True)
    await _tick(hass, freezer, 60, grid=8000, phases=(12, 12, 14), box=6900)
    status = hass.states.get("sensor.fasbalanserare_status")
    assert (status.state, status.attributes["matning"]) == ("ok", "fas")
    assert not calls

    for i in (1, 2, 3):
        hass.states.async_set(f"sensor.fas{i}", "unavailable")
    await _tick(hass, freezer, 20, grid=8000, box=6900)
    status = hass.states.get("sensor.fasbalanserare_status")
    assert (status.state, status.attributes["matning"]) == ("ok", "nat")
    assert status.attributes["faser_a"] == [12.0, 12.0, 14.0]
    assert not calls

    await _tick(hass, freezer, 90, grid=8800, box=6900)      # 0.8 kW more somewhere: 3.5 A
    assert calls and calls[0].data["value"] < 10
    assert hass.states.get("sensor.laddbox_tilldelad").state != "unavailable"


async def test_failsafe_when_the_grid_power_is_silent_too(hass: HomeAssistant, freezer):
    hass.states.async_set("sensor.nat", "8000", W)
    _phases(hass, 5, 5, 5)
    await _setup(hass)
    await _tick(hass, freezer, 90)
    status = hass.states.get("sensor.fasbalanserare_status")
    assert (status.state, status.attributes["matning"]) == ("failsafe", "ingen")


async def test_the_reserve_can_be_emptied_in_the_options(hass: HomeAssistant):
    hass.states.async_set("sensor.nat", "8000", W)
    _phases(hass, 5, 5, 5)
    entry = await _setup(hass)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    done = await hass.config_entries.options.async_configure(
        form["flow_id"], {k: v for k, v in HOUSE.items() if k != "grid_power"})
    assert done["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.data[DOMAIN][entry.entry_id].cfg["grid_power"] == ""
    form = await hass.config_entries.options.async_init(entry.entry_id)
    done = await hass.config_entries.options.async_configure(form["flow_id"], HOUSE)
    await hass.async_block_till_done()
    assert hass.data[DOMAIN][entry.entry_id].cfg["grid_power"] == "sensor.nat"
