from datetime import datetime, timedelta, timezone

from homeassistant.core import State

from custom_components.phase_balancer.balancer import DeviceSpec, DeviceState
from custom_components.phase_balancer.control import Actuator

T0 = datetime(2026, 12, 17, 22, 0, tzinfo=timezone.utc)


def _vvb_state(on: bool) -> State:
    return State("switch.vvb", "on" if on else "off")


def test_switch_rests_for_min_on_after_restore_unless_over_the_fuse():
    spec = DeviceSpec("vvb", "VVB", (1, 2), 3.3, on_off=True)
    act = Actuator(spec, "switch.vvb", min_on_s=600)
    cut = DeviceState(limit_kw=0.0, requested_kw=3.3)
    free = DeviceState(limit_kw=3.3, requested_kw=0.0)

    call = act.step(_vvb_state(True), cut, T0)
    assert call.service == "turn_off"
    call = act.step(_vvb_state(False), free, T0 + timedelta(minutes=5))
    assert call.service == "turn_on"
    # Full again two minutes later: it stays on during min_on_s ...
    assert act.step(_vvb_state(True), cut, T0 + timedelta(minutes=7)) is None
    assert act.note.startswith("väntar")
    # ... unless a phase is over the fuse itself
    assert act.step(_vvb_state(True), cut, T0 + timedelta(minutes=8), hard=True).service == "turn_off"


def test_min_on_ends_after_its_time():
    spec = DeviceSpec("vvb", "VVB", (1, 2), 3.3, on_off=True)
    act = Actuator(spec, "switch.vvb", min_on_s=600)
    cut = DeviceState(limit_kw=0.0, requested_kw=3.3)
    free = DeviceState(limit_kw=3.3, requested_kw=0.0)
    act.step(_vvb_state(True), cut, T0)
    act.step(_vvb_state(False), free, T0 + timedelta(minutes=5))
    assert act.step(_vvb_state(True), cut, T0 + timedelta(minutes=16)).service == "turn_off"


def _pump_state(temp: float) -> State:
    return State("climate.pump", "heat", {"temperature": temp, "min_temp": 10, "target_temp_step": 0.5})


def test_heat_pump_is_given_back_when_there_is_room_for_what_it_asks_for():
    act = Actuator(DeviceSpec("lvp", "LVP", (2,), 1.5), "climate.pump")
    assert act.step(_pump_state(25), DeviceState(limit_kw=0.0, requested_kw=0.49), T0).data["temperature"] == 22
    # Not enough yet: it stays set back
    assert act.step(_pump_state(22), DeviceState(limit_kw=0.3, requested_kw=0.49), T0 + timedelta(minutes=5)) is None
    assert act.engaged
    # Room for the 0.49 kW it asks for, though not for its highest 1.5 kW
    call = act.step(_pump_state(22), DeviceState(limit_kw=1.09, requested_kw=0.49), T0 + timedelta(minutes=6))
    assert call.data["temperature"] == 25
    assert not act.engaged


def test_without_a_request_the_full_limit_must_be_back():
    act = Actuator(DeviceSpec("vvb", "VVB", (1, 2), 3.3, on_off=True), "switch.vvb")
    act.step(_vvb_state(True), DeviceState(limit_kw=0.0, requested_kw=3.3), T0)
    assert act.step(_vvb_state(False), DeviceState(limit_kw=0.0, requested_kw=0.0), T0 + timedelta(minutes=1)) is None
    assert act.engaged


def test_charger_goes_back_when_its_saved_current_fits():
    act = Actuator(DeviceSpec("box", "Laddbox", (0, 1, 2), 11.0, min_kw=4.1), "number.amp")

    def amp(value: float) -> State:
        return State("number.amp", str(value), {"min": 6, "max": 16})

    assert act.step(amp(10), DeviceState(limit_kw=0.0, requested_kw=6.9), T0).data["value"] == 6
    # Room for its measured 2 kW is not room for 10 A: it follows the limit instead
    assert act.step(amp(6), DeviceState(limit_kw=3.9, requested_kw=2.0), T0 + timedelta(minutes=5)) is None
    assert act.step(amp(6), DeviceState(limit_kw=5.6, requested_kw=2.0), T0 + timedelta(minutes=6)).data["value"] == 8
    # 10 A on three phases is 6.9 kW, well under max_kw
    assert act.step(amp(8), DeviceState(limit_kw=7.0, requested_kw=2.0), T0 + timedelta(minutes=8)).data["value"] == 10
    assert not act.engaged
