# -*- coding: utf-8 -*-
# آزمون خودکار بدون اینترنت: python selftest.py   (باید در پایان «همه آزمون‌ها درست» بنویسد)
import copy
import math
import random
from datetime import date, timedelta

import ml
import signals as sg


def candles(n=700, seed=3):
    rnd, d, c, out = random.Random(seed), date(2023, 1, 1), 1000.0, []
    for _ in range(n):
        while d.weekday() not in (5, 6, 0, 1, 2):
            d += timedelta(days=1)
        py = c
        ret = max(-0.03, min(0.03, rnd.gauss(0.0006, 0.018)))
        o, cl = py * (1 + rnd.gauss(0, 0.004)), py * (1 + ret)
        hi = min(max(o, cl) * (1 + abs(rnd.gauss(0, 0.006))), py * 1.03)
        lo = max(min(o, cl) * (1 - abs(rnd.gauss(0, 0.006))), py * 0.97)
        v = 1e7 * (1 + abs(rnd.gauss(0, 0.5)))
        out.append({"date": int(d.strftime("%Y%m%d")), "d": d.toordinal(), "o": o, "h": hi, "l": lo, "c": cl, "py": py,
                    "vol": v, "val": v * cl * 100, "n": 900})
        c, d = cl, d + timedelta(days=1)
    return out


def bars(spec, pys=None):
    out, py = [], 1000.0
    for k, (o, h, l, c) in enumerate(spec):
        out.append({"date": 20240101 + k, "d": 739000 + k, "o": o, "h": h, "l": l, "c": c, "py": (pys or {}).get(k, py),
                    "vol": 1e6, "val": 1e11, "n": 100})
        py = c
    return out


def test_no_lookahead():
    cd = candles()
    s = sg.S(cd)
    for i in range(210, 690, 23):
        a = (sg.features_at(s, i), [x["name"] for x in sg.setups_at(s, i)], sg.gate(s, i))
        fut = copy.deepcopy(cd[:i + 1])
        for k in range(5):
            x = dict(cd[i])
            x["c"] *= random.uniform(0.4, 2.5)
            x["h"], x["l"], x["o"] = x["c"] * 1.02, x["c"] * 0.98, x["c"]
            x["d"] += k + 1
            fut.append(x)
        s2 = sg.S(fut)
        b = (sg.features_at(s2, i), [x["name"] for x in sg.setups_at(s2, i)], sg.gate(s2, i))
        assert a == b, "نگاه به آینده در اندیس %d" % i


def test_simulator():
    plan = {"entry": 1000, "stop": 950, "t1": 1075, "t2": 1150, "risk_pct": 0.05, "atr": 20}
    cfg = dict(sg.CFG, slip=0, buy_fee=0, sell_fee=0)

    def run(spec, pys=None):
        return sg.simulate_trade(sg.S(bars(spec, pys)), 0, plan, cfg)
    assert run([(1000, 1001, 999, 1000), (1000, 1010, 940, 945)])["reason"] == "حد ضرر"
    r = run([(1000, 1001, 999, 1000), (1000, 1080, 1000, 1070), (1070, 1160, 1070, 1150)])
    assert r["reason"] == "هدف دوم" and abs(r["net"] - 0.12) < 1e-9
    assert run([(1000, 1001, 999, 1000), (930, 940, 925, 935)])["status"] == "nofill"
    assert run([(1000, 1001, 999, 1000), (1030, 1030, 1030, 1030)])["status"] == "nofill"
    assert run([(1000, 1001, 999, 1000), (1000, 1100, 940, 1050)])["reason"] == "حد ضرر"
    r = run([(1000, 1001, 999, 1000), (1000, 1000, 960, 940), (910, 910, 910, 910), (905, 910, 899, 905)], {2: 940.0, 3: 910.0})
    assert r["exit_i"] == 3


