"""纏論結構與「點位預判」交易方案（R003 trend-workbench 的 Python 改寫，只回測）。

來源：https://github.com/nhovongoc0-max/trend-workbench （Apache-2.0，Copyright 2026 DeFi狙击手）
  work/chan-market/lib/chan.ts（包含處理、分型、新筆、線段特徵序列、線段中樞、結構偏向）
  work/chan-market/lib/trade-plans.ts（近端結構突破／跌破方案：入場區、止損、T1＝1.5R、T2＝2.5R）
本檔為依其邏輯改寫的 Python 版本（已修改：只保留回測需要的部分、加入大週期偏向標籤、
為了效能每次只取最近 WINDOW 根已收盤 K 線計算結構）。授權與出處見 docs/knowledge/references/R003-trend-workbench.md。

不偷看未來：每個方案只用「產生當下」為止的已收盤 K 線建構；分型要等右側 K 線收完才算確認，
笔要等下一個轉折出現才算確認；之後的 K 線只用來判斷觸發、止損、目標。
"""
from __future__ import annotations

from app.indicators import Candle
from app.signal import Signal

WINDOW = 300          # 每次計算結構用的 K 線數
EXPIRY = 12           # 方案產生後 12 根未觸發就到期（原版規則）
VERSION = "chan-tw-1.5-port1"


def _contains(a, b) -> bool:
    return (a["high"] >= b["high"] and a["low"] <= b["low"]) or (b["high"] >= a["high"] and b["low"] <= a["low"])


def _overlap(a, b) -> bool:
    return max(a["low"], b["low"]) <= min(a["high"], b["high"])


def _pt(i: int, c: Candle, price: float) -> dict:
    return {"index": i, "time": c.ts, "price": price}


def _bounds(line: dict) -> dict:
    r = line.get("range")
    if r:
        return r
    return {"high": max(line["from"]["price"], line["to"]["price"]), "low": min(line["from"]["price"], line["to"]["price"])}


# ------------------------------------------------------------------ 包含處理、分型、笔
def merge_inclusions(bars: list[tuple[int, Candle]]) -> list[dict]:
    out: list[dict] = []
    if not bars:
        return out
    first_close = bars[0][1].close
    for i, c in bars:
        fresh = {"high": c.high, "low": c.low, "hp": _pt(i, c, c.high), "lp": _pt(i, c, c.low),
                 "start": i, "end": i, "dir": "up"}
        if not out:
            out.append(fresh)
            continue
        prev = out[-1]
        if len(out) > 1:
            d = "up" if prev["high"] > out[-2]["high"] else "down"
        elif not _contains(prev, fresh):
            d = "up" if fresh["high"] > prev["high"] else "down"
        else:
            d = "up" if c.close >= first_close else "down"
        if _contains(prev, fresh):
            up = d == "up"
            th = fresh["high"] >= prev["high"] if up else fresh["high"] <= prev["high"]
            tl = fresh["low"] >= prev["low"] if up else fresh["low"] <= prev["low"]
            out[-1] = {"high": fresh["high"] if th else prev["high"], "low": fresh["low"] if tl else prev["low"],
                       "hp": fresh["hp"] if th else prev["hp"], "lp": fresh["lp"] if tl else prev["lp"],
                       "start": prev["start"], "end": i, "dir": d}
        else:
            fresh["dir"] = "up" if fresh["high"] > prev["high"] else "down"
            out.append(fresh)
    return out


def find_fractals(merged: list[dict]) -> list[dict]:
    out = []
    for i in range(1, len(merged) - 1):
        a, b, c = merged[i - 1], merged[i], merged[i + 1]
        top = b["high"] > a["high"] and b["high"] > c["high"] and b["low"] > a["low"] and b["low"] > c["low"]
        bot = b["high"] < a["high"] and b["high"] < c["high"] and b["low"] < a["low"] and b["low"] < c["low"]
        if top or bot:
            p = b["hp"] if top else b["lp"]
            out.append({**p, "type": "top" if top else "bottom", "mi": i, "confirmed_at": c["end"]})
    return out


