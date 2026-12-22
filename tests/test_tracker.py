from aidetektor.detector import Det
from aidetektor.tracker import Tracker


def det(x, group="vehicle"):
    return Det(2, "car", group, 0.9, (x, 100, x + 100, 160))


def run(xs, **kw):
    tr, events = Tracker(), []
    args = dict(min_hits=3, max_misses=3, move_rel=0.35, require_movement=True)
    args.update(kw)
    for i, x in enumerate(xs):
        events += tr.update([det(x)], now=1000 + i, **args)
    return tr, events


def test_parked_car_never_triggers():
    tr, ev = run([200] * 20)
    assert ev == [] and tr.active_groups(15, True, now=1020) == {}


def test_moving_car_triggers_once():
    tr, ev = run([200 + 20 * i for i in range(10)])
    assert len(ev) == 1


def test_parked_car_that_drives_away_triggers():
    tr, ev = run([200] * 10 + [200 + 25 * i for i in range(1, 6)])
    assert len(ev) == 1


def test_no_movement_requirement():
    tr, ev = run([200] * 5, require_movement=False)
    assert len(ev) == 1


def test_per_group_hold_and_hits():
    tr = Tracker()
    for i, x in enumerate([200 + 20 * k for k in range(4)]):
        tr.update([det(x, "animal")], min_hits=lambda g: 2 if g == "animal" else 5, max_misses=3,
                  move_rel=lambda g: 0.1, require_movement=True, now=1000 + i)
    assert tr.active_groups(lambda g: 60 if g == "animal" else 1, True, now=1040).get("animal")
