"""香农风险管理客户端：ShannonAnalyze MCP（聚源网关，Streamable HTTP JSON-RPC）。

三个风险诊断场景（intent 分发）：
- portfolio_diagnosis：持仓因子暴露 / 风险分 / 快照风险拆解
- market_style：因子环境 / 市场风险分布（风格判读方向参照）
- stress_test：极端情景压力测试

服务地址通过 config.toml 的 `[data].shannon_url` 配置（未配置 = 功能未开通）。
"""
import json
import threading
import time

import httpx

from . import config, logger, mcp_client

log = logger.get("vibequant.shannon")


class ShannonError(RuntimeError):
    pass


_sem = threading.Semaphore(2)          # 分析服务偏重，并发收敛
_id_seq = 0
_id_lock = threading.Lock()


def _next_id() -> int:
    global _id_seq
    with _id_lock:
        _id_seq += 1
        return _id_seq


def available() -> bool:
    """是否配置了香农风险管理服务地址。"""
    return bool(config.SHANNON_URL)


def _post(arguments: dict, timeout: float = 120.0, retries: int = 2) -> dict:
    """tools/call ShannonAnalyze → 响应 envelope（顶层 status/data/meta/warnings/error）。"""
    if not available():
        raise ShannonError("未配置香农风险管理服务（config.toml 的 [data].shannon_url），诊断功能未开通")
    intent = arguments.get("intent", "?")
    url = mcp_client._apply_token(config.SHANNON_URL,
                                  mcp_client.current_token() or config.SHANNON_TOKEN)
    payload = {"jsonrpc": "2.0", "id": _next_id(), "method": "tools/call",
               "params": {"name": config.SHANNON_TOOL, "arguments": arguments}}
    log.debug("ShannonAnalyze.%s 请求开始（universe=%s，超时 %.0fs，重试上限 %d）",
              intent, arguments.get("universe", "?"), timeout, retries)
    t0 = time.time()
    last = None
    for attempt in range(retries):
        try:
            with _sem:
                r = httpx.post(url, json=payload,
                               headers={"Content-Type": "application/json",
                                        "Accept": "application/json, text/event-stream"},
                               timeout=timeout, trust_env=False)
            break
        except (httpx.TimeoutException, httpx.ConnectError) as e:
            last = e
            r = None
            log.warning("ShannonAnalyze.%s 网络异常（第 %d 次）：%s",
                        intent, attempt + 1, type(e).__name__)
            time.sleep(1.5 * (attempt + 1))
    if r is None:
        raise ShannonError(f"香农风险管理服务网络超时（重试 {retries} 次）: {type(last).__name__}")
    if r.status_code != 200:
        log.warning("ShannonAnalyze.%s HTTP %s：%s", intent, r.status_code, r.text[:160])
        raise ShannonError(f"香农风险管理服务 HTTP {r.status_code}: {r.text[:200]}")
    text = r.text                                  # 兼容 SSE 包装
    if text.startswith("event:") or text.startswith("data:"):
        text = "\n".join(ln[5:] for ln in text.splitlines() if ln.startswith("data:"))
    resp = json.loads(text)
    if resp.get("error"):
        code = resp["error"].get("code")
        msg = resp["error"].get("message", "")
        log.warning("ShannonAnalyze.%s JSON-RPC 错误 %s：%s", intent, code, msg[:160])
        if code == -32601:
            raise ShannonError(f"香农风险管理服务未授权或工具不可用（检查 token 权限）: {msg[:160]}")
        raise ShannonError(f"香农风险管理服务 JSON-RPC 错误: {msg[:200]}")
    content = (resp.get("result") or {}).get("content") or []
    if not content:
        raise ShannonError("香农风险管理服务返回空内容")
    try:
        envelope = json.loads(content[0].get("text", "{}"))
    except json.JSONDecodeError as e:
        raise ShannonError(f"香农风险管理服务返回非 JSON: {e}") from e
    log.info("ShannonAnalyze.%s → %s（%.1fs，warnings=%d）", intent,
             envelope.get("status"), time.time() - t0,
             len(envelope.get("warnings") or []))
    return envelope


def _check(envelope: dict, scene: str) -> dict:
    """顶层校验：status / error，失败抛 ShannonError。"""
    status = envelope.get("status")
    if status == "failed":
        err = envelope.get("error") or {}
        details = "; ".join(d.get("message", "") for d in (err.get("details") or [])[:3])
        raise ShannonError(f"{scene} 失败: {err.get('message', '未知错误')}"
                           + (f"（{details}）" if details else ""))
    if status not in ("completed", "queued", "running"):
        raise ShannonError(f"{scene} 状态异常: {status}")
    return envelope


