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
