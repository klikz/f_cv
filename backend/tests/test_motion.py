import itertools

import cv2
import numpy as np
import pytest

from vision.motion.signal import (
    HomeCycleDetector,
    MotionMeter,
    PeakCycleDetector,
    ReferenceTracker,
    StateMachine,
    autocorr_period,
)


def frames_static(n=20, h=60, w=100):
    rng = np.random.default_rng(0)
    base = rng.integers(60, 90, (h, w), dtype=np.uint8)
    return [base.copy() for _ in range(n)]


def test_motion_static_is_zero():
    m = MotionMeter()
    vals = [m.measure(f, None)[0] for f in frames_static()]
    assert max(vals) < 0.5


def test_motion_moving_block_detected():
    m = MotionMeter()
    vals = []
    for i in range(20):
        f = np.full((60, 100), 70, np.uint8)
        f[20:40, i * 4 : i * 4 + 20] = 220
        vals.append(m.measure(f, None)[0])
    assert np.mean(vals[3:]) > 3


def test_control_zone_subtracts_global_shake():
    m = MotionMeter()
    roi = np.zeros((60, 100), np.uint8)
    roi[:, :60] = 255
    ctrl = np.zeros((60, 100), np.uint8)
    ctrl[:, 80:] = 255
    rng = np.random.default_rng(1)
    base = rng.integers(0, 255, (60, 100), dtype=np.uint8)
    res = []
    for i in range(10):
        f = np.roll(base, i % 2, axis=1)  # butun kadr titraydi
        pct, cpct = m.measure(f, roi, ctrl)
        res.append(max(0.0, pct - cpct))
    assert np.mean(res[2:]) < 15  # titrash nazorat zonasi orqali ayiriladi


def test_state_machine_debounce():
    sm = StateMachine(threshold=2, min_on=3, min_off=10)
    t = 0.0
    changes = []
    seq = [5] * 30 + [0] * 50 + [5] * 5 + [0] * 150 + [5] * 50  # 0.1 s qadam
    for v in seq:
        c = sm.update(v, t)
        if c:
            changes.append((c, round(sm.since, 1)))
        t += 0.1
    states = [c for c, _ in changes]
    assert states[0] == "running"
    # qisqa to'xtash (5 s < min_off 10 s) va qisqa harakat (0.5 s < min_on 3 s) e'tiborsiz
    assert states == ["running", "stopped", "running"]


def test_state_unknown():
    sm = StateMachine()
    sm.update(5, 0)
    sm.update(5, 2)
    assert sm.set_unknown(3) and sm.state == "unknown"


def test_home_cycles_k1_and_k2():
    for k, expected in ((1, 6), (2, 3)):
        det = HomeCycleDetector(exit_thr=12, return_thr=6, k=k)
        cycles = []
        t = 0.0
        for _ in range(6):
            for v in [0] * 10 + [20] * 10 + [0] * 10:
                c = det.update(v, t)
                if c:
                    cycles.append(c)
                t += 0.1
        assert len(cycles) == expected
        if k == 1:
            durs = [round(e - s, 1) for s, e in cycles]
            assert all(abs(d - 1.0) < 0.15 for d in durs)


def test_home_hysteresis_ignores_noise():
    det = HomeCycleDetector(exit_thr=12, return_thr=6, k=1)
    t, n = 0.0, 0
    for v in [8, 10, 7, 11, 9] * 20:  # chegaralar orasida titraydi
        n += bool(det.update(v, t))
        t += 0.1
    assert n == 0


def test_peak_cycles_regular_and_with_stop():
    det = PeakCycleDetector(min_height=5, min_distance=0.5, k=1)
    sig = []
    for _ in range(10):
        sig += [0, 2, 6, 10, 6, 2, 0, 0, 0, 0]  # 1 s davr
    sig += [0] * 50  # to'xtash
    for _ in range(5):
        sig += [0, 2, 6, 10, 6, 2, 0, 0, 0, 0]
    cycles = []
    for i, v in enumerate(sig):
        c = det.update(v, i * 0.1)
        if c:
            cycles.append(round(c[1] - c[0], 1))
    assert cycles.count(1.0) >= 12
    assert any(d > 5 for d in cycles)  # to'xtash — uzun sikl (mikro-to'xtash sifatida aniqlanadi)