def _can_pen(a: dict, b: dict) -> bool:
    if a["type"] == b["type"] or b["index"] <= a["index"]:
        return False
    if b["mi"] - a["mi"] < 3 or b["index"] - a["index"] < 4:   # 新笔（2007-09-18）
        return False
    return b["price"] > a["price"] if a["type"] == "bottom" else b["price"] < a["price"]


def build_pens(fractals: list[dict]) -> list[dict]:
    piv: list[dict] = []
    for f in fractals:
        if not piv:
            piv.append(f)
            continue
        last = piv[-1]
        if f["type"] == last["type"]:
            if (f["price"] >= last["price"]) if f["type"] == "top" else (f["price"] <= last["price"]):
                piv[-1] = f
        elif _can_pen(last, f):
            piv.append(f)
    strokes = []
    for i in range(1, len(piv)):
        a, b = piv[i - 1], piv[i]
        confirmed = i < len(piv) - 1
        strokes.append({"from": {k: a[k] for k in ("index", "time", "price")},
                        "to": {k: b[k] for k in ("index", "time", "price")},
                        "direction": "up" if b["price"] > a["price"] else "down", "confirmed": confirmed,
                        "confirmed_at": piv[i + 1]["confirmed_at"] if confirmed else b["confirmed_at"]})
    return strokes


# ------------------------------------------------------------------ 線段（特徵序列，實驗性，照原版）
def _confirmed_runs(lines: list[dict]) -> list[list[dict]]:
    runs: list[list[dict]] = []
    run: list[dict] = []
    for ln in lines:
        f, t = ln["from"], ln["to"]
        ok = (ln["confirmed"] and f["index"] < t["index"] and ln["confirmed_at"] >= t["index"]
              and (t["price"] > f["price"] if ln["direction"] == "up" else t["price"] < f["price"]))
        if not ok:
            run = []
            continue
        prev = run[-1] if run else None
        if prev and (prev["to"]["index"] != f["index"] or prev["to"]["price"] != f["price"] or prev["direction"] == ln["direction"]):
            run = []
        if not run:
            runs.append(run)
        run.append(ln)
    return runs


def _constituent_range(lines, start, end) -> dict:
    pts = [p for ln in lines[start:end] for p in (ln["from"], ln["to"])]
    lo = min(p["price"] for p in pts)
    hi = max(p["price"] for p in pts)
    return {"low": lo, "high": hi}


def _feature(ln: dict, i: int) -> dict:
    up = ln["to"]["price"] > ln["from"]["price"]
    b = _bounds(ln)
    return {**b, "hp": ln["to"] if up else ln["from"], "lp": ln["from"] if up else ln["to"]}


def _push_feature(out: list, nxt: dict, initial: str) -> None:
    last = out[-1] if out else None
    if not last or not _contains(last, nxt):
        out.append(nxt)
        return
    before = out[-2] if len(out) > 1 else None
    d = ("up" if last["high"] > before["high"] else "down") if before else initial
    up = d == "up"
    th = nxt["high"] >= last["high"] if up else nxt["high"] <= last["high"]
    tl = nxt["low"] >= last["low"] if up else nxt["low"] <= last["low"]
    out[-1] = {"high": nxt["high"] if th else last["high"], "low": nxt["low"] if tl else last["low"],
               "hp": nxt["hp"] if th else last["hp"], "lp": nxt["lp"] if tl else last["lp"]}


def _is_turn(a, b, c, d: str) -> bool:
    if d == "up":
        return b["high"] > a["high"] and b["high"] > c["high"] and b["low"] > a["low"] and b["low"] > c["low"]
    return b["high"] < a["high"] and b["high"] < c["high"] and b["low"] < a["low"] and b["low"] < c["low"]


def _reverse_confirm(lines, start, d) -> int:
    fs: list = []
    for j in range(start + 1, len(lines), 2):
        _push_feature(fs, _feature(lines[j], j), d)
        if len(fs) >= 3 and _is_turn(fs[-3], fs[-2], fs[-1], d):
            return j
    return -1


def _initial_overlap_bad(lines, start) -> bool:
    g = [_bounds(x) for x in lines[start:start + 3]]
    return max(x["low"] for x in g) > min(x["high"] for x in g)


