"""V2 usuli (cv_grok runtime mantig'i): signallar, CycleClock, shablon, f_cv interfeysi (intervallar ↔ hisob)."""

import numpy as np
import pytest

from vision.motion import runtime_v2 as rt
from vision.motion.cycle_model import CycleModelError, fit_cycle_model
from vision.motion.runtime_v2 import (
    FEATURE_SIZE,
    MATCHER_VERSION,
    PulseCycleCounter,
    PulseDetector,
    TemplateMatcher,
    V2Engine,
    Zone,
    ZoneMotion,
    make_clock,
    roi_hash,
    validate_runtime_config,
)
from vision.motion.signal import Cycle, EngineParams, StateChange

STEP = 0.2
FPS = 5.0
ROI = [[0.1, 0.1], [0.4, 0.1], [0.4, 0.5], [0.1, 0.5]]
REFERENCE = [[0.6, 0.6], [0.9, 0.6], [0.9, 0.9], [0.6, 0.9]]
LAMP = [[0.7, 0.1], [0.8, 0.1], [0.8, 0.2], [0.7, 0.2]]
WIDTH, HEIGHT = 320, 240
T0 = 1_800_000_000.0


def _v2(**overrides) -> dict:
    base = {
        "reference_roi": REFERENCE,
        "signal_mode": "motion",
        "cycle_seconds": 4,
        "idle_timeout_seconds": 20,
        "resume_cycles": 2,
        "person_veto": True,
    }
    return {**base, **overrides}


def _params(roi=ROI, **overrides) -> EngineParams:
    return EngineParams(method="v2", roi_polygon=roi, v2=_v2(**overrides))


def frame(block_y: int | None = 30, brightness: int = 80, block_x: int = 50, lamp: bool = False) -> np.ndarray:
    image = np.full((HEIGHT, WIDTH, 3), brightness, dtype=np.uint8)
    if block_y is not None:
        image[block_y : block_y + 20, block_x : block_x + 20] = 250
    if lamp:
        image[24:48, 224:256] = (0, 255, 0)
    return image


