"""账号体系（最基础版）：手机号注册登录 + 服务端会话表。

- 注册：手机号（1 开头 11 位）+ 机构/公司名称 + 姓名 + 密码（≥6 位）
- 登录：手机号+密码 → 随机 token（本地 SQLite vq_session 表，7 天有效）
- 密码存储：PBKDF2-HMAC-SHA256（20 万轮，随机盐），不落明文
"""
import hashlib
import hmac
import re
import secrets
import time
import uuid

import sqlite3

from . import store

SESSION_TTL_SEC = 7 * 24 * 3600          # 会话有效期：7 天
_PBKDF2_ROUNDS = 200_000

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS vq_user (
        id          VARCHAR(32) PRIMARY KEY,
        phone       VARCHAR(16) NOT NULL UNIQUE,
        password    VARCHAR(128) NOT NULL,          -- pbkdf2：salt$hash（不落明文）
        org_name    VARCHAR(128) NOT NULL,          -- 机构/公司名称
        person_name VARCHAR(64) NOT NULL,           -- 姓名
        is_admin    INTEGER NOT NULL DEFAULT 0,     -- 管理员标记
        mcp_token   VARCHAR(128) NOT NULL DEFAULT '',  -- 自备聚源问数 MCP 密钥（空=未配置）
        created_at  DOUBLE NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS vq_session (
        token      VARCHAR(64) PRIMARY KEY,
        user_id    VARCHAR(32) NOT NULL,
        expires_at DOUBLE NOT NULL,
        created_at DOUBLE NOT NULL
    )""",
)

INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_sess_user ON vq_session(user_id)",
)


def init_auth_tables() -> None:
    with store.conn() as c:
        for stmt in SCHEMA:
            c.execute(stmt)
        for stmt in INDEXES:
            c.execute(stmt)


# ── 口令哈希（不落明文） ──────────────────────────────────────
def hash_password(plain: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", plain.encode(), salt.encode(),
                                 _PBKDF2_ROUNDS).hex()
    return f"{salt}${digest}"


def verify_password(plain: str, stored: str) -> bool:
    try:
        salt, digest = stored.split("$", 1)
    except ValueError:
        return False
    calc = hashlib.pbkdf2_hmac("sha256", plain.encode(), salt.encode(),
                               _PBKDF2_ROUNDS).hex()
    return hmac.compare_digest(calc, digest)


def _validate_phone(phone: str) -> str:
    phone = (phone or "").strip()
    if not re.fullmatch(r"1\d{10}", phone):
        raise ValueError("手机号须为 1 开头的 11 位数字")
    return phone


def _validate_password(password: str) -> str:
    if not password or len(password) < 6:
        raise ValueError("密码至少 6 位")
    if len(password) > 64:
        raise ValueError("密码过长（上限 64 位）")
    return password


def _public(u: dict) -> dict:
    return {"id": u["id"], "phone": u["phone"], "org_name": u["org_name"],
            "person_name": u["person_name"], "is_admin": bool(u.get("is_admin", 0)),
            "has_mcp_token": bool(u.get("mcp_token"))}


# ── 聚源问数 MCP 密钥（按用户自备；空 = 未配置） ─────────
def _validate_mcp_token(token: str) -> str:
    token = (token or "").strip()
    if len(token) > 128:
        raise ValueError("密钥过长（上限 128 位）")
    if any(ch.isspace() for ch in token):
        raise ValueError("密钥不能包含空白字符")
    return token


def set_mcp_token(uid: str, token: str) -> str:
    """保存（空串即清除）当前账号自备的问数密钥；返回规范化后的值。"""
    token = _validate_mcp_token(token)
    with store.conn() as c:
        c.execute("UPDATE vq_user SET mcp_token=%s WHERE id=%s", (token, uid))
    return token


def get_mcp_token(uid: str) -> str:
    with store.conn() as c:
        r = c.execute("SELECT mcp_token FROM vq_user WHERE id=%s", (uid,)).fetchone()
    return str((r or {}).get("mcp_token") or "")


# ── 注册 / 登录 / 会话 ─────────────────────────────────────────
def register(phone: str, org_name: str, person_name: str, password: str) -> dict:
    """注册新账号；手机号已存在抛 ValueError。返回 {token, user}。"""
    phone = _validate_phone(phone)
    password = _validate_password(password)
    org_name = (org_name or "").strip()
    person_name = (person_name or "").strip()
    if not org_name:
        raise ValueError("机构/公司名称不能为空")
    if not person_name:
        raise ValueError("姓名不能为空")
    if len(org_name) > 120 or len(person_name) > 60:
        raise ValueError("机构名称或姓名过长")
    uid = uuid.uuid4().hex[:12]
    with store.conn() as c:
        dup = c.execute("SELECT id FROM vq_user WHERE phone=%s", (phone,)).fetchone()
        if dup:
            raise ValueError("该手机号已注册，请直接登录")
        c.execute("INSERT INTO vq_user (id, phone, password, org_name, person_name, "
                  "created_at) VALUES (%s,%s,%s,%s,%s,%s)",
                  (uid, phone, hash_password(password), org_name, person_name, time.time()))
    token = _create_session(uid)
    return {"token": token, "user": {"id": uid, "phone": phone,
                                     "org_name": org_name, "person_name": person_name,
                                     "is_admin": False}}


def login(phone: str, password: str) -> dict:
    """手机号 + 密码登录；凭据不匹配抛 ValueError。返回 {token, user}。"""
    phone = (phone or "").strip()
    with store.conn() as c:
        _purge_expired(c)
        u = c.execute("SELECT * FROM vq_user WHERE phone=%s", (phone,)).fetchone()
    if not u:
        raise ValueError("账号不存在，请先注册")
    if not verify_password(password or "", u["password"]):
        raise ValueError("手机号或密码不正确")
    token = _create_session(u["id"])
    return {"token": token, "user": _public(dict(u))}


def login_by_phone(phone: str) -> dict:
    """快捷入口登录：仅凭手机号换会话（仅演示用，由 [security].entry_enabled 控制）。"""
    phone = (phone or "").strip()
    with store.conn() as c:
        _purge_expired(c)
        u = c.execute("SELECT * FROM vq_user WHERE phone=%s", (phone,)).fetchone()
    if not u:
        raise ValueError("账号不存在，请先注册")
    token = _create_session(u["id"])
    return {"token": token, "user": _public(dict(u))}


# ── 免登录快捷入口（URL ?phone=）：内测期按号直登/建号，无任何凭据校验 ──
# 默认关闭（`[security].entry_enabled = true` 才启用）；自动建号的密码是随机值，不可用于密码登录。
ENTRY_ORG = "F1"
ENTRY_NAME_PREFIX = "F1用户"


def entry_login(phone: str) -> dict:
    """快捷入口：号码已存在直发会话；不存在按 ENTRY_ORG 自动建号后直发会话。

    只凭手机号发会话（内测期演示入口）——任何知道号码的人都能进入该账号，
    因此 HTTP 入口默认关闭，生产环境不得开启。返回 {token, user, created}。
    """
    phone = _validate_phone(phone)
    created = False
    with store.conn() as c:
        _purge_expired(c)
        u = c.execute("SELECT * FROM vq_user WHERE phone=%s", (phone,)).fetchone()
        if not u:
            uid = uuid.uuid4().hex[:12]
            person_name = f"{ENTRY_NAME_PREFIX}{secrets.randbelow(9000) + 1000}"
            try:
                c.execute("INSERT INTO vq_user (id, phone, password, org_name, person_name, "
                          "created_at) VALUES (%s,%s,%s,%s,%s,%s)",
                          (uid, phone, hash_password(secrets.token_urlsafe(32)), ENTRY_ORG,
                           person_name, time.time()))
                u = {"id": uid, "phone": phone, "org_name": ENTRY_ORG,
                     "person_name": person_name, "is_admin": 0}
                created = True
            except sqlite3.IntegrityError:
                # 并发同号同时建号：输的一方回读赢家，按已有账号直登
                u = c.execute("SELECT * FROM vq_user WHERE phone=%s", (phone,)).fetchone()
    token = _create_session(u["id"])
    return {"token": token, "user": _public(dict(u)), "created": created}


def logout(token: str) -> None:
    with store.conn() as c:
        c.execute("DELETE FROM vq_session WHERE token=%s", (token,))


def user_by_token(token: str) -> dict | None:
    """会话换用户；过期/不存在返回 None。只含公开字段（自备密钥不在此，见 session_context）。"""
    ctx = session_context(token)
    return ctx[0] if ctx else None


def session_context(token: str) -> tuple[dict, str] | None:
    """会话 → (公开用户, 自备问数密钥)；过期/不存在返回 None。

    登录中间件用：密钥只注入取数上下文，不进 request.state.user，避免被 /api/auth/me 回传。
    """
    if not token:
        return None
    with store.conn() as c:
        r = c.execute(
            """SELECT u.* FROM vq_session s JOIN vq_user u ON u.id=s.user_id
               WHERE s.token=%s AND s.expires_at > %s""",
            (token, time.time())).fetchone()
    if not r:
        return None
    row = dict(r)
    return _public(row), str(row.get("mcp_token") or "")


def _create_session(uid: str) -> str:
    token = secrets.token_hex(24)
    now = time.time()
    with store.conn() as c:
        _purge_expired(c)
        c.execute("INSERT INTO vq_session (token, user_id, expires_at, created_at) "
                  "VALUES (%s,%s,%s,%s)", (token, uid, now + SESSION_TTL_SEC, now))
    return token


def _purge_expired(c) -> None:
    c.execute("DELETE FROM vq_session WHERE expires_at < %s", (time.time(),))
