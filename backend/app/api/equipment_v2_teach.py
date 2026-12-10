"""V2: sikl shablonini namoyish orqali o'rgatish (cv_grok `api/runtime_teach.py` ko'chirmasi).

Operator 10–20 siklni (va uskuna turgan bir oraliqni) belgilaydi, camera-logic shu paytda harakat xususiyatlarini
Redis'ga yozadi (`keys.v2_teach_samples`); tayyor shablon `count_mode=template` da sikllarni sanaydi. Kamera
ko'pi bilan `MAX_CYCLE_VARIANTS` ta shablon saqlaydi; qo'llashda almashtiriladi yoki qo'shiladi.
"""

import asyncio
import json
import time
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import RedisDep, SessionDep, not_found
from app.core import keys
from app.models.cameras import Camera
from app.models.equipment import EquipmentTeachSession
from app.models.tasks import CameraTask, EquipmentConfig
from app.services import bus
from vision.motion.cycle_model import CycleModelError, fit_cycle_model
from vision.motion.runtime_v2 import (
    MAX_CYCLE_VARIANTS,
    RuntimeConfigError,
    roi_hash,
    stored_config,
    validate_runtime_config,
)

router = APIRouter(prefix="/cameras/{camera_id}/equipment/v2/teach", tags=["equipment-v2-teach"])

OPEN_STATUSES = ("recording", "recorded", "fitted")
MARK_KINDS = ("cycle_start", "cycle_stop", "cycle_next", "stopped_start", "stopped_stop")


class MarkIn(BaseModel):
    kind: str


class ApplyIn(BaseModel):
    use_suggested: bool = True
    mode: Literal["replace", "add"] = "replace"


def spans(marks: list[dict]) -> tuple[list[tuple[float, float]], list[tuple[float, float]], float | None]:
    """Belgilangan sikllar, to'xtash oraliqlari va hali ochiq sikl boshi. `cycle_next` — ochiq siklni yopib,
    keyingisini ochadi (sikldan siklga uzluksiz ishlaydigan uskunalar uchun)."""
    cycles: list[tuple[float, float]] = []
    stopped: list[tuple[float, float]] = []
    open_cycle: float | None = None
    open_stopped: float | None = None
    for mark in sorted(marks, key=lambda item: float(item["t"])):
        kind, moment = mark["kind"], float(mark["t"])
        if kind == "cycle_start":
            open_cycle = moment
        elif kind == "cycle_stop":
            if open_cycle is not None and moment > open_cycle:
                cycles.append((open_cycle, moment))
            open_cycle = None
        elif kind == "cycle_next":
            if open_cycle is not None and moment > open_cycle:
                cycles.append((open_cycle, moment))
            open_cycle = moment
        elif kind == "stopped_start":
            open_stopped = moment
        elif kind == "stopped_stop":
            if open_stopped is not None and moment > open_stopped:
                stopped.append((open_stopped, moment))
            open_stopped = None
    return cycles, stopped, open_cycle


def _stopped_open(marks: list[dict]) -> bool:
    state = False
    for mark in sorted(marks, key=lambda item: float(item["t"])):
        if mark["kind"] == "stopped_start":
            state = True
        elif mark["kind"] == "stopped_stop":
            state = False
    return state


async def _cfg(session, camera_id: int) -> EquipmentConfig:
    if await session.get(Camera, camera_id) is None:
        raise not_found("Kamera topilmadi")
    cfg = await session.get(EquipmentConfig, camera_id)
    if cfg is None or cfg.method != "v2":
        raise HTTPException(409, 'Bu amal faqat "V2" usuli yoqilgan (saqlangan) bo\'lsa ishlaydi')
    return cfg


async def _latest(session, camera_id: int) -> EquipmentTeachSession | None:
    return (
        await session.scalars(
            select(EquipmentTeachSession)
            .where(EquipmentTeachSession.camera_id == camera_id)
            .order_by(EquipmentTeachSession.created_at.desc(), EquipmentTeachSession.id.desc())
        )
    ).first()


async def _open(session, camera_id: int, *statuses: str) -> EquipmentTeachSession:
    row = await _latest(session, camera_id)
    if row is None or row.status not in (statuses or OPEN_STATUSES):
        raise HTTPException(409, "Bu holatdagi o'rgatish sessiyasi yo'q")
    return row


async def _read_samples(redis, camera_id: int, sid: int) -> dict:
    times: list[float] = []
    features: list[list[float]] = []
    for line in await redis.lrange(keys.v2_teach_samples(camera_id, sid), 0, -1):
        try:
            row = json.loads(line)
            times.append(float(row["t"]))
            features.append([float(v) for v in row["f"]])
        except (ValueError, KeyError, TypeError):
            continue
    return {"t": times, "f": features}


