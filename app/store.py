"""本地存储：SQLite 单文件库（业务数据与行情缓存同库不同表）。

下载源码、配置好 MCP 与模型后即可直接运行，不需要安装/连接任何数据库服务。
数据库文件路径由 config.toml 的 [storage].path 决定（默认 data/vibequant.db），
首次启动自动创建；WAL 模式支持多线程/子进程并发读，写操作由 SQLite 串行化。

调用侧保持 `with store.conn() as c: c.execute(...).fetchone()` 的链式写法。
"""
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from . import config

_BOOTSTRAP_LOCK = threading.Lock()
_BOOTSTRAPPED = False


class Cursor:
    """sqlite3 游标包装：execute() 返回自身，行结果转 dict；兼容 `%s` 占位符。"""

    def __init__(self, connection: sqlite3.Connection):
        self._c = connection.cursor()

    def execute(self, query: str, args=None):
        self._c.execute(query.replace("%s", "?"), args or ())
        return self

    def fetchone(self) -> dict | None:
        row = self._c.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self) -> list[dict]:
        return [dict(r) for r in self._c.fetchall()]

    @property
    def rowcount(self) -> int:
        return self._c.rowcount

    @property
    def lastrowid(self) -> int | None:
        return self._c.lastrowid


def _connect() -> sqlite3.Connection:
    path = Path(config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA busy_timeout=30000")
    return c


def ensure_database() -> None:
    """确保库文件与目录存在（SQLite 首次连接即建文件，无需建库语句）。"""
    global _BOOTSTRAPPED
    if _BOOTSTRAPPED:
        return
    with _BOOTSTRAP_LOCK:
        if _BOOTSTRAPPED:
            return
        Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)
        c = _connect()
        c.close()
        _BOOTSTRAPPED = True


@contextmanager
def conn(_database: str | None = None) -> Iterator[Cursor]:
    """单事务游标：成功 commit、异常 rollback。"""
    connection = _connect()
    try:
        cur = Cursor(connection)
        yield cur
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
