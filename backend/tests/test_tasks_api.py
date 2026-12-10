import pytest


async def _cam(client, sub=True):
    body = {"name": "K", "main_rtsp_url": "rtsp://h/main"}
    if sub:
        body["sub_rtsp_url"] = "rtsp://h/sub"
    return (await client.post("/api/cameras", json=body)).json()["id"]


async def test_tasks_flow(client):
    cid = await _cam(client)
    t = (await client.get(f"/api/cameras/{cid}/tasks")).json()
    assert t["analysis_stream"] == "main" and not t["tasks"]["counting"]["enabled"]
    assert t["tasks"]["counting"]["issues"] == ["ROI hududi chizilmagan"]
    t = (await client.put(f"/api/cameras/{cid}/tasks/counting", json={"enabled": True})).json()
    assert t["tasks"]["counting"]["enabled"] and not t["tasks"]["counting"]["configured"]

    cfg = {"roi_polygon": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]], "line": [[0.5, 0.1], [0.5, 0.9]], "direction": "both"}
    r = await client.put(f"/api/cameras/{cid}/counting", json=cfg)
    assert r.status_code == 200 and r.json()["direction"] == "both"
    t = (await client.get(f"/api/cameras/{cid}/tasks")).json()
    assert t["tasks"]["counting"]["configured"] and t["tasks"]["counting"]["issues"] == []

    # tahlil oqimini almashtirish — shakllar tozalanadi
    t = (await client.post(f"/api/cameras/{cid}/analysis-stream", json={"stream": "sub"})).json()
    assert t["analysis_stream"] == "sub"
    c = (await client.get(f"/api/cameras/{cid}/counting")).json()
    assert c["roi_polygon"] is None and c["line"] is None and c["stream"] == "sub"


async def test_validation(client):
    cid = await _cam(client, sub=False)
    bad = [
        {"roi_polygon": [[0.1, 0.1], [0.2, 0.2]]},
        {"roi_polygon": [[0.1, 0.1], [1.2, 0.2], [0.3, 0.3]]},
        {"line": [[0.5, 0.5], [0.505, 0.5]]},
        {"inference_fps": 50},
    ]
    for b in bad:
        assert (await client.put(f"/api/cameras/{cid}/counting", json=b)).status_code == 422, b
    r = await client.post(f"/api/cameras/{cid}/analysis-stream", json={"stream": "sub"})
    assert r.status_code == 422
    r = await client.put(f"/api/cameras/{cid}/equipment", json={"home_exit_threshold": 5, "home_return_threshold": 8})
    assert r.status_code == 422
    r = await client.put(
        f"/api/cameras/{cid}/equipment",
        json={"roi_polygon": [[0, 0], [1, 0], [1, 1]], "exclude_zones": [[[0.1, 0.1], [0.2, 0.1], [0.2, 0.2]]]},
    )
    assert r.status_code == 200 and len(r.json()["exclude_zones"]) == 1


async def test_equipment_preview_and_calibrate(client, redis):
    import time

    from app.core import keys

    cid = await _cam(client, sub=False)
    e = (await client.put(f"/api/cameras/{cid}/equipment", json={"max_pause_sec": 4})).json()
    assert e["max_pause_sec"] == 4 and e["signal_version"] == 2
    # signal: 30 s tinch, keyin 60 s press (1 s harakat / 2 s tinch), 10 Hz
    t0 = time.time() - 95
    vals = [0.2] * 300 + ([9.0] * 10 + [0.2] * 20) * 20
    for i, v in enumerate(vals):
        ts = t0 + i * 0.1
        await redis.xadd(
            keys.motion_signal(cid), {"t": f"{ts:.2f}", "m": f"{v:.2f}", "h": "0", "s": "u"}, id=f"{int(ts * 1000)}-0"
        )

    r = await client.post(
        f"/api/cameras/{cid}/equipment/calibrate", json={"stop": [t0 + 2, t0 + 28], "run": [t0 + 31, t0 + 89]}
    )
    assert r.status_code == 200, r.text
    sg = r.json()
    assert (
        0.3 < sg["motion_threshold"] < 9
        and sg["max_pause_sec"] >= 2
        and abs(sg["period_sec"] - 3) < 0.3
        and sg["returns_per_cycle"] == 1
    )

    params = {"motion_threshold": sg["motion_threshold"], "max_pause_sec": sg["max_pause_sec"], "cycle_mode": "peaks"}
    r = await client.post(f"/api/cameras/{cid}/equipment/preview", json={"params": params, "seconds": 120})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["summary"]["cycles"] >= 15
    assert [iv[0] for iv in p["intervals"]][-1] == "running"

    r = await client.post(f"/api/cameras/{cid}/equipment/calibrate", json={"run": [t0 + 5, t0 + 3]})
    assert r.status_code == 422


