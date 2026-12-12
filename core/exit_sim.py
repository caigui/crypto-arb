"""平仓规则回放：跨所双永续（Hyperliquid 每小时 vs 对手所 8 小时），按小时推进，逐条套用平仓规则。

规则出处：VOOI 开源范例 vooi-funding-bot-example 的 docs/STRATEGY.md（只借思路，参数全部可调、并按我们数据的量级重设默认值）。
这里用自己的话实现，不是代码搬运。

口径（重要，写进笔记）：
  · 一条腿在 Hyperliquid（费率每小时结算，rate_h），另一条腿在 okx/gate/bitget（每 8 小时结算，rate_8h）。
  · 做空费率高的一边、做多费率低的一边。每小时收益 = 空腿费率 − 多腿费率（在各自结算时点记账，不摊平）。
  · 规则判断用"小时年化"：HL 用当小时费率*24*365；对手所用"当前生效那一档"的 rate_8h/8*24*365。
  · 方向在开仓时选定后固定，不中途翻。
  · 成本 = 开仓+平仓共 4 次吃单/挂单手续费 + 固定滑点；Hyperliquid 手续费未核对，用公开档位并标注。
"""
from dataclasses import dataclass, field, asdict

HOURS_Y = 24 * 365


@dataclass
class Rules:
    # —— 开仓条件 ——
    open_min_apr: float = 0.15          # 开仓要求的"价差小时年化"下限（VOOI 默认 70%，我们数据量级小，默认 15%）
    open_need_stable: bool = True       # 开仓前的 24 小时均值也要达到门槛的一半（不追瞬时尖峰；VOOI 的 apr_24h/apr_7d 一致性思路）
    # —— 平仓规则（按固定顺序判断，先命中先平）——
    stop_loss_pct: float = 0.02         # ① 硬止损：累计净值 < -(止损% × 名义本金) 立刻平，不看最短持有
    max_hold_h: int = 96                # ② 最长持有小时
    min_hold_h: int = 12                # ③ 最短持有：之内只触发 ①② ，其余软规则不生效
    neg_window: int = 6                 # ④ 价差年化连续 N 小时都低于 neg_floor → 转负，平
    neg_floor: float = -0.10
    decl_window: int = 6                # ⑤ 价差年化连续 N+1 个读数严格下降 → 趋势向下，平
    low_window: int = 12                # ⑥ 价差年化连续 N 小时都低于 low_apr → 费率衰减，平
    low_apr: float = 0.05
    breakeven_mute: bool = True         # 已经赚回摩擦成本（×1.5）之后，⑥ 不再触发（VOOI 同款）
    cooldown_after_losses: int = 2      # 连亏 N 次后冷静
    cooldown_h: int = 48
    enabled: dict = field(default_factory=lambda: {"stop": True, "max_hold": True, "neg": True, "decl": True, "low": True})


def _friction(notional, fee_hl, fee_other, slip):
    """开仓 + 平仓，两条腿各两次：4 笔成交的手续费 + 固定滑点（占名义本金比例，开平各算一次）。"""
    return notional * (2 * fee_hl + 2 * fee_other + 2 * slip)


