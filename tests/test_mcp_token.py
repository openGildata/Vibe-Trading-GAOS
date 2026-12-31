"""聚源问数 MCP 的按用户密钥（可选，未配置走默认 token）：URL 改写、当前上下文 token 套用、被拒时的提示。

覆盖：
1. _apply_token：替换已有 token=、无 query 时追加、有其他 query 时 & 追加、
   特殊字符 URL 编码、空 token 原样返回。
2. _post 按当前上下文 token 出网：未配置时沿用配置里的默认 token URL；
   contextvar 按线程隔离，A 线程设置的 token 不会漏到 B 线程。
3. 用户 token 被拒（401/403）：错误文案点名「你配置的密钥」并指引处置；默认 token 被拒/5xx 仍是原文案。
4. runner._worker 从 payload 恢复 token（回测子进程入口）。
"""
import json
import threading

from types import SimpleNamespace

import pytest

from app import mcp_client, runner

_BASE = "https://api.gildata.com/mcp-servers/aidata-assistant-srv-api?token=shared_tok"


# ── URL 改写 ─────────────────────────────────────────────────────
def test_apply_token_replaces_existing_token():
    assert mcp_client._apply_token(_BASE, "user_tok") == _BASE.replace("shared_tok", "user_tok")


def test_apply_token_appends_when_no_query():
    url = "https://api.gildata.com/mcp-servers/srv"
    assert mcp_client._apply_token(url, "user_tok") == url + "?token=user_tok"


def test_apply_token_appends_with_amp_when_other_query_present():
    url = "https://api.gildata.com/mcp-servers/srv?x=1"
    assert mcp_client._apply_token(url, "user_tok") == url + "&token=user_tok"


def test_apply_token_url_encodes_special_chars():
    out = mcp_client._apply_token(_BASE, "a&b c")
    assert out.endswith("?token=a%26b%20c")


def test_apply_token_empty_returns_url_unchanged():
    assert mcp_client._apply_token(_BASE, "") is _BASE
    assert mcp_client._apply_token(_BASE, "   ") is _BASE


# ── _post 套用当前上下文 token ───────────────────────────────────
class _Resp:
    def __init__(self, status=200, text="{}"):
        self.status_code, self.text = status, text


@pytest.fixture
def captured_post(monkeypatch):
    """替换 httpx.post 记录目标 URL；默认返回 200 空 envelope。"""
    seen = []
    resp_holder = {"resp": _Resp(200, json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}))}

    def fake(url, **kw):
        seen.append(url)
        return resp_holder["resp"]

    monkeypatch.setattr(mcp_client.httpx, "post", fake)
    return SimpleNamespace(seen=seen, holder=resp_holder)


@pytest.fixture(autouse=True)
def _clean_ctx():
    """contextvar 按线程/上下文隔离：用例内设置的 token 不能漏到其他用例。"""
    tok = mcp_client.current_token()
    yield
    mcp_client.use_token(tok)


def test_post_without_user_token_falls_back_to_config_url(captured_post, monkeypatch):
    """未配置个人密钥：沿用 VQ_MCP_URL 原样（其中可含部署方配置的 token）。"""
    monkeypatch.setattr(mcp_client.config, "MCP_URL", _BASE)
    mcp_client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, retries=1)
    assert captured_post.seen == [_BASE]


def test_post_with_user_token_rewrites_url(captured_post, monkeypatch):
    monkeypatch.setattr(mcp_client.config, "MCP_URL", _BASE)
    mcp_client.use_token("user_tok")
    mcp_client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, retries=1)
    assert captured_post.seen == [_BASE.replace("shared_tok", "user_tok")]


def test_post_explicit_url_also_gets_user_token(captured_post):
    """call_api_tool 走 url=MCP_API_URL 的显式端点，同样要套用户 token。"""
    mcp_client.use_token("user_tok")
    mcp_client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, retries=1,
                     url="https://x/srv-api?token=shared_tok")
    assert captured_post.seen == ["https://x/srv-api?token=user_tok"]


