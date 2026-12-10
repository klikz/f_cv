"""Uskuna: jonli signal, tayanch kadr, avto-aniqlash, nuqta kuzatuvi etaloni, intervallar/sikllar."""

import json
import time
from datetime import UTC, datetime

import cv2
import numpy as np
from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import RedisDep, SessionDep, not_found
from app.core import keys
from app.core.files import atomic_write_bytes
from app.models.cameras import Camera
from app.models.equipment import CycleEvent, EquipmentInterval
from app.models.tasks import EquipmentConfig
from app.schemas.tasks import EquipmentParamsIO
from app.services import bus
from app.services.images import abs_path, images_root, task_dir, to_stored
from app.services.snapshot import grab_live_frame
from vision.motion.keypoint import extract_waypoints
from vision.motion.runtime_v2 import replay_v2
from vision.motion.signal import EngineParams, calibrate, replay, suggest_cycle

router = APIRouter(prefix="/cameras/{camera_id}/equipment", tags=["equipment"])


def _is_kp(f: dict) -> bool:
    """Signal yozuvi qaysi usulniki: nuqta kuzatuvi yozuvida doim ishonch (`c`) bor."""
    return "c" in f


def _is_v2(f: dict) -> bool:
    """V2 yozuvida doim `v` bor."""
    return "v" in f


def _rec_method(f: dict) -> str:
    return "keypoint" if _is_kp(f) else "v2" if _is_v2(f) else "zone"


async def _method(session, camera_id: int) -> str:
    cfg = await session.get(EquipmentConfig, camera_id)
    return cfg.method if cfg is not None else "zone"


def _need_method(method: str, want: str) -> None:
    """Faqat bitta usul faol: boshqa usulning amali rad etiladi (uning signali ham hisobga olinmaydi)."""
    if method != want:
        name = {"zone": "Zona harakati", "keypoint": "Nuqta kuzatuvi", "v2": "V2"}[want]
        raise HTTPException(409, f'Bu amal faqat "{name}" usuli yoqilgan (saqlangan) bo\'lsa ishlaydi')


