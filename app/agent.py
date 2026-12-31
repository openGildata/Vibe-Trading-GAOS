"""Agent 编排：LLM 生成策略代码 → AST 校验 → 报错回传自修复（≤3 轮）。

唯一工具 resolve_security（名称→聚源代码），底层走聚源 MCP。
LLM 永远不接触行情数字与回测结果——只产出代码。
"""
import html
import json
import re
import time

from . import config, logger, mcp_client, sandbox

log = logger.get("vibequant.llm")


def _llm_client():
    """构造 LLM 客户端。trust_env=False 是必需的：网关地址固定，从不需要环境代理，
    而 httpx 0.28 解析 NO_PROXY 里的 [::1] 时会把端口切成 ':1]'，
    导致 OpenAI(...) 在**构造阶段**就抛 InvalidURL，整条 AI 出码链路不可用。
    """
    import httpx
    from openai import OpenAI
    return OpenAI(base_url=config.LLM_BASE_URL, api_key=config.LLM_API_KEY,
                  timeout=120.0, max_retries=1,
                  http_client=httpx.Client(trust_env=False, timeout=120.0))

SDK_DOC = """你是 A 股量化策略工程师。为回测引擎生成【日线股票策略】Python 代码。

## 引擎 SDK（策略可用的全部接口）
- STRATEGY_PARAMS: dict，必须包含 "universe": [...]（聚源代码候选池，必须是真实聚源代码）
  · 单标的策略放 1 只；多标的/动态选股放候选池（1~30 只，上限 30）
  · 候选池必须是真实代码：可调用工具获取——
      resolve_security(中文名) 解析单只；
      screen_stocks(query, topk) 按市值/行业/是否ST 等多因子筛真实标的；
      index_constituents(index_name) 取指数成分股。
  · 遇到"小市值/低估值/某指数成分"等条件选股时，先用工具拿到真实代码，
    再选 ≤30 只写进 universe；候选池在回测中固定，"取最小的 N 只/轮动"等
    运行时选择靠 ctx.cross_section 排序完成
  · 指数本身不可交易（universe 禁止放指数代码，校验会拒绝）：
    "指数轮动/在指数间分配仓位/跟踪某指数"且未明确要成分股 → 首选 index_etf
    把指数转成对应高流动性指数 ETF（沪深300→510300.SH、中证500→510500.SH 等），
    ETF 场内交易、按股票撮合（卖出免印花税），直接放入 universe 做轮动/配置；
    仅当用户【明确要求在指数成分股中选股】时才用 index_constituents
    （每个指数 topk 10~15 只、总池 ≤30，模块级 dict 记录分组，
    组间强弱用成分股等权平均涨幅近似，强组按 0.95/组内只数 等权下单，弱组清仓）
- initialize(ctx): 可选，回测开始时调用一次
- handle_bar(ctx, data): 必须定义，每个交易日调用一次
  - data: {code: Bar}；仅含【当日有有效行情】的候选标的
  - Bar 属性: open/high/low/close/pre_close/volume/pct_chg/suspended(bool)
  - ctx.today: 当前交易日（YYYYMMDD）
  - ctx.day_index: 当前是第几个交易日（int，0 起）。周期性调仓一律用它推导
                   （如 ctx.day_index % 5 == 0），跨回测与影子盘都稳定
  - ctx.universe: 候选池全部代码（list）
  - ctx.history(code, n, field="close"): 截至昨日的前 n 个值（防未来函数，勿自行造数）
  - ctx.cross_section(field="close"): 当日横截面 {code: 值}，用于排序/选股
  - ctx.industry(code): 标的申万一级行业名称（板块轮动/同行业比较）
  - 策略常用【因子】（同样用 history/cross_section/ctx.industry 取用，按需自动拉取，勿自行造数）:
      估值/规模(日频): total_mv 总市值, float_mv 流通市值, pe_ttm 市盈率, pb 市净率,
                       ps_ttm 市销率, pcf_ttm 市现率, dividend_yield 股息率, peg
      财务(报告期+90天滞后期前向填充): roe 净资产收益率水平值, roe_yoy 净资产收益率同比,
                       rev_yoy 营收同比, ni_yoy 净利同比
      【单位】财务与估值因子全部是【百分数】不是小数：roe=26.5 表示 26.5%。
             筛选高盈利请写 cross_section("roe") 里 v > 15，写成 v > 0.15 会选中几乎全部标的。
      示例: cross_section("pe_ttm") 取当日各标的PE 做低估值选股; history(code,4,"roe") 取最近4期ROE
  - ctx.portfolio.cash（剩余现金）/ ctx.portfolio.holdings(): dict，返回 {code: Position}
  · Position 属性: shares 持股数（int）、avg_cost 成本价（float）
  · 判断是否持仓: code in ctx.portfolio.holdings()；持股数: ctx.portfolio.holdings()[code].shares
- 下单函数（收盘价撮合，T+1，涨跌停与停牌自动拦截，仅可交易候选池内标的）:
  - from 无需 import，直接调用: order_target_percent(ctx, code, 0.9)  # 目标仓位90%
  - order_shares(ctx, code, 200)  # 正数买入、负数卖出，按手取整

## 硬性规则
1. 只能 import: pandas/numpy/math/datetime/collections（其他一律禁止）
2. 参数全部集中写在 STRATEGY_PARAMS（含 universe、窗口、top_k 等），代码中引用它
3. 禁止 open/eval/exec/with，禁止任何网络与文件操作，禁止访问 os/sys
4. 先用 1~2 句话简述策略思路（选股逻辑、买卖触发条件、关键参数取值），
   然后输出且仅输出一个 ```python 代码块；除这段简短说明与代码块外不要输出其它文字
5. 数据只能来自 ctx.history / ctx.cross_section / data，严禁编造数字
6. 动态选股：在 ctx.universe 内按信号排序，选中的标的 order 到目标权重，
   落选且仍持仓的标的 order 到 0
7. 跨日状态优先用 ctx.day_index / ctx.history 推导，不要用模块级自增计数器
   （`_state["day"] += 1` 这类写法在影子盘每次补跑都会归零，调仓节奏会错）；
   确需模块级 dict 时，只存 JSON 可表示的标量/列表/字典，别存 DataFrame 等对象
8. 思考过程（内部推理）一律用中文表述

## 示例 A（单标的双均线全仓进出）
```python
import pandas as pd

STRATEGY_PARAMS = {
    "universe": ["600519.SH"],
    "short_window": 5,
    "long_window": 20,
}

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
```

## 示例 B（候选池动量 Top-K 动态轮动）
```python
STRATEGY_PARAMS = {
    "universe": ["600519.SH", "000858.SZ", "601318.SH", "600036.SH", "300750.SZ"],
    "lookback": 20,
    "top_k": 2,
    "rebalance_days": 5,
}

def handle_bar(ctx, data):
    # 调仓周期用 ctx.day_index 推导，不用自增计数器：后者在影子盘每次补跑都会归零
    if ctx.day_index % STRATEGY_PARAMS["rebalance_days"] != 0:
        return
    lb = STRATEGY_PARAMS["lookback"]
    mom = {}
    for code in ctx.universe:
        h = ctx.history(code, lb)
        if len(h) >= lb and h[0]:
            mom[code] = h[-1] / h[0] - 1.0
    ranked = sorted(mom, key=mom.get, reverse=True)
    target = set(ranked[: STRATEGY_PARAMS["top_k"]])
    weight = 0.95 / max(len(target), 1)
    for code in ctx.universe:
        if code in data and code not in target:
            order_target_percent(ctx, code, 0.0)
    for code in target:
        if code in data:
            order_target_percent(ctx, code, weight)
```"""


