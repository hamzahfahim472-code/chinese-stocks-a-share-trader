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

from contextlib import contextmanager

import argparse
import concurrent.futures as futures
import datetime as dt
import json
import math
import os
import random
import re
import statistics
import sqlite3
import sys
import tempfile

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
    fd, temp_path = tempfile.mkstemp(dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
    return path


def _load_plan(args):
    if getattr(args, "plan", None):
        p = _read_json(args.plan)
        if not p:
            L.die(f"plan file not readable: {args.plan}")
        L.instrument(p.get("code"))
        return p
    if not getattr(args, "code", None) or not getattr(args, "entry", None):
        L.die("need --plan FILE, or --code with at least --entry")
    L.instrument(args.code)
    return {"code": args.code, "entry": args.entry, "stop": args.stop,
            "target": args.target, "shares": getattr(args, "shares", None),
            "horizon": getattr(args, "horizon", None) or "t+1"}


# -------------------------------------------------------------------- status
def cmd_status(args):
    st = L.market_status()
    st["latest_daily_bar"] = L.latest_bar_date()
    st["tz"] = "Asia/Shanghai"
    st["note"] = ("A股: 09:15-09:25 集合竞价, 09:30-11:30 / 13:00-15:00 连续竞价, "
                  "14:57-15:00 收盘集合竞价")
    L.emit(st)


# --------------------------------------------------------------------- quote
def cmd_quote(args):
    codes = [c for c in str(args.codes).replace(" ", ",").split(",") if c]
    requested = []
    for raw in codes:
        try:
            requested.append((L.instrument(raw).code, None))
        except ValueError as exc:
            requested.append((raw, str(exc)))
    qs = L.quote([c for c, error in requested if not error])
    out = []
    for c, error in requested:
        if error:
            out.append({"code": c, "error": error})
            continue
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
            "provider": "Eastmoney", "source_timestamp": q.source_timestamp,
            "current": L.quote_is_current(q),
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
    bars = L.kline(code, klt=101, lmt=70)
    if not bars:
        raise RuntimeError("daily bars unavailable")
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
    uni, coverage = L.universe(pages=args.pages, page_size=100, include_bse=args.include_bse)
    if not uni:
        L.die("stock universe unavailable from Eastmoney")
    pre = []
    for r in uni:
        if not r["price"] or r["volume"] <= 0:
            continue
        if r["amount"] < args.min_amount:
            continue
        if L.is_risk_warning(r["name"]):
            continue
        if r["pct"] <= -r["limit_pct"] + 0.5 or r["pct"] >= r["limit_pct"] - 0.3:
            continue
        pre.append(r)
    pre.sort(key=lambda r: r["amount"], reverse=True)
    cands = pre[:args.candidates]

    zt = {}
    zt_unavailable = False
    if args.include_zt:
        try:
            for z in L.zt_pool()["rows"]:
                zt[z["code"]] = z
        except RuntimeError:
            zt_unavailable = True

    hits = []
    failed_symbols = []
    with futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_scan_one, r, setups): r for r in cands}
        for f in futures.as_completed(futs):
            try:
                h = f.result()
            except (RuntimeError, ValueError):
                failed_symbols.append(futs[f]["code"])
                continue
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
        "scanned": len(cands) - len(failed_symbols), "hits": len(hits),
        "coverage": dict(coverage, failed_symbols=sorted(failed_symbols),
                         limit_up_pool_unavailable=zt_unavailable),
        "params": {"min_amount": args.min_amount, "setups": setups,
                   "candidates": args.candidates},
        "watchlist": hits[:args.top],
    }
    path = _write_json(os.path.join(_dir(args.dir), "watchlist.json"), out)
    out["written_to"] = path
    L.emit(out)


# --------------------------------------------------------------------- entry
def _today_5m(code):
    now = L.cn_now()
    day = now.date().isoformat()
    if not L.session_is_open(now.date()) or now.strftime("%H:%M") < "09:35":
        return [], day
    bars = L.kline(code, klt=5, lmt=100, fqt=0)
    return [b for b in bars if b.t[:10] == day and b.t <= now.strftime("%Y-%m-%d %H:%M")], day


def _opening_range(bars, minutes=30):
    """First `minutes` of the session (09:30-10:00 for 30)."""
    end = dt.datetime.strptime(bars[0].t[:10] + " 09:30", "%Y-%m-%d %H:%M") + \
        dt.timedelta(minutes=minutes)
    rng = [b for b in bars if "09:30" < b.t[11:16] <= end.strftime("%H:%M")]
    if not rng:
        return None
    return {"high": max(b.h for b in rng), "low": min(b.l for b in rng),
            "bars": len(rng), "volume": sum(b.v for b in rng),
            "end": rng[-1].t}


