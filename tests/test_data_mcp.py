"""聚源数据链路：MCP 细化接口解析/重试 + 行情缓存读写规则。

覆盖：
1. _tables_from_res：两种返回结构解析、空结果诊断、业务错误直抛。
2. call_api_tool：code=0 无表格自动重试一次（聚源 NL 瞬时解析失败），
   业务错误/表格式异常不消耗重试。
3. get_bars 缓存：end=当天（北京时间）时只写不读（盘中快照不钉死当日 key、
   不污染历史查询）；历史区间照常命中。
4. 指数解析：常用指数走本地别名表；指数表裸代码按指数号段推后缀，
   指数不再被股票号段误判成深市股票（沪深300→000300.SZ 之类）；
   _describe 按「指数」口径路由取数；index_constituents 支持 topk 截取
   （指数轮动以成分股为候选池，指数不可当股票交易）。
"""
import json
import time
from datetime import date as _d, datetime as _dt, timedelta
from types import SimpleNamespace
from unittest import mock

import pandas as pd
import pytest

from app import data_service, mcp_client, store

_MD = "|证券代码|证券简称|\n|---|---|\n|000001.SZ|平安银行|"


def _res_table():
    return {"result": {"content": [{"text": json.dumps(
        {"code": 0, "results": [{"api_name": "X", "table_markdown": _MD}]})}]}}


def _res_empty(message="为您找到0条数据"):
    return {"result": {"content": [{"text": json.dumps(
        {"code": 0, "results": [], "message": message})}]}}


def _res_biz_error():
    return {"result": {"content": [{"text": json.dumps(
        {"code": 500, "message": "参数错误"})}]}}


# ── 返回结构解析 ───────────────────────────────────────────────
def test_content_inner_json_with_table():
    tables, _ = mcp_client._tables_from_res(_res_table())
    assert len(tables) == 1
    assert list(tables[0].columns) == ["证券代码", "证券简称"]


def test_content_inner_json_empty_results_gives_diag():
    tables, diag = mcp_client._tables_from_res(_res_empty())
    assert tables == []
    assert "为您找到0条数据" in diag


def test_business_error_raises_without_retry_value():
    with pytest.raises(mcp_client.MCPError, match="业务错误"):
        mcp_client._tables_from_res(_res_biz_error())


def test_legacy_shape_results_direct():
    res = {"result": {"results": [{"table_markdown": _MD}]}}
    tables, _ = mcp_client._tables_from_res(res)
    assert len(tables) == 1


def test_no_table_markdown_key_counts_as_empty():
    """results 有条目但缺 table_markdown：按无表格处理并给出诊断文本。"""
    res = {"result": {"content": [{"text": json.dumps(
        {"code": 0, "results": [{"api_name": "X"}]})}]}}
    tables, diag = mcp_client._tables_from_res(res)
    assert tables == []
    assert "api_name" in diag


# ── call_api_tool 重试 ─────────────────────────────────────────
@pytest.fixture(autouse=True)
def _fake_api_url():
    with mock.patch.object(mcp_client.config, "MCP_API_URL", "http://fake/api"):
        yield


def test_retry_once_then_hit():
    """首次无表格、重试命中：返回表格且只调两次。"""
    with mock.patch.object(mcp_client, "_post",
                           side_effect=[_res_empty(), _res_table()]) as p:
        tables = mcp_client.call_api_tool("StockMultipleFactorFilter", {"query": "q"})
    assert p.call_count == 2
    assert len(tables) == 1


def test_retry_exhausted_raises():
    """两次均无表格：抛 MCPError 且诊断文本带服务端 message。"""
    with mock.patch.object(mcp_client, "_post",
                           side_effect=[_res_empty(), _res_empty()]) as p:
        with pytest.raises(mcp_client.MCPError) as ctx:
            mcp_client.call_api_tool("StockMultipleFactorFilter", {"query": "q"})
    assert p.call_count == 2
    assert "无表格结果" in str(ctx.value)
    assert "为您找到0条数据" in str(ctx.value)