async def public_session(redis, row: EquipmentTeachSession | None) -> dict | None:
    if row is None:
        return None
    cycles, stopped, open_cycle = spans(row.marks or [])
    excluded = set(row.excluded or [])
    result = dict(row.result or {})
    if "model" in result:
        result["model"] = {k: v for k, v in result["model"].items() if k != "template"}
    if row.status == "recording":
        samples = await redis.llen(keys.v2_teach_samples(row.camera_id, row.id))
    else:
        samples = len((row.samples or {}).get("t") or [])
    return {
        "id": row.id,
        "camera_id": row.camera_id,
        "status": row.status,
        "roi_hash": row.roi_hash,
        "cycles": [
            {"index": i, "start": a, "end": b, "duration": round(b - a, 2), "excluded": i in excluded}
            for i, (a, b) in enumerate(cycles)
        ],
        "open_cycle_since": open_cycle,
        "stopped_seconds": round(sum(b - a for a, b in stopped), 1),
        "open_stopped": bool(row.marks) and _stopped_open(row.marks),
        "samples": samples,
        "result": result or None,
        "error": row.error,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "server_time": time.time(),
    }


def _fit_values(marks: list, samples: dict, excluded: list, hash_: str) -> tuple[dict, str | None]:
    cycles, stopped, _ = spans(marks)
    try:
        return fit_cycle_model(
            samples.get("t") or [], samples.get("f") or [], cycles, stopped, set(excluded), hash_
        ), None
    except CycleModelError as exc:
        return {}, str(exc)


async def _fit(row: EquipmentTeachSession) -> None:
    row.result, row.error = await asyncio.to_thread(
        _fit_values, list(row.marks or []), dict(row.samples or {}), list(row.excluded or []), row.roi_hash
    )
    row.status = "recorded" if row.error else "fitted"


async def _stop_recording(redis, row: EquipmentTeachSession, *, keep: bool) -> None:
    flag = keys.v2_teach_flag(row.camera_id)
    if await redis.get(flag) == str(row.id):
        await redis.delete(flag)
    if keep:
        row.samples = await _read_samples(redis, row.camera_id, row.id)
    await redis.delete(keys.v2_teach_samples(row.camera_id, row.id))
    row.finished_at = datetime.now(UTC)


@router.get("")
async def get_teach(camera_id: int, session: SessionDep, redis: RedisDep) -> dict | None:
    if await session.get(Camera, camera_id) is None:
        raise not_found("Kamera topilmadi")
    return await public_session(redis, await _latest(session, camera_id))


@router.post("/start", status_code=201)
async def start_teach(camera_id: int, session: SessionDep, redis: RedisDep) -> dict | None:
    cfg = await _cfg(session, camera_id)
    if not cfg.roi_polygon:
        raise HTTPException(422, "O'rgatishdan oldin harakat zonasini (ROI) saqlang")
    task = (
        await session.execute(
            select(CameraTask).where(CameraTask.camera_id == camera_id, CameraTask.task_type == "equipment")
        )
    ).scalar_one_or_none()
    if task is None or not task.enabled:
        raise HTTPException(422, "Uskuna vazifasi yoqilgan bo'lishi kerak — kamera harakatni yozib borsin")
    previous = await _latest(session, camera_id)
    if previous is not None and previous.status == "recording":
        await _stop_recording(redis, previous, keep=False)
        previous.status = "cancelled"
    row = EquipmentTeachSession(
        camera_id=camera_id,
        status="recording",
        roi_hash=roi_hash(cfg.roi_polygon),
        marks=[],
        excluded=[],
        created_at=datetime.now(UTC),
    )
    session.add(row)
    await session.flush()
    await redis.delete(keys.v2_teach_samples(camera_id, row.id))
    await redis.set(keys.v2_teach_flag(camera_id), str(row.id), ex=3 * 3600)
    await session.commit()
    await session.refresh(row)
    return await public_session(redis, row)


@router.post("/mark")
async def mark_teach(camera_id: int, body: MarkIn, session: SessionDep, redis: RedisDep) -> dict | None:
    if body.kind not in MARK_KINDS:
        raise HTTPException(422, f"kind: {', '.join(MARK_KINDS)} dan biri bo'lishi kerak")
    await _cfg(session, camera_id)
    row = await _open(session, camera_id, "recording")
    row.marks = [*(row.marks or []), {"kind": body.kind, "t": time.time()}]
    await session.commit()
    await session.refresh(row)
    return await public_session(redis, row)


