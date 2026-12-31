"""子进程回测 runner：数据获取（缓存命中即不出网）→ 受限执行 → 指标计算。

必须为模块顶层函数（Windows spawn 可 pickle）。
app.main 顶层无副作用，子进程 re-import 安全。
"""
import bisect
import time

from . import config, data_service, logger, mcp_client, sandbox
from .engine.backtest import BacktestEngine
from .engine.metrics import compute

log = logger.get("vibequant.backtest")


def _load_strategy(code: str):
    """AST 校验后 exec 到受限命名空间，返回策略模块对象。"""
    problems = sandbox.validate(code)
    if problems:
        log.error("策略加载中止：沙箱校验未通过（%d 个问题，明细见 vibequant.sandbox）",
                  len(problems))
        raise ValueError("沙箱校验失败: " + "; ".join(problems[:5]))
    import types
    from .engine import sdk
    mod = types.ModuleType("user_strategy")
    # __builtins__ 必须在 exec 前就位：CPython 发现 globals 里没有它时会自动塞真 builtins，
    # 那样 eval/exec/open/type 全部可用，AST 白名单就成了唯一防线
    mod.__dict__.update({"__name__": "user_strategy",
                         "__builtins__": sandbox.safe_builtins()})
    # 注入下单函数（与 Agent Prompt 约定一致：无需 import 直接调用）
    mod.__dict__.update({k: getattr(sdk, k) for k in ("order_target_percent", "order_shares")})
    # 沙箱已做 AST 白名单 + 受限 builtins 双层校验，这里的 exec 只执行校验通过的代码
    exec(compile(code, "<strategy>", "exec"), mod.__dict__)
    if not hasattr(mod, "handle_bar"):
        raise ValueError("策略缺少 handle_bar")
    uni = (getattr(mod, "STRATEGY_PARAMS", {}) or {}).get("universe") or []
    log.info("策略加载通过：%d 行代码，候选池 %d 只", len(code.splitlines()), len(uni))
    return mod


def _caveats(universe: list[str], no_data: list[str], fetch_err: list[str],
             engine: BacktestEngine, metrics: dict) -> list[str]:
    """回测结果的口径提示：不改撮合计算，只讲清「这些数字为何偏乐观」。

    撮合层（费用/T+1/涨跌停/停牌/整手）已有逐笔对账测试兜底，可信；不可信的是
    喂给它的问题本身——候选池非时点、当日收盘既作信号又作成交价、基准不含分红。
    这些无法靠改引擎消除，只能显式披露，避免前端一个漂亮年化被当成预期收益。
    """
    out = [
        "候选池按策略生成当日的成分股/筛选结果固定，不是时点数据：用今天的名单回测过去，"
        "含幸存者偏差与选择偏差，区间越长年化被高估得越多。",
        "当日收盘价既是策略可见价也是成交价。只用 ctx.history()（截至昨日）出信号是可实现的；"
        "若策略改用 data[code].close 或 cross_section() 的当日值出信号，等于按已知结果下单，收益不可复现。",
    ]
    if metrics.get("bench_return") is not None:
        out.append("基准取不复权价格指数、不含分红，组合含分红再投资，超额收益口径偏乐观"
                   "（沪深300 股息率约 2~3%/年）。")
    if no_data:
        out.append(f"候选池 {len(universe)} 只中 {len(no_data)} 只区间内无行情，"
                   f"实际参与撮合 {len(universe) - len(no_data)} 只"
                   f"{'；另有标的取数异常已跳过' if fetch_err else ''}。")
    if engine._no_pct_days:
        out.append(f"{engine._no_pct_days} 个标的日缺昨收/涨跌幅依据，"
                   f"这些交易日的涨跌停拦截未生效（已放行）。")
    if engine._st_overridden:
        out.append(f"{len(engine._st_overridden)} 只标的证券简称含 ST，其历史 ST 身份无法逐日还原："
                   f"当日涨跌幅超过 5% 板的 {sum(engine._st_overridden.values())} 次下单决策已按"
                   f"板块口径判定，其余仍按 5% 近似拦截，涨跌停结果存在近似。")
    return out


