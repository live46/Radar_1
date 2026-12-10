# -*- coding: utf-8 -*-
"""
signals.py - شاخص‌ها، الگوهای ورود، شبیه‌ساز خروج، امتیازدهی و اندازهٔ موقعیت برای سهام بورس تهران.

اصول (از ATLAS و پیشنهادها):
  1) هیچ تابعی از آینده استفاده نمی‌کند: همهٔ شاخص‌ها در اندیس i فقط به کندل‌های ≤ i نگاه می‌کنند.
  2) «نبودِ داده ≠ صفر»: عامل ناموجود None می‌شود، وزن‌ها دوباره نرمال می‌شوند و «پوشش» گزارش می‌شود.
  3) «امتیاز» از «اجازهٔ معامله» جداست: اول دروازهٔ ایمنی (نقدشوندگی، صف، داده)، بعد امتیاز.
  4) ورود و خروج با یک شبیه‌ساز مشترک: همان کدی که بک‌تست می‌زند، معاملهٔ مجازی زنده را هم می‌سنجد.
"""
import math

# ---------------- تنظیمات پیش‌فرض (اعداد قابل ویرایش، نه پخش‌شده در کد) ----------------
CFG = {
    "min_avg_value": 1e11,     # حداقل میانگین ارزش معاملات ۲۰ روزه (ریال) = ۱۰ میلیارد تومان
    "limit_pct": 0.03,         # حد نوسان روزانه
    "slip": 0.003,             # لغزش قیمت هر طرف
    "buy_fee": 0.005, "sell_fee": 0.01,   # کارمزد خرید / فروش (شامل مالیات فروش)
    "partial_frac": 0.4,       # سهم فروش در هدف اول
    "t1_r": 1.5, "t2_r": 3.0,  # اهداف بر حسب R (فاصلهٔ حد ضرر)
    "trail_atr": 3.0,          # حد ضرر متحرک پس از هدف اول (ضریب ATR)
    "time_stop": 10,           # اگر بعد از این تعداد کندل پیشرفتی نشد، خروج
    "max_hold": 30,            # سقف نگهداری (کندل)
    "stop_atr_min": 1.5,       # حد ضرر دست‌کم این‌قدر ATR دور باشد (جلوگیری از نویز)
    "max_risk": 0.15,          # اگر فاصلهٔ حد ضرر بیش از ۱۵٪ شد، سیگنال رد
    "max_atr_pct": 0.10,       # نوسان بیش از ۱۰٪ = خارج از دروازه
    "ht_exit": False,          # خروج با سیگنال فروش HalfTrend (اختیاری؛ در بک‌تست جدا آزموده می‌شود)
    "trend_hold": False,       # خروج «روندی»: بدون هدف؛ فقط حد ضرر متحرک (برای بازار صعودی؛ در بک‌تست جدا آزموده می‌شود)
    "max_hold_trend": 60,      # سقف نگهداری در حالت روندی (کندل)
}

SCORE_W = {"trend": 0.20, "volume": 0.15, "flow": 0.15, "setup": 0.20,
           "momentum": 0.10, "market": 0.10, "macro": 0.10}
assert abs(sum(SCORE_W.values()) - 1.0) < 1e-9
GRADES = ((85, "A"), (70, "B"), (55, "C"), (40, "D"), (0, "F"))


def cfg_from_settings(s):
    """از تنظیمات صفحه (درصدها) به CFG. هر چیزی که تنظیم نشده باشد پیش‌فرض می‌ماند."""
    c = dict(CFG)
    def g(k, div=1.0, name=None):
        try:
            c[name or k] = float(s[k]) / div
        except (KeyError, TypeError, ValueError):
            pass
    g("stock_buy_fee_pct", 100.0, "buy_fee")
    g("stock_sell_fee_pct", 100.0, "sell_fee")
    g("slippage_pct", 100.0, "slip")
    g("price_limit_pct", 100.0, "limit_pct")
    g("min_avg_value_btoman", 1e-10, "min_avg_value")      # میلیارد تومان -> ریال  (×1e10)
    try:
        c["ht_exit"] = float(s["ht_exit"]) >= 1
    except (KeyError, TypeError, ValueError):
        pass
    return c


