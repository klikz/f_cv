""" "V2" usuli — cv_grok `runtime` vazifasi mantig'ining to'liq ko'chirmasi (model ishlatilmaydi).

Dalillar: harakat zonasidagi kadrlar farqi (impulslar yoki o'rgatilgan sikl shabloni — SPRING DTW), ixtiyoriy
indikator lampa (rang/yorqinlik), ixtiyoriy nazorat (reference) zonasi — yorug'lik sakrashi, ixtiyoriy odam vetosi.
`CycleClock` (unknown → running → idle_pending → stopped) ularni ish / to'xtash / noma'lum soniyalariga aylantiradi.

f_cv bilan moslik (`CycleEngine` interfeysi): `step()` hodisalari (`StateChange`, `Cycle`), `d_run` / `d_stop`
(orqaga tuzatish bilan — yig'indi bazadagi intervallar yig'indisiga aynan teng), `sm.state` / `sm.since`, `ref`.
- idle_pending — interval o'zgarmaydi (ish davom etayotgandek). `idle_timeout` o'tsa — butun pauza orqaga sanab
  "to'xtagan" (`StateChange("stopped", idle_since)`); undan oldin faollik qaytsa — pauza ish vaqtiga kiradi.
- resumed / started — dalil kutish (hold) boshlangan paytdan.
- ishonchsiz kadr (lighting / occluded) va kadrlar uzilishi (> 2 s) — "noma'lum" interval, mantiqiy holat saqlanadi.
Kun bo'yicha bo'lish ko'chirilmagan: f_cv intervallarni smena chegarasida o'zi bo'ladi.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from vision.motion.signal import Cycle, EngineParams, ReferenceTracker, StateChange

MAX_FRAME_GAP_SEC = 2.0
IDLE_TIMEOUT_MIN = 10
IDLE_TIMEOUT_MAX = 86400
CYCLE_SECONDS_MIN = 1.0
CYCLE_SECONDS_MAX = 600.0
SIGNAL_MODES = ("motion", "light", "both")
COUNT_MODES = ("pulse", "template")
MATCHER_VERSION = 2
MAX_CYCLE_VARIANTS = 3
MOTION_GATE_SHARE = 0.4
DEDUP_SLACK_SEC = 1.0
LIGHT_COLORS = ("green", "yellow", "red", "any")
GRID = 4
FEATURE_SIZE = GRID * GRID + 1
SAMPLE_FPS = 5.0
ZONE_LONG_SIDE = 160
PIXEL_DELTA = 15
LIGHTING_LIMIT = 0.35
MIN_PULSE_GAP_SEC = 0.3
PULSE_RELEASE = 0.7
LAMP_WINDOW_SEC = 2.0
LAMP_ON_SHARE = 0.2
LAMP_VALUE_MIN = 170
LAMP_SATURATION_MIN = 70
LIGHT_HOLD_SEC = 2.0
OCCLUSION_HOLD_SEC = 10.0
REFRACTORY_SHARE = 0.6
PULSE_SPAN_CYCLES = 3.0
PERSON_ZONE_SHARE = 0.10
LINK_GAP = 600.0  # sikl davomiyligi: oldingi sikldan shu vaqtgacha — to'liq davr shu nuqtadan
HUE_RANGES = {"green": ((35, 90),), "yellow": ((15, 35),), "red": ((0, 10), (160, 180))}

DEFAULTS: dict[str, Any] = {
    "signal_mode": "motion",
    "light_roi": None,
    "reference_roi": None,
    "light_color": "green",
    "cycle_seconds": 8.0,
    "motion_threshold": 0.02,
    "light_threshold": 0.3,
    "resume_cycles": 2,
    "pulses_per_cycle": 1,
    "idle_timeout_seconds": 120,
    "person_veto": True,
    "count_mode": "pulse",
    "cycle_models": [],
}


class RuntimeConfigError(ValueError):
    pass


# ---------------------------------------------------------------- konfiguratsiya


def _pair(value, label: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise RuntimeConfigError(f"{label}: [x, y] bo'lishi kerak")
    x, y = float(value[0]), float(value[1])
    if not 0.0 <= x <= 1.0 or not 0.0 <= y <= 1.0:
        raise RuntimeConfigError(f"{label}: koordinatalar 0..1 oralig'ida bo'lishi kerak")
    return x, y


def _area(points: list[tuple[float, float]]) -> float:
    n = len(points)
    return abs(sum(points[i][0] * points[(i + 1) % n][1] - points[(i + 1) % n][0] * points[i][1] for i in range(n))) / 2


def _cross(o, a, b) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _self_intersects(points: list[tuple[float, float]]) -> bool:
    n = len(points)
    edges = [(points[i], points[(i + 1) % n]) for i in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            (p1, p2), (q1, q2) = edges[i], edges[j]
            d1, d2 = _cross(q1, q2, p1), _cross(q1, q2, p2)
            d3, d4 = _cross(p1, p2, q1), _cross(p1, p2, q2)
            if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 * d2 < 0 and d3 * d4 < 0:
                return True
    return False


def _polygon(raw, label: str, required: bool) -> list[list[float]] | None:
    if raw is None or raw == []:
        if required:
            raise RuntimeConfigError(f"{label}: kamida 3 nuqta kerak")
        return None
    if not isinstance(raw, list) or len(raw) < 3:
        raise RuntimeConfigError(f"{label}: kamida 3 nuqta kerak")
    points = [_pair(point, label) for point in raw]
    if _area(points) <= 0 or _self_intersects(points):
        raise RuntimeConfigError(f"{label}: poligon noto'g'ri yoki yuzasi nol")
    return [[round(x, 5), round(y, 5)] for x, y in points]


def roi_hash(points) -> str:
    """O'rgatilgan sikl modeli qaysi harakat zonasida o'rgatilgan: zona o'zgarsa model bekor."""
    rounded = [[round(float(x), 4), round(float(y), 4)] for x, y in points or []]
    return hashlib.sha1(json.dumps(rounded).encode("utf-8")).hexdigest()[:12]


