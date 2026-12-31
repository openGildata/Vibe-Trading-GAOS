"""行情数据链路准确性：内部一致性 + 跨路径互验（快照驱动，默认离线）。

数据来自 tests/fixtures/market/ 的确定性合成快照（由 tests/make_fixtures.py 生成，
种子与 sha256 见 manifest.json），不包含任何厂商行情。三层基准：

  L1 内部自洽   数据自己跟自己必须一致：涨跌幅与价格自洽、OHLC 关系合法、
                交易日历无周末无重复、前复权是不复权的等比缩放且锚定最新价。
  L2 跨路径互验 同一标的同一区间，具名接口与综合问数两条归一化路径必须逐日逐字段
                一致；不同标的的交易日集合必须一致；标的分类必须路由到正确接口。
  L3 锚点值     生成器按测试契约写入的若干收盘点位与整行字段；快照被悄悄改动
                （sha256 不符）或生成器漂移都会失败。

已确认缺陷曾用 xfail(strict=True) 标注 [D*] 编号（修好后用例会以 XPASS 失败，提示摘掉标记，
避免缺陷被静默"修好"而无人知晓）。三轮修复后标记已全部摘除、改写为常规回归用例；
其中 [D3] 的原判根因被出网实测推翻、用例重写。历史修复记录见 docs/archive/testing-report.md。
"""
import datetime as dt
import hashlib
import io

import httpx
import pandas as pd
import pytest

from app import agent, config, data_service, mcp_client, shannon


# ── L3 锚点值（由 tests/make_fixtures.py 按契约写入） ───────────
ANCHOR_CLOSES = {
    #                   20240628                          20241231
    "000300.SH": {"20240628": 3461.66, "20241231": 3934.91},   # 沪深300
    "000001.SH": {"20240628": 2967.40, "20241231": 3351.76},   # 上证综指
    "600519.SH": {"20240628": 1467.39, "20241231": 1524.00},   # 贵州茅台
    "000001.SZ": {"20240628": 10.15,   "20241231": 11.70},     # 平安银行
    "300750.SZ": {"20240628": 180.03,  "20241231": 266.00},    # 宁德时代
    "688111.SH": {"20240628": 227.50,  "20241231": 286.39},    # 金山办公
    "510300.SH": {"20240628": 3.487,   "20241231": 4.022},     # 沪深300ETF
    "002501.SZ": {"20240628": 1.04,    "20241231": 1.60},      # *ST利源
    "920001.BJ": {"20240628": 7.69,    "20241231": 16.77},     # 纬达光电
}
# 沪深300 2024-12-31 完整一档（含前收盘与涨跌幅），核对整行而非只核收盘
ANCHOR_ROW = {
    "code": "000300.SH", "date": "20241231",
    "open": 3995.87, "high": 4004.35, "low": 3934.91, "close": 3934.91,
    "pre_close": 3999.05, "pct_chg": -1.60,
}
# 近期区间末日（2026-11-09）沪深300 收盘
ANCHOR_LATEST = {"code": "000300.SH", "date": "20261109", "close": 4056.11,
                 "pre_close": 4054.28}

TRADING_DAYS_2024 = 242      # 2024 年 A 股交易日数（快照按真实日历构造）
TRADING_DAYS_RECENT = 65     # 20260801~20261109 的交易日数
# 2024 年法定节假日休市日（不得出现在交易日历里）
HOLIDAYS_2024 = ["20240101",   # 元旦
                 "20240212",   # 春节
                 "20240405",   # 清明
                 "20240501",   # 劳动节
                 "20240610",   # 端午
                 "20240917",   # 中秋
                 "20241001"]   # 国庆
# 合成快照约定的两次除权除息日（用于验证前复权阶跃识别）
MAOTAI_EX_DIV_2024 = {"20240619", "20241220"}

STD_NUM_COLS = ["open", "high", "low", "close", "pre_close", "volume", "pct_chg"]


def _one_cent_rel(prices: pd.Series) -> float:
    """价格按最小变动单位取整 → 一分钱舍入造成的最大相对误差（复权比值容差基准）。"""
    return float(0.01 / prices.min())