def test_ml_gate():
    rnd = random.Random(5)
    names = ["a", "b", "c"]

    def mk(n, signal):
        out = []
        for i in range(n):
            f = {k: rnd.gauss(0, 1) for k in names}
            z = (0.9 * f["a"] - 0.6 * f["b"]) if signal else 0.0
            y = 1 if rnd.random() < 1 / (1 + math.exp(-z)) else 0
            out.append({"d": 700000 + i // 4, "f": f, "y": y, "r": (0.04 if y else -0.03) + rnd.gauss(0, 0.01)})
        return out
    assert ml.walk_forward(mk(3000, True), names)[0]["ok"], "مدل باید الگوی واقعی را تأیید کند"
    bad = sum(ml.walk_forward(mk(2500, False), names)[0]["ok"] for _ in range(10))
    assert bad == 0, "مدل روی داده‌ی تصادفی نباید تأیید شود"
    assert not ml.walk_forward(mk(200, True), names)[0]["ok"]


def test_halftrend_golden():
    """تغییر روندهای HalfTrend باید با مرجع مستقل (ترجمهٔ Pine اصلی؛ با کد pandas جداگانه هم تطبیق داده شد) یکی باشد."""
    cd = candles(700, 3)
    ht = sg.halftrend_series([k["h"] for k in cd], [k["l"] for k in cd], [k["c"] for k in cd])
    tr = ht["trend"]
    flips = [i for i in range(1, len(tr)) if tr[i] != tr[i - 1]]
    assert flips[:14] == [41, 52, 65, 115, 137, 143, 174, 183, 201, 213, 218, 227, 239, 252], flips[:14]
    sig = [("B" if ht["buy"][i] else "S") for i in range(len(tr)) if ht["buy"][i] or ht["sell"][i]]
    assert all(a != b for a, b in zip(sig, sig[1:])), "خرید و فروش باید یکی‌درمیان باشند"


def test_trend_hold_and_cash_curve():
    """خروج روندی: هدف ندارد، با حد ضرر متحرک از روند صعودی بلند سود می‌برد. منحنی با پول بیکار سود صندوق می‌گیرد."""
    import strategy
    n = 60
    spec, px = [], 1000.0
    for k in range(n):
        o = px
        c = px * 1.012
        spec.append((o, c * 1.004, o * 0.998, c))
        px = c
    plan = {"entry": 1000, "stop": 950, "t1": 1075, "t2": 1150, "risk_pct": 0.05, "atr": 15}
    base = dict(sg.CFG, slip=0, buy_fee=0, sell_fee=0, time_stop=999, max_hold=30, max_hold_trend=60)
    s = sg.S(bars(spec))
    fixed = sg.simulate_trade(s, 0, plan, base)
    trend = sg.simulate_trade(s, 0, plan, dict(base, trend_hold=True))
    assert fixed["status"] == "closed" and fixed["reason"] in ("هدف دوم", "حد ضرر متحرک")
    assert trend["status"] in ("closed", "open") and trend["net"] > fixed["net"], (fixed["net"], trend["net"])
    t = [{"status": "closed", "entry_d": 10, "exit_d": 20, "net": 0.10, "risk_pct": 0.05}]
    eq, dd, took, cash = strategy.portfolio_curve(t, 1.0, 3, d0=0, d1=30, fund_m=0.03)
    assert took == 1 and cash is not None and cash > eq, (eq, cash)


def test_tether_guard():
    import sqlite3
    import feeds
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE prices(ts TEXT, kind TEXT, value REAL)")
    for d, th, usd in (("2026-12-01", 273000, 2700000), ("2026-12-02", 273000, 2700000), ("2026-12-03", 250000, 2700000)):
        c.execute("INSERT INTO prices VALUES(?,?,?)", (d + "T10:00:00", "tether", th))
        c.execute("INSERT INTO prices VALUES(?,?,?)", (d + "T10:00:00", "dollar", usd))
    ser = feeds.tether_premium_series(c)
    assert len(ser) == 2 and abs(ser[0][1] - 0.011) < 0.001, ser     # روز سوم (−۷٫۴٪) غیرعادی و کنار گذاشته شد
    assert feeds.tether_diag(c), "باید هشدار پریمیوم غیرعادی بدهد"


def test_missing_is_not_zero():
    comps = {"trend": 80.0, "volume": None, "flow": None, "setup": 85.0, "momentum": 100.0, "market": None, "macro": None}
    score, cov = sg.renormalize(comps)
    assert 80 < score < 95 and cov < 70
    assert sg.renormalize({k: None for k in sg.SCORE_W}) == (None, 0.0)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("درست:", name)
    print("همه آزمون‌ها درست")
