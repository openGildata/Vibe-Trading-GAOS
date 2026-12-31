"""盘中实时数据：聚源 MCP 实时行情 + 分时行情（内存级短 TTL 缓存）。

- AShareLiveQuote   实时行情（多股一次批量：最新价/昨收/涨跌幅/交易状态…）
- AShareTickQuote   A股分时（多股一次批量，按分钟）
- AStockIndexTickQuote 指数分时（基准叠加用）

缓存：实时 15s / 分时 50s / 交易日 300s——多客户端轮询不重复出网。
非交易时段聚源返回最近快照，前端展示报价时间即可。
"""
import threading
import time

import pandas as pd

from . import config, logger, mcp_client
from . import shadow as _shadow   # 复用 latest_trade_date（沪深300 日线日历）

log = logger.get("vibequant.realtime")

LIVE_TTL = 15.0     # 实时行情缓存秒
TICK_TTL = 50.0     # 分时缓存秒（分钟级数据，稍滞后无妨）
SESSION_TTL = 300.0  # 最新交易日缓存秒

_cache: dict = {}          # key -> (fetched_at, data)
_mu = threading.Lock()


def _cached(key, ttl: float, fn):
    now = time.time()
    with _mu:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    val = fn()                     # 出网在锁外：慢请求不阻塞其它缓存读
    with _mu:
        _cache[key] = (time.time(), val)
    return val


def session_date() -> str:
    """当前分时交易日 YYYYMMDD（盘中=当日；非交易日=最近交易日）。

    日线日历在盘中看不到当日（收盘后才落行），因此以指数实时快照的
    交易时间为准（快照永远来自最近交易时段）；失败再退回日线日历。
    """
    return _cached("session", SESSION_TTL, _resolve_session)


def _resolve_session() -> str:
    try:
        live = get_index_live(config.BENCHMARK)
        ts = (live or {}).get("time") or ""
        if len(ts) >= 10:
            return ts[:10].replace("-", "")
    except Exception:
        pass
    return _shadow.latest_trade_date()