def _qfq_ratio(market, code, rng):
    raw = market.load(code, rng, "raw").set_index("date")
    qfq = market.load(code, rng, "qfq").set_index("date")
    idx = raw.index.intersection(qfq.index)
    return qfq.loc[idx, "close"] / raw.loc[idx, "close"], raw.loc[idx, "close"]


# ══ L1：内部自洽 ════════════════════════════════════════════════
def test_snapshot_row_counts_match_real_trading_days(market):
    """行数即交易日数：2024 全年 242 天是 A 股公开可核对的事实。"""
    for code in market.codes:
        assert len(market.load(code, market.R_YEAR, "raw")) == TRADING_DAYS_2024, code
        assert len(market.load(code, market.R_RECENT, "raw")) == TRADING_DAYS_RECENT, code


def test_calendar_has_no_weekend_no_duplicate_and_is_sorted(market):
    for code in market.codes:
        for rng in (market.R_YEAR, market.R_RECENT):
            d = market.load(code, rng, "raw")["date"]
            assert d.is_unique, f"{code} {rng} 存在重复交易日"
            assert list(d) == sorted(d), f"{code} {rng} 未按日期升序"
            weekend = [s for s in d
                       if dt.date(int(s[:4]), int(s[4:6]), int(s[6:])).weekday() >= 5]
            assert not weekend, f"{code} {rng} 出现周末交易日 {weekend[:3]}"


def test_calendar_excludes_public_holidays(market):
    dates = set(market.load(market.BENCH, market.R_YEAR, "raw")["date"])
    hit = [h for h in HOLIDAYS_2024 if h in dates]
    assert not hit, f"法定节假日被当成交易日：{hit}"


def test_calendar_identical_across_all_instruments(market):
    """沪深300/上证综指/沪深个股/创业板/科创板/ETF/ST/北交所共用同一交易日历。"""
    for rng in (market.R_YEAR, market.R_RECENT):
        base = set(market.load(market.BENCH, rng, "raw")["date"])
        for code in market.codes:
            s = set(market.load(code, rng, "raw")["date"])
            assert s == base, f"{code} {rng} 日历与基准不一致：仅基准 {sorted(base - s)[:3]}，" \
                              f"仅该标的 {sorted(s - base)[:3]}"


def test_pct_chg_consistent_with_price_ratio(market):
    """聚源 pct_chg 保留 2 位小数 → 与 close/pre_close-1 的偏差上界为 0.005；
    实测全样本最大偏差 0.005124，留一倍余量取 0.011。"""
    worst = 0.0
    for code in market.codes:
        for rng in (market.R_YEAR, market.R_RECENT):
            d = market.load(code, rng, "raw")
            calc = (d["close"] / d["pre_close"] - 1) * 100
            diff = float((calc - d["pct_chg"]).abs().max())
            worst = max(worst, diff)
            assert diff <= 0.011, f"{code} {rng} 涨跌幅与价格不自洽，max|Δ|={diff:.6f}"
    assert worst > 0.0, "偏差恒为 0 说明 pct_chg 可能是本地算出来的，而非数据源真实字段"


def test_ohlc_relations_and_volume_sign(market):
    for code in market.codes:
        for rng in (market.R_YEAR, market.R_RECENT):
            d = market.load(code, rng, "raw")
            assert (d["low"] <= d["high"]).all(), f"{code} {rng} 出现 low > high"
            for f in ("open", "close"):
                assert (d[f] >= d["low"]).all(), f"{code} {rng} {f} 低于最低价"
                assert (d[f] <= d["high"]).all(), f"{code} {rng} {f} 高于最高价"
            assert (d["volume"] >= 0).all(), f"{code} {rng} 出现负成交量"
            assert (d["close"] > 0).all(), f"{code} {rng} 出现非正收盘价"


def test_no_missing_values_in_standard_numeric_columns(market):
    for code in market.codes:
        for rng in (market.R_YEAR, market.R_RECENT):
            d = market.load(code, rng, "raw")
            for c in STD_NUM_COLS:
                assert c in d.columns, f"{code} {rng} 缺标准列 {c}（列名归一化失败）"
                assert d[c].notna().all(), f"{code} {rng} 列 {c} 含缺失值"
                assert pd.api.types.is_numeric_dtype(d[c]), f"{code} {rng} 列 {c} 未转成数值"


