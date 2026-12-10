"""Harakat signali va sikl detektorlari (sof hisob — test qilish oson, PLAN.md 1.8).

`CycleEngine` — holat mashinasi + sikl detektorlari + vaqt hisobi; jonli vazifa (`equipment.py`) ham,
saqlanmagan sozlamani sinash (`replay`) ham aynan shu klass orqali ishlaydi.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any

import cv2
import numpy as np


def polygon_mask(
    shape: tuple[int, int], poly: list | None, box: tuple[int, int, int, int], scale: float
) -> np.ndarray | None:
    """Kesim (box) ichidagi kichraytirilgan maska: poligon (0–1 kadr koordinatalari) → 255."""
    if not poly:
        return None
    h, w = shape
    x1, y1, _, _ = box
    m = np.zeros((h, w), np.uint8)
    pts = np.array([[(px - x1) * scale, (py - y1) * scale] for px, py in poly], dtype=np.int32)
    cv2.fillPoly(m, [pts], 255)
    return m


class MotionMeter:
    """ROI kesimi → kulrang → kichraytirish → kadrlar farqi + MOG2 → harakat foizi (ROI maydoniga nisbatan).

    - Yorug'lik: kadrlar orasidagi global yorqinlik sakrashi (farqlar medianasi) ayiriladi — harakatlanuvchi
      qism kesimning yarmidan kam joy egallasa mediana unga sezgir emas; ofset sekin so'nadi (MOG2 moslashadi).
    - Titrash: nazorat zonasi bo'lsa, shu zonadan phaseCorrelate bilan kamera siljishi topiladi va kadr
      tekislanadi (butun pikselga yaxlitlab). Zonasiz stabilizatsiya qilinmaydi — konveyer kabi to'liq
      harakatlanuvchi sahnada siljish "kompensatsiya" qilinib signal yo'qolmasligi uchun.
    """

    def __init__(self, width: int = 160, diff_thr: int = 18) -> None:
        self.width = width
        self.diff_thr = diff_thr
        self.last_mask: np.ndarray | None = None
        self.reset()

    def reset(self) -> None:
        self.prev: np.ndarray | None = None
        self.prev_raw: np.ndarray | None = None
        self.offset = 0.0
        self.anchor: np.ndarray | None = None
        self.shift = (0, 0)
        self._win: np.ndarray | None = None
        self.mog = cv2.createBackgroundSubtractorMOG2(history=300, varThreshold=24, detectShadows=False)

    def _light(self, g: np.ndarray) -> np.ndarray:
        if self.prev_raw is not None and self.prev_raw.shape == g.shape:
            d = float(np.median(g.astype(np.int16) - self.prev_raw.astype(np.int16)))
            self.offset = self.offset * 0.995 + d
        self.prev_raw = g
        if abs(self.offset) < 0.5:
            return g
        return np.clip(g.astype(np.float32) - self.offset, 0, 255).astype(np.uint8)

    def _stabilize(self, g: np.ndarray, control_mask: np.ndarray | None) -> np.ndarray:
        if control_mask is None:
            self.shift = (0, 0)
            return g
        x, y, w, h = cv2.boundingRect(control_mask)
        if w < 16 or h < 16:
            return g
        cur = g[y : y + h, x : x + w].astype(np.float32)
        if self.anchor is None or self.anchor.shape != g.shape:
            self.anchor = g.astype(np.float32)
            return g
        if self._win is None or self._win.shape != cur.shape:
            self._win = cv2.createHanningWindow((w, h), cv2.CV_32F)
        (dx, dy), resp = cv2.phaseCorrelate(self.anchor[y : y + h, x : x + w], cur, self._win)
        ix, iy = round(dx), round(dy)
        out = g
        if resp > 0.1 and (ix or iy) and max(abs(ix), abs(iy)) <= 8:
            m = np.float32([[1, 0, -ix], [0, 1, -iy]])
            out = cv2.warpAffine(g, m, (g.shape[1], g.shape[0]), borderMode=cv2.BORDER_REPLICATE)
            self.shift = (ix, iy)
        else:
            self.shift = (0, 0)
        cv2.accumulateWeighted(out.astype(np.float32), self.anchor, 0.05)
        return out

    def measure(
        self, gray_small: np.ndarray, roi_mask: np.ndarray | None, control_mask: np.ndarray | None = None
    ) -> tuple[float, float]:
        """(harakat %, nazorat zonasi harakati %)."""
        g = cv2.GaussianBlur(gray_small, (3, 3), 0)
        g = self._light(g)
        g = self._stabilize(g, control_mask)
        if self.prev is None or self.prev.shape != g.shape:
            self.prev = g
            self.mog.apply(g, learningRate=0.5)
            return 0.0, 0.0
        diff = (cv2.absdiff(g, self.prev) > self.diff_thr).astype(np.uint8) * 255
        fg = self.mog.apply(g, learningRate=0.01)
        self.prev = g
        motion = cv2.bitwise_or(diff, cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)))
        self.last_mask = motion if roi_mask is None else cv2.bitwise_and(motion, roi_mask)
        area = float(np.count_nonzero(roi_mask)) if roi_mask is not None else float(motion.size)
        pct = float(np.count_nonzero(self.last_mask)) / max(1.0, area) * 100.0
        cpct = 0.0
        if control_mask is not None:
            carea = float(np.count_nonzero(control_mask))
            cpct = float(np.count_nonzero(cv2.bitwise_and(diff, control_mask))) / max(1.0, carea) * 100.0
        return pct, cpct


def home_difference(g: np.ndarray, ref: np.ndarray, mask: np.ndarray | None) -> float:
    """Tayanch ko'rinishdan farq, % (0 — aynan tayanch, ~100 — butunlay boshqa).

    O'rtacha ayirilgan normallashtirilgan kvadrat farq: teksturali sohada (1 − ZNCC)·100 ga teng,
    yorug'lik (yorqinlik/kontrast) o'zgarishiga sezgir emas; tekis (teksturasiz) sohada dispersiya
    chegarasi tufayli shovqindan sakramaydi.
    """
    a = cv2.GaussianBlur(g, (5, 5), 0).astype(np.float32)
    b = cv2.GaussianBlur(ref, (5, 5), 0).astype(np.float32)
    if mask is not None:
        sel = mask > 0
        a, b = a[sel], b[sel]
    else:
        a, b = a.ravel(), b.ravel()
    if a.size < 16:
        return 0.0
    a = a - a.mean()
    b = b - b.mean()
    num = float(np.mean((a - b) ** 2))
    den = float(a.var() + b.var()) + 50.0
    return float(min(100.0, num / den * 100.0))


def motion_contours(
    mask: np.ndarray | None,
    box: tuple[int, int, int, int],
    scale: float,
    frame_wh: tuple[int, int],
    max_items: int = 12,
) -> list[list[list[float]]]:
    """Harakat maskasidan soddalashtirilgan konturlar (0–1 kadr koordinatalari) — AI qatlami uchun."""
    if mask is None:
        return []
    m = cv2.dilate(mask, np.ones((5, 5), np.uint8))
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cnts = sorted(cnts, key=cv2.contourArea, reverse=True)[:max_items]
    w, h = frame_wh
    x1, y1 = box[0], box[1]
    out = []
    for c in cnts:
        if cv2.contourArea(c) < 12:
            continue
        c = cv2.approxPolyDP(c, 1.5, True)
        if len(c) < 3:
            continue
        out.append(
            [[round((x1 + float(p[0][0]) / scale) / w, 4), round((y1 + float(p[0][1]) / scale) / h, 4)] for p in c]
        )
    return out


@dataclass
class StateMachine:
    """ISHLAYAPTI ⇄ TO'XTAGAN (debounce: min_on / min_off); kamera uzilsa — NOMA'LUM.

    - Gisterezis: "ishlayapti" holatida o'chish chegarasi `threshold × hysteresis`.
    - Pauza bardoshi: "ishlayapti" nomzodi `max_pause` dan qisqa tinchliklarda uzilmaydi (sekin press har
      siklda bir necha soniya tayanchda turadi). `None` — eski xatti-harakat (≤ 2 s). `min_off` dan oshmaydi.
    - Holat faqat yangi holat kuzatilayotgan paytda almashadi (bitta qisqa harakat → "ishlayapti" emas).
    """

    threshold: float = 2.0
    min_on: float = 3.0
    min_off: float = 10.0
    max_pause: float | None = None
    hysteresis: float = 0.7
    state: str = "unknown"
    since: float = 0.0
    _cand: str | None = None
    _cand_since: float = 0.0
    _cand_last: float = 0.0

    def _grace(self, cand: str) -> float:
        if cand == "running":
            mp = self.max_pause if self.max_pause is not None else min(self.min_off, 2.0)
            return min(mp, self.min_off) if self.min_off > 0 else mp
        return min(self.min_on, 1.0)

    def update(self, pct: float, ts: float) -> str | None:
        """Holat o'zgarsa yangi holatni qaytaradi (o'zgarish vaqti — since)."""
        thr = self.threshold * self.hysteresis if self.state == "running" else self.threshold
        obs = "running" if pct >= thr else "stopped"
        if self.state == "unknown":
            if self._cand != obs:
                self._cand, self._cand_since = obs, ts
            if ts - self._cand_since >= 1.0:
                self.state, self.since, self._cand = obs, self._cand_since, None
                return obs
            return None
        if obs != self.state:
            if self._cand != obs:
                self._cand, self._cand_since = obs, ts
            self._cand_last = ts
        elif self._cand is not None and ts - self._cand_last > self._grace(self._cand):
            self._cand = None
        if self._cand is not None and obs == self._cand:
            need = self.min_on if self._cand == "running" else self.min_off
            if ts - self._cand_since >= need:
                self.state, self.since, self._cand = self._cand, self._cand_since, None
                return self.state
        return None

    def evidence_running(self, start: float, end: float) -> bool:
        """Tashqi ish dalili — [start, end] da sikl qayd etildi.

        Ishlayapti: shu sikl davomida boshlangan to'xtash nomzodi bekor qilinadi. To'xtagan: sikl to'xtash
        e'lon qilingandan keyin boshlangan bo'lsa — `start` dan ishlayapti (True). Undan oldin boshlangan sikl
        (masalan press uzoq turib qolib keyin qaytdi) to'xtash vaqtini o'zgartirmaydi.
        """
        if self.state == "running":
            if self._cand == "stopped" and end >= self._cand_since - 1e-6:
                self._cand = None
            return False
        if self.state != "stopped" or start < self.since:
            return False
        self.state, self.since, self._cand = "running", start, None
        return True

    def set_unknown(self, ts: float) -> bool:
        if self.state == "unknown":
            return False
        self.state, self.since, self._cand = "unknown", ts, None
        return True


@dataclass
class HomeCycleDetector:
    """Tayanch holat bo'yicha: signal = tayanch ko'rinishdan farq; sikl = tayanchga K marta qaytish.

    "Qaytdi" signal `return_thr` dan kamida `min_dwell` soniya past tursa sanaladi (shovqinli bir kadrlik
    pasayish sikl emas); qaytish vaqti — pasayish boshlangan payt.
    """

    exit_thr: float = 12.0
    return_thr: float = 6.0
    k: int = 1
    min_dwell: float = 0.15
    at_home: bool = True
    returns: int = 0
    cycle_start: float | None = None
    left_at: float | None = None
    _below_since: float | None = None

    def update(self, diff: float, ts: float) -> tuple[float, float] | None:
        """Sikl tugasa (boshlanish, tugash) qaytaradi."""
        if self.at_home:
            if diff >= self.exit_thr:
                self.at_home = False
                self.left_at = ts
                self._below_since = None
                if self.cycle_start is None:
                    self.cycle_start = ts
            return None
        if diff > self.return_thr:
            self._below_since = None
            return None
        if self._below_since is None:
            self._below_since = ts
        if ts - self._below_since < self.min_dwell - 1e-6:
            return None
        self.at_home = True
        self.returns += 1
        end = self._below_since
        if self.returns >= self.k and self.cycle_start is not None:
            start = self.cycle_start
            self.returns = 0
            self.cycle_start = None
            return start, end
        return None


@dataclass
class PeakCycleDetector:
    """Harakat cho'qqilari bo'yicha: cho'qqi = signal min_height dan oshib, yarmigacha tushganda; sikl = K cho'qqi."""

    min_height: float = 5.0
    min_distance: float = 0.5
    k: int = 1
    _peak: float = 0.0
    _peak_ts: float = 0.0
    _in_peak: bool = False
    _last_peak: float = -1e9
    peaks: int = 0
    cycle_start: float | None = None

    def update(self, v: float, ts: float) -> tuple[float, float] | None:
        if not self._in_peak:
            if v >= self.min_height:
                self._in_peak, self._peak, self._peak_ts = True, v, ts
            return None
        if v > self._peak:
            self._peak, self._peak_ts = v, ts
        if v <= self._peak * 0.5:
            self._in_peak = False
            if self._peak_ts - self._last_peak < self.min_distance:
                return None
            self._last_peak = self._peak_ts
            if self.cycle_start is None:
                self.cycle_start = self._peak_ts
                self.peaks = 0
                return None
            self.peaks += 1
            if self.peaks >= self.k:
                start, end = self.cycle_start, self._peak_ts
                self.cycle_start = end
                self.peaks = 0
                return start, end
        return None


def autocorr_period(signal: np.ndarray, fps: float, min_sec: float = 0.4, max_sec: float = 120.0) -> float | None:
    """Avtokorrelyatsiya bo'yicha asosiy davr (soniya)."""
    x = np.asarray(signal, dtype=np.float64)
    if len(x) < fps * 4:
        return None
    x = x - x.mean()
    if np.allclose(x, 0):
        return None
    n = len(x)
    f = np.fft.rfft(x, n=2 * n)
    ac = np.fft.irfft(f * np.conj(f))[:n]
    ac /= ac[0] or 1.0
    lo, hi = int(min_sec * fps), min(int(max_sec * fps), n // 2)
    if hi <= lo + 2:
        return None
    seg = ac[lo:hi]
    # birinchi aniq cho'qqi (ac > 0.3)
    for i in range(1, len(seg) - 1):
        if seg[i] > 0.3 and seg[i] >= seg[i - 1] and seg[i] >= seg[i + 1]:
            return (lo + i) / fps
    i = int(np.argmax(seg))
    return (lo + i) / fps if seg[i] > 0.15 else None


@dataclass
class ReferenceTracker:
    """Etalon sikl vaqti: dastlabki N sikl medianasi (avto) yoki qo'lda kiritilgan qiymat."""

    manual: float | None = None
    auto: bool = True
    n: int = 10
    samples: list[float] = field(default_factory=list)

    def add(self, dur: float) -> None:
        self.samples.append(dur)
        if len(self.samples) > 200:
            self.samples = self.samples[-200:]

    @property
    def value(self) -> float | None:
        if not self.auto and self.manual:
            return self.manual
        if self.manual and len(self.samples) < self.n:
            return self.manual
        if len(self.samples) >= min(self.n, 3):
            return float(np.median(self.samples[: self.n]))
        return None


# ---------------------------------------------------------------------------
# Umumiy dvigatel: jonli vazifa va sinov (replay) uchun bitta mantiq
# ---------------------------------------------------------------------------


@dataclass
class EngineParams:
    """Uskuna sozlamalarining hisobga ta'sir qiluvchi qismi (nomlar `EquipmentConfig` ustunlari bilan bir xil)."""

    motion_threshold: float = 2.0
    min_on_sec: float = 3.0
    min_off_sec: float = 10.0
    max_pause_sec: float | None = None
    cycle_mode: str = "home"
    returns_per_cycle: int = 1
    home_exit_threshold: float = 12.0
    home_return_threshold: float = 6.0
    peak_min_height: float = 5.0
    peak_min_distance_sec: float = 0.5
    reference_cycle_sec: float | None = None
    auto_reference: bool = True
    micro_stop_factor: float = 1.5
    method: str = "zone"  # zone — zona harakati | keypoint — nuqta kuzatuvi | v2 — cv_grok runtime mantig'i
    roi_polygon: list | None = None  # V2: harakat zonasi
    v2: dict | None = None  # V2 sozlamalari (`runtime_v2.validate_runtime_config`)
    kp_waypoints: list | None = None
    kp_tolerance_pct: float = 15.0

    @classmethod
    def of(cls, src: Any) -> EngineParams:
        """ORM obyekti, pydantic model yoki dict dan."""
        get = src.get if isinstance(src, dict) else lambda k, d: getattr(src, k, d)
        vals = {}
        for f in fields(cls):
            v = get(f.name, None)
            vals[f.name] = f.default if v is None and f.default is not None else v
        return cls(**vals)


@dataclass
class StateChange:
    state: str
    since: float


@dataclass
class Cycle:
    start: float
    end: float
    duration: float
    reference: float | None
    micro: bool


class CycleEngine:
    """Har kadrda: vaqt hisobi (orqaga tuzatish bilan) → holat → sikl. Hodisalar ro'yxatini qaytaradi.

    `d_run` / `d_stop` — oxirgi qadamda ish / to'xtash soniyalariga qo'shiladigan miqdor (manfiy bo'lishi
    mumkin: holat orqaga sanab almashganda nomzod davri eski holatdan yangisiga o'tkaziladi). Shu tufayli
    yig'indi bazadagi intervallar yig'indisiga aynan teng bo'ladi.
    """

    LINK_GAP = 600.0  # oldingi sikl tugashidan shu vaqtgacha — to'liq davr shu nuqtadan sanaladi

    def __init__(self, params: EngineParams | None = None) -> None:
        self.sm = StateMachine()
        self.home = HomeCycleDetector()
        self.peaks = PeakCycleDetector()
        self.ref = ReferenceTracker()
        self.last_ts: float | None = None
        self.prev_cycle_end: float | None = None
        self.d_run = 0.0
        self.d_stop = 0.0
        self.configure(params or EngineParams())

    def configure(self, p: EngineParams) -> None:
        self.p = p
        self.sm.threshold, self.sm.min_on, self.sm.min_off = p.motion_threshold, p.min_on_sec, p.min_off_sec
        self.home.exit_thr, self.home.return_thr, self.home.k = (
            p.home_exit_threshold,
            p.home_return_threshold,
            p.returns_per_cycle,
        )
        self.peaks.min_height, self.peaks.min_distance, self.peaks.k = (
            p.peak_min_height,
            p.peak_min_distance_sec,
            p.returns_per_cycle,
        )
        self.ref.auto, self.ref.manual = p.auto_reference, p.reference_cycle_sec
        self._apply_pause()

    def _apply_pause(self) -> None:
        if self.p.max_pause_sec is not None:
            self.sm.max_pause = self.p.max_pause_sec
        else:
            ref = self.ref.value
            self.sm.max_pause = max(2.0, ref * 1.2) if ref else None

    @property
    def min_cycle(self) -> float:
        ref = self.ref.value
        return ref * 0.4 if ref else max(0.2, self.p.peak_min_distance_sec)

    def mode(self, has_home: bool) -> str:
        """Tayanch kadr yo'q bo'lsa "home" rejimi o'rniga cho'qqilar ishlaydi (jimgina 0 sikl emas)."""
        m = self.p.cycle_mode
        return "peaks" if m == "home" and not has_home else m

    def _add(self, state: str, dt: float) -> None:
        if state == "running":
            self.d_run += dt
        elif state == "stopped":
            self.d_stop += dt

    def _retro(self, old: str, new: str, span: float) -> None:
        span = max(0.0, span)
        self._add(old, -span)
        self._add(new, span)

    def step(self, ts: float, motion: float, home_diff: float, has_home: bool) -> list[StateChange | Cycle]:
        self.d_run = self.d_stop = 0.0
        ev: list[StateChange | Cycle] = []
        if self.last_ts is not None and ts > self.last_ts:
            self._add(self.sm.state, ts - self.last_ts)
        self.last_ts = ts
        prev = self.sm.state
        changed = self.sm.update(motion, ts)
        if changed:
            self._retro(prev, changed, ts - self.sm.since)
            ev.append(StateChange(changed, self.sm.since))
        mode = self.mode(has_home)
        cyc = None
        if mode == "home":
            cyc = self.home.update(home_diff, ts)
        elif mode == "peaks":
            cyc = self.peaks.update(motion, ts)
        if cyc:
            ev += self._cycle(cyc[0], cyc[1], ts)
        return ev

    def _cycle(self, start: float, end: float, ts: float) -> list[StateChange | Cycle]:
        ev: list[StateChange | Cycle] = []
        prev = self.prev_cycle_end
        if prev is not None and self.sm.state == "running" and end - prev < self.LINK_GAP:
            start = prev
        dur = end - start
        if dur < self.min_cycle:
            return ev  # soxta (shovqin) sikl — vaqti keyingi siklga qo'shiladi
        self.prev_cycle_end = end
        # sikl — ish dalili
        if self.sm.evidence_running(start, end):
            self._retro("stopped", "running", ts - start)
            ev.append(StateChange("running", self.sm.since))
        ref = self.ref.value
        self.ref.add(dur)
        self._apply_pause()
        micro = bool(ref and dur > ref * float(self.p.micro_stop_factor))
        ev.append(Cycle(start, end, dur, ref, micro))
        return ev

    def stream_lost(self, ts: float) -> bool:
        self.last_ts = None
        return self.sm.set_unknown(ts)


@dataclass
class CycleState:
    """Holat faqat sikllardan (nuqta kuzatuvi usuli): `StateMachine` bilan bir xil `state` / `since`."""

    state: str = "unknown"
    since: float = 0.0

    def set_unknown(self, ts: float) -> bool:
        if self.state == "unknown":
            return False
        self.state, self.since = "unknown", ts
        return True


class KeypointEngine:
    """Nuqta kuzatuvi usuli: pozitsiyalar ketma-ketligi → sikl; holat faqat sikllardan.

    - Sikl qayd etildi → sikl boshidan "ishlayapti" (orqaga tuzatish bilan).
    - Oxirgi faollikdan (sikl tugashi yoki A dan chiqib ketish) `idle_timeout` o'tdi → shu paytdan "to'xtagan".
    - To'xtash e'lon qilinishidan oldin boshlangan sikl (qism yo'l o'rtasida uzoq turib qoldi) to'xtash vaqtini
      o'zgartirmaydi — u faqat sikl (odatda mikro-to'xtash) sifatida yoziladi.
    - Boshida (va kamera uzilishidan keyin) — "to'xtagan", birinchi sikl uni orqaga tuzatadi.
    Interfeys `CycleEngine` bilan bir xil (`step` hodisalari, `d_run` / `d_stop`, `ref`, `sm`).
    """

    LINK_GAP = CycleEngine.LINK_GAP

    def __init__(self, params: EngineParams | None = None, aspect: float = 16 / 9) -> None:
        from vision.motion.keypoint import WaypointCycleDetector

        self.sm = CycleState()
        self.det = WaypointCycleDetector()
        self.ref = ReferenceTracker()
        self.aspect = aspect
        self.last_ts: float | None = None
        self.prev_cycle_end: float | None = None
        self.last_cycle_end: float | None = None
        self.last_dur: float | None = None
        self.stop_declared = 0.0
        self.d_run = 0.0
        self.d_stop = 0.0
        self.configure(params or EngineParams(method="keypoint"))

    def configure(self, p: EngineParams) -> None:
        self.p = p
        self.det.configure(p.kp_waypoints, float(p.kp_tolerance_pct), self.aspect)
        self.ref.auto, self.ref.manual = p.auto_reference, p.reference_cycle_sec

    def set_aspect(self, aspect: float) -> None:
        if abs(aspect - self.aspect) > 1e-3:
            self.aspect = aspect
            self.det.configure(self.p.kp_waypoints, float(self.p.kp_tolerance_pct), aspect)

    def mode(self, has_home: bool = True) -> str:
        return "keypoint" if self.det.active else "off"

    @property
    def idle_timeout(self) -> float:
        if self.p.max_pause_sec is not None:
            return float(self.p.max_pause_sec)
        base = self.ref.value or self.last_dur
        return max(float(self.p.min_off_sec), base * 2.0) if base else float(self.p.min_off_sec)

    @property
    def min_cycle(self) -> float:
        ref = self.ref.value
        return ref * 0.4 if ref else 0.2

    def _add(self, state: str, dt: float) -> None:
        if state == "running":
            self.d_run += dt
        elif state == "stopped":
            self.d_stop += dt

    def _retro(self, old: str, new: str, span: float) -> None:
        span = max(0.0, span)
        self._add(old, -span)
        self._add(new, span)

    def step(self, ts: float, pos: tuple[float, float] | None) -> list[StateChange | Cycle]:
        """`pos` — kuzatilgan nuqta (0–1) yoki None (kuzatuv yo'qolgan: pozitsiya hisobga olinmaydi)."""
        self.d_run = self.d_stop = 0.0
        ev: list[StateChange | Cycle] = []
        if self.last_ts is not None and ts > self.last_ts:
            self._add(self.sm.state, ts - self.last_ts)
        self.last_ts = ts
        if self.sm.state == "unknown":
            self.sm.state, self.sm.since, self.stop_declared = "stopped", ts, ts
            ev.append(StateChange("stopped", ts))
        cyc = self.det.update(pos, ts) if pos is not None else None
        if cyc:
            ev += self._cycle(cyc[0], cyc[1], ts)
        last = self.last_cycle_end
        if self.sm.state == "running" and last is not None:
            if self.det.phase == "move" and self.det.cycle_start is not None:
                last = max(last, self.det.cycle_start)  # sikl ichida harakatlanmoqda
            if ts - last > self.idle_timeout:
                self._retro("running", "stopped", ts - last)
                self.sm.state, self.sm.since, self.stop_declared = "stopped", last, ts
                ev.append(StateChange("stopped", last))
        return ev

    def _cycle(self, start: float, end: float, ts: float) -> list[StateChange | Cycle]:
        ev: list[StateChange | Cycle] = []
        prev = self.prev_cycle_end
        if prev is not None and self.sm.state == "running" and end - prev < self.LINK_GAP:
            start = prev  # to'liq davr: oldingi sikl tugashidan (A dagi kutish ham siklga kiradi)
        dur = end - start
        if dur < self.min_cycle:
            return ev
        self.prev_cycle_end = end
        self.last_cycle_end = end
        self.last_dur = dur
        if self.sm.state == "stopped" and start >= self.stop_declared - 1e-6:
            self._retro("stopped", "running", ts - start)
            self.sm.state, self.sm.since = "running", start
            ev.append(StateChange("running", start))
        ref = self.ref.value
        self.ref.add(dur)
        micro = bool(ref and dur > ref * float(self.p.micro_stop_factor))
        ev.append(Cycle(start, end, dur, ref, micro))
        return ev

    def stream_lost(self, ts: float) -> bool:
        self.last_ts = None
        self.det.reset()
        self.prev_cycle_end = None
        return self.sm.set_unknown(ts)


def replay(
    points: list[tuple[float, float, float]],
    params: EngineParams,
    has_home: bool,
    gap: float = 5.0,
    aspect: float = 16 / 9,
) -> dict[str, Any]:
    """Saqlangan signal ustida sozlamani sinash — jonli vazifa bilan bir xil mantiq.

    Zona harakati: nuqtalar (t, harakat %, tayanchdan farq %). Nuqta kuzatuvi: (t, x, y), kuzatuv yo'qolgan
    kadrlarda x / y — NaN.
    """
    keypoint = params.method == "keypoint"
    eng: CycleEngine | KeypointEngine = KeypointEngine(params, aspect) if keypoint else CycleEngine(params)
    intervals: list[list] = []
    cycles: list[Cycle] = []
    run = stop = 0.0
    prev_t: float | None = None

    def open_iv(state: str, since: float) -> None:
        if intervals and intervals[-1][2] is None:
            intervals[-1][2] = since
        intervals.append([state, since, None])

    for t, a, b in points:
        if prev_t is not None and t - prev_t > gap and eng.stream_lost(prev_t):
            open_iv("unknown", prev_t)
        prev_t = t
        if isinstance(eng, KeypointEngine):
            events = eng.step(t, (a, b) if np.isfinite(a) and np.isfinite(b) else None)
        else:
            events = eng.step(t, a, b, has_home)
        for e in events:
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
    ref = eng.ref.value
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
            "reference_cycle_sec": round(ref, 2) if ref else None,
            "mode": eng.mode(has_home),
        },
    }