async def test_equipment_keypoint_config_teach_preview(client, redis):
    import json
    import time

    from app.core import keys

    cid = await _cam(client, sub=False)
    # usul nomi: eski qatorlar va standart — "zona harakati"
    e = (await client.get(f"/api/cameras/{cid}/equipment")).json()
    assert e["method"] == "zone" and e["kp_point"] is None and e["kp_tolerance_pct"] == 15

    bad = [
        {"method": "pose"},
        {"method": "keypoint", "kp_point": [1.2, 0.5]},
        {"method": "keypoint", "kp_waypoints": [[0.5, 0.5]]},
        {"method": "keypoint", "kp_tolerance_pct": 80},
    ]
    for b in bad:
        assert (await client.put(f"/api/cameras/{cid}/equipment", json=b)).status_code == 422, b

    r = await client.put(f"/api/cameras/{cid}/equipment", json={"method": "keypoint", "kp_point": [0.5, 0.3]})
    assert r.status_code == 200 and r.json()["kp_point"] == [0.5, 0.3]
    t = (await client.get(f"/api/cameras/{cid}/tasks")).json()["tasks"]["equipment"]
    # ROI talab qilinmaydi; tayanch kadr va etalon yo'q
    assert not any("ROI" in i for i in t["issues"])
    assert any("Tayanch kadr" in i for i in t["issues"]) and any("etaloni" in i for i in t["issues"])
    assert not t["configured"]

    # trayektoriya: A(0.5,0.3) ↔ B(0.5,0.7), 1 s A da, 1 s pastga, 1 s yuqoriga; 10 Hz, 60 s
    await redis.set(keys.motion_meta(cid), json.dumps({"aspect": 16 / 9}))
    t0 = time.time() - 65
    for i in range(600):
        ph = (i % 30) / 10
        y = 0.3 if ph < 1 else 0.3 + 0.4 * (ph - 1) if ph < 2 else 0.7 - 0.4 * (ph - 2)
        ts = t0 + i * 0.1
        f = {"t": f"{ts:.2f}", "m": "0", "s": "u", "c": "0.95", "x": "0.5", "y": f"{y:.4f}"}
        if 100 <= i < 103:  # kuzatuv qisqa yo'qoldi
            f = {"t": f"{ts:.2f}", "m": "0", "s": "u", "c": "0.2"}
        await redis.xadd(keys.motion_signal(cid), f, id=f"{int(ts * 1000)}-0")

    sig = (await client.get(f"/api/cameras/{cid}/equipment/signal", params={"seconds": 120})).json()["points"]
    assert len(sig[0]) == 6 and any(p[4] is None for p in sig)

    r = await client.post(f"/api/cameras/{cid}/equipment/keypoint/teach", json={"start": t0 + 30, "end": t0 + 33})
    assert r.status_code == 200, r.text
    tc = r.json()
    wps = tc["waypoints"]
    assert len(wps) == 2 and abs(wps[0][1] - 0.3) < 0.03 and abs(wps[1][1] - 0.7) < 0.03, tc
    assert (
        await client.post(f"/api/cameras/{cid}/equipment/keypoint/teach", json={"start": t0, "end": t0 + 0.2})
    ).status_code == 422

    params = {"method": "keypoint", "kp_waypoints": wps, "kp_tolerance_pct": tc["tolerance_pct"]}
    r = await client.post(f"/api/cameras/{cid}/equipment/preview", json={"params": params, "seconds": 120})
    assert r.status_code == 200, r.text
    p = r.json()
    assert 18 <= p["summary"]["cycles"] <= 20 and p["summary"]["mode"] == "keypoint", p["summary"]
    assert [iv[0] for iv in p["intervals"]][-1] == "running"

    r = await client.put(f"/api/cameras/{cid}/equipment", json={**params, "kp_point": [0.5, 0.3]})
    assert r.status_code == 200 and r.json()["kp_waypoints"] == [list(w) for w in wps]