def test_qfq_is_proportional_rescaling_of_all_ohlc(market):
    """前复权是等比缩放：同一天 open/high/low/close 的复权比值必须一致。

    容差 = 一分钱舍入的相对量级（聚源价格保留 2 位小数），实测最大偏离均
    不超过该量级；若某个字段被单独错配（如 high 拿了不复权值），偏离会大一个量级。
    """
    for code in market.stocks:
        for rng in (market.R_YEAR, market.R_RECENT):
            raw = market.load(code, rng, "raw").set_index("date")
            qfq = market.load(code, rng, "qfq").set_index("date")
            idx = raw.index.intersection(qfq.index)
            tol = _one_cent_rel(raw.loc[idx, "close"]) * 2
            for f in ("open", "high", "low"):
                r = qfq.loc[idx, f] / raw.loc[idx, f]
                c = qfq.loc[idx, "close"] / raw.loc[idx, "close"]
                spread = float((r - c).abs().max())
                assert spread <= tol, \
                    f"{code} {rng} 字段 {f} 复权比值与 close 偏离 {spread:.2e} > 容差 {tol:.2e}"


def test_qfq_never_exceeds_raw_price(market):
    """前复权把历史价格按分红下调，复权价不得高于不复权价（末日相等除外）。"""
    for code in market.stocks:
        for rng in (market.R_YEAR, market.R_RECENT):
            ratio, raw = _qfq_ratio(market, code, rng)
            tol = _one_cent_rel(raw)
            assert float(ratio.max()) <= 1.0 + tol, \
                f"{code} {rng} 前复权价高于不复权价：ratio max={ratio.max():.6f}"


def test_qfq_ratio_is_monotone_nondecreasing(market):
    """越早的交易日被下调得越多 → 复权比值随时间单调不减（容差=一分钱舍入）。"""
    for code in market.stocks:
        for rng in (market.R_YEAR, market.R_RECENT):
            ratio, raw = _qfq_ratio(market, code, rng)
            tol = _one_cent_rel(raw) * 2
            drops = ratio.diff()
            assert float(drops.min()) >= -tol, \
                f"{code} {rng} 复权比值出现倒退 {drops.min():.6f}（除权因子方向错）"


def test_qfq_anchored_to_latest_close(market):
    """前复权的定义：序列最后一天的复权价 == 不复权价（比值 1.0）。

    前提是快照末日之后没有新的除权除息。生成器把近期区间的复权因子固定为 1.0；
    若新增除权事件，需要同步调整生成器的 QFQ_STEPS 与末日因子。
    """
    for code in market.stocks:
        ratio, raw = _qfq_ratio(market, code, market.R_RECENT)
        tol = _one_cent_rel(raw)
        assert abs(float(ratio.iloc[-1]) - 1.0) <= tol, \
            f"{code} 前复权未锚定最新价：末日比值 {ratio.iloc[-1]:.6f}"


def test_qfq_step_days_match_maotai_real_ex_dividend_dates(market):
    """复权比值的阶跃日必须等于生成器约定的除权除息日。

    贵州茅台 2024 年两次：20240619（2023 年度权益分派）、20241220（首次中期分红）。
    阶跃阈值取一分钱舍入噪声的 10 倍与 1e-4 的较大者——茅台价格约 ¥1500，
    舍入噪声约 7e-6，约定阶跃约 1.5e-2，两者相差三个数量级，不会混淆。
    """
    code = "600519.SH"
    ratio, raw = _qfq_ratio(market, code, market.R_YEAR)
    thresh = max(1e-4, _one_cent_rel(raw) * 10)
    steps = {d for d, v in ratio.diff().abs().items()
             if v == v and v > thresh}
    assert steps == MAOTAI_EX_DIV_2024, \
        f"复权阶跃日 {sorted(steps)} 与约定除权除息日 {sorted(MAOTAI_EX_DIV_2024)} 不符"


