"""Nuqta kuzatuvi (keypoint) usuli: bitta nuqtani kuzatish va pozitsiyalar ketma-ketligi bo'yicha sikl (sof hisob).

Koordinatalar: tashqariga — kadrga nisbatan 0–1 (x, y). Masofalar esa "kadr balandligi" birligida hisoblanadi
(x × aspect, y), aks holda 16:9 kadrda gorizontal va vertikal masofa turlicha o'lchanardi.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

Pt = tuple[float, float]


def pdist(a: Pt, b: Pt, aspect: float) -> float:
    """Ikki nuqta orasidagi masofa (kadr balandligi ulushida)."""
    return float(np.hypot((a[0] - b[0]) * aspect, a[1] - b[1]))


def stroke_of(waypoints: list[Pt], aspect: float) -> float:
    """Yo'l uzunligi — pozitsiyalar orasidagi eng katta masofa."""
    best = 0.0
    for i, a in enumerate(waypoints):
        for b in waypoints[i + 1 :]:
            best = max(best, pdist(a, b, aspect))
    return best


# ---------------------------------------------------------------------------
# Kuzatuv
# ---------------------------------------------------------------------------


@dataclass
class TrackResult:
    x: float
    y: float
    conf: float
    ok: bool


class PointTracker:
    """Shablon bo'yicha nuqta kuzatuvi: tayanch kadrdan nuqta atrofidagi patch (drift yo'q) + moslashuvchi patch.

    - Qidiruv avval oxirgi pozitsiya atrofidagi oynada; ishonch past bo'lsa — butun qidiruv hududida (ROI yoki kadr).
    - `TM_CCOEFF_NORMED` (ZNCC): yorqinlik/kontrast o'zgarishiga chidamli.
    - Moslashuvchi patch — qism harakatda biroz burilsa/kattalashsa ham yo'qotmaslik uchun; faqat ishonch yuqori
      bo'lganda sekin yangilanadi, asosiy (tayanch) patch esa A pozitsiyada qayta "langar" bo'ladi.
    """

    TPL_PX = 32  # ishchi masshtabdagi shablon o'lchami
    LOCAL_OK = 0.6
    LOST = 0.45

    def __init__(
        self,
        ref_gray: np.ndarray,
        point: Pt,
        patch: float = 0.05,
        search_box: tuple[float, float, float, float] | None = None,
    ) -> None:
        self.ref_full = ref_gray
        self.point = point
        self.patch = patch
        self.search_box = search_box
        self.size: tuple[int, int] | None = None
        self.tpl: np.ndarray | None = None
        self.adapt: np.ndarray | None = None
        self.texture = 0.0
        self.last: tuple[float, float] | None = None  # ishchi masshtabdagi piksel (nuqta markazi)

    # ---- tayyorlash ----
    def _setup(self, w: int, h: int) -> None:
        self.size = (w, h)
        patch_px = max(8.0, self.patch * w)
        self.scale = min(1.0, self.TPL_PX / patch_px)
        self.sw, self.sh = max(1, round(w * self.scale)), max(1, round(h * self.scale))
        ref = self.ref_full
        if ref.shape[1] != w or ref.shape[0] != h:
            ref = cv2.resize(ref, (w, h), interpolation=cv2.INTER_AREA)
        g = self._prep(ref)
        t = max(8, round(patch_px * self.scale))
        cx, cy = self.point[0] * self.sw, self.point[1] * self.sh
        x1 = int(np.clip(round(cx - t / 2), 0, max(0, self.sw - t)))
        y1 = int(np.clip(round(cy - t / 2), 0, max(0, self.sh - t)))
        self.tpl = g[y1 : y1 + t, x1 : x1 + t].copy()
        self.off = (cx - x1, cy - y1)  # nuqtaning shablon ichidagi o'rni
        self.adapt = self.tpl.astype(np.float32)
        self.texture = float(self.tpl.std())
        self.last = (cx, cy)

    def _prep(self, gray: np.ndarray) -> np.ndarray:
        g = cv2.resize(gray, (self.sw, self.sh), interpolation=cv2.INTER_AREA) if self.scale < 1 else gray
        return cv2.GaussianBlur(g, (3, 3), 0)

    # ---- qidiruv ----
    def _match(self, g: np.ndarray, x1: int, y1: int, x2: int, y2: int) -> tuple[float, float, float]:
        """(x, y, ishonch) — shablon chap-yuqori burchagi, ishchi masshtabda."""
        assert self.tpl is not None and self.adapt is not None
        th, tw = self.tpl.shape
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(g.shape[1], x2), min(g.shape[0], y2)
        if x2 - x1 < tw or y2 - y1 < th:
            return 0.0, 0.0, 0.0
        win = g[y1:y2, x1:x2]
        best = None
        for tpl in (self.tpl, self.adapt.astype(np.uint8)):
            r = np.nan_to_num(cv2.matchTemplate(win, tpl, cv2.TM_CCOEFF_NORMED), nan=0.0, posinf=0.0, neginf=0.0)
            _, mv, _, ml = cv2.minMaxLoc(r)
            if best is None or mv > best[0]:
                best = (mv, ml, r)
        mv, (mx, my), r = best  # type: ignore[misc]
        fx, fy = float(mx), float(my)
        # subpiksel: cho'qqi atrofida parabola
        if 0 < mx < r.shape[1] - 1:
            a, b, c = r[my, mx - 1], r[my, mx], r[my, mx + 1]
            den = a - 2 * b + c
            if abs(den) > 1e-6:
                fx += float(np.clip(0.5 * (a - c) / den, -0.5, 0.5))
        if 0 < my < r.shape[0] - 1:
            a, b, c = r[my - 1, mx], r[my, mx], r[my + 1, mx]
            den = a - 2 * b + c
            if abs(den) > 1e-6:
                fy += float(np.clip(0.5 * (a - c) / den, -0.5, 0.5))
        return x1 + fx, y1 + fy, float(mv)

    def track(self, gray: np.ndarray) -> TrackResult:
        h, w = gray.shape[:2]
        if self.size != (w, h):
            self._setup(w, h)
        assert self.tpl is not None and self.last is not None and self.adapt is not None
        g = self._prep(gray)
        th, tw = self.tpl.shape
        ox, oy = self.off
        half = int(max(2.5 * tw, 0.12 * self.sw))
        lx, ly = self.last
        x, y, conf = self._match(
            g, int(lx - ox) - half, int(ly - oy) - half, int(lx - ox) + tw + half, int(ly - oy) + th + half
        )
        if conf < self.LOCAL_OK:
            if self.search_box:
                bx1, by1, bx2, by2 = self.search_box
                box = (
                    int(bx1 * self.sw) - tw,
                    int(by1 * self.sh) - th,
                    int(bx2 * self.sw) + tw,
                    int(by2 * self.sh) + th,
                )
            else:
                box = (0, 0, self.sw, self.sh)
            gx, gy, gc = self._match(g, *box)
            if gc > conf:
                x, y, conf = gx, gy, gc
        if conf < self.LOST:
            return TrackResult(lx / self.sw, ly / self.sh, conf, False)
        cx, cy = x + ox, y + oy
        self.last = (cx, cy)
        if conf > 0.8:
            ix, iy = round(x), round(y)
            if 0 <= ix <= g.shape[1] - tw and 0 <= iy <= g.shape[0] - th:
                cv2.accumulateWeighted(g[iy : iy + th, ix : ix + tw].astype(np.float32), self.adapt, 0.1)
        return TrackResult(cx / self.sw, cy / self.sh, conf, True)


