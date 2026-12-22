"""Phase balancing in pure Python (no Home Assistant imports, so it can be tested on its own).

The balancer keeps every phase under the main fuse. Each controllable device is described by a
``DeviceSpec`` (which phases it uses, how much it can draw, its priority). A device may have a
``Request`` from a planner (or from its own measured draw). Each update:

1. ``free_per_phase()``: room per phase = fuse − margin − uncontrolled load. The uncontrolled load is
   the measured phase current minus what the controlled devices draw right now, so a device's own
   current is never counted against itself.
2. ``allocate()``: hand out the room in order of class, then the user's priority (10 = highest).
   A device only uses room on its own phases, and gets 0 rather than less than its minimum.
3. ``Balancer.update()``: turns the allocation into a limit per device, quickly down and slowly up
   (the same rhythm as the battery planner's ``PhaseGuard``): down at once when a phase is over the
   fuse itself, after ``hold_s`` seconds when it is only over the target, and up again only after
   ``recover_s`` seconds with room to spare. A small overload (up to ``overload_a`` amps over the
   fuse) is treated like being over the target: a fuse carries that for a long time (a gG fuse is
   specified not to blow at 1.25 × its rating for an hour), so a short peak does not cut anything.

In shadow mode the limits are only published. Nothing is written to any device.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

VOLT = 230.0
CLASSES = ("maste", "planerad", "komfort", "overskott")   # in order of precedence
EPS = 1e-6


def kw_to_a(kw: float, n_phases: int) -> float:
    """Current per phase for a load spread evenly over ``n_phases`` phases."""
    return kw * 1000 / (VOLT * max(1, n_phases))


def a_to_kw(a: float, n_phases: int) -> float:
    return a * VOLT * max(1, n_phases) / 1000


def class_rank(cls: str | None) -> int:
    return CLASSES.index(cls) if cls in CLASSES else CLASSES.index("komfort")


@dataclass
class DeviceSpec:
    id: str
    name: str
    phases: tuple[int, ...]          # 0 = L1, 1 = L2, 2 = L3
    max_kw: float
    min_kw: float = 0.0              # below this the device gets 0 (a car cannot charge at 4 A)
    priority: int = 5                # 1–10, 10 wins within a class
    default_class: str = "komfort"   # class when the request does not name one
    on_off: bool = False             # an element or relay: all or nothing
    min_interval_s: float = 0.0      # least time between two raises of the limit


@dataclass
class Request:
    kw: float
    min_kw: float | None = None
    cls: str | None = None
    reason: str = ""


def free_per_phase(currents: list[float], fuse_a: float, margin_a: float,
                   specs: list[DeviceSpec], draws: dict[str, float]) -> list[float]:
    """Amps left per phase for the controlled devices, before any of them is counted."""
    base = [abs(c) for c in currents]
    for spec in specs:
        a = kw_to_a(max(0.0, draws.get(spec.id, 0.0)), len(spec.phases))
        for p in spec.phases:
            base[p] -= a
    return [fuse_a - margin_a - max(0.0, b) for b in base]


def allocate(specs: list[DeviceSpec], requests: dict[str, Request],
             free: list[float]) -> tuple[dict[str, float], list[float]]:
    """kW per requesting device, and the amps left per phase afterwards."""
    left = list(free)
    order = sorted(
        (i for i, s in enumerate(specs) if s.id in requests and requests[s.id].kw > EPS),
        key=lambda i: (class_rank(requests[specs[i].id].cls or specs[i].default_class), -specs[i].priority, i),
    )
    out: dict[str, float] = {}
    for i in order:
        spec, req = specs[i], requests[specs[i].id]
        n = len(spec.phases)
        want = min(req.kw, spec.max_kw) if spec.max_kw > 0 else req.kw
        room = max(0.0, a_to_kw(min(left[p] for p in spec.phases), n))
        least = want if spec.on_off else (spec.min_kw if req.min_kw is None else req.min_kw)
        # A charger at its lowest current often draws a little under min_kw
        # (6 A × 3 at 223 V is 4.0 kW, not 4.1). What it already draws fits.
        least = min(least, want)
        give = min(want, room)
        if give + EPS < least:
            give = 0.0
        for p in spec.phases:
            left[p] -= kw_to_a(give, n)
        out[spec.id] = give
    return out, left


@dataclass
class DeviceState:
    limit_kw: float
    requested_kw: float = 0.0
    allocated_kw: float = 0.0
    cls: str = "komfort"
    reason: str = ""
    changes: int = 0
    over_since: datetime | None = None
    free_since: datetime | None = None
    last_change: datetime | None = None
    day: dict[str, Any] = field(default_factory=dict)

    @property
    def limited(self) -> bool:
        return self.requested_kw > 0.05 and self.limit_kw + 0.01 < self.requested_kw


def _new_day() -> dict[str, Any]:
    return {"begransad_min": 0.0, "forlorad_kwh": 0.0, "sankningar": 0}


class Balancer:
    """Limits per device that keep every phase under the fuse."""

    def __init__(self, fuse_a: float, margin_a: float, specs: list[DeviceSpec],
                 hold_s: float = 45, recover_s: float = 180, overload_a: float = 0.0) -> None:
        self.fuse_a, self.margin_a = fuse_a, margin_a
        self.overload_a = max(0.0, overload_a)
        self.specs = list(specs)
        self.hold_s, self.recover_s = hold_s, recover_s
        self.devices = {s.id: DeviceState(limit_kw=s.max_kw, cls=s.default_class, day=_new_day()) for s in specs}
        self.currents: list[float] = [0.0, 0.0, 0.0]
        self.left_a: list[float] = [fuse_a - margin_a] * 3
        self.free_a: list[float] = [fuse_a - margin_a] * 3
        self.day: dict[str, Any] = {"over_mal_min": 0.0, "over_sakring_min": 0.0, "hogsta_a": 0.0}
        self._day_key: str | None = None
        self._last: datetime | None = None

    @property
    def limiting(self) -> bool:
        return any(d.limited for d in self.devices.values())

    @property
    def hard(self) -> bool:
        """A phase is over the fuse by more than the allowed overload: act at once."""
        return bool(self.currents) and max(self.currents) > self.fuse_a + self.overload_a + EPS

    @property
    def left_kw(self) -> float:
        """kW a symmetric three-phase load could add now (the fullest phase decides)."""
        return max(0.0, a_to_kw(min(self.left_a), 3))

    def _book(self, now: datetime) -> None:
        key = now.date().isoformat()
        if key != self._day_key:
            self._day_key = key
            self.day = {"over_mal_min": 0.0, "over_sakring_min": 0.0, "hogsta_a": 0.0}
            for d in self.devices.values():
                d.day = _new_day()
        dt = 0.0 if self._last is None else max(0.0, min(300.0, (now - self._last).total_seconds()))
        self._last = now
        if not dt:
            return
        worst = max(self.currents) if self.currents else 0.0
        if worst > self.fuse_a - self.margin_a:
            self.day["over_mal_min"] += dt / 60
        if worst > self.fuse_a:
            self.day["over_sakring_min"] += dt / 60
        for d in self.devices.values():
            if d.limited:
                d.day["begransad_min"] += dt / 60
                d.day["forlorad_kwh"] += (d.requested_kw - d.limit_kw) * dt / 3600

    def update(self, now: datetime, currents: list[float], draws: dict[str, float],
               requests: dict[str, Request], held: frozenset[str] | set[str] = frozenset()) -> bool:
        """Feed a measurement. Returns True when any limit changed.

        ``held``: devices that are cut right now (by us or by their planner). Their limits only
        rise slowly. For any other device a limit left over from an earlier shortage is lifted at
        once to what it draws, when that fits: otherwise a heat pump that starts on a nearly empty
        phase would count as limited until ``recover_s`` and its ``min_interval_s`` have passed.
        """
        self._book(now)    # the period up to now is booked with the state that applied then
        self.currents = [abs(c) for c in currents]
        self.day["hogsta_a"] = round(max(self.day["hogsta_a"], max(self.currents)), 1)
        self.free_a = free_per_phase(self.currents, self.fuse_a, self.margin_a, self.specs, draws)
        alloc, self.left_a = allocate(self.specs, requests, self.free_a)
        hard = self.hard

        changed = False
        for spec in self.specs:
            d = self.devices[spec.id]
            req = requests.get(spec.id)
            d.requested_kw = req.kw if req else 0.0
            d.cls = (req.cls if req and req.cls else spec.default_class)
            d.reason = req.reason if req else ""
            d.allocated_kw = alloc.get(spec.id, 0.0)
            target = self._ceiling(spec, alloc)
            old = d.limit_kw
            if spec.id not in held and draws.get(spec.id, 0.0) > 0.05 and not d.allocated_kw + EPS < d.requested_kw:
                fits = d.allocated_kw if spec.on_off else min(d.allocated_kw, draws[spec.id])
                if fits > d.limit_kw + EPS:
                    # Not a raise of its own: the slow rise of the rest keeps its timers
                    d.limit_kw = old = fits
                    changed = True
            if target + EPS < d.limit_kw:
                d.free_since = None
                d.over_since = d.over_since or now
                if hard or (now - d.over_since).total_seconds() >= self.hold_s:
                    d.limit_kw, d.over_since = target, None
            elif target > d.limit_kw + EPS:
                d.over_since = None
                d.free_since = d.free_since or now
                waited = (now - d.free_since).total_seconds() >= self.recover_s
                spaced = d.last_change is None or (now - d.last_change).total_seconds() >= spec.min_interval_s
                if waited and spaced:
                    d.limit_kw, d.free_since = target, None
            else:
                d.over_since = d.free_since = None
            if abs(d.limit_kw - old) > EPS:
                d.changes += 1
                d.last_change = now
                if d.limit_kw < old:
                    d.day["sankningar"] += 1
                changed = True
        return changed

    def _ceiling(self, spec: DeviceSpec, alloc: dict[str, float]) -> float:
        """How much the device may draw: its share plus the room still left on its phases.

        The share alone follows what the device draws right now, so a heat pump that
        rises from 0.98 to 1.0 kW would count as limited although the phase is empty.
        """
        if spec.id not in alloc:
            return spec.max_kw
        give = alloc[spec.id]
        if give <= EPS:
            return 0.0
        n = len(spec.phases)
        ceiling = give + max(0.0, a_to_kw(min(self.left_a[p] for p in spec.phases), n))
        return min(ceiling, spec.max_kw) if spec.max_kw > 0 else ceiling

    def device_info(self, device_id: str) -> dict[str, Any]:
        d = self.devices[device_id]
        return {
            "begart_kw": round(d.requested_kw, 2),
            "tilldelat_nu_kw": round(d.allocated_kw, 2),
            "klass": d.cls,
            "skal": d.reason,
            "begransad": d.limited,
            "andringar": d.changes,
            "idag": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in d.day.items()},
        }

    def info(self) -> dict[str, Any]:
        worst = max(range(3), key=lambda i: self.currents[i]) + 1
        return {
            "faser_a": [round(c, 1) for c in self.currents],
            "tyngsta_fas": worst,
            "mal_a": round(self.fuse_a - self.margin_a, 1),
            "overlast_a": round(self.overload_a, 1),
            "okontrollerad_a": [round(self.fuse_a - self.margin_a - f, 1) for f in self.free_a],
            "kvar_a": [round(x, 1) for x in self.left_a],
            "idag": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in self.day.items()},
        }
