"""The automatic pipeline: attached file or pasted text -> reading -> document type -> extraction -> proposal waiting for
the user's confirmation -> (after confirmation) database tasks. Every step is reported as a task event for the live task list.
The user is asked only one thing: "is this extracted data correct?" (and only if no reading method is available: for the text)."""
import asyncio
import hashlib
import json
import re
import time
from pathlib import Path

from sqlalchemy import select

from backend import db, lookup
from backend import validators as V
from backend.doc_classifier import classify
from backend.invoice_parser import guess_seller, merge_header, parse_proforma
from backend.models import (AuditLog, LookupAlias, LookupValue, PendingAction, StoredFile, Vendor, VendorAddress,
                            VendorBankAccount, VendorContact, now)
from backend.vendor_extract import extract_vendor, find_vendor

SYSTEM_TASK = "تو دستیار دقیق تدارکات هستی. فقط طبق دستور پاسخ بده و هیچ عددی را حدس نزن."
HEADER_PROMPT = "متن زیر سربرگ یک پیش‌فاکتور فارسی است. فروشنده شرکتی است که پیش‌فاکتور را صادر کرده و نامش بالای سند و قبل از بخش «خریدار» آمده؛ خریدار نامی است که بعد از برچسب «خریدار» می‌آید. فقط یک JSON فشرده در یک خط با دو کلید seller و buyer برگردان و نام‌ها را دقیقاً مثل متن کپی کن. اگر مطمئن نیستی null بگذار:"
PROFORMA_FULL_PROMPT = "متن زیر یک پیش‌فاکتور فارسی است؛ ستون‌های جدول با | جدا شده‌اند. فقط یک JSON فشرده در یک خط (بدون فاصله اضافه و بدون توضیح) با این کلیدها برگردان: seller, buyer, number, date, currency, items[{row,code,name,qty,unit,sub_qty,sub_unit,unit_price,total}], total_before_tax, tax, grand_total, payment_terms, delivery_time, validity. قواعد: qty و unit همان «مقدار اصلی» و واحد آن هستند و فی (unit_price) به ازای همین واحد اصلی است؛ «مقدار فرعی» و «واحد فرعی» را در sub_qty و sub_unit بنویس. کد کالا را در code بگذار و داخل name تکرار نکن. همه اعداد را بدون ویرگول و به‌صورت عدد بنویس. مقدار نامشخص را null بگذار. هیچ عددی را حدس نزن و خودت محاسبه نکن:"


def T(id_, title, status, detail=""):
    return {"type": "task", "id": id_, "title": title, "status": status, "detail": detail}


class Ctx:
    def __init__(self, client, user_id, uploads):
        self.client, self.user_id, self.uploads = client, user_id, uploads


def detect_kind(data: bytes, name: str):
    n = name.lower()
    if data[:4] == b"%PDF" or n.endswith(".pdf"):
        return "pdf"
    if n.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")) or data[:8].startswith((b"\x89PNG", b"\xff\xd8")):
        return "image"
    if n.endswith((".txt", ".csv", ".md")):
        return "text"
    return None


def save_file(s, ctx, data: bytes, name: str) -> int:
    sha = hashlib.sha256(data).hexdigest()
    row = s.scalar(select(StoredFile).where(StoredFile.sha256 == sha))
    if row:
        return row.id
    stored = f"{time.strftime('%Y%m%d-%H%M%S')}_{sha[:8]}_{Path(name).name}"
    (ctx.uploads / stored).write_bytes(data)
    row = StoredFile(original_name=name, stored_name=stored, size=len(data), sha256=sha, created_by=ctx.user_id)
    s.add(row)
    s.commit()
    return row.id


