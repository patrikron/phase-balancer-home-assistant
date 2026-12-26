"""Connects the balancer to Home Assistant: reads phase currents, device power and requests.

By default (shadow mode) the hub only computes and publishes limits. A device is controlled only
when its own "Styrning" switch is on; then `control.Actuator` decides what to write.
"""

from __future__ import annotations

import logging
from collections import deque
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, UnitOfPower
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .balancer import Balancer, DeviceSpec, Request, class_rank
from .reserve import ReserveMeter
from .control import CONTROL_DOMAINS, Actuator, Call
from .const import (
    CONF_CLASS, CONF_CONTROL_ENTITY, CONF_FUSE_A, CONF_GRID_POWER, CONF_HOLD_S, CONF_KIND, CONF_MARGIN_A, CONF_MAX_KW, CONF_MIN_INTERVAL_S,
    CONF_MIN_KW, CONF_OVERLOAD_A, CONF_PHASE_L1, CONF_PHASE_L2, CONF_PHASE_L3, CONF_PHASES, CONF_POWER_SENSOR,
    CONF_PRIORITY, CONF_RECOVER_S, CONF_REQUEST_SENSOR, CONF_SETBACK_C, CONF_MIN_ON_S, CONF_CLIMATE_OFF, CONF_STALE_S, DEFAULT_SETBACK_C,
    DEFAULTS, DOMAIN, KIND_BATTERY, KIND_DEFAULTS, LOG_SIZE, ON_OFF_KINDS,
    PHASE_NAMES, SUBENTRY_DEVICE, UPDATE_INTERVAL_S,
)

_LOGGER = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_LIMITING = "begransar"
STATUS_FAILSAFE = "failsafe"
STATUS_STARTING = "startar"

SOURCE_PHASES = "fas"       # the phase sensors
SOURCE_GRID = "nat"         # estimated from the grid power
SOURCE_NONE = "ingen"

PLANNER_DOMAIN = "battery_planner"


def _float(state: State | None) -> float | None:
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE, ""):
        return None
    try:
        return float(state.state)
    except (TypeError, ValueError):
        return None


def power_kw(state: State | None) -> float | None:
    """A power sensor's value in kW (W is converted)."""
    v = _float(state)
    if v is None:
        return None
    unit = (state.attributes.get("unit_of_measurement") or "").strip()
    if unit == UnitOfPower.WATT:
        return v / 1000
    if unit == UnitOfPower.MEGA_WATT:
        return v * 1000
    return v


def read_request(state: State | None, now: datetime) -> Request | None:
    """A planner's request sensor: state = kW, attributes min_kw, klass, giltig_till, skal."""
    kw = power_kw(state)
    if kw is None or kw <= 0:
        return None
    attrs = state.attributes
    until = attrs.get("giltig_till")
    if until:
        parsed = dt_util.parse_datetime(str(until))
        if parsed is not None and dt_util.as_utc(parsed) < dt_util.as_utc(now):
            return None
    min_kw = attrs.get("min_kw")
    try:
        min_kw = None if min_kw is None else float(min_kw)
    except (TypeError, ValueError):
        min_kw = None
    cls = attrs.get("klass") or attrs.get("prioritet")
    return Request(kw=kw, min_kw=min_kw, cls=str(cls) if cls else None, reason=str(attrs.get("skal") or ""))


