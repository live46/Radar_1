# -*- coding: utf-8 -*-
"""ui2.py - کارت‌های رابط کاربری موتور جدید (پیشنهاد سهام، یادگیری، بک‌تست، کیفیت داده)."""
import json
from html import escape

import engine
import feeds
import ml
import signals as sg
import strategy


def fmt(x, d=0):
    return "{:,.{}f}".format(x, d)


def pct(x, d=1):
    return "%+.*f%%" % (d, x * 100)


def _job_line(c):
    m = engine.sget(c, "job_msg")
    run = " (در حال اجرا…)" if strategy.JOB["running"] else ""
    return "<p><small>وضعیت کار پس‌زمینه: %s%s</small></p>" % (escape(m), run) if m else ""


# ---------------- پیشنهاد سهام ----------------
def signals_html(c, s):
    rows = c.execute("SELECT * FROM signals ORDER BY (note='') DESC, validated DESC, prob DESC, score DESC").fetchall()
    day = engine.sget(c, "signals_ts")
    head = "<div class=card><h2>پیشنهاد سهام (موتور استراتژی)%s</h2>" % (
        " <small>(<bdi dir=ltr>%s</bdi>)</small>" % day[:16].replace("T", " ") if day else "")
    if not day:
        return head + "هنوز اجرا نشده. دکمهٔ Run را بزن.</div>"
    keep = [r for r in rows if not r["note"]]
    rej = [r for r in rows if r["note"]]
    body = ""
    for r in keep:
        p = ("%.0f%%" % (r["prob"] * 100)) + ("" if r["validated"] else "؟") if r["prob"] is not None else "-"
        body += ("<tr><td><b>%s</b></td><td>%s</td><td dir=ltr>%s %.0f (%s%%)</td><td dir=ltr>%s</td>"
                 "<td dir=ltr>%s</td><td dir=ltr>%s</td><td dir=ltr>%s</td><td dir=ltr>%.1f%%</td><td dir=ltr>%.1f</td></tr>" % (
                     escape(r["symbol"]), sg.SETUP_TITLES.get(r["setup"], r["setup"]), r["grade"], r["score"],
                     fmt(r["coverage"]), p, fmt(r["entry"]), fmt(r["stop"]), fmt(r["t1"]), r["risk_pct"] * 100, r["units"]))
    if not body:
        body = "<tr><td colspan=9>امروز سیگنال تأییدشده‌ای نیست؛ صندوق بمان.</td></tr>"
    out = head + ("<div style='overflow-x:auto'><table><tr><td>نماد</td><td>الگو</td><td>امتیاز (پوشش)</td><td>احتمال ML</td>"
                  "<td>ورود≈</td><td>حد ضرر</td><td>هدف ۱</td><td>ریسک</td><td>واحد</td></tr>%s</table></div>" % body)
    if rej:
        out += "<small>رد شده: %s</small><br>" % "؛ ".join("%s (%s)" % (escape(r["symbol"]), escape(r["note"])) for r in rej[:6])
    q = engine.sget(c, "v2_skipped")
    if q:
        out += "<small>%s</small><br>" % escape(q)
    out += ("<small>ورود: فردا با قیمت بازگشایی (قیمت «ورود≈» مرجع سیگنال است). خروج: حد ضرر؛ فروش ۴۰٪ در هدف ۱ و سپس حد ضرر "
            "سر‌به‌سر با دنبال‌کردن؛ هدف نهایی ۳R؛ توقف زمانی ۱۰ کندل. «؟» کنار احتمال یعنی مدل هنوز «تأییدنشده» است و فقط نمایشی است. "
            "این‌ها پیشنهاد آزمایشی‌اند، نه توصیهٔ مالی.</small></div>")
    return out


