"""统一日志：集中配置格式与级别，各模块 logging.getLogger(name) 使用。

主进程在 FastAPI startup 调 setup()；回测子进程在入口 _worker 调 setup()（幂等）。

配置项（config.toml 的 [server]，VQ_* 环境变量可覆盖）：
  log_level    DEBUG/INFO/WARNING/ERROR，默认 INFO
  log_file     日志文件路径（默认空 = 只输出控制台/stdout）。
               Docker 部署不用设置：容器日志由 stdout 采集（docker logs）；
               本地长期运行建议指向 logs/ 下，便于窗口关掉后回看。
  log_max_mb   单个日志文件大小上限（MB），默认 10
  log_backup   滚动保留份数，默认 5（即 vibequant.log.1 ~ .5）

日志约定：只输出过程事实与耗时，绝不打印 token/key/完整 prompt（端点一律走
config.redact_url 之类的摘要，只显示服务名）。
"""
import logging
import multiprocessing as mp
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import config

_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_configured = False


def _env_or(name: str, value):
    """运行期环境变量优先（容器/命令行覆盖 config.toml）。"""
    return os.environ.get(name) or value


def _file_handler():
    """按 config.LOG_FILE 建文件 handler；未配置或不可写返回 None。

    主进程用滚动文件（限量）；回测/影子盘的 spawn 子进程只追加、不参与滚动——
    Windows 上两个进程同时 rename 同一文件会失败（logging error 噪声），交给主进程滚动。
    """
    path = (_env_or("VQ_LOG_FILE", config.LOG_FILE) or "").strip()
    if not path:
        return None
    try:
        p = Path(path).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        if mp.current_process().name != "MainProcess":
            return logging.FileHandler(p, mode="a", encoding="utf-8")
        return RotatingFileHandler(
            p, maxBytes=int(_env_or("VQ_LOG_MAX_MB", config.LOG_MAX_MB)) * 1024 * 1024,
            backupCount=int(_env_or("VQ_LOG_BACKUP", config.LOG_BACKUP)), encoding="utf-8")
    except OSError as e:            # 日志文件不可写不能拖垮服务：退回仅控制台
        print(f"[logger] 日志文件不可用（{type(e).__name__}: {e}），仅输出控制台",
              flush=True)
        return None


def _utf8_stdio() -> None:
    """把控制台流统一到 UTF-8，与文件 sink 的编码一致。

    Windows 下输出被管道接走时（isatty=False），Python 不走控制台宽字符 API，
    sys.stdout/stderr 回退到系统 ANSI 编码（zh-CN 为 cp936），于是同一份日志
    文件是 UTF-8、控制台却是 GBK，按 UTF-8 解码的终端显示乱码。真实控制台本来
    就是 UTF-8，这里等于无操作；Linux/Docker 同理。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:      # StringIO 等替身流没有该方法
            continue
        try:
            reconfigure(encoding="utf-8")
        except (ValueError, OSError):   # 流已关闭/不可重配：不能拖垮日志初始化
            pass


def setup() -> None:
    global _configured
    if _configured:
        return
    level = getattr(logging, (_env_or("VQ_LOG_LEVEL", config.LOG_LEVEL) or "INFO").upper(), logging.INFO)
    _utf8_stdio()
    fh = _file_handler()
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if fh:
        handlers.append(fh)
    logging.basicConfig(level=level, format=_FORMAT, datefmt="%m-%d %H:%M:%S",
                        handlers=handlers)
    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    # uvicorn 默认 dictConfig 给这三个 logger 挂独立控制台 handler（propagate=False），
    # 500 的 traceback 与访问日志只出现在启动窗口、不进 VQ_LOG_FILE，关掉窗口就无从排查。
    # 清空其 handler 改走 root（控制台 + 文件双 sink）。uvicorn 在 import app 之前完成
    # dictConfig，故这里的重定向不会被覆盖。
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    _configured = True


def get(name: str) -> logging.Logger:
    """取模块 logger（首次调用会自动完成全局配置，幂等）。"""
    setup()
    return logging.getLogger(name)


def describe() -> str:
    """日志配置摘要（启动横幅用）。"""
    sinks = ["控制台"]
    path = (_env_or("VQ_LOG_FILE", config.LOG_FILE) or "").strip()
    if path:
        sinks.append(f"文件 {path}（{config.LOG_MAX_MB}MB × {config.LOG_BACKUP} 滚动）")
    return (f"级别 {(config.LOG_LEVEL or 'INFO').upper()}，"
            f"输出 {' + '.join(sinks)}；改 config.toml [server].log_level 调级别")
