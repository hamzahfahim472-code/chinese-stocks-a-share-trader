#!/usr/bin/env python3
"""A-share trader workbench: one CLI, one job per subcommand.

Commands
    status                      market phase, session, holidays
    quote    CODE[,CODE...]      snapshot + limits + instrument rules
    scan                        sweep the market for setups -> watchlist.json
    entry    --code             opening-range / level trigger, bar by bar
    exit     --code --entry     stop, target, time stop -> plan
    time     --code --entry --stop --target   Monte Carlo + historical replay
    risk     --plan | inline    PASS / BLOCK against your limits
    budget   --plan             share count, lot rounding, all-in cost
    paper    init|buy|sell|list simulated book with T+1 enforcement
    alerts   --plan             alert levels, once-only, cron instructions
    news     --file watchlist   context pack + the exact tool queries to run
    smart                      龙虎榜 / 游资 / 机构 follow-through
    earnings --code             earnings read: context + tool query template

Every command prints JSON. Nothing here can place a real order.
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import datetime as dt
import json
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cnlib as L
import indicators as I

STATE_DIR = os.environ.get("CN_TRADER_DIR", "trader")


# ------------------------------------------------------------------ helpers
def _dir(path=None):
    d = path or STATE_DIR
    os.makedirs(d, exist_ok=True)
    return d


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2, default=str)
    return path


def _load_plan(args):
    if getattr(args, "plan", None):
        p = _read_json(args.plan)
        if not p:
            L.die(f"plan file not readable: {args.plan}")
        return p
    if not getattr(args, "code", None) or not getattr(args, "entry", None):
        L.die("need --plan FILE, or --code with at least --entry")
    return {"code": args.code, "entry": args.entry, "stop": args.stop,
            "target": args.target, "shares": getattr(args, "shares", None),
            "horizon": getattr(args, "horizon", None) or "t+1"}


# -------------------------------------------------------------------- status
def cmd_status(args):
    st = L.market_status()
    st["latest_daily_bar"] = L.latest_bar_date("000001")
    st["tz"] = "Asia/Shanghai"
    st["note"] = ("A股: 09:15-09:25 集合竞价, 09:30-11:30 / 13:00-15:00 连续竞价, "
                  "14:57-15:00 收盘集合竞价")
    L.emit(st)


# --------------------------------------------------------------------- quote
def cmd_quote(args):
    codes = [c for c in str(args.codes).replace(" ", ",").split(",") if c]
    qs = L.quote(codes)
    out = []
    for c in codes:
        c = L.norm(c)
        q = qs.get(c)
        if not q:
            out.append({"code": c, "error": "no data (delisted, wrong code, or suspended)"})
            continue
        ins = L.instrument(c, q.name)
        down, up = L.price_limits(c, q.prev_close, q.name)
        at_limit = "limit_up" if q.price >= up - 0.005 else (
            "limit_down" if q.price <= down + 0.005 else "normal")
        out.append({
            "code": c, "name": q.name, "price": q.price, "pct": q.pct,
            "open": q.open, "high": q.high, "low": q.low, "prev_close": q.prev_close,
            "amount_yi": round(q.amount / 1e8, 2), "turnover_pct": q.turnover,
            "vol_ratio": q.vol_ratio, "mcap_yi": round(q.mcap / 1e8, 1),
            "limit_down": down, "limit_up": up, "state": at_limit,
            "board": ins.board, "limit_pct": ins.limit_pct, "t0": ins.t0,
            "lot": ins.lot, "rule": ins.note,
        })
    L.emit({"as_of": L.ts_now(), "quotes": out})


# ---------------------------------------------------------------------- scan
SETUP_WEIGHT = {"breakout_20d": 3.0, "first_board": 2.6, "volume_surge": 2.2,
                "pullback_ma20": 2.0, "oversold_bounce": 1.2}


def _scan_one(row, setups):
    code = row["code"]
    try:
        bars = L.kline(code, klt=101, lmt=70)
    except RuntimeError:
        return None
    if len(bars) < 30:
        return None
    hits = []
    for name in setups:
        fn = I.SETUPS.get(name)
        if not fn:
            continue
        try:
            hit = fn(bars)
        except Exception:  # noqa: BLE001 - a bad bar must not kill the scan
            hit = None
        if hit:
            hits.append(hit)
    if not hits:
        return None
    best = max(hits, key=lambda h: SETUP_WEIGHT.get(h["setup"], 0))
    ctx = I.describe_context(bars)
    down, up = L.price_limits(code, row["prev_close"], row["name"])
    score = SETUP_WEIGHT.get(best["setup"], 0) * 10
    if best.get("grade") == "A":
        score += 8
    if 3 <= row["turnover"] <= 18:
        score += 5
    if row["vol_ratio"] >= 1.5:
        score += 4
    if row["amount"] >= 5e8:
        score += 4
    if row["price"] >= up * 0.99:
        score -= 12          # already sealed, not fillable
    if code.startswith(("300", "688")) and row["limit_pct"] == 20:
        score += 1
    rsi6 = (ctx or {}).get("rsi6")
    if rsi6 and rsi6 > 88:
        score -= 4          # 短线过热, 追高回撤风险
    return {
        "code": code, "name": row["name"], "price": row["price"],
        "pct": row["pct"], "amount_yi": round(row["amount"] / 1e8, 2),
        "turnover_pct": row["turnover"], "vol_ratio": row["vol_ratio"],
        "mcap_yi": round(row["mcap"] / 1e8, 1), "industry": row["industry"],
        "board": row["board"], "t0": row["t0"], "limit_up": up,
        "trigger_level": best["level"],
        "distance_to_trigger_pct": (round((best["level"] / row["price"] - 1) * 100, 2)
                                    if best["level"] and row["price"] else None),
        "setups": hits, "best_setup": best["setup"], "grade": best.get("grade"),
        "context": ctx, "score": round(score, 1),
    }


def cmd_scan(args):
    setups = [s.strip() for s in (args.setups or "breakout_20d,pullback_ma20,"
                                  "volume_surge,oversold_bounce").split(",") if s.strip()]
    unknown = [s for s in setups if s not in I.SETUPS and s != "first_board"]
    if unknown:
        L.die(f"unknown setup(s) {unknown}; choose from {list(I.SETUPS)} or first_board")
    uni = L.universe(pages=args.pages, page_size=100, include_bse=args.include_bse)
    pre = []
    for r in uni:
        if not r["price"] or r["volume"] <= 0:
            continue
        if r["amount"] < args.min_amount:
            continue
        if "ST" in r["name"].upper() or "退" in r["name"]:
            continue
        if r["pct"] <= -9.5 or r["pct"] >= r["limit_pct"] - 0.3:
            continue
        pre.append(r)
    pre.sort(key=lambda r: r["amount"], reverse=True)
    cands = pre[:args.candidates]

    zt = {}
    if args.include_zt:
        try:
            for z in L.zt_pool()["rows"]:
                zt[z["code"]] = z
        except Exception:  # noqa: BLE001
            pass

    hits = []
    with futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_scan_one, r, setups): r for r in cands}
        for f in futures.as_completed(futs):
            try:
                h = f.result()
            except Exception:  # noqa: BLE001
                h = None
            if h:
                hits.append(h)

    for code, z in zt.items():
        if z.get("streak") != 1 or (z.get("breaks") or 0) > 1:
            continue
        if any(h["code"] == code for h in hits):
            continue
        if z["amount"] < args.min_amount:
            continue
        row = next((r for r in uni if r["code"] == code), None)
        if not row:
            continue
        hits.append({
            "code": code, "name": z["name"], "price": z["price"], "pct": z["pct"],
            "amount_yi": round(z["amount"] / 1e8, 2), "turnover_pct": z["turnover"],
            "vol_ratio": row["vol_ratio"], "mcap_yi": row["float_mcap"] / 1e8,
            "industry": z["industry"], "board": row["board"], "t0": row["t0"],
            "limit_up": z["price"], "trigger_level": None,
            "distance_to_trigger_pct": None,
            "setups": [{"setup": "first_board", "grade": "B", "level": z["price"],
                        "detail": f"首板 {z['first_seal']}, 封单 {z['seal_fund'] / 1e8:.2f}亿"}],
            "best_setup": "first_board", "grade": "B",
            "context": {"last_close": z["price"]}, "score": 26.0,
            "note": "已封板, 只能次日参与",
        })

    hits.sort(key=lambda h: h["score"], reverse=True)
    out = {
        "generated_at": L.ts_now(), "market": L.market_status(),
        "universe_size": len(uni), "prefiltered": len(pre),
        "scanned": len(cands), "hits": len(hits),
        "params": {"min_amount": args.min_amount, "setups": setups,
                   "candidates": args.candidates},
        "watchlist": hits[:args.top],
    }
    path = _write_json(os.path.join(_dir(args.dir), "watchlist.json"), out)
    out["written_to"] = path
    L.emit(out)


# --------------------------------------------------------------------- entry
def _today_5m(code):
    bars = L.kline(code, klt=5, lmt=100)
    if not bars:
        return [], None
    day = bars[-1].t[:10]
    return [b for b in bars if b.t[:10] == day], day


def _opening_range(bars, minutes=30):
    """First `minutes` of the session (09:30-10:00 for 30)."""
    end = dt.datetime.strptime(bars[0].t[:10] + " 09:30", "%Y-%m-%d %H:%M") + \
        dt.timedelta(minutes=minutes)
    rng = [b for b in bars if dt.datetime.strptime(b.t, "%Y-%m-%d %H:%M") <= end]
    if not rng:
        return None
    return {"high": max(b.h for b in rng), "low": min(b.l for b in rng),
            "bars": len(rng), "volume": sum(b.v for b in rng),
            "end": rng[-1].t}


def cmd_entry(args):
    code = L.norm(args.code)
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    bars, day = _today_5m(code)
    st = L.market_status()
    base = {
        "code": code, "name": q.name, "price": q.price, "pct": q.pct,
        "as_of": L.ts_now(), "phase": st["phase"],
        "t0_instrument": L.instrument(code, q.name).t0,
    }
    if len(bars) < 2:
        base.update({"status": "no_session_data",
                     "why": "今天还没有 5 分钟K线（未开盘、休市或停牌）",
                     "next_step": "开盘后再跑一次; 现在只能给计划价位, 不能给触发"})
        if args.level:
            base["planned_trigger"] = args.level
        return L.emit(base)

    orm = _opening_range(bars, args.or_min)
    if not orm:
        L.die("opening range not available yet")
    trigger = args.level or orm["high"]
    vol_ma = statistics.mean([b.v for b in bars[:-1]]) if len(bars) > 1 else 0
    state, detail, trig_bar = "waiting", "", None
    for b in bars:
        if dt.datetime.strptime(b.t, "%Y-%m-%d %H:%M") <= \
                dt.datetime.strptime(day + " 09:30", "%Y-%m-%d %H:%M") + \
                dt.timedelta(minutes=args.or_min):
            continue
        if b.c > trigger:
            vol_ok = (b.v >= vol_ma * args.vol_mult) if args.vol_mult else True
            if vol_ok:
                state, trig_bar = "triggered", b
                detail = f"{b.t} 收 {b.c:.2f} > {trigger:.2f}, 量 {b.v / vol_ma:.1f}x"
            else:
                state = "broken_no_volume"
                detail = (f"{b.t} 收 {b.c:.2f} > {trigger:.2f} 但量仅 {b.v / vol_ma:.1f}x"
                          f" < {args.vol_mult}x")
            break
    if state == "waiting":
        last = bars[-1]
        detail = f"最后一根 {last.t} 收 {last.c:.2f}, 距触发 {trigger - last.c:+.2f}"

    down, up = L.price_limits(code, q.prev_close, q.name)
    gap = (round((trigger / up - 1) * 100, 2) if up else None)
    out = dict(base)
    out.update({
        "status": state, "detail": detail,
        "opening_range": {"minutes": args.or_min, "high": round(orm["high"], 2),
                          "low": round(orm["low"], 2),
                          "mid": round((orm["high"] + orm["low"]) / 2, 2),
                          "volume": orm["volume"]},
        "trigger": round(trigger, 2),
        "trigger_vs_limit_up_pct": gap,
        "trigger_bar": ({"t": trig_bar.t, "close": trig_bar.c, "volume": trig_bar.v}
                        if trig_bar else None),
        "bars_seen": len(bars), "last_bar": bars[-1].t,
        "holding_rule": ("T+0 品种: 当日可平" if out["t0_instrument"]
                         else "股票 T+1: 今天买入最早明天卖, 当日冲高不能兑现"),
        "warnings": [],
    })
    if up and trigger >= up * 0.995:
        out["warnings"].append("触发价贴在涨停价, 实际很难成交")
    if q.amount < 3e7:
        out["warnings"].append("成交额过低, 滑点风险大")
    L.emit(out)


# ---------------------------------------------------------------------- exit
def _stop_from(args, code, entry, q, bars_d):
    mode = args.stop_mode
    atr = I.atr(bars_d, 14) if bars_d else None
    if mode == "price":
        if not args.stop:
            L.die("--stop-mode price needs --stop")
        return float(args.stop), "给定价位"
    if mode == "pct":
        p = args.stop_pct or 3.0
        return round(entry * (1 - p / 100), 2), f"入场价 -{p}%"
    if mode == "atr":
        if not atr:
            L.die("ATR unavailable")
        m = args.atr_mult or 1.5
        return round(entry - atr * m, 2), f"入场价 - {m}×ATR14({atr})"
    if mode == "range":
        b5, _ = _today_5m(code)
        orm = _opening_range(b5, args.or_min) if b5 else None
        if orm:
            return round(orm["low"], 2), f"开盘{args.or_min}分钟区间低点"
        if bars_d:
            return round(min(b.l for b in bars_d[-3:]), 2), "近3日最低 (无今日区间)"
    # default: OR midpoint
    b5, _ = _today_5m(code)
    orm = _opening_range(b5, args.or_min) if b5 else None
    if orm:
        return round((orm["high"] + orm["low"]) / 2, 2), f"开盘{args.or_min}分钟区间中点"
    if atr:
        return round(entry - atr, 2), "ATR14 (无今日区间, 回退)"
    L.die("cannot derive a stop: no intraday range and no ATR")


def cmd_exit(args):
    code = L.norm(args.code)
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    ins = L.instrument(code, q.name)
    entry = float(args.entry) if args.entry else q.price
    if entry >= q.price * 1.02 and not args.allow_chase:
        L.die(f"entry {entry} is >2% above last {q.price}; pass --allow-chase if intended")
    try:
        bars_d = L.kline(code, klt=101, lmt=80)
    except RuntimeError:
        bars_d = []
    stop, stop_why = _stop_from(args, code, entry, q, bars_d)
    stop = float(L._q2(stop))
    if stop >= entry:
        L.die(f"stop {stop} is at or above entry {entry}; a stop must be below")
    risk_ps = round(entry - stop, 3)
    r_mult = args.r or 2.0
    target = float(L._q2(entry + risk_ps * r_mult))
    down, up = L.price_limits(code, q.prev_close, q.name)
    if down < stop < up and target > up:
        target = up
        capped = True
    else:
        capped = False
    hold_days = args.max_hold_days
    if hold_days is None:
        hold_days = 0 if ins.t0 else 1
    plan = {
        "code": code, "name": q.name, "created_at": L.ts_now(),
        "entry": round(entry, 2), "stop": stop, "target": round(target, 2),
        "stop_basis": stop_why,
        "risk_per_share": risk_ps, "risk_pct": round(risk_ps / entry * 100, 2),
        "reward_per_share": round(target - entry, 2),
        "reward_pct": round((target / entry - 1) * 100, 2),
        "rr": round((target - entry) / risk_ps, 2) if risk_ps else None,
        "target_capped_by_limit": capped,
        "limit_down": down, "limit_up": up,
        "instrument": {"board": ins.board, "limit_pct": ins.limit_pct,
                       "t0": ins.t0, "lot": ins.lot},
        "holding": {
            "kind": "T+0" if ins.t0 else "T+1",
            "min_hold_sessions": hold_days,
            "time_stop": ("当日 14:50 前必须处理" if ins.t0 else
                          f"最迟第 {hold_days + 1} 个交易日 10:00 前处理"),
            "note": ins.note,
        },
        "invalidation": [
            f"跌破 {stop} 收盘确认即走" ,
            "开盘跳空低于止损 → 开盘价即止损, 不补仓摊薄",
            "封板打开且 5 分钟量能放大 2x → 减半",
        ],
    }
    if ins.t0:
        plan["invalidation"].insert(0, "可转债 ±20% 触发 30 分钟临停, 停牌期间无法平仓")
    if args.out:
        plan["written_to"] = _write_json(args.out, plan)
    L.emit(plan)


# ---------------------------------------------------------------------- time
def _ret_pool(code, days):
    bars = L.kline(code, klt=5, lmt=days * 48 + 2)
    pool = []
    for i in range(1, len(bars)):
        prev = bars[i - 1].c
        if not prev:
            continue
        pool.append((bars[i].c / prev - 1, bars[i].h / prev - 1, bars[i].l / prev - 1))
    return pool, bars


def cmd_time(args):
    code = L.norm(args.code)
    entry, stop, target = float(args.entry), float(args.stop), float(args.target)
    if not stop < entry < target:
        L.die("need stop < entry < target")
    q = L.quote([code]).get(code)
    ins = L.instrument(code, q.name if q else "")
    pool, bars = _ret_pool(code, args.days)
    if len(pool) < 100:
        L.die("not enough 5-minute history to resample")

    st = L.market_status()
    remaining = 48
    if bars and bars[-1].t[:10] == dt.date.today().isoformat() and st["phase"] in (
            "morning", "lunch", "afternoon"):
        used = len([b for b in bars if b.t[:10] == bars[-1].t[:10]])
        remaining = max(1, 48 - used)
    if not ins.t0:
        # T+1: a stock bought today cannot be sold today, so the honest window
        # starts at the next session's open.
        remaining = args.horizon_bars or 48

    rng = random.Random(args.seed)
    risk = entry - stop
    r_mult = (target - entry) / risk
    p_t = p_s = p_mid = 0
    r_vals, close_rets = [], []
    for _ in range(args.sims):
        px = entry
        hit = None
        for _b in range(remaining):
            rc, rh, rl = pool[rng.randrange(len(pool))]
            hi, lo = px * (1 + rh), px * (1 + rl)
            if lo <= stop:                      # conservative: stop first on ties
                hit = "stop"
                break
            if hi >= target:
                hit = "target"
                break
            px *= (1 + rc)
        if hit == "target":
            p_t += 1
            r_vals.append(r_mult)
        elif hit == "stop":
            p_s += 1
            r_vals.append(-1.0)
        else:
            p_mid += 1
            r_vals.append((px - entry) / risk)
        close_rets.append(px / entry - 1)

    n = args.sims
    hist = _historical_replay(bars, entry, stop, target, args.or_min)
    out = {
        "code": code, "name": q.name if q else "", "as_of": L.ts_now(),
        "method": "block bootstrap of 5-min bars (close/high/low vs prior close), "
                  "stop checked before target within a bar (conservative)",
        "inputs": {"entry": entry, "stop": stop, "target": target,
                   "r_multiple": round(r_mult, 2),
                   "sims": n, "bars_per_path": remaining,
                   "history_days": args.days,
                   "pool_size": len(pool),
                   "holding": "T+0 same session" if ins.t0 else "T+1 next session window"},
        "odds": {
            "target_first_pct": round(p_t / n * 100, 1),
            "stop_first_pct": round(p_s / n * 100, 1),
            "neither_pct": round(p_mid / n * 100, 1),
            "expected_R": round(statistics.mean(r_vals), 2),
            "median_R": round(statistics.median(r_vals), 2),
            "p5_R": round(sorted(r_vals)[int(n * 0.05)], 2),
            "p95_R": round(sorted(r_vals)[int(n * 0.95)], 2),
            "median_close_return_pct": round(statistics.median(close_rets) * 100, 2),
        },
        "historical_same_rule": hist,
        "caveats": [
            "这是回放, 不是预测; 分布来自该股自己的近期 5 分钟K线",
            "未计滑点、涨跌停封单、临停; 涨停/跌停附近实际成交更差",
            f"样本 {len(pool)} 根 5 分钟K线 ≈ {args.days} 个交易日",
        ],
    }
    if not ins.t0:
        out["caveats"].append("股票 T+1: 当日无法平仓, 已按下一交易日窗口模拟")
    L.emit(out)


def _historical_replay(bars, entry_frac, stop_frac, target_frac, or_min=30):
    """Same rule, every past session: first 5-min close above the 30-min OR high,
    then does it reach +R before -1R before the close?"""
    if not bars:
        return {"sessions": 0}
    days = {}
    for b in bars:
        days.setdefault(b.t[:10], []).append(b)
    R = (target_frac - entry_frac)
    wins = losses = flats = 0
    rets = []
    for day, bs in sorted(days.items()):
        if len(bs) < 8:
            continue
        orm = _opening_range(bs, or_min)
        if not orm:
            continue
        trig = None
        for b in bs:
            if dt.datetime.strptime(b.t, "%Y-%m-%d %H:%M") <= \
                    dt.datetime.strptime(day + " 09:30", "%Y-%m-%d %H:%M") + \
                    dt.timedelta(minutes=or_min):
                continue
            if b.c > orm["high"]:
                trig = b
                break
        if not trig:
            continue
        e = trig.c
        # express the user's stop/target as percentages of the actual entry
        stop = e - (entry_frac - stop_frac)
        target = e + R
        res, px = "flat", e
        for b in bs[bs.index(trig) + 1:]:
            if b.l <= stop:
                res = "stop"
                break
            if b.h >= target:
                res = "target"
                break
            px = b.c
        rets.append(px / e - 1)
        wins += res == "target"
        losses += res == "stop"
        flats += res == "flat"
    total = wins + losses + flats
    return {
        "rule": f"首次 5 分钟收盘突破开盘{or_min}分钟高点, 之后先到 +R 还是 -1R",
        "sessions": total,
        "target_first": wins, "stop_first": losses, "neither": flats,
        "hit_rate_pct": round(wins / total * 100, 1) if total else None,
        "avg_close_return_pct": round(statistics.mean(rets) * 100, 2) if rets else None,
        "wins": wins, "losses": losses, "flats": flats,
        "note": "样本为最近 60 个交易日内同一规则触发过的次数, 样本少时不要当概率",
    }


# ---------------------------------------------------------------------- risk
def cmd_risk(args):
    p = _load_plan(args)
    code = L.norm(p["code"])
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    ins = L.instrument(code, q.name)
    down_px, up_px = L.price_limits(code, q.prev_close, q.name)
    entry = float(p["entry"])
    stop = float(p.get("stop") or 0)
    target = float(p.get("target") or 0)
    ref = max(entry, q.price)
    checks, blocked = [], False

    def add(name, ok, detail, hard=True):
        nonlocal blocked
        checks.append({"check": name, "ok": ok, "detail": detail,
                       "severity": "block" if (not ok and hard) else
                                   ("warn" if not ok else "info")})
        if not ok and hard:
            blocked = True

    add("stop_present", stop > 0, "计划必须带止损" if stop else "没有止损")
    if stop:
        add("stop_below_entry", stop < entry, f"止损 {stop} vs 入场 {entry}")
    risk_ps = max(ref - stop, 0) if stop else 0
    shares = int(args.shares or p.get("shares") or 0)
    if args.equity and risk_ps:
        max_loss = (args.max_loss if args.max_loss else
                    args.equity * args.max_loss_pct / 100)
        if shares:
            loss = risk_ps * shares
            add("max_loss_per_trade", loss <= max_loss,
                f"止损处亏损 {loss:.0f} vs 上限 {max_loss:.0f} ({shares}股)")
        else:
            add("max_loss_per_trade", False,
                "未给股数, 无法验证单笔风险 → 先跑 budget 拿股数", hard=False)
    if stop and target:
        rr = (target - entry) / (entry - stop) if entry > stop else 0
        add("reward_risk", rr >= args.min_rr, f"R:R {rr:.2f} vs 最低 {args.min_rr}")
        add("target_above_limit", target <= up_px + 0.005,
            f"目标 {target} vs 涨停 {up_px}")
    add("not_limit_up_now", q.price < up_px - 0.005,
        f"现价 {q.price} / 涨停 {up_px} (涨停价买不到)" if q.price >= up_px - 0.005
        else "未涨停, 可下单", hard=False)
    add("tradable", q.volume > 0,
        "成交量为 0, 可能停牌" if q.volume <= 0 else f"今日成交 {q.volume:,.0f} 手")
    add("liquidity", q.amount >= args.min_amount,
        f"成交额 {q.amount / 1e8:.2f}亿 vs 最低 {args.min_amount / 1e8:.1f}亿", hard=False)
    if "ST" in q.name.upper():
        add("st_name", False, "ST/*ST: ±5% 且退市风险, 只允许观察", hard=False)
    if not ins.t0 and (p.get("exit_same_day") or (p.get("horizon") == "intraday")):
        add("t_plus_1", False, "股票 T+1, 不能当日买卖同一只股票")

    state = _read_json(os.path.join(_dir(args.dir), "paper.json"), {})
    today = dt.date.today().isoformat()
    todays = [t for t in state.get("trades", []) if str(t.get("ts", "")).startswith(today)]
    add("trades_per_day", len(todays) < args.max_trades,
        f"今日已成交 {len(todays)} 笔 vs 上限 {args.max_trades}")
    if args.equity:
        dloss = sum(t.get("realized", 0) for t in todays)
        cap = -args.equity * args.daily_loss_limit_pct / 100
        add("daily_loss_limit", dloss > cap,
            f"今日已实现 {dloss:.0f} vs 日限 {cap:.0f}")

    L.emit({"code": code, "name": q.name, "verdict": "BLOCK" if blocked else "PASS",
            "entry": entry, "stop": stop, "target": target,
            "risk_per_share": round(risk_ps, 3), "shares_checked": shares or None,
            "checks": checks,
            "blocked_by": [c["check"] for c in checks if c["severity"] == "block"],
            "warnings": [c["check"] for c in checks if c["severity"] == "warn"]})


# -------------------------------------------------------------------- budget
def cmd_budget(args):
    p = _load_plan(args)
    code = L.norm(p["code"])
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    ins = L.instrument(code, q.name)
    entry = float(p["entry"])
    stop = float(p.get("stop") or 0)
    if stop >= entry:
        L.die("need a stop below entry to size the position")
    equity = args.equity or 100000.0
    cash = args.cash if args.cash is not None else equity
    max_loss = args.max_loss if args.max_loss else equity * args.max_loss_pct / 100
    risk_ps = entry - stop
    by_risk = max_loss / risk_ps
    by_pos = equity * args.position_cap_pct / 100 / entry
    by_cash = cash * (1 - args.buffer_pct / 100) / entry
    raw = min(by_risk, by_pos, by_cash)
    shares = L.round_lot(code, raw, q.name)
    binding = min([("max_loss", by_risk), ("position_cap", by_pos),
                   ("cash", by_cash)], key=lambda t: t[1])[0]
    if shares <= 0:
        lot_cost = ins.lot * entry
        return L.emit({
            "code": code, "name": q.name, "ok": False,
            "reason": "not_sizable",
            "detail": (f"最小 {ins.lot} 股 = {lot_cost:,.0f} 元, 但 "
                       f"{binding} 只给到 {raw:,.0f} 股的空间"),
            "min_notional": round(lot_cost, 2),
            "caps": {"by_max_loss": round(by_risk, 1), "by_position_cap": round(by_pos, 1),
                     "by_cash": round(by_cash, 1), "decided_by": binding},
            "options": [
                f"把 position_cap_pct 提到 {min(100, lot_cost / equity * 100 + 5):.0f}% 以上",
                f"账户至少 {lot_cost / (args.position_cap_pct / 100):,.0f} 元才能按现规则买一手",
                "换价格更低的标的, 或改买对应的 ETF",
            ],
        })
    cost = entry * shares
    buy_fee = L.fees(code, entry, shares, "buy")
    stop_fee = L.fees(code, stop, shares, "sell")
    tgt = float(p.get("target") or 0)
    out = {
        "code": code, "name": q.name, "as_of": L.ts_now(),
        "entry": entry, "stop": stop, "target": tgt or None,
        "shares": shares, "lots": shares // ins.lot,
        "notional": round(cost, 2),
        "fees": {"buy": buy_fee, "sell_at_stop": stop_fee},
        "loss_at_stop": round(risk_ps * shares + buy_fee["total"] + stop_fee["total"], 2),
        "loss_pct_of_equity": round((risk_ps * shares) / equity * 100, 2),
        "profit_at_target": (round((tgt - entry) * shares - buy_fee["total"] -
                                   L.fees(code, tgt, shares, "sell")["total"], 2)
                             if tgt else None),
        "caps": {"max_loss": round(max_loss, 2),
                 "position_cap_pct": args.position_cap_pct,
                 "cash_used_pct": round(cost / equity * 100, 1)},
        "decided_by": binding,
        "cash_after": round(cash - cost - buy_fee["total"], 2),
        "order": {"code": code, "side": "buy", "shares": shares,
                  "limit_price": round(entry * 1.002, 2),
                  "stop": stop, "target": tgt or None,
                  "tif": "day"},
        "note": ("ETF/可转债 T+0 可当日平" if ins.t0 else "股票 T+1: 明日起才能卖"),
    }
    if args.out:
        out["written_to"] = _write_json(args.out, out)
    L.emit(out)


# --------------------------------------------------------------------- paper
def _paper(args, init_cash=100000.0):
    path = os.path.join(_dir(args.dir), "paper.json")
    st = _read_json(path, None)
    if not st:
        st = {"cash": init_cash, "start_cash": init_cash, "positions": {},
              "trades": [], "created_at": L.ts_now()}
    return path, st


def _mark(st):
    eq = st["cash"]
    for code, pos in st.get("positions", {}).items():
        q = L.quote([code]).get(L.norm(code))
        px = q.price if q else pos["avg_cost"]
        eq += px * pos["shares"]
        pos["last"] = px
        pos["unrealized"] = round((px - pos["avg_cost"]) * pos["shares"], 2)
    st["equity"] = round(eq, 2)
    st["return_pct"] = round((eq / st["start_cash"] - 1) * 100, 2)
    return st


def cmd_paper(args):
    path, st = _paper(args, args.cash or 100000.0)
    if args.action == "init":
        if not args.force and os.path.exists(path):
            L.die("paper.json exists; pass --force to reset")
        st = {"cash": args.cash or 100000.0, "start_cash": args.cash or 100000.0,
              "positions": {}, "trades": [], "created_at": L.ts_now()}
        _write_json(path, st)
        return L.emit({"ok": True, "cash": st["cash"], "path": path})

    code = L.norm(args.code) if args.code else None
    q = L.quote([code]).get(code) if code else None
    if code and not q:
        L.die(f"no quote for {code}")
    today = dt.date.today().isoformat()

    if args.action == "buy":
        px = args.price or (q.price if q else None)
        if not px:
            L.die("need --price")
        shares = int(args.shares or 0) or L.round_lot(code, st["cash"] * 0.95 / px, q.name)
        if shares <= 0:
            L.die("share count rounds to zero")
        fee = L.fees(code, px, shares, "buy")["total"]
        cost = px * shares + fee
        if cost > st["cash"]:
            L.die(f"insufficient cash: need {cost:.2f}, have {st['cash']:.2f}")
        pos = st["positions"].setdefault(code, {"shares": 0, "avg_cost": 0.0,
                                                "opened_on": today, "stop": args.stop})
        total = pos["shares"] + shares
        pos["avg_cost"] = round((pos["avg_cost"] * pos["shares"] + px * shares) / total, 3)
        pos["shares"] = total
        pos["opened_on"] = today if pos["shares"] == shares else pos["opened_on"]
        if args.stop:
            pos["stop"] = args.stop
        if args.target:
            pos["target"] = args.target
        st["cash"] = round(st["cash"] - cost, 2)
        st["trades"].append({"ts": L.ts_now(), "side": "buy", "code": code,
                             "name": q.name, "price": px, "shares": shares,
                             "fee": fee, "realized": 0})
        _write_json(path, _mark(st))
        return L.emit({"ok": True, "bought": {"code": code, "shares": shares,
                                              "price": px, "fee": fee},
                       "cash": st["cash"], "equity": st["equity"],
                       "t_plus_1": not L.instrument(code, q.name).t0})

    if args.action == "sell":
        pos = st["positions"].get(code)
        if not pos or pos["shares"] <= 0:
            L.die(f"no position in {code}")
        ins = L.instrument(code, q.name)
        if not ins.t0 and pos.get("opened_on") == today:
            L.die("T+1: 今天买入的股票今天不能卖 (可用股数 0)")
        px = args.price or q.price
        shares = int(args.shares or pos["shares"])
        if shares > pos["shares"]:
            shares = pos["shares"]
        fee = L.fees(code, px, shares, "sell")["total"]
        proceeds = px * shares - fee
        realized = round((px - pos["avg_cost"]) * shares - fee, 2)
        st["cash"] = round(st["cash"] + proceeds, 2)
        pos["shares"] -= shares
        if pos["shares"] == 0:
            del st["positions"][code]
        st["trades"].append({"ts": L.ts_now(), "side": "sell", "code": code,
                             "name": q.name, "price": px, "shares": shares,
                             "fee": fee, "realized": realized})
        _write_json(path, _mark(st))
        return L.emit({"ok": True, "sold": {"code": code, "shares": shares,
                                            "price": px, "fee": fee},
                       "realized": realized, "cash": st["cash"],
                       "equity": st["equity"]})

    st = _mark(st)
    wins = [t for t in st["trades"] if t["side"] == "sell" and t.get("realized", 0) > 0]
    losses = [t for t in st["trades"] if t["side"] == "sell" and t.get("realized", 0) < 0]
    st["stats"] = {"round_trips": len(wins) + len(losses), "wins": len(wins),
                   "losses": len(losses),
                   "hit_rate_pct": (round(len(wins) / (len(wins) + len(losses)) * 100, 1)
                                    if (wins or losses) else None),
                   "realized_total": round(sum(t.get("realized", 0)
                                               for t in st["trades"]), 2)}
    st["path"] = path
    L.emit(st)


# -------------------------------------------------------------------- alerts
def cmd_alerts(args):
    p = _load_plan(args)
    code = L.norm(p["code"])
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    ins = L.instrument(code, q.name)
    entry, stop, target = float(p["entry"]), float(p.get("stop") or 0), float(p.get("target") or 0)
    alerts = []
    if stop:
        alerts.append({"id": f"{code}-stop", "when": "price <= stop",
                       "value": stop, "why": "止损", "action": "卖出全部",
                       "fired": False})
    if target:
        alerts.append({"id": f"{code}-target", "when": "price >= target",
                       "value": target, "why": "目标位", "action": "卖出一半, 余下移动止损",
                       "fired": False})
    flat_by = args.flat_by or ("14:50" if ins.t0 else "14:50")
    alerts.append({"id": f"{code}-flatby", "when": f"time == {flat_by}",
                   "value": flat_by,
                   "why": ("T+0 当日必须平" if ins.t0 else "T+1: 明日同样的时间窗口处理"),
                   "action": "检查持仓, 不追高不加仓", "fired": False})
    if entry:
        alerts.append({"id": f"{code}-entry", "when": "price >= entry",
                       "value": entry, "why": "计划入场价", "action": "只在这时买, 不追",
                       "fired": False})
    doc = {"code": code, "name": q.name, "created_at": L.ts_now(),
           "price_now": q.price, "alerts": alerts,
           "state_file": os.path.join(_dir(args.dir), "alerts.json"),
           "how_to_run": [
               "本机没有常驻进程: 用 doubao-cron-scheduler 建一个每 5 分钟的任务, 运行",
               "python3 scripts/cn_trader.py alerts --plan trader/plan.json --check",
               "只在新触发时输出 (fired 标记写回 alerts.json), 避免重复打扰",
               "A股 11:30-13:00 午休, 该时段可跳过检查",
           ]}
    path = _write_json(os.path.join(_dir(args.dir), "alerts.json"), doc)
    if args.check:
        fired = []
        for a in doc["alerts"]:
            if a["fired"]:
                continue
            hit = False
            if a["when"].startswith("price <="):
                hit = q.price <= a["value"]
            elif a["when"].startswith("price >="):
                hit = q.price >= a["value"]
            elif a["when"].startswith("time =="):
                now = dt.datetime.now().strftime("%H:%M")
                hit = now >= a["value"] and a["value"] >= "14:45"
            if hit:
                a["fired"] = True
                a["fired_at"] = L.ts_now()
                a["price"] = q.price
                fired.append(a)
        _write_json(path, doc)
        return L.emit({"as_of": L.ts_now(), "price": q.price, "new_alerts": fired,
                       "checked": len(doc["alerts"])})
    doc["written_to"] = path
    L.emit(doc)


# ---------------------------------------------------------------------- news
def cmd_news(args):
    src = args.file or os.path.join(_dir(args.dir), "watchlist.json")
    wl = _read_json(src, {})
    rows = wl.get("watchlist", [])
    if args.codes:
        codes = [c for c in args.codes.replace(" ", ",").split(",") if c]
        rows = [{"code": c} for c in codes]
    if not rows:
        L.die(f"empty watchlist: {src}")
    codes = [L.norm(r["code"]) for r in rows][:args.limit]
    qs = L.quote(codes)
    zt = {}
    try:
        for z in L.zt_pool()["rows"]:
            zt[z["code"]] = z
    except Exception:  # noqa: BLE001
        pass
    lhb = {}
    try:
        for r in L.lhb(limit=200)["rows"]:
            lhb[r["code"]] = r
    except Exception:  # noqa: BLE001
        pass
    items = []
    for c in codes:
        q = qs.get(c)
        if not q:
            items.append({"code": c, "status": "no_data"})
            continue
        ins = L.instrument(c, q.name)
        down, up = L.price_limits(c, q.prev_close, q.name)
        state = ("涨停" if q.price >= up - 0.005 else
                 "跌停" if q.price <= down + 0.005 else "正常")
        z = zt.get(c)
        l = lhb.get(c)
        items.append({
            "code": c, "name": q.name, "price": q.price, "pct": q.pct,
            "state": state, "amount_yi": round(q.amount / 1e8, 2),
            "limit_up": up, "limit_down": down,
            "limit_up_pool": ({"streak": z["streak"], "first_seal": z["first_seal"],
                               "breaks": z["breaks"]} if z else None),
            "dragon_tiger": ({"net_buy_yi": round((l["net_buy"] or 0) / 1e8, 2),
                              "reason": l["reason"], "explain": l["explain"]}
                             if l else None),
            "t0": ins.t0, "board": ins.board,
        })
    L.emit({
        "as_of": L.ts_now(), "phase": L.market_status()["phase"],
        "items": items,
        "agent_tasks": [
            "对每只票用 seed_finance_search 查最近 3 天公告/新闻, 只保留能解释异动的",
            "关键类别: 业绩预告/快报, 重大合同/中标, 股东增减持, 定增/可转债, 监管问询, 停复牌",
            "有 seed_finance_lookup 可查行情与财务, 但不要用它编新闻",
            "输出格式: 每条 [时间|代码|标题|类别|影响 ±2..0], 只列新的, 老的标注'已消化'",
            "若无新消息而股价异动, 明确写'无公开消息, 属资金行为', 不要硬编原因",
        ],
        "note": "脚本只给价格/封板/龙虎榜上下文; 消息面必须由工具检索, 不许臆测",
    })


# --------------------------------------------------------------------- smart
def cmd_smart(args):
    out = {"as_of": L.ts_now(), "date": args.date}
    try:
        lh = None
        if args.date:
            lh = L.lhb(date=args.date, limit=args.top * 4)
        else:
            d = dt.date.today()
            for back in range(0, 8):
                cand = (d - dt.timedelta(days=back)).isoformat()
                try:
                    probe = L.lhb(date=cand, limit=args.top * 4)
                except Exception:  # noqa: BLE001
                    continue
                if probe["rows"]:
                    lh = probe
                    break
            lh = lh or {"rows": [], "date": d.isoformat()}
        out["date"] = lh["date"]
        rows = [r for r in lh["rows"] if (r["net_buy"] or 0) >= args.min_net]
        out["dragon_tiger"] = rows[:args.top]
        out["dragon_tiger_date"] = lh["date"]
        if rows:
            strong = [r for r in rows if (r["d1"] or 0) > 0]
            out["follow_through"] = {
                "sample": len(rows),
                "d1_positive_pct": round(len(strong) / len(rows) * 100, 1),
                "d1_avg_pct": round(statistics.mean([r["d1"] for r in rows
                                                     if r["d1"] is not None] or [0]), 2),
                "note": "D1/D5 是该股上榜后次日/5日涨跌, 来自东财回填字段",
            }
    except Exception as exc:  # noqa: BLE001
        out["dragon_tiger_error"] = str(exc)
    try:
        zt = L.zt_pool(date=(args.date or "").replace("-", "") or None)
        hi = sorted([z for z in zt["rows"] if (z["streak"] or 0) >= 2],
                    key=lambda z: z["streak"], reverse=True)
        out["streak_leaders"] = hi[:12]
        out["limit_up_count"] = zt["count"]
        out["boards"] = {}
        for z in zt["rows"]:
            k = z["streak"] or 0
            out["boards"][f"{k}板"] = out["boards"].get(f"{k}板", 0) + 1
    except Exception as exc:  # noqa: BLE001
        out["zt_error"] = str(exc)
    out["read"] = [
        "龙虎榜净买 + 机构专用席位 = 有基本面资金; 纯游资席位 = 情绪盘, 隔日兑现快",
        "连板高度是情绪温度计: 高度下降 + 炸板率上升 = 退潮",
        "北向资金自 2024-08 起不再实时披露, 不要引用实时北向净流入",
    ]
    L.emit(out)


# ------------------------------------------------------------------ earnings
def cmd_earnings(args):
    code = L.norm(args.code)
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    bars = L.kline(code, klt=101, lmt=60)
    ctx = I.describe_context(bars) if bars else {}
    L.emit({
        "code": code, "name": q.name, "as_of": L.ts_now(),
        "price": q.price, "pct": q.pct, "mcap_yi": round(q.mcap / 1e8, 1),
        "technical_context": ctx,
        "agent_tasks": [
            f"seed_finance_lookup: '{q.name} {code} 营业收入 净利润 同比 最近4个季度'",
            f"seed_finance_lookup: '{q.name} 毛利率 净利率 ROE 资产负债率 经营现金流'",
            f"seed_finance_search: '{q.name} 业绩预告 业绩快报 {dt.date.today().year}'",
            "若当日/次日为财报披露日, 明确写出 '事件驱动, 隔夜跳空风险'",
        ],
        "template": {
            "report_period": "2026Q3",
            "revenue_yoy": None, "net_profit_yoy": None, "gross_margin": None,
            "net_margin": None, "roe": None, "ocf_to_profit": None,
            "beat_or_miss": "beat | in-line | miss (对照预告区间与市场预期)",
            "surprise_vs_move": "业绩超预期但股价跌 = 已提前反映, 不要追",
        },
        "note": "财务数字必须来自工具查询并注明报告期; 查不到就留空, 不许估",
    })


# ----------------------------------------------------------------------- CLI
def build_parser():
    p = argparse.ArgumentParser(description="A-share trader workbench (read-only, paper by default)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status")
    sp = sub.add_parser("quote"); sp.add_argument("codes")
    sp.set_defaults(func=cmd_quote)

    sp = sub.add_parser("scan")
    sp.add_argument("--top", type=int, default=12)
    sp.add_argument("--candidates", type=int, default=80)
    sp.add_argument("--min-amount", type=float, default=1e8)
    sp.add_argument("--setups", default=None)
    sp.add_argument("--pages", type=int, default=60)
    sp.add_argument("--workers", type=int, default=6)
    sp.add_argument("--include-bse", action="store_true")
    sp.add_argument("--include-zt", action="store_true", default=True)
    sp.add_argument("--no-zt", dest="include_zt", action="store_false")
    sp.add_argument("--dir", default=None)
    sp.set_defaults(func=cmd_scan)

    sp = sub.add_parser("entry")
    sp.add_argument("--code", required=True)
    sp.add_argument("--or-min", type=int, default=30)
    sp.add_argument("--level", type=float, default=None)
    sp.add_argument("--vol-mult", type=float, default=1.5)
    sp.set_defaults(func=cmd_entry)

    sp = sub.add_parser("exit")
    sp.add_argument("--code", required=True)
    sp.add_argument("--entry", type=float, required=True)
    sp.add_argument("--stop-mode", default="or",
                    choices=["or", "atr", "range", "pct", "price"])
    sp.add_argument("--stop", type=float, default=None)
    sp.add_argument("--stop-pct", type=float, default=None)
    sp.add_argument("--atr-mult", type=float, default=1.5)
    sp.add_argument("--r", type=float, default=2.0)
    sp.add_argument("--or-min", type=int, default=30)
    sp.add_argument("--max-hold-days", type=int, default=None)
    sp.add_argument("--allow-chase", action="store_true")
    sp.add_argument("--out", default=None)
    sp.set_defaults(func=cmd_exit)

    sp = sub.add_parser("time")
    sp.add_argument("--code", required=True)
    sp.add_argument("--entry", type=float, required=True)
    sp.add_argument("--stop", type=float, required=True)
    sp.add_argument("--target", type=float, required=True)
    sp.add_argument("--sims", type=int, default=10000)
    sp.add_argument("--days", type=int, default=60)
    sp.add_argument("--horizon-bars", type=int, default=48)
    sp.add_argument("--or-min", type=int, default=30)
    sp.add_argument("--seed", type=int, default=7)
    sp.set_defaults(func=cmd_time)

    for name, fn in (("risk", cmd_risk), ("budget", cmd_budget),
                     ("alerts", cmd_alerts)):
        sp = sub.add_parser(name)
        sp.add_argument("--plan", default=None)
        sp.add_argument("--code", default=None)
        sp.add_argument("--entry", type=float, default=None)
        sp.add_argument("--stop", type=float, default=None)
        sp.add_argument("--target", type=float, default=None)
        sp.add_argument("--shares", type=int, default=None)
        sp.add_argument("--dir", default=None)
        if name == "risk":
            sp.add_argument("--equity", type=float, default=0)
            sp.add_argument("--max-loss", type=float, default=0)
            sp.add_argument("--max-loss-pct", type=float, default=1.0)
            sp.add_argument("--min-rr", type=float, default=2.0)
            sp.add_argument("--max-trades", type=int, default=3)
            sp.add_argument("--daily-loss-limit-pct", type=float, default=3.0)
            sp.add_argument("--min-amount", type=float, default=3e7)
        if name == "budget":
            sp.add_argument("--equity", type=float, default=100000)
            sp.add_argument("--cash", type=float, default=None)
            sp.add_argument("--max-loss", type=float, default=0)
            sp.add_argument("--max-loss-pct", type=float, default=1.0)
            sp.add_argument("--position-cap-pct", type=float, default=25)
            sp.add_argument("--buffer-pct", type=float, default=5)
            sp.add_argument("--out", default=None)
        if name == "alerts":
            sp.add_argument("--flat-by", default=None)
            sp.add_argument("--check", action="store_true")
        sp.set_defaults(func=fn)

    sp = sub.add_parser("paper")
    sp.add_argument("action", choices=["init", "buy", "sell", "list"])
    sp.add_argument("--code", default=None)
    sp.add_argument("--price", type=float, default=None)
    sp.add_argument("--shares", type=int, default=None)
    sp.add_argument("--stop", type=float, default=None)
    sp.add_argument("--target", type=float, default=None)
    sp.add_argument("--cash", type=float, default=None)
    sp.add_argument("--dir", default=None)
    sp.add_argument("--force", action="store_true")
    sp.set_defaults(func=cmd_paper)

    sp = sub.add_parser("news")
    sp.add_argument("--file", default=None)
    sp.add_argument("--codes", default=None)
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--dir", default=None)
    sp.set_defaults(func=cmd_news)

    sp = sub.add_parser("smart")
    sp.add_argument("--date", default=None)
    sp.add_argument("--top", type=int, default=15)
    sp.add_argument("--min-net", type=float, default=2e7)
    sp.set_defaults(func=cmd_smart)

    sp = sub.add_parser("earnings")
    sp.add_argument("--code", required=True)
    sp.set_defaults(func=cmd_earnings)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.cmd == "status":
        return cmd_status(args)
    try:
        return args.func(args)
    except RuntimeError as exc:
        L.die(str(exc))
    return None


if __name__ == "__main__":
    main()