def test_autocorr_period():
    fps = 10
    t = np.arange(0, 60, 1 / fps)
    sig = (np.sin(2 * np.pi * t / 3.0) > 0.6).astype(float) * 10
    p = autocorr_period(sig, fps)
    assert p is not None and abs(p - 3.0) < 0.2


def test_reference_median():
    r = ReferenceTracker(n=5)
    for d in [3.0, 3.1, 2.9, 10.0, 3.0, 50]:
        r.add(d)
    assert abs(r.value - 3.0) < 0.11
    r2 = ReferenceTracker(manual=4.0, auto=False)
    r2.add(3)
    assert r2.value == 4.0


def test_state_machine_press_with_periodic_dwell():
    """Press: 1.6 s harakat + 1.4 s tayanchda tinch (sikl 3 s), 39 s ishlaydi, 21 s turadi — ikki marta takrorlanadi."""
    sm = StateMachine(threshold=2, min_on=3, min_off=6)
    t, hist = 0.0, []
    for _ in range(2):
        for _ in range(13):
            for v in [15] * 16 + [0] * 14:
                c = sm.update(v, t)
                if c:
                    hist.append((c, round(sm.since)))
                t += 0.1
        for _ in range(210):
            c = sm.update(0, t)
            if c:
                hist.append((c, round(sm.since)))
            t += 0.1
    assert [h[0] for h in hist] == ["running", "stopped", "running", "stopped"]
    assert hist[1][1] in (38, 39) and hist[2][1] == 60


# ---------- yaxshilanishlar: pauza bardoshi, gisterezis, orqaga tuzatish, yorug'lik, titrash, kalibrlash ----------
from vision.motion.signal import (  # noqa: E402
    CycleEngine,
    EngineParams,
    StateChange,
    calibrate,
    home_difference,
    replay,
)


def press_signal(n_cycles: int, burst: float = 1.0, pause: float = 4.0, level: float = 8.0, dt: float = 0.1):
    sig = []
    for _ in range(n_cycles):
        sig += [level] * int(burst / dt) + [0.0] * int(pause / dt)
    return sig


def test_state_machine_max_pause_keeps_slow_press_running():
    """1 s harakat / 4 s tinchlik: eski bardosh (2 s) bilan hech qachon "ishlayapti" bo'lmasdi."""
    old, new = (
        StateMachine(threshold=2, min_on=3, min_off=10),
        StateMachine(threshold=2, min_on=3, min_off=10, max_pause=6),
    )
    t = 0.0
    states_old, states_new = set(), set()
    for v in [0.0] * 20 + press_signal(10):
        old.update(v, t)
        new.update(v, t)
        if t > 15:
            states_old.add(old.state)
            states_new.add(new.state)
        t += 0.1
    assert states_old == {"stopped"}
    assert states_new == {"running"}


def test_state_machine_single_blip_does_not_start():
    sm = StateMachine(threshold=2, min_on=3, min_off=10, max_pause=6)
    t = 0.0
    for v in [0.0] * 20 + [8.0] * 5 + [0.0] * 100:
        sm.update(v, t)
        t += 0.1
    assert sm.state == "stopped"


def test_state_machine_hysteresis():
    sm = StateMachine(threshold=2, min_on=1, min_off=5)
    t = 0.0
    for v in [5.0] * 30 + [1.6, 1.5] * 150:  # chegaradan past, lekin o'chish chegarasidan (1.4) yuqori
        sm.update(v, t)
        t += 0.1
    assert sm.state == "running"