def _extract_code(text) -> str | None:
    """从模型输出取 python 代码块；容忍大小写/`py` 别名/围栏未闭合（输出被截断）。"""
    if isinstance(text, list):   # 部分兼容网关把 content 拆成多段返回
        text = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in text)
    text = str(text or "")
    for pat in (r"```(?:python|py)\s*(.*?)```", r"```(?:python|py)\s*(.*)\Z",
                r"```\s*(.*?)```", r"```\s*(.*)\Z"):
        m = re.search(pat, text, re.DOTALL | re.IGNORECASE)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


_DSML_TAG = r"[｜|]{1,2}DSML[｜|]{1,2}"
_DSML_INVOKE = re.compile(r"<" + _DSML_TAG + r"\s*invoke\s+name=\"([^\"]+)\"[^>]*>"
                          r"(.*?)</" + _DSML_TAG + r"\s*invoke>", re.DOTALL)
_DSML_PARAM = re.compile(r"<" + _DSML_TAG + r"\s*parameter\s+name=\"([^\"]+)\"[^>]*>"
                         r"(.*?)</" + _DSML_TAG + r"\s*parameter>", re.DOTALL)
_DSML_PRIMARY = {"resolve_security": "name", "index_etf": "index_name",
                 "screen_stocks": "query", "index_constituents": "index_name"}