# ---------------------------------------------------------------------------
# Avto-aniqlash va kalibrlash (signal bo'laklaridan parametr taklifi)
# ---------------------------------------------------------------------------


def _fps(t: np.ndarray) -> float:
    return max(1.0, (len(t) - 1) / max(1e-6, float(t[-1] - t[0])))


def longest_run(t: np.ndarray, flag: np.ndarray) -> float:
    """`flag` uzluksiz True bo'lgan eng uzun oraliq (soniya)."""
    best, start = 0.0, None
    for i, f in enumerate(flag):
        if f and start is None:
            start = t[i]
        elif not f and start is not None:
            best = max(best, float(t[i] - start))
            start = None
    if start is not None:
        best = max(best, float(t[-1] - start))
    return best


def suggest_cycle(t: np.ndarray, m: np.ndarray, hd: np.ndarray) -> dict[str, Any] | None:
    """Ishlayotgan signal bo'lagidan: davr (avtokorrelyatsiya), siklga cho'qqilar soni K va chegaralar."""
    from scipy.signal import find_peaks

    if len(t) < 30:
        return None
    fps = _fps(t)
    period = autocorr_period(m, fps)
    if period is None:
        return None
    active = m > np.percentile(m, 20) + 0.5
    hi = float(np.percentile(m[active], 75)) if active.any() else float(m.max())
    # prominence — bitta zarba ichidagi shovqin "cho'qqilari" sanalmaydi
    peaks, _ = find_peaks(m, height=hi * 0.5, prominence=hi * 0.3, distance=max(1, int(fps * min(0.4, period / 3))))
    # berilgan bo'lak butunlay "ishlayapti" deb olinadi: davrlar soni = bo'lak davomiyligi / davr
    # (faqat harakatli kadrlar bo'yicha sanash pauzali pressda K ni bir necha barobar oshirib yuborardi)
    run_time = len(t) / fps
    k = max(1, round(len(peaks) / max(1.0, run_time / period))) if len(peaks) else 1
    k = int(min(k, 10))
    out: dict[str, Any] = {
        "period_sec": round(period, 2),
        "returns_per_cycle": k,
        "peak_min_height": round(max(0.5, hi * 0.5), 1),
        "peak_min_distance_sec": round(max(0.1, period / k * 0.5), 2),
        "reference_cycle_sec": round(period, 2),
        "home_exit_threshold": None,
        "home_return_threshold": None,
    }
    if hd.any():
        lo, top = float(np.percentile(hd, 10)), float(np.percentile(hd, 90))
        if top - lo > 2:
            out["home_exit_threshold"] = round(max(0.5, lo + (top - lo) * 0.5), 1)
            out["home_return_threshold"] = round(max(0.1, lo + (top - lo) * 0.2), 1)
    return out


