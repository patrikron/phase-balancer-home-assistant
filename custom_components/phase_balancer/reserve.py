"""Reserve measurement: phase currents estimated from the house's total grid power (pure Python).

Used when the phase sensors are silent. While they work, ``learn()`` keeps the last few samples of
what each phase carries besides the known devices, and of the grid power besides them. When they go
silent, ``estimate()`` starts from those samples, adds what the devices draw now, and puts an
increase of the unknown load on *every* phase, since the total does not say where it is. The
estimate is therefore on the safe side: it can limit more than needed, but not less when the
unknown load only grows.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from statistics import median

VOLT = 230.0
SAMPLES = 9             # the last reports from the phase sensors (often one per phase); their median is used
WINDOW_S = 30           # an increase counts when it has lasted this long (the sensors do not keep pace)
BASE_VALID_S = 1800     # after this the load may have moved between the phases
MIN_IMBALANCE = 1.3     # heaviest phase / mean phase when nothing better is known


class ReserveMeter:
    def __init__(self) -> None:
        self._samples: deque[tuple[datetime, list[float], float]] = deque(maxlen=SAMPLES)
        self._rest: deque[tuple[datetime, float]] = deque()

    @staticmethod
    def _split(devices: list[tuple[float, tuple[int, ...]]]) -> tuple[list[float], float]:
        """The devices' current per phase and total kW (negative = delivers, a battery)."""
        amps, total = [0.0, 0.0, 0.0], 0.0
        for kw, phases in devices:
            total += kw
            for p in phases:
                amps[p] += kw * 1000 / VOLT / len(phases)
        return amps, total

    def learn(self, now: datetime, currents: list[float], grid_kw: float,
              devices: list[tuple[float, tuple[int, ...]]]) -> None:
        """A new report from the phase sensors, with the grid power at the same time."""
        amps, total = self._split(devices)
        self._samples.append((now, [c - a for c, a in zip(currents, amps)], grid_kw - total))

    def observe(self, now: datetime, grid_kw: float, devices: list[tuple[float, tuple[int, ...]]]) -> None:
        """Called at every update, so that a short difference between the sensors can be told apart."""
        self._rest.append((now, grid_kw - self._split(devices)[1]))
        # Keep one value at or before the window's start: it tells what the load was when it began
        while len(self._rest) > 1 and (now - self._rest[1][0]).total_seconds() >= WINDOW_S:
            self._rest.popleft()

    def estimate(self, now: datetime, grid_kw: float,
                 devices: list[tuple[float, tuple[int, ...]]]) -> list[float]:
        mean = abs(grid_kw) * 1000 / VOLT / 3
        if not self._samples:
            return [mean * MIN_IMBALANCE] * 3
        amps, _total = self._split(devices)
        rest_then = median(s[2] for s in self._samples)
        rest_now = min((r for _t, r in self._rest), default=rest_then)
        more = max(0.0, rest_now - rest_then) * 1000 / VOLT
        old = (now - self._samples[-1][0]).total_seconds() > BASE_VALID_S
        floor = mean * MIN_IMBALANCE if old else 0.0
        return [max(floor, 0.0, median(s[1][p] for s in self._samples) + amps[p] + more) for p in range(3)]