async def ensure_model(ctx, role, res):
    """Make sure the chat or OCR server is running, loading it if needed. Sets res['ok']. Yields task events."""
    key, title = ("qwen", "بارگذاری مدل چت") if role == "chat" else ("ocr", "بارگذاری مدل OCR")
    h = (await ctx.client.get("/api/health")).json()
    if h[key]["ok"]:
        res["ok"] = True
        return
    st = (await ctx.client.get("/api/models")).json()
    state = st["servers"][role]["state"]
    if state in ("stopped", "failed", "external"):
        body = None
        if role == "chat":
            with db.SessionLocal() as s:
                want = db.get_setting(s, "default_chat_model")
            files = [m["file"] for m in st["chat"]]
            pick = want if want in files else (files[0] if files else None)
            body = {"model": pick} if pick else None
        else:
            cands = [m["file"] for m in st["ocr"] if re.search(r"dots|ocr", m["file"], re.I)]
            mm = [m["file"] for m in st["mmproj"]]
            mm_pick = next((x for x in mm if re.search(r"dots|ocr", x, re.I)), mm[0] if mm else None)
            body = {"model": cands[0], "mmproj": mm_pick, "ctx": 8192} if cands and mm_pick else None
        if not body:
            res.update(ok=False, why="مدلی در پوشه models پیدا نشد")
            yield T(f"load_{role}", title, "failed", res["why"])
            return
        yield T(f"load_{role}", title, "running", body["model"])
        r = await ctx.client.post("/api/models/load", json={"role": role, "unload_other": True, **body})
        if r.status_code != 200:
            res.update(ok=False, why=r.text[:150])
            yield T(f"load_{role}", title, "failed", res["why"])
            return
    t0, last = time.time(), 0
    while time.time() - t0 < 900:
        s_ = (await ctx.client.get("/api/models")).json()["servers"][role]
        if s_["state"] == "ready":
            res["ok"] = True
            yield T(f"load_{role}", title, "done", f"{s_.get('load_s') or int(time.time() - t0)} ثانیه")
            return
        if s_["state"] == "failed":
            res.update(ok=False, why="مدل بالا نیامد")
            yield T(f"load_{role}", title, "failed", "مدل بالا نیامد (لاگ: logs/llama_" + role + ".log)")
            return
        if time.time() - last > 3:
            last = time.time()
            yield T(f"load_{role}", title, "running", f"{int(time.time() - t0)} ثانیه")
        await asyncio.sleep(2)
    res.update(ok=False, why="زمان بارگذاری تمام شد")
    yield T(f"load_{role}", title, "failed", res["why"])


async def ocr_text(ctx, data, name, engine):
    out = []
    async with ctx.client.stream("POST", "/api/ocr", files={"file": (name, data)},
                                 data={"engine": engine, "mode": "ocr", "pages": "1-3", "max_tokens": "1024"}, timeout=None) as r:
        async for line in r.aiter_lines():
            if line.strip():
                ev = json.loads(line)
                if ev["type"] == "page":
                    out.append(ev["text"])
                elif ev["type"] == "error":
                    return None, ev["message"]
    return "\n\n".join(out), None


async def ask_header(ctx, header_text):
    body = {"messages": [{"role": "system", "content": SYSTEM_TASK}, {"role": "user", "content": HEADER_PROMPT + "\n\n---\n" + header_text}],
            "max_tokens": 200, "temperature": 0.1}
    text = ""
    async with ctx.client.stream("POST", "/api/chat", json=body, timeout=None) as r:
        async for line in r.aiter_lines():
            if line.startswith("data:"):
                ev = json.loads(line[5:])
                if ev.get("type") == "delta":
                    text += ev["text"]
    a = text.find("{")
    if a < 0:
        return {}
    b = text.rfind("}")
    for cand in (text[a:b + 1] if b > a else "", text[a:] + "}"):
        try:
            return json.loads(cand)
        except (json.JSONDecodeError, ValueError):
            continue
    return {}