def test_user_token_isolated_between_threads():
    """contextvar 按线程隔离：本线程设置的 token 不会漏到同时跑的其他线程。"""
    mcp_client.use_token("main_tok")
    other = []
    t = threading.Thread(target=lambda: other.append(mcp_client.current_token()))
    t.start()
    t.join()
    assert other == [""]
    assert mcp_client.current_token() == "main_tok"


def test_use_token_strips_and_blanks_mean_unconfigured():
    mcp_client.use_token("  u1 \n")
    assert mcp_client.current_token() == "u1"
    mcp_client.use_token("   ")
    assert mcp_client.current_token() == ""


# ── 被拒时的提示 ─────────────────────────────────────────────────
def test_rejected_user_token_gets_actionable_hint(captured_post, monkeypatch):
    monkeypatch.setattr(mcp_client.config, "MCP_URL", _BASE)
    captured_post.holder["resp"] = _Resp(401, "invalid token")
    mcp_client.use_token("bad_tok")
    with pytest.raises(mcp_client.MCPError) as ctx:
        mcp_client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, retries=1)
    msg = str(ctx.value)
    assert "你配置的聚源 MCP 密钥" in msg
    assert "更新" in msg
    assert "bad_tok" not in msg            # 错误文案绝不回显密钥


def test_rejected_default_token_keeps_plain_message(captured_post, monkeypatch):
    """默认 token 被拒不是用户配置问题：保持原文案，不误导用户去改配置。"""
    monkeypatch.setattr(mcp_client.config, "MCP_URL", _BASE)
    captured_post.holder["resp"] = _Resp(403, "forbidden")
    with pytest.raises(mcp_client.MCPError, match=r"^MCP HTTP 403: forbidden$"):
        mcp_client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, retries=1)


def test_rejected_user_token_403_also_gets_hint(captured_post, monkeypatch):
    monkeypatch.setattr(mcp_client.config, "MCP_URL", _BASE)
    captured_post.holder["resp"] = _Resp(403, "forbidden")
    mcp_client.use_token("bad_tok")
    with pytest.raises(mcp_client.MCPError, match="你配置的聚源 MCP 密钥.*HTTP 403"):
        mcp_client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, retries=1)


def test_server_error_with_user_token_has_no_key_hint(captured_post, monkeypatch):
    """500 不是密钥问题：不要误导用户去改配置。"""
    monkeypatch.setattr(mcp_client.config, "MCP_URL", _BASE)
    captured_post.holder["resp"] = _Resp(500, "boom")
    mcp_client.use_token("u_tok")
    with pytest.raises(mcp_client.MCPError, match=r"^MCP HTTP 500: boom$"):
        mcp_client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, retries=1)


# ── 回测子进程入口恢复 token ─────────────────────────────────────
class _Q:
    def __init__(self):
        self.items = []

    def put(self, item):
        self.items.append(item)


def test_worker_restores_token_from_payload(monkeypatch):
    seen = {}

    def fake_backtest(payload):
        seen["token"] = mcp_client.current_token()
        return {"metrics": {}, "duration_sec": 0.1}

    monkeypatch.setattr(runner, "run_backtest", fake_backtest)
    q = _Q()
    runner._worker({"code": "x", "mcp_token": "sub_tok"}, q)
    assert seen["token"] == "sub_tok"
    assert q.items and q.items[0]["ok"] is True


def test_worker_without_token_in_payload_stays_unconfigured(monkeypatch):
    seen = {}

    def fake_backtest(payload):
        seen["token"] = mcp_client.current_token()
        return {"metrics": {}, "duration_sec": 0.1}

    monkeypatch.setattr(runner, "run_backtest", fake_backtest)
    runner._worker({"code": "x"}, _Q())
    assert seen["token"] == ""


# ── 主进程 → job 线程 / 回测子进程的传递 ──────────────────────────
class _GetQ(_Q):
    def get(self, timeout=None):
        return self.items[0]

    def get_nowait(self):
        return self.items[0]


