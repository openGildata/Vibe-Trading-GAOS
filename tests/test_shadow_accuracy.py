"""影子盘正确性：增量等价性、历史预填防未来、收盘闸门、游标、落库原子性。

核心断言是**增量等价性**：同一策略同一区间，「一次补跑 N 个交易日」与
「逐日补跑 N 次（每次落库后重新注入现金/持仓）」必须得到完全相同的
成交、现金、持仓与逐日净值。影子盘在生产上永远是逐日增量跑的，而回测是
一次性跑的——两者若不等价，影子盘净值曲线就不能与回测结果对照，
游标推进、历史预填、持仓注入里任何一处偏差都会在这条断言上暴露。

全部用 tests/fixtures/market 的合成行情驱动，不出网。
"""
from datetime import date as _date
from datetime import datetime as _dt
from datetime import timedelta
from types import SimpleNamespace
import json as _json

import pandas as pd
import pytest

from app import db, mcp_client, runner, shadow
from app.engine.backtest import BacktestEngine
from app.engine.sdk import Position

WINDOW = 60          # 增量等价性用的交易日数（茅台 2024 末段，含多次均线交叉）
CODE = "600519.SH"

# 探针策略：把每个交易日能看到的 history 原样记录下来，供防未来函数断言读取
PROBE_SRC = '''
STRATEGY_PARAMS = {"universe": ["600519.SH"]}
SEEN = []


def handle_bar(ctx, data):
    SEEN.append((ctx.today, list(ctx.history("600519.SH", 100000))))
'''


def _strategy_src(market) -> str:
    return (market.dir.parents[2] / "strategies" / "demo_dual_ma.py").read_text(encoding="utf-8")


def _payload(market, dates, cash, positions, code=CODE, src=None, bars=None,
             state=None, day_index=0):
    """构造 run_shadow_core 的 payload：bars 给全量历史，dates 只给待跑交易日。"""
    bars = bars if bars is not None else market.bars([code], market.R_YEAR, "qfq")
    bench_full = market.bench(market.R_YEAR)
    return {"kind": "shadow", "code": src or _strategy_src(market), "universe": [code],
            "bars": bars, "bench": {d: bench_full[d] for d in dates},
            "dates": list(dates), "cash": float(cash), "positions": list(positions),
            "meta": {code: {"name": "贵州茅台"}},
            "state": state, "day_index": int(day_index)}


def _norm_trades(trades):
    """成交比对用：order_id 含「本次运行内的序号」，增量与批量必然不同，须剔除。"""
    return [{k: t[k] for k in ("date", "code", "side", "shares", "price", "value",
                               "order_qty", "decision_price")}
            for t in trades]


@pytest.fixture
def probe(monkeypatch):
    """拦下 runner._load_strategy，把加载出的策略模块交回测试读取（拿 SEEN）。"""
    holder = {}
    orig = runner._load_strategy

    def load(code_text):
        mod = orig(code_text)
        holder["mod"] = mod
        return mod

    monkeypatch.setattr(runner, "_load_strategy", load)
    return holder


# ══ 增量等价性 ══════════════════════════════════════════════════
def test_incremental_window_produces_real_trades(market):
    """等价性断言的前提：这个窗口里策略必须真的交易过，否则比对是空转。"""
    run_dates = market.dates(market.R_YEAR)[-WINDOW:]
    res = runner.run_shadow_core(_payload(market, run_dates, 1_000_000.0, []))
    assert len(res["trades"]) >= 4, f"窗口内只有 {len(res['trades'])} 笔成交，样本不足"
    assert len({t["date"] for t in res["trades"]}) >= 2, "成交全挤在同一天，覆盖不足"


def test_daily_incremental_equals_single_batch_run(market):
    """逐日补跑 60 次 == 一次补跑 60 个交易日：成交、现金、持仓、逐日净值全等。"""
    all_dates = market.dates(market.R_YEAR)
    run_dates = all_dates[-WINDOW:]
    init_cash = 1_000_000.0

    batch = runner.run_shadow_core(_payload(market, run_dates, init_cash, []))

    cash, positions, trades, curve = init_cash, [], [], []
    for d in run_dates:
        res = runner.run_shadow_core(_payload(market, [d], cash, positions))
        cash, positions = res["cash"], res["positions"]
        trades += res["trades"]
        curve += res["equity_curve"]

    assert _norm_trades(trades) == _norm_trades(batch["trades"]), \
        f"逐日补跑成交 {len(trades)} 笔 != 一次补跑 {len(batch['trades'])} 笔"
    assert cash == pytest.approx(batch["cash"], abs=1e-6), \
        f"期末现金不一致：逐日 {cash} vs 批量 {batch['cash']}"
    assert [(p["code"], p["shares"], round(p["avg_cost"], 10)) for p in positions] == \
           [(p["code"], p["shares"], round(p["avg_cost"], 10)) for p in batch["positions"]]
    assert len(curve) == len(batch["equity_curve"]) == WINDOW
    for a, b in zip(curve, batch["equity_curve"]):
        assert a["date"] == b["date"]
        assert a["equity"] == pytest.approx(b["equity"], abs=0.005), \
            f"{a['date']} 净值不一致：逐日 {a['equity']} vs 批量 {b['equity']}"
        assert a["cash"] == pytest.approx(b["cash"], abs=0.005)


def test_mid_window_restart_equals_full_batch(market):
    """中途重启（先跑 30 天、再跑 30 天）也必须与一次跑 60 天完全一致。
    对应真实场景：影子盘建了半个月后服务重启，再从游标续跑。"""
    all_dates = market.dates(market.R_YEAR)
    run_dates = all_dates[-WINDOW:]
    half = len(run_dates) // 2
    init_cash = 1_000_000.0

    full = runner.run_shadow_core(_payload(market, run_dates, init_cash, []))
    first = runner.run_shadow_core(_payload(market, run_dates[:half], init_cash, []))
    second = runner.run_shadow_core(
        _payload(market, run_dates[half:], first["cash"], first["positions"]))

    assert _norm_trades(first["trades"] + second["trades"]) == _norm_trades(full["trades"])
    assert second["cash"] == pytest.approx(full["cash"], abs=1e-6)
    assert [(p["code"], p["shares"]) for p in second["positions"]] == \
           [(p["code"], p["shares"]) for p in full["positions"]]
    merged = first["equity_curve"] + second["equity_curve"]
    assert len(merged) == len(full["equity_curve"])
    for a, b in zip(merged, full["equity_curve"]):
        assert a["equity"] == pytest.approx(b["equity"], abs=0.005), a["date"]


