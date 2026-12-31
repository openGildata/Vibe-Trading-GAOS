"""FastAPI 入口：路由 + 后台回测调度。顶层无副作用（spawn 安全）。"""
import re
import threading
from datetime import date as _d, datetime as _dt, timedelta

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import admin, agent, auth, config, db, jobs, logger, mcp_client, optimizer, realtime, risk_report, runner, sandbox, shadow, shannon
from pathlib import Path

app = FastAPI(title="Vibe-Trading-GAOS")

log = logger.get("vibequant")

# 并发闸：生成/迭代与回测/影子盘各自限流，超额直接 429（防打爆 LLM 配额与 CPU）
_GEN_SEM = threading.Semaphore(config.MAX_CONCURRENT_GEN)
_BT_SEM = threading.Semaphore(config.MAX_CONCURRENT_BT)
# 寻优会串行跑掉一整个候选队列（每个都是一次子进程回测），同时只允许一个在跑
_OPT_SEM = threading.Semaphore(1)


@app.middleware("http")
async def _token_auth(request: Request, call_next):
    """VQ_TOKEN 配置后启用：/api/* 需带 X-VQ-Token 头或 ?token=（内网开放部署防线）。"""
    if config.VQ_TOKEN and request.url.path.startswith("/api/"):
        tok = request.headers.get("x-vq-token") or request.query_params.get("token") or ""
        if tok != config.VQ_TOKEN:
            # 只记录来源与路径，绝不落 token 值
            log.warning("鉴权拒绝：%s %s（client=%s，token %s）",
                        request.method, request.url.path,
                        request.client.host if request.client else "?",
                        "缺失" if not tok else "不正确")
            return JSONResponse({"detail": "无访问权限：token 缺失或不正确"}, status_code=401)
    return await call_next(request)


# ── 账号登录鉴权：/api/* 除放行名单外须带 X-Auth-Token（会话表校验） ──
_AUTH_EXEMPT = ("/api/auth/login", "/api/auth/register", "/api/auth/logout",
                "/api/auth/entry", "/api/config")


@app.middleware("http")
async def _login_auth(request: Request, call_next):
    if request.url.path.startswith("/api/") and request.url.path not in _AUTH_EXEMPT:
        # 头优先；auth_token 查询参数兜底（报告 iframe/直接导航带不了请求头）
        token = request.headers.get("x-auth-token") or \
            request.query_params.get("auth_token", "")
        ctx = auth.session_context(token)
        if not ctx:
            return JSONResponse({"detail": "请先登录"}, status_code=401)
        user, mcp_token = ctx
        request.state.user = user
        # 自备聚源问数密钥只进取数上下文，不进 request.state.user（/api/auth/me 会原样回传）
        request.state.mcp_token = mcp_token
        mcp_client.use_token(mcp_token)
    return await call_next(request)


def _start_job(mcp_token: str, target) -> None:
    """起后台 job 线程：线程内先恢复用户的问数密钥（threading.Thread 不继承 contextvar）。"""
    def _run():
        mcp_client.use_token(mcp_token)
        target()
    threading.Thread(target=_run, daemon=True).start()



def _uid(request: Request) -> str:
    """当前登录账号 id（登录中间件已保证存在）。"""
    return request.state.user["id"]


def _own(request: Request, sid: str) -> None:
    """策略归属校验：不存在或非本人一律 404（不暴露他人策略存在性）。"""
    owner = db.strategy_owner(sid)
    if owner is None or owner != _uid(request):
        raise HTTPException(404, "策略不存在")


def _own_run(request: Request, run: dict) -> dict:
    """回测记录归属校验：run 的 strategy 必须属于当前账号（支持 get_run_brief 预带的 owner_id）。"""
    if not run:
        raise HTTPException(404, "回测不存在")
    owner = run["owner_id"] if "owner_id" in run else db.strategy_owner(run["strategy_id"])
    if owner is None or owner != _uid(request):
        raise HTTPException(404, "回测不存在")
    return run


def _busy(msg: str) -> HTTPException:
    """并发闸拒绝：返回 429 前先留一条 WARNING，便于事后定位排队与限流。"""
    log.warning("并发拒绝：%s", msg)
    return HTTPException(429, msg)


def _err_text(e: Exception) -> str:
    """异常摘要首行：子进程回传的字符串已带 `XxxError: ` 前缀，避免拼成
    `RuntimeError: ValueError: …` 这种双重类型噪声（前端直接展示这一行）。"""
    msg = str(e)
    if isinstance(e, RuntimeError) and re.match(r"^\w+(Error|Exception):", msg):
        return msg
    return f"{type(e).__name__}: {msg}"


def _svc(url: str) -> str:
    """端点摘要（不落 token）：…/mcp-servers/<service>?token=… → <service>。"""
    return url.split("?")[0].rstrip("/").rsplit("/", 1)[-1] if url else "未配置"


@app.on_event("startup")
def _startup():
    logger.setup()
    log.info("Vibe-Trading-GAOS 启动 | LLM: %s（%s, key %s） | 数据MCP: %s | "
             "香农风险管理: %s | 存储: sqlite://%s",
             config.LLM_MODEL or "未配置", config.LLM_BASE_URL,
             "已配置" if config.LLM_API_KEY else "未配置（AI 生成不可用）",
             _svc(config.MCP_URL), _svc(config.SHANNON_URL), config.DB_PATH)
    log.info("日志：%s", logger.describe())
    auth.init_auth_tables()
    admin.init()          # 使用记录表 + is_admin 迁移 + 内置管理员
    db.init_db()
    n = db.recover_zombies()
    if n:
        log.warning("重启恢复：%d 条遗留 running/pending 回测或诊断已标记 failed", n)


# ── 请求模型 ────────────────────────────────────────────────────
def _valid_yyyymmdd(v: str) -> str:
    """校验 YYYYMMDD 且为真实日期；非法则 422（避免落到数据层报「无行情」误导）。"""
    if not re.fullmatch(r"\d{8}", v or ""):
        raise ValueError("日期格式须为 YYYYMMDD（如 20250101）")
    try:
        _dt.strptime(v, "%Y%m%d")
    except ValueError:
        raise ValueError(f"非法日期: {v}")
    return v


