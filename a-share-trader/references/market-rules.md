# A-Share Market Mechanics

The workbench covers mainland A-share stocks. T+1 applies to each purchase
lot. A sale uses the eligible lots in first-in, first-out order.

## Regular daily price bands and quantities

| Board | Typical prefix | Band | Buy quantity |
|---|---|---|---|
| 主板 | 600/601/603/605, 000/001/002/003 | ±10% | 100-share lots |
| 创业板 | 300/301 | ±20% | 100-share lots |
| 科创板 | 688 | ±20% | 200 shares minimum, then 1-share steps |
| 北交所 | 920 | ±30% | 100 shares minimum, then 1-share steps |

Price bands use the previous close, rounded half-up to the ¥0.01 stock tick.
Risk-warning and delisting stocks are observation-only in the risk gate. The
regular bands are estimates and can differ on IPO or relisting sessions.
A limit-down queue may prevent selling, even after the stock becomes sellable.
An exit plan stores the entry session's band for reference. Its stop and target
apply to the next eligible session and are evaluated against that session.

- [Shanghai Stock Exchange trading rules update](https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20260424_10816474.shtml)
- [Shenzhen Stock Exchange trading rules](https://investor.szse.cn/English/rules/siteRule/P020240911598586572526.pdf)
- [Beijing Stock Exchange trading rules](https://www.bse.cn/jygl_list/200028217.html)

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

`status` returns the session phase, including `holiday`, `weekend`, and
`calendar_unavailable`. The bundled calendar covers the exchange's published
[2026 closures](https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20251222_10802510.shtml).
The latest daily bar is an additional data point and can lag the calendar.

## Modeled costs

| Item | Rate | Side |
|---|---|---|
| 佣金 | 0.025%, min ¥5 | Both |
| 印花税 | 0.05% | Sell |
| 过户费 | 0.001% | Both |

The estimates in `cnlib.FEE` can be adjusted to match the broker. Minimum
commission matters when sizing a small position.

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