def _number(config: dict, key: str, default, kind=float):
    try:
        return kind(config.get(key, default) if config.get(key) is not None else default)
    except (TypeError, ValueError) as exc:
        raise RuntimeConfigError(f"{key}: son bo'lishi kerak") from exc


def validate_cycle_model(model) -> dict:
    if not isinstance(model, dict):
        raise RuntimeConfigError("sikl modeli obyekt bo'lishi kerak")
    template = model.get("template")
    if not isinstance(template, list) or not 5 <= len(template) <= 400:
        raise RuntimeConfigError("sikl modeli shabloni 5..400 qatordan iborat bo'lishi kerak")
    rows = []
    for row in template:
        if not isinstance(row, list) or len(row) != FEATURE_SIZE:
            raise RuntimeConfigError(f"sikl modeli shabloni qatorlarida {FEATURE_SIZE} ta qiymat bo'lishi kerak")
        rows.append([round(float(value), 5) for value in row])
    try:
        threshold = float(model["match_threshold"])
        p10 = float(model["duration_p10"])
        median = float(model["duration_median"])
        p90 = float(model["duration_p90"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeConfigError("sikl modelida match_threshold va davomiylik statistikasi yo'q") from exc
    if not math.isfinite(threshold) or threshold <= 0:
        raise RuntimeConfigError("sikl modeli match_threshold musbat bo'lishi kerak")
    if not 0 < p10 <= median <= p90 <= CYCLE_SECONDS_MAX * 2:
        raise RuntimeConfigError("sikl modeli davomiyliklari: 0 < p10 <= median <= p90")
    min_motion = model.get("min_motion")
    try:
        min_motion = float(min_motion) if min_motion is not None else motion_gate(rows)
    except (TypeError, ValueError) as exc:
        raise RuntimeConfigError("sikl modeli min_motion son bo'lishi kerak") from exc
    if not math.isfinite(min_motion) or min_motion < 0:
        raise RuntimeConfigError("sikl modeli min_motion manfiy bo'lmasligi kerak")
    return {
        **{key: value for key, value in model.items() if key not in {"template"}},
        "template": rows,
        "match_threshold": threshold,
        "duration_p10": p10,
        "duration_median": median,
        "duration_p90": p90,
        "min_motion": round(min_motion, 6),
        "roi_hash": str(model.get("roi_hash") or ""),
    }


def motion_gate(template) -> float:
    """Moslik uchun eng kam o'rtacha harakat: shablonning o'z harakati ulushi — tinch turish sikl bo'lib o'tmaydi."""
    rows = np.asarray(template, dtype=np.float64)
    return float(MOTION_GATE_SHARE * rows[:, 0].mean()) if len(rows) else 0.0


def _cycle_models(config: dict) -> list:
    models = config.get("cycle_models")
    if models is None:
        models = [config["cycle_model"]] if config.get("cycle_model") else []
    if not isinstance(models, list):
        raise RuntimeConfigError("cycle_models ro'yxat bo'lishi kerak")
    if len(models) > MAX_CYCLE_VARIANTS:
        raise RuntimeConfigError(f"ko'pi bilan {MAX_CYCLE_VARIANTS} ta sikl varianti")
    return models


def validate_runtime_config(config: dict, motion_roi_raw=None) -> dict:
    """cv_grok `validate_runtime_config`: diapazonlar, standartlar, eskirgan modellarni tashlash.

    Harakat zonasi — f_cv `roi_polygon` (alohida beriladi); natijada ham `motion_roi` sifatida qaytadi.
    """
    config = dict(config or {})
    signal_mode = str(config.get("signal_mode") or "motion")
    if signal_mode not in SIGNAL_MODES:
        raise RuntimeConfigError(f"signal_mode: {', '.join(SIGNAL_MODES)} dan biri bo'lishi kerak")
    raw_motion = motion_roi_raw if motion_roi_raw is not None else config.get("motion_roi")
    motion_roi = _polygon(raw_motion, "Harakat zonasi (ROI)", signal_mode in {"motion", "both"})
    light_roi = _polygon(config.get("light_roi"), "Lampa zonasi", signal_mode in {"light", "both"})
    reference_roi = _polygon(config.get("reference_roi"), "Nazorat (reference) zonasi", False)
    light_color = str(config.get("light_color") or "green")
    if light_color not in LIGHT_COLORS:
        raise RuntimeConfigError(f"light_color: {', '.join(LIGHT_COLORS)} dan biri bo'lishi kerak")
    cycle_seconds = _number(config, "cycle_seconds", 8.0)
    motion_threshold = _number(config, "motion_threshold", 0.02)
    light_threshold = _number(config, "light_threshold", 0.3)
    resume_cycles = _number(config, "resume_cycles", 2, int)
    pulses_per_cycle = _number(config, "pulses_per_cycle", 1, int)
    idle_timeout = _number(config, "idle_timeout_seconds", 120, int)
    if not CYCLE_SECONDS_MIN <= cycle_seconds <= CYCLE_SECONDS_MAX:
        raise RuntimeConfigError(f"Sikl vaqti {int(CYCLE_SECONDS_MIN)}..{int(CYCLE_SECONDS_MAX)} s bo'lishi kerak")
    if not 0.0 < motion_threshold <= 1.0:
        raise RuntimeConfigError("Harakat chegarasi 0..100% oralig'ida bo'lishi kerak")
    if not 0.0 < light_threshold <= 1.0:
        raise RuntimeConfigError("Lampa chegarasi 0..100% oralig'ida bo'lishi kerak")
    if not 1 <= resume_cycles <= 10:
        raise RuntimeConfigError("Qayta ishga tushish sikllari 1..10 bo'lishi kerak")
    if not 1 <= pulses_per_cycle <= 10:
        raise RuntimeConfigError("Sikldagi impulslar soni 1..10 bo'lishi kerak")
    if not IDLE_TIMEOUT_MIN <= idle_timeout <= IDLE_TIMEOUT_MAX:
        raise RuntimeConfigError(f"To'xtash vaqti {IDLE_TIMEOUT_MIN}..{IDLE_TIMEOUT_MAX} s bo'lishi kerak")
    if idle_timeout < cycle_seconds * 2:
        raise RuntimeConfigError("To'xtash vaqti sikl vaqtining kamida 2 baravari bo'lishi kerak")
    count_mode = str(config.get("count_mode") or "pulse")
    if count_mode not in COUNT_MODES:
        raise RuntimeConfigError(f"count_mode: {', '.join(COUNT_MODES)} dan biri bo'lishi kerak")
    cycle_models = []
    for raw in _cycle_models(config):
        model = validate_cycle_model(raw)
        stale = model.get("matcher") != MATCHER_VERSION
        if stale or motion_roi is None or model["roi_hash"] != roi_hash(motion_roi):
            continue
        cycle_models.append(model)
    if count_mode == "template" and not cycle_models:
        count_mode = "pulse"
    return {
        "motion_roi": motion_roi,
        "reference_roi": reference_roi,
        "light_roi": light_roi,
        "light_color": light_color,
        "signal_mode": signal_mode,
        "cycle_seconds": cycle_seconds,
        "motion_threshold": motion_threshold,
        "light_threshold": light_threshold,
        "resume_cycles": resume_cycles,
        "pulses_per_cycle": pulses_per_cycle,
        "person_veto": bool(config.get("person_veto", True)),
        "count_mode": count_mode,
        "cycle_models": cycle_models,
        "idle_timeout_seconds": idle_timeout,
    }


def stored_config(prepared: dict) -> dict:
    """Bazaga yoziladigan V2 lug'ati (harakat zonasi `roi_polygon` ustunida turadi)."""
    return {k: v for k, v in prepared.items() if k != "motion_roi"}


def is_runtime_configured(config: dict | None, motion_roi=None) -> bool:
    config = config or {}
    mode = config.get("signal_mode") or "motion"
    if mode not in SIGNAL_MODES:
        return False
    if mode in {"motion", "both"} and not (motion_roi or config.get("motion_roi")):
        return False
    return not (mode in {"light", "both"} and not config.get("light_roi"))


def taught_models(config: dict) -> list[dict]:
    return _cycle_models(config) if config.get("count_mode") == "template" else []


def _longest_p90(config: dict) -> float | None:
    models = taught_models(config)
    return max(float(model["duration_p90"]) for model in models) if models else None


def activity_window(config: dict) -> float:
    """Oxirgi sikl dalilidan keyin uskuna qancha vaqt "ishlayapti" hisoblanadi."""
    p90 = _longest_p90(config)
    if p90 is not None:
        return max(2.0 * p90, 3.0)
    return max(1.5 * float(config["cycle_seconds"]), 2.0)


def resume_window(config: dict) -> float:
    p90 = _longest_p90(config)
    cycle = p90 if p90 is not None else float(config["cycle_seconds"])
    return cycle * (int(config["resume_cycles"]) + 1)


# ---------------------------------------------------------------- signallar


class Zone:
    def __init__(self, points, width: int, height: int) -> None:
        import cv2

        pixels = np.array([[float(x) * width, float(y) * height] for x, y in points], dtype=np.float64)
        x0 = int(max(0, math.floor(pixels[:, 0].min())))
        y0 = int(max(0, math.floor(pixels[:, 1].min())))
        x1 = int(min(width, math.ceil(pixels[:, 0].max())))
        y1 = int(min(height, math.ceil(pixels[:, 1].max())))
        self.box = (x0, y0, max(x0 + 1, x1), max(y0 + 1, y1))
        box_w = self.box[2] - self.box[0]
        box_h = self.box[3] - self.box[1]
        self.scale = min(1.0, ZONE_LONG_SIDE / max(box_w, box_h))
        self.size = (max(1, round(box_w * self.scale)), max(1, round(box_h * self.scale)))
        local = (pixels - [x0, y0]) * self.scale
        mask = np.zeros((self.size[1], self.size[0]), dtype=np.uint8)
        cv2.fillPoly(mask, [np.round(local).astype(np.int32)], 1)
        self.mask = mask.astype(bool)
        self.count = max(1, int(self.mask.sum()))
        rows = np.array_split(np.arange(self.size[1]), GRID)
        cols = np.array_split(np.arange(self.size[0]), GRID)
        self.cells = []
        for row in rows:
            for col in cols:
                if len(row) == 0 or len(col) == 0:
                    self.cells.append((slice(0, 0), slice(0, 0), 0))
                    continue
                window = (slice(int(row[0]), int(row[-1]) + 1), slice(int(col[0]), int(col[-1]) + 1))
                self.cells.append((window[0], window[1], int(self.mask[window].sum())))

    def crop(self, frame):
        import cv2

        x0, y0, x1, y1 = self.box
        part = frame[y0:y1, x0:x1]
        if part.shape[1] != self.size[0] or part.shape[0] != self.size[1]:
            part = cv2.resize(part, self.size, interpolation=cv2.INTER_AREA)
        return part

    def gray(self, frame):
        import cv2

        part = self.crop(frame)
        if part.ndim == 3:
            part = cv2.cvtColor(part, cv2.COLOR_BGR2GRAY)
        return cv2.GaussianBlur(part, (5, 5), 0)

    def covered_share(self, box) -> float:
        """Poligonning (to'g'ri to'rtburchagi emas) piksel qutisi `(x0, y0, x1, y1)` bilan qoplangan ulushi."""
        x0, y0 = self.box[0], self.box[1]
        width, height = self.size
        left = min(width, max(0, math.floor((float(box[0]) - x0) * self.scale)))
        top = min(height, max(0, math.floor((float(box[1]) - y0) * self.scale)))
        right = min(width, max(0, math.ceil((float(box[2]) - x0) * self.scale)))
        bottom = min(height, max(0, math.ceil((float(box[3]) - y0) * self.scale)))
        if right <= left or bottom <= top:
            return 0.0
        return float(self.mask[top:bottom, left:right].sum()) / self.count


class ZoneMotion:
    """Zona ichidagi o'zgargan piksellar ulushi: umumiy + 4×4 katak (17 xususiyat)."""

    def __init__(self, zone: Zone) -> None:
        self.zone = zone
        self._previous = None
        self.last_changed: np.ndarray | None = None

    def reset(self) -> None:
        self._previous = None

    def measure(self, frame) -> np.ndarray | None:
        import cv2

        gray = self.zone.gray(frame)
        previous = self._previous
        self._previous = gray
        if previous is None or previous.shape != gray.shape:
            return None
        changed = (cv2.absdiff(gray, previous) > PIXEL_DELTA) & self.zone.mask
        self.last_changed = changed
        features = np.zeros(FEATURE_SIZE, dtype=np.float64)
        features[0] = float(changed.sum()) / self.zone.count
        for index, (rows, cols, count) in enumerate(self.zone.cells, start=1):
            if count:
                features[index] = float(changed[rows, cols].sum()) / count
        return features


def lamp_score(frame, zone: Zone, color: str) -> float:
    import cv2

    part = zone.crop(frame)
    if part.ndim != 3:
        return float((part >= LAMP_VALUE_MIN)[zone.mask].mean())
    hsv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV)
    hue, saturation, value = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    lit = value >= LAMP_VALUE_MIN
    if color != "any":
        tinted = np.zeros_like(lit)
        for low, high in HUE_RANGES[color]:
            tinted |= (hue >= low) & (hue <= high)
        lit &= tinted & (saturation >= LAMP_SATURATION_MIN)
    return float(lit[zone.mask].mean())


class LampWatch:
    def __init__(self, threshold: float, window: float = LAMP_WINDOW_SEC) -> None:
        self.threshold = threshold
        self.window = window
        self._samples: deque[tuple[float, bool]] = deque()

    def observe(self, score: float, tick: float) -> bool:
        self._samples.append((tick, score >= self.threshold))
        while self._samples and tick - self._samples[0][0] > self.window:
            self._samples.popleft()
        lit = sum(1 for _tick, on in self._samples if on)
        return lit / len(self._samples) >= LAMP_ON_SHARE

    def reset(self) -> None:
        self._samples.clear()


class PulseDetector:
    def __init__(self, threshold: float, min_gap: float = MIN_PULSE_GAP_SEC) -> None:
        self.threshold = threshold
        self.min_gap = min_gap
        self.active = False
        self.last_onset: float | None = None

    def observe(self, score: float, tick: float) -> bool:
        if self.active:
            if score < self.threshold * PULSE_RELEASE:
                self.active = False
            return False
        if score < self.threshold:
            return False
        self.active = True
        if self.last_onset is not None and tick - self.last_onset < self.min_gap:
            return False
        self.last_onset = tick
        return True

    def reset(self) -> None:
        self.active = False


class PulseCycleCounter:
    def __init__(self, cycle_seconds: float, pulses_per_cycle: int) -> None:
        self.pulses_per_cycle = max(1, int(pulses_per_cycle))
        self.refractory = cycle_seconds * REFRACTORY_SHARE / self.pulses_per_cycle
        self.span = cycle_seconds * PULSE_SPAN_CYCLES
        self.pending: deque[float] = deque()
        self.last_pulse: float | None = None

    def pulse(self, tick: float) -> bool:
        if self.last_pulse is not None and tick - self.last_pulse < self.refractory:
            return False
        self.last_pulse = tick
        self.pending.append(tick)
        while tick - self.pending[0] > self.span:
            self.pending.popleft()
        if len(self.pending) < self.pulses_per_cycle:
            return False
        self.pending.clear()
        return True


# ---------------------------------------------------------------- shablon (SPRING DTW)


def feature_distance(template: np.ndarray, sample: np.ndarray) -> np.ndarray:
    return np.sqrt(((template - sample) ** 2).sum(axis=1) / template.shape[1])


@dataclass
class CycleMatch:
    start: float
    end: float
    cost: float


class TemplateMatcher:
    def __init__(
        self, template, threshold: float, min_seconds: float, max_seconds: float, min_motion: float = 0.0
    ) -> None:
        self.template = np.asarray(template, dtype=np.float64)
        self.length = len(self.template)
        self.threshold = float(threshold)
        self.min_seconds = float(min_seconds)
        self.max_seconds = float(max_seconds)
        self.min_motion = float(min_motion)
        self.reset()

    def reset(self) -> None:
        self.cost = np.full(self.length, np.inf)
        self.start = np.zeros(self.length)
        self._candidate: CycleMatch | None = None
        self._motion: deque[tuple[float, float]] = deque()

    def mean_motion(self, start: float, end: float) -> float:
        total = 0.0
        count = 0
        for tick, value in reversed(self._motion):
            if tick < start:
                break
            if tick <= end:
                total += value
                count += 1
        return total / count if count else 0.0

    def moving(self, start: float, end: float) -> bool:
        return self.min_motion <= 0 or self.mean_motion(start, end) >= self.min_motion

    def end_cost(self) -> float:
        return float(self.cost[-1] / self.length)

    def observe(self, sample, tick: float) -> CycleMatch | None:
        sample = np.asarray(sample, dtype=np.float64)
        self._motion.append((tick, float(sample[0])))
        while tick - self._motion[0][0] > self.max_seconds + 1.0:
            self._motion.popleft()
        distance = feature_distance(self.template, sample)
        options = np.stack(
            [
                np.concatenate(([np.inf], self.cost[:-1])),
                self.cost,
                np.concatenate(([np.inf, np.inf], self.cost[:-2])) + distance,
            ]
        )
        starts = np.stack(
            [np.concatenate(([0.0], self.start[:-1])), self.start, np.concatenate(([0.0, 0.0], self.start[:-2]))]
        )
        best = np.argmin(options, axis=0)
        columns = np.arange(self.length)
        cost = options[best, columns] + distance
        start = starts[best, columns]
        cost[0] = distance[0]
        start[0] = tick
        self.cost = cost
        self.start = start
        reported = None
        candidate = self._candidate
        if candidate is not None:
            overlapping = start <= candidate.end
            if (
                not np.any((cost / self.length < candidate.cost) & overlapping)
                or tick - candidate.end > self.max_seconds
            ):
                reported = candidate
                self._candidate = None
                self.cost = np.where(overlapping, np.inf, cost)
        normalized = float(self.cost[-1] / self.length)
        duration = tick - float(self.start[-1])
        if (
            normalized <= self.threshold
            and self.min_seconds <= duration <= self.max_seconds
            and (self._candidate is None or normalized < self._candidate.cost)
            and self.moving(float(self.start[-1]), tick)
        ):
            self._candidate = CycleMatch(start=float(self.start[-1]), end=tick, cost=normalized)
        return reported

    def flush(self) -> CycleMatch | None:
        """Kutilayotgan nomzodni berish va qisman moslashuvlarni tashlash (uzilish, to'silish)."""
        candidate = self._candidate
        self.reset()
        return candidate


def best_match_cost(template, samples, ticks, min_seconds: float, max_seconds: float, min_motion: float = 0.0) -> float:
    """`samples` ichida tugaydigan, yetarli harakatlanadigan har qanday moslashuvning eng kichik normallashgan narxi."""
    matcher = TemplateMatcher(template, np.inf, min_seconds, max_seconds, min_motion)
    best = np.inf
    for sample, tick in zip(samples, ticks, strict=False):
        matcher.observe(sample, float(tick))
        start = float(matcher.start[-1])
        if min_seconds <= float(tick) - start <= max_seconds and matcher.moving(start, float(tick)):
            best = min(best, matcher.end_cost())
        matcher._candidate = None
    return float(best)


# ---------------------------------------------------------------- soat (holat mashinasi)


@dataclass
class ClockState:
    """f_cv uchun ko'rinadigan holat: joriy ochiq interval holati (running / stopped / unknown) va boshi."""

    state: str = "unknown"
    since: float = 0.0


@dataclass
class CycleClock:
    """cv_grok `CycleClock`: unknown → running → idle_pending → stopped, dalil bilan qayta ishga tushish.

    `base` — ishonchli kadrlarda ochiq bo'ladigan interval holati (idle_pending — boshlangan holati saqlanadi);
    `sm` — haqiqatda ochiq interval (ishonchsiz kadr / uzilishda "unknown"). Har ishonchli `dt` `sm.state` ga
    yoziladi; qaror (to'xtash tasdiqlandi / qayta ishga tushdi) orqaga tuzatish bilan intervalni ko'chiradi.
    """

    idle_timeout: float
    resume_cycles: int = 2
    resume_window: float = 30.0
    hold_seconds: float = LIGHT_HOLD_SEC
    state: str = "unknown"
    base: str = "unknown"
    idle_since: float | None = None
    idle_elapsed: float = 0.0
    reliable: bool = True
    cycles_in_run: int = 0
    sm: ClockState = field(default_factory=ClockState)
    d_run: float = 0.0
    d_stop: float = 0.0
    lost_since: float | None = None
    _run_open: bool = False
    _evidence: deque = field(default_factory=deque)
    _hold_elapsed: float = 0.0
    _hold_start: float | None = None
    _last_tick: float | None = None
    _gap_unknown: bool = False

    # --- hisob ---
    def _add(self, state: str, dt: float) -> None:
        if state == "running":
            self.d_run += dt
        elif state == "stopped":
            self.d_stop += dt

    def _open(self, state: str, since: float, events: list) -> None:
        if self.sm.state == state:
            return
        self.sm.state, self.sm.since = state, since
        events.append(StateChange(state, since))

    def _decide(self, target: str, since: float, now: float, events: list) -> None:
        """Mantiqiy holat `target` bo'ldi `since` dan: ochiq interval orqaga sanab ko'chiriladi."""
        self.base = target
        since = min(now, max(since, self.sm.since))
        if self.sm.state != target:
            span = max(0.0, now - since)
            self._add(self.sm.state, -span)
            self._add(target, span)
            self.sm.state, self.sm.since = target, since
            events.append(StateChange(target, since))

    # --- tashqi ---
    def freeze(self, tick: float | None = None) -> bool:
        """Kadr yo'q (oqim uzildi): keyingi `dt` noma'lum. Interval "unknown" ga o'tsa True."""
        self._gap_unknown = True
        self.reliable = False
        if self.sm.state != "unknown":
            self.lost_since = self._last_tick if self._last_tick is not None else tick
            self.sm.state, self.sm.since = "unknown", self.lost_since or 0.0
            return True
        return False

    def idle_remaining(self) -> float | None:
        if self.state != "idle_pending":
            return None
        return max(0.0, self.idle_timeout - self.idle_elapsed)

    def observe(self, tick: float, *, reliable: bool, active: bool, evidence: bool = False) -> list[StateChange]:
        self.d_run = self.d_stop = 0.0
        events: list[StateChange] = []
        dt = 0.0
        gap = False
        prev = self._last_tick
        if prev is not None:
            dt = tick - prev
            if dt < 0:
                dt = 0.0
            elif dt > MAX_FRAME_GAP_SEC or self._gap_unknown:
                gap = True
        self._last_tick = tick
        was_frozen = self._gap_unknown
        self._gap_unknown = False
        if gap:
            # uzilish vaqti — noma'lum (mantiqiy holat saqlanadi)
            if self.sm.state != "unknown" and not was_frozen:
                self._open("unknown", prev if prev is not None else tick, events)
            dt = 0.0
        if evidence:
            self._evidence.append(tick)
        while self._evidence and tick - self._evidence[0] > self.resume_window:
            self._evidence.popleft()
        self.reliable = reliable
        if not reliable:
            if self.sm.state != "unknown":
                self._open("unknown", tick - dt, events)
            self._reset_hold()
            return events
        # ishonchli kadr: noma'lumdan keyin mantiqiy holat intervali qayta ochiladi
        if self.sm.state != self.base:
            self._open(self.base, tick - dt, events)
        self._accumulate(dt)
        self._transition(active, dt, tick, events)
        return events

    def _accumulate(self, dt: float) -> None:
        if dt <= 0:
            return
        self._add(self.sm.state, dt)
        if self.state == "idle_pending":
            self.idle_elapsed += dt

    def _start_idle(self, now: float) -> None:
        self.state = "idle_pending"
        self.idle_since = now
        self.idle_elapsed = 0.0
        self._reset_hold()

    def _reset_hold(self) -> None:
        self._hold_elapsed = 0.0
        self._hold_start = None

    def _resume_ready(self, active: bool, dt: float, now: float) -> bool:
        if not active:
            self._reset_hold()
            return False
        if self.resume_cycles > 0:
            if self._hold_start is None:
                self._hold_start = now
            return len(self._evidence) >= self.resume_cycles
        if self._hold_start is None:
            self._hold_start = now
            self._hold_elapsed = 0.0
        else:
            self._hold_elapsed += dt
        return self._hold_elapsed >= self.hold_seconds

    def _transition(self, active: bool, dt: float, now: float, events: list) -> None:
        if self.state == "running":
            if not active:
                self._start_idle(now)
            return
        if self.state == "idle_pending":
            if active:
                # qisqa pauza — ish vaqti
                self._decide("running", self.idle_since or now, now, events)
                self.state = "running"
                self.idle_since = None
                self.idle_elapsed = 0.0
                self._run_open = True
                return
            if self.idle_elapsed >= self.idle_timeout:
                # butun pauza orqaga sanab — to'xtash
                self._decide("stopped", self.idle_since or now, now, events)
                self.state = "stopped"
                self.cycles_in_run = 0
                self._run_open = False
            return
        if self.state == "stopped":
            if not self._resume_ready(active, dt, now):
                return
            resumed_at = self._hold_start or now
            self.state = "running"
            self.idle_since = None
            self.cycles_in_run = 0
            self._reset_hold()
            self._run_open = True
            self._decide("running", resumed_at, now, events)
            return
        if active:  # state == "unknown"
            if self._resume_ready(active, dt, now):
                started_at = self._hold_start or now
                self.state = "running"
                self._run_open = True
                self._reset_hold()
                self._decide("running", started_at, now, events)
            return
        self._start_idle(now)

    def display_state(self) -> str:
        return self.state if self.reliable else "unknown"


def make_clock(config: dict) -> CycleClock:
    """Faqat lampa rejimida sikl yo'q — `LIGHT_HOLD_SEC` yonib tursa qayta ishga tushadi."""
    return CycleClock(
        idle_timeout=float(config["idle_timeout_seconds"]),
        resume_cycles=0 if config["signal_mode"] == "light" else int(config["resume_cycles"]),
        resume_window=resume_window(config),
    )


# ---------------------------------------------------------------- dvigatel


class CycleStats:
    """Jonli sikl/daqiqa va odatiy sikl uzunligi uchun so'nggi sikl paytlari."""

    def __init__(self, keep: int = 11) -> None:
        self._ticks: deque[float] = deque(maxlen=keep)
        self.last_at: float | None = None

    def add(self, tick: float) -> None:
        self._ticks.append(tick)
        self.last_at = tick

    def average_seconds(self, longest: float) -> float | None:
        gaps = [b - a for a, b in zip(self._ticks, list(self._ticks)[1:], strict=False) if 0 < b - a <= longest]
        if not gaps:
            return None
        return float(np.median(gaps))

    def per_minute(self, tick: float, longest: float) -> float:
        average = self.average_seconds(longest)
        if average is None or not self._ticks or tick - self._ticks[-1] > longest:
            return 0.0
        return 60.0 / average


PeopleFn = Callable[[Zone], bool]


class V2Engine:
    """cv_grok `RuntimeEngine` + f_cv dvigatel interfeysi (`step`, `d_run` / `d_stop`, `sm`, `ref`, `mode`)."""

    def __init__(self, params=None, person_interval: float = 1.0) -> None:
        self.ref = ReferenceTracker()
        self.person_interval = person_interval
        self.config: dict = {}
        self.error: str | None = None
        self.clock = CycleClock(idle_timeout=float(DEFAULTS["idle_timeout_seconds"]))
        self.live: dict = {}
        self.features: np.ndarray | None = None
        self.light: float | None = None
        self.reference_value: float | None = None
        self._clock_key: tuple | None = None
        self._held: list = []  # uzilishda yakunlangan sikllar — keyingi qadamda beriladi
        self.configure(params or EngineParams(method="v2"))

    # --- f_cv interfeysi ---
    @property
    def sm(self) -> ClockState:
        return self.clock.sm

    @property
    def d_run(self) -> float:
        return self.clock.d_run

    @property
    def d_stop(self) -> float:
        return self.clock.d_stop

    @property
    def lost_since(self) -> float | None:
        return self.clock.lost_since

    def mode(self, has_home: bool = True) -> str:
        if not self.config:
            return "off"
        return "template" if self.matchers else "pulse"

    def configure(self, p) -> None:
        self.p = p
        self.ref.auto, self.ref.manual = p.auto_reference, p.reference_cycle_sec
        raw = {**DEFAULTS, **(getattr(p, "v2", None) or {})}
        try:
            config = validate_runtime_config(raw, getattr(p, "roi_polygon", None))
            self.error = None
        except RuntimeConfigError as exc:
            self.error = str(exc)
            config = {}
        key = json.dumps(config, sort_keys=True, default=str)
        if key == getattr(self, "_config_key", None):
            return  # o'zgarmagan (masalan smena almashganda) — joriy kuzatuv saqlanadi
        self._config_key = key
        self.config = config
        self._build()

    def _build(self) -> None:
        config = self.config
        models = taught_models(config) if config else []
        self.template = bool(models)
        self.window = activity_window(config) if config else 2.0
        self.stats = CycleStats()
        self.lamp = LampWatch(float(config.get("light_threshold", 0.3)))
        self.pulses = PulseDetector(float(config.get("motion_threshold", 0.02)))
        self.counter = PulseCycleCounter(
            float(config.get("cycle_seconds", 8.0)), int(config.get("pulses_per_cycle", 1))
        )
        self.matchers = [
            TemplateMatcher(
                model["template"],
                float(model["match_threshold"]),
                0.5 * float(model["duration_p10"]),
                1.5 * float(model["duration_p90"]),
                float(model["min_motion"]) if model.get("min_motion") is not None else motion_gate(model["template"]),
            )
            for model in models
        ]
        self._counted_until = -math.inf
        self._size: tuple[int, int] | None = None
        self.motion_zone = self.reference_zone = self.light_zone = None
        self.motion: ZoneMotion | None = None
        self.reference: ZoneMotion | None = None
        self.last_activity: float | None = None
        self.last_cycle: float | None = None
        self.prev_cycle_end: float | None = None
        self.motion_hold = float(config.get("idle_timeout_seconds", 120))
        self.last_person_check: float | None = None
        self.person_until = -math.inf
        self.occluded_since: float | None = None
        if config:
            # soat sozlamalari o'zgarsa — holat saqlanib parametrlar yangilanadi
            key = (
                config["idle_timeout_seconds"],
                config["signal_mode"],
                config["resume_cycles"],
                resume_window(config),
            )
            if key != self._clock_key:
                self._clock_key = key
                fresh = make_clock(config)
                self.clock.idle_timeout = fresh.idle_timeout
                self.clock.resume_cycles = fresh.resume_cycles
                self.clock.resume_window = fresh.resume_window

    def _zones(self, width: int, height: int) -> None:
        if self._size == (width, height):
            return
        self._size = (width, height)
        config = self.config
        self.motion_zone = Zone(config["motion_roi"], width, height) if config.get("motion_roi") else None
        self.reference_zone = Zone(config["reference_roi"], width, height) if config.get("reference_roi") else None
        self.light_zone = Zone(config["light_roi"], width, height) if config.get("light_roi") else None
        self.motion = ZoneMotion(self.motion_zone) if self.motion_zone else None
        self.reference = ZoneMotion(self.reference_zone) if self.reference_zone else None

    # --- sikllar ---
    def _accept(self, match: CycleMatch, tick: float, out: list) -> bool:
        if match.start < self._counted_until - DEDUP_SLACK_SEC:  # boshqa variant bilan ustma-ust — bitta sikl
            return False
        self._counted_until = match.end
        self._count(tick, out, match.start, match.end)
        return True

    def _accept_all(self, matches, tick: float, out: list) -> bool:
        counted = False
        for match in sorted((m for m in matches if m is not None), key=lambda m: m.end):
            counted = self._accept(match, tick, out) or counted
        return counted

    def match_templates(self, features, tick: float, out: list) -> bool:
        return self._accept_all([matcher.observe(features, tick) for matcher in self.matchers], tick, out)

    def _flush_matcher(self, tick: float, out: list) -> bool:
        return self._accept_all([matcher.flush() for matcher in self.matchers], tick, out)

    def _match_cost(self) -> tuple[float | None, int | None]:
        costs = [(m.end_cost(), i) for i, m in enumerate(self.matchers) if math.isfinite(m.end_cost())]
        if not costs:
            return None, None
        cost, index = min(costs)
        return round(cost, 4), index

    def _count(self, tick: float, out: list, start: float | None = None, end: float | None = None) -> None:
        self.clock.cycles_in_run += 1
        self.stats.add(tick)
        self.last_activity = tick
        self.last_cycle = tick
        end = tick if end is None else end
        prev = self.prev_cycle_end
        if prev is not None and end - prev < LINK_GAP and self.clock.base == "running":
            begin = prev  # to'liq davr: oldingi sikl tugashidan
        elif start is not None:
            begin = start
        else:
            begin = end - float(self.config.get("cycle_seconds", 8.0))
        self.prev_cycle_end = end
        dur = end - begin
        if dur <= 0:
            return
        ref = self.ref.value
        self.ref.add(dur)
        micro = bool(ref and dur > ref * float(self.p.micro_stop_factor))
        out.append(Cycle(begin, end, dur, ref, micro))

    # --- kadr ---
    def stream_lost(self, ts: float) -> bool:
        """Yaroqli kadr yo'q (oqim uzildi): noma'lum vaqt, hech narsa aniqlanmaydi."""
        if self.config:
            self._flush_matcher(ts, self._held)
        self.pulses.reset()
        if self.motion is not None:
            self.motion.reset()
        if self.reference is not None:
            self.reference.reset()
        self.live = {**self.live, "reason": "stale"}
        return self.clock.freeze(ts)

    def _person(self, tick: float, features, people: PeopleFn | None) -> bool:
        if people is None or not self.config.get("person_veto", True) or self.motion_zone is None:
            return False
        moving = features is not None and features[0] >= float(self.config["motion_threshold"]) * 0.5
        recently = tick < self.person_until or self.occluded_since is not None
        due = self.last_person_check is None or tick - self.last_person_check >= self.person_interval
        if (moving or recently) and due:
            self.last_person_check = tick
            if people(self.motion_zone):
                self.person_until = tick + self.person_interval * 1.5
        present = tick < self.person_until
        if present:
            if self.occluded_since is None:
                self.occluded_since = tick
        else:
            self.occluded_since = None
        return present

    def step(self, ts: float, frame, people: PeopleFn | None = None) -> list[StateChange | Cycle]:
        tick = ts
        out: list[StateChange | Cycle] = []
        if not self.config:
            self.clock.d_run = self.clock.d_stop = 0.0
            self.live = {"reason": "config", "error": self.error}
            return out
        height, width = frame.shape[:2]
        self._zones(width, height)
        features = self.motion.measure(frame) if self.motion is not None else None
        reference = self.reference.measure(frame) if self.reference is not None else None
        light = lamp_score(frame, self.light_zone, self.config["light_color"]) if self.light_zone is not None else None
        vetoed = self._person(tick, features, people)
        return self.advance(tick, features, light, float(reference[0]) if reference is not None else None, vetoed)

    def advance(
        self, tick: float, features, light: float | None, reference: float | None, vetoed: bool
    ) -> list[StateChange | Cycle]:
        """O'lchangan signallardan qaror (jonli kadr va saqlangan signal ustida sinov — bir xil mantiq)."""
        out: list[StateChange | Cycle] = []
        if not self.config:
            self.clock.d_run = self.clock.d_stop = 0.0
            return out
        # odam vetosi (jonli — `_person`, sinovda — saqlangan bayroq): uzoq tursa "occluded"
        if vetoed:
            if self.occluded_since is None:
                self.occluded_since = tick
        else:
            self.occluded_since = None
        lamp_on = self.lamp.observe(light, tick) if light is not None else None
        self.features, self.light = features, light
        self.reference_value = reference
        reason = None
        if reference is not None and reference > LIGHTING_LIMIT:
            reason = "lighting"
        if vetoed and self.occluded_since is not None and tick - self.occluded_since >= OCCLUSION_HOLD_SEC:
            reason = "occluded"
        reliable = reason is None
        cycle = False
        pulse_cycle = False
        cycles: list = self._held
        self._held = []
        if not reliable:
            cycle = self._flush_matcher(tick, cycles)
            self.pulses.reset()
        elif features is not None and not vetoed:
            if self.pulses.observe(float(features[0]), tick):
                # shablon rejimi: impuls faqat oxirgi tanilgan sikldan idle_timeout ichida faollikni saqlaydi
                if not self.matchers or (self.last_cycle is not None and tick - self.last_cycle <= self.motion_hold):
                    self.last_activity = tick
                pulse_cycle = self.counter.pulse(tick)
            if self.matchers:
                cycle = self.match_templates(features, tick, cycles)
            elif pulse_cycle:
                self._count(tick, cycles)
                cycle = True
        motion_active = self.last_activity is not None and tick - self.last_activity <= self.window
        mode = self.config["signal_mode"]
        if mode == "motion":
            active = motion_active
        elif mode == "light":
            active = bool(lamp_on)
        else:
            active = bool(lamp_on) and motion_active
        out += self.clock.observe(
            tick, reliable=reliable, active=active, evidence=cycle or (pulse_cycle and not self.matchers)
        )
        out += cycles
        match_cost, match_variant = self._match_cost()
        self.live = {
            "reason": reason,
            "clock_state": self.clock.display_state(),
            "idle_remaining_sec": round(r, 1) if (r := self.clock.idle_remaining()) is not None else None,
            "idle_since": self.clock.idle_since,
            "motion_score": round(float(features[0]), 4) if features is not None else None,
            "reference_score": round(reference, 4) if reference is not None else None,
            "light_score": round(light, 4) if light is not None else None,
            "lamp_on": lamp_on,
            "active": active,
            "person_in_zone": vetoed,
            "match_cost": match_cost,
            "match_variant": match_variant,
            "variants": len(self.matchers),
            "count_mode": self.mode(),
            "signal_mode": mode,
            "cycles_per_min": round(self.stats.per_minute(tick, self.window), 2),
            "avg_cycle_seconds": round(self.stats.average_seconds(self.window) or 0.0, 2) or None,
        }
        return out


def zone_box_norm(points) -> list[float] | None:
    if not points:
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return [min(xs), min(ys), max(xs), max(ys)]


def replay_v2(rows: list[tuple], params, gap: float = 5.0) -> dict[str, Any]:
    """Saqlangan V2 signali ustida sozlamani sinash — jonli vazifa bilan bir xil qaror mantig'i (`advance`).

    `rows` — (t, 17 xususiyat yoki None, lampa bali yoki None, reference bali yoki None, odam bayrog'i).
    Kadr qayta o'lchanmaydi: zonalar o'zgargan bo'lsa natija taxminiy (signal eski zonalarda o'lchangan).
    """
    eng = V2Engine(params)
    intervals: list[list] = []
    cycles: list[Cycle] = []
    run = stop = 0.0
    prev_t: float | None = None

    def open_iv(state: str, since: float) -> None:
        if intervals and intervals[-1][2] is None:
            intervals[-1][2] = since
        intervals.append([state, since, None])

    for t, feats, light, ref, person in rows:
        if prev_t is not None and t - prev_t > gap and eng.stream_lost(prev_t):
            open_iv("unknown", eng.lost_since or prev_t)
        prev_t = t
        f = np.asarray(feats, dtype=np.float64) if feats is not None else None
        for e in eng.advance(t, f, light, ref, bool(person) and bool(eng.config.get("person_veto", True))):
            if isinstance(e, StateChange):
                open_iv(e.state, e.since)
            else:
                cycles.append(e)
        run += eng.d_run
        stop += eng.d_stop
    if intervals and intervals[-1][2] is None and prev_t is not None:
        intervals[-1][2] = prev_t
    durs = [c.duration for c in cycles]
    total = run + stop
    ref_v = eng.ref.value
    return {
        "intervals": [iv for iv in intervals if iv[2] > iv[1]],
        "cycles": [
            {"start": c.start, "end": c.end, "duration": round(c.duration, 3), "micro": c.micro} for c in cycles
        ],
        "summary": {
            "run_seconds": round(run, 1),
            "stop_seconds": round(stop, 1),
            "utilization_pct": round(run / total * 100, 1) if total > 0 else None,
            "cycles": len(cycles),
            "avg_cycle_sec": round(float(np.mean(durs)), 2) if durs else None,
            "micro_stops": sum(1 for c in cycles if c.micro),
            "reference_cycle_sec": round(ref_v, 2) if ref_v else None,
            "mode": eng.mode(),
            "error": eng.error,
        },
    }
