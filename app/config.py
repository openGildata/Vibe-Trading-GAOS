"""全局配置：默认值与地址集中在仓库根目录 config.toml；环境变量 VQ_* 优先。

所有外部服务地址（MCP、LLM、报告资源）与凭据都从配置文件读取，
源码内不再硬编码任何地址或密钥。
"""
import os
import tomllib
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = Path(os.environ.get("VQ_CONFIG_FILE") or (BASE_DIR / "config.toml"))


def _load(path: Path) -> dict:
    try:
        with path.open("rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}


def _merge(base: dict, extra: dict) -> dict:
    """把本地覆盖文件合并进主配置（按 section 深合并，标量后者覆盖）。"""
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = {**out[key], **value}
        else:
            out[key] = value
    return out


_CFG = _load(CONFIG_FILE)
# 本地私有覆盖（已 gitignore）：用于填写 MCP / 模型等真实密钥，避免改动受版本管理的 config.toml
_LOCAL_FILE = Path(os.environ.get("VQ_LOCAL_CONFIG_FILE") or (BASE_DIR / "config.local.toml"))
if _LOCAL_FILE.exists() and _LOCAL_FILE != CONFIG_FILE:
    _CFG = _merge(_CFG, _load(_LOCAL_FILE))


def _raw(section: str, key: str, default=None):
    return _CFG.get(section, {}).get(key, default)


def _str(env: str, section: str, key: str, default: str = "") -> str:
    if env in os.environ:
        return os.environ[env]
    value = _raw(section, key, default)
    return "" if value is None else str(value)


def _int(env: str, section: str, key: str, default: int) -> int:
    value = _str(env, section, key, str(default))
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _bool(env: str, section: str, key: str, default: bool) -> bool:
    if env in os.environ:
        value = os.environ[env]
    else:
        value = _raw(section, key, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("0", "false", "no", "off", "")


# ── 服务 ──────────────────────────────────────────────────────
HOST = _str("VQ_HOST", "server", "host", "127.0.0.1")
PORT = _int("VQ_PORT", "server", "port", 8899)
LOG_LEVEL = _str("VQ_LOG_LEVEL", "server", "log_level", "INFO")
LOG_FILE = _str("VQ_LOG_FILE", "server", "log_file", "")
LOG_MAX_MB = _int("VQ_LOG_MAX_MB", "server", "log_max_mb", 10)
LOG_BACKUP = _int("VQ_LOG_BACKUP", "server", "log_backup", 5)

# ── 本地存储（SQLite 单文件） ─────────────────────────────────
DB_PATH = _str("VQ_DB_PATH", "storage", "path", "data/vibequant.db")
if DB_PATH and not Path(DB_PATH).is_absolute():
    DB_PATH = str(BASE_DIR / DB_PATH)

# ── 数据源 MCP（聚源综合问数 / 细化数据集端点） ─────────────────
# 密钥由用户自备（vq_user.mcp_token）或随 mcp_url 的 ?token= 提供；
# 仓库内不内置任何 token，未配置时取数会明确报错。
MCP_URL = _str("VQ_MCP_URL", "data", "mcp_url", "")
# 细化数据集接口端点（具名工具、更精准）：同样在配置文件中显式给出，
# 出网前 token= 一律替换为当前用户密钥。
MCP_API_URL = _str("VQ_MCP_API_URL", "data", "mcp_api_url", "")
# 配置级个人密钥（页面「数据源」中填写的用户密钥优先）
MCP_TOKEN = _str("VQ_MCP_TOKEN", "data", "mcp_token", "")

# ── LLM（OpenAI 兼容协议：DeepSeek / Qwen / 豆包均可） ─────────
LLM_BASE_URL = _str("VQ_LLM_BASE_URL", "llm", "base_url", "")
LLM_API_KEY = _str("VQ_LLM_API_KEY", "llm", "api_key", "")
LLM_MODEL = _str("VQ_LLM_MODEL", "llm", "model", "")
# 意图识别/编排阶段显式开思考模式；false 关闭
LLM_THINKING = _bool("VQ_LLM_THINKING", "llm", "thinking", True)

# ── 香农风险管理（ShannonAnalyze MCP，风险诊断用） ─────
# 与聚源 MCP 同网关：具名工具端点上的 ShannonAnalyze 工具
SHANNON_URL = _str("VQ_SHANNON_URL", "data", "shannon_url", "")
SHANNON_TOOL = _str("VQ_SHANNON_TOOL", "data", "shannon_tool", "")
SHANNON_TOKEN = _str("VQ_SHANNON_TOKEN", "data", "shannon_token", "")

# ── 管理员（内置账号首次启动时创建；生产部署务必覆盖默认口令） ──────────
ADMIN_PASSWORD = _str("VQ_ADMIN_PASSWORD", "security", "admin_password", "admin")

# ── 免登录快捷入口（/?phone=xxx）────────────────────────────────
# 只凭手机号发会话，无任何凭据校验；仅演示用，默认关闭。
ENTRY_ENABLED = _bool("VQ_ENTRY_ENABLED", "security", "entry_enabled", False)

# ── 访问控制与并发 ────────────────────────────────────────────
# 非空时，所有 /api/* 请求必须带 X-VQ-Token 头或 ?token= 查询参数
VQ_TOKEN = _str("VQ_TOKEN", "security", "api_token", "")
MAX_CONCURRENT_GEN = _int("VQ_MAX_GEN", "limits", "max_concurrent_gen", 2)
MAX_CONCURRENT_BT = _int("VQ_MAX_BT", "limits", "max_concurrent_bt", 3)

# ── 回测限额（沙箱 lite） ─────────────────────────────────────
BACKTEST_TIMEOUT_SEC = _int("VQ_BT_TIMEOUT", "limits", "backtest_timeout", 600)
SHADOW_RUN_TIMEOUT_SEC = _int("VQ_SHADOW_TIMEOUT", "limits", "shadow_timeout", 300)
AGENT_MAX_FIX_ROUNDS = 3          # 代码自修复最大轮数
MCP_MAX_CONCURRENCY = _int("VQ_MCP_CONC", "data", "mcp_concurrency", 6)
MAX_UNIVERSE = _int("VQ_MAX_UNIVERSE", "data", "max_universe", 30)

# ── 风险诊断报告 ──────────────────────────────────────────────
REPORT_FONTS_URL = _str("VQ_REPORT_FONTS_URL", "report", "fonts_url", "")

# ── 默认回测参数 ──────────────────────────────────────────────
BENCHMARK = "000300.SH"           # 基准：沪深300
DEFAULT_CASH = 1_000_000.0
