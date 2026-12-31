"""回测引擎行为 + 绩效指标。纯单元：合成行情直接喂引擎，不连库不出网。

覆盖：
1. 指标计算（metrics.compute）：收益/年化/回撤/夏普/索提诺、胜率、基准字段、空数据报错、
   净值归零日计入序列、峰值为 0 不除零、None/NaN 点剔除。
2. 引擎撮合记录：真实委托量 vs 成交量（涨跌停近似撮合）、每日持仓快照。
3. 影子盘 extra_codes：池外存量持仓按收盘价估值、可卖不可买、不进横截面；
   纯回测（无 extra_codes）对未知标的照旧拒绝。
4. history() 窗口对齐：当日缺行情的标的仍保留已知历史 bar，有行情的标的照旧排除当日。
5. 停牌/退市估值口径：当日无行情按最近一根有效收盘价，从未有过行情才退回成本价。
"""
from types import SimpleNamespace

from app.engine.backtest import BacktestEngine
from app.engine.sdk import Position
from app.engine import metrics


def _row(day, close):
    return {"date": day, "close": close, "pre_close": close, "open": close,
            "high": close, "low": close, "volume": 1000, "pct_chg": 0,
            "suspended": "否"}


# ── 绩效指标 ───────────────────────────────────────────────────
def test_metrics_basic_returns_drawdown_sharpe():
    curve = [{"date": "20250102", "equity": 100, "bench": 100},
             {"date": "20250103", "equity": 120, "bench": 110},
             {"date": "20250106", "equity": 90, "bench": 105},
             {"date": "20250107", "equity": 130, "bench": 120}]
    m = metrics.compute(curve, [], 100)
    assert m["total_return"] == 30.0                       # 130/100 - 1
    assert m["max_drawdown"] == -25.0                      # 90/120 - 1
    assert m["n_days"] == 4
    assert m["final_equity"] == 130
    assert m["sharpe"] > 0                                 # 4 段收益有波动
    assert m["calmar"] is not None                         # annual / |dd|
    assert m["bench_return"] == 20.0                       # 120/100 - 1
    assert m["excess_return"] == 10.0                      # 30 - 20
    assert m["sortino"] is not None


def test_metrics_win_rate_from_sells_only():
    trades = [{"side": "sell", "pnl_sign": "win"},
              {"side": "sell", "pnl_sign": "win"},
              {"side": "sell", "pnl_sign": "loss"},
              {"side": "buy"}]
    m = metrics.compute([{"equity": 100}, {"equity": 110}], trades, 100)
    assert m["win_rate"] == 66.7
    assert m["n_trades"] == 4


def test_metrics_without_bench_fields_are_none():
    m = metrics.compute([{"equity": 100}, {"equity": 105}], [], 100)
    assert m["bench_return"] is None
    assert m["bench_annual"] is None
    assert m["excess_return"] is None
    assert m["win_rate"] is None


def test_metrics_rejects_empty_curve_or_bad_cash():
    assert "error" in metrics.compute([], [], 100)
    assert "error" in metrics.compute([{"equity": 100}], [], 0)


def test_metrics_flat_curve_zero_risk_ratios():
    curve = [{"equity": 100} for _ in range(5)]
    m = metrics.compute(curve, [], 100)
    assert m["sharpe"] == 0.0
    assert m["max_drawdown"] == 0.0
    assert m["calmar"] is None                             # 无回撤不除零


# ── 引擎：委托与每日持仓快照 ───────────────────────────────────
def test_engine_records_real_order_and_daily_holdings():
    dates = ["20250102", "20250103"]

    def handle(ctx, _bars):
        if ctx.today == dates[0]:
            ctx._engine.order_shares("000001.SZ", 1000)

    bars = {"000001.SZ": {d: _row(d, p) for d, p in zip(dates, [10.0, 11.0])}}
    engine = BacktestEngine(SimpleNamespace(handle_bar=handle), ["000001.SZ"],
                            bars, {dates[0]: 100, dates[1]: 101}, dates, 5000)
    result = engine.run()
    trade = result["trades"][0]
    assert trade["order_qty"] == 1000
    assert trade["decision_price"] == 10.0
    assert trade["shares"] < trade["order_qty"]             # 手续费吃掉部分股数
    assert len(result["position_snapshots"]) == 2          # 每日收盘持仓快照
    assert result["position_snapshots"][0]["positions"][0]["weight"] > 0