def test_engine_slow_press_running_via_cycles():
    """Pauza bardoshi berilmagan: cho'qqilar sikl sifatida sanaladi → sikl — ish dalili, holat uzilmaydi."""
    p = EngineParams(motion_threshold=2, min_on_sec=3, min_off_sec=10, cycle_mode="peaks", peak_min_height=4)
    eng = CycleEngine(p)
    t, late = 0.0, []
    for v in press_signal(20):
        for e in eng.step(t, v, 0.0, has_home=False):
            if isinstance(e, StateChange) and t > 30:
                late.append(e.state)
        t += 0.1
    assert eng.sm.state == "running"
    assert "stopped" not in late
    assert eng.ref.value is not None and abs(eng.ref.value - 5.0) < 0.3


def test_replay_counters_match_intervals():
    """Jonli hisob (d_run/d_stop yig'indisi) bazadagi intervallar yig'indisiga aynan teng — orqaga tuzatish."""
    sig = [0.0] * 50 + [6.0] * 200 + [0.0] * 300 + [6.0] * 100 + [0.0] * 40 + [6.0] * 150 + [0.0] * 200
    pts = [(i * 0.1, v, 0.0) for i, v in enumerate(sig)]
    res = replay(pts, EngineParams(min_on_sec=3, min_off_sec=10, cycle_mode="off"), has_home=False)
    run = sum(e - s for st, s, e in res["intervals"] if st == "running")
    stop = sum(e - s for st, s, e in res["intervals"] if st == "stopped")
    assert abs(res["summary"]["run_seconds"] - run) < 0.2
    assert abs(res["summary"]["stop_seconds"] - stop) < 0.2
    assert [iv[0] for iv in res["intervals"]] == ["stopped", "running", "stopped", "running", "stopped"]
    # 4 s tinchlik (< min_off) ishning ichida qoladi, ish vaqti ≈ 20 + 10 + 4 + 15 s
    assert abs(run - 49.0) < 1.0


def test_replay_gap_marks_unknown():
    pts = [(i * 0.1, 6.0, 0.0) for i in range(100)] + [(30 + i * 0.1, 6.0, 0.0) for i in range(100)]
    res = replay(pts, EngineParams(cycle_mode="off"), has_home=False)
    assert "unknown" in [iv[0] for iv in res["intervals"]]
    assert res["summary"]["run_seconds"] < 25  # 20 s uzilish ish hisoblanmaydi


def test_engine_short_false_cycle_merged():
    """Sikl oxirida qisqa soxta "qaytish" (0.2 s) — 0.5 s lik bo'lak alohida sikl emas, keyingisiga qo'shiladi."""
    p = EngineParams(min_on_sec=1, cycle_mode="home", reference_cycle_sec=3.0, auto_reference=False)
    eng = CycleEngine(p)
    one = [0.0] * 5 + [20.0] * 20 + [0.0] * 5  # 3 s
    bad = [0.0] * 5 + [20.0] * 17 + [0.0] * 2 + [20.0] * 3 + [0.0] * 5  # 3.2 s, oxirida 0.2 s pasayish
    seq = one * 3 + bad + one * 3
    cycles, t = [], 0.0
    for h in seq:
        cycles += [e for e in eng.step(t, 6.0, h, has_home=True) if not isinstance(e, StateChange)]
        t += 0.1
    durs = [round(c.duration, 1) for c in cycles]
    assert len(cycles) == 7, durs
    assert all(d >= 2.0 for d in durs[1:]), durs


def test_engine_old_cycle_does_not_rewrite_stop():
    """To'xtash e'lon qilingandan oldin boshlangan sikl (press uzoq turib qoldi) to'xtash vaqtini o'zgartirmaydi."""
    p = EngineParams(min_on_sec=1, min_off_sec=5, cycle_mode="home")
    eng = CycleEngine(p)
    t = 0.0
    for m, h in [(6.0, 0.0)] * 20 + [(6.0, 20.0)] * 10 + [(0.0, 20.0)] * 200 + [(0.0, 0.0)] * 10:
        eng.step(t, m, h, has_home=True)
        t += 0.1
    assert eng.sm.state == "stopped"


