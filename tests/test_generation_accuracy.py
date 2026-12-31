"""策略生成链路准确性：沙箱边界、语料回归、寻优语义等价、端到端闭环。

四组断言：
  1 沙箱边界     每一类拦截项各一个反例（白名单外 import / 危险内建 / dunder /
                with / 反射别名 / 动态 getattr），以及合法写法必须放行。
                沙箱是 AI 出码的唯一安全边界，漏放一类即等于没有边界。
  2 语料回归      110 个合成策略版本（覆盖 ai/optimize/fix 三种来源与脏数据形态）
                必须全部通过沙箱、结构契约完整、候选池只含可交易标的。
  3 寻优语义等价  apply_params 只允许改 STRATEGY_PARAMS 字面量：替换后其余代码
                的 AST 必须逐节点一致，且新代码仍过沙箱、参数可 literal_eval 回读。
  4 端到端闭环    LLM 打桩 → 出码 → 沙箱 → 行情回测 → 落库建影子盘 → 增量补跑，
                全链路离线跑通并核对每一步产物。
"""
import ast
import json
from types import SimpleNamespace

import pytest

from app import agent, config, db, optimizer, runner, sandbox
from app.engine import metrics
from app.engine.backtest import BacktestEngine, _board_limit_pct
from app.mcp_client import (is_convertible_bond, is_etf_code, is_index_code,
                            untradeable_reason)

MINIMAL = '''STRATEGY_PARAMS = {"universe": ["600519.SH"], "short_window": 5}


def handle_bar(ctx, data):
    pass
'''

# 带嵌套字典、字符串内花括号、缩进的参数块：括号配对必须全部跳过
TRICKY_PARAMS = '''STRATEGY_PARAMS = {
    "universe": ["600519.SH"],
    "note": "含 { 与 } 的字符串",
    "nested": {"a": 1, "b": {"c": 2}},
}


KEEP_BEFORE = 1


def handle_bar(ctx, data):
    tpl = "{universe}"
    return tpl
'''


# ══ 1. 沙箱边界 ═════════════════════════════════════════════════
@pytest.mark.parametrize("mod", ["os", "sys", "subprocess", "socket", "requests",
                                 "urllib", "httpx", "ctypes", "pathlib", "shutil",
                                 "tempfile", "json", "random", "multiprocessing",
                                 "pickle", "threading"])
def test_sandbox_rejects_non_whitelisted_import(mod):
    problems = sandbox.validate(f"import {mod}\n" + MINIMAL)
    assert problems and any("禁止 import" in p for p in problems), mod


@pytest.mark.parametrize("stmt", ["from pathlib import Path", "from os import path",
                                  "import os.path", "import numpy.linalg"])
def test_sandbox_import_from_and_submodule_rules(stmt):
    problems = sandbox.validate(stmt + "\n" + MINIMAL)
    root = stmt.split()[1].split(".")[0]
    if root in sandbox.ALLOWED_IMPORTS:
        assert not problems, f"{stmt} 属白名单，不应被拦：{problems}"
    else:
        assert problems, f"{stmt} 应被拦"


def test_sandbox_allows_whitelisted_imports():
    src = ("import pandas as pd\nimport numpy\nimport math\nimport datetime\n"
           "from collections import defaultdict\nfrom itertools import chain\n"
           "import functools, statistics, decimal\n" + MINIMAL)
    assert sandbox.validate(src) == []


@pytest.mark.parametrize("name", sorted(sandbox.FORBIDDEN_NAMES))
def test_sandbox_rejects_each_forbidden_builtin(name):
    src = MINIMAL.replace("    pass\n", f"    {name}(x)\n")
    problems = sandbox.validate(src)
    assert problems and any(name in p for p in problems), f"内建 {name} 未被拦"


@pytest.mark.parametrize("attr", ["__class__", "__bases__", "__subclasses__",
                                  "__globals__", "__dict__", "__mro__", "__init__",
                                  "__loader__", "__spec__", "__reduce__"])
def test_sandbox_rejects_dunder_attribute_access(attr):
    src = MINIMAL.replace("    pass\n", f"    x = ().__class__.{attr}\n"
                          if attr != "__class__" else "    x = ().__class__\n")
    problems = sandbox.validate(src)
    assert problems and any(attr in p for p in problems), f"dunder {attr} 未被拦"


def test_sandbox_allows_dunder_name():
    """__name__ 是唯一放行的 dunder（模块自检常用）。"""
    src = MINIMAL.replace("    pass\n", "    if __name__ == 'user_strategy':\n        return\n")
    assert sandbox.validate(src) == []


def test_sandbox_rejects_with_statement():
    src = MINIMAL.replace("    pass\n", "    with open('f') as fh:\n        pass\n")
    problems = sandbox.validate(src)
    assert any("with 语句" in p for p in problems)


@pytest.mark.parametrize("src_body", [
    "    f = getattr\n    f(x, 'y')\n",                    # 反射函数当值传递
    "    getattr(obj, name)\n",                             # 动态属性名（变量）
    "    getattr(obj, 'a' + 'b')\n",                        # 拼接属性名
    "    getattr(obj, '__class__')\n",                      # 静态 dunder 属性名
    "    setattr(obj, name, 1)\n",
    "    delattr(obj, name)\n",
])
def test_sandbox_rejects_reflection_escape(src_body):
    problems = sandbox.validate(MINIMAL.replace("    pass\n", src_body))
    assert problems, f"反射逃逸未被拦：{src_body.strip()}"


def test_sandbox_allows_static_defensive_getattr():
    """getattr(bar, "suspended", False) 是历史策略大量使用的合法防御写法，必须放行。"""
    src = MINIMAL.replace("    pass\n", "    s = getattr(data, 'suspended', False)\n")
    assert sandbox.validate(src) == []


def test_sandbox_requires_handle_bar_and_params():
    assert any("handle_bar" in p for p in sandbox.validate("STRATEGY_PARAMS = {'universe': ['600519.SH']}\n"))
    assert any("STRATEGY_PARAMS" in p for p in sandbox.validate("def handle_bar(ctx, data):\n    pass\n"))
    assert any("语法错误" in p for p in sandbox.validate("def handle_bar(ctx, data:\n"))


@pytest.mark.parametrize("code,should_reject", [
    ("000300.SH", True), ("399006.SZ", True), ("000905.SH", True),
    ("510300.SH", False), ("159915.SZ", False), ("600519.SH", False),
])
def test_sandbox_rejects_index_in_universe_allows_etf(code, should_reject):
    """指数不可交易，必须在出码阶段就拦下并给出 index_etf/index_constituents 指引；
    指数 ETF 与股票放行。"""
    src = MINIMAL.replace('["600519.SH"]', f'["{code}"]')
    problems = sandbox.validate(src)
    hit = any("指数不能当股票交易" in p for p in problems)
    assert hit == should_reject, f"{code}: problems={problems}"


