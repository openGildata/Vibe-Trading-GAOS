"""job 终态兜底 + 寻优胜出分支回归。

缺陷现场（2026-11-16 用户报告「寻优跑到最后卡住」）：
1. optimizer.optimize 的 out["best"] 键投影漏了 position_snapshots，
   _opt_task 落库时 best["position_snapshots"] 抛 KeyError——凡有胜出候选
   （过提升门槛）的寻优必崩；无提升分支不取该键，所以「有时候」才卡。
2. 线程 wrappers 原先只有 finally 释放信号量，异常只打到控制台 stderr，
   job 永远 running → 前端按 2.5s 间隔轮询到上限（看起来像无限重复请求）。
兜底测试用 mock 注入后处理异常验证 job 必达终态；胜出分支测试只 mock 子进程
回测、走真实 optimizer，防止投影键清单与消费方再次脱节（此前 mock 把整个
optimize 返回 best=None，胜出分支从未被覆盖）。
"""
import time
from unittest import mock

import pytest

from app import jobs


def wait_terminal(jid: str, timeout: float = 8.0) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = jobs.get(jid)
        if j and j["status"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError(f"job {jid} 未在 {timeout}s 内进入终态：{jobs.get(jid)}")


@pytest.fixture
def llm_key():
    from app import config
    old = config.LLM_API_KEY
    config.LLM_API_KEY = "test-key"
    yield
    config.LLM_API_KEY = old


def _strategy_with_done_run(user):
    from app import db
    sid = db.create_strategy("兜底回归", "双均线", owner_id=user["uid"])
    v = db.save_version(sid, "code", {"fast": 10}, "ai")
    rid = db.create_run(v["version_id"], sid, "20240101", "20240630", 1000000,
                        {"benchmark": "000300.SH"})
    db.set_run_status(rid, "done", metrics={"total_return": 10.0})
    return sid, v, rid


def test_optimize_postprocess_failure_marks_job_failed(api, user):
    from app import db, optimizer
    sid, _, _ = _strategy_with_done_run(user)
    res = {"trials": [], "best": None, "base": {"score": 1.0, "metrics": {}},
           "reason": "无提升", "caveat": ""}
    with mock.patch.object(optimizer, "optimize", return_value=res), \
         mock.patch.object(db, "append_gen_trace",
                           side_effect=RuntimeError("database is locked")):
        r = api.post(f"/api/strategies/{sid}/optimize", headers=user["headers"])
        assert r.status_code == 200
        j = wait_terminal(r.json()["job_id"])
        assert j["status"] == "failed"
        assert "database is locked" in (j["error"] or "")
        # 信号量必须释放：否则后续寻优永远 409
        r2 = api.post(f"/api/strategies/{sid}/optimize", headers=user["headers"])
        assert r2.status_code == 200
        wait_terminal(r2.json()["job_id"])


def test_generate_postprocess_failure_marks_job_failed(api, user, llm_key):
    from app import agent, db
    with mock.patch.object(agent, "generate_strategy",
                           return_value={"code": "c", "params": {}, "rounds": 1}), \
         mock.patch.object(db, "create_strategy",
                           side_effect=RuntimeError("database is locked")):
        r = api.post("/api/generate", json={"prompt": "双均线"}, headers=user["headers"])
        assert r.status_code == 200
        j = wait_terminal(r.json()["job_id"])
        assert j["status"] == "failed"
        assert "database is locked" in (j["error"] or "")


def test_generate_uses_ai_summarized_name(api, user, llm_key):
    from app import agent, db
    with mock.patch.object(agent, "generate_strategy",
                           return_value={"code": "c", "params": {}, "rounds": 1,
                                         "name": "茅台双均线5/20"}), \
         mock.patch.object(db, "create_strategy", wraps=db.create_strategy) as cs:
        r = api.post("/api/generate", json={"prompt": "贵州茅台双均线轮动策略"},
                     headers=user["headers"])
        assert r.status_code == 200
        j = wait_terminal(r.json()["job_id"])
        assert j["status"] == "done"
        assert cs.call_args[0][0] == "茅台双均线5/20"
        assert j["result"]["name"] == "茅台双均线5/20"
        sid = j["result"]["strategy_id"]
        assert db.strategy_detail(sid)["strategy"]["name"] == "茅台双均线5/20"


def test_generate_name_fallback_to_prompt_clip(api, user, llm_key):
    from app import agent, db
    long_prompt = "策" * 80
    with mock.patch.object(agent, "generate_strategy",
                           return_value={"code": "c", "params": {}, "rounds": 1}), \
         mock.patch.object(db, "create_strategy", wraps=db.create_strategy) as cs:
        r = api.post("/api/generate", json={"prompt": long_prompt},
                     headers=user["headers"])
        assert r.status_code == 200
        j = wait_terminal(r.json()["job_id"])
        assert j["status"] == "done"
        assert cs.call_args[0][0] == long_prompt[:60]


def test_iterate_postprocess_failure_marks_job_failed(api, user, llm_key):
    from app import agent, db
    sid, _, _ = _strategy_with_done_run(user)
    with mock.patch.object(agent, "refine_strategy",
                           return_value={"code": "c2", "params": {}, "rounds": 1}), \
         mock.patch.object(db, "save_version",
                           side_effect=RuntimeError("database is locked")):
        r = api.post(f"/api/strategies/{sid}/iterate", json={"prompt": "加止损"},
                     headers=user["headers"])
        assert r.status_code == 200
        j = wait_terminal(r.json()["job_id"])
        assert j["status"] == "failed"
        assert "database is locked" in (j["error"] or "")


def test_optimize_success_path_still_done(api, user):
    from app import db, optimizer
    sid, _, _ = _strategy_with_done_run(user)
    res = {"trials": [], "best": None, "base": {"score": 1.0, "metrics": {}},
           "reason": "无提升", "caveat": ""}
    with mock.patch.object(optimizer, "optimize", return_value=res):
        r = api.post(f"/api/strategies/{sid}/optimize", headers=user["headers"])
        assert r.status_code == 200
        j = wait_terminal(r.json()["job_id"])
        assert j["status"] == "done"
        assert j["result"]["improved"] is False
    trace = db.strategy_detail(sid)["strategy"]["gen_trace"]
    assert "optimize_record" in trace


# ── 寻优胜出分支：真实 optimizer，只 mock 子进程回测 ─────────────────────
_CODE = ('STRATEGY_PARAMS = {"universe": ["600519.SH"], "fast": 10}\n\n'
         'def handle_bar(ctx, data):\n'
         '    order_target_percent(ctx, "600519.SH", 0.9)\n')
_WEAK = {"total_return": -18.0, "annual_return": -20.0, "max_drawdown": -25.0,
         "sharpe": -2.0, "calmar": -0.8, "win_rate": 20.0,
         "n_trades": 12, "n_days": 243}
_STRONG = {"total_return": 9.0, "annual_return": 10.0, "max_drawdown": -5.0,
           "sharpe": 1.5, "calmar": 2.0, "win_rate": 60.0,
           "n_trades": 20, "n_days": 243}
_SNAPS = [{"date": "20240102", "positions": [{"code": "600519.SH", "shares": 100}]}]
_TRIAL_RES = {"metrics": _STRONG, "duration_sec": 0.2,
              "equity_curve": [{"date": "20240102", "equity": 1000000.0}],
              "trades": [{"date": "20240102", "code": "600519.SH", "side": "buy"}],
              "position_snapshots": _SNAPS,
              "final_positions": [{"code": "600519.SH", "shares": 100}]}


def test_optimize_best_keeps_position_snapshots():
    """胜出候选投影必须保留 position_snapshots：_opt_task 落库直接取该键。"""
    from app import optimizer, runner
    with mock.patch.object(runner, "run_in_subprocess", return_value=_TRIAL_RES):
        out = optimizer.optimize(_CODE, {"fast": 10}, _WEAK,
                                 ("20240101", "20240630"), 1000000, "000300.SH")
    assert out["best"] and out["best"]["improved"] is True
    assert out["best"]["position_snapshots"] == _SNAPS


def test_optimize_improved_path_completes(api, user):
    """有胜出候选的寻优必须跑完落库：job done + 新 run done 且快照非空。

    回归 KeyError 崩溃链：投影缺键 → 线程死 → job 永远 running → 前端无限轮询。
    """
    from app import db, runner
    sid = db.create_strategy("寻优胜出回归", "单标的", owner_id=user["uid"])
    v = db.save_version(sid, _CODE, {"fast": 10}, "ai")
    rid = db.create_run(v["version_id"], sid, "20240101", "20240630", 1000000,
                        {"benchmark": "000300.SH"})
    db.set_run_status(rid, "done", metrics=_WEAK)
    with mock.patch.object(runner, "run_in_subprocess", return_value=_TRIAL_RES):
        r = api.post(f"/api/strategies/{sid}/optimize", headers=user["headers"])
        assert r.status_code == 200
        j = wait_terminal(r.json()["job_id"])
    assert j["status"] == "done", f"寻优未达终态：{j['error']}"
    assert j["result"]["improved"] is True
    run = db.get_run(j["result"]["run_id"])
    assert run["status"] == "done"
    assert run["position_snapshots_json"], "胜出候选的持仓快照必须随 run 落库"