def _parse_dsml_calls(text) -> list:
    """网关把 DeepSeek 文本态工具调用（DSML 标记）当正文吐回时，解析成 (name, args) 列表。

    参数名容忍模型幻觉（name/cn_name/中文名等）：单参数工具取首个参数值兜底；
    围栏未闭合的截断 invoke 不解析，交回截断/缺代码块的原有追问路径。
    """
    if isinstance(text, list):
        text = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in text)
    calls = []
    for m in _DSML_INVOKE.finditer(str(text or "")):
        name, body = m.group(1).strip(), m.group(2)
        args = {pm.group(1).strip(): html.unescape(pm.group(2)).strip()
                for pm in _DSML_PARAM.finditer(body)}
        primary = _DSML_PRIMARY.get(name)
        if primary and primary not in args and args:
            extra = {k: v for k, v in args.items() if k in ("topk", "board")}
            args = {primary: next(iter(args.values())), **extra}
        if str(args.get("topk", "")).isdigit():
            args["topk"] = int(args["topk"])
        calls.append((name, args))
    return calls


def _clip(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n] + "…"


def _narration(text: str) -> str:
    """去掉 ```代码块``` 后，模型剩余的自然语言说明（真实中间输出）。"""
    return re.sub(r"```.*?```", "", text or "", flags=re.DOTALL).strip()


def _params_summary(params: dict) -> str:
    """把 STRATEGY_PARAMS 摘要成一行可读文本。"""
    if not isinstance(params, dict):
        return ""
    parts: list[str] = []
    uni = params.get("universe")
    if isinstance(uni, list) and uni:
        parts.append(f"候选标的 {len(uni)} 只")
    kv = [f"{k}={v}" for k, v in params.items() if k != "universe"][:4]
    if kv:
        parts.append("参数 " + "、".join(kv))
    return "；".join(parts)


def _clean_name(raw: str) -> str:
    """清洗 LLM 命名输出：去代码块/引号/前缀、取首行、拒代码残留、截断 30 字。"""
    text = re.sub(r"```.*?```", "", raw or "", flags=re.DOTALL).strip()
    if not text:
        return ""
    text = text.splitlines()[0].strip()
    text = text.strip("\"'“”‘’「」『』《》").strip()
    text = re.sub(r"^(策略)?名称[:：]\s*", "", text)
    text = " ".join(text.split())
    if not text or re.search(r"[=(){}\[\];`]|import |def ", text):
        return ""
    return text[:30]