def cmd_entry(args):
    code = L.instrument(args.code).code
    if args.or_min < 5 or args.or_min > 115 or args.or_min % 5:
        L.die("opening range must be 5 to 115 minutes in five-minute increments")
    if not math.isfinite(args.vol_mult) or args.vol_mult < 0:
        L.die("volume multiplier must be finite and nonnegative")
    if args.level is not None and (not math.isfinite(args.level) or args.level <= 0):
        L.die("trigger level must be positive")
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    bars, day = _today_5m(code)
    st = L.market_status()
    base = {
        "code": code, "name": q.name, "price": q.price, "pct": q.pct,
        "as_of": L.ts_now(), "phase": st["phase"],
        "provider": "Eastmoney", "source_timestamp": q.source_timestamp,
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
    if not orm or orm["bars"] < args.or_min // 5:
        return L.emit(dict(base, status="waiting", why="完整开盘区间尚未形成"))
    trigger = args.level or orm["high"]
    state, detail, trig_bar = "waiting", "", None
    for i, b in enumerate(bars):
        if b.t[11:16] <= (dt.datetime.fromisoformat(day + " 09:30") +
                           dt.timedelta(minutes=args.or_min)).strftime("%H:%M"):
            continue
        if b.c > trigger:
            baseline = statistics.mean(prev.v for prev in bars[:i]) if i else 0
            ratio = b.v / baseline if baseline else 0
            if not args.vol_mult or ratio >= args.vol_mult:
                state, trig_bar = "triggered", b
                detail = f"{b.t} 收 {b.c:.2f} > {trigger:.2f}, 量 {ratio:.1f}x"
                break
            state = "broken_no_volume"
            detail = f"{b.t} 收 {b.c:.2f} > {trigger:.2f} 但量仅 {ratio:.1f}x < {args.vol_mult}x"
    if state == "triggered" and (not st["tradeable"] or not L.quote_is_current(q)
                                 or q.price <= trigger or q.prev_close <= 0):
        state = "historical_trigger"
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
        "holding_rule": "股票 T+1: 最早下一交易日卖出",
        "warnings": [],
    })
    if state == "triggered" and L.is_risk_warning(q.name):
        out["status"] = "observation_only"
    if state == "triggered" and q.price >= up:
        out["status"] = "at_limit_up"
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
    code = L.instrument(args.code).code
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    ins = L.instrument(code, q.name)
    entry = args.entry
    if not math.isfinite(entry) or entry <= 0 or entry != float(L._q2(entry)):
        L.die("entry must be positive and on the ¥0.01 stock tick")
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
    if not 0 < stop < entry < target:
        L.die("require 0 < stop < entry < target at ¥0.01 increments")
    hold_days = args.max_hold_days
    if hold_days is None:
        hold_days = 1
    if hold_days < 1:
        L.die("A-share stock plans require at least one holding session")
    plan = {
        "code": code, "name": q.name, "created_at": L.ts_now(),
        "provider": "Eastmoney", "source_timestamp": q.source_timestamp,
        "entry": round(entry, 2), "stop": stop, "target": round(target, 2),
        "stop_basis": stop_why,
        "risk_per_share": risk_ps, "risk_pct": round(risk_ps / entry * 100, 2),
        "reward_per_share": round(target - entry, 2),
        "reward_pct": round((target / entry - 1) * 100, 2),
        "rr": round((target - entry) / risk_ps, 2) if risk_ps else None,
        "target_capped_by_limit": False,
        "price_band_session": L.cn_now().date().isoformat(),
        "limit_down": down, "limit_up": up,
        "instrument": {"board": ins.board, "limit_pct": ins.limit_pct,
                       "t0": ins.t0, "lot": ins.lot},
        "holding": {
            "kind": "T+1",
            "min_hold_sessions": hold_days,
            "time_stop": f"最迟第 {hold_days + 1} 个交易日 10:00 前处理",
            "note": ins.note,
        },
        "invalidation": [
            f"跌破 {stop} 收盘确认即走" ,
            "开盘跳空低于止损 → 按首个可成交价格估算，跌停封单可能延迟平仓",
            "封板打开且 5 分钟量能放大 2x → 减半",
        ],
    }
    if args.out:
        plan["written_to"] = _write_json(args.out, plan)
    L.emit(plan)


