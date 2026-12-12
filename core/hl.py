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
