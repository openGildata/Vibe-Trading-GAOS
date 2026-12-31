"""绩效指标：全部由引擎真实数字计算，LLM 永不接触。"""
import math


def compute(curve: list[dict], trades: list[dict], init_cash: float) -> dict:
    # 只剔除「无数据」的点（None/NaN）：净值归零是真实的爆仓结果，必须留在序列里
    eq = [v for v in (p.get("equity") for p in curve) if v is not None and v == v]
    bench = [v for v in (p.get("bench") for p in curve) if v is not None and v == v]
    n = len(eq)
    if n == 0 or init_cash <= 0:
        return {"error": "无有效净值数据"}

    total_return = eq[-1] / init_cash - 1
    annual = (eq[-1] / init_cash) ** (252 / max(n, 1)) - 1 if n > 0 else 0.0

    rets = [eq[i] / eq[i - 1] - 1 for i in range(1, n) if eq[i - 1] > 0]
    mean = sum(rets) / len(rets) if rets else 0.0
    std = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets)) if len(rets) > 1 else 0.0
    sharpe = (mean / std) * math.sqrt(252) if std > 0 else 0.0
    # 索提诺：下行偏差（目标 0）
    downside = math.sqrt(sum(min(r, 0.0) ** 2 for r in rets) / len(rets)) if rets else 0.0
    sortino = (mean / downside) * math.sqrt(252) if downside > 0 else 0.0

    peak, max_dd = eq[0], 0.0
    for v in eq:
        peak = max(peak, v)
        if peak > 0:                                          # 峰值为 0（全损）时无回撤可算
            max_dd = min(max_dd, v / peak - 1)

    bench_return = (bench[-1] / bench[0] - 1) if len(bench) >= 2 and bench[0] else None
    bench_annual = (((bench[-1] / bench[0]) ** (252 / max(n, 1)) - 1)
                    if len(bench) >= 2 and bench[0] else None)
    calmar = (annual / abs(max_dd)) if max_dd < 0 else None

    sells = [t for t in trades if t["side"] == "sell"]
    wins = [t for t in sells if t.get("pnl_sign") == "win"]
    win_rate = len(wins) / len(sells) if sells else None

    return {
        "total_return": round(total_return * 100, 2),
        "annual_return": round(annual * 100, 2),
        "max_drawdown": round(max_dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "calmar": round(calmar, 2) if calmar is not None else None,
        "n_trades": len(trades),
        "n_days": n,
        "final_equity": round(eq[-1], 2),
        "bench_return": round(bench_return * 100, 2) if bench_return is not None else None,
        "bench_annual": round(bench_annual * 100, 2) if bench_annual is not None else None,
        "win_rate": round(win_rate * 100, 1) if win_rate is not None else None,
        "excess_return": round((total_return - bench_return) * 100, 2)
                          if bench_return is not None else None,
    }