def test_incremental_equity_never_negative_and_cash_never_overdrawn(market):
    """逐日补跑全程现金不得透支、净值不得为负。"""
    all_dates = market.dates(market.R_YEAR)
    cash, positions = 1_000_000.0, []
    for d in all_dates[-WINDOW:]:
        res = runner.run_shadow_core(_payload(market, [d], cash, positions))
        cash, positions = res["cash"], res["positions"]
        for p in res["equity_curve"]:
            assert p["cash"] >= -0.005, f"{p['date']} 现金透支：{p['cash']}"
            assert p["equity"] >= 0, f"{p['date']} 净值为负：{p['equity']}"


# ══ 模块级状态的增量等价性（O6） ════════════════════════════════
# agent.py 示例 B 教的写法：用模块级 _state 自增计数器决定调仓日。
# 110 个生产版本里 108 个声明 _state、70 个真的改写它。
COUNTER_SRC = '''
STRATEGY_PARAMS = {"universe": ["600519.SH"], "rebalance_days": 5}

_state = {"day": 0}


def handle_bar(ctx, data):
    _state["day"] += 1
    if _state["day"] % STRATEGY_PARAMS["rebalance_days"] != 1:
        return
    pos = ctx.portfolio.positions.get("600519.SH")
    order_target_percent(ctx, "600519.SH", 0.0 if pos and pos.shares > 0 else 0.9)
'''

COUNTER_WINDOW = 15      # 3 个调仓点（第 1/6/11 天），足够暴露退化


def test_stateful_counter_strategy_incremental_equals_batch(market):
    """自增计数器型策略：逐日补跑 N 次必须 == 一次批量跑 N 天。

    `_load_strategy` 每次补跑都新建模块并 exec，模块级 `_state` 归零 →
    `day` 永远是 1、`1 % 5 == 1` 恒成立，**5 日调仓在影子盘里退化成每日调仓**。
    这是产品自己的 Prompt 示例教的写法，且占存量策略的 63.6%，
    所以必须让状态跨补跑存活，而不是禁止它。
    """
    run_dates = market.dates(market.R_YEAR)[-COUNTER_WINDOW:]
    init_cash = 1_000_000.0

    batch = runner.run_shadow_core(
        _payload(market, run_dates, init_cash, [], src=COUNTER_SRC))
    # 前提：批量跑确实按 5 日节奏调仓，否则比对是空转
    expect_days = {run_dates[i] for i in range(0, COUNTER_WINDOW, 5)}
    assert {t["date"] for t in batch["trades"]} == expect_days, \
        f"批量调仓日应为 {sorted(expect_days)}，实得 {sorted({t['date'] for t in batch['trades']})}"

    cash, positions, trades, state = init_cash, [], [], None
    for d in run_dates:
        res = runner.run_shadow_core(
            _payload(market, [d], cash, positions, src=COUNTER_SRC, state=state))
        cash, positions, state = res["cash"], res["positions"], res.get("state")
        trades += res["trades"]

    # 背离断言放在最前：state 未接通时逐日补跑会天天调仓，这里直接暴露出来
    assert _norm_trades(trades) == _norm_trades(batch["trades"]), \
        (f"逐日补跑 {len(trades)} 笔 != 批量 {len(batch['trades'])} 笔；"
         f"批量调仓日 {sorted({t['date'] for t in batch['trades']})} vs "
         f"逐日调仓日 {sorted({t['date'] for t in trades})}")
    assert state is not None, "run_shadow_core 必须回传可持久化的模块级状态"
    assert state.get("_state", {}).get("day") == COUNTER_WINDOW, \
        f"计数器应累加到 {COUNTER_WINDOW}，实得 {state.get('_state')}"
    assert cash == pytest.approx(batch["cash"], abs=1e-6)


def test_stateful_strategy_state_survives_midway_restart(market):
    """中途重启（跑 7 天、再跑 8 天）也必须与一次跑 15 天一致：
    状态要在任意补跑边界上续接，不只是逐日边界。"""
    run_dates = market.dates(market.R_YEAR)[-COUNTER_WINDOW:]
    split = 7
    init_cash = 1_000_000.0

    full = runner.run_shadow_core(
        _payload(market, run_dates, init_cash, [], src=COUNTER_SRC))
    first = runner.run_shadow_core(
        _payload(market, run_dates[:split], init_cash, [], src=COUNTER_SRC))
    second = runner.run_shadow_core(
        _payload(market, run_dates[split:], first["cash"], first["positions"],
                 src=COUNTER_SRC, state=first.get("state")))

    assert _norm_trades(first["trades"] + second["trades"]) == _norm_trades(full["trades"])
    assert second["cash"] == pytest.approx(full["cash"], abs=1e-6)


def test_unserializable_state_is_dropped_and_disclosed(market):
    """状态里存了 JSON 表示不了的值（DataFrame）：该字段剔除并披露，
    但绝不因为存不下状态而让整次补跑失败。"""
    src = ('import pandas as pd\n'
           'STRATEGY_PARAMS = {"universe": ["600519.SH"]}\n'
           "_state = {\"day\": 0, \"frame\": None}\n"
           "def handle_bar(ctx, data):\n"
           "    _state[\"day\"] += 1\n"
           "    _state[\"frame\"] = pd.DataFrame({\"a\": [1, 2]})\n")
    res = runner.run_shadow_core(
        _payload(market, market.dates(market.R_YEAR)[-3:], 1e6, [], src=src))
    assert res["state_dropped"] == ["_state"], \
        f"含 DataFrame 的 _state 应被点名剔除，实得 {res['state_dropped']}"
    assert "_state" not in res["state"]
    assert any("无法序列化" in c for c in res["caveats"]), \
        f"caveats 未披露状态丢失：{res['caveats']}"
    # 剔除只影响跨补跑续接，本次补跑本身必须照常完成
    assert len(res["equity_curve"]) == 3


