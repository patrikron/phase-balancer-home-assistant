from datetime import datetime, timedelta

from custom_components.phase_balancer.balancer import (
    Balancer, DeviceSpec, Request, a_to_kw, allocate, free_per_phase, kw_to_a,
)

T0 = datetime(2026, 12, 4, 18, 0, 0)
L1, L2, L3 = 0, 1, 2


def test_conversions_round_trip():
    assert round(kw_to_a(11.04, 3), 2) == 16.0
    assert round(a_to_kw(16, 3), 2) == 11.04
    assert round(kw_to_a(0.92, 1), 1) == 4.0


def test_free_per_phase_takes_device_draw_back_out():
    car = DeviceSpec("car", "Bil", (L1, L2, L3), 11.0)
    # 14 A on every phase, of which the car draws 10 A per phase
    free = free_per_phase([14, 14, 14], 16, 1, [car], {"car": a_to_kw(10, 3)})
    assert [round(f, 2) for f in free] == [11.0, 11.0, 11.0]


def test_single_phase_load_only_uses_its_own_phase():
    el = DeviceSpec("el1", "Element L1", (L1,), 1.0, on_off=True)
    alloc, left = allocate([el], {"el1": Request(1.0)}, [10.0, 0.5, 10.0])
    assert alloc["el1"] == 1.0
    assert round(left[L1], 2) == round(10 - kw_to_a(1.0, 1), 2)
    assert left[L2] == 0.5


def test_on_off_device_gets_nothing_when_it_does_not_fit():
    el = DeviceSpec("el2", "Element L2", (L2,), 1.0, on_off=True)
    alloc, left = allocate([el], {"el2": Request(1.0)}, [10.0, 3.0, 10.0])
    assert alloc["el2"] == 0.0
    assert left[L2] == 3.0


def test_charger_drawing_under_its_minimum_still_gets_what_it_draws():
    car = DeviceSpec("car", "Laddbox", (L1, L2, L3), 11.0, min_kw=4.1, default_class="planerad")
    alloc, _ = allocate([car], {"car": Request(4.02)}, [8.0, 8.0, 8.0])
    assert alloc["car"] == 4.02
    # but not when even that does not fit
    alloc, _ = allocate([car], {"car": Request(4.02)}, [5.0, 5.0, 5.0])
    assert alloc["car"] == 0.0


def test_class_beats_priority_and_priority_breaks_ties():
    battery = DeviceSpec("bat", "Batteri", (L1, L2, L3), 10.0, priority=8, default_class="planerad")
    car = DeviceSpec("car", "Bil", (L1, L2, L3), 11.0, min_kw=4.1, priority=5, default_class="planerad")
    free = [12.0, 12.0, 12.0]   # about 8.3 kW three-phase
    alloc, _ = allocate([car, battery], {"bat": Request(6.0), "car": Request(11.0)}, free)
    assert alloc["bat"] == 6.0          # higher priority in the same class goes first
    assert alloc["car"] == 0.0          # 2.3 kW left is under the car's 4.1 kW minimum
    alloc, _ = allocate([car, battery], {"bat": Request(6.0), "car": Request(11.0, cls="maste")}, free)
    assert round(alloc["car"], 2) == round(a_to_kw(12, 3), 2)   # a must-class request wins over priority
    assert alloc["bat"] == 0.0


def test_limit_goes_down_after_hold_and_at_once_over_the_fuse():
    car = DeviceSpec("car", "Bil", (L1, L2, L3), 11.0, min_kw=4.1)
    b = Balancer(16, 1, [car], hold_s=45, recover_s=180)
    draw = {"car": a_to_kw(10, 3)}
    req = {"car": Request(a_to_kw(10, 3))}
    # 15.5 A on L2: over the 15 A target but under the fuse -> wait for hold_s
    b.update(T0, [12, 15.5, 12], draw, req)
    assert b.devices["car"].limit_kw == 11.0
    b.update(T0 + timedelta(seconds=50), [12, 15.5, 12], draw, req)
    assert round(b.devices["car"].limit_kw, 2) == round(a_to_kw(9.5, 3), 2)
    assert b.devices["car"].limited
    # 17 A on L2: over the fuse -> down at once
    b.update(T0 + timedelta(seconds=55), [12, 17, 12], draw, req)
    assert round(b.devices["car"].limit_kw, 2) == round(a_to_kw(8, 3), 2)
    assert b.devices["car"].day["sankningar"] == 2


def test_limit_goes_up_only_after_recover_time():
    el = DeviceSpec("el", "Element", (L2,), 1.0, on_off=True)
    b = Balancer(16, 1, [el], hold_s=45, recover_s=180)
    on = {"el": Request(1.0)}
    b.update(T0, [5, 17, 5], {"el": 1.0}, on)
    assert b.devices["el"].limit_kw == 0.0
    b.update(T0 + timedelta(seconds=60), [5, 6, 5], {"el": 0.0}, on)
    assert b.devices["el"].limit_kw == 0.0
    b.update(T0 + timedelta(seconds=250), [5, 6, 5], {"el": 0.0}, on)
    assert b.devices["el"].limit_kw == 1.0
    assert not b.limiting