def _summarize_name(client, prompt: str, params: dict, emit) -> str:
    """出码成功后让 LLM 总结一个中文短名；任何失败返回空串，由调用方回退提示词截断。"""
    try:
        emit("info", "正在总结策略名称…")
        summ = _params_summary(params)
        resp = _chat(client, "策略命名",
                     model=config.LLM_MODEL,
                     messages=[
                         {"role": "system",
                          "content": "你是量化策略平台的命名助手。根据用户的策略需求总结一个简短中文策略名："
                                     "不超过20个字，概括标的与核心方法（可含关键参数），"
                                     "如「茅台双均线5/20轮动」。只输出名称本身，"
                                     "不要引号、标点、解释或代码块。"},
                         {"role": "user",
                          "content": f"策略需求：{prompt}"
                                     + (f"\n参数摘要：{summ}" if summ else "")},
                     ],
                     temperature=0.3, max_tokens=60)
        name = _clean_name(resp.choices[0].message.content or "")
        if name:
            log.info("AI 命名完成：%s", name)
            emit("info", f"策略名称：{name}")
        else:
            log.warning("AI 命名输出无效，回退需求截断：%s",
                        _clip(resp.choices[0].message.content or "", 80))
        return name
    except Exception as e:
        log.warning("AI 命名失败，回退需求截断：%s: %s",
                    type(e).__name__, _clip(str(e), 120))
        return ""


def _finish_reason(resp) -> str:
    """取首个 choice 的 finish_reason（截断判定用），异常时返回空串。"""
    try:
        return resp.choices[0].finish_reason or ""
    except (AttributeError, IndexError):
        return ""


def _reasoning(resp) -> str:
    """取思考模式返回的 reasoning_content（SDK 以 extra 字段保留），无则空串。"""
    try:
        msg = resp.choices[0].message
    except (AttributeError, IndexError):
        return ""
    return (getattr(msg, "reasoning_content", None)
            or (getattr(msg, "model_extra", {}) or {}).get("reasoning_content") or "")


def _chat(client, label: str, **kwargs):
    """统一 LLM 调用出口：记录耗时、模型与 token 用量（不落 prompt/代码正文）。"""
    t0 = time.time()
    kwargs.setdefault("max_tokens", 8192)   # 默认输出上限偏小，长代码易截断致围栏无闭合
    try:
        resp = client.chat.completions.create(**kwargs)
    except Exception as e:
        log.error("LLM %s 调用失败（%.1fs，model=%s）：%s: %s", label, time.time() - t0,
                  config.LLM_MODEL, type(e).__name__, _clip(str(e), 200))
        raise
    usage = getattr(resp, "usage", None)
    msg = resp.choices[0].message if getattr(resp, "choices", None) else None
    calls = getattr(msg, "tool_calls", None) or []
    finish = _finish_reason(resp)
    log.info("LLM %s：%.1fs，tokens 输入 %s/输出 %s，工具调用 %d 个，finish=%s", label,
             time.time() - t0,
             getattr(usage, "prompt_tokens", "?"),
             getattr(usage, "completion_tokens", "?"), len(calls), finish)
    return resp