def test_int_keyed_dict_state_is_dropped_not_corrupted(market):
    """整数键 dict 经 JSON 会变成字符串键，round-trip 不一致 → 必须剔除而非静默改写。
    静默改写会让策略下次补跑读到 "2024" 而查不到 2024，比丢弃更难排查。"""
    src = ('STRATEGY_PARAMS = {"universe": ["600519.SH"]}\n'
           "_state = {\"by_year\": {}}\n"
           "def handle_bar(ctx, data):\n"
           "    _state[\"by_year\"][2024] = 1.5\n")
    res = runner.run_shadow_core(
        _payload(market, market.dates(market.R_YEAR)[-2:], 1e6, [], src=src))
    assert res["state_dropped"] == ["_state"], res["state_dropped"]


def test_set_valued_state_round_trips_across_runs(market):
    """set/tuple 是可逆的（打标编解码），只要元素是标量就该跨补跑保住，
    不该被误剔除——否则存量策略里用 set 记「已见过」的写法会白丢状态。"""
    src = ('STRATEGY_PARAMS = {"universe": ["600519.SH"]}\n'
           "_state = {\"seen\": set(), \"pair\": ()}\n"
           "def handle_bar(ctx, data):\n"
           "    _state[\"seen\"].add(ctx.today)\n"
           "    _state[\"pair\"] = (1, 2)\n")
    dates = market.dates(market.R_YEAR)[-3:]
    first = runner.run_shadow_core(_payload(market, dates[:2], 1e6, [], src=src))
    assert not first["state_dropped"], first["state_dropped"]
    # 入库形态必须是 JSON 安全的编码结果，不能是裸 set
    assert first["state"]["_state"]["seen"] == {"__vq_set__": [dates[0], dates[1]]}
    assert first["state"]["_state"]["pair"] == {"__vq_tuple__": [1, 2]}

    second = runner.run_shadow_core(
        _payload(market, dates[2:], 1e6, [], src=src, state=first["state"]))
    # 还原后必须是真正的 set/tuple，且带着前两天的内容继续累加
    assert second["state"]["_state"]["seen"] == {"__vq_set__": sorted(dates)}
    assert second["state"]["_state"]["pair"] == {"__vq_tuple__": [1, 2]}


# ══ 历史预填：防未来函数 ════════════════════════════════════════
@pytest.mark.parametrize("lo", [50, 100, 200])
def test_history_prefill_exposes_past_only_never_future(market, probe, lo):
    """bars 里给全 242 天，但只跑中间 10 天：策略在第 i 个交易日能看到的 history
    必须恰好是前 i 天，一天不多、一天不少。

    run_shadow_core 用 `d < dates[0]` 预填历史。若误写成 `d <= dates[-1]`
    或直接把整个 bars 塞进去，待跑区间之后的行情就会泄漏进 history，
    回测收益会被系统性高估。三个不同起点各自验证预填长度随起点平移。
    """
    all_dates = market.dates(market.R_YEAR)
    closes = market.load(CODE, market.R_YEAR, "qfq").set_index("date")["close"]
    run_dates = all_dates[lo:lo + 10]

    runner.run_shadow_core(_payload(market, run_dates, 1_000_000.0, [], src=PROBE_SRC))
    seen = probe["mod"].SEEN
    assert len(seen) == len(run_dates), f"探针未覆盖全部待跑日：{len(seen)}"
    for (day, hist), expect_day in zip(seen, run_dates):
        assert day == expect_day
        i = all_dates.index(day)
        assert len(hist) == i, f"{day} 可见历史 {len(hist)} 天，应恰为前 {i} 天"
        assert hist[-1] == float(closes.iloc[i - 1]), \
            f"{day} history 末条 {hist[-1]} != 前一交易日收盘 {float(closes.iloc[i-1])}"


def test_prefill_seeds_last_close_for_holding_suspended_whole_window():
    """预填历史同时播种估值价：待跑区间内全程停牌的存量持仓按预填最后一根收盘价计。

    只预填 _hist 不播种 _last_close 时，停牌持仓会退回成本价 —— 影子盘净值
    与真实持仓价值脱节，且这个虚高/虚低的总资产会污染 order_target_percent
    的仓位口径（回测里同样口径，见 test_engine）。
    """
    hist, run = ["20260105", "20260106"], ["20260107", "20260108"]
    code = "600000.SH"
    src = (f'STRATEGY_PARAMS = {{"universe": ["{code}"]}}\n'
           "def handle_bar(ctx, data):\n    return\n")
    def row(d, c):
        return {"date": d, "close": c, "pre_close": c, "open": c, "high": c,
                "low": c, "volume": 1000, "pct_chg": 0, "suspended": "否"}

    payload = {"kind": "shadow", "code": src, "universe": [code],
               "bars": {code: {d: row(d, 30.0) for d in hist}},   # 待跑区间无行情
               "bench": {d: 4000.0 for d in run}, "dates": run, "cash": 0.0,
               "positions": [{"code": code, "shares": 1000, "avg_cost": 10.0}],
               "meta": {}}
    res = runner.run_shadow_core(payload)

    assert [p["equity"] for p in res["equity_curve"]] == [30_000.0, 30_000.0]
    assert res["trades"] == []                       # 停牌不可成交
    assert res["positions"][0]["price"] == 30.0      # 落库现价同口径，非成本价 10


