// End-to-end UI test with jsdom (no browser needed).  Setup: npm install jsdom
// Backend: PM_DB=<temp>, QWEN_URL -> tests.mock_llama, MODELS_DIR with fake .gguf files.
// Usage: node tests/ui_test.js http://127.0.0.1:8000 /path/to/doc.txt   (doc.txt = pre-invoice text with a valid IBAN; python tests/make_ui_doc.py)
const { JSDOM } = require("jsdom");
const fs = require("fs");
const base = process.argv[2], docPath = process.argv[3];
const sleep = ms => new Promise(r => setTimeout(r, ms));
let failed = 0;
const check = (name, ok, extra = "") => { console.log((ok ? "PASS " : "FAIL ") + name, extra); if (!ok) failed++; };
async function until(fn, ms = 20000) { const t0 = Date.now(); while (Date.now() - t0 < ms) { try { if (fn()) return true; } catch (e) {} await sleep(100); } return false; }

(async () => {
  const errors = [];
  const dom = await JSDOM.fromURL(base + "/", {
    runScripts: "dangerously", resources: "usable", pretendToBeVisual: true,
    beforeParse(w) {
      w.TextDecoder = TextDecoder;
      w.addEventListener("error", e => errors.push(e.message));
      w.fetch = async (url, opts = {}) => {
        let body = opts.body;
        if (body && body.constructor.name === "FormData") {
          const fd = new FormData();
          for (const [k, v] of body.entries()) {
            if (typeof v === "string") fd.append(k, v);
            else { const buf = await new Promise(res => { const fr = new w.FileReader(); fr.onload = () => res(Buffer.from(fr.result)); fr.readAsArrayBuffer(v); }); fd.append(k, new Blob([buf]), v.name); }
          }
          body = fd;
        }
        return fetch(new URL(url, base), { ...opts, body, signal: undefined });
      };
    },
  });
  const w = dom.window, d = w.document, $ = id => d.getElementById(id);
  await until(() => $("chatModel") && $("chatModel").options.length > 0);
  check("page loads without script errors", errors.length === 0, errors.join("|"));
  check("the only setting in the chat bar is the model; no OCR/method/ctx options", !$("method") && !$("drawer") && !$("ocrModel") && !$("pdfOpts") && $("chatModel").options.length > 0);
  $("settingsBtn").click(); $("userName").value = "رضا"; $("userName").dispatchEvent(new w.Event("change")); $("settingsClose").click();
  await until(() => d.querySelector(".empty").textContent.includes("سلام رضا جان"));
  check("empty state greets by the saved name", d.querySelector(".empty").textContent.includes("سلام رضا جان"));

  const doc = fs.readFileSync(docPath, "utf8");
  $("input").value = doc; $("send").click();
  check("confirmation card appears", await until(() => d.querySelector(".cf")));
  const rows = [...d.querySelectorAll(".tasks .trow")];
  check("tasks listed live and all ticked", rows.length >= 6 && rows.every(r => r.classList.contains("done")), rows.map(r => r.className).join(","));
  const inputs = [...d.querySelectorAll(".cf .fld input")].map(i => i.value);
  check("form is pre-filled by the app (name, province, city, postal code)", inputs.includes("شرکت نمونه") && inputs.includes("تهران") && inputs.includes("1675619466"), inputs.slice(0, 8).join("|"));
  check("contacts and IBAN extracted", d.querySelectorAll(".cf .crow").length >= 4 && d.querySelector(".cf").textContent.includes("بانک صادرات ایران"));
  check("invoice summary with verified totals", d.querySelector(".cf").textContent.includes("22,000") && d.querySelector(".cf").textContent.includes("حساب‌های پیش‌فاکتور تأیید شد"));

  const ibanInput = [...d.querySelectorAll(".cf .crow input")].pop();
  const good = ibanInput.value; ibanInput.value = good.slice(0, -1) + ((+good.slice(-1) + 1) % 10); ibanInput.dispatchEvent(new w.Event("input"));
  $("okBtn").click();
  check("wrong IBAN shown as an error and nothing is saved", await until(() => !d.querySelector(".cf .errs").hidden && d.querySelector(".cf .errs").textContent.includes("رقم کنترل")));
  ibanInput.value = good; ibanInput.dispatchEvent(new w.Event("input"));

  $("okBtn").click();
  check("save tasks run and the vendor is registered", await until(() => [...d.querySelectorAll(".msg.assistant")].some(m => m.textContent.includes("فروشنده ثبت شد: V-0001"))));
  const rows2 = [...([...d.querySelectorAll(".tasks")].find(t => t.textContent.includes("ثبت در بانک اطلاعاتی")) || d).querySelectorAll(".trow")];
  check("save tasks all ticked (vendor, address, contacts, banks, audit)", rows2.length >= 5 && rows2.every(r => r.classList.contains("done")), rows2.map(r => r.className).join(","));
  check("confirmation card removed after saving", !d.querySelector(".cf"));

  $("navVendors").click();
  check("vendor listed in the vendors view", await until(() => d.querySelector("#view-vendors .vt tr.row") && d.querySelector("#view-vendors").textContent.includes("V-0001")));
  d.querySelector("#view-vendors .vt tr.row").click();
  check("vendor detail shows address, contacts and bank", await until(() => { const t = $("view-vendors").textContent; return t.includes("تهران") && t.includes("بانک صادرات ایران") && t.includes("در انتظار تأیید"); }));
  [...d.querySelectorAll("#view-vendors button")].find(b => b.textContent.includes("تأیید فروشنده")).click();
  check("approving the vendor makes it active", await until(() => $("view-vendors").textContent.includes("فعال")));
  $("navChat").click();

  const file = new w.File([doc], "invoice.txt", { type: "text/plain" });
  w.processInput({ file });
  check("dropped file: existing vendor recognised", await until(() => d.querySelector(".cf") && d.querySelector(".cf .banner.ok") && d.querySelector(".cf .banner.ok").textContent.includes("V-0001")));
  check("dropped file is listed in the files panel", $("fileList").textContent.includes("invoice.txt") && $("app").classList.contains("files-open"));
  [...d.querySelectorAll(".cf button")].find(b => b.textContent === "لغو").click();
  await until(() => !d.querySelector(".cf"));

  $("input").value = "ارزش افزوده چقدر شد؟"; $("send").click();
  check("VAT question answered by code", await until(() => [...d.querySelectorAll(".msg.assistant")].some(m => m.textContent.includes("ارزش افزوده (مالیات): 2,000"))));
  $("input").value = "سلام"; $("send").click();
  check("ordinary chat reaches the model", await until(() => [...d.querySelectorAll(".msg.assistant")].some(m => m.textContent.includes("پاسخ آزمایشی"))));
  check("version shown", await until(() => $("ver").textContent.includes("v0.")), $("ver").textContent);

  $("sideBtn").click();
  check("collapsed sidebar hides chat history text", $("app").classList.contains("collapsed") && w.getComputedStyle($("chats")).display === "none");
  $("sideBtn").click();
  $("themeBtn").click();
  check("dark theme toggles", d.documentElement.dataset.theme === "dark");
  await sleep(900);
  check("conversation saved in the browser", JSON.parse(w.localStorage.getItem("pm_chats") || "[]").some(c => c.msgs.some(m => m.text === "سلام")));
  console.log(failed ? `\n${failed} FAILED` : "\nALL OK");
  process.exit(failed ? 1 : 0);
})().catch(e => { console.error("CRASH", e); process.exit(2); });
