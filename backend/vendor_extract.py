"""Read the vendor (seller) data out of a pre-invoice with code: address, phones, e-mail, web, bank accounts (IBAN).
Only what is in the document; every value is validated, nothing is invented. The name comes from the document structure or
the model and is verified against the text by invoice_parser.merge_header."""
import difflib
import re

from sqlalchemy import select

from backend import lookup
from backend import validators as V
from backend.models import Vendor, VendorBankAccount

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_SITE = re.compile(r"(?:https?://)?www\.[\w.-]+\.[a-z]{2,}(?:/[^\s|]*)?", re.I)
_LANDLINE = re.compile(r"(?<!\d)0[1-8]\d[-\s]?\d{8}(?!\d)")
_MOBILE = re.compile(r"(?<!\d)09\d{9}(?!\d)")
_IBAN_LABELED = re.compile(r"(بانک\s*[\u0600-\u06FF ]{2,30}?)\s*:\s*((?:IR)?[\d ]{24,28}(?:IR)?)", re.I)
_IBAN_BARE = re.compile(r"IR[\d ]{24,28}|(?<!\d)[\d]{24}IR", re.I)


def seller_text(header_text: str) -> str:
    lines = header_text.translate(V._FA_DIGITS).split("\n")
    cut = next((i for i, ln in enumerate(lines) if ln.strip().startswith("خریدار")), None)
    return "\n".join(lines[:cut] if cut is not None else lines)


def split_name(name: str | None):
    if not name:
        return None, None
    n = V.normalize_text(name)
    m = re.match(r"^(.*?)\s*\((.+)\)\s*$", n)
    return (m.group(1).strip(), m.group(2).strip()) if m else (n, None)


def extract_vendor(header_text: str, full_text: str, seller_name: str | None) -> dict:
    sec = seller_text(header_text)
    legal, trade = split_name(seller_name)
    rec = {"legal_name": legal, "trade_name": trade, "national_id": None, "registration_no": None, "economic_code": None,
           "address": {"province": None, "city": None, "postal_code": None, "address_line": None},
           "contacts": [], "bank_accounts": [], "issues": []}
    m = re.search(r"(?:شناسه\s*ملی|کد\s*ملی)\s*:?\s*(\d{10,11})", sec)
    if m:
        rec["national_id"] = m.group(1)
    m = re.search(r"شماره\s*ثبت\s*:?\s*(\d{3,})", sec)
    if m:
        rec["registration_no"] = m.group(1)
    m = re.search(r"کد\s*اقتصادی\s*:?\s*(\d{10,14})", sec)
    if m:
        rec["economic_code"] = m.group(1)
    m = re.search(r"(?:نشانی|آدرس)\s*:\s*(.+)", sec)  # "نشانی: استان,شهر,آدرس ... کد پستی: 1234567890"
    if m:
        line = m.group(1).strip()
        pm = re.search(r"کد\s*پستی\s*:?\s*(\d{10})", line)
        if pm:
            rec["address"]["postal_code"] = pm.group(1)
            line = (line[:pm.start()] + line[pm.end():]).strip(" ،,-")
        parts = [p.strip() for p in re.split(r"[,،]", line) if p.strip()]
        if len(parts) >= 3 and lookup.canonicalize("province", parts[0])["status"] == "exact":
            rec["address"]["province"] = lookup.canonicalize("province", parts[0])["value"]
            ct = lookup.canonicalize("province", parts[1])  # the city is often the provincial capital: طهران -> تهران
            rec["address"]["city"] = ct["value"] if ct["status"] == "exact" else V.normalize_text(parts[1])
            parts = parts[2:]
        rec["address"]["address_line"] = "، ".join(V.normalize_text(p) for p in parts) or None
    seen = set()

    def add(kind, value, label=None):
        if (kind, value) not in seen:
            seen.add((kind, value))
            rec["contacts"].append({"type": kind, "value": value, "label": label})
    for x in _LANDLINE.findall(sec):
        r = V.landline(x)
        if r["ok"]:
            add("landline", r["normalized"])
    for x in _MOBILE.findall(sec):
        add("mobile", x)
    for x in _EMAIL.findall(sec):
        add("email", x.lower())
    for x in _SITE.findall(sec):
        add("website", x.rstrip(".,)").lower())
    accounts, ft = {}, full_text.translate(V._FA_DIGITS)
    for label, raw in _IBAN_LABELED.findall(ft):
        r = V.iban(raw)
        if r["ok"]:
            accounts[r["normalized"]] = V.normalize_text(label)
    for raw in _IBAN_BARE.findall(ft):
        r = V.iban(raw)
        if r["ok"]:
            accounts.setdefault(r["normalized"], None)
    for iban, label in accounts.items():
        r = V.iban(iban)
        rec["bank_accounts"].append({"iban": iban, "bank": r["bank"] or label, "bank_code": r["bank_code"]})
    if not rec["legal_name"]:
        rec["issues"].append("نام فروشنده خوانده نشد؛ در کارت تأیید وارد کنید")
    return rec


def find_vendor(s, rec: dict) -> dict:
    """Is this vendor already in the database? found = same national id / IBAN / name; similar = close name."""
    nid = (rec.get("national_id") or "").strip()
    if nid:
        v = s.scalar(select(Vendor).where(Vendor.national_id == nid))
        if v:
            return {"status": "found", "vendor_id": v.id, "vendor_code": v.vendor_code, "name": v.legal_name, "reason": "هم‌شناسه‌ی ملی"}
    for acc in rec.get("bank_accounts", []):
        a = s.scalar(select(VendorBankAccount).where(VendorBankAccount.iban == acc["iban"]))
        if a:
            v = s.get(Vendor, a.vendor_id)
            return {"status": "found", "vendor_id": v.id, "vendor_code": v.vendor_code, "name": v.legal_name, "reason": "شبای تکراری"}
    names = [x for x in (rec.get("legal_name"), rec.get("trade_name")) if x]
    if names:
        best = None
        for v in s.scalars(select(Vendor)):
            for mine in names:
                for theirs in (v.legal_name, v.trade_name):
                    if not theirs:
                        continue
                    a, b = lookup.fold_loose(mine), lookup.fold_loose(theirs)
                    ratio = 1.0 if a == b else difflib.SequenceMatcher(None, a, b).ratio()
                    if ratio >= 0.85 and (best is None or ratio > best[0]):
                        best = (ratio, v)
        if best:
            ratio, v = best
            return {"status": "found" if ratio == 1.0 else "similar", "vendor_id": v.id, "vendor_code": v.vendor_code,
                    "name": v.legal_name, "reason": "نام یکسان" if ratio == 1.0 else f"نام مشابه ({int(ratio * 100)}٪)"}
    return {"status": "new", "vendor_id": None, "vendor_code": None, "name": None, "reason": ""}