def test_qfq_only_shifts_prices_not_returns(market):
    """复权只改价格水平、不改日收益率：复权比值未变的日子，两种口径算出的
    日收益率必须一致；只有除权除息日（比值阶跃）才允许不同。

    容差按「当日价格」逐日算而非全窗口最小价——低价股（如 ¥8 的北交所标的）
    一分钱舍入的相对量级比高价股大两个数量级，用全局值会把除权日
    误判成舍入噪声。
    """
    for code in market.stocks:
        for rng in (market.R_YEAR, market.R_RECENT):
            raw = market.load(code, rng, "raw").set_index("date")["close"]
            qfq = market.load(code, rng, "qfq").set_index("date")["close"]
            idx = raw.index.intersection(qfq.index)
            raw, qfq = raw.loc[idx], qfq.loc[idx]
            ratio = qfq / raw
            tol = 0.02 / raw                       # 逐日一分钱舍入的相对量级（含 4 倍余量）
            step = ratio.diff().abs() > tol        # 除权除息日
            gap = (raw.pct_change() - qfq.pct_change()).abs()
            same = (~step) & gap.notna()
            lim = (tol * 2)[same]                  # 逐日容差，需与筛选后的索引对齐
            g = gap[same]
            bad = g[g > lim]
            assert bad.empty, \
                f"{code} {rng} 非除权日两种口径收益率不一致：{list(bad.index)[:5]}"
            n_step = int(step.sum())
            assert n_step <= 12, f"{code} {rng} 一年内出现 {n_step} 个除权除息日，" \
                                 f"多到不可能是合理的分红事件（复权因子可能被逐日重算）"


# ══ L2：跨接口互验 ══════════════════════════════════════════════
@pytest.mark.parametrize("code", ["000300.SH", "600519.SH"])
def test_named_api_and_fin_general_query_agree_exactly(market, code):
    """具名接口（IndexDailyQuote/StockDailyQuote）与综合问数（FinGeneralQuery）
    取同一标的同一区间，242 个交易日 7 个数值字段必须逐位相等。

    这是对「列名归一化 + markdown 表解析 + 单位处理」整条链路最硬的校验：
    两条路径的返回表列名与列序都不同，任一处映射错位都会在这里暴露。
    """
    a = market.load(code, market.R_YEAR, "raw").set_index("date")
    b = market.load(code, market.R_YEAR, "fingeneral").set_index("date")
    idx = a.index.intersection(b.index)
    assert len(idx) == TRADING_DAYS_2024, f"公共交易日 {len(idx)} != {TRADING_DAYS_2024}"
    assert set(a.columns) == set(b.columns), \
        f"两条路径列集合不一致：仅具名 {set(a.columns) - set(b.columns)}，" \
        f"仅问数 {set(b.columns) - set(a.columns)}"
    for f in STD_NUM_COLS:
        delta = float((a.loc[idx, f] - b.loc[idx, f]).abs().max())
        assert delta == 0.0, f"{code} 字段 {f} 两条路径不一致，max|Δ|={delta}"
    assert list(a.loc[idx, "suspended"]) == list(b.loc[idx, "suspended"])


def test_normalize_bars_filters_dual_code_and_dedupes(market):
    """[D1 已修] 留存快照 000300.SH__20260801_20261109__fingeneral.csv 就是缺陷证据：
    综合问数把沪深300 的两个聚源代码（000300.SH 与 399300.SZ）一起返回，
    65 个交易日给出 130 行。normalize_bars 现在按期望代码过滤 + 按 date 去重。

    重复行的危害不只是多占空间：runner 用 {r["date"]: r} 字典推导侥幸去了重，
    但保留哪一行取决于返回顺序（非标准列随机缺失），而任何按 len(df)/iloc[i]
    位置取数的下游代码会直接错位。
    """
    p = market.dir / "000300.SH__20260801_20261109__fingeneral.csv"
    if not p.exists():
        pytest.skip("缺陷样本文件缺失（由 tests/make_fixtures.py 生成）")
    raw = pd.read_csv(p, dtype={"date": str})
    assert len(raw) == 2 * TRADING_DAYS_RECENT, \
        f"缺陷前提变了：留存快照不是双代码形态（{len(raw)} 行）"
    assert not raw["date"].is_unique, "留存快照本该每个交易日重复两行"

    out = mcp_client.normalize_bars(raw, "000300.SH")
    assert out["date"].is_unique, f"去重后仍有重复交易日：{len(out)} 行"
    assert len(out) == TRADING_DAYS_RECENT
    assert set(out["code"].astype(str).str.strip().str.upper()) == {"000300.SH"}

    # 不传期望代码时也必须去重：一日一行是日线序列的不变量
    assert mcp_client.normalize_bars(raw)["date"].is_unique


