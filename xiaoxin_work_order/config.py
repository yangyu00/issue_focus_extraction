"""集中配置。

所有连接信息、运行参数集中在此，支持用同名环境变量覆盖，便于 docker / 生产环境外置密钥。
若线上 DB 端口/地址不同，直接设环境变量即可，不必改代码。

本文件位于 xiaoxin_work_order/ 包内，PROJECT_PATH 取上一级（仓库根），
.env / prompts / logs / data 均落在仓库根。

import 本模块只读取 .env、不建目录、不连库；日志目录统一由
``logging_setup.setup_logging()`` 在 CLI 入口创建。
"""
import os
from urllib.parse import quote_plus

PROJECT_PATH = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ================= 日志 =================
BASE_LOG_PATH = os.path.join(PROJECT_PATH, "logs")
INFO_LOG_PATH = os.path.join(BASE_LOG_PATH, "INFO")
ERROR_LOG_PATH = os.path.join(BASE_LOG_PATH, "ERROR")
INFO_LOG_NAME = "xiaoxin_work_order-info"
ERROR_LOG_NAME = "xiaoxin_work_order-error"
GENERATE_QA_INFO_LOG_NAME = "generate_qa_knowledge-info"
GENERATE_QA_ERROR_LOG_NAME = "generate_qa_knowledge-error"


def _load_dotenv():
    """可选加载项目根目录的 .env（不引入额外依赖）。

    优先级：显式导出的环境变量 > .env > config.py 内置默认值。
    .env 随项目一起交付（个人局域网部署，凭据按实际环境照实填写）。
    """
    path = os.path.join(PROJECT_PATH, ".env")
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


_load_dotenv()

# ================= 环境变量读取 =================
def _s(name, default):
    return os.environ.get(name, default)


def _i(name, default):
    return int(os.environ.get(name, default))


def _f(name, default):
    return float(os.environ.get(name, default))


def _b(name, default):
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


# ================= MySQL：每日 / 批量入库 =================
# 默认端口 8306；如线上端口不同，设 DB_PORT 覆盖。
MYSQL_CONFIG = {
    "host": _s("DB_HOST", "134.84.27.39"),
    "port": _i("DB_PORT", 8306),
    "user": _s("DB_USER", "root"),
    "password": _s("DB_PASSWORD", "NttXiaoxin*2025"),
    "database": _s("DB_NAME", "ntt_xiaoxin_agent"),
    "charset": "utf8mb4",
}

# ================= MySQL：QA 生成读取与写库 =================
# QA 读写与 app 入库使用同一套数据库配置，单独保留字典便于日后独立调整。
QA_MYSQL_CONFIG = {
    "host": _s("QA_DB_HOST", "134.84.27.39"),
    "port": _i("QA_DB_PORT", 8306),
    "user": _s("QA_DB_USER", "root"),
    "password": _s("QA_DB_PASSWORD", "NttXiaoxin*2025"),
    "database": _s("QA_DB_NAME", "ntt_xiaoxin_agent"),
    "charset": "utf8mb4",
}

# ================= GBase（opera 库） =================
# 三套数据源统一用 database 键（pymysql 的正式参数名）。环境变量名仍是 GBASE_DB。
GBASE_CONFIG = {
    "host": _s("GBASE_HOST", "134.85.16.139"),
    "port": _i("GBASE_PORT", 5258),
    "user": _s("GBASE_USER", "busiopera"),
    "password": _s("GBASE_PASSWORD", "Busiopera#2025"),
    "database": _s("GBASE_DB", "opera"),
    "charset": "utf8",
}

# ================= 后端取数接口 =================
BACKEND_API_URL = _s("BACKEND_API_URL", "http://134.84.27.39:8308/xxa/queryListByTime")

# ================= 直连大模型（OpenAI 兼容 /v1/chat/completions） =================
# 提取与 QA 聚类分别用 LLM_MODEL / QA_LLM_MODEL 配置；两者当前指向同一模型。
LLM_URL = _s("LLM_URL", "http://134.84.255.13:23471/v1/chat/completions")
LLM_API_KEY = _s("LLM_API_KEY", "sk-NTnkd4pFITSugJtZNv-P7A")
# QA 聚类单独保留一个 Key 变量；未显式配置时默认跟随 LLM_API_KEY（冗余别名）。
# 两个模型共用同一服务地址 LLM_URL，客户端按模型名选用对应 Key。
QA_LLM_API_KEY = _s("QA_LLM_API_KEY", LLM_API_KEY)
LLM_MODEL = _s("LLM_MODEL", "qwen2.5-14b")
QA_LLM_MODEL = _s("QA_LLM_MODEL", "qwen2.5-14b")
LLM_TEMPERATURE = _f("LLM_TEMPERATURE", 0.1)
LLM_TIMEOUT = _i("LLM_TIMEOUT", 120)
LLM_MAX_RETRIES = _i("LLM_MAX_RETRIES", 3)
# 请求数辅助上限：TPM=100000、单次提取约 1850 tokens → 90000/1850 ≈ 48 次/分钟 ≈ 0.8 次/秒。
# 真正的控速由 llm/client.py 的 token 滑动窗口负责，这里只兜住瞬时并发脉冲。
LLM_QPS = _f("LLM_QPS", 0.8)
LLM_STREAM = _b("LLM_STREAM", False)  # 默认非流式；设 LLM_STREAM=true 可走 SSE