# ---------------------------------------------------------------------------
# Sikl: pozitsiyalar ketma-ketligi
# ---------------------------------------------------------------------------


@dataclass
class WaypointCycleDetector:
    """Sikl = nuqta A dan chiqib, B, C, … pozitsiyalarga ketma-ket yetib, yana A ga qaytishi.

    - "Yetdi": pozitsiyagacha masofa ≤ radius = `tolerance_pct`% × yo'l uzunligi (`stroke_of`).
    - A dan "chiqdi": masofa > radius × `EXIT_K` (chegarada titrash sikl boshini qayta-qayta surmasligi uchun).
    - Ketma-ketlik tugamay A ga qaytsa — to'liqsiz harakat, sanalmaydi.
    - Boshlanishda nuqta A da bo'lmasa (sikl o'rtasi) — avval A ga kelishi kutiladi.
    """

    waypoints: list[Pt] = field(default_factory=list)
    tolerance_pct: float = 15.0
    aspect: float = 16 / 9
    EXIT_K = 1.3
    phase: str = "seek"  # seek — A kutilmoqda, home — A da, move — sikl ichida
    target: int = 1
    cycle_start: float | None = None
    _home_last: float | None = None
    incomplete: int = 0

    def configure(self, waypoints: list[Pt] | None, tolerance_pct: float, aspect: float) -> None:
        wp = [(float(x), float(y)) for x, y in (waypoints or [])]
        if wp != self.waypoints or aspect != self.aspect:
            self.reset()
        self.waypoints, self.tolerance_pct, self.aspect = wp, tolerance_pct, aspect

    @property
    def active(self) -> bool:
        return len(self.waypoints) >= 2 and self.stroke > 1e-4

    @property
    def stroke(self) -> float:
        return stroke_of(self.waypoints, self.aspect)

    @property
    def radius(self) -> float:
        return self.tolerance_pct / 100.0 * self.stroke

    def reset(self) -> None:
        self.phase, self.target, self.cycle_start, self._home_last = "seek", 1, None, None

    def update(self, p: Pt, ts: float) -> tuple[float, float] | None:
        """Sikl tugasa (boshlanish, tugash) qaytaradi."""
        if not self.active:
            return None
        r = self.radius
        a = self.waypoints[0]
        da = pdist(p, a, self.aspect)
        if self.phase == "seek":
            if da <= r:
                self.phase, self._home_last = "home", ts
            return None
        if self.phase == "home":
            if da <= r * self.EXIT_K:
                self._home_last = ts
                return None
            self.phase, self.target, self.cycle_start = "move", 1, self._home_last
        n = len(self.waypoints)
        # bir kadrda bir nechta pozitsiyadan o'tib ketgan bo'lishi mumkin (tez harakat) — ketma-ket tekshiriladi
        while self.target < n and pdist(p, self.waypoints[self.target], self.aspect) <= r:
            self.target += 1
        if self.target >= n and da <= r:
            start = self.cycle_start if self.cycle_start is not None else ts
            self.phase, self._home_last, self.target, self.cycle_start = "home", ts, 1, None
            return start, ts
        if self.target < n and da <= r:
            # oraliq pozitsiyalardan o'tmay A ga qaytdi
            self.incomplete += 1
            self.phase, self._home_last, self.target, self.cycle_start = "home", ts, 1, None
        return None

    @property
    def next_index(self) -> int | None:
        """Keyingi kutilayotgan pozitsiya (overlay uchun): 0 — A."""
        if self.phase == "move":
            return self.target if self.target < len(self.waypoints) else 0
        return 0 if self.phase == "seek" else 1 if len(self.waypoints) > 1 else None