def _run_tool_calls(pending: list, messages: list, emit) -> bool:
    """执行 (id, name, arguments_json) 工具调用，结果以 tool 消息回传；返回是否用了当日条件选股。"""
    from . import data_service
    resolved, failed = [], []
    used_screening = False
    for tc_id, fn, raw_args in pending:
        label = fn
        try:
            args = json.loads(raw_args or "{}")
            if fn == "resolve_security":
                name = args.get("name", ""); label = name
                result = mcp_client.resolve_security(name)
                tag = f"（{result['kind']}）" if result.get("kind") in ("指数", "ETF") else ""
                resolved.append(f"{name}→{result.get('code')}{tag}")
            elif fn == "index_etf":
                idx = args.get("index_name", "")
                label = f"index_etf「{_clip(idx, 16)}」"
                result = mcp_client.index_etf(idx)
                resolved.append(f"「{idx}」→ETF {result['code']}")
            elif fn == "screen_stocks":
                q = args.get("query", "")
                label = f"screen_stocks「{_clip(q, 20)}」"
                result = data_service.screen_stocks(q, args.get("topk", 30), args.get("board", ""))
                resolved.append(f"选股「{_clip(q, 20)}」→{result['n']}只")
                used_screening = True
            elif fn == "index_constituents":
                idx = args.get("index_name", "")
                label = f"index_constituents「{_clip(idx, 16)}」"
                result = data_service.index_constituents(idx, args.get("topk", 0))
                resolved.append(f"「{idx}」成分→{result['n']}只")
                used_screening = True
            else:
                result = {"error": f"未知工具 {fn}"}; failed.append(fn)
        except Exception as e:
            result = {"error": str(e)}
            failed.append(f"{label}（{_clip(str(e), 60)}）")
        messages.append({"role": "tool", "tool_call_id": tc_id,
                         "content": json.dumps(result, ensure_ascii=False)})
    if resolved:
        suffix = f"（共 {len(resolved)} 次）" if len(resolved) > 1 else ""
        emit("tool", "数据工具：" + "、".join(resolved) + suffix)
        log.info("AI 生成 数据工具成功：%s", _clip("、".join(resolved), 200))
    if failed:
        emit("fix", "工具失败：" + "、".join(failed))
        log.warning("AI 生成 数据工具失败：%s", _clip("、".join(failed), 200))
    return used_screening