# ══ 池外存量持仓（extra_codes），行情版 ═════════════════════════
def test_out_of_pool_holding_valued_at_real_close_and_sell_only(market):
    """换绑版本后遗留的池外持仓：按快照收盘价估值、可清仓、不可加仓、不进横截面。"""
    pool, extra = CODE, "000001.SZ"
    run_dates = market.dates(market.R_YEAR)[-5:]
    bars = market.bars([pool, extra], market.R_YEAR, "qfq")
    extra_close_d0 = float(bars[extra][run_dates[0]]["close"])
    seen = {}

    def handle(ctx, data):
        e = ctx._engine
        seen.setdefault("xs", {})[ctx.today] = set(ctx.cross_section().keys())
        if ctx.today == run_dates[0]:
            seen["buy"] = e.order_shares(extra, 100)         # 池外加仓：应拒
            seen["equity_d0"] = e.portfolio.value(e._prices())
        if ctx.today == run_dates[1]:
            seen["sell"] = e.order_shares(extra, -10_000)     # 池外清仓：应放行

    eng = BacktestEngine(SimpleNamespace(handle_bar=handle), [pool], bars,
                         market.bench(market.R_YEAR), run_dates, 500_000.0, {},
                         extra_codes=[extra])
    eng.portfolio.positions[extra] = Position(shares=2000, avg_cost=5.0, last_buy_date="")
    res = eng.run()

    assert res.get("error") is None
    assert seen["buy"] is None, "池外标的不得加仓"
    assert seen["sell"] is not None and seen["sell"]["shares"] == 2000
    assert seen["equity_d0"] == pytest.approx(500_000.0 + 2000 * extra_close_d0, abs=1e-6), \
        "池外持仓必须按当日快照收盘价估值，而不是成本价"
    assert all(v == {pool} for v in seen["xs"].values()), "池外标的混进了横截面"
    assert eng.portfolio.positions[extra].shares == 0


def test_out_of_pool_holding_survives_incremental_restart(market):
    """池外持仓在逐日增量补跑中必须一直保留到被显式清仓，
    不能因为「不在新版本候选池」而在落库/重新注入环节丢失。"""
    pool, extra = CODE, "000001.SZ"
    run_dates = market.dates(market.R_YEAR)[-5:]
    bars = market.bars([pool, extra], market.R_YEAR, "qfq")
    bench_full = market.bench(market.R_YEAR)
    src = ("STRATEGY_PARAMS = {'universe': ['600519.SH']}\n"
           "def handle_bar(ctx, data):\n    pass\n")
    cash, positions = 500_000.0, [{"code": extra, "name": "平安银行", "shares": 2000,
                                  "avg_cost": 5.0, "price": 5.0}]
    for d in run_dates:
        res = runner.run_shadow_core({
            "kind": "shadow", "code": src, "universe": [pool], "bars": bars,
            "bench": {d: bench_full[d]}, "dates": [d], "cash": cash,
            "positions": positions, "meta": {}})
        cash, positions = res["cash"], res["positions"]
    held = {p["code"]: p["shares"] for p in positions}
    assert held.get(extra) == 2000, f"池外持仓在增量补跑后丢失：{held}"


# ══ 收盘闸门（北京时间 16:00） ══════════════════════════════════
class _FrozenDatetime:
    """替身 datetime：shadow 只用到 now() 与 strptime()。"""
    now_value = None
    strptime = staticmethod(_dt.strptime)

    @classmethod
    def now(cls, tz=None):
        return cls.now_value


@pytest.fixture
def frozen_bj_clock(monkeypatch):
    monkeypatch.setattr(shadow, "_dt", _FrozenDatetime)

    def set_bj(y, m, d, hh, mm):
        _FrozenDatetime.now_value = _dt(y, m, d, hh, mm, tzinfo=shadow._BJ_TZ)
    return set_bj


def test_session_gate_flips_exactly_at_1600_beijing(frozen_bj_clock):
    """当日 16:00 前不得纳入补跑：盘中数据源返回的是实时快照行（close=盘中价），
    一旦固化进净值曲线且 last_run 前移，当晚收盘后重跑会被「已是最新」挡住，
    永远无法修正。"""
    frozen_bj_clock(2026, 11, 10, 15, 59)
    assert not shadow._session_complete("20261110")
    frozen_bj_clock(2026, 11, 10, 16, 0)
    assert shadow._session_complete("20261110")
    frozen_bj_clock(2026, 11, 10, 23, 30)
    assert shadow._session_complete("20261110")


def test_session_gate_past_and_future_dates(frozen_bj_clock):
    frozen_bj_clock(2026, 11, 10, 9, 30)
    assert shadow._session_complete("20261109"), "历史交易日恒为已收盘"
    assert shadow._session_complete("20240102")
    assert not shadow._session_complete("20261111"), "未来日期不得视为已收盘"


def test_session_gate_uses_beijing_clock_not_host_timezone(frozen_bj_clock, monkeypatch):
    """闸门必须按北京时钟判定，与部署机器时区无关。"""
    monkeypatch.setenv("TZ", "America/New_York")
    frozen_bj_clock(2026, 11, 10, 16, 1)
    assert shadow._session_complete("20261110")
    frozen_bj_clock(2026, 11, 10, 15, 59)
    assert not shadow._session_complete("20261110")


def test_pending_dates_filter_drops_unclosed_session(frozen_bj_clock):
    """_run_account 的 `dates = [d for d in pending if _session_complete(d)]`：
    盘中触发时当日必须被过滤掉，且提示收盘后再跑。"""
    frozen_bj_clock(2026, 11, 10, 10, 0)
    pending = ["20261106", "20261109", "20261110"]
    assert [d for d in pending if shadow._session_complete(d)] == ["20261106", "20261109"]
    frozen_bj_clock(2026, 11, 10, 16, 30)
    assert [d for d in pending if shadow._session_complete(d)] == pending


# ══ last_run 游标 ═══════════════════════════════════════════════
def _mk_account(cash=1_000_000.0, last_run="20261101", universe=("600519.SH",)):
    sid = db.create_strategy("影子盘测试策略")
    vid = db.save_version(sid, "STRATEGY_PARAMS = {'universe': ['600519.SH']}\n"
                               "def handle_bar(ctx, data):\n    pass\n",
                          {"universe": list(universe)})["version_id"]
    return db.create_shadow("acc", sid, vid, cash, last_run)


