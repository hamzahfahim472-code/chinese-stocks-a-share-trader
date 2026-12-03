# A-Share Market Mechanics

Everything here is encoded in `scripts/cnlib.py`. Read it when the user questions
a rule, or when a number looks impossible.

## Settlement: T+1

| Instrument | Same-day buy → sell | Notes |
|---|---|---|
| 股票 (主板/创业板/科创板/北交所) | No | T+1. Shares bought today show 可用 0 until next session |
| 可转债 (110/111/113/118/127/128) | Yes | T+0, no 印花税, 10 张起 |
| 跨境 ETF (513xxx), 债券 ETF (511xxx), 黄金 ETF (518xxx) | Yes | T+0 |
| 股票 ETF (510/512/515/159) | No | T+1, 100 份起 |

Consequences for the trader: on a stock the earliest exit is the next session's
open. A "day trade" on a stock is really a 1–3 day swing. `time` simulates the
next-session window for stocks and the remaining session for T+0 paper.

## Price limits

| Board | Code prefix | Limit | Lot |
|---|---|---|---|
| 主板 | 600/601/603/605, 000/001/002/003 | ±10% | 100 |
| 主板 ST/*ST | same, name has ST | ±5% | 100 |
| 创业板 | 300/301 | ±20% | 100 |
| 科创板 | 688/689 | ±20% | 200, then 1-share steps |
| 北交所 | 4/8/920 | ±30% | 100 |
| 可转债 | 110/111/113/118/127/128 | ±20% / ±30% 临停 | 10 张 |
| ETF | 5xxxxx, 15/16/18xxxx | ±10% | 100 |

Limit price = `round_half_up(prev_close × (1 ± pct))`, rounded to 0.01. The script
uses `Decimal` half-up, not Python's banker's rounding — the difference shows up
on 3-decimal names and matters for 涨停价.

New listings: 主板 first day +44% cap; 创业板/科创板 no limit for the first 5
sessions. The script does not special-case these; when the user asks about a
fresh IPO, say the normal limit does not apply yet.

**Unfillable states.** At 涨停 you can queue but usually not get filled; at 跌停
you usually cannot exit. `risk` blocks an entry at 涨停 and `exit` caps a target at
涨停. Never quote a stop below 跌停 as achievable.

## Session clock (Asia/Shanghai)

| Time | Phase | What works |
|---|---|---|
| 09:15–09:20 | 集合竞价 | orders accepted, cancellable |
| 09:20–09:25 | 集合竞价 | orders accepted, **not** cancellable |
| 09:25 | 开盘价 printed | – |
| 09:30–11:30 | 连续竞价 | normal trading |
| 11:30–13:00 | 午休 | nothing |
| 13:00–14:57 | 连续竞价 | normal trading |
| 14:57–15:00 | 收盘集合竞价 (both exchanges) | closing price formed here |

`status` returns one of `pre_open`, `call_auction`, `auction_done`, `morning`,
`lunch`, `afternoon`, `close_auction`, `closed`, `weekend`.

Trading days are Mon–Fri minus public holidays. The script does not ship a holiday
calendar; `status.latest_daily_bar` compared with today's date is the reliable
check — if they differ, the market did not trade today.

## Costs (retail defaults, editable in `cnlib.FEE`)

| Item | Rate | Side |
|---|---|---|
| 佣金 | 0.025%, min ¥5 | both |
| 印花税 | 0.05% | sell only — stocks; ETFs and 可转债 exempt |
| 过户费 | 0.001% | both |

Note: 印花税 applies to stock sales only; ETFs and 可转债 are exempt — the script
zeroes it for `etf` and `cb`. 印花税 was halved to 0.05% on 2023-08-28. Commission
varies by broker (万1–万3); 0.025% is a conservative retail default.

Round-trip cost on a 10 万 position is roughly 0.08–0.11%, so a 0.3% target is
mostly cost. Say this out loud when the user proposes sub-0.5% scalps on stocks.

## 临停 rules that break stops

- 可转债: ±20% → 30-minute halt; ±30% → halted to 14:57. A stop inside a halt
  cannot execute.
- 科创板/创业板: no daily 临停, but 盘中临时停牌 applies to 无涨跌幅新股.
- 主板: 连续三个交易日 涨跌幅偏离值 20% → 龙虎榜 disclosure, not a halt.

## Disclosure timing (why `smart` looks back a day)

- 龙虎榜 publishes after the close, around 18:00–20:00. Intraday it is empty, so
  `smart` walks back up to 7 days to the last published list.
- 北向资金 (northbound) real-time flow disclosure stopped in August 2024; only
  quarterly holdings remain. **Do not cite real-time 北向净流入.** If a user asks,
  explain the change and offer 龙虎榜 / 融资融券 / 大宗交易 instead.
- 业绩预告 season: 主板 强制预告 for 净利润为负/扭亏/变动>50%; 创业板/科创板
  similar with different thresholds. Dates cluster around 01-31, 04-30, 07-15,
  10-31. `earnings` flags event-driven overnight gap risk.

## Things that look like signals but are not

- 尾盘拉升 to 涨停 with tiny 封单 → 次日大概率低开.
- 一字板 涨停 with 换手 <1% → cannot buy, do not recommend.
- 龙虎榜 净买 positive but 卖方是机构专用 → 机构在出, read the seats, not the total.
- 单日 换手 >30% on a 主板 name → 筹码换手剧烈, not accumulation.