def calibrate(t: np.ndarray, m: np.ndarray, hd: np.ndarray, run: np.ndarray, stop: np.ndarray | None) -> dict[str, Any]:
    """Foydalanuvchi belgilagan "ishlayapti" / "to'xtagan" oraliqlaridan chegara, pauza bardoshi va sikl parametrlari.

    `run`, `stop` — `t` bilan bir xil uzunlikdagi bool maskalar. Ajratib bo'lmasa ValueError.
    """
    tr, mr, hr = t[run], m[run], hd[run]
    if len(mr) < 30:
        raise ValueError("'Ishlayapti' oralig'i juda qisqa — kamida 3–5 soniya belgilang")
    has_stop = stop is not None and int(stop.sum()) >= 20
    if has_stop:
        ms = m[stop]  # type: ignore[index]
        idle_hi, idle_top = float(np.percentile(ms, 95)), float(np.percentile(ms, 99))
    else:
        idle_hi = idle_top = float(np.percentile(m, 10))
    run_lo, run_hi = float(np.percentile(mr, 20)), float(np.percentile(mr, 75))
    # uzluksiz harakat — taqsimotlar aniq ajralgan; aks holda vaqti-vaqti bilan harakat (press) — pauzalar bor
    continuous = run_lo > idle_hi * 1.5 + 0.2
    thr = (idle_hi + run_lo) / 2 if continuous else idle_hi + (run_hi - idle_hi) * 0.3
    thr = max(thr, idle_hi * 1.5, idle_top * 1.1 if has_stop else 0.0, 0.3)
    if float(np.percentile(mr, 90)) <= thr:
        raise ValueError(
            "Ishlayotgan va to'xtagan holat signalini ajratib bo'lmadi — ROI ni uskunaning harakatlanuvchi "
            "qismiga toraytiring yoki oraliqlarni qayta belgilang"
        )
    pause = longest_run(tr, mr < thr * 0.7)
    out: dict[str, Any] = {
        "motion_threshold": round(thr, 2),
        "max_pause_sec": round(max(1.0, pause * 1.3 + 0.3), 1) if pause > 0.5 else None,
        "stop_level": round(idle_hi, 2),
        "run_level": round(run_hi, 2),
        "period_sec": None,
    }
    cyc = suggest_cycle(tr, mr, hr)
    if cyc:
        out.update(cyc)
    return out
