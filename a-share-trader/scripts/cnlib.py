#!/usr/bin/env python3
"""Data + market-mechanics layer for the A-share trader skill.

Everything here is deterministic and offline-cacheable. Free public endpoints
(Eastmoney / Tencent) are the default source for bulk prices and bars; the agent
uses Doubao finance tools for narrative, filings and consensus.

Public API:
    secid(code)                     -> "1.600519"
    quote(codes)                    -> {code: Quote}
    kline(code, klt=101, lmt=250)   -> [Bar]
    universe(...)                   -> [Row]
    zt_pool(date=None)              -> [limit-up rows]
    lhb(date=None)                  -> [dragon-tiger rows]
    instrument(code)                -> Instrument(type, board, limit_pct, t0)
    price_limits(code, prev_close)  -> (down, up)
    round_lot(code, shares)         -> int
    fees(code, price, shares, side) -> dict
    market_status()                 -> dict
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request
import concurrent.futures as futures
from dataclasses import dataclass, asdict
from decimal import Decimal, ROUND_HALF_UP

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
REFERER = "https://quote.eastmoney.com/"
CACHE_DIR = os.path.expanduser("~/.cache/cn_trader")
SYS_TZ = 8  # Beijing


# --------------------------------------------------------------------- http
_LAST_CALL = [0.0]
MIN_GAP = 0.12


def _get(url, tries=6, timeout=12):
    """Fetch JSON with retries, host fallback and a small global rate limit."""
    hosts = [("push2his.eastmoney.com", "push2his.eastmoney.com"),
             ("push2his.eastmoney.com", "push2delay.eastmoney.com"),
             ("push2.eastmoney.com", "push2delay.eastmoney.com")]
    last = None
    for i in range(tries):
        gap = time.time() - _LAST_CALL[0]
        if gap < MIN_GAP:
            time.sleep(MIN_GAP - gap)
        attempt_url = url
        if i and "eastmoney.com" in url:
            a, b = hosts[min(i - 1, len(hosts) - 1)]
            attempt_url = url.replace(a, b, 1)
        try:
            req = urllib.request.Request(attempt_url, headers={
                "User-Agent": UA, "Referer": REFERER,
                "Accept": "application/json,text/plain,*/*",
                "Connection": "close"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read().decode("utf-8", "replace")
            _LAST_CALL[0] = time.time()
            if body and "upstream connect error" not in body[:200]:
                return body
            last = "upstream reset"
        except Exception as exc:  # noqa: BLE001 - endpoint flakiness is expected
            last = exc
        _LAST_CALL[0] = time.time()
        time.sleep(2.0 * (i + 1) + random.random())
    raise RuntimeError(f"request failed after {tries} tries: {last}")


def _cache_path(key):
    day = dt.datetime.now().strftime("%Y%m%d")
    d = os.path.join(CACHE_DIR, day)
    os.makedirs(d, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z_.-]", "_", key)
    return os.path.join(d, safe + ".json")


def _cached(key, builder, ttl=180):
    p = _cache_path(key)
    if os.path.exists(p) and time.time() - os.path.getmtime(p) < ttl:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    val = builder()
    if isinstance(val, (str, bytes)):
        try:
            val = json.loads(val)
        except json.JSONDecodeError:
            val = {}
    try:
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(val, fh)
    except OSError:
        pass
    return val


# ------------------------------------------------------------------- codes
def norm(code: str) -> str:
    """'sh600519', '600519.SH', '600519' -> '600519'."""
    c = str(code).strip().upper()
    c = c.replace("SH.", "").replace("SZ.", "").replace("BJ.", "")
    c = re.sub(r"^(SH|SZ|BJ)", "", c)
    c = c.split(".")[0]
    return c


def secid(code: str) -> str:
    c = norm(code)
    if c.startswith(("6", "5", "11", "13")):
        return f"1.{c}"
    return f"0.{c}"


def ts_code(code: str) -> str:
    """Tencent style symbol for a sanity fallback quote."""
    c = norm(code)
    if c.startswith(("6", "5", "11", "13")):
        return "sh" + c
    if c.startswith(("4", "8", "92")):
        return "bj" + c
    return "sz" + c


# -------------------------------------------------------------- instruments
@dataclass
class Instrument:
    code: str
    kind: str        # stock | etf | cb | fund | index
    board: str       # main | star | chinext | bse | etf | cb
    limit_pct: float # daily price limit in percent
    t0: bool         # same-day round trip allowed
    lot: int         # minimum buy size
    lot_step: int    # increment for extra shares
    note: str = ""


T0_ETF_PREFIX = ("513", "159", "518", "511", "501", "561", "562", "563")  # 跨境/黄金/债券/商品


def instrument(code: str, name: str = "") -> Instrument:
    c = norm(code)
    n = name or ""
    st = ("ST" in n.upper()) or n.startswith("*")

    if c.startswith(("110", "111", "113", "118", "12", "127", "128")):
        return Instrument(c, "cb", "cb", 20.0, True, 10, 10,
                          "可转债: T+0, ±20% 临时停牌, 无印花税")
    if c.startswith(("688", "689")):
        return Instrument(c, "stock", "star", 20.0, False, 200, 1, "科创板: 200股起, 1股递增")
    if c.startswith(("300", "301")):
        return Instrument(c, "stock", "chinext", 20.0, False, 100, 100, "创业板")
    if c.startswith(("4", "8", "92")):
        return Instrument(c, "stock", "bse", 30.0, False, 100, 100, "北交所 ±30%")
    if c.startswith(("5", "15", "16", "18", "56", "58")):
        if c.startswith(T0_ETF_PREFIX):
            return Instrument(c, "etf", "etf", 10.0, True, 100, 100, "跨境/黄金/债券ETF: T+0")
        return Instrument(c, "etf", "etf", 10.0, False, 100, 100, "股票ETF: T+1")
    if c.startswith(("000", "001", "002", "003", "600", "601", "603", "605")):
        pct = 5.0 if st else 10.0
        return Instrument(c, "stock", "main", pct, False, 100, 100,
                          "ST/*ST ±5%" if st else "主板 ±10%")
    return Instrument(c, "stock", "main", 10.0, False, 100, 100, "未知板块, 按主板处理")


def _q2(x: float) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def price_limits(code: str, prev_close: float, name: str = "") -> tuple[float, float]:
    ins = instrument(code, name)
    up = float(_q2(prev_close * (1 + ins.limit_pct / 100.0)))
    down = float(_q2(prev_close * (1 - ins.limit_pct / 100.0)))
    return down, up


def round_lot(code: str, shares: float, name: str = "") -> int:
    ins = instrument(code, name)
    s = int(shares)
    if s < ins.lot:
        return 0
    extra = (s - ins.lot) // ins.lot_step
    return ins.lot + extra * ins.lot_step


# ------------------------------------------------------------------- fees
FEE = {
    "commission_rate": 0.00025,   # 万2.5, broker dependent
    "commission_min": 5.0,
    "stamp_rate": 0.0005,         # 卖出单边, 2023-08-28 减半后
    "transfer_rate": 0.00001,     # 过户费, 双边
}


def fees(code: str, price: float, shares: int, side: str) -> dict:
    ins = instrument(code)
    amount = price * shares
    comm = max(amount * FEE["commission_rate"], FEE["commission_min"])
    transfer = amount * FEE["transfer_rate"]
    stamp = amount * FEE["stamp_rate"] if side == "sell" and ins.kind in ("stock", "etf") else 0.0
    # 可转债免印花税; ETF 免印花税
    if ins.kind in ("etf", "cb"):
        stamp = 0.0
    total = comm + transfer + stamp
    return {"commission": round(comm, 2), "transfer": round(transfer, 2),
            "stamp": round(stamp, 2), "total": round(total, 2),
            "total_pct": round(total / amount * 100, 4) if amount else None}


# ------------------------------------------------------------------- quote
@dataclass
class Quote:
    code: str
    name: str
    price: float
    pct: float
    open: float
    high: float
    low: float
    prev_close: float
    volume: float      # 手
    amount: float      # 元
    turnover: float    # %
    vol_ratio: float   # 量比
    mcap: float        # 总市值
    float_mcap: float


def _div(v, k):
    try:
        return float(v) / k
    except (TypeError, ValueError):
        return 0.0


ULIST_FIELDS = "f2,f3,f5,f6,f8,f10,f12,f14,f15,f16,f17,f18,f20,f21"


def quote(codes) -> dict:
    if isinstance(codes, str):
        codes = [c for c in re.split(r"[,\s]+", codes) if c]
    codes = [norm(c) for c in codes]
    out = {}
    for i in range(0, len(codes), 40):
        chunk = codes[i:i + 40]
        q = ",".join(secid(c) for c in chunk)
        key = "ulist_" + q
        raw = _cached(key, lambda q=q: _get(
            "https://push2.eastmoney.com/api/qt/ulist.np/get"
            f"?secids={q}&fields={ULIST_FIELDS}"), ttl=30)
        for row in (raw.get("data") or {}).get("diff") or []:
            c = row.get("f12")
            if not c:
                continue
            out[c] = Quote(
                code=c, name=row.get("f14") or "",
                price=_div(row.get("f2"), 100), pct=_div(row.get("f3"), 100),
                open=_div(row.get("f17"), 100), high=_div(row.get("f15"), 100),
                low=_div(row.get("f16"), 100), prev_close=_div(row.get("f18"), 100),
                volume=_div(row.get("f5"), 1), amount=_div(row.get("f6"), 1),
                turnover=_div(row.get("f8"), 100), vol_ratio=_div(row.get("f10"), 100),
                mcap=_div(row.get("f20"), 1), float_mcap=_div(row.get("f21"), 1))
    return out


# -------------------------------------------------------------------- bars
@dataclass
class Bar:
    t: str
    o: float
    c: float
    h: float
    l: float
    v: float
    a: float


def kline(code: str, klt: int = 101, lmt: int = 250, fqt: int = 1) -> list[Bar]:
    """klt: 101 daily, 102 weekly, 5 / 15 / 30 / 60 minutes. fqt 1 = 前复权."""
    c = norm(code)
    key = f"kline_{c}_{klt}_{lmt}_{fqt}"
    raw = _cached(key, lambda: _get(
        "https://push2his.eastmoney.com/api/qt/stock/kline/get"
        f"?secid={secid(c)}&fields1=f1,f2,f3,f4,f5,f6"
        "&fields2=f51,f52,f53,f54,f55,f56,f57"
        f"&klt={klt}&fqt={fqt}&lmt={lmt}&end=20500101"), ttl=120)
    data = raw.get("data") or {}
    bars = []
    for line in data.get("klines") or []:
        p = line.split(",")
        if len(p) < 7:
            continue
        bars.append(Bar(t=p[0], o=float(p[1]), c=float(p[2]), h=float(p[3]),
                        l=float(p[4]), v=float(p[5]), a=float(p[6])))
    return bars


# ----------------------------------------------------------------- universe
LIST_FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
LIST_FIELDS = "f2,f3,f5,f6,f8,f10,f12,f14,f15,f16,f17,f18,f20,f21,f100"


def _safe_page(fetch, pn):
    try:
        return fetch(pn)
    except Exception:  # noqa: BLE001 - a missing page just narrows the sweep
        return {}


def universe(pages=60, page_size=100, include_bse=False):
    """All A-share common stocks, one paged sweep. BSE excluded by default."""
    rows, total = [], None

    def fetch(pn):
        key = f"universe_{pn}_{page_size}_{include_bse}"
        return _cached(key, lambda: _get(
            "https://push2.eastmoney.com/api/qt/clist/get"
            f"?pn={pn}&pz={page_size}&po=1&np=1&fid=f3"
            f"&fs={LIST_FS}&fields={LIST_FIELDS}"), ttl=300)

    with futures.ThreadPoolExecutor(max_workers=5) as ex:
        pages_data = list(ex.map(lambda pn: _safe_page(fetch, pn),
                                 range(1, pages + 1)))
    for raw in pages_data:
        data = (raw or {}).get("data") or {}
        total = data.get("total") or total
        diff = data.get("diff") or []
        if isinstance(diff, dict):
            diff = list(diff.values())
        for r in diff:
            code = r.get("f12") or ""
            ins = instrument(code, r.get("f14") or "")
            if not include_bse and ins.board == "bse":
                continue
            rows.append({
                "code": code, "name": r.get("f14") or "",
                "price": _div(r.get("f2"), 100), "pct": _div(r.get("f3"), 100),
                "volume": _div(r.get("f5"), 1), "amount": _div(r.get("f6"), 1),
                "turnover": _div(r.get("f8"), 100), "vol_ratio": _div(r.get("f10"), 100),
                "high": _div(r.get("f15"), 100), "low": _div(r.get("f16"), 100),
                "open": _div(r.get("f17"), 100), "prev_close": _div(r.get("f18"), 100),
                "mcap": _div(r.get("f20"), 1), "float_mcap": _div(r.get("f21"), 1),
                "industry": r.get("f100") or "",
                "board": ins.board, "limit_pct": ins.limit_pct, "t0": ins.t0,
            })
        if total and len(rows) >= total:
            break
    return rows


# -------------------------------------------------------------- limit-up pool
def zt_pool(date: str | None = None):
    d = (date or dt.datetime.now().strftime("%Y%m%d")).replace("-", "")
    raw = _cached(f"zt_{d}", lambda: _get(
        "https://push2ex.eastmoney.com/getTopicZTPool"
        f"?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt&Pageindex=0"
        f"&pagesize=320&sort=fbt:asc&date={d}"), ttl=120)
    pool = ((raw.get("data") or {}).get("pool")) or []
    out = []
    for r in pool:
        out.append({
            "code": r.get("c"), "name": r.get("n"),
            "price": _div(r.get("p"), 1000), "pct": round(_div(r.get("zdp"), 1), 2),
            "amount": _div(r.get("amount"), 1), "float_mcap": _div(r.get("ltsz"), 1),
            "turnover": round(_div(r.get("hs"), 1), 2),
            "streak": r.get("lbc"), "first_seal": _fmt_time(r.get("fbt")),
            "last_seal": _fmt_time(r.get("lbt")), "breaks": r.get("zbc"),
            "seal_fund": _div(r.get("fund"), 1), "industry": r.get("hybk"),
            "zt_stat": r.get("zttj"),
        })
    return {"date": d, "count": len(out), "rows": out}


def _fmt_time(v):
    try:
        s = f"{int(v):06d}"
        return f"{s[:2]}:{s[2:4]}:{s[4:6]}"
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- dragon tiger
def lhb(date: str | None = None, limit: int = 60):
    d = (date or dt.datetime.now().strftime("%Y-%m-%d")).replace("/", "-")
    if len(d) == 8:
        d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
    key = f"lhb_{d}_{limit}"
    url = ("https://datacenter-web.eastmoney.com/api/data/v1/get"
           "?reportName=RPT_DAILYBILLBOARD_DETAILSNEW&columns=ALL"
           f"&pageNumber=1&pageSize={limit}&sortColumns=BILLBOARD_NET_AMT"
           f"&sortTypes=-1&filter=(TRADE_DATE%3D%27{d}%27)")
    raw = _cached(key, lambda: _get(url), ttl=300)
    rows = ((raw.get("result") or {}).get("data")) or []
    out = []
    for r in rows:
        out.append({
            "code": r.get("SECURITY_CODE"), "name": r.get("SECURITY_NAME_ABBR"),
            "close": r.get("CLOSE_PRICE"), "pct": round(r.get("CHANGE_RATE") or 0, 2),
            "net_buy": r.get("BILLBOARD_NET_AMT"),
            "buy": r.get("BILLBOARD_BUY_AMT"), "sell": r.get("BILLBOARD_SELL_AMT"),
            "amount_ratio": round(r.get("DEAL_AMOUNT_RATIO") or 0, 2),
            "reason": r.get("EXPLANATION"), "explain": r.get("EXPLAIN"),
            "d1": r.get("D1_CLOSE_ADJCHRATE"), "d5": r.get("D5_CLOSE_ADJCHRATE"),
            "d10": r.get("D10_CLOSE_ADJCHRATE"),
        })
    return {"date": d, "count": len(out), "rows": out}


# ------------------------------------------------------------ market status
def market_status(now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now()
    hm = now.hour * 60 + now.minute
    if now.weekday() >= 5:
        phase = "weekend"
    elif hm < 9 * 60 + 15:
        phase = "pre_open"
    elif hm < 9 * 60 + 25:
        phase = "call_auction"          # 09:15-09:25, 09:20 后不可撤单
    elif hm < 9 * 60 + 30:
        phase = "auction_done"          # 09:25 开盘价已定
    elif hm < 11 * 60 + 30:
        phase = "morning"
    elif hm < 13 * 60:
        phase = "lunch"
    elif hm < 14 * 60 + 57:
        phase = "afternoon"
    elif hm < 15 * 60:
        phase = "close_auction"
    else:
        phase = "closed"
    tradeable = phase in ("morning", "afternoon")
    return {"now": now.strftime("%Y-%m-%d %H:%M:%S"), "phase": phase,
            "tradeable": tradeable,
            "can_cancel": phase in ("pre_open", "call_auction") and hm < 9 * 60 + 20,
            "next_session": next_session(now)}


def next_session(now: dt.datetime | None = None) -> str:
    d = (now or dt.datetime.now()) + dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def latest_bar_date(code="000001", klt=101) -> str | None:
    try:
        bars = kline(code, klt=klt, lmt=2)
        return bars[-1].t if bars else None
    except RuntimeError:
        return None


# --------------------------------------------------------------- helpers
def ts_now() -> str:
    return (dt.datetime.utcnow() + dt.timedelta(hours=SYS_TZ)).strftime("%Y-%m-%d %H:%M:%S")


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def die(msg, code=2):
    emit({"error": msg})
    sys.exit(code)


if __name__ == "__main__":
    emit({"status": market_status(), "instrument": asdict(instrument("300750"))})