# ---------------------------------------------------------------------- time
def _replay_outcome(code, name, session_bars, previous_close, stop, target, horizon):
    """Use next-session bars and fill only where the OHLC sample permits it."""
    down, _ = L.price_limits(code, previous_close, name)
    if session_bars[0].t[11:16] != "09:35":
        return "incomplete", None
    mark = None
    locked = False
    for bar in session_bars[:horizon]:
        if bar.v <= 0 or bar.h <= down:
            locked = True
            continue
        locked = False
        mark = bar.c
        if bar.o <= stop:
            return "stop", max(bar.o, down + 0.01)
        if bar.o >= target:
            return "target", bar.o
        if bar.l <= stop:
            return "stop", max(stop, down + 0.01)
        if bar.h >= target:
            return "target", target
    if locked or mark is None or len(session_bars) < horizon:
        return "incomplete", None
    return "flat", mark


def _historical_replay(code, name, bars, entry, stop, target, or_min, horizon, vol_mult):
    days = {}
    for bar in bars:
        days.setdefault(bar.t[:10], []).append(bar)
    sessions = sorted(days)
    outcomes = []
    for index, day in enumerate(sessions):
        if index == 0:
            continue
        session = days[day]
        orm = _opening_range(session, or_min)
        if not orm or orm["bars"] < or_min // 5:
            continue
        trigger_index = next((i for i, bar in enumerate(session)
                              if i >= orm["bars"] and bar.c > orm["high"]
                              and bar.v >= vol_mult * statistics.mean(b.v for b in session[:i])),
                             None)
        if trigger_index is None or trigger_index + 1 >= len(session):
            continue
        fill = session[trigger_index + 1]
        prev_close = days[sessions[index - 1]][-1].c
        _, up = L.price_limits(code, prev_close, name)
        if fill.v <= 0 or fill.o >= up:
            outcomes.append(("incomplete", None))
            continue
        next_day = L.next_session(dt.datetime.fromisoformat(day))
        next_bars = days.get(next_day)
        if not next_bars or session[-1].t[11:16] != "15:00":
            outcomes.append(("incomplete", None))
            continue
        simulated_entry = fill.o
        simulated_stop = simulated_entry * (stop / entry)
        simulated_target = simulated_entry * (target / entry)
        outcome, exit_price = _replay_outcome(code, name, next_bars, session[-1].c,
                                              simulated_stop, simulated_target, horizon)
        if exit_price is None:
            outcomes.append((outcome, None))
            continue
        shares = L.instrument(code, name).lot
        fees = L.fees(code, simulated_entry, shares, "buy")["total"]
        fees += L.fees(code, exit_price, shares, "sell")["total"]
        gross = (exit_price - simulated_entry) * shares
        risk = (simulated_entry - simulated_stop) * shares
        outcomes.append((outcome, (gross - fees) / risk))
    return outcomes


def cmd_time(args):
    code = L.instrument(args.code).code
    entry, stop, target = args.entry, args.stop, args.target
    if not _prices_valid(entry, stop, target):
        L.die("require 0 < stop < entry < target at ¥0.01 increments")
    if args.sims < 1 or args.days < 2 or not 1 <= args.horizon_bars <= 48:
        L.die("require sims >= 1, days >= 2 and 1 to 48 horizon bars")
    if args.or_min < 5 or args.or_min > 115 or args.or_min % 5:
        L.die("opening range must be 5 to 115 minutes in five-minute increments")
    if not math.isfinite(args.vol_mult) or args.vol_mult < 0:
        L.die("volume multiplier must be finite and nonnegative")
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    if L.is_risk_warning(q.name):
        L.die("risk-warning stocks are outside the supported replay rules")
    bars = L.kline(code, klt=5, lmt=args.days * 48, fqt=0)
    outcomes = _historical_replay(code, q.name, bars, entry, stop, target,
                                  args.or_min, args.horizon_bars, args.vol_mult)
    filled = [(label, r) for label, r in outcomes if r is not None]
    hist = {
        "sessions": len(outcomes), "completed": len(filled),
        "target_first": sum(label == "target" for label, _ in filled),
        "stop_first": sum(label == "stop" for label, _ in filled),
        "neither": sum(label == "flat" for label, _ in filled),
        "incomplete": len(outcomes) - len(filled),
    }
    odds = None
    if filled:
        samples = random.Random(args.seed).choices(filled, k=args.sims)
        values = sorted(r for _, r in samples)
        odds = {
            "target_first_pct": round(100 * hist["target_first"] / len(filled), 1),
            "stop_first_pct": round(100 * hist["stop_first"] / len(filled), 1),
            "neither_pct": round(100 * hist["neither"] / len(filled), 1),
            "expected_R": round(statistics.mean(r for _, r in filled), 2),
            "median_R": round(statistics.median(values), 2),
            "p5_R": round(values[int(len(values) * 0.05)], 2),
            "p95_R": round(values[int(len(values) * 0.95)], 2),
        }
    L.emit({
        "code": code, "name": q.name, "as_of": L.ts_now(), "provider": "Eastmoney",
        "method": "Opening-range and volume breakout, next-bar entry, T+1 exits; "
                  "sample completed historical session outcomes with replacement",
        "inputs": {"entry": entry, "stop": stop, "target": target,
                   "sims": args.sims, "bars_per_path": args.horizon_bars,
                   "requested_history_days": args.days, "holding": "T+1"},
        "observed_sessions": len({bar.t[:10] for bar in bars}),
        "odds": odds, "historical_same_rule": hist,
        "caveats": [
            "历史回放，不是预测；比例仅针对完成的样本，应同时报告未完成数",
            "采用未复权K线、最小申报数量及估算费用；未模拟排队、滑点、除权除息",
            "同根K线同时触及止损与目标时，按先止损处理",
        ],
    })


