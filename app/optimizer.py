"""策略参数寻优（optimizer）：同区间、同资金、同基准下扰动 STRATEGY_PARAMS，回测择优。

为什么用「邻域参数寻优」而不是让 LLM 重写代码：
- 确定性、可复现、零 LLM 依赖（未配置模型密钥的部署同样能优化）；
- 只改参数字面量，策略骨架一字不动，不会把已通过的沙箱校验改坏；
- 每个候选都在同一区间重跑回测，提升与否可量化对比，不靠模型嘴上说好看。

「曲线更好看」的量化定义见 score()：年化收益为主，叠加回撤惩罚与
夏普/卡玛风险调整，并强制成交笔数与样本长度下限——否则「买入不动」
「整段空仓」也能画出很顺的曲线，但那不是有效优化。
"""
from __future__ import annotations

import pprint
import re
import time
from typing import Any, Callable

from . import config, logger, sandbox

MIN_TRADES = 5              # 成交笔数下限：低于此视为「几乎不交易」，不参与择优
MIN_DAYS = 20               # 样本交易日下限：太短的评分不可信
IMPROVE_MARGIN = 0.5        # 相对基线的最小提升分，滤掉噪声级“假优化”
MAX_TRIALS_CAP = 10         # 单次优化最多评估的候选数
TRIAL_TIMEOUT_SEC = min(180, config.BACKTEST_TIMEOUT_SEC)   # 单个候选的回测超时
OPT_BUDGET_SEC = 600        # 整轮寻优的时间预算：到点按已完成的候选择优，不留无限等待

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# ── 可调参数识别与候选生成 ─────────────────────────────────────
def tunable(params: dict | None) -> list[str]:
    """数值型标量参数才可寻优（universe/开关/字符串等跳过）。"""
    out = []
    for k, v in (params or {}).items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        if not _IDENT.match(str(k)):
            continue
        out.append(str(k))
    return out


def _suffix(key: str) -> str:
    """short_window / long_window 归到同一后缀组 window，用于保持参数间大小关系。"""
    return key.rsplit("_", 1)[-1] if "_" in key else key


def _keeps_order(base: dict, cand: dict) -> bool:
    """同后缀组内原有的大小关系不得被打破（如短均线必须仍短于长均线）。"""
    groups: dict[str, list[str]] = {}
    for k in tunable(base):
        groups.setdefault(_suffix(k), []).append(k)
    for keys in groups.values():
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                if base[a] < base[b] and cand[a] >= cand[b]:
                    return False
                if base[a] > base[b] and cand[a] <= cand[b]:
                    return False
    return True


def _in_range(v: Any) -> bool:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    if isinstance(v, int):
        return 1 <= v <= 250                       # 窗口/根数类参数：1 到一年交易日数
    if 0 < abs(v) <= 1:
        return 0.001 <= v <= 1.0                    # 比例类参数（仓位、阈值）
    return 0.01 <= abs(v) <= 1000


