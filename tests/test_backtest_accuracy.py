"""回测算法准确性：合成行情驱动的撮合精算 + 绩效指标独立重算。

两部分，都不出网：
  A 撮合精算 —— 用 tests/fixtures/market 的合成价格逐笔核算佣金/印花税/滑点/整手取整/
    成本摊薄，并从成交单独立重放现金与持仓，验证会计恒等式
    「现金 + Σ(持股数 × 当日收盘价) == 当日净值」在每个交易日成立。
    T+1、涨跌停、停牌拦截由快照中刻意构造的涨跌停日驱动。
  B 指标独立重算 —— 用 numpy 重新实现年化/夏普/索提诺/卡玛/最大回撤/胜率/
    超额收益，与被测 metrics.compute 逐字段比对；最大回撤另用 O(n²) 暴力法复核。

历史真实行情上发现、现由合成快照稳定复现的撮合缺陷（[D5] 涨跌停固定容差、[D6] ST 前视偏差、[D7] 北交所号段死条件）
均已修复，原 xfail 标记摘除并改写为常规回归用例；[D8] 经实测复核为误报，不改代码，
对应用例改为断言正确不变式。
"""
import math
from types import SimpleNamespace

import numpy as np
import pytest

from app.engine import metrics
from app.engine.backtest import (BOARD_LIMIT, COMMISSION, SLIPPAGE, STAMP_TAX,
                                 BacktestEngine, _board_limit_pct)
from app.engine.sdk import Position
from app.mcp_client import is_etf_code

# ── 涨跌停样本（不复权口径，生成器按交易所取整规则构造） ────────────────
# 688111.SH 金山办公 2024-09-30 收 +20.00%（科创板 20% 涨停）
LIMIT_UP_STAR = ("688111.SH", "20240930")
# 920001.BJ 纬达光电 2024-10-21 收 +30.00%（北交所 30% 涨停）
LIMIT_UP_BJ = ("920001.BJ", "20241021")
# 000001.SZ 平安银行 2024-02-21 收 +9.98%（主板 10% 涨停）
LIMIT_UP_MAIN = ("000001.SZ", "20240221")
# 002501.SZ 2024-02-05 收 -10.09%（主板 10% 跌停）
LIMIT_DOWN_MAIN = ("002501.SZ", "20240205")

LIMIT_PCT = {"600519.SH": 10.0, "000001.SZ": 10.0, "300750.SZ": 20.0,
             "688111.SH": 20.0, "510300.SH": 10.0, "002501.SZ": 10.0,
             "920001.BJ": 30.0}


def _meta(market, codes, rng):
    """从快照的证券简称列构造引擎 meta（ST 涨跌停判定与持仓名展示都依赖它）。"""
    out = {}
    for c in codes:
        df = market.load(c, rng, "raw")
        if "name" not in df.columns:
            continue
        s = df["name"].dropna()
        if len(s) and str(s.iloc[0]).lower() not in ("nan", "none"):
            out[c] = {"name": str(s.iloc[0])}
    return out


def _engine(market, codes, rng, strategy, cash=1_000_000.0, meta=None, tag="qfq",
            extra_codes=None):
    """strategy 可传策略模块（含 initialize）或裸 handle_bar 函数。"""
    bars = market.bars(codes, rng, tag)
    bench = market.bench(rng)
    dates = sorted(bench)
    mod = strategy if hasattr(strategy, "handle_bar") else SimpleNamespace(handle_bar=strategy)
    return BacktestEngine(mod, list(codes), bars, bench, dates, cash,
                          meta if meta is not None else _meta(market, codes, rng),
                          extra_codes=extra_codes)


def _replay(trades, prices_by_date, init_cash):
    """从成交单独立重放现金/持仓/净值——不复用引擎内部账本，是真正的第三方对账。

    trades 必须按引擎产生顺序传入（引擎逐日顺序 append，本身即时间序）；
    不能按 order_id 字符串排序，"…-10" 会排到 "…-2" 前面。
    """
    cash, pos = init_cash, {}
    curve = []
    ti = 0
    for date in sorted(prices_by_date):
        while ti < len(trades) and trades[ti]["date"] == date:
            t = trades[ti]
            fee = COMMISSION if is_etf_code(t["code"]) else COMMISSION + STAMP_TAX
            if t["side"] == "buy":
                cost = t["shares"] * t["price"] * (1 + COMMISSION)
                cash -= cost
                p = pos.setdefault(t["code"], [0, 0.0])
                p[1] = (p[1] * p[0] + cost) / (p[0] + t["shares"])
                p[0] += t["shares"]
            else:
                cash += t["shares"] * t["price"] * (1 - fee)
                pos[t["code"]][0] -= t["shares"]
            ti += 1
        px = prices_by_date[date]
        mv = sum(sh * px.get(c, avg) for c, (sh, avg) in pos.items() if sh > 0)
        curve.append({"date": date, "equity": cash + mv, "cash": cash})
    assert ti == len(trades), f"重放漏掉 {len(trades) - ti} 笔成交（成交日期不在行情日历里）"
    return curve


# ══ A. 撮合精算 ═════════════════════════════════════════════════
def test_buy_fill_price_fees_and_cash_exact(market):
    """买入：成交价 = round(收盘×1.001, 4)，成本 = 股数×价×(1+万2.5)，现金精确扣减。"""
    rng = market.R_YEAR
    day = "20240628"
    code = "600519.SH"
    close = float(market.load(code, rng, "qfq").set_index("date").loc[day, "close"])
    seen = {}

    def handle(ctx, _bars):
        if ctx.today == day:
            seen["t"] = ctx._engine.order_shares(code, 300)

    eng = _engine(market, [code], rng, handle, cash=1_000_000.0)
    eng.run()
    t = seen["t"]
    exp_price = round(close * (1 + SLIPPAGE), 4)
    exp_cost = 300 * exp_price * (1 + COMMISSION)
    assert t["price"] == pytest.approx(exp_price, abs=1e-12)
    assert t["shares"] == 300
    assert t["order_qty"] == 300
    assert t["decision_price"] == pytest.approx(close, abs=1e-12)
    assert t["value"] == pytest.approx(round(300 * exp_price, 2), abs=1e-9)
    assert eng.portfolio.cash == pytest.approx(1_000_000.0 - exp_cost, abs=1e-9)
    assert eng.portfolio.positions[code].avg_cost == pytest.approx(exp_cost / 300, abs=1e-12)