def build_segments(strokes: list[dict]) -> list[dict]:
    runs = _confirmed_runs(strokes)
    lines = runs[0] if runs else []
    out: list[dict] = []
    start = 0
    boot = True
    first = None

    def extreme_of(st, d):
        rem = [x for x in lines[st:] if x["direction"] == d]
        if not rem:
            return None
        best = rem[0]
        for x in rem[1:]:
            if (x["to"]["price"] > best["to"]["price"]) if d == "up" else (x["to"]["price"] < best["to"]["price"]):
                best = x
        return best

    def developing():
        d = lines[start]["direction"]
        ex = extreme_of(start, d)
        if ex is None:
            return
        frm = lines[start]["from"]
        if (ex["to"]["price"] <= frm["price"]) if d == "up" else (ex["to"]["price"] >= frm["price"]):
            return
        out.append({"from": frm, "to": ex["to"], "direction": d, "confirmed": False,
                    "confirmed_at": lines[-1]["confirmed_at"],
                    "range": _constituent_range(lines, start, lines.index(ex) + 1)})

    while boot or start + 2 < len(lines):
        if start + 2 >= len(lines):
            boot = False
            if not first:
                for start in range(0, max(0, len(lines) - 2)):
                    if _initial_overlap_bad(lines, start):
                        continue
                    d = lines[start]["direction"]
                    frm = lines[start]["from"]["price"]
                    ex = extreme_of(start, d)
                    ext = [x for x in lines[start:] if x["to"]["index"] <= ex["to"]["index"]]
                    if not all((_bounds(x)["low"] >= frm) if d == "up" else (_bounds(x)["high"] <= frm) for x in ext):
                        continue
                    developing()
                    break
                break
            start = first["start"]
        if _initial_overlap_bad(lines, start):
            if out:
                developing()
                break
            start += 1
            continue
        d = lines[start]["direction"]
        cands: list[tuple[int, int]] = []
        fs: list = []
        for j in range(start + 1, len(lines), 2):
            _push_feature(fs, _feature(lines[j], j), d)
            if len(fs) < 3:
                continue
            a, b, c = fs[-3:]
            if not _is_turn(a, b, c, d):
                continue
            piv = b["hp"] if d == "up" else b["lp"]
            end = next((k for k in range(start + 1, len(lines)) if lines[k]["from"]["index"] == piv["index"]), -1)
            if end < start + 3 or (end - start) % 2 != 1:
                continue
            if _overlap(a, b):
                cands.append((end, j))
            else:
                rd = "down" if d == "up" else "up"
                known = _reverse_confirm(lines, end, rd)
                if known < 0:
                    continue
                breached = any((max(x["from"]["price"], x["to"]["price"]) > piv["price"]) if d == "up"
                               else (min(x["from"]["price"], x["to"]["price"]) < piv["price"]) for x in lines[end:known + 1])
                if not breached:
                    cands.append((end, known))
        end = start + 3
        while end + 2 < len(lines):
            f1, f3, prior = lines[end], lines[end + 2], lines[end - 2]
            if f1["direction"] != d:
                earlier = [p for x in lines[start:end] for p in (x["from"]["price"], x["to"]["price"])]
                if not ((f1["from"]["price"] < max(earlier)) if d == "up" else (f1["from"]["price"] > min(earlier))):
                    strong = (f1["to"]["price"] < _bounds(prior)["low"] and f3["to"]["price"] < f1["to"]["price"]) if d == "up" \
                        else (f1["to"]["price"] > _bounds(prior)["high"] and f3["to"]["price"] > f1["to"]["price"])
                    rv = [_bounds(x) for x in lines[end:end + 3]]
                    if strong and max(x["low"] for x in rv) <= min(x["high"] for x in rv):
                        cands.append((end, end + 2))
            end += 2
        cands.sort(key=lambda x: (x[1], x[0]))
        nxt = None
        for ce, ck in cands:
            frm, to = lines[start]["from"]["price"], lines[ce]["from"]["price"]
            if (to <= frm) if d == "up" else (to >= frm):
                continue
            ok = all((_bounds(x)["high"] <= to and (bool(out) or _bounds(x)["low"] >= frm)) if d == "up"
                     else (_bounds(x)["low"] >= to and (bool(out) or _bounds(x)["high"] <= frm)) for x in lines[start:ce])
            if ok:
                nxt = (ce, ck)
                break
        if boot:
            if nxt:
                ca = max(x["confirmed_at"] for x in lines[start:nxt[1] + 1])
                if not first or ca < first["ca"]:
                    first = {"start": start, "ca": ca}
            start += 1
            continue
        if nxt:
            ca = max([out[-1]["confirmed_at"] if out else 0] + [x["confirmed_at"] for x in lines[start:nxt[1] + 1]])
            out.append({"from": lines[start]["from"], "to": lines[nxt[0]]["from"], "direction": d, "confirmed": True,
                        "confirmed_at": ca, "range": _constituent_range(lines, start, nxt[0])})
            start = nxt[0]
        else:
            developing()
            break
    return out