# ---------------------------------------------------------------------- risk
def _plan_prices(plan):
    entry, stop, target = (float(plan.get(key) or 0) for key in ("entry", "stop", "target"))
    return entry, stop, target


def _prices_valid(entry, stop, target):
    return (all(math.isfinite(v) for v in (entry, stop, target)) and 0 < stop < entry < target
            and all(v == float(L._q2(v)) for v in (entry, stop, target)))


def _costs(code, entry, stop, target, shares):
    buy = L.fees(code, entry, shares, "buy")
    sell_stop = L.fees(code, stop, shares, "sell")
    buy_fee = buy["total"]
    stop_fee = sell_stop["total"]
    target_fee = L.fees(code, target, shares, "sell")["total"]
    return {
        "cost": round(entry * shares + buy_fee, 2),
        "loss": round((entry - stop) * shares + buy_fee + stop_fee, 2),
        "profit": round((target - entry) * shares - buy_fee - target_fee, 2),
        "fees": {"buy": buy, "sell_at_stop": sell_stop},
    }


def cmd_risk(args):
    p = _load_plan(args)
    code = L.norm(p["code"])
    ins = L.instrument(code)
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    entry, stop, target = _plan_prices(p)
    ref = max(entry, q.price) if math.isfinite(q.price) else entry
    shares = args.shares if args.shares is not None else (p.get("shares") or 0)
    if type(shares) is not int:
        L.die("shares must be a whole number")
    max_loss = args.max_loss or args.equity * args.max_loss_pct / 100
    checks = []

    def add(name, ok, detail, hard=True):
        checks.append({"check": name, "ok": ok, "detail": detail,
                       "severity": "info" if ok else ("block" if hard else "warn")})

    prices_valid = _prices_valid(entry, stop, target)
    add("plan_prices", prices_valid, "需满足 0 < 止损 < 入场 < 目标，最小价格单位为 ¥0.01")
    add("shares", shares > 0 and L.round_lot(code, shares) == shares,
        f"股数须满足该板块的最小申报数量及增量: {ins.lot} / {ins.lot_step}")
    add("equity", math.isfinite(args.equity) and args.equity > 0, "需要有效的账户权益")
    add("max_loss", math.isfinite(max_loss) and max_loss > 0, "需要有效的单笔亏损上限")
    add("market_session", L.market_status()["tradeable"], "需要连续竞价时段")
    add("quote_fresh", L.quote_is_current(q) and q.price > 0 and q.prev_close > 0,
        "需要有效的当日行情及来源时间")
    add("standard_rules", not L.is_risk_warning(q.name), "风险警示或退市整理股票仅供观察")
    add("tradable", q.volume > 0, "成交量为 0 时无法确认可交易")
    add("liquidity", q.amount >= args.min_amount,
        f"成交额 {q.amount / 1e8:.2f}亿 vs 最低 {args.min_amount / 1e8:.1f}亿", hard=False)
    down, up = L.price_limits(code, q.prev_close, q.name)
    add("entry_band", down <= entry <= up, f"入场价 {entry} / 当日价格范围 {down}–{up}")
    add("quote_band", down <= q.price <= up, "行情须在估算的常规价格范围内")
    add("not_limit_up_now", q.price < up, f"现价 {q.price} / 涨停 {up}")
    add("t_plus_1", not (p.get("exit_same_day") or p.get("horizon") == "intraday"),
        "股票 T+1: 最早于下一交易日卖出")
    costs = None
    if prices_valid and shares > 0:
        costs = _costs(code, ref, stop, target, shares)
        add("max_loss_per_trade", costs["loss"] <= max_loss,
            f"含费用止损估算 {costs['loss']:.2f} vs 上限 {max_loss:.2f}")
        rr = costs["profit"] / costs["loss"] if costs["loss"] > 0 else 0
        add("reward_risk", rr >= args.min_rr, f"含费用 R:R {rr:.2f} vs 最低 {args.min_rr}")
    state = _paper(args)[1]
    today = L.cn_now().date().isoformat()
    todays = [t for t in state.get("trades", []) if str(t.get("ts", "")).startswith(today)]
    add("trades_per_day", len(todays) < args.max_trades,
        f"今日已成交 {len(todays)} 笔 vs 上限 {args.max_trades}")
    if args.equity > 0:
        dloss = sum(t.get("realized", 0) for t in todays)
        cap = -args.equity * args.daily_loss_limit_pct / 100
        add("daily_loss_limit", dloss > cap, f"今日已实现 {dloss:.2f} vs 日限 {cap:.2f}")
    blocked = [c["check"] for c in checks if c["severity"] == "block"]
    L.emit({"code": code, "name": q.name, "verdict": "BLOCK" if blocked else "PASS",
            "entry": entry if math.isfinite(entry) else None,
            "stop": stop if math.isfinite(stop) else None,
            "target": target if math.isfinite(target) else None, "shares_checked": shares,
            "loss_at_stop": costs["loss"] if costs else None, "source_timestamp": q.source_timestamp,
            "checks": checks, "blocked_by": blocked,
            "warnings": [c["check"] for c in checks if c["severity"] == "warn"]})