# ---------------- یادگیری ----------------
def ml_html(c, s):
    out = "<div class=card><h2>یادگیری ماشین و اصلاح خودکار</h2>"
    sh, n = strategy.shrink_state(c)
    out += ("<p>اصلاح خودکار از معامله‌های مجازی بسته: %s (ضریب %.2f؛ هر چه کمتر از ۱ باشد یعنی مدل بیش‌ازحد خوش‌بین بوده و "
            "احتمال‌ها کوچک می‌شوند. حداقل ۲۰ معاملهٔ بسته لازم است؛ فعلاً %d)</p>" % ("فعال" if n >= 20 else "هنوز غیرفعال", sh, n))
    for kind, title in (("stock", "سهام"), ("gold", "طلا"), ("dollar", "دلار")):
        m = strategy.load_model(c, kind)
        if not m:
            out += "<h3>%s</h3><p>هنوز آموزش ندیده.</p>" % title
            continue
        mod, rep = m["model"], m.get("report", {})
        val = mod.get("validated")
        out += "<h3>%s: %s</h3>" % (title, "✅ تأییدشده (در تصمیم دخالت می‌کند)" if val else "⚠️ تأییدنشده (فقط نمایشی)")
        lines = ["آموزش: <bdi dir=ltr>%s</bdi> روی %s نمونه" % (m["ts"][:16].replace("T", " "), fmt(mod.get("n", 0)))]
        if rep.get("auc") is not None:
            lines.append("آزمون روی داده‌ی ندیده (%s نمونه): AUC %.3f؛ برد کل %.0f٪" % (
                fmt(rep.get("test_n", 0)), rep["auc"], rep["base_win"] * 100))
            if rep.get("sel_win") is not None:
                lines.append("انتخاب‌شده‌های مدل (%s مورد): برد %.0f٪، میانگین سود %s (کل: %s)" % (
                    fmt(rep.get("sel_n", 0)), rep["sel_win"] * 100, pct(rep["sel_avg"]), pct(rep["base_avg"])))
        if rep.get("reasons"):
            lines.append("علت تأییدنشدن: " + "؛ ".join(escape(x) for x in rep["reasons"]))
        out += "<p><small>%s</small></p>" % "<br>".join(lines)
        out += "<p><small>مهم‌ترین ویژگی‌ها: %s</small></p>" % "، ".join(
            "%s (%+.2f)" % (escape(n_), w) for n_, w in ml.explain(mod, 5))
        if rep.get("calib"):
            out += "<small>کالیبراسیون (پیش‌بینی ← واقعی): %s</small>" % " | ".join(
                "%.0f٪←%.0f٪" % (b["pred"] * 100, b["obs"] * 100) for b in rep["calib"])
    out += ("<form method=post action=/train><button>آموزش دوباره (چند دقیقه)</button></form>%s"
            "<small>مدل به‌صورت خودکار هر %s روز دوباره آموزش می‌بیند. مدل فقط وقتی تأییدشده است که روی ۳۰٪ آخر زمان (که ندیده) "
            "هم از «بدون مدل» بهتر باشد؛ وگرنه فقط نمایش داده می‌شود. توجه: «تأییدشده» یعنی مدل در پیش‌بینی «بهتر از صندوق بودن در ~۲۰ کندل» برتری دارد؛ "
            "اینکه فیلتر مدل روی معامله‌های حد ضرر و هدف‌دار هم کمک کند را جدا در «بک‌تست» ببین.</small></div>" % (
                _job_line(c), escape(str(s.get("ml_retrain_days", "7")))))
    return out


# ---------------- بک‌تست ----------------
DEFAULT_NOTE = "آزمون استراتژی‌های ورود و خروج سهام روی داده‌های روزانهٔ سایت بورس (TSETMC)"


def _res_html(r):
    d = lambda i: feeds.to_date(i).isoformat()
    out = ("<p><b>نتیجه (%s تا %s، %d کندل، %d سهم)</b></p>" % (d(r["from"]), d(r["to"]), r["bars"], r["stocks"]))
    out += ("<p><small>مقایسه: خرید و نگه‌داری هم‌وزن همین سهم‌ها %s | صندوق در همین مدت %s</small></p>" % (
        pct(r["buy_hold"]), pct(r["fund"])))
    rows = ""
    for nm, v in r["results"].items():
        if not v.get("n"):
            rows += "<tr><td>%s</td><td colspan=8>معامله‌ای بسته نشد (سیگنال %d)</td></tr>" % (escape(nm), v.get("signals", 0))
            continue
        rows += ("<tr><td>%s</td><td dir=ltr>%d</td><td dir=ltr>%.0f%%</td><td dir=ltr>%.0f%%</td><td dir=ltr>%s</td>"
                 "<td dir=ltr>%.2f</td><td dir=ltr>%s</td><td dir=ltr>%s / -%.0f%%</td><td dir=ltr><b>%s</b></td></tr>" % (
                     escape(nm), v["n"], v["win"] * 100, v["beat_fund"] * 100, pct(v["avg"]), v["avg_r"],
                     "%.2f" % v["pf"] if v.get("pf") else "-", pct(v["equity"]), v["mdd"] * 100,
                     pct(v["equity_cash"]) if v.get("equity_cash") is not None else "-"))
    out += ("<div style='overflow-x:auto'><table><tr><td>روش</td><td>معامله</td><td>برد</td><td>بهتر از صندوق</td>"
            "<td>میانگین سود</td><td>R متوسط</td><td>PF</td><td>سرمایه / افت</td><td>با سود صندوق</td></tr>%s</table></div>" % rows)
    if r.get("ml"):
        out += "<small>مدل ML (آموزش پیش از دورهٔ آزمون): %s</small><br>" % (
            "تأییدشده" if r["ml"]["validated_pre"] else "تأییدنشده — %s" % escape("؛ ".join(r["ml"].get("reasons") or [])))
    out += "<small>%s</small>" % escape(r["description"]).replace("\n", "<br>")
    if r.get("note"):
        out += "<p><small><b>توضیح من:</b> %s</small></p>" % escape(r["note"])
    return out


