"""V2 — namoyish orqali o'rgatish (cv_grok `app/cv/cycle_model.py` ko'chirmasi): build a cycle template from operator-marked cycles and pick its match threshold.

Each marked cycle is cut out of the recorded motion features, nudged a few samples either way to undo the
operator's click delay, resampled to the median cycle's sample count and averaged. The threshold sits between the
leave-one-out costs of the marked cycles and the best cost anywhere in the stopped sample. Only alignments that move
at least `min_motion` count, so a still stretch cannot squeeze the threshold down to the cycles' own costs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np

from vision.motion.runtime_v2 import (
    CYCLE_SECONDS_MAX,
    CYCLE_SECONDS_MIN,
    FEATURE_SIZE,
    IDLE_TIMEOUT_MAX,
    MATCHER_VERSION,
    TemplateMatcher,
    best_match_cost,
    motion_gate,
)

MIN_CYCLES = 10
TEMPLATE_ROWS_MIN = 10
TEMPLATE_ROWS_MAX = 300
SHIFT_SAMPLES = 3
ALIGN_ROUNDS = 2
MIN_SEGMENT_SAMPLES = 3
LOW_RECALL = 0.9
STILL_MOTION = 0.003
NARROW_MARGIN = 1.15


class CycleModelError(ValueError):
    pass


@dataclass
class Segment:
    index: int
    start: float
    end: float
    first: int
    last: int


def resample(segment: np.ndarray, length: int) -> np.ndarray:
    source = np.linspace(0.0, len(segment) - 1, length)
    positions = np.arange(len(segment))
    return np.stack([np.interp(source, positions, segment[:, column]) for column in range(segment.shape[1])], axis=1)


def _similarity(a: np.ndarray, b: np.ndarray) -> float:
    flat_a, flat_b = a.ravel(), b.ravel()
    if flat_a.std() == 0 or flat_b.std() == 0:
        return -float(np.abs(flat_a - flat_b).mean())
    return float(np.corrcoef(flat_a, flat_b)[0, 1])


def _segments(
    times: np.ndarray, cycles: list[tuple[float, float]], excluded: set[int]
) -> tuple[list[Segment], list[dict]]:
    used: list[Segment] = []
    report: list[dict] = []
    for index, (start, end) in enumerate(cycles):
        first = int(np.searchsorted(times, start, side="left"))
        last = int(np.searchsorted(times, end, side="right")) - 1
        row = {
            "index": index,
            "start": start,
            "end": end,
            "duration": round(end - start, 2),
            "excluded": index in excluded,
        }
        if index in excluded:
            report.append(row)
            continue
        if last - first + 1 < MIN_SEGMENT_SAMPLES:
            report.append({**row, "excluded": True, "reason": "namunalar juda kam"})
            continue
        used.append(Segment(index=index, start=start, end=end, first=first, last=last))
        report.append(row)
    return used, report


def template_rows(segments: list[Segment]) -> int:
    """One template row per sample of a median cycle, so the matcher meets cycles at their own pace."""
    median = float(np.median([segment.last - segment.first + 1 for segment in segments]))
    return int(min(TEMPLATE_ROWS_MAX, max(TEMPLATE_ROWS_MIN, round(median))))


def _aligned(features: np.ndarray, segments: list[Segment], length: int) -> list[np.ndarray]:
    """Shift each segment by up to `SHIFT_SAMPLES` towards the current mean; click delay is similar at both ends."""
    total = len(features)
    shifts = [0] * len(segments)

    def cut(segment: Segment, shift: int) -> np.ndarray:
        first = min(max(0, segment.first + shift), total - MIN_SEGMENT_SAMPLES)
        last = min(total - 1, max(first + MIN_SEGMENT_SAMPLES - 1, segment.last + shift))
        return resample(features[first : last + 1], length)

    for _round in range(ALIGN_ROUNDS):
        reference = np.mean([cut(segment, shift) for segment, shift in zip(segments, shifts, strict=False)], axis=0)
        for position, segment in enumerate(segments):
            options = range(-SHIFT_SAMPLES, SHIFT_SAMPLES + 1)
            shifts[position] = max(
                options, key=lambda shift: (_similarity(cut(segment, shift), reference), -abs(shift))
            )
    return [cut(segment, shift) for segment, shift in zip(segments, shifts, strict=False)]


def _count_matches(template, threshold, min_seconds, max_seconds, min_motion, times, features) -> int:
    matcher = TemplateMatcher(template, threshold, min_seconds, max_seconds, min_motion)
    found = 0
    for sample, tick in zip(features, times, strict=False):
        if matcher.observe(sample, float(tick)) is not None:
            found += 1
    if matcher.flush() is not None:
        found += 1
    return found


def _window(times: np.ndarray, start: float, end: float) -> slice:
    first = int(np.searchsorted(times, start, side="left"))
    last = int(np.searchsorted(times, end, side="right"))
    return slice(first, last)


def fit_cycle_model(
    times,
    features,
    cycles: list[tuple[float, float]],
    stopped: list[tuple[float, float]] | None = None,
    excluded: set[int] | None = None,
    roi_hash: str = "",
) -> dict:
    """`times` are sample moments in seconds (any origin), `features` the matching rows of motion features,
    `cycles` and `stopped` operator-marked spans on the same clock."""
    times = np.asarray(times, dtype=np.float64)
    features = np.asarray(features, dtype=np.float64)
    if features.ndim != 2 or features.shape[1] != FEATURE_SIZE or len(times) != len(features) or len(times) == 0:
        raise CycleModelError("Harakat namunalari yozilmadi — harakat zonasi saqlanganmi va kamera ishlayaptimi?")
    order = np.argsort(times)
    times, features = times[order], features[order]
    segments, report = _segments(times, cycles, excluded or set())
    if len(segments) < MIN_CYCLES:
        raise CycleModelError(f"Kamida {MIN_CYCLES} ta sikl belgilang; yaroqlisi {len(segments)} ta")
    warnings: list[str] = []
    durations = np.array([segment.end - segment.start for segment in segments])
    p10, median, p90 = (float(value) for value in np.percentile(durations, [10, 50, 90]))
    min_seconds, max_seconds = 0.5 * p10, 1.5 * p90
    shaped = _aligned(features, segments, template_rows(segments))
    template = np.mean(shaped, axis=0)
    if float(template[:, 0].max()) < STILL_MOTION:
        warnings.append("Belgilangan sikllarda zonada deyarli harakat yo'q — zonani harakatlanuvchi qismga chizing")
    min_motion = motion_gate(template)
    costs = []
    for position, segment in enumerate(segments):
        others = [shape for index, shape in enumerate(shaped) if index != position]
        margin = max(3, int(0.3 * (segment.last - segment.first)))
        span = slice(max(0, segment.first - margin), min(len(times), segment.last + margin + 1))
        costs.append(
            best_match_cost(np.mean(others, axis=0), features[span], times[span], min_seconds, max_seconds, min_motion)
        )
    costs_array = np.array(costs)
    finite = costs_array[np.isfinite(costs_array)]
    if len(finite) == 0:
        raise CycleModelError(
            "Belgilangan sikllar bir-biriga o'xshamaydi — harakat zonasini tekshirib, qayta belgilang"
        )
    positive_high = float(np.percentile(finite, 95))
    stopped = [(start, end) for start, end in (stopped or []) if end > start]
    stopped_seconds = float(sum(end - start for start, end in stopped))
    # `negative`: still stretches that move enough to pass the gate (they bound the threshold); `still`: the same
    # stretches ungated, which the gate rejects anyway and so only tell how far apart cycles and standing still are.
    negative = still = np.inf
    for start, end in stopped:
        span = _window(times, start, end)
        if span.stop - span.start >= MIN_SEGMENT_SAMPLES:
            negative = min(
                negative, best_match_cost(template, features[span], times[span], min_seconds, max_seconds, min_motion)
            )
            still = min(still, best_match_cost(template, features[span], times[span], min_seconds, max_seconds))
    if not stopped:
        warnings.append("To'xtash namunasi yo'q — soxta sikllarni istisno qilish uchun uskuna turgan 30 s ni yozing")
        threshold = positive_high * 1.25
    elif np.isfinite(negative) and negative > positive_high:
        threshold = (positive_high + negative) / 2
    elif not np.isfinite(negative):
        threshold = positive_high * 1.25
        if np.isfinite(still) and still > positive_high:
            threshold = max(threshold, (positive_high + still) / 2)
        if np.isfinite(still) and still <= positive_high * NARROW_MARGIN:
            warnings.append("Tinch turish shakli siklga yaqin — zonani harakatlanuvchi qismga torroq chizing")
    else:
        threshold = negative * 0.95
        warnings.append(
            "Tinch turish deyarli siklga o'xshaydi — ba'zi sikllar o'tkazib yuboriladi. Zonani harakatlanuvchi qismga ko'chiring"
        )
    threshold = max(float(threshold), 1e-6)
    recall = float(np.mean(costs_array <= threshold))
    if recall < LOW_RECALL:
        warnings.append(
            f"Belgilangan sikllarning faqat {round(recall * 100)}% tanildi — g'alati sikllarni olib tashlang yoki zonani qayta chizing"
        )
    false_cycles = 0
    for start, end in stopped:
        span = _window(times, start, end)
        false_cycles += _count_matches(
            template, threshold, min_seconds, max_seconds, min_motion, times[span], features[span]
        )
    spread = float(np.median(np.abs(finite - np.median(finite)))) or 0.0
    by_index = {segment.index: (cost, segment) for cost, segment in zip(costs, segments, strict=False)}
    for row in report:
        if row["index"] not in by_index:
            continue
        cost, segment = by_index[row["index"]]
        duration = segment.end - segment.start
        odd_length = duration > 2 * median or duration < 0.5 * median
        odd_shape = (
            np.isfinite(cost) and cost > threshold and spread > 0 and cost > float(np.median(finite)) + 3 * spread
        )
        row["cost"] = round(float(cost), 5) if np.isfinite(cost) else None
        row["matched"] = bool(np.isfinite(cost) and cost <= threshold)
        row["outlier"] = bool(odd_length or odd_shape or not np.isfinite(cost))
    cycle_seconds = float(min(CYCLE_SECONDS_MAX, max(CYCLE_SECONDS_MIN, round(median, 1))))
    idle_timeout = int(min(IDLE_TIMEOUT_MAX, max(3 * p90, 60.0, 2 * cycle_seconds)))
    model = {
        "template": np.round(template, 5).tolist(),
        "match_threshold": round(threshold, 6),
        "matcher": MATCHER_VERSION,
        "min_motion": round(min_motion, 6),
        "duration_p10": round(p10, 3),
        "duration_median": round(median, 3),
        "duration_p90": round(p90, 3),
        "samples": len(segments),
        "recall": round(recall, 4),
        "false_cycles": false_cycles,
        "roi_hash": roi_hash,
        "trained_at": datetime.now(UTC).isoformat(),
    }
    return {
        "model": model,
        "cycles": report,
        "recall": round(recall, 4),
        "false_cycles": false_cycles,
        "stopped_seconds": round(stopped_seconds, 1),
        "warnings": warnings,
        "suggested": {"cycle_seconds": cycle_seconds, "idle_timeout_seconds": idle_timeout},
        "template_motion": [round(float(value), 5) for value in template[:, 0]],
        "cycle_motion": [[round(float(value), 5) for value in shape[:, 0]] for shape in shaped],
    }
