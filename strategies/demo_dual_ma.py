"""演示策略：贵州茅台 5/20 双均线全仓进出（也用作 Agent 的 few-shot 校准样例）。"""

STRATEGY_PARAMS = {
    "universe": ["600519.SH"],
    "short_window": 5,
    "long_window": 20,
}


def initialize(ctx):
    ctx.log("双均线策略启动: 短5/长20, 金叉买入, 死叉清仓")


def handle_bar(ctx, data):
    code = STRATEGY_PARAMS["universe"][0]
    s = ctx.history(code, STRATEGY_PARAMS["short_window"])
    l = ctx.history(code, STRATEGY_PARAMS["long_window"])
    if len(l) < STRATEGY_PARAMS["long_window"]:
        return
    ma_s = sum(s) / len(s)
    ma_l = sum(l) / len(l)
    holding = code in ctx.portfolio.holdings()
    if ma_s > ma_l and not holding:
        order_target_percent(ctx, code, 0.95)
    elif ma_s < ma_l and holding:
        order_target_percent(ctx, code, 0.0)