def generate_strategy(prompt: str, emit=None) -> dict:
    """返回 {code, params, rounds, ok} 或抛 RuntimeError。

    emit(kind, text): 可选回调，用于实时上报执行步骤
    （kind ∈ info/gen/tool/check/fix）。
    """
    def _emit(kind: str, text: str) -> None:
        if emit:
            try:
                emit(kind, text)
            except Exception:
                pass

    if not config.LLM_API_KEY:
        raise RuntimeError("未配置模型密钥（config.toml 的 [llm].api_key），无法使用 AI 生成（可先用演示模板）")

    client = _llm_client()
    tools = [{
        "type": "function",
        "function": {
            "name": "resolve_security",
            "description": "把股票/指数/ETF中文名解析为聚源代码（如 贵州茅台→600519.SH、"
                           "沪深300ETF→510300.SH）；指数代码不可直接交易，指数轮动请用 index_etf",
            "parameters": {"type": "object",
                           "properties": {"name": {"type": "string"}},
                           "required": ["name"]},
        },
    }]
    tools.append({
        "type": "function",
        "function": {
            "name": "index_etf",
            "description": "把指数名转成跟踪该指数的高流动性ETF代码（沪深300→510300.SH、"
                           "中证500→510500.SH 等）。指数本身不可交易：指数轮动/按指数配置仓位"
                           "且未明确要成分股时，用ETF作为候选池交易标的",
            "parameters": {"type": "object",
                           "properties": {"index_name": {"type": "string"}},
                           "required": ["index_name"]},
        },
    })
    if mcp_client.api_available():
        tools.append({
            "type": "function",
            "function": {
                "name": "screen_stocks",
                "description": "多因子智能选股：按自然语言条件（如 非ST、总市值最小、上市超60日）筛选真实标的代码，用于构建候选池 universe；用 board 限定板块",
                "parameters": {"type": "object",
                               "properties": {"query": {"type": "string"},
                                              "topk": {"type": "integer", "description": "最多返回数量，建议≤30"},
                                              "board": {"type": "string", "enum": ["main", "gem", "star", "bj"],
                                                        "description": "板块过滤：main=沪深主板(60/00)，gem=创业板，star=科创板，bj=北交所；不限则留空"}},
                               "required": ["query"]},
            },
        })
        tools.append({
            "type": "function",
            "function": {
                "name": "index_constituents",
                "description": "获取某指数的真实成分股代码列表（如 沪深300、上证50、中证500）。"
                               "指数本身不可交易：指数轮动/按指数配置仓位时，用本工具取成分股"
                               "构建候选池（topk 建议每个指数 10~15 只，总池 ≤30）",
                "parameters": {"type": "object",
                               "properties": {"index_name": {"type": "string"},
                                              "topk": {"type": "integer",
                                                       "description": "只取前 N 只构建候选池，建议 10~15"}},
                               "required": ["index_name"]},
            },
        })
    messages = [
        {"role": "system", "content": SDK_DOC},
        {"role": "user", "content": f"需求：{prompt}"},
    ]
    _emit("info", "解析需求，规划策略结构与候选标的…")
    log.info("AI 生成开始：%s（提示词 %d 字，可用工具 %d 个，修复预算 %d 轮）",
             _clip(prompt, 60), len(prompt), len(tools), config.AGENT_MAX_FIX_ROUNDS)

    last_problems: list[str] = []
    used_screening = False   # 是否用当日条件选出候选池（前视偏差披露用）
    # 工具调用（解析标的）不计入修复预算，仅设总调用上限防死循环
    max_calls = config.AGENT_MAX_FIX_ROUNDS + 8
    calls = 0          # 总 API 调用次数
    fix_used = 0       # 代码校验失败的修复次数
    code_tries = 0     # 代码生成尝试次数（作为 rounds 上报）
    while calls < max_calls:
        calls += 1
        _emit("gen", f"模型推理中（第 {calls} 步）…")
        # tools 每步都传：后续请求若不带 tools，网关会把模型的工具调用泄漏成 DSML 正文
        kwargs = dict(model=config.LLM_MODEL, messages=messages, temperature=0.2,
                      tools=tools)
        if config.LLM_THINKING and code_tries == 0:
            # 意图识别/编排阶段显式开思考（DeepSeek 协议走 extra_body）；
            # 出码后的校验/修复轮不开，避免每轮修复额外时延
            kwargs["extra_body"] = {"thinking": {"type": "enabled"}}
        resp = _chat(client, f"生成第 {calls} 步", **kwargs)
        msg = resp.choices[0].message
        if config.LLM_THINKING and code_tries == 0:
            reason = _reasoning(resp)
            if reason:
                _emit("think", "思考过程：" + _clip(reason, 300))

        # 处理工具调用（解析标的代码）——不消耗修复预算；
        # 无 native tool_calls 时识别网关泄漏的 DSML 文本态调用，同样执行而非烧修复轮
        if msg.tool_calls:
            pending = [(tc.id, tc.function.name, tc.function.arguments)
                       for tc in msg.tool_calls]
        else:
            pending = [(f"dsml_{calls}_{i}", name, json.dumps(args, ensure_ascii=False))
                       for i, (name, args) in enumerate(_parse_dsml_calls(msg.content or ""))]
        if pending:
            messages.append({"role": "assistant", "tool_calls": [
                {"id": i, "type": "function", "function": {"name": n, "arguments": a}}
                for i, n, a in pending]})
            used_screening = _run_tool_calls(pending, messages, _emit) or used_screening
            continue

        narr = _narration(msg.content or "")
        if narr:
            _emit("think", "模型思路：" + _clip(narr, 160))
        code = _extract_code(msg.content or "")
        messages.append({"role": "assistant", "content": msg.content or ""})
        code_tries += 1
        if not code:
            truncated = _finish_reason(resp) == "length"
            last_problems = ["输出因长度上限被截断，请省略说明、直接输出完整的 ```python 代码块"] \
                if truncated else ["输出中未找到 python 代码块"]
            log.warning("AI 生成第 %d 次：%s（finish_reason=%s）",
                        code_tries, last_problems[0], _finish_reason(resp))
            _emit("fix", "输出被截断，要求重新生成…" if truncated
                  else "输出未找到代码块，要求重新生成…")
            fix_used += 1
        else:
            _emit("info", f"生成策略代码 {len(code.splitlines())} 行，进入沙箱校验…")
            problems = sandbox.validate(code)
            if not problems:
                params = _extract_params(code)
                _emit("check", "AST 沙箱校验通过：结构完整、无危险调用")
                summ = _params_summary(params)
                if summ:
                    _emit("info", summ)
                if used_screening:
                    from datetime import date as _date
                    _emit("warn", f"口径提示：候选池按生成日（{_date.today():%Y-%m-%d}）市场条件筛选，"
                                  "回测历史区间存在选择偏差（前视），评价时请将结果视为参考区间")
                name = _summarize_name(client, prompt, params, _emit)
                log.info("AI 生成完成：%d 行代码通过沙箱（生成 %d 次 / 共 %d 步，universe %d 只）",
                         len(code.splitlines()), code_tries, calls,
                         len(params.get("universe") or []) if isinstance(params, dict) else 0)
                return {"code": code, "rounds": code_tries, "ok": True, "params": params,
                        "name": name}
            last_problems = problems
            log.warning("AI 生成第 %d 次未过沙箱（%d 个问题）：%s", code_tries, len(problems),
                        _clip("；".join(str(p) for p in problems[:3]), 240))
            _emit("fix", f"沙箱发现 {len(problems)} 个问题，自动修复：① "
                         + " ② ".join(_clip(p, 40) for p in problems[:3]))
            fix_used += 1
        if fix_used > config.AGENT_MAX_FIX_ROUNDS:
            break
        # 自修复：报错原文回传
        messages.append({"role": "user",
                         "content": "代码未通过平台校验，问题如下，请修复后重新输出完整代码块：\n- "
                                    + "\n- ".join(last_problems)})
    log.error("AI 生成失败：%d 轮修复（共 %d 步调用）仍未通过校验：%s", fix_used, calls,
              _clip("；".join(str(p) for p in last_problems[:3]), 240))
    raise RuntimeError(f"{config.AGENT_MAX_FIX_ROUNDS} 轮修复仍未通过校验: "
                       + "; ".join(last_problems[:3]))


