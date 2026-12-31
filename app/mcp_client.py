"""聚源 MCP 客户端（同步版，供回测子进程与 Agent 工具共用）。

生产取数一律走细化数据集端点（call_api_tool 具名工具）；fin_query 综合问数
仅供离线互验脚本做跨接口样本发现，不在生产路径上。
协议：Streamable HTTP 上的无状态 JSON-RPC（实测该服务不要求会话）。
返回：content[0].text 为 JSON 字符串 → results[*].table_markdown 为 markdown 表。
"""
import contextvars
import json
import re
import threading
import time
from urllib.parse import quote

import httpx
import pandas as pd

from . import config, logger

log = logger.get("vibequant.mcp")

_id_seq = 0
_id_lock = threading.Lock()
_sem = threading.Semaphore(config.MCP_MAX_CONCURRENCY)
SLOW_SEC = 10.0        # 单次取数超过该秒数即在 INFO 里标慢，便于定位卡点

# 当前执行上下文的用户密钥（contextvar：请求线程 / job 线程 / 回测子进程各自独立）。
# 可选：未配置（空串）时端点 URL 原样使用（若 `[data].mcp_url` 内嵌了 token 则用它）；
# 仓库不内置 token，前端保留配置提示。
_user_token = contextvars.ContextVar("vq_mcp_user_token", default="")


def use_token(token: str) -> None:
    _user_token.set((token or "").strip())


def current_token() -> str:
    return _user_token.get()


def in_ctx(fn):
    """让线程池任务沿用**提交时**上下文里的用户密钥。

    contextvar 不跨线程：ThreadPoolExecutor 的工作线程从空上下文起步，裸提交的任务里
    current_token() 恒为空（回测子进程并行取数因此曾报「尚未配置」）。按值携带而非
    共享 Context 对象——同一个 Context 被多个池线程同时 run() 会抛「already entered」。
    用法：ex.submit(in_ctx(f), args) / ex.map(in_ctx(f), items)。
    """
    tok = current_token()

    def _run(*args, **kwargs):
        prev = current_token()
        use_token(tok)
        try:
            return fn(*args, **kwargs)
        finally:
            use_token(prev)
    return _run


def _apply_token(url: str, token: str) -> str:
    """把端点 URL 里 token= 的值换成用户密钥（无该参数则追加）；空密钥原样返回。"""
    token = (token or "").strip()
    if not token or not url:
        return url
    enc = quote(token, safe="")
    if re.search(r"[?&]token=", url):
        return re.sub(r"([?&]token=)[^&#]*", lambda m: m.group(1) + enc, url)
    return url + ("&" if "?" in url else "?") + "token=" + enc


def _svc(url: str) -> str:
    """端点摘要（不含 token）：…/mcp-servers/<service>?token=… → <service>。"""
    return url.split("?")[0].rstrip("/").rsplit("/", 1)[-1] if url else "未配置"


def _tool_of(payload: dict) -> str:
    return (payload.get("params") or {}).get("name") or payload.get("method") or "?"


def _clip(s: str, n: int) -> str:
    return " ".join(str(s).split())[:n]


def _next_id() -> int:
    global _id_seq
    with _id_lock:
        _id_seq += 1
        return _id_seq


class MCPError(RuntimeError):
    pass