class Rig:
    """Dvigatelga har `STEP` soniyada bitta kadr; hodisalar va hisob (d_run / d_stop) yig'iladi."""

    def __init__(self, params: EngineParams, stopped_since: float | None = None) -> None:
        self.engine = V2Engine(params)
        assert self.engine.error is None, self.engine.error
        self.clock = self.engine.clock
        if stopped_since is not None:
            self.clock.state = self.clock.base = "stopped"
            self.clock.sm.state, self.clock.sm.since = "stopped", stopped_since
            self.clock.idle_since = stopped_since
        self.tick = T0
        self.changes: list[StateChange] = []
        self.cycle_events: list[Cycle] = []
        self.run = 0.0
        self.stop = 0.0

    def step(self, image: np.ndarray, people=None):
        self.tick += STEP
        events = self.engine.step(self.tick, image, people)
        self.run += self.engine.d_run
        self.stop += self.engine.d_stop
        for e in events:
            (self.changes if isinstance(e, StateChange) else self.cycle_events).append(e)
        return events

    def cycles(self, count: int, seconds: float = 4.0, people=None) -> None:
        samples = round(seconds / STEP)
        for _ in range(count):
            for index in range(samples):
                self.step(frame(80 if index < samples // 2 else 30), people)

    def still(self, seconds: float) -> None:
        for _ in range(round(seconds / STEP)):
            self.step(frame(30))

    def counted(self) -> int:
        return len(self.cycle_events)

    def kinds(self) -> list[str]:
        return [c.state for c in self.changes]

    def interval_totals(self, start_state: str | None = None) -> dict[str, float]:
        """Intervallar (StateChange ketma-ketligi, bazadagi kabi: yangi interval oldingisini yopadi) yig'indisi."""
        ivs: list[list] = []
        for c in self.changes:
            if ivs:
                ivs[-1][2] = c.since
            ivs.append([c.state, c.since, None])
        if ivs:
            ivs[-1][2] = self.tick
        out = {"running": 0.0, "stopped": 0.0, "unknown": 0.0}
        for state, a, b in ivs:
            out[state] += b - a
        return out


# ---------------------------------------------------------------- signallar


def test_motion_score_is_masked_to_the_zone():
    zone = Zone(ROI, WIDTH, HEIGHT)
    meter = ZoneMotion(zone)
    assert meter.measure(frame(30)) is None
    assert meter.measure(frame(30)).max() == 0
    meter.measure(frame(30, block_x=260))
    outside = meter.measure(frame(80, block_x=260))
    assert outside[0] == 0
    inside = meter.measure(frame(80, block_x=50))
    assert inside[0] > 0.02
    assert inside[1:].max() > inside[0]
    assert len(inside) == 17


def test_pulse_detector_has_hysteresis_and_min_gap():
    detector = PulseDetector(0.1)
    scores = [0.0, 0.2, 0.15, 0.08, 0.2, 0.0, 0.0, 0.3, 0.0]
    onsets = [detector.observe(score, index * 0.2) for index, score in enumerate(scores)]
    assert onsets == [False, True, False, False, False, False, False, True, False]
    quick = PulseDetector(0.1, min_gap=1.0)
    assert quick.observe(0.2, 0.0) is True
    quick.observe(0.0, 0.2)
    assert quick.observe(0.2, 0.4) is False


def test_pulse_counter_refractory_and_pulses_per_cycle():
    single = PulseCycleCounter(cycle_seconds=4, pulses_per_cycle=1)
    assert [single.pulse(t) for t in (0.0, 1.0, 2.0, 2.5, 5.0)] == [True, False, False, True, True]
    double = PulseCycleCounter(cycle_seconds=4, pulses_per_cycle=2)
    assert sum(double.pulse(t) for t in (0.0, 2.0, 4.0, 6.0, 8.0, 10.0)) == 3


def test_pulses_of_one_cycle_must_fall_inside_three_cycle_lengths():
    hours = PulseCycleCounter(cycle_seconds=30.2, pulses_per_cycle=4)
    assert [hours.pulse(t) for t in (0.0, 3600.0, 7200.0, 10800.0)] == [False] * 4
    quick = PulseCycleCounter(cycle_seconds=30.2, pulses_per_cycle=4)
    assert [quick.pulse(t) for t in (0.0, 8.0, 16.0, 24.0)] == [False, False, False, True]


def test_person_counts_only_over_the_polygon_not_its_bounding_box():
    slanted = [[0.5339, 0.4216], [0.606, 0.5004], [0.3485, 0.7568], [0.2956, 0.615]]
    zone = Zone(slanted, 1920, 1080)
    x0, y0, x1, y1 = zone.box
    corner = (x0, y0, x0 + 0.25 * (x1 - x0), y0 + 0.25 * (y1 - y0))
    assert zone.covered_share(corner) == 0.0
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    assert zone.covered_share((cx - 120, cy - 120, cx + 120, cy + 120)) > 0.1
    assert zone.covered_share((0, 0, 1920, 1080)) == pytest.approx(1.0)


# ---------------------------------------------------------------- soat va dvigatel


def test_stray_pulses_far_apart_do_not_add_up_to_a_cycle():
    rig = Rig(_params(pulses_per_cycle=4, cycle_seconds=4), stopped_since=T0 - 300)
    rig.cycles(2)
    rig.still(30)
    rig.cycles(1)
    assert rig.counted() == 0
    assert rig.clock.state == "stopped"
    assert rig.changes == []


def test_cyclic_motion_keeps_running_and_counts_each_cycle_once():
    rig = Rig(_params())
    rig.cycles(10)
    assert rig.clock.state == "running"
    assert rig.counted() == 10
    assert rig.engine.live["cycles_per_min"] == pytest.approx(15, abs=2)
    assert rig.engine.live["avg_cycle_seconds"] == pytest.approx(4, abs=0.3)
    assert all(c.duration == pytest.approx(4.0, abs=0.5) for c in rig.cycle_events[1:])


def test_two_pulses_per_cycle_halve_the_count():
    one = Rig(_params(pulses_per_cycle=1, cycle_seconds=2))
    one.still(1)
    one.cycles(10)
    assert one.counted() == 20
    two = Rig(_params(pulses_per_cycle=2, cycle_seconds=4))
    two.still(1)
    two.cycles(10)
    assert two.counted() == 10


def test_idle_confirmed_after_timeout_is_counted_back_as_stopped():
    rig = Rig(_params(idle_timeout_seconds=20))
    rig.cycles(6)
    rig.still(10)
    assert rig.clock.state == "idle_pending"
    assert rig.kinds() == ["running"]
    assert rig.engine.sm.state == "running"  # interval hali o'zgarmagan
    rig.still(20)
    assert rig.clock.state == "stopped"
    assert rig.kinds() == ["running", "stopped"]
    stop_since = rig.changes[1].since
    # butun pauza orqaga sanab — to'xtash (oxirgi faollikdan keyingi activity_window o'tgach)
    assert rig.tick - stop_since == pytest.approx(20 + 6, abs=1.5)
    assert rig.stop == pytest.approx(rig.tick - stop_since, abs=0.01)
    assert rig.counted() == 6


def test_counters_equal_interval_sums():
    rig = Rig(_params(idle_timeout_seconds=20))
    rig.cycles(6)
    rig.still(30)
    rig.cycles(3)
    rig.still(8)
    rig.cycles(2)
    totals = rig.interval_totals()
    assert rig.run == pytest.approx(totals["running"], abs=1e-6)
    assert rig.stop == pytest.approx(totals["stopped"], abs=1e-6)


def test_short_pause_inside_the_timeout_is_work():
    rig = Rig(_params(idle_timeout_seconds=20))
    rig.cycles(4)
    rig.still(10)
    rig.cycles(4)
    rig.still(10)
    rig.cycles(2)
    assert rig.clock.state == "running"
    assert rig.kinds() == ["running"]
    assert rig.stop == 0


def test_one_cycle_does_not_resume_but_resume_cycles_do():
    rig = Rig(_params(), stopped_since=T0 - 300)
    rig.cycles(1)
    rig.still(20)
    assert rig.clock.state == "stopped"
    rig.cycles(2)
    assert rig.clock.state == "running"
    assert rig.kinds() == ["running"]
    totals = rig.interval_totals()
    assert rig.run == pytest.approx(totals["running"], abs=1e-6)


def _unmatched_template() -> dict:
    row = [0.0] * FEATURE_SIZE
    row[-1] = 0.9
    model = {
        "template": [row] * 20,
        "match_threshold": 0.001,
        "matcher": MATCHER_VERSION,
        "duration_p10": 4.0,
        "duration_median": 4.0,
        "duration_p90": 4.5,
        "roi_hash": roi_hash(ROI),
    }
    return {"count_mode": "template", "cycle_models": [model]}


def test_template_mode_motion_with_no_recognised_cycle_is_not_work():
    rig = Rig(_params(**_unmatched_template()), stopped_since=T0 - 300)
    assert rig.engine.template
    rig.cycles(10)
    assert rig.clock.state == "stopped"
    assert rig.changes == []
    assert rig.counted() == 0
    assert rig.run == 0


def test_template_mode_motion_keeps_work_only_shortly_after_a_recognised_cycle():
    rig = Rig(_params(**_unmatched_template()), stopped_since=T0 - 300)
    engine = rig.engine
    recognise = {"on": True}

    def first(features, tick, out):
        if recognise["on"] and features[0] < 0.01 and (engine.last_cycle is None or tick - engine.last_cycle > 3.5):
            engine._count(tick, out)
            return True
        return False

    engine.match_templates = first
    rig.cycles(3)
    assert rig.clock.state == "running"
    recognise["on"] = False
    rig.cycles(4)
    assert rig.clock.state == "running"
    rig.cycles(20)
    assert rig.clock.state == "stopped"
    assert rig.interval_totals()["running"] < 3 * 4 + 20 + 10


def test_lighting_jump_is_unknown_and_not_a_cycle():
    rig = Rig(_params())
    rig.cycles(3)
    before = rig.counted()
    rig.step(frame(30, brightness=170))
    assert rig.engine.live["reason"] == "lighting"
    assert rig.clock.display_state() == "unknown"
    assert rig.engine.sm.state == "unknown"
    rig.step(frame(30, brightness=170))
    assert rig.counted() == before
    rig.cycles(2)
    assert rig.engine.sm.state == "running"
    # qorong'ilikka qaytish ham sakrash — yana bir qisqa "noma'lum"
    kinds = rig.kinds()
    assert kinds[0] == "running" and kinds[-1] == "running" and "unknown" in kinds and "stopped" not in kinds
    totals = rig.interval_totals()
    assert rig.run == pytest.approx(totals["running"], abs=1e-6)


def test_person_in_zone_vetoes_motion_then_turns_unknown():
    rig = Rig(_params())
    rig.cycles(4, people=lambda _zone: True)
    assert rig.counted() == 0
    assert rig.engine.live["person_in_zone"] is True
    assert rig.engine.live["reason"] == "occluded"
    assert rig.clock.display_state() == "unknown"
    free = Rig(_params(person_veto=False))
    free.cycles(4, people=lambda _zone: True)
    assert free.counted() == 4


def test_lamp_only_runs_while_lit():
    params = EngineParams(
        method="v2",
        roi_polygon=None,
        v2={
            "light_roi": LAMP,
            "signal_mode": "light",
            "light_threshold": 0.5,
            "cycle_seconds": 4,
            "idle_timeout_seconds": 10,
        },
    )
    rig = Rig(params)
    for _ in range(20):
        rig.step(frame(30, lamp=True))
    assert rig.clock.state == "running"
    assert rig.engine.live["lamp_on"] is True
    for _ in range(70):
        rig.step(frame(30, lamp=False))
    assert rig.clock.state == "stopped"


def test_stream_gap_is_unknown_time():
    rig = Rig(_params())
    rig.cycles(3)
    run_before = rig.run
    assert rig.engine.stream_lost(rig.tick + 0.2) is True
    assert rig.engine.lost_since == pytest.approx(rig.tick)
    rig.tick += 30
    rig.cycles(1)
    assert rig.run - run_before == pytest.approx(4.0 - STEP, abs=0.5)
    assert rig.engine.sm.state == "running"


def test_frame_gap_without_stream_lost_is_unknown():
    rig = Rig(_params())
    rig.cycles(3)
    rig.tick += 10
    rig.cycles(1)
    assert rig.kinds() == ["running", "unknown", "running"]
    totals = rig.interval_totals()
    assert totals["unknown"] == pytest.approx(10 + STEP, abs=0.01)
    assert rig.run == pytest.approx(totals["running"], abs=1e-6)


def test_light_resume_rule_and_bad_config():
    light = make_clock(validate_runtime_config({"light_roi": LAMP, "signal_mode": "light", "idle_timeout_seconds": 30}))
    assert light.resume_cycles == 0
    bad = V2Engine(_params(idle_timeout_seconds=5))
    assert bad.error and bad.mode() == "off"
    assert bad.step(T0, frame()) == []


def test_config_validation():
    with pytest.raises(rt.RuntimeConfigError):
        validate_runtime_config({"signal_mode": "motion"})
    with pytest.raises(rt.RuntimeConfigError):
        validate_runtime_config({"cycle_seconds": 30, "idle_timeout_seconds": 40}, ROI)
    with pytest.raises(rt.RuntimeConfigError):
        validate_runtime_config({}, [[0.1, 0.1], [0.5, 0.5], [0.1, 0.5], [0.5, 0.1]])  # o'zini kesadi
    ok = validate_runtime_config({}, ROI)
    assert ok["signal_mode"] == "motion" and ok["motion_threshold"] == 0.02 and ok["idle_timeout_seconds"] == 120


# ---------------------------------------------------------------- o'rgatish (cv_grok test_cycle_model)


def stroke(samples: int) -> np.ndarray:
    rows = np.zeros((samples, FEATURE_SIZE))
    for index in range(samples):
        phase = index / max(1, samples - 1)
        depth = phase * 2 if phase <= 0.5 else (1 - phase) * 2
        row = min(3, int(depth * 4))
        column = 1 if phase <= 0.5 else 2
        rows[index, 1 + row * 4 + column] = 0.5
        rows[index, 0] = 0.5 / 16 * 2
    return rows


def sweep(samples: int) -> np.ndarray:
    rows = np.zeros((samples, FEATURE_SIZE))
    for index in range(samples):
        phase = index / max(1, samples - 1)
        across = phase * 2 if phase <= 0.5 else (1 - phase) * 2
        rows[index, 1 + min(3, int(across * 4))] = 0.5
        rows[index, 0] = 0.5 / 16 * 2
    return rows


class Stream:
    def __init__(self, seed: int = 1, noise: float = 0.008) -> None:
        self.rng = np.random.default_rng(seed)
        self.noise = noise
        self.times: list[float] = []
        self.rows: list[np.ndarray] = []
        self.cycles: list[tuple[float, float]] = []
        self.still: list[tuple[float, float]] = []

    def _now(self) -> float:
        return len(self.times) / FPS

    def _add(self, rows: np.ndarray) -> None:
        for row in rows:
            self.times.append(self._now())
            self.rows.append(np.clip(row + self.rng.normal(0, self.noise, FEATURE_SIZE), 0, 1))

    def cycle(self, motion_seconds: float = 3.0, dwell_seconds: float = 1.0, shape=stroke) -> None:
        start = self._now()
        self._add(shape(round(motion_seconds * FPS)))
        self._add(np.zeros((round(dwell_seconds * FPS), FEATURE_SIZE)))
        self.cycles.append((start, self._now()))

    def stand(self, seconds: float) -> None:
        start = self._now()
        self._add(np.zeros((round(seconds * FPS), FEATURE_SIZE)))
        self.still.append((start, self._now()))

    def marks(self, jitter: float = 0.2) -> list[tuple[float, float]]:
        return [(a + self.rng.uniform(-jitter, jitter), b + self.rng.uniform(-jitter, jitter)) for a, b in self.cycles]


def taught(cycles: int = 15, seed: int = 1, shape=stroke) -> tuple[Stream, dict]:
    stream = Stream(seed)
    stream.stand(30)
    for _ in range(cycles):
        stream.cycle(motion_seconds=3.0 + stream.rng.uniform(-0.2, 0.2), shape=shape)
    result = fit_cycle_model(stream.times, np.array(stream.rows), stream.marks(), stream.still, roi_hash=roi_hash(ROI))
    return stream, result


def count_matches(model: dict, stream: Stream) -> int:
    matcher = TemplateMatcher(
        model["template"],
        model["match_threshold"],
        0.5 * model["duration_p10"],
        1.5 * model["duration_p90"],
        model["min_motion"],
    )
    found = sum(
        1 for tick, row in zip(stream.times, stream.rows, strict=True) if matcher.observe(row, tick) is not None
    )
    return found + (1 if matcher.flush() is not None else 0)


def test_template_fit_recalls_and_rejects_still():
    _stream, result = taught()
    model = result["model"]
    assert result["recall"] >= 0.95
    assert result["false_cycles"] == 0
    assert result["suggested"]["cycle_seconds"] == pytest.approx(4.0, abs=0.3)
    still = Stream(seed=7)
    still.stand(120)
    assert count_matches(model, still) == 0
    live = Stream(seed=3)
    live.stand(5)
    for _ in range(12):
        live.cycle(motion_seconds=3.0 + live.rng.uniform(-0.2, 0.2))
    live.stand(5)
    assert count_matches(model, live) == 12


def test_fewer_than_ten_cycles_are_rejected():
    stream = Stream()
    stream.stand(10)
    for _ in range(9):
        stream.cycle()
    with pytest.raises(CycleModelError):
        fit_cycle_model(stream.times, np.array(stream.rows), stream.marks(), stream.still)


def test_model_is_dropped_when_the_motion_zone_changes():
    _stream, result = taught()
    cfg = {"cycle_seconds": 4, "idle_timeout_seconds": 60, "count_mode": "template", "cycle_models": [result["model"]]}
    assert validate_runtime_config(cfg, ROI)["count_mode"] == "template"
    moved = validate_runtime_config(cfg, [[0.2, 0.1], [0.4, 0.1], [0.4, 0.5], [0.2, 0.5]])
    assert moved["cycle_models"] == [] and moved["count_mode"] == "pulse"


def test_each_variant_counts_its_own_cycles_once_in_the_engine():
    strokes = taught()[1]["model"]
    sweeps = taught(seed=2, shape=sweep)[1]["model"]

    def feed(*models) -> int:
        engine = V2Engine(
            EngineParams(
                method="v2",
                roi_polygon=ROI,
                v2={
                    "cycle_seconds": 4,
                    "idle_timeout_seconds": 60,
                    "count_mode": "template",
                    "cycle_models": list(models),
                },
            )
        )
        live = Stream(seed=4)
        live.stand(5)
        for index in range(12):
            live.cycle(motion_seconds=3.0 + live.rng.uniform(-0.2, 0.2), shape=stroke if index % 3 else sweep)
        live.stand(5)
        out: list = []
        for tick, row in zip(live.times, live.rows, strict=True):
            engine.match_templates(row, tick, out)
        engine._flush_matcher(live.times[-1], out)
        return engine.clock.cycles_in_run

    assert feed(strokes) == 8
    assert feed(strokes, sweeps) == 12