# ── 引擎：ctx.day_index（跨补跑稳定的调仓口径） ───────────────────
def test_day_index_counts_trading_days_from_zero():
    """day_index 是本次运行区间的交易日序号（0 起），逐日递增且与日期一一对应。"""
    dates = ["20250102", "20250103", "20250106", "20250107"]
    seen = []

    def handle(ctx, _bars):
        seen.append((ctx.today, ctx.day_index))

    bars = {"000001.SZ": {d: _row(d, 10.0) for d in dates}}
    BacktestEngine(SimpleNamespace(handle_bar=handle), ["000001.SZ"],
                   bars, {d: 100 for d in dates}, dates, 5000).run()
    assert seen == list(zip(dates, range(len(dates)))), seen


def test_day_index_is_zero_during_initialize():
    """initialize(ctx) 在主循环之前调用，此时 day_index 必须是确定的 0 而非未定义。"""
    dates = ["20250102", "20250103"]
    seen = {}

    def init(ctx):
        seen["init"] = ctx.day_index

    bars = {"000001.SZ": {d: _row(d, 10.0) for d in dates}}
    BacktestEngine(SimpleNamespace(initialize=init, handle_bar=lambda c, b: None),
                   ["000001.SZ"], bars, {d: 100 for d in dates}, dates, 5000).run()
    assert seen["init"] == 0


def test_day_index_base_shifts_sequence_for_shadow_continuity():
    """影子盘用 day_index_base 把序号接到上次补跑的末尾，而不是每次从 0 重来。"""
    dates = ["20250106", "20250107"]
    seen = []

    def handle(ctx, _bars):
        seen.append(ctx.day_index)

    bars = {"000001.SZ": {d: _row(d, 10.0) for d in dates}}
    eng = BacktestEngine(SimpleNamespace(handle_bar=handle), ["000001.SZ"],
                         bars, {d: 100 for d in dates}, dates, 5000)
    eng.day_index_base = 7
    eng.run()
    assert seen == [7, 8], seen


def test_day_index_schedule_identical_across_batch_and_split_runs():
    """`day_index % N == 0` 的调仓日在「一次跑 6 天」与「分两段跑（第二段接 base）」
    下必须完全一致——这是替代模块级自增计数器的根据：计数器分段跑会归零，
    day_index 分段跑不会。"""
    dates = ["20250102", "20250103", "20250106", "20250107", "20250108", "20250109"]
    bars = {"000001.SZ": {d: _row(d, 10.0) for d in dates}}
    bench = {d: 100 for d in dates}

    def make(rebalance_days, hits):
        def handle(ctx, _b):
            if ctx.day_index % rebalance_days == 0:
                hits.append(ctx.today)
        return SimpleNamespace(handle_bar=handle)

    batch_hits = []
    BacktestEngine(make(3, batch_hits), ["000001.SZ"], bars, bench, dates, 5000).run()

    split_hits = []
    BacktestEngine(make(3, split_hits), ["000001.SZ"], bars, bench,
                   dates[:2], 5000).run()
    eng2 = BacktestEngine(make(3, split_hits), ["000001.SZ"], bars, bench,
                          dates[2:], 5000)
    eng2.day_index_base = 2
    eng2.run()

    assert batch_hits == [dates[0], dates[3]], batch_hits
    assert split_hits == batch_hits, f"分段跑调仓日 {split_hits} != 批量 {batch_hits}"


# ── 引擎：ETF 卖出免印花税 ─────────────────────────────────────
def test_etf_sell_exempt_from_stamp_tax():
    """场内基金（ETF/LOF）卖出不收印花税：同价位同股数，ETF 回款恰好多出印花税额。"""
    def _sell_all(code):
        dates = ["20250102", "20250103"]

        def handle(ctx, _bars):
            eng = ctx._engine
            if ctx.today == dates[0]:
                eng.order_shares(code, 1000)
            else:
                eng.order_shares(code, -10000)

        bars = {code: {d: _row(d, 10.0) for d in dates}}
        engine = BacktestEngine(SimpleNamespace(handle_bar=handle), [code],
                                bars, {dates[0]: 100, dates[1]: 101}, dates, 5000)
        engine.run()
        return engine.portfolio.cash

    cash_stock = _sell_all("000001.SZ")
    cash_etf = _sell_all("510300.SH")
    assert cash_etf > cash_stock
    # 差额 = 卖出市值 × 印花税率（其余费用两边一致）
    assert abs((cash_etf - cash_stock) - 400 * 9.99 * 0.0005) < 1e-6