# ---- TPM 限流：模型服务按「每分钟 token 数」限流，不是按请求数 ----
# 两条链路（8 字段提取 / QA 聚类）共用同一个服务地址，因此在客户端共用一个全局窗口。
LLM_TPM = _i("LLM_TPM", 100000)                              # 服务端 TPM 上限（输入 + 输出合计）
LLM_TPM_SAFETY = _f("LLM_TPM_SAFETY", 0.9)                   # 留 10% buffer 给估算误差与重试 → 有效 90000/分钟
LLM_TPM_WINDOW = _f("LLM_TPM_WINDOW", 60.0)                  # 滑动窗口长度（秒）
LLM_INPUT_TOKENS_PER_CHAR = _f("LLM_INPUT_TOKENS_PER_CHAR", 1.0)  # 字符→token 保守系数，1 字 ≥ 1 token，只高估不低估
LLM_OUTPUT_TOKEN_RESERVE = _i("LLM_OUTPUT_TOKEN_RESERVE", 1024)    # 单次请求预留的输出 token

# ================= 运行参数 =================
MAX_WORKERS = _i("MAX_WORKERS", 1)              # 工单级并发（工作流内部另有字段级并发）
FIELD_WORKERS = _i("FIELD_WORKERS", 6)          # 单条工单 8 字段提取时的字段级并发
# 固定停顿不再承担控速职责：改由 llm/client.py 的 TPM 滑动窗口按实际 token 量动态排队。
# 保留变量是为了不破坏既有部署；需要额外节流时可再设 >0。
POST_CALL_SLEEP = _f("POST_CALL_SLEEP", 0)
BATCH_DAY_SLEEP = _f("BATCH_DAY_SLEEP", 2)      # 批量任务每天之间的停顿
SCHEDULE_TIME = _s("SCHEDULE_TIME", "01:00")    # 每日定时执行时间

# ---- QA 聚类分批：按 token 预算切批，避免单次请求打穿 TPM ----
# qa_cluster 模板约 1.5k tokens；单批输入上限 20000 + 输出预留 4096 ≈ 24k tokens，
# 在 90000/分钟 的有效配额下约 3 批/分钟。行数上限只是兜底，实际由 token 决定。
QA_MAX_INPUT_TOKENS = _i("QA_MAX_INPUT_TOKENS", 20000)
QA_OUTPUT_TOKEN_RESERVE = _i("QA_OUTPUT_TOKEN_RESERVE", 4096)
QA_CHUNK_MAX_ROWS = _i("QA_CHUNK_MAX_ROWS", 400)

# ================= 每日批次：就绪探测 / 当日重试 =================
# 上游库可能「还没准备好」（返回空）或「正在补写」（只拿到不完整快照）。
# 探测只取数不跑模型；连续两次指纹一致才入库；重试严格限制在运行日当天。
RETRY_INTERVAL_HOURS = _f("RETRY_INTERVAL_HOURS", 1.0)            # 空 / 未稳定后的重试间隔
STABILITY_RECHECK_MINUTES = _f("STABILITY_RECHECK_MINUTES", 10.0)  # 首次拿到非空数据后的快速复核；设 0 则统一按小时重试
RETRY_WINDOW_END = _s("RETRY_WINDOW_END", "23:00")                 # 当天最晚发起探测的时刻 HH:MM
MAX_RETRY_ATTEMPTS = _i("MAX_RETRY_ATTEMPTS", 24)                  # 单个日期批次的探测次数上限
SCHEDULER_POLL_SECONDS = _i("SCHEDULER_POLL_SECONDS", 60)          # 主循环轮询间隔（不 sleep 阻塞）

PROMPTS_DIR = os.path.join(PROJECT_PATH, "prompts")
DATA_DIR = os.path.join(PROJECT_PATH, "data")


def mysql_url(cfg):
    """由配置字典生成 SQLAlchemy 连接串（对账号密码做 URL 编码）。"""
    return (
        f"mysql+pymysql://{quote_plus(str(cfg['user']))}:{quote_plus(str(cfg['password']))}"
        f"@{cfg['host']}:{cfg['port']}/{cfg['database']}?charset={cfg['charset']}"
    )
