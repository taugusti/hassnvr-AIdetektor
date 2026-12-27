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


def test_postprocess_end2end_and_groups():
    import numpy as np
    from aidetektor.detector import group_map, postprocess
    names = {0: "animal", 1: "person", 2: "vehicle"}
    g = group_map(names)
    out = np.array([[10, 10, 50, 50, 0.8, 0], [0, 0, 1, 1, 0.01, 1]], np.float32)
    d = postprocess(out, 1.0, 0, 0, names, 0.3, groups=g)
    assert len(d) == 1 and d[0].group == "animal"
    assert group_map({i: str(i) for i in range(80)})[16] == "animal"


def test_merge_animals():
    from aidetektor.detector import Det
    from aidetektor.engine import merge_animals
    main = [Det(16, "dog", "animal", 0.33, (0, 0, 10, 10)), Det(0, "person", "person", 0.5, (50, 50, 60, 70))]
    wild = [Det(0, "animal", "animal", 0.9, (0, 0, 10, 11)), Det(0, "animal", "animal", 0.7, (100, 100, 120, 120))]
    out = merge_animals(main, wild)
    assert len(out) == 3 and max(d.score for d in out if d.group == "animal") == 0.9


def test_swinging_object_never_triggers_with_min_travel():
    from aidetektor.tracker import Tracker
    from aidetektor.detector import Det
    tr = Tracker()
    ev = []
    for i in range(60):  # feeder swinging +-8 px around x=400 in a 640x480 frame
        x = 400 + (8 if i % 2 else -8)
        ev += tr.update([Det(0, "animal (MD)", "animal", 0.8, (x, 100, x + 30, 140))], min_hits=3, max_misses=3,
                        move_rel=0.2, require_movement=True, min_travel=0.05, frame_wh=(640, 480), now=1000 + i)
    assert ev == []


def test_hopping_hare_at_1fps_triggers():
    from aidetektor.tracker import Tracker
    from aidetektor.detector import Det
    tr = Tracker()
    ev = []
    for i in range(6):  # 25x20 box jumping 30 px per sample: no IoU overlap between samples
        x = 100 + 30 * i
        ev += tr.update([Det(0, "animal (MD)", "animal", 0.6, (x, 300, x + 25, 320))], min_hits=3, max_misses=3,
                        move_rel=0.2, require_movement=True, min_travel=0.05, frame_wh=(640, 480), now=1000 + i)
    assert len(ev) == 1


def _car(x1, w=300, y1=100, h=150):
    return Det(2, "car", "vehicle", 0.9, (x1, y1, x1 + w, y1 + h))


def test_parked_car_lost_and_jittering_never_triggers():
    tr = Tracker()
    ev = []
    t = 1000
    kw = dict(min_hits=2, max_misses=5, move_rel=0.7, require_movement=True, min_travel=0.05,
              frame_wh=(704, 576), leave_iou=0.3)
    for i in range(400):          # parked 80 s at 5 fps
        ev += tr.update([_car(200)], now=t, **kw); t += 0.2
    for i in range(10):           # lost (people in front)
        ev += tr.update([], now=t, **kw); t += 0.2
    for i in range(100):          # found again, box jumping in width (occlusion, dusk)
        w = 300 if i % 2 else 200
        x = 200 if i % 3 else 260
        ev += tr.update([_car(x, w)], now=t, **kw); t += 0.2
    assert ev == []


def test_parked_car_driving_away_triggers_once():
    tr = Tracker()
    ev = []
    t = 1000
    kw = dict(min_hits=2, max_misses=5, move_rel=0.7, require_movement=True, min_travel=0.05,
              frame_wh=(704, 576), leave_iou=0.3)
    for i in range(400):
        ev += tr.update([_car(200)], now=t, **kw); t += 0.2
    for i in range(30):
        ev += tr.update([_car(200 + 12 * i)], now=t, **kw); t += 0.2
    assert len(ev) == 1


def test_animal_inside_person_is_dropped():
    from aidetektor.engine import filter_dets
    cam = {"classes": ["person", "animal"], "min_score": 0.45, "min_area": 0.0, "max_area": 1.0,
           "exclude_zones": [], "groups": {}}
    dets = [Det(0, "person", "person", 0.8, (100, 100, 200, 300)),
            Det(16, "dog", "animal", 0.9, (110, 150, 190, 260))]
    assert [d.group for d in filter_dets(cam, 640, 480, dets)] == ["person"]


def test_cars_side_by_side_flickering_do_not_swap():
    tr = Tracker()
    ev = []
    t = 1000
    kw = dict(min_hits=2, max_misses=5, move_rel=0.7, require_movement=True, min_travel=0.05,
              frame_wh=(640, 480), leave_iou=0.3)
    a = Det(2, "car", "vehicle", 0.6, (565, 30, 640, 95))
    b = Det(2, "car", "vehicle", 0.6, (565, 95, 640, 210))
    c = Det(2, "car", "vehicle", 0.6, (580, 155, 640, 470))
    for i in range(600):         # each car seen only now and then
        dets = [d for k, d in enumerate((a, b, c)) if (i + k) % 3 == 0]
        ev += tr.update(dets, now=t, **kw); t += 0.2
    assert ev == []


def test_car_box_merging_with_neighbour_is_not_movement():
    tr = Tracker()
    ev = []
    t = 1000
    kw = dict(min_hits=2, max_misses=5, move_rel=0.7, require_movement=True, min_travel=0.05,
              frame_wh=(640, 480), leave_iou=0.3)
    for i in range(300):   # box alternates between one car and that car merged with the one below
        box = (565, 95, 640, 210) if i % 4 else (565, 95, 640, 470)
        ev += tr.update([Det(2, "car", "vehicle", 0.6, box)], now=t, **kw); t += 0.2
    assert ev == []


def test_car_track_does_not_walk_through_merged_box_to_neighbour():
    tr = Tracker()
    ev = []
    t = 1000
    kw = dict(min_hits=2, max_misses=15, move_rel=0.7, require_movement=True, min_travel=0.05,
              frame_wh=(640, 480), leave_iou=0.3)
    top, merged, low = (564, 31, 640, 100), (564, 31, 640, 210), (567, 80, 640, 210)
    seq = [top] * 5 + [merged] * 3 + [low] * 5
    for i in range(400):
        ev += tr.update([Det(2, "car", "vehicle", 0.6, seq[i % len(seq)])], now=t, **kw); t += 0.2
    assert ev == []


def test_arriving_car_growing_triggers_once():
    tr = Tracker()
    ev = []
    t = 1000
    kw = dict(min_hits=2, max_misses=5, move_rel=0.7, require_movement=True, min_travel=0.05,
              frame_wh=(640, 480), leave_iou=0.3)
    for i in range(60):        # drives down the driveway towards the camera, growing
        s = 1 + 0.04 * i
        x1, y1 = 300 - 20 * s, 10 + 4 * i
        ev += tr.update([Det(2, "car", "vehicle", 0.8, (x1, y1, x1 + 60 * s, y1 + 40 * s))], now=t, **kw); t += 0.2
    for i in range(300):       # parks
        ev += tr.update([Det(2, "car", "vehicle", 0.8, (x1, y1, x1 + 60 * s, y1 + 40 * s))], now=t, **kw); t += 0.2
    assert len(ev) == 1