class PhaseBalancerHub:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass, self.entry = hass, entry
        cfg = {**DEFAULTS, **entry.data, **entry.options}
        self.cfg = cfg
        self.phase_ids = [cfg.get(CONF_PHASE_L1), cfg.get(CONF_PHASE_L2), cfg.get(CONF_PHASE_L3)]
        self.devices: dict[str, dict[str, Any]] = {
            sid: dict(sub.data) | {"name": sub.title}
            for sid, sub in entry.subentries.items() if sub.subentry_type == SUBENTRY_DEVICE
        }
        self.specs = [self._spec(sid, d) for sid, d in self.devices.items()]
        self.balancer = Balancer(float(cfg[CONF_FUSE_A]), float(cfg[CONF_MARGIN_A]), self.specs,
                                 hold_s=float(cfg[CONF_HOLD_S]), recover_s=float(cfg[CONF_RECOVER_S]),
                                 overload_a=float(cfg.get(CONF_OVERLOAD_A) or 0))
        self.status = STATUS_STARTING
        self.measurement_age_s: float | None = None
        self.source = SOURCE_NONE
        self.reserve = ReserveMeter()
        self._learned: datetime | None = None   # the phase report the reserve last learned from
        self.draws: dict[str, float] = {}
        self._unsubs: list = []
        # Control: one actuator per device with a usable control entity (never the battery: its
        # planner writes the charge rate, following our allocation when its request sensor says
        # `foljer_tilldelning`); each is off until its switch is turned on
        self.actuators: dict[str, Actuator] = {}
        for spec in self.specs:
            d = self.devices[spec.id]
            ent = d.get(CONF_CONTROL_ENTITY) or ""
            if ent.split(".", 1)[0] in CONTROL_DOMAINS and d.get(CONF_KIND) != KIND_BATTERY:
                self.actuators[spec.id] = Actuator(spec, ent, float(d.get(CONF_SETBACK_C, DEFAULT_SETBACK_C)),
                                                   float(d.get(CONF_MIN_ON_S, KIND_DEFAULTS.get(d.get(CONF_KIND), {}).get(CONF_MIN_ON_S, 0)) or 0),
                                                   bool(d.get(CONF_CLIMATE_OFF, False)))
        self.control_on: dict[str, bool] = {sid: False for sid in self.actuators}
        self._store: Store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.control")
        self._stored: dict[str, Any] = {}
        self._wish: dict[str, float] = {}   # what a device without a planner drew before we held it
        self.log: deque[dict[str, Any]] = deque(maxlen=LOG_SIZE)   # what was balanced, newest last
        self._was_limited: dict[str, bool] = {}

    @property
    def signal(self) -> str:
        return f"{DOMAIN}_{self.entry.entry_id}_update"

    @staticmethod
    def _spec(sid: str, d: dict[str, Any]) -> DeviceSpec:
        phases = tuple(PHASE_NAMES.index(p) for p in d.get(CONF_PHASES, PHASE_NAMES) if p in PHASE_NAMES) or (0, 1, 2)
        return DeviceSpec(
            id=sid,
            name=d["name"],
            phases=phases,
            max_kw=float(d.get(CONF_MAX_KW, 0) or 0),
            min_kw=float(d.get(CONF_MIN_KW, 0) or 0),
            priority=int(d.get(CONF_PRIORITY, 5)),
            default_class=d.get(CONF_CLASS, "komfort"),
            on_off=d.get(CONF_KIND) in ON_OFF_KINDS,
            min_interval_s=float(d.get(CONF_MIN_INTERVAL_S, 0) or 0),
        )

    # ---------- lifecycle ----------
    async def async_load(self) -> None:
        """Values saved before a restart, so a device we held can still be given back."""
        data = await self._store.async_load() or {}
        for sid, act in self.actuators.items():
            act.load(data.get(sid))
        self.log.extend(e for e in data.get("_logg") or [] if isinstance(e, dict))
        self._stored = self._dump()

    @callback
    def async_start(self) -> None:
        watched = [e for e in self.phase_ids if e]
        for d in self.devices.values():
            watched += [e for e in (d.get(CONF_POWER_SENSOR), d.get(CONF_REQUEST_SENSOR)) if e]
        if watched:
            self._unsubs.append(async_track_state_change_event(self.hass, watched, self._on_change))
        self._unsubs.append(async_track_time_interval(self.hass, self._on_tick, timedelta(seconds=UPDATE_INTERVAL_S)))
        self.async_update()

    @callback
    def async_stop(self) -> None:
        while self._unsubs:
            self._unsubs.pop()()
        now = dt_util.utcnow()
        for sid, act in self.actuators.items():
            act.last_write = None
            self._run(act.release(self.hass.states.get(act.entity_id), now), sid, now)
        self._save()

    @callback
    def set_control(self, sid: str, on: bool) -> None:
        """The device's switch: on lets the hub write to it, off gives it back at once."""
        if sid not in self.actuators:
            return
        self.control_on[sid] = on
        if not on:
            act = self.actuators[sid]
            act.last_write = None
            self._run(act.release(self.hass.states.get(act.entity_id), dt_util.utcnow()), sid)
            self._save()
        self.async_update()

    @property
    def controlling(self) -> bool:
        return any(self.control_on.values())

    def follows(self, sid: str) -> bool:
        """A planner controls the device after our allocation (e.g. Batteriplaneraren, which
        writes the battery's charge rate from its "Tilldelad" sensor): its request sensor
        has the attribute `foljer_tilldelning`."""
        ent = self.devices.get(sid, {}).get(CONF_REQUEST_SENSOR)
        st = self.hass.states.get(ent) if ent else None
        return bool(st is not None and st.attributes.get("foljer_tilldelning"))

    def planner_guards(self, sid: str) -> bool:
        """Batteriplaneraren limits the battery with its own fuse guard: its charge limit sensor
        has `skydd` = `eget` (or `eget_reserv`) and it controls the inverter."""
        if self.devices.get(sid, {}).get(CONF_KIND) != KIND_BATTERY:
            return False
        for ent in er.async_get(self.hass).entities.values():
            if ent.platform == PLANNER_DOMAIN and ent.domain == "sensor" and ent.unique_id.endswith("_charge_limit"):
                st = self.hass.states.get(ent.entity_id)
                if st is not None and st.attributes.get("lage") == "styr" \
                        and st.attributes.get("skydd") in ("eget", "eget_reserv"):
                    return True
        return False

    def controlled(self, sid: str) -> bool:
        """We write to the device, or its planner follows our allocation."""
        return self.control_on.get(sid, False) or self.follows(sid)

    def held(self, sid: str) -> bool:
        """The hub holds the device now: switched off, lowered or set back by us, or limited
        while its planner follows the allocation."""
        act = self.actuators.get(sid)
        if act is not None and act.engaged and self.control_on.get(sid, False):
            return True
        return sid not in self.actuators and self.follows(sid) and self.balancer.devices[sid].limited

    def note(self, sid: str) -> str:
        if sid in self.actuators and self.control_on.get(sid):
            return self.actuators[sid].note
        if self.follows(sid):
            return "planeraren följer tilldelningen"
        return self.actuators[sid].note if sid in self.actuators else ""

    def _log(self, sid: str, text: str, now: datetime) -> None:
        spec = next((s for s in self.specs if s.id == sid), None)
        self.log.append({
            "tid": dt_util.as_local(now).isoformat(timespec="seconds"),
            "enhet": spec.name if spec else sid,
            "handling": text,
            "faser_a": [round(c, 1) for c in self.balancer.currents],
        })

    def _run(self, call: Call | None, sid: str | None = None, now: datetime | None = None) -> None:
        if call is None:
            return
        if sid is not None:
            self._log(sid, call.reason, now or dt_util.utcnow())
        _LOGGER.info("%s: %s.%s %s (%s)", self.entry.title, call.domain, call.service, call.data, call.reason)
        self.hass.async_create_task(
            self.hass.services.async_call(call.domain, call.service, call.data, blocking=False))

    def _dump(self) -> dict[str, Any]:
        return {**{sid: a.dump() for sid, a in self.actuators.items()}, "_logg": list(self.log)}

    def _save(self) -> None:
        data = self._dump()
        if data != self._stored:
            self._stored = data
            self._store.async_delay_save(lambda: data, 1)

    def _control(self, now: datetime, failsafe: bool) -> None:
        hard = self.balancer.hard
        for sid, act in self.actuators.items():
            state = self.hass.states.get(act.entity_id)
            if failsafe or not self.control_on.get(sid):
                self._run(act.release(state, now), sid, now)
            else:
                self._run(act.step(state, self.balancer.devices[sid], now, hard), sid, now)
        if not failsafe:
            self._log_limits(now)
        self._save()

    def _log_limits(self, now: datetime) -> None:
        """Devices we do not write to: log when they start and stop being limited."""
        for spec in self.specs:
            d = self.balancer.devices[spec.id]
            was, is_ = self._was_limited.get(spec.id, False), d.limited
            self._was_limited[spec.id] = is_
            if was == is_ or self.control_on.get(spec.id):
                continue
            if self.follows(spec.id):
                via = "planeraren följer"
            elif self.planner_guards(spec.id):
                via = "sänks av batteriplaneraren"
            else:
                via = "styrs inte"
            if is_:
                self._log(spec.id, f"begränsad till {d.limit_kw:.2f} av {d.requested_kw:.2f} kW ({via})", now)
            else:
                self._log(spec.id, "inte längre begränsad", now)

    @callback
    def _on_change(self, _event: Event) -> None:
        self.async_update()

    @callback
    def _on_tick(self, _now: datetime) -> None:
        self.async_update()

    # ---------- the loop ----------
    def _phase_currents(self, now: datetime) -> list[float] | None:
        states = [self.hass.states.get(e) if e else None for e in self.phase_ids]
        values = [_float(s) for s in states]
        if any(v is None for v in values):
            self.measurement_age_s = None
            return None
        newest = max(s.last_reported for s in states)
        self.measurement_age_s = max(0.0, (now - newest).total_seconds())
        if self.measurement_age_s > float(self.cfg[CONF_STALE_S]):
            return None
        return [abs(v) for v in values]

    def _grid_kw(self, now: datetime) -> float | None:
        """The total grid power, or None when it is not configured, missing or silent."""
        ent = self.cfg.get(CONF_GRID_POWER)
        state = self.hass.states.get(ent) if ent else None
        kw = power_kw(state)
        if kw is None or (now - state.last_reported).total_seconds() > float(self.cfg[CONF_STALE_S]):
            return None
        return kw

    def _measure(self, now: datetime) -> list[float] | None:
        """Phase currents from the phase sensors, else estimated from the grid power."""
        currents, grid = self._phase_currents(now), self._grid_kw(now)
        if grid is not None:
            # Signed power: a battery that delivers lowers the current on its phases
            devices = [(power_kw(self.hass.states.get(self.devices[s.id].get(CONF_POWER_SENSOR) or "")) or 0.0,
                        s.phases) for s in self.specs]
            self.reserve.observe(now, grid, devices)
            if currents is not None:
                reported = max(self.hass.states.get(e).last_reported for e in self.phase_ids)
                if reported != self._learned:
                    self._learned = reported
                    self.reserve.learn(now, currents, grid, devices)
        if currents is not None:
            source = SOURCE_PHASES
        elif grid is not None:
            source, currents = SOURCE_GRID, self.reserve.estimate(now, grid, devices)
        else:
            source = SOURCE_NONE
        if source == SOURCE_GRID and self.source != SOURCE_GRID:
            _LOGGER.info("Fasmätningen är tyst; räknar på nätets effekt i stället")
        self.source = source
        return currents

    def _requests(self, now: datetime) -> dict[str, Request]:
        out: dict[str, Request] = {}
        for spec in self.specs:
            d = self.devices[spec.id]
            if d.get(CONF_REQUEST_SENSOR):
                req = read_request(self.hass.states.get(d[CONF_REQUEST_SENSOR]), now)
                if req:
                    out[spec.id] = req
                continue
            # No planner: the device asks for what it draws now (an element for its full power)
            draw = self.draws.get(spec.id, 0.0)
            kw = spec.max_kw if spec.on_off and spec.max_kw > 0 and draw > 0.05 else draw
            act = self.actuators.get(spec.id)
            if act is not None and act.engaged and self.control_on.get(spec.id):
                # While we hold it (a switch off, a charger lowered) its draw is our doing, not its
                # wish: it keeps asking for what it drew before, so it shows as limited and only
                # gets its power back when the phases have room for it.
                # A charger that could charge but does not has no car to charge, and asks for nothing.
                if not act.idle_by_itself(draw):
                    kw = max(kw, self._wish.get(spec.id, spec.max_kw if spec.on_off else 0.0))
            else:
                self._wish[spec.id] = kw
            if kw > 0.05:
                out[spec.id] = Request(kw=kw)
        return out

    @callback
    def async_update(self) -> None:
        now = dt_util.utcnow()
        self.draws = {}
        for spec in self.specs:
            kw = power_kw(self.hass.states.get(self.devices[spec.id].get(CONF_POWER_SENSOR) or ""))
            self.draws[spec.id] = max(0.0, kw or 0.0)
        currents = self._measure(now)
        if currents is None:
            if self.status != STATUS_FAILSAFE:
                _LOGGER.warning("Fasmätningen saknas eller är för gammal (%s s); failsafe", self.measurement_age_s)
            self.status = STATUS_FAILSAFE
            self._control(now, failsafe=True)
        else:
            held = {s.id for s in self.specs if self.follows(s.id)
                    or (s.id in self.actuators and self.actuators[s.id].engaged and self.control_on.get(s.id))}
            self.balancer.update(now, currents, self.draws, self._requests(now), held)
            self.status = STATUS_LIMITING if self.balancer.limiting else STATUS_OK
            self._control(now, failsafe=False)
        async_dispatcher_send(self.hass, self.signal)

    def info(self) -> dict[str, Any]:
        return {
            "lage": "styr" if self.controlling else "skugga",
            "matningens_alder_s": None if self.measurement_age_s is None else round(self.measurement_age_s, 1),
            "matning": self.source,
            "sakring_a": self.balancer.fuse_a,
            **self.balancer.info(),
            "enheter": self._device_list(),
            "logg": list(reversed(self.log)),
        }

    def _device_list(self) -> list[dict[str, Any]]:
        """Devices in the order they get room: class, then priority (10 first)."""
        def cls(spec: DeviceSpec) -> str:
            return self.balancer.devices[spec.id].cls or spec.default_class
        order = sorted(range(len(self.specs)),
                       key=lambda i: (class_rank(cls(self.specs[i])), -self.specs[i].priority, i))
        out = []
        for n, i in enumerate(order, 1):
            spec, d = self.specs[i], self.balancer.devices[self.specs[i].id]
            out.append({
                "ordning": n,
                "namn": spec.name,
                "klass": cls(spec),
                "prioritet": spec.priority,
                "faser": [PHASE_NAMES[p] for p in spec.phases],
                "drar_kw": round(self.draws.get(spec.id, 0.0), 2),
                "tilldelad_kw": round(d.limit_kw, 2),
                "begart_kw": round(d.requested_kw, 2),
                "begransad": d.limited,
                "styrs": self.controlled(spec.id),
                "lastbalanserad": self.held(spec.id),
                "styrning": self.note(spec.id),
            })
        return out