def test_cursor_up_to_date_returns_no_work(test_db):
    aid = _mk_account(last_run=_date.today().strftime("%Y%m%d"))
    out = shadow._run_account(aid)
    assert out["ran"] == 0 and "已是最新" in out["msg"]


def test_cursor_too_old_raises(test_db):
    old = (_date.today() - timedelta(days=shadow.MAX_CATCHUP_DAYS + 30)).strftime("%Y%m%d")
    aid = _mk_account(last_run=old)
    with pytest.raises(ValueError, match="超过 .* 天"):
        shadow._run_account(aid)


def test_null_cursor_falls_back_to_14_days(test_db, monkeypatch):
    """last_run 为 NULL 时兜底成 today-14（等价 13 天待跑）：
    既不能报「超过 120 天」，也不能报「已是最新」。
    用空行情让流程在取数处停下——能走到取数即证明游标兜底已通过。"""
    aid = _mk_account(last_run=None)
    monkeypatch.setattr(shadow.data_service, "get_bars",
                        lambda *a, **k: pd.DataFrame(columns=["date", "close"]))
    with pytest.raises(ValueError, match="基准行情为空"):
        shadow._run_account(aid)


def test_paused_account_refuses_to_run(test_db):
    aid = _mk_account(last_run="20261101")
    db.set_shadow_status(aid, "paused")
    with pytest.raises(ValueError, match="已暂停"):
        shadow._run_account(aid)


def test_missing_account_or_version_raises(test_db):
    with pytest.raises(ValueError, match="不存在"):
        shadow._run_account("no-such-id")
    aid = _mk_account()
    db.set_shadow_version(aid, "no-such-version")
    with pytest.raises(ValueError, match="策略版本不存在"):
        shadow._run_account(aid)


def test_empty_universe_raises(test_db):
    sid = db.create_strategy("空候选池")
    vid = db.save_version(sid, "code", {"universe": []})["version_id"]
    aid = db.create_shadow("acc", sid, vid, 1e6, "20261101")
    with pytest.raises(ValueError, match="universe 为空"):
        shadow._run_account(aid)


def test_latest_trade_date_raises_on_empty_calendar(monkeypatch):
    """基准日历为空时必须显式报错，不能兜底返回今天——
    否则新账户 last_run=今天，首跑永远「已是最新」，净值曲线无从生成。"""
    monkeypatch.setattr(shadow.data_service, "get_benchmark",
                        lambda *a, **k: pd.DataFrame(columns=["date", "close"]))
    with pytest.raises(ValueError, match="行情日历获取失败"):
        shadow.latest_trade_date(prev=True)


def test_latest_trade_date_prev_returns_second_newest(monkeypatch):
    df = pd.DataFrame({"date": ["20261105", "20261106", "20261109"],
                       "close": [4100.0, 4113.0, 4056.0]})
    monkeypatch.setattr(shadow.data_service, "get_benchmark", lambda *a, **k: df)
    assert shadow.latest_trade_date(prev=False) == "20261109"
    assert shadow.latest_trade_date(prev=True) == "20261106"


# ══ 账户级运行互斥 ══════════════════════════════════════════════
def test_concurrent_run_on_same_account_is_rejected(test_db):
    aid = _mk_account()
    shadow._running.add(aid)
    try:
        assert shadow.is_running(aid)
        with pytest.raises(ValueError, match="正在运行中"):
            shadow.run_account(aid)
    finally:
        shadow._running.discard(aid)
    assert not shadow.is_running(aid)


def test_running_flag_released_even_on_failure(test_db, monkeypatch):
    """异常路径也必须释放互斥标记，否则账户会永久卡在「正在运行中」。"""
    aid = _mk_account()

    def boom(a):
        raise RuntimeError("boom")

    monkeypatch.setattr(shadow, "_run_account", boom)
    with pytest.raises(RuntimeError, match="boom"):
        shadow.run_account(aid)
    assert not shadow.is_running(aid), "异常后未释放账户互斥标记"


def test_other_accounts_unaffected_by_one_running(test_db):
    a, b = _mk_account(), _mk_account()
    shadow._running.add(a)
    try:
        assert shadow.is_running(a) and not shadow.is_running(b)
    finally:
        shadow._running.discard(a)


# ══ 落库原子性 ══════════════════════════════════════════════════
def _seed_run(aid):
    db.save_shadow_run(
        aid,
        [{"date": "20261102", "equity": 1_010_000.0, "cash": 500_000.0}],
        [{"date": "20261102", "code": "600519.SH", "name": "贵州茅台", "side": "buy",
          "shares": 100, "price": 1500.0, "value": 150_000.0}],
        [{"code": "600519.SH", "name": "贵州茅台", "shares": 100,
          "avg_cost": 1500.0, "price": 1510.0}],
        500_000.0, "20261102")


def _state(aid):
    acc = db.get_shadow(aid)
    return (acc["cash"], acc["last_run"], len(db.list_shadow_curve(aid)),
            len(db.list_shadow_trades(aid)), len(db.get_shadow_positions(aid)),
            [c["equity"] for c in db.list_shadow_curve(aid)])


def test_save_shadow_run_rolls_back_everything_on_midway_failure(test_db):
    """单事务：曲线已写、成交写到一半崩了，则曲线/成交/持仓/现金/游标全部回滚。

    分 4 次独立事务时，中途崩溃会留下「曲线已写但 last_run 未推进」的半程状态，
    重跑即产生重复成交——这是必须验证的核心不变量。
    """
    aid = _mk_account(cash=1_000_000.0, last_run="20261101")
    _seed_run(aid)
    before = _state(aid)

    bad_trades = [{"date": "20261103", "code": "600519.SH", "name": "贵州茅台",
                   "side": "buy", "shares": 100, "price": 1500.0, "value": 150_000.0},
                  {"date": "20261104", "code": "600519.SH", "name": "贵州茅台",
                   "side": "sell", "shares": 100, "price": None, "value": 150_000.0}]
    with pytest.raises(TypeError):
        db.save_shadow_run(
            aid,
            [{"date": "20261103", "equity": 1_020_000.0, "cash": 490_000.0},
             {"date": "20261104", "equity": 1_030_000.0, "cash": 480_000.0}],
            bad_trades,
            [{"code": "600519.SH", "name": "贵州茅台", "shares": 0,
              "avg_cost": 0.0, "price": 0.0}],
            480_000.0, "20261104")

    assert _state(aid) == before, f"回滚不彻底：{before} → {_state(aid)}"