async def run(ctx, data, filename, text, replace_action=None):
    from backend import main as m
    s = db.SessionLocal()
    try:
        if replace_action:
            old = s.get(PendingAction, replace_action)
            if old and old.status == "pending":
                old.status, old.resolved_at = "cancelled", now()
                s.commit()
        file_id, doc_text = None, None
        yield T("input", "دریافت ورودی", "running")
        await asyncio.sleep(0.2)
        if data is not None:
            kind = detect_kind(data, filename)
            if not kind:
                yield T("input", "دریافت ورودی", "failed", "نوع فایل پشتیبانی نمی‌شود (PDF، تصویر یا متن)")
                return
            file_id = save_file(s, ctx, data, filename)
            yield T("input", "دریافت ورودی", "done", f"{filename} · {max(1, len(data) // 1024)} KB")
            if kind == "text":
                doc_text = data.decode("utf-8", "replace")
            elif kind == "pdf":
                items, _ = await asyncio.to_thread(m.load_pages, data, filename, "1-5", "auto", 20, "layout")
                texts = [it["text"] for it in items if it["text"] is not None]
                if texts:
                    doc_text = "\n".join(texts)
                    yield T("kind", "تشخیص نوع فایل", "done", f"PDF متنی ({len(texts)} صفحه با لایه‌ی متنی)")
                    yield T("read", "خواندن لایه‌ی متنی (راست‌به‌چپ و ستون‌ها)", "running")
                    await asyncio.sleep(0.2)
                    yield T("read", "خواندن لایه‌ی متنی (راست‌به‌چپ و ستون‌ها)", "done", f"{len(doc_text)} کاراکتر")
            if doc_text is None and kind in ("pdf", "image"):
                yield T("kind", "تشخیص نوع فایل", "done", "اسکن یا عکس؛ نیاز به OCR")
                engine, res = None, {}
                async for ev in ensure_model(ctx, "ocr", res):
                    yield ev
                if res.get("ok"):
                    engine = "dots"
                elif m.paddle.installed():
                    engine = "paddle"
                if engine is None:
                    yield {"type": "need_text", "message": "برای خواندن این فایل مدل OCR در دسترس نیست. متن فایل را (مثلاً با Google Lens) در چت بچسبانید."}
                    return
                yield T("read", f"خواندن متن با OCR ({'مدل بینایی' if engine == 'dots' else 'PaddleOCR'})", "running", "ممکن است چند دقیقه طول بکشد")
                doc_text, err = await ocr_text(ctx, data, filename, engine)
                if err or not (doc_text or "").strip():
                    yield T("read", "خواندن متن با OCR", "failed", err or "متنی خوانده نشد")
                    yield {"type": "need_text", "message": "OCR متنی نخواند. متن فایل را در چت بچسبانید."}
                    return
                yield T("read", "خواندن متن با OCR", "done", f"{len(doc_text)} کاراکتر")
        else:
            doc_text = text
            yield T("input", "دریافت ورودی", "done", f"متن چسبانده‌شده · {len(text)} کاراکتر")
        c = classify(doc_text)
        yield T("classify", "تشخیص نوع سند", "running")
        await asyncio.sleep(0.2)
        if c["type"] == "other" and data is None:
            yield {"type": "not_document"}
            return
        yield T("classify", "تشخیص نوع سند", "done", f"{c['label']}" + (f" · اطمینان {int(c['confidence'] * 100)}٪" if c["confidence"] else ""))
        if c["type"] != "proforma":
            yield {"type": "result", "kind": c["type"], "label": c["label"], "text": doc_text,
                   "note": "ثبت خودکار این نوع سند هنوز ساخته نشده؛ متن استخراج شد و می‌توانید درباره‌اش از من بپرسید."}
            return
        yield T("table", "خواندن جدول اقلام (با کد و بررسی حساب)", "running")
        p = await asyncio.to_thread(parse_proforma, doc_text)
        if not p["items"]:
            yield T("table", "خواندن جدول اقلام", "failed", "ردیفی که «تعداد × فی = مبلغ» داشته باشد پیدا نشد")
            yield {"type": "result", "kind": "proforma", "label": c["label"], "text": doc_text, "note": "جدول اقلام خوانده نشد؛ متن را بررسی کنید."}
            return
        yield T("table", "خواندن جدول اقلام (با کد و بررسی حساب)", "done", f"{len(p['items'])} ردیف" + (" · حساب‌ها تأیید شد" if not p["problems"] else " · هشدار دارد"))
        hdr, guess = {}, guess_seller(p["header_text"])
        chat_ready = (await ctx.client.get("/api/health")).json()["qwen"]["ok"]
        if chat_ready or not guess:  # use the language model when it is already running (or when the structure gives no name)
            res = {}
            if not chat_ready:
                async for ev in ensure_model(ctx, "chat", res):
                    yield ev
            yield T("header", "خواندن نام فروشنده", "running")
            if chat_ready or res.get("ok"):
                hdr = await ask_header(ctx, p["header_for_model"] or p["header_text"])
        else:
            yield T("header", "خواندن نام فروشنده", "running")
        chk = merge_header(hdr, p["header_text"], doc_text)
        how = "مدل زبانی"
        if not chk["header"]["seller"] and guess:  # model not available / answer rejected: use the document structure
            chk = merge_header({**hdr, "seller": guess}, p["header_text"], doc_text)
            how = "ساختار سند"
        seller = chk["header"]["seller"]
        yield T("header", "خواندن نام فروشنده", "done" if seller else "failed", f"{seller} ({how})" if seller else "خوانده نشد؛ در کارت تأیید وارد کنید")
        rec = extract_vendor(p["header_text"], doc_text, seller)
        yield T("vendor", "استخراج اطلاعات فروشنده (نشانی، تماس، حساب‌های بانکی)", "done",
                f"{len(rec['contacts'])} تماس · {len(rec['bank_accounts'])} حساب" + (" · نشانی" if rec["address"]["address_line"] else ""))
        match = find_vendor(s, rec)
        yield T("match", "جست‌وجوی فروشنده در بانک اطلاعاتی", "done",
                {"found": f"موجود است: {match['vendor_code']} ({match['reason']})", "similar": f"مشابه: {match['vendor_code']} ({match['reason']})",
                 "new": "هنوز ثبت نشده"}[match["status"]])
        invoice = {**chk["header"], "items": p["items"], "total_before_tax": p["totals"]["total_before_tax"],
                   "tax": p["totals"]["tax"], "grand_total": p["totals"]["grand_total"]}
        payload = {"vendor": {k: rec[k] for k in ("legal_name", "trade_name", "national_id", "economic_code", "registration_no")},
                   "address": rec["address"], "contacts": rec["contacts"], "bank_accounts": rec["bank_accounts"],
                   "use_existing_id": match["vendor_id"] if match["status"] == "found" else None}
        act = PendingAction(user_id=ctx.user_id, kind="register_vendor", payload_json=json.dumps(payload, ensure_ascii=False), source_file_id=file_id)
        s.add(act)
        s.commit()
        yield {"type": "confirm", "action_id": act.id, "payload": payload, "match": match, "invoice": invoice, "text": doc_text,
               "warnings": [*chk["warnings"], *p["problems"], *rec["issues"]]}
    finally:
        s.close()