def build_centers(segments: list[dict]) -> list[dict]:
    centers = []
    for lines in _confirmed_runs(segments):
        i = 0
        while i + 2 < len(lines):
            g = [_bounds(x) for x in lines[i:i + 3]]
            lo, hi = max(x["low"] for x in g), min(x["high"] for x in g)
            if lo >= hi:
                i += 1
                continue
            j = i + 3
            while j < len(lines) and _overlap({"low": lo, "high": hi}, _bounds(lines[j])):
                j += 1
            broken = j < len(lines)
            centers.append({"start": lines[i]["from"]["index"], "end": lines[j - 1]["to"]["index"],
                            "low": lo, "high": hi, "status": "broken" if broken else "active"})
            if broken:
                i = j
            else:
                break
    return centers


def _macd_last_hist(cs: list[Candle]) -> float:
    if not cs:
        return 0.0
    fast = slow = cs[0].close
    dea = 0.0
    hist = 0.0
    for c in cs:
        fast += 2 / 13 * (c.close - fast)
        slow += 2 / 27 * (c.close - slow)
        dif = fast - slow
        dea += 2 / 10 * (dif - dea)
        hist = 2 * (dif - dea)
    return hist


def core(bars: list[tuple[int, Candle]]) -> dict:
    """bars：(絕對索引, 已收盤 K 線)。回傳分型、笔、線段、中樞與結構偏向。"""
    merged = merge_inclusions(bars)
    fr = find_fractals(merged)
    st = build_pens(fr)
    seg = build_segments(st)
    cen = build_centers(seg)
    price = bars[-1][1].close if bars else 0.0
    center = cen[-1] if cen else None
    pos = (1 if price > center["high"] else -1 if price < center["low"] else 0) if center else 0
    seg_c = [s for s in seg if s["confirmed"]]
    st_c = [s for s in st if s["confirmed"]]
    seg_v = (12 if seg_c[-1]["direction"] == "up" else -12) if seg_c else 0
    pen_v = (7 if st_c[-1]["direction"] == "up" else -7) if st_c else 0
    structural = pos * 18 + seg_v + pen_v
    mom = _macd_last_hist([c for _, c in bars]) / price if price else 0.0
    macd_v = round(max(-10, min(10, mom * 15000)))
    long_pct = 50 if len(bars) < 35 else round(max(10, min(90, 50 + structural + macd_v)))
    return {"fractals": fr, "strokes": st, "segments": seg, "centers": cen, "structural": structural,
            "long_pct": long_pct,
            "bias": "LONG" if structural >= 7 else "SHORT" if structural <= -7 else None}


# ------------------------------------------------------------------ 點位預判方案
def _atr14(cs: list[Candle]) -> float:
    s = cs[-14:]
    tot = 0.0
    base = len(cs) - len(s)
    for k, c in enumerate(s):
        prev = cs[base + k - 1].close if base + k - 1 >= 0 else c.open
        tot += max(c.high - c.low, abs(c.high - prev), abs(c.low - prev))
    return tot / len(s)