# ── 四个分析场景 ──────────────────────────────────────────────
def catalog() -> dict:
    """能力发现：universes / factors / limits（探活 + 日期覆盖校验用）。"""
    return _check(_post({"intent": "catalog"}), "能力查询")


def portfolio_diagnosis(date: str, positions: list, universe: str = "all") -> dict:
    """持仓诊断。positions: [{"date": ISO, "holdings": [{"code","weight"}]}]，date 必须等于某快照日。"""
    return _check(_post({"intent": "portfolio_diagnosis", "universe": universe,
                         "date": date, "positions": positions}), "持仓诊断")


def market_style(start: str, end: str, universe: str = "all") -> dict:
    """市场风格/因子环境（start/end 均为 ISO 日期）。"""
    return _check(_post({"intent": "market_style", "universe": universe,
                         "start_date": start, "end_date": end}), "市场风格")


def stress_test(date: str, positions: list, universe: str = "all") -> dict:
    """极端情景压力测试。positions 约束同 portfolio_diagnosis。"""
    return _check(_post({"intent": "stress_test", "universe": universe,
                         "date": date, "positions": positions}), "压力测试")


# ── 结果精简（存库给前端摘要用；完整响应进 HTML 报告） ─────────
def summarize(diag: dict, style: dict, stress: dict) -> dict:
    """从三份 envelope 提取前端摘要字段（人话、小而全）。"""
    out: dict = {"warnings": []}
    d = diag.get("data") or {}
    summ = d.get("summary") or {}
    out["risk_score"] = summ.get("portfolio_risk_score")
    profile = summ.get("style_profile") or []
    # 风格标签：取绝对暴露最大的 3 个因子
    ranked = sorted(profile, key=lambda p: abs(p.get("exposure") or 0), reverse=True)
    out["style_tags"] = [
        {"factor": p.get("factor"), "exposure": p.get("exposure"),
         "positioning": p.get("positioning")}
        for p in ranked[:3]
    ]
    ra = d.get("risk_attribution") or {}
    total = ra.get("total_risk")
    if total:
        fr, sr = ra.get("factor_risk"), ra.get("specific_risk")
        # 风险分解为方差可加（σ² 占比），标准差不可加
        t2 = total * total
        out["risk_split"] = {
            "total_risk": total,
            "factor_risk": fr,
            "specific_risk": sr,
            "factor_pct": round(((fr or 0) ** 2) / t2 * 100, 1) if t2 else None,
            "specific_pct": round(((sr or 0) ** 2) / t2 * 100, 1) if t2 else None,
        }
    out["missing"] = d.get("missing") or []
    out["factor_coverage"] = (diag.get("meta") or {}).get("factor_coverage")

    # 压力测试：最坏情景（按 total_loss 升序，跳过 unavailable）
    s = stress.get("data") or {}
    rows = [x for x in (s.get("summary") or []) if x.get("total_loss") is not None]
    if rows:
        worst = min(rows, key=lambda x: x["total_loss"])
        # 合理性护栏：|loss|>50% 或与基准背离>30pp 标记待核验
        flag = abs(worst["total_loss"]) > 0.5
        bl = worst.get("benchmark_total_loss")
        if bl is not None and abs(worst["total_loss"] - bl) > 0.30:
            flag = True
        out["worst_scenario"] = {
            "name": worst.get("name"), "type": worst.get("type"),
            "total_loss": worst.get("total_loss"),
            "max_drawdown": worst.get("max_drawdown"),
            "benchmark_total_loss": bl,
            "needs_verify": flag,
        }
        out["scenario_count"] = len(rows)
        # 全情景极值区间
        losses = [x["total_loss"] for x in rows]
        out["loss_range"] = [min(losses), max(losses)]

    # 市场风险分布参照
    rsec = ((style.get("data") or {}).get("risk") or {})
    if rsec.get("summary"):
        out["market_risk"] = {"median": rsec["summary"].get("median"),
                              "mean": rsec["summary"].get("mean")}

    for env in (diag, style, stress):
        out["warnings"] += [w.get("message", str(w)) if isinstance(w, dict) else str(w)
                            for w in (env.get("warnings") or [])]
    out["warnings"] = out["warnings"][:10]
    return out