# -------------------------------------------------------------------- budget
def cmd_budget(args):
    p = _load_plan(args)
    code = L.norm(p["code"])
    ins = L.instrument(code)
    entry, stop, target = _plan_prices(p)
    if not _prices_valid(entry, stop, target):
        L.die("require 0 < stop < entry < target at ¥0.01 increments")
    equity = args.equity
    cash = args.cash if args.cash is not None else equity
    max_loss = args.max_loss or equity * args.max_loss_pct / 100
    limits = (equity, cash, max_loss, args.position_cap_pct, args.buffer_pct)
    if not all(math.isfinite(v) for v in limits) or not (
            equity > 0 and cash >= 0 and max_loss > 0
            and 0 < args.position_cap_pct <= 100 and 0 <= args.buffer_pct < 100):
        L.die("invalid sizing limits: check equity, cash, max loss and percentages")
    position_cap = equity * args.position_cap_pct / 100
    usable_cash = cash * (1 - args.buffer_pct / 100)
    upper = L.round_lot(code, min(max_loss / (entry - stop), position_cap / entry,
                                 usable_cash / entry))
    lo, hi = 0, (upper - ins.lot) // ins.lot_step
    while lo <= hi:
        mid = (lo + hi) // 2
        shares = ins.lot + mid * ins.lot_step
        costs = _costs(code, entry, stop, target, shares)
        if costs["loss"] <= max_loss and costs["cost"] <= usable_cash:
            lo = mid + 1
        else:
            hi = mid - 1
    if hi < 0:
        return L.emit({"code": code, "ok": False, "reason": "not_sizable",
                       "min_shares": ins.lot, "minimum": _costs(code, entry, stop, target, ins.lot),
                       "max_loss": max_loss, "usable_cash": usable_cash, "position_cap": position_cap})
    shares = ins.lot + hi * ins.lot_step
    costs = _costs(code, entry, stop, target, shares)
    out = {
        "code": code, "ok": True, "as_of": L.ts_now(),
        "entry": entry, "stop": stop, "target": target, "shares": shares,
        "notional": round(entry * shares, 2), "fees": costs["fees"],
        "loss_at_stop": costs["loss"], "loss_pct_of_equity": round(costs["loss"] / equity * 100, 2),
        "profit_at_target": costs["profit"], "cash_after": round(cash - costs["cost"], 2),
        "caps": {"max_loss": max_loss, "position_cap": position_cap, "usable_cash": usable_cash},
        "note": "股票 T+1；止损为估算，跳空或跌停时可能扩大亏损",
    }
    if args.out:
        out["written_to"] = _write_json(args.out, out)
    L.emit(out)


