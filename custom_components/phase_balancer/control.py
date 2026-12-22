"""Control mode: turns a device's limit into a write to its control entity.

Off by default, per device (a switch entity per device). Pure decision logic: `Actuator.step()`
returns the service call to make, or None. The hub makes the call.

- number (e.g. a charger's current in A): set to the amps the limit allows, never above the
  value it had when control began; back to that value when the limit has room for it.
- climate (element, heat pump): lower the set temperature by `setback_c` while limited, put it
  back when the limit is lifted. With `climate_off` the thermostat is switched off instead
  (hvac_mode off) and its earlier mode is put back.
- switch: off while the limit is 0, on again afterwards (only if we turned it off).

A device is given back when its limit covers what it asks for (`_need_kw`), not only when its full
`max_kw` is free: a heat pump that draws 0.5 kW does not have to wait for room for 1.5 kW.

After a device is given back it is left alone for `min_on_s`, unless a phase is over the fuse itself.

A value the user (or an automation) changes while we hold the device is respected: it becomes the
new value to return to, and for climate the setback is applied to it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import State

from .balancer import EPS, DeviceSpec, DeviceState, a_to_kw, kw_to_a

WRITE_GAP_S = 10          # least time between two writes to the same entity
SETTLE_S = 60             # a device may take this long to show what we wrote
CONTROL_DOMAINS = ("number", "climate", "switch")


@dataclass
class Call:
    domain: str
    service: str
    data: dict[str, Any]
    reason: str


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class Actuator:
    def __init__(self, spec: DeviceSpec, entity_id: str, setback_c: float = 3.0, min_on_s: float = 0.0,
                 climate_off: bool = False) -> None:
        self.spec = spec
        self.entity_id = entity_id
        self.domain = entity_id.split(".", 1)[0]
        self.setback_c = setback_c
        self.min_on_s = min_on_s
        # climate: switch the thermostat off (hvac_mode) instead of lowering its temperature
        self.hvac_off = climate_off and self.domain == "climate"
        self.released_at: datetime | None = None   # when we last gave the device back
        self.saved: float | str | None = None     # value to return to
        self.written: float | str | None = None   # what we wrote last
        self.last_write: datetime | None = None
        self.note = ""

    @property
    def engaged(self) -> bool:
        return self.saved is not None

    def idle_by_itself(self, draw_kw: float) -> bool:
        """We hold a charger at a current it can charge with, and it still draws nothing: the car is
        full or gone, so what it drew before is no longer something it wants."""
        written = _num(self.written)
        if self.domain != "number" or not self.engaged or not written or draw_kw > 0.05:
            return False
        # 6 A × 3 is 4.14 kW, close to a typical min_kw: allow for rounding
        return a_to_kw(written, len(self.spec.phases)) >= 0.9 * self.spec.min_kw

    def _need_kw(self, d: DeviceState) -> float:
        """The limit at which the device is given back: room for what it asks for, not for its
        highest power. A number goes back to its saved current, so that current must fit.
        Without a request there is nothing to go by, and the full limit has to be back."""
        if self.domain == "number":
            saved = _num(self.saved)
            need = self.spec.max_kw if saved is None else a_to_kw(saved, len(self.spec.phases))
        else:
            need = d.requested_kw if d.requested_kw > 0.05 else self.spec.max_kw
        return min(need, self.spec.max_kw)

    def _held(self, d: DeviceState) -> bool:
        """Enter when the device gets less than it asks for; stay until there is room for it again."""
        if self.engaged:
            return d.limit_kw + EPS < self._need_kw(d)
        return d.limited

    def dump(self) -> dict[str, Any]:
        return {"saved": self.saved, "written": self.written}

    def load(self, data: dict[str, Any] | None) -> None:
        if data:
            self.saved, self.written = data.get("saved"), data.get("written")

    def _can_write(self, now: datetime) -> bool:
        return self.last_write is None or (now - self.last_write).total_seconds() >= WRITE_GAP_S

    def _settling(self, now: datetime) -> bool:
        return self.last_write is not None and (now - self.last_write).total_seconds() < SETTLE_S

    def _done(self, call: Call, value: Any, now: datetime) -> Call:
        self.written, self.last_write, self.note = value, now, call.reason
        return call

    # ---------- current value of the control entity ----------
    def _current(self, state: State | None) -> float | str | None:
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        if self.domain == "number":
            return _num(state.state)
        if self.domain == "climate" and self.hvac_off:
            return state.state
        if self.domain == "climate":
            return _num(state.attributes.get("temperature"))
        if self.domain == "switch":
            return state.state if state.state in (STATE_ON, STATE_OFF) else None
        return None

    def _call(self, value: Any, reason: str) -> Call:
        if self.domain == "number":
            return Call("number", "set_value", {"entity_id": self.entity_id, "value": value}, reason)
        if self.domain == "climate" and self.hvac_off:
            return Call("climate", "set_hvac_mode", {"entity_id": self.entity_id, "hvac_mode": value}, reason)
        if self.domain == "climate":
            return Call("climate", "set_temperature", {"entity_id": self.entity_id, "temperature": value}, reason)
        service = "turn_on" if value == STATE_ON else "turn_off"
        return Call("switch", service, {"entity_id": self.entity_id}, reason)

    # ---------- the decision ----------
    def _resting(self, now: datetime, hard: bool) -> bool:
        """Just given back: leave it alone for min_on_s, unless a phase is over the fuse itself."""
        return (not hard and self.released_at is not None
                and (now - self.released_at).total_seconds() < self.min_on_s)

    def step(self, state: State | None, d: DeviceState, now: datetime, hard: bool = False) -> Call | None:
        if self.domain not in CONTROL_DOMAINS:
            return None
        current = self._current(state)
        if current is None:
            return None
        if not self._held(d):
            return self.release(state, now)
        if not self._can_write(now):
            return None
        if not self.engaged and self._resting(now, hard):
            self.note = "väntar (minsta tid på)"
            return None

        if self.saved is None:
            self.saved, self.written = current, current
        elif self.written is not None and current != self.written and self._settling(now):
            return None
        elif self.written is not None and current != self.written:
            # Someone else changed it while we hold it: that is the new value to return to
            self.saved, self.written = current, current

        if self.domain == "number":
            lo = _num(state.attributes.get("min")) or 0.0
            amps = int(kw_to_a(max(0.0, d.limit_kw), len(self.spec.phases)))
            target = max(lo, min(float(self.saved), float(amps)))
            if abs(target - float(current)) < 0.5:
                return None
            return self._done(self._call(target, f"sänker till {target:g}"), target, now)

        if self.domain == "climate" and self.hvac_off:
            if current == STATE_OFF:
                return None
            return self._done(self._call(STATE_OFF, "stänger av termostaten"), STATE_OFF, now)

        if self.domain == "climate":
            step = _num(state.attributes.get("target_temp_step")) or 0.5
            lo = _num(state.attributes.get("min_temp"))
            target = round((float(self.saved) - self.setback_c) / step) * step
            if lo is not None:
                target = max(lo, target)
            if abs(target - float(current)) < step / 2:
                return None
            return self._done(self._call(target, f"sänker till {target:g} °C"), target, now)

        # switch: off only when nothing is left for it
        if d.limit_kw > EPS or current == STATE_OFF:
            return None
        return self._done(self._call(STATE_OFF, "stänger av"), STATE_OFF, now)

    def release(self, state: State | None, now: datetime) -> Call | None:
        """Give the device back: restore the saved value if nobody changed it since our write."""
        if self.saved is None:
            return None
        current = self._current(state)
        if current is None:
            return None
        if not self._can_write(now):
            return None
        saved, written = self.saved, self.written
        self.saved = self.written = None
        self.released_at = now
        if current != written or current == saved:
            self.note = ""
            return None
        call = self._call(saved, "återställer")
        self.last_write, self.note = now, ""
        return call
