# -*- coding: utf-8 -*-
"""
feeds.py - لایهٔ داده (الهام‌گرفته از Data Center پروژهٔ ATLAS، بدون بخش اختیار معامله)

* نشست بازار تهران (شنبه تا چهارشنبه، ساعت تهران، «آخرین روز معاملاتی کامل»)
* تازگی داده بر اساس «روز معاملاتی عقب‌ماندگی»، نه روز تقویمی
* کندل‌های روزانهٔ سهام (OHLCV) با قیمت پایهٔ تعدیل‌شده و حذف کندل ناقصِ امروز
* جریان حقیقی/حقوقی (اگر آدرس جواب بدهد؛ وگرنه ساکت و با پوشش کمتر ادامه می‌دهیم)
* شاخص‌های جهانی از TGJU و در صورت نیاز Yahoo
* قانون: «نبودِ داده ≠ صفر». هر چیز نامعلوم None می‌ماند.
"""
import bisect
import urllib.parse
from datetime import date, datetime, timedelta, timezone

import engine
import radar

API = "https://cdn.tsetmc.com/api"
TEHRAN = timezone(timedelta(hours=3, minutes=30))
TRADING_WEEKDAYS = (5, 6, 0, 1, 2)      # شنبه، یکشنبه، دوشنبه، سه‌شنبه، چهارشنبه (Monday=0)
OPEN_H, CLOSE_H, SAFE_H = 9.0, 12.5, 13.0   # بازار ۹ تا ۱۲:۳۰؛ بعد از ۱۳ کندل امروز نهایی است


def now_tehran():
    return datetime.now(timezone.utc).astimezone(TEHRAN)


def is_trading_day(d):
    return d.weekday() in TRADING_WEEKDAYS


def expected_trade_date(now=None):
    """آخرین روز معاملاتی کامل: امروز اگر روز معاملاتی و بعد از ۱۳ باشد، وگرنه روز معاملاتی قبل."""
    n = now or now_tehran()
    d = n.date()
    if is_trading_day(d) and n.hour + n.minute / 60.0 >= SAFE_H:
        return d
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def trading_days_behind(last, expected):
    """چند روز معاملاتی بین آخرین تاریخ داده و تاریخ مورد انتظار فاصله است (۰ = به‌روز)."""
    if last >= expected:
        return 0
    n, d = 0, last
    while d < expected:
        d += timedelta(days=1)
        if is_trading_day(d):
            n += 1
    return n


def market_phase(now=None):
    n = now or now_tehran()
    if not is_trading_day(n.date()):
        return "closed"
    h = n.hour + n.minute / 60.0
    if OPEN_H <= h < CLOSE_H:
        return "open"
    if CLOSE_H <= h < SAFE_H:
        return "settling"
    return "closed"


def to_date(i):
    s = str(int(i))
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


# ---------------- کندل‌های سهام ----------------
def candles_from_rows(rows, now=None, drop_partial=True):
    """
    rows: خروجی GetClosingPriceDailyList. خروجی: لیست کندل (قدیم به جدید) با قیمت‌های تعدیل‌شده
    به‌طوری که آخرین کندل با قیمت واقعی برابر است. روز بدون معامله حذف می‌شود، ولی زنجیرهٔ تعدیل
    روی همهٔ ردیف‌ها حساب می‌شود (تا افزایش سرمایه/سود نقدی افت ساختگی نسازد).
    """
    rows = sorted(rows, key=lambda r: r["dEven"])
    A, raw = 1.0, []
    for r in rows:
        y, c = float(r.get("priceYesterday") or 0), float(r.get("pClosing") or 0)
        if y <= 0 or c <= 0:
            continue
        A *= c / y
        scale = A / c
        n = int(r.get("zTotTran") or 0)
        h, l, o = float(r.get("priceMax") or 0), float(r.get("priceMin") or 0), float(r.get("priceFirst") or 0)
        if n <= 0 or h <= 0 or l <= 0:
            continue
        raw.append({"date": int(r["dEven"]), "d": to_date(r["dEven"]).toordinal(),
                    "o": (o or c) * scale, "h": h * scale, "l": l * scale, "c": A, "py": y * scale,
                    "vol": float(r.get("qTotTran5J") or 0), "val": float(r.get("qTotCap") or 0), "n": n,
                    "_raw_c": c})
    if not raw:
        return []
    k = raw[-1]["_raw_c"] / raw[-1]["c"]      # آخرین کندل = قیمت واقعی
    for x in raw:
        for f in ("o", "h", "l", "c", "py"):
            x[f] *= k
        del x["_raw_c"]
    if drop_partial:
        n = now or now_tehran()
        today = int(n.strftime("%Y%m%d"))
        if raw[-1]["date"] == today and is_trading_day(n.date()) and n.hour + n.minute / 60.0 < SAFE_H:
            raw.pop()
    return raw