def _post(payload: dict, timeout: float = 90.0, retries: int = 3, url: str = "") -> dict:
    tok = current_token() or config.MCP_TOKEN
    r = None
    last_err = None
    target = _apply_token(url or config.MCP_URL, tok)
    tool = _tool_of(payload)
    t0 = time.time()
    for attempt in range(retries):
        try:
            with _sem:
                r = httpx.post(
                    target,
                    json=payload,
                    headers={"Content-Type": "application/json",
                             "Accept": "application/json, text/event-stream"},
                    timeout=timeout,
                    # 端点是固定外网地址，从不需要环境代理；而 httpx 0.28 解析
                    # NO_PROXY 里的 [::1] 时会把端口切成 ':1]' 直接抛 InvalidURL
                    trust_env=False,
                )
            break
        except (httpx.TimeoutException, httpx.ConnectError) as e:   # 偶发网络超时/连接失败：退避重试
            last_err = e
            r = None
            log.warning("MCP %s @%s 网络异常（第 %d/%d 次）：%s",
                        tool, _svc(target), attempt + 1, retries, type(e).__name__)
            time.sleep(1.5 * (attempt + 1))
    dt = time.time() - t0
    if r is None:
        log.error("MCP %s @%s 连续 %d 次网络失败（%.1fs）：%s",
                  tool, _svc(target), retries, dt, type(last_err).__name__)
        raise MCPError(f"MCP 网络超时（重试 {retries} 次）: {type(last_err).__name__}")
    if r.status_code != 200:
        log.error("MCP %s @%s HTTP %s（%.1fs）：%s",
                  tool, _svc(target), r.status_code, dt, _clip(r.text, 200))
        if tok and r.status_code in (401, 403):     # 只有用户自备密钥被拒才提示去改配置
            raise MCPError(f"你配置的聚源 MCP 密钥被服务端拒绝（HTTP {r.status_code}），"
                           "请在「数据源」里检查并更新")
        raise MCPError(f"MCP HTTP {r.status_code}: {r.text[:200]}")
    if dt >= SLOW_SEC:
        log.info("MCP %s 响应偏慢：%.1fs（%d KB）", tool, dt, len(r.text) // 1024)
    else:
        log.debug("MCP %s → %.1fs（%d KB）", tool, dt, len(r.text) // 1024)
    # 兼容 SSE 包装：取 data: 行
    text = r.text
    if text.startswith("event:") or text.startswith("data:"):
        text = "\n".join(ln[5:] for ln in text.splitlines() if ln.startswith("data:"))
    return json.loads(text)


def fin_query(query: str, timeout: float = 90.0) -> pd.DataFrame:
    """综合问数 FinGeneralQuery：自然语言查询 → DataFrame（markdown 表解析）。

    仅供录数/互验脚本使用（形态不稳定，D3）；生产取数走 call_api_tool。
    """
    t0 = time.time()
    resp = _post({
        "jsonrpc": "2.0", "id": _next_id(), "method": "tools/call",
        "params": {"name": "FinGeneralQuery", "arguments": {"query": query}},
    }, timeout=timeout)
    if resp.get("error"):
        log.error("MCP FinGeneralQuery JSON-RPC 错误：%s", _clip(resp["error"], 200))
        raise MCPError(f"MCP error: {resp['error']}")
    inner = json.loads(resp["result"]["content"][0]["text"])
    if inner.get("code") != 0:
        log.error("MCP FinGeneralQuery 业务错误 code=%s：%s", inner.get("code"),
                  _clip(json.dumps(inner, ensure_ascii=False), 300))
        raise MCPError(f"业务错误: {json.dumps(inner, ensure_ascii=False)[:300]}")
    for item in inner.get("results", []):
        md = item.get("table_markdown")
        if md:
            df = _markdown_to_df(md)
            log.info("MCP 问数「%s」→ %d 行（%.1fs）", _clip(query, 60), len(df),
                     time.time() - t0)
            return df
    log.warning("MCP 问数「%s」无表格结果（%.1fs）", _clip(query, 60), time.time() - t0)
    raise MCPError(f"无表格结果: {json.dumps(inner, ensure_ascii=False)[:300]}")


def _md_cells(line: str) -> list:
    """markdown 行 → 单元格列表。

    不能用 strip('|').split('|')：那会把尾部空单元格一起吃掉
    （`|a|b||` 本意 3 列含 1 个空值，strip 后只剩 2 列），正是列数对不上表头的成因。
    """
    parts = line.strip().split("|")
    if parts and not parts[0].strip():
        parts = parts[1:]
    if parts and not parts[-1].strip():
        parts = parts[:-1]
    return [p.strip() for p in parts]


def _markdown_to_df(md: str) -> pd.DataFrame:
    lines = [ln for ln in md.strip().splitlines() if ln.strip().startswith("|")]
    if len(lines) < 3:
        log.error("MCP 返回 markdown 表格式异常（仅 %d 行表格文本）", len(lines))
        raise MCPError("markdown 表格式异常")
    header = _md_cells(lines[0])
    n = len(header)
    rows, ragged = [], 0
    for ln in lines[2:]:
        cells = _md_cells(ln)
        if len(cells) != n:
            ragged += 1
            # 聚源偶发少列/多列（缺失指标、备注串列）：以表头为准对齐，缺的留空由下游按缺失处理
            cells = (cells + [""] * n)[:n]
        rows.append(cells)
    if ragged:
        log.warning("markdown 表 %d/%d 行列数与表头（%d 列）不符，已按表头对齐补空",
                    ragged, len(rows), n)
    return pd.DataFrame(rows, columns=header)


# ── 行情标准化（列名带单位且全/半角括号不统一，做归一化前缀匹配） ──
# 股票表: 收盘价（元）全角括号；指数表: 收盘价(点) 半角括号；场内基金表:
# 基金简称/基金代码，综合问数兜底快照表用 交易时间/最新价 —— 均归一后再匹配
_PREFIX_MAP = {
    "date":       ("交易日", "交易日期", "交易时间", "日期"),
    "open":       ("今开盘", "开盘价", "开盘指数"),
    "high":       ("最高价", "最高指数"),
    "low":        ("最低价", "最低指数"),
    "close":      ("收盘价", "收盘指数", "收盘点位", "最新价"),
    "pre_close":  ("前收盘", "昨收盘", "昨收"),
    "volume":     ("成交量", "成交总量"),
    "pct_chg":    ("涨跌幅",),
    "suspended":  ("是否停牌",),
    "code":       ("聚源代码", "证券代码", "指数代码", "基金代码"),
    "name":       ("证券简称", "股票简称", "证券名称", "股票名称", "基金简称"),
}


def _canon(col: str) -> str:
    return col.replace("（", "(").replace("）", ")").replace(" ", "").strip()


def normalize_bars(df: pd.DataFrame, expect_code: str = "") -> pd.DataFrame:
    """把聚源返回表映射为标准列：date/open/high/low/close/pre_close/volume/pct_chg/suspended。

    expect_code：期望的聚源代码。综合问数取指数时会把沪深两市的两个代码
    （000300.SH 与 399300.SZ）一起返回，65 个交易日给出 130 行；按期望代码过滤
    再按 date 去重，否则重复行会写进 bars_cache，且任何按 len(df)/iloc[i] 位置
    取数的下游代码会直接错位。
    """
    colmap = {}
    canon_cols = {c: _canon(c) for c in df.columns}
    for std, prefixes in _PREFIX_MAP.items():
        for col, cc in canon_cols.items():
            if col in colmap.values():
                continue
            if any(cc == p or cc.startswith(p) for p in prefixes):
                colmap[col] = std
                break
    out = df.rename(columns=colmap)
    missing = {"date", "close"} - set(out.columns)
    if missing:
        log.error("行情表标准化失败：缺少关键列 %s，实际列 %s",
                  sorted(missing), _clip(list(df.columns), 300))
        raise MCPError(f"行情表缺少关键列 {missing}，实际列: {list(df.columns)}")
    for c in ("open", "high", "low", "close", "pre_close", "volume", "pct_chg"):
        if c in out.columns:
            out[c] = pd.to_numeric(
                out[c].astype(str).str.replace(",", ""), errors="coerce")
    out["date"] = out["date"].astype(str).str.replace("-", "")
    if "suspended" not in out.columns:
        out["suspended"] = "否"
    if expect_code and "code" in out.columns:
        want = str(expect_code).strip().upper()
        hit = out[out["code"].astype(str).str.strip().str.upper() == want]
        if len(hit):
            if len(hit) != len(out):
                log.info("行情表含 %d 行非 %s 的记录（同一指数的沪深双代码），已过滤",
                         len(out) - len(hit), expect_code)
            out = hit
        else:
            log.warning("行情表里没有期望代码 %s（实际 %s），保留全部行", expect_code,
                        _clip(sorted(set(out["code"].astype(str))), 200))
    dup = int(out["date"].duplicated().sum())
    if dup:
        log.warning("行情表 %s 有 %d 个重复交易日，按首行去重", expect_code or "?", dup)
        out = out.drop_duplicates(subset=["date"], keep="first")
    return out.sort_values("date").reset_index(drop=True)


def api_available() -> bool:
    """是否配置了细化数据集接口端点（-api）。"""
    return bool(getattr(config, "MCP_API_URL", ""))


# 实时快照表的标志性列：历史日线表用「交易日」，实时快照表用「交易时间」
_SNAPSHOT_COL_PREFIX = "交易时间"
# "date" 是 normalize_bars 把「交易日」标准化后的列名：调用方可能拿到已标准化的表
_DAY_COL_PREFIXES = ("交易日", "交易日期", "日期", "date")


def is_realtime_snapshot(df: pd.DataFrame) -> bool:
    """综合问数（FinGeneralQuery）返回的是否为实时快照表而非历史日线。

    该端点对**同一问法**返回形态不稳定：2026-11-10 实测同一请求连打 6 次拿到
    4 种结果——1 行实时快照表（21 列，交易时间/最新(点)/交易状态/量比）、
    65 行正确历史日线（13 列，交易日/收盘价(点)）、130 行沪深双代码重复、
    再来一次又是快照表；场内基金同样约半数失败。换问法措辞无效（四种问法
    实测结果分布一致），只能靠形态识别 + 重试。

    空表不算快照表：那是「区间内确无数据」，另有处理路径，不该触发重试风暴。
    """
    if df is None or not len(df):
        return False
    cols = [_canon(str(c)) for c in df.columns]
    if any(c.startswith(_SNAPSHOT_COL_PREFIX) for c in cols):
        return True
    return not any(c.startswith(_DAY_COL_PREFIXES) for c in cols)


def _tables_from_res(res: dict) -> tuple:
    """tools/call 响应 → (表格列表, 无表格时的诊断文本)。

    兼容两种返回结构：content[0].text 为内层 JSON（常规），或 result.results 直挂表格（旧结构）。
    业务错误（code!=0）属确定性失败，直接抛出不重试。
    """
    result = res.get("result", {})
    content = result.get("content", [])
    if content:
        inner = json.loads(content[0].get("text", "{}"))
        if inner.get("code") != 0:
            log.error("MCP 业务错误 code=%s：%s", inner.get("code"),
                      _clip(json.dumps(inner, ensure_ascii=False), 300))
            raise MCPError(f"业务错误: {json.dumps(inner, ensure_ascii=False)[:300]}")
        tables = [_markdown_to_df(item["table_markdown"])
                  for item in inner.get("results", []) if item.get("table_markdown")]
        return tables, json.dumps(inner, ensure_ascii=False)[:300]
    tables = [_markdown_to_df(item["table_markdown"])
              for item in result.get("results", []) if item.get("table_markdown")]
    return tables, json.dumps(result, ensure_ascii=False)[:300]


def call_api_tool(name: str, arguments: dict, timeout: float = 90.0) -> list:
    """细化接口端点：调用具名数据集工具，返回表格 DataFrame 列表；未配置 MCP_API_URL 时抛 MCPError。

    聚源 NL 偶发 code=0 但 0 条结果（瞬时解析失败，同样问法重试即可命中），
    故无表格时自动原样重试一次，避免选股/因子取数无谓失败。
    """
    api_url = getattr(config, "MCP_API_URL", "")
    if not api_url:
        raise MCPError("未配置细化数据接口端点（config.toml 的 [data].mcp_api_url）")
    q = _clip(str((arguments or {}).get("query", "")), 70)
    t0 = time.time()
    diag = ""
    for attempt in (1, 2):
        res = _post({"jsonrpc": "2.0", "id": _next_id(), "method": "tools/call",
                     "params": {"name": name, "arguments": arguments}},
                    timeout=timeout, url=api_url)
        if res.get("error"):
            log.error("MCP %s @%s JSON-RPC 错误：%s", name, _svc(api_url),
                      _clip(res["error"], 200))
            raise MCPError(f"{name} JSON-RPC error: {str(res['error'])[:200]}")
        tables, diag = _tables_from_res(res)
        if tables:
            log.info("MCP %s「%s」→ %d 表 %d 行（%.1fs%s）", name, q, len(tables),
                     sum(len(t) for t in tables), time.time() - t0,
                     f"，第 {attempt} 次尝试命中" if attempt == 2 else "")
            return tables
        if attempt == 1:
            log.warning("MCP %s「%s」无表格结果，原样重试一次：%s", name, q, diag[:150])
    log.warning("MCP %s「%s」重试后仍无表格结果（%.1fs）", name, q, time.time() - t0)
    raise MCPError(f"无表格结果: {diag}")


_CODE_RE = re.compile(r"\d{6}\.(SH|SZ|BJ)", re.IGNORECASE)

# 兜底推断：裸 6 位代码按号段推交易所；行文本含交易所关键词时辅助判后缀
_EX_SUFFIX = (("上海", ".SH"), ("深圳", ".SZ"), ("北京", ".BJ"))


def _suffix_from_code(code6: str) -> str:
    """按代码号段推断交易所后缀（推断不出返回空串，宁可放弃不猜错）。

    仅适用于股票：指数裸代码（如 000300 沪深300）套用本规则会被 00 号段
    误判为深市（000300.SZ 并不存在），指数语境请用 _index_suffix。
    """
    if code6.startswith(("60", "68", "9")):                      # 沪市A股/科创板
        return ".SH"
    if code6.startswith(("00", "30", "20")):                     # 深市主板/创业板
        return ".SZ"
    if code6.startswith(("43", "82", "83", "87", "88", "92")):   # 北交所
        return ".BJ"
    if code6.startswith(("51", "56", "58")):                    # 沪市场内基金（ETF/LOF）
        return ".SH"
    if code6.startswith("15"):                                  # 深市场内基金
        return ".SZ"
    return ""


# ── 常用指数别名表：聚源问数对指数常只回裸 6 位代码，本地确定性解析 ──
INDEX_NAMES = {
    "000300.SH": "沪深300", "000905.SH": "中证500", "000852.SH": "中证1000",
    "000016.SH": "上证50", "000001.SH": "上证指数", "000903.SH": "中证100",
    "000906.SH": "中证800", "000922.SH": "中证红利", "000688.SH": "科创50",
    "399001.SZ": "深证成指", "399006.SZ": "创业板指", "399303.SZ": "国证2000",
}
INDEX_ALIASES = {alias: code for code, name in INDEX_NAMES.items()
                 for alias in (name, name + "指数")}
INDEX_ALIASES.update({"上证": "000001.SH", "上证综指": "000001.SH",
                      "深成指": "399001.SZ", "创业板": "399006.SZ"})

# 常用指数 → 高流动性指数 ETF（指数本身不可交易，未明确要成分股时的替代交易标的）
INDEX_ETF = {
    "沪深300": ("510300.SH", "沪深300ETF"),
    "中证500": ("510500.SH", "中证500ETF"),
    "中证1000": ("512100.SH", "中证1000ETF"),
    "上证50": ("510050.SH", "上证50ETF"),
    "创业板指": ("159915.SZ", "创业板ETF"),
    "创业板": ("159915.SZ", "创业板ETF"),
    "科创50": ("588000.SH", "科创50ETF"),
}
ETF_NAMES = {code: name for _, (code, name) in INDEX_ETF.items()}   # ETF代码 → 展示名
INDEX_ALIASES.update({name: code for code, name in INDEX_ETF.values()})
INDEX_ALIASES.update({f"{idx}ETF": code for idx, (code, _) in INDEX_ETF.items()})

# 历史误判兼容：曾被推断成深市代码的常用指数（如 000300.SZ）仍按指数口径取数
_LEGACY_INDEX_PREFIXES = ("000300", "000905", "000852", "000001.SH")


def is_index_code(code: str) -> bool:
    """指数代码判定：沪市/中证指数 000xxx.SH、深市指数 399xxx.SZ、中证 .CSI 号段
    （H00922.CSI / 000922.CSI / 930xxx.CSI 等），含历史误码兼容。"""
    c = str(code or "").upper()
    if c.endswith(".CSI"):                  # 中证系列：无论前缀一律是指数
        return True
    return ((c.endswith(".SH") and c.startswith("000"))
            or (c.endswith(".SZ") and c.startswith("399"))
            or c.startswith(_LEGACY_INDEX_PREFIXES))


def is_etf_code(code: str) -> bool:
    """场内基金代码判定：沪市 51/56/58 开头、深市 15 开头（ETF/LOF，卖出免印花税）。"""
    return ((code.endswith(".SH") and code[:2] in ("51", "56", "58"))
            or (code.endswith(".SZ") and code[:2] == "15"))


# 可转债号段：沪市 110/111/113/118，深市 123/127/128/129
_CB_SH = ("110", "111", "113", "118")
_CB_SZ = ("123", "127", "128", "129")


def is_convertible_bond(code: str) -> bool:
    """可转债判定。引擎按 A 股股票规则撮合（T+1、10% 涨跌停、卖出收印花税），
    与可转债的 T+0、无涨跌停、免税全部不符，因此识别出来是为了**拒绝入池**，
    而不是为了换一套撮合规则。"""
    c = str(code or "").upper()
    return ((c.endswith(".SH") and c[:3] in _CB_SH)
            or (c.endswith(".SZ") and c[:3] in _CB_SZ))


def untradeable_reason(code: str) -> str:
    """标的不可入候选池的原因；可交易返回空串。

    指数与可转债共用一个出口，避免沙箱 / runner 两处兜底各写一套判定而再次漏项。
    """
    c = str(code or "").upper()
    if is_index_code(c):
        return ("指数不能当股票交易——未明确要成分股时请用 index_etf 把指数转成指数 ETF "
                "作为候选标的；明确要成分股选股时用 index_constituents"
                "（每个指数 topk 10~15 只、总池 ≤30）")
    if is_convertible_bond(c):
        return ("可转债不能当股票撮合——当前引擎按 A 股股票规则成交"
                "（T+1、10% 涨跌停、卖出收印花税），与可转债的 T+0、无涨跌停、"
                "免印花税不符，请改用对应正股或场内基金")
    return ""


def _lookup_index_etf(name: str) -> tuple[str, str]:
    """常用指数名 → (ETF代码, ETF名称)；未命中返回 ("", "")（名称归一同 _lookup_index）。"""
    n = "".join(str(name or "").upper().split())
    for key in (n, n[:-2] if n.endswith("指数") else ""):
        if key in INDEX_ETF:
            return INDEX_ETF[key]
    return "", ""


def index_etf(index_name: str) -> dict:
    """指数名 → 跟踪该指数的高流动性 ETF（指数本身不可交易时的替代交易标的）。

    本地表确定性命中（沪深300→510300.SH 等）；未收录指数回退
    resolve_security 解析「XX ETF」。
    """
    code, name = _lookup_index_etf(index_name)
    if not code:
        r = resolve_security(f"{index_name}ETF")
        code, name = r["code"], r.get("name") or f"{index_name}ETF"
    log.info("指数ETF %s → %s（%s）", index_name, code, name)
    return {"index": index_name, "code": code, "name": name}


def _lookup_index(name: str) -> str:
    """常用指数名称 → 聚源指数代码；未命中返回空串（去空格/大小写/「指数」后缀归一）。"""
    n = "".join(str(name or "").upper().split())
    for key in (n, n[:-2] if n.endswith("指数") else ""):
        if key in INDEX_ALIASES:
            return INDEX_ALIASES[key]
    return ""


def _index_suffix(code6: str) -> str:
    """指数裸代码后缀：399xxx 深市指数，其余（000xxx 沪市/中证指数）按沪市口径。"""
    return ".SZ" if code6.startswith("399") else ".SH"


def _scan_security_code(text: str, index_hint: bool = False) -> str:
    """一段文本 → 聚源代码：优先带后缀的完整代码，其次裸 6 位按号段/交易所关键词推断。

    index_hint=True 表示文本来自指数语境（指数名称/指数代码表），裸代码按指数
    号段推后缀（000300→.SH），避免套用股票号段（00→.SZ）得出不存在的代码。
    """
    m = _CODE_RE.search(text)
    if m:
        return m.group(0).upper()
    ex = next((s for key, s in _EX_SUFFIX if key in text), "")
    for m6 in re.finditer(r"(?<![\d.])(\d{6})(?![\d.])", text):
        code6 = m6.group(1)
        suf = _index_suffix(code6) if index_hint else (_suffix_from_code(code6) or ex)
        if suf:
            return code6 + suf
    return ""


def _amount_value(v) -> float:
    """成交额单元格 → 元（'12.27亿元' / '672.29万元' / 裸数字）；解析不出按 0。"""
    s = str(v or "").strip().replace(",", "")
    unit = 1.0
    for suf, u in (("亿元", 1e8), ("万元", 1e4), ("亿", 1e8), ("万", 1e4)):
        if s.endswith(suf):
            unit, s = u, s[: -len(suf)]
            break
    try:
        return float(s) * unit
    except ValueError:
        return 0.0


# 指数族标记：名称含这些词时解析结果必须是指数代码。指南针（300803.SZ）等
# 含「指」的股票不命中标记，仍可按股票解析。
_INDEX_FAMILY = ("中证", "国证", "上证", "深证", "沪深", "指数")


def _resolve_code_via_api(name: str) -> str:
    """具名接口解析，按名称语境路由（2026-11-11 出网实测：股票接口不覆盖
    基金/指数，CompanyBasicInfo 会把「黄金ETF」模糊匹配成中金黄金股票，
    静默错码比解析失败更危险）：

    - 含 ETF/基金 → 只走 FundShareLiveQuote，取成交额最大的候选
      （实测返回顺序与流动性无关：证券ETF 首行是 672 万的嘉实，
      12 亿的国泰排在第 4），过滤「暂无数据」占位行；
    - 指数语境（含「指」或 中证/国证/上证/深证 等指数族前缀）→ IndexLiveQuote
      优先，失败再走股票链（指南针类股票）；
    - 其余 → AShareLiveQuote → CompanyBasicInfo。
    护栏：基金语境结果必须是场内基金代码，指数族名称结果必须是指数代码。
    """
    n = str(name or "")
    # 「中证白酒」这类指数名不含「指」字，指数族前缀也要算指数语境
    is_index = "指" in n or any(k in n for k in _INDEX_FAMILY)
    is_fund = "ETF" in n.upper() or "基金" in n
    stock_chain = (("AShareLiveQuote", f"{n} 实时行情 股票名称"),
                   ("CompanyBasicInfo", f"{n} 公司基本资料"))
    if is_fund:
        chain = (("FundShareLiveQuote", f"{n} 实时行情"),)
    elif is_index:
        chain = (("IndexLiveQuote", f"{n} 实时行情"),) + stock_chain
    else:
        chain = stock_chain
    for tool, q in chain:
        try:
            tables = call_api_tool(tool, {"query": q})
            df = tables[0] if len(tables) == 1 else pd.concat(tables, ignore_index=True)
            is_fund_tool = tool == "FundShareLiveQuote"
            amt_col = next((c for c in df.columns
                            if _canon(str(c)).startswith("成交额")), "") if is_fund_tool else ""
            best = None                       # 基金候选：(成交额, 代码)，取最大
            rows = df.iterrows() if is_fund_tool else df.head(8).iterrows()
            for _, row in rows:
                cells = " ".join(str(v) for v in row.tolist())
                if "暂无数据" in cells:      # 基金接口无结果时的占位行
                    continue
                # 基金表裸代码按基金号段推后缀，即使名称含「指」也不能套指数号段
                code = _scan_security_code(
                    cells, index_hint=is_index and not is_fund_tool)
                if not code:
                    continue
                if is_fund and not is_etf_code(code):
                    log.warning("标的解析 %s：基金语境但 %s 给出非场内基金代码 %s，拒绝",
                                n, tool, code)
                    continue
                if (not is_fund and any(k in n for k in _INDEX_FAMILY)
                        and not is_index_code(code)):
                    log.warning("标的解析 %s：指数族名称但 %s 给出非指数代码 %s，拒绝",
                                n, tool, code)
                    continue
                if is_fund_tool:
                    amt = _amount_value(row[amt_col]) if amt_col else 0.0
                    if best is None or amt > best[0]:
                        best = (amt, code)
                    continue
                log.info("标的解析 %s → %s（%s）", n, code, tool)
                return code
            if best:
                log.info("标的解析 %s → %s（%s，候选中成交额最大）", n, best[1], tool)
                return best[1]
        except Exception as e:
            log.warning("标的解析 %s 走 %s 失败（%s: %s）",
                        n, tool, type(e).__name__, str(e)[:120])
    return ""


def _kind_of(code: str) -> str:
    """聚源代码 → 标的分类（指数/可转债/ETF/股票），供工具结果标注。"""
    if is_index_code(code):
        return "指数"
    if is_convertible_bond(code):
        return "可转债"
    return "ETF" if is_etf_code(code) else "股票"


def resolve_security(name: str) -> dict:
    """股票/指数/ETF 名称 → 聚源代码（Agent 唯一工具）。

    常用指数与指数 ETF（沪深300/中证500/沪深300ETF 等）先走本地别名表确定性
    命中：聚源问数对指数常只回裸 6 位代码，按股票号段推后缀会得到不存在的
    深市代码（000300.SZ）。其余名称按语境路由具名接口（基金→FundShareLiveQuote、
    指数→IndexLiveQuote、股票→AShareLiveQuote→CompanyBasicInfo），
    不走综合问数（形态不稳定，D3），基金/指数名称解析出股票代码时拒绝。
    """
    hit = _lookup_index(name)
    if hit:
        log.info("标的解析 %s → %s（常用指数/ETF 别名表）", name, hit)
        return {"name": name, "code": hit, "candidates": [hit], "kind": _kind_of(hit)}
    code = _resolve_code_via_api(name)
    if not code:
        raise MCPError(f"未能解析 {name} 的聚源代码")
    return {"name": name, "code": code, "candidates": [code], "kind": _kind_of(code)}
