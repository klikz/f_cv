"""Uskuna ish vaqti vazifasi (camera-logic ichida): harakat signali, holat, sikllar. Snapshot saqlanmaydi.

Ikki usul (`EquipmentConfig.method`):
- `zone` — "Zona harakati": ROI ichidagi harakat foizi + tayanch kadrdan farq / cho'qqilar bo'yicha sikl;
- `keypoint` — "Nuqta kuzatuvi": tanlangan nuqta kuzatiladi, etalon pozitsiyalardan ketma-ket o'tsa — sikl,
  holat faqat sikllardan.

- Xom signal faqat Redis'da (oxirgi ~3 soat, `fcv:signal:<kamera>` stream) — UI grafigi va sozlash uchun;
- PostgreSQL ga: holat intervallari (smena chegarasida bo'linadi), sikl hodisalari, daqiqalik yig'indi.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

import cv2
import numpy as np
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core import keys
from app.models.equipment import CycleEvent, EquipmentInterval, EquipmentMinuteStat
from app.models.tasks import EquipmentConfig
from app.services.images import abs_path, roi_crop_box
from vision.logic.counting import SyncShifts
from vision.motion.keypoint import PointTracker, pdist
from vision.motion.signal import (
    Cycle,
    CycleEngine,
    EngineParams,
    KeypointEngine,
    MotionMeter,
    StateChange,
    home_difference,
    motion_contours,
    polygon_mask,
)

log = logging.getLogger(__name__)

SIGNAL_MAXLEN = 3 * 3600 * 10  # ~3 soat, 10 Hz
TRAIL_SEC = 3.0  # overlay: nuqta izi


def dt(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, UTC)


class EquipmentTask:
    task_type = "equipment"

    def __init__(self, logic, cfg: EquipmentConfig) -> None:
        self.logic = logic
        self.cam_id = logic.camera_id
        self.r = logic.r
        self.engine = logic.engine
        self.shifts = SyncShifts(self.engine)
        self.meter = MotionMeter()
        self.core: CycleEngine | KeypointEngine = CycleEngine()
        self.cfg = cfg
        self.smooth = 0.0
        self.home_diff = 0.0
        self.home_img: np.ndarray | None = None
        self.home_full: np.ndarray | None = None
        self.interval_id: int | None = None
        self.shift_key: tuple | None = None
        self.run_sec = 0.0
        self.stop_sec = 0.0
        self.cycles = 0
        self.micro = 0
        self.last_cycle: float | None = None
        self.cycle_durs: list[float] = []
        self.minute: int | None = None
        self.min_acc = [0.0, 0, 0.0]  # harakat yig'indisi, kadrlar, ish soniyalari
        self.contours: list = []
        self.box = (0, 0, 1, 1)
        self.scale = 1.0
        self.masks: tuple | None = None
        self.mask_key: tuple | None = None
        self.idle_candidate_at = 0.0
        self.low_since: float | None = None
        # nuqta kuzatuvi
        self.tracker: PointTracker | None = None
        self.tracker_key: tuple | None = None
        self.track_ok = False
        self.trail: list[tuple[float, float, float]] = []
        self.aspect: float | None = None
        self.reload(cfg)
        self._recover()

    # ---------- konfiguratsiya / tiklanish ----------
    @property
    def keypoint(self) -> bool:
        return getattr(self.cfg, "method", "zone") == "keypoint"

    def reload(self, cfg: EquipmentConfig) -> None:
        self.cfg = cfg
        params = EngineParams.of(cfg)
        want = KeypointEngine if self.keypoint else CycleEngine
        if not isinstance(self.core, want):
            # usul almashdi: yangi dvigatel (etalon sikl tarixi saqlanadi), holat noldan
            core = KeypointEngine(params, self.aspect or 16 / 9) if self.keypoint else CycleEngine(params)
            for d in self.cycle_durs[:10]:
                core.ref.add(d)
            self.core = core
        self.core.configure(params)
        self.tracker_key = None
        self.mask_key = None
        self.home_img = None
        self.home_full = None
        if cfg.home_reference:
            self.home_full = cv2.imread(str(abs_path(cfg.home_reference)), cv2.IMREAD_GRAYSCALE)

    def _recover(self) -> None:
        """Ochiq qolgan intervalni yopish (oxirgi signal vaqtida) va joriy smena ko'rsatkichlarini bazadan tiklash."""
        last = self.r.xrevrange(keys.motion_signal(self.cam_id), count=1)
        last_ts = float(last[0][1]["t"]) if last else None
        with Session(self.engine) as s:
            opened = (
                s.execute(
                    select(EquipmentInterval).where(
                        EquipmentInterval.camera_id == self.cam_id, EquipmentInterval.end_ts.is_(None)
                    )
                )
                .scalars()
                .all()
            )
            for iv in opened:
                end = dt(last_ts) if last_ts and last_ts > iv.start_ts.timestamp() else datetime.now(UTC)
                iv.end_ts = end
            s.commit()
        self._load_shift_totals()

    def _load_shift_totals(self) -> None:
        m = self.shifts.match(datetime.now(UTC))
        self.shift_key = (m.shift_id, m.shift_date) if m else None
        self.run_sec = self.stop_sec = 0.0
        self.cycles = self.micro = 0
        self.cycle_durs = []
        if not m:
            return
        with Session(self.engine) as s:
            ivs = (
                s.execute(
                    select(EquipmentInterval).where(
                        EquipmentInterval.camera_id == self.cam_id,
                        EquipmentInterval.shift_id == m.shift_id,
                        EquipmentInterval.shift_date == m.shift_date,
                    )
                )
                .scalars()
                .all()
            )
            for iv in ivs:
                end = iv.end_ts or datetime.now(UTC)
                d = (end - iv.start_ts).total_seconds()
                if iv.state == "running":
                    self.run_sec += d
                elif iv.state == "stopped":
                    self.stop_sec += d
            cyc = s.execute(
                select(CycleEvent.duration, CycleEvent.is_micro_stop)
                .where(
                    CycleEvent.camera_id == self.cam_id,
                    CycleEvent.shift_id == m.shift_id,
                    CycleEvent.shift_date == m.shift_date,
                )
                .order_by(CycleEvent.end_ts)
            ).all()
        self.cycles = len(cyc)
        self.micro = sum(1 for _, ms in cyc if ms)
        self.cycle_durs = [d for d, _ in cyc][-200:]
        if self.cycle_durs:
            self.last_cycle = self.cycle_durs[-1]
            for d in self.cycle_durs[:10]:
                self.core.ref.add(d)
            self.core.configure(self.core.p)

    # ---------- intervallar ----------
    def _open_interval(self, state: str, start: float) -> None:
        m = self.shifts.match(dt(start))
        with Session(self.engine) as s:
            if self.interval_id:
                s.execute(
                    update(EquipmentInterval).where(EquipmentInterval.id == self.interval_id).values(end_ts=dt(start))
                )
            iv = EquipmentInterval(
                camera_id=self.cam_id,
                state=state,
                start_ts=dt(start),
                shift_id=m.shift_id if m else None,
                shift_date=m.shift_date if m else None,
            )
            s.add(iv)
            s.commit()
            self.interval_id = iv.id

    def _emit_state(self, state: str, since: float) -> None:
        payload = json.dumps(
            {"kind": "equipment_state", "ts": time.time(), "camera_id": self.cam_id, "state": state, "since": since},
            ensure_ascii=False,
        )
        with self.r.pipeline(transaction=False) as p:
            p.publish(keys.CH_EVENTS, payload)
            p.xadd(keys.STREAM_EVENTS, {"data": payload}, maxlen=100_000, approximate=True)
            p.execute()

    # ---------- kadr ----------
    def _prepare_masks(self, w: int, h: int) -> None:
        key = (
            w,
            h,
            json.dumps(self.cfg.roi_polygon),
            json.dumps(self.cfg.control_zone),
            json.dumps(self.cfg.exclude_zones),
        )
        if key == self.mask_key:
            return
        polys = [self.cfg.roi_polygon] + ([self.cfg.control_zone] if self.cfg.control_zone else [])
        allpts = [p for poly in polys for p in poly]
        self.box = roi_crop_box(allpts, w, h, margin=0.02, min_size=16)
        bw = self.box[2] - self.box[0]
        self.scale = min(1.0, 160.0 / max(1, bw))
        sh = (max(1, int((self.box[3] - self.box[1]) * self.scale)), max(1, int(bw * self.scale)))
        px = lambda poly: [(x * w, y * h) for x, y in poly]  # noqa: E731
        roi_m = polygon_mask(sh, px(self.cfg.roi_polygon), self.box, self.scale)
        for z in self.cfg.exclude_zones or []:
            zm = polygon_mask(sh, px(z), self.box, self.scale)
            if roi_m is not None and zm is not None:
                roi_m = cv2.bitwise_and(roi_m, cv2.bitwise_not(zm))
        ctrl = polygon_mask(sh, px(self.cfg.control_zone), self.box, self.scale) if self.cfg.control_zone else None
        self.masks = (roi_m, ctrl, sh)
        self.mask_key = key
        self.meter.reset()
        # tayanch kadr — xuddi shu ROI kesimi va o'lchamda
        self.home_img = None
        if self.home_full is not None:
            fh, fw = self.home_full.shape[:2]
            sx, sy = fw / w, fh / h
            bx1, by1, bx2, by2 = (
                int(self.box[0] * sx),
                int(self.box[1] * sy),
                int(self.box[2] * sx),
                int(self.box[3] * sy),
            )
            self.home_img = cv2.resize(self.home_full[by1:by2, bx1:bx2], (sh[1], sh[0]), interpolation=cv2.INTER_AREA)

    def process(self, seq: int, ts: float, frame: np.ndarray) -> None:
        if self.keypoint:
            self._process_keypoint(ts, frame)
        else:
            self._process_zone(ts, frame)

    def _apply(self, ts: float, prev_state: str, events: list) -> None:
        """Dvigatel hodisalari → vaqt hisobi, intervallar, sikllar (ikkala usul uchun umumiy)."""
        # vaqt hisobi (holat orqaga sanab almashsa — tuzatish bilan; bazadagi intervallar bilan mos)
        self.run_sec += self.core.d_run
        self.stop_sec += self.core.d_stop
        self._minute_acc(ts, self.smooth, self.core.d_run)
        for e in events:
            if isinstance(e, StateChange):
                self._open_interval(e.state, e.since)
                if prev_state != "unknown" or e.state == "running":
                    self._emit_state(e.state, e.since)
                prev_state = e.state
            elif isinstance(e, Cycle):
                self._record_cycle(e)

    def _process_zone(self, ts: float, frame: np.ndarray) -> None:
        core = self.core
        assert isinstance(core, CycleEngine)
        h, w = frame.shape[:2]
        self._prepare_masks(w, h)
        roi_m, ctrl, sh = self.masks  # type: ignore[misc]
        x1, y1, x2, y2 = self.box
        g = cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
        g = cv2.resize(g, (sh[1], sh[0]), interpolation=cv2.INTER_AREA)
        pct, cpct = self.meter.measure(g, roi_m, ctrl)
        corrected = max(0.0, pct - cpct)  # nazorat zonasi: kamera titrashi ayiriladi
        self.smooth = 0.6 * self.smooth + 0.4 * corrected
        # tayanch holatdan farq (yorug'likka chidamli)
        if self.home_img is not None:
            ref = self.home_img
            self.home_diff = home_difference(g, ref, roi_m)
            # sekin yorug'lik o'zgarishiga moslashish: tayanchda va tinch paytda sekin yangilash
            if core.home.at_home and self.smooth < self.cfg.motion_threshold * 0.5:
                self.home_img = cv2.addWeighted(ref, 0.995, g, 0.005, 0)
        prev_state = core.sm.state
        events = core.step(ts, self.smooth, self.home_diff, self.home_img is not None)
        self._apply(ts, prev_state, events)
        # tinch holat kadri (tayanch taklifi uchun)
        if self.smooth < self.cfg.motion_threshold * 0.3:
            self.low_since = self.low_since or ts
            if ts - self.low_since > 1.0 and ts - self.idle_candidate_at > 30:
                self.idle_candidate_at = ts
                self._save_candidate(frame)
        else:
            self.low_since = None
        self.contours = motion_contours(self.meter.last_mask, self.box, self.scale, (w, h))
        self.r.xadd(
            keys.motion_signal(self.cam_id),
            {"t": f"{ts:.2f}", "m": f"{self.smooth:.2f}", "h": f"{self.home_diff:.2f}", "s": core.sm.state[0]},
            maxlen=SIGNAL_MAXLEN,
            approximate=True,
        )

    # ---------- nuqta kuzatuvi ----------
    def _prepare_tracker(self, w: int, h: int) -> None:
        cfg = self.cfg
        key = (w, h, cfg.home_reference, json.dumps(cfg.kp_point), cfg.kp_patch, json.dumps(cfg.roi_polygon))
        if key == self.tracker_key:
            return
        self.tracker_key = key
        self.tracker, self.trail, self.track_ok = None, [], False
        self.aspect = aspect = w / max(1, h)
        self.r.set(keys.motion_meta(self.cam_id), json.dumps({"aspect": round(aspect, 5)}))
        if isinstance(self.core, KeypointEngine):
            self.core.set_aspect(aspect)
        if self.home_full is None or not cfg.kp_point:
            return
        box = None
        if cfg.roi_polygon:
            xs, ys = [p[0] for p in cfg.roi_polygon], [p[1] for p in cfg.roi_polygon]
            box = (min(xs), min(ys), max(xs), max(ys))
        self.tracker = PointTracker(
            self.home_full, (float(cfg.kp_point[0]), float(cfg.kp_point[1])), float(cfg.kp_patch or 0.05), box
        )

    def _process_keypoint(self, ts: float, frame: np.ndarray) -> None:
        core = self.core
        assert isinstance(core, KeypointEngine)
        h, w = frame.shape[:2]
        self._prepare_tracker(w, h)
        pos: tuple[float, float] | None = None
        conf = 0.0
        if self.tracker is not None:
            res = self.tracker.track(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
            self.track_ok, conf = res.ok, res.conf
            if res.ok:
                pos = (res.x, res.y)
        else:
            self.track_ok = False
        # grafik signali: A dan masofa — yo'l uzunligining %i (etalon bo'lsa), aks holda kadr balandligining %i
        if pos is not None:
            det = core.det
            if det.active:
                self.smooth = pdist(pos, det.waypoints[0], core.aspect) / det.stroke * 100.0
            elif self.cfg.kp_point:
                kp = (float(self.cfg.kp_point[0]), float(self.cfg.kp_point[1]))
                self.smooth = pdist(pos, kp, core.aspect) * 100.0
            self.trail.append((ts, pos[0], pos[1]))
        while self.trail and ts - self.trail[0][0] > TRAIL_SEC:
            self.trail.pop(0)
        prev_state = core.sm.state
        events = core.step(ts, pos)
        self._apply(ts, prev_state, events)
        fields = {"t": f"{ts:.2f}", "m": f"{self.smooth:.2f}", "s": core.sm.state[0], "c": f"{conf:.2f}"}
        if pos is not None:
            fields["x"], fields["y"] = f"{pos[0]:.5f}", f"{pos[1]:.5f}"
        self.r.xadd(keys.motion_signal(self.cam_id), fields, maxlen=SIGNAL_MAXLEN, approximate=True)

    def _save_candidate(self, frame: np.ndarray) -> None:
        from app.core.files import atomic_write_bytes
        from app.services.images import task_dir

        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if ok:
            atomic_write_bytes(
                task_dir(self.logic.images_root, self.cam_id, "equipment") / "home_candidate.jpg", buf.tobytes()
            )

    def _record_cycle(self, c: Cycle) -> None:
        start, end, dur, ref, micro = c.start, c.end, c.duration, c.reference, c.micro
        self.cycles += 1
        self.micro += int(micro)
        self.last_cycle = dur
        self.cycle_durs.append(dur)
        self.cycle_durs = self.cycle_durs[-200:]
        m = self.shifts.match(dt(end))
        with Session(self.engine) as s:
            s.add(
                CycleEvent(
                    camera_id=self.cam_id,
                    start_ts=dt(start),
                    end_ts=dt(end),
                    duration=round(dur, 3),
                    deviation=round(dur - ref, 3) if ref else None,
                    is_micro_stop=micro,
                    shift_id=m.shift_id if m else None,
                    shift_date=m.shift_date if m else None,
                )
            )
            s.commit()

    def _minute_acc(self, ts: float, motion: float, run_dt: float) -> None:
        minute = int(ts // 60)
        if self.minute is None:
            self.minute = minute
        if minute != self.minute:
            s_, n, run = self.min_acc
            if n:
                with Session(self.engine) as s:
                    s.merge(
                        EquipmentMinuteStat(
                            camera_id=self.cam_id,
                            minute=dt(self.minute * 60),
                            avg_motion=round(s_ / n, 3),
                            run_seconds=round(min(60.0, max(0.0, run)), 2),
                        )
                    )
                    s.commit()
            self.minute = minute
            self.min_acc = [0.0, 0, 0.0]
        self.min_acc[0] += motion
        self.min_acc[1] += 1
        self.min_acc[2] += run_dt

    def tick(self, now: float) -> None:
        m = self.shifts.match(dt(now))
        key = (m.shift_id, m.shift_date) if m else None
        if key != self.shift_key:
            # smena almashdi: ochiq intervalni chegarada bo'lish, hisoblagichlar noldan
            if self.interval_id and self.core.sm.state in ("running", "stopped"):
                self._open_interval(self.core.sm.state, now)
            self._load_shift_totals()

    def on_stream_lost(self) -> None:
        now = time.time()
        if self.core.stream_lost(now):
            self._open_interval("unknown", now)
            self.meter.reset()

    def overlay(self) -> dict[str, Any]:
        if isinstance(self.core, KeypointEngine):
            det = self.core.det
            return {
                "roi": self.cfg.roi_polygon,
                "control_zone": None,
                "exclude_zones": [],
                "state": self.core.sm.state,
                "motion": [],
                "motion_pct": round(self.smooth, 2),
                "keypoint": {
                    "point": [round(self.trail[-1][1], 4), round(self.trail[-1][2], 4)]
                    if self.track_ok and self.trail
                    else None,
                    "trail": [[round(x, 4), round(y, 4)] for _, x, y in self.trail[::2]],
                    "waypoints": [list(p) for p in det.waypoints],
                    "radius": round(det.radius, 4) if det.active else None,  # kadr balandligi ulushida
                    "next": det.next_index if det.active else None,
                    "lost": not self.track_ok,
                },
            }
        return {
            "roi": self.cfg.roi_polygon,
            "control_zone": self.cfg.control_zone,
            "exclude_zones": self.cfg.exclude_zones or [],
            "state": self.core.sm.state,
            "motion": self.contours,
            "motion_pct": round(self.smooth, 2),
        }

    def live(self) -> dict[str, Any]:
        total = self.run_sec + self.stop_sec
        avg = float(np.mean(self.cycle_durs[-50:])) if self.cycle_durs else None
        return {
            "state": self.core.sm.state,
            "state_since": self.core.sm.since or None,
            "run_seconds": round(self.run_sec, 1),
            "stop_seconds": round(self.stop_sec, 1),
            "cycles": self.cycles,
            "last_cycle_sec": round(self.last_cycle, 2) if self.last_cycle else None,
            "avg_cycle_sec": round(avg, 2) if avg else None,
            "reference_cycle_sec": round(ref, 2) if (ref := self.core.ref.value) else None,
            "utilization_pct": round(self.run_sec / total * 100, 1) if total > 0 else None,
            "motion_pct": round(self.smooth, 2),
            "home_diff": round(self.home_diff, 2),
            "micro_stops": self.micro,
            "has_home": self.home_img is not None or (self.keypoint and self.home_full is not None),
            "method": "keypoint" if self.keypoint else "zone",
            "tracking": ("ok" if self.track_ok else "lost") if self.keypoint else None,
        }

    def close(self) -> None:
        if self.interval_id:
            with Session(self.engine) as s:
                s.execute(
                    update(EquipmentInterval)
                    .where(EquipmentInterval.id == self.interval_id)
                    .values(end_ts=datetime.now(UTC))
                )
                s.commit()