# ---------------------------------------------------------------------------
# Etalon sikldan pozitsiyalarni chiqarish
# ---------------------------------------------------------------------------


def _rdp(pts: np.ndarray, eps: float) -> list[int]:
    """Douglas–Peucker (ochiq chiziq): saqlanadigan nuqtalar indekslari."""
    keep = {0, len(pts) - 1}
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        if j - i < 2:
            continue
        seg = pts[i + 1 : j]
        d = _line_dist(seg, pts[i], pts[j])
        k = int(np.argmax(d))
        if d[k] > eps:
            m = i + 1 + k
            keep.add(m)
            stack += [(i, m), (m, j)]
    return sorted(keep)


def _line_dist(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Nuqtalardan [a, b] kesmagacha masofa."""
    ab = b - a
    n = float(ab @ ab)
    if n < 1e-12:
        return np.hypot(*(p - a).T)
    k = np.clip((p - a) @ ab / n, 0.0, 1.0)
    return np.hypot(*(p - (a + k[:, None] * ab)).T)


def extract_waypoints(
    t: np.ndarray, x: np.ndarray, y: np.ndarray, aspect: float, t0: float, t1: float, max_points: int = 8
) -> dict[str, Any]:
    """Belgilangan etalon sikl trayektoriyasidan pozitsiyalar (A — oraliq boshidagi joy) va bardosh taklifi.

    Burilish nuqtalari silliqlangan trayektoriyada (Douglas–Peucker) topiladi, keyin xom nuqtalar ichida aniq
    burchakka suriladi (median filtr o'tkir burilishni "kesib" qo'ymasligi uchun).
    `x`, `y` da NaN — kuzatuv yo'qolgan kadrlar (tashlanadi). Ajratib bo'lmasa ValueError.
    """
    sel = (t >= t0) & (t <= t1) & np.isfinite(x) & np.isfinite(y)
    if int(sel.sum()) < 10:
        raise ValueError("Belgilangan oraliqda nuqta kuzatuvi yetarli emas — kamida bitta to'liq siklni belgilang")
    ts = t[sel]
    raw = np.stack([x[sel] * aspect, y[sel]], axis=1)  # kadr balandligi birligida
    # qisqa median filtr — bir kadrlik sakrashlar burilish nuqtasi bo'lib qolmasligi uchun
    pad = np.concatenate([raw[:1], raw[:1], raw, raw[-1:], raw[-1:]])
    pts = np.median(np.lib.stride_tricks.sliding_window_view(pad, 5, axis=0), axis=2)
    a = np.median(raw[:3], axis=0)
    far = float(np.max(np.hypot(*(pts - a).T)))
    if far < 0.01:
        raise ValueError("Belgilangan oraliqda nuqta deyarli siljimagan — harakatlanuvchi qismni tanlang")
    eps = 0.08 * far
    idx: list[int] = []
    for _ in range(8):
        idx = []
        last = a
        for i in _rdp(pts, eps)[1:]:
            # A ga yaqin va oldingisiga yaqin nuqtalar tashlanadi
            if np.hypot(*(pts[i] - a)) < 0.25 * far or np.hypot(*(pts[i] - last)) < 0.25 * far:
                continue
            idx.append(i)
            last = pts[i]
        if len(idx) + 1 <= max_points:
            break
        eps *= 1.5
    if not idx:
        idx = [int(np.argmax(np.hypot(*(pts - a).T)))]
    # xom nuqtalarda aniq burchak: qo'shni pozitsiyalar orasidagi chiziqdan eng uzoq nuqta (±3 kadr)
    anchors = [a] + [pts[i] for i in idx] + [a]
    out = [a]
    for n, i in enumerate(idx):
        lo, hi = max(0, i - 3), min(len(raw), i + 4)
        d = _line_dist(raw[lo:hi], out[-1], anchors[n + 2])
        out.append(raw[lo + int(np.argmax(d))])
    wps = [(round(float(q[0] / aspect), 4), round(float(q[1]), 4)) for q in out]
    stroke = stroke_of(wps, aspect)
    end_gap = float(np.hypot(*(pts[-1] - a))) / max(1e-6, stroke) * 100
    tol = 15.0
    warn = None
    if end_gap > 12:
        tol = min(50.0, end_gap * 1.3)
        warn = "Oraliq oxirida nuqta boshlang'ich joyiga to'liq qaytmagan — bardosh oshirildi, oraliqni tekshiring"
    return {
        "waypoints": wps,
        "tolerance_pct": round(tol, 1),
        "duration_sec": round(float(ts[-1] - ts[0]), 2),
        "stroke": round(stroke, 4),
        "warning": warn,
    }