async def test_equipment_task_keypoint_live(client, redis, tmp_path):
    """Jonli vazifa (camera-logic) nuqta kuzatuvi usulida: sintetik kadrlarda nuqta A ↔ B yuradi."""
    from types import SimpleNamespace

    import cv2
    import numpy as np
    from redis import Redis
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from app.core import keys
    from app.core.config import get_settings
    from app.models.equipment import CycleEvent, EquipmentInterval
    from vision.logic.worker import sync_db_url
    from vision.motion.equipment import EquipmentTask

    cid = await _cam(client, sub=False)
    rng = np.random.default_rng(1)
    bg = cv2.GaussianBlur(rng.integers(0, 255, (360, 640, 3), dtype=np.uint8), (5, 5), 0)
    obj = cv2.normalize(
        cv2.GaussianBlur(rng.integers(0, 255, (40, 40, 3), dtype=np.uint8), (3, 3), 0), None, 0, 255, cv2.NORM_MINMAX
    )

    def frame(cy: int) -> np.ndarray:
        f = bg.copy()
        f[cy - 20 : cy + 20, 300:340] = obj
        return f

    home = tmp_path / "home.png"
    cv2.imwrite(str(home), frame(100))
    cfg = SimpleNamespace(
        method="keypoint",
        home_reference=str(home),
        kp_point=[320 / 640, 100 / 360],
        kp_patch=0.06,
        kp_waypoints=[[0.5, 100 / 360], [0.5, 260 / 360]],
        kp_tolerance_pct=15,
        roi_polygon=None,
        control_zone=None,
        exclude_zones=[],
        min_off_sec=5,
        max_pause_sec=None,
        auto_reference=True,
        reference_cycle_sec=None,
        micro_stop_factor=1.5,
    )
    r = Redis.from_url(get_settings().redis_url, decode_responses=True)
    eng = create_engine(sync_db_url())
    logic = SimpleNamespace(camera_id=cid, r=r, engine=eng, images_root=tmp_path)
    task = EquipmentTask(logic, cfg)
    # 6 sikl: 1 s A da, 1.6 s pastga, 1.6 s yuqoriga (10 Hz), keyin 15 s A da tinch
    ys = []
    for _ in range(6):
        ys += [100] * 10 + list(np.linspace(100, 260, 16).astype(int)) + list(np.linspace(260, 100, 16).astype(int))
    ys += [100] * 150
    import time as _t

    t0 = _t.time() - len(ys) * 0.1
    for i, y in enumerate(ys):
        task.process(i, t0 + i * 0.1, frame(int(y)))
    live = task.live()
    assert live["method"] == "keypoint" and live["tracking"] == "ok", live
    assert live["cycles"] == 6 and live["state"] == "stopped", live
    ov = task.overlay()["keypoint"]
    assert ov["point"] and len(ov["waypoints"]) == 2 and ov["radius"] > 0
    last = r.xrevrange(keys.motion_signal(cid), count=1)[0][1]
    assert {"x", "y", "c"} <= last.keys()
    task.close()
    with Session(eng) as s:
        states = [
            iv.state for iv in s.execute(select(EquipmentInterval).order_by(EquipmentInterval.start_ts)).scalars()
        ]
        n_cycles = len(s.execute(select(CycleEvent)).scalars().all())
    assert states == ["stopped", "running", "stopped"] and n_cycles == 6, states
    eng.dispose()


async def test_equipment_methods_exclusive(client, redis):
    """Faqat bitta usul faol: boshqa usul amallari rad etiladi, signali ko'rsatilmaydi, almashtirilganda tozalanadi."""
    import time

    from app.core import keys

    cid = await _cam(client, sub=False)
    now = time.time()
    zone = {"t": f"{now - 2:.2f}", "m": "3.0", "h": "0", "s": "r"}
    kp = {"t": f"{now - 1:.2f}", "m": "40", "s": "r", "c": "0.9", "x": "0.5", "y": "0.4"}
    for f in (zone, kp):
        await redis.xadd(keys.motion_signal(cid), f, id=f"{int(float(f['t']) * 1000)}-0")

    # zona harakati (standart): faqat zona yozuvlari; nuqta kuzatuvi amali — 409
    pts = (await client.get(f"/api/cameras/{cid}/equipment/signal")).json()["points"]
    assert len(pts) == 1 and len(pts[0]) == 4
    r = await client.post(f"/api/cameras/{cid}/equipment/keypoint/teach", json={"start": now - 5, "end": now})
    assert r.status_code == 409

    # usul almashtirildi — eski signal tozalanadi, zona amallari — 409
    r = await client.put(f"/api/cameras/{cid}/equipment", json={"method": "keypoint", "kp_point": [0.5, 0.4]})
    assert r.status_code == 200 and await redis.xlen(keys.motion_signal(cid)) == 0
    for f in (zone, kp):
        await redis.xadd(keys.motion_signal(cid), f, id=f"{int(float(f['t']) * 1000)}-0")
    pts = (await client.get(f"/api/cameras/{cid}/equipment/signal")).json()["points"]
    assert len(pts) == 1 and pts[0][4:] == [0.5, 0.4]
    assert (await client.post(f"/api/cameras/{cid}/equipment/autodetect")).status_code == 409
    r = await client.post(f"/api/cameras/{cid}/equipment/calibrate", json={"run": [now - 5, now]})
    assert r.status_code == 409

    # bir xil usulda qayta saqlash signalni o'chirmaydi
    await client.put(f"/api/cameras/{cid}/equipment", json={"method": "keypoint", "kp_point": [0.5, 0.4]})
    assert await redis.xlen(keys.motion_signal(cid)) == 2


