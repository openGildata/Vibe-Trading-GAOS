"""本地 SQLite 持久化：strategy / strategy_version / backtest_run 等七张表。

版本不可变：修改即新增；回测记录挂版本并保存参数快照，保证任何历史结果可复现。
业务库与行情缓存同库，库/表均由 init_db() 幂等创建。
"""
import json
import time
import uuid

from . import store

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS strategy (
        id          VARCHAR(32) PRIMARY KEY,
        name        VARCHAR(255) NOT NULL,
        description TEXT,
        owner_id    VARCHAR(32) NOT NULL DEFAULT '',       -- 归属账号（vq_user.id）
        created_at  DOUBLE NOT NULL,
        pinned      INTEGER NOT NULL DEFAULT 0,
        gen_trace   TEXT                                   -- 生成过程步骤 JSON（思路/工具/校验），历史会话回放用
    )""",
    """CREATE TABLE IF NOT EXISTS strategy_version (
        id           VARCHAR(32) PRIMARY KEY,
        strategy_id  VARCHAR(32) NOT NULL,
        ver          INTEGER NOT NULL,
        code         TEXT NOT NULL,
        params_json  TEXT NOT NULL,
        source       VARCHAR(16) NOT NULL DEFAULT 'ai',    -- ai | human | template | optimize | fix
        code_hash    VARCHAR(64) NOT NULL,
        created_at   DOUBLE NOT NULL,
        UNIQUE(strategy_id, ver)
    )""",
    """CREATE TABLE IF NOT EXISTS backtest_run (
        id                VARCHAR(32) PRIMARY KEY,
        version_id        VARCHAR(32) NOT NULL,
        strategy_id       VARCHAR(32) NOT NULL,
        status            VARCHAR(16) NOT NULL DEFAULT 'pending',
        start_dt          VARCHAR(16) NOT NULL,
        end_dt            VARCHAR(16) NOT NULL,
        init_cash         DOUBLE NOT NULL,
        params_snapshot   TEXT NOT NULL,
        metrics_json      TEXT,
        equity_curve_json TEXT,
        trades_json       TEXT,
        positions_json    TEXT,                          -- 期末持仓快照（风险诊断输入）
        position_snapshots_json TEXT,                    -- 每日收盘持仓
        diagnosis_status  VARCHAR(16),
        diagnosis_json    TEXT,
        report_html       TEXT,
        error             TEXT,
        duration_sec      DOUBLE,
        created_at        DOUBLE NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS shadow_account (
        id          VARCHAR(32) PRIMARY KEY,
        name        VARCHAR(80) NOT NULL,
        strategy_id VARCHAR(32) NOT NULL,
        version_id  VARCHAR(32) NOT NULL,          -- 绑定版本快照（策略更新不影响影子盘）
        cash        DOUBLE NOT NULL,
        base_cash   DOUBLE NOT NULL,               -- 初始资金（收益率基准）
        status      VARCHAR(16) NOT NULL DEFAULT 'active',
        last_run    VARCHAR(16),
        day_index   INTEGER NOT NULL DEFAULT 0,
        state_json  TEXT,
        created_at  DOUBLE NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS shadow_position (
        account_id VARCHAR(32) NOT NULL,
        code       VARCHAR(16) NOT NULL,
        name       VARCHAR(64),
        shares     BIGINT NOT NULL,
        avg_cost   DOUBLE NOT NULL,
        price      DOUBLE,
        PRIMARY KEY(account_id, code)
    )""",
    """CREATE TABLE IF NOT EXISTS shadow_trade (
        id         VARCHAR(32) PRIMARY KEY,
        account_id VARCHAR(32) NOT NULL,
        date       VARCHAR(16) NOT NULL,
        code       VARCHAR(16) NOT NULL,
        name       VARCHAR(64),
        side       VARCHAR(8) NOT NULL,            -- buy | sell
        shares     BIGINT NOT NULL,
        price      DOUBLE NOT NULL,
        value      DOUBLE NOT NULL,
        created_at DOUBLE NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS shadow_curve (
        account_id VARCHAR(32) NOT NULL,
        date       VARCHAR(16) NOT NULL,
        equity     DOUBLE NOT NULL,
        cash       DOUBLE NOT NULL,
        PRIMARY KEY(account_id, date)
    )""",
)

INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_strategy_owner ON strategy(owner_id)",
    "CREATE INDEX IF NOT EXISTS idx_bt_strategy ON backtest_run(strategy_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_bt_version ON backtest_run(version_id)",
    "CREATE INDEX IF NOT EXISTS idx_st_account ON shadow_trade(account_id, created_at)",
)


def init_db():
    store.ensure_database()
    with store.conn() as c:
        for stmt in SCHEMA:
            c.execute(stmt)
        for stmt in INDEXES:
            c.execute(stmt)


def recover_zombies() -> int:
    """服务重启恢复：把上次进程遗留的 pending/running 回测与诊断标记为 failed。

    执行线程/子进程随进程退出已丢失，DB 状态若不纠正，前端轮询会永久打转。
    """
    with store.conn() as c:
        n = c.execute("UPDATE backtest_run SET status='failed', "
                      "error='服务重启导致运行中断，请重新回测' "
                      "WHERE status IN ('pending','running')").rowcount
        m = c.execute("UPDATE backtest_run SET diagnosis_status='failed', "
                      "diagnosis_json=? WHERE diagnosis_status='running'",
                      ('{"error": "服务重启导致诊断中断"}',)).rowcount
        return n + m


def _now(): return time.time()
def _uid(): return uuid.uuid4().hex[:12]


# ── strategy ──────────────────────────────────────────────────
def create_strategy(name: str, description: str = "", owner_id: str = "") -> str:
    sid = _uid()
    with store.conn() as c:
        c.execute("INSERT INTO strategy (id, name, description, owner_id, created_at, "
                  "pinned) VALUES (%s,%s,%s,%s,%s,0)",
                  (sid, name, description, owner_id, _now()))
    return sid


def strategy_owner(strategy_id: str) -> str | None:
    """策略归属账号 id；不存在返回 None（路由层据此做 404/越权拦截）。"""
    with store.conn() as c:
        r = c.execute("SELECT owner_id FROM strategy WHERE id=%s",
                      (strategy_id,)).fetchone()
    return r["owner_id"] if r else None


def rename_strategy(strategy_id: str, name: str) -> bool:
    with store.conn() as c:
        r = c.execute("UPDATE strategy SET name=%s WHERE id=%s", (name[:120], strategy_id))
        return r.rowcount > 0


def set_pinned(strategy_id: str, pinned: bool) -> bool:
    with store.conn() as c:
        r = c.execute("UPDATE strategy SET pinned=%s WHERE id=%s",
                      (1 if pinned else 0, strategy_id))
        return r.rowcount > 0


def set_gen_trace(strategy_id: str, steps: list[dict]) -> None:
    """保存生成过程步骤（思路/工具调用/校验/修复），供历史会话回放。"""
    with store.conn() as c:
        c.execute("UPDATE strategy SET gen_trace=%s WHERE id=%s",
                  (json.dumps(steps, ensure_ascii=False), strategy_id))


def append_gen_trace(strategy_id: str, steps: list[dict]) -> None:
    """迭代/修复的新步骤追加到既有轨迹之后（历史会话可完整回放）。"""
    with store.conn() as c:
        r = c.execute("SELECT gen_trace FROM strategy WHERE id=%s", (strategy_id,)).fetchone()
        old = json.loads(r["gen_trace"]) if r and r["gen_trace"] else []
        c.execute("UPDATE strategy SET gen_trace=%s WHERE id=%s",
                  (json.dumps(old + steps, ensure_ascii=False), strategy_id))


def shadow_accounts_of(strategy_id: str) -> list[str]:
    with store.conn() as c:
        return [r["id"] for r in c.execute(
            "SELECT id FROM shadow_account WHERE strategy_id=%s", (strategy_id,)).fetchall()]


def delete_strategy(strategy_id: str) -> bool:
    # 级联清理关联影子账户（策略删除后账户无法再补跑，避免 INNER JOIN 下无声消失）
    aids = shadow_accounts_of(strategy_id)
    with store.conn() as c:
        for aid in aids:
            for t in ("shadow_position", "shadow_trade", "shadow_curve"):
                c.execute(f"DELETE FROM {t} WHERE account_id=%s", (aid,))
        c.execute("DELETE FROM shadow_account WHERE strategy_id=%s", (strategy_id,))
        c.execute("DELETE FROM backtest_run WHERE strategy_id=%s", (strategy_id,))
        c.execute("DELETE FROM strategy_version WHERE strategy_id=%s", (strategy_id,))
        r = c.execute("DELETE FROM strategy WHERE id=%s", (strategy_id,))
        return r.rowcount > 0


def list_strategies(owner_id: str):
    with store.conn() as c:
        rows = c.execute(
            """SELECT s.*, COUNT(v.id) AS n_versions,
                      (SELECT COUNT(*) FROM backtest_run b WHERE b.strategy_id = s.id) AS n_runs,
                      (SELECT COUNT(*) FROM strategy_version v3
                        WHERE v3.strategy_id = s.id AND v3.source = 'optimize') AS n_optimize,
                      (SELECT metrics_json FROM backtest_run b
                        WHERE b.strategy_id = s.id AND b.status='done'
                        ORDER BY created_at DESC LIMIT 1) AS last_metrics
               FROM strategy s LEFT JOIN strategy_version v ON v.strategy_id = s.id
               WHERE s.owner_id=%s
               GROUP BY s.id ORDER BY s.pinned DESC, s.created_at DESC""",
            (owner_id,)
        ).fetchall()
    return [dict(r) for r in rows]


# ── version ────────────────────────────────────────────────────
def save_version(strategy_id: str, code: str, params: dict, source: str = "ai") -> dict:
    import hashlib
    with store.conn() as c:
        row = c.execute(
            "SELECT COALESCE(MAX(ver),0)+1 AS next_ver FROM strategy_version WHERE strategy_id=%s",
            (strategy_id,),
        ).fetchone()
        ver = row["next_ver"]
        vid = _uid()
        c.execute(
            "INSERT INTO strategy_version (id,strategy_id,ver,code,params_json,source,"
            "code_hash,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (vid, strategy_id, ver, code, json.dumps(params, ensure_ascii=False), source,
             hashlib.sha256(code.encode()).hexdigest()[:16], _now()),
        )
    return {"version_id": vid, "ver": ver}


def get_version(version_id: str):
    with store.conn() as c:
        r = c.execute("SELECT * FROM strategy_version WHERE id=%s", (version_id,)).fetchone()
    return dict(r) if r else None


def latest_version(strategy_id: str):
    with store.conn() as c:
        r = c.execute(
            "SELECT * FROM strategy_version WHERE strategy_id=%s ORDER BY ver DESC LIMIT 1",
            (strategy_id,),
        ).fetchone()
    return dict(r) if r else None


def strategy_detail(strategy_id: str):
    with store.conn() as c:
        s = c.execute("SELECT * FROM strategy WHERE id=%s", (strategy_id,)).fetchone()
        if not s:
            return None
        versions = c.execute(
            "SELECT id, ver, source, code_hash, created_at FROM strategy_version "
            "WHERE strategy_id=%s ORDER BY ver DESC", (strategy_id,)
        ).fetchall()
        runs = c.execute(
            "SELECT b.id, b.version_id, b.status, b.start_dt, b.end_dt, b.created_at, "
            "b.metrics_json, b.duration_sec, v.source AS version_source, v.ver AS version_ver "
            "FROM backtest_run b LEFT JOIN strategy_version v ON v.id=b.version_id "
            "WHERE b.strategy_id=%s ORDER BY b.created_at DESC LIMIT 20",
            (strategy_id,),
        ).fetchall()
    return {"strategy": dict(s), "versions": [dict(v) for v in versions],
            "runs": [dict(r) for r in runs]}


# ── backtest run ───────────────────────────────────────────────
def create_run(version_id: str, strategy_id: str, start_dt: str, end_dt: str,
               cash: float, params_snapshot: dict) -> str:
    rid = _uid()
    with store.conn() as c:
        c.execute(
            "INSERT INTO backtest_run (id,version_id,strategy_id,status,start_dt,end_dt,"
            "init_cash,params_snapshot,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (rid, version_id, strategy_id, "pending", start_dt, end_dt, cash,
             json.dumps(params_snapshot, ensure_ascii=False), _now()),
        )
    return rid


def set_run_status(run_id: str, status: str, metrics: dict | None = None,
                   curve: list | None = None, trades: list | None = None,
                   position_snapshots: list | None = None,
                   error: str | None = None, duration: float | None = None):
    with store.conn() as c:
        c.execute(
            """UPDATE backtest_run SET status=%s, metrics_json=%s, equity_curve_json=%s,
               trades_json=%s, position_snapshots_json=%s, error=%s, duration_sec=%s WHERE id=%s""",
            (status,
             json.dumps(metrics, ensure_ascii=False) if metrics else None,
             json.dumps(curve, ensure_ascii=False) if curve else None,
             json.dumps(trades, ensure_ascii=False) if trades else None,
             json.dumps(position_snapshots, ensure_ascii=False) if position_snapshots else None,
             error, duration, run_id),
        )




def get_run(run_id: str):
    with store.conn() as c:
        r = c.execute(
            """SELECT b.*, v.source AS version_source, v.ver AS version_ver
               FROM backtest_run b LEFT JOIN strategy_version v ON v.id=b.version_id
               WHERE b.id=%s""", (run_id,)).fetchone()
    return dict(r) if r else None


# ── 风险诊断 ──────────────────────────────────────────────────
def set_final_positions(run_id: str, positions: list) -> None:
    """保存回测期末持仓快照（风险诊断输入）。"""
    with store.conn() as c:
        c.execute("UPDATE backtest_run SET positions_json=%s WHERE id=%s",
                  (json.dumps(positions, ensure_ascii=False), run_id))


def set_diagnosis(run_id: str, status: str, data: dict | None = None,
                  report_html: str | None = None) -> None:
    """更新风险诊断状态、摘要与报告全文（单条 UPDATE，要么全写要么全不写）。

    report_html 只在 done 时给值；running/failed 传 None 即清掉上一轮报告，
    否则会留下与摘要脱节的孤儿 HTML。报告存库而非容器磁盘：重新打镜像部署不丢历史。
    """
    with store.conn() as c:
        c.execute("UPDATE backtest_run SET diagnosis_status=%s, diagnosis_json=%s, "
                  "report_html=%s WHERE id=%s",
                  (status,
                   json.dumps(data, ensure_ascii=False) if data is not None else None,
                   report_html, run_id))


def get_diagnosis(run_id: str):
    with store.conn() as c:
        r = c.execute(
            "SELECT diagnosis_status, diagnosis_json, positions_json, start_dt, end_dt, "
            "status AS run_status, strategy_id FROM backtest_run WHERE id=%s",
            (run_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["diagnosis"] = json.loads(d.pop("diagnosis_json")) if d["diagnosis_json"] else None
    d["positions"] = json.loads(d.pop("positions_json")) if d["positions_json"] else None
    return d


def list_strategy_risk(owner_id: str = "") -> list[dict]:
    """策略级风险诊断总览（香农风险管理视图数据源）。

    每个策略一行，取「优先已诊断 → 有期末持仓 → 最近完成」的一条回测；
    未回测过的策略也会出现（run_id 为 NULL），供前端判断能否发起诊断。
    """
    with store.conn() as c:
        rows = c.execute(
            """SELECT s.id AS strategy_id, s.name AS strategy_name, s.description,
                      v.ver AS latest_ver,
                      r.id AS run_id, r.status AS run_status, r.start_dt, r.end_dt,
                      r.diagnosis_status, r.diagnosis_json, r.metrics_json,
                      rv.ver AS run_ver, rv.source AS run_source,
                      COALESCE(json_array_length(r.positions_json), 0) AS n_positions,
                      (SELECT COUNT(*) FROM backtest_run b
                        WHERE b.strategy_id = s.id) AS n_runs,
                      (SELECT COUNT(*) FROM shadow_account a
                        WHERE a.strategy_id = s.id) AS n_shadow
               FROM strategy s
               LEFT JOIN strategy_version v ON v.strategy_id = s.id
                 AND v.ver = (SELECT MAX(ver) FROM strategy_version
                               WHERE strategy_id = s.id)
               LEFT JOIN backtest_run r ON r.id = (
                 SELECT b.id FROM backtest_run b
                 WHERE b.strategy_id = s.id AND b.status = 'done'
                 ORDER BY (b.diagnosis_status = 'done') DESC,
                          json_array_length(b.positions_json) DESC,
                          b.created_at DESC LIMIT 1)
               LEFT JOIN strategy_version rv ON rv.id = r.version_id
               WHERE s.owner_id=%s
               ORDER BY s.pinned DESC, s.created_at DESC""", (owner_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["diagnosis"] = json.loads(d["diagnosis_json"]) if d["diagnosis_json"] else None
        d["metrics"] = json.loads(d["metrics_json"]) if d["metrics_json"] else None
        d.pop("diagnosis_json")
        d.pop("metrics_json")
        out.append(d)
    return out


# ── 影子账户（模拟盘） ────────────────────────────────────────
def create_shadow(name: str, strategy_id: str, version_id: str,
                  cash: float, last_run: str) -> str:
    aid = _uid()
    with store.conn() as c:
        c.execute("INSERT INTO shadow_account (id,name,strategy_id,version_id,cash,"
                  "base_cash,status,last_run,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                  (aid, name[:80], strategy_id, version_id, cash, cash, "active",
                   last_run, _now()))
    return aid


def list_shadow(owner_id: str = ""):
    with store.conn() as c:
        rows = c.execute(
            """SELECT a.*, s.name AS strategy_name, v.ver AS version_no,
                      (SELECT MAX(vv.ver) FROM strategy_version vv
                        WHERE vv.strategy_id = a.strategy_id) AS latest_ver,
                      (SELECT equity FROM shadow_curve cu WHERE cu.account_id=a.id
                        ORDER BY cu.date DESC LIMIT 1) AS equity,
                      (SELECT COUNT(*) FROM shadow_position p WHERE p.account_id=a.id) AS n_pos
               FROM shadow_account a
               JOIN strategy s ON s.id=a.strategy_id
               JOIN strategy_version v ON v.id=a.version_id
               WHERE s.owner_id=%s
               ORDER BY a.created_at DESC""", (owner_id,)).fetchall()
    return [dict(r) for r in rows]


def set_shadow_version(aid: str, version_id: str) -> bool:
    """影子账户换绑策略版本（同步到最新；资金/持仓/曲线保留）。

    模块级状态必须一并清空：新版本的状态结构可能与旧版本完全不同，
    把旧 _state 还原进新策略会污染它的计数/缓存。day_index 保留——它是账户
    的日历位置（建仓以来跑了几个交易日），与绑哪个版本无关。
    """
    with store.conn() as c:
        r = c.execute("UPDATE shadow_account SET version_id=%s, state_json=NULL "
                      "WHERE id=%s", (version_id, aid))
        return r.rowcount > 0


def get_shadow(aid: str):
    with store.conn() as c:
        r = c.execute("SELECT * FROM shadow_account WHERE id=%s", (aid,)).fetchone()
    return dict(r) if r else None


def shadow_version_info(aid: str) -> dict:
    """单账户展示元数据：绑定版本号 / 策略最新版本号 / 策略名（详情弹窗头部）。"""
    with store.conn() as c:
        r = c.execute(
            """SELECT v.ver AS version_no, s.name AS strategy_name,
                      (SELECT MAX(vv.ver) FROM strategy_version vv
                        WHERE vv.strategy_id=a.strategy_id) AS latest_ver
               FROM shadow_account a
               JOIN strategy_version v ON v.id=a.version_id
               JOIN strategy s ON s.id=a.strategy_id
               WHERE a.id=%s""", (aid,)).fetchone()
    return dict(r) if r else {}


def save_shadow_run(aid: str, curve: list[dict], trades: list[dict],
                    positions: list[dict], cash: float, last_run: str,
                    state_json: str | None = None, day_index: int | None = None) -> None:
    """单事务写入一次补跑的全部结果（净值曲线/成交/持仓/现金/进度游标/策略状态）。

    原先分 4 次独立事务，进程在中间任意一步崩溃会留下「曲线已写但 last_run
    未推进」等半程状态，重跑即产生重复成交；合并为单事务后要么全写入要么全不写。

    state_json / day_index 必须与 last_run 同事务推进：策略模块级状态（如轮动
    计数）若独立提交，崩溃后重跑会让计数器重复前进。传 None 表示本次不涉及状态、
    保持原值不动（绝不写 NULL 覆盖，否则等于把已有状态清空）。
    """
    with store.conn() as c:
        for p in curve:
            c.execute("REPLACE INTO shadow_curve (account_id,date,equity,cash) "
                      "VALUES (%s,%s,%s,%s)",
                      (aid, p["date"], float(p["equity"]), float(p["cash"])))
        for t in trades:
            c.execute("INSERT INTO shadow_trade "
                      "(id, account_id, date, code, name, side, shares, price, value, created_at) "
                      "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                      (_uid(), aid, t["date"], t["code"], t.get("name"), t["side"],
                       int(t["shares"]), float(t["price"]), float(t["value"]), _now()))
        c.execute("DELETE FROM shadow_position WHERE account_id=%s", (aid,))
        for p in positions:
            c.execute("REPLACE INTO shadow_position "
                      "(account_id, code, name, shares, avg_cost, price) VALUES (%s,%s,%s,%s,%s,%s)",
                      (aid, p["code"], p.get("name"), int(p["shares"]),
                       float(p["avg_cost"]), p.get("price")))
        sets, vals = ["cash=%s", "last_run=%s"], [cash, last_run]
        if state_json is not None:
            sets.append("state_json=%s")
            vals.append(state_json)
        if day_index is not None:
            sets.append("day_index=%s")
            vals.append(int(day_index))
        vals.append(aid)
        c.execute(f"UPDATE shadow_account SET {', '.join(sets)} WHERE id=%s", vals)


def set_shadow_status(aid: str, status: str) -> bool:
    with store.conn() as c:
        r = c.execute("UPDATE shadow_account SET status=%s WHERE id=%s", (status, aid))
        return r.rowcount > 0


def delete_shadow(aid: str) -> bool:
    with store.conn() as c:
        for t in ("shadow_position", "shadow_trade", "shadow_curve"):
            c.execute(f"DELETE FROM {t} WHERE account_id=%s", (aid,))
        r = c.execute("DELETE FROM shadow_account WHERE id=%s", (aid,))
        return r.rowcount > 0


def get_shadow_positions(aid: str) -> list[dict]:
    with store.conn() as c:
        rows = c.execute("SELECT * FROM shadow_position WHERE account_id=%s "
                         "ORDER BY shares*price DESC", (aid,)).fetchall()
    return [dict(r) for r in rows]


def list_shadow_trades(aid: str, limit: int = 50) -> list[dict]:
    with store.conn() as c:
        rows = c.execute("SELECT * FROM shadow_trade WHERE account_id=%s "
                         "ORDER BY created_at DESC LIMIT %s", (aid, limit)).fetchall()
    return [dict(r) for r in rows]


def list_shadow_curve(aid: str) -> list[dict]:
    with store.conn() as c:
        rows = c.execute("SELECT date, equity, cash FROM shadow_curve "
                         "WHERE account_id=%s ORDER BY date", (aid,)).fetchall()
    return [dict(r) for r in rows]