# --------------------------------------------------------------------- paper
@contextmanager
def _state_lock(path):
    # SQLite holds a process lock while the JSON is read, changed and replaced.
    connection = sqlite3.connect(path + ".lock", timeout=30)
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield
    finally:
        connection.close()


def _read_state(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return default
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read state file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"invalid state file: {path}")
    return data


def _new_book(cash):
    if not math.isfinite(cash) or cash <= 0:
        L.die("starting cash must be positive")
    return {"cash": cash, "start_cash": cash, "positions": {},
            "trades": [], "created_at": L.ts_now()}


def _paper(args, init_cash=100000.0):
    path = os.path.join(_dir(args.dir), "paper.json")
    return path, _read_state(path, _new_book(init_cash))


def _buy_lot(day, shares, price, fee):
    return {"session": day, "shares": shares, "cost": round(shares * price + fee, 2)}


def _consume_lots(lots, shares):
    remaining = shares
    cost = 0.0
    while remaining and lots:
        lot = lots[0]
        taken = min(lot["shares"], remaining)
        piece = round(lot["cost"] * taken / lot["shares"], 2)
        lot["cost"] = round(lot["cost"] - piece, 2)
        lot["shares"] -= taken
        remaining -= taken
        cost += piece
        if lot["shares"] == 0:
            lots.pop(0)
    if remaining:
        raise ValueError("paper trade history does not reconcile with the position")
    return cost


def _position_lots(book, code, position):
    if "lots" in position:
        return position["lots"]
    lots = []
    for trade in book["trades"]:
        if trade["code"] != code:
            continue
        if trade["side"] == "buy":
            lots.append(_buy_lot(trade["ts"][:10], trade["shares"], trade["price"], trade["fee"]))
        else:
            _consume_lots(lots, trade["shares"])
    if sum(lot["shares"] for lot in lots) != position["shares"]:
        raise ValueError(f"{code}: legacy paper trade history does not reconcile")
    position["lots"] = lots
    return lots


def _mark(book, quotes, today):
    equity = book["cash"]
    unpriced = []
    for code, position in book["positions"].items():
        supported = L.stock_board(code) is not None
        lots = _position_lots(book, code, position) if supported else []
        position["sellable_shares"] = sum(lot["shares"] for lot in lots if lot["session"] < today)
        if not supported:
            position["status"] = "legacy_outside_stock_scope"
        if supported and lots:
            position["avg_cost"] = round(sum(lot["cost"] for lot in lots) / position["shares"], 4)
        quote = quotes.get(code)
        if not quote or quote.price <= 0:
            unpriced.append(code)
        price = quote.price if quote and quote.price > 0 else position.get("last") or position["avg_cost"]
        equity += price * position["shares"]
        position["last"] = price
        position["source_timestamp"] = quote.source_timestamp if quote else None
        position["unrealized"] = round((price - position["avg_cost"]) * position["shares"], 2)
    book["equity"] = round(equity, 2)
    book["unpriced_positions"] = unpriced
    book["return_pct"] = round((equity / book["start_cash"] - 1) * 100, 2)
    return book


def cmd_paper(args):
    path = os.path.join(_dir(args.dir), "paper.json")
    if args.action == "list":
        return _paper_list(args)
    with _state_lock(path):
        return _paper_mutate(args, path)


