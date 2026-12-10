# -*- coding: utf-8 -*-
"""
strategy.py - هماهنگ‌کنندهٔ موتور جدید سهام: بارگذاری داده، شاخص بازار، مجموعهٔ آموزش، آموزش مدل،
اسکن پیشنهادها، معاملهٔ مجازی با طرح ورود/خروج، مدل طلا و دلار، و بک‌تست.
"""
import json
import math
import time
from datetime import date, datetime, timedelta

import engine
import feeds
import ml
import radar
import signals as sg

BARS_PER_MONTH = 21.0


# ---------------- پایگاه داده ----------------
def init_v2(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS signals(day TEXT, symbol TEXT, code TEXT, setup TEXT, score REAL, grade TEXT,
        coverage REAL, conf TEXT, prob REAL, validated INTEGER, entry REAL, stop REAL, t1 REAL, t2 REAL,
        risk_pct REAL, units REAL, binding TEXT, note TEXT);
    CREATE TABLE IF NOT EXISTS bt_runs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, params TEXT,
        note TEXT, result TEXT);
    CREATE TABLE IF NOT EXISTS ml_models(kind TEXT PRIMARY KEY, ts TEXT, payload TEXT);
    """)
    cols = [r[1] for r in c.execute("PRAGMA table_info(positions)")]
    for col, typ in (("strategy", "TEXT"), ("plan", "TEXT"), ("sig_date", "INTEGER"), ("prob", "REAL"),
                     ("risk_pct", "REAL"), ("entry_date", "INTEGER"), ("stop", "REAL")):
        if col not in cols:
            c.execute("ALTER TABLE positions ADD COLUMN %s %s" % (col, typ))


def fnum(s, k, d):
    try:
        return float(s[k])
    except (KeyError, TypeError, ValueError):
        return d


def fund_for_bars(s, bars):
    """سود صندوق برای «bars» کندل معاملاتی (۲۱ کندل ≈ یک ماه)."""
    return (1 + fnum(s, "fund_monthly_pct", 2.5) / 100.0) ** (bars / BARS_PER_MONTH) - 1


def horizon_bars(s):
    return max(5, int(round(fnum(s, "horizon_days", 30) * 5.0 / 7.0)))


def set_job(c, msg):
    engine.sset(c, "job_msg", "%s %s" % (datetime.now().strftime("%H:%M:%S"), msg))
    c.commit()


# ---------------- بارگذاری ----------------
class Loaded:
    """داده‌های بارگذاری‌شدهٔ یک اجرا (کندل‌ها، شاخص بازار، ماکرو، جریان حقیقی) + گزارش کیفیت."""

    def __init__(self):
        self.stocks = {}      # code -> {"row", "s", "flow"}
        self.fail, self.stale, self.short = [], [], []
        self.macro = feeds.Macro()
        self.mkt = {}
        self.flow_on = False
        self.now = feeds.now_tehran()


def load_universe(c, s):
    n = int(fnum(s, "universe_n", 40))
    rows = [r for r in engine.last_stocks(c) if r["yval"] == 300 and r["code"]]
    rows.sort(key=lambda r: -(r["value"] or 0))
    return rows[:n]


def market_index(stocks):
    """شاخص هم‌وزن از بازده‌های روزانهٔ سهام بارگذاری‌شده: {تاریخ: (بالای EMA50؟, بازده ۲۰ روزه)}."""
    rets = {}
    for v in stocks.values():
        s = v["s"]
        for i in range(1, s.n):
            rets.setdefault(s.d[i], []).append(s.c[i] / s.c[i - 1] - 1)
    ds = sorted(d for d, r in rets.items() if len(r) >= max(3, len(stocks) // 3))
    level, lv = 100.0, []
    for d in ds:
        level *= 1 + sum(rets[d]) / len(rets[d])
        lv.append(level)
    ema = sg.ema_series(lv, 50)
    out = {}
    for i, d in enumerate(ds):
        if ema[i] is not None and i >= 20:
            out[d] = (1.0 if lv[i] > ema[i] else 0.0, lv[i] / lv[i - 20] - 1)
    return out


def load_all(c, s, progress=None, with_flow=True, with_macro=True):
    L = Loaded()
    feeds.flow_reset()
    days = int(fnum(s, "history_days", 800))
    uni = load_universe(c, s)
    for k, r in enumerate(uni):
        if progress:
            progress("دریافت تاریخچه %d/%d (%s)" % (k + 1, len(uni), r["symbol"]))
        try:
            cd = feeds.stock_candles(r["code"], days, L.now)
        except Exception:
            L.fail.append(r["symbol"])
            continue
        ok, lag = feeds.candle_freshness(cd, L.now)
        if len(cd) < 215:
            L.short.append("%s(%d)" % (r["symbol"], len(cd)))
            continue
        if not ok:
            L.stale.append("%s(%s)" % (r["symbol"], lag))
            continue
        L.stocks[r["code"]] = {"row": r, "s": sg.S(cd), "flow": {}}
        time.sleep(0.05)
    L.mkt = market_index(L.stocks)
    if with_macro:
        if progress:
            progress("دریافت شاخص‌های جهانی")
        L.macro.load(now=L.now)
    if with_flow and fnum(s, "use_flow", 1) >= 1 and L.stocks:
        empty = 0
        for k, (code, v) in enumerate(L.stocks.items()):
            if progress and k % 10 == 0:
                progress("جریان حقیقی/حقوقی %d/%d" % (k + 1, len(L.stocks)))
            v["flow"] = feeds.client_flow(code)
            if not v["flow"]:
                empty += 1
            if k == 2 and empty == 3:
                break          # آدرس جواب نمی‌دهد؛ بقیه را معطل نکن
        L.flow_on = feeds.FLOW_DIAG["parsed"] > 0
    return L


def ctx_for(L, v):
    return {"macro": L.macro, "mkt": L.mkt, "flow": v.get("flow") or None}


# ---------------- مجموعهٔ آموزش سهام ----------------
def stock_dataset(L, s, upto_date=None, step=2):
    """نمونه‌ها: [{'d','f','y','r'}]؛ برچسب = آیا خرید فردا و نگهداری H کندل (بعد از همهٔ هزینه‌ها) از صندوق بهتر بود؟"""
    cfg = sg.cfg_from_settings(s)
    H = horizon_bars(s)
    fund = fund_for_bars(s, H)
    out = []
    for v in L.stocks.values():
        st, ctx = v["s"], ctx_for(L, v)
        for i in range(205, st.n - H - 1, step):
            if upto_date is not None and st.d[i] > upto_date:
                break
            ok, _ = sg.gate(st, i, cfg)
            if not ok:
                continue
            e = i + 1
            if st.o[e] >= st.py[e] * (1 + 0.97 * cfg["limit_pct"]) or st.h[e] == st.l[e]:
                continue
            entry = st.o[e] * (1 + cfg["slip"])
            net = st.c[i + H] * (1 - cfg["slip"]) * (1 - cfg["sell_fee"]) / (entry * (1 + cfg["buy_fee"])) - 1
            out.append({"d": st.d[i], "f": sg.features_at(st, i, ctx), "y": 1 if net > fund else 0, "r": net})
    return out


def save_model(c, kind, model, report):
    payload = {"model": model, "report": report}
    c.execute("INSERT OR REPLACE INTO ml_models VALUES(?,?,?)",
              (kind, datetime.now().isoformat(timespec="seconds"), json.dumps(payload)))
    c.commit()


def load_model(c, kind):
    r = c.execute("SELECT ts, payload FROM ml_models WHERE kind=?", (kind,)).fetchone()
    if not r:
        return None
    p = json.loads(r["payload"])
    p["ts"] = r["ts"]
    return p


def train_stock_model(c, L, s, progress=None):
    ds = stock_dataset(L, s)
    if progress:
        progress("آموزش مدل سهام روی %d نمونه" % len(ds))
    names = sg.FEATS
    rep, _ = ml.walk_forward(ds, names, embargo_days=int(horizon_bars(s) * 1.4))
    if len(ds) < 300:
        rep["ok"] = False
    final = ml.train_final(ds, names) if len(ds) >= 300 else None
    if final:
        final["validated"] = bool(rep.get("ok"))
        save_model(c, "stock", final, rep)
    return rep, final


def model_age_days(c, kind):
    m = load_model(c, kind)
    if not m:
        return None
    return (datetime.now() - datetime.fromisoformat(m["ts"])).total_seconds() / 86400.0


# ---------------- اسکن پیشنهادها ----------------
def shrink_state(c):
    """ضریب اصلاح خودکار از معامله‌های مجازی بستهٔ مدل (احتمال پیش‌بینی‌شده در برابر نتیجهٔ واقعی)."""
    rows = c.execute("SELECT prob, net, fund FROM positions WHERE status='closed' AND strategy IS NOT NULL "
                     "AND prob IS NOT NULL ORDER BY close_ts DESC LIMIT 40").fetchall()
    hist = [(r["prob"], 1 if r["net"] > r["fund"] else 0) for r in rows]
    return ml.shrink_factor(hist)


def scan(c, L, s, model=None, shrink=1.0):
    """فهرست پیشنهادها برای آخرین کندل کامل هر سهم. هر مورد شامل طرح ورود/خروج، امتیاز، پوشش و احتمال."""
    cfg = sg.cfg_from_settings(s)
    min_score = fnum(s, "min_score", 60)
    total = float(engine.sget(c, "total_capital", "100"))
    unit_rial = fnum(s, "unit_value_mtoman", 10) * 1e7        # میلیون تومان → ریال
    out, skipped = [], {"gate": 0, "nosetup": 0}
    for code, v in L.stocks.items():
        st = v["s"]
        i = st.n - 1
        ok, why = sg.gate(st, i, cfg)
        if not ok:
            skipped["gate"] += 1
            continue
        sets = sg.setups_at(st, i, cfg)
        if not sets:
            skipped["nosetup"] += 1
            continue
        f = sg.features_at(st, i, ctx_for(L, v))
        p, pcov = (None, 0.0)
        if model:
            p, pcov = ml.predict(model, f)
            if p is not None:
                p = max(0.0, min(1.0, p * shrink))
        for sd in sets:
            comps = sg.factor_scores(f, sd["name"])
            score, cov = sg.renormalize(comps)
            if score is None:
                continue
            plan = sd["plan"]
            sz = sg.size_units(plan, total, fnum(s, "risk_per_trade_pct", 1.0), fnum(s, "max_pos_units", 25),
                               st.avgval20[i], unit_rial)
            validated = bool(model and model.get("validated"))
            keep = score >= min_score
            note = ""
            if validated and p is not None and p < model["thr"]:
                keep, note = False, "احتمال مدل (%.0f%%) زیر آستانهٔ تأییدشده (%.0f%%)" % (p * 100, model["thr"] * 100)
            elif not keep:
                note = "امتیاز %.0f کمتر از حداقل %.0f" % (score, min_score)
            out.append({"symbol": v["row"]["symbol"], "code": code, "setup": sd["name"], "score": score,
                        "grade": sg.grade(score), "coverage": cov, "conf": sg.confidence(cov), "prob": p,
                        "validated": validated, "plan": plan, "units": sz["units"], "binding": sz["binding"],
                        "keep": keep, "note": note, "sig_date": st.cd[i]["date"], "comps": comps})
    out.sort(key=lambda x: (-(x["prob"] if (x["validated"] and x["prob"] is not None) else 0), -x["score"]))
    return out, skipped


def save_signals(c, cands, day):
    c.execute("DELETE FROM signals")
    for x in cands:
        p = x["plan"]
        c.execute("INSERT INTO signals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (day, x["symbol"], x["code"], x["setup"], x["score"], x["grade"], x["coverage"], x["conf"],
                   x["prob"], 1 if x["validated"] else 0, p["entry"], p["stop"], p["t1"], p["t2"], p["risk_pct"],
                   x["units"], x["binding"], ("" if x["keep"] else x["note"])))
    c.commit()


# ---------------- معاملهٔ مجازی با طرح ----------------
def stock_by_code(L, code):
    v = L.stocks.get(code)
    return v["s"] if v else None


def risk_in_use(c, s):
    worst = {"gold": fnum(s, "worst_gold_pct", 20) / 100, "dollar": fnum(s, "worst_dollar_pct", 20) / 100,
             "stock": fnum(s, "worst_stock_pct", 30) / 100}
    used = 0.0
    for p in c.execute("SELECT * FROM positions WHERE status IN ('open','hold','pending')"):
        used += p["units"] * (p["risk_pct"] if p["risk_pct"] else worst.get(p["kind"], 0.3))
    return used


def open_paper(c, L, s, cands, now):
    """بالاترین پیشنهادهای نگه‌داشته‌شده را به معاملهٔ مجازی (در انتظار ورود فردا) تبدیل می‌کند."""
    fund = float(engine.sget(c, "fund_units", "100"))
    total = float(engine.sget(c, "total_capital", "100"))
    budget = fnum(s, "max_loss_pct", 10) / 100.0 * total
    used = risk_in_use(c, s)
    open_syms = {r["symbol"] for r in c.execute(
        "SELECT symbol FROM positions WHERE kind='stock' AND status IN ('open','pending')")}
    room = max(1, int(fnum(s, "stock_count", 3))) - len(open_syms)
    opened = []
    for x in cands:
        if room <= 0:
            break
        if not x["keep"] or x["symbol"] in open_syms:
            continue
        plan = x["plan"]
        units = min(x["units"], fund, (budget - used) / plan["risk_pct"])
        if units < 0.5:
            continue
        buy = fnum(s, "stock_buy_fee_pct", 0.5) / 100
        meta = {"plan": plan, "setup": x["setup"], "score": x["score"], "coverage": x["coverage"]}
        c.execute("INSERT INTO positions(kind,symbol,code,open_ts,open_price,units,qty,due_ts,status,src,est,"
                  "strategy,plan,sig_date,prob,risk_pct,stop) VALUES('stock',?,?,?,?,?,?,?, 'pending','auto',?,?,?,?,?,?,?)",
                  (x["symbol"], x["code"], now.isoformat(timespec="seconds"), plan["entry"], units,
                   units * (1 - buy) / plan["entry"], "9999-12-31T00:00:00", None, x["setup"], json.dumps(meta),
                   x["sig_date"], x["prob"], plan["risk_pct"], plan["stop"]))
        fund -= units
        used += units * plan["risk_pct"]
        room -= 1
        open_syms.add(x["symbol"])
        opened.append(x["symbol"])
    engine.sset(c, "fund_units", fund)
    return opened


def update_paper(c, L, s, now, notes):
    """معاملهٔ مجازی سهام را با کندل‌های واقعی دوباره شبیه‌سازی می‌کند: ورود، حد ضرر، اهداف، خروج."""
    cfg = sg.cfg_from_settings(s)
    fund = float(engine.sget(c, "fund_units", "100"))
    fr_m = fnum(s, "fund_monthly_pct", 2.5) / 100.0
    for p in c.execute("SELECT * FROM positions WHERE strategy IS NOT NULL AND status IN ('pending','open')").fetchall():
        st = stock_by_code(L, p["code"])
        if st is None:
            try:
                cd = feeds.stock_candles(p["code"], int(fnum(s, "history_days", 800)), L.now)
                st = sg.S(cd)
            except Exception:
                notes.append("%s: داده نیامد؛ بررسی به اجرای بعد موکول شد" % p["symbol"])
                continue
        sig_i = next((i for i in range(st.n - 1, -1, -1) if st.cd[i]["date"] <= p["sig_date"]), None)
        if sig_i is None:
            continue
        plan = json.loads(p["plan"])["plan"]
        r = sg.simulate_trade(st, sig_i, plan, cfg)
        if r["status"] == "pending":
            continue
        if r["status"] == "nofill":
            c.execute("UPDATE positions SET status='cancelled' WHERE id=?", (p["id"],))
            fund += p["units"]
            notes.append("%s: ورود انجام نشد (%s)" % (p["symbol"], r["reason"]))
            continue
        ent = st.cd[r["entry_i"]]
        c.execute("UPDATE positions SET status='open', open_price=?, entry_date=?, qty=? WHERE id=?",
                  (r["entry"], ent["date"], p["units"] * (1 - cfg["buy_fee"]) / r["entry"], p["id"]))
        if r["status"] == "closed":
            held = max(1, st.d[r["exit_i"]] - st.d[r["entry_i"]] + 1)
            fr = (1 + fr_m) ** (held / 30.0) - 1
            c.execute("UPDATE positions SET status='closed', close_ts=?, close_price=?, net=?, fund=? WHERE id=?",
                      (feeds.to_date(st.cd[r["exit_i"]]["date"]).isoformat() + "T12:30:00", r["exit"], r["net"], fr, p["id"]))
            fund += p["units"] * (1 + r["net"])
            notes.append("بسته شد: %s %s (%s) در برابر صندوق %s" % (p["symbol"], engine.pc(r["net"]), r["reason"], engine.pc(fr)))
    engine.sset(c, "fund_units", fund)


# ======================= مدل طلا و دلار =======================
FX_FEATS = ["ret5", "ret10", "ret20", "ret60", "d20", "d50", "rsi", "vol20", "m_ons", "m_dxy", "m_brent",
            "m_btc", "tether_prem", "tether_ret", "bubble"]
OUNCE_G = 31.1035


def bubble_series(gold, dollar, ons):
    """حباب طلا = قیمت طلا / قیمت منصفانه - ۱ ؛ قیمت منصفانه = اونس ÷ ۳۱.۱ × دلار × ۰.۷۵ (همه به ریال)."""
    import bisect
    dd, oo = [p[0] for p in dollar], [p[0] for p in ons]
    out = []
    for d, g in gold:
        a, b = bisect.bisect_right(dd, d) - 1, bisect.bisect_right(oo, d) - 1
        if a < 0 or b < 0 or d - dd[a] > 7 or d - oo[b] > 7:
            out.append(None)
            continue
        fair = ons[b][1] / OUNCE_G * dollar[a][1] * 0.75
        out.append(g / fair - 1 if fair else None)
    return out


def _asof(series, d, back=0):
    import bisect
    ds = [p[0] for p in series]
    i = bisect.bisect_right(ds, d) - 1 - back
    return series[i][1] if i >= 0 and d - series[i][0] <= 7 else None


class FX:
    """سری یک دارایی (طلا یا دلار) و ویژگی‌های آن؛ فقط به دادهٔ تا همان روز نگاه می‌کند."""

    def __init__(self, pts, macro, tether, bubble=None):
        self.ds = [p[0] for p in pts]
        self.px = [p[1] for p in pts]
        self.macro, self.tether, self.bubble = macro, tether, bubble
        self.sma20 = sg.sma_series(self.px, 20)
        self.sma50 = sg.sma_series(self.px, 50)
        self.rsi = sg.rsi_series(self.px, 14)
        self.ret1 = [0.0] + [self.px[i] / self.px[i - 1] - 1 for i in range(1, len(self.px))]

    def features(self, i):
        f = {k: None for k in FX_FEATS}
        if i < 60:
            return f
        px = self.px
        f["ret5"], f["ret10"] = px[i] / px[i - 5] - 1, px[i] / px[i - 10] - 1
        f["ret20"], f["ret60"] = px[i] / px[i - 20] - 1, px[i] / px[i - 60] - 1
        w = self.ret1[i - 19:i + 1]
        m = sum(w) / 20
        vol = math.sqrt(sum((r - m) ** 2 for r in w) / 20)
        f["vol20"] = vol
        den = px[i] * vol + 1e-9
        f["d20"], f["d50"] = (px[i] - self.sma20[i]) / den, (px[i] - self.sma50[i]) / den
        f["rsi"] = (self.rsi[i] or 50.0) / 100.0
        d = self.ds[i]
        for key, name in (("ons", "m_ons"), ("dxy", "m_dxy"), ("brent", "m_brent"), ("btc", "m_btc")):
            f[name] = self.macro.ret(key, d, 20) if self.macro else None
        if self.tether and len(self.tether) >= 30:
            now_v = _asof(self.tether, d)
            old_v = _asof(self.tether, d - 14)
            f["tether_prem"] = now_v
            f["tether_ret"] = None if now_v is None or old_v is None else now_v - old_v
        if self.bubble is not None:
            f["bubble"] = self.bubble[i]
        return f


def fx_dataset(fx, s, kind, step=3):
    days = fnum(s, "horizon_days", 30)
    if kind == "gold":
        buy, sell = fnum(s, "gold_buy_fee_pct", 1) / 100, fnum(s, "gold_sell_fee_pct", 1) / 100
    else:
        buy = sell = fnum(s, "dollar_fee_pct", 0.5) / 100
    fund = (1 + fnum(s, "fund_monthly_pct", 2.5) / 100) ** (days / 30.0) - 1
    out, j = [], 0
    for i in range(60, len(fx.px), step):
        while j < len(fx.px) and fx.ds[j] < fx.ds[i] + days:
            j += 1
        if j >= len(fx.px):
            break
        net = fx.px[j] / fx.px[i] * (1 - sell) / (1 + buy) - 1
        out.append({"d": fx.ds[i], "f": fx.features(i), "y": 1 if net > fund else 0, "r": net})
    return out


def fx_prepare(c, macro):
    """سری‌های طلا/دلار و تتر. هر چه نیامد None می‌ماند (مدل بدون آن کار می‌کند)."""
    gold = dollar = None
    try:
        gold, dollar = engine.tgju_series("geram18"), engine.tgju_series("price_dollar_rl")
    except Exception:
        pass
    return gold, dollar, feeds.tether_premium_series(c)


def train_fx(c, s, macro, progress=None):
    gold, dollar, tether = fx_prepare(c, macro)
    reps = {}
    ons = None
    if "ons" in macro.series:
        ons = list(zip(*macro.series["ons"]))
    for kind, pts in (("gold", gold), ("dollar", dollar)):
        if not pts:
            reps[kind] = {"ok": False, "reasons": ["داده نیامد"], "n": 0}
            continue
        bub = bubble_series(pts, dollar, ons) if (kind == "gold" and dollar and ons) else None
        fx = FX(pts, macro, tether, bub)
        ds = fx_dataset(fx, s, kind)
        if progress:
            progress("آموزش مدل %s روی %d نمونه" % ("طلا" if kind == "gold" else "دلار", len(ds)))
        rep, _ = ml.walk_forward(ds, FX_FEATS, embargo_days=int(fnum(s, "horizon_days", 30)), min_train=300, min_test=120)
        reps[kind] = rep
        if len(ds) >= 300:
            final = ml.train_final(ds, FX_FEATS)
            final["validated"] = bool(rep.get("ok"))
            save_model(c, kind, final, rep)
    return reps


def fx_overlay(c, s, adv, macro):
    """روی پیشنهاد طلا/دلار: احتمال مدل را می‌نویسد؛ فقط اگر مدل «تأییدشده» باشد و احتمال زیر آستانه، وتو می‌کند."""
    gold, dollar, tether = fx_prepare(c, macro)
    ons = list(zip(*macro.series["ons"])) if "ons" in macro.series else None
    shrink, _ = shrink_state(c)
    for kind, pts in (("gold", gold), ("dollar", dollar)):
        m = load_model(c, kind)
        if not pts or not m:
            continue
        bub = bubble_series(pts, dollar, ons) if (kind == "gold" and dollar and ons) else None
        fx = FX(pts, macro, tether, bub)
        p, cov = ml.predict(m["model"], fx.features(len(pts) - 1))
        ok, text, est = adv[kind]
        if p is None:
            adv[kind] = (ok, text + " | مدل ML: داده کافی نیست", est)
            continue
        p = max(0.0, min(1.0, p * shrink))
        thr = m["model"]["thr"]
        val = m["model"].get("validated")
        note = "مدل ML (%s): احتمال بهتر از صندوق بودن %.0f%% (آستانه %.0f%%)" % (
            "تأییدشده" if val else "تأییدنشده؛ فقط نمایشی", p * 100, thr * 100)
        if val and fnum(s, "ml_gate", 1) >= 1 and p < thr and ok:
            ok, note = False, "⛔ " + note + " ← وتوی مدل"
        adv[kind] = (ok, text + " | " + note, est)


# ======================= بک‌تست =======================
SETUP_ORDER = ("pullback", "breakout", "squeeze", "halftrend")


def trade_stats(trades, s):
    cl = [t for t in trades if t["status"] == "closed"]
    out = {"n": len(cl), "open": len([t for t in trades if t["status"] == "open"])}
    if not cl:
        return out
    nets = [t["net"] for t in cl]
    wins = [x for x in nets if x > 0]
    loss = [x for x in nets if x <= 0]
    out.update({
        "win": len(wins) / len(cl), "avg": sum(nets) / len(cl), "avg_r": sum(t["r"] for t in cl) / len(cl),
        "pf": (sum(wins) / abs(sum(loss))) if loss and sum(loss) != 0 else None,
        "beat_fund": sum(1 for t in cl if t["net"] > fund_for_bars(s, t["bars"])) / len(cl),
        "bars": sum(t["bars"] for t in cl) / len(cl),
    })
    streak = best = 0
    for t in sorted(cl, key=lambda t: t["exit_d"]):
        streak = streak + 1 if t["net"] <= 0 else 0
        best = max(best, streak)
    out["max_lose_streak"] = best
    return out


def portfolio_curve(trades, risk_pct, max_pos, max_frac=0.25, d0=None, d1=None, fund_m=0.0):
    """
    سرمایه با ریسک ثابت هر معامله و سقف موقعیت هم‌زمان. خروجی:
    (بازده فقط معامله‌ها، بیشینهٔ افت، تعداد انجام‌شده، بازده با سود صندوق روی پول بیکار یا None)
    بخش «پول بیکار» منصفانه‌تر برای مقایسه با صندوق است: سرمایه‌ای که در معامله نیست، سود صندوق می‌گیرد.
    """
    cl = sorted([t for t in trades if t["status"] == "closed"], key=lambda t: t["entry_d"])
    live, eq, peak, mdd, took = [], 1.0, 1.0, 0.0, 0
    events, acc = [], []
    for t in cl:
        live = [x for x in live if x > t["entry_d"]]
        if len(live) >= max_pos:
            continue
        live.append(t["exit_d"])
        frac = min(risk_pct / 100.0 / t["risk_pct"], max_frac)
        events.append((t["exit_d"], frac * t["net"]))
        acc.append((t["entry_d"], t["exit_d"], frac, t["net"]))
        took += 1
    for _, g in sorted(events):
        eq *= 1 + g
        peak = max(peak, eq)
        mdd = max(mdd, 1 - eq / peak)
    cash = None
    if d0 is not None and d1 is not None:
        daily = (1 + fund_m) ** (1 / 30.0) - 1
        ex = {}
        for e_, x_, fr_, nt_ in acc:
            ex.setdefault(x_, []).append((fr_, nt_))
        cash = 1.0
        for day in range(d0, d1 + 1):
            invested = sum(fr_ for e_, x_, fr_, nt_ in acc if e_ <= day < x_)
            cash *= 1 + max(0.0, 1 - invested) * daily
            for fr_, nt_ in ex.get(day, []):
                cash *= 1 + fr_ * nt_
        cash -= 1
    return eq - 1, mdd, took, cash


def run_backtest(c, s, params, progress=None, L=None):
    """
    بک‌تست استراتژی سهام روی داده‌های TSETMC. params: lookback (کندل معاملاتی، حداقل ۲۰)، use_ml، setups، max_pos، note.
    خروجی: دیکشنری گزارش (قابل ذخیره) یا {'error':...}.
    """
    lookback = max(20, int(params.get("lookback", 120)))
    setups = [x for x in params.get("setups", SETUP_ORDER) if x in SETUP_ORDER] or list(SETUP_ORDER)
    cfg = sg.cfg_from_settings(s)
    risk_pct = fnum(s, "risk_per_trade_pct", 1.0)
    max_pos = int(params.get("max_pos", fnum(s, "stock_count", 3)))
    min_score = fnum(s, "min_score", 60)
    L = L or load_all(c, s, progress, with_flow=True, with_macro=True)
    if len(L.stocks) < 5:
        return {"error": "کمتر از ۵ سهم داده کامل دارند (%d). اول Run را بزن تا فهرست سهام ذخیره شود." % len(L.stocks)}
    ref = max(L.stocks.values(), key=lambda v: v["s"].n)["s"]
    start_i = ref.n - 1 - lookback
    if start_i < 205:
        return {"error": "تاریخچه برای %d کندل آزمون کافی نیست؛ «روزهای تاریخچه» را در تنظیمات بیشتر کن یا بازهٔ آزمون را کمتر." % lookback}
    start_d, end_d = ref.d[start_i], ref.d[-1]
    if progress:
        progress("آماده‌سازی مدل (فقط با داده‌های پیش از شروع آزمون)")
    model, rep_pre = None, {}
    if params.get("use_ml", True):
        ds_pre = stock_dataset(L, s, upto_date=start_d - int(horizon_bars(s) * 1.4))
        if len(ds_pre) >= 600:
            rep_pre, _ = ml.walk_forward(ds_pre, sg.FEATS, embargo_days=int(horizon_bars(s) * 1.4))
            model = ml.train_final(ds_pre, sg.FEATS)
    sigs = []
    for code, v in L.stocks.items():
        st, ctx = v["s"], ctx_for(L, v)
        for i in range(max(205, st.n - 1 - lookback), st.n - 1):
            ok, _ = sg.gate(st, i, cfg)
            if not ok:
                continue
            best = None
            f = None
            for sd in sg.setups_at(st, i, cfg):
                if sd["name"] not in setups:
                    continue
                f = f or sg.features_at(st, i, ctx)
                score, cov = sg.renormalize(sg.factor_scores(f, sd["name"]))
                if score is not None and (best is None or score > best[0]):
                    best = (score, cov, sd)
            if best:
                p = ml.predict(model, f)[0] if model else None
                sigs.append({"code": code, "sym": v["row"]["symbol"], "i": i, "score": best[0], "setup": best[2]["name"],
                             "plan": best[2]["plan"], "p": p})

    def simulate(selected, cfg_use=None):
        cfg_use = cfg_use or cfg
        busy, trades = {}, []
        for sg_ in sorted(selected, key=lambda x: (x["code"], x["i"])):
            st = L.stocks[sg_["code"]]["s"]
            if sg_["i"] < busy.get(sg_["code"], -1):
                continue
            r = sg.simulate_trade(st, sg_["i"], sg_["plan"], cfg_use)
            if r["status"] in ("pending", "nofill"):
                continue
            tr = dict(r, sym=sg_["sym"], setup=sg_["setup"], risk_pct=sg_["plan"]["risk_pct"], entry_d=st.d[r["entry_i"]])
            tr["exit_d"] = st.d[r["exit_i"]] if r["status"] == "closed" else st.d[-1]
            trades.append(tr)
            busy[sg_["code"]] = (r["exit_i"] if r["status"] == "closed" else st.n) + 1
        return trades

    base_sel = [x for x in sigs if x["score"] >= min_score]
    variants = {"قاعده‌ها (امتیاز ≥ %d)" % min_score: base_sel}
    for nm in setups:
        variants["فقط %s" % sg.SETUP_TITLES[nm]] = [x for x in base_sel if x["setup"] == nm]
    variants["قاعده‌ها + خروج HalfTrend"] = base_sel
    variants["قاعده‌ها + خروج روندی (بدون هدف)"] = base_sel
    variants["قاعده‌ها + خروج روندی + HalfTrend"] = base_sel
    if model:
        variants["قاعده‌ها + فیلتر مدل ML"] = [x for x in base_sel if x["p"] is not None and x["p"] >= model["thr"]]
    cfg_over = {"قاعده‌ها + خروج HalfTrend": dict(cfg, ht_exit=True),
                "قاعده‌ها + خروج روندی (بدون هدف)": dict(cfg, trend_hold=True),
                "قاعده‌ها + خروج روندی + HalfTrend": dict(cfg, trend_hold=True, ht_exit=True)}
    fund_m = fnum(s, "fund_monthly_pct", 2.5) / 100.0
    results = {}
    for nm, sel in variants.items():
        tr = simulate(sel, cfg_over.get(nm))
        st_ = trade_stats(tr, s)
        eq, dd, took, cash = portfolio_curve(tr, risk_pct, max_pos, d0=start_d, d1=end_d, fund_m=fund_m)
        st_.update({"signals": len(sel), "equity": eq, "mdd": dd, "took": took, "equity_cash": cash})
        results[nm] = st_
    # مقایسه‌ها
    bh = []
    for v in L.stocks.values():
        st = v["s"]
        i0 = max(205, st.n - 1 - lookback)
        bh.append(st.c[-1] / st.o[i0 + 1] - 1)
    bars = ref.n - 1 - start_i
    res = {
        "ts": datetime.now().isoformat(timespec="seconds"), "lookback": lookback, "stocks": len(L.stocks),
        "from": ref.cd[start_i]["date"], "to": ref.cd[-1]["date"], "bars": bars, "setups": setups,
        "fund": fund_for_bars(s, bars), "buy_hold": sum(bh) / len(bh), "results": results, "signals_total": len(sigs),
        "ml": ({"validated_pre": bool(rep_pre.get("ok")), "auc": rep_pre.get("auc"), "reasons": rep_pre.get("reasons"),
                "thr": model["thr"]} if model else None),
        "flow_used": L.flow_on, "macro_used": sorted(L.macro.series), "fail": L.fail[:10], "stale": L.stale[:10],
        "max_pos": max_pos, "risk_pct": risk_pct,
        "cfg": {k: cfg[k] for k in ("buy_fee", "sell_fee", "slip", "time_stop", "max_hold", "t1_r", "t2_r", "partial_frac")},
    }
    res["description"] = describe(res)
    return res


def describe(r):
    """توضیح کوتاه و صادقانهٔ روش آزمون (به‌صورت متن فارسی)."""
    d = lambda i: feeds.to_date(i).isoformat()
    cf = r["cfg"]
    lines = [
        "روش آزمون: %d سهم پرمعاملهٔ امروز بورس تهران، داده‌های روزانهٔ TSETMC (قیمت‌ها برای افزایش سرمایه/سود نقدی تعدیل شده)." % r["stocks"],
        "دورهٔ آزمون: %s تا %s (%d کندل معاملاتی). سیگنال در پایان هر روز ساخته می‌شود و ورود با قیمت بازگشایی روز بعد است؛ "
        "اگر بازگشایی در صف خرید یا بیرون از طرح بود، ورود انجام نمی‌شود." % (d(r["from"]), d(r["to"]), r["bars"]),
        "HalfTrend: amplitude=2، channel deviation=2، ATR=100 (ترجمهٔ مستقیم Pine Script اصلی). در نسخهٔ «خروج HalfTrend» با سیگنال فروش آن، در بازگشایی کندل بعد فروخته می‌شود. در «خروج روندی» هدفی نیست و فقط حد ضرر متحرک (۳ ATR زیر بیشینه) تا سقف ۶۰ کندل نگه می‌دارد.",
        "ستون «با سود صندوق»: سرمایه‌ای که در معامله نیست روزانه سود صندوق می‌گیرد (مقایسهٔ منصفانه‌تر با صندوق). معامله‌های هنوز باز در پایان دوره حساب نشده‌اند.",
        "استراتژی‌ها: %s. حد ضرر بر پایهٔ ساختار قیمت و دست‌کم ۱٫۵ ATR؛ فروش %.0f٪ در هدف %sR و بعد حد ضرر سر‌به‌سر با دنبال‌کردن؛ "
        "هدف نهایی %sR؛ توقف زمانی %d کندل؛ سقف نگهداری %d کندل. اگر در یک کندل هم حد ضرر و هم هدف رد شود، حد ضرر فرض می‌شود."
        % ("، ".join(sg.SETUP_TITLES[x] for x in r["setups"]), cf["partial_frac"] * 100, cf["t1_r"], cf["t2_r"], cf["time_stop"], cf["max_hold"]),
        "هزینه‌ها: کارمزد خرید %.2f٪، فروش %.2f٪ (شامل مالیات)، لغزش %.2f٪ هر طرف. ریسک هر معامله %s٪ از سرمایه و حداکثر %d موقعیت هم‌زمان." % (
            cf["buy_fee"] * 100, cf["sell_fee"] * 100, cf["slip"] * 100, r["risk_pct"], r["max_pos"]),
    ]
    if r.get("ml"):
        lines.append("مدل ML فقط با داده‌های پیش از شروع آزمون (و فاصلهٔ ایمنی) آموزش دید؛ اعتبار آن روی داده‌ی ندیده: %s."
                     % ("تأیید شد" if r["ml"]["validated_pre"] else "تأیید نشد"))
    lines.append("محدودیت‌ها: سهم‌ها از روی «امروز» انتخاب شده‌اند (سوگیری بقا: سهم‌هایی که ریزش یا حذف شده‌اند در آزمون نیستند)؛ "
                 "نمونه‌ها هم‌پوشان‌اند؛ دورهٔ کوتاه از نظر آماری ضعیف است و گذشته تضمین آینده نیست.")
    return "\n".join(lines)


# ======================= اجرای خودکار در هر Run =======================
def build_quality(c, L, skipped, problems):
    macro = {}
    for k in feeds.GLOBALS:
        last = L.macro.last(k)
        if last:
            d = last[0]
            macro[k] = {"last": last[1], "ret20": L.macro.ret(k, d, 20), "trend": L.macro.trend(k, d, 20), "src": L.macro.src.get(k, "?")}
    snap = feeds.stock_snapshot_quality(engine.last_stocks(c))
    teth = feeds._tether_raw(c)
    teth_ok = feeds.tether_premium_series(c)
    if feeds.FLOW_DIAG["rows"] and not feeds.FLOW_DIAG["parsed"]:
        problems = problems + ["جریان حقیقی: ردیف آمد ولی نام فیلدها ناشناخته است: %s" % "، ".join(feeds.FLOW_DIAG["keys"])]
    problems = problems + feeds.tether_diag(c)
    return {"loaded": len(L.stocks), "failed": len(L.fail), "stale": len(L.stale), "short": len(L.short),
            "flow": L.flow_on, "flow_rows": feeds.FLOW_DIAG["parsed"],
            "macro": macro, "macro_notes": {k: v for k, v in L.macro.notes.items() if v},
            "snap_score": snap["score"], "snap_rows": snap["rows"], "problems": problems,
            "tether": ({"prem": teth[-1][2], "days": len(teth_ok), "suspect": abs(teth[-1][2]) > feeds.TETHER_MAX_ABS} if teth else None)}


def strategy_run(c, s, now, adv, notes):
    """بخش موتور جدید در هر Run: به‌روزرسانی معاملهٔ مجازی، آموزش در صورت نیاز، اسکن، باز‌کردن معاملهٔ مجازی."""
    L = load_all(c, s)
    problems = []
    if L.fail:
        problems.append("خطای دریافت تاریخچه: " + "، ".join(L.fail[:4]))
    if L.short:
        problems.append("تاریخچهٔ کوتاه (کمتر از ۲۱۵ کندل، برای شاخص‌ها کافی نیست): " + "، ".join(L.short[:4]))
    if L.stale:
        problems.append("تاریخچه قدیمی: " + "، ".join(L.stale[:4]))
    update_paper(c, L, s, now, notes)
    c.commit()
    age = model_age_days(c, "stock")
    if L.stocks and (age is None or age > fnum(s, "ml_retrain_days", 7)):
        try:
            train_stock_model(c, L, s)
            train_fx(c, s, L.macro)
        except Exception as e:
            problems.append("آموزش مدل: %s" % str(e)[:50])
    mrow = load_model(c, "stock")
    model = mrow["model"] if mrow else None
    shrink, _ = shrink_state(c)
    cands, skipped = scan(c, L, s, model, shrink)
    fresh = engine.hours_since(c, "stocks") <= engine.FRESH_RUN_H
    opened = open_paper(c, L, s, cands, now) if (fresh and L.stocks) else []
    if opened:
        notes.append("معاملهٔ مجازی جدید (در انتظار ورود فردا): " + "، ".join(opened))
    if not fresh:
        notes.append("⛔ قیمت سهام تازه نیامد؛ معاملهٔ مجازی جدید باز نشد")
    save_signals(c, cands, now.isoformat(timespec="seconds"))
    engine.sset(c, "signals_ts", now.isoformat(timespec="seconds"))
    engine.sset(c, "v2_skipped", "بدون الگو: %d | رد دروازهٔ ایمنی (نقدشوندگی/صف/نوسان/داده): %d | بررسی‌شده: %d سهم" % (
        skipped["nosetup"], skipped["gate"], len(L.stocks)))
    try:
        fx_overlay(c, s, adv, L.macro)
    except Exception as e:
        problems.append("مدل طلا/دلار: %s" % str(e)[:50])
    engine.sset(c, "v2_quality", json.dumps(build_quality(c, L, skipped, problems)))
    c.commit()
    return len([x for x in cands if x["keep"]])


# ======================= کار پس‌زمینه (آموزش / بک‌تست) =======================
import threading

JOB = {"running": False}


def start_job(kind, params=None):
    if JOB["running"] or engine.STATE.get("running"):
        return False
    JOB["running"] = True
    threading.Thread(target=_job_safe, args=(kind, params or {}), daemon=True).start()
    return True


def _job_safe(kind, params):
    c = radar.db()
    try:
        s = radar.get_settings(c)
        prog = lambda m: set_job(c, m)
        set_job(c, "شروع")
        if kind == "train":
            L = load_all(c, s, prog)
            if not L.stocks:
                set_job(c, "خطا: سهمی بارگذاری نشد (اول Run بزن)")
            else:
                rep, _ = train_stock_model(c, L, s, prog)
                fx = train_fx(c, s, L.macro, prog)
                set_job(c, "آموزش تمام شد. سهام: %s | طلا: %s | دلار: %s" % tuple(
                    "تأییدشده" if r.get("ok") else "تأییدنشده" for r in (rep, fx.get("gold", {}), fx.get("dollar", {}))))
        elif kind == "backtest":
            res = run_backtest(c, s, params, prog)
            if "error" in res:
                set_job(c, "خطا: " + res["error"])
            else:
                c.execute("INSERT INTO bt_runs(ts,kind,params,note,result) VALUES(?,?,?,?,?)",
                          (res["ts"], "stocks", json.dumps({k: v for k, v in params.items() if k != "note"}),
                           params.get("note", ""), json.dumps(res)))
                c.commit()
                set_job(c, "بک‌تست تمام شد")
    except Exception as e:
        set_job(c, "خطا: %r" % (e,))
    finally:
        JOB["running"] = False
        c.close()