def test_business_error_no_retry():
    """code!=0 属确定性失败：不重试直接抛。"""
    with mock.patch.object(mcp_client, "_post", side_effect=[_res_biz_error()]) as p:
        with pytest.raises(mcp_client.MCPError, match="业务错误"):
            mcp_client.call_api_tool("StockMultipleFactorFilter", {"query": "q"})
    assert p.call_count == 1


def test_markdown_parse_failure_no_retry():
    """markdown 表格式异常属确定性失败：直接抛出，不消耗重试。"""
    bad = _res_table()
    bad["result"]["content"][0]["text"] = json.dumps(
        {"code": 0, "results": [{"table_markdown": "not a table"}]})
    with mock.patch.object(mcp_client, "_post", side_effect=[bad, bad]) as p:
        with pytest.raises(mcp_client.MCPError, match="markdown 表格式异常"):
            mcp_client.call_api_tool("StockMultipleFactorFilter", {"query": "q"})
    assert p.call_count == 1


# ── 行情缓存：当日 end 只写不读 ────────────────────────────────
_FAKE_ROWS: list[dict] = []      # fake_fetch 桩的出网返回行，非空时生效


@pytest.fixture
def fake_fetch(test_db):
    """把取数换成桩并记录调用；恢复 data_service 状态。

    _FAKE_ROWS 非空时用它作为出网返回的行情行（用于精确控制缓存里落什么），
    否则退回「首尾两行」的默认桩。
    """
    calls = []

    def fake(name, code, start, end, adjust):
        calls.append((code, start, end))
        return pd.DataFrame(_FAKE_ROWS or [{"date": start, "close": 99.0},
                                           {"date": end, "close": 101.0}])

    orig_fetch, orig_mcp = data_service._fetch_daily, data_service.mcp_client
    data_service._fetch_daily = fake
    data_service.mcp_client = SimpleNamespace(
        normalize_bars=lambda df, expect_code="": df, api_available=lambda: False,
        is_index_code=mcp_client.is_index_code, INDEX_NAMES=mcp_client.INDEX_NAMES,
        is_etf_code=mcp_client.is_etf_code, ETF_NAMES=mcp_client.ETF_NAMES)
    data_service._init_cache()
    _FAKE_ROWS.clear()
    yield calls
    _FAKE_ROWS.clear()
    data_service._fetch_daily = orig_fetch
    data_service.mcp_client = orig_mcp


def _seed_cache(key, rows):
    with store.conn() as c:
        c.execute("REPLACE INTO bars_cache (cache_key, csv_text, fetched_at) VALUES (%s,%s,%s)",
                  (key, pd.DataFrame(rows).to_csv(index=False), time.time()))


def test_live_end_ignores_cache_and_skips_write(fake_fetch):
    today = data_service._today_bj()
    start = (_dt.strptime(today, "%Y%m%d") - timedelta(days=30)).strftime("%Y%m%d")
    key = data_service._key("000300.SH", start, today, "不复权")
    _seed_cache(key, [{"date": start, "close": 50.0}])   # 上午取的「截至昨日」缓存
    df = data_service.get_bars("000300.SH", start, today, adjust="不复权")
    assert fake_fetch == [("000300.SH", start, today)]   # 命中缓存仍出网
    assert today in set(df["date"])                      # 拿到当日最终 bar
    with store.conn() as c:
        csv_text = c.execute("SELECT csv_text FROM bars_cache WHERE cache_key=%s",
                             (key,)).fetchone()["csv_text"]
    assert today not in csv_text                         # 当日数据不落缓存


def test_historical_end_uses_cache(fake_fetch):
    key = data_service._key("600000.SH", "20250101", "20250131", "不复权")
    _seed_cache(key, [{"date": "20250110", "close": 8.0}])
    df = data_service.get_bars("600000.SH", "20250101", "20250131", adjust="不复权")
    assert fake_fetch == []                              # 历史区间照常命中
    assert list(df["date"]) == ["20250110"]