def test_buy_downsizes_to_affordable_round_lot(market):
    """资金不足时按整手（100 股）向下取整，且取整后必须买得起、余钱非负。

    用平安银行（¥10 级）而非茅台（¥1300 级）：茅台一手就要 13 万，
    小额资金会直接被拒成「资金不足」，测不到取整逻辑。
    """
    rng = market.R_YEAR
    day = "20240628"
    code = "000001.SZ"
    close = float(market.load(code, rng, "qfq").set_index("date").loc[day, "close"])
    price = round(close * (1 + SLIPPAGE), 4)
    cash = 5_000.0
    exp_shares = int(cash / (price * (1 + COMMISSION)) // 100) * 100
    assert exp_shares > 0, "样本资金应至少买得起一手，否则测不到取整"
    seen = {}

    def handle(ctx, _bars):
        if ctx.today == day:
            seen["t"] = ctx._engine.order_shares(code, 10_000)

    eng = _engine(market, [code], rng, handle, cash=cash)
    eng.run()
    t = seen["t"]
    assert t["shares"] == exp_shares
    assert t["order_qty"] == 10_000, "委托量必须留痕，不能被成交量覆盖"
    assert t["shares"] % 100 == 0
    assert t["shares"] < t["order_qty"]
    assert eng.portfolio.cash >= 0
    assert eng.portfolio.cash == pytest.approx(
        cash - exp_shares * price * (1 + COMMISSION), abs=1e-9)


def test_buy_rejected_when_not_even_one_lot_affordable(market):
    """连一手都买不起时必须整单拒绝（不得成交 0 股留下脏成交记录）。"""
    rng = market.R_YEAR
    code, day = "600519.SH", "20240628"
    seen = {}

    def handle(ctx, _bars):
        if ctx.today == day:
            seen["t"] = ctx._engine.order_shares(code, 10_000)
            seen["logs"] = list(ctx._engine.logs)

    eng = _engine(market, [code], rng, handle, cash=50_000.0)   # 茅台一手约 13.6 万
    res = eng.run()
    assert seen["t"] is None
    assert res["trades"] == [], "资金不足被拒后不得留下成交记录"
    assert any("资金不足" in m for m in seen["logs"])
    assert eng.portfolio.cash == pytest.approx(50_000.0, abs=1e-9)


@pytest.mark.parametrize("code,fee", [("600519.SH", COMMISSION + STAMP_TAX),
                                      ("510300.SH", COMMISSION)])
def test_sell_proceeds_and_stamp_tax_only_on_stocks(market, code, fee):
    """卖出回款 = 股数 × round(收盘×0.999,4) × (1-费率)。

    股票收 万2.5 佣金 + 万5 印花税，场内基金（ETF/LOF）只收佣金。
    两个标的用 parametrize 而非循环：ETF 无前复权快照，循环里 skip 会连股票那半一起跳掉。
    价格用不复权口径——本用例验的是费率，与复权无关，且 ETF 只有不复权快照。
    """
    rng = market.R_YEAR
    buy_day, sell_day = "20240627", "20240628"
    qty = 500
    close = float(market.load(code, rng, "raw").set_index("date").loc[sell_day, "close"])
    seen = {}

    def handle(ctx, _bars):
        if ctx.today == buy_day:
            seen["buy"] = ctx._engine.order_shares(code, qty)
        elif ctx.today == sell_day:
            seen["cash_before"] = ctx._engine.portfolio.cash
            seen["t"] = ctx._engine.order_shares(code, -qty)

    eng = _engine(market, [code], rng, handle, cash=1_000_000.0, tag="raw", meta={})
    eng.run()
    t = seen["t"]
    exp_price = round(close * (1 - SLIPPAGE), 4)
    assert seen["buy"]["shares"] == qty, "买入未足额成交，卖出对比失去意义"
    assert t["side"] == "sell" and t["shares"] == qty
    assert t["price"] == pytest.approx(exp_price, abs=1e-12)
    assert eng.portfolio.cash == pytest.approx(
        seen["cash_before"] + qty * exp_price * (1 - fee), abs=1e-9)
    assert is_etf_code(code) == (fee == COMMISSION)


def test_avg_cost_dilution_over_two_buys(market):
    """两次买入后持仓成本 = (成本1+成本2)/(股数1+股数2)，且成本含买入佣金。"""
    rng = market.R_YEAR
    code = "600519.SH"
    d = market.load(code, rng, "qfq").set_index("date")
    days = ["20240626", "20240627"]
    seen = {}

    def handle(ctx, _bars):
        if ctx.today in days:
            seen[ctx.today] = ctx._engine.order_shares(code, 200)

    eng = _engine(market, [code], rng, handle, cash=2_000_000.0)
    eng.run()
    costs = []
    for day in days:
        t = seen[day]
        assert t["price"] == pytest.approx(round(float(d.loc[day, "close"]) * 1.001, 4), abs=1e-12)
        costs.append(200 * t["price"] * (1 + COMMISSION))
    assert eng.portfolio.positions[code].shares == 400
    assert eng.portfolio.positions[code].avg_cost == pytest.approx(
        sum(costs) / 400, abs=1e-12)


def test_accounting_identity_holds_every_trading_day(market):
    """会计恒等式：现金 + Σ(持股 × 当日收盘) == 当日净值，242 个交易日逐日成立。

    净值由成交单独立重放得到（_replay 不复用引擎账本），因此这是对引擎
    现金/持仓/净值三条记录的一致性对账，任何一处漏记费用或错估值都会暴露。
    """
    rng = market.R_YEAR
    code = "600519.SH"
    src = (market.dir.parents[2] / "strategies" / "demo_dual_ma.py").read_text(encoding="utf-8")
    from app import runner
    mod = runner._load_strategy(src)
    eng = _engine(market, [code], rng, mod, cash=1_000_000.0)
    res = eng.run()
    assert res.get("error") is None, res.get("error")
    assert len(res["trades"]) > 0, "双均线策略在茅台 2024 全年应有成交"

    prices = {d: {code: r["close"]} for d, r in market.bars([code], rng, "qfq")[code].items()}
    replay = _replay(res["trades"], prices, 1_000_000.0)
    assert len(replay) == len(res["equity_curve"]) == 242
    worst_eq = worst_cash = 0.0
    for got, exp in zip(res["equity_curve"], replay):
        assert got["date"] == exp["date"]
        worst_eq = max(worst_eq, abs(got["equity"] - exp["equity"]))
        worst_cash = max(worst_cash, abs(got["cash"] - exp["cash"]))
        # 净值不得为负，且现金部分不得超过净值
        assert got["equity"] >= -1e-9 and got["cash"] <= got["equity"] + 0.01
    # 引擎把净值/现金 round 到 2 位小数落库，重放值不 round → 容差半个分位
    assert worst_cash <= 0.005, f"现金对账偏差 {worst_cash}"
    assert worst_eq <= 0.005, f"净值对账偏差 {worst_eq}"


def test_position_snapshot_weights_sum_to_invested_ratio(market):
    """每日持仓快照的权重之和必须等于 (净值-现金)/净值。"""
    rng = market.R_YEAR
    code = "600519.SH"
    seen = {}

    def handle(ctx, _bars):
        if ctx.today == "20240628":
            seen["t"] = ctx._engine.order_target_percent(code, 0.6)

    eng = _engine(market, [code], rng, handle, cash=1_000_000.0)
    res = eng.run()
    for point, snap in zip(res["equity_curve"], res["position_snapshots"]):
        w = sum(p["weight"] for p in snap["positions"])
        expect = (point["equity"] - point["cash"]) / point["equity"] if point["equity"] else 0.0
        assert w == pytest.approx(expect, abs=1e-4), f"{point['date']} 权重和 {w} != 仓位 {expect}"


def test_t_plus_1_blocks_same_day_sell(market):
    """T+1：当日买入当日卖出必被拒，次日可卖。"""
    rng = market.R_YEAR
    code = "600519.SH"
    d0, d1 = "20240627", "20240628"
    log = {}

    def handle(ctx, _bars):
        e = ctx._engine
        if ctx.today == d0:
            assert e.order_shares(code, 200) is not None
            log["same_day"] = e.order_shares(code, -200)
            log["reason"] = list(e.logs)
        elif ctx.today == d1:
            log["next_day"] = e.order_shares(code, -200)

    eng = _engine(market, [code], rng, handle, cash=1_000_000.0)
    eng.run()
    assert log["same_day"] is None, "T+1 当日卖出未被拦截"
    assert any("T+1 限制" in m for m in log["reason"])
    assert log["next_day"] is not None and log["next_day"]["shares"] == 200


@pytest.mark.parametrize("code,day", [LIMIT_UP_STAR, LIMIT_UP_BJ, LIMIT_UP_MAIN])
def test_real_limit_up_day_blocks_buy(market, code, day):
    """构造的涨停日必须拒买：科创板 +20.00% / 北交所 +30.00% / 主板 +9.98%。"""
    rng = market.R_YEAR
    rows = market.load(code, rng, "raw").set_index("date")
    pct = (float(rows.loc[day, "close"]) / float(rows.loc[day, "pre_close"]) - 1) * 100
    assert pct >= LIMIT_PCT[code] - 0.15, f"{code} {day} 实测涨幅 {pct:.2f}% 不构成涨停样本"
    seen = {}

    def handle(ctx, _bars):
        if ctx.today == day:
            seen["t"] = ctx._engine.order_shares(code, 100)
            seen["logs"] = list(ctx._engine.logs)

    eng = _engine(market, [code], rng, handle, cash=5_000_000.0)
    eng.run()
    assert seen["t"] is None, f"{code} {day} 涨停日买入未被拦截"
    assert any("涨停不可买" in m for m in seen["logs"])


def test_real_limit_down_day_blocks_sell(market):
    """构造的跌停日必须拒卖：002501.SZ 2024-02-05 收 -10.09%（10% 板口径）。

    meta 传空 → 按板块口径 10% 判定，避免与 [D6] 的 ST 前视偏差混在一起：
    本用例要验的是跌停拦截机制本身，不是 ST 档位。
    """
    rng = market.R_YEAR
    code, day = LIMIT_DOWN_MAIN
    buy_day = "20240131"
    seen = {}

    def handle(ctx, _bars):
        e = ctx._engine
        if ctx.today == buy_day:
            assert e.order_shares(code, 5000)
        if ctx.today == day:
            seen["t"] = e.order_shares(code, -5000)
            seen["logs"] = list(e.logs)

    eng = _engine(market, [code], rng, handle, cash=1_000_000.0, meta={})
    eng.run()
    assert seen["t"] is None, f"{code} {day} 跌停日卖出未被拦截"
    assert any("跌停不可卖" in m for m in seen["logs"])


@pytest.mark.parametrize("flag", ["是", "True", "1", "停牌"])
def test_suspended_flag_spellings_all_block_trading(market, flag):
    """停牌拦截必须覆盖数据源的多种口径：股票表「是」、基金表「停牌」、
    以及 True/1。合成快照不含停牌日，故在正常行上注入停牌标记来验证解析。"""
    rng = market.R_YEAR
    code, day = "600519.SH", "20240628"
    bars = market.bars([code], rng, "qfq")
    bars[code][day]["suspended"] = flag
    seen = {}

    def handle(ctx, _bars):
        if ctx.today == day:
            seen["t"] = ctx._engine.order_shares(code, 100)
            seen["logs"] = list(ctx._engine.logs)

    eng = BacktestEngine(SimpleNamespace(handle_bar=handle), [code], bars,
                         market.bench(rng), sorted(market.bench(rng)),
                         1_000_000.0, _meta(market, [code], rng))
    eng.run()
    assert seen["t"] is None, f"停牌标记 {flag!r} 未拦住买入"
    assert any("停牌" in m for m in seen["logs"])


@pytest.mark.parametrize("flag", ["否", "未停牌"])
def test_normal_flag_spellings_allow_trading(market, flag):
    rng = market.R_YEAR
    code, day = "600519.SH", "20240628"
    bars = market.bars([code], rng, "qfq")
    bars[code][day]["suspended"] = flag

    def handle(ctx, _bars):
        if ctx.today == day:
            ctx._engine.order_shares(code, 100)

    eng = BacktestEngine(SimpleNamespace(handle_bar=handle), [code], bars,
                         market.bench(rng), sorted(market.bench(rng)),
                         1_000_000.0, {})
    res = eng.run()
    assert len(res["trades"]) == 1, f"正常标记 {flag!r} 被误判为停牌"


def test_day_pct_prefers_price_ratio_over_source_field(market):
    """涨跌停判定依据优先用 close/pre_close 自算，数据源 pct_chg 只作兜底。
    快照里两者本就自洽，这里故意把 pct_chg 改坏来验证优先级。"""
    rng = market.R_YEAR
    code, day = "600519.SH", "20240628"
    bars = market.bars([code], rng, "qfq")
    row = bars[code][day]
    row["pct_chg"] = 0.0                      # 谎报平盘
    real_pct = (row["close"] / row["pre_close"] - 1) * 100
    seen = {}

    def handle(ctx, data):
        if ctx.today == day:
            seen["pct"] = ctx._engine._day_pct(data[code])
            seen["field"] = data[code].pct_chg

    eng = BacktestEngine(SimpleNamespace(handle_bar=handle), [code], bars,
                         market.bench(rng), sorted(market.bench(rng)), 1e6, {})
    eng.run()
    assert seen["field"] == 0.0, "被改坏的 pct_chg 应原样透传到 Bar"
    assert seen["pct"] == pytest.approx(real_pct, abs=1e-9), \
        f"_day_pct 取了数据源字段（{seen['pct']}）而非 close/pre_close 自算值（{real_pct}）"


def test_day_pct_fallback_adapts_to_decimal_scale():
    """昨收缺失时回落到 pct_chg，并自适应小数制（0.05）与百分数制（5.0）。"""
    from app.engine.sdk import Bar

    def bar(close, pre, pct):
        return Bar(code="600519.SH", date="20240628", open=close, high=close, low=close,
                   close=close, pre_close=pre, volume=1.0, pct_chg=pct, suspended=False)

    eng = BacktestEngine(SimpleNamespace(handle_bar=lambda c, b: None), [], {}, {}, [], 1e6)
    assert eng._day_pct(bar(10.0, 0.0, 5.0)) == pytest.approx(5.0)     # 百分数制
    assert eng._day_pct(bar(10.0, 0.0, 0.05)) == pytest.approx(5.0)    # 小数制 → ×100
    assert eng._day_pct(bar(10.0, 0.0, None)) is None                  # 无依据
    # 昨收有效时一律自算，忽略字段
    assert eng._day_pct(bar(11.0, 10.0, 99.0)) == pytest.approx(10.0)


def test_board_limit_pct_five_tiers():
    """板块涨跌停档位：ST 5 / 北交所 30 / 科创·创业 20 / 主板 10。"""
    assert _board_limit_pct("600519.SH", "贵州茅台") == BOARD_LIMIT["main"] == 10.0
    assert _board_limit_pct("000001.SZ", "平安银行") == 10.0
    assert _board_limit_pct("300750.SZ", "宁德时代") == BOARD_LIMIT["chinext"] == 20.0
    assert _board_limit_pct("301234.SZ", "某创业板") == 20.0
    assert _board_limit_pct("688111.SH", "金山办公") == BOARD_LIMIT["star"] == 20.0
    assert _board_limit_pct("689009.SH", "九号公司") == 20.0
    assert _board_limit_pct("920001.BJ", "纬达光电") == BOARD_LIMIT["bj"] == 30.0
    assert _board_limit_pct("430047.BJ", "诺思兰德") == 30.0
    assert _board_limit_pct("832000.BJ", "某北交所") == 30.0
    # ST 优先级最高：创业板 ST 也是 5%（*ST 与 ST 都要命中）
    assert _board_limit_pct("300147.SZ", "*ST香雪") == BOARD_LIMIT["st"] == 5.0
    assert _board_limit_pct("600530.SH", "ST交昂") == 5.0
    # 简称缺失时退化为板块口径（不误杀）
    assert _board_limit_pct("002501.SZ", "") == 10.0


def test_board_limit_pct_bare_bj_code():
    """裸代码（无 .BJ 后缀）也要认得北交所号段。

    曾是死条件：`code[:3] in ("88", "92")` 拿 3 字符切片比 2 字符字面量，恒 False，
    920001 退化成主板 10%，真涨 28% 的日子既不判涨停也不判跌停。
    """
    assert _board_limit_pct("920001", "纬达光电") == 30.0
    assert _board_limit_pct("880000", "某北交所") == 30.0
    assert _board_limit_pct("430047", "诺思兰德") == 30.0
    assert _board_limit_pct("832000", "某北交所") == 30.0
    assert _board_limit_pct("870001", "某北交所") == 30.0
    # 号段合并不能殃及其他板块
    assert _board_limit_pct("600519", "贵州茅台") == 10.0
    assert _board_limit_pct("688111", "金山办公") == 20.0
    assert _board_limit_pct("300750", "宁德时代") == 20.0


@pytest.mark.parametrize("code,day,pre_close,close,side", [
    # 三天收盘价都正好等于交易所涨跌停价，但涨跌幅只有 9.6%~9.8%，
    # 旧的 0.15 固定容差（阈值 ±9.85%）全部漏判
    ("002501.SZ", "20240417", 1.02, 1.12, +1),     # 涨停价 round(1.122,2)=1.12，+9.80%
    ("002501.SZ", "20240523", 1.14, 1.03, -1),     # 跌停价 round(1.026,2)=1.03，-9.65%
    ("002501.SZ", "20241118", 1.63, 1.79, +1),     # 涨停价 round(1.793,2)=1.79，+9.82%
])
def test_true_limit_day_on_low_price_stock_is_blocked(market, code, day, pre_close,
                                                      close, side):
    """[D5 已修] 低价股的真涨跌停必须拦住：容差改为随价位自适应
    （50·tick·(1+幅度/100)/前收盘），一分钱对 ¥1.02 就是 0.98%。"""
    rng = market.R_YEAR
    rows = market.load(code, rng, "raw").set_index("date")
    assert float(rows.loc[day, "pre_close"]) == pytest.approx(pre_close)
    assert float(rows.loc[day, "close"]) == pytest.approx(close)
    factor = 1.1 if side > 0 else 0.9
    assert close == round(pre_close * factor, 2), "该日收盘价就是交易所涨/跌停价"
    seen = {}

    def handle(ctx, _bars):
        if ctx.today == day:
            seen["t"] = ctx._engine.order_shares(code, 1000 * side)

    # meta 传空 → 不带 ST 简称，隔离 [D6] 只验容差本身
    eng = _engine(market, [code], rng, handle, cash=1_000_000.0, tag="raw", meta={})
    if side < 0:                                  # 卖出前先建仓，且避开 T+1
        pre_day = sorted(d for d in rows.index if d < day)[0]

        def handle(ctx, _bars):
            if ctx.today == pre_day:
                assert ctx._engine.order_shares(code, 10000)
            if ctx.today == day:
                seen["t"] = ctx._engine.order_shares(code, -10000)

        eng = _engine(market, [code], rng, handle, cash=1_000_000.0, tag="raw", meta={})
    eng.run()
    assert seen["t"] is None, f"{day} 真涨{'停' if side > 0 else '跌停'}日订单未被拦截"


def test_limit_tolerance_matches_exchange_rounding_on_all_snapshots(market):
    """[D5 已修] 用引擎自己的判定函数复算全部标的日，与 raw 空间的
    交易所涨跌停价逐日对照。旧固定容差在 3991 个标的日里漏判 3 天；
    自适应容差只允许前复权序列自身取整导致的极少数漏判，且不得有误判。"""
    from decimal import Decimal, ROUND_HALF_UP

    from app.engine.backtest import TICK_FUND, TICK_STOCK
    from app.mcp_client import is_etf_code

    def limit_price(pc, pct, tick):
        return float(Decimal(str(pc * (1 + pct / 100))).quantize(
            Decimal(str(tick)), rounding=ROUND_HALF_UP))

    n = fn = fp = 0
    misses = []
    for code in market.stocks:
        tick = TICK_FUND if is_etf_code(code) else TICK_STOCK
        board = LIMIT_PCT[code]
        raw = market.load(code, market.R_YEAR, "raw")
        qfq = market.load(code, market.R_YEAR, "qfq")
        qfq_by_date = {} if qfq is None else qfq.set_index("date").to_dict("index")
        for _, r in raw.set_index("date").iterrows():
            pc0, cl0 = float(r["pre_close"]), float(r["close"])
            if not pc0 or pc0 != pc0 or cl0 != cl0:
                continue
            truth_up = abs(cl0 - limit_price(pc0, board, tick)) < 1e-9
            truth_dn = abs(cl0 - limit_price(pc0, -board, tick)) < 1e-9
            for tag, row in (("raw", r), ("qfq", qfq_by_date.get(r.name))):
                if row is None:
                    continue
                pc, cl = float(row["pre_close"]), float(row["close"])
                if not pc or pc != pc or cl != cl:
                    continue
                bar = SimpleNamespace(pre_close=pc, close=cl,
                                      pct_chg=float(row.get("pct_chg") or 0.0))
                eng = BacktestEngine.__new__(BacktestEngine)
                eng.meta, eng._no_pct_days, eng._st_overridden = {}, 0, {}
                got_up = eng._limit_hit(code, bar, +1)
                got_dn = eng._limit_hit(code, bar, -1)
                n += 1
                if (truth_up and not got_up) or (truth_dn and not got_dn):
                    fn += 1
                    misses.append((tag, code, r.name, round((cl / pc - 1) * 100, 4)))
                if (not truth_up and got_up) or (not truth_dn and got_dn):
                    fp += 1
                    misses.append((tag, code, r.name, "误判"))
    assert n > 2500, f"样本量异常，只有 {n} 个标的日"
    assert fp == 0, f"出现 {fp} 次误判（把非涨跌停判成涨跌停）：{misses[:6]}"
    # 前复权价落库时按同一 tick 取整，比值本身就有 ≤半 tick 的失真，
    # 这部分漏判无法在只看复权序列时消除；上限锁定在 0.1% 以内防回归
    assert fn <= max(1, int(n * 0.001)), f"漏判 {fn}/{n} 超上限：{misses[:6]}"


def test_st_limit_must_be_consistent_with_observed_moves(market):
    """[D6 已修] 当日实际涨跌幅超过 5% 板能容纳的范围，就证明该日不在 ST 板上——
    这是完全因果的甄别，既不用未来数据，也不用假设「当前简称」在历史上成立。

    002501.SZ 现名 *ST利源，但 2024 年它按主板 10% 交易（快照里有 11 天
    |涨跌幅| > 10%，5% 限制下不可能发生）。旧口径对全年 242 天无差别套 5%。
    """
    code = "002501.SZ"
    rng = market.R_YEAR
    name = _meta(market, [code], rng)[code]["name"]
    assert "ST" in name.upper(), "快照证券简称应含 ST（用例前提）"
    assert _board_limit_pct(code, name) == 5.0, "静态判定仍应给出 ST 的 5%"

    d = market.load(code, rng, "raw").set_index("date")
    moves = (d["close"] / d["pre_close"] - 1) * 100
    over = d.loc[moves.abs() > 5.5].index.tolist()
    assert len(over) >= 10, f"前提变了：只有 {len(over)} 天波动超过 5% 板"

    eng = _engine(market, [code], rng, lambda ctx, _b: None, tag="raw")
    bad = []
    for day in over:
        r = d.loc[day]
        bar = SimpleNamespace(pre_close=float(r["pre_close"]), close=float(r["close"]),
                              pct_chg=float(r["pct_chg"]))
        limit = eng._day_limit_pct(code, bar, float(moves.loc[day]))
        if limit == 5.0:
            bad.append((day, round(float(moves.loc[day]), 4), limit))
    assert not bad, f"{len(bad)} 天波动超过 5% 板却仍被判为 ST：{bad[:5]}"


def test_st_reconciliation_reduces_false_blocks_and_discloses(market):
    """[D6 已修] 量化改进并检查披露：逐日因果甄别后被涨跌停拦掉的交易日，
    必须显著少于「全年无差别套 5%」的旧口径，且引擎要说明这仍是近似。"""
    code = "002501.SZ"
    rng = market.R_YEAR
    d = market.load(code, rng, "raw").set_index("date")
    moves = (d["close"] / d["pre_close"] - 1) * 100
    old_blocks = int(((moves >= 4.85) | (moves <= -4.85)).sum())

    blocked = {}

    def handle(ctx, _bars):
        # 每天下一笔探测单，统计被涨跌停拦掉的天数（资金不足等其它拒因不计）
        e = ctx._engine
        if code not in e.day_bars:
            return
        pos = e.portfolio.positions.get(code)
        if pos and pos.shares > 0 and pos.last_buy_date != ctx.today:
            if e.order_shares(code, -100) is None and "跌停" in (e.logs[-1] if e.logs else ""):
                blocked[ctx.today] = "sell"
            return
        if e.order_shares(code, 100) is None and "涨停" in (e.logs[-1] if e.logs else ""):
            blocked[ctx.today] = "buy"

    eng = _engine(market, [code], rng, handle, cash=1_000_000.0, tag="raw")
    eng.run()
    assert len(blocked) < old_blocks, \
        f"新口径拦 {len(blocked)} 天，未少于旧口径 {old_blocks} 天"
    assert any("ST" in line and "板块口径" in line for line in eng.logs), \
        f"缺少 ST 近似披露：{eng.logs[-3:]}"


def test_day_pct_prefers_source_column_over_qfq_ratio(market):
    """前复权价落库按 0.01 取整，自算比值会失真到足以漏判真涨停：
    000001.SZ 2024-02-21 不复权 9.82→10.80（+9.98%，涨停价），
    前复权后 9.81→10.78，自算只有 +9.8879%。数据源的 pct_chg 按不复权价算，必须优先采用。"""
    code, day = LIMIT_UP_MAIN
    rng = market.R_YEAR
    raw = market.load(code, rng, "raw").set_index("date").loc[day]
    qfq = market.load(code, rng, "qfq").set_index("date").loc[day]
    eng = _engine(market, [code], rng, lambda ctx, _b: None)

    qfq_ratio = (float(qfq["close"]) / float(qfq["pre_close"]) - 1) * 100
    assert qfq_ratio < 9.95, f"前提变了：复权比值 {qfq_ratio:.4f}% 已足够接近 10%"
    bar = SimpleNamespace(pre_close=float(qfq["pre_close"]), close=float(qfq["close"]),
                          pct_chg=float(qfq["pct_chg"]))
    used = eng._day_pct(bar)
    assert used == pytest.approx(float(raw["pct_chg"]), abs=1e-9), \
        f"应采用数据源 pct_chg {raw['pct_chg']}，实际用了 {used}"
    assert used > qfq_ratio
    assert eng._limit_hit(code, bar, +1), "该日是真涨停，必须拦住买入"


@pytest.mark.parametrize("pct_chg,ratio,expected", [
    (9.8, 9.8039, 9.8),          # 百分数制：直接采用
    (-0.11, -0.1086, -0.11),     # 小幅波动也是百分数制，不得被当成小数放大 100 倍
    (0.0998, 9.9133, 9.98),      # 小数制：×100 后才与自算比值吻合
    (None, 3.21, 3.21),          # 缺列：退回自算
    (float("nan"), -1.5, -1.5),  # NaN：退回自算
    (77.0, 2.0, 2.0),            # 与自算比值差太多 → 口径不可信，退回自算
])
def test_day_pct_unit_self_calibration(pct_chg, ratio, expected):
    """pct_chg 的单位由与自算比值的吻合度反推，而不是靠 |值|<=1.5 这种猜测。"""
    pre, close = 10.0, 10.0 * (1 + ratio / 100)
    eng = BacktestEngine.__new__(BacktestEngine)
    bar = SimpleNamespace(pre_close=pre, close=close, pct_chg=pct_chg)
    assert eng._day_pct(bar) == pytest.approx(expected, abs=1e-6)


def test_history_never_exposes_current_day(market):
    """防未来函数：ctx.history 的最后一条必须是前一交易日的值。"""
    rng = market.R_YEAR
    code = "600519.SH"
    closes = market.load(code, rng, "qfq").set_index("date")["close"]
    dates = list(closes.index)
    bad = []

    def handle(ctx, _bars):
        i = dates.index(ctx.today)
        if i == 0:
            if ctx.history(code, 5) != []:
                bad.append((ctx.today, "首日不应有历史"))
            return
        h = ctx.history(code, 3)
        if len(h) != min(3, i):
            bad.append((ctx.today, f"窗口长度 {len(h)} != {min(3, i)}"))
        if h and h[-1] != float(closes.iloc[i - 1]):
            bad.append((ctx.today, f"末条 {h[-1]} != 前一日 {float(closes.iloc[i-1])}"
                                   f"（当日 {float(closes.iloc[i])}）"))

    eng = _engine(market, [code], rng, handle, cash=1e6)
    eng.run()
    assert not bad, bad[:5]


def test_cross_section_only_covers_universe_with_valid_quote(market):
    """横截面只含候选池里有当日行情的标的；注入的池外持仓不得进入。"""
    rng = market.R_YEAR
    pool, extra = ["600519.SH", "000001.SZ"], "300750.SZ"
    seen = {}

    def handle(ctx, _bars):
        seen[ctx.today] = set(ctx.cross_section().keys())

    bars = market.bars(pool + [extra], rng, "qfq")
    eng = BacktestEngine(SimpleNamespace(handle_bar=handle), pool, bars,
                         market.bench(rng), sorted(market.bench(rng)), 1e6,
                         _meta(market, pool + [extra], rng), extra_codes=[extra])
    eng.portfolio.positions[extra] = Position(shares=100, avg_cost=100.0)
    eng.run()
    assert all(v == set(pool) for v in seen.values()), \
        f"横截面出现池外标的：{[v - set(pool) for v in seen.values() if v - set(pool)][:3]}"


def test_order_target_percent_leaves_small_cash_residual(market):
    """order_target_percent 按收盘价算股数、却按 close×1.001 成交，
    满仓目标必然留下少量现金残差（不会透支）。"""
    rng = market.R_YEAR
    code = "600519.SH"
    day = "20240628"

    def handle(ctx, _bars):
        if ctx.today == day:
            ctx._engine.order_target_percent(code, 1.0)

    eng = _engine(market, [code], rng, handle, cash=1_000_000.0)
    res = eng.run()
    point = next(p for p in res["equity_curve"] if p["date"] == day)
    close = float(market.load(code, rng, "qfq").set_index("date").loc[day, "close"])
    assert point["cash"] >= 0
    # 残差上界 = 一手市值（A 股整手规则的必然结果）：茅台约 ¥1361/股 → 一手占 100 万本金的 13.6%
    assert point["cash"] < close * 100 * 1.01, f"满仓后残余现金超过一手市值：{point['cash']}"
    assert point["cash"] > 0, "整手取整后必然有残差，为 0 说明股数没按整手算"
    assert point["equity"] == pytest.approx(1_000_000.0, abs=1_000_000.0 * SLIPPAGE * 2)


def test_order_target_percent_downsize_is_cash_constrained_not_a_lost_lot(market):
    """D8 复核结论：不存在「白丢一手」，报告里的算例是误报。

    算例本身没算错——平安银行 2024-06-28 前复权收盘 8.93、现金 89344.65、
    目标满仓：委托量按收盘价算是 10000 股，含费成本 89411.35 买不起，
    被降量成 9900 股。但 9900 股正是这笔现金能买到的**最大手数**：
    第 100 手要 894.11 元/股，账上只剩 828 元。降量是资金约束的正确结果。

    真正的不变式是「满仓后剩余现金买不起再一手」。按 11052 个满仓场景实测
    （9428 笔成交）0 例违例；反之若按报告建议改成用含费价算委托量，
    平均会少买 194.77 股（最多 6100 股），把 0.125% 的定价口径差
    变成每次调仓都系统性欠配——那才是真缺陷。
    """
    rng = market.R_YEAR
    code, day = "000001.SZ", "20240628"
    P = float(market.load(code, rng, "qfq").set_index("date").loc[day, "close"])
    cash = 10_005 * P                      # 报告原始算例：89344.65
    seen = {}

    def handle(ctx, _bars):
        if ctx.today == day:
            seen["t"] = ctx._engine.order_target_percent(code, 1.0)

    eng = _engine(market, [code], rng, handle, cash=cash, meta={})
    res = eng.run()
    t = seen["t"]
    assert t and t["side"] == "buy" and t["shares"] > 0
    # 委托量按收盘价算、成交量按含费价算，两者都被如实记录，便于事后归因
    assert t["order_qty"] == 10_000, t["order_qty"]
    assert t["shares"] == 9_900, t["shares"]
    unit_cost = t["price"] * (1 + COMMISSION)
    assert t["shares"] == int(cash / unit_cost // 100) * 100, "降量没降到最大可买手数"
    left = next(p for p in res["equity_curve"] if p["date"] == day)["cash"]
    assert 0 <= left < unit_cost * 100, f"满仓后剩余现金 {left} 还能买一手（{unit_cost*100}）"


# ══ B. 绩效指标独立重算 ═════════════════════════════════════════
def _ref_metrics(curve, trades, init_cash):
    """numpy 独立实现：不复用 metrics.compute 的任何中间量。

    口径与实现保持一致的三处约定（均为业界可选口径，非缺陷）：
    - 年化用 252/观测点数 复利；
    - 夏普/索提诺用总体标准差（ddof=0）；
    - 超额收益 = 策略总收益 - 基准总收益（算术差，非几何）。
    """
    eq = np.array([p["equity"] for p in curve
                   if p.get("equity") is not None and p["equity"] == p["equity"]], float)
    bench = np.array([p["bench"] for p in curve
                      if p.get("bench") is not None and p["bench"] == p["bench"]], float)
    n = len(eq)
    if n == 0 or init_cash <= 0:
        return {"error": "无有效净值数据"}
    total = eq[-1] / init_cash - 1
    annual = (eq[-1] / init_cash) ** (252 / n) - 1
    rets = np.array([eq[i] / eq[i - 1] - 1 for i in range(1, n) if eq[i - 1] > 0])
    mean = float(rets.mean()) if len(rets) else 0.0
    std = float(rets.std(ddof=0)) if len(rets) > 1 else 0.0
    sharpe = mean / std * math.sqrt(252) if std > 0 else 0.0
    down = float(np.sqrt((np.minimum(rets, 0.0) ** 2).mean())) if len(rets) else 0.0
    sortino = mean / down * math.sqrt(252) if down > 0 else 0.0
    peak = np.maximum.accumulate(eq)
    dd = np.where(peak > 0, eq / peak - 1, 0.0)
    max_dd = float(dd.min())
    calmar = annual / abs(max_dd) if max_dd < 0 else None
    br = (bench[-1] / bench[0] - 1) if len(bench) >= 2 and bench[0] else None
    ba = ((bench[-1] / bench[0]) ** (252 / n) - 1) if len(bench) >= 2 and bench[0] else None
    sells = [t for t in trades if t["side"] == "sell"]
    wins = [t for t in sells if t.get("pnl_sign") == "win"]
    wr = len(wins) / len(sells) if sells else None
    return {
        "total_return": round(total * 100, 2), "annual_return": round(annual * 100, 2),
        "max_drawdown": round(max_dd * 100, 2), "sharpe": round(sharpe, 2),
        "sortino": round(sortino, 2),
        "calmar": round(calmar, 2) if calmar is not None else None,
        "n_trades": len(trades), "n_days": n, "final_equity": round(float(eq[-1]), 2),
        "bench_return": round(br * 100, 2) if br is not None else None,
        "bench_annual": round(ba * 100, 2) if ba is not None else None,
        "win_rate": round(wr * 100, 1) if wr is not None else None,
        "excess_return": round((total - br) * 100, 2) if br is not None else None,
    }


def _max_drawdown_bruteforce(eq):
    """O(n²) 暴力法：任意 (i,j) i<=j 的 eq[j]/eq[i]-1 最小值。"""
    worst = 0.0
    for i in range(len(eq)):
        if eq[i] <= 0:
            continue
        for j in range(i, len(eq)):
            worst = min(worst, eq[j] / eq[i] - 1)
    return worst


FIELDS = ("total_return", "annual_return", "max_drawdown", "sharpe", "sortino",
          "calmar", "n_trades", "n_days", "final_equity", "bench_return",
          "bench_annual", "win_rate", "excess_return")


@pytest.fixture(scope="module")
def demo_run(market):
    """茅台 2024 全年跑 demo 双均线策略，供指标比对复用。"""
    from app import runner
    src = (market.dir.parents[2] / "strategies" / "demo_dual_ma.py").read_text(encoding="utf-8")
    mod = runner._load_strategy(src)
    code = "600519.SH"
    eng = _engine(market, [code], market.R_YEAR, mod, cash=1_000_000.0)
    res = eng.run()
    assert res.get("error") is None
    return res, 1_000_000.0


def test_metrics_match_numpy_reference_on_real_curve(demo_run):
    """净值曲线上的全部 13 个指标字段，与 numpy 独立实现逐项一致。

    容差 0.011：实现把百分比字段 round 到 2 位小数，半个分位是 0.005，留一倍余量。
    """
    res, cash = demo_run
    got = metrics.compute(res["equity_curve"], res["trades"], cash)
    exp = _ref_metrics(res["equity_curve"], res["trades"], cash)
    assert "error" not in got
    for f in FIELDS:
        assert got[f] == pytest.approx(exp[f], abs=0.011), \
            f"{f}: 实现 {got[f]} != 独立重算 {exp[f]}"


def test_max_drawdown_matches_bruteforce_on_real_curve(demo_run):
    """O(n) 单次遍历的回撤实现，与 O(n²) 暴力枚举全部峰谷对的结果一致。"""
    res, cash = demo_run
    eq = [p["equity"] for p in res["equity_curve"]]
    got = metrics.compute(res["equity_curve"], res["trades"], cash)["max_drawdown"]
    assert got == pytest.approx(_max_drawdown_bruteforce(eq) * 100, abs=0.011)


def test_metrics_reference_agrees_on_random_walks():
    """50 组随机净值曲线（含归零、暴涨、长平台）上两套实现必须一致。"""
    rng = np.random.default_rng(20261110)
    for k in range(50):
        n = int(rng.integers(2, 120))
        steps = rng.normal(0.0005, 0.02, n)
        eq = 1_000_000.0 * np.cumprod(np.concatenate([[1.0], 1 + steps]))
        if k % 7 == 0:
            eq[-1] = 0.0                       # 爆仓
        if k % 11 == 0:
            eq = np.full(n + 1, 1_000_000.0)   # 全程不动
        curve = [{"equity": float(v), "bench": float(1_000_000.0 * (1 + 0.0003 * i))}
                 for i, v in enumerate(eq)]
        trades = [{"side": "sell", "pnl_sign": "win" if i % 3 else "loss"}
                  for i in range(k % 17)]
        got = metrics.compute(curve, trades, 1_000_000.0)
        exp = _ref_metrics(curve, trades, 1_000_000.0)
        for f in FIELDS:
            assert got[f] == pytest.approx(exp[f], abs=0.011), \
                f"第 {k} 组 {f}: {got[f]} != {exp[f]}（n={n}）"
        assert got["max_drawdown"] == pytest.approx(
            _max_drawdown_bruteforce([p["equity"] for p in curve]) * 100, abs=0.011)


def test_annual_return_compounds_over_252_over_n():
    """年化 = (期末/期初)^(252/观测天数) - 1，不是简单 ×252/n。"""
    curve = [{"equity": 100.0}, {"equity": 121.0}]
    m = metrics.compute(curve, [], 100.0)
    assert m["total_return"] == 21.0
    assert m["annual_return"] == pytest.approx(round(((1.21) ** (252 / 2) - 1) * 100, 2), abs=0.011)
    assert m["annual_return"] > m["total_return"], "不足一年的高收益年化后必须放大"


def test_excess_return_is_arithmetic_difference():
    curve = [{"equity": 100.0, "bench": 100.0}, {"equity": 130.0, "bench": 110.0}]
    m = metrics.compute(curve, [], 100.0)
    assert (m["total_return"], m["bench_return"], m["excess_return"]) == (30.0, 10.0, 20.0)


def test_win_rate_uses_sells_only_and_rounds_to_tenth():
    trades = [{"side": "sell", "pnl_sign": "win"}] * 2 + \
             [{"side": "sell", "pnl_sign": "loss"}] + [{"side": "buy"}] * 5
    m = metrics.compute([{"equity": 100.0}, {"equity": 101.0}], trades, 100.0)
    assert m["win_rate"] == 66.7 and m["n_trades"] == 8


def test_zero_equity_kept_as_real_point_not_dropped():
    """净值归零是爆仓结果，不能当缺失点剔除。"""
    curve = [{"equity": 100.0}, {"equity": 0.0}, {"equity": 0.0}]
    m = metrics.compute(curve, [], 100.0)
    assert (m["n_days"], m["final_equity"]) == (3, 0.0)
    assert (m["total_return"], m["max_drawdown"], m["annual_return"]) == (-100.0, -100.0, -100.0)
    assert m["sharpe"] == 0.0 and m["calmar"] is not None


def test_flat_curve_has_no_drawdown_and_no_calmar():
    m = metrics.compute([{"equity": 100.0}] * 6, [], 100.0)
    assert m["max_drawdown"] == 0.0 and m["calmar"] is None
    assert m["sharpe"] == 0.0 and m["sortino"] == 0.0
    assert m["annual_return"] == 0.0


def test_single_point_curve_does_not_crash():
    m = metrics.compute([{"equity": 110.0}], [], 100.0)
    assert m["n_days"] == 1 and m["total_return"] == 10.0
    assert m["sharpe"] == 0.0 and m["max_drawdown"] == 0.0


def test_missing_bench_leaves_bench_fields_none():
    m = metrics.compute([{"equity": 100.0}, {"equity": 105.0}], [], 100.0)
    assert m["bench_return"] is None and m["bench_annual"] is None
    assert m["excess_return"] is None and m["win_rate"] is None


def test_empty_or_bad_init_cash_reports_error():
    assert "error" in metrics.compute([], [], 100.0)
    assert "error" in metrics.compute([{"equity": 100.0}], [], 0)
    assert "error" in metrics.compute([{"equity": None}, {"equity": float("nan")}], [], 100.0)
