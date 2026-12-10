# -*- coding: utf-8 -*-
"""
ml.py - یادگیری ماشین سبک و شفاف (بدون numpy): رگرسیون لجستیک با L2، آزمون walk-forward، کالیبراسیون
و «دروازهٔ اعتماد» (champion/challenger).

اصل مهم: مدل فقط وقتی اجازهٔ دخالت در تصمیم دارد که روی دادهٔ بعد از دورهٔ آموزش (که ندیده) هم
از «بدون مدل» بهتر بوده باشد. وگرنه فقط نمایش داده می‌شود و در گزارش «تأییدنشده» نوشته می‌شود.
"""
import math
import random
from datetime import datetime
from operator import mul

TITLES = {
    "t_ema": "روند بلندمدت (EMA50 بالای EMA200)", "d20": "فاصله از EMA20 (ATR)", "d50": "فاصله از EMA50 (ATR)",
    "rsi": "RSI", "ret5": "بازده ۵ روزه", "ret20": "بازده ۲۰ روزه", "atrp": "نوسان (ATR٪)",
    "squeeze": "فشردگی نوسان", "ht": "روند HalfTrend صعودی", "ht_dist": "فاصله از خط HalfTrend (ATR)",
    "ht_age": "عمر روند HalfTrend", "volr": "نسبت حجم", "valr": "نسبت ارزش معاملات", "brk": "شکست ۲۰ روزه",
    "pull": "پولبک به EMA20", "st": "سوپرترند صعودی", "rng10": "دامنهٔ ۱۰ روزه", "mkt": "روند بازار (شاخص هم‌وزن)",
    "mkt_ret": "بازده ۲۰ روزهٔ بازار", "m_brent": "روند نفت برنت", "m_copper": "روند مس", "m_spx": "روند S&P500",
    "m_dxy": "روند شاخص دلار", "m_btc": "روند بیت‌کوین", "m_ons": "روند اونس طلا", "flow5": "خالص ورود پول حقیقی",
    "power": "قدرت خریدار حقیقی", "ret10": "بازده ۱۰ روزه", "ret60": "بازده ۶۰ روزه", "vol20": "نوسان ۲۰ روزه",
    "trend20": "بالای میانگین ۲۰ روزه", "tether_prem": "پریمیوم تتر", "tether_ret": "روند تتر", "bubble": "حباب طلا",
}


# ---------------- ابزارها ----------------
def _sigmoid(z):
    if z >= 30:
        return 1.0 - 1e-13
    if z <= -30:
        return 1e-13
    return 1.0 / (1.0 + math.exp(-z))


def auc(y, p):
    """AUC با روش رتبه‌ای؛ None اگر فقط یک کلاس باشد."""
    pos = sum(y)
    neg = len(y) - pos
    if pos == 0 or neg == 0:
        return None
    order = sorted(range(len(p)), key=lambda i: p[i])
    ranks = [0.0] * len(p)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and p[order[j + 1]] == p[order[i]]:
            j += 1
        r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = r
        i = j + 1
    sr = sum(ranks[i] for i in range(len(y)) if y[i] == 1)
    return (sr - pos * (pos + 1) / 2.0) / (pos * neg)


def brier(y, p):
    return sum((a - b) ** 2 for a, b in zip(y, p)) / len(y)


def quantile(xs, q):
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, int(q * (len(s) - 1))))]


