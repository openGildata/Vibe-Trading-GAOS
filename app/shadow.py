"""影子账户（模拟盘）：把策略放到最新行情上逐日补跑。

复用回测引擎的真实撮合规则（T+1 / 涨跌停 / 停牌 / 佣金印花税滑点）：
- 注入账户现有持仓与现金
- 预填历史行情（策略 history() 可用，机制上防未来函数）
- 只运行「上次运行日之后」的交易日（可补跑多日）
- 运行后落库：现金 / 持仓 / 成交 / 净值曲线 / 策略模块级状态 / 交易日序号

策略的模块级状态（如轮动周期计数）随本次运行结果一并落库，下次补跑前还原，
使「逐日补跑 N 次」与「一次批量跑 N 天」等价。存不下的字段（如 DataFrame）
会被剔除并在 caveats 里点名披露，不会静默背离。
"""
import json as _json
import threading
import time
from datetime import date as _d, datetime as _dt, time as _t, timedelta, timezone as _tz

from . import config, data_service, db, logger, runner

log = logger.get("vibequant.shadow")

HIST_DAYS = 240          # 预填历史自然日（约 160 个交易日）
MAX_CATCHUP_DAYS = 120   # 单次补跑区间上限（自然日）

_BJ_TZ = _tz(timedelta(hours=8))     # 北京时钟：收盘判定不受部署时区影响
DATA_READY_BJ = _t(16, 0)            # 收盘后日线终值基本就绪的时点（北京时间）

# 账户级运行互斥：防止并发补跑同一账户导致成交重复/现金错乱
_running: set = set()
_running_mu = threading.Lock()


def is_running(aid: str) -> bool:
    with _running_mu:
        return aid in _running


def run_account(aid: str) -> dict:
    with _running_mu:
        if aid in _running:
            raise ValueError("该账户正在运行中，请稍候")
        _running.add(aid)
    try:
        return _run_account(aid)
    finally:
        with _running_mu:
            _running.discard(aid)


def _session_complete(d_str: str) -> bool:
    """该交易日是否已收盘且日线数据应已就绪。

    历史日期恒为 True；当日仅在北京时间 16:00 后为 True。盘中数据源可能返回
    当日「实时快照行」（close=盘中价），若纳入补跑会把盘中价当收盘价固化进
    净值曲线且 last_run 前移到当日，当晚收盘后重跑会被「已是最新」挡住、
    永远无法修正——这是日频净值曲线偶发缺当日点/点位失真的根因之一。
    """
    now_bj = _dt.now(_BJ_TZ)
    today_s = now_bj.strftime("%Y%m%d")
    if d_str < today_s:
        return True
    if d_str > today_s:
        return False
    return now_bj.time() >= DATA_READY_BJ


def latest_trade_date(prev: bool = False) -> str:
    """数据源最新交易日（YYYYMMDD，以沪深300日线日历为准）。

    prev=True 返回前一个交易日：新建账户用它作 last_run，
    首次运行即可用最新交易日行情完成建仓。
    日历为空说明数据源异常：显式报错而非兜底返回今天——
    否则新账户 last_run=今天，首跑永远「已是最新」，净值曲线无从生成。
    """
    end = _d.today()
    df = data_service.get_benchmark((end - timedelta(days=14)).strftime("%Y%m%d"),
                                    end.strftime("%Y%m%d"))
    dates = sorted({str(d) for d in df["date"]})
    if not dates:
        raise ValueError("行情日历获取失败：数据源未返回基准日线，请稍后重试")
    if prev and len(dates) >= 2:
        return dates[-2]
    return dates[-1]


