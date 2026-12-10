"""V2 odam vetosi: inference-server orqali COCO "person" (sinf 0) — kutmasdan (javob keyingi kadrlarda o'qiladi).

camera-logic asosiy siklini to'xtatmaslik uchun so'rov yuboriladi va javob alohida ro'yxatdan (`...:person`)
keyingi kadrlarda olinadi. Natija — odam qutilari (piksel), `Zone.covered_share` bilan tekshiriladi.
"""

from __future__ import annotations

import json
import time
import uuid

from app.core import keys
from app.core.config import get_settings
from vision.motion.runtime_v2 import PERSON_ZONE_SHARE, Zone

PERSON_CONF = 0.35
BOX_TTL = 2.5  # qutilar shu vaqtdan eski bo'lsa hisobga olinmaydi
REQ_TIMEOUT = 2.0


class PersonProbe:
    def __init__(self, r, cam_id: int) -> None:
        self.r = r
        self.cam_id = cam_id
        self.resp = keys.inference_resp(cam_id) + ":person"
        self.model = get_settings().person_model
        self.available = (get_settings().data_path / self.model).exists()
        self.boxes: list[tuple[float, float, float, float]] = []
        self.boxes_at = 0.0
        self.pending: str | None = None
        self.sent_at = 0.0
        self.error: str | None = None if self.available else f"odam modeli topilmadi: {self.model}"
        self.ctx: tuple[int, str, int, int] | None = None  # seq, oqim turi, kenglik, balandlik

    def poll(self) -> bool:
        """Kelgan javoblarni o'qish. Yangi qutilar kelgan bo'lsa True."""
        got = False
        while True:
            raw = self.r.lpop(self.resp)
            if raw is None:
                break
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if data.get("req_id") != self.pending:
                continue
            self.pending = None
            if data.get("error") or data.get("paused") or data.get("dropped"):
                self.error = data.get("error") or ("inference to'xtatilgan" if data.get("paused") else None)
                continue
            self.error = None
            w, h = (self.ctx[2], self.ctx[3]) if self.ctx else (1, 1)
            self.boxes = [
                (d["bbox"][0] * w, d["bbox"][1] * h, d["bbox"][2] * w, d["bbox"][3] * h)
                for d in data.get("detections") or []
                if d.get("conf", 1.0) >= PERSON_CONF
            ]
            self.boxes_at = time.time()
            got = True
        if self.pending is not None and time.time() - self.sent_at > REQ_TIMEOUT:
            self.pending = None
        return got

    def request(self) -> None:
        if not self.available or self.ctx is None or self.pending is not None:
            return
        seq, kind, _, _ = self.ctx
        self.pending = uuid.uuid4().hex[:10]
        self.sent_at = time.time()
        req = {
            "cam": self.cam_id,
            "kind": kind,
            "seq": seq,
            "crop": None,
            "roi": None,
            "products": [{"engine": self.model, "product_id": 0}],
            "classes": [0],
            "conf": PERSON_CONF,
            "ts": self.sent_at,
            "req_id": self.pending,
            "resp": self.resp,
        }
        self.r.rpush(keys.INFERENCE_REQ, json.dumps(req))

    def covers(self, zone: Zone) -> bool:
        if time.time() - self.boxes_at > BOX_TTL:
            return False
        return any(zone.covered_share(b) >= PERSON_ZONE_SHARE for b in self.boxes)

    def __call__(self, zone: Zone) -> bool:
        """Dvigatel tekshiruvi (≤ 1 s da bir marta, harakat bo'lsa): yangi so'rov + oxirgi ma'lum natija."""
        self.poll()
        self.request()
        return self.covers(zone)