# ── 引擎：影子盘 extra_codes（池外存量持仓） ────────────────────
class _ExtraCodes:
    dates = ["20260105", "20260106"]

    def _bars(self):
        bars = {"600000.SH": {d: _row(d, p) for d, p in zip(self.dates, [10.0, 11.0])},
                "000001.SZ": {d: _row(d, p) for d, p in zip(self.dates, [20.0, 21.0])}}
        bench = {d: 4000.0 + i for i, d in enumerate(self.dates)}
        return bars, bench


def test_legacy_holding_valued_sold_and_excluded_from_cross_section():
    tc = _ExtraCodes()
    bars, bench = tc._bars()
    seen = {}

    def handle(ctx, _bars):
        seen[ctx.today] = sorted(ctx.cross_section().keys())
        if ctx.today == tc.dates[0]:
            ctx._engine.order_shares("000001.SZ", 100)     # 池外买入：应被拒
        if ctx.today == tc.dates[1]:
            ctx._engine.order_shares("000001.SZ", -1000)   # 池外清仓：应放行

    engine = BacktestEngine(SimpleNamespace(handle_bar=handle), ["600000.SH"], bars,
                            bench, tc.dates, 10_000.0, extra_codes=["000001.SZ"])
    engine.portfolio.cash = 5_000.0
    engine.portfolio.positions["000001.SZ"] = Position(shares=1000, avg_cost=10.0)
    result = engine.run()
    assert result.get("error") is None
    # 横截面只含候选池标的（两个交易日均是）
    assert seen[tc.dates[0]] == ["600000.SH"]
    assert seen[tc.dates[1]] == ["600000.SH"]
    # 首日净值：存量持仓按当日收盘价 20 估值（而非成本价 10）
    assert abs(result["equity_curve"][0]["equity"] - (5_000.0 + 1000 * 20.0)) < 1e-6
    # 仅 1 笔成交（次日清仓），池外买入被拒
    assert [t["side"] for t in result["trades"]] == ["sell"]
    assert result["trades"][0]["shares"] == 1000
    assert engine.portfolio.positions["000001.SZ"].shares == 0
    assert engine.portfolio.holdings() == {}
    # 次日清仓后净值 = 现金
    assert abs(result["equity_curve"][1]["equity"] - engine.portfolio.cash) < 1


def test_plain_backtest_unchanged_for_unknown_code():
    tc = _ExtraCodes()
    bars, bench = tc._bars()

    def handle(ctx, _bars):
        ctx._engine.order_shares("000001.SZ", -1000)       # 未持有且不在池：照旧拒绝

    engine = BacktestEngine(SimpleNamespace(handle_bar=handle), ["600000.SH"],
                            bars, bench, tc.dates, 10_000.0)
    result = engine.run()
    assert result["trades"] == []
    assert "标的不在股票池" in "\n".join(result["logs"])


# ── 引擎：停牌/退市标的的估值口径 ──────────────────────────────
def test_holding_without_quote_today_valued_at_last_valid_close():
    """当日无行情的持仓按最近一根有效收盘价估值，不退回成本价。

    退回成本价会让停牌股永久冻结在买入价、退市股永不减记 → 净值虚高，
    且虚高的总资产会污染 order_target_percent 的仓位口径。
    """
    dates = ["20260105", "20260106", "20260107"]
    bars = {"600000.SH": {d: _row(d, p) for d, p in zip(dates, [10.0, 11.0, 12.0])},
            # 000001.SZ 仅首日有行情（收盘 20），此后停牌/退市无 bar
            "000001.SZ": {dates[0]: _row(dates[0], 20.0)}}
    engine = BacktestEngine(SimpleNamespace(handle_bar=lambda ctx, _b: None),
                            ["600000.SH"], bars, {d: 4000.0 for d in dates}, dates,
                            0.0, extra_codes=["000001.SZ"])
    # 成本价 10 与最近收盘价 20 刻意拉开：退回成本价会每天少算 1 万
    engine.portfolio.positions["000001.SZ"] = Position(shares=1000, avg_cost=10.0)
    result = engine.run()

    assert result.get("error") is None
    assert [p["equity"] for p in result["equity_curve"]] == [20_000.0] * 3
    assert engine.last_price("000001.SZ") == 20.0
    # 期末持仓快照（风险诊断输入）同口径
    snap = result["final_positions"][0]
    assert snap["price"] == 20.0 and snap["value"] == 20_000.0
    assert snap["weight"] == 1.0