def test_successful_run_persists_curve_trades_positions_and_cursor(test_db):
    aid = _mk_account(cash=1_000_000.0, last_run="20261101")
    db.save_shadow_run(
        aid,
        [{"date": "20261102", "equity": 1_010_000.0, "cash": 500_000.0},
         {"date": "20261103", "equity": 1_020_000.0, "cash": 490_000.0}],
        [{"date": "20261102", "code": "600519.SH", "name": "贵州茅台", "side": "buy",
          "shares": 100, "price": 1500.0, "value": 150_000.0}],
        [{"code": "600519.SH", "name": "贵州茅台", "shares": 100,
          "avg_cost": 1500.0, "price": 1520.0}],
        490_000.0, "20261103")
    acc = db.get_shadow(aid)
    assert (acc["cash"], acc["last_run"]) == (490_000.0, "20261103")
    curve = db.list_shadow_curve(aid)
    assert [c["date"] for c in curve] == ["20261102", "20261103"]
    assert curve[-1]["equity"] == 1_020_000.0
    assert len(db.list_shadow_trades(aid)) == 1
    pos = db.get_shadow_positions(aid)
    assert pos[0]["code"] == "600519.SH" and pos[0]["shares"] == 100


def test_rerun_same_day_does_not_duplicate_curve_points(test_db):
    """同一交易日重复落库：曲线按 (account,date) 主键 REPLACE，不得出现重复点。"""
    aid = _mk_account(last_run="20261101")
    row = [{"date": "20261102", "equity": 1_010_000.0, "cash": 500_000.0}]
    db.save_shadow_run(aid, row, [], [], 500_000.0, "20261102")
    db.save_shadow_run(aid, row, [], [], 500_000.0, "20261102")
    assert len(db.list_shadow_curve(aid)) == 1


def test_position_table_is_replaced_not_appended(test_db):
    """持仓表先 DELETE 再 REPLACE：清仓后不得残留 0 股旧行。"""
    aid = _mk_account(last_run="20261101")
    _seed_run(aid)
    assert len(db.get_shadow_positions(aid)) == 1
    db.save_shadow_run(aid, [{"date": "20261103", "equity": 1_000_000.0,
                              "cash": 1_000_000.0}], [], [], 1_000_000.0, "20261103")
    assert db.get_shadow_positions(aid) == []


# ══ 模块级状态落库（O6） ═════════════════════════════════════════
def test_state_and_day_index_persist_alongside_cursor(test_db):
    aid = _mk_account(last_run="20261101")
    db.save_shadow_run(aid, [], [], [], 1_000_000.0, "20261102",
                       state_json='{"_state": {"day": 3}}', day_index=3)
    acc = db.get_shadow(aid)
    assert acc["last_run"] == "20261102"
    assert acc["day_index"] == 3
    assert _json.loads(acc["state_json"]) == {"_state": {"day": 3}}


def test_save_without_state_leaves_existing_state_untouched(test_db):
    """不传 state_json 表示「本次不涉及状态」，必须保持原值——
    写 NULL 会把已有状态清空，等于把 O6 的退化重新引回来。"""
    aid = _mk_account(last_run="20261101")
    db.save_shadow_run(aid, [], [], [], 1e6, "20261102",
                       state_json='{"_state": {"day": 3}}', day_index=3)
    db.save_shadow_run(aid, [], [], [], 1e6, "20261103")
    acc = db.get_shadow(aid)
    assert acc["last_run"] == "20261103", "游标照常推进"
    assert _json.loads(acc["state_json"]) == {"_state": {"day": 3}}, "状态被误清空"
    assert acc["day_index"] == 3


def test_state_rolls_back_with_cursor_on_failure(test_db):
    """状态必须与游标同事务：落库中途失败，state_json / day_index 一起回滚，
    否则重跑会让计数器重复前进。"""
    aid = _mk_account(last_run="20261101")
    db.save_shadow_run(aid, [], [], [], 1e6, "20261102",
                       state_json='{"_state": {"day": 3}}', day_index=3)
    before = db.get_shadow(aid)

    bad_trades = [{"date": "20261103", "code": "600519.SH", "name": "贵州茅台",
                   "side": "buy", "shares": 100, "price": None, "value": 1.0}]
    with pytest.raises(TypeError):
        db.save_shadow_run(aid, [], bad_trades, [], 1e6, "20261103",
                           state_json='{"_state": {"day": 99}}', day_index=99)

    after = db.get_shadow(aid)
    assert (after["last_run"], after["day_index"], after["state_json"]) == \
           (before["last_run"], before["day_index"], before["state_json"]), \
        f"状态未随事务回滚：{before} → {after}"


def test_rebind_version_clears_state_but_keeps_day_index(test_db):
    """换绑版本：旧版本的 _state 结构可能完全不同，必须清空；
    但 day_index 是账户的日历位置，与绑哪个版本无关，必须保留。"""
    aid = _mk_account(last_run="20261101")
    db.save_shadow_run(aid, [], [], [], 1e6, "20261102",
                       state_json='{"_state": {"day": 7}}', day_index=7)
    sid = db.get_shadow(aid)["strategy_id"]
    new_vid = db.save_version(sid, "STRATEGY_PARAMS = {'universe': ['600519.SH']}\n"
                                   "def handle_bar(ctx, data):\n    pass\n",
                              {"universe": ["600519.SH"]})["version_id"]
    assert db.set_shadow_version(aid, new_vid)
    acc = db.get_shadow(aid)
    assert acc["version_id"] == new_vid
    assert acc["state_json"] is None, "换绑后仍留着旧版本的状态"
    assert acc["day_index"] == 7, "day_index 被换绑误清"