def test_home_reference_fallback_to_peaks():
    eng = CycleEngine(EngineParams(cycle_mode="home"))
    assert eng.mode(has_home=False) == "peaks" and eng.mode(has_home=True) == "home"


def test_motion_ignores_brightness_jump():
    m = MotionMeter()
    base = frames_static(1)[0]
    vals = []
    for i in range(60):
        f = base if i < 20 else np.clip(base.astype(int) + 40, 0, 255).astype(np.uint8)
        vals.append(m.measure(f, None)[0])
    assert max(vals) < 2, max(vals)


def test_motion_stabilized_by_control_zone():
    m = MotionMeter()
    roi = np.zeros((60, 100), np.uint8)
    roi[:, :60] = 255
    ctrl = np.zeros((60, 100), np.uint8)
    ctrl[:, 70:] = 255
    rng = np.random.default_rng(2)
    base = cv2.GaussianBlur(rng.integers(0, 255, (60, 100), dtype=np.uint8), (3, 3), 0)
    res = []
    for i in range(30):
        f = np.roll(base, 2 * (i % 2), axis=1)  # kamera 2 px titraydi
        res.append(m.measure(f, roi, ctrl)[0])  # nazorat zonasi harakati ayirilmasdan ham
    assert np.mean(res[3:]) < 3, np.mean(res[3:])


def test_home_difference_light_invariant():
    rng = np.random.default_rng(3)
    home = cv2.GaussianBlur(rng.integers(40, 200, (60, 100), dtype=np.uint8), (5, 5), 0)
    brighter = np.clip(home.astype(float) * 1.2 + 20, 0, 255).astype(np.uint8)
    moved = home.copy()
    moved[10:50, 20:60] = np.roll(home[10:50, 20:60], 12, axis=1)
    assert home_difference(home, home, None) < 1
    assert home_difference(brighter, home, None) < 5
    assert home_difference(moved, home, None) > 12
    flat = np.full((60, 100), 120, np.uint8)
    assert home_difference(flat, flat, None) < 1


def test_calibrate_press_ranges():
    rng = np.random.default_rng(4)
    stop = list(rng.uniform(0, 0.4, 300))
    run = press_signal(12, burst=1.0, pause=2.0, level=9.0)
    run = [v + rng.uniform(0, 0.6) for v in run]
    m = np.array(stop + run)
    t = np.arange(len(m)) * 0.1
    hd = np.zeros_like(m)
    stop_mask, run_mask = t < 30, t >= 30
    res = calibrate(t, m, hd, run_mask, stop_mask)
    assert 0.5 < res["motion_threshold"] < 5
    assert res["max_pause_sec"] is not None and 2.0 <= res["max_pause_sec"] <= 3.5
    assert res["period_sec"] is not None and abs(res["period_sec"] - 3.0) < 0.3
    assert res["returns_per_cycle"] == 1


def test_calibrate_rejects_indistinguishable():
    rng = np.random.default_rng(5)
    m = rng.uniform(0, 1, 600)
    t = np.arange(600) * 0.1
    with pytest.raises(ValueError):
        calibrate(t, m, np.zeros(600), t >= 30, t < 30)


def test_calibrate_two_strokes_per_cycle():
    """Har siklda ikki zarba (0.8 s harakat, 0.7 s tinch, 0.8 s harakat, 2.7 s tinch → 5 s davr): K = 2."""
    rng = np.random.default_rng(6)
    pat = [9.0] * 8 + [0.3] * 7 + [9.0] * 8 + [0.3] * 27
    run = [pat[i % 50] + rng.uniform(0, 0.6) for i in range(1200)]
    stop = list(rng.uniform(0, 0.4, 300))
    m = np.array(stop + run)
    t = np.arange(len(m)) * 0.1
    res = calibrate(t, m, np.zeros_like(m), t >= 30, t < 30)
    assert abs(res["period_sec"] - 5.0) < 0.3 and res["returns_per_cycle"] == 2, res


