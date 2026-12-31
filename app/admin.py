"""管理员控制台支撑：内置 admin 账号、系统使用记录（vq_activity）、注册用户/记录查询。

- 管理员：vq_user.is_admin 标记；启动时确保内置账号存在（用户名=手机号框填 `admin`，
  初始密码取 config.toml 的 `[security].admin_password`（VQ_ADMIN_PASSWORD 可覆盖），
  默认 `admin`；PBKDF2 存储。生产部署务必修改）。
- 使用记录：关键动作统一落 vq_activity（注册/登录/登出/AI生成/迭代/修复/回测/诊断/
  优化/影子盘运行），记录 user_id/phone/action/detail/ip/时间；写失败只告警不阻断业务。
- 查询：list_users（关键词匹配 手机号/姓名/机构 + 注册时间区间 + 每用户策略/回测统计 + 最近登录）、
  list_activities（动作/关键词/时间区间），均分页返回 {items, total, page, size}。
- 日志脱敏：detail 只存短摘要（如 prompt 前 40 字），不打用户口令。
"""
import time
from datetime import datetime

from . import auth, config, logger, store

log = logger.get("admin")

ACTIONS = ("register", "login", "logout", "generate", "iterate", "fix",
           "backtest", "diagnose", "optimize", "shadow_run", "mcp_token")

DEFAULT_ADMIN = {"id": "admin", "phone": "admin", "password": config.ADMIN_PASSWORD,
                 "org_name": "系统内置", "person_name": "管理员"}

ACTIVITY_SCHEMA = """CREATE TABLE IF NOT EXISTS vq_activity (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    VARCHAR(32) NOT NULL DEFAULT '',
    phone      VARCHAR(64) NOT NULL DEFAULT '',   -- 动作发生时的手机号/用户名快照（如登录失败等无用户上下文）
    action     VARCHAR(32) NOT NULL,             -- register/login/logout/generate/.../shadow_run
    detail     VARCHAR(255) NOT NULL DEFAULT '',
    ip         VARCHAR(64) NOT NULL DEFAULT '',
    created_at DOUBLE NOT NULL
)"""