def test_new_account_starts_with_empty_state(test_db):
    acc = db.get_shadow(_mk_account(last_run="20261101"))
    assert acc["state_json"] is None
    assert acc["day_index"] == 0


def _recent_weekdays(n: int) -> list[str]:
    """今天之前最近的 n 个工作日（升序）。全部是历史日 → 恒过收盘闸门。"""
    out, d = [], _date.today()
    while len(out) < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
    return sorted(out)


def test_run_account_roundtrips_state_through_db(test_db, monkeypatch):
    """端到端接线：状态从库读出 → 进 payload → 引擎续接 → 写回库。

    前面几条断的是引擎语义，这条断的是 shadow._run_account 与 db 之间的接线：
    任何一处漏传都会让「5 日调仓退化成每日调仓」静默复活。
    """
    code = "600519.SH"
    days = _recent_weekdays(6)
    avail = days[:4]                      # 第一次补跑时数据源只有前 4 天

    def fake_bars(c, start, end, adjust=None, **kw):
        return pd.DataFrame([
            {"date": d, "open": 1500.0, "high": 1520.0, "low": 1490.0,
             "close": 1500.0 + i, "pre_close": 1500.0 + max(i - 1, 0),
             "volume": 1e6, "pct_chg": 0.0, "suspended": "否"}
            for i, d in enumerate(avail)])

    monkeypatch.setattr(shadow.data_service, "get_bars", fake_bars)
    monkeypatch.setattr(shadow.data_service, "get_stock_names", lambda cs: {})
    monkeypatch.setattr(shadow.data_service, "get_financial_history", lambda c: {})
    monkeypatch.setattr(mcp_client, "api_available", lambda: False)

    payloads = []
    core = runner.run_shadow_core
    monkeypatch.setattr(runner, "run_in_subprocess",
                        lambda p, timeout=None: (payloads.append(p), core(p))[1])

    sid = db.create_strategy("状态续接")
    vid = db.save_version(sid, COUNTER_SRC, {"universe": [code]})["version_id"]
    aid = db.create_shadow("acc", sid, vid, 1_000_000.0, days[2])

    out1 = shadow._run_account(aid)                 # 待跑 days[3]
    acc1 = db.get_shadow(aid)
    assert out1["ran"] == 1 and acc1["last_run"] == days[3]
    assert _json.loads(acc1["state_json"])["_state"]["day"] == 1, acc1["state_json"]
    assert acc1["day_index"] == 1
    assert payloads[0]["state"] is None and payloads[0]["day_index"] == 0, \
        "首次补跑不应带任何历史状态"

    avail = days                                    # 数据源补齐到 6 天
    out2 = shadow._run_account(aid)                 # 待跑 days[4], days[5]
    acc2 = db.get_shadow(aid)
    assert out2["ran"] == 2 and acc2["last_run"] == days[5]
    assert payloads[1]["state"] == _json.loads(acc1["state_json"]), \
        "第二次补跑必须把上次落库的状态传进 payload"
    assert payloads[1]["day_index"] == 1
    assert _json.loads(acc2["state_json"])["_state"]["day"] == 3, \
        f"计数器应跨补跑累加到 3，实得 {acc2['state_json']}"
    assert acc2["day_index"] == 3


def test_state_dropped_caveat_surfaces_to_caller(test_db, monkeypatch):
    """存不下的状态字段必须一路披露到 _run_account 的返回值，不能只躺在日志里。"""
    days = _recent_weekdays(3)
    src = ('STRATEGY_PARAMS = {"universe": ["600519.SH"]}\n'
           "_state = {\"d\": None}\n"
           "def handle_bar(ctx, data):\n"
           "    _state[\"d\"] = ctx            # Context 对象不可序列化\n")

    def fake_bars(c, start, end, adjust=None, **kw):
        return pd.DataFrame([{"date": d, "open": 10.0, "high": 10.0, "low": 10.0,
                              "close": 10.0, "pre_close": 10.0, "volume": 1e6,
                              "pct_chg": 0.0, "suspended": "否"} for d in days])

    monkeypatch.setattr(shadow.data_service, "get_bars", fake_bars)
    monkeypatch.setattr(shadow.data_service, "get_stock_names", lambda cs: {})
    monkeypatch.setattr(shadow.data_service, "get_financial_history", lambda c: {})
    monkeypatch.setattr(mcp_client, "api_available", lambda: False)
    core = runner.run_shadow_core
    monkeypatch.setattr(runner, "run_in_subprocess",
                        lambda p, timeout=None: core(p))

    sid = db.create_strategy("状态丢弃披露")
    vid = db.save_version(sid, src, {"universe": ["600519.SH"]})["version_id"]
    aid = db.create_shadow("acc", sid, vid, 1e6, days[0])
    out = shadow._run_account(aid)
    assert out["ran"] == 2
    assert any("无法序列化" in c for c in out["caveats"]), out["caveats"]