_EMAIL_OK = re.compile(r"^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$")


def validate_payload(s, payload, target_id):
    errs = []
    v = payload.get("vendor", {})
    if not (v.get("legal_name") or "").strip():
        errs.append({"field": "vendor.legal_name", "message": "نام رسمی فروشنده لازم است"})
    if (v.get("national_id") or "").strip():
        r = V.national_id(v["national_id"])
        if not r["ok"]:
            errs.append({"field": "vendor.national_id", "message": r["errors"][0]})
        else:
            v["national_id"] = r["normalized"]
            other = s.scalar(select(Vendor).where(Vendor.national_id == r["normalized"]))
            if other and other.id != target_id:
                errs.append({"field": "vendor.national_id", "message": f"این شناسه‌ی ملی برای فروشنده‌ی {other.vendor_code} ثبت شده است"})
    a = payload.get("address") or {}
    if (a.get("postal_code") or "").strip():
        r = V.postal_code(a["postal_code"])
        if r["ok"]:
            a["postal_code"] = r["normalized"]
        else:
            errs.append({"field": "address.postal_code", "message": r["errors"][0]})
    for i, c in enumerate(payload.get("contacts") or []):
        val = (c.get("value") or "").strip()
        if not val:
            continue
        if c["type"] in ("landline", "fax"):
            r = V.landline(val)
        elif c["type"] in ("mobile", "whatsapp"):
            r = V.mobile(val)
        elif c["type"] == "email":
            r = {"ok": bool(_EMAIL_OK.match(val)), "normalized": val.lower(), "errors": ["ایمیل معتبر نیست"]}
        else:
            r = {"ok": True, "normalized": val.lower(), "errors": []}
        if r["ok"]:
            c["value"] = r["normalized"]
        else:
            errs.append({"field": f"contacts.{i}", "message": f"{val}: {r['errors'][0]}"})
    seen = set()
    for i, b in enumerate(payload.get("bank_accounts") or []):
        r = V.iban(b.get("iban", ""))
        if not r["ok"]:
            errs.append({"field": f"bank_accounts.{i}", "message": f"{b.get('iban')}: {r['errors'][0]}"})
            continue
        b["iban"], b["bank"], b["bank_code"] = r["normalized"], r["bank"] or b.get("bank"), r["bank_code"]
        if r["normalized"] in seen:
            errs.append({"field": f"bank_accounts.{i}", "message": "شبا تکراری است"})
        seen.add(r["normalized"])
        ex = s.scalar(select(VendorBankAccount).where(VendorBankAccount.iban == r["normalized"]))
        if ex and ex.vendor_id != target_id:
            errs.append({"field": f"bank_accounts.{i}", "message": f"این شبا برای فروشنده‌ی دیگری ثبت شده است ({s.get(Vendor, ex.vendor_id).vendor_code})"})
    return errs