# ---------- nuqta kuzatuvi (keypoint) usuli ----------
from vision.motion.keypoint import PointTracker, WaypointCycleDetector, extract_waypoints  # noqa: E402
from vision.motion.signal import KeypointEngine  # noqa: E402

A, B, C = (0.5, 0.3), (0.5, 0.7), (0.7, 0.5)


def path(points, seg_sec=1.0, dwell=1.0, dt=0.1, n_cycles=1, noise=0.0, seed=0):
    """Nuqtalar orasida chiziqli harakat (har kesma seg_sec), A da dwell s kutish; (t, x, y) ro'yxati."""
    rng = np.random.default_rng(seed)
    out, t = [], 0.0
    loop = [*points, points[0]]
    for _ in range(n_cycles):
        for _ in range(int(dwell / dt)):
            out.append((t, *points[0]))
            t += dt
        for a, b in itertools.pairwise(loop):
            n = int(seg_sec / dt)
            for i in range(n):
                k = i / n
                out.append((t, a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k))
                t += dt
    out.append((t, *points[0]))
    if noise:
        out = [(t, x + rng.normal(0, noise), y + rng.normal(0, noise)) for t, x, y in out]
    return out


def run_det(det, pts):
    return [c for t, x, y in pts if (c := det.update((x, y), t))]


def test_waypoints_back_and_forth():
    det = WaypointCycleDetector([A, B], 15, aspect=16 / 9)
    cyc = run_det(det, path([A, B], n_cycles=5, noise=0.003))
    assert len(cyc) == 5
    assert all(1.5 < e - s < 2.3 for s, e in cyc), cyc


def test_waypoints_triangle_order_matters():
    pts = path([A, B, C], n_cycles=3)
    assert len(run_det(WaypointCycleDetector([A, B, C], 15), pts)) == 3
    # teskari tartib (A → C → B) kutilsa — sikl yo'q
    assert run_det(WaypointCycleDetector([A, C, B], 15), pts) == []


def test_waypoints_incomplete_move_not_counted():
    """Nuqta B gacha yetmay (yo'lning yarmidan) qaytsa — sikl emas."""
    half = (0.5, 0.5)
    det = WaypointCycleDetector([A, B], 15)
    pts = path([A, half], n_cycles=3)
    assert run_det(det, pts) == [] and det.incomplete == 3


def test_waypoints_tolerance_controls_reach():
    """B ga 20% yetmay qaytadi: bardosh 15% — sanalmaydi, 25% — sanaladi."""
    near_b = (0.5, 0.3 + 0.4 * 0.8)
    pts = path([A, near_b], n_cycles=3)
    assert run_det(WaypointCycleDetector([A, B], 15), pts) == []
    assert len(run_det(WaypointCycleDetector([A, B], 25), pts)) == 3


def test_waypoints_start_mid_cycle_waits_for_home():
    det = WaypointCycleDetector([A, B], 15)
    pts = path([A, B], n_cycles=2)
    assert len(run_det(det, pts[15:])) == 1  # birinchi sikl o'rtasidan — u sanalmaydi


def test_extract_waypoints_from_reference_cycle():
    pts = path([A, B, C], n_cycles=1, noise=0.002, seed=3)
    t, x, y = (np.array(v) for v in zip(*pts, strict=True))
    res = extract_waypoints(t, x, y, 16 / 9, 0.0, t[-1])
    wps = res["waypoints"]
    assert len(wps) == 3, wps
    for got, want in zip(wps, [A, B, C], strict=True):
        assert abs(got[0] - want[0]) < 0.03 and abs(got[1] - want[1]) < 0.03, wps
    assert res["warning"] is None and 10 <= res["tolerance_pct"] <= 20


def test_extract_waypoints_rejects_static():
    t = np.arange(50) * 0.1
    with pytest.raises(ValueError):
        extract_waypoints(t, np.full(50, 0.5), np.full(50, 0.5), 16 / 9, 0, 5)