async def test_equipment_v2_config_signal_preview_teach(client, redis):
    """V2 usuli: sozlama tekshiruvi (cv_grok qoidalari), signal, saqlangan signalda sinov, o'rgatish oqimi."""
    import json
    import time

    import numpy as np

    from app.core import keys

    cid = await _cam(client, sub=False)
    roi = [[0.1, 0.1], [0.4, 0.1], [0.4, 0.5], [0.1, 0.5]]
    # harakat zonasi majburiy; idle_timeout >= 2 × sikl
    r = await client.put(f"/api/cameras/{cid}/equipment", json={"method": "v2"})
    assert r.status_code == 422 and "Harakat zonasi" in r.text
    bad = {"method": "v2", "roi_polygon": roi, "v2": {"cycle_seconds": 30, "idle_timeout_seconds": 40}}
    assert (await client.put(f"/api/cameras/{cid}/equipment", json=bad)).status_code == 422
    v2 = {"cycle_seconds": 4, "idle_timeout_seconds": 20, "person_veto": False}
    r = await client.put(f"/api/cameras/{cid}/equipment", json={"method": "v2", "roi_polygon": roi, "v2": v2})
    assert r.status_code == 200, r.text
    e = r.json()
    assert e["method"] == "v2" and e["v2"]["signal_mode"] == "motion" and e["v2"]["motion_threshold"] == 0.02
    t = (await client.get(f"/api/cameras/{cid}/tasks")).json()["tasks"]["equipment"]
    assert t["issues"] == [], t

    # boshqa usul amallari — 409; V2 signal yozuvlari: 17 xususiyat
    assert (await client.post(f"/api/cameras/{cid}/equipment/autodetect")).status_code == 409
    t0 = time.time() - 125
    for i in range(600):  # 5 Hz, 120 s: 4 s sikl (2 s harakat), 60–90 s oralig'ida tinch
        ts = t0 + i * 0.2
        moving = (i % 20) in (0, 10) and not (300 <= i < 450)
        f = [0.0] * 17
        if moving:
            f[0], f[6] = 0.05, 0.3
        rec = {"t": f"{ts:.2f}", "m": f"{f[0] * 100:.2f}", "s": "u", "v": "2", "p": "0", "f": ",".join(map(str, f))}
        await redis.xadd(keys.motion_signal(cid), rec, id=f"{int(ts * 1000)}-0")
    sig = (await client.get(f"/api/cameras/{cid}/equipment/signal", params={"seconds": 200})).json()["points"]
    assert len(sig) == 600 and len(sig[0]) == 7

    params = {"method": "v2", "v2": v2}
    r = await client.post(f"/api/cameras/{cid}/equipment/preview", json={"params": params, "seconds": 200})
    assert r.status_code == 200, r.text
    p = r.json()
    states = [iv[0] for iv in p["intervals"]]
    assert states == ["running", "stopped", "running"], states
    assert p["summary"]["mode"] == "pulse" and 20 <= p["summary"]["cycles"] <= 24  # 4 s sikl, 90 s ish

    # o'rgatish: vazifa yoqilmagan — 422; yoqilgach yozuv, belgilar, yakun (namunalar kam — xato), bekor
    assert (await client.post(f"/api/cameras/{cid}/equipment/v2/teach/start")).status_code == 422
    await client.put(f"/api/cameras/{cid}/tasks/equipment", json={"enabled": True})
    r = await client.post(f"/api/cameras/{cid}/equipment/v2/teach/start")
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert await redis.get(keys.v2_teach_flag(cid)) == str(sid)
    for kind in ("cycle_start", "cycle_next", "cycle_stop"):
        r = await client.post(f"/api/cameras/{cid}/equipment/v2/teach/mark", json={"kind": kind})
        assert r.status_code == 200
    assert len(r.json()["cycles"]) == 2
    rng = np.random.default_rng(0)
    for i in range(20):
        await redis.rpush(
            keys.v2_teach_samples(cid, sid), json.dumps({"t": time.time() - 2 + i * 0.1, "f": rng.random(17).tolist()})
        )
    r = await client.post(f"/api/cameras/{cid}/equipment/v2/teach/finish")
    assert r.status_code == 200 and r.json()["status"] == "recorded" and "10" in r.json()["error"]
    assert await redis.get(keys.v2_teach_flag(cid)) is None
    assert r.json()["samples"] == 20
    assert (await client.post(f"/api/cameras/{cid}/equipment/v2/teach/apply", json={})).status_code == 409
    r = await client.post(f"/api/cameras/{cid}/equipment/v2/teach/cancel")
    assert r.json()["status"] == "cancelled"