def calibration_table(y, p, bins=5):
    idx = sorted(range(len(p)), key=lambda i: p[i])
    out = []
    for b in range(bins):
        part = idx[b * len(idx) // bins:(b + 1) * len(idx) // bins]
        if part:
            out.append({"n": len(part), "pred": sum(p[i] for i in part) / len(part),
                        "obs": sum(y[i] for i in part) / len(part)})
    return out


# ---------------- مقیاس‌بندی و بردارسازی ----------------
def fit_scaler(rows, names):
    """میانگین/انحراف معیار هر ویژگی فقط روی مقدارهای موجود."""
    mean, std = [], []
    for n in names:
        v = [r[n] for r in rows if r.get(n) is not None]
        if len(v) < 5:
            mean.append(0.0)
            std.append(1.0)
            continue
        m = sum(v) / len(v)
        sd = math.sqrt(sum((x - m) ** 2 for x in v) / len(v))
        mean.append(m)
        std.append(sd if sd > 1e-9 else 1.0)
    return mean, std


def vectorize(f, names, mean, std):
    """ویژگی ناموجود → ۰ (یعنی «خنثی» بعد از استانداردسازی). خروجی: (بردار، سهم ویژگی‌های موجود)."""
    x, have = [], 0
    for n, m, s in zip(names, mean, std):
        v = f.get(n)
        if v is None:
            x.append(0.0)
        else:
            have += 1
            x.append(max(-5.0, min(5.0, (v - m) / s)))
    return x, have / len(names)


# ---------------- آموزش ----------------
def fit_logistic(X, y, l2=0.01, epochs=40, lr=0.05, seed=7):
    """SGD با کاهش نرخ یادگیری و L2. قطعی (seed ثابت)."""
    m, k = len(X), len(X[0])
    p0 = min(0.98, max(0.02, sum(y) / m))
    w, b = [0.0] * k, math.log(p0 / (1 - p0))
    rnd = random.Random(seed)
    idx = list(range(m))
    for ep in range(epochs):
        rnd.shuffle(idx)
        eta = lr / (1.0 + 0.1 * ep)
        for i in idx:
            xi = X[i]
            e = _sigmoid(b + sum(map(mul, w, xi))) - y[i]
            b -= eta * e
            w = [wj - eta * (e * xj + l2 * wj) for wj, xj in zip(w, xi)]
    return w, b


def predict_vec(w, b, x):
    return _sigmoid(b + sum(map(mul, w, x)))


def _halves_ok(sel, allr):
    """در هر نیمهٔ زمانی دورهٔ آزمون، انتخاب‌شده‌ها باید از میانگین همان نیمه ضعیف‌تر نباشند."""
    mid = len(allr) // 2
    for part_all, part_sel in ((allr[:mid], [r for r in sel if r in allr[:mid]]), (allr[mid:], [r for r in sel if r in allr[mid:]])):
        if len(part_sel) < 10 or not part_all:
            return None
        wa = sum(r["y"] for r in part_all) / len(part_all)
        ws = sum(r["y"] for r in part_sel) / len(part_sel)
        if ws < wa:
            return False
    return True


def walk_forward(samples, names, embargo_days=30, test_frac=0.3, min_train=400, min_test=150,
                 top_q=0.75, min_auc=0.55, min_lift=0.05, min_sel=60, **fit_kw):
    """
    samples: [{'d': ordinal, 'f': {ویژگی}, 'y': 0/1, 'r': بازده خالص}]
    آموزش روی ۷۰٪ اول زمان (با فاصلهٔ ایمنی embargo تا برچسب‌ها از آینده نشت نکنند)، آزمون روی ۳۰٪ آخر.
    خروجی: گزارش + مدل آموزش‌دیده روی بخش آموزش.
    """
    rep = {"ok": False, "reasons": [], "n": len(samples)}
    if len(samples) < min_train + min_test:
        rep["reasons"].append("نمونه کافی نیست (%d)" % len(samples))
        return rep, None
    samples = sorted(samples, key=lambda s: s["d"])
    dates = sorted({s["d"] for s in samples})
    cut = dates[int(len(dates) * (1 - test_frac))]
    train = [s for s in samples if s["d"] <= cut - embargo_days]
    test = [s for s in samples if s["d"] > cut]
    if len(train) < min_train or len(test) < min_test:
        rep["reasons"].append("پس از فاصلهٔ ایمنی، نمونهٔ آموزش/آزمون کم است (%d/%d)" % (len(train), len(test)))
        return rep, None
    mean, std = fit_scaler([s["f"] for s in train], names)
    Xtr = [vectorize(s["f"], names, mean, std)[0] for s in train]
    ytr = [s["y"] for s in train]
    w, b = fit_logistic(Xtr, ytr, **fit_kw)
    ptr = [predict_vec(w, b, x) for x in Xtr]
    thr = quantile(ptr, top_q)
    Xte = [vectorize(s["f"], names, mean, std)[0] for s in test]
    yte = [s["y"] for s in test]
    pte = [predict_vec(w, b, x) for x in Xte]
    base = sum(yte) / len(yte)
    sel = [(s, p) for s, p in zip(test, pte) if p >= thr]
    sel_rows = [s for s, _ in sel]
    a = auc(yte, pte)
    rep.update({
        "train_n": len(train), "test_n": len(test), "train_to": cut - embargo_days, "test_from": cut,
        "auc": a, "brier": brier(yte, pte), "brier_base": brier(yte, [sum(ytr) / len(ytr)] * len(yte)),
        "base_win": base, "base_avg": sum(s["r"] for s in test) / len(test),
        "sel_n": len(sel), "calib": calibration_table(yte, pte), "thr": thr,
    })
    if sel:
        rep["sel_win"] = sum(s["y"] for s in sel_rows) / len(sel_rows)
        rep["sel_avg"] = sum(s["r"] for s in sel_rows) / len(sel_rows)
    why = []
    if a is None or a < min_auc:
        why.append("AUC آزمون %.3f کمتر از %.2f%s" % (a or 0.0, min_auc,
                   " (زیر ۰٫۵ یعنی از شانس هم بدتر؛ الگوی دورهٔ قبل در دورهٔ بعد برعکس شده)" if (a is not None and a < 0.45) else ""))
    if len(sel) < min_sel:
        why.append("نمونهٔ انتخاب‌شده کم است (%d)" % len(sel))
    elif rep["sel_win"] < base + min_lift:
        why.append("برد انتخاب‌شده‌ها (%.0f%%) حداقل %d واحد از میانگین (%.0f%%) بالاتر نیست" % (rep["sel_win"] * 100, min_lift * 100, base * 100))
    elif rep["sel_avg"] <= rep["base_avg"]:
        why.append("میانگین سود انتخاب‌شده‌ها از میانگین کل بیشتر نیست")
    elif _halves_ok(sel_rows, test) is False:
        why.append("در یکی از نیمه‌های زمانی آزمون، برتری پایدار نبود")
    rep["reasons"] = why
    rep["ok"] = not why
    model = {"names": names, "mean": mean, "std": std, "w": w, "b": b, "thr": thr, "base": sum(ytr) / len(ytr)}
    return rep, model


def train_final(samples, names, **fit_kw):
    """مدل نهایی روی همهٔ دادهٔ موجود (برای پیش‌بینی زنده)؛ آستانه از چارک بالای خروجی‌های همان داده."""
    mean, std = fit_scaler([s["f"] for s in samples], names)
    X = [vectorize(s["f"], names, mean, std)[0] for s in samples]
    y = [s["y"] for s in samples]
    w, b = fit_logistic(X, y, **fit_kw)
    p = [predict_vec(w, b, x) for x in X]
    return {"names": names, "mean": mean, "std": std, "w": w, "b": b, "thr": quantile(p, 0.75), "base": sum(y) / len(y),
            "n": len(samples), "trained_at": datetime.now().isoformat(timespec="seconds")}


def predict(model, f, min_cov=0.5):
    """(احتمال، پوشش ویژگی‌ها). اگر کمتر از min_cov ویژگی موجود باشد، احتمال None است."""
    x, cov = vectorize(f, model["names"], model["mean"], model["std"])
    if cov < min_cov:
        return None, cov
    return predict_vec(model["w"], model["b"], x), cov


def explain(model, top=6):
    """مهم‌ترین ویژگی‌ها با وزن (بعد از استانداردسازی)؛ برای شفافیت."""
    pairs = sorted(zip(model["names"], model["w"]), key=lambda t: -abs(t[1]))[:top]
    return [(TITLES.get(n, n), w) for n, w in pairs]


# ---------------- اصلاح خودکار از نتیجهٔ معاملهٔ مجازی ----------------
def shrink_factor(history, min_n=20, lo=0.6, hi=1.2):
    """
    history: [(احتمال پیش‌بینی‌شده، نتیجه ۰/۱)] از معامله‌های مجازی بستهٔ اخیر.
    اگر مدل بیش‌از‌حد خوش‌بین بوده (برد واقعی < میانگین پیش‌بینی)، احتمال‌های بعدی کوچک می‌شوند.
    """
    if len(history) < min_n:
        return 1.0, len(history)
    pred = sum(p for p, _ in history) / len(history)
    obs = sum(o for _, o in history) / len(history)
    if pred <= 0:
        return 1.0, len(history)
    return max(lo, min(hi, obs / pred)), len(history)
