"""全局配置：路径、城市清单、数据源、数据库、大模型与调度参数。

所有可变项都可以通过环境变量或项目根目录的 .env 文件覆盖，
默认值保证「开箱即跑」——不装 MySQL、不配 API Key 也能完整跑通。
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
REPORT_DIR = BASE_DIR / "reports"
LOG_DIR = BASE_DIR / "logs"
WEB_DIR = BASE_DIR / "app" / "web"
STATIC_DIR = WEB_DIR / "static"
CHECKPOINT_FILE = DATA_DIR / "checkpoint.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)
REPORT_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)


def _load_dotenv() -> None:
    """.env 极简解析，避免额外依赖 python-dotenv。

    编码上要留一手：Windows 记事本另存为 ANSI 会把中文注释写成 GBK，
    按 UTF-8 硬读会抛 UnicodeDecodeError，导致整个程序起不来。
    """
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    raw_bytes = env_file.read_bytes()
    text = ""
    for encoding in ("utf-8-sig", "gbk", "latin-1"):
        try:
            text = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


_load_dotenv()


def env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def env_int(key: str, default: int) -> int:
    try:
        return int(env(key, str(default)))
    except ValueError:
        return default


def env_float(key: str, default: float) -> float:
    try:
        return float(env(key, str(default)))
    except ValueError:
        return default


def env_bool(key: str, default: bool = False) -> bool:
    raw = env(key, "1" if default else "0").lower()
    return raw in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------- 城市清单
# 城市编码为中国天气网城市 ID（weather.com.cn/weather/{code}.shtml）
CITIES: list[dict] = [
    {"name": "北京", "code": "101010100", "province": "北京"},
    {"name": "上海", "code": "101020100", "province": "上海"},
    {"name": "广州", "code": "101280101", "province": "广东"},
    {"name": "杭州", "code": "101210101", "province": "浙江"},
    {"name": "温州", "code": "101210701", "province": "浙江"},
    {"name": "成都", "code": "101270101", "province": "四川"},
    {"name": "武汉", "code": "101200101", "province": "湖北"},
    {"name": "西安", "code": "101110101", "province": "陕西"},
]

# ---------------------------------------------------------------- 数据源
HTTP_TIMEOUT = env_int("HTTP_TIMEOUT", 15)
HTTP_RETRIES = env_int("HTTP_RETRIES", 3)
HTTP_BACKOFF = env_float("HTTP_BACKOFF", 1.5)
# 本机若存在不可用的系统代理，requests 会被劫持；默认直连，失败时再回落代理
HTTP_TRUST_ENV = env_bool("HTTP_TRUST_ENV", False)
USER_AGENT = env(
    "USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
)
# 七天预报页（HTML，BeautifulSoup 解析）
FORECAST_URL = "http://www.weather.com.cn/weather/{code}.shtml"
# 实时观测（JS 变量，补充湿度 / 空气质量 / 实时温度）
REALTIME_URL = "http://d1.weather.com.cn/sk_2d/{code}.html"
# 结构变动兜底源（JSON）
FALLBACK_API = "http://t.weather.itboy.net/api/weather/city/{code}"
# 城市搜索（返回 JSONP 片段，支持任意城市）
CITY_SEARCH_URL = "http://toy1.weather.com.cn/search"

# ---------------------------------------------------------------- 数据库
# engine: sqlite（默认，零配置） / mysql
DB_ENGINE = env("DB_ENGINE", "sqlite").lower()
SQLITE_PATH = Path(env("SQLITE_PATH", str(DATA_DIR / "weather.db")))
MYSQL = {
    "host": env("MYSQL_HOST", "127.0.0.1"),
    "port": env_int("MYSQL_PORT", 3306),
    "user": env("MYSQL_USER", "root"),
    "password": env("MYSQL_PASSWORD", ""),
    "database": env("MYSQL_DATABASE", "weather_daily"),
    "charset": "utf8mb4",
}

# ---------------------------------------------------------------- 大模型
LLM_API_KEY = env("LLM_API_KEY", "")
LLM_BASE_URL = env("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
LLM_MODEL = env("LLM_MODEL", "gpt-4o-mini")
LLM_TIMEOUT = env_int("LLM_TIMEOUT", 60)
LLM_TEMPERATURE = env_float("LLM_TEMPERATURE", 0.4)

# ---------------------------------------------------------------- 对话上下文
# 每次打开/刷新页面都是一个新会话，离开页面即清空（前端 + 服务端双清）。
# 下面两项是「单个会话内部」的兜底预算，防止聊太久把历史全塞给模型。
CHAT_CONTEXT_TURNS = env_int("CHAT_CONTEXT_TURNS", 4)      # 最多带最近 N 轮问答
CHAT_CONTEXT_MAX_CHARS = env_int("CHAT_CONTEXT_MAX_CHARS", 1200)  # 历史总字数上限
# 非常规退出的残留会话（关页面时没清掉）超过这个小时数由服务端回收
CHAT_SESSION_TTL_HOURS = env_int("CHAT_SESSION_TTL_HOURS", 3)

# ---------------------------------------------------------------- 校验阈值
TEMP_MIN, TEMP_MAX = -50.0, 55.0   # 合法温度区间
DIFF_WARN = 30.0                    # 昼夜温差告警阈值
HUMIDITY_MIN, HUMIDITY_MAX = 0.0, 100.0

# ---------------------------------------------------------------- 调度
SCHEDULER_ENABLED = env_bool("SCHEDULER_ENABLED", True)
COLLECT_AT = env("COLLECT_AT", "07:30")     # 每日采集时间 HH:MM
REPORT_AT = env("REPORT_AT", "07:45")       # 每日日报生成时间 HH:MM

# ---------------------------------------------------------------- 服务
HOST = env("HOST", "127.0.0.1")
PORT = env_int("PORT", 8000)
OPEN_BROWSER = env_bool("OPEN_BROWSER", False)   # 双击 run.bat 启动时自动打开浏览器
# 搜索到的城市数据超过这个小时数视为过时，前端会提示刷新
CITY_STALE_HOURS = env_int("CITY_STALE_HOURS", 6)