def run_backtest(payload: dict) -> dict:
    """payload: {code, start, end, cash}；返回完整结果 dict（可 pickle）。"""
    t0 = time.time()
    code_text: str = payload["code"]
    start, end, cash = payload["start"], payload["end"], float(payload["cash"])
    benchmark = payload.get("benchmark") or config.BENCHMARK

    mod = _load_strategy(code_text)
    params = getattr(mod, "STRATEGY_PARAMS", {})
    universe = params.get("universe") or []
    if not universe:
        raise ValueError("STRATEGY_PARAMS.universe 为空")
    bad = [(str(c), mcp_client.untradeable_reason(str(c))) for c in universe]
    bad = [(c, why) for c, why in bad if why]
    if bad:
        # 沙箱已拦字面量 universe，这里兜底动态构造的情况：指数/可转债不可当股票撮合
        raise ValueError(f"候选池含不可交易标的 {'、'.join(c for c, _ in bad[:3])}：{bad[0][1]}")
    if len(universe) > config.MAX_UNIVERSE:
        raise ValueError(f"候选股票池 {len(universe)} 只超过上限 {config.MAX_UNIVERSE}，请精简标的")
    log.info("回测引擎：候选池 %d 只，区间 %s~%s，资金 %.0f，基准 %s",
             len(universe), start, end, cash, benchmark)

    # 取数：候选股票池 + 基准（基准同时是交易日历）；候选池并行拉取以缩短首取时间
    import concurrent.futures as _cf
    bars: dict[str, dict[str, dict]] = {}
    no_data: list[str] = []
    fetch_err: list[str] = []
    meta: dict[str, dict] = {}       # 静态属性（证券简称→ST 涨跌停判定等）

    def _fetch(code):
        try:
            return code, data_service.get_bars(code, start, end, adjust="前复权").to_dict("records"), None
        except Exception as e:                      # 单只查询失败/表结构异常：跳过，不拖垮整轮
            # 带上异常文案（截断）：MCPError 只给类型名会吞掉「密钥未配置 / 被拒 401 / 网络超时」根因
            return code, [], f"{type(e).__name__}: {' '.join(str(e).split())[:80]}"

    workers = max(1, min(len(universe), config.MCP_MAX_CONCURRENCY))
    with _cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for code, records, err in ex.map(mcp_client.in_ctx(_fetch), universe):   # 池线程不继承 contextvar
            bars[code] = {r["date"]: r for r in records}
            if records:
                nm = records[0].get("name")
                if nm and str(nm).lower() not in ("nan", "none"):
                    meta.setdefault(code, {})["name"] = str(nm)
            if not records:
                no_data.append(code)
            if err:
                fetch_err.append(f"{code}:{err}")
    if len(no_data) == len(universe):
        # 区分三种成因：查询真报错了（列异常/网络）vs 区间内本来就没有数据（未来日期、标的已退市）；
        # 全部标的都报错时根因在异常文案里（密钥未配置/被拒/网络超时），直接点名而非归为「无行情」
        if fetch_err and len(fetch_err) == len(universe):
            first_code, _, reason = fetch_err[0].partition(":")
            raise ValueError(f"候选池 {len(universe)} 只标的取数全部失败（{first_code} 等）：{reason.strip()}")
        detail = ("；查询异常：" + "; ".join(fetch_err[:5])) if fetch_err else \
                 ("；无任何查询异常，多为回测区间超出数据源已发布范围（如未来日期）"
                  "或标的代码已失效")
        raise ValueError(f"候选池 {len(universe)} 只标的在 {start}~{end} 内均无有效行情{detail}")
    if no_data:
        log.warning("候选池 %d 只区间内无行情：%s", len(no_data), "、".join(no_data[:5]))
    if fetch_err:
        log.warning("%d 只行情查询出现异常（已跳过）：%s", len(fetch_err), "; ".join(fetch_err[:3]))
    # 证券简称补全：行情表缺「证券简称」列时（具名接口不含该列），批量查询补齐
    # （名称用于前端持仓展示与 ST 涨跌停判定）
    miss_name = [c for c in universe if c not in no_data
                 and not (meta.get(c) or {}).get("name")]
    if miss_name:
        for c, nm in data_service.get_stock_names(miss_name).items():
            meta.setdefault(c, {})["name"] = nm
    # 策略常用因子（估值/财务/行业）：仅当策略代码引用了对应字段才拉取，避免无谓开销
    uses_val = mcp_client.api_available() and any(f in code_text for f in data_service.VAL_FIELDS)
    uses_fin = mcp_client.api_available() and any(f in code_text for f in data_service.FIN_FIELDS)
    uses_ind = mcp_client.api_available() and "industry" in code_text
    if uses_val or uses_fin or uses_ind:
        log.info("按需补充因子取数：估值=%s 财务=%s 行业=%s（候选池 %d 只）",
                 uses_val, uses_fin, uses_ind, len(universe))
        import concurrent.futures as _cf2

        def _augment(code):
            add = data_service.get_valuation(code, start, end) if uses_val else {}
            ind = data_service.get_industry(code) if uses_ind else ""
            return code, add, ind

        w2 = max(1, min(len(universe), config.MCP_MAX_CONCURRENCY))
        with _cf2.ThreadPoolExecutor(max_workers=w2) as ex2:
            for code, add, ind in ex2.map(mcp_client.in_ctx(_augment), universe):
                for d, rec in add.items():                 # 日频估值直接并入对应交易日
                    if d in bars[code]:
                        bars[code][d].update(rec)
                if ind:
                    meta.setdefault(code, {})["industry"] = ind
        if uses_fin:                                         # 财务按报告期+滞后期前向填充
            for code in universe:
                fin = data_service.get_financial_history(code)
                eff = sorted(fin.keys())
                for d in list(bars[code].keys()):
                    i = bisect.bisect_right(eff, d) - 1
                    if i >= 0:
                        bars[code][d].update(fin[eff[i]])

    bench_df = data_service.get_benchmark(start, end, code=benchmark)
    bench = {r["date"]: r["close"] for r in bench_df.to_dict("records") if r.get("close") == r.get("close")}
    dates = sorted(bench.keys())
    if not dates:
        raise ValueError("基准交易日历为空，请检查区间")

    log.info("撮合引擎启动：%d 个交易日 × %d 只候选（取数耗时 %.1fs）",
             len(dates), len(universe), time.time() - t0)
    engine = BacktestEngine(mod, universe, bars, bench, dates, cash, meta)
    result = engine.run()
    if result.get("error"):
        raise RuntimeError(result["error"])

    metrics = compute(result["equity_curve"], result["trades"], cash)
    metrics["universe"] = universe
    metrics["benchmark"] = benchmark
    metrics["caveats"] = _caveats(universe, no_data, fetch_err, engine, metrics)
    log.info("回测引擎完成：%d 个交易日，%d 笔成交，期末持仓 %d 只",
             len(result["equity_curve"]), len(result["trades"]),
             len(result.get("final_positions") or []))
    if no_data:
        metrics["no_data_universe"] = no_data
    if fetch_err:
        metrics["fetch_errors"] = fetch_err
    if result["logs"]:
        metrics["engine_logs_tail"] = result["logs"][-10:]
    return {"metrics": metrics, "equity_curve": result["equity_curve"],
            "trades": result["trades"],
            "position_snapshots": result["position_snapshots"],
            "final_positions": result.get("final_positions") or [],
            "duration_sec": round(time.time() - t0, 1)}