def test_short_window_cache_hit_trims_expanded_days(fake_fetch):
    """短区间（<14 天）缓存帧跨 [req_start, end]，精确 key 命中必须裁回请求区间。

    未裁剪时会多出扩窗带进来的交易日；基准同时充当交易日历（runner 用
    sorted(bench) 作 dates），回测区间会整体前移，冷/热两次跑同一 payload
    得到不同的 n_days 与年化——不可复现。
    """
    start, end = "20250110", "20250120"                  # 10 天 → 触发向前扩窗
    req_start = (_dt.strptime(start, "%Y%m%d") - timedelta(days=14)).strftime("%Y%m%d")
    assert req_start < start
    key = data_service._key("600000.SH", req_start, end, "不复权")
    _seed_cache(key, [{"date": req_start, "close": 7.0},   # 扩窗带进来的区间外交易日
                      {"date": "20250108", "close": 7.5},
                      {"date": "20250110", "close": 8.0},
                      {"date": "20250120", "close": 8.5}])
    df = data_service.get_bars("600000.SH", start, end, adjust="不复权")
    assert fake_fetch == []                              # 命中缓存不出网
    assert list(df["date"]) == ["20250110", "20250120"]  # 区间外的两天必须被裁掉


def test_short_window_cold_and_warm_return_same_range(fake_fetch):
    """同一短区间请求，冷路径（出网）与热路径（命中缓存）必须返回同样的日期集合。"""
    start, end = "20250110", "20250120"
    req_start = (_dt.strptime(start, "%Y%m%d") - timedelta(days=14)).strftime("%Y%m%d")
    rows = [{"date": d, "close": 8.0} for d in
            (req_start, "20250108", "20250110", "20250115", "20250120")]
    _FAKE_ROWS.extend(rows)
    cold = data_service.get_bars("600000.SH", start, end, adjust="不复权")
    assert fake_fetch, "首次应出网"
    warm = data_service.get_bars("600000.SH", start, end, adjust="不复权")
    assert len(fake_fetch) == 1, "第二次应命中缓存不再出网"
    assert list(warm["date"]) == list(cold["date"]) == ["20250110", "20250115", "20250120"]


# ── 指数解析：指数名/指数裸代码不再被股票号段误判成深市股票 ──────
def test_lookup_index_aliases():
    assert mcp_client._lookup_index("沪深300") == "000300.SH"
    assert mcp_client._lookup_index("中证500") == "000905.SH"
    assert mcp_client._lookup_index("沪深300指数") == "000300.SH"
    assert mcp_client._lookup_index("上证指数") == "000001.SH"
    assert mcp_client._lookup_index("创业板指") == "399006.SZ"
    assert mcp_client._lookup_index("贵州茅台") == ""


def test_is_index_code_suffix_aware():
    assert mcp_client.is_index_code("000300.SH")
    assert mcp_client.is_index_code("000905.SH")
    assert mcp_client.is_index_code("399006.SZ")
    assert mcp_client.is_index_code("000300.SZ")        # 历史误码兼容
    assert not mcp_client.is_index_code("000016.SZ")    # 000016.SZ 深康佳A 是股票
    assert not mcp_client.is_index_code("600519.SH")


def test_scan_code_index_hint():
    assert mcp_client._scan_security_code("沪深300 000300", index_hint=True) == "000300.SH"
    assert mcp_client._scan_security_code("000300", index_hint=False) == "000300.SZ"  # 股票号段口径不变


def test_scan_code_bare_fund_numeric():
    """基金表代码常为裸 6 位：按基金号段推后缀，不再推不出来。"""
    assert mcp_client._scan_security_code("510300 沪深300ETF华泰柏瑞") == "510300.SH"
    assert mcp_client._scan_security_code("159915 创业板ETF") == "159915.SZ"
    assert mcp_client._scan_security_code("512100") == "512100.SH"


def test_index_etf_chinext_alias():
    assert mcp_client.index_etf("创业板")["code"] == "159915.SZ"


def test_resolve_security_index_hits_alias_table_without_network(monkeypatch):
    monkeypatch.setattr(mcp_client, "call_api_tool",
                        lambda *a, **k: pytest.fail("常用指数应走本地别名表，不应出网"))
    r = mcp_client.resolve_security("中证500")
    assert (r["code"], r["kind"]) == ("000905.SH", "指数")