def _paper_mutate(args, path):
    starting_cash = args.cash if args.cash is not None else 100000.0
    if args.action == "init":
        if not args.force and os.path.exists(path):
            L.die("paper.json exists; pass --force to reset")
        book = _new_book(starting_cash)
        _write_json(path, book)
        return L.emit({"ok": True, "cash": book["cash"], "path": path})

    code = L.instrument(args.code).code
    ins = L.instrument(code)
    book = _read_state(path, _new_book(starting_cash))
    now = L.cn_now()
    today = now.date().isoformat()
    if not L.session_is_open(now.date()):
        L.die("paper trades require a confirmed A-share trading session")
    quotes = L.quote(list(dict.fromkeys([code, *book["positions"]])))
    quote = quotes.get(code)
    if not quote or not quote.name:
        L.die(f"no quote for {code}")
    if args.price is None and not (
            L.market_status(now)["tradeable"] and L.quote_is_current(quote, now)):
        L.die("automatic paper price requires a current quote; supply an observed fill with --price")
    price = args.price if args.price is not None else quote.price
    if not math.isfinite(price) or price <= 0 or price != float(L._q2(price)):
        L.die("paper price must be positive and on the ¥0.01 stock tick")
    if args.action == "buy" and L.is_risk_warning(quote.name):
        L.die("risk-warning or delisting stocks are observation-only")
    quote_current = L.quote_is_current(quote, now)
    if quote_current and quote.prev_close > 0 and not L.is_risk_warning(quote.name):
        down, up = L.price_limits(code, quote.prev_close)
        if not down <= price <= up:
            L.die("paper price is outside the session price band")
        if args.price is None and (args.action == "buy" and quote.price >= up
                                   or args.action == "sell" and quote.price <= down):
            L.die("automatic paper fill unavailable at the adverse limit")
    position = book["positions"].get(code)
    realized = 0.0
    if args.action == "buy":
        shares = args.shares
        if shares is None or shares <= 0 or L.round_lot(code, shares) != shares:
            L.die(f"provide a valid --shares quantity: minimum {ins.lot}, increment {ins.lot_step}")
        fee = L.fees(code, price, shares, "buy")["total"]
        lot = _buy_lot(today, shares, price, fee)
        if lot["cost"] > book["cash"]:
            L.die("insufficient cash including fees")
        if position is None:
            position = book["positions"][code] = {"shares": 0, "avg_cost": 0, "opened_on": today,
                                                  "lots": []}
        _position_lots(book, code, position).append(lot)
        position["shares"] += shares
        for key in ("stop", "target"):
            value = getattr(args, key)
            if value is not None:
                if not math.isfinite(value) or value <= 0:
                    L.die(f"{key} must be positive")
                position[key] = value
        book["cash"] = round(book["cash"] - lot["cost"], 2)
    else:
        if position is None:
            L.die(f"no position in {code}")
        lots = _position_lots(book, code, position)
        sellable = sum(lot["shares"] for lot in lots if lot["session"] < today)
        shares = args.shares if args.shares is not None else sellable
        if not 0 < shares <= sellable:
            L.die(f"T+1: cannot sell {shares} shares; sellable shares: {sellable}")
        if L.round_lot(code, shares) != shares:
            odd_lot = sellable % ins.lot_step if ins.lot_step > 1 else sellable
            if shares != sellable or (shares >= ins.lot and not odd_lot):
                L.die("quantity violates the board lot rules")
        fee = L.fees(code, price, shares, "sell")["total"]
        proceeds = round(price * shares - fee, 2)
        realized = round(proceeds - _consume_lots(lots, shares), 2)
        book["cash"] = round(book["cash"] + proceeds, 2)
        position["shares"] -= shares
        if position["shares"] == 0:
            del book["positions"][code]
    trade = {"ts": now.isoformat(timespec="seconds"), "side": args.action, "code": code,
             "name": quote.name, "price": price, "shares": shares, "fee": fee,
             "price_mode": "manual" if args.price is not None else "quote", "realized": realized}
    book["trades"].append(trade)
    _mark(book, quotes, today)
    _write_json(path, book)
    L.emit({"ok": True, "bought" if args.action == "buy" else "sold": trade,
            "realized": realized, "cash": book["cash"], "equity": book["equity"]})


def _paper_list(args):
    path, book = _paper(args)
    try:
        quotes = L.quote(book["positions"])
    except RuntimeError:
        quotes = {}
    _mark(book, quotes, L.cn_now().date().isoformat())
    sells = [t for t in book["trades"] if t["side"] == "sell"]
    wins = sum(t.get("realized", 0) > 0 for t in sells)
    losses = sum(t.get("realized", 0) < 0 for t in sells)
    book["stats"] = {"round_trips": len(sells), "wins": wins, "losses": losses,
                     "hit_rate_pct": round(wins / len(sells) * 100, 1) if sells else None,
                     "realized_total": round(sum(t.get("realized", 0) for t in sells), 2)}
    book["path"] = path
    L.emit(book)