def test_normalize_bars_keeps_all_rows_when_expect_code_absent():
    """期望代码不在表里时保留全部行（只告警），不能把数据过滤成空。"""
    raw = pd.DataFrame([{"date": "20240102", "close": 10.0, "code": "600519.SH"},
                        {"date": "20240103", "close": 10.5, "code": "600519.SH"}])
    assert len(mcp_client.normalize_bars(raw, "000001.SZ")) == 2


def test_empty_fetch_result_is_never_cached():
    """[D2 已修] 数据源偶发返回实时快照表 → 过滤到请求区间后 0 行。

    旧版照样 REPLACE INTO bars_cache，空结果被缓存 7 天（前复权 TTL），期间所有
    查询都拿空、标的被 runner 当成「区间内无行情」静默剔除。空结果必须绝不落缓存。
    """
    from app import store

    code, start, end = "600519.SH", "20240101", "20240229"
    key = data_service._key(code, start, end, "前复权")
    data_service._init_cache()
    with store.conn() as c:
        c.execute("DELETE FROM bars_cache WHERE cache_key=%s", (key,))

    orig = data_service._fetch_daily
    # 模拟数据源返回区间外的实时快照行：normalize 后过滤到区间即空
    data_service._fetch_daily = lambda *a, **k: pd.DataFrame(
        [{"date": "20261109", "close": 1400.0}])
    try:
        assert len(data_service.get_bars(code, start, end, adjust="前复权")) == 0
        with store.conn() as c:
            hit = c.execute("SELECT cache_key FROM bars_cache WHERE cache_key=%s",
                            (key,)).fetchone()
        assert hit is None, "空结果被写进 bars_cache，会污染 TTL 内的后续查询"
    finally:
        data_service._fetch_daily = orig


def test_non_empty_fetch_result_is_still_cached():
    """反向对照：非空结果照常落缓存，上面的守卫不是把缓存整个关掉了。"""
    from app import store

    code, start, end = "600519.SH", "20240101", "20240228"
    key = data_service._key(code, start, end, "前复权")
    data_service._init_cache()
    with store.conn() as c:
        c.execute("DELETE FROM bars_cache WHERE cache_key=%s", (key,))

    orig = data_service._fetch_daily
    data_service._fetch_daily = lambda *a, **k: pd.DataFrame(
        [{"date": "20240102", "close": 1685.0}, {"date": "20240103", "close": 1690.0}])
    try:
        assert len(data_service.get_bars(code, start, end, adjust="前复权")) == 2
        with store.conn() as c:
            hit = c.execute("SELECT csv_text FROM bars_cache WHERE cache_key=%s",
                            (key,)).fetchone()
        assert hit is not None, "非空结果没有落缓存"
        assert len(pd.read_csv(io.StringIO(hit["csv_text"]), dtype={"date": str})) == 2
    finally:
        data_service._fetch_daily = orig
        with store.conn() as c:
            c.execute("DELETE FROM bars_cache WHERE cache_key=%s", (key,))


# ── 综合问数返回实时快照表：形态识别 ────────────────────────────
# 综合问数端点对同一问法会返回实时快照表、历史日线或双代码重复行等不同形态。
# 生产取数已不走该端点，但 `mcp_client.is_realtime_snapshot` 仍是识别兜底路径的
# 第一道关口；下面的列清单按线上捕获的形态构造（列名即契约）。
_INDEX_SNAPSHOT_COLS = ["指数名称", "聚源代码", "交易时间", "交易状态", "最新(点)",
                        "开盘(点)", "涨跌(点)", "涨跌幅(%)", "振幅(%)", "最高(点)",
                        "最低(点)", "昨收(点)", "总成交量", "成交额", "换手率(%)",
                        "量比", "委比(%)", "委差", "上涨家数", "平盘家数", "下跌家数"]
