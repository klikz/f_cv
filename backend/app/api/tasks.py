"""Kamera vazifalari: yoqish/o'chirish, sanash va uskuna sozlamalari, tahlil oqimi."""

from fastapi import APIRouter, HTTPException
from sqlalchemy import select

from app.api.deps import RedisDep, SessionDep, not_found
from app.core import keys
from app.models.cameras import Camera
from app.models.tasks import TASK_TYPES, CameraTask, CountingConfig, EquipmentConfig
from app.schemas.tasks import AnalysisStreamIn, CountingConfigIO, EquipmentConfigIO, TasksOut, TaskState, TaskToggle
from app.services import bus
from vision.motion.runtime_v2 import RuntimeConfigError, stored_config, validate_runtime_config

router = APIRouter(prefix="/cameras/{camera_id}", tags=["tasks"])


async def _cam(session, camera_id: int) -> Camera:
    cam = await session.get(Camera, camera_id)
    if cam is None:
        raise not_found("Kamera topilmadi")
    return cam


def _counting_issues(c: CountingConfig | None, cam: Camera) -> list[str]:
    if c is None or not c.roi_polygon:
        return ["ROI hududi chizilmagan"]
    out = []
    if not c.line:
        out.append("Kesib o'tish chizig'i chizilmagan")
    if c.stream != cam.analysis_stream:
        out.append("Shakllar boshqa oqimga chizilgan — qayta chizing")
    return out


def _equipment_issues(e: EquipmentConfig | None, cam: Camera) -> list[str]:
    if e is not None and e.method == "v2":
        v2 = e.v2 or {}
        mode = v2.get("signal_mode") or "motion"
        out = []
        if mode in ("motion", "both") and not e.roi_polygon:
            out.append("Harakat zonasi (ROI) chizilmagan")
        if mode in ("light", "both") and not v2.get("light_roi"):
            out.append("Lampa zonasi chizilmagan")
        if e.roi_polygon and e.stream != cam.analysis_stream:
            out.append("Shakllar boshqa oqimga chizilgan — qayta chizing")
        try:
            validate_runtime_config(v2, e.roi_polygon)
        except RuntimeConfigError as exc:
            if not out:
                out.append(str(exc))
        return out
    if e is not None and e.method == "keypoint":
        out = []
        if not e.kp_point:
            out.append("Kuzatiladigan nuqta tanlanmagan")
        if not e.home_reference:
            out.append("Tayanch kadr olinmagan — nuqta kuzatuvi boshlanmaydi (qayta oling)")
        if e.kp_point and e.stream != cam.analysis_stream:
            out.append("Nuqta boshqa oqimga tanlangan — qayta tanlang")
        if not e.kp_waypoints:
            out.append("Harakat etaloni olinmagan (sikllar sanalmaydi)")
        return out
    if e is None or not e.roi_polygon:
        return ["ROI hududi chizilmagan"]
    out = []
    if e.stream != cam.analysis_stream:
        out.append("Shakllar boshqa oqimga chizilgan — qayta chizing")
    if e.cycle_mode == "home" and not e.home_reference:
        out.append("Tayanch kadr olinmagan (sikllar sanalmaydi)")
    return out


@router.get("/tasks", response_model=TasksOut)
async def get_tasks(camera_id: int, session: SessionDep) -> TasksOut:
    cam = await _cam(session, camera_id)
    rows = {
        t.task_type: t
        for t in (await session.execute(select(CameraTask).where(CameraTask.camera_id == camera_id))).scalars()
    }
    c = await session.get(CountingConfig, camera_id)
    e = await session.get(EquipmentConfig, camera_id)
    sizes = {s.kind: ([s.width, s.height] if s.width else None) for s in cam.streams}
    ci, ei = _counting_issues(c, cam), _equipment_issues(e, cam)
    return TasksOut(
        camera_id=camera_id,
        analysis_stream=cam.analysis_stream,  # type: ignore[arg-type]
        has_sub=bool(cam.sub_rtsp_url),
        stream_sizes={"main": sizes.get("main"), "sub": sizes.get("sub") if cam.sub_rtsp_url else None},
        tasks={
            "counting": TaskState(
                enabled=bool(rows.get("counting") and rows["counting"].enabled),
                configured=not any("chizilmagan" in i or "qayta" in i for i in ci),
                issues=ci,
            ),
            "equipment": TaskState(
                enabled=bool(rows.get("equipment") and rows["equipment"].enabled),
                configured=not any(w in i for i in ei for w in ("chizilmagan", "qayta", "tanlanmagan")),
                issues=ei,
            ),
        },
    )


@router.put("/tasks/{task_type}", response_model=TasksOut)
async def toggle_task(
    camera_id: int, task_type: str, data: TaskToggle, session: SessionDep, redis: RedisDep
) -> TasksOut:
    if task_type not in TASK_TYPES:
        raise HTTPException(404, "Noma'lum vazifa")
    await _cam(session, camera_id)
    row = (
        await session.execute(
            select(CameraTask).where(CameraTask.camera_id == camera_id, CameraTask.task_type == task_type)
        )
    ).scalar_one_or_none()
    if row is None:
        row = CameraTask(camera_id=camera_id, task_type=task_type, enabled=data.enabled)
        session.add(row)
    else:
        row.enabled = data.enabled
    await session.commit()
    await bus.task_changed(redis, camera_id, task_type)
    return await get_tasks(camera_id, session)