def fresh_plan(bars: list[tuple[int, Candle]], st: dict, side: str) -> dict:
    last_i, last = bars[-1]
    cs = [c for _, c in bars]
    price = last.close
    matr = _atr14(cs)
    vol = max(price * 0.002, min(matr, price * 0.1))
    levels = [f for f in st["fractals"] if f["confirmed_at"] <= last_i and f["index"] >= last_i - 24]
    for s in st["strokes"]:
        if s["confirmed"] and s["confirmed_at"] <= last_i:
            levels += [p for p in (s["from"], s["to"]) if p["index"] >= last_i - 24]
    cen = st["centers"][-1] if st["centers"] else None
    if cen and cen["end"] >= last_i - 24:
        for v in (cen["low"], cen["high"]):
            p = next((x for x in levels if x["price"] == v), None)
            if p:
                levels.append(p)
    highs = sorted([p for p in levels if price + vol * .15 <= p["price"] <= price + vol * 2], key=lambda p: (p["price"], -p["index"]))
    lows = sorted([p for p in levels if price - vol * 2 <= p["price"] <= price - vol * .15], key=lambda p: (-p["price"], -p["index"]))
    buy = side == "LONG"
    chosen = (highs[0] if highs else None) if buy else (lows[0] if lows else None)
    recent = cs[-8:]
    if buy:
        ext_hi = min(c.high for c in recent)
        fallback = min(max(price + vol * .65, ext_hi), price + vol * 1.2)
    else:
        ext_lo = max(c.low for c in recent)
        fallback = max(min(price - vol * .65, ext_lo), price - vol * 1.2)
    boundary = chosen["price"] if chosen else fallback
    trig = boundary + (1 if buy else -1) * vol * .1
    lo_e = trig if buy else trig - vol * .25
    hi_e = trig + vol * .25 if buy else trig
    opp = (lows[0] if lows else None) if buy else (highs[0] if highs else None)
    opp_b = opp["price"] if opp else (min(c.low for c in recent) if buy else max(c.high for c in recent))
    cand = opp_b + (-1 if buy else 1) * vol * .15
    if buy:
        stop = max(lo_e - vol * 2, min(lo_e - vol * .8, cand))
        risk = hi_e - stop
        t1, t2 = hi_e + risk * 1.5, hi_e + risk * 2.5
    else:
        stop = min(lo_e * 1.3, min(hi_e + vol * 2, max(hi_e + vol * .8, cand)))
        risk = stop - lo_e
        t1, t2 = lo_e - risk * 1.5, lo_e - risk * 2.5
    return {"side": side, "trigger": trig, "entry_low": lo_e, "entry_high": hi_e, "stop": stop,
            "t1": t1, "t2": t2, "atr": matr, "vol": vol,
            "source": "近端結構（分型／笔端／中樞邊界）" if chosen else "最近 8 根價格與波動推導"}