def test_run_in_subprocess_injects_current_token_values(monkeypatch):
    """分开断言三种情形的注入值。"""
    import multiprocessing

    seen = []

    def fake_backtest(payload):
        seen.append(payload.get("mcp_token"))
        return {"metrics": {}, "duration_sec": 0.1}

    monkeypatch.setattr(runner, "run_backtest", fake_backtest)

    class _Proc:
        pid = 4242

        def __init__(self, target, args, **kw):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

        def is_alive(self):
            return False

        def join(self, t=None):
            pass

    monkeypatch.setattr(multiprocessing, "get_context",
                        lambda method: SimpleNamespace(Queue=_GetQ, Process=_Proc))
    mcp_client.use_token("job_tok")
    runner.run_in_subprocess({"code": "x"})
    runner.run_in_subprocess({"code": "x", "mcp_token": "explicit"})
    mcp_client.use_token("")
    runner.run_in_subprocess({"code": "x"})
    assert seen == ["job_tok", "explicit", None]


def test_start_job_sets_token_inside_thread():
    from app import main

    seen, done = {}, threading.Event()

    def target():
        seen["tok"] = mcp_client.current_token()
        done.set()

    main._start_job("thread_tok", target)
    assert done.wait(5) and seen["tok"] == "thread_tok"


# ── 回测取数全失败时，错误文案要点名 MCP 根因而非只给类型名 ───────
def _demo_code(universe):
    return (f"STRATEGY_PARAMS = {{'universe': {universe!r}}}\n"
            "def handle_bar(ctx, data):\n    pass\n")


def test_in_ctx_carries_token_into_pool_threads():
    """线程池工作线程不继承 contextvar：裸提交会丢密钥（复现子进程/主进程线程池取数失败），
    经 in_ctx 绑定当前上下文后可取到。"""
    import concurrent.futures as cf

    mcp_client.use_token("pool_tok")
    with cf.ThreadPoolExecutor(max_workers=1) as ex:
        assert ex.submit(mcp_client.current_token).result() == ""
        assert ex.submit(mcp_client.in_ctx(mcp_client.current_token)).result() == "pool_tok"


def test_in_ctx_task_runs_concurrently_across_pool_threads():
    """同一 in_ctx 任务被多只标的并行执行时不能撞「context already entered」：
    必须按值携带密钥，而不是共享一个 Context 对象。"""
    import concurrent.futures as cf
    import threading

    barrier = threading.Barrier(3)

    def probe(_):
        barrier.wait(timeout=5)                      # 三个任务同时处于运行态
        return mcp_client.current_token()

    mcp_client.use_token("pool_tok")
    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        assert list(ex.map(mcp_client.in_ctx(probe), range(3))) == ["pool_tok"] * 3


def test_backtest_fetch_workers_see_user_token(monkeypatch):
    from app import data_service

    seen = []

    def fake_bars(*a, **k):
        seen.append(mcp_client.current_token())
        raise mcp_client.MCPError("stop")

    monkeypatch.setattr(data_service, "get_bars", fake_bars)
    mcp_client.use_token("pool_tok")
    with pytest.raises(ValueError):
        runner.run_backtest({"code": _demo_code(["600519.SH", "000001.SZ"]),
                             "start": "20250102", "end": "20250103", "cash": 100000.0})
    assert seen == ["pool_tok", "pool_tok"]         # 并行取数线程必须拿到发起用户的密钥


def test_backtest_all_fetch_errors_surface_mcp_reason(monkeypatch):
    from app import data_service

    code = _demo_code(["600519.SH", "000001.SZ"])

    def fake_bars(*a, **k):
        raise mcp_client.MCPError("你配置的聚源 MCP 密钥被服务端拒绝（HTTP 401），请在「数据源」里检查并更新")

    monkeypatch.setattr(data_service, "get_bars", fake_bars)
    with pytest.raises(ValueError) as ctx:
        runner.run_backtest({"code": code, "start": "20250102", "end": "20250103", "cash": 100000.0})
    msg = str(ctx.value)
    assert "取数全部失败" in msg
    assert "HTTP 401" in msg                       # 根因文案透出，不再只有「MCPError」
    assert "600519.SH" in msg
