# -*- coding: utf-8 -*-
# engine.py - قدم ۵: منطق پیشنهاد + دفترچهٔ مجازی (radar.py آن را صدا می‌زند)
import bisect
import difflib
import json
import threading
import time
from datetime import date, datetime, timedelta
from html import escape
import radar

TOP_STOCKS = 30
STEP = 5
STATE = {"running": False}


def f(s, k):
    return float(s[k]) / 100.0


def fund_ret(s, days):
    return (1 + f(s, "fund_monthly_pct")) ** (days / 30.0) - 1


def pc(x):
    return "%+.1f%%" % (x * 100)


def fa2en(t):
    """رقم‌های فارسی/عربی را به لاتین تبدیل می‌کند."""
    return str(t).translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫٬", "01234567890123456789.,"))


# ---------------- پایگاه داده ----------------
def init_tables(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS positions(id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT, symbol TEXT, code TEXT, open_ts TEXT, open_price REAL,
        units REAL, qty REAL, due_ts TEXT, status TEXT, close_ts TEXT,
        close_price REAL, net REAL, fund REAL, src TEXT DEFAULT 'auto', est REAL);
    CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS cache(k TEXT PRIMARY KEY, ts TEXT, payload TEXT);
    CREATE TABLE IF NOT EXISTS advice(kind TEXT, symbol TEXT, action TEXT,
        units REAL, detail TEXT);
    """)
    cols = [r[1] for r in c.execute("PRAGMA table_info(stocks)")]
    for col, typ in (("code", "TEXT"), ("yval", "INTEGER")):
        if col not in cols:
            c.execute("ALTER TABLE stocks ADD COLUMN %s %s" % (col, typ))
    cols = [r[1] for r in c.execute("PRAGMA table_info(positions)")]
    for col, typ in (("src", "TEXT DEFAULT 'auto'"), ("est", "REAL")):
        if col not in cols:
            c.execute("ALTER TABLE positions ADD COLUMN %s %s" % (col, typ))
    import strategy
    strategy.init_v2(c)


def sget(c, k, d=None):
    r = c.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return r["v"] if r else d


def sset(c, k, v):
    c.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (k, str(v)))


def last_price(c, kind):
    r = c.execute("SELECT value FROM prices WHERE kind=? ORDER BY ts DESC LIMIT 1", (kind,)).fetchone()
    return r["value"] if r else None


def last_stocks(c):
    ts = c.execute("SELECT MAX(ts) m FROM stocks").fetchone()["m"]
    return c.execute("SELECT * FROM stocks WHERE ts=?", (ts,)).fetchall() if ts else []


def stock_map(rows):
    """نماد به ردیف؛ اگر نماد تکراری بود، سهم عادی و پرمعامله‌تر ارجحیت دارد."""
    out = {}
    for r in sorted(rows, key=lambda r: ((r["yval"] in (300, 309)), r["value"] or 0)):
        out[r["symbol"]] = r
    return out


def not_found(sym, smap):
    near = difflib.get_close_matches(sym, list(smap.keys()), n=3, cutoff=0.6)
    return "%s پیدا نشد%s" % (sym, ("؛ شاید منظورت: " + "، ".join(near)) if near else "")


# ---------------- تاریخچه ----------------
CACHE_FRESH_H, CACHE_MAX_H = 2, 24


def cache_get(url):
    c = radar.db()
    try:
        r = c.execute("SELECT ts, payload FROM cache WHERE k=?", (url,)).fetchone()
    finally:
        c.close()
    if not r:
        return None, None
    age = (datetime.now() - datetime.fromisoformat(r["ts"])).total_seconds() / 3600.0
    return json.loads(r["payload"]), age


def cache_put(url, data):
    try:
        c = radar.db()
        c.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?)",
                  (url, datetime.now().isoformat(timespec="seconds"), json.dumps(data)))
        c.commit()
        c.close()
    except Exception:
        pass


def get_retry(url, tries=3):
    """کش تازه (کمتر از ۲ ساعت) را برمی‌گرداند؛ وگرنه از اینترنت می‌گیرد؛ اگر نشد، آخرین کش (تا ۷۲ ساعت) را."""
    cached, age = cache_get(url)
    if cached is not None and age < CACHE_FRESH_H:
        return cached
    err = None
    for i in range(tries):
        try:
            data = radar.get_json(url)
            cache_put(url, data)
            return data
        except Exception as e:
            err = e
            time.sleep(1.5 * (i + 1))
    if cached is not None and age < CACHE_MAX_H:
        STATE["cache_used"] = STATE.get("cache_used", 0) + 1
        return cached
    raise err


def to_ord(s):
    s = str(s).replace("/", "")
    return date(int(s[:4]), int(s[4:6]), int(s[6:8])).toordinal()


def tgju_series(sym):
    data = get_retry("https://api.tgju.org/v1/market/indicator/summary-table-data/%s" % sym)["data"]
    pts = []
    for r in data:
        try:
            p = float(str(r[3]).replace(",", ""))
            if p > 0:
                pts.append((to_ord(r[6]), p))
        except Exception:
            pass
    pts = sorted(pts)
    if pts and date.today().toordinal() - pts[-1][0] > 5:
        raise ValueError("تاریخچهٔ %s قدیمی است (آخرین تاریخ %s)" % (sym, date.fromordinal(pts[-1][0])))
    return pts


def stock_list(code):
    url = "https://cdn.tsetmc.com/api/ClosingPrice/GetClosingPriceDailyList/%s/400" % code
    return sorted(list(get_retry(url).values())[0], key=lambda r: r["dEven"])


def stock_series(code):
    pts, idx = [], 100.0
    for r in stock_list(code):
        y, c = r.get("priceYesterday") or 0, r.get("pClosing") or 0
        if y > 0 and c > 0:
            idx *= c / y  # قیمت پایهٔ تعدیل‌شده: افت ناشی از سود/افزایش سرمایه حذف می‌شود
            pts.append((to_ord(r["dEven"]), idx))
    if pts and date.today().toordinal() - pts[-1][0] > 7:
        raise ValueError("تاریخچهٔ سهم قدیمی است")
    return pts


def windows(pts, days):
    dates = [p[0] for p in pts]
    px = [p[1] for p in pts]
    out, j = [], 0
    for i in range(20, len(pts), STEP):
        while j < len(pts) and dates[j] < dates[i] + days:
            j += 1
        if j >= len(pts):
            break
        out.append((dates[i], px[j] / px[i], px[i] > sum(px[i - 19:i + 1]) / 20))
    return out


def current_state(pts, days):
    if len(pts) < 21:
        return None
    px = [p[1] for p in pts]
    k = len(pts) - 1
    while k > 0 and pts[k][0] > pts[-1][0] - days:
        k -= 1
    return px[-1] > sum(px[-20:]) / 20, px[-1] / px[k] - 1


def gold_bubble(gold, dollar, ons):
    """حباب طلا (قیمت طلا نسبت به قیمت منصفانه از اونس و دلار) و جایگاهش در یک سال گذشته. فقط اطلاعاتی است."""
    dd, oo = [p[0] for p in dollar], [p[0] for p in ons]
    vals = []
    for d, g in gold[-300:]:
        a, b = bisect.bisect_right(dd, d) - 1, bisect.bisect_right(oo, d) - 1
        if a < 0 or b < 0:
            continue
        fair = ons[b][1] / 31.1035 * dollar[a][1] * 0.75
        if fair:
            vals.append(g / fair - 1)
    if len(vals) < 100:
        return None
    cur, past = vals[-1], vals[:-1][-250:]
    return cur, sum(1 for x in past if x <= cur) / len(past)


def stats(rows, fund, buy, sell, since=0):
    net = [g * (1 - sell) / (1 + buy) - 1 for d, g, up in rows if d >= since and up]
    if len(net) < 5:
        return None
    return {"n": len(net), "avg": sum(net) / len(net),
            "win": sum(1 for x in net if x > fund) / len(net)}


def verdict(rows, cs, fund, buy, sell, edge, corr=0.0):
    """تصمیم برای یک دسته. خروجی: (ok, متن, تخمین سود خالص)"""
    since = date.today().toordinal() - 730
    full, rec = stats(rows, fund, buy, sell), stats(rows, fund, buy, sell, since)
    if not full or not rec:
        return False, "داده تاریخی کافی نیست", None
    est = min(full["avg"], rec["avg"])
    info = "ماه‌های مشابه گذشته (بعد از کارمزد): همهٔ تاریخچه %s برد %d%%، ۲ سال اخیر %s برد %d%%؛ صندوق %s" % (
        pc(full["avg"]), full["win"] * 100, pc(rec["avg"]), rec["win"] * 100, pc(fund))
    if corr:
        info += "؛ اصلاح خودکار تخمین (بر اساس خطای معامله‌های مجازی): %s" % pc(corr)
    if cs is not None and not cs[0]:
        return False, "الان زیر میانگین ۲۰ روز است (روند صعودی نیست). " + info, est
    if not (full["avg"] > fund and rec["avg"] + corr - fund >= edge and rec["win"] >= 0.5):
        return False, "برتری تاریخی کافی نیست. " + info, est
    return True, "روند صعودی و برتری تاریخی. " + info, est


def learn(c, kind):
    """یادگیری ساده: از معامله‌های مجازی بستهٔ برنامه (تا ۲۰ تای آخر) خطای تخمین و برتری واقعی را می‌سنجد."""
    rows = c.execute("SELECT * FROM positions WHERE status='closed' AND src='auto' AND kind=? "
                     "ORDER BY close_ts DESC LIMIT 20", (kind,)).fetchall()
    n = len(rows)
    if n < 5:
        return {"n": n, "corr": 0.0, "bad": False, "real": None, "fund": None, "bias": None}
    real = sum(p["net"] for p in rows) / n
    fr = sum(p["fund"] for p in rows) / n
    errs = [p["net"] - p["est"] for p in rows if p["est"] is not None]
    bias = sum(errs) / len(errs) if errs else 0.0
    return {"n": n, "corr": min(0.0, bias), "bad": real < fr, "real": real, "fund": fr, "bias": bias}


def stop_note(lr):
    return "آزمون مجازی: در %d معامله اخیر بازده واقعی (%s) از صندوق (%s) کمتر بود؛ پیشنهاد فعلاً متوقف است. " % (
        lr["n"], pc(lr["real"]), pc(lr["fund"]))


# ---------------- پیشنهاد ----------------
def make_advice(c, s):
    days = int(float(s["horizon_days"]))
    fund, edge = fund_ret(s, days), f(s, "min_edge_pct")
    adv = {"gold": (False, "؟", None), "dollar": (False, "؟", None), "stocks": (False, "؟", None),
           "picks": [], "holdings": []}
    ser = {}
    for kind, sym, buy, sell in (
            ("gold", "geram18", f(s, "gold_buy_fee_pct"), f(s, "gold_sell_fee_pct")),
            ("dollar", "price_dollar_rl", f(s, "dollar_fee_pct"), f(s, "dollar_fee_pct"))):
        try:
            pts = tgju_series(sym)
            ser[kind] = pts
            lr = learn(c, kind)
            ok, text, est = verdict(windows(pts, days), current_state(pts, days), fund, buy, sell, edge, lr["corr"])
            if ok and lr["bad"]:
                ok, text = False, stop_note(lr) + text
            adv[kind] = (ok, text, est)
        except Exception as e:
            adv[kind] = (False, "داده تاریخی نیامد (%r)" % (e,), None)
    try:
        if "gold" in ser and "dollar" in ser:
            gb = gold_bubble(ser["gold"], ser["dollar"], tgju_series("ons"))
            if gb:
                ok, text, est = adv["gold"]
                note = "حباب طلا %s؛ بالاتر از %d%% سال گذشته" % (pc(gb[0]), gb[1] * 100)
                if gb[1] > 0.67:
                    note = "⚠ " + note + " (احتیاط؛ اثبات آماری ضعیف است و در تصمیم دخالت ندارد)"
                adv["gold"] = (ok, text + " | " + note, est)
    except Exception:
        pass
    stocks = last_stocks(c)
    legacy = str(s.get("stock_engine", "1")).strip() in ("0", "0.0")
    cands = sorted([r for r in stocks if r["yval"] == 300 and not r["up"] and r["code"]],
                   key=lambda r: -r["value"])[:TOP_STOCKS] if legacy else []
    pooled, rated = [], []
    for r in cands:
        try:
            pts = stock_series(r["code"])
            pooled += windows(pts, days)
            cs = current_state(pts, days)
            if cs:
                rated.append((cs[1], cs[0], r))
        except Exception:
            pass
        time.sleep(0.2)
    sb, ss = f(s, "stock_buy_fee_pct"), f(s, "stock_sell_fee_pct")
    lr = learn(c, "stock")
    ok, text, est = verdict(pooled, None, fund, sb, ss, edge, lr["corr"])
    if ok and lr["bad"]:
        ok, text = False, stop_note(lr) + text
    adv["stocks"] = (ok, text + " | سهام: داده کوتاه (حدود ۱۳ ماه) و فقط از سهم‌های پرمعاملهٔ امروز (خوش‌بینانه)", est)
    if ok:
        n = max(1, int(float(s["stock_count"])))
        adv["picks"] = [(r, ret) for ret, up, r in sorted(rated, key=lambda x: -x[0]) if up][:n]
    if not legacy:
        adv["stocks"] = (False, "موتور جدید سهام فعال است؛ پیشنهادها در بخش «پیشنهاد سهام (موتور استراتژی)»", None)
        adv["picks"] = []
    # سبد واقعی
    syms = [radar.norm(x) for x in s["holdings"].replace("،", ",").replace("\n", ",").replace(" ", ",").split(",") if x.strip()]
    smap = stock_map(stocks)
    for sym in syms:
        r = smap.get(sym)
        if not r:
            adv["holdings"].append((sym, not_found(sym, smap)))
        elif r["down"]:
            adv["holdings"].append((sym, "در صف فروش؛ فروش ممکن نیست، صبر کن"))
        elif r["up"]:
            adv["holdings"].append((sym, "در صف خرید؛ فعلاً نگه دار"))
        else:
            try:
                cs = current_state(stock_series(r["code"]), days)
                if cs and cs[0]:
                    adv["holdings"].append((sym, "نگه دار (بالای میانگین ۲۰ روز، بازده ۳۰ روزه %s)" % pc(cs[1])))
                elif cs:
                    adv["holdings"].append((sym, "بررسی فروش (زیر میانگین ۲۰ روز، بازده ۳۰ روزه %s)" % pc(cs[1])))
                else:
                    adv["holdings"].append((sym, "داده کافی نیست"))
            except Exception as e:
                adv["holdings"].append((sym, "داده تاریخی نیامد"))
    return adv


# ---------------- دفترچهٔ مجازی ----------------
def accrue(c, s, now):
    fund = float(sget(c, "fund_units", "100"))
    last = sget(c, "last_accrual")
    if last:
        dt = (now - datetime.fromisoformat(last)).total_seconds() / 86400.0
        if dt > 0:
            fund *= (1 + f(s, "fund_monthly_pct")) ** (dt / 30.0)
    sset(c, "fund_units", fund)
    sset(c, "last_accrual", now.isoformat(timespec="seconds"))


def fees(s, kind):
    if kind == "gold":
        return f(s, "gold_buy_fee_pct"), f(s, "gold_sell_fee_pct")
    if kind == "dollar":
        return f(s, "dollar_fee_pct"), f(s, "dollar_fee_pct")
    return f(s, "stock_buy_fee_pct"), f(s, "stock_sell_fee_pct")


def close_due(c, s, now, notes):
    fund = float(sget(c, "fund_units", "100"))
    for p in c.execute("SELECT * FROM positions WHERE status='open' AND strategy IS NULL AND due_ts<=?",
                       (now.isoformat(timespec="seconds"),)).fetchall():
        if p["kind"] in STATE.get("stale", ()):
            notes.append("%s: قیمت تازه نیامد؛ بستن به اجرای بعد موکول شد" % p["symbol"])
            continue
        buy, sell = fees(s, p["kind"])
        try:
            if p["kind"] == "stock":
                since = int(p["open_ts"][:10].replace("-", ""))
                gross, got = 1.0, 0
                for r in stock_list(p["code"]):
                    if r["dEven"] > since and (r.get("priceYesterday") or 0) > 0 and (r.get("pClosing") or 0) > 0:
                        gross *= r["pClosing"] / r["priceYesterday"]
                        got += 1
                if not got:
                    notes.append("بستن %s ممکن نشد (داده نیامد)" % p["symbol"])
                    continue
                value, cp = p["units"] * (1 - buy) * gross * (1 - sell), gross
            else:
                cp = last_price(c, p["kind"])
                if not cp:
                    continue
                value = p["qty"] * cp * (1 - sell)
        except Exception as e:
            notes.append("بستن %s ممکن نشد (%r)" % (p["symbol"], e))
            continue
        net = value / p["units"] - 1
        held = (now - datetime.fromisoformat(p["open_ts"])).total_seconds() / 86400.0
        fr = (1 + f(s, "fund_monthly_pct")) ** (held / 30.0) - 1
        c.execute("UPDATE positions SET status='closed', close_ts=?, close_price=?, net=?, fund=? WHERE id=?",
                  (now.isoformat(timespec="seconds"), cp, net, fr, p["id"]))
        fund += value
        notes.append("بسته شد: %s %s در برابر صندوق %s" % (p["symbol"], pc(net), pc(fr)))
    sset(c, "fund_units", fund)


def open_new(c, s, now, adv):
    fund = float(sget(c, "fund_units", "100"))
    worst = {"gold": f(s, "worst_gold_pct"), "dollar": f(s, "worst_dollar_pct"), "stock": f(s, "worst_stock_pct")}
    used = sum(p["units"] * (p["risk_pct"] or worst[p["kind"]]) for p in c.execute(
        "SELECT * FROM positions WHERE status IN ('open','hold','pending')"))
    remaining = f(s, "max_loss_pct") * 100 - used
    classes = [k for k in ("gold", "dollar") if adv[k][0]] + (["stock"] if adv["picks"] else [])
    if not classes or remaining <= 0:
        return
    share = remaining / len(classes)
    days = int(float(s["horizon_days"]))
    due = (now + timedelta(days=days)).isoformat(timespec="seconds")
    todo = []
    for k in ("gold", "dollar"):
        if k in classes and not c.execute("SELECT 1 FROM positions WHERE status='open' AND kind=?", (k,)).fetchone():
            price = last_price(c, k)
            if price:
                todo.append((k, k, "", share / worst[k], price, adv[k][2]))
    if "stock" in classes:
        open_syms = {r["symbol"] for r in c.execute("SELECT symbol FROM positions WHERE status='open' AND kind='stock'")}
        room = max(1, int(float(s["stock_count"]))) - len(open_syms)
        picks = [r for r, ret in adv["picks"] if r["symbol"] not in open_syms][:max(room, 0)]
        for r in picks:
            todo.append(("stock", r["symbol"], r["code"], share / worst["stock"] / len(adv["picks"]), r["close"], adv["stocks"][2]))
    for kind, sym, code, units, price, est in todo:
        units = min(units, fund)
        if units < 0.5:
            continue
        buy, _ = fees(s, kind)
        c.execute("INSERT INTO positions(kind,symbol,code,open_ts,open_price,units,qty,due_ts,status,src,est) "
                  "VALUES(?,?,?,?,?,?,?,?, 'open', 'auto', ?)",
                  (kind, sym, code, now.isoformat(timespec="seconds"), price, units, units * (1 - buy) / price, due, est))
        fund -= units
    sset(c, "fund_units", fund)


def save_advice(c, s, adv):
    c.execute("DELETE FROM advice")
    budget = f(s, "max_loss_pct") * 100
    worst = {"gold": f(s, "worst_gold_pct"), "dollar": f(s, "worst_dollar_pct"), "stock": f(s, "worst_stock_pct")}
    classes = [k for k in ("gold", "dollar") if adv[k][0]] + (["stock"] if adv["picks"] else [])
    share = budget / len(classes) if classes else 0
    names = {"gold": "طلا", "dollar": "دلار"}
    for k in ("gold", "dollar"):
        ok, text = adv[k][0], adv[k][1]
        c.execute("INSERT INTO advice VALUES(?,?,?,?,?)", (
            k, names[k], "بررسی خرید" if ok else "صندوق بمان",
            share / worst[k] if ok else 0, text))
    text = adv["stocks"][1]
    if adv["picks"]:
        for r, ret in adv["picks"]:
            c.execute("INSERT INTO advice VALUES(?,?,?,?,?)", (
                "stock", r["symbol"], "بررسی خرید", share / worst["stock"] / len(adv["picks"]),
                "بازده ۳۰ روزهٔ اخیر %s" % pc(ret)))
    else:
        c.execute("INSERT INTO advice VALUES(?,?,?,?,?)", ("stock", "سهام", "به بخش «پیشنهاد سهام» نگاه کن" if text.startswith("موتور جدید") else "صندوق بمان", 0, text))
    for sym, text in adv["holdings"]:
        c.execute("INSERT INTO advice VALUES(?,?,?,?,?)", ("holding", sym, "", 0, text))
    sset(c, "advice_ts", datetime.now().isoformat(timespec="seconds"))


def run_all():
    c = radar.db()
    init_tables(c)
    radar.set_setting(c, "last_msg", "در حال اجرا (حدود ۱ تا ۲ دقیقه)...")
    c.commit()
    c.close()
    STATE["cache_used"] = 0
    base = radar.run_fetch()
    c = radar.db()
    s = radar.get_settings(c)
    now = datetime.now()
    notes = []
    accrue(c, s, now)
    c.commit()
    STATE["stale"] = {"gold", "dollar"} if hours_since(c, "prices") > FRESH_RUN_H else set()
    close_due(c, s, now, notes)
    c.commit()
    adv = make_advice(c, s)
    if str(s.get("stock_engine", "1")).strip() not in ("0", "0.0"):
        try:
            import strategy
            strategy.strategy_run(c, s, now, adv, notes)
        except Exception as e:
            notes.append("⚠ موتور سهام: %s" % str(e)[:60])
    apply_freshness(c, adv, notes)
    if adv["stocks"][2] is not None:
        sset(c, "est_stock", adv["stocks"][2])
    open_new(c, s, now, adv)
    save_advice(c, s, adv)
    if STATE.get("cache_used"):
        notes.append("%d منبع از کشِ قبلی (اینترنت جواب نداد)" % STATE["cache_used"])
    radar.set_setting(c, "last_msg", base + " | پیشنهادها به‌روز شد" + "".join(" | " + n for n in notes))
    c.commit()
    c.close()


def _run_safe():
    try:
        run_all()
    except Exception as e:
        c = radar.db()
        radar.set_setting(c, "last_msg", datetime.now().isoformat(timespec="seconds") + " | خطا: %r" % (e,))
        c.commit()
        c.close()
    finally:
        STATE["running"] = False


def start_run():
    if not STATE["running"]:
        STATE["running"] = True
        threading.Thread(target=_run_safe, daemon=True).start()


def refresh_meta():
    try:
        import strategy
        busy = strategy.JOB["running"]
    except Exception:
        busy = False
    return "<meta http-equiv=refresh content=6>" if (STATE["running"] or busy) else ""


# ---------------- سبد دستی ----------------
def save_portfolio(form):
    """ذخیرهٔ فرم سبد مجازی: هر چه به فیلدها اضافه شود، همان‌قدر از صندوق کم می‌شود."""
    c = radar.db()
    init_tables(c)
    s = radar.get_settings(c)
    now = datetime.now()
    ts = now.isoformat(timespec="seconds")
    due = (now + timedelta(days=int(float(s["horizon_days"])))).isoformat(timespec="seconds")
    msgs = []
    fund = float(sget(c, "fund_units", "100"))

    def num(k):
        v = form.get(k)
        if not v or not v[0].strip():
            return None
        try:
            return float(fa2en(v[0].strip()))
        except ValueError:
            msgs.append("عدد نامعتبر: " + k)
            return None

    total_old = float(sget(c, "total_capital", "100"))
    total_new = num("total")
    if total_new is not None and total_new > 0 and abs(total_new - total_old) > 1e-9:
        fund += total_new - total_old
        sset(c, "total_capital", total_new)
        msgs.append("کل سرمایه %s شد" % radar.fnum(total_new, 2))
    for kind, title in (("gold", "طلا"), ("dollar", "دلار")):
        target = num(kind)
        if target is None or target < 0:
            continue
        price = last_price(c, kind)
        if not price:
            msgs.append("قیمت %s هنوز نیامده؛ اول Run بزن" % title)
            continue
        old = c.execute("SELECT * FROM positions WHERE src='manual' AND status='hold' AND kind=?", (kind,)).fetchone()
        cur = old["qty"] * price if old else 0.0
        delta = target - cur
        if abs(delta) < 0.005:
            continue
        if fund - delta < -1e-9:
            msgs.append("%s: بیشتر از موجودی صندوق است" % title)
            continue
        fund -= delta
        if delta > 0 and old:
            c.execute("UPDATE positions SET units=units+?, qty=qty+? WHERE id=?", (delta, delta / price, old["id"]))
        elif delta > 0:
            c.execute("INSERT INTO positions(kind,symbol,code,open_ts,open_price,units,qty,due_ts,status,src) "
                      "VALUES(?,?,'',?,?,?,?,'','hold','manual')", (kind, kind, ts, price, delta, delta / price))
        elif target < 0.005:
            c.execute("DELETE FROM positions WHERE id=?", (old["id"],))
        else:
            keep = target / cur
            c.execute("UPDATE positions SET units=units*?, qty=qty*? WHERE id=?", (keep, keep, old["id"]))
        msgs.append("%s: %s واحد" % (title, radar.fnum(target, 2)))
    if "stocks" in form:
        wanted = {}
        raw = fa2en(form["stocks"][0]).replace("،", ",").replace("؛", ",").replace("\n", ",")
        for tok in raw.split(","):
            if not tok.strip():
                continue
            sym, _, u = tok.partition(":")
            try:
                units = float(u) if u.strip() else 5.0
            except ValueError:
                units = 5.0
            wanted[radar.norm(sym.strip())] = units
        stocks = stock_map(last_stocks(c))
        buy, sell = fees(s, "stock")
        est = sget(c, "est_stock")
        old = {p["symbol"]: p for p in c.execute(
            "SELECT * FROM positions WHERE src='manual' AND kind='stock' AND status='open'")}
        keep = {k for k, p in old.items() if k in wanted and abs(wanted[k] - p["units"]) < 1e-9}
        for k, p in old.items():
            if k in keep:
                continue
            r = stocks.get(k)
            ratio = r["close"] / p["open_price"] if r and p["open_price"] else 1.0
            fund += p["units"] * (1 - buy) * ratio * (1 - sell)
            c.execute("UPDATE positions SET status='cancelled' WHERE id=?", (p["id"],))
            msgs.append("%s از سبد مجازی خارج شد" % k)
        for sym, units in wanted.items():
            if sym in keep:
                continue
            r = stocks.get(sym)
            if not r or not r["code"]:
                msgs.append(not_found(sym, stocks))
            elif units > fund:
                msgs.append("%s: بیشتر از موجودی صندوق است" % sym)
            else:
                fund -= units
                c.execute("INSERT INTO positions(kind,symbol,code,open_ts,open_price,units,qty,due_ts,status,src,est) "
                          "VALUES('stock',?,?,?,?,?,?,?, 'open', 'manual', ?)",
                          (sym, r["code"], ts, r["close"], units, units * (1 - buy) / r["close"], due,
                           float(est) if est else None))
                msgs.append("%s اضافه شد (%s واحد)" % (sym, radar.fnum(units, 2)))
    sset(c, "fund_units", fund)
    sset(c, "portfolio_msg", "؛ ".join(msgs) or "تغییری نبود")
    c.commit()
    c.close()


# ---------------- نمایش ----------------
MAX_PRICE_AGE_H, RED_ALARM_H, FRESH_RUN_H = 24, 48, 3


def hours_since(c, table):
    m = c.execute("SELECT MAX(ts) m FROM %s" % table).fetchone()["m"]
    if not m:
        return 1e9
    return (datetime.now() - datetime.fromisoformat(m)).total_seconds() / 3600.0


def price_age_h(c):
    """سن قدیمی‌ترین بخش قیمت‌های ذخیره‌شده (طلا/دلار یا سهام) به ساعت؛ None اگر هنوز اجرا نشده."""
    a, b = hours_since(c, "prices"), hours_since(c, "stocks")
    return None if a > 1e8 or b > 1e8 else max(a, b)


def stale_banner(c):
    age = price_age_h(c)
    if age is None:
        return ""
    if age > RED_ALARM_H:
        return ("<div class=card style='background:#b00020;color:#fff'><b>🔴 هشدار قرمز: قیمت‌ها %d ساعت قدیمی‌اند "
                "(بیش از ۴۸ ساعت). تا Run نزده‌ای معامله نکن.</b></div>" % age)
    if age > MAX_PRICE_AGE_H:
        return ("<div class=card style='background:#ffe0b2'><b>🟠 قیمت‌ها %d ساعت قدیمی‌اند "
                "(بیش از ۲۴ ساعت). اول Run بزن.</b></div>" % age)
    return "<div class=card><small>🟢 آخرین قیمت‌ها: %d ساعت پیش</small></div>" % age


def apply_freshness(c, adv, notes):
    """اگر قیمت زندهٔ همین اجرا نیامده، با داده کهنه پیشنهاد نمی‌دهیم."""
    if hours_since(c, "prices") > FRESH_RUN_H:
        for k in ("gold", "dollar"):
            adv[k] = (False, "قیمت زندهٔ این اجرا نیامد؛ پیشنهاد صادر نشد", None)
        notes.append("⛔ قیمت طلا و دلار تازه نیامد")
    if hours_since(c, "stocks") > FRESH_RUN_H:
        adv["stocks"] = (False, "قیمت سهام این اجرا نیامد؛ پیشنهاد صادر نشد", None)
        adv["picks"] = []
        adv["holdings"] = [(sym, "قیمت تازه نیامد؛ تصمیم نگیر") for sym, _ in adv["holdings"]]
        notes.append("⛔ قیمت سهام تازه نیامد")


def value_of(c, s, p, stocks):
    buy, sell = fees(s, p["kind"])
    if p["status"] == "hold":
        return p["qty"] * (last_price(c, p["kind"]) or p["open_price"])
    if p["kind"] == "stock":
        r = stocks.get(p["symbol"])
        ratio = (r["close"] / p["open_price"]) if r and p["open_price"] else 1.0
        return p["units"] * (1 - buy) * ratio * (1 - sell)
    return p["qty"] * (last_price(c, p["kind"]) or p["open_price"]) * (1 - sell)


def fnum_(x):
    return "{:,.0f}".format(x) if x else "-"


def pos_table(c, s, kinds, stocks, now):
    fr_m = f(s, "fund_monthly_pct")
    rows = ""
    q = "SELECT * FROM positions WHERE status IN ('open','hold','pending') AND kind IN (%s) ORDER BY due_ts" % ",".join("'%s'" % k for k in kinds)
    for p in c.execute(q):
        v = value_of(c, s, p, stocks)
        net = v / p["units"] - 1
        if p["status"] == "hold":
            rows += "<tr><td>%s</td><td>دستی</td><td>-</td><td dir=ltr>%s</td><td>-</td><td>-</td></tr>" % (
                {"gold": "طلا", "dollar": "دلار"}.get(p["kind"], escape(p["symbol"])), pc(net))
            continue
        if p["strategy"]:
            import signals as sg_
            try:
                pl = json.loads(p["plan"])["plan"]
            except Exception:
                pl = {}
            rows += "<tr><td>%s</td><td>برنامه · %s</td><td>%s</td><td dir=ltr>%s</td><td dir=ltr>%s</td><td dir=ltr>-</td></tr>" % (
                escape(p["symbol"]), sg_.SETUP_TITLES.get(p["strategy"], p["strategy"]),
                "در انتظار ورود" if p["status"] == "pending" else "باز", pc(net),
                ("%.0f%%" % (p["prob"] * 100)) if p["prob"] is not None else "-")
            rows += "<tr><td colspan=6><small>حد ضرر %s | هدف ۱ %s | هدف ۲ %s</small></td></tr>" % (
                fnum_(pl.get("stop")), fnum_(pl.get("t1")), fnum_(pl.get("t2")))
            continue
        t0 = datetime.fromisoformat(p["open_ts"])
        t1 = datetime.fromisoformat(p["due_ts"])
        held = (now - t0).total_seconds() / 86400.0
        total = max((t1 - t0).total_seconds() / 86400.0, 1)
        fr = (1 + fr_m) ** (held / 30.0) - 1
        rows += "<tr><td>%s</td><td>%s</td><td dir=ltr>%d/%d</td><td dir=ltr>%s</td><td dir=ltr>%s</td><td dir=ltr>%s</td></tr>" % (
            {"gold": "طلا", "dollar": "دلار"}.get(p["kind"], escape(p["symbol"])), "دستی" if p["src"] == "manual" else "برنامه", held, total, pc(net),
            pc(p["est"]) if p["est"] is not None else "-", pc(fr))
    if not rows:
        return "<small>معامله‌ای باز نیست.</small>"
    return ("<table><tr><td>نماد</td><td>منبع</td><td>روز</td><td>سود فعلی</td><td>تخمین</td><td>صندوق</td></tr>%s</table>"
            "<small>سود فعلی بعد از کارمزد فروش و تقریبی است.</small>" % rows)


def portfolio_html(c, s):
    now = datetime.now()
    fund = float(sget(c, "fund_units", "100"))
    total_cap = float(sget(c, "total_capital", "100"))
    stocks = stock_map(last_stocks(c))
    worst = {"gold": f(s, "worst_gold_pct"), "dollar": f(s, "worst_dollar_pct"), "stock": f(s, "worst_stock_pct")}
    inv, cur, risk = {}, {}, 0.0
    for p in c.execute("SELECT * FROM positions WHERE status IN ('open','hold','pending')"):
        key = (p["kind"], p["src"] or "auto")
        inv[key] = inv.get(key, 0.0) + p["units"]
        cur[key] = cur.get(key, 0.0) + value_of(c, s, p, stocks)
        risk += p["units"] * (p["risk_pct"] or worst[p["kind"]])
    gold_manual = cur.get(("gold", "manual"), 0.0)
    dollar_manual = cur.get(("dollar", "manual"), 0.0)
    rows = [("صندوق درآمد ثابت", fund, fund)]
    for kind, title in (("gold", "طلا"), ("dollar", "دلار"), ("stock", "سهام")):
        for src, label in (("manual", "دستی من"), ("auto", "برنامه")):
            k = (kind, src)
            if src == "manual" or k in inv:
                rows.append(("%s — %s" % (title, label), inv.get(k, 0.0), cur.get(k, 0.0)))
    t = "<tr><td>بخش</td><td>واحد وارد‌شده</td><td>ارزش فعلی</td></tr>"
    t += "".join("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (n, radar.fnum(a, 2), radar.fnum(b, 2)) for n, a, b in rows)
    t += "<tr><td><b>جمع</b></td><td><b>%s</b></td><td><b>%s</b></td></tr>" % (
        radar.fnum(sum(r[1] for r in rows), 2), radar.fnum(sum(r[2] for r in rows), 2))
    cap = f(s, "max_loss_pct") * total_cap
    warn = " <b>(بیشتر از سقف!)</b>" if risk > cap + 1e-9 else ""
    t += "<tr><td>بدترین زیان یک‌ماهه (برآورد)</td><td colspan=2>%s واحد از سقف %s%s</td></tr>" % (radar.fnum(risk, 1), radar.fnum(cap, 1), warn)
    t += ("<tr><td colspan=3><small>ستون «واحد وارد‌شده» تقسیم سرمایه است و جمعش همان کل سرمایه (به‌علاوهٔ سود صندوق) می‌ماند: "
          "هر چه به یک بخش بدهی، همان‌قدر از صندوق کم می‌شود. ستون «ارزش فعلی» با قیمت روز و کارمزد برآوردی حساب می‌شود، "
          "پس برای معامله‌های برنامه کمی کمتر است.</small></td></tr>")
    manual = ", ".join("%s:%s" % (p["symbol"], ("%g" % p["units"])) for p in c.execute(
        "SELECT * FROM positions WHERE src='manual' AND kind='stock' AND status='open'"))
    form = ("<form method=post action=/portfolio>"
            "<label>کل سرمایه مجازی (واحد)<input name=total value='%s'></label>"
            "<label>طلای دستی (واحد)<input name=gold value='%.2f'></label>"
            "<label>دلار دستی (واحد)<input name=dollar value='%.2f'></label>"
            "<label>سهام دستی: نماد:واحد با ویرگول (اگر واحد ننویسی ۵ می‌شود)<input name=stocks value='%s'></label>"
            "<button>ذخیره سبد</button></form>"
            "<small>هر چه به طلا/دلار/سهام اضافه کنی، همان‌قدر از صندوق کم می‌شود (و برعکس). "
            "سهام دستی تا پایان افق پایش و با تخمین برنامه مقایسه می‌شود؛ تغییر واحد یعنی شروع دوباره.</small>" % (
                escape("%g" % total_cap), gold_manual, dollar_manual, escape(manual)))
    msg = sget(c, "portfolio_msg")
    out = "<div class=card><h2>سبد مجازی من (قابل ویرایش)</h2><table>%s</table>%s%s</div>" % (
        t, ("<p>%s</p>" % escape(msg)) if msg else "", form)
    out += "<div class=card><h2>سبد سهام مجازی (پیشنهاد برنامه + نمادهای دستی من)</h2>%s</div>" % pos_table(c, s, ["stock"], stocks, now)
    out += "<div class=card><h2>طلا و دلار مجازی</h2>%s</div>" % pos_table(c, s, ["gold", "dollar"], stocks, now)
    allc = c.execute("SELECT * FROM positions WHERE status='closed'").fetchall()
    wins = sum(1 for p in allc if p["net"] > p["fund"])
    score = "هنوز معامله‌ای بسته نشده" if not allc else "%d معامله بسته: %d بار صندوق را شکست داد؛ میانگین %s در برابر صندوق %s" % (
        len(allc), wins, pc(sum(p["net"] for p in allc) / len(allc)), pc(sum(p["fund"] for p in allc) / len(allc)))
    learn_rows = ""
    for kind, title in (("gold", "طلا"), ("dollar", "دلار"), ("stock", "سهام")):
        lr = learn(c, kind)
        if lr["real"] is None:
            learn_rows += "<li>%s: %d معامله بسته (برای یادگیری حداقل ۵ لازم است)</li>" % (title, lr["n"])
        else:
            learn_rows += "<li>%s: %d معامله؛ واقعی %s، صندوق %s، خطای تخمین %s%s</li>" % (
                title, lr["n"], pc(lr["real"]), pc(lr["fund"]), pc(lr["bias"]),
                " ← پیشنهاد متوقف" if lr["bad"] else "")
    cl = c.execute("SELECT * FROM positions WHERE status='closed' ORDER BY close_ts DESC LIMIT 8").fetchall()
    rows = "".join("<tr><td>%s</td><td dir=ltr>%s</td><td dir=ltr>%s</td><td dir=ltr>%s</td></tr>" % (
        escape(p["symbol"]), pc(p["net"]), pc(p["est"]) if p["est"] is not None else "-", pc(p["fund"])) for p in cl)
    out += ("<div class=card><h2>نتیجه و یادگیری</h2><p>%s</p><ul>%s</ul>"
            "<table><tr><td>نماد</td><td>واقعی</td><td>تخمین</td><td>صندوق</td></tr>%s</table>"
            "<small>یادگیری ساده است: اگر تخمین‌ها خوش‌بینانه بودند، برنامه برتری بیشتری می‌خواهد؛ "
            "اگر معامله‌های اخیر از صندوق عقب بودند، آن دسته را موقتاً متوقف می‌کند. هوش مصنوعی پیچیده نیست.</small></div>" % (
                score, learn_rows, rows))
    return out


def advice_html(c, s):
    age = price_age_h(c)
    if age is not None and age > MAX_PRICE_AGE_H:
        return ("<div class=card><h2>پیشنهاد امروز</h2><b style='color:#b00020'>قیمت‌ها %d ساعت قدیمی‌اند؛ "
                "پیشنهاد نمایش داده نمی‌شود. اول Run بزن.</b></div>" % age)
    ts = sget(c, "advice_ts")
    if not ts:
        return "<div class=card><h2>پیشنهاد امروز</h2>هنوز اجرا نشده. دکمهٔ Run را بزن.</div>"
    rows = ""
    for r in c.execute("SELECT * FROM advice WHERE kind!='holding'"):
        u = "%s واحد" % radar.fnum(r["units"], 1) if r["units"] else ""
        rows += "<tr><td><b>%s</b></td><td>%s %s</td></tr><tr><td colspan=2><small>%s</small></td></tr>" % (
            escape(r["symbol"]), escape(r["action"]), u, escape(r["detail"]))
    hold = "".join("<tr><td>%s</td><td>%s</td></tr>" % (escape(r["symbol"]), escape(r["detail"]))
                   for r in c.execute("SELECT * FROM advice WHERE kind='holding'"))
    out = ("<div class=card><h2>پیشنهاد امروز <small>(<bdi dir=ltr>%s</bdi>)</small></h2><table>%s</table>"
           "<small>مقدار «واحد» از سقف زیان %s٪ و بدترین افت هر دارایی حساب شده. این‌ها پیشنهاد آزمایشی است، "
           "نه توصیهٔ مالی؛ معامله‌های مجازی خودکار در دفترچه ثبت می‌شوند.</small></div>" % (
               ts[:16].replace("T", " "), rows, escape(s["max_loss_pct"])))
    if hold:
        out += ("<div class=card><h2>وضعیت سهام سبد واقعی من</h2><table>%s</table>"
                "<small>قاعدهٔ ساده و هنوز آزمایش‌نشده: بالا/پایین میانگین ۲۰ روز.</small></div>" % hold)
    return out