_INDEX_HISTORY_COLS = ["指数名称", "聚源代码", "交易日", "收盘价(点)", "昨收盘(点)",
                       "今开盘(点)", "最高价(点)", "最低价(点)", "涨跌(点)",
                       "涨跌幅(%)", "成交量(万股)", "成交额(亿元)", "指数市值(亿元)"]
_STOCK_HISTORY_COLS = ["聚源代码", "证券简称", "交易日", "前收盘", "开盘价", "最高价",
                       "最低价", "收盘价", "成交量", "涨跌幅", "是否停牌"]


@pytest.mark.parametrize("cols,expect", [
    (_INDEX_SNAPSHOT_COLS, True),          # 实测：指数问法拿到的实时快照表（21 列）
    (_INDEX_HISTORY_COLS, False),          # 实测：同一问法拿到的历史日线（13 列）
    (_STOCK_HISTORY_COLS, False),          # 股票历史日线
    (["交易时间", "最新价", "委比"], True),   # 场内基金快照表同样以「交易时间」起头
    (["date", "code", "open", "close"], False),   # normalize_bars 之后的标准列名
])
def test_realtime_snapshot_detector_on_captured_shapes(cols, expect):
    assert mcp_client.is_realtime_snapshot(pd.DataFrame([{c: 0 for c in cols}])) is expect


def test_snapshot_detector_treats_empty_as_not_snapshot():
    """空表是「区间内确无数据」，另有处理路径。判成快照表会把一次正常的空结果
    放大成 4 次重试 + 一条假异常。"""
    assert mcp_client.is_realtime_snapshot(pd.DataFrame()) is False
    assert mcp_client.is_realtime_snapshot(pd.DataFrame(columns=_INDEX_SNAPSHOT_COLS)) is False
    assert mcp_client.is_realtime_snapshot(None) is False


def test_describe_routes_every_snapshot_code_to_right_api(market):
    """标的分类必须路由到正确接口：指数走 IndexDailyQuote、场内基金走
    FundIntradayDailyQuote、股票走 StockDailyQuote。分类错则取不到数或取错标的。"""
    expect = {"000300.SH": "指数", "000001.SH": "指数", "600519.SH": "沪市A股",
              "000001.SZ": "深市A股", "300750.SZ": "深市A股", "688111.SH": "沪市A股",
              "510300.SH": "场内基金", "002501.SZ": "深市A股", "920001.BJ": "证券"}
    for code in market.codes:
        assert data_service._describe(code) == expect[code], code
    # 指数判定必须带后缀：000016.SZ 是深康佳A（股票），000016.SH 是上证50（指数）
    assert data_service._describe("000016.SH") == "指数"
    assert data_service._describe("000016.SZ") == "深市A股"


def test_etf_forced_to_unadjusted_cache_key(test_db):
    """场内基金无复权口径：get_bars 必须把 adjust 强制成「不复权」，
    否则同一 ETF 会按前复权/不复权各存一份缓存且 TTL 不同。"""
    from types import SimpleNamespace

    seen = {}

    def fake(name, code, start, end, adjust):
        seen["adjust"] = adjust
        return pd.DataFrame([{"date": start, "close": 4.0}])

    orig, orig_mc = data_service._fetch_daily, data_service.mcp_client
    data_service._fetch_daily = fake
    data_service.mcp_client = SimpleNamespace(
        normalize_bars=lambda df, expect_code="": df, api_available=lambda: False,
        is_index_code=mcp_client.is_index_code, is_etf_code=mcp_client.is_etf_code,
        INDEX_NAMES=mcp_client.INDEX_NAMES, ETF_NAMES=mcp_client.ETF_NAMES)
    data_service._init_cache()                    # 在测试库重建缓存表
    try:
        data_service.get_bars("510300.SH", "20240101", "20240131", adjust="前复权")
    finally:
        data_service._fetch_daily, data_service.mcp_client = orig, orig_mc
    assert seen["adjust"] == "不复权"