@router.get("/signal")
async def signal(
    camera_id: int,
    redis: RedisDep,
    session: SessionDep,
    seconds: int = Query(300, ge=10, le=10800),
    max_points: int = 1500,
) -> dict:
    """Jonli signal (Redis'dan) — faqat faol (saqlangan) usul yozuvlari.

    Nuqta: t, harakat %, tayanchdan farq %, holat, [x, y] — nuqta kuzatuvida (yo'qolsa null). Nuqta kuzatuvida
    "harakat %" — A dan masofa (etalon bo'lsa yo'l uzunligining %i). V2 da: t, harakat %, 0, holat, lampa bali,
    nazorat zonasi bali (0–1 yoki null), odam (0/1).
    """
    method = await _method(session, camera_id)
    kp = method == "keypoint"
    v2 = method == "v2"
    since = int((time.time() - seconds) * 1000)
    rows = [
        (i, f)
        for i, f in await redis.xrange(keys.motion_signal(camera_id), min=f"{since}-0", max="+")
        if _rec_method(f) == method
    ]
    step = max(1, len(rows) // max_points)
    pts = []
    for _, f in rows[::step]:
        p = [float(f["t"]), float(f["m"]), float(f.get("h", 0)), f.get("s", "u")]
        if kp:
            p += [float(f["x"]), float(f["y"])] if "x" in f else [None, None]
        elif v2:
            p += [
                float(f["l"]) if "l" in f else None,
                float(f["r"]) if "r" in f else None,
                1 if f.get("p") == "1" else 0,
            ]
        pts.append(p)
    return {"points": pts}


@router.get("/cycles")
async def recent_cycles(camera_id: int, session: SessionDep, seconds: int = 300) -> list[dict]:
    since = datetime.fromtimestamp(time.time() - seconds, UTC)
    rows = (
        await session.execute(
            select(CycleEvent)
            .where(CycleEvent.camera_id == camera_id, CycleEvent.end_ts >= since)
            .order_by(CycleEvent.end_ts)
        )
    ).scalars()
    return [
        {"start": c.start_ts.timestamp(), "end": c.end_ts.timestamp(), "duration": c.duration, "micro": c.is_micro_stop}
        for c in rows
    ]


async def _cfg(session, camera_id: int) -> EquipmentConfig:
    cam = await session.get(Camera, camera_id)
    if cam is None:
        raise not_found("Kamera topilmadi")
    cfg = await session.get(EquipmentConfig, camera_id)
    if cfg is None:
        cfg = EquipmentConfig(camera_id=camera_id, stream=cam.analysis_stream)
        session.add(cfg)
        await session.flush()
    return cfg


@router.post("/home")
async def capture_home(camera_id: int, session: SessionDep, redis: RedisDep, from_candidate: bool = False) -> dict:
    """Tayanch ("uy") kadrni olish: joriy kadr (tugma) yoki avtomatik taklif (eng so'nggi tinch holat)."""
    cfg = await _cfg(session, camera_id)
    cam = await session.get(Camera, camera_id)
    folder = task_dir(await images_root(session), camera_id, "equipment")
    if from_candidate:
        cand = folder / "home_candidate.jpg"
        if not cand.exists():
            raise HTTPException(404, "Tinch holat kadri hali yo'q — uskuna to'xtagan paytni kuting")
        img = cv2.imread(str(cand))
    else:
        kind = "sub" if cam and cam.analysis_stream == "sub" and cam.sub_rtsp_url else "main"
        res = await grab_live_frame(redis, camera_id, kind)
        if res is None:
            raise HTTPException(503, "Kameradan kadr olib bo'lmadi")
        img = res[0]
    if img is None:
        raise HTTPException(500, "Kadr o'qilmadi")
    path = folder / f"home_{int(time.time())}.png"
    ok, buf = cv2.imencode(".png", img)
    atomic_write_bytes(path, buf.tobytes())
    rel = to_stored(path)
    cfg.home_reference = rel
    await session.commit()
    await bus.task_changed(redis, camera_id, "equipment")
    return {"home_reference": rel}


@router.get("/home.jpg")
async def home_image(camera_id: int, session: SessionDep, candidate: bool = False):
    if candidate:
        p = task_dir(await images_root(session), camera_id, "equipment") / "home_candidate.jpg"
        if not p.exists():
            raise not_found("Taklif yo'q")
        return FileResponse(p, headers={"Cache-Control": "no-cache"})
    cfg = await session.get(EquipmentConfig, camera_id)
    if cfg is None or not cfg.home_reference:
        raise not_found("Tayanch kadr olinmagan")
    img = cv2.imread(str(abs_path(cfg.home_reference)))
    if img is None:
        raise not_found("Tayanch kadr fayli topilmadi")
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return Response(buf.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "no-cache"})


async def _signal_arrays(redis, camera_id: int, t0: float, t1: float | None = None):
    """Redis'dagi zona harakati signali: (t, harakat %, tayanchdan farq %, holat) massivlari."""
    rows = await redis.xrange(
        keys.motion_signal(camera_id), min=f"{int(t0 * 1000)}-0", max=f"{int(t1 * 1000) + 1}" if t1 else "+"
    )
    rows = [(i, f) for i, f in rows if _rec_method(f) == "zone"]
    t = np.array([float(f["t"]) for _, f in rows])
    m = np.array([float(f["m"]) for _, f in rows])
    hd = np.array([float(f.get("h", 0)) for _, f in rows])
    st = np.array([f.get("s", "u") for _, f in rows])
    return t, m, hd, st


