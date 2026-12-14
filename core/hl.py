"""Hyperliquid 公开接口（只读，不需要 Key / 钱包）。

实测要点（2026-12-12，走 v2rayN 代理，见 tmp/probe_hl.py）：
  · 费率按"每小时"结算：fundingRate 是单小时费率，年化 = rate * 24 * 365。
  · 默认基准费率 = 0.0000125/小时（= 每 8 小时 0.01%，年化 10.95%），235 个币里有 92 个正好在这个值上。
  · fundingHistory 一次最多返回 500 条，而且**从 startTime 往后给**（不是最近的）：请求"最近 30 天"
    拿到的是最早的那 500 条，所以必须用最后一条的时间做下一页起点，循环取到 endTime。
  · predictedFundings 一次给出 HL / 币安 / Bybit 的当前预测费率与结算周期（币安、Bybit 为 4 小时）。
"""
import time
import threading
import requests

from config import get

URL = "https://api.hyperliquid.xyz/info"
HL_DEFAULT_HOURLY = 0.0000125          # 每小时默认基准费率
HL_DEFAULT_TOL = 0.002                 # 相对容差 0.2%
PAGE_LIMIT = 500                       # 接口单次上限（实测）
MAX_PAGES = 12                         # 防止死循环：12 页 = 6000 小时 ≈ 250 天

_LOCK = threading.Lock()               # 公开接口有限流，串行取，别并发打


def _post(body, timeout=25):
    proxy = get("HTTPS_PROXY")
    proxies = {"https": proxy, "http": proxy} if proxy else None
    r = requests.post(URL, json=body, proxies=proxies, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.json()


def is_default(rate):
    """是否为交易所固定的默认基准费率（不是真实供需，不该当成机会）。"""
    return abs(rate - HL_DEFAULT_HOURLY) <= HL_DEFAULT_HOURLY * HL_DEFAULT_TOL


def hourly_to_apr(rate):
    return rate * 24 * 365


def fetch_funding_history(coin, days=30, now_ms=None):
    """取最近 days 天的每小时资金费率，返回 ([{'t': 毫秒, 'rate': 单小时费率}], 说明)。失败返回 (None, 说明)。
    分页：接口从 startTime 往后给，每页最多 500 条，用最后一条的时间 +1 做下一页起点。"""
    now_ms = now_ms or int(time.time() * 1000)
    start = now_ms - int(days * 86400 * 1000)
    out, cursor, pages = [], start, 0
    with _LOCK:
        try:
            while pages < MAX_PAGES:
                page = _post({"type": "fundingHistory", "coin": coin, "startTime": cursor, "endTime": now_ms})
                pages += 1
                if not page:
                    break
                out.extend(page)
                last = page[-1]["time"]
                if last <= cursor or len(page) < PAGE_LIMIT:
                    break
                cursor = last + 1
                time.sleep(0.5)                       # 友好一点，不连续猛打
        except Exception as e:  # noqa: BLE001
            return None, f"HL {coin}: {type(e).__name__}: {str(e)[:120]}"
    if not out:
        return None, f"HL {coin} 返回空"
    seen, rows = set(), []
    for r in sorted(out, key=lambda x: x["time"]):
        if r["time"] in seen:
            continue
        seen.add(r["time"])
        rows.append({"t": int(r["time"]), "rate": float(r["fundingRate"])})
    if len(rows) < 24:
        return None, f"HL {coin} 只有 {len(rows)} 条"
    return rows, f"ok（{pages} 页，{len(rows)} 条，覆盖 {(rows[-1]['t'] - rows[0]['t']) / 86400000:.1f} 天）"


# ---------------- 全市场当前快照（并入资金费率榜用）----------------
EXCHANGE_ID = "hyperliquid"
SNAPSHOT_TIMEOUT = 25


def to_base(name, other_bases=None):
    """Hyperliquid 币名 → 其他交易所常用的基础币名。
    HL 的千倍币叫 kPEPE / kBONK（k 前缀 + 大写），okx、gate 多数叫 PEPE / BONK，bitget 有的叫 1000BONK。
    other_bases：其他交易所已出现的基础币名集合；给了就**只在命中的写法里选**（先原名、再去 k、再 1000 前缀），
    都不命中就返回原名（保证不会把两个不同的币错并到一起）。
    实测 2026-12-14：179 个在线币里 141 个三家都对得上，36 个只有部分所有，2 个三家都没有。"""
    cands = [name]
    if len(name) > 1 and name[0] == "k" and name[1].isupper():
        b = name[1:]
        cands += [b, "1000" + b]
    if other_bases:
        for c in cands:
            if c in other_bases:
                return c
        return name
    return cands[1] if len(cands) > 1 else name


def fetch_snapshot(other_bases=None):
    """一次请求取 Hyperliquid 全部在线币的当前费率、成交额、持仓量，整理成与 funding.normalize_one 同结构的行。
    返回 (rows, 说明)；失败返回 (None, 说明)。**不用 ccxt，不增加 load_markets。**
    行的额外字段：vlm_usd（24h 成交额）、oi_usd（持仓量，按标记价折美元）、hl_name（HL 原始币名）、no_spot=True（HL 没有现货腿）。"""
    with _LOCK:
        try:
            d = _post({"type": "metaAndAssetCtxs"}, timeout=SNAPSHOT_TIMEOUT)
        except Exception as e:  # noqa: BLE001
            return None, f"HL 快照: {type(e).__name__}: {str(e)[:120]}"
    try:
        uni, ctxs = d[0]["universe"], d[1]
    except Exception as e:  # noqa: BLE001
        return None, f"HL 快照结构异常: {type(e).__name__}"
    now_ms = int(time.time() * 1000)
    # HL 每小时整点结算：下一次结算时间 = 下一个整点
    next_ts = (now_ms // 3600000 + 1) * 3600000
    by_base = {}                                   # 基础币名 → 行；撞名时留成交额大的
    for u, c in zip(uni, ctxs):
        if u.get("isDelisted"):
            continue
        try:
            rate = float(c.get("funding"))
        except (TypeError, ValueError):
            continue
        name = u["name"]
        base = to_base(name, other_bases)
        try:
            px = float(c.get("markPx") or 0.0)
        except ValueError:
            px = 0.0
        try:
            oi = float(c.get("openInterest") or 0.0) * px
        except ValueError:
            oi = 0.0
        try:
            vlm = float(c.get("dayNtlVlm") or 0.0)
        except ValueError:
            vlm = 0.0
        row = {
            "exchange": EXCHANGE_ID, "symbol": f"{base}/USDC:USDC", "base": base, "hl_name": name,
            "rate": rate, "interval_h": 1.0, "interval_known": True,
            "apr": hourly_to_apr(rate), "is_default": is_default(rate),
            "next_ts": next_ts, "mark": px,
            "vlm_usd": vlm, "oi_usd": oi, "no_spot": True, "age_sec": 0,
        }
        prev = by_base.get(base)
        if prev is None or vlm > prev["vlm_usd"]:  # 两个 HL 币映射到同一个名字：只保留成交额大的，榜单里不重复
            by_base[base] = row
    rows = list(by_base.values())
    if not rows:
        return None, "HL 快照返回 0 条"
    return rows, f"ok（{len(rows)} 个在线币）"
