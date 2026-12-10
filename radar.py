# -*- coding: utf-8 -*-
# Gold Radar - قدم ۳: داده + داشبورد + تنظیمات + دکمه Run
# بدون نیاز به نصب هیچ کتابخانه‌ای. اجرا: python radar.py
import json
import os
import sqlite3
import urllib.parse
import urllib.request
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "radar.db")
HOST, PORT = "127.0.0.1", 8080
TGJU = "https://call1.tgju.org/ajax.json"
TSETMC = ("https://cdn.tsetmc.com/api/ClosingPrice/GetMarketWatch"
          "?market=0&paperTypes%5B0%5D=1&showTraded=false"
          "&withBestLimit=true&onlyLastDay=true&topNavId=1")
STOCK_TYPES = (300, 309)  # نوع سهم در لیست بورس (۳۰۰ قطعی است، ۳۰۹ احتمالی)

DEFAULTS = {
    "fund_monthly_pct": "2.5", "horizon_days": "30", "stock_count": "3",
    "gold_buy_fee_pct": "1", "gold_sell_fee_pct": "1",
    "dollar_fee_pct": "0.5", "stock_buy_fee_pct": "0.5",
    "stock_sell_fee_pct": "1", "holdings": "", "last_msg": "",
    "max_loss_pct": "10", "min_edge_pct": "1", "worst_gold_pct": "20",
    "worst_dollar_pct": "30", "worst_stock_pct": "30",
    "stock_engine": "1", "universe_n": "40", "history_days": "800", "risk_per_trade_pct": "1",
    "max_pos_units": "25", "unit_value_mtoman": "10", "min_avg_value_btoman": "10", "slippage_pct": "0.3",
    "price_limit_pct": "3", "min_score": "60", "use_flow": "1", "ml_retrain_days": "7", "ml_gate": "1",
    "bt_lookback": "120", "ht_exit": "0",
}
LABELS = [
    ("fund_monthly_pct", "نرخ ماهانه صندوق درآمد ثابت (٪)"),
    ("horizon_days", "افق پیشنهاد (روز)"),
    ("stock_count", "تعداد سهم برای پایش"),
    ("gold_buy_fee_pct", "کارمزد خرید طلا (٪)"),
    ("gold_sell_fee_pct", "کارمزد فروش طلا (٪)"),
    ("dollar_fee_pct", "کارمزد دلار (٪) - تقریبی"),
    ("stock_buy_fee_pct", "کارمزد خرید سهام (٪) - تقریبی"),
    ("stock_sell_fee_pct", "کارمزد فروش سهام (٪) - تقریبی"),
    ("max_loss_pct", "سقف زیان یک ماه از ۱۰۰ واحد (٪)"),
    ("min_edge_pct", "حداقل برتری نسبت به صندوق برای پیشنهاد (٪)"),
    ("worst_gold_pct", "بدترین افت ماهانهٔ طلا (٪)"),
    ("worst_dollar_pct", "بدترین افت ماهانهٔ دلار (٪)"),
    ("worst_stock_pct", "بدترین افت ماهانهٔ سهام (٪)"),
    ("stock_engine", "موتور سهام (۱ = جدید با استراتژی و ML، ۰ = قدیمی)"),
    ("universe_n", "تعداد سهم پرمعامله برای بررسی"),
    ("history_days", "روزهای تاریخچهٔ هر سهم"),
    ("risk_per_trade_pct", "ریسک هر معاملهٔ سهام (٪ از کل سرمایه)"),
    ("max_pos_units", "سقف واحد هر موقعیت سهام"),
    ("unit_value_mtoman", "ارزش هر واحد سبد (میلیون تومان؛ برای ظرفیت نقدشوندگی)"),
    ("min_avg_value_btoman", "حداقل میانگین ارزش معاملات روزانه (میلیارد تومان)"),
    ("slippage_pct", "لغزش قیمت هر طرف (٪)"),
    ("price_limit_pct", "حد نوسان روزانهٔ سهام (٪)"),
    ("min_score", "حداقل امتیاز پیشنهاد سهام (۰ تا ۱۰۰)"),
    ("use_flow", "استفاده از جریان حقیقی/حقوقی (۱ = بله، ۰ = خیر)"),
    ("ml_retrain_days", "آموزش دوبارهٔ مدل هر چند روز"),
    ("ml_gate", "وتوی مدل تأییدشده روی طلا/دلار (۱ = بله، ۰ = خیر)"),
    ("bt_lookback", "طول پیش‌فرض بک‌تست (کندل معاملاتی)"),
    ("ht_exit", "خروج با سیگنال فروش HalfTrend (۱ = بله، ۰ = خیر؛ ابتدا در بک‌تست بسنج)"),
]