def test_resolve_security_index_table_bare_code(monkeypatch):
    """指数名称优先走 IndexLiveQuote；返回表裸代码按指数号段推后缀（000985→.SH）。"""
    md = "|指数代码|指数名称|\n|---|---|\n|000985|中证全指|"
    seen = {}

    def fake_call(tool, args):
        seen["tool"] = tool
        return [mcp_client._markdown_to_df(md)]

    monkeypatch.setattr(mcp_client, "call_api_tool", fake_call)
    r = mcp_client.resolve_security("中证全指")
    assert (r["code"], r["kind"]) == ("000985.SH", "指数")
    assert seen["tool"] == "IndexLiveQuote"


def test_resolve_security_index_name_routes_index_quote(monkeypatch):
    """实测回归：中证白酒曾被 CompanyBasicInfo 错配成 000596.SZ 古井贡酒。"""
    md = "|指数名称|聚源代码|最新(点)|\n|---|---|---|\n|中证白酒|399997.SZ|6650.27|"
    seen = {}

    def fake_call(tool, args):
        seen["tool"] = tool
        return [mcp_client._markdown_to_df(md)]

    monkeypatch.setattr(mcp_client, "call_api_tool", fake_call)
    r = mcp_client.resolve_security("中证白酒")
    assert (r["code"], r["kind"]) == ("399997.SZ", "指数")
    assert seen["tool"] == "IndexLiveQuote"


def test_resolve_security_fund_name_routes_fund_quote(monkeypatch):
    """ETF 名称走 FundShareLiveQuote：过滤「暂无数据」占位行，取成交额最大候选。

    实测返回顺序与流动性无关（证券ETF 首行是 672 万的嘉实，12 亿的国泰排第 4），
    且候选可能超过 8 行——最大候选放在第 10 行，同时守住全表扫描。
    """
    rows = ["|暂无数据|暂无数据|暂无数据|"]
    for i in range(8):
        rows.append(f"|证券ETF小{i}|56{i:04d}|{100 + i}万元|")
    rows.append("|证券ETF国泰|512880|12.27亿元|")
    md = ("|基金简称|基金代码|成交额|\n|---|---|---|\n" + "\n".join(rows))
    seen = {}

    def fake_call(tool, args):
        seen["tool"] = tool
        return [mcp_client._markdown_to_df(md)]

    monkeypatch.setattr(mcp_client, "call_api_tool", fake_call)
    r = mcp_client.resolve_security("证券ETF")
    assert (r["code"], r["kind"]) == ("512880.SH", "ETF")
    assert seen["tool"] == "FundShareLiveQuote"


def test_resolve_security_fund_no_amount_col_takes_first_valid(monkeypatch):
    """无成交额列时退回首个有效候选，不因缺列解析失败。"""
    md = ("|基金简称|基金代码|最新价(元)|\n|---|---|---|\n"
          "|暂无数据|暂无数据|暂无数据|\n"
          "|黄金ETF华安|518880|8.289|\n"
          "|黄金ETF华夏|518850|8.38|")
    monkeypatch.setattr(mcp_client, "call_api_tool",
                        lambda tool, args: [mcp_client._markdown_to_df(md)])
    r = mcp_client.resolve_security("黄金ETF")
    assert (r["code"], r["kind"]) == ("518880.SH", "ETF")


def test_resolve_security_fund_bare_code_not_index_suffix(monkeypatch):
    """名称同时含「指」与 ETF 时，基金裸代码仍按基金号段推后缀（159915→.SZ 而非 .SH）。"""
    md = "|基金简称|基金代码|\n|---|---|\n|创业板ETF易方达|159915|"
    monkeypatch.setattr(mcp_client, "call_api_tool",
                        lambda tool, args: [mcp_client._markdown_to_df(md)])
    r = mcp_client.resolve_security("创业板指数基金")
    assert (r["code"], r["kind"]) == ("159915.SZ", "ETF")


