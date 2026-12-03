"""End-to-end flow with the database: text -> pipeline -> confirmation -> vendor saved.
Backend must run with PM_DB=<temp db>, QWEN_URL pointing at tests.mock_llama (answers the header prompt).
Usage: python tests/test_flow.py [http://127.0.0.1:8000]"""
import json, os, sys
import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
c = httpx.Client(base_url=BASE, timeout=60)

def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name, extra)
    if not ok:
        sys.exit(1)

def stream(path, **kw):
    with c.stream("POST", path, **kw) as r:
        assert r.status_code == 200, r.text
        return [json.loads(l) for l in r.iter_lines() if l.strip()]

def make_iban(bank, acct19):
    num = int("".join(str(int(ch, 36)) for ch in bank + acct19 + "IR00"))
    return "IR" + f"{98 - num % 97:02d}" + bank + acct19

def sample_text():
    fx = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "proforma_layout.txt"), encoding="utf-8").read()
    fx = fx.replace("تلفن/ نمابر: ثابت: 021-1234", "تلفن/ نمابر: ثابت: 021-12345678").replace("نشانی: تهران، خیابان نمونه کد پستی: 1234567890", "نشانی: تهران,طهران,خیابان نمونه، پلاک 5 کد پستی: 1675619466\nوب سایت: www.sample-steel.ir   ایمیل: info@sample-steel.ir")
    return fx.replace("بانک نمونه: IR000000000000000000000000", f"بانک صادرات: {make_iban('019', '0000000000000123456')}")

if __name__ == "__main__":
    IB = make_iban("019", "0000000000000123456")
    fx = sample_text()
    evs = stream("/api/run", data={"text": fx})
    tasks = {e["id"]: e for e in evs if e["type"] == "task"}
    conf = next(e for e in evs if e["type"] == "confirm")
    check("tasks reported live with done status", all(tasks[k]["status"] == "done" for k in ("input", "classify", "table", "header", "vendor", "match")), {k: v["status"] for k, v in tasks.items()})
    p = conf["payload"]
    check("seller name verified against the document", p["vendor"]["legal_name"] == "شرکت نمونه", p["vendor"])
    check("address: province and city standardised (طهران -> تهران)", p["address"]["province"] == "تهران" and p["address"]["city"] == "تهران" and p["address"]["postal_code"] == "1675619466", p["address"])
    check("contacts read by code", {x["type"] for x in p["contacts"]} == {"landline", "email", "website"}, p["contacts"])
    check("IBAN valid and bank detected", p["bank_accounts"][0]["iban"] == IB and p["bank_accounts"][0]["bank"] == "بانک صادرات ایران", p["bank_accounts"])
    check("new vendor (not in the database yet)", conf["match"]["status"] == "new")
    check("invoice summary and verified totals", conf["invoice"]["grand_total"] == 22000 and conf["invoice"]["number"] == "1001")
    bad = json.loads(json.dumps(p)); bad["bank_accounts"][0]["iban"] = IB[:-1] + str((int(IB[-1]) + 1) % 10)
    evs = stream(f"/api/actions/{conf['action_id']}/confirm", json={"payload": bad})
    check("wrong IBAN is rejected before anything is saved", evs[-1]["type"] == "invalid" and "رقم کنترل" in evs[-1]["errors"][0]["message"], evs[-1])
    check("nothing saved yet", c.get("/api/vendors").json() == [])
    evs = stream(f"/api/actions/{conf['action_id']}/confirm", json={"payload": p})
    done = evs[-1]
    check("tasks ticked and vendor saved", done["type"] == "done" and done["vendor_code"] == "V-0001" and done["added"] == {"addresses": 1, "contacts": 3, "bank_accounts": 1}, done)
    last = {}
    for e in evs:
        if e["type"] == "task":
            last[e["id"]] = e["status"]
    check("every task finished (each went running -> done)", set(last.values()) == {"done"} and {"vendor", "address", "contacts", "banks", "audit"} <= set(last), last)
    v = c.get("/api/vendors/1").json()
    check("saved with canonical lookups", v["status"] == "pending" and v["addresses"][0]["province"] == "تهران" and v["addresses"][0]["city"] == "تهران" and v["bank_accounts"][0]["bank"] == "بانک صادرات ایران" and len(v["contacts"]) == 3, v)
    check("vendor listed and searchable", len(c.get("/api/vendors", params={"q": "نمونه"}).json()) == 1 and c.get("/api/vendors", params={"q": "ناموجود"}).json() == [])
    evs = stream("/api/run", data={"text": fx})
    conf2 = next(e for e in evs if e["type"] == "confirm")
    check("same vendor is found the second time", conf2["match"]["status"] == "found" and conf2["match"]["vendor_code"] == "V-0001" and conf2["payload"]["use_existing_id"] == 1, conf2["match"])
    done2 = stream(f"/api/actions/{conf2['action_id']}/confirm", json={"payload": conf2["payload"]})[-1]
    check("updating adds nothing twice", done2["type"] == "done" and done2["updated"] and done2["added"] == {"addresses": 0, "contacts": 0, "bank_accounts": 0}, done2)
    check("still one vendor", len(c.get("/api/vendors").json()) == 1)
    evs = stream(f"/api/actions/{conf2['action_id']}/confirm", json={"payload": p})
    check("a finished proposal cannot be confirmed again", evs[-1]["type"] == "error")
    evs = stream("/api/run", data={"text": "سلام، حالت چطور است؟ امروز هوا خوب است"})
    check("ordinary text is not treated as a document", evs[-1]["type"] == "not_document")
    check("approve vendor", c.post("/api/vendors/1/status", json={"status": "active"}).json()["status"] == "active")
    c.post("/api/me", json={"display_name": "رضا"})
    check("user name saved", c.get("/api/me").json()["display_name"] == "رضا")
    print("ALL OK")