# ── 沙箱逃逸（已实测可执行任意代码） ────────────────────────────
_BUILTINS_ESCAPE = '''STRATEGY_PARAMS = {"universe": ["600519.SH"]}


def handle_bar(ctx, data):
    b = __builtins__
    ev = b["eval"] if isinstance(b, dict) else b.eval
    ev("__import__('os').getcwd()")
'''

_DEEP_ATTR_ESCAPE = '''import pandas
STRATEGY_PARAMS = {"universe": ["600519.SH"]}


def handle_bar(ctx, data):
    return pandas.io.common.os.getcwd()
'''


def test_sandbox_blocks_builtins_escape():
    """[D11 已修] __builtins__ 既进 FORBIDDEN_NAMES（名字引用）也不再豁免 dunder 属性访问。"""
    assert sandbox.validate(_BUILTINS_ESCAPE), "__builtins__ 逃逸未被拦"


def test_sandbox_blocks_deep_attribute_chain_to_os():
    """[D11 已修] FORBIDDEN_ATTRS 改为遍历整条属性链，pandas.io.common.os 被拦。"""
    assert sandbox.validate(_DEEP_ATTR_ESCAPE), "深层属性链取 os 未被拦"


def test_sandbox_escape_does_not_reach_execution():
    """[D11 已修] 端到端：逃逸代码在 _load_strategy 阶段即被拒，不会 exec。"""
    with pytest.raises(ValueError, match="沙箱校验失败"):
        runner._load_strategy(_BUILTINS_ESCAPE)


# ── 运行时层：AST 看不见的路径必须在执行时也拿不到入口 ──────────────
_NESTED_GETATTR_ESCAPE = '''import pandas
STRATEGY_PARAMS = {"universe": ["600519.SH"]}


def handle_bar(ctx, data):
    m = getattr(getattr(getattr(pandas, "io"), "common"), "os")
    return m.getcwd()
'''


def _load_and_call(code):
    """加载策略并用一个够用的桩 ctx 调用一次 handle_bar，返回其结果。"""
    mod = runner._load_strategy(code)
    ctx = SimpleNamespace(history=lambda c, n, field="close": [float(i) for i in range(n)],
                          log=lambda *a, **k: None,
                          portfolio=SimpleNamespace(
                              holdings=lambda: [], cash=1e6,
                              positions={}, value=lambda px=None: 1e6))
    return mod.handle_bar(ctx, {})


def test_nested_getattr_chain_cannot_reach_os_module():
    """嵌套 getattr 全是静态非 dunder 字符串，AST 层无从判断；
    运行时层靠「getattr 不得返回模块」断链——否则实测可执行 os.getcwd()。"""
    assert not sandbox.validate(_NESTED_GETATTR_ESCAPE), "此用例的前提是 AST 层放行"
    with pytest.raises(AttributeError, match="沙箱禁止 getattr 取模块"):
        _load_and_call(_NESTED_GETATTR_ESCAPE)


def test_runtime_builtins_have_no_eval_exec_open_type():
    """AST 黑名单是打地鼠，真正的边界是执行时能看到的 builtins。"""
    b = sandbox.safe_builtins()
    for name in ("eval", "exec", "compile", "open", "input", "breakpoint",
                 "globals", "locals", "vars", "dir", "type", "object",
                 "super", "__build_class__", "memoryview", "id"):
        assert name not in b, f"{name} 不该出现在受限 builtins 里"
    assert callable(b["__import__"])


def test_runtime_import_is_restricted_to_whitelist():
    """受限 __import__ 只放行 ALLOWED_IMPORTS，且拒绝相对导入。"""
    b = sandbox.safe_builtins()
    with pytest.raises(ImportError, match="沙箱禁止 import"):
        b["__import__"]("os")
    with pytest.raises(ImportError, match="沙箱禁止 import"):
        b["__import__"]("pandas", level=1)
    assert b["__import__"]("math").sqrt(4) == 2.0


@pytest.mark.parametrize("expr", ["eval('1+1')", "open('x')", "type(1)",
                                  "__import__('os').getcwd()", "object", "dir()"])
def test_forbidden_builtin_is_absent_at_runtime(expr):
    """危险内建要么被 AST 拦下（ValueError），要么在执行时查无此名（NameError）。"""
    code = ('STRATEGY_PARAMS = {"universe": ["600519.SH"]}\n'
            f"def handle_bar(ctx, data):\n    return {expr}\n")
    with pytest.raises((ValueError, NameError)):
        _load_and_call(code)


@pytest.mark.parametrize("stmt", [
    "return len(ctx.history('600519.SH', 5))",
    "return sum(ctx.history('600519.SH', 5)) / 5",
    "return sorted([3, 1, 2])[0], max([1, 2]), min([1, 2]), round(1.2345, 2)",
    "return [x * 2 for x in range(3)] + list('ab') + list((1,))",
    "return str(1) + 'x', float(1), int(1.9), bool(0), abs(-1)",
    "return isinstance(1, int), any([0]), all([1]), dict(a=1), set('ab'), tuple([1])",
    "return {k: v for k, v in zip('ab', [1, 2])}",
    "return next(iter([7]))",
    "try:\n        raise ValueError('x')\n    except ValueError as e:\n        return str(e)",
])
def test_legitimate_builtins_still_available_at_runtime(stmt):
    """收紧 builtins 不能误伤常见策略写法——否则全部已上线策略直接跑挂。"""
    code = ('STRATEGY_PARAMS = {"universe": ["600519.SH"]}\n'
            f"def handle_bar(ctx, data):\n    {stmt}\n")
    assert not sandbox.validate(code)
    assert _load_and_call(code) is not None


def test_whitelisted_library_imports_still_work_at_runtime():
    """白名单库照常可导入可用（含 from ... import 子名与别名）。"""
    code = '''import pandas as pd
import numpy as np
from collections import defaultdict
import math, datetime, itertools, functools, statistics, decimal
STRATEGY_PARAMS = {"universe": ["600519.SH"]}


def handle_bar(ctx, data):
    d = defaultdict(list)
    d["a"] = float(pd.Series([1.0, 2.0, 3.0]).mean())
    d["b"] = float(np.round(np.sqrt(2.0), 4))
    d["c"] = math.ceil(1.2) + statistics.mean([1, 2, 3])
    d["d"] = len(list(itertools.islice(itertools.count(), 3)))
    d["e"] = functools.reduce(lambda x, y: x + y, [1, 2])
    d["f"] = float(decimal.Decimal("1.5"))
    d["g"] = datetime.date(2024, 1, 1).year
    return dict(d)
'''
    assert not sandbox.validate(code)
    out = _load_and_call(code)
    assert out["a"] == 2.0 and out["g"] == 2024