# ══ L3：锚点值 ══════════════════════════════════════════════════
def test_anchor_closes_2024(market):
    """9 只标的 × 2 个交易日的收盘锚点（由生成器按契约写入）。"""
    for code, days in ANCHOR_CLOSES.items():
        d = market.load(code, market.R_YEAR, "raw").set_index("date")
        for day, close in days.items():
            assert d.loc[day, "close"] == pytest.approx(close, abs=1e-9), \
                f"{code} {day} 收盘应为 {close}，快照为 {d.loc[day, 'close']}"


def test_anchor_full_row(market):
    """整行核对（不只收盘）：沪深300 2024-12-31。"""
    d = market.load(ANCHOR_ROW["code"], market.R_YEAR, "raw").set_index("date")
    row = d.loc[ANCHOR_ROW["date"]]
    for f in ("open", "high", "low", "close", "pre_close", "pct_chg"):
        assert row[f] == pytest.approx(ANCHOR_ROW[f], abs=1e-9), f


def test_anchor_latest_bench_close(market):
    """近期区间末日：沪深300 2026-11-09 收盘锚点。"""
    d = market.load(ANCHOR_LATEST["code"], market.R_RECENT, "raw").set_index("date")
    row = d.loc[ANCHOR_LATEST["date"]]
    assert row["close"] == pytest.approx(ANCHOR_LATEST["close"], abs=1e-9)
    assert row["pre_close"] == pytest.approx(ANCHOR_LATEST["pre_close"], abs=1e-9)
    assert d.index.max() == ANCHOR_LATEST["date"], "快照末日应等于约定区间的最后交易日"


def test_manifest_sha256_matches_snapshot_files(market):
    """快照与 manifest 的 sha256 必须一致：防止 CSV 被悄悄改动而真值断言未同步。"""
    bad = []
    for name, meta in {**market.manifest["files"],
                       **market.manifest.get("retained_artifacts", {})}.items():
        p = market.dir / name
        if not p.exists():
            bad.append(f"{name} 缺失")
            continue
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if actual != meta["sha256"]:
            bad.append(f"{name} sha256 不符")
    assert not bad, bad


# ══ 因子链路：估值 / 财务 / 行业 ════════════════════════════════
def test_valuation_covers_every_trading_day_with_sane_values(market):
    val = market.factors["valuation"]
    dates = set(market.load("600519.SH", market.R_RECENT, "raw")["date"])
    assert set(val) == dates, \
        f"估值日期与交易日历不一致：多 {sorted(set(val) - dates)[:3]}，缺 {sorted(dates - set(val))[:3]}"
    for d, rec in val.items():
        for f in ("total_mv", "float_mv", "free_float_mv", "pe_ttm", "pb"):
            assert f in rec, f"{d} 缺估值字段 {f}"
        # 总市值 ≥ 流通市值 ≥ 自由流通市值；茅台为正盈利公司，PE/PB 必须为正
        assert rec["total_mv"] >= rec["float_mv"] >= rec["free_float_mv"], f"{d} 市值口径倒挂"
        assert rec["pe_ttm"] > 0 and rec["pb"] > 0, f"{d} PE/PB 非正：{rec}"


def test_financial_effective_date_is_report_period_plus_lag(market):
    """财务因子生效日 = 报告期 + FIN_LAG_DAYS（90 天），是防未来函数的关键口径。"""
    lag = market.factors["fin_lag_days"]
    assert lag == data_service.FIN_LAG_DAYS
    quarters = {"0331", "0630", "0930", "1231"}
    eff = sorted(market.factors["financial_history"])
    assert len(eff) == 12, f"应有 12 个报告期，实际 {len(eff)}"
    for e in eff:
        rep = dt.date(int(e[:4]), int(e[4:6]), int(e[6:])) - dt.timedelta(days=lag)
        assert rep.strftime("%m%d") in quarters, f"生效日 {e} 反推报告期 {rep} 不是季度末"