def test_resolve_security_rejects_stock_code_for_index_family(monkeypatch):
    """护栏：指数族名称在股票链被模糊匹配成股票代码时拒绝，宁可解析失败不出错码。"""
    md = "|证券代码|证券简称|\n|---|---|\n|000596.SZ|古井贡酒|"

    def fake_call(tool, args):
        if tool == "CompanyBasicInfo":
            return [mcp_client._markdown_to_df(md)]
        raise mcp_client.MCPError("无表格结果")

    monkeypatch.setattr(mcp_client, "call_api_tool", fake_call)
    with pytest.raises(mcp_client.MCPError, match="未能解析"):
        mcp_client.resolve_security("中证白酒")


def test_resolve_security_rejects_stock_code_for_fund(monkeypatch):
    """护栏：基金语境解析出股票代码（实测曾把黄金ETF配成 600489 中金黄金）必须拒绝。"""
    md = "|聚源代码|股票名称|\n|---|---|\n|600489.SH|中金黄金|"
    monkeypatch.setattr(mcp_client, "call_api_tool",
                        lambda tool, args: [mcp_client._markdown_to_df(md)])
    with pytest.raises(mcp_client.MCPError, match="未能解析"):
        mcp_client.resolve_security("黄金ETF")


def test_resolve_security_stock_with_zhi_char_not_blocked(monkeypatch):
    """指南针（300803.SZ）含「指」但是股票：IndexLiveQuote 失败后股票链照常解析。"""
    md = "|聚源代码|股票名称|\n|---|---|\n|300803.SZ|指南针|"

    def fake_call(tool, args):
        if tool == "AShareLiveQuote":
            return [mcp_client._markdown_to_df(md)]
        raise mcp_client.MCPError("无表格结果")

    monkeypatch.setattr(mcp_client, "call_api_tool", fake_call)
    r = mcp_client.resolve_security("指南针")
    assert (r["code"], r["kind"]) == ("300803.SZ", "股票")


def test_resolve_security_named_api_failure_raises(monkeypatch):
    """具名接口两级都失败：直接抛错，不再回退综合问数。"""
    def fail_call(*a, **k):
        raise mcp_client.MCPError("无表格结果")

    monkeypatch.setattr(mcp_client, "call_api_tool", fail_call)
    monkeypatch.setattr(mcp_client, "fin_query",
                        lambda q: pytest.fail("生产路径不应再调用综合问数"))
    with pytest.raises(mcp_client.MCPError, match="未能解析"):
        mcp_client.resolve_security("不存在的标的")


def test_describe_index_vs_stock():
    assert data_service._describe("000300.SH") == "指数"
    assert data_service._describe("000905.SH") == "指数"
    assert data_service._describe("399006.SZ") == "指数"
    assert data_service._describe("000300.SZ") == "指数"    # 历史误码兼容
    assert data_service._describe("510300.SH") == "场内基金"
    assert data_service._describe("159915.SZ") == "场内基金"
    assert data_service._describe("600519.SH") == "沪市A股"
    assert data_service._describe("000016.SZ") == "深市A股"  # 不被 000 前缀误伤


def test_index_constituents_topk_slice(monkeypatch):
    """指数轮动应取成分股构建候选池：topk 截取前 N 只，指数代码本身不进池。"""
    md = ("|股票聚源代码|股票名称|\n|---|---|\n|600519.SH|贵州茅台|\n"
          "|000858.SZ|五粮液|\n|601318.SH|中国平安|")
    monkeypatch.setattr(mcp_client, "call_api_tool",
                        lambda name, args: [mcp_client._markdown_to_df(md)])
    full = data_service.index_constituents("沪深300")
    assert full["n"] == 3 and full["codes"][0] == "600519.SH"
    top2 = data_service.index_constituents("沪深300", topk=2)
    assert top2["codes"] == ["600519.SH", "000858.SZ"] and top2["n"] == 2


# ── 指数ETF：未明确要成分股时，指数转 ETF 作为可交易标的 ─────────
def test_is_etf_code():
    assert mcp_client.is_etf_code("510300.SH")
    assert mcp_client.is_etf_code("510500.SH")
    assert mcp_client.is_etf_code("159915.SZ")
    assert not mcp_client.is_etf_code("600519.SH")
    assert not mcp_client.is_etf_code("000300.SH")
    assert not mcp_client.is_etf_code("000001.SZ")    # 平安银行


