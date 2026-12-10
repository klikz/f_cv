"""Uskuna ish vaqti vazifasi (camera-logic ichida): harakat signali, holat, sikllar. Snapshot saqlanmaydi.

Uch usul (`EquipmentConfig.method`):
- `zone` — "Zona harakati": ROI ichidagi harakat foizi + tayanch kadrdan farq / cho'qqilar bo'yicha sikl;
- `keypoint` — "Nuqta kuzatuvi": tanlangan nuqta kuzatiladi, etalon pozitsiyalardan ketma-ket o'tsa — sikl,
  holat faqat sikllardan;
- `v2` — "V2": cv_grok runtime mantig'i (`runtime_v2`): harakat impulslari / o'rgatilgan sikl shabloni, lampa,
  nazorat zonasi, odam vetosi, idle_timeout bilan orqaga sanaladigan to'xtash. 5 kadr/s.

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
from vision.motion.person import PersonProbe
from vision.motion.runtime_v2 import SAMPLE_FPS, V2Engine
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
V2_TEACH_CHECK_SEC = 1.0
V2_TEACH_MAX_SAMPLES = 4500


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
        self.core: CycleEngine | KeypointEngine | V2Engine = CycleEngine()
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
        # V2
        self.v2_last = 0.0
        self.person: PersonProbe | None = None
        self.teach_sid: int | None = None
        self.teach_checked = 0.0
        self.teach_count = 0
        self.reload(cfg)
        self._recover()

    # ---------- konfiguratsiya / tiklanish ----------
    @property
    def keypoint(self) -> bool:
        return getattr(self.cfg, "method", "zone") == "keypoint"

    @property
    def v2(self) -> bool:
        return getattr(self.cfg, "method", "zone") == "v2"

    def reload(self, cfg: EquipmentConfig) -> None:
        self.cfg = cfg
        params = EngineParams.of(cfg)
        want = KeypointEngine if self.keypoint else V2Engine if self.v2 else CycleEngine
        if not isinstance(self.core, want):
            # usul almashdi: yangi dvigatel (etalon sikl tarixi saqlanadi), holat noldan
            if self.keypoint:
                core = KeypointEngine(params, self.aspect or 16 / 9)
            elif self.v2:
                core = V2Engine(params)
            else:
                core = CycleEngine(params)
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
        if self.v2:
            self._process_v2(seq, ts, frame)
        elif self.keypoint:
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

    # ---------- V2 ----------
    def _process_v2(self, seq: int, ts: float, frame: np.ndarray) -> None:
        core = self.core
        assert isinstance(core, V2Engine)
        if ts - self.v2_last < 1.0 / SAMPLE_FPS - 0.02:
            return  # cv_grok kabi 5 kadr/s
        self.v2_last = ts
        h, w = frame.shape[:2]
        people = None
        if core.config.get("person_veto"):
            if self.person is None:
                self.person = PersonProbe(self.r, self.cam_id)
            self.person.ctx = (seq, self.logic.analysis_kind, w, h)
            # kech kelgan javob ham darhol hisobga olinadi
            if self.person.poll() and core.motion_zone is not None and self.person.covers(core.motion_zone):
                core.person_until = max(core.person_until, ts + core.person_interval * 1.5)
            people = self.person if self.person.available else None
        prev_state = core.sm.state
        events = core.step(ts, frame, people)
        f = core.features
        self.smooth = float(f[0]) * 100.0 if f is not None else 0.0
        self._apply(ts, prev_state, events)
        mz = core.motion
        if mz is not None and mz.last_changed is not None:
            self.contours = motion_contours(
                mz.last_changed.astype(np.uint8) * 255, mz.zone.box, mz.zone.scale, (w, h)
            )
        else:
            self.contours = []
        fields = {
            "t": f"{ts:.2f}",
            "m": f"{self.smooth:.2f}",
            "s": core.sm.state[0],
            "v": "2",
            "p": "1" if core.live.get("person_in_zone") else "0",
        }
        if f is not None:
            fields["f"] = ",".join(f"{x:.4f}" for x in f)
        if core.light is not None:
            fields["l"] = f"{core.light:.4f}"
        if core.reference_value is not None:
            fields["r"] = f"{core.reference_value:.4f}"
        self.r.xadd(keys.motion_signal(self.cam_id), fields, maxlen=SIGNAL_MAXLEN, approximate=True)
        self._teach_record(ts, f)

    def _teach_record(self, ts: float, f: np.ndarray | None) -> None:
        """O'rgatish sessiyasi ochiq bo'lsa — xususiyatlar Redis ro'yxatiga (API `finish` da o'qiydi)."""
        if ts - self.teach_checked >= V2_TEACH_CHECK_SEC:
            self.teach_checked = ts
            raw = self.r.get(keys.v2_teach_flag(self.cam_id))
            sid = int(raw) if raw else None
            if sid != self.teach_sid:
                self.teach_sid = sid
                self.teach_count = self.r.llen(keys.v2_teach_samples(self.cam_id, sid)) if sid else 0
        if self.teach_sid is None or f is None or self.teach_count >= V2_TEACH_MAX_SAMPLES:
            return
        key = keys.v2_teach_samples(self.cam_id, self.teach_sid)
        with self.r.pipeline(transaction=False) as p:
            p.rpush(key, json.dumps({"t": round(ts, 3), "f": [round(float(x), 5) for x in f]}))
            p.expire(key, 3 * 3600)
            p.execute()
        self.teach_count += 1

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
            since = now
            if isinstance(self.core, V2Engine) and self.core.lost_since:
                since = self.core.lost_since  # hisob oxirgi kadrda to'xtagan
            self._open_interval("unknown", since)
            self.meter.reset()

    def overlay(self) -> dict[str, Any]:
        if isinstance(self.core, V2Engine):
            v2 = self.cfg.v2 or {}
            return {
                "roi": self.cfg.roi_polygon,
                "control_zone": None,
                "exclude_zones": [],
                "state": self.core.sm.state,
                "motion": self.contours,
                "motion_pct": round(self.smooth, 2),
                "v2": {
                    "light_roi": v2.get("light_roi"),
                    "reference_roi": v2.get("reference_roi"),
                    "lamp_on": self.core.live.get("lamp_on"),
                    "person_in_zone": self.core.live.get("person_in_zone"),
                    "reason": self.core.live.get("reason"),
                },
            }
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
            "method": "keypoint" if self.keypoint else "v2" if self.v2 else "zone",
            "tracking": ("ok" if self.track_ok else "lost") if self.keypoint else None,
            "v2": self._v2_live() if isinstance(self.core, V2Engine) else None,
        }

    def _v2_live(self) -> dict[str, Any]:
        core = self.core
        assert isinstance(core, V2Engine)
        out = dict(core.live)
        out["error"] = core.error
        out["teaching"] = self.teach_sid is not None
        if core.config.get("person_veto"):
            probe = self.person
            out["person_model"] = bool(probe and probe.available)
            out["person_error"] = probe.error if probe else None
        return out

    def close(self) -> None:
        if self.interval_id:
            with Session(self.engine) as s:
                s.execute(
                    update(EquipmentInterval)
                    .where(EquipmentInterval.id == self.interval_id)
                    .values(end_ts=datetime.now(UTC))
                )
                s.commit()