# ── 影子盘执行核心（子进程内调用） ────────────────────────────
def run_shadow_core(payload: dict) -> dict:
    """影子盘引擎执行核心：加载策略 → 注入账户现金/持仓 → 预填历史 → 跑待补交易日。

    payload（主进程取好数据后传入，均可 pickle）：
      {code, universe, bars, bench, dates, cash, positions, meta, state, day_index}
    返回：{trades, equity_curve, cash, positions(期末), logs_tail, state, day_index}

    state / day_index 让模块级状态与交易日序号跨补跑续接：_load_strategy 每次都
    新建模块重新 exec，不还原的话自增计数器每跑一次归零，「5 日调仓」退化成每日调仓。
    """
    mod = _load_strategy(payload["code"])
    from .engine.backtest import BacktestEngine
    from .engine.sdk import Position
    universe, bars, dates = payload["universe"], payload["bars"], payload["dates"]
    state_names = sandbox.module_state_names(payload["code"])
    sandbox.restore_state(mod, payload.get("state"), state_names)
    held = payload.get("positions") or []
    # 换绑版本后不在新候选池的存量持仓：作为 extra_codes 注入（可估值可卖出，不进横截面）
    extra = sorted({p["code"] for p in held if p["code"] not in set(universe)})
    log.info("影子盘引擎启动：%d 个待跑交易日 × %d 只候选，注入持仓 %d 只（池外 %d），现金 %.0f",
             len(dates), len(universe), len(held), len(extra), float(payload["cash"]))
    eng = BacktestEngine(mod, universe, bars, payload["bench"], dates,
                         payload["cash"], payload.get("meta") or {}, extra_codes=extra)
    eng.portfolio.cash = float(payload["cash"])
    eng.day_index_base = int(payload.get("day_index") or 0)
    for p in held:
        eng.portfolio.positions[p["code"]] = Position(
            shares=int(p["shares"]), avg_cost=float(p["avg_cost"]), last_buy_date="")
    for code in universe + extra:                        # history() 预填（防未来函数）
        rows = [bars[code][d] for d in sorted(bars.get(code, {})) if d < dates[0]]
        eng._hist[code] = rows
        if rows:                                         # 估值口径同步播种：待跑区间内
            eng._last_close[code] = rows[-1]["close"]    # 停牌的存量持仓按最近收盘价
    result = eng.run()
    if result.get("error"):
        raise RuntimeError(result["error"])
    # 出错时上面已抛出 → 状态不落库、游标不前进，下次补跑从同一原点重跑
    state_out, dropped = sandbox.snapshot_state(mod, state_names)
    positions = []
    for code, p in eng.portfolio.positions.items():
        if p.shares > 0:
            last = eng.last_price(code)
            positions.append({"code": code,
                              "name": (eng.meta.get(code) or {}).get("name", ""),
                              "shares": p.shares, "avg_cost": p.avg_cost,
                              "price": last if last is not None else p.avg_cost})
    caveats = []
    if dropped:
        caveats.append(
            f"策略的模块级状态字段 {'、'.join(dropped)} 无法序列化保存，每次补跑都会从初值"
            f"重启：影子盘的调仓节奏/累计计数会与同区间的批量回测背离。"
            f"改用 ctx.day_index 等确定性口径推导，或只存 JSON 可表示的值。")
    return {"trades": result["trades"], "equity_curve": result["equity_curve"],
            "cash": eng.portfolio.cash, "positions": positions,
            "logs": result.get("logs", []),
            "state": state_out, "state_dropped": dropped, "caveats": caveats,
            "day_index": eng.day_index_base + len(dates)}


