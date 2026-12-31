"""数据服务：MCP 取数 + 本地 SQLite 缓存（命中即不出网）。

缓存策略（MVP 简化版）：以 (code|adjust|start|end) 为 key 精确命中；
复权数据带 TTL（见 _CACHE_TTL_DAYS，除权后序列会整体重算，过期必须重取）。
区间合并可作为后续优化。回测股票池请限制在几十只以内。
"""
import datetime
import json
import re
import threading
import time

import pandas as pd

from . import config, logger, mcp_client, store

log = logger.get("vibequant.data")

_CODE_RE = re.compile(r"\d{6}\.(?:SH|SZ|BJ)", re.I)

_init_lock = threading.Lock()


def _init_cache():
    with _init_lock:
        store.ensure_database()      # 首次部署时 import 即建库，避免启动顺序依赖
        with store.conn() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS bars_cache (
                            cache_key VARCHAR(128) NOT NULL,
                            csv_text TEXT, fetched_at DOUBLE, PRIMARY KEY (cache_key)
                        )""")
            c.execute("""CREATE TABLE IF NOT EXISTS data_cache (
                            kind VARCHAR(32) NOT NULL,
                            `key` VARCHAR(255) NOT NULL,
                            json_text TEXT, fetched_at DOUBLE, PRIMARY KEY (kind, `key`)
                        )""")


_init_cache()


_CACHE_VER = "v2"    # v2：行情表新增「证券简称」列（股票名称展示 / ST 涨跌停判定），旧缓存直接失效


def _key(code, start, end, adjust):
    return f"{_CACHE_VER}|{code}|{adjust}|{start}|{end}"


# 缓存时效（天）：前复权/后复权序列在除权除息后会整体重算，必须短 TTL，
# 否则重跑历史区间会用到过期复权价（回测结果失真）；不复权历史日线不变，放宽。
_CACHE_TTL_DAYS = {"前复权": 7, "后复权": 7, "不复权": 30}

_BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))   # Asia/Shanghai


def _today_bj() -> str:
    """北京时间今天（YYYYMMDD）。行情发布/收盘判定统一用北京时钟，不受部署时区影响。"""
    return datetime.datetime.now(_BJ_TZ).strftime("%Y%m%d")


def _fresh(fetched_at, adjust: str) -> bool:
    days = _CACHE_TTL_DAYS.get(adjust, 7)
    return (time.time() - (fetched_at or 0)) < days * 86400


def get_bars(code: str, start: str, end: str, adjust: str = "前复权") -> pd.DataFrame:
    """按聚源代码取日线，返回标准列 DataFrame。start/end: YYYYMMDD。

    缓存优化：
    - 短区间（<14 天）自动向前扩展请求窗口——避免聚源对超短区间返回实时快照表；
    - 同尾命中：已缓存「同 code/adjust/end、起始更早」的区间时直接复用并过滤，
      影子盘等逐日增长场景不会因 end 变化而反复出网。
    """
    start, end = str(start), str(end)
    if mcp_client.is_etf_code(code):
        adjust = "不复权"      # 场内基金无复权口径：按不复权缓存（TTL 更长）
    req_start = start
    try:
        if (datetime.datetime.strptime(end, "%Y%m%d") - datetime.datetime.strptime(start, "%Y%m%d")).days < 14:
            req_start = (datetime.datetime.strptime(start, "%Y%m%d") - datetime.timedelta(days=14)).strftime("%Y%m%d")
    except ValueError:
        pass
    key = _key(code, req_start, end, adjust)
    # end 落在「今天（北京时间）」或未来：当日日线随时发布，且盘中取数可能拿到
    # 实时快照行（close=盘中价）。这类数据一旦写进当天 key 的缓存，同日后续运行
    # （如影子盘晚间补跑）命中缓存后永远看不到最终收盘 bar——净值曲线缺当日点的
    # 根因。因此 end 为当前日期时缓存一律只写不读，强制出网取最新。
    live_end = end >= _today_bj()
    row = None
    best = None
    if not live_end:
        with store.conn() as c:
            hit = c.execute("SELECT csv_text, fetched_at FROM bars_cache WHERE cache_key=%s",
                            (key,)).fetchone()
            if hit and not _fresh(hit["fetched_at"], adjust):   # 复权数据过期：视为未命中，重新出网
                log.info("行情缓存过期（%s %s~%s，TTL %d 天）", code, start, end,
                         _CACHE_TTL_DAYS.get(adjust, 7))
                hit = None
            if not hit:                                         # 同尾扩展命中（起始更早、结束相同）
                wider = c.execute(
                    "SELECT cache_key, csv_text, fetched_at FROM bars_cache "
                    "WHERE cache_key LIKE %s AND cache_key < %s ORDER BY cache_key LIMIT 24",
                    (f"{_CACHE_VER}|{code}|{adjust}|%|{end}", key)).fetchall()
                for w in wider:
                    if not _fresh(w["fetched_at"], adjust):
                        continue
                    ks = w["cache_key"].split("|")
                    if len(ks) == 5 and ks[3] <= req_start:
                        if best is None or ks[3] > best[0]:
                            best = (ks[3], w["csv_text"])
            else:
                row = (hit["csv_text"],)
    if row:
        df = pd.read_csv(__import__("io").StringIO(row[0]), dtype={"date": str})
        # 缓存帧跨 [req_start, end]（短区间向前扩过窗），必须裁回请求区间：
        # 否则会多出扩窗的交易日，而基准同时充当交易日历 → 回测区间整体前移
        df = df[df["date"].between(start, end)]
        if len(df):
            log.debug("行情缓存命中 %s %s~%s（%d 行）", code, start, end, len(df))
            return df
    if best is not None:
        df = pd.read_csv(__import__("io").StringIO(best[1]), dtype={"date": str})
        df = df[df["date"].between(start, end)]
        if len(df):
            log.info("行情复用更早缓存 %s %s~%s（%d 行）", code, start, end, len(df))
            return df
    log.info("行情出网拉取 %s %s~%s（%s）…", code, start, end, adjust)
    name = _describe(code)
    df = mcp_client.normalize_bars(_fetch_daily(name, code, req_start, end, adjust), code)
    if "code" not in df.columns:
        df["code"] = code
    df = df[df["date"].between(req_start, end)]
    # 空结果绝不落缓存：数据源偶发返回区间外的快照行（交易时间/最新价/委比），
    # 过滤到区间后 0 行。一旦写进 bars_cache，TTL 内（前复权 7 天）所有查询都拿空，
    # 标的被 runner 当成「区间内无行情」静默剔除，候选池缩水而用户只看到一条 warning。
    if not len(df):
        log.error("行情取数为空：%s %s~%s（%s）——区间内确无数据，或数据源返回了实时快照表"
                  "而非历史日线；本次不写缓存", code, req_start, end, adjust)
    elif not live_end:
        # live_end 为真时只写不读、且这里直接跳过：当日数据可能只是盘中快照，
        # 落缓存会让同日后续运行（如影子盘晚间补跑）永远看不到最终收盘 bar
        with store.conn() as c:
            c.execute("REPLACE INTO bars_cache (cache_key, csv_text, fetched_at) "
                      "VALUES (%s,%s,%s)",
                      (key, df.to_csv(index=False), time.time()))
        log.info("行情落库缓存 %s %s~%s（%d 行）", code, req_start, end, len(df))
    return df[df["date"].between(start, end)]


def _describe(code: str) -> str:
    """标的口径：指数走 IndexDailyQuote，场内基金走 FundIntradayDailyQuote，
    股票走 StockDailyQuote。

    指数判定（mcp_client.is_index_code）：沪市/中证指数 000xxx.SH（沪深300=000300.SH、
    中证500=000905.SH、上证50=000016.SH…）、深市指数 399xxx.SZ（创业板指=399006.SZ…）；
    兼容历史被误判成深市的指数代码（000300.SZ 等）。注意 000016.SZ 是深康佳A（股票），
    仅靠前缀不带后缀会误伤，故必须带后缀判定。
    """
    if mcp_client.is_index_code(code):
        return "指数"
    if mcp_client.is_etf_code(code):
        return "场内基金"                 # ETF/LOF：沪市 51/56/58、深市 15 开头
    if code.endswith(".SH") and code.startswith("6"):
        return "沪市A股"
    if code.endswith(".SZ") and code.startswith(("0", "3")):
        return "深市A股"
    return "证券"


def get_benchmark(start: str, end: str, code: str = config.BENCHMARK) -> pd.DataFrame:
    """基准指数日线（同时充当交易日历）。支持上证综指/沪深300等。"""
    df = get_bars(code, start, end, adjust="不复权")
    return df


_NAME_COLS = ("证券简称", "证券名称", "股票名称", "股票简称")


def _name_from_row_col(df, code: str) -> str:
    """从含名称列的表中取第一行名称值。"""
    col = next((_first_col(df, p) for p in _NAME_COLS if _first_col(df, p)), "")
    if col and len(df):
        v = str(df.iloc[0][col]).strip()
        if v and v.lower() not in ("nan", "none"):
            return v
    return ""


def _fetch_name_single(code: str) -> tuple[str, str]:
    """单只证券简称兜底（CompanyBasicInfo，约 3s）。失败返回空串不阻断。"""
    try:
        df = _api_tables_to_df(mcp_client.call_api_tool(
            "CompanyBasicInfo", {"query": f"{code} 公司基本资料"}))
        return code, _name_from_row_col(df, code)
    except Exception as e:
        log.warning("CompanyBasicInfo 取简称失败 %s（%s: %s）",
                    code, type(e).__name__, str(e)[:120])
        return code, ""


def get_stock_names(codes: list[str]) -> dict[str, str]:
    """批量取证券简称 {code: name}。缓存命中不出网；
    未命中走 AShareLiveQuote 实时行情**一次批量**（单请求返回聚源代码+股票名称），
    批量缺失的再逐只 CompanyBasicInfo 兜底。"""
    out: dict[str, str] = {}
    miss: list[str] = []
    for c in codes:
        hit = _dcache_get("secname", c)
        if hit:
            out[c] = hit
            continue
        local = mcp_client.INDEX_NAMES.get(c) or mcp_client.ETF_NAMES.get(c)
        if local:    # 常用指数/指数ETF本地直出（股票简称接口查不到指数）
            out[c] = local
            _dcache_set("secname", c, local)
        else:
            miss.append(c)
    if not miss:
        return out
    miss_set = set(miss)
    fetched: dict[str, str] = {}
    try:                                    # 主路径：实时行情单请求批量
        df = _api_tables_to_df(mcp_client.call_api_tool(
            "AShareLiveQuote", {"query": f"{' '.join(miss)} 实时行情 股票名称"}))
        code_col = _first_col(df, "聚源代码") or _first_col(df, "证券代码")
        name_col = next((_first_col(df, p) for p in _NAME_COLS if _first_col(df, p)), "")
        if code_col and name_col:
            for _, r in df.iterrows():
                c = str(r[code_col]).strip().upper()
                v = str(r[name_col]).strip()
                if c in miss_set and v and v.lower() not in ("nan", "none"):
                    fetched[c] = v
    except Exception as e:
        log.warning("AShareLiveQuote 批量取简称失败（%s: %s），逐只兜底",
                    type(e).__name__, str(e)[:120])
    still = [c for c in miss if c not in fetched]
    fund_still = [c for c in still if mcp_client.is_etf_code(c)]
    if fund_still:                          # 场内基金：股票简称接口查不到，基金实时行情一次批量
        body = {c.split(".")[0]: c for c in fund_still}
        try:
            df = _api_tables_to_df(mcp_client.call_api_tool(
                "FundShareLiveQuote", {"query": " ".join(fund_still) + " 实时行情"}))
            code_col = _first_col(df, "基金代码")
            name_col = _first_col(df, "基金简称")
            if code_col and name_col:
                for _, r in df.iterrows():
                    c = body.get(str(r[code_col]).strip())
                    v = str(r[name_col]).strip()
                    if c and v and v.lower() not in ("nan", "none"):
                        fetched[c] = v
        except Exception as e:
            log.warning("FundShareLiveQuote 批量取基金简称失败（%s: %s）",
                        type(e).__name__, str(e)[:120])
    stock_still = [c for c in still if not mcp_client.is_etf_code(c)]
    if stock_still:                         # 兜底：逐只查基本资料
        import concurrent.futures as cf
        w = max(1, min(len(stock_still), config.MCP_MAX_CONCURRENCY))
        with cf.ThreadPoolExecutor(max_workers=w) as ex:
            for c, nm in ex.map(mcp_client.in_ctx(_fetch_name_single), stock_still):
                if nm:
                    fetched[c] = nm
    for c, nm in fetched.items():
        _dcache_set("secname", c, nm)
        out[c] = nm
    log.info("证券简称批量查询：%d 只（缓存命中 %d，本次获取 %d）",
             len(codes), len(codes) - len(miss), len(fetched))
    return out


def _dash(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def _api_tables_to_df(tables) -> pd.DataFrame:
    return pd.concat(tables, ignore_index=True) if len(tables) > 1 else tables[0]


def _fetch_daily(name, code, start, end, adjust) -> pd.DataFrame:
    """取原始日线表（未标准化）：只走具名行情接口（列名稳定、口径精准）。

    不再回退综合问数 FinGeneralQuery——该端点对同一问法约半数返回实时快照表
    （D3 实测），回退只会把失败拖成 4 次重试后更晚的失败。接口失败直接抛
    MCPError，由 runner 记为取数异常并披露。
    """
    if not mcp_client.api_available():
        raise mcp_client.MCPError("未配置细化数据接口端点（config.toml 的 [data].mcp_api_url），无法取行情")
    kind = _describe(code)
    if kind == "指数":
        tool, q = "IndexDailyQuote", f"{code} {_dash(start)}到{_dash(end)} 每日 开盘价 最高价 最低价 收盘价 成交量"
    elif kind == "场内基金":      # 基金无复权口径，按未复权日线取
        tool, q = "FundIntradayDailyQuote", f"{code} {_dash(start)}到{_dash(end)} 每日 前收盘 开盘价 最高价 最低价 收盘价 成交量 涨跌幅 是否停牌"
    else:
        tool, q = "StockDailyQuote", f"{code} {_dash(start)}到{_dash(end)} 每日 前收盘 开盘价 最高价 最低价 收盘价 成交量 涨跌幅 是否停牌 {adjust}"
    return _api_tables_to_df(mcp_client.call_api_tool(tool, {"query": q}))


def _codes_from_df(df: pd.DataFrame, prefer_col: str = "") -> list[str]:
    """从结果表提取聚源代码（优先指定列，否则扫描含 XXXXXX.SH/SZ/BJ 的单元格）。"""
    out: list[str] = []
    cols = [prefer_col] if prefer_col and prefer_col in df.columns else list(df.columns)
    for col in cols:
        for v in df[col].astype(str):
            m = _CODE_RE.search(v)
            if m:
                code = m.group(0).upper()
                if code not in out:
                    out.append(code)
    return out


_BOARD_PREFIX = {
    "main": ("60", "00"),                 # 沪深主板（60/00 开头）
    "gem":  ("300", "301"),               # 创业板
    "star": ("688", "689"),               # 科创板
    "bj":   ("43", "83", "87", "88", "92"),  # 北交所
}


def screen_stocks(query: str, topk: int = 50, board: str = "") -> dict:
    """多因子智能选股（-api StockMultipleFactorFilter）：按自然语言条件筛选，返回代码列表。
    board='main/gem/star/bj' 时对返回代码做客户端板块前缀过滤（弥补 NL 约束不稳定）。"""
    df = _api_tables_to_df(mcp_client.call_api_tool(
        "StockMultipleFactorFilter", {"query": query, "topk": int(topk) * 2}))
    codes = _codes_from_df(df, prefer_col="证券代码")
    prefixes = _BOARD_PREFIX.get(board)
    if prefixes:
        codes = [c for c in codes if c[:2] in prefixes or c[:3] in prefixes]
    codes = codes[: int(topk)]
    log.info("智能选股「%s」board=%s → %d 只", query[:40], board or "不限", len(codes))
    return {"query": query, "board": board, "n": len(codes), "codes": codes}


def index_constituents(index_name: str, topk: int = 0) -> dict:
    """指数成分股（-api IndexConstituentStocks）：返回成分股代码列表。

    topk>0 时只取前 topk 只——指数本身不可交易，指数轮动/按指数配置类
    策略应以成分股为候选池（每个指数取 10~15 只，总池 ≤30）。
    """
    df = _api_tables_to_df(mcp_client.call_api_tool(
        "IndexConstituentStocks", {"query": f"{index_name} 成分股"}))
    codes = _codes_from_df(df, prefer_col="股票聚源代码")
    if not codes:
        codes = _codes_from_df(df)
    if int(topk) > 0:
        codes = codes[: int(topk)]
    log.info("指数成分「%s」→ %d 只%s", index_name, len(codes),
             f"（topk={int(topk)}）" if int(topk) > 0 else "")
    return {"index": index_name, "n": len(codes), "codes": codes}


# ── 策略常用因子数据（估值/财务/行业），带独立 JSON 缓存 ────────────
FIN_LAG_DAYS = 90   # 财务披露滞后：报告期 + 该天数 后方可用于选股（近似防未来函数）

# 估值列前缀 → 标准字段
_VAL_COLS = {
    "总市值": "total_mv", "流通市值": "float_mv", "自由流通市值": "free_float_mv",
    "市盈率PE(TTM)": "pe_ttm", "市净率PB(MRQ)": "pb", "市销率PS(TTM)": "ps_ttm",
    "市现率PCF(TTM)": "pcf_ttm", "股息率": "dividend_yield", "PEG": "peg",
}
# 财务指标名 → 标准字段。全部为百分数口径（9.11 即 9.11%），不是小数。
# 精确表优先，子串表兜底；两张表都受 _match_fin_metric 里的「水平值 / 增长率」
# 一致性校验约束——聚源对「净资产收益率ROE」这种含糊问法返回的是
# 「净资产收益率(摊薄)同比增长率」，旧的裸子串匹配把增长率存进了 roe，
# 策略按 roe>0.15 选高盈利公司时实际在选「ROE 同比增速>0.15%」，且不报错。
_FIN_METRICS_EXACT = {
    "净资产收益率(摊薄)": "roe",
    "净资产收益率(加权)": "roe",
    "净资产收益率": "roe",
    "ROE": "roe",
    "净资产收益率(摊薄)同比增长率": "roe_yoy",
    "净资产收益率(加权)同比增长率": "roe_yoy",
    "营业收入同比增长率": "rev_yoy",
    "营业收入-同比增长率": "rev_yoy",
    "净利润同比增长率": "ni_yoy",
    "净利润-同比增长率": "ni_yoy",
}
# 子串表按「先水平值后增长率」排列；同一关键串可挂两个字段，
# 由 _match_fin_metric 依据指标名是否含「同比/增长」挑走正确的那个
_FIN_METRICS_SUBSTR = [
    ("净资产收益率", "roe"), ("ROE", "roe"),
    ("净资产收益率", "roe_yoy"), ("ROE", "roe_yoy"),
    ("营业收入", "rev_yoy"), ("净利润", "ni_yoy"),
]
_YOY_FIELDS = {"roe_yoy", "rev_yoy", "ni_yoy"}


def _match_fin_metric(name: str) -> str:
    """财务指标名 → 标准字段名；无法确定语义时返回空串（宁缺勿错）。"""
    n = mcp_client._canon(str(name or "")).upper().replace("ROE", "净资产收益率")
    if n in _FIN_METRICS_EXACT:
        return _FIN_METRICS_EXACT[n]
    is_yoy = ("同比" in n) or ("增长" in n)
    for key, std in _FIN_METRICS_SUBSTR:
        if key in n and is_yoy == (std in _YOY_FIELDS):
            return std
    return ""

# 供 runner 判断策略是否引用了相应因子（按需拉取，避免无谓开销）
VAL_FIELDS = ("total_mv", "float_mv", "free_float_mv", "pe_ttm", "pb",
              "ps_ttm", "pcf_ttm", "dividend_yield", "peg")
FIN_FIELDS = ("roe", "roe_yoy", "rev_yoy", "ni_yoy")
# D4 修复前 kind='fin' 的缓存把 ROE 同比增长率存在了 roe 键下，语义已变，整体作废
_FIN_CACHE_KIND = "fin2"


def _dcache_get(kind: str, key: str):
    with store.conn() as c:
        row = c.execute("SELECT json_text FROM data_cache WHERE kind=%s AND `key`=%s",
                        (kind, key)).fetchone()
    return json.loads(row["json_text"]) if row else None


def _dcache_set(kind: str, key: str, obj) -> None:
    with store.conn() as c:
        c.execute("REPLACE INTO data_cache (kind, `key`, json_text, fetched_at) "
                  "VALUES (%s,%s,%s,%s)",
                  (kind, key, json.dumps(obj, ensure_ascii=False), time.time()))


def _first_col(df, prefix) -> str:
    for col in df.columns:
        if mcp_client._canon(col).startswith(prefix):
            return col
    return ""


def get_valuation(code: str, start: str, end: str) -> dict:
    """日频估值/规模因子 {交易日: {total_mv, float_mv, pe_ttm, pb, ps_ttm, pcf_ttm, dividend_yield, peg}}。"""
    key = f"{code}|{start}|{end}"
    hit = _dcache_get("val", key)
    if hit:
        log.debug("估值因子缓存命中 %s %s~%s（%d 天）", code, start, end, len(hit))
        return hit
    out: dict = {}
    try:
        df = _api_tables_to_df(mcp_client.call_api_tool(
            "StockValueAnalysis",
            {"query": f"{code} {_dash(start)}到{_dash(end)} 每日 总市值 流通市值 PE PB PS PCF 股息率 PEG"}))
        date_col = _first_col(df, "交易日")
        mapping = {std: _first_col(df, pref) for pref, std in _VAL_COLS.items()}
        for _, r in df.iterrows():
            d = str(r[date_col]).replace("-", "") if date_col else ""
            if not d or not (start <= d <= end):
                continue
            rec = {}
            for std, col in mapping.items():
                if col:
                    try:
                        rec[std] = float(str(r[col]).replace(",", ""))
                    except (TypeError, ValueError):
                        pass
            if rec:
                out[d] = rec
    except Exception as e:                       # 估值不可用不阻断回测
        log.warning("估值因子获取失败 %s %s~%s（%s: %s），策略侧按缺失处理",
                    code, start, end, type(e).__name__, str(e)[:160])
        out = {}
    if out:                                 # 仅缓存成功结果，失败下次重试
        _dcache_set("val", key, out)
        log.info("估值因子 %s %s~%s → %d 个交易日", code, start, end, len(out))
    return out


def get_financial_history(code: str) -> dict:
    """财务成长/质量因子 {生效日(报告期+滞后): {roe, roe_yoy, rev_yoy, ni_yoy}}，供前向填充。

    数值一律是百分数（9.11 即 9.11%），不是小数；roe 是水平值、roe_yoy 是同比增长率。
    """
    hit = _dcache_get(_FIN_CACHE_KIND, code)
    if hit:
        log.debug("财务因子缓存命中 %s（%d 个生效期）", code, len(hit))
        return hit
    periods: dict = {}
    try:
        df = _api_tables_to_df(mcp_client.call_api_tool(
            "FinancialAnalysis",
            {"query": f"{code} 报告期 净资产收益率(摊薄) 净资产收益率(摊薄)同比增长率 "
                      f"营业收入同比增长率 净利润同比增长率"}))
        name_col = _first_col(df, "财务分析指标名称") or _first_col(df, "指标名称")
        rep_col = _first_col(df, "时间") or _first_col(df, "报告期")   # 报告期末日期在“时间”列
        val_col = _first_col(df, "财务分析指标数额") or _first_col(df, "数额")
        for _, r in df.iterrows():
            metric = str(r[name_col]).replace(" ", "") if name_col else ""
            std = _match_fin_metric(metric)
            if not std:
                log.debug("财务指标未识别，已跳过：%s", metric[:40])
                continue
            rep = str(r[rep_col])[:10].replace("-", "") if rep_col else ""
            if len(rep) != 8:
                continue
            try:
                val = float(str(r[val_col]).replace(",", "")) if val_col else None
            except (TypeError, ValueError):
                val = None
            if val is None:
                continue
            dt = datetime.date(int(rep[:4]), int(rep[4:6]), int(rep[6:])) + datetime.timedelta(days=FIN_LAG_DAYS)
            periods.setdefault(dt.strftime("%Y%m%d"), {})[std] = val
    except Exception as e:
        log.warning("财务因子获取失败 %s（%s: %s），策略侧按缺失处理",
                    code, type(e).__name__, str(e)[:160])
        periods = {}
    if periods:
        _dcache_set(_FIN_CACHE_KIND, code, periods)
        log.info("财务因子 %s → %d 个生效期", code, len(periods))
    return periods


def get_industry(code: str) -> str:
    """标的申万一级行业名称（静态元数据）。"""
    hit = _dcache_get("ind", code)
    if hit:
        log.debug("行业分类缓存命中 %s → %s", code, hit)
        return hit
    name = ""
    try:
        df = _api_tables_to_df(mcp_client.call_api_tool(
            "StockBelongIndustry", {"query": f"{code} 申万行业 一级行业"}))
        lvl_col = _first_col(df, "行业级别")
        nm_col = next((c for c in df.columns if str(c).strip() == "行业名称"), "")
        for _, r in df.iterrows():
            if lvl_col and nm_col and "一级" in str(r[lvl_col]):
                name = str(r[nm_col]); break
        if not name and nm_col and len(df):
            name = str(df.iloc[0][nm_col])
    except Exception as e:
        log.warning("行业分类获取失败 %s（%s: %s），策略侧按缺失处理",
                    code, type(e).__name__, str(e)[:160])
        name = ""
    if name:
        _dcache_set("ind", code, name)
        log.info("行业分类 %s → %s", code, name)
    return name