async def _track_arrays(redis, camera_id: int, t0: float, t1: float | None = None):
    """Nuqta kuzatuvi trayektoriyasi: (t, x, y) massivlari (yo'qolgan kadrlarda NaN) va kadr nisbati."""
    rows = await redis.xrange(
        keys.motion_signal(camera_id), min=f"{int(t0 * 1000)}-0", max=f"{int(t1 * 1000) + 1}" if t1 else "+"
    )
    rows = [f for _, f in rows if _is_kp(f)]
    t = np.array([float(f["t"]) for f in rows])
    x = np.array([float(f["x"]) if "x" in f else np.nan for f in rows])
    y = np.array([float(f["y"]) if "y" in f else np.nan for f in rows])
    meta = await redis.get(keys.motion_meta(camera_id))
    aspect = float(json.loads(meta).get("aspect", 16 / 9)) if meta else 16 / 9
    return t, x, y, aspect


@router.post("/autodetect")
async def autodetect(
    camera_id: int,
    redis: RedisDep,
    session: SessionDep,
    seconds: int = 180,
    start: float | None = None,
    end: float | None = None,
) -> dict:
    """Avto-aniqlash (zona harakati): avtokorrelyatsiya bilan davr, cho'qqilar soni K va chegaralar taklifi.

    Oraliq berilmasa — oxirgi `seconds`; imkon bo'lsa faqat "ishlayapti" holatidagi nuqtalar olinadi.
    """
    _need_method(await _method(session, camera_id), "zone")
    t0 = start if start is not None else time.time() - seconds
    t, m, hd, st = await _signal_arrays(redis, camera_id, t0, end)
    if len(t) < 100:
        raise HTTPException(422, "Signal yetarli emas — uskuna ishlayotgan paytda 1–3 daqiqa kuting")
    idle = float(np.percentile(m, 10))
    running = st == "r"
    if start is None and running.sum() >= 100:
        t, m, hd = t[running], m[running], hd[running]
    sg = suggest_cycle(t, m, hd)
    if sg is None:
        raise HTTPException(422, "Takrorlanuvchi harakat topilmadi")
    active = m > np.percentile(m, 20) + 0.5
    hi = float(np.percentile(m[active], 75)) if active.any() else float(m.max())
    sg["motion_threshold"] = round(max(0.3, idle + (hi - idle) * 0.25), 1)
    return sg


class CalibrateIn(BaseModel):
    run: tuple[float, float]
    stop: tuple[float, float] | None = None


@router.post("/calibrate")
async def calibrate_ranges(camera_id: int, data: CalibrateIn, redis: RedisDep, session: SessionDep) -> dict:
    """Grafikda belgilangan "ishlayapti" / "to'xtagan" oraliqlaridan chegara, pauza bardoshi va sikl taklifi."""
    _need_method(await _method(session, camera_id), "zone")
    ranges = [data.run] + ([data.stop] if data.stop else [])
    for a, b in ranges:
        if b <= a:
            raise HTTPException(422, "Oraliq noto'g'ri")
    t, m, hd, _ = await _signal_arrays(redis, camera_id, min(a for a, _ in ranges) - 1, max(b for _, b in ranges) + 1)
    if len(t) == 0:
        raise HTTPException(422, "Belgilangan oraliqda signal yo'q (Redis'da oxirgi ~3 soat saqlanadi)")
    run = (t >= data.run[0]) & (t <= data.run[1])
    stop = ((t >= data.stop[0]) & (t <= data.stop[1])) if data.stop else None
    if stop is not None and (run & stop).any():
        raise HTTPException(422, "'Ishlayapti' va 'to'xtagan' oraliqlari ustma-ust tushmasligi kerak")
    try:
        return calibrate(t, m, hd, run, stop)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


class TeachIn(BaseModel):
    start: float
    end: float


@router.post("/keypoint/teach")
async def keypoint_teach(camera_id: int, data: TeachIn, redis: RedisDep, session: SessionDep) -> dict:
    """Nuqta kuzatuvi: grafikda belgilangan bitta to'liq sikl trayektoriyasidan etalon pozitsiyalar va bardosh."""
    _need_method(await _method(session, camera_id), "keypoint")
    if data.end - data.start < 0.5:
        raise HTTPException(422, "Oraliq juda qisqa — bitta to'liq siklni belgilang")
    if data.end - data.start > 1800:
        raise HTTPException(422, "Oraliq juda uzun — faqat bitta siklni belgilang")
    t, x, y, aspect = await _track_arrays(redis, camera_id, data.start - 1, data.end + 1)
    if len(t) == 0:
        raise HTTPException(422, "Belgilangan oraliqda nuqta kuzatuvi signali yo'q (Redis'da oxirgi ~3 soat saqlanadi)")
    try:
        return extract_waypoints(t, x, y, aspect, data.start, data.end)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