def _neighbours(cur: Any) -> list[Any]:
    """单参数邻域：先小步微调，再按比例放缩，int 保持 int。"""
    if isinstance(cur, int):
        raw = [cur - 1, cur + 1, cur - 2, cur + 2,
               round(cur * 0.75), round(cur * 1.5), cur // 2, cur * 2]
        seen, out = set(), []
        for v in raw:
            v = int(v)
            if v in seen:
                continue
            seen.add(v)
            out.append(v)
        return out
    return [cur * f for f in (0.75, 1.25, 0.5, 1.5, 2.0, 0.25)]


def variants(params: dict, max_trials: int = 6) -> list[tuple[str, dict, dict]]:
    """生成候选：逐参数轮转取样，保证前几枪就覆盖不同旋钮而不是同一旋钮的邻居。

    返回 [(标签, 变体参数, 变更明细 {key: [原值, 新值]})]
    """
    keys = tunable(params)
    buckets: dict[str, list[Any]] = {}
    for k in keys:
        cur = params[k]
        vals = [v for v in _neighbours(cur) if v != cur and _in_range(v)]
        vals.sort(key=lambda v: abs(v - cur) / (abs(cur) or 1))   # 由近及远
        buckets[k] = vals
    out: list[tuple[str, dict, dict]] = []
    used = {k: 0 for k in keys}
    while len(out) < max_trials:
        picked = False
        for k in keys:
            i = used[k]
            if i >= len(buckets[k]):
                continue
            v = buckets[k][i]
            used[k] = i + 1
            cand = dict(params)
            cand[k] = round(v, 6) if isinstance(v, float) else v
            if not _keeps_order(params, cand):
                continue
            label = f"{k} {params[k]}→{cand[k]}"
            out.append((label, cand, {k: [params[k], cand[k]]}))
            picked = True
            if len(out) >= max_trials:
                break
        if not picked:
            break
    return out


# ── 参数回写：只替换 STRATEGY_PARAMS 字面量，其余代码原样保留 ────
def _match_brace(code: str, start: int) -> int:
    """从 '{' 起做括号配对（跳过字符串字面量），返回配对的 '}' 之后的下标。"""
    depth, i, quote, esc = 0, start, None, False
    while i < len(code):
        c = code[i]
        if quote:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise RuntimeError("STRATEGY_PARAMS 字典括号不配对，代码可能已被截断")


def apply_params(code: str, params: dict) -> str:
    m = re.search(r"(?m)^([ \t]*)STRATEGY_PARAMS[ \t]*=[ \t]*\{", code)
    if not m:
        raise RuntimeError("策略代码里没有可改写的 STRATEGY_PARAMS 字面量，请改用「迭代」调整结构")
    indent, start = m.group(1), code.index("{", m.start())
    end = _match_brace(code, start)
    lit = pprint.pformat(params, width=100, sort_dicts=False)
    if indent:
        lit = lit.replace("\n", "\n" + indent)
    return code[:start] + lit + code[end:]


# ── 评分：把“更好看”落成一个可比较的数 ───────────────────────────
def score(m: dict | None) -> float | None:
    """年化 + 回撤惩罚 + 夏普/卡玛风险调整 + 胜率偏移；样本不足或空转返回 None。"""
    if not m or m.get("error"):
        return None
    ar, dd = m.get("annual_return"), m.get("max_drawdown")
    sh, ca, wr = m.get("sharpe"), m.get("calmar"), m.get("win_rate")
    nt, nd = m.get("n_trades"), m.get("n_days")
    if ar is None or nt is None or nd is None:
        return None
    if nt < MIN_TRADES or nd < MIN_DAYS:
        return None
    s = (ar + 0.8 * (dd or 0.0) + 6.0 * (sh or 0.0) + 3.0 * (ca or 0.0)
         + 0.2 * ((wr if wr is not None else 50.0) - 50.0))
    return round(s, 3)


def brief(m: dict | None) -> dict:
    """给前端/日志用的关键指标切片，避免整包 metrics 传来传去。"""
    m = m or {}
    return {k: m.get(k) for k in ("total_return", "annual_return", "max_drawdown",
                                  "sharpe", "calmar", "win_rate", "n_trades",
                                  "n_days", "excess_return", "bench_return",
                                  "final_equity")}


def caveat(n_cands: int, n_valid: int, base_score: float | None,
           best_score: float | None = None) -> str:
    """寻优结果的过拟合风险标注：随结果落库并在前端展示。

    择优口径本身没有样本外验证，必须把「提升是在同一份数据上量出来的」讲清楚，
    否则前端一个「评分 3.2 → 5.8」的对比会被读成策略真的变好了。
    """
    head = ("同区间样本内择优：全部候选都在与基线完全相同的区间、资金、基准上重跑，"
            "按 score() 取最高者，未做训练/验证切分或滚动外验证。")
    if base_score is None:
        return head + "基线样本不足，本轮未产生可比结论。"
    pick = (f"本轮评估 {n_cands} 个候选、{n_valid} 个有效，取其中最高分"
            f"（基线 {base_score:.2f}）——「N 个里挑最好」本身会系统性高估未来表现，"
            f"候选越多、区间越短，高估越严重。"
            if n_valid else f"本轮评估 {n_cands} 个候选，无有效候选可比。")
    gain = (f"所示提升（+{best_score - base_score:.2f}）同样是在这份数据上量得的。"
            if best_score is not None else "")
    return (f"{head}{pick}{gain}实盘或影子盘前请自行做滚动外验证/"
            f"换一段区间复跑，别把该提升当作预期收益。")


# ── 寻优主流程 ────────────────────────────────────────────────
def optimize(code: str, params: dict, base_metrics: dict, window: tuple[str, str],
             cash: float, benchmark: str, emit: Callable[[str, str], None] | None = None,
             max_trials: int = MAX_TRIALS_CAP) -> dict:
    """逐个回测候选参数，返回基线/全部试验/胜出者。不写库，交给调用方决定。"""
    olog = logger.get("vibequant.optimize")
    emit = emit or (lambda kind, text: None)
    start, end = window
    base_score = score(base_metrics)
    out: dict[str, Any] = {"base": {"params": params, "metrics": brief(base_metrics),
                                    "score": base_score},
                           "trials": [], "best": None, "code": None, "params": None,
                           "reason": "", "caveat": ""}
    if base_score is None:
        out["reason"] = "基线回测指标不足（成交过少或样本过短），无法比较优化效果"
        out["caveat"] = caveat(0, 0, None)
        emit("warn", out["reason"])
        return out

    cands = variants(params, min(max_trials, MAX_TRIALS_CAP))
    if not cands:
        out["reason"] = "该策略没有可优化的数值参数（或参数已到边界），可改用「迭代」调整策略结构"
        out["caveat"] = caveat(0, 0, base_score)
        emit("warn", out["reason"])
        return out

    emit("info", f"基线评分 {base_score}（年化 {base_metrics.get('annual_return')}% · "
                 f"回撤 {base_metrics.get('max_drawdown')}% · 夏普 {base_metrics.get('sharpe')}）"
                 f"，开始邻域优化：{len(cands)} 个候选，区间与资金保持不变")
    deadline = time.monotonic() + OPT_BUDGET_SEC
    for i, (label, cand, changes) in enumerate(cands, 1):
        if time.monotonic() > deadline:
            emit("warn", f"已达整轮时间预算 {OPT_BUDGET_SEC}s，按已完成的 {len(out['trials'])} 个候选择优")
            break
        trial: dict[str, Any] = {"label": label, "changes": changes, "params": cand,
                                 "ok": False, "score": None, "metrics": {}}
        try:
            new_code = apply_params(code, cand)
            problems = sandbox.validate(new_code)
            if problems:
                trial["error"] = "沙箱校验未通过：" + "；".join(problems[:3])
                emit("warn", f"候选 {i}/{len(cands)} {label} → {trial['error']}")
                out["trials"].append(trial)
                continue
            from . import runner        # 延迟导入：runner 顶层会拉起子进程相关依赖
            res = runner.run_in_subprocess({"code": new_code, "start": start, "end": end,
                                            "cash": cash, "benchmark": benchmark},
                                           timeout=TRIAL_TIMEOUT_SEC)
        except Exception as e:
            trial["error"] = f"{type(e).__name__}: {e}"
            emit("warn", f"候选 {i}/{len(cands)} {label} → 回测失败：{trial['error'][:160]}")
            out["trials"].append(trial)
            continue

        m = res.get("metrics") or {}
        s = score(m)
        trial.update(metrics=brief(m), full_metrics=m, score=s, ok=s is not None,
                     duration_sec=res.get("duration_sec"),
                     equity_curve=res.get("equity_curve") or [],
                     position_snapshots=res.get("position_snapshots") or [],
                     trades=res.get("trades") or [],
                     final_positions=res.get("final_positions") or [],
                     code=new_code)
        if s is None:
            emit("info", f"候选 {i}/{len(cands)} {label} → 成交 {m.get('n_trades')} 笔 / "
                         f"{m.get('n_days')} 交易日，样本不足，不计入择优")
        else:
            emit("check", f"候选 {i}/{len(cands)} {label} → 年化 {m.get('annual_return')}% · "
                          f"回撤 {m.get('max_drawdown')}% · 夏普 {m.get('sharpe')} · "
                          f"评分 {s}（较基线 {s - base_score:+.2f}）")
        out["trials"].append(trial)
        olog.info("候选 %s %s 评分 %s", label, trial["metrics"].get("annual_return"), s)

    valid = [t for t in out["trials"] if t.get("ok")]
    if not valid:
        out["reason"] = "全部候选均未通过有效性检查（成交过少、样本过短或回测失败）"
        out["caveat"] = caveat(len(out["trials"]), 0, base_score)
        emit("warn", out["reason"])
        return out
    best = max(valid, key=lambda t: t["score"])
    # 时间预算截断时 trials 数少于候选数，按实际评估数披露
    out["caveat"] = caveat(len(out["trials"]), len(valid), base_score, best["score"])
    emit("warn", out["caveat"])
    out["best"] = {k: best[k] for k in ("label", "changes", "params", "score", "metrics",
                                        "full_metrics", "duration_sec", "equity_curve",
                                        "trades", "position_snapshots",
                                        "final_positions", "code")}
    if best["score"] < base_score + IMPROVE_MARGIN:
        out["reason"] = (f"最优候选 {best['label']} 评分 {best['score']}，"
                         f"未超过基线 {base_score} 的有效提升门槛，保持原版本")
        out["best"]["improved"] = False
        emit("info", out["reason"])
        return out
    out["best"]["improved"] = True
    out["code"], out["params"] = best["code"], best["params"]
    emit("done", f"胜出候选 {best['label']}：评分 {best['score']}（基线 {base_score}，"
                 f"+{best['score'] - base_score:.2f}）")
    return out
