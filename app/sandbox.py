"""沙箱：AST 白名单校验 + 运行时受限 builtins（替代 Docker，MVP 够用）。

两道防线缺一不可：AST 拦截非白名单 import、危险内建名、dunder 与受限模块属性链；
但 AST 黑名单本质是打地鼠——白名单库（pandas/numpy）内部存在大量可达 os/sys 的
属性路径，逐个堵不现实。真正的边界是 safe_builtins()：执行时策略代码根本看不到
eval/exec/open/compile/type/object，AST 漏掉的链在运行时也拿不到入口。
子进程隔离与超时由 runner 负责，它只防挂死、不防越权。
"""
import ast
import builtins as _builtins
import json as _json
import types as _types

from . import logger
from .mcp_client import untradeable_reason

log = logger.get("vibequant.sandbox")

ALLOWED_IMPORTS = {
    "pandas", "pd", "numpy", "np", "math", "datetime",
    "collections", "itertools", "functools", "statistics", "decimal",
}
FORBIDDEN_NAMES = {
    "open", "eval", "exec", "compile", "__import__", "input",
    "breakpoint", "globals", "locals", "vars", "memoryview",
    # 反射逃逸面：type()/dir() 可直接拿到对象结构与属性，历史策略无合法用途
    "type", "dir", "__build_class__", "__loader__",
    # 拿到 builtins 命名空间等于拿到 eval/exec/open/__import__，必须连名字引用一起拦
    "__builtins__",
}
# 反射三件套：仅当属性名「静态不可得」（如 '__cla'+'ss__' 拼接）或 dunder 时拦截，
# 放行 getattr(bar, "suspended", False) 这类合法防御写法（历史策略大量使用）
_REFLECT_FUNCS = {"getattr", "setattr", "delattr"}
FORBIDDEN_ATTRS = ("os", "sys", "subprocess", "socket", "shutil", "pathlib",
                   "requests", "urllib", "httpx", "http", "ctypes")


class CodeValidationError(ValueError):
    pass


def _attr_chain(node) -> list[str]:
    """属性访问链，由外向内展开：pandas.io.common.os → ['os','common','io','pandas']。

    只查最外层 node.value 的话，白名单库内部的可达路径（pandas 已 import os）
    就能靠多级属性绕过 FORBIDDEN_ATTRS。
    """
    parts, cur = [], node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
    return parts


