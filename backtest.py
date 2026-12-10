# -*- coding: utf-8 -*-
# بک‌تست خط فرمان (همان کار دکمهٔ «اجرای بک‌تست» صفحه). اجرا:  python backtest.py [طول آزمون به کندل]
# مثال:  python backtest.py 60      (حدود سه ماه)      python backtest.py 20     (حدود یک ماه)
import sys

import feeds
import radar
import strategy


def main():
    lb = int(sys.argv[1]) if len(sys.argv) > 1 else 120
    radar.init()
    c = radar.db()
    s = radar.get_settings(c)
    res = strategy.run_backtest(c, s, {"lookback": lb, "use_ml": True}, lambda m: print(".", m))
    if "error" in res:
        print("خطا:", res["error"])
        return
    print()
    print(res["description"])
    print("\nمقایسه: خرید و نگه‌داری هم‌وزن %+.1f%% | صندوق %+.1f%%" % (res["buy_hold"] * 100, res["fund"] * 100))
    for nm, v in res["results"].items():
        if v.get("n"):
            print("- %s: %d معامله، برد %.0f%%، میانگین %+.1f%%، سرمایه %+.0f%% (افت %.0f%%)" % (
                nm, v["n"], v["win"] * 100, v["avg"] * 100, v["equity"] * 100, v["mdd"] * 100))
        else:
            print("- %s: معامله‌ای بسته نشد" % nm)


main()