def db():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init():
    c = db()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS prices(ts TEXT, kind TEXT, value REAL);
    CREATE TABLE IF NOT EXISTS stocks(ts TEXT, symbol TEXT, name TEXT,
        prev REAL, close REAL, last REAL, pmax REAL, pmin REAL,
        value REAL, trades REAL, up INTEGER, down INTEGER);
    CREATE TABLE IF NOT EXISTS portfolio(asset TEXT PRIMARY KEY, units REAL);
    """)
    for a, u in (("fund", 100), ("gold", 0), ("dollar", 0), ("stocks", 0)):
        c.execute("INSERT OR IGNORE INTO portfolio VALUES(?,?)", (a, u))
    import engine
    engine.init_tables(c)
    c.commit()
    c.close()


def get_settings(c):
    s = dict(DEFAULTS)
    for r in c.execute("SELECT k, v FROM settings"):
        s[r["k"]] = r["v"]
    return s


def set_setting(c, k, v):
    c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, v))


def norm(s):
    return str(s).replace("ي", "ی").replace("ك", "ک").strip()


def get_json(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Linux; Android 10)",
        "Accept": "application/json, text/plain, */*"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def tgju_live():
    """قیمت زنده از call1؛ اگر نشد call2 و بعد call3 (همان داده، سرور دیگر)."""
    err = None
    for host in ("call1", "call2", "call3"):
        try:
            return get_json(TGJU.replace("call1", host))
        except Exception as e:
            err = e
    raise err


def run_fetch():
    """قیمت‌ها را می‌گیرد و ذخیره می‌کند. متن گزارش را برمی‌گرداند."""
    now = datetime.now().isoformat(timespec="seconds")
    msgs = []
    c = db()
    try:
        cur = tgju_live().get("current", {})
        for kind, key in (("gold", "geram18"), ("dollar", "price_dollar_rl")):
            p = float(str(cur[key]["p"]).replace(",", ""))
            c.execute("INSERT INTO prices VALUES(?,?,?)", (now, kind, p))
        msgs.append("طلا و دلار: OK")
    except Exception as e:
        msgs.append("طلا و دلار: خطا (%r)" % (e,))
    try:
        p = float(str(cur["usdt-irr"]["p"]).replace(",", ""))
        c.execute("INSERT INTO prices VALUES(?,?,?)", (now, "tether", p))
    except Exception:
        pass
    try:
        rows = get_json(TSETMC).get("marketwatch") or []
        n = 0
        for r in rows:
            py, pcl = r.get("py") or 0, r.get("pcl") or 0
            if py <= 0 or pcl <= 0:
                continue
            last, pmax, pmin = r.get("pdv") or 0, r.get("pMax") or 0, r.get("pMin") or 0
            up = 1 if (last > 0 and pmax > 0 and last >= pmax) else 0
            down = 1 if (last > 0 and pmin > 1 and last <= pmin) else 0
            c.execute("INSERT INTO stocks(ts,symbol,name,prev,close,last,pmax,pmin,value,trades,up,down,code,yval)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                now, norm(r.get("lva")), norm(r.get("lvc")), py, pcl, last,
                pmax, pmin, r.get("qtc") or 0, r.get("ztt") or 0, up, down,
                str(r.get("insCode") or ""), r.get("yVal")))
            n += 1
        c.execute("DELETE FROM stocks WHERE ts < date('now', '-14 days', 'localtime')")
        msgs.append("سهام: %d نماد ذخیره شد" % n)
    except Exception as e:
        msgs.append("سهام: خطا (%r)" % (e,))
    text = now + " | " + " | ".join(msgs)
    set_setting(c, "last_msg", text)
    c.commit()
    c.close()
    return text


def fnum(x, d=0):
    return "{:,.{}f}".format(x, d)


def pct(r):
    return (r["close"] - r["prev"]) / r["prev"] * 100 if r["prev"] else 0.0


def page():
    c = db()
    s = get_settings(c)
    out = []
    out.append("<h1>Gold Radar</h1>")
    import engine
    out.append(engine.stale_banner(c))
    out.append("<div class=card>آخرین اجرا: %s"
               "<form method=post action=/run><button>اجرا (Run)</button></form></div>"
               % (("<bdi dir=ltr>%s</bdi>%s" % (escape(s["last_msg"][:19].replace("T", " ")), escape(s["last_msg"][19:]))) if s["last_msg"] else "هنوز اجرا نشده"))
    # قیمت‌ها
    rows = []
    for kind, title in (("gold", "طلای ۱۸ عیار (تومان/گرم)"), ("dollar", "دلار (تومان)")):
        r = c.execute("SELECT ts, value FROM prices WHERE kind=? ORDER BY ts DESC LIMIT 1", (kind,)).fetchone()
        rows.append("<tr><td>%s</td><td>%s</td></tr>" % (
            title, fnum(r["value"] / 10) if r else "-"))
    out.append("<div class=card><h2>قیمت‌ها</h2><table>%s</table></div>" % "".join(rows))
    # پیشنهاد، سبد مجازی و دفترچه
    import engine
    out.append(engine.advice_html(c, s))
    out.append(engine.portfolio_html(c, s))
    import ui2
    out.append(ui2.sections(c, s))
    # سهام
    last_ts = c.execute("SELECT MAX(ts) m FROM stocks").fetchone()["m"]
    stocks = c.execute("SELECT * FROM stocks WHERE ts=?", (last_ts,)).fetchall() if last_ts else []
    try:
        n = max(1, int(float(s["stock_count"])))
    except ValueError:
        n = 3
    top = sorted([r for r in stocks if not r["up"] and r["yval"] in STOCK_TYPES], key=lambda r: -r["value"])[:n]
    trs = "".join("<tr><td>%s</td><td>%s</td><td dir=ltr>%+.2f%%</td></tr>" % (
        escape(r["symbol"]), fnum(r["close"]), pct(r)) for r in top)
    out.append("<div class=card><h2>سهام پرمعامله (فقط تست، پیشنهاد نیست)</h2>"
               "<table>%s</table><small>قیمت به ریال. سهم در صف خرید حذف شده.</small></div>" % trs)
    # سبد واقعی
    syms = [norm(x) for x in s["holdings"].replace("،", ",").replace("\n", ",").replace(" ", ",").split(",") if x.strip()]
    hrows = []
    for sym in syms:
        r = next((x for x in stocks if x["symbol"] == sym), None)
        if r:
            flag = " (صف خرید)" if r["up"] else " (صف فروش)" if r["down"] else ""
            hrows.append("<tr><td>%s</td><td>%s</td><td dir=ltr>%+.2f%%</td><td>%s</td></tr>" % (
                escape(sym), fnum(r["close"]), pct(r), flag))
        else:
            hrows.append("<tr><td>%s</td><td colspan=3>پیدا نشد</td></tr>" % escape(sym))
    out.append("<div class=card><h2>سهام سبد واقعی من</h2><table>%s</table></div>" % "".join(hrows))
    # تنظیمات
    f = "".join("<label>%s<input name=%s value='%s'></label>" % (t, k, escape(s[k])) for k, t in LABELS)
    f += "<label>نمادهای سبد واقعی (با ویرگول جدا کن)<input name=holdings value='%s'></label>" % escape(s["holdings"])
    out.append("<div class=card><h2>تنظیمات</h2><form method=post action=/settings>%s"
               "<button>ذخیره تنظیمات</button></form>"
               "<small>این دکمه فقط تنظیمات بالا و «نمادهای سبد واقعی» را ذخیره می‌کند؛ "
               "سبد مجازی دکمهٔ جدای خودش را دارد.</small></div>" % f)
    c.close()
    css = ("body{font-family:sans-serif;background:#f3f4f6;margin:0;padding:12px}"
           ".card{background:#fff;border-radius:10px;padding:12px;margin:10px 0}"
           "table{width:100%}td{padding:5px 2px;border-bottom:1px solid #eee}"
           "label{display:block;margin:8px 0}input{width:100%;padding:8px;box-sizing:border-box}"
           "button{padding:10px 18px;font-size:16px;margin-top:8px}h1{font-size:20px}h2{font-size:16px}")
    return ("<!doctype html><html dir=rtl lang=fa><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>Gold Radar</title>%s<style>%s</style></head><body>%s</body></html>"
            % (engine.refresh_meta(), css, "".join(out))).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _redirect(self):
        self.send_response(303)
        self.send_header("Location", "/")
        self.end_headers()

    def do_GET(self):
        body = page()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8"))
        if self.path == "/run":
            import engine
            engine.start_run()
        elif self.path == "/train":
            import strategy
            strategy.start_job("train")
        elif self.path == "/backtest":
            import engine
            import strategy
            try:
                lb = int(float(engine.fa2en(form.get("lookback", ["120"])[0])))
            except ValueError:
                lb = 120
            strategy.start_job("backtest", {"lookback": lb, "use_ml": bool(form.get("use_ml")),
                                            "setups": form.get("setups", []), "note": form.get("note", [""])[0][:500]})
        elif self.path == "/portfolio":
            import engine
            engine.save_portfolio(form)
        elif self.path == "/settings":
            c = db()
            for k in DEFAULTS:
                if k in form and k != "last_msg":
                    import engine
                    v = form[k][0].strip()
                    if k != "holdings":
                        v = engine.fa2en(v)
                    if k == "holdings":
                        set_setting(c, k, v)
                    else:
                        try:
                            float(v)
                            set_setting(c, k, v)
                        except ValueError:
                            pass
            c.commit()
            c.close()
        self._redirect()


if __name__ == "__main__":
    import sys
    sys.modules["radar"] = sys.modules[__name__]
    init()
    print("باز کن:  http://%s:%d   (برای توقف: Ctrl+C)" % (HOST, PORT))
    try:
        HTTPServer((HOST, PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        print("\nمتوقف شد.")