def stock_candles(code, days=800, now=None):
    url = "%s/ClosingPrice/GetClosingPriceDailyList/%s/%d" % (API, urllib.parse.quote(str(code), safe=""), days)
    data = engine.get_retry(url)
    return candles_from_rows(list(data.values())[0], now=now)


def candle_freshness(cd, now=None, tolerance=1):
    """(ok, روز معاملاتی عقب‌ماندگی). تلورانس ۱ روز برای تعطیلات ثبت‌نشده."""
    if not cd:
        return False, None
    lag = trading_days_behind(date.fromordinal(cd[-1]["d"]), expected_trade_date(now))
    return lag <= tolerance, lag


# ---------------- جریان حقیقی/حقوقی ----------------
def _first(r, *keys):
    for k in keys:
        v = r.get(k)
        if v not in (None, ""):
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return None


FLOW_DIAG = {"rows": 0, "keys": [], "parsed": 0}


def flow_reset():
    FLOW_DIAG.update({"rows": 0, "keys": [], "parsed": 0})


def client_flow(code):
    """{تاریخ(YYYYMMDD): {...}} یا {} اگر آدرس جواب نداد. نام فیلدها تحمل‌پذیر خوانده می‌شود."""
    url = "%s/ClientType/GetClientTypeHistory/%s" % (API, urllib.parse.quote(str(code), safe=""))
    try:
        rows = engine.get_retry(url).get("clientType") or []
    except Exception:
        return {}
    out = {}
    for r in rows:
        try:
            d = int(r["recDate"])
        except (KeyError, TypeError, ValueError):
            continue
        out[d] = {
            "bi": _first(r, "buy_I_Volume"), "si": _first(r, "sell_I_Volume"),
            "bn": _first(r, "buy_N_Volume"), "sn": _first(r, "sell_N_Volume"),
            "bic": _first(r, "buy_I_Count", "buy_CountI"), "sic": _first(r, "sell_I_Count", "sell_CountI"),
        }
    if rows:
        FLOW_DIAG["rows"] += len(rows)
        FLOW_DIAG["keys"] = sorted(rows[0].keys())[:20]
        FLOW_DIAG["parsed"] += sum(1 for v in out.values() if v["bi"] is not None and v["si"] is not None)
    return out


# ---------------- شاخص‌های جهانی ----------------
# کلید: (نماد TGJU, نماد Yahoo)
GLOBALS = {
    "ons": ("ons", "GC=F"), "brent": ("oil_brent", "BZ=F"), "copper": ("copperp", "HG=F"),
    "natgas": ("energy_natural_gas", "NG=F"), "btc": ("crypto-bitcoin", "BTC-USD"),
    "stoxx": ("bourse_stoxx-600", "^STOXX"), "spx": (None, "^GSPC"), "dxy": (None, "DX-Y.NYB"),
}
GLOBAL_TITLES = {"ons": "اونس طلا", "brent": "نفت برنت", "copper": "مس", "natgas": "گاز طبیعی",
                 "btc": "بیت‌کوین", "stoxx": "بورس اروپا", "spx": "S&P 500", "dxy": "شاخص دلار"}


def yahoo_series(sym, rng="10y"):
    url = "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=1d" % (urllib.parse.quote(sym), rng)
    res = engine.get_retry(url)["chart"]["result"][0]
    pts = []
    for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c:
            pts.append((datetime.fromtimestamp(t, timezone.utc).date().toordinal(), float(c)))
    return sorted(pts)


def global_series(key, now=None):
    """(سری [(ordinal, close)], منبع, یادداشت). اول TGJU، بعد Yahoo. سری قدیمی (بیش از ۷ روز) رد می‌شود."""
    tg, yh = GLOBALS[key]
    today = (now or now_tehran()).date().toordinal()
    notes, got = [], []
    for src, fn in (("tgju", lambda: engine.tgju_series(tg) if tg else None),
                    ("yahoo", lambda: yahoo_series(yh) if yh else None)):
        try:
            pts = fn()
        except Exception as e:
            notes.append("%s: %s" % (src, str(e)[:40]))
            continue
        if not pts or today - pts[-1][0] > 7 or len(pts) < 60:
            if pts is not None:
                notes.append("%s: داده کم/قدیمی" % src)
            continue
        got.append((src, pts))
        if src == "tgju":
            break      # منبع اصلی کافی است؛ Yahoo فقط وقتی لازم است که اولی نیامد
    if not got:
        return [], None, "؛ ".join(notes) or "منبعی تعریف نشده"
    return got[0][1], got[0][0], "؛ ".join(notes)