def _iso(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def _num(v) -> float | None:
    """'1,374.25' / '23.80亿元' / 3.1 → float；无法解析返回 None。"""
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if not s or s.lower() in ("nan", "none", "--", "-"):
        return None
    unit = 1.0
    for suf, u in (("亿元", 1e8), ("万元", 1e4), ("万手", 1e4), ("亿", 1e8), ("万", 1e4)):
        if s.endswith(suf):
            unit, s = u, s[: -len(suf)]
            break
    if s and s[-1] in "手元点股":            # 无量纲单位后缀
        s = s[:-1]
    try:
        return float(s) * unit
    except ValueError:
        return None


def _col(df: pd.DataFrame, prefix: str) -> str:
    """按归一化前缀取列名（列名带单位且全/半角括号不统一）。"""
    for c in df.columns:
        if mcp_client._canon(c).startswith(prefix):
            return c
    return ""


def _tables_df(tables) -> pd.DataFrame:
    return pd.concat(tables, ignore_index=True) if len(tables) > 1 else tables[0]


def _split_funds(codes: list[str]) -> tuple[list[str], list[str]]:
    """按口径分组：股票走 AShare 系列，场内基金走 FundShare 系列。"""
    funds = [c for c in codes if mcp_client.is_etf_code(c)]
    stocks = [c for c in codes if not mcp_client.is_etf_code(c)]
    return stocks, funds


def _body_map(codes: list[str]) -> dict[str, str]:
    """基金表代码列为裸 6 位：{裸码: 聚源代码} 映射回请求代码。"""
    return {c.split(".")[0]: c for c in codes}


def _match_code(raw: str, body_map: dict[str, str] | None = None) -> str:
    m = mcp_client._CODE_RE.search(raw)
    if m:
        return m.group(0).upper()
    return (body_map or {}).get(raw.strip(), "")


def _parse_live(df: pd.DataFrame, code_prefixes: tuple, name_prefixes: tuple,
                body_map: dict[str, str] | None = None) -> dict[str, dict]:
    """实时行情表 → {code: {...}}。场内基金表代码列为基金代码（裸 6 位）。"""
    cc = next((_col(df, p) for p in code_prefixes if _col(df, p)), "")
    nc = next((_col(df, p) for p in name_prefixes if _col(df, p)), "")
    cols = {f: _col(df, p) for f, p in (
        ("time", "交易时间"), ("status", "交易状态"),
        ("price", "最新价"), ("pre_close", "昨收"), ("open", "开盘价"),
        ("high", "最高价"), ("low", "最低价"), ("avg", "均价"),
        ("pct_chg", "涨跌幅"), ("volume", "总成交量"), ("amount", "成交额"))}
    out: dict[str, dict] = {}
    for _, r in df.iterrows():
        code = _match_code(str(r[cc]) if cc else "", body_map)
        if not code:
            continue
        rec = {"name": str(r[nc]).strip() if nc else None}
        for k, c in cols.items():
            if not c:
                rec[k] = None
            elif k in ("time", "status", "amount"):
                rec[k] = str(r[c]).strip()
            else:
                rec[k] = _num(r[c])
        out[code] = rec
    return out


def get_live_quotes(codes: list[str]) -> dict[str, dict]:
    """批量实时行情 {code: {name,time,status,price,pre_close,open,high,low,avg,
    pct_chg,volume(万手),amount}}；任一异常返回 {}（调用方降级到最近运行价）。
    股票走 AShareLiveQuote，场内基金走 FundShareLiveQuote（股票接口不含基金）。"""
    codes = [c for c in dict.fromkeys(codes) if c]
    if not codes:
        return {}
    key = ("live", tuple(sorted(codes)))

    def fetch():
        out: dict[str, dict] = {}
        stocks, funds = _split_funds(codes)
        if stocks:
            df = _tables_df(mcp_client.call_api_tool(
                "AShareLiveQuote", {"query": " ".join(stocks) + " 实时行情"}))
            out.update(_parse_live(df, ("聚源代码", "证券代码"),
                                   ("股票名称", "证券简称"), None))
        if funds:
            df = _tables_df(mcp_client.call_api_tool(
                "FundShareLiveQuote", {"query": " ".join(funds) + " 实时行情"}))
            out.update(_parse_live(df, ("基金代码",), ("基金简称",), _body_map(funds)))
        log.info("实时行情 %d 只（%s）", len(out),
                 (next(iter(out.values())) or {}).get("time") or "")
        return out

    try:
        return _cached(key, LIVE_TTL, fetch)
    except Exception as e:
        log.warning("实时行情获取失败（%s: %s），降级最近运行价",
                    type(e).__name__, str(e)[:150])
        return {}


def _parse_ticks(df: pd.DataFrame, price_prefix: str,
                 code_prefixes: tuple = ("聚源代码",),
                 body_map: dict[str, str] | None = None) -> dict[str, list[dict]]:
    """分时表 → {code: [{t,price,pct,avg,volume,amount}…按时间升序]}。"""
    cc = next((_col(df, p) for p in code_prefixes if _col(df, p)), "")
    cols = {f: _col(df, p) for f, p in (
        ("time", "交易时间"), ("price", price_prefix), ("pct", "涨跌幅"),
        ("avg", "均价"), ("volume", "总成交量"), ("amount", "成交额"))}
    out: dict[str, list[dict]] = {}
    for _, r in df.iterrows():
        code = _match_code(str(r[cc]) if cc else "", body_map)
        if not code:
            continue
        ts = str(r[cols["time"]]) if cols["time"] else ""
        out.setdefault(code, []).append({
            "t": ts[-5:],                       # '2026-10-30 10:10' → '10:10'
            "price": _num(r[cols["price"]]) if cols["price"] else None,
            "pct": _num(r[cols["pct"]]) if cols["pct"] else None,
            "avg": _num(r[cols["avg"]]) if cols["avg"] else None,
            "volume": _num(r[cols["volume"]]) if cols["volume"] else None,
            "amount": str(r[cols["amount"]]).strip() if cols["amount"] else None,
        })
    for rows in out.values():
        rows.sort(key=lambda x: x["t"])
    return out


def get_index_live(code: str) -> dict:
    """指数实时快照 {name,time,status,price,pct_chg,…}；失败返回 {}。"""
    key = ("idxlive", code)

    def fetch():
        df = _tables_df(mcp_client.call_api_tool(
            "IndexLiveQuote", {"query": f"{code} 实时行情"}))
        cols = {f: _col(df, p) for f, p in (
            ("name", "指数名称"), ("time", "交易时间"), ("status", "交易状态"),
            ("price", "最新"), ("pre_close", "昨收"), ("pct_chg", "涨跌幅"),
            ("volume", "总成交量"), ("amount", "成交额"))}
        if not len(df) or not cols["time"]:
            return {}
        r = df.iloc[0]
        out = {}
        for k, c in cols.items():
            if not c:
                out[k] = None
            elif k in ("name", "time", "status", "amount"):
                out[k] = str(r[c]).strip()
            else:
                out[k] = _num(r[c])
        return out

    try:
        return _cached(key, LIVE_TTL, fetch)
    except Exception as e:
        log.warning("指数实时行情获取失败 %s（%s）", code, str(e)[:150])
        return {}


def get_ticks(codes: list[str], date_iso: str) -> dict[str, list[dict]]:
    """多标的当日分时（一次 MCP 调用批量）；失败/无数据返回 {}。
    股票走 AShareTickQuote，场内基金走 FundShareTickQuote。"""
    codes = [c for c in dict.fromkeys(codes) if c]
    if not codes:
        return {}
    key = ("tick", date_iso, tuple(sorted(codes)))

    def fetch():
        out: dict[str, list[dict]] = {}
        stocks, funds = _split_funds(codes)
        if stocks:
            df = _tables_df(mcp_client.call_api_tool(
                "AShareTickQuote", {"query": " ".join(stocks) + f" {date_iso} 分时行情"}))
            out.update(_parse_ticks(df, "最新价"))
        if funds:
            df = _tables_df(mcp_client.call_api_tool(
                "FundShareTickQuote", {"query": " ".join(funds) + f" {date_iso} 分时行情"}))
            out.update(_parse_ticks(df, "最新价", code_prefixes=("基金代码", "聚源代码"),
                                    body_map=_body_map(funds)))
        log.info("分时行情 %d 只 %s（每只约 %d 分钟）",
                 len(out), date_iso, len(next(iter(out.values()), [])))
        return out

    try:
        return _cached(key, TICK_TTL, fetch)
    except Exception as e:
        log.warning("分时行情获取失败 %s（%s: %s）",
                    date_iso, type(e).__name__, str(e)[:150])
        return {}


def get_index_ticks(code: str, date_iso: str) -> list[dict]:
    """指数当日分时 [{t,price,pct,…}…升序]；失败返回 []。"""
    key = ("idxtick", code, date_iso)

    def fetch():
        df = _tables_df(mcp_client.call_api_tool(
            "AStockIndexTickQuote", {"query": f"{code} {date_iso} 分时行情"}))
        rows = _parse_ticks(df, "最新")     # 指数表列为「最新(点)」
        return rows.get(code.upper(), [])

    try:
        return _cached(key, TICK_TTL, fetch)
    except Exception as e:
        log.warning("指数分时获取失败 %s %s（%s）",
                    code, date_iso, str(e)[:150])
        return []


def get_intraday_bundle(codes: list[str], bench: str) -> dict:
    """组合分时数据包（并行取数）：{session, session_iso, stocks, bench, bench_live, quotes}。

    session（分时所属交易日）以指数实时快照为准：盘中=当日，非交易日=最近交易日。
    """
    import concurrent.futures as cf
    d = session_date()
    iso = _iso(d)
    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        f_stocks = ex.submit(mcp_client.in_ctx(get_ticks), codes, iso)      # 池线程不继承 contextvar：绑定用户密钥
        f_bench = ex.submit(mcp_client.in_ctx(get_index_ticks), bench, iso)
        f_live = ex.submit(mcp_client.in_ctx(get_live_quotes), codes)
        f_blive = ex.submit(mcp_client.in_ctx(get_index_live), bench)
        return {"session": d, "session_iso": iso,
                "stocks": f_stocks.result(), "bench": f_bench.result(),
                "quotes": f_live.result(), "bench_live": f_blive.result()}