def repair_strategy(code: str, error: str, prompt: str = "", emit=None) -> dict:
    """回测运行失败后的代码修复：原代码 + 报错 → LLM 修复 → 沙箱校验（≤N 轮）。

    返回 {code, params, rounds, ok}；超过修复轮数抛 RuntimeError。
    """
    if not config.LLM_API_KEY:
        raise RuntimeError("未配置模型密钥（config.toml 的 [llm].api_key），无法使用 AI 修复")
    messages = [
        {"role": "system", "content": SDK_DOC +
            "\n\n## 当前任务：修复回测运行失败的策略代码\n"
            "保持原策略思路与参数风格不变，只修复导致报错的问题"
            "（如 SDK 用法错误、KeyError / 除零 / 空数据未防护、调用了引擎不存在的字段等）。"
            "输出先给 1 句修复说明，然后输出且仅输出一个 ```python 完整代码块。"},
        {"role": "user", "content":
            (f"策略需求：{prompt}\n\n" if prompt else "")
            + f"当前代码：\n```python\n{code}\n```\n\n回测运行报错：\n{error}\n\n请修复并输出完整代码。"},
    ]
    return _code_loop(messages, emit, seed=[error[:300]], label="修复")


def refine_strategy(code: str, instruction: str, prompt: str = "", emit=None) -> dict:
    """对话式迭代：现有代码 + 修改指令 → LLM 输出修改后的完整代码 → 沙箱校验（≤N 轮）。

    与 repair 的区别：repair 只修报错、不改意图；refine 按用户新需求修改逻辑，
    其余部分保持原策略思路与参数风格。返回 {code, params, rounds, ok}。
    """
    if not config.LLM_API_KEY:
        raise RuntimeError("未配置模型密钥（config.toml 的 [llm].api_key），无法使用 AI 迭代")
    messages = [
        {"role": "system", "content": SDK_DOC +
            "\n\n## 当前任务：按用户新需求修改现有策略代码\n"
            "下面是已在库的策略代码。严格按【修改指令】调整逻辑/参数，"
            "指令未提及的部分保持原样（思路、参数命名、结构风格均不变）。"
            "若指令涉及新标的而代码中只有旧代码，可依据指令中的中文名使用真实聚源代码。"
            "输出先给 1-2 句改动说明，然后输出且仅输出一个 ```python 完整代码块。"},
        {"role": "user", "content":
            (f"原始需求：{prompt}\n\n" if prompt else "")
            + f"当前代码：\n```python\n{code}\n```\n\n修改指令：{instruction}\n\n请输出修改后的完整代码。"},
    ]
    return _code_loop(messages, emit, seed=["（迭代修改）"], label="迭代")