def backtest_html(c, s):
    out = "<div class=card><h2>بک‌تست (آزمون روی گذشته)</h2>"
    out += ("<form method=post action=/backtest>"
            "<label>طول آزمون (کندل معاملاتی؛ حداقل ۲۰ ≈ یک ماه، ۱۲۰ ≈ شش ماه)<input name=lookback value='%s'></label>"
            "<label><input type=checkbox name=use_ml value=1 checked style='width:auto'> فیلتر مدل ML هم آزموده شود</label>"
            "<label>الگوها: <input type=checkbox name=setups value=pullback checked style='width:auto'> پولبک "
            "<input type=checkbox name=setups value=breakout checked style='width:auto'> شکست "
            "<input type=checkbox name=setups value=squeeze checked style='width:auto'> فشردگی "
            "<input type=checkbox name=setups value=halftrend checked style='width:auto'> HalfTrend</label>"
            "<label>توضیح مختصر نحوهٔ تست (همراه نتیجه ذخیره می‌شود)<textarea name=note rows=3 style='width:100%%'>%s</textarea></label>"
            "<button>اجرای بک‌تست (چند دقیقه)</button></form>%s" % (
                escape(str(s.get("bt_lookback", "120"))), DEFAULT_NOTE, _job_line(c)))
    runs = c.execute("SELECT * FROM bt_runs ORDER BY id DESC LIMIT 3").fetchall()
    if not runs:
        out += "<p><small>هنوز بک‌تستی اجرا نشده. بعد از یک Run موفق، دکمهٔ بالا را بزن.</small></p>"
    for k, row in enumerate(runs):
        r = json.loads(row["result"])
        r["note"] = row["note"]
        body = _res_html(r)
        out += ("<details%s><summary>اجرای <bdi dir=ltr>%s</bdi></summary>%s</details>" % (
            " open" if k == 0 else "", row["ts"][:16].replace("T", " "), body))
    out += "</div>"
    return out


# ---------------- داده و کیفیت ----------------
def data_html(c, s):
    q = {}
    try:
        q = json.loads(engine.sget(c, "v2_quality") or "{}")
    except ValueError:
        pass
    out = "<div class=card><h2>کیفیت داده و شاخص‌های جهانی</h2>"
    if not q:
        return out + "هنوز اجرا نشده.</div>"
    rows = ""
    for k, title in feeds.GLOBAL_TITLES.items():
        g = q.get("macro", {}).get(k)
        if g:
            rows += "<tr><td>%s</td><td dir=ltr>%s</td><td dir=ltr>%s</td><td>%s</td><td>%s</td></tr>" % (
                title, fmt(g["last"], 2), pct(g["ret20"]) if g.get("ret20") is not None else "-",
                {1: "↑ بالای میانگین ۲۰", 0: "↓ پایین میانگین ۲۰"}.get(g.get("trend"), "-"), g["src"])
        else:
            rows += "<tr><td>%s</td><td colspan=4>نیامد %s</td></tr>" % (title, escape(q.get("macro_notes", {}).get(k, "")))
    out += "<table><tr><td>شاخص</td><td>آخرین</td><td>۲۰ روزه</td><td>روند</td><td>منبع</td></tr>%s</table>" % rows
    t = q.get("tether")
    if t:
        out += "<p>تتر: پریمیوم نسبت به دلار %s%s (%d روز داده معتبر%s)</p>" % (
            pct(t["prem"]), " ⚠️ مشکوک؛ وارد مدل نمی‌شود" if t.get("suspect") else "", t["days"],
            "" if t["days"] >= 30 else "؛ برای ورود به مدل حداقل ۳۰ روز لازم است")
    items = [
        "سهام بارگذاری‌شده: %d (خطا %d، کوتاه %d، قدیمی %d)" % (q.get("loaded", 0), q.get("failed", 0), q.get("short", 0), q.get("stale", 0)),
        "جریان حقیقی/حقوقی: %s" % ("فعال (%s روز-سهم خوانده شد)" % fmt(q.get("flow_rows", 0)) if q.get("flow") else "در دسترس نبود یا فیلدها خوانده نشد (امتیاز با پوشش کمتر محاسبه می‌شود)"),
        "کیفیت فیلدهای عکس لحظه‌ای سهام: %s٪ (%d نماد)" % (q.get("snap_score"), q.get("snap_rows", 0)),
        "خطای/قدیمی‌بودن‌ها: %s" % (escape("؛ ".join(q.get("problems", [])[:5])) or "ندارد"),
    ]
    out += "<small>%s</small></div>" % "<br>".join(items)
    return out


def sections(c, s):
    return signals_html(c, s) + ml_html(c, s) + backtest_html(c, s) + data_html(c, s)