async def test_equipment_task_v2_live(client, redis, tmp_path):
    """Jonli vazifa V2 usulida: 10 Hz kadrlar 5 Hz ga siyraklanadi, intervallar va hisob mos, teach yozuvi."""
    import time as _t
    from types import SimpleNamespace

    import numpy as np
    from redis import Redis
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from app.core import keys
    from app.core.config import get_settings
    from app.models.equipment import CycleEvent, EquipmentInterval
    from vision.logic.worker import sync_db_url
    from vision.motion.equipment import EquipmentTask

    cid = await _cam(client, sub=False)

    def frame(y: int) -> np.ndarray:
        f = np.full((240, 320, 3), 80, dtype=np.uint8)
        f[y : y + 20, 50:70] = 250
        return f

    cfg = SimpleNamespace(
        method="v2",
        roi_polygon=[[0.1, 0.1], [0.4, 0.1], [0.4, 0.5], [0.1, 0.5]],
        v2={"cycle_seconds": 4, "idle_timeout_seconds": 20, "person_veto": False},
        home_reference=None,
        control_zone=None,
        exclude_zones=[],
        auto_reference=True,
        reference_cycle_sec=None,
        micro_stop_factor=1.5,
    )
    r = Redis.from_url(get_settings().redis_url, decode_responses=True)
    eng = create_engine(sync_db_url())
    logic = SimpleNamespace(camera_id=cid, r=r, engine=eng, images_root=tmp_path, analysis_kind="main")
    task = EquipmentTask(logic, cfg)
    r.set(keys.v2_teach_flag(cid), "7")
    # 8 sikl × 4 s (2 s pastda, 2 s yuqorida), keyin 40 s tinch; 10 Hz
    ys = ([80] * 20 + [30] * 20) * 8 + [30] * 400
    t0 = _t.time() - len(ys) * 0.1
    for i, y in enumerate(ys):
        task.process(i, t0 + i * 0.1, frame(y))
    live = task.live()
    assert live["method"] == "v2" and live["state"] == "stopped", live
    assert live["cycles"] == 8 and live["v2"]["count_mode"] == "pulse", live
    assert task.overlay()["v2"]["reason"] is None
    last = r.xrevrange(keys.motion_signal(cid), count=1)[0][1]
    assert last["v"] == "2" and len(last["f"].split(",")) == 17
    assert r.xlen(keys.motion_signal(cid)) == pytest.approx(len(ys) / 2, abs=3)  # 5 Hz
    assert r.llen(keys.v2_teach_samples(cid, 7)) > 300
    task.close()
    with Session(eng) as s:
        ivs = s.execute(select(EquipmentInterval).order_by(EquipmentInterval.start_ts)).scalars().all()
        n_cycles = len(s.execute(select(CycleEvent)).scalars().all())
    assert [iv.state for iv in ivs] == ["running", "stopped"] and n_cycles == 8
    run_db = (ivs[0].end_ts - ivs[0].start_ts).total_seconds()
    assert run_db == pytest.approx(live["run_seconds"], abs=0.2)
    eng.dispose()