@router.delete("/cycles/{index}")
async def exclude_cycle(camera_id: int, index: int, session: SessionDep, redis: RedisDep) -> dict | None:
    await _cfg(session, camera_id)
    row = await _open(session, camera_id)
    cycles, _, _ = spans(row.marks or [])
    if index < 0 or index >= len(cycles):
        raise not_found("Sikl topilmadi")
    if index not in (row.excluded or []):
        row.excluded = sorted([*(row.excluded or []), index])
    if row.status != "recording":
        await _fit(row)
    await session.commit()
    await session.refresh(row)
    return await public_session(redis, row)


@router.post("/finish")
async def finish_teach(camera_id: int, session: SessionDep, redis: RedisDep) -> dict | None:
    await _cfg(session, camera_id)
    row = await _open(session, camera_id, "recording")
    await _stop_recording(redis, row, keep=True)
    await _fit(row)
    await session.commit()
    await session.refresh(row)
    return await public_session(redis, row)


@router.post("/refit")
async def refit_teach(camera_id: int, session: SessionDep, redis: RedisDep) -> dict | None:
    await _cfg(session, camera_id)
    row = await _open(session, camera_id, "recorded", "fitted", "applied")
    await _fit(row)
    await session.commit()
    await session.refresh(row)
    return await public_session(redis, row)


async def _reconfigure(session, redis, cfg: EquipmentConfig, v2: dict) -> None:
    try:
        prepared = validate_runtime_config(v2, cfg.roi_polygon)
    except RuntimeConfigError as exc:
        raise HTTPException(422, str(exc)) from exc
    cfg.v2 = stored_config(prepared)
    await session.flush()
    await bus.task_changed(redis, cfg.camera_id, "equipment")


@router.post("/apply")
async def apply_teach(camera_id: int, body: ApplyIn, session: SessionDep, redis: RedisDep) -> dict | None:
    cfg = await _cfg(session, camera_id)
    row = await _open(session, camera_id, "fitted")
    if roi_hash(cfg.roi_polygon) != row.roi_hash:
        raise HTTPException(409, "O'rgatishdan keyin harakat zonasi o'zgargan — qayta o'rgating")
    try:
        current = validate_runtime_config(cfg.v2 or {}, cfg.roi_polygon)
    except RuntimeConfigError as exc:
        raise HTTPException(422, str(exc)) from exc
    suggested = dict((row.result or {}).get("suggested") or {}) if body.use_suggested else {}
    if body.mode == "add":
        if len(current["cycle_models"]) >= MAX_CYCLE_VARIANTS:
            raise HTTPException(409, f"Allaqachon {MAX_CYCLE_VARIANTS} ta sikl varianti bor — avval birini o'chiring")
        models = [*current["cycle_models"], row.result["model"]]
        suggested = (
            {"idle_timeout_seconds": max(int(current["idle_timeout_seconds"]), int(suggested["idle_timeout_seconds"]))}
            if "idle_timeout_seconds" in suggested
            else {}
        )
    else:
        models = [row.result["model"]]
    v2 = {**(cfg.v2 or {}), **suggested, "cycle_models": models, "count_mode": "template"}
    v2.pop("cycle_model", None)
    await _reconfigure(session, redis, cfg, v2)
    row.status = "applied"
    await session.commit()
    await session.refresh(row)
    return await public_session(redis, row)


@router.delete("/variants/{index}")
async def remove_variant(camera_id: int, index: int, session: SessionDep, redis: RedisDep) -> dict:
    cfg = await _cfg(session, camera_id)
    try:
        models = list(validate_runtime_config(cfg.v2 or {}, cfg.roi_polygon)["cycle_models"])
    except RuntimeConfigError as exc:
        raise HTTPException(422, str(exc)) from exc
    if index < 0 or index >= len(models):
        raise not_found("Sikl varianti topilmadi")
    del models[index]
    v2 = {**(cfg.v2 or {}), "cycle_models": models}
    await _reconfigure(session, redis, cfg, v2)
    await session.commit()
    return {"v2": _public_v2(cfg.v2)}


@router.post("/cancel")
async def cancel_teach(camera_id: int, session: SessionDep, redis: RedisDep) -> dict | None:
    await _cfg(session, camera_id)
    row = await _open(session, camera_id)
    if row.status == "recording":
        await _stop_recording(redis, row, keep=False)
    row.status = "cancelled"
    await session.commit()
    await session.refresh(row)
    return await public_session(redis, row)


def _public_v2(v2: dict | None) -> dict | None:
    if not v2:
        return v2
    return {
        **v2,
        "cycle_models": [{k: v for k, v in m.items() if k != "template"} for m in v2.get("cycle_models") or []],
    }
