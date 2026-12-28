"""Simple IoU tracker with a movement requirement.

A detection only becomes an *event* when the same object is seen in `min_hits`
frames AND has moved. Parked cars and garden figures therefore never trigger,
but a parked car that drives away does (it moves away from where it was first seen).
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field

from .detector import Det

_ids = itertools.count(1)


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def moved(a, b, rel: float) -> bool:
    """True if box b's centre is more than rel × box size away from a's centre."""
    ax, ay = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
    bx, by = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    w = max(1.0, (a[2] - a[0] + b[2] - b[0]) / 2)
    h = max(1.0, (a[3] - a[1] + b[3] - b[1]) / 2)
    return abs(bx - ax) / w > rel or abs(by - ay) / h > rel


def _area(b) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def shift(a, b, wh) -> float:
    """Whole-box movement from a to b as fraction of the frame: both edges must move the same way
    (a box that only grows, shrinks or merges with a neighbour has not moved)."""
    W, H = wh
    def same(d1, d2):
        return min(abs(d1), abs(d2)) if d1 * d2 > 0 else 0.0
    return max(same(b[0] - a[0], b[2] - a[2]) / W, same(b[1] - a[1], b[3] - a[3]) / H)


def travel(a, b, wh) -> float:
    """How far box b has travelled from box a, as fraction of the frame (largest of centre and
    bottom-centre shift, x relative to width, y relative to height)."""
    W, H = wh
    acx, acy, abx = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2, a[3]
    bcx, bcy, bbx = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, b[3]
    return max(abs(bcx - acx) / W, abs(bcy - acy) / H, abs(bbx - abx) / H)


@dataclass
class Track:
    group: str
    box: tuple
    first_box: tuple
    name: str
    score: float
    id: int = field(default_factory=lambda: next(_ids))
    hits: int = 1
    misses: int = 0
    created: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    anchor: tuple = ()                 # box at last movement
    last_move: float = 0.0             # time of last real movement
    has_moved: bool = False
    travelled: float = 0.0             # max travel from first box, fraction of frame
    ref_box: tuple = ()                # where the object started (or the parked spot it was found on)
    left_spot: bool = False            # has left its starting/parked spot (IoU below leave_iou)
    confirmed: bool = False
    best_score: float = 0.0
    reported: bool = False             # event already raised for this track
    first_frame: object = field(default=None, repr=False)   # picture where the track started (set by the engine)

    def as_dict(self) -> dict:
        return {"id": self.id, "group": self.group, "class": self.name, "score": round(self.best_score, 3),
                "hits": self.hits, "moving": self.has_moved, "travel": round(self.travelled, 3), "confirmed": self.confirmed,
                "box": [round(v) for v in self.box], "age_s": round(time.time() - self.created, 1)}


SMALL_AREA = 0.02        # boxes below this fraction of the frame may use nearest-neighbour matching
STATIC_AFTER_S = 60      # a track that has stood still this long marks a "parked" spot
STATIC_KEEP_S = 1800     # parked spots are remembered this long after last seen


class Tracker:
    def __init__(self):
        self.tracks: list[Track] = []
        self.static: list[list] = []   # [group, box, last_seen] – spots where something stood still

    def update(self, dets: list[Det], *, min_hits, max_misses: int, move_rel,
               require_movement: bool, now: float | None = None, min_travel=0.0,
               frame_wh: tuple | None = None, leave_iou=1.01) -> list[Track]:
        """Feed one frame's detections. Returns tracks that just became confirmed+moving.
        min_hits / move_rel / min_travel may be numbers or functions of the group.
        min_travel (fraction of frame, needs frame_wh) requires the object to have actually
        crossed part of the picture, so swinging or flickering things in one spot never trigger."""
        now = now or time.time()
        hits_of = min_hits if callable(min_hits) else (lambda g: min_hits)
        move_of = move_rel if callable(move_rel) else (lambda g: move_rel)
        trav_of = min_travel if callable(min_travel) else (lambda g: min_travel)
        leave_of = leave_iou if callable(leave_iou) else (lambda g: leave_iou)
        new_events: list[Track] = []
        unmatched = list(range(len(dets)))
        for t in sorted(self.tracks, key=lambda t: -t.hits):
            best, best_iou = None, 0.25
            for i in unmatched:
                d = dets[i]
                if d.group != t.group:
                    continue
                # a box that suddenly doubles or halves is another object, or two merged into one
                ra = _area(d.box) / max(1.0, _area(t.box))
                if not 0.5 <= ra <= 2.0:
                    continue
                v = iou(t.box, d.box)
                if v > best_iou:
                    best, best_iou = i, v
            bw, bh = t.box[2] - t.box[0], t.box[3] - t.box[1]
            if (best is None and frame_wh and t.group in ('animal', 'small_animal')
                    and bw * bh < SMALL_AREA * frame_wh[0] * frame_wh[1]):
                # fallback for small, fast or sparsely sampled animals (e.g. a hopping hare at 1 fps):
                # nearest same-group detection within reach of the old box. Only for small objects –
                # big ones (cars side by side) would jump to their neighbour.
                reach = min(1.5 * max(bw, bh), 0.15 * frame_wh[0])
                tcx, tcy = (t.box[0] + t.box[2]) / 2, (t.box[1] + t.box[3]) / 2
                best_d = reach
                for i in unmatched:
                    d = dets[i]
                    if d.group != t.group:
                        continue
                    # never take a detection that belongs to another track or another parked spot
                    if any(u is not t and u.group == d.group and iou(u.box, d.box) > 0.25 for u in self.tracks):
                        continue
                    if any(sp[0] == d.group and iou(sp[1], d.box) > 0.3 and iou(sp[1], t.box) < 0.3
                           for sp in self.static):
                        continue
                    dw, dh = d.box[2] - d.box[0], d.box[3] - d.box[1]
                    if not (0.4 < (dw * dh) / max(1.0, bw * bh) < 2.5):
                        continue
                    dist = ((d.box[0] + d.box[2]) / 2 - tcx) ** 2 + ((d.box[1] + d.box[3]) / 2 - tcy) ** 2
                    dist = dist ** 0.5
                    if dist < best_d:
                        best, best_d = i, dist
            if best is None:
                t.misses += 1
                continue
            unmatched.remove(best)
            d = dets[best]
            t.box, t.name, t.score = d.box, d.name, d.score
            t.best_score = max(t.best_score, d.score)
            t.hits += 1
            t.misses = 0
            t.last_seen = now
            if frame_wh:
                f = shift if t.group == "vehicle" else travel
                t.travelled = max(t.travelled, f(t.ref_box or t.first_box, d.box, frame_wh))
            if iou(t.ref_box or t.first_box, d.box) < float(leave_of(t.group)):
                t.left_spot = True
            if moved(t.anchor or t.first_box, d.box, move_of(t.group)):
                t.has_moved = True
                t.last_move = now
                t.anchor = d.box
        for i in unmatched:
            d = dets[i]
            # a new track on a spot where something of the same kind stood still (a parked car whose
            # track was lost behind a person, in the dark, ...) is measured from that spot
            spot = max((s for s in self.static if s[0] == d.group), key=lambda s: iou(s[1], d.box), default=None)
            ref = spot[1] if spot and iou(spot[1], d.box) >= 0.3 else d.box
            self.tracks.append(Track(d.group, d.box, d.box, d.name, d.score, best_score=d.score,
                                     anchor=ref, ref_box=ref, created=now, last_seen=now))
        for t in self.tracks:
            if t.misses == 0 and now - t.created >= STATIC_AFTER_S and t.travelled < 0.02:
                for s in self.static:
                    if s[0] == t.group and iou(s[1], t.box) >= 0.5:
                        s[1], s[2] = t.box, now
                        break
                else:
                    self.static.append([t.group, t.box, now])
        self.static = [s for s in self.static if now - s[2] <= STATIC_KEEP_S]
        self.tracks = [t for t in self.tracks if t.misses <= max_misses]
        for t in self.tracks:
            far = (not frame_wh or t.travelled >= float(trav_of(t.group))) and t.left_spot
            ok = t.hits >= hits_of(t.group) and ((t.has_moved and far) or not require_movement)
            if ok and not t.confirmed:
                t.confirmed = True
                if not require_movement:
                    t.last_move = now
            if t.confirmed and not t.reported:
                t.reported = True
                new_events.append(t)
        return new_events

    def active_groups(self, hold_s, require_movement: bool, now: float | None = None) -> dict[str, list[Track]]:
        """Groups with a confirmed track that moved (or was seen) within hold_s seconds (number or f(group))."""
        now = now or time.time()
        hold_of = hold_s if callable(hold_s) else (lambda g: hold_s)
        out: dict[str, list[Track]] = {}
        for t in self.tracks:
            if not t.confirmed:
                continue
            ref = t.last_move if require_movement else t.last_seen
            if now - ref <= hold_of(t.group):
                out.setdefault(t.group, []).append(t)
        return out
