# -*- coding: utf-8 -*-
"""全局配置。

**为什么单独一个文件**：原来这些常量长在 server.py 里，于是每个要用模型的模块
都得 `import server`——一个 HTTP 服务器成了配置中心，还要靠函数内延迟 import
绕开循环依赖。配置归配置，HTTP 归 HTTP。

运行时可变的三项（MODEL / BASE_URL / API_KEY）由 server.py 的 main() 按命令行
参数覆盖，其它模块每次都读 `cfg.MODEL`（属性访问在调用时求值），不要提前拷贝。
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SITE = os.path.abspath(os.path.join(HERE, "..", "site"))
PROMPT_TEMPLATE = os.path.join(HERE, "prompt_template.txt")
SESSION_DIR = os.path.join(HERE, "_sessions")

# 线上网关地址：各子站 HTML 里硬编码的是它。本地服务返回 HTML 时改写成同源 /api/chat，
# 这样 17 个子站一个文件都不用改。
REMOTE_GATEWAY = "https://trader-archives-ai-gateway.vercel.app/api/chat"
LOCAL_GATEWAY = "/api/chat"

# 与线上 Edge 网关对齐的限制
MAX_BODY_BYTES = 256 * 1024
MAX_TOKENS_CAP = 960          # 对外接口强制 max_tokens <= 960
MAX_MESSAGES = 6
RATE_LIMIT_PER_MIN = 12
ALLOWED_ROLES = {"system", "user", "assistant"}

# 模型后端：默认本机 Magpie 网关；设了 LLM_* 环境变量则改走任意 OpenAI 兼容服务
MAGPIE_BASE = "http://127.0.0.1:3425/v1"
MAGPIE_KEY = "magpie-workbuddy"
MAGPIE_MODEL = "group/never-stuck"

BASE_URL = (os.environ.get("LLM_BASE_URL") or "").rstrip("/") or MAGPIE_BASE
API_KEY = os.environ.get("LLM_API_KEY") or MAGPIE_KEY
MODEL = os.environ.get("LLM_MODEL") or MAGPIE_MODEL

OFFLINE = False               # --offline：不调模型，走本地抽取式引擎
ALLOWED_ORIGINS = set()       # --allow-origin 追加的跨站来源

MIME = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".pdf": "application/pdf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}