def test_index_etf_local_map_without_network(monkeypatch):
    monkeypatch.setattr(mcp_client, "resolve_security",
                        lambda n: pytest.fail("常用指数 ETF 应本地命中，不应出网"))
    r = mcp_client.index_etf("中证500")
    assert (r["code"], r["name"]) == ("510500.SH", "中证500ETF")
    assert mcp_client.index_etf("沪深300指数")["code"] == "510300.SH"   # 「指数」后缀归一


def test_index_etf_fallback_to_resolve(monkeypatch):
    monkeypatch.setattr(mcp_client, "resolve_security",
                        lambda n: {"name": n, "code": "515800.SH",
                                   "candidates": [], "kind": "ETF"})
    r = mcp_client.index_etf("中证800")                # 本地表未收录 → 回退解析
    assert r["code"] == "515800.SH"


def test_resolve_security_etf_name_local(monkeypatch):
    monkeypatch.setattr(mcp_client, "call_api_tool",
                        lambda *a, **k: pytest.fail("ETF 别名应本地命中，不应出网"))
    r = mcp_client.resolve_security("沪深300ETF")
    assert (r["code"], r["kind"]) == ("510300.SH", "ETF")


# ── 场内基金行情：ETF 走 FundIntradayDailyQuote，基金列名可标准化 ──
_FUND_MD = ("|基金代码|基金简称|交易日|收盘价(元)|前收盘(元)|今开盘(元)|最高价(元)|最低价(元)|"
            "成交量(亿股)|涨跌幅(%)|是否停牌|\n|---|---|---|---|---|---|---|---|---|---|---|\n"
            "|510300|沪深300ETF|2026-10-26|4.179|4.178|4.155|4.187|4.13|21.198|0.024|未停牌|\n"
            "|510300|沪深300ETF|2026-10-27|4.123|4.179|4.186|4.192|4.123|14.04|-1.34|停牌|\n"
            "|510300|沪深300ETF|2026-10-28|4.2|4.123|4.13|4.21|4.12|15.0|1.86|未停牌|")


def test_fetch_daily_routes_etf_to_fund_quote(monkeypatch):
    """ETF 不能走 StockDailyQuote（业务报错→回退再失败即线上 510300.SH:MCPError），
    必须路由到场内基金日行情接口。"""
    seen = {}

    def fake_call(tool, args):
        seen["tool"] = tool
        return [mcp_client._markdown_to_df(_FUND_MD)]

    monkeypatch.setattr(mcp_client, "call_api_tool", fake_call)
    monkeypatch.setattr(mcp_client, "api_available", lambda: True)
    data_service._fetch_daily("场内基金", "510300.SH", "20261026", "20261028", "不复权")
    assert seen["tool"] == "FundIntradayDailyQuote"


def test_fetch_daily_requires_named_api(monkeypatch):
    """未配置细化接口端点：直接抛错，不再退回综合问数。"""
    monkeypatch.setattr(mcp_client, "api_available", lambda: False)
    monkeypatch.setattr(mcp_client, "fin_query",
                        lambda q: pytest.fail("生产路径不应再调用综合问数"))
    with pytest.raises(mcp_client.MCPError, match="mcp_api_url"):
        data_service._fetch_daily("沪市A股", "600519.SH", "20261026", "20261028", "前复权")


def test_fetch_daily_named_failure_raises_without_fallback(monkeypatch):
    """具名接口失败直接抛 MCPError（runner 记为取数异常并披露），不回退综合问数。"""
    def fail_call(tool, args):
        raise mcp_client.MCPError("无表格结果: 为您找到0条数据")

    monkeypatch.setattr(mcp_client, "api_available", lambda: True)
    monkeypatch.setattr(mcp_client, "call_api_tool", fail_call)
    monkeypatch.setattr(mcp_client, "fin_query",
                        lambda q: pytest.fail("生产路径不应再调用综合问数"))
    with pytest.raises(mcp_client.MCPError, match="无表格结果"):
        data_service._fetch_daily("沪市A股", "600519.SH", "20261026", "20261028", "前复权")