def build_hourly(hl_rows, other_rows, other_interval_h=8):
    """把两边费率对齐到小时轴。返回按时间升序的列表：
    [{'t': 毫秒(整点), 'hl': HL 当小时费率, 'ot_pay': 该小时对手所实际结算的费率(没结算为 0), 'ot_hr_apr': 对手所当前档位折成的小时年化}]
    对手所只在结算那一小时记账；ot_hr_apr 取"最近一次已发生的那档"，这样判断规则时不会偷看未来。"""
    HOUR = 3600 * 1000
    hl = {(r["t"] // HOUR) * HOUR: r["rate"] for r in hl_rows}
    ot = {}
    for r in other_rows:
        ot[(r["t"] // HOUR) * HOUR] = r["rate"]
    if not hl or not ot:
        return []
    t0 = max(min(hl), min(ot)); t1 = min(max(hl), max(ot))
    out, last_ot = [], None
    t = t0
    while t <= t1:
        pay = ot.get(t, 0.0)
        if t in ot:
            last_ot = ot[t]
        if t in hl and last_ot is not None:
            out.append({"t": t, "hl": hl[t], "ot_pay": pay,
                        "ot_hr_apr": last_ot / other_interval_h * HOURS_Y})
        t += HOUR
    return out


def replay(hourly, notional=10_000.0, rules=None, fee_hl=0.00045, fee_other=0.0005, slip=0.0002, other_interval_h=8):
    """逐小时回放。fee_*：单边吃单费率；slip：每次成交的固定滑点。返回 dict（含逐笔交易、逐小时曲线、规则命中统计）。"""
    r = rules or Rules()
    friction = _friction(notional, fee_hl, fee_other, slip)
    trades, curve = [], []
    pos = None
    losses, cool_until = 0, -1
    spread_hist = []                       # 逐小时"HL空-对手所多"的小时年化价差（方向 +1）
    for i, h in enumerate(hourly):
        hl_apr = h["hl"] * HOURS_Y
        sp_apr = hl_apr - h["ot_hr_apr"]   # 方向 +1：HL 空、对手所多；方向 -1 = 反号
        prev_hist = list(spread_hist[-24:])          # 稳定性只看"这一小时之前"的 24 个读数，不含当前读数本身
        spread_hist.append(sp_apr)
        # —— 已持仓：先记账，再判断平仓 ——
        if pos:
            d = pos["dir"]
            gain = d * (h["hl"] - h["ot_pay"]) * notional     # 当小时到账：HL 每小时都有；对手所只在结算那小时
            pos["gain"] += gain
            pos["held"] += 1
            pos["apr_hist"].append(d * sp_apr)
            net = pos["gain"] - friction
            apr_now = d * sp_apr
            reason = None
            if r.enabled["stop"] and net < -(r.stop_loss_pct * notional):
                reason = "stop_loss"
            elif r.enabled["max_hold"] and pos["held"] >= r.max_hold_h:
                reason = "max_hold"
            elif pos["held"] >= r.min_hold_h:
                hist = pos["apr_hist"]
                be = pos["gain"] >= friction * 1.5
                if r.enabled["neg"] and len(hist) >= r.neg_window and all(x < r.neg_floor for x in hist[-r.neg_window:]):
                    reason = "negative"
                elif r.enabled["decl"] and len(hist) >= r.decl_window + 1 and all(hist[-k] < hist[-k - 1] for k in range(1, r.decl_window + 1)):
                    reason = "declining"
                elif r.enabled["low"] and len(hist) >= r.low_window and all(x < r.low_apr for x in hist[-r.low_window:]) and not (r.breakeven_mute and be):
                    reason = "low_apr"
            if reason:
                trades.append({"open_t": pos["open_t"], "close_t": h["t"], "dir": d, "held_h": pos["held"],
                               "gross": round(pos["gain"], 2), "friction": round(friction, 2), "net": round(pos["gain"] - friction, 2),
                               "reason": reason, "open_apr": round(pos["open_apr"], 4)})
                losses = losses + 1 if (pos["gain"] - friction) < 0 else 0
                if r.cooldown_after_losses and losses >= r.cooldown_after_losses:
                    cool_until = i + r.cooldown_h; losses = 0
                pos = None
        # —— 空仓：判断开仓 ——
        if pos is None and i >= cool_until and i >= 24:
            for d in (1, -1):
                a = d * sp_apr
                recent = [d * x for x in prev_hist]
                # 稳定：之前 24 小时均值也要达到开仓门槛的一半（原来只要 >0，被当前尖峰带过关）
                ok = a >= r.open_min_apr and (not r.open_need_stable or (sum(recent) / len(recent)) >= r.open_min_apr * 0.5)
                if ok:
                    pos = {"dir": d, "open_t": h["t"], "gain": 0.0, "held": 0, "apr_hist": [a], "open_apr": a}
                    break
        realized = sum(t["net"] for t in trades)
        curve.append({"t": h["t"], "equity": round(realized + ((pos["gain"] - friction) if pos else 0.0), 2), "in_pos": bool(pos)})
    if pos:                                   # 回放结束仍持仓：按当前价平掉，标记 end
        trades.append({"open_t": pos["open_t"], "close_t": hourly[-1]["t"], "dir": pos["dir"], "held_h": pos["held"],
                       "gross": round(pos["gain"], 2), "friction": round(friction, 2), "net": round(pos["gain"] - friction, 2),
                       "reason": "end_of_data", "open_apr": round(pos["open_apr"], 4)})
    by_reason = {}
    for t in trades:
        b = by_reason.setdefault(t["reason"], {"n": 0, "net": 0.0})
        b["n"] += 1; b["net"] = round(b["net"] + t["net"], 2)
    hours = len(hourly)
    in_pos_h = sum(1 for c in curve if c["in_pos"])
    return {"n_hours": hours, "in_position_hours": in_pos_h, "friction_per_trade": round(friction, 2),
            "n_trades": len(trades), "total_net": round(sum(t["net"] for t in trades), 2),
            "total_gross": round(sum(t["gross"] for t in trades), 2),
            "wins": sum(1 for t in trades if t["net"] > 0), "by_reason": by_reason,
            "trades": trades, "curve": curve, "rules": asdict(r)}


def hold_forever(hourly, notional=10_000.0, fee_hl=0.00045, fee_other=0.0005, slip=0.0002, direction=None):
    """对照组：第 25 小时开仓、一直拿到结束（不设任何平仓规则）。direction=None 时取开仓那一刻价差为正的方向。"""
    if len(hourly) < 26:
        return None
    friction = _friction(notional, fee_hl, fee_other, slip)
    h0 = hourly[24]
    sp0 = h0["hl"] * HOURS_Y - h0["ot_hr_apr"]
    d = direction or (1 if sp0 >= 0 else -1)
    gain = sum(d * (h["hl"] - h["ot_pay"]) * notional for h in hourly[25:])
    return {"dir": d, "gross": round(gain, 2), "friction": round(friction, 2), "net": round(gain - friction, 2), "hours": len(hourly) - 25}


# ---------------- 页面用：门槛扫描 / 回本表 ----------------
SWEEP_THRESHOLDS = [0.05, 0.10, 0.15, 0.20, 0.30, 0.50, 0.80, 1.20]


def spread_stats(hourly):
    """价差序列（HL 小时年化 − 对手所档位折算的小时年化）的概况：均值、最大/最小、≥15% 的小时占比。"""
    sp = [h["hl"] * HOURS_Y - h["ot_hr_apr"] for h in hourly]
    if not sp:
        return None
    ge = sum(1 for x in sp if abs(x) >= 0.15)
    return {"n": len(sp), "mean": sum(sp) / len(sp), "max": max(sp), "min": min(sp),
            "ge15_hours": ge, "ge15_ratio": ge / len(sp)}


def sweep_thresholds(hourly, notional=10_000.0, fee_hl=0.00045, fee_other=0.0005, slip=0.0002,
                     thresholds=None, max_hold_h=720):
    """对同一段数据，逐个开仓门槛回放。返回 [{'th','n_trades','net','gross','wins'}]。
    其余平仓规则用默认值；最长持有放宽到 720 小时，避免"4 天强制平仓"人为卡死回本，结论更公平。"""
    out = []
    for th in (thresholds or SWEEP_THRESHOLDS):
        r = replay(hourly, notional=notional, rules=Rules(open_min_apr=th, max_hold_h=max_hold_h),
                   fee_hl=fee_hl, fee_other=fee_other, slip=slip)
        out.append({"th": th, "n_trades": r["n_trades"], "net": r["total_net"], "gross": r["total_gross"], "wins": r["wins"]})
    return out


def payback_table(notional=10_000.0, fee_hl=0.00045, fee_other=0.0005, slip=0.0002, aprs=None):
    """回本表：价差年化 X% 时，要持有多少天才能赚回一次开平仓的摩擦（纯公式，不用回放）。"""
    fr = _friction(notional, fee_hl, fee_other, slip)
    rows = []
    for a in (aprs or [0.03, 0.05, 0.10, 0.15, 0.20, 0.30, 0.50, 0.80, 1.20]):
        per_day = notional * a / 365.0
        rows.append({"apr": a, "per_day": round(per_day, 3), "days": round(fr / per_day, 1)})
    return {"friction": round(fr, 2), "friction_pct": fr / notional, "rows": rows}
