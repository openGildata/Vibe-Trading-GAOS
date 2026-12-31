"""内存 job 存储：AI 策略生成的异步任务进度（步骤事件 + 最终结果）。

与回测的 run_id 轮询模式对齐：POST 建 job → 后台线程逐步 add_step → 前端轮询 get。
进程内存储，重启即失效（MVP 足够）；仅保留最近 MAX_JOBS 个已完成 job，防止内存增长。
"""
import threading
import time
import uuid

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
MAX_JOBS = 50


def create(owner: str = "") -> str:
    jid = uuid.uuid4().hex[:12]
    with _lock:
        # 淘汰最旧的已完成 job
        done = [j for j, v in _jobs.items() if v["status"] != "running"]
        if len(done) >= MAX_JOBS:
            for j in sorted(done, key=lambda k: _jobs[k]["created_at"])[:len(done) - MAX_JOBS + 1]:
                _jobs.pop(j, None)
        _jobs[jid] = {"status": "running", "steps": [], "result": None,
                      "error": None, "owner": owner, "created_at": time.time()}
    return jid


def add_step(jid: str, kind: str, text: str) -> None:
    with _lock:
        j = _jobs.get(jid)
        if j:
            j["steps"].append({"kind": kind, "text": text, "ts": round(time.time(), 3)})


def finish(jid: str, result: dict | None = None, error: str | None = None) -> None:
    with _lock:
        j = _jobs.get(jid)
        if j:
            j["status"] = "failed" if error else "done"
            j["result"] = result
            j["error"] = error


def get(jid: str) -> dict | None:
    with _lock:
        j = _jobs.get(jid)
        if not j:
            return None
        return {**j, "steps": list(j["steps"])}   # 快照，避免序列化时被并发追加