class Macro:
    """سری‌های جهانی + ابزار «ارزش در تاریخ d» بدون نگاه به آینده."""

    def __init__(self):
        self.series, self.src, self.notes = {}, {}, {}

    def load(self, keys=None, now=None):
        for k in keys or GLOBALS:
            pts, src, note = global_series(k, now)
            self.notes[k] = note
            if pts:
                self.series[k] = ([p[0] for p in pts], [p[1] for p in pts])
                self.src[k] = src
        return self

    def ret(self, key, d, n=20):
        """بازده n روز تقویمی‌نزدیک (n ردیف) تا تاریخ d؛ None اگر نبود."""
        s = self.series.get(key)
        if not s:
            return None
        ds, px = s
        i = bisect.bisect_right(ds, d) - 1
        if i < n or d - ds[i] > 7:
            return None
        return px[i] / px[i - n] - 1

    def trend(self, key, d, n=20):
        """۱ اگر بالای میانگین n روزه، ۰ اگر پایین، None اگر نبود."""
        s = self.series.get(key)
        if not s:
            return None
        ds, px = s
        i = bisect.bisect_right(ds, d) - 1
        if i < n or d - ds[i] > 7:
            return None
        return 1.0 if px[i] > sum(px[i - n + 1:i + 1]) / n else 0.0

    def last(self, key):
        s = self.series.get(key)
        return (s[0][-1], s[1][-1]) if s else None


# ---------------- تتر ----------------
def _tether_raw(c):
    rows = c.execute("SELECT substr(ts,1,10) d, kind, value FROM prices WHERE kind IN ('tether','dollar') ORDER BY ts").fetchall()
    last = {"tether": {}, "dollar": {}}
    for r in rows:
        last[r["kind"]][r["d"]] = r["value"]
    out = []
    for d, t in sorted(last["tether"].items()):
        usd = last["dollar"].get(d)
        if usd:
            # تتر در TGJU به تومان است؛ دلار به ریال
            out.append((d, t, t / (usd / 10.0) - 1))
    return out


TETHER_MAX_ABS = 0.06


def tether_premium_series(c, max_abs=TETHER_MAX_ABS):
    """[(ordinal, پریمیوم تتر نسبت به دلار)]. پریمیوم غیرعادی (بیش از ±۶٪) یا قیمت ثابتِ ≥۴ روز (احتمال قیمت کهنهٔ TGJU) کنار گذاشته می‌شود."""
    raw = _tether_raw(c)
    out = []
    for i, (d, t, prem) in enumerate(raw):
        same = i >= 3 and all(raw[j][1] == t for j in range(i - 3, i))
        if abs(prem) <= max_abs and not same:
            out.append((date.fromisoformat(d).toordinal(), prem))
    return out


def tether_diag(c):
    """یادداشت‌های هشدار دربارهٔ داده تتر (برای کارت کیفیت داده)."""
    raw = _tether_raw(c)
    notes = []
    if raw:
        d, t, prem = raw[-1]
        if abs(prem) > TETHER_MAX_ABS:
            notes.append("پریمیوم تتر غیرعادی است (%+.1f%%)؛ احتمالاً قیمت تتر در TGJU کهنه یا واحدش فرق دارد؛ تا روشن‌شدن وارد مدل نمی‌شود" % (prem * 100))
        if len(raw) >= 4 and len({x[1] for x in raw[-4:]}) == 1:
            notes.append("قیمت تتر ۴ روز متوالی عیناً ثابت مانده (احتمال کهنگی)")
    return notes


# ---------------- کیفیت داده ----------------
def stock_snapshot_quality(rows):
    """درصد کامل‌بودن فیلدهای مهم در عکس لحظه‌ای سهام (فقط گزارش، چیزی را تغییر نمی‌دهد)."""
    n = len(rows)
    if not n:
        return {"rows": 0, "score": None, "fields": {}}
    fields = {}
    for f in ("close", "prev", "value", "pmax", "pmin", "code"):
        ok = 0
        for r in rows:
            v = r[f] if f in r.keys() else None
            if v not in (None, "", 0, 0.0):
                ok += 1
        fields[f] = round(ok / n * 100, 1)
    return {"rows": n, "score": round(sum(fields.values()) / len(fields), 1), "fields": fields}
