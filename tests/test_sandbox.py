"""AST 沙箱校验回归：import 白名单、危险内建、反射逃逸、dunder、with、必要结构。

纯单元测试，不连库不出网。真实策略（演示模板）必须零误伤通过。
"""
from pathlib import Path

from app import sandbox

VALID = ('STRATEGY_PARAMS = {"universe": ["600519.SH"]}\n\n'
         'def handle_bar(ctx, data):\n'
         '    order_target_percent(ctx, "600519.SH", 0.9)\n')


def problems(code: str) -> list[str]:
    return sandbox.validate(code)


# ── import 白名单 ──────────────────────────────────────────────
def test_allowed_imports_pass():
    code = ("import pandas as pd\nimport numpy\nimport math\n"
            "from datetime import datetime\nfrom collections import defaultdict\n"
            + VALID)
    assert problems(code) == []


def test_forbidden_import_blocked():
    for stmt in ("import os", "import requests", "import subprocess",
                 "from pathlib import Path", "import socket"):
        assert any("import" in p for p in problems(stmt + "\n" + VALID)), stmt


def test_dot_module_root_checked():
    assert problems("import os.path\n" + VALID) != []


# ── 危险内建 ───────────────────────────────────────────────────
def test_dangerous_builtins_blocked():
    for name in ("open", "eval", "exec", "compile", "__import__", "input",
                 "breakpoint", "globals", "locals", "vars", "memoryview"):
        code = VALID + f"\ndef _f(x):\n    return {name}(x)\n"
        assert any(name in p for p in problems(code)), name


def test_reflection_surface_blocked_with_hint():
    probs = problems(VALID + "\ndef _f(x):\n    return type(x)\n")
    assert any("isinstance" in p for p in probs)
    assert problems(VALID + "\ndef _f(x):\n    return dir(x)\n")


def test_isinstance_is_the_sanctioned_way():
    code = VALID + "\ndef _f(x):\n    return isinstance(x, int)\n"
    assert problems(code) == []


# ── 反射逃逸 ───────────────────────────────────────────────────
def test_getattr_constant_attr_allowed():
    """历史策略大量使用的防御式 getattr(bar, 'suspended', False) 必须放行。"""
    code = (VALID + "\ndef handle_bar2(ctx, data):\n"
            "    bar = data['600519.SH']\n"
            "    return getattr(bar, 'suspended', False)\n")
    assert problems(code) == []


def test_getattr_dynamic_attr_blocked():
    code = VALID + "\ndef _f(o, n):\n    return getattr(o, n)\n"
    assert any("动态属性名" in p for p in problems(code))


def test_getattr_dunder_blocked():
    code = VALID + "\ndef _f(o):\n    return getattr(o, '__class__')\n"
    assert any("dunder" in p for p in problems(code))


def test_getattr_alias_passing_blocked():
    """f = getattr 再 f(...) 的别名反射必须拦截。"""
    code = VALID + "\ndef _f(o):\n    f = getattr\n    return f(o, '__class__')\n"
    assert any("作为值传递" in p for p in problems(code))


def test_concatenated_dunder_blocked():
    """'__cla'+'ss__' 拼接 dunder：属性名非静态常量，按动态属性拦截。"""
    code = VALID + "\ndef _f(o):\n    return getattr(o, '__cla' + 'ss__')\n"
    assert problems(code)


# ── 属性访问与结构 ─────────────────────────────────────────────
def test_dunder_attribute_blocked():
    code = VALID + "\ndef _f(o):\n    return o.__globals__\n"
    assert any("__globals__" in p for p in problems(code))


def test_forbidden_module_attr_blocked():
    for mod in ("os", "sys", "subprocess", "socket", "shutil", "pathlib",
                "requests", "urllib", "httpx", "http", "ctypes"):
        code = VALID + f"\ndef _f():\n    return {mod}.getcwd()\n"
        assert problems(code), mod


def test_with_statement_blocked():
    code = VALID + "\ndef _f(path):\n    with open(path) as f:\n        return f\n"
    assert any("with" in p for p in problems(code))


def test_missing_handle_bar_reported():
    assert any("handle_bar" in p for p in problems('STRATEGY_PARAMS = {"universe": []}\n'))


def test_missing_params_dict_reported():
    assert any("STRATEGY_PARAMS" in p for p in problems("def handle_bar(ctx, data):\n    pass\n"))


def test_syntax_error_reported():
    assert any("语法错误" in p for p in problems("def broken(:\n"))


# ── universe 指数代码：指数不可当股票交易，必须改为成分股 ──────
def test_universe_index_codes_rejected_with_hint():
    code = ('STRATEGY_PARAMS = {"universe": ["000300.SH", "000905.SH"]}\n'
            'def handle_bar(ctx, data):\n    pass\n')
    probs = problems(code)
    hint = next(p for p in probs if "指数不能当股票交易" in p)
    assert "index_etf" in hint          # 未明确要成分股 → 首选指数 ETF
    assert "index_constituents" in hint # 明确要成分股 → 成分股路径


def test_universe_index_codes_rejected_mixed_and_legacy():
    for uni in ('["000300.SH", "600519.SH"]', '["000300.SZ"]'):  # 混合池 / 历史误码
        code = f'STRATEGY_PARAMS = {{"universe": {uni}}}\ndef handle_bar(ctx, data):\n    pass\n'
        assert any("指数不能当股票交易" in p for p in problems(code)), uni


def test_universe_stock_codes_still_pass():
    code = ('STRATEGY_PARAMS = {"universe": ["600519.SH", "000858.SZ", "000016.SZ"]}\n'
            'def handle_bar(ctx, data):\n    pass\n')   # 000016.SZ 深康佳A 是股票
    assert problems(code) == []


def test_shipped_demo_strategy_validates():
    """演示模板（真实存量策略样本）零误伤：这是白名单收紧的安全底线。"""
    demo = Path(__file__).resolve().parent.parent / "strategies" / "demo_dual_ma.py"
    assert problems(demo.read_text(encoding="utf-8")) == []