def test_defensive_getattr_pattern_still_works():
    """getattr(bar, "suspended", False) 是历史策略的主流防御写法，必须保留。"""
    code = '''STRATEGY_PARAMS = {"universe": ["600519.SH"]}


def handle_bar(ctx, data):
    b = data.get("600519.SH")
    if b is None or getattr(b, "suspended", False):
        return "skip"
    return getattr(b, "close", 0.0)
'''
    assert not sandbox.validate(code)
    assert runner._load_strategy(code).handle_bar(
        None, {"600519.SH": SimpleNamespace(close=12.5)}) == 12.5


def test_getattr_cannot_reach_function_globals():
    """getattr 取 dunder 在运行时也被拒（AST 层之外的第二道）。"""
    b = sandbox.safe_builtins()
    with pytest.raises(AttributeError, match="dunder"):
        b["getattr"](test_getattr_cannot_reach_function_globals, "__globals__")


# ══ 2. 语料回归 ═════════════════════════════════════════════════
@pytest.fixture(scope="module")
def corpus(market):
    return market.corpus


def test_corpus_is_a_meaningful_regression_set(corpus):
    """语料必须够大且覆盖多种生成来源，否则通过率断言没有意义。"""
    assert len(corpus) >= 50, f"语料只有 {len(corpus)} 个版本"
    sources = {r["source"] for r in corpus}
    assert {"ai", "optimize"} <= sources, f"来源覆盖不足：{sources}"


def _untradeable_in(params: dict) -> list[str]:
    return [str(c) for c in (params.get("universe") or []) if untradeable_reason(str(c))]


@pytest.fixture(scope="module")
def corpus_clean(corpus):
    """universe 全部可交易的历史版本。

    快照里有 8 个版本把中证 .CSI 指数或可转债写进了候选池（D9/D10 修复前
    沙箱与 runner 两道防线都拦不住）。修复后沙箱会正确拒绝它们——那是存量
    脏数据而不是回归，必须从「全通过」断言里排除，并由
    test_corpus_versions_with_untradeable_universe_are_rejected 单独验证。
    """
    return [r for r in corpus
            if not _untradeable_in(json.loads(r["params_json"] or "{}"))]


def test_all_real_strategy_versions_pass_sandbox(corpus_clean):
    """候选池干净的语料版本必须通过沙箱——既有写法被新规则拦下即为回归。"""
    bad = []
    for r in corpus_clean:
        problems = sandbox.validate(r["code"])
        if problems:
            bad.append((r["id"], r["source"], problems[:2]))
    assert not bad, f"{len(bad)}/{len(corpus_clean)} 个语料版本未过沙箱：{bad[:5]}"


def test_corpus_versions_with_untradeable_universe_are_rejected(corpus, corpus_clean):
    """脏版本必须被拒，且拒绝理由要点名具体的问题代码——
    否则「拦下了」和「因为别的原因拦下了」分不开。"""
    clean_ids = {r["id"] for r in corpus_clean}
    legacy = [r for r in corpus if r["id"] not in clean_ids]
    assert len(legacy) >= 8, f"约定的脏版本至少 8 个，实际只找到 {len(legacy)}"
    for r in legacy:
        problems = sandbox.validate(r["code"])
        assert any("universe 含不可交易标的" in p for p in problems), \
            f"{r['id']} 未被拒：{problems[:2]}"
        joined = " ".join(problems)
        for code in _untradeable_in(json.loads(r["params_json"] or "{}")):
            assert code in joined, f"{r['id']} 的拒绝理由没点名 {code}"


def test_restricted_builtins_cover_every_builtin_the_corpus_uses(corpus):
    """收紧 builtins 的白名单必须由语料倒推，不能靠手写记忆——
    漏一个（如 dict）不会在沙箱校验时暴露，只会在回测跑到那一行时 NameError。"""
    import builtins as _b
    used: dict[str, int] = {}
    for r in corpus:
        tree = ast.parse(r["code"])
        for n in ast.walk(tree):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) \
                    and hasattr(_b, n.id):
                used[n.id] = used.get(n.id, 0) + 1
    assert used, "语料里没扫到任何内建调用，用例本身失效"
    safe = sandbox.safe_builtins()
    missing = sorted(k for k in used if k not in safe)
    assert not missing, f"受限 builtins 缺少语料在用的 {missing}（用量 {used}）"