# ---------------- شاخص‌ها ----------------
def sma_series(x, n):
    out, s = [None] * len(x), 0.0
    for i, v in enumerate(x):
        s += v
        if i >= n:
            s -= x[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema_series(x, n):
    out = [None] * len(x)
    if len(x) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(x[:n]) / n
    out[n - 1] = e
    for i in range(n, len(x)):
        e = x[i] * k + e * (1 - k)
        out[i] = e
    return out


def rsi_series(x, n=14):
    out = [None] * len(x)
    if len(x) <= n:
        return out
    g = l = 0.0
    for i in range(1, n + 1):
        d = x[i] - x[i - 1]
        g += max(d, 0)
        l += max(-d, 0)
    ag, al = g / n, l / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(x)):
        d = x[i] - x[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr_series(h, l, c, n=14):
    out = [None] * len(c)
    if len(c) <= n:
        return out
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    a = sum(tr[1:n + 1]) / n
    out[n] = a
    for i in range(n + 1, len(c)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def supertrend_dir(h, l, c, atr, mult=3.0):
    """+1 روند صعودی، -1 نزولی، None تا وقتی ATR نیست."""
    out = [None] * len(c)
    fub = flb = None
    d = 1
    for i in range(len(c)):
        if atr[i] is None:
            continue
        hl2 = (h[i] + l[i]) / 2.0
        ub, lb = hl2 + mult * atr[i], hl2 - mult * atr[i]
        if fub is None:
            fub, flb, d = ub, lb, 1
        else:
            fub = ub if (ub < fub or c[i - 1] > fub) else fub
            flb = lb if (lb > flb or c[i - 1] < flb) else flb
            if d == -1 and c[i] > fub:
                d = 1
            elif d == 1 and c[i] < flb:
                d = -1
        out[i] = d
    return out


def halftrend_series(h, l, c, amplitude=2, dev_mult=2.0, atr_len=100):
    """
    HalfTrend (Alex Orekhov / everget). ترجمهٔ مستقیم Pine Script:
      trend: 0 = صعودی، 1 = نزولی؛ line = خط HalfTrend؛ buy/sell = لحظهٔ تغییر روند در پایان همان کندل؛
      age = تعداد کندل از آخرین تغییر روند؛ hi/lo = باند کانال (خط ± dev_mult × ATR(atr_len)/2).
    فقط به کندل‌های ≤ i نگاه می‌کند. حالت داخلی از کندل اول اجرا می‌شود (مثل Pine).
    """
    n = len(c)
    atr = atr_series(h, l, c, atr_len)
    trend, line = [0] * n, [None] * n
    buy, sell, age = [False] * n, [False] * n, [0] * n
    hi_b, lo_b = [None] * n, [None] * n
    t, nxt = 0, 0
    max_low, min_high = l[0], h[0]
    up = down = None
    for i in range(n):
        a = max(0, i - amplitude + 1)
        high_p, low_p = max(h[a:i + 1]), min(l[a:i + 1])
        full = (i - a + 1) == amplitude          # Pine: sma/highest تا پر نشدن پنجره na است
        highma = sum(h[a:i + 1]) / amplitude if full else None
        lowma = sum(l[a:i + 1]) / amplitude if full else None
        prev_low = l[i - 1] if i > 0 else l[i]
        prev_high = h[i - 1] if i > 0 else h[i]
        prev_t = t
        if nxt == 1:
            max_low = max(low_p, max_low)
            if highma is not None and highma < max_low and c[i] < prev_low:
                t, nxt, min_high = 1, 0, high_p
        else:
            min_high = min(high_p, min_high)
            if lowma is not None and lowma > min_high and c[i] > prev_high:
                t, nxt, max_low = 0, 1, low_p
        if t == 0:
            if i > 0 and prev_t != 0:
                up = down if down is not None else max_low
            else:
                up = max_low if up is None else max(max_low, up)
            ln = up
        else:
            if i > 0 and prev_t != 1:
                down = up if up is not None else min_high
            else:
                down = min_high if down is None else min(min_high, down)
            ln = down
        line[i], trend[i] = ln, t
        if i > 0 and t != prev_t:
            buy[i], sell[i] = (t == 0), (t == 1)
        age[i] = 0 if (i == 0 or t != prev_t) else age[i - 1] + 1
        if atr[i] is not None:
            hi_b[i], lo_b[i] = ln + dev_mult * atr[i] / 2.0, ln - dev_mult * atr[i] / 2.0
    return {"trend": trend, "line": line, "buy": buy, "sell": sell, "age": age, "hi": hi_b, "lo": lo_b}


def _roll_max_prev(x, n):
    """بیشینهٔ n مقدار «قبلی» (بدون خود i)."""
    out = [None] * len(x)
    for i in range(n, len(x)):
        out[i] = max(x[i - n:i])
    return out


def _roll_min_prev(x, n):
    out = [None] * len(x)
    for i in range(n, len(x)):
        out[i] = min(x[i - n:i])
    return out


def _mean_prev(x, n):
    out = [None] * len(x)
    for i in range(n, len(x)):
        out[i] = sum(x[i - n:i]) / n
    return out


class S:
    """همهٔ سری‌های یک سهم؛ فقط یک بار محاسبه می‌شوند."""

    def __init__(self, cd):
        self.cd = cd
        self.n = len(cd)
        self.o = [k["o"] for k in cd]
        self.h = [k["h"] for k in cd]
        self.l = [k["l"] for k in cd]
        self.c = [k["c"] for k in cd]
        self.py = [k["py"] for k in cd]
        self.v = [k["vol"] for k in cd]
        self.val = [k["val"] for k in cd]
        self.d = [k["d"] for k in cd]
        self.ema20 = ema_series(self.c, 20)
        self.ema50 = ema_series(self.c, 50)
        self.ema200 = ema_series(self.c, 200)
        self.rsi = rsi_series(self.c, 14)
        self.atr14 = atr_series(self.h, self.l, self.c, 14)
        self.atr10 = atr_series(self.h, self.l, self.c, 10)
        self.atr50 = atr_series(self.h, self.l, self.c, 50)
        self.st = supertrend_dir(self.h, self.l, self.c, self.atr10, 3.0)
        self.ht = halftrend_series(self.h, self.l, self.c)
        self.hh20 = _roll_max_prev(self.h, 20)
        self.hh10 = _roll_max_prev(self.h, 10)
        self.ll10 = _roll_min_prev(self.l, 10)
        self.avgv20 = _mean_prev(self.v, 20)
        self.avgval20 = _mean_prev(self.val, 20)


# ---------------- دروازهٔ ایمنی ----------------
def locked(s, i, lim):
    """کندلی که کل روز در صف خرید یا فروش بوده (بالا=پایین و در سقف/کف)."""
    if s.h[i] != s.l[i]:
        return None
    if s.c[i] >= s.py[i] * (1 + 0.97 * lim):
        return "up"
    if s.c[i] <= s.py[i] * (1 - 0.97 * lim):
        return "down"
    return None


def gate(s, i, cfg=CFG):
    """(ok, دلیل‌ها). اجازهٔ ورود را می‌دهد یا رد می‌کند؛ ربطی به امتیاز ندارد."""
    why = []
    if i < 205 or s.ema200[i] is None or s.atr14[i] is None:
        return False, ["تاریخچهٔ کافی نیست"]
    if s.avgval20[i] is None or s.avgval20[i] < cfg["min_avg_value"]:
        why.append("نقدشوندگی کم")
    lk = locked(s, i, cfg["limit_pct"])
    if lk:
        why.append("در صف %s" % ("خرید" if lk == "up" else "فروش"))
    if s.atr14[i] / s.c[i] > cfg["max_atr_pct"]:
        why.append("نوسان بیش از حد")
    return (not why), why


# ---------------- الگوهای ورود ----------------
def make_plan(entry, stop, atr, cfg=CFG):
    stop = min(stop, entry - cfg["stop_atr_min"] * atr)
    risk = entry - stop
    if risk <= 0 or risk / entry > cfg["max_risk"]:
        return None
    return {"entry": entry, "stop": stop, "t1": entry + cfg["t1_r"] * risk, "t2": entry + cfg["t2_r"] * risk,
            "risk_pct": risk / entry, "atr": atr}


def volr(s, i):
    return s.v[i] / s.avgv20[i] if s.avgv20[i] else None


def setups_at(s, i, cfg=CFG):
    """لیست الگوهای فعال در پایان کندل i: [{name, plan}]. فقط از دادهٔ ≤ i استفاده می‌کند."""
    out = []
    if i < 205 or s.ema200[i] is None or s.atr14[i] is None or s.hh20[i] is None:
        return out
    c, atr, e20, e50, e200 = s.c[i], s.atr14[i], s.ema20[i], s.ema50[i], s.ema200[i]
    vr = volr(s, i)
    # ۱) پولبک در روند صعودی
    if e50 > e200 and c > e50 and c > e20 and s.rsi[i] is not None and 40 <= s.rsi[i] <= 65:
        touched = min(s.l[i - 3:i + 1]) <= e20 + 0.5 * atr
        if touched and c > s.h[i - 1]:
            p = make_plan(c, min(s.l[i - 4:i + 1]) - atr, atr, cfg)
            if p:
                out.append({"name": "pullback", "plan": p})
    # ۲) شکست مقاومت ۲۰ روزه با حجم
    lvl = s.hh20[i]
    if c > lvl * 1.002 and vr is not None and vr >= 1.5 and c > e50:
        p = make_plan(c, lvl - atr, atr, cfg)
        if p:
            out.append({"name": "breakout", "plan": p})
    # ۳) شکست بعد از فشردگی نوسان
    if (s.atr10[i] and s.atr50[i] and s.atr10[i] / s.atr50[i] <= 0.7 and s.hh10[i] is not None
            and (max(s.h[i - 10:i]) - min(s.l[i - 10:i])) / c <= 0.08
            and c > e50 and c > s.hh10[i] and vr is not None and vr >= 1.2):
        p = make_plan(c, s.ll10[i] - 0.5 * atr, atr, cfg)
        if p:
            out.append({"name": "squeeze", "plan": p})
    # ۴) تغییر روند HalfTrend به صعودی (فیلتر: بالای EMA50 و RSI نه اشباع)
    if s.ht["buy"][i] and c > e50 and s.rsi[i] is not None and s.rsi[i] < 75:
        p = make_plan(c, min(s.ht["line"][i], s.l[i]) - atr, atr, cfg)
        if p:
            out.append({"name": "halftrend", "plan": p})
    return out


SETUP_TITLES = {"pullback": "پولبک در روند صعودی", "breakout": "شکست مقاومت با حجم", "squeeze": "شکست پس از فشردگی",
                "halftrend": "تغییر روند HalfTrend"}


# ---------------- ویژگی‌ها برای امتیاز و یادگیری ماشین ----------------
FEATS = ["t_ema", "d20", "d50", "rsi", "ret5", "ret20", "atrp", "squeeze", "volr", "valr", "brk", "pull",
         "st", "ht", "ht_dist", "ht_age", "rng10", "mkt", "mkt_ret", "m_brent", "m_copper", "m_spx", "m_dxy", "m_btc", "m_ons",
         "flow5", "power"]


def _flow_feats(flow, s, i):
    """جریان حقیقی ۵ روز اخیر؛ None اگر داده نبود. فقط تاریخ‌های ≤ کندل i."""
    if not flow:
        return None, None
    ds = [s.cd[j]["date"] for j in range(max(0, i - 4), i + 1)]
    rows = [flow.get(d) for d in ds]
    if any(r is None or r["bi"] is None or r["si"] is None for r in rows):
        return None, None
    bi, si = sum(r["bi"] for r in rows), sum(r["si"] for r in rows)
    tot = sum(s.v[j] for j in range(max(0, i - 4), i + 1))
    net = (bi - si) / tot if tot else None
    bic, sic = sum((r["bic"] or 0) for r in rows), sum((r["sic"] or 0) for r in rows)
    power = None
    if bic > 0 and sic > 0 and bi > 0 and si > 0:
        power = (bi / bic) / (si / sic)
    return net, power


def features_at(s, i, ctx=None):
    """دیکشنری ویژگی‌ها (None برای ناموجود). ctx: {'macro': Macro, 'mkt': {date: (trend, ret)}, 'flow': {...}}"""
    ctx = ctx or {}
    f = {k: None for k in FEATS}
    if i < 205 or s.ema200[i] is None or s.atr14[i] is None:
        return f
    c, atr = s.c[i], s.atr14[i]
    f["t_ema"] = 1.0 if s.ema50[i] > s.ema200[i] else 0.0
    f["d20"] = (c - s.ema20[i]) / atr
    f["d50"] = (c - s.ema50[i]) / atr
    f["rsi"] = (s.rsi[i] or 50.0) / 100.0
    f["ret5"] = c / s.c[i - 5] - 1
    f["ret20"] = c / s.c[i - 20] - 1
    f["atrp"] = atr / c
    f["squeeze"] = (s.atr10[i] / s.atr50[i]) if s.atr50[i] else None
    vr = volr(s, i)
    f["volr"] = min(vr, 5.0) if vr is not None else None
    f["valr"] = min(s.val[i] / s.avgval20[i], 5.0) if s.avgval20[i] else None
    f["brk"] = 1.0 if s.hh20[i] is not None and c > s.hh20[i] else 0.0
    f["pull"] = 1.0 if (min(s.l[i - 3:i + 1]) <= s.ema20[i] + 0.5 * atr and c > s.ema20[i]) else 0.0
    f["st"] = None if s.st[i] is None else (1.0 if s.st[i] > 0 else 0.0)
    f["ht"] = 1.0 if s.ht["trend"][i] == 0 else 0.0
    f["ht_dist"] = (c - s.ht["line"][i]) / atr if s.ht["line"][i] is not None else None
    f["ht_age"] = min(s.ht["age"][i], 30) / 30.0
    f["rng10"] = (max(s.h[i - 9:i + 1]) - min(s.l[i - 9:i + 1])) / c
    d = s.d[i]
    m = (ctx.get("mkt") or {}).get(d)
    if m:
        f["mkt"], f["mkt_ret"] = m
    mac = ctx.get("macro")
    if mac:
        for key, name in (("brent", "m_brent"), ("copper", "m_copper"), ("spx", "m_spx"),
                          ("dxy", "m_dxy"), ("btc", "m_btc"), ("ons", "m_ons")):
            f[name] = mac.ret(key, d, 20)
    f["flow5"], pw = _flow_feats(ctx.get("flow"), s, i)
    f["power"] = None if pw is None else max(-2.0, min(2.0, math.log(max(pw, 1e-3))))
    return f


# ---------------- امتیازدهی با «پوشش» (روش ATLAS) ----------------
def _band(v, bands):
    for th, sc in bands:
        if v >= th:
            return sc
    return bands[-1][1]


def factor_scores(f, setup):
    """هر عامل ۰ تا ۱۰۰ یا None (ناموجود). هیچ None به صفر تبدیل نمی‌شود."""
    out = {k: None for k in SCORE_W}
    if f.get("t_ema") is not None:
        out["trend"] = 100.0 if (f["t_ema"] and f["d20"] > 0 and f["d50"] > 0) else \
            75.0 if (f["t_ema"] and f["d50"] > 0) else 40.0 if f["d50"] > 0 else 15.0
        if f.get("st") == 0.0:
            out["trend"] = max(0.0, out["trend"] - 20.0)
        if f.get("ht") == 0.0:
            out["trend"] = max(0.0, out["trend"] - 15.0)
    parts = [x for x in (f.get("volr"), f.get("valr")) if x is not None]
    if parts:
        out["volume"] = sum(_band(x, ((2.0, 100), (1.5, 80), (1.0, 55), (0.7, 35), (0, 15))) for x in parts) / len(parts)
    if f.get("flow5") is not None:
        sc = max(0.0, min(100.0, 50 + 250 * f["flow5"]))
        if f.get("power") is not None:
            sc = max(0.0, min(100.0, sc + (10 if f["power"] > math.log(1.5) else -10 if f["power"] < math.log(0.7) else 0)))
        out["flow"] = sc
    if setup:
        out["setup"] = {"pullback": 85.0, "breakout": 80.0, "squeeze": 75.0, "halftrend": 70.0}.get(setup)
    if f.get("rsi") is not None:
        r = f["rsi"] * 100
        out["momentum"] = 100.0 if 45 <= r <= 65 else 70.0 if 65 < r <= 75 else 50.0 if 35 <= r < 45 else 30.0 if r > 75 else 20.0
    if f.get("mkt") is not None:
        out["market"] = 100.0 if (f["mkt"] and (f["mkt_ret"] or 0) > 0) else 70.0 if f["mkt"] else 20.0
    mac = []
    for k, sign in (("m_brent", 1), ("m_copper", 1), ("m_spx", 1), ("m_dxy", -1)):
        if f.get(k) is not None:
            mac.append(100.0 if sign * f[k] > 0 else 0.0)
    if mac:
        out["macro"] = sum(mac) / len(mac)
    return out


def renormalize(components, weights=SCORE_W):
    """جمع وزن‌دار عامل‌های موجود با نرمال‌سازی دوباره؛ (امتیاز|None, پوشش٪)."""
    avail = {k: v for k, v in components.items() if v is not None}
    tot = sum(weights.values())
    w = sum(weights[k] for k in avail)
    if not avail or w <= 0:
        return None, 0.0
    return sum(avail[k] * weights[k] for k in avail) / w, round(w / tot * 100, 1)


def confidence(cov):
    return "بالا" if cov >= 85 else "متوسط" if cov >= 60 else "کم" if cov >= 35 else "خیلی کم"


def grade(score):
    if score is None:
        return "N/A"
    for th, g in GRADES:
        if score >= th:
            return g
    return "F"


# ---------------- شبیه‌ساز معامله (مشترک بین بک‌تست و معاملهٔ مجازی زنده) ----------------
def simulate_trade(s, sig_i, plan, cfg=CFG):
    """
    ورود: بازگشایی کندل بعد از سیگنال. خروج: حد ضرر، هدف اول (فروش بخشی + حد ضرر در نقطهٔ سر‌به‌سر + دنبال‌کردن)،
    هدف دوم، توقف زمانی، سقف نگهداری. اگر در یک کندل هم حد ضرر و هم هدف رد شود، حد ضرر فرض می‌شود (محافظه‌کارانه).
    صف: اگر کندل قفلِ فروش باشد، خروج به کندل بعد موکول می‌شود. اگر بازگشایی در صف خرید باشد، ورود انجام نمی‌شود.
    خروجی: {'status': 'pending'|'nofill'|'open'|'closed', ...}
    """
    e = sig_i + 1
    if e >= s.n:
        return {"status": "pending"}
    lim, slip, bf, sf = cfg["limit_pct"], cfg["slip"], cfg["buy_fee"], cfg["sell_fee"]
    b = s.cd[e]
    if s.o[e] >= s.py[e] * (1 + 0.97 * lim) or s.h[e] == s.l[e]:
        return {"status": "nofill", "reason": "بازگشایی در صف خرید/بدون دامنه", "entry_i": e}
    if s.o[e] <= plan["stop"] or s.o[e] >= plan["t1"]:
        return {"status": "nofill", "reason": "بازگشایی خارج از محدودهٔ طرح (زیر حد ضرر یا بالای هدف اول)", "entry_i": e}
    entry = s.o[e] * (1 + slip)
    stop0, t1, t2 = plan["stop"], plan["t1"], plan["t2"]
    stop = stop0
    atr = plan["atr"]
    left, got, partial, hi = 1.0, 0.0, False, entry
    exit_i, reason = None, None
    last = s.n - 1
    ht_pending = False
    trend = bool(cfg.get("trend_hold"))
    for k in range(e, s.n):
        bars = k - e + 1
        o, h, l, c = s.o[k], s.h[k], s.l[k], s.c[k]
        lk = locked(s, k, lim)
        if ht_pending and lk != "down":
            got += left * o * (1 - slip)
            left, exit_i, reason = 0.0, k, "خروج HalfTrend"
            break
        sell = None
        if k > e and o <= stop:
            sell, why = o, "گپ زیر حد ضرر"
        elif l <= stop:
            sell, why = stop, "حد ضرر" if not partial else "حد ضرر متحرک"
        if sell is not None:
            if lk == "down":
                continue          # در صف فروش؛ به کندل بعد موکول می‌شود
            got += left * sell * (1 - slip)
            left, exit_i, reason = 0.0, k, why
            break
        if not trend and not partial and h >= t1:
            px = max(t1, o) if k > e else t1
            got += cfg["partial_frac"] * px * (1 - slip)
            left -= cfg["partial_frac"]
            partial = True
            stop = max(stop, entry)
        if not trend and partial and h >= t2:
            px = max(t2, o) if k > e else t2
            got += left * px * (1 - slip)
            left, exit_i, reason = 0.0, k, "هدف دوم"
            break
        hi = max(hi, h)
        if partial or trend:
            stop = max(stop, hi - cfg["trail_atr"] * atr)
        if cfg.get("ht_exit") and s.ht["sell"][k]:
            ht_pending = True          # فروش در بازگشایی کندل بعد
        r_now = (c - entry) / (entry - stop0)
        cap = cfg["max_hold_trend"] if trend else cfg["max_hold"]
        if bars >= cap or (not partial and bars >= cfg["time_stop"] and r_now < 0.5):
            if lk != "down":
                got += left * c * (1 - slip)
                left, exit_i = 0.0, k
                reason = "سقف نگهداری" if bars >= cap else "توقف زمانی"
                break
    if exit_i is None:
        c = s.c[last]
        mark = got + left * c * (1 - slip)
        net = mark * (1 - sf) / (entry * (1 + bf)) - 1
        return {"status": "open", "entry_i": e, "entry": entry, "net": net, "r": (mark - entry) / (entry - stop0),
                "bars": last - e + 1, "stop_now": stop, "partial": partial}
    avg = got
    net = avg * (1 - sf) / (entry * (1 + bf)) - 1
    return {"status": "closed", "entry_i": e, "exit_i": exit_i, "entry": entry, "exit": avg, "net": net,
            "r": (avg - entry) / (entry - stop0), "bars": exit_i - e + 1, "reason": reason, "partial": partial}


# ---------------- اندازهٔ موقعیت (روش ATLAS: کمینهٔ «ریسک» و «ظرفیت نقدشوندگی») ----------------
def size_units(plan, total_units, risk_per_trade_pct, max_pos_units, avg_val20=None, unit_value_rial=None,
               liq_share=0.05):
    """
    واحد پیشنهادی = min(واحد بر پایهٔ ریسک، سقف هر موقعیت، ظرفیت نقدشوندگی)
    ریسک: اگر حد ضرر بخورد فقط risk_per_trade_pct از کل سرمایه از دست می‌رود.
    ظرفیت: حداکثر liq_share (۵٪) از میانگین ارزش معاملات روزانه.
    """
    risk_units = total_units * risk_per_trade_pct / 100.0 / plan["risk_pct"]
    caps = [("ریسک هر معامله", risk_units), ("سقف هر موقعیت", max_pos_units)]
    if avg_val20 and unit_value_rial:
        caps.append(("نقدشوندگی", liq_share * avg_val20 / unit_value_rial))
    name, units = min(caps, key=lambda x: x[1])
    return {"units": units, "binding": name, "risk_units": risk_units}