def test_run_endpoint_returns_caveats_to_frontend(test_db, api, user, monkeypatch):
    """前端契约：POST /api/shadow/{aid}/run 的响应体必须带 caveats。

    影子盘面板靠这个键弹「口径提示」框（caveats 不落库，运行响应是唯一出口）。
    接口漏了它，前端就静默不提示——用户永远不知道自己的影子盘与回测会背离。
    """
    days = _recent_weekdays(3)
    src = ('STRATEGY_PARAMS = {"universe": ["600519.SH"]}\n'
           "_state = {\"d\": None}\n"
           "def handle_bar(ctx, data):\n"
           "    _state[\"d\"] = ctx            # Context 对象不可序列化\n")

    def fake_bars(c, start, end, adjust=None, **kw):
        return pd.DataFrame([{"date": d, "open": 10.0, "high": 10.0, "low": 10.0,
                              "close": 10.0, "pre_close": 10.0, "volume": 1e6,
                              "pct_chg": 0.0, "suspended": "否"} for d in days])

    monkeypatch.setattr(shadow.data_service, "get_bars", fake_bars)
    monkeypatch.setattr(shadow.data_service, "get_stock_names", lambda cs: {})
    monkeypatch.setattr(shadow.data_service, "get_financial_history", lambda c: {})
    monkeypatch.setattr(mcp_client, "api_available", lambda: False)
    core = runner.run_shadow_core
    monkeypatch.setattr(runner, "run_in_subprocess", lambda p, timeout=None: core(p))

    sid = db.create_strategy("接口 caveats", owner_id=user["uid"])
    vid = db.save_version(sid, src, {"universe": ["600519.SH"]})["version_id"]
    aid = db.create_shadow("acc", sid, vid, 1e6, days[0])

    resp = api.post(f"/api/shadow/{aid}/run", headers=user["headers"])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ran"] == 2, body
    assert "caveats" in body, f"运行响应缺 caveats 键，前端无从提示：{sorted(body)}"
    assert any("无法序列化" in c for c in body["caveats"]), body["caveats"]


def test_run_endpoint_omits_caveats_key_when_nothing_to_disclose(test_db, api, user,
                                                                 monkeypatch):
    """无可披露项时 caveats 是空列表而非缺失/None：前端 `Array.isArray` 判断才稳定。"""
    days = _recent_weekdays(3)
    src = ('STRATEGY_PARAMS = {"universe": ["600519.SH"]}\n'
           "_state = {\"day\": 0}\n"
           "def handle_bar(ctx, data):\n"
           "    _state[\"day\"] += 1\n")

    def fake_bars(c, start, end, adjust=None, **kw):
        return pd.DataFrame([{"date": d, "open": 10.0, "high": 10.0, "low": 10.0,
                              "close": 10.0, "pre_close": 10.0, "volume": 1e6,
                              "pct_chg": 0.0, "suspended": "否"} for d in days])

    monkeypatch.setattr(shadow.data_service, "get_bars", fake_bars)
    monkeypatch.setattr(shadow.data_service, "get_stock_names", lambda cs: {})
    monkeypatch.setattr(shadow.data_service, "get_financial_history", lambda c: {})
    monkeypatch.setattr(mcp_client, "api_available", lambda: False)
    core = runner.run_shadow_core
    monkeypatch.setattr(runner, "run_in_subprocess", lambda p, timeout=None: core(p))

    sid = db.create_strategy("无披露项", owner_id=user["uid"])
    vid = db.save_version(sid, src, {"universe": ["600519.SH"]})["version_id"]
    aid = db.create_shadow("acc", sid, vid, 1e6, days[0])

    body = api.post(f"/api/shadow/{aid}/run", headers=user["headers"]).json()
    assert body["caveats"] == [], body["caveats"]
    # 状态照常续接：day 累加到 2（days[1]、days[2] 两天）
    assert _json.loads(db.get_shadow(aid)["state_json"])["_state"]["day"] == 2


# ══ 子进程隔离（生产路径）与沙箱前置 ════════════════════════════
def test_shadow_core_survives_subprocess_roundtrip(market):
    """生产上影子盘一律经 run_in_subprocess（spawn + Queue）执行：
    payload 必须可 pickle、结果必须与进程内直跑逐位一致。"""
    run_dates = market.dates(market.R_YEAR)[-10:]
    payload = _payload(market, run_dates, 1_000_000.0, [])
    direct = runner.run_shadow_core(payload)
    out = runner.run_in_subprocess(payload, timeout=180)
    assert out["cash"] == pytest.approx(direct["cash"], abs=1e-9)
    assert _norm_trades(out["trades"]) == _norm_trades(direct["trades"])
    assert [(p["code"], p["shares"]) for p in out["positions"]] == \
           [(p["code"], p["shares"]) for p in direct["positions"]]
    assert len(out["equity_curve"]) == len(run_dates)


def test_subprocess_timeout_terminates_runaway_strategy(market):
    """策略死循环必须被超时 terminate，不能拖死服务。"""
    run_dates = market.dates(market.R_YEAR)[-3:]
    payload = _payload(market, run_dates, 1_000_000.0, [],
                       src="STRATEGY_PARAMS = {'universe': ['600519.SH']}\n"
                           "def handle_bar(ctx, data):\n"
                           "    while True:\n"
                           "        pass\n")
    with pytest.raises(TimeoutError, match="超时"):
        runner.run_in_subprocess(payload, timeout=8)


def test_sandbox_rejected_code_never_reaches_engine(market):
    """沙箱不通过的代码必须在 exec 之前被拦下。"""
    payload = _payload(market, market.dates(market.R_YEAR)[-3:], 1_000_000.0, [],
                       src="import os\n"
                           "STRATEGY_PARAMS = {'universe': ['600519.SH']}\n"
                           "def handle_bar(ctx, data):\n    pass\n")
    with pytest.raises(ValueError, match="沙箱校验失败"):
        runner.run_shadow_core(payload)


def test_strategy_exception_preserves_curve_and_reports_date(market):
    """策略在某个交易日抛异常：必须中止并带上出错日期，已跑出的净值曲线保留。"""
    all_dates = market.dates(market.R_YEAR)
    run_dates = all_dates[-6:]
    boom_day = run_dates[3]
    mod = runner._load_strategy(
        "STRATEGY_PARAMS = {'universe': ['600519.SH']}\n"
        "def handle_bar(ctx, data):\n"
        f"    if ctx.today == '{boom_day}':\n"
        "        raise ValueError('策略内部错误')\n")
    eng = BacktestEngine(mod, [CODE], market.bars([CODE], market.R_YEAR, "qfq"),
                         market.bench(market.R_YEAR), run_dates, 1_000_000.0, {})
    res = eng.run()
    assert res.get("error") and boom_day in res["error"], res
    assert len(eng.equity_curve) == 3, "出错日之前的净值曲线应保留"