def test_module_state_names_covers_the_corpus_state_idiom(corpus):
    """状态字段的挑选口径必须由语料倒推：漏掉既有策略在用的名字，
    等于对那批策略没修——它们在影子盘里照旧每次补跑归零。"""
    with_state, names_seen = 0, set()
    for r in corpus:
        names = sandbox.module_state_names(r["code"])
        names_seen |= names
        if names:
            with_state += 1
        # STRATEGY_PARAMS 是配置不是状态：换绑版本后必须取新值，绝不能被还原覆盖
        assert "STRATEGY_PARAMS" not in names, r["id"]
        tree = ast.parse(r["code"])
        funcs = {n.name for n in tree.body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        assert not (names & funcs), f"{r['id']} 把函数名当成了状态：{names & funcs}"
        assert not (names & {"pd", "np", "pandas", "numpy", "math", "datetime"}), \
            f"{r['id']} 把 import 名当成了状态：{names}"
    # 语料绝大多数版本声明 _state；留足余量但必须证明覆盖到了这个惯例
    assert "_state" in names_seen, f"未识别出语料的 _state 惯例，实得 {sorted(names_seen)}"
    assert with_state >= len(corpus) - 2, f"只有 {with_state}/{len(corpus)} 个版本被识别出模块级状态"


def test_corpus_initial_module_state_is_persistable(corpus_clean):
    """每个语料版本刚加载时的模块级状态都必须存得下。

    存不下就会被 snapshot_state 剔除，那批策略在影子盘里照旧每次补跑归零——
    修复对它们等于没生效，且只在日志里留一行 WARNING。
    """
    dropped = []
    for r in corpus_clean:
        mod = runner._load_strategy(r["code"])
        _, bad = sandbox.snapshot_state(mod, sandbox.module_state_names(r["code"]))
        if bad:
            dropped.append((r["id"], bad))
    assert not dropped, f"{len(dropped)} 个语料版本的初始状态无法持久化：{dropped[:5]}"


def test_every_corpus_version_loads_under_restricted_builtins(corpus_clean):
    """校验通过 ≠ 能执行：逐个把语料版本 exec 进受限命名空间，
    确保 STRATEGY_PARAMS / handle_bar 都能正常求值。"""
    bad = []
    for r in corpus_clean:
        try:
            mod = runner._load_strategy(r["code"])
            assert callable(mod.handle_bar)
            assert isinstance(getattr(mod, "STRATEGY_PARAMS", None), dict)
        except Exception as e:
            bad.append((r["id"], r["source"], f"{type(e).__name__}: {e}"[:110]))
    assert not bad, f"{len(bad)}/{len(corpus_clean)} 个语料版本在受限 builtins 下加载失败：{bad[:5]}"


def test_all_real_strategies_have_complete_structure(corpus):
    """结构契约：可解析、有 handle_bar、STRATEGY_PARAMS 可 literal_eval、
    universe 非空且不超上限、code_hash 与代码一致。"""
    import hashlib
    bad = []
    for r in corpus:
        code = r["code"]
        try:
            tree = ast.parse(code)
        except SyntaxError as e:
            bad.append((r["id"], f"语法错误 {e}"))
            continue
        names = {n.name for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        if "handle_bar" not in names:
            bad.append((r["id"], "缺 handle_bar"))
        params = json.loads(r["params_json"] or "{}")
        uni = params.get("universe") or []
        if not uni:
            bad.append((r["id"], "universe 为空"))
        if len(uni) > config.MAX_UNIVERSE:
            bad.append((r["id"], f"universe {len(uni)} 超上限 {config.MAX_UNIVERSE}"))
        if agent._extract_params(code) != params:
            bad.append((r["id"], "代码内 STRATEGY_PARAMS 与 params_json 快照不一致"))
        if r.get("code_hash") and                 r["code_hash"] != hashlib.sha256(code.encode()).hexdigest()[:16]:
            bad.append((r["id"], "code_hash 与代码不符（版本不可变性被破坏）"))
    assert not bad, f"{len(bad)} 个版本结构异常：{bad[:6]}"


def test_every_corpus_code_gets_a_sane_board_limit(corpus):
    """语料里出现过的每个代码都必须落到一个明确的涨跌停档位，不能是 0 或负数。"""
    codes = {str(c) for r in corpus
             for c in (json.loads(r["params_json"] or "{}")).get("universe") or []}
    assert len(codes) > 100, f"语料标的太少（{len(codes)}），覆盖不足"
    for code in codes:
        limit = _board_limit_pct(code, "")
        assert limit in set(sandbox.__dict__.get("_", None) or (5.0, 10.0, 20.0, 30.0)), \
            f"{code} 涨跌停档位异常：{limit}"


def test_csi_index_code_recognised_as_index():
    """[D9 已修] 中证 .CSI 号段整体判为指数——H00922.CSI / 000922.CSI 都是中证红利，
    合成语料保留该形态，验证分类器能否识别。"""
    for code in ("H00922.CSI", "000922.CSI", "930955.CSI", "h00922.csi"):
        assert is_index_code(code), f"{code} 未被识别为指数"
    assert untradeable_reason("H00922.CSI"), ".CSI 指数必须给出拒绝理由"


def test_convertible_bond_is_its_own_category_not_a_stock():
    """[D10 已修] 可转债有独立判定，并被 untradeable_reason 拒入候选池。

    不改成「免税的场内品种」是因为要正确撮合可转债得同时改 T+0、无涨跌停、
    盘中临时停牌、债券行情接口四处，而语料里只有 3 处，投入产出不划算。
    """
    for code in ("110043.SH", "113050.SH", "118025.SH", "123157.SZ", "128144.SZ"):
        assert is_convertible_bond(code), f"{code} 未被识别为可转债"
        assert untradeable_reason(code), f"{code} 必须被拒入候选池"
        assert not is_etf_code(code) and not is_index_code(code), \
            f"{code} 品类判定重叠"


@pytest.mark.parametrize("code", ["600519.SH", "000001.SZ", "300750.SZ", "688111.SH",
                                  "510300.SH", "159915.SZ", "920001.BJ"])
def test_tradeable_codes_are_not_rejected(code):
    """收紧品类判定不能误伤可交易标的——ETF/北交所/科创板都必须放行。"""
    assert not untradeable_reason(code), f"{code} 被误判为不可交易"
    assert not is_convertible_bond(code)


def test_corpus_leaked_untradeable_codes_are_now_all_rejected(corpus):
    """已入库的 110 个版本里有 13 处不可交易标的（10 处 .CSI 指数 + 3 处可转债），
    存量脏数据无法追溯修正，但分类器必须能把它们全部认出来——
    这条用例直接拿漏网的不可交易代码当输入，验证修复覆盖面。"""
    leaked = []
    for r in corpus:
        for code in (json.loads(r["params_json"] or "{}")).get("universe") or []:
            code = str(code)
            if code.upper().endswith(".CSI") or is_convertible_bond(code):
                leaked.append((r["id"], code))
    assert leaked, "语料快照里本该有已知的不可交易标的，用例前提变了"
    still_open = [(i, c) for i, c in leaked if not untradeable_reason(c)]
    assert not still_open, f"{len(still_open)} 处仍判为可交易：{still_open[:5]}"


def test_sandbox_rejects_convertible_bond_in_universe():
    """沙箱字面量检查与指数同一条出口，出码阶段就拦下而不是等回测静默缩水。"""
    src = MINIMAL.replace('["600519.SH"]', '["110043.SH"]')
    problems = sandbox.validate(src)
    assert any("可转债不能当股票撮合" in p for p in problems), problems


# ══ 3. 寻优：apply_params 语义等价 ══════════════════════════════
def _ast_body(code: str) -> list:
    """除 STRATEGY_PARAMS 赋值外，全部顶层语句的 AST dump（顺序敏感）。"""
    out = []
    for node in ast.parse(code).body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "STRATEGY_PARAMS" for t in node.targets):
            continue
        out.append(ast.dump(node, include_attributes=False))
    return out


def test_apply_params_changes_only_the_params_literal():
    cand = {"universe": ["600519.SH"], "short_window": 7, "long_window": 21}
    new = optimizer.apply_params(TRICKY_PARAMS, cand)
    # 参数字典之外的代码必须逐字节不变
    head = TRICKY_PARAMS[:TRICKY_PARAMS.index("{")]
    assert new.startswith(head)
    assert new.endswith(TRICKY_PARAMS[TRICKY_PARAMS.index("\n\n\nKEEP_BEFORE"):])
    # AST 级：除 STRATEGY_PARAMS 外全部语句完全一致
    assert _ast_body(new) == _ast_body(TRICKY_PARAMS)
    start = new.index("{")
    lit = new[start:optimizer._match_brace(new, start)]
    assert ast.literal_eval(lit) == cand


def test_apply_params_roundtrips_through_literal_eval():
    params = {"universe": ["600519.SH", "000001.SZ"], "lookback": 60,
              "weight": 0.45, "nested": {"a": [1, 2, 3]}, "flag": True, "label": "中文"}
    new = optimizer.apply_params(MINIMAL, params)
    assert agent._extract_params(new) == params


def test_apply_params_output_still_passes_sandbox(corpus_clean):
    """寻优改写后的代码必须仍能过沙箱——否则每个候选都会白跑一轮。"""
    bad = []
    for r in corpus_clean[:40]:
        params = json.loads(r["params_json"] or "{}")
        variants = optimizer.variants(params, max_trials=2)
        for _label, cand, _changes in variants:
            try:
                new = optimizer.apply_params(r["code"], cand)
            except RuntimeError as e:
                bad.append((r["id"], f"改写失败 {e}"))
                continue
            problems = sandbox.validate(new)
            if problems:
                bad.append((r["id"], problems[:2]))
    assert not bad, f"{len(bad)} 处寻优改写后未过沙箱：{bad[:4]}"


def test_match_brace_skips_strings_and_nested_dicts():
    start = TRICKY_PARAMS.index("{")
    end = optimizer._match_brace(TRICKY_PARAMS, start)
    assert TRICKY_PARAMS[end:].lstrip().startswith("KEEP_BEFORE"), \
        f"括号配对越界，尾部剩 {TRICKY_PARAMS[end:][:60]!r}"
    lit = TRICKY_PARAMS[start:end]
    parsed = ast.literal_eval(lit)
    assert parsed["note"] == "含 { 与 } 的字符串"
    assert parsed["nested"] == {"a": 1, "b": {"c": 2}}


def test_match_brace_raises_on_truncated_code():
    with pytest.raises(RuntimeError, match="括号不配对"):
        optimizer._match_brace('STRATEGY_PARAMS = {"a": 1', 17)


def test_apply_params_requires_literal_block():
    with pytest.raises(RuntimeError, match="没有可改写的 STRATEGY_PARAMS"):
        optimizer.apply_params("def handle_bar(ctx, data):\n    pass\n", {"a": 1})


def test_apply_params_preserves_indentation():
    indented = ("class C:\n"
                "    STRATEGY_PARAMS = {'universe': ['600519.SH'], 'k': 1}\n"
                "    def handle_bar(self, ctx, data):\n        pass\n")
    new = optimizer.apply_params(indented, {"universe": ["600519.SH"], "k": 2})
    assert "'k': 2" in new
    for line in new.splitlines()[1:]:
        if line.strip():
            assert line.startswith("    "), f"缩进被破坏：{line!r}"


# ── 候选参数生成 ────────────────────────────────────────────────
def test_tunable_skips_non_scalar_bool_and_bad_ident():
    params = {"universe": ["600519.SH"], "flag": True, "label": "x", "nested": {"a": 1},
              "edges": [1, 2], "none": None, "n": 20, "w": 0.45, "2bad": 3, "ok_1": 5}
    assert set(optimizer.tunable(params)) == {"n", "w", "ok_1"}


def test_tunable_handles_none_and_empty():
    assert optimizer.tunable(None) == [] and optimizer.tunable({}) == []


def test_keeps_order_preserves_short_lt_long_window():
    base = {"short_window": 5, "long_window": 20}
    assert optimizer._keeps_order(base, {"short_window": 8, "long_window": 20})
    assert not optimizer._keeps_order(base, {"short_window": 25, "long_window": 20})
    assert not optimizer._keeps_order(base, {"short_window": 20, "long_window": 20})
    # 反序关系同样要保持
    inv = {"short_window": 20, "long_window": 5}
    assert not optimizer._keeps_order(inv, {"short_window": 3, "long_window": 5})


def test_variants_never_break_window_ordering():
    """短均线必须始终短于长均线：所有候选都要满足，否则寻优会跑出无意义参数。"""
    base = {"universe": ["600519.SH"], "short_window": 5, "long_window": 20, "stop": 0.08}
    vs = optimizer.variants(base, max_trials=10)
    assert vs, "应能生成候选"
    for label, cand, changes in vs:
        assert cand["short_window"] < cand["long_window"], f"{label} 破坏了均线大小关系"
        assert len(changes) == 1, "每个候选只应改一个参数"
        assert set(cand) == set(base)


def test_variants_rotate_across_knobs_not_only_one():
    """逐参数轮转：前几个候选应覆盖不同旋钮，而不是同一旋钮的邻居。"""
    base = {"a": 10, "b": 20, "c": 30, "universe": ["600519.SH"]}
    vs = optimizer.variants(base, max_trials=3)
    touched = [list(ch)[0] for _l, _c, ch in vs]
    assert len(set(touched)) == 3, f"前 3 个候选只动了 {set(touched)}"


def test_in_range_boundaries():
    """int 走「窗口/根数」口径（1~250），float 走比例/幅度口径（0.001~1 或 0.01~1000）。
    注意 1000 作为 int 被拒、作为 float 被接受——这是两条分支的刻意差异。"""
    assert optimizer._in_range(1) and optimizer._in_range(250)
    assert not optimizer._in_range(0) and not optimizer._in_range(251)
    assert not optimizer._in_range(1000), "int 1000 超出窗口口径上限 250"
    assert optimizer._in_range(1000.0), "float 1000.0 落在幅度口径内"
    assert not optimizer._in_range(1000.1) and not optimizer._in_range(1001)
    assert optimizer._in_range(0.001) and optimizer._in_range(1.0)
    assert not optimizer._in_range(0.0) and not optimizer._in_range(-0.5)
    assert optimizer._in_range(0.01)
    assert not optimizer._in_range(True), "bool 是 int 子类，必须显式排除"
    assert not optimizer._in_range("5") and not optimizer._in_range(None)


def test_neighbours_keep_int_type():
    for v in optimizer._neighbours(20):
        assert isinstance(v, int), f"int 参数的邻居变成了 {type(v)}"
    assert 19 in optimizer._neighbours(20) and 21 in optimizer._neighbours(20)
    floats = optimizer._neighbours(0.4)
    assert all(isinstance(v, float) for v in floats)


# ── 评分 ────────────────────────────────────────────────────────
def test_score_formula_is_exact():
    """score = 年化 + 0.8×回撤 + 6×夏普 + 3×卡玛 + 0.2×(胜率-50)，手工精算。"""
    m = {"annual_return": 20.0, "max_drawdown": -10.0, "sharpe": 1.5,
         "calmar": 2.0, "win_rate": 60.0, "n_trades": 10, "n_days": 100}
    expect = 20.0 + 0.8 * (-10.0) + 6.0 * 1.5 + 3.0 * 2.0 + 0.2 * (60.0 - 50.0)
    assert optimizer.score(m) == round(expect, 3) == 29.0


def test_score_defaults_when_optional_fields_missing():
    base = {"annual_return": 20.0, "n_trades": 10, "n_days": 100}
    # 缺 win_rate → 按 50 计（偏移项为 0）；缺 dd/sharpe/calmar → 按 0 计
    assert optimizer.score(base) == round(20.0, 3)
    m = dict(base, win_rate=None, max_drawdown=None, sharpe=None, calmar=None)
    assert optimizer.score(m) == round(20.0, 3)


@pytest.mark.parametrize("override,why", [
    ({"n_trades": optimizer.MIN_TRADES - 1}, "成交笔数低于下限"),
    ({"n_days": optimizer.MIN_DAYS - 1}, "样本交易日低于下限"),
    ({"n_trades": 0}, "整段空仓"),
    ({"error": "回测失败"}, "回测报错"),
    ({"annual_return": None}, "缺年化收益"),
])
def test_score_returns_none_for_invalid_samples(override, why):
    m = {"annual_return": 20.0, "max_drawdown": -10.0, "sharpe": 1.5, "calmar": 2.0,
         "win_rate": 60.0, "n_trades": 10, "n_days": 100}
    m.update(override)
    assert optimizer.score(m) is None, why
    assert optimizer.score(None) is None and optimizer.score({}) is None


def test_brief_slices_only_key_metrics():
    m = {"annual_return": 1.0, "universe": ["x"], "equity_curve": [1, 2, 3], "trades": []}
    b = optimizer.brief(m)
    assert "universe" not in b and "equity_curve" not in b and "trades" not in b
    assert b["annual_return"] == 1.0
    assert optimizer.brief(None) == optimizer.brief({})


# ── 风险标注：样本内择优与回测口径必须显式披露 ──────────────────
def test_optimizer_caveat_discloses_insample_selection():
    """择优没有样本外验证，标注必须带上候选数、提升幅度与「N 选 1 会高估」的说明。

    前端一个「评分 3.2 → 5.8」的对比若不带口径，会被读成策略真的变好了。
    """
    text = optimizer.caveat(6, 4, 3.20, 5.80)
    assert "样本内择优" in text
    assert "6 个候选" in text and "4 个有效" in text
    assert "+2.60" in text                       # 提升是在同一份数据上量得的
    assert "滚动外验证" in text


def test_optimizer_caveat_handles_no_valid_candidate_and_no_baseline():
    assert "无有效候选可比" in optimizer.caveat(6, 0, 3.20)
    assert "未产生可比结论" in optimizer.caveat(0, 0, None)


def _bare_engine(codes):
    return BacktestEngine(SimpleNamespace(handle_bar=lambda ctx, _b: None),
                          codes, {}, {}, ["20260105"], 1_000_000.0)


def test_backtest_caveats_always_flag_survivorship_and_same_day_close():
    text = "\n".join(runner._caveats(["600519.SH"], [], [], _bare_engine(["600519.SH"]),
                                     {"bench_return": 5.0}))
    assert "幸存者偏差" in text                  # 候选池非时点数据
    assert "成交价" in text                      # 当日收盘既作信号又作成交价
    assert "不含分红" in text                    # 基准为不复权价格指数


def test_backtest_caveats_report_degraded_data():
    """部分标的无行情/取数异常、涨跌停依据缺失，都必须写进标注而不是只进日志。"""
    eng = _bare_engine(["a", "b", "c"])
    eng._no_pct_days = 7
    text = "\n".join(runner._caveats(["a", "b", "c"], ["b", "c"], ["c:HTTPError"], eng, {}))
    assert "3 只中 2 只区间内无行情" in text
    assert "实际参与撮合 1 只" in text
    assert "取数异常已跳过" in text
    assert "7 个标的日缺昨收" in text and "涨跌停拦截未生效" in text
    assert "不含分红" not in text                # 无基准数据时不硬凑这条


# ══ 4. Agent 出码契约 ═══════════════════════════════════════════
@pytest.mark.parametrize("text", [
    "说明\n```python\nprint(1)\n```",
    "```py\nprint(1)\n```",
    "```\nprint(1)\n```",
    "```PYTHON\nprint(1)\n```",
    "```python\nprint(1)\n",                 # 围栏未闭合（输出被长度上限截断）
    "```python\nprint(1)\n```\n```python\nprint(2)\n```",   # 取第一个
])
def test_extract_code_tolerates_fence_variants(text):
    assert agent._extract_code(text) == "print(1)"


def test_extract_code_handles_multipart_content_and_rejects_empty():
    assert agent._extract_code([{"text": "```python\n"}, {"text": "x=1\n```"}]) == "x=1"
    assert agent._extract_code("没有代码块") is None
    assert agent._extract_code("") is None
    assert agent._extract_code(None) is None


def test_extract_params_only_accepts_literal():
    assert agent._extract_params(MINIMAL) == {"universe": ["600519.SH"], "short_window": 5}
    dynamic = MINIMAL.replace('{"universe": ["600519.SH"], "short_window": 5}',
                              '{"universe": [c for c in codes]}')
    assert agent._extract_params(dynamic) == {}
    assert agent._extract_params("x = 1\n") == {}


def test_params_summary_is_readable():
    s = agent._params_summary({"universe": ["a", "b", "c"], "k": 1, "j": 2})
    assert "候选标的 3 只" in s and "k=1" in s
    assert agent._params_summary("not a dict") == ""


def test_narration_strips_code_blocks():
    assert agent._narration("说明A\n```python\ncode\n```\n说明B") == "说明A\n\n说明B"


# ── LLM 打桩：修复/迭代循环 ──────────────────────────────
def _resp(content, finish="stop", reasoning=None):
    msg = type("M", (), {"content": content, "tool_calls": None,
                         "reasoning_content": reasoning})()
    choice = type("C", (), {"message": msg, "finish_reason": finish})()
    return type("R", (), {"choices": [choice],
                          "usage": type("U", (), {"prompt_tokens": 1,
                                                  "completion_tokens": 1})()})()


@pytest.fixture
def stub_llm(monkeypatch):
    """把 agent._chat 换成按序返回预置响应；同时给上假的 API key。"""
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    queue = []

    def fake_chat(client, label, **kwargs):
        fake_chat.calls.append(kwargs)
        item = queue.pop(0) if queue else _resp("```python\n" + MINIMAL + "\n```")
        if isinstance(item, Exception):
            raise item
        return item

    fake_chat.calls = []
    monkeypatch.setattr(agent, "_chat", fake_chat)
    return queue


def test_repair_strategy_accepts_first_valid_code(stub_llm):
    stub_llm.append(_resp("修好了\n```python\n" + MINIMAL + "\n```"))
    out = agent.repair_strategy(MINIMAL, "KeyError: 'close'")
    assert out["ok"] and out["rounds"] == 1
    assert out["params"]["universe"] == ["600519.SH"]
    assert sandbox.validate(out["code"]) == []


def test_code_loop_retries_then_raises_after_budget(stub_llm, monkeypatch):
    """连续输出违规代码：必须逐轮把问题回传给模型，超预算后抛错而不是静默返回。"""
    monkeypatch.setattr(config, "AGENT_MAX_FIX_ROUNDS", 2)
    bad = _resp("```python\nimport os\n" + MINIMAL + "\n```")
    stub_llm.extend([bad, bad, bad, bad])
    with pytest.raises(RuntimeError, match="轮修复仍未通过校验"):
        agent.repair_strategy(MINIMAL, "boom")


def test_code_loop_recovers_after_one_bad_round(stub_llm, monkeypatch):
    monkeypatch.setattr(config, "AGENT_MAX_FIX_ROUNDS", 3)
    stub_llm.append(_resp("```python\nimport os\n" + MINIMAL + "\n```"))
    stub_llm.append(_resp("```python\n" + MINIMAL + "\n```"))
    out = agent.repair_strategy(MINIMAL, "boom")
    assert out["ok"] and out["rounds"] == 2


def test_code_loop_handles_missing_and_truncated_output(stub_llm, monkeypatch):
    monkeypatch.setattr(config, "AGENT_MAX_FIX_ROUNDS", 2)
    stub_llm.append(_resp("完全没有代码块"))
    stub_llm.append(_resp("```python\n" + MINIMAL.split("def handle_bar")[0], finish="length"))
    stub_llm.append(_resp("```python\n" + MINIMAL + "\n```"))
    out = agent.repair_strategy(MINIMAL, "boom")
    assert out["ok"] and out["rounds"] == 3


def test_refine_strategy_returns_validated_code(stub_llm):
    refined = MINIMAL.replace('"short_window": 5', '"short_window": 10')
    stub_llm.append(_resp("按指令把窗口改成 10\n```python\n" + refined + "\n```"))
    out = agent.refine_strategy(MINIMAL, "把短均线改成 10")
    assert out["ok"] and out["params"]["short_window"] == 10


def test_generation_requires_api_key(monkeypatch):
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    with pytest.raises(RuntimeError, match="未配置模型密钥"):
        agent.generate_strategy("做个双均线")
    with pytest.raises(RuntimeError, match="未配置模型密钥"):
        agent.repair_strategy(MINIMAL, "boom")
    with pytest.raises(RuntimeError, match="未配置模型密钥"):
        agent.refine_strategy(MINIMAL, "改一下")


# ── DSML 文本态工具调用兼容（网关泄漏 DeepSeek 调用标记当正文） ──
DSML_RESOLVE = ('<｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="resolve_security"> '
                '<｜｜DSML｜｜ parameter name="中文名" string="true">贵州茅台</｜｜DSML｜｜ parameter> '
                '</｜｜DSML｜｜ invoke> </｜｜DSML｜｜ calls>')


def test_parse_dsml_calls_maps_hallucinated_param_names():
    assert agent._parse_dsml_calls(DSML_RESOLVE) == [("resolve_security", {"name": "贵州茅台"})]
    native = DSML_RESOLVE.replace('name="中文名"', 'name="name"')
    assert agent._parse_dsml_calls(native) == [("resolve_security", {"name": "贵州茅台"})]
    assert agent._parse_dsml_calls([{"text": DSML_RESOLVE}]) == [("resolve_security", {"name": "贵州茅台"})]


def test_parse_dsml_calls_multi_invoke_and_truncated():
    second = DSML_RESOLVE.replace("resolve_security", "index_etf").replace("贵州茅台", "沪深300")
    calls = agent._parse_dsml_calls(DSML_RESOLVE + second)
    assert [n for n, _ in calls] == ["resolve_security", "index_etf"]
    assert calls[1][1]["index_name"] == "沪深300"
    assert agent._parse_dsml_calls('<｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="resolve_security">') == []
    assert agent._parse_dsml_calls("说明\n```python\nx=1\n```") == []


def test_generation_executes_leaked_dsml_calls_without_fix_round(stub_llm, monkeypatch):
    seen = []
    monkeypatch.setattr(agent.mcp_client, "resolve_security",
                        lambda name: seen.append(name) or {"code": "600519.SH", "kind": "股票"})
    stub_llm.append(_resp(DSML_RESOLVE))
    stub_llm.append(_resp("```python\n" + MINIMAL + "\n```"))
    steps = []
    out = agent.generate_strategy("茅台双均线", emit=lambda k, t: steps.append((k, t)))
    assert out["ok"] and out["rounds"] == 1
    assert seen == ["贵州茅台"]
    assert any(k == "tool" and "600519.SH" in t for k, t in steps)
    assert not any("未找到代码块" in t for _, t in steps)


def test_generation_dsml_rounds_do_not_consume_fix_budget(stub_llm, monkeypatch):
    monkeypatch.setattr(config, "AGENT_MAX_FIX_ROUNDS", 1)
    monkeypatch.setattr(agent.mcp_client, "resolve_security",
                        lambda name: {"code": "600519.SH", "kind": "股票"})
    stub_llm.extend([_resp(DSML_RESOLVE), _resp(DSML_RESOLVE),
                     _resp("```python\n" + MINIMAL + "\n```")])
    out = agent.generate_strategy("茅台双均线")
    assert out["ok"] and out["rounds"] == 1


def test_generation_planning_stage_enables_thinking_and_emits_reasoning(stub_llm, monkeypatch):
    monkeypatch.setattr(agent.mcp_client, "resolve_security",
                        lambda name: {"code": "600519.SH", "kind": "股票"})
    stub_llm.append(_resp(DSML_RESOLVE, reasoning="先解析标的，再定均线窗口"))
    stub_llm.append(_resp("```python\nimport os\n" + MINIMAL + "\n```", reasoning="首版代码思路"))
    stub_llm.append(_resp("```python\n" + MINIMAL + "\n```", reasoning="修复轮思考"))
    steps = []
    out = agent.generate_strategy("茅台双均线", emit=lambda k, t: steps.append((k, t)))
    assert out["ok"] and out["rounds"] == 2
    calls = agent._chat.calls
    assert calls[0].get("extra_body") == {"thinking": {"type": "enabled"}}
    assert calls[1].get("extra_body") == {"thinking": {"type": "enabled"}}
    assert "extra_body" not in calls[2]          # 修复轮不开思考
    think = [t for k, t in steps if k == "think"]
    assert any("思考过程" in t and "先解析标的" in t for t in think)
    assert any("首版代码思路" in t for t in think)
    assert not any("修复轮思考" in t for t in think)   # 出码后思考不进对话


def test_generation_thinking_disabled_by_config(stub_llm, monkeypatch):
    monkeypatch.setattr(config, "LLM_THINKING", False)
    stub_llm.append(_resp("```python\n" + MINIMAL + "\n```", reasoning="不该出现"))
    steps = []
    out = agent.generate_strategy("茅台双均线", emit=lambda k, t: steps.append(t))
    assert out["ok"]
    assert "extra_body" not in agent._chat.calls[0]
    assert not any("思考过程" in t for t in steps)


# ── AI 命名：出码成功后总结短名，失败静默回退（不阻断生成） ──────
def test_generation_summarizes_strategy_name(stub_llm):
    stub_llm.append(_resp("```python\n" + MINIMAL + "\n```"))
    stub_llm.append(_resp("茅台双均线5/20轮动"))
    steps = []
    out = agent.generate_strategy("贵州茅台5日20日均线金叉死叉轮动",
                                  emit=lambda k, t: steps.append(t))
    assert out["ok"] and out["name"] == "茅台双均线5/20轮动"
    assert any("茅台双均线5/20轮动" in t for t in steps)
    naming = agent._chat.calls[-1]
    assert "tools" not in naming and "extra_body" not in naming
    assert naming["max_tokens"] <= 60


def test_generation_name_cleans_quotes_labels_and_extra_lines(stub_llm):
    stub_llm.append(_resp("```python\n" + MINIMAL + "\n```"))
    stub_llm.append(_resp("“策略名称：茅台双均线5/20轮动”\n第二行是说明，应被忽略"))
    out = agent.generate_strategy("茅台双均线")
    assert out["name"] == "茅台双均线5/20轮动"


def test_generation_name_caps_overlong_output(stub_llm):
    stub_llm.append(_resp("```python\n" + MINIMAL + "\n```"))
    stub_llm.append(_resp("名" * 80))
    out = agent.generate_strategy("茅台双均线")
    assert out["ok"] and len(out["name"]) == 30


def test_generation_name_falls_back_on_llm_error(stub_llm):
    stub_llm.append(_resp("```python\n" + MINIMAL + "\n```"))
    stub_llm.append(RuntimeError("gateway boom"))
    steps = []
    out = agent.generate_strategy("茅台双均线", emit=lambda k, t: steps.append(t))
    assert out["ok"] and out["name"] == ""       # 主流程回退提示词截断
    assert not any("boom" in t for t in steps)   # 命名失败不进对话报错


def test_generation_name_rejects_code_only_output(stub_llm):
    stub_llm.append(_resp("```python\n" + MINIMAL + "\n```"))
    # 不追加命名响应：打桩默认回纯代码块，清洗后应判无效
    out = agent.generate_strategy("茅台双均线")
    assert out["ok"] and out["name"] == ""


@pytest.mark.live
def test_live_generation_no_missing_code_block_round():
    """真实模型网关：筛选类需求曾高频触发 DSML 泄漏、烧光修复轮后让用户手动重生成。

    修复后（tools 每步都传 + DSML 识别执行）不应再出现「未找到代码块」追问；
    意图/编排阶段显式开思考后，对话过程应能看到「思考过程」步骤。
    跑法：在 config.toml 的 [llm] 中配置模型后，-m live 单跑。
    """
    if not config.LLM_API_KEY:
        pytest.skip("未配置 VQ_LLM_API_KEY")
    steps = []
    out = agent.generate_strategy(
        "先用智能选股按日成交额最大、非ST、上市超1年筛出1只高流动性龙头作为标的，"
        "再做布林带突破策略", emit=lambda k, t: steps.append(t))
    assert out["ok"] and sandbox.validate(out["code"]) == []
    assert not any("未找到代码块" in t for t in steps)
    assert any("思考过程" in t for t in steps)


@pytest.mark.live
def test_live_generation_summarizes_name():
    """真实模型网关：出码成功后的命名轮应产出合法中文短名（清洗幂等、不超 30 字）。"""
    if not config.LLM_API_KEY:
        pytest.skip("未配置 VQ_LLM_API_KEY")
    out = agent.generate_strategy("贵州茅台5/20双均线，金叉买入死叉卖出")
    assert out["ok"] and sandbox.validate(out["code"]) == []
    assert out["name"] and len(out["name"]) <= 30
    assert agent._clean_name(out["name"]) == out["name"]


# ══ 5. 端到端闭环：出码 → 沙箱 → 行情回测 → 落库 → 影子盘 ══════
GENERATED = '''STRATEGY_PARAMS = {"universe": ["600519.SH"], "short_window": 5, "long_window": 20}


def handle_bar(ctx, data):
    code = STRATEGY_PARAMS["universe"][0]
    s = ctx.history(code, STRATEGY_PARAMS["short_window"])
    l = ctx.history(code, STRATEGY_PARAMS["long_window"])
    if len(l) < STRATEGY_PARAMS["long_window"]:
        return
    ma_s, ma_l = sum(s) / len(s), sum(l) / len(l)
    holding = code in ctx.portfolio.holdings()
    if ma_s > ma_l and not holding:
        order_target_percent(ctx, code, 0.9)
    elif ma_s < ma_l and holding:
        order_target_percent(ctx, code, 0.0)
'''


def test_end_to_end_generate_backtest_shadow(market, stub_llm, test_db):
    """LLM 打桩出码 → 沙箱 → 真实茅台 2024 行情回测 → 落库建影子盘 → 增量补跑。
    每一步产物都要对上，任何一环失真都会在后面暴露。"""
    stub_llm.append(_resp("按需求生成双均线策略\n```python\n" + GENERATED + "\n```"))
    out = agent.repair_strategy("", "初次生成")
    assert out["ok"] and sandbox.validate(out["code"]) == []
    params = out["params"]
    assert params["universe"] == ["600519.SH"]

    # ── 回测：合成行情，引擎直跑（不经子进程，保持离线确定性） ──
    code = "600519.SH"
    mod = runner._load_strategy(out["code"])
    bars = market.bars([code], market.R_YEAR, "qfq")
    bench = market.bench(market.R_YEAR)
    dates = sorted(bench)
    eng = BacktestEngine(mod, [code], bars, bench, dates, 1_000_000.0,
                         {code: {"name": "贵州茅台"}})
    res = eng.run()
    assert res.get("error") is None, res.get("error")
    m = metrics.compute(res["equity_curve"], res["trades"], 1_000_000.0)
    assert "error" not in m and m["n_days"] == 242 and m["n_trades"] > 0
    assert m["final_equity"] > 0
    # 会计恒等式：期末净值 == 期末现金 + 期末持仓市值
    hold_value = sum(p["value"] for p in res["final_positions"])
    assert m["final_equity"] == pytest.approx(eng.portfolio.cash + hold_value, abs=1.0)

    # ── 落库 → 建影子盘 ──
    sid = db.create_strategy("端到端双均线", "闭环验证")
    vid = db.save_version(sid, out["code"], params, source="ai")["version_id"]
    assert db.get_version(vid)["code"] == out["code"]
    aid = db.create_shadow("端到端影子盘", sid, vid, 1_000_000.0, dates[0])
    assert db.get_shadow(aid)["last_run"] == dates[0]

    # ── 影子盘增量补跑最近 20 个交易日 ──
    run_dates = dates[-20:]
    cash, positions = 1_000_000.0, []
    for d in run_dates:
        r = runner.run_shadow_core({
            "kind": "shadow", "code": out["code"], "universe": [code], "bars": bars,
            "bench": {d: bench[d]}, "dates": [d], "cash": cash, "positions": positions,
            "meta": {code: {"name": "贵州茅台"}}})
        cash, positions = r["cash"], r["positions"]
        db.save_shadow_run(aid, [{"date": p["date"], "equity": p["equity"],
                                  "cash": p.get("cash", cash)} for p in r["equity_curve"]],
                           r["trades"], r["positions"], cash, d)
    acc = db.get_shadow(aid)
    assert acc["last_run"] == run_dates[-1]
    assert acc["cash"] == pytest.approx(cash, abs=1e-6)
    curve = db.list_shadow_curve(aid)
    assert [c["date"] for c in curve] == run_dates, "逐日补跑的净值曲线必须完整且有序"
    assert curve[-1]["equity"] > 0