def _tf_of(candles: list[Candle]) -> int:
    if len(candles) < 3:
        return 14400
    d = sorted(candles[i + 1].ts - candles[i].ts for i in range(min(50, len(candles) - 1)))
    return d[len(d) // 2]


def _higher(candles: list[Candle], tf: int) -> tuple[int, list[Candle]]:
    big = 14400 if tf < 14400 else 86400 if tf < 86400 else 7 * 86400
    g: dict[int, list[Candle]] = {}
    for c in candles:
        g.setdefault(c.ts - c.ts % big, []).append(c)
    out = [Candle(k, v[0].open, max(x.high for x in v), min(x.low for x in v), v[-1].close, sum(x.volume for x in v))
           for k, v in sorted(g.items())]
    return big, out


TF_WORD = {3600: "1 小時", 14400: "4 小時", 86400: "日線", 7 * 86400: "週線"}


def detect_chan(candles: list[Candle], warmup: int = 120) -> list[Signal]:
    """原版「點位預判」：多、空兩個方案各自獨立。方案在某根已收盤 K 線產生 → 之後的已收盤 K 線
    由下往上（空單反向）越過觸發價、且收盤落在入場區內 → 觸發（進場＝該根收盤）；
    收盤跳過入場區、先碰止損、先到目標、或 12 根未觸發 → 作廢。觸發後持有到止損或 T2（2.5R）。
    方案結束的那根 K 線收盤後立刻產生下一個方案。"""
    n = len(candles)
    if n < warmup + 20:
        return []
    tf = _tf_of(candles)
    big, hc = _higher(candles, tf)
    hc_end = [c.ts + big for c in hc]
    cache: dict[int, dict] = {}
    hcache: dict[int, dict] = {}

    def snap(pos: int) -> dict:
        if pos not in cache:
            lo = max(0, pos - WINDOW + 1)
            cache[pos] = core([(k, candles[k]) for k in range(lo, pos + 1)])
            if len(cache) > 64:   # 1GB 主機：只留少量快取
                cache.pop(next(iter(cache)))
        return cache[pos]

    def hbias(i: int):
        close = candles[i].ts + tf
        k = 0
        lo, hi = 0, len(hc_end)
        while lo < hi:   # 已收完的大週期 K 線數
            mid = (lo + hi) // 2
            if hc_end[mid] <= close:
                lo = mid + 1
            else:
                hi = mid
        k = lo
        if k < 40:
            return None
        if k not in hcache:
            hcache[k] = core([(j, hc[j]) for j in range(max(0, k - WINDOW), k)])["bias"]
        return hcache[k]

    out: list[Signal] = []
    for side in ("LONG", "SHORT"):
        buy = side == "LONG"
        pos = warmup
        while pos < n - 1:
            lo = max(0, pos - WINDOW + 1)
            bars = [(k, candles[k]) for k in range(lo, pos + 1)]
            st = snap(pos)
            p = fresh_plan(bars, st, side)
            prev = candles[pos]
            trig_i = term_i = None
            for i in range(pos + 1, n):
                b = candles[i]
                stopped = b.low <= p["stop"] if buy else b.high >= p["stop"]
                h1 = b.high >= p["t1"] if buy else b.low <= p["t1"]
                h2 = b.high >= p["t2"] if buy else b.low <= p["t2"]
                if trig_i is not None:
                    if stopped or h2:
                        term_i = i
                        break
                    continue
                crossed = (prev.close < p["trigger"] <= b.close) if buy else (prev.close > p["trigger"] >= b.close)
                inside = p["entry_low"] <= b.close <= p["entry_high"]
                if stopped or (crossed and not inside) or h1 or h2:
                    term_i = i
                    break
                if crossed and inside:
                    trig_i = i
                elif i - pos >= EXPIRY:
                    term_i = i
                    break
                prev = b
            if trig_i is not None:
                c = candles[trig_i]
                entry = c.close
                ok = (p["stop"] < entry < p["t1"]) if buy else (p["t1"] < entry < p["stop"])
                if ok:
                    sb = snap(trig_i)["bias"]
                    hb = hbias(trig_i)
                    w = {"LONG": "偏多", "SHORT": "偏空", None: "中性"}
                    out.append(Signal(
                        strategy="chan", strategy_version=VERSION, direction=side, bar_index=trig_i, bar_ts=c.ts,
                        entry=entry, stop=p["stop"], tp1=p["t1"], tp2=p["t2"], tp3=None, exit_plan="full_at_tp2",
                        max_hold_bars=100000,
                        reasons=[f"纏論點位預判（trend-workbench 原版規則）：{'做多' if buy else '做空'}方案，邊界來源：{p['source']}",
                                 f"觸發：收盤{'向上越過' if buy else '向下跌破'} {p['trigger']:.6g}，且收在入場區 {p['entry_low']:.6g}～{p['entry_high']:.6g}",
                                 f"止損 {p['stop']:.6g}；T1 {p['t1']:.6g}（1.5R）只提示；T2 {p['t2']:.6g}（2.5R）全部出場",
                                 f"結構偏向：本週期{w[sb]}、{TF_WORD.get(big, '大週期')}{w[hb]}（只當標籤）"],
                        params={"bias_self": sb, "bias_high": hb, "high_tf": TF_WORD.get(big),
                                "aligned": sb == side, "aligned_both": sb == side and hb == side}))
            if term_i is None or term_i <= pos:
                break
            pos = term_i
    out.sort(key=lambda s: (s.bar_index, s.direction))
    return out