def test_device_without_request_is_not_limited():
    pool = DeviceSpec("pool", "Pool", (L3,), 2.0, on_off=True, default_class="overskott")
    b = Balancer(16, 1, [pool])
    b.update(T0, [16.5, 16.5, 16.5], {}, {})
    assert b.devices["pool"].limit_kw == 2.0
    assert not b.limiting


def test_device_following_its_own_draw_is_not_limited_when_there_is_room():
    # A heat pump without a planner asks for what it draws; a small rise must not count as limited
    hp = DeviceSpec("hp", "Luftvärmepump", (L2,), 2.4)
    b = Balancer(16, 1, [hp], hold_s=45, recover_s=180)
    b.update(T0, [2.5, 5.0, 1.2], {"hp": 0.98}, {"hp": Request(0.98)})
    b.update(T0 + timedelta(seconds=60), [2.5, 5.0, 1.2], {"hp": 0.6}, {"hp": Request(0.6)})
    b.update(T0 + timedelta(seconds=65), [2.5, 5.2, 1.2], {"hp": 1.0}, {"hp": Request(1.0)})
    assert b.devices["hp"].limit_kw == 2.4
    assert not b.limiting


def test_statistics_book_minutes_over_target_and_lost_energy():
    car = DeviceSpec("car", "Bil", (L1, L2, L3), 11.0)
    b = Balancer(16, 1, [car], hold_s=0)
    draw = {"car": 6.9}
    req = {"car": Request(6.9)}
    b.update(T0, [16.5, 16.5, 16.5], draw, req)
    b.update(T0 + timedelta(minutes=4), [16.5, 16.5, 16.5], draw, req)
    assert round(b.day["over_mal_min"], 1) == 4.0
    assert round(b.day["over_sakring_min"], 1) == 4.0
    d = b.devices["car"]
    assert round(d.day["begransad_min"], 1) == 4.0
    assert d.day["forlorad_kwh"] > 0
    assert b.info()["tyngsta_fas"] == 1


def test_left_kw_is_set_by_the_fullest_phase():
    b = Balancer(16, 1, [])
    b.update(T0, [5, 12, 3], {}, {})
    assert round(b.left_kw, 2) == round(a_to_kw(3, 3), 2)


def test_small_overload_waits_for_hold_and_a_large_one_cuts_at_once():
    vvb = DeviceSpec("vvb", "VVB", (L2, L3), 3.1, on_off=True)
    b = Balancer(16, 0, [vvb], hold_s=120, recover_s=180, overload_a=2)
    on = {"vvb": Request(3.1)}
    draw = {"vvb": 3.1}
    b.update(T0, [3, 10, 17.6], draw, on)            # 1.6 A over the fuse: allowed for hold_s
    assert b.devices["vvb"].limit_kw == 3.1
    assert not b.hard
    b.update(T0 + timedelta(seconds=60), [3, 10, 17.6], draw, on)
    assert b.devices["vvb"].limit_kw == 3.1
    b.update(T0 + timedelta(seconds=125), [3, 10, 17.6], draw, on)
    assert b.devices["vvb"].limit_kw == 0.0         # still there after hold_s: off
    b2 = Balancer(16, 0, [vvb], hold_s=120, recover_s=180, overload_a=2)
    b2.update(T0, [3, 10, 18.5], draw, on)           # more than 2 A over: off at once
    assert b2.hard
    assert b2.devices["vvb"].limit_kw == 0.0


def test_old_low_limit_does_not_hold_back_a_device_that_fits():
    """The heat pump's limit was lowered while the phase was full. When it starts on a phase with
    plenty of room it is not limited, unless it is held (then the limit rises slowly)."""
    pump = DeviceSpec("lvp", "LVP", (2,), 1.5, min_interval_s=600)
    for held, limited in ((set(), False), ({"lvp"}, True)):
        b = Balancer(16, 0, [pump], hold_s=0, recover_s=240)
        b.update(T0, [1, 1, 15.3], {"lvp": 0.35}, {"lvp": Request(0.35)})
        assert b.devices["lvp"].limit_kw < 0.55
        b.update(T0 + timedelta(seconds=78), [1.8, 1.6, 8.5], {"lvp": 0.58}, {"lvp": Request(0.58)}, held)
        assert b.devices["lvp"].limited is limited


def test_a_device_that_does_not_fit_is_still_limited():
    pump = DeviceSpec("lvp", "LVP", (2,), 1.5, min_interval_s=600)
    b = Balancer(16, 0, [pump], hold_s=0, recover_s=240)
    b.update(T0, [1, 1, 17], {"lvp": 0.58}, {"lvp": Request(0.58)})
    assert b.devices["lvp"].limited
