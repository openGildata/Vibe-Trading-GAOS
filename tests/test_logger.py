"""日志配置（纯单元）：控制台 sink 与文件 sink 的编码一致性。

Windows 下输出被管道接走时（isatty=False），Python 的 sys.stderr/sys.stdout 回退到
系统 ANSI 编码 cp936，而文件 sink 显式写 UTF-8。按 UTF-8 解码的终端（Qoder 控制台、
Git Bash）于是把控制台中文显示成乱码，同一份日志文件却正常。这里用 GBK 的
TextIOWrapper 真实复现该条件，断言落到 buffer 的字节而非 mock 调用。
"""
import io
import logging
import sys

import pytest


@pytest.fixture
def clean_logging(monkeypatch):
    """复位 logger 幂等标记并还原 root handler，避免污染其他用例。

    返回的 _setup() 在调用前再清一次 root.handlers：pytest 的日志插件会在 call
    阶段往 root 挂捕获 handler，使 basicConfig 变成空操作、handler 装不上。
    """
    from app import logger

    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    monkeypatch.setattr(logger, "_configured", False)

    def _setup():
        root.handlers = []
        logger.setup()

    yield _setup
    root.handlers = saved_handlers
    root.level = saved_level


def _gbk_stream():
    """GBK 编码的真实文本流：能编码中文，但产出的是 GBK 字节而非 UTF-8。"""
    buf = io.BytesIO()
    return buf, io.TextIOWrapper(buf, encoding="gbk", errors="replace",
                                 line_buffering=True)


def _assert_utf8(raw: bytes, expected: str):
    assert raw, "没有捕获到任何输出，用例本身失效"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        pytest.fail(f"控制台输出不是 UTF-8，字节为 {raw.hex(' ')}")
    assert expected in text


def test_console_sink_emits_utf8_when_stderr_is_gbk(clean_logging, monkeypatch):
    buf, stream = _gbk_stream()
    monkeypatch.setattr(sys, "stderr", stream)

    clean_logging()
    logging.getLogger("vq.test").info("中文测试")
    stream.flush()

    _assert_utf8(buf.getvalue(), "中文测试")


def test_stdout_emits_utf8_for_console_print(clean_logging, monkeypatch):
    """logger 自身的降级提示走 print→stdout，同样不能是 GBK。"""
    buf, stream = _gbk_stream()
    monkeypatch.setattr(sys, "stdout", stream)

    clean_logging()
    print("中文测试")
    stream.flush()

    _assert_utf8(buf.getvalue(), "中文测试")


def test_console_and_file_sinks_agree_on_utf8(clean_logging, monkeypatch, tmp_path):
    log_path = tmp_path / "vibequant.log"
    monkeypatch.setenv("VQ_LOG_FILE", str(log_path))
    buf, stream = _gbk_stream()
    monkeypatch.setattr(sys, "stderr", stream)

    clean_logging()
    logging.getLogger("vq.test").info("中文测试")
    stream.flush()
    for h in logging.getLogger().handlers:
        h.flush()

    _assert_utf8(buf.getvalue(), "中文测试")
    _assert_utf8(log_path.read_bytes(), "中文测试")


def test_setup_tolerates_stream_without_reconfigure(clean_logging, monkeypatch):
    """StringIO 没有 reconfigure：不能因为重配编码而让日志初始化崩掉。"""
    stream = io.StringIO()
    assert not hasattr(stream, "reconfigure")
    monkeypatch.setattr(sys, "stderr", stream)

    clean_logging()
    logging.getLogger("vq.test").info("中文测试")

    assert "中文测试" in stream.getvalue()

def test_uvicorn_errors_land_in_file_sink(clean_logging, monkeypatch, tmp_path):
    """uvicorn 默认给 uvicorn/uvicorn.error/uvicorn.access 挂独立控制台 handler
    （propagate=False），500 traceback 只出现在启动窗口、不进日志文件。
    setup() 必须把它们重定向到 root 的文件 sink，关掉窗口也能排查。"""
    log_path = tmp_path / "vibequant.log"
    monkeypatch.setenv("VQ_LOG_FILE", str(log_path))
    names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {n: (logging.getLogger(n).handlers[:], logging.getLogger(n).propagate)
             for n in names}
    for n in names:                      # 模拟 uvicorn dictConfig 之后的状态
        lg = logging.getLogger(n)
        lg.handlers = [logging.StreamHandler()]
        lg.propagate = False

    clean_logging()
    logging.getLogger("uvicorn.error").error("Traceback 测试：500")
    for h in logging.getLogger().handlers:
        h.flush()

    for n in names:
        assert logging.getLogger(n).handlers == []
        assert logging.getLogger(n).propagate is True
    assert "Traceback 测试：500" in log_path.read_text(encoding="utf-8")
    for n, (hs, pr) in saved.items():
        lg = logging.getLogger(n)
        lg.handlers, lg.propagate = hs, pr
