from __future__ import annotations

from dataclasses import dataclass
from math import log1p
import re
import unicodedata

import numpy as np
from PIL import Image


WIDTH = 360
LANES = (-1, 0, 1)
NUMBER_PATTERNS = {
    "boost": r"[+xX×*]?[1-9][0-9]{0,2}",
    "penalty": r"-[1-9][0-9]{0,2}",
    "recruit": r"[1-9][0-9]{0,2}",
}


@dataclass(frozen=True)
class TrackObject:
    kind: str
    x: float
    y: float
    width: int
    height: int
    value: str = ""

    def contains(self, x: float, y: float) -> bool:
        return abs(x - self.x) <= self.width / 2 and abs(y - self.y) <= self.height / 2 + 3


@dataclass(frozen=True)
class Field:
    height: int
    hud: bool
    player_x: float | None
    objects: tuple[TrackObject, ...]

    @property
    def crossing_y(self) -> float:
        return self.height * 0.719


@dataclass(frozen=True)
class Tactic:
    kind: str
    lane: int | None = None

    def matches(self, item: TrackObject, field: Field) -> bool:
        return item.kind == self.kind and (self.lane is None or object_lane(item, field.height) == self.lane)


def lane_pitch(y: float, height: int) -> float:
    # The track widens toward the player. Project objects at their own depth.
    return 31 + 0.258 * (y - 0.04 * height)


def lane_x(lane: int, y: float, height: int) -> float:
    return WIDTH / 2 + lane * lane_pitch(y, height)


def object_lane(item: TrackObject, height: int) -> int:
    return min(LANES, key=lambda lane: abs(lane_x(lane, item.y, height) - item.x))


def projected_x(item: TrackObject, field: Field) -> float:
    scale = lane_pitch(field.crossing_y, field.height) / lane_pitch(item.y, field.height)
    return max(17.0, min(WIDTH - 17.0, WIDTH / 2 + (item.x - WIDTH / 2) * scale))