def canon_lookup(s, list_key, text, parent_id=None, create=False):
    q = select(LookupValue).where(LookupValue.list_key == list_key, LookupValue.is_active.is_(True))
    if parent_id:
        q = q.where(LookupValue.parent_id == parent_id)
    rows = s.scalars(q).all()
    by_id = {r.id: r for r in rows}
    entries = {r.label: [] for r in rows}
    for al in s.scalars(select(LookupAlias).where(LookupAlias.list_key == list_key)):
        if al.lookup_value_id in by_id:
            entries[by_id[al.lookup_value_id].label].append(al.alias)
    c = lookup.canonicalize(list_key if list_key != "city" else "__none__", text, extra=entries)
    if c["status"] == "exact":
        return next((r for r in rows if r.label == c["value"]), None)
    return db.add_lookup(s, list_key, V.normalize_text(text), parent_id=parent_id) if create else None


def audit(s, ctx, action, entity, entity_id, detail=None):
    s.add(AuditLog(user_id=ctx.user_id, action=action, entity=entity, entity_id=entity_id, detail_json=json.dumps(detail, ensure_ascii=False) if detail else None))


async def confirm(ctx, action_id, payload):
    s = db.SessionLocal()
    try:
        act = s.get(PendingAction, action_id)
        if not act or act.status != "pending":
            yield {"type": "error", "message": "این درخواست دیگر معتبر نیست"}
            return
        target = payload.get("use_existing_id")
        errs = validate_payload(s, payload, target)
        if errs:
            yield {"type": "invalid", "errors": errs}
            return
        v, a = payload["vendor"], payload.get("address") or {}
        try:
            yield T("vendor", "ثبت فروشنده" if not target else "به‌روزرسانی فروشنده‌ی موجود", "running")
            await asyncio.sleep(0.35)
            if target:
                ven = s.get(Vendor, target)
                for k in ("trade_name", "national_id", "economic_code", "registration_no"):
                    if not getattr(ven, k) and (v.get(k) or "").strip():
                        setattr(ven, k, v[k].strip())
                ven.updated_by = ctx.user_id
            else:
                ven = Vendor(legal_name=v["legal_name"].strip(), trade_name=(v.get("trade_name") or "").strip() or None,
                             national_id=(v.get("national_id") or "").strip() or None, economic_code=(v.get("economic_code") or "").strip() or None,
                             registration_no=(v.get("registration_no") or "").strip() or None, status="pending", created_by=ctx.user_id)
                s.add(ven)
                s.flush()
                ven.vendor_code = f"V-{ven.id:04d}"
            audit(s, ctx, "update" if target else "create", "vendor", ven.id, {"legal_name": ven.legal_name})
            yield T("vendor", "ثبت فروشنده" if not target else "به‌روزرسانی فروشنده‌ی موجود", "done", f"{ven.vendor_code} · {ven.legal_name}")
            n_addr = n_con = n_bank = 0
            if (a.get("address_line") or "").strip():
                yield T("address", "ثبت نشانی", "running")
                await asyncio.sleep(0.3)
                prov = canon_lookup(s, "province", a["province"]) if a.get("province") else None
                city = canon_lookup(s, "city", a["city"], parent_id=prov.id if prov else None, create=True) if a.get("city") and prov else None
                key = lookup.fold_loose(a["address_line"])
                if not any(lookup.fold_loose(x.address_line) == key for x in ven.addresses):
                    s.add(VendorAddress(vendor_id=ven.id, province_id=prov.id if prov else None, city_id=city.id if city else None,
                                        postal_code=a.get("postal_code") or None, address_line=a["address_line"].strip(),
                                        is_primary=not ven.addresses, created_by=ctx.user_id))
                    n_addr = 1
                yield T("address", "ثبت نشانی", "done", "۱ نشانی" if n_addr else "نشانی از قبل ثبت بود")
            if payload.get("contacts"):
                yield T("contacts", "ثبت اطلاعات تماس", "running")
                await asyncio.sleep(0.3)
                for c in payload["contacts"]:
                    if not (c.get("value") or "").strip():
                        continue
                    ct = s.scalar(select(LookupValue).where(LookupValue.list_key == "contact_type", LookupValue.code == c["type"]))
                    if ct and not any(x.value == c["value"] and x.contact_type_id == ct.id for x in ven.contacts):
                        s.add(VendorContact(vendor_id=ven.id, contact_type_id=ct.id, value=c["value"], label=c.get("label"), created_by=ctx.user_id))
                        n_con += 1
                yield T("contacts", "ثبت اطلاعات تماس", "done", f"{n_con} مورد")
            if payload.get("bank_accounts"):
                yield T("banks", "ثبت حساب‌های بانکی", "running")
                await asyncio.sleep(0.3)
                for b in payload["bank_accounts"]:
                    if any(x.iban == b["iban"] for x in ven.bank_accounts):
                        continue
                    bank = s.scalar(select(LookupValue).where(LookupValue.list_key == "bank", LookupValue.code == b.get("bank_code"))) if b.get("bank_code") else None
                    if not bank and b.get("bank"):
                        bank = canon_lookup(s, "bank", b["bank"], create=True)
                    s.add(VendorBankAccount(vendor_id=ven.id, bank_id=bank.id if bank else None, iban=b["iban"], holder_name=b.get("holder_name"),
                                            is_primary=not ven.bank_accounts and n_bank == 0, created_by=ctx.user_id))
                    n_bank += 1
                yield T("banks", "ثبت حساب‌های بانکی", "done", f"{n_bank} حساب")
            yield T("audit", "ثبت در سوابق تغییرات", "running")
            await asyncio.sleep(0.25)
            act.status, act.resolved_at = "done", now()
            act.result_json = json.dumps({"vendor_id": ven.id, "vendor_code": ven.vendor_code}, ensure_ascii=False)
            s.commit()
            yield T("audit", "ثبت در سوابق تغییرات", "done")
            yield {"type": "done", "vendor_id": ven.id, "vendor_code": ven.vendor_code, "name": ven.legal_name, "status": ven.status,
                   "added": {"addresses": n_addr, "contacts": n_con, "bank_accounts": n_bank}, "updated": bool(target)}
        except Exception as e:  # noqa: BLE001
            s.rollback()
            act.status = "failed"
            s.commit()
            yield T("vendor", "ثبت فروشنده", "failed", f"{type(e).__name__}: {str(e)[:150]}")
            yield {"type": "error", "message": "ثبت انجام نشد؛ هیچ تغییری در دیتابیس اعمال نشد."}
    finally:
        s.close()