# -------------------------------------------------------------------- alerts
def cmd_alerts(args):
    plan = _load_plan(args)
    code = L.norm(plan["code"])
    entry, stop, target = _plan_prices(plan)
    if not _prices_valid(entry, stop, target):
        L.die("require 0 < stop < entry < target at ¥0.01 increments")
    flat_by = args.flat_by or "10:00"
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", flat_by):
        L.die("--flat-by needs HH:MM")
    key = json.dumps([code, entry, stop, target, flat_by, plan.get("created_at")])
    path = os.path.join(_dir(args.dir), "alerts.json")
    now = L.cn_now()
    with _state_lock(path):
        state = _read_state(path, {})
        plans = state.get("plans", {})
        if key not in plans:
            created = plan.get("created_at") or now.isoformat(timespec="seconds")
            eligible = dt.datetime.fromisoformat(created)
            for _ in range(max(1, int(plan.get("holding", {}).get("min_hold_sessions", 1)))):
                session = L.next_session(eligible)
                if session is None:
                    L.die("exchange calendar does not cover the alert deadline")
                eligible = dt.datetime.fromisoformat(session)
            alerts = [
                {"id": f"{code}-entry", "when": "price >= entry", "value": entry},
                {"id": f"{code}-stop", "when": "price <= stop", "value": stop},
                {"id": f"{code}-target", "when": "price >= target", "value": target},
                {"id": f"{code}-flatby", "when": "session deadline", "value": flat_by},
            ]
            # Import matching fired flags from the original single-plan file.
            legacy = {(a["id"], a["value"]): a for a in state.get("alerts", [])}
            for alert in alerts:
                prior = legacy.get((alert["id"], alert["value"]), {})
                alert["fired"] = bool(prior.get("fired"))
                if alert["fired"]:
                    alert["fired_at"] = prior.get("fired_at")
            plans[key] = {"code": code, "created_at": created, "eligible_on": session, "alerts": alerts}
        doc = plans[key]
        fired = []
        quote = None
        if args.check and L.market_status(now)["tradeable"]:
            quote = L.quote([code]).get(code)
            current = quote and L.quote_is_current(quote, now) and quote.price > 0
            eligible = now.date().isoformat() >= doc["eligible_on"]
            for alert in doc["alerts"]:
                if alert["fired"]:
                    continue
                when = alert["when"]
                value = alert["value"]
                entry_session = now.date().isoformat() == doc["created_at"][:10]
                hit = ((when == "session deadline" and eligible and now.strftime("%H:%M") >= value)
                       or (current and when == "price >= entry" and entry_session and quote.price >= value)
                       or (current and when == "price <= stop" and eligible and quote.price <= value)
                       or (current and when == "price >= target" and eligible and quote.price >= value))
                if hit:
                    alert.update(fired=True, fired_at=now.isoformat(timespec="seconds"))
                    fired.append(alert)
        state["plans"] = plans
        _write_json(path, state)
    if args.check:
        return L.emit({"as_of": L.ts_now(), "price": quote.price if quote else None,
                       "source_timestamp": quote.source_timestamp if quote else None,
                       "new_alerts": fired, "checked": len(doc["alerts"])})
    L.emit(dict(doc, written_to=path))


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
    codes = [L.instrument(r["code"]).code for r in rows[:args.limit]]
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
            "provider": "Eastmoney", "source_timestamp": q.source_timestamp,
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
            "若检索不到可核实消息，只写未找到可核实的公开消息；异动原因未知",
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
            d = L.cn_now().date()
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
    code = L.instrument(args.code).code
    q = L.quote([code]).get(code)
    if not q:
        L.die(f"no quote for {code}")
    bars = L.kline(code, klt=101, lmt=60)
    ctx = I.describe_context(bars) if bars else {}
    L.emit({
        "code": code, "name": q.name, "as_of": L.ts_now(),
        "price": q.price, "pct": q.pct, "mcap_yi": round(q.mcap / 1e8, 1),
        "provider": "Eastmoney", "source_timestamp": q.source_timestamp,
        "technical_context": ctx,
        "agent_tasks": [
            f"seed_finance_lookup: '{q.name} {code} 营业收入 净利润 同比 最近4个季度'",
            f"seed_finance_lookup: '{q.name} 毛利率 净利率 ROE 资产负债率 经营现金流'",
            f"seed_finance_search: '{q.name} 业绩预告 业绩快报 {L.cn_now().date().year}'",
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
    p = argparse.ArgumentParser(description="Chinese Stocks A-Share Trader — mainland A-share research and paper trading")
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
    sp.add_argument("--vol-mult", type=float, default=1.5)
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
    except (RuntimeError, ValueError, sqlite3.Error) as exc:
        L.die(str(exc))
    return None


if __name__ == "__main__":
    main()