def _run_account(aid: str) -> dict:
    t0 = time.time()
    acc = db.get_shadow(aid)
    if not acc:
        raise ValueError("影子盘不存在")
    if acc["status"] != "active":
        raise ValueError("账户已暂停，请先恢复")

    # ── 策略与待跑区间 ────────────────────────────────────────
    ver = db.get_version(acc["version_id"])
    if not ver:
        raise ValueError("绑定的策略版本不存在")
    # universe 直接读版本参数快照（不在主进程 exec 策略代码，执行全部在子进程）
    params = _json.loads(ver.get("params_json") or "{}")
    universe = [str(c) for c in (params.get("universe") or [])]
    if not universe:
        raise ValueError("STRATEGY_PARAMS.universe 为空")

    today = _d.today()
    last_run_raw = str(acc.get("last_run") or "")            # NULL 兜底：等价于全量待跑
    last = (_dt.strptime(last_run_raw, "%Y%m%d").date()
            if last_run_raw else today - timedelta(days=14))
    start = last + timedelta(days=1)
    if start > today:
        return {"ran": 0, "msg": "已是最新，无待补跑交易日"}
    if (today - start).days > MAX_CATCHUP_DAYS:
        raise ValueError(f"距上次运行超过 {MAX_CATCHUP_DAYS} 天，请删除后重建账户")
    start_s, end_s = start.strftime("%Y%m%d"), today.strftime("%Y%m%d")

    # 存量持仓代码也要取行情：换绑版本后不在新候选池的持仓需按最新价估值、可卖出
    positions_db = db.get_shadow_positions(aid)
    held_codes = [p["code"] for p in positions_db if int(p.get("shares") or 0) > 0]
    fetch_codes = list(dict.fromkeys(universe + held_codes))
    log.info("影子账户 %s 检查补跑区间 %s~%s（候选池 %d 只，池外持仓 %d 只）",
             aid, start_s, end_s, len(universe), len(fetch_codes) - len(universe))

    # ── 取数：历史预填 + 待跑区间一次拉齐（长区间走历史日线接口，
    #    避免超短区间被聚源返回实时快照表） ─────────────────────
    hist_start = (start - timedelta(days=HIST_DAYS)).strftime("%Y%m%d")
    bars: dict[str, dict[str, dict]] = {}
    meta: dict[str, dict] = {}
    for code in fetch_codes + [config.BENCHMARK]:
        rows = data_service.get_bars(code, hist_start, end_s,
                                     adjust="前复权").to_dict("records")
        bars[code] = {r["date"]: r for r in rows if r.get("close") == r.get("close")}
        if rows:
            nm = rows[0].get("name")
            if nm and str(nm).lower() not in ("nan", "none"):
                meta.setdefault(code, {})["name"] = str(nm)
    all_dates = sorted(bars[config.BENCHMARK])
    if not all_dates:
        raise ValueError("基准行情为空（数据源异常），请稍后重试")
    pending = [d for d in all_dates if d > last_run_raw]      # 游标之后的交易日
    dates = [d for d in pending if _session_complete(d)]      # 只跑已收盘的交易日
    if not dates:
        if pending:
            return {"ran": 0, "msg": "今日尚未收盘，收盘后（北京时间 16:00）再补跑当日行情"}
        return {"ran": 0, "msg": "已是最新，无待补跑交易日"}
    bench = {d: bars[config.BENCHMARK][d]["close"] for d in dates}
    # 证券简称补全（持仓名称展示 / ST 涨跌停判定），与回测 runner 同口径
    miss_name = [c for c in fetch_codes if bars.get(c)
                 and not (meta.get(c) or {}).get("name")]
    if miss_name:
        for c, nm in data_service.get_stock_names(miss_name).items():
            meta.setdefault(c, {})["name"] = nm
    log.info("影子账户 %s 待跑 %d 个交易日（%s~%s）",
             aid, len(dates), dates[0], dates[-1])

    # ── 策略常用因子（按需，与回测 runner 同口径） ────────────
    code_text = ver["code"]
    from . import mcp_client
    uses_val = mcp_client.api_available() and any(f in code_text for f in data_service.VAL_FIELDS)
    uses_fin = any(f in code_text for f in data_service.FIN_FIELDS)
    uses_ind = "industry" in code_text
    if uses_val or uses_ind:
        for code in universe:
            if uses_val:
                add = data_service.get_valuation(code, hist_start, dates[-1])
                for d, rec in add.items():
                    if d in bars.get(code, {}):
                        bars[code][d].update(rec)
            if uses_ind:
                ind = data_service.get_industry(code)
                if ind:
                    meta.setdefault(code, {})["industry"] = ind
    if uses_fin:
        for code in universe:
            fin = data_service.get_financial_history(code)
            eff = sorted(fin.keys())
            for d in list(bars.get(code, {}).keys()):
                i = _bisect_right(eff, d) - 1
                if i >= 0:
                    bars[code][d].update(fin[eff[i]])

    # ── 引擎执行：子进程隔离 + 超时（与回测同构，防策略死循环卡死服务） ──
    res = runner.run_in_subprocess(
        {"kind": "shadow", "code": ver["code"], "universe": universe, "bars": bars,
         "bench": bench, "dates": dates, "cash": float(acc["cash"]),
         "positions": positions_db, "meta": meta,
         "state": _json.loads(acc.get("state_json") or "null"),
         "day_index": int(acc.get("day_index") or 0)},
        timeout=config.SHADOW_RUN_TIMEOUT_SEC)
    equity = res["equity_curve"][-1]["equity"] if res["equity_curve"] else acc["cash"]
    log.info("影子账户 %s 完成：%d 个交易日，%d 笔成交，净值 %.2f（%.1fs）",
             aid, len(dates), len(res["trades"]), equity, time.time() - t0)
    for c in res.get("caveats", []):
        log.warning("影子账户 %s：%s", aid, c)

    # ── 落库（单事务：曲线/成交/持仓/现金/游标/策略状态要么全写入要么全不写） ──
    db.save_shadow_run(
        aid,
        [{"date": p["date"], "equity": p["equity"], "cash": p.get("cash", res["cash"])}
         for p in res["equity_curve"]],
        res["trades"], res["positions"], res["cash"], dates[-1],
        state_json=_json.dumps(res.get("state") or {}, ensure_ascii=False),
        day_index=int(res.get("day_index") or 0))
    return {"ran": len(dates), "from": dates[0], "to": dates[-1],
            "trades": len(res["trades"]), "equity": equity,
            "cash": res["cash"],
            "n_positions": len(res["positions"]),
            "caveats": res.get("caveats", []),
            "logs_tail": res.get("logs", [])[-8:]}


def _bisect_right(a, x):
    import bisect
    return bisect.bisect_right(a, x)
