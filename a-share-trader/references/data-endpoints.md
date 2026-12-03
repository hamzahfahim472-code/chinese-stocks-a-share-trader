# Data Endpoints and Field Maps

Free public sources, no key, no login. Verified reachable from the Doubao cloud
VM. Sina and Yahoo endpoints are **blocked** from this environment — do not add
them.

## Sources

| Purpose | Endpoint |
|---|---|
| Snapshot (batch) | `push2.eastmoney.com/api/qt/ulist.np/get?secids=1.600519,0.000001&fields=…` |
| Snapshot (single) | `push2.eastmoney.com/api/qt/stock/get?ut=fa5fd…&secid=1.600519&fields=…` |
| K-line | `push2his.eastmoney.com/api/qt/stock/kline/get?secid=…&klt=101&fqt=1&lmt=…` |
| Universe (paged) | `push2.eastmoney.com/api/qt/clist/get?pn=…&pz=100&fs=m:0+t:6,…&fields=…` |
| 涨停池 | `push2ex.eastmoney.com/getTopicZTPool?ut=7eea…&date=YYYYMMDD` |
| 龙虎榜 | `datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_DAILYBILLBOARD_DETAILSNEW` |
| Fallback quote | `qt.gtimg.cn/q=sh600519` (Tencent, text format) |

`secid`: `1.` for 6/5/11/13-prefixed (SH), `0.` for 0/3/12/15/16 (SZ) and 4/8/920
(BJ).

## K-line

`klt`: 101 daily · 102 weekly · 5 / 15 / 30 / 60 minutes. `fqt`: 1 前复权, 2 后复权,
0 不复权. Keep 1 — adjusted bars are what indicator math assumes.

Response rows are `date,open,close,high,low,volume,amount`. **Order matters**:
open, close, high, low. Swapping close and high silently breaks every ATR and
breakout number.

Depth: daily up to thousands of bars; **5-minute history is limited to roughly
1,500 bars (~30 sessions)** regardless of `lmt`. `time` therefore defaults to
`--days 60` but its pool will be smaller. Report the real `pool_size`.

## Snapshot fields

| Field | Meaning | Scale |
|---|---|---|
| f2 | last | ÷100 |
| f3 | pct change | ÷100 |
| f4 | change | ÷100 |
| f5 | volume | 手 |
| f6 | 成交额 | 元 |
| f8 | 换手率 | ÷100 |
| f10 | 量比 | ÷100 |
| f12 / f14 | code / name | – |
| f15 / f16 / f17 / f18 | high / low / open / prev_close | ÷100 |
| f20 / f21 | 总市值 / 流通市值 | 元 |
| f100 | 行业 | – |

Do **not** pass `fltt=2&invt=2` to `clist` — those flags return pre-divided
floats and then the ÷100 in the parser double-divides. This bug produced prices
like 0.69 for a ¥69 stock during development.

`clist` caps `pz` at 100 regardless of what you ask for, so a full sweep is ~56
pages. `universe()` fetches them with 5 workers (~15 s cold).

## 涨停池 fields

`c` code · `n` name · `p` price ÷1000 · `zdp` pct · `amount` 成交额 · `ltsz`
流通市值 · `hs` 换手 · `lbc` 连板数 · `fbt` 首封时间 (HHMMSS int) · `lbt` 最后封板 ·
`fund` 封单额 · `zbc` 炸板次数 · `hybk` 行业 · `zttj` {days, ct} 近期涨停统计.

Empty before ~09:30 and after the pool is cleared overnight; also empty on
non-trading days.

## 龙虎榜 fields

`BILLBOARD_NET_AMT` 净买 · `BILLBOARD_BUY_AMT` / `SELL_AMT` · `EXPLANATION` 上榜原因 ·
`EXPLAIN` 席位描述 ("4家机构买入，成功率33.89%") · `D1/D5/D10_CLOSE_ADJCHRATE`
上榜后 1/5/10 日涨跌 (backfilled, null for the newest day).

Publishes after the close. `smart` walks back up to 7 calendar days for the last
non-empty list and reports which date it used.

## Caching and retries

- Cache: `~/.cache/cn_trader/<YYYYMMDD>/<key>.json`. TTL 30 s for quotes, 120 s
  for k-lines, 300 s for the universe and 龙虎榜.
- Delete the day folder to force a cold fetch.
- Retries: 6 attempts, exponential backoff with jitter, host rotation
  `push2his → push2delay`, and a global 120 ms minimum gap. The proxy in front of
  Eastmoney returns intermittent `503` / `upstream connect error` under bursts —
  that is normal, not an outage.
- On final failure the script exits 2 with `{"error": …}`. Report the failure;
  never substitute a remembered price.

## Known gaps — where the agent's own tools take over

| Need | Script has it? | Use instead |
|---|---|---|
| 公告 / 新闻 / 涨停原因 | No | `seed_finance_search`, `general_search` |
| 财务三表 / 业绩预告 | No | `seed_finance_lookup`, `seed_finance_search` |
| 机构一致预期 / 目标价 | No | `seed_finance_lookup` |
| 融资融券 / 大宗交易 | No | `seed_finance_lookup` |
| 北向实时净流入 | **Discontinued Aug 2024** | Explain the change; use 龙虎榜 instead |
| 分钟线超过 ~30 个交易日 | No | Daily bars, or accept the shorter window |
| 停复牌日历 | Partial (volume = 0) | 公告 search |

Anything the scripts cannot see is out of scope for a price claim. Merge it as
narrative with a source and a timestamp, or leave it out.