def kp_replay(pts, **kw):
    p = EngineParams(method="keypoint", kp_waypoints=[A, B], kp_tolerance_pct=15, min_off_sec=5, **kw)
    return replay([(t, x, y) for t, x, y in pts], p, True)


def test_keypoint_engine_state_from_cycles_only():
    """5 sikl (3 s), keyin 30 s A da tinch → to'xtash oxirgi sikl tugashidan; hisob intervallarga teng."""
    pts = path([A, B], n_cycles=5)
    t_end = pts[-1][0]
    pts += [(t_end + 0.1 * i, *A) for i in range(1, 300)]
    res = kp_replay(pts)
    states = [iv[0] for iv in res["intervals"]]
    assert states == ["stopped", "running", "stopped"], res["intervals"]
    run_iv = res["intervals"][1]
    assert abs(run_iv[1] - 1.0) < 0.3 and abs(run_iv[2] - t_end) < 0.3, run_iv  # A dan chiqqandan — oxirgi qaytishgacha
    assert res["summary"]["cycles"] == 5
    run = sum(e - s for st, s, e in res["intervals"] if st == "running")
    stop = sum(e - s for st, s, e in res["intervals"] if st == "stopped")
    assert abs(res["summary"]["run_seconds"] - run) < 0.2 and abs(res["summary"]["stop_seconds"] - stop) < 0.2


def test_keypoint_engine_dwell_between_cycles_stays_running():
    """Press har siklda A da 4 s turadi (min_off 5 s dan kam) — holat uzilmaydi, sikl = to'liq davr."""
    res = kp_replay(path([A, B], dwell=4.0, n_cycles=6))
    assert [iv[0] for iv in res["intervals"]] == ["stopped", "running"]
    durs = [c["duration"] for c in res["cycles"]]
    assert len(durs) == 6 and all(abs(d - 6.0) < 0.3 for d in durs[1:]), durs


def test_keypoint_engine_lost_tracking_and_gap():
    pts = path([A, B], n_cycles=3)
    lost = [(t, float("nan"), float("nan")) if 20 <= i < 25 else (t, x, y) for i, (t, x, y) in enumerate(pts)]
    assert kp_replay(lost)["summary"]["cycles"] >= 2
    tail = [(t + 100, x, y) for t, x, y in path([A, B], n_cycles=2)]
    res = kp_replay(pts + tail)
    assert "unknown" in [iv[0] for iv in res["intervals"]]


def test_keypoint_engine_without_waypoints_counts_nothing():
    eng = KeypointEngine(EngineParams(method="keypoint"))
    for t, x, y in path([A, B], n_cycles=3):
        assert not [e for e in eng.step(t, (x, y)) if not isinstance(e, StateChange)]
    assert eng.sm.state == "stopped" and eng.mode() == "off"


def textured(h=180, w=320, seed=1):
    rng = np.random.default_rng(seed)
    img = cv2.GaussianBlur(rng.integers(0, 255, (h, w), dtype=np.uint8), (5, 5), 0)
    return img


def test_point_tracker_follows_moving_patch_with_light_change():
    bg = textured(seed=1)
    obj = textured(40, 40, seed=7)
    obj = cv2.normalize(obj, None, 0, 255, cv2.NORM_MINMAX)

    def frame(cx, cy, gain=1.0):
        f = bg.copy()
        f[cy - 20 : cy + 20, cx - 20 : cx + 20] = obj
        return np.clip(f.astype(np.float32) * gain + (gain - 1) * 40, 0, 255).astype(np.uint8)

    ref = frame(100, 60)
    tr = PointTracker(ref, (100 / 320, 60 / 180), patch=0.1)
    for i in range(30):
        cx, cy = 100 + i * 4, 60 + i * 2
        r = tr.track(frame(cx, cy, gain=1.0 + 0.01 * i))
        assert r.ok, (i, r)
        assert abs(r.x * 320 - cx) < 2.5 and abs(r.y * 180 - cy) < 2.5, (i, r.x * 320, r.y * 180)
    # obyekt yo'qoldi (fon) — "lost"
    assert not tr.track(bg).ok