def test_normalize_bars_fund_columns():
    df = mcp_client.normalize_bars(mcp_client._markdown_to_df(_FUND_MD))
    assert list(df["date"]) == ["20261026", "20261027", "20261028"]
    assert df.iloc[1]["close"] == 4.123 and df.iloc[1]["pre_close"] == 4.179
    assert df.iloc[1]["name"] == "沪深300ETF"          # 基金简称 → name
    assert df.iloc[2]["suspended"] == "未停牌"          # 保留原值，引擎按语义判定停牌


# ── 实时/分时行情：ETF 持仓走场内基金接口（股票接口不含基金） ────
_FUND_LIVE_MD = ("|基金简称|基金代码|交易时间|最新价(元)|昨收(元)|涨跌幅(%)|成交额|\n"
                 "|---|---|---|---|---|---|---|\n"
                 "|中证500ETF南方|510500|2026-11-04 15:00|6.661|6.38|4.4|98.97亿元|")
_STOCK_LIVE_MD = ("|聚源代码|股票名称|交易时间|最新价(元)|昨收(元)|涨跌幅(%)|成交额|\n"
                  "|---|---|---|---|---|---|---|\n"
                  "|600519.SH|贵州茅台|2026-11-04 15:00|1500.0|1490.0|0.67|30.2亿元|")
_FUND_TICK_MD = ("|基金简称|基金代码|交易时间|最新价(元)|涨跌幅(%)|均价|成交额|\n"
                 "|---|---|---|---|---|---|---|\n"
                 "|沪深300ETF华泰柏瑞|510300|2026-11-03 14:59|4.085|0.0|4.084|189.647亿元|\n"
                 "|沪深300ETF华泰柏瑞|510300|2026-11-03 15:00|4.092|0.2|4.084|190.075亿元|")


def _fake_quote_tool(monkeypatch, table_map):
    def fake_call(tool, args):
        md = next(v for k, v in table_map.items() if args["query"].startswith(k))
        return [mcp_client._markdown_to_df(md)]
    monkeypatch.setattr(mcp_client, "call_api_tool", fake_call)


def test_live_quotes_cover_fund_and_stock(monkeypatch):
    from app import realtime
    realtime._cache.clear()
    _fake_quote_tool(monkeypatch, {
        "600519.SH": _STOCK_LIVE_MD, "510500.SH": _FUND_LIVE_MD})
    out = realtime.get_live_quotes(["600519.SH", "510500.SH"])
    assert out["600519.SH"]["name"] == "贵州茅台"
    fund = out["510500.SH"]                       # 裸码 510500 映射回聚源代码
    assert (fund["name"], fund["price"], fund["pre_close"]) == ("中证500ETF南方", 6.661, 6.38)


def test_ticks_cover_fund(monkeypatch):
    from app import realtime
    realtime._cache.clear()
    _fake_quote_tool(monkeypatch, {"510300.SH": _FUND_TICK_MD})
    out = realtime.get_ticks(["510300.SH"], "2026-11-03")
    rows = out["510300.SH"]
    assert [r["t"] for r in rows] == ["14:59", "15:00"]   # 升序
    assert rows[-1]["price"] == 4.092


def test_stock_names_fund_via_fund_quote(test_db, monkeypatch):
    """非本地表的 ETF 简称：股票实时行情查不到 → 基金实时行情兜底。"""
    data_service._init_cache()                    # 测试库重建缓存表
    md = ("|基金简称|基金代码|最新价(元)|\n|---|---|---|\n"
          "|中证800ETF|515800|1.23|")
    calls = []

    def fake_call(tool, args):
        calls.append(tool)
        if tool == "AShareLiveQuote":            # 股票接口：空表（查不到基金）
            return [mcp_client._markdown_to_df("|聚源代码|股票名称|\n|---|---|\n|600519.SH|贵州茅台|")]
        return [mcp_client._markdown_to_df(md)]
    monkeypatch.setattr(mcp_client, "call_api_tool", fake_call)
    out = data_service.get_stock_names(["600519.SH", "515800.SH"])
    assert out["515800.SH"] == "中证800ETF"      # 裸码 515800 映射回聚源代码
    assert out["600519.SH"] == "贵州茅台"
    assert "FundShareLiveQuote" in calls