ACTIVITY_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_act_user ON vq_activity(user_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_act_action ON vq_activity(action, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_act_created ON vq_activity(created_at)",
)


def init() -> None:
    """建使用记录表并确保内置管理员存在。幂等。"""
    with store.conn() as c:
        c.execute(ACTIVITY_SCHEMA)
        for stmt in ACTIVITY_INDEXES:
            c.execute(stmt)
        have = c.execute("SELECT id FROM vq_user WHERE phone=%s",
                         (DEFAULT_ADMIN["phone"],)).fetchone()
        if not have:
            c.execute("INSERT INTO vq_user (id, phone, password, org_name, person_name, "
                      "is_admin, created_at) VALUES (%s,%s,%s,%s,%s,1,%s)",
                      (DEFAULT_ADMIN["id"], DEFAULT_ADMIN["phone"],
                       auth.hash_password(DEFAULT_ADMIN["password"]),
                       DEFAULT_ADMIN["org_name"], DEFAULT_ADMIN["person_name"], time.time()))
            log.info("内置管理员已创建（%s），请尽快修改默认口令", DEFAULT_ADMIN["phone"])


# ── 使用记录写入（绝不抛错阻断业务） ────────────────────────────
def log_activity(user_id: str, action: str, detail: str = "",
                 ip: str = "", phone: str = "") -> None:
    if action not in ACTIONS:
        log.warning("未知使用记录动作：%s", action)
        return
    try:
        with store.conn() as c:
            c.execute("INSERT INTO vq_activity (user_id, phone, action, detail, ip, created_at) "
                      "VALUES (%s,%s,%s,%s,%s,%s)",
                      (user_id or "", (phone or "")[:64], action,
                       (detail or "")[:255], (ip or "")[:64], time.time()))
    except Exception as e:                      # 审计失败只告警，不影响主流程
        log.warning("使用记录写入失败（%s %s）：%s", action, user_id, e)


# ── 查询 ──────────────────────────────────────────────────────
def _range(start: str, end: str) -> tuple[float | None, float | None]:
    """'YYYY-MM-DD'（兼容 YYYYMMDD）→ [start 00:00, end+1d 00:00)；空返回 (None, None)。"""
    def _ts(v: str, day_offset: int = 0) -> float:
        v = v.replace("-", "")
        dt = datetime.strptime(v, "%Y%m%d")
        return time.mktime(dt.timetuple()) + day_offset * 86400
    lo = _ts(start) if start else None
    hi = (_ts(end, 1) - 1) if end else None     # 含 end 当天最后一秒
    if lo is not None and hi is not None and lo > hi:
        raise ValueError("开始日期不能晚于结束日期")
    return lo, hi


def _page(page: int, size: int) -> tuple[int, int]:
    page = max(1, page)
    size = min(max(1, size), 100)
    return page, size


def list_users(q: str = "", start: str = "", end: str = "",
               page: int = 1, size: int = 20) -> dict:
    """注册用户查询：关键词（手机号/姓名/机构 模糊）+ 注册时间区间；附策略/回测量与最近登录。"""
    lo, hi = _range(start, end)
    page, size = _page(page, size)
    where, args = ["1=1"], []
    if q := (q or "").strip():
        where.append("(u.phone LIKE %s OR u.person_name LIKE %s OR u.org_name LIKE %s)")
        args += [f"%{q}%"] * 3
    if lo is not None:
        where.append("u.created_at >= %s"); args.append(lo)
    if hi is not None:
        where.append("u.created_at <= %s"); args.append(hi)
    cond = " AND ".join(where)
    with store.conn() as c:
        total = int(c.execute(f"SELECT COUNT(*) AS n FROM vq_user u WHERE {cond}",
                              args).fetchone()["n"])
        rows = c.execute(
            f"""SELECT u.id, u.phone, u.person_name, u.org_name, u.is_admin, u.created_at,
                       (u.mcp_token <> '') AS own_mcp,
                       (SELECT COUNT(*) FROM strategy s WHERE s.owner_id=u.id) AS n_strategies,
                       (SELECT COUNT(*) FROM backtest_run b JOIN strategy s2 ON s2.id=b.strategy_id
                        WHERE s2.owner_id=u.id) AS n_runs,
                       (SELECT MAX(t2.created_at) FROM vq_session t2 WHERE t2.user_id=u.id) AS last_login
                FROM vq_user u WHERE {cond}
                ORDER BY u.is_admin DESC, u.created_at DESC
                LIMIT %s OFFSET %s""", args + [size, (page - 1) * size]).fetchall()
    return {"items": [dict(r) for r in rows], "total": total, "page": page, "size": size}


def list_activities(action: str = "", q: str = "", start: str = "", end: str = "",
                    page: int = 1, size: int = 20) -> dict:
    """使用记录查询：动作 + 关键词（手机号/姓名/机构）+ 时间区间，按时间倒序分页。"""
    if action and action not in ACTIONS:
        raise ValueError("未知动作类型")
    lo, hi = _range(start, end)
    page, size = _page(page, size)
    where, args = ["1=1"], []
    if action:
        where.append("a.action=%s"); args.append(action)
    if q := (q or "").strip():
        where.append("(a.phone LIKE %s OR u.person_name LIKE %s OR u.org_name LIKE %s)")
        args += [f"%{q}%"] * 3
    if lo is not None:
        where.append("a.created_at >= %s"); args.append(lo)
    if hi is not None:
        where.append("a.created_at <= %s"); args.append(hi)
    cond = " AND ".join(where)
    with store.conn() as c:
        total = int(c.execute(
            f"SELECT COUNT(*) AS n FROM vq_activity a LEFT JOIN vq_user u ON u.id=a.user_id "
            f"WHERE {cond}", args).fetchone()["n"])
        rows = c.execute(
            f"""SELECT a.id, a.phone, a.action, a.detail, a.ip, a.created_at,
                       u.person_name, u.org_name, u.is_admin
                FROM vq_activity a LEFT JOIN vq_user u ON u.id=a.user_id
                WHERE {cond} ORDER BY a.id DESC LIMIT %s OFFSET %s""",
            args + [size, (page - 1) * size]).fetchall()
    return {"items": [dict(r) for r in rows], "total": total, "page": page, "size": size}