class PreviewIn(BaseModel):
    params: EquipmentParamsIO
    seconds: int = Field(300, ge=30, le=10800)
    roi_polygon: list[tuple[float, float]] | None = None  # V2: saqlanmagan harakat zonasi (taxminiy sinov)


async def _v2_rows(redis, camera_id: int, t0: float, t1: float | None = None) -> list[tuple]:
    """V2 signali: (t, 17 xususiyat yoki None, lampa, nazorat zonasi, odam)."""
    rows = await redis.xrange(
        keys.motion_signal(camera_id), min=f"{int(t0 * 1000)}-0", max=f"{int(t1 * 1000) + 1}" if t1 else "+"
    )
    out = []
    for _, f in rows:
        if not _is_v2(f):
            continue
        feats = [float(x) for x in f["f"].split(",")] if f.get("f") else None
        out.append(
            (
                float(f["t"]),
                feats,
                float(f["l"]) if "l" in f else None,
                float(f["r"]) if "r" in f else None,
                f.get("p") == "1",
            )
        )
    return out


@router.post("/preview")
async def preview(camera_id: int, data: PreviewIn, session: SessionDep, redis: RedisDep) -> dict:
    """Saqlanmagan sozlamani oxirgi `seconds` signalida sinash — jonli vazifa bilan bir xil mantiq (replay)."""
    params = EngineParams.of(data.params)
    if params.method == "v2":
        cfg = await session.get(EquipmentConfig, camera_id)
        params.roi_polygon = cfg.roi_polygon if cfg else None
        if data.roi_polygon is not None:
            params.roi_polygon = [list(p) for p in data.roi_polygon]
        v2 = dict(params.v2 or {})
        if "cycle_models" not in v2 and cfg and cfg.v2:
            v2["cycle_models"] = cfg.v2.get("cycle_models") or []
        params.v2 = v2
        rows = await _v2_rows(redis, camera_id, time.time() - data.seconds)
        if not rows:
            return {"intervals": [], "cycles": [], "summary": None}
        return replay_v2(rows, params)
    if params.method == "keypoint":
        t, x, y, aspect = await _track_arrays(redis, camera_id, time.time() - data.seconds)
        if len(t) == 0:
            return {"intervals": [], "cycles": [], "summary": None}
        pts = list(zip(t.tolist(), x.tolist(), y.tolist(), strict=True))
        return replay(pts, params, True, aspect=aspect)
    t, m, hd, _ = await _signal_arrays(redis, camera_id, time.time() - data.seconds)
    cfg = await session.get(EquipmentConfig, camera_id)
    has_home = bool(cfg and cfg.home_reference)
    if len(t) == 0:
        return {"intervals": [], "cycles": [], "summary": None}
    return replay(list(zip(t.tolist(), m.tolist(), hd.tolist(), strict=True)), params, has_home)


@router.get("/intervals")
async def intervals(camera_id: int, session: SessionDep, hours: float = 12) -> list[dict]:
    since = datetime.fromtimestamp(time.time() - hours * 3600, UTC)
    rows = (
        await session.execute(
            select(EquipmentInterval)
            .where(
                EquipmentInterval.camera_id == camera_id,
                (EquipmentInterval.end_ts.is_(None)) | (EquipmentInterval.end_ts >= since),
            )
            .order_by(EquipmentInterval.start_ts)
        )
    ).scalars()
    return [
        {"state": r.state, "start": r.start_ts.isoformat(), "end": r.end_ts.isoformat() if r.end_ts else None}
        for r in rows
    ]