def test_holding_never_quoted_in_window_falls_back_to_cost():
    """区间内从未有过有效行情的持仓仍按成本价——没有比成本更好的依据。"""
    dates = ["20260105", "20260106"]
    bars = {"600000.SH": {d: _row(d, 10.0) for d in dates}, "000001.SZ": {}}
    engine = BacktestEngine(SimpleNamespace(handle_bar=lambda ctx, _b: None),
                            ["600000.SH"], bars, {d: 4000.0 for d in dates}, dates,
                            0.0, extra_codes=["000001.SZ"])
    engine.portfolio.positions["000001.SZ"] = Position(shares=500, avg_cost=8.0)
    result = engine.run()

    assert engine.last_price("000001.SZ") is None
    assert [p["equity"] for p in result["equity_curve"]] == [4_000.0, 4_000.0]
    assert result["final_positions"][0]["price"] == 8.0


# ── 引擎：history() 窗口对齐 ────────────────────────────────────
def test_history_keeps_last_known_bar_when_code_has_no_quote_today():
    """当日无行情（停牌/缺数据）的标的，昨日起的历史仍是已知数据，不得被一并截掉；
    有行情的标的照旧排除当日，防未来函数口径不变。"""
    dates = ["20250102", "20250103", "20250106"]
    A, B = "600000.SH", "000001.SZ"
    bars = {A: {d: _row(d, c) for d, c in zip(dates, [10.0, 11.0, 12.0])},
            B: {dates[0]: _row(dates[0], 20.0), dates[2]: _row(dates[2], 22.0)}}   # B 次日缺行情
    seen = {}

    def handle(ctx, _bars):
        seen[ctx.today] = (ctx.history(B, 5, "close"), ctx.history(A, 5, "close"))

    engine = BacktestEngine(SimpleNamespace(handle_bar=handle), [A, B], bars,
                            {d: 100.0 for d in dates}, dates, 10_000.0)
    result = engine.run()
    assert result.get("error") is None
    assert seen[dates[0]] == ([], [])                            # 首日：无已知历史
    assert seen[dates[1]] == ([20.0], [10.0])                    # B 缺当日行情：已知 D1 收盘仍在窗口内
    assert seen[dates[2]] == ([20.0], [10.0, 11.0])              # 有行情：仍排除当日收盘


# ── 指标：净值缺失/归零 ─────────────────────────────────────────
def test_metrics_counts_zero_equity_day_as_real_point():
    """净值归零是真实交易结果（爆仓），不能被当成缺失点丢掉。"""
    curve = [{"date": "20250102", "equity": 100.0},
             {"date": "20250103", "equity": 0.0},
             {"date": "20250106", "equity": 0.0}]
    m = metrics.compute(curve, [], 100)
    assert m["n_days"] == 3
    assert m["final_equity"] == 0.0
    assert m["total_return"] == -100.0
    assert m["max_drawdown"] == -100.0
    assert m["annual_return"] == -100.0


def test_metrics_all_zero_equity_does_not_divide_by_peak_zero():
    curve = [{"date": f"2025010{i}", "equity": 0.0} for i in (2, 3, 6)]
    m = metrics.compute(curve, [], 100)
    assert m["n_days"] == 3
    assert m["total_return"] == -100.0
    assert m["max_drawdown"] == 0.0                              # 首点无前值，无回撤可算
    assert m["sharpe"] == 0.0
    assert m["calmar"] is None


def test_metrics_drops_missing_or_nan_equity_points():
    curve = [{"equity": 100.0}, {"equity": None}, {"equity": float("nan")}, {"equity": 110.0}]
    m = metrics.compute(curve, [], 100)
    assert m["n_days"] == 2
    assert m["final_equity"] == 110.0