def test_financial_forward_fill_never_looks_ahead(market):
    """任一交易日 T 用到的财务数据，其生效日必须 ≤ T（runner 用 bisect_right 前向填充）。"""
    import bisect
    fin = market.factors["financial_history"]
    eff = sorted(fin)
    dates = market.load("600519.SH", market.R_RECENT, "raw")["date"].tolist()
    used = 0
    for d in dates:
        i = bisect.bisect_right(eff, d) - 1
        if i < 0:
            continue                      # 早于首个生效日：无数据可用，正确
        used += 1
        assert eff[i] <= d, f"{d} 用到了未来生效的财务数据 {eff[i]}"
        if i + 1 < len(eff):
            assert eff[i + 1] > d, f"{d} 本应用到更近的生效日 {eff[i + 1]}"
    assert used == len(dates), "近期区间应每个交易日都能取到财务因子"


@pytest.mark.parametrize("name,expected", [
    # 快照里聚源对「净资产收益率ROE」这种含糊问法实际返回的三个指标名
    ("净资产收益率(摊薄)同比增长率", "roe_yoy"),
    ("净利润同比增长率", "ni_yoy"),
    ("营业收入同比增长率", "rev_yoy"),
    # 水平值：全/半角括号、加权口径、ROE 简写都必须落到 roe
    ("净资产收益率(摊薄)", "roe"),
    ("净资产收益率（摊薄）", "roe"),
    ("净资产收益率(加权)", "roe"),
    ("净资产收益率", "roe"),
    ("ROE", "roe"),
    ("ROE(摊薄)", "roe"),
    ("净资产收益率 ROE", "roe"),
    # 增长率的各种写法
    ("ROE同比增长率", "roe_yoy"),
    ("净资产收益率-同比增长率", "roe_yoy"),   # 含「同比」→ 只能落增长率字段
    ("营业收入-同比增长率", "rev_yoy"),
    ("净利润-同比增长率", "ni_yoy"),
    # 语义不明的一律不映射：错值比缺值危险得多
    ("营业收入", ""),
    ("资产负债率", ""),
    ("", ""),
])
def test_fin_metric_matcher_separates_level_from_growth(name, expected):
    """[D4 已修] 水平值字段绝不允许命中含「同比/增长」的指标名，反之亦然。

    旧版裸子串匹配 '净资产收益率' 命中了「净资产收益率(摊薄)同比增长率」，
    于是把 ROE 的同比增长率存进了 roe——不报错、不告警，回测照常出结果。
    """
    assert data_service._match_fin_metric(name) == expected


def test_recorded_roe_values_were_actually_growth_rates(market):
    """[D4 已修] 症状侧留档：快照是按修复前的匹配规则录的，里面 roe 存的其实是
    ROE 同比增长率。贵州茅台 ROE 常年 20% 以上，不可能为负。

    快照本身是不可变证据，不改；这条用例锁定「修复后同一批指标名不会再映射到 roe」，
    并把当时的错值留作回归对照——若哪天 roe 又出现这种量级，说明匹配规则退回去了。
    """
    factors = market.factors
    names = factors["financial_metric_names"]
    growth = [n for n in names if "同比" in n or "增长" in n]
    assert growth, f"快照指标名里没有增长率类指标，前提变了：{names}"
    # 快照里那批指标名，用修复后的匹配规则一个都不会落到 roe
    assert not [n for n in names if data_service._match_fin_metric(n) == "roe"], \
        f"修复后仍有增长率指标映射到 roe：{names}"
    roe = [v["roe"] for v in factors["financial_history"].values() if "roe" in v]
    assert roe, "快照里应有当时被误标为 roe 的值"
    assert [v for v in roe if v < 0], "快照应含负值（茅台不可能负 ROE，坐实是增长率）"
    assert max(roe) < 15, f"这些值的量级是增长率而非茅台的 ROE 水平：max={max(roe)}"


def test_industry_is_sw_level1(market):
    assert market.factors["industry"] == "食品饮料"


# ══ live：出网做数据漂移检测 ════════════════════════════════════