# ── 进程隔离执行（超时 terminate） ─────────────────────────────
def run_in_subprocess(payload: dict, timeout: int | None = None) -> dict:
    import multiprocessing as mp
    import queue as _queue
    kind = "影子盘" if payload.get("kind") == "shadow" else "回测"
    timeout = timeout or config.BACKTEST_TIMEOUT_SEC
    tok = payload.get("mcp_token") or mcp_client.current_token()
    if tok:                                   # 子进程取数沿用发起用户的问数密钥（无则通用）
        payload = {**payload, "mcp_token": tok}
    ctx = mp.get_context("spawn")
    q: mp.Queue = ctx.Queue()
    p = ctx.Process(target=_worker, args=(payload, q), daemon=True)
    p.start()
    log.info("%s 子进程已启动（pid=%s，超时 %ds）", kind, p.pid, timeout)
    # 关键：先消费队列再 join——若先 join，父进程等子进程退出、子进程 feeder 线程
    # 等父进程读取管道（结果大于管道缓冲时），双方互等即死锁，直至超时误报。
    deadline = time.time() + timeout
    item = None
    while True:
        try:
            item = q.get(timeout=0.5)
            break
        except _queue.Empty:
            if not p.is_alive():                     # 进程已退出，队列不会再有新数据
                try:
                    item = q.get_nowait()
                    break
                except _queue.Empty:
                    p.join(5)
                    log.error("%s 子进程（pid=%s）异常退出且无返回码，exitcode=%s",
                              kind, p.pid, p.exitcode)
                    raise RuntimeError("子进程异常退出（无返回）")
            if time.time() > deadline:
                p.terminate()
                p.join(5)
                log.error("%s 子进程（pid=%s）超过 %ds 未返回，已强制终止", kind, p.pid, timeout)
                raise TimeoutError(f"{kind}超时（>{timeout}s），已终止")
    p.join(10)                                       # 结果已取出，管道已排空，可快速回收
    if item.get("ok"):
        data = item.get("data") or {}
        log.info("%s 子进程（pid=%s）正常返回%s", kind, p.pid,
                 f"，耗时 {data['duration_sec']}s" if data.get("duration_sec") else "")
        return data
    log.error("%s 子进程（pid=%s）返回失败：%s", kind, p.pid,
              " ".join(str(item.get("error", "未知错误")).split())[:300])
    raise RuntimeError(item.get("error", "未知错误"))


def _worker(payload, q):
    logger.setup()                    # spawn 子进程独立配置日志（幂等）
    mcp_client.use_token(payload.get("mcp_token", ""))   # 子进程取数沿用发起用户的问数密钥
    is_shadow = payload.get("kind") == "shadow"
    wlog = logger.get("vibequant.shadow" if is_shadow else "vibequant.backtest")
    try:
        if is_shadow:                                 # 影子盘：主进程取数，此处只跑引擎
            data = run_shadow_core(payload)
        else:
            data = run_backtest(payload)
        q.put({"ok": True, "data": data})
    except Exception as e:
        wlog.exception("回测子进程异常退出")
        q.put({"ok": False, "error": f"{type(e).__name__}: {e}"})
