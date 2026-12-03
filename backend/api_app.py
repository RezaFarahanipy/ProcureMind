"""HTTP API of the application: the automatic pipeline, confirmation of proposals, vendors, user settings."""
import json

import httpx
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select

from backend import db, lookup, pipeline
from backend.models import LookupValue, PendingAction, User, Vendor, now

router = APIRouter()


def _m():
    from backend import main as m
    return m


def _stream(gen):
    return StreamingResponse(gen, media_type="application/x-ndjson")


def _line(ev) -> str:
    return json.dumps(ev, ensure_ascii=False) + "\n"


@router.post("/api/run")
async def api_run(request: Request, file: UploadFile | None = File(None), text: str = Form(""), replace_action: int = Form(0)):
    m = _m()
    data = await file.read() if file else None
    name = (file.filename if file else None) or "upload"
    if data is None and not text.strip():
        raise HTTPException(400, "ورودی خالی است")
    if data is not None and len(data) > m.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"حداکثر حجم فایل {m.MAX_UPLOAD_MB}MB است")

    async def gen():
        async with httpx.AsyncClient(base_url=str(request.base_url), timeout=None) as client:
            ctx = pipeline.Ctx(client, 1, m.UPLOADS)
            try:
                async for ev in pipeline.run(ctx, data, name, text.strip() or None, replace_action or None):
                    yield _line(ev)
            except Exception as e:  # noqa: BLE001
                yield _line({"type": "error", "message": f"{type(e).__name__}: {e}"})
    return _stream(gen())


class ConfirmReq(BaseModel):
    payload: dict


@router.post("/api/actions/{aid}/confirm")
async def api_confirm(aid: int, req: ConfirmReq, request: Request):
    m = _m()

    async def gen():
        async with httpx.AsyncClient(base_url=str(request.base_url), timeout=None) as client:
            ctx = pipeline.Ctx(client, 1, m.UPLOADS)
            async for ev in pipeline.confirm(ctx, aid, req.payload):
                yield _line(ev)
    return _stream(gen())


@router.post("/api/actions/{aid}/cancel")
async def api_cancel(aid: int):
    with db.SessionLocal() as s:
        act = s.get(PendingAction, aid)
        if act and act.status == "pending":
            act.status, act.resolved_at = "cancelled", now()
            s.commit()
    return {"ok": True}


def _labels(s):
    return {r.id: r.label for r in s.scalars(select(LookupValue))}


def _vendor(s, v: Vendor, labels, detail=False):
    d = {"id": v.id, "vendor_code": v.vendor_code, "legal_name": v.legal_name, "trade_name": v.trade_name, "national_id": v.national_id,
         "economic_code": v.economic_code, "registration_no": v.registration_no, "status": v.status,
         "created_at": v.created_at.isoformat(timespec="minutes") if v.created_at else None,
         "counts": {"addresses": len(v.addresses), "contacts": len(v.contacts), "bank_accounts": len(v.bank_accounts)}}
    first = next((a for a in v.addresses if a.is_primary), v.addresses[0] if v.addresses else None)
    d["city"] = (labels.get(first.city_id) or labels.get(first.province_id)) if first else None
    if detail:
        d["addresses"] = [{"province": labels.get(a.province_id), "city": labels.get(a.city_id), "postal_code": a.postal_code,
                           "address_line": a.address_line, "is_primary": a.is_primary} for a in v.addresses]
        d["contacts"] = [{"type": labels.get(c.contact_type_id), "value": c.value, "label": c.label} for c in v.contacts]
        d["bank_accounts"] = [{"bank": labels.get(b.bank_id), "iban": b.iban, "is_primary": b.is_primary} for b in v.bank_accounts]
    return d


@router.get("/api/vendors")
async def vendors(q: str = ""):
    with db.SessionLocal() as s:
        labels = _labels(s)
        key = lookup.fold_loose(q) if q.strip() else ""
        out = []
        for v in s.scalars(select(Vendor).order_by(Vendor.id.desc())):
            hay = lookup.fold_loose(" ".join(filter(None, [v.vendor_code, v.legal_name, v.trade_name, v.national_id])))
            if not key or key in hay:
                out.append(_vendor(s, v, labels))
        return out[:300]


@router.get("/api/vendors/{vid}")
async def vendor_detail(vid: int):
    with db.SessionLocal() as s:
        v = s.get(Vendor, vid)
        if not v:
            raise HTTPException(404, "فروشنده پیدا نشد")
        return _vendor(s, v, _labels(s), detail=True)


class StatusReq(BaseModel):
    status: str


@router.post("/api/vendors/{vid}/status")
async def vendor_status(vid: int, req: StatusReq):
    if req.status not in ("active", "pending", "inactive", "blocked"):
        raise HTTPException(400, "وضعیت نامعتبر است")
    with db.SessionLocal() as s:
        v = s.get(Vendor, vid)
        if not v:
            raise HTTPException(404, "فروشنده پیدا نشد")
        v.status, v.updated_by = req.status, 1
        pipeline.audit(s, pipeline.Ctx(None, 1, None), "status", "vendor", v.id, {"status": req.status})
        s.commit()
        return {"ok": True, "status": v.status}


class MeReq(BaseModel):
    display_name: str | None = None
    default_chat_model: str | None = None


@router.get("/api/me")
async def me():
    with db.SessionLocal() as s:
        u = s.get(User, 1)
        return {"display_name": u.display_name if u else "", "default_chat_model": db.get_setting(s, "default_chat_model")}


@router.post("/api/me")
async def me_update(req: MeReq):
    with db.SessionLocal() as s:
        if req.display_name is not None and (u := s.get(User, 1)):
            u.display_name = req.display_name.strip()[:100]
        if req.default_chat_model is not None:
            db.set_setting(s, "default_chat_model", req.default_chat_model)
        s.commit()
    return {"ok": True}