def _regions(mask: np.ndarray, offset: int):
    """Join horizontal runs across adjacent rows, retaining component bounds."""
    previous = []
    parents = []
    bounds = []

    def root(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    padded = np.pad(mask, ((0, 0), (1, 1)))
    rows, edges = np.nonzero(padded[:, 1:] != padded[:, :-1])
    last_y = -2
    current = []
    for i in range(0, len(rows), 2):
        row, left, right = int(rows[i]), int(edges[i]), int(edges[i + 1])
        if row != last_y:
            previous = current if row == last_y + 1 else []
            current = []
            last_y = row
        touching = [root(j) for start, end, j in previous if start < right and end > left]
        if not touching:
            index = len(parents)
            parents.append(index)
            bounds.append([left, row, right, row + 1, right - left])
        else:
            index = touching[0]
            for j in set(touching[1:]) - {index}:
                a, b, c, d, area = bounds[j]
                l, t, r, bottom, count = bounds[index]
                bounds[index] = [min(l, a), min(t, b), max(r, c), max(bottom, d), count + area]
                parents[j] = index
            b = bounds[index]
            b[0], b[2], b[3] = min(b[0], left), max(b[2], right), row + 1
            b[4] += right - left
        current.append((left, right, index))
    return [(l, t + offset, r, b + offset, area)
            for i, (l, t, r, b, area) in enumerate(bounds) if parents[i] == i]


def _closed(mask: np.ndarray, size: int) -> np.ndarray:
    radius = size // 2
    for combine in (np.logical_or, np.logical_and):
        for axis in (0, 1):
            view = mask if axis == 0 else mask.T
            padded = np.pad(view, ((radius, radius), (0, 0)), mode="edge")
            filtered = padded[:len(view)].copy()
            for shift in range(1, size):
                combine(filtered, padded[shift:shift + len(view)], out=filtered)
            mask = filtered if axis == 0 else filtered.T
    return mask


def _objects(mask: np.ndarray, top: int, height: int, kind: str):
    for left, start, right, end, area in _regions(mask, top):
        x, y = (left + right) / 2, (start + end) / 2
        width, length = right - left, end - start
        pitch = lane_pitch(y, height)
        lane = min(LANES, key=lambda n: abs(x - lane_x(n, y, height)))
        if abs(x - lane_x(lane, y, height)) > pitch * 0.45:
            continue
        if kind in {"boost", "penalty"}:
            valid = (pitch * 0.46 <= width <= pitch * 1.25
                     and width * 0.18 <= length <= width * 0.94
                     and area >= width * length * 0.42)
        else:
            valid = (pitch * 0.13 <= width <= pitch * 1.1
                     and length >= pitch * 0.09 and area >= width * length * 0.24)
        if valid:
            round_target = .76 <= width / length <= 1.28 and area >= width * length * .51
            observed_kind = "recruit" if kind == "object" and round_target else kind
            yield TrackObject(observed_kind, x, y, width, length)


def observe(pixels: np.ndarray, expected_x: float = WIDTH / 2) -> Field:
    """Detect the HUD, selectable gates, obstacles, and the controlled squad."""
    height = round(pixels.shape[0] * WIDTH / pixels.shape[1])
    rgb = Image.fromarray(pixels[:, :, :3][:, :, ::-1])
    colors = np.asarray(rgb.resize((WIDTH, height), Image.Resampling.BILINEAR), dtype=np.int16)
    red, green, blue = colors.transpose(2, 0, 1)
    bar = (red > 175) & (red - green > 68) & (red - blue > 56)
    bar_visible = np.any(bar[int(height * .06):int(height * .108), 149:255].sum(axis=1) >= 38)
    flame_visible = bar[int(height * .05):int(height * .103), 117:150].sum() >= 90
    hud = bool(bar_visible or flame_visible)
    top, bottom = int(height * .108), int(height * .75)
    section = slice(top, bottom)
    r, g, b = red[section], green[section], blue[section]
    positive = (g > 144) & (b > 145) & (g - r > 42) & (b - r > 43) & (abs(g - b) < 28)
    negative = (r > 140) & (r - g > 39) & (r - b > 25) & (b >= g - 8)
    emerald = (g > 124) & (g - r > 47) & (g - b > 17) & (g - b < 100)
    enemy = (r >= 89) & (r <= 233) & (r - g >= 26) & (r - b >= 23) & (g >= 42) & (g <= 151)
    gates = [
        *_objects(_closed(positive, 5), top, height, "boost"),
        *_objects(_closed(negative, 3), top, height, "penalty"),
        *_objects(_closed(emerald, 5), top, height, "object"),
    ]
    # Leave enemies visible next to a gate while avoiding double counting the gate.
    for gate in gates:
        x, y = int(gate.x), int(gate.y) - top
        half_w, half_h = gate.width // 2 + 3, gate.height // 2 + 2
        enemy[max(0, y - half_h):y + half_h, max(0, x - half_w):x + half_w] = False
    enemies = list(_objects(_closed(enemy, 7), top, height, "enemy"))

    skin = ((red > 163) & (green > 123) & (blue > 108) & (red - green >= 29)
            & (red - green <= 85) & (green - blue >= 5) & (green - blue <= 40))
    stripe = skin[int(height * .676):int(height * .727)]
    weights = stripe.sum(axis=0)
    window = np.arange(WIDTH)
    head_band = slice(int(height * .65), int(height * .688))
    hair = ((red[head_band] < 87) & (green[head_band] < 83) & (blue[head_band] < 84)
            & (abs(red[head_band] - green[head_band]) < 25))
    head = np.convolve(hair.sum(axis=0), np.ones(13), mode="same")
    proximity = np.maximum(0.13, 1 - abs(window - expected_x) / 97)
    body = np.convolve(weights, np.ones(19), mode="same")
    density = body * (1 + np.minimum(.65, head / 130)) * proximity
    peak = int(np.argmax(density))
    edge = (abs(window - peak) <= 11) & (weights > 0)
    player = float(np.average(window[edge], weights=weights[edge])) if density[peak] >= 8 else None
    if player is not None:
        enemies = [item for item in enemies if not (
            item.y > height * .68 and abs(item.x - player) < 14
        )]
    return Field(height, hud, player, tuple(gates + enemies))


def apply_gate_values(field: Field, hits: list[tuple[str, float, float]]) -> Field:
    updated = []
    for item in field.objects:
        matches = []
        if pattern := NUMBER_PATTERNS.get(item.kind):
            for text, x, y in hits:
                text = unicodedata.normalize("NFKC", text).replace(" ", "").replace("−", "-")
                if item.contains(x, y) and re.fullmatch(pattern, text):
                    matches.append((abs(x - item.x) + abs(y - item.y), text))
        label = min(matches)[1] if matches else ""
        updated.append(TrackObject(item.kind, item.x, item.y, item.width, item.height, label))
    return Field(field.height, field.hud, field.player_x, tuple(updated))


def _utility(item: TrackObject, crossing: float) -> float:
    if item.kind == "penalty":
        return -46 - (log1p(int(item.value[1:])) if item.value else 0)
    if item.kind == "enemy":
        distance = crossing - item.y - item.height / 2
        if distance < 48:
            return -5 - min(5, item.width / 15)
        return 3.4 if distance < 240 else 1
    if item.kind == "recruit":
        return 28 - min(7, log1p(int(item.value))) if item.value else 24
    if item.kind == "object":
        return .2
    if not item.value:
        return 12
    if item.value[0] in "xX×*":
        return 14 + 6 * log1p(int(item.value[1:]))
    return 10 + 6 * log1p(int(item.value.lstrip("+")))


def _score(item: TrackObject, field: Field, tactic: Tactic | None, preference: str | None) -> float:
    value = _utility(item, field.crossing_y)
    if preference == item.kind and value > 0:
        value += 13
    if tactic and tactic.matches(item, field) and value > 0:
        value += 15 if tactic.lane is None else 27
    return value


def choose_lane(
    field: Field, player_x: float, previous: int,
    tactic: Tactic | None = None, *, preference: str | None = None,
) -> int:
    """Score reachable routes, weighting imminent objects above distant choices."""
    crossing = field.crossing_y
    h = field.height
    items = sorted((item for item in field.objects if h * .103 < item.y <= crossing + 9),
                   key=lambda item: item.y, reverse=True)
    rows = []
    for item in items:
        if not rows or rows[-1][0].y - item.y > max(10, lane_pitch(item.y, h) * .19):
            rows.append([item])
        else:
            rows[-1].append(item)
    if not rows:
        return previous

    values = {lane: 0.0 for lane in LANES}
    for index in range(min(5, len(rows)) - 1, -1, -1):
        row = rows[index]
        pressure = {lane: 0.0 for lane in LANES}
        for item in row:
            lane = object_lane(item, h)
            pressure[lane] += _score(item, field, tactic, preference)
        if tactic or preference:
            for item in row:
                if item.kind == "penalty" and crossing - item.y <= 72:
                    lane = object_lane(item, h)
                    pressure[lane] = min(pressure[lane], -46)
        available = crossing - row[0].y
        if index == 0:
            current = min(LANES, key=lambda lane: abs(lane_x(lane, crossing, h) - player_x))
            for lane in LANES:
                distance = abs(lane_x(lane, crossing, h) - player_x)
                # A distant target should not pull the squad through a nearby danger.
                if lane != current and abs(lane - current) == 2 and pressure[0] <= -18:
                    pressure[lane] -= max(0, 100 - available) * .7
                pressure[lane] -= distance * (.021 if available > 63 else .07)
                pressure[lane] += (1.1 if available > 85 else 3.0) if lane == previous else 0
        values = {
            lane: pressure[lane] + .59 * max(values[next_lane] - 3.8 * abs(next_lane - lane)
                                              for next_lane in LANES)
            for lane in LANES
        }
    return max(LANES, key=values.__getitem__)


def aim_point(
    field: Field, lane: int, tactic: Tactic | None = None, *, preference: str | None = None,
) -> float:
    crossing = field.crossing_y
    targets = [item for item in field.objects
               if field.height * .105 < item.y <= crossing + 7
               and object_lane(item, field.height) == lane
               and item.kind in {"recruit", "boost", "enemy"}]
    if not targets:
        return lane_x(lane, crossing, field.height)
    # First line up with anything the squad is about to cross, then hold
    # the firing line through the recruit sphere or the gate board.
    nearest = max(item.y for item in targets)
    next_row = [item for item in targets if nearest - item.y <= max(14, lane_pitch(nearest, field.height) * .34)]
    if (tactic or preference) and nearest < crossing - 48:
        preferred = [item for item in targets
                     if (tactic.matches(item, field) if tactic else item.kind == preference)
                     and _utility(item, crossing) > 0]
        if preferred:
            next_row = preferred
    target = max(next_row, key=lambda item: _score(item, field, tactic, preference))
    return projected_x(target, field)