def _code_loop(messages: list, emit, seed: list[str], label: str) -> dict:
    """LLM 出码 → AST 校验 → 报错回传的公共修复/迭代循环（≤AGENT_MAX_FIX_ROUNDS 轮）。"""
    def _emit(kind: str, text: str) -> None:
        if emit:
            try:
                emit(kind, text)
            except Exception:
                pass

    client = _llm_client()
    last_problems: list[str] = list(seed)
    log.info("AI %s开始（修复预算 %d 轮）：起点 %s", label,
             config.AGENT_MAX_FIX_ROUNDS, _clip("；".join(str(s) for s in seed[:1]), 160))
    rounds = 0
    while rounds <= config.AGENT_MAX_FIX_ROUNDS:
        rounds += 1
        _emit("gen", f"{label}推理中（第 {rounds} 轮）…")
        resp = _chat(client, f"{label}第 {rounds} 轮",
                     model=config.LLM_MODEL, messages=messages, temperature=0.2)
        msg = resp.choices[0].message
        new_code = _extract_code(msg.content or "")
        messages.append({"role": "assistant", "content": msg.content or ""})
        narr = _narration(msg.content or "")
        if narr:
            _emit("think", f"{label}说明：" + _clip(narr, 160))
        if not new_code:
            truncated = _finish_reason(resp) == "length"
            last_problems = ["输出因长度上限被截断，请省略说明、直接输出完整的 ```python 代码块"] \
                if truncated else ["输出中未找到 python 代码块"]
            log.warning("AI %s第 %d 轮：%s（finish_reason=%s）",
                        label, rounds, last_problems[0], _finish_reason(resp))
        else:
            problems = sandbox.validate(new_code)
            if not problems:
                _emit("check", "AST 沙箱校验通过")
                log.info("AI %s完成：%d 行代码通过沙箱（%d 轮）", label,
                         len(new_code.splitlines()), rounds)
                return {"code": new_code, "params": _extract_params(new_code),
                        "rounds": rounds, "ok": True}
            last_problems = problems
            log.warning("AI %s第 %d 轮未过沙箱（%d 个问题）：%s", label, rounds,
                        len(problems), _clip("；".join(str(p) for p in problems[:3]), 240))
            _emit("fix", f"沙箱发现 {len(problems)} 个问题，继续{label}…")
        messages.append({"role": "user", "content": "仍有问题，请修复后重新输出完整代码块：\n- "
                         + "\n- ".join(str(p)[:200] for p in last_problems[:5])})
    log.error("AI %s失败：%d 轮仍未通过校验：%s", label, rounds,
              _clip("；".join(str(p) for p in last_problems[:3]), 240))
    raise RuntimeError(f"{config.AGENT_MAX_FIX_ROUNDS} 轮{label}仍未通过校验: "
                       + "; ".join(str(p)[:100] for p in last_problems[:3]))


def _extract_params(code: str) -> dict:
    """从生成的代码里安全提取 STRATEGY_PARAMS（在受限命名空间 exec）。"""
    import ast
    tree = ast.parse(code)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "STRATEGY_PARAMS":
                    try:
                        return ast.literal_eval(node.value)
                    except Exception:
                        return {}
    return {}