class GenReq(BaseModel):
    prompt: str

    @field_validator("prompt")
    @classmethod
    def _prompt_len(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("提示词不能为空")
        if len(v) > 4000:
            raise ValueError("提示词过长（上限 4000 字符）")
        return v


class IterateReq(BaseModel):
    prompt: str

    @field_validator("prompt")
    @classmethod
    def _prompt_len(cls, v: str) -> str:
        v = (v or "").strip()
        if not v:
            raise ValueError("修改指令不能为空")
        if len(v) > 2000:
            raise ValueError("修改指令过长（上限 2000 字符）")
        return v


class RunReq(BaseModel):
    version_id: str
    start: str            # YYYYMMDD
    end: str
    cash: float = config.DEFAULT_CASH
    benchmark: str = config.BENCHMARK   # 000300.SH | 000001.SH(上证综指) 等

    @field_validator("start", "end")
    @classmethod
    def _dates(cls, v: str) -> str:
        return _valid_yyyymmdd(v)

    @field_validator("cash")
    @classmethod
    def _cash_pos(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("初始资金必须大于 0")
        return v


class DemoReq(BaseModel):
    start: str = "20240101"
    end: str = "20240630"

    @field_validator("start", "end")
    @classmethod
    def _dates(cls, v: str) -> str:
        return _valid_yyyymmdd(v)


class RenameReq(BaseModel):
    name: str


class PinReq(BaseModel):
    pinned: bool


class FixReq(BaseModel):
    run_id: str


class OptReq(BaseModel):
    """参数寻优：默认拿当前最新版本 + 最近一次完成的回测区间作基线。"""
    run_id: str = ""            # 指定基线回测（对话里点某张结果卡时用），空=最近一次 done
    version_id: str = ""        # 指定基线版本，空=最新版本
    max_trials: int = 6         # 候选数上限（optimizer 再夹一次 MAX_TRIALS_CAP）

    @field_validator("max_trials")
    @classmethod
    def _trials(cls, v: int) -> int:
        if not 1 <= v <= optimizer.MAX_TRIALS_CAP:
            raise ValueError(f"候选数须在 1~{optimizer.MAX_TRIALS_CAP} 之间")
        return v


# ── 前端配置（展示用，不含密钥） ────────────────────────────────
@app.get("/api/config")
def frontend_config():
    return {"model": config.LLM_MODEL if config.LLM_API_KEY else "未配置（用演示模板）",
            "has_llm": bool(config.LLM_API_KEY),
            "shannon_available": shannon.available()}


# ── 账号体系：注册 / 登录 / 登出 / 当前用户 ──────────────────────
class RegisterReq(BaseModel):
    phone: str
    org_name: str
    person_name: str
    password: str


class LoginReq(BaseModel):
    phone: str
    password: str


class EntryReq(BaseModel):
    phone: str


def _client_ip(request: Request) -> str:
    """客户端真实 IP：优先代理转发头，取不到再退直连对端。

    - X-Forwarded-For 最左一项 = 最初的客户端 IP（网关/反向代理逐跳追加）；
    - 其次 X-Real-IP（nginx 常见单值头）；
    - 都没有则 request.client.host（直连部署/本地）。
    注意：XFF 客户端可伪造，此值仅在「部署在会追加该头的可信网关之后」时可信——
    若网关未配置转发头，应用层无法还原真实客户端 IP，需在网关上加
    proxy_set_header X-Forwarded-For $remote_addr（或 X-Real-IP）。
    """
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return xff.split(",")[0].strip()
    real = request.headers.get("x-real-ip", "").strip()
    if real:
        return real
    return request.client.host if request.client else ""


def _audit(request: Request, action: str, detail: str = "") -> None:
    """使用记录（管理员可见）：取当前登录用户写入 vq_activity；失败不阻断业务。"""
    u = getattr(request.state, "user", None) or {}
    admin.log_activity(u.get("id", ""), action, detail, _client_ip(request),
                       phone=u.get("phone", ""))


@app.post("/api/auth/register")
def register(req: RegisterReq, request: Request):
    try:
        out = auth.register(req.phone, req.org_name, req.person_name, req.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    log.info("注册成功：%s（%s · %s）", out["user"]["phone"],
             out["user"]["person_name"], out["user"]["org_name"])
    admin.log_activity(out["user"]["id"], "register",
                       f"{out['user']['org_name']} · {out['user']['person_name']}",
                       _client_ip(request), phone=out["user"]["phone"])
    return out


@app.post("/api/auth/login")
def login(req: LoginReq, request: Request):
    """手机号 + 密码登录。

    phone 同时接受用户名（内置管理员 `admin`）：登录路径不校验手机号格式，
    直接按 vq_user.phone 精确匹配，普通用户注册受格式校验保护、无法占用 'admin'。
    """
    try:
        out = auth.login(req.phone, req.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    log.info("登录成功：%s", out["user"]["phone"])
    admin.log_activity(out["user"]["id"], "login", "密码",
                       _client_ip(request), phone=out["user"]["phone"])
    return out


@app.post("/api/auth/entry")
def auth_entry(req: EntryReq, request: Request):
    """免登录快捷入口（URL ?phone=）：已有账号直登，无账号按 F1 建号直进。

    内测期专用：只凭手机号发会话、不校验任何凭据。默认关闭，需显式
    `[security].entry_enabled = true` 才启用；生产环境不得开启。
    """
    if not config.ENTRY_ENABLED:
        raise HTTPException(404, "快捷入口未启用")
    try:
        out = auth.entry_login(req.phone)
    except ValueError as e:
        raise HTTPException(400, str(e))
    action = "register" if out["created"] else "login"
    detail = "快捷入口自动建号" if out["created"] else "快捷入口"
    log.info("快捷入口%s：%s（%s · %s）", "建号并进入" if out["created"] else "进入",
             out["user"]["phone"], out["user"]["person_name"], out["user"]["org_name"])
    admin.log_activity(out["user"]["id"], action, detail, _client_ip(request),
                       phone=out["user"]["phone"])
    return out


@app.post("/api/auth/logout")
def logout(request: Request):
    token = request.headers.get("x-auth-token", "")
    u = auth.user_by_token(token)
    auth.logout(token)
    if u:
        admin.log_activity(u["id"], "logout", "", _client_ip(request), phone=u["phone"])
    return {"ok": True}


@app.get("/api/auth/me")
def me(request: Request):
    return request.state.user


class McpTokenReq(BaseModel):
    token: str = ""            # 自备聚源问数 MCP 密钥；空串 = 清除


def _mask_token(tok: str) -> str:
    return ("****" + tok[-4:]) if len(tok) > 4 else ("****" if tok else "")


@app.put("/api/auth/mcp-token")
def set_mcp_token_api(req: McpTokenReq, request: Request):
    """配置/清除当前账号的聚源问数 MCP 密钥；只回掩码，绝不回传原值。"""
    try:
        tok = auth.set_mcp_token(_uid(request), req.token)
    except ValueError as e:
        raise HTTPException(400, str(e))
    _audit(request, "mcp_token", "配置" if tok else "清除")
    return {"has_mcp_token": bool(tok), "masked": _mask_token(tok)}


# ── 管理员控制台：注册用户 / 使用记录查询（仅 is_admin 可见） ────
def _require_admin(request: Request) -> None:
    if not request.state.user.get("is_admin"):
        raise HTTPException(403, "需要管理员权限")


@app.get("/api/admin/users")
def admin_users(request: Request, q: str = "", start: str = "", end: str = "",
                page: int = 1, size: int = 20):
    _require_admin(request)
    try:
        return admin.list_users(q=q, start=start, end=end, page=page, size=size)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/admin/activities")
def admin_activities(request: Request, action: str = "", q: str = "",
                     start: str = "", end: str = "", page: int = 1, size: int = 20):
    _require_admin(request)
    try:
        return admin.list_activities(action=action, q=q, start=start, end=end,
                                     page=page, size=size)
    except ValueError as e:
        raise HTTPException(400, str(e))


# ── AI 生成策略（异步 job：立即返回 job_id，前端轮询执行步骤） ────
@app.post("/api/generate")
def generate(req: GenReq, request: Request):
    if not config.LLM_API_KEY:
        raise HTTPException(400, "未配置模型密钥（config.toml 的 [llm].api_key），无法使用 AI 生成（可先用演示模板）")
    if not _GEN_SEM.acquire(blocking=False):
        raise _busy(f"AI 生成并发已满（上限 {config.MAX_CONCURRENT_GEN}），请稍候再试")
    uid = _uid(request)
    jid = jobs.create(owner=uid)
    _audit(request, "generate", req.prompt[:40])

    def _wrapped():
        try:
            _gen_task(jid, req.prompt, uid)
        except Exception as e:
            # 后处理（入库等）在 _gen_task 的 handlers 之外：兜底保证 job 必达终态，
            # 否则线程死掉后 job 永远 running，前端轮询到上限
            log.exception("生成任务 %s 未捕获异常", jid)
            jobs.add_step(jid, "error", _err_text(e))
            jobs.finish(jid, error=_err_text(e))
        finally:
            _GEN_SEM.release()
    _start_job(request.state.mcp_token, _wrapped)
    return {"job_id": jid, "status": "running"}


def _gen_task(jid: str, prompt: str, owner: str = ""):
    glog = logger.get("vibequant.gen")
    glog.info("任务 %s 开始：%s", jid, prompt[:60])
    steps: list[dict] = []
    def emit(kind: str, text: str):
        steps.append({"kind": kind, "text": text})
        jobs.add_step(jid, kind, text)
        glog.info("任务 %s [%s] %s", jid, kind, text)
    try:
        result = agent.generate_strategy(prompt, emit=emit)
    except RuntimeError as e:
        glog.error("任务 %s 失败：%s", jid, e)
        jobs.add_step(jid, "error", str(e))
        jobs.finish(jid, error=str(e))
        return
    except Exception as e:
        glog.exception("任务 %s 异常", jid)
        msg = f"{type(e).__name__}: {e}"
        jobs.add_step(jid, "error", msg)
        jobs.finish(jid, error=msg)
        return
    sname = result.get("name") or prompt[:60]
    sid = db.create_strategy(sname, prompt, owner_id=owner)
    v = db.save_version(sid, result["code"], result["params"], source="ai")
    steps.append({"kind": "done", "text": f"代码已入库，保存为 v{v['ver']}"})
    db.set_gen_trace(sid, steps)   # 持久化生成轨迹，历史会话可回放策略逻辑说明
    jobs.add_step(jid, "done", f"代码已入库，保存为 v{v['ver']}")
    glog.info("任务 %s 完成：策略 %s v%s（%s 轮推理，代码 %d 行）",
              jid, sid, v["ver"], result["rounds"], len(result["code"].splitlines()))
    jobs.finish(jid, result={"strategy_id": sid, "name": sname, **v,
                             "code": result["code"], "rounds": result["rounds"]})


@app.get("/api/generate/{jid}")
def generate_status(jid: str, request: Request):
    j = jobs.get(jid)
    if not j or j.get("owner") != _uid(request):
        raise HTTPException(404, "任务不存在或已过期")
    return j


# ── 演示模板（无 LLM 也能端到端体验） ───────────────────────────
@app.post("/api/demo")
def create_demo(req: DemoReq, request: Request):
    tpl = Path(__file__).resolve().parent.parent / "strategies" / "demo_dual_ma.py"
    code = tpl.read_text(encoding="utf-8")
    problems = sandbox.validate(code)
    if problems:
        raise HTTPException(500, f"演示策略校验失败: {problems}")
    params = agent._extract_params(code)
    sid = db.create_strategy("演示·贵州茅台双均线 5/20", "模板创建，无需 LLM",
                             owner_id=_uid(request))
    v = db.save_version(sid, code, params, source="template")
    log.info("演示模板入库：策略 %s v%s（%d 行代码，无需 LLM）",
             sid, v["ver"], len(code.splitlines()))
    return {"strategy_id": sid, **v, "code": code}


# ── 策略 ────────────────────────────────────────────────────────
@app.get("/api/strategies")
def strategies(request: Request):
    return db.list_strategies(_uid(request))


@app.get("/api/strategies/{sid}")
def strategy_detail_api(sid: str, request: Request):
    _own(request, sid)
    d = db.strategy_detail(sid)
    if not d:
        raise HTTPException(404, "策略不存在")
    lv = db.latest_version(sid)
    if lv:
        d["latest_code"] = lv.get("code")
        d["latest_version_id"] = lv["id"]
        d["params"] = lv.get("params_json")
    return d


@app.patch("/api/strategies/{sid}")
def rename_strategy_api(sid: str, req: RenameReq, request: Request):
    _own(request, sid)
    name = req.name.strip()
    if not name:
        raise HTTPException(400, "名称不能为空")
    if not db.rename_strategy(sid, name):
        raise HTTPException(404, "策略不存在")
    return {"ok": True, "name": name}


@app.get("/api/versions/{vid}")
def get_version_api(vid: str, request: Request):
    """按 id 取不可变版本的代码与元信息（产物面板查看历史版本回测时用）。"""
    v = db.get_version(vid)
    if not v:
        raise HTTPException(404, "版本不存在")
    _own(request, v["strategy_id"])
    import json as _json
    return {"id": v["id"], "strategy_id": v["strategy_id"], "ver": v["ver"],
            "source": v["source"], "code_hash": v["code_hash"], "code": v["code"],
            "params": _json.loads(v["params_json"] or "{}")}


@app.post("/api/strategies/{sid}/pin")
def pin_strategy_api(sid: str, req: PinReq, request: Request):
    _own(request, sid)
    if not db.set_pinned(sid, bool(req.pinned)):
        raise HTTPException(404, "策略不存在")
    return {"ok": True, "pinned": bool(req.pinned)}


@app.delete("/api/strategies/{sid}")
def delete_strategy_api(sid: str, request: Request):
    _own(request, sid)
    if any(shadow.is_running(a) for a in db.shadow_accounts_of(sid)):
        raise HTTPException(400, "该策略的影子盘正在运行，请稍候再删除")
    if not db.delete_strategy(sid):
        raise HTTPException(404, "策略不存在")
    log.info("策略删除：%s（版本/回测/影子账户/诊断报告已级联删除）", sid)
    return {"ok": True}


# ── 回测 ────────────────────────────────────────────────────────
@app.post("/api/backtests")
def create_backtest(req: RunReq, request: Request):
    if req.start >= req.end:
        raise HTTPException(400, "开始日期必须早于结束日期")
    if not _BT_SEM.acquire(blocking=False):
        raise _busy(f"回测/影子盘并发已满（上限 {config.MAX_CONCURRENT_BT}），请稍候再试")
    v = db.get_version(req.version_id)
    if not v or db.strategy_owner(v["strategy_id"]) != _uid(request):
        _BT_SEM.release()
        raise HTTPException(404, "版本不存在")
    import json as _json
    params = _json.loads(v["params_json"] or "{}")
    rid = db.create_run(req.version_id, v["strategy_id"], req.start, req.end,
                        req.cash, {"params": params, "code_hash": v["code_hash"],
                                   "benchmark": req.benchmark})
    _audit(request, "backtest", f"{req.start}~{req.end} 基准{req.benchmark}")

    def _wrapped():
        try:
            _run_task(rid, v["code"], req.start, req.end, req.cash, req.benchmark)
        finally:
            _BT_SEM.release()
    _start_job(request.state.mcp_token, _wrapped)
    return {"run_id": rid, "status": "running"}


def _run_task(rid: str, code: str, start: str, end: str, cash: float,
              benchmark: str = config.BENCHMARK):
    blog = logger.get("vibequant.backtest")
    blog.info("回测 %s 开始：区间 %s~%s 初始资金 %.0f 基准 %s",
              rid, start, end, cash, benchmark)
    db.set_run_status(rid, "running")
    try:
        result = runner.run_in_subprocess({"code": code, "start": start,
                                           "end": end, "cash": cash,
                                           "benchmark": benchmark})
        m = result["metrics"]
        blog.info("回测 %s 完成：耗时 %.1fs 总收益 %s%% 最大回撤 %s%% 交易 %s 笔",
                  rid, result.get("duration_sec") or 0,
                  m.get("total_return"), m.get("max_drawdown"), m.get("n_trades"))
        db.set_run_status(rid, "done", metrics=m,
                          curve=result["equity_curve"], trades=result["trades"],
                          position_snapshots=result["position_snapshots"],
                          duration=result.get("duration_sec"))
        db.set_final_positions(rid, result.get("final_positions") or [])
    except TimeoutError as e:
        blog.warning("回测 %s 超时：%s", rid, e)
        db.set_run_status(rid, "timeout", error=str(e))
    except Exception as e:
        blog.exception("回测 %s 失败", rid)
        import traceback as _tb
        # 首行给前端展示，traceback 尾部供 AI 修复定位
        err = _err_text(e) + "\n--- traceback ---\n" + _tb.format_exc()[-1600:]
        db.set_run_status(rid, "failed", error=err)


@app.get("/api/backtests/{rid}")
def get_backtest(rid: str, request: Request):
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404, "回测不存在")
    _own_run(request, r)
    r.pop("position_snapshots_json", None)  # 大型持仓快照仅在服务端使用
    r.pop("report_html", None)              # 报告正文只经 /api/reports 取，别塞进轮询响应
    return r


# ── AI 修复：回测运行失败 → LLM 修代码 → 存为新版本 ────────────
@app.post("/api/strategies/{sid}/fix")
def fix_strategy(sid: str, req: FixReq, request: Request):
    _own(request, sid)
    r = db.get_run(req.run_id)
    if not r or r.get("strategy_id") != sid:
        raise HTTPException(404, "回测记录不存在")
    if r["status"] == "done":
        raise HTTPException(400, "该次回测已成功，无需修复")
    if not r.get("error"):
        raise HTTPException(400, "该记录无报错信息，无法定位问题")
    v = db.get_version(r["version_id"])
    if not v:
        raise HTTPException(404, "原版本代码不存在")
    sd = db.strategy_detail(sid) or {}
    prompt = (sd.get("strategy") or {}).get("description") or ""
    fsteps: list[dict] = []
    def _femit(kind: str, text: str):
        fsteps.append({"kind": kind, "text": text})
    try:
        res = agent.repair_strategy(v["code"], r["error"], prompt, emit=_femit)
    except RuntimeError as e:
        log.warning("策略 %s 修复失败：%s", sid, e)
        db.append_gen_trace(sid, fsteps + [{"kind": "error", "text": f"🛠 运行修复失败：{e}"}])
        raise HTTPException(400, str(e))
    except Exception as e:
        log.exception("策略 %s 修复异常", sid)
        raise HTTPException(500, f"{type(e).__name__}: {e}")
    saved = db.save_version(sid, res["code"], res.get("params") or {}, "fix")
    _audit(request, "fix", f"策略 {sid} → v{saved['ver']}")
    fsteps.append({"kind": "done", "text": f"🛠 运行修复完成 · 新版本 v{saved['ver']}（{res['rounds']} 轮）"})
    db.append_gen_trace(sid, fsteps)
    log.info("策略 %s 修复完成：新版本 v%s（%d 轮）", sid, saved["ver"], res["rounds"])
    return {"ok": True, "version_id": saved["version_id"],
            "ver": saved["ver"], "rounds": res["rounds"]}


# ── 对话式迭代：在现有策略上按新指令修改，产生不可变新版本 ──────
@app.post("/api/strategies/{sid}/iterate")
def iterate_strategy(sid: str, req: IterateReq, request: Request):
    _own(request, sid)
    if not config.LLM_API_KEY:
        raise HTTPException(400, "未配置模型密钥（config.toml 的 [llm].api_key），无法使用 AI 迭代（可重新生成策略）")
    v = db.latest_version(sid)
    if not v:
        raise HTTPException(404, "策略不存在或无可用版本")
    if not _GEN_SEM.acquire(blocking=False):
        raise _busy(f"AI 生成并发已满（上限 {config.MAX_CONCURRENT_GEN}），请稍候再试")
    jid = jobs.create(owner=_uid(request))
    _audit(request, "iterate", f"策略 {sid}：{req.prompt[:32]}")

    def _wrapped():
        try:
            _iter_task(jid, sid, v["id"], req.prompt)
        except Exception as e:
            log.exception("迭代任务 %s 未捕获异常", jid)
            jobs.add_step(jid, "error", _err_text(e))
            jobs.finish(jid, error=_err_text(e))
        finally:
            _GEN_SEM.release()
    _start_job(request.state.mcp_token, _wrapped)
    return {"job_id": jid, "status": "running"}


def _iter_task(jid: str, sid: str, base_vid: str, instruction: str):
    glog = logger.get("vibequant.iterate")
    glog.info("迭代 %s 开始（基于版本 %s）：%s", sid, base_vid, instruction[:60])
    steps: list[dict] = []
    def emit(kind: str, text: str):
        steps.append({"kind": kind, "text": text})
        jobs.add_step(jid, kind, text)
        glog.info("迭代 %s [%s] %s", sid, kind, text)
    try:
        base = db.get_version(base_vid)
        sd = db.strategy_detail(sid) or {}
        desc = (sd.get("strategy") or {}).get("description") or ""
        if not base:
            raise RuntimeError("基准版本代码不存在")
        emit("info", f"在现有 v{base['ver']} 基础上按新指令迭代…")
        result = agent.refine_strategy(base["code"], instruction, prompt=desc, emit=emit)
    except RuntimeError as e:
        glog.error("迭代 %s 失败：%s", sid, e)
        jobs.add_step(jid, "error", str(e))
        jobs.finish(jid, error=str(e))
        return
    except Exception as e:
        glog.exception("迭代 %s 异常", sid)
        msg = f"{type(e).__name__}: {e}"
        jobs.add_step(jid, "error", msg)
        jobs.finish(jid, error=msg)
        return
    v = db.save_version(sid, result["code"], result["params"], source="ai")
    steps.append({"kind": "done", "text": f"新版本 v{v['ver']} 已入库（原版本保留，可对比回测）"})
    db.append_gen_trace(sid, steps)
    jobs.add_step(jid, "done", f"新版本 v{v['ver']} 已入库")
    glog.info("迭代 %s 完成：v%s（%s 轮，改动 %d 行）", sid, v["ver"],
              result["rounds"], len(result["code"].splitlines()))
    jobs.finish(jid, result={"strategy_id": sid, **v, "code": result["code"],
                             "rounds": result["rounds"], "iterated": True})


# ── 参数寻优：同区间扰动 STRATEGY_PARAMS，回测择优后入库为新版本 ──────
def _light(trial: dict) -> dict:
    """剥掉曲线/成交明细/代码等大字段，job 结果只留对比需要的部分。"""
    return {k: trial.get(k) for k in ("label", "changes", "params", "score", "metrics",
                                      "ok", "error", "duration_sec", "improved")}


def _baseline_run(sid: str, run_id: str) -> dict:
    """取基线回测：指定 run_id 优先，否则最近一次 done。"""
    import json as _json
    r = db.get_run(run_id) if run_id else None
    if not r:
        detail = db.strategy_detail(sid) or {}
        done = [x for x in (detail.get("runs") or []) if x.get("status") == "done"]
        if not done:
            raise HTTPException(400, "该策略还没有完成过一次回测，请先运行回测再优化")
        r = db.get_run(done[0]["id"])
    if not r or r["strategy_id"] != sid:
        raise HTTPException(404, "基线回测不存在")
    if r["status"] != "done":
        raise HTTPException(400, f"基线回测状态为 {r['status']}，优化需要一次完成的回测作对照")
    snap = _json.loads(r.get("params_snapshot") or "{}")
    return {"run": r, "metrics": _json.loads(r.get("metrics_json") or "{}"),
            "benchmark": snap.get("benchmark") or config.BENCHMARK}


@app.post("/api/strategies/{sid}/optimize")
def optimize_strategy(sid: str, request: Request, req: OptReq | None = None):
    _own(request, sid)
    req = req or OptReq()
    v = db.get_version(req.version_id) if req.version_id else db.latest_version(sid)
    if not v:
        raise HTTPException(404, "策略不存在或无可用版本")
    base = _baseline_run(sid, req.run_id)
    import json as _json
    if not optimizer.tunable(_json.loads(v["params_json"] or "{}")):
        raise HTTPException(400, "该策略没有可优化的数值参数，请在对话中用「迭代」调整策略结构")
    if not _OPT_SEM.acquire(blocking=False):
        raise _busy("已有一轮策略优化在跑（单次串行评估多个候选，请稍候）")
    jid = jobs.create(owner=_uid(request))
    _audit(request, "optimize", f"参数寻优 策略 {sid}")

    def _wrapped():
        try:
            _opt_task(jid, sid, v["id"], base, req.max_trials)
        except Exception as e:
            log.exception("寻优任务 %s 未捕获异常", jid)
            jobs.add_step(jid, "error", _err_text(e))
            jobs.finish(jid, error=_err_text(e))
        finally:
            _OPT_SEM.release()
    _start_job(request.state.mcp_token, _wrapped)
    return {"job_id": jid, "status": "running"}


def _opt_task(jid: str, sid: str, base_vid: str, base: dict, max_trials: int):
    import json as _json
    olog = logger.get("vibequant.optimize")
    r, base_metrics, benchmark = base["run"], base["metrics"], base["benchmark"]
    steps: list[dict] = []

    def emit(kind: str, text: str):
        steps.append({"kind": kind, "text": text})
        jobs.add_step(jid, kind, text)

    try:
        v = db.get_version(base_vid)
        if not v:
            raise RuntimeError("基线版本代码不存在")
        params = _json.loads(v["params_json"] or "{}")
        window = (r["start_dt"], r["end_dt"])
        cash = float(r["init_cash"])
        emit("info", f"基线 v{v['ver']} · 区间 {window[0]}–{window[1]} · "
                     f"资金 {cash:,.0f} · 基准 {benchmark}（优化不改这三项，保证可比）")
        res = optimizer.optimize(v["code"], params, base_metrics, window, cash,
                                 benchmark, emit=emit, max_trials=max_trials)
    except RuntimeError as e:
        olog.error("寻优 %s 失败：%s", sid, e)
        jobs.add_step(jid, "error", str(e))
        jobs.finish(jid, error=str(e))
        return
    except Exception as e:
        olog.exception("寻优 %s 异常", sid)
        msg = _err_text(e)
        jobs.add_step(jid, "error", msg)
        jobs.finish(jid, error=msg)
        return

    trials = [_light(t) for t in res["trials"]]
    best = res.get("best")
    out = {"strategy_id": sid, "base_ver": v["ver"], "base": res["base"],
           "trials": trials, "best": _light(best) if best else None,
           "reason": res.get("reason", ""), "caveat": res.get("caveat", ""),
           "improved": False, "baseline_run_id": r["id"]}
    if best and res.get("code"):
        saved = db.save_version(sid, res["code"], res["params"], source="optimize")
        nv = db.get_version(saved["version_id"]) or {}
        rid = db.create_run(saved["version_id"], sid, window[0], window[1], cash,
                            {"params": res["params"], "code_hash": nv.get("code_hash"),
                             "benchmark": benchmark, "optimized_from": r["id"]})
        # 直接复用胜出候选那次回测的结果落 run 行，避免为了展示再跑一遍
        db.set_run_status(rid, "done", metrics=best["full_metrics"],
                          curve=best["equity_curve"], trades=best["trades"],
                          position_snapshots=best["position_snapshots"],
                          duration=best.get("duration_sec"))
        db.set_final_positions(rid, best.get("final_positions") or [])
        out.update({"improved": True, "version_id": saved["version_id"],
                    "ver": saved["ver"], "run_id": rid,
                    "changes": best["changes"]})
        steps.append({"kind": "done", "text": f"新版本 v{saved['ver']} 与回测记录已入库"})
        olog.info("寻优 %s 完成：%s → v%s（run %s）", sid, best["label"], saved["ver"], rid)
    else:
        # 未过提升门槛：不落新版本，原版本与基线回测保持不动，前端如实显示“已是邻域最优”
        olog.info("寻优 %s 结束：无有效提升（%s）", sid, res.get("reason", "")[:80])
    # 优化结果作为结构化记录持久化到 gen_trace：刷新/换端后重进对话可回放结果卡片
    steps.append({"kind": "optimize_record",
                  "text": _json.dumps(out, ensure_ascii=False, default=str)})
    db.append_gen_trace(sid, steps)
    jobs.add_step(jid, "done", f"优化结束：评估 {len(trials)} 个候选")
    jobs.finish(jid, result=out)


# ── 风险模型诊断（香农风险管理 ShannonAnalyze） ─────────────────────────
class DiagReq(BaseModel):
    universe: str = "all"


def _to_iso(d: str) -> str:
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def _unsupported_positions(positions: list) -> tuple[list, list]:
    """按风险模型支持度拆分持仓：(支持的股票, 不支持的场内基金/指数/可转债)。

    香农风险模型依赖 A 股股票因子暴露数据，场内基金/指数/可转债
    无对应因子数据，参与诊断会报错或产生无效结果。
    """
    def _ok(p) -> bool:
        c = str(p.get("code") or p.get("ts_code") or "")
        return bool(c) and not (mcp_client.is_etf_code(c) or mcp_client.is_index_code(c)
                                or mcp_client.is_convertible_bond(c))
    return [p for p in positions if _ok(p)], [p for p in positions if not _ok(p)]


def _unsupported_names(dropped: list, limit: int = 3) -> str:
    return "、".join(f"{p.get('code', '')} {p.get('name', '')}".strip()
                     for p in dropped[:limit])


@app.post("/api/backtests/{rid}/diagnose")
def start_diagnosis(rid: str, request: Request, req: DiagReq | None = None):
    r = db.get_run(rid)
    if not r:
        raise HTTPException(404, "回测不存在")
    _own_run(request, r)
    if r["status"] != "done":
        raise HTTPException(400, "回测完成后才能进行风险诊断")
    import json as _json
    positions = _json.loads(r.get("positions_json") or "null")
    if not positions:
        raise HTTPException(400, "回测期末无持仓，无法诊断（策略可能空仓结束）")
    supported, _dropped = _unsupported_positions(positions)
    if not supported:
        raise HTTPException(
            400, "期末持仓全部为场内基金/指数（如 沪深300ETF 等指数类标的），"
                 "香农风险模型仅支持 A 股股票因子数据，暂无法诊断这类持仓；"
                 "可回测股票类策略后再发起")
    cur = db.get_diagnosis(rid)
    if cur and cur["diagnosis_status"] == "running":
        raise HTTPException(400, "诊断进行中，请稍候")
    db.set_diagnosis(rid, "running")
    universe = (req.universe if req else "all") or "all"
    _audit(request, "diagnose", f"回测 {rid}")
    _start_job(request.state.mcp_token, lambda: _diagnose_task(rid, universe))
    return {"status": "running"}


def _diagnose_task(rid: str, universe: str):
    dlog = logger.get("vibequant.diag")
    dlog.info("诊断 %s 开始（universe=%s）", rid, universe)
    try:
        summary, html = _run_diagnosis(rid, universe)
        db.set_diagnosis(rid, "done", summary, report_html=html)
        dlog.info("诊断 %s 完成：诊断日 %s，%s 只持仓，最坏情景 %s，报告 %s",
                  rid, summary.get("diagnosis_date"), summary.get("n_positions"),
                  (summary.get("worst_scenario") or {}).get("total_loss"),
                  summary.get("report_url"))
    except Exception as e:
        dlog.exception("诊断 %s 失败", rid)
        db.set_diagnosis(rid, "failed", {"error": f"{type(e).__name__}: {e}"})


def _run_diagnosis(rid: str, universe: str) -> tuple[dict, str]:
    """catalog 探活 → 校准诊断日 → 三场景分析 → 摘要 + HTML 报告（交调用方同事务落库）。"""
    import json as _json
    import time as _time
    dlog = logger.get("vibequant.diag")
    r = db.get_run(rid)
    raw = _json.loads(r["positions_json"] or "[]")
    held, dropped = _unsupported_positions(raw)
    if not held:
        raise ValueError("期末持仓全部为场内基金/指数，香农风险模型仅支持 A 股股票，暂无法诊断")
    if dropped:
        dlog.info("诊断 %s 剔除 %d 只场内基金/指数持仓（%s）",
                  rid, len(dropped), _unsupported_names(dropped))
    end_iso = _to_iso(r["end_dt"])
    dlog.info("诊断 %s 输入：期末持仓 %d 只（回测截止 %s）", rid, len(raw), end_iso)

    t0 = _time.time()
    cat = shannon.catalog()
    dlog.info("诊断 %s catalog 探活 OK（%.1fs）", rid, _time.time() - t0)
    uni = next((u for u in (cat.get("data") or {}).get("universes", [])
                if u.get("id") == universe), {})
    as_of = uni.get("current_as_of")
    diag_date, notes = end_iso, []
    if as_of and as_of < end_iso:
        diag_date = as_of
        notes.append(f"回测截止 {end_iso} 晚于风险模型最新数据截面（{as_of}），"
                     f"已按最新截面诊断，持仓权重沿用期末快照")
        dlog.info("诊断 %s 日期校准：%s → 最新截面 %s", rid, end_iso, as_of)

    total_w = sum(p.get("weight") or 0 for p in held)
    holdings = [{"code": p["code"],
                 "weight": round((p.get("weight") or 0) / total_w, 6)}
                for p in held]
    if dropped:
        notes.append(f"{len(dropped)} 只场内基金/指数持仓（{_unsupported_names(dropped)}）"
                     "无股票因子数据，已从诊断组合中剔除，权重按其余持仓归一")
    snap = [{"date": diag_date, "holdings": holdings}]
    dlog.info("诊断 %s 使用截面 %s（universe=%s，%d 只持仓）",
              rid, diag_date, universe, len(holdings))

    diag = shannon.portfolio_diagnosis(diag_date, snap, universe)
    start30 = (_d.fromisoformat(diag_date) - timedelta(days=30)).isoformat()
    style = shannon.market_style(start30, diag_date, universe)
    stress = shannon.stress_test(diag_date, snap, universe)

    summary = shannon.summarize(diag, style, stress)
    sd = db.strategy_detail(r["strategy_id"]) or {}
    summary.update({"diagnosis_date": diag_date, "universe": universe,
                    "n_positions": len(holdings), "notes": notes,
                    "strategy_name": (sd.get("strategy") or {}).get("name") or "策略组合"})

    bundle = {"input": {"universe": universe, "date": diag_date, "positions": snap},
              "responses": {"catalog": cat, "portfolio_diagnosis": diag,
                            "market_style": style, "stress_test": stress}}
    html = risk_report.render(bundle, summary)
    summary["report_url"] = f"/api/reports/risk_{rid}.html"
    dlog.info("诊断 %s 报告已渲染（%.1f KB），随诊断结果入库", rid, len(html) / 1024)
    return summary, html


@app.get("/api/backtests/{rid}/diagnosis")
def diagnosis_status(rid: str, request: Request):
    d = db.get_diagnosis(rid)
    if not d:
        raise HTTPException(404, "回测不存在")
    if db.strategy_owner(d["strategy_id"]) != _uid(request):
        raise HTTPException(404, "回测不存在")
    return {"status": d["diagnosis_status"], "run_status": d["run_status"],
            "n_positions": len(d["positions"] or []),
            "end_dt": d["end_dt"],
            "diagnosis": d["diagnosis"]}


def _shannon_item(row: dict) -> dict:
    """DB 行 → 香农风险管理视图条目：诊断状态归一（含未诊断可发起）+ 摘要字段平铺。"""
    x = row["diagnosis"] or {}
    status = row["diagnosis_status"]
    if status not in ("running", "failed") and not x:
        status = ("ready" if (row["n_positions"] or 0) > 0 else "no_position") \
            if row["run_id"] else "no_backtest"
    m = row["metrics"] or {}
    return {
        "strategy_id": row["strategy_id"], "strategy_name": row["strategy_name"],
        "description": row["description"], "latest_ver": row["latest_ver"],
        "n_runs": row["n_runs"], "n_shadow": row["n_shadow"] or 0,
        "run_id": row["run_id"], "run_status": row["run_status"],
        "run_ver": row.get("run_ver"), "run_source": row.get("run_source"),
        "start_dt": row["start_dt"], "end_dt": row["end_dt"],
        "diagnosis_status": status,
        "total_return": m.get("total_return"), "sharpe": m.get("sharpe"),
        "max_drawdown": m.get("max_drawdown"),
        "risk_score": x.get("risk_score"),
        "style_tags": x.get("style_tags") or [],
        "factor_pct": (x.get("risk_split") or {}).get("factor_pct"),
        "specific_pct": (x.get("risk_split") or {}).get("specific_pct"),
        "worst_scenario": x.get("worst_scenario"),
        "loss_range": x.get("loss_range"), "scenario_count": x.get("scenario_count"),
        "market_risk": x.get("market_risk"),
        "n_positions": x.get("n_positions") if x.get("n_positions") is not None
                       else (row["n_positions"] or 0),
        "diagnosis_date": x.get("diagnosis_date"), "universe": x.get("universe"),
        "report_url": x.get("report_url"), "error": x.get("error"),
        "notes": x.get("notes") or [], "warnings": x.get("warnings") or [],
        "missing": x.get("missing") or [],
    }


def _shannon_stats(items: list) -> dict:
    """香农风险管理视图顶部 KPI（跨策略汇总）。"""
    done = [i for i in items if i["diagnosis_status"] == "done"]
    scores = [i["risk_score"] for i in done if i["risk_score"] is not None]
    losses = [i["worst_scenario"]["total_loss"] for i in done
              if (i["worst_scenario"] or {}).get("total_loss") is not None]
    meds = [(i["market_risk"] or {}).get("median") for i in done
            if (i["market_risk"] or {}).get("median") is not None]
    avg = lambda v: round(sum(v) / len(v), 1) if v else None
    return {"n_strategies": len(items), "n_done": len(done),
            "n_running": sum(1 for i in items if i["diagnosis_status"] == "running"),
            "n_failed": sum(1 for i in items if i["diagnosis_status"] == "failed"),
            "n_ready": sum(1 for i in items if i["diagnosis_status"] in
                           ("ready", "no_position")),
            "n_no_backtest": sum(1 for i in items if i["diagnosis_status"] == "no_backtest"),
            "avg_risk_score": avg(scores), "max_risk_score": round(max(scores), 1) if scores else None,
            "market_median": avg(meds), "worst_loss": min(losses) if losses else None,
            "n_shadow": sum(1 for i in items if i["n_shadow"] > 0)}


@app.get("/api/shannon/overview")
def shannon_overview(request: Request):
    """香农风险管理总览：策略级诊断报告列表 + 汇总 KPI。"""
    items = [_shannon_item(r) for r in db.list_strategy_risk(_uid(request))]
    return {"available": shannon.available(), "service": _svc(config.SHANNON_URL),
            "stats": _shannon_stats(items), "items": items}


@app.get("/api/reports/{name}")
def report_file(name: str, request: Request):
    if "/" in name or "\\" in name or ".." in name:
        raise HTTPException(400, "非法路径")
    m = re.fullmatch(r"risk_(\w+)\.html", name)
    if not m:                                   # 报告均为 risk_{rid}.html 命名
        raise HTTPException(404, "报告不存在")
    r = db.get_run(m.group(1))
    if not r or db.strategy_owner(r["strategy_id"]) != _uid(request):
        raise HTTPException(404, "报告不存在")
    if not r["report_html"]:                    # 存量老记录：报告曾只存容器磁盘，已随部署丢失
        raise HTTPException(404, "报告不存在，请重新发起风险诊断")
    return HTMLResponse(r["report_html"])


# ── 影子账户（模拟盘） ──────────────────────────────────────────
class ShadowReq(BaseModel):
    strategy_id: str
    name: str = ""
    cash: float = config.DEFAULT_CASH


@app.get("/api/shadow")
def shadow_list(request: Request):
    return db.list_shadow(_uid(request))


# ── 影子账户盘中实时（实时行情 + 分时估值） ─────────────────────
def _rt_positions(positions: list, quotes: dict) -> tuple[list, float, float, bool]:
    """持仓叠加实时价 → (行列表, 实时市值, 今日盈亏, 是否全量实时)。

    实时价缺失（停牌/接口异常）降级到最近运行价；今日盈亏按昨收累计，
    只要有任一持仓缺昨收就不完整（rt_full=False，前端按口径提示）。
    """
    out, mv, pnl_today, full = [], 0.0, 0.0, True
    for p in positions:
        q = quotes.get(p["code"]) or {}
        px = q.get("price") or p.get("price") or p["avg_cost"]
        if not q.get("price"):
            full = False
        val = px * p["shares"]
        mv += val
        pre = q.get("pre_close")
        if pre:
            pnl_today += (px - pre) * p["shares"]
        cost = p["avg_cost"]
        out.append({"code": p["code"], "name": p.get("name") or q.get("name"),
                    "shares": p["shares"], "avg_cost": cost, "price": p.get("price"),
                    "price_rt": round(px, 4), "pct_chg": q.get("pct_chg"),
                    "pre_close": pre, "value": round(val, 2),
                    "pnl_pct": round((px / cost - 1) * 100, 2) if cost else None,
                    "status": q.get("status") or ""})
    return out, round(mv, 2), round(pnl_today, 2), full


@app.get("/api/shadow/realtime")        # 注意：须在 /api/shadow/{aid} 之前注册
def shadow_realtime(request: Request):
    """全部影子账户的实时快照：实时净值 / 今日盈亏 / 持仓明细（卡片列表数据源）。"""
    accounts = db.list_shadow(_uid(request))
    pos = {a["id"]: db.get_shadow_positions(a["id"]) for a in accounts}
    codes = sorted({p["code"] for ps in pos.values() for p in ps})
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(max_workers=2) as ex:   # 实时行情与交易日并行出网，首开延迟减半
        f_q = ex.submit(mcp_client.in_ctx(realtime.get_live_quotes), codes) if codes else None
        f_s = ex.submit(mcp_client.in_ctx(realtime.session_date))
        quotes = f_q.result() if f_q else {}
        session = f_s.result()
    qtime = max((q.get("time") or "" for q in quotes.values()), default="")
    items = []
    for a in accounts:
        plist, mv, pnl_today, full = _rt_positions(pos[a["id"]], quotes)
        equity_rt = round(a["cash"] + mv, 2)
        base = equity_rt - pnl_today                  # 昨收口径权益（今日盈亏基准）
        items.append({**a, "rt": full,
                      "positions": plist,
                      "equity_rt": equity_rt, "market_value_rt": mv,
                      "pnl_today": pnl_today if full else None,
                      "pnl_today_pct": round(pnl_today / base * 100, 2)
                      if full and base else None,
                      "ret_total_rt": round((equity_rt / a["base_cash"] - 1) * 100, 2)
                      if a["base_cash"] else None})
    return {"time": qtime, "session": session,
            "bench": realtime.get_index_live(config.BENCHMARK),   # session_date 已取过，缓存命中
            "accounts": items}


@app.get("/api/shadow/{aid}/intraday")
def shadow_intraday(aid: str, request: Request):
    """单账户盘中视图：按当前持仓逐分钟估值的分时曲线（叠加基准）+ 实时快照。"""
    acc = db.get_shadow(aid)
    if not acc or db.strategy_owner(acc["strategy_id"]) != _uid(request):
        raise HTTPException(404, "影子盘不存在")
    acc.update(db.shadow_version_info(aid))     # version_no / latest_ver / strategy_name（弹窗头部展示）
    positions = db.get_shadow_positions(aid)
    curve = db.list_shadow_curve(aid)
    codes = [p["code"] for p in positions]
    bundle = realtime.get_intraday_bundle(codes, config.BENCHMARK)
    stocks, bench, quotes = bundle["stocks"], bundle["bench"], bundle["quotes"]
    d = bundle["session"]

    # ── 分钟网格：全部个股分时时刻并集，估值用「≤t 的最近价」前向填充 ──
    times = sorted({r["t"] for rows in stocks.values() for r in rows})
    if not times and bench:                 # 空仓/无个股分时：退化为基准自身网格
        times = [r["t"] for r in bench]
    shares = {p["code"]: p["shares"] for p in positions}
    last_px = {p["code"]: (p.get("price") or p["avg_cost"]) for p in positions}
    ptr = {c: 0 for c in stocks}
    equity = []
    for t in times:
        for c, rows in stocks.items():
            while ptr[c] < len(rows) and rows[ptr[c]]["t"] <= t:
                px = rows[ptr[c]]["price"]
                if px:
                    last_px[c] = px
                ptr[c] += 1
        equity.append(round(acc["cash"] + sum(last_px[c] * shares[c] for c in last_px), 2))
    # 基准涨跌幅对齐到同一分钟网格（前向填充）
    bench_pct, bp, bi = [], None, 0
    for t in times:
        while bi < len(bench) and bench[bi]["t"] <= t:
            if bench[bi]["pct"] is not None:
                bp = bench[bi]["pct"]
            bi += 1
        bench_pct.append(bp)

    # 今日盈亏基准 = 昨日（分时日之前）最后一条日频净值
    prev = [p for p in curve if p["date"] < d]
    base_equity = prev[-1]["equity"] if prev else acc["base_cash"]
    plist, mv, pnl_today, full = _rt_positions(positions, quotes)
    stocks_out = {c: {"times": [r["t"] for r in rows],
                      "price": [r["price"] for r in rows],
                      "pct": [r["pct"] for r in rows],
                      "name": (quotes.get(c) or {}).get("name")}
                  for c, rows in stocks.items()}
    return {**acc, "session": d, "rt": full and bool(quotes),
            "quote_time": max((q.get("time") or "" for q in quotes.values()), default=""),
            "bench_live": bundle["bench_live"],
            "base_equity": base_equity, "cash": acc["cash"],
            "times": times, "equity": equity,
            "equity_pct": [round((e / base_equity - 1) * 100, 4) if base_equity else None
                           for e in equity],
            "bench_pct": bench_pct,
            "stocks": stocks_out,
            "positions": plist, "market_value_rt": mv,
            "pnl_today": pnl_today if full else None,
            "pnl_today_pct": round(pnl_today / base_equity * 100, 2)
            if full and base_equity else None,
            "curve": curve, "trades": db.list_shadow_trades(aid)}


@app.post("/api/shadow")
def shadow_create(req: ShadowReq, request: Request):
    _own(request, req.strategy_id)
    v = db.latest_version(req.strategy_id)
    if not v:
        raise HTTPException(404, "策略不存在或无可用版本")
    sd = db.strategy_detail(req.strategy_id) or {}
    sname = (sd.get("strategy") or {}).get("name") or "策略"
    name = req.name.strip() or f"影子·{sname[:24]}"
    try:
        last_run = shadow.latest_trade_date(prev=True)
    except ValueError as e:                      # 日历为空：显式失败，避免建出永远「已是最新」的死账户
        raise HTTPException(503, str(e))
    aid = db.create_shadow(name, req.strategy_id, v["id"], float(req.cash), last_run)
    log.info("影子账户创建：%s（策略 %s v%s，初始资金 %.0f）",
             aid, req.strategy_id, v["ver"], req.cash)
    return {"account_id": aid, "name": name}


@app.get("/api/shadow/{aid}")
def shadow_detail(aid: str, request: Request):
    acc = db.get_shadow(aid)
    if not acc or db.strategy_owner(acc["strategy_id"]) != _uid(request):
        raise HTTPException(404, "影子盘不存在")
    curve = db.list_shadow_curve(aid)
    positions = db.get_shadow_positions(aid)
    market_value = sum((p.get("price") or p["avg_cost"]) * p["shares"] for p in positions)
    return {**acc,
            "positions": positions,
            "trades": db.list_shadow_trades(aid),
            "curve": curve,
            "equity": curve[-1]["equity"] if curve else acc["cash"],
            "market_value": market_value}


@app.post("/api/shadow/{aid}/run")
def shadow_run(aid: str, request: Request):
    acc = db.get_shadow(aid)
    if not acc or db.strategy_owner(acc["strategy_id"]) != _uid(request):
        raise HTTPException(404, "影子盘不存在")
    if not _BT_SEM.acquire(blocking=False):
        raise _busy(f"回测/影子盘并发已满（上限 {config.MAX_CONCURRENT_BT}），请稍候再试")
    try:
        _audit(request, "shadow_run", f"账户 {aid}")
        return shadow.run_account(aid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        log.exception("影子账户 %s 运行失败", aid)
        raise HTTPException(500, _err_text(e))
    finally:
        _BT_SEM.release()


@app.post("/api/shadow/{aid}/sync")
def shadow_sync(aid: str, request: Request):
    """把影子账户换绑到策略最新版本（持仓/资金/净值曲线保留，逻辑跟上新版）。"""
    if shadow.is_running(aid):
        raise HTTPException(400, "账户正在运行，请稍候再同步版本")
    acc = db.get_shadow(aid)
    if not acc or db.strategy_owner(acc["strategy_id"]) != _uid(request):
        raise HTTPException(404, "影子盘不存在")
    lv = db.latest_version(acc["strategy_id"])
    if not lv:
        raise HTTPException(400, "策略无可用版本")
    if lv["id"] == acc["version_id"]:
        return {"ok": True, "changed": False, "ver": lv["ver"]}
    db.set_shadow_version(aid, lv["id"])
    log.info("影子账户 %s 版本同步：%s → v%s", aid, acc["version_id"], lv["ver"])
    return {"ok": True, "changed": True, "ver": lv["ver"], "version_id": lv["id"]}


class ShadowPauseReq(BaseModel):
    active: bool = False


@app.post("/api/shadow/{aid}/pause")
def shadow_pause(aid: str, req: ShadowPauseReq, request: Request):
    if not db.get_shadow(aid) or \
            db.strategy_owner(db.get_shadow(aid)["strategy_id"]) != _uid(request):
        raise HTTPException(404, "影子盘不存在")
    if not db.set_shadow_status(aid, "active" if req.active else "paused"):
        raise HTTPException(404, "影子盘不存在")
    log.info("影子账户 %s：%s", aid, "恢复运行" if req.active else "暂停")
    return {"ok": True, "status": "active" if req.active else "paused"}


@app.delete("/api/shadow/{aid}")
def shadow_delete(aid: str, request: Request):
    if shadow.is_running(aid):
        raise HTTPException(400, "账户正在运行，请稍候再删除")
    acc = db.get_shadow(aid)
    if not acc or db.strategy_owner(acc["strategy_id"]) != _uid(request):
        raise HTTPException(404, "影子盘不存在")
    if not db.delete_shadow(aid):
        raise HTTPException(404, "影子盘不存在")
    log.info("影子账户删除：%s（持仓/成交/净值曲线一并清除）", aid)
    return {"ok": True}


# ── 静态前端 ────────────────────────────────────────────────────
_static = Path(__file__).resolve().parent.parent / "static"
app.mount("/static", StaticFiles(directory=_static), name="static")


@app.get("/")
def index():
    return FileResponse(_static / "index.html")


# 移动端（mobile/ 构建产物）：同源挂 /m，API 走相对 /api。
# 镜像内是 COPY 进来的 mobile_dist；开发机直接用 mobile/dist，两处都没有则 /m 自然 404。
_mobile = Path(__file__).resolve().parent.parent / "mobile_dist"
if not _mobile.is_dir():
    _mobile = _mobile.parent / "mobile" / "dist"


class _MobileSPA(StaticFiles):
    """history 路由回退：深链（/m/report/xxx 刷新）未命中静态文件时返回 index.html。"""

    async def check_config(self):
        # starlette 默认对缺失目录抛 RuntimeError（500）；这里放行，交给 404 回退
        if self.directory is None or Path(self.directory).is_dir():
            await super().check_config()
        else:
            self.config_checked = True

    async def get_response(self, path, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            index_file = Path(self.directory) / "index.html"
            if exc.status_code == 404 and index_file.is_file():
                return FileResponse(index_file)
            raise


app.mount("/m", _MobileSPA(directory=_mobile, html=True, check_dir=False), name="mobile")