def validate(code: str) -> list[str]:
    """返回问题列表；空列表 = 通过。"""
    problems = []
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        log.warning("沙箱拦截：策略代码语法错误（line %s：%s）", e.lineno, e.msg)
        return [f"语法错误: line {e.lineno} {e.msg}"]

    # 反射函数名仅允许作为直接调用的 func 出现；别名传递（f = getattr 再 f(...)）拦截
    direct_call_funcs = {id(n.func) for n in ast.walk(tree)
                         if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                root = a.name.split(".")[0]
                if root not in ALLOWED_IMPORTS:
                    problems.append(f"禁止 import {a.name}（白名单: pandas/numpy/math/datetime 等）")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root and root not in ALLOWED_IMPORTS:
                problems.append(f"禁止 from {node.module} import（白名单外模块）")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                hint = "（类型判断请用 isinstance）" if node.id == "type" else ""
                problems.append(f"禁止使用内建 {node.id}{hint}")
            if node.id in _REFLECT_FUNCS and id(node) not in direct_call_funcs:
                problems.append(f"禁止将 {node.id} 作为值传递（防别名反射逃逸）")
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
              and node.func.id in _REFLECT_FUNCS):
            # 反射调用：属性名必须是静态字符串常量且非 dunder，否则视为逃逸尝试
            a = node.args[1] if len(node.args) >= 2 else None
            if not (isinstance(a, ast.Constant) and isinstance(a.value, str)):
                problems.append(f"禁止 {node.func.id} 动态属性名（防反射逃逸；"
                                f"请直接写属性名，如 {node.func.id}(bar, \"suspended\", False)）")
            elif a.value.startswith("__"):
                problems.append(f"禁止 {node.func.id} 访问 dunder 属性 {a.value}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr != "__name__":
                problems.append(f"禁止访问 {node.attr}")
            chain = _attr_chain(node)
            bad = next((p for p in chain if p in FORBIDDEN_ATTRS), "")
            if bad:
                problems.append(f"禁止访问 {'.'.join(reversed(chain))}（含受限模块 {bad}）")
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            problems.append("禁止 with 语句（避免文件/网络IO）")
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "STRATEGY_PARAMS":
                    try:
                        params = ast.literal_eval(node.value)
                    except Exception:
                        params = None
                    if isinstance(params, dict) and isinstance(params.get("universe"), list):
                        bad = [(str(c), untradeable_reason(str(c)))
                               for c in params["universe"] if isinstance(c, str)]
                        bad = [(c, why) for c, why in bad if why]
                        if bad:
                            problems.append(
                                f"universe 含不可交易标的 {'、'.join(c for c, _ in bad[:3])}："
                                + bad[0][1])

    # 必要结构检查
    tree_names = {n.name for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if "handle_bar" not in tree_names:
        problems.append("缺少 handle_bar(ctx, data) 函数")
    if not any(isinstance(t, ast.Name) and t.id == "STRATEGY_PARAMS"
               for n in ast.walk(tree) if isinstance(n, ast.Assign)
               for t in n.targets):
        problems.append("缺少 STRATEGY_PARAMS 字典（策略参数必须集中定义，含 universe）")
    if problems:
        log.warning("沙箱拦截 %d 个问题（代码 %d 行）：%s", len(problems),
                    len(code.splitlines()),
                    "；".join(str(p)[:80] for p in problems[:5]))
    return problems


# ── 运行时防线：受限 builtins ────────────────────────────────────
# 只保留纯计算与异常类型。刻意排除的逃逸入口：
#   eval/exec/compile/open/input/breakpoint —— 直接执行或落盘
#   globals/locals/vars/dir/type             —— 反射拿到命名空间与类型对象
#   object/super/__build_class__/id/memoryview —— object.__subclasses__() 一类的类型链穿透
_SAFE_BUILTIN_NAMES = (
    "abs", "all", "any", "bool", "bytes", "callable", "chr", "complex",
    "delattr", "dict", "divmod", "enumerate", "filter", "float", "format",
    "frozenset", "hasattr", "hash", "hex", "int", "isinstance", "issubclass",
    "iter", "len", "list", "map", "max", "min", "next", "oct", "ord", "pow",
    "print", "range", "repr", "reversed", "round", "set", "setattr", "slice",
    "sorted", "str", "sum", "tuple", "zip",
    # 异常类不带逃逸面，宁可放宽：漏一个不会在沙箱校验时暴露，只会在策略跑到
    # except 那一行时 NameError，而这种失败发生在回测中途、极难归因
    "ArithmeticError", "AssertionError", "AttributeError", "BaseException",
    "EOFError", "Exception", "FloatingPointError", "GeneratorExit",
    "ImportError", "IndexError", "KeyError", "LookupError",
    "ModuleNotFoundError", "NameError", "NotImplementedError", "OSError",
    "OverflowError", "RecursionError", "RuntimeError", "StopIteration",
    "TypeError", "UnboundLocalError", "UnicodeDecodeError",
    "UnicodeEncodeError", "ValueError", "ZeroDivisionError",
)


def _restricted_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = (name or "").split(".")[0]
    if level or root not in ALLOWED_IMPORTS:
        raise ImportError(f"沙箱禁止 import {name}（白名单: {'/'.join(sorted(ALLOWED_IMPORTS))}）")
    return _builtins.__import__(name, globals, locals, fromlist, level)


def _restricted_getattr(obj, name, *default):
    """getattr 必须保留（历史策略大量用 getattr(bar, "suspended", False) 做防御），
    但两条运行时限制不可少：

    - dunder 名一律拒绝：否则 getattr(fn, "__globals__") 一步拿到整个模块全局；
    - 结果不得是模块：AST 只能看属性字面量，看不到 getattr(getattr(pd,"io"),"common")
      这类嵌套反射；只要拿不到 pandas.io / .os 这些模块对象，链就断在第一跳。
    """
    if isinstance(name, str) and name.startswith("__"):
        raise AttributeError(f"沙箱禁止 getattr 访问 dunder 属性 {name}")
    val = _builtins.getattr(obj, name, *default) if default else _builtins.getattr(obj, name)
    if isinstance(val, _types.ModuleType):
        raise AttributeError(f"沙箱禁止 getattr 取模块 {name}"
                             f"（防白名单库内部属性链穿透，请直接 import 需要的库）")
    return val


def safe_builtins() -> dict:
    """exec 策略代码前注入的 builtins。runner._load_strategy 必须在 exec 前设置，
    否则 CPython 会把真 builtins 自动填进模块 globals。"""
    out = {k: getattr(_builtins, k) for k in _SAFE_BUILTIN_NAMES
           if hasattr(_builtins, k)}
    out["__import__"] = _restricted_import
    out["getattr"] = _restricted_getattr
    return out


# ── 模块级状态的跨补跑保留 ────────────────────────────────────────
# agent.py 示例 B 教的写法是模块级 _state 自增计数器，110 个生产版本里 108 个
# 声明了它、70 个真的改写。runner._load_strategy 每次补跑都新建模块重新 exec，
# 状态归零会让「5 日调仓」退化成「每日调仓」（实测 15 个交易日调仓 15 次而非 3 次）。
# 所以状态必须持久化续接，而不是在沙箱里禁止——禁止等于当场拒掉 63.6% 的存量策略。
_STATE_EXCLUDE = {"STRATEGY_PARAMS", "__name__", "__builtins__", "__doc__",
                  "__version__", "order_target_percent", "order_shares"}
_TAG_SET, _TAG_TUPLE = "__vq_set__", "__vq_tuple__"


def module_state_names(code: str) -> set[str]:
    """AST 取模块体里被赋值的名字，即可能承载跨日状态的字段。

    排除 STRATEGY_PARAMS（是配置不是状态：换绑版本后必须取新值）、函数/类定义、
    import 与 runner 注入的下单函数。函数体内的赋值是局部变量，天然随调用结束消失。
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:                       # validate() 已在前面拦下语法错误
        return set()
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target] if node.target is not None else []
        else:
            continue
        for t in targets:
            if isinstance(t, ast.Name) and t.id not in _STATE_EXCLUDE:
                names.add(t.id)
    return names


def _encode_state(v):
    """转成 JSON 安全结构；set/tuple 打标以便无损还原。不支持的类型抛 TypeError。"""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, dict):
        return {str(k): _encode_state(x) for k, x in v.items()}
    if isinstance(v, tuple):
        return {_TAG_TUPLE: [_encode_state(x) for x in v]}
    if isinstance(v, list):
        return [_encode_state(x) for x in v]
    if isinstance(v, (set, frozenset)):
        return {_TAG_SET: [_encode_state(x) for x in sorted(v, key=repr)]}
    raise TypeError(f"不支持的状态类型 {type(v).__name__}")


def _decode_state(v):
    if isinstance(v, dict):
        if _TAG_SET in v:
            return {_decode_state(x) for x in v[_TAG_SET]}
        if _TAG_TUPLE in v:
            return tuple(_decode_state(x) for x in v[_TAG_TUPLE])
        return {k: _decode_state(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_decode_state(x) for x in v]
    return v


def snapshot_state(mod, names) -> tuple[dict, list[str]]:
    """快照模块级状态 → (JSON 安全的 dict, 无法保留的字段名)。

    逐字段做「编码 → json 往返 → 解码 → 与原值比对」的 round-trip 校验，不过就剔除。
    存不下绝不使补跑失败，但必须点名披露：否则影子盘与回测的背离会静默发生。
    """
    out, dropped = {}, []
    for n in sorted(names):
        if not hasattr(mod, n):
            continue
        v = getattr(mod, n)
        try:
            enc = _encode_state(v)
            if _decode_state(_json.loads(_json.dumps(enc))) != v:
                raise ValueError("round-trip 后与原值不一致（如非字符串键）")
        except Exception as e:
            dropped.append(n)
            log.warning("策略模块级状态 %s 无法跨补跑保留（%s）：该字段每次补跑从初值重启，"
                        "影子盘结果会与批量回测背离", n, e)
            continue
        out[n] = enc
    return out, dropped


def restore_state(mod, state: dict | None, names) -> None:
    """把上次补跑留下的状态写回模块。

    只还原 names 里的名字：state 来自数据库，若允许写任意属性就能覆盖
    STRATEGY_PARAMS（偷换候选池）或注入的下单函数。
    """
    if not state:
        return
    for n in names:
        if n in state:
            setattr(mod, n, _decode_state(state[n]))