@router.post("/analysis-stream", response_model=TasksOut)
async def set_analysis_stream(camera_id: int, data: AnalysisStreamIn, session: SessionDep, redis: RedisDep) -> TasksOut:
    """Tahlil oqimini almashtirish: shakllar boshqa oqim kadriga chizilgani uchun tozalanadi."""
    cam = await _cam(session, camera_id)
    if data.stream == "sub" and not cam.sub_rtsp_url:
        raise HTTPException(422, "Bu kamerada sub oqim yo'q")
    if cam.analysis_stream != data.stream:
        cam.analysis_stream = data.stream
        c = await session.get(CountingConfig, camera_id)
        e = await session.get(EquipmentConfig, camera_id)
        if data.keep_shapes:
            for cfg in (c, e):
                if cfg is not None:
                    cfg.stream = data.stream
        else:
            if c is not None:
                c.roi_polygon, c.line, c.stream = None, None, data.stream
            if e is not None:
                e.roi_polygon, e.control_zone, e.exclude_zones, e.home_reference, e.stream = (
                    None,
                    None,
                    [],
                    None,
                    data.stream,
                )
                e.kp_point, e.kp_waypoints = None, None
        await session.commit()
        await bus.task_changed(redis, camera_id, None)
        await bus.camera_changed(redis, "updated", camera_id)
    return await get_tasks(camera_id, session)


@router.get("/counting", response_model=CountingConfigIO)
async def get_counting(camera_id: int, session: SessionDep) -> CountingConfigIO:
    cam = await _cam(session, camera_id)
    c = await session.get(CountingConfig, camera_id)
    if c is None:
        return CountingConfigIO(stream=cam.analysis_stream)  # type: ignore[arg-type]
    return CountingConfigIO.model_validate(c, from_attributes=True)


@router.put("/counting", response_model=CountingConfigIO)
async def put_counting(
    camera_id: int, data: CountingConfigIO, session: SessionDep, redis: RedisDep
) -> CountingConfigIO:
    cam = await _cam(session, camera_id)
    c = await session.get(CountingConfig, camera_id)
    if c is None:
        c = CountingConfig(camera_id=camera_id)
        session.add(c)
    vals = data.model_dump()
    vals["stream"] = cam.analysis_stream  # koordinatalar doim joriy tahlil oqimi kadriga nisbatan
    for k, v in vals.items():
        setattr(c, k, [list(p) for p in v] if k in ("roi_polygon", "line") and v else v)
    await session.commit()
    await bus.task_changed(redis, camera_id, "counting")
    return CountingConfigIO.model_validate(c, from_attributes=True)


def _v2_values(data: EquipmentConfigIO, e: EquipmentConfig) -> dict | None:
    """V2 sozlamalari: V2 tanlangan bo'lsa — to'liq tekshiruv (422), aks holda imkon qadar saqlanadi."""
    raw = dict(data.v2) if data.v2 is not None else (dict(e.v2) if e.v2 else None)
    if raw is None:
        if data.method != "v2":
            return None
        raw = {}
    if "cycle_models" not in raw and e.v2 and e.v2.get("cycle_models"):
        raw["cycle_models"] = e.v2["cycle_models"]
    roi = [list(p) for p in data.roi_polygon] if data.roi_polygon else None
    try:
        return stored_config(validate_runtime_config(raw, roi))
    except RuntimeConfigError as exc:
        if data.method == "v2":
            raise HTTPException(422, str(exc)) from exc
        return raw


@router.get("/equipment", response_model=EquipmentConfigIO)
async def get_equipment(camera_id: int, session: SessionDep) -> EquipmentConfigIO:
    cam = await _cam(session, camera_id)
    e = await session.get(EquipmentConfig, camera_id)
    if e is None:
        return EquipmentConfigIO(stream=cam.analysis_stream)  # type: ignore[arg-type]
    return EquipmentConfigIO.model_validate(e, from_attributes=True)


@router.put("/equipment", response_model=EquipmentConfigIO)
async def put_equipment(
    camera_id: int, data: EquipmentConfigIO, session: SessionDep, redis: RedisDep
) -> EquipmentConfigIO:
    cam = await _cam(session, camera_id)
    e = await session.get(EquipmentConfig, camera_id)
    if e is None:
        e = EquipmentConfig(camera_id=camera_id)
        session.add(e)
    old_method = e.method or "zone"
    vals = data.model_dump(exclude={"home_reference"})
    vals["v2"] = _v2_values(data, e)
    vals["stream"] = cam.analysis_stream
    vals["signal_version"] = 2  # saqlangan chegaralar joriy (yorug'likka chidamli) shkalada
    for k, v in vals.items():
        if k in ("roi_polygon", "control_zone", "kp_waypoints") and v:
            v = [list(p) for p in v]
        elif k == "kp_point" and v:
            v = list(v)
        elif k == "exclude_zones":
            v = [[list(p) for p in z] for z in v]
        setattr(e, k, v)
    await session.commit()
    if e.method != old_method:
        # faqat bitta usul faol: eski usul signali tozalanadi (grafik va sinov yangi usuldan boshlanadi)
        await redis.delete(keys.motion_signal(camera_id))
    await bus.task_changed(redis, camera_id, "equipment")
    return EquipmentConfigIO.model_validate(e, from_attributes=True)
