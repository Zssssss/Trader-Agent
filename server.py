#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trader-Archives 本地实现（Local Re-implementation）
=================================================

复刻线上架构的两块能力：

1. 静态站点托管：把 repo 里的 17 个自包含子站（每个子站 = 一个 index.html + data/*.json + images/）
   原样跑起来。子站前端自己完成「本地全量 RAG 检索」，浏览器端只需要 JSON 与静态资源。

2. 复刻 Vercel Edge 网关 POST /api/chat：
   - 入参/出参完全按 OpenAI Chat Completions 契约（messages[] + stream + SSE）
   - 逐 IP 限流、Origin/Referer 白名单、max_tokens 上限、messages 角色白名单
   - 默认走本机 Magpie 网关（127.0.0.1:3425）流式生成
   - 网关不可用时自动降级到「抽取式回答引擎」（纯标准库，零依赖）

3. 运行时改写各子站的 system prompt：模板放 prompt_template.txt，按作者信息渲染后注入，
   17 个子站一个文件都不用改。

用法：
    python server.py                          # 默认 http://127.0.0.1:8787
    python server.py --port 9000
    python server.py --model group/never-stuck
    python server.py --offline                # 不调模型，纯本地抽取式
    python server.py --show-prompt coolish    # 打印某站的渲染后 prompt 并退出

接别的 OpenAI 兼容服务：设 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 覆盖默认值。
"""

import argparse
import glob
import gzip
import hashlib
import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote

# --------------------------------------------------------------------------
# 配置：全部在 config.py，这里只做引用（包括运行时会被 --model 覆盖的三项）
# --------------------------------------------------------------------------
import config as conf          # noqa: E402
from config import (           # noqa: E402
    HERE, DEFAULT_SITE, PROMPT_TEMPLATE, SESSION_DIR,
    REMOTE_GATEWAY, LOCAL_GATEWAY, MIME,
    MAX_BODY_BYTES, MAX_TOKENS_CAP, MAX_MESSAGES, RATE_LIMIT_PER_MIN, ALLOWED_ROLES,
)
from offline import build_local_answer   # noqa: E402

# 运行期状态（不放进 config：它们是进程内的，不是配置）
ALLOWED_ORIGINS = set(conf.ALLOWED_ORIGINS)
_ALLOWED_PROMPT_SHA = set()     # 本服务渲染出的 system prompt 指纹白名单

# --------------------------------------------------------------------------
# system prompt 模板渲染（运行时注入，替代各子站 HTML 里写死的那份）
# --------------------------------------------------------------------------

_TPL = {"mtime": None, "text": ""}


def load_template():
    """读 prompt_template.txt，按 mtime 缓存，改完文件重启都不用。"""
    try:
        m = os.path.getmtime(PROMPT_TEMPLATE)
    except OSError:
        return ""
    if _TPL["mtime"] != m:
        with open(PROMPT_TEMPLATE, encoding="utf-8") as f:
            _TPL["text"] = f.read()
        _TPL["mtime"] = m
    return _TPL["text"]


def render_system_prompt(old_prompt, meta):
    """把原页面的 systemPrompt 拆出「作者信息 + 锚点清单」，套进新模板。"""
    tpl = load_template()
    if not tpl:
        return old_prompt
    anchors = re.findall(r"^-\s*\[(#(?:t|art)-\d{1,2})\]\s*(.+)$", old_prompt or "", re.M)
    anchor_txt = "\n".join("- [%s] %s" % (a, t.strip()) for a, t in anchors) or "- （本库无分节锚点）"

    cnt = ""
    m = re.search(r"包含\s*([\d,]+)\s*篇", old_prompt or "")
    if m:
        cnt = m.group(1)
    if not cnt:
        cnt = str(meta.get("topicCount") or "")

    # 作者信息：优先 KOL_META；缺了就从原 prompt 的「你是【xxx (@yyy)】」里抠
    name = str(meta.get("name") or "").strip()
    handle = str(meta.get("handle") or "").strip()
    if not name or not handle:
        mh = re.search(r"你是【([^】]+)】", old_prompt or "")
        if mh:
            inner = mh.group(1).strip()
            mm = re.match(r"(.+?)\s*\((@?[^)]+)\)\s*$", inner)
            if mm:
                name = name or mm.group(1).strip()
                handle = handle or mm.group(2).strip()
            else:
                name = name or inner
    if handle:
        h = handle.strip().strip("()（）").lstrip("@")
        handle_txt = "(@%s)" % h if h else ""
    else:
        handle_txt = ""

    mind = str(meta.get("minDate") or "").strip()
    maxd = str(meta.get("maxDate") or "").strip()
    if not mind or not maxd:
        md = re.search(r"(\d{4}-\d{2}-\d{2})\s*至\s*(\d{4}-\d{2}-\d{2})", old_prompt or "")
        if md:
            mind = mind or md.group(1)
            maxd = maxd or md.group(2)

    if not name:
        name = str(meta.get("slug") or "这位作者")

    return (tpl.replace("{{NAME}}", name)
               .replace("{{HANDLE}}", handle_txt)
               .replace("{{MINDATE}}", mind)
               .replace("{{MAXDATE}}", maxd)
               .replace("{{COUNT}}", cnt)
               .replace("{{ANCHORS}}", anchor_txt))


def _is_private_host(h: str) -> bool:
    if not h:
        return False
    h = h.lower()
    if h in ("localhost", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def prompt_hash(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def origin_allowed(origin: str, host_header: str) -> bool:
    """同源请求放行；跨站来源只允许显式白名单 / 内网 / 回环。"""
    if not origin:
        return True                      # curl / 服务端调用不带 Origin
    if origin.rstrip("/") in ALLOWED_ORIGINS:
        return True
    try:
        oh = (urlparse(origin).hostname or "").lower()
    except Exception:
        return False
    hh = (host_header or "").split(":")[0].strip("[]").lower()
    if oh and (oh == hh or _is_private_host(oh)):
        return True
    return False


def lan_ips():
    """找出本机对外的 IPv4，用于启动时打印局域网地址。"""
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(("10.255.255.255", 1))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return [i for i in ips if not i.startswith("127.")]


_hits = defaultdict(deque)
_hits_lock = threading.Lock()


# --------------------------------------------------------------------------
# HTML 改写：网关地址 + system prompt
# --------------------------------------------------------------------------

def preload_prompt_hashes(site_dir):
    """启动时把所有子站的 prompt 指纹预先登记。

    否则服务重启后，用户浏览器拿着缓存里那份旧页面直接提问，会被判成
    「Unauthorized system prompt」——这是个真实踩到过的坑。
    """
    n = 0
    for f in glob.glob(os.path.join(site_dir, "*", "index.html")):
        try:
            with open(f, encoding="utf-8") as fh:
                patched = patch_html(fh.read())
            if patched:
                n += 1
        except OSError:
            pass
    return n


def patch_html(text):
    """把子站 HTML 里的线上网关改成同源 /api/chat，并替换 system prompt。

    返回改写后的文本；没有可改的地方返回 None（调用方保留原字节）。
    """
    changed = False
    if REMOTE_GATEWAY in text:
        text = text.replace(REMOTE_GATEWAY, LOCAL_GATEWAY)
        changed = True

    m = re.search(r"const CJ_AI_CONFIG = (\{.*?\});", text, re.S)
    if not m:
        return text if changed else None
    try:
        cfg = json.loads(m.group(1))
    except Exception:
        return text if changed else None

    meta = {}
    km = re.search(r"const KOL_META = (\{.*?\});", text, re.S)
    if km:
        try:
            meta = json.loads(km.group(1))
        except Exception:
            meta = {}

    cfg["systemPrompt"] = render_system_prompt(cfg.get("systemPrompt", ""), meta)
    cfg["apiUrl"] = LOCAL_GATEWAY
    cfg["model"] = conf.MODEL
    cfg["maxTokens"] = min(int(cfg.get("maxTokens") or 850), MAX_TOKENS_CAP)
    # 记住这份 prompt 的指纹：只有从本服务拿到的 prompt 才允许调用 /api/chat
    _ALLOWED_PROMPT_SHA.add(prompt_hash(cfg["systemPrompt"]))
    text = (text[:m.start()] + "const CJ_AI_CONFIG = "
            + json.dumps(cfg, ensure_ascii=False) + ";" + text[m.end():])
    return text


def rate_limited(ip: str) -> bool:
    """滑动窗口限流：60 秒内最多 RATE_LIMIT_PER_MIN 次。"""
    now = time.time()
    with _hits_lock:
        q = _hits[ip]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= RATE_LIMIT_PER_MIN:
            return True
        q.append(now)
        return False


# --------------------------------------------------------------------------
# SSE 输出
# --------------------------------------------------------------------------

def sse_delta(text: str, model: str):
    payload = {
        "id": "chatcmpl-local",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    }
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def sse_done(model: str):
    payload = {
        "id": "chatcmpl-local",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\ndata: [DONE]\n\n"


def chunk_text(text: str, size: int = 12):
    for i in range(0, len(text), size):
        yield text[i:i + size]


# --------------------------------------------------------------------------
# HTTP 处理
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "TraderArchivesLocal/1.0"
    site_dir = DEFAULT_SITE

    # ---------- 通用 ----------
    def log_message(self, fmt, *args):
        if getattr(self.server, "verbose", False):
            sys.stderr.write("[%s] %s\n" % (self.address_string(), fmt % args))

    COMPRESSIBLE = ("text/", "application/json", "application/javascript", "image/svg")

    def _send(self, code, body: bytes, ctype="text/plain; charset=utf-8", extra=None, api=False):
        # 文本类响应做 gzip：1.1 MB 的页面能压到 200 KB 左右，手机走 WiFi 差别很明显
        enc = ""
        if (len(body) > 1024 and any(ctype.startswith(t) for t in self.COMPRESSIBLE)
                and "gzip" in (self.headers.get("Accept-Encoding") or "")):
            try:
                body = gzip.compress(body, compresslevel=6)
                enc = "gzip"
            except Exception:
                enc = ""
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if enc:
            self.send_header("Content-Encoding", enc)
        self.send_header("Cache-Control", "no-store")
        if api:
            self._api_headers()
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _api_headers(self):
        """与线上网关一致的响应头子集（CSP 只加在 API 上，别拖累静态页）。"""
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        origin = self.headers.get("Origin", "")
        if origin and origin_allowed(origin, self.headers.get("Host", "")):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin, Referer")

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", api=True)

    # ---------- OPTIONS（CORS 预检） ----------
    def do_OPTIONS(self):
        if urlparse(self.path).path != "/api/chat":
            return self._json(404, {"error": "not found"})
        origin = self.headers.get("Origin", "")
        if not origin_allowed(origin, self.headers.get("Host", "")):
            return self._json(403, {"error": "Origin not allowed"})
        self.send_response(204)
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Turnstile-Token")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Cache-Control", "no-store")
        self._api_headers()
        self.end_headers()

    # ---------- GET ----------
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path == "/api/health":
            return self._json(200, {
                "ok": True,
                "mode": "local-extractive" if conf.OFFLINE else "magpie",
                "model": "local-extractive-v1" if conf.OFFLINE else conf.MODEL,
                "baseUrl": "" if conf.OFFLINE else conf.BASE_URL,
                "promptTemplate": os.path.basename(PROMPT_TEMPLATE),
                "promptTemplateMtime": _TPL["mtime"],
                "site": self.site_dir,
                "rateLimitPerMin": RATE_LIMIT_PER_MIN,
            })
        if path == "/api/session/list":
            import session
            return self._json(200, {"sessions": session.list_sessions()})
        if path == "/api/tools":
            import tools as toolmod
            return self._json(200, {"tools": [{"name": n, "desc": d, "args": a}
                                              for n, (_, d, a) in toolmod.TOOLS.items()]})
        if path == "/api/scenarios":
            import scenarios as SC
            return self._json(200, {"scenarios": SC.brief()})
        if path == "/api/kols":
            import persona
            rows = []
            for slug in persona.list_all(self.site_dir):
                c = persona.build(self.site_dir, slug)
                rows.append({"slug": slug, "name": c["name"], "handle": c["handle"],
                             "n_tweets": c["n_tweets"], "n_anchors": c["n_anchors"],
                             "from": c["date_from"], "to": c["date_to"],
                             "topics": [t["title"] for t in c["top_topics"][:3]]})
            rows.sort(key=lambda x: -x["n_tweets"])
            return self._json(200, {"count": len(rows), "kols": rows})
        if path == "/api/search":
            return self._api_search(parsed.query)
        if path.startswith("/api/"):
            return self._json(404, {"error": "unknown api"})

        return self._static(path)

    # ---------- 静态文件 ----------
    def _static(self, path: str):
        rel = path.lstrip("/")
        if rel == "":
            rel = "index.html"
        if rel.endswith("/"):
            rel += "index.html"
        target = os.path.abspath(os.path.join(self.site_dir, rel))
        if not target.startswith(self.site_dir):
            return self._send(403, b"forbidden")
        if os.path.isdir(target):
            target = os.path.join(target, "index.html")
        if not os.path.isfile(target):
            return self._send(404, b"404 not found")

        ext = os.path.splitext(target)[1].lower()
        ctype = MIME.get(ext, "application/octet-stream")

        with open(target, "rb") as f:
            data = f.read()

        # 把 HTML 里硬编码的线上网关换成本机同源接口，并注入新的 system prompt
        if ext in (".html", ".htm"):
            text = data.decode("utf-8", "replace")
            patched = patch_html(text)
            if patched is not None:
                data = patched.encode("utf-8")

        self._send(200, data, ctype)

    # ---------- 检索 API ----------
    def _retriever(self):
        if not hasattr(self, "_r"):
            import retrieval
            self.__class__._r = retrieval.get(self.site_dir)
        return self.__class__._r

    def _api_search(self, query):
        from urllib.parse import parse_qs
        q = parse_qs(query)
        text = (q.get("q") or [""])[0].strip()
        if not text:
            return self._json(400, {"error": "q required"})
        k = min(int((q.get("k") or ["10"])[0]), 50)
        hits = self._retriever().search(
            text, k=k,
            author=(q.get("author") or [None])[0],
            date_from=(q.get("from") or [None])[0],
            date_to=(q.get("to") or [None])[0],
        )
        return self._json(200, {"q": text, "count": len(hits), "hits": hits})

    # ---------- POST ----------
    def _read_json(self, limit=16 * 1024):
        origin = self.headers.get("Origin") or ""
        if not origin_allowed(origin, self.headers.get("Host", "")):
            return None, self._json(403, {"error": "Origin not allowed"})
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > limit:
            return None, self._json(400, {"error": "Invalid JSON body"})
        try:
            return json.loads(self.rfile.read(n).decode("utf-8")), None
        except Exception:
            return None, self._json(400, {"error": "Invalid JSON body"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path.startswith("/api/kol/"):
            return self._api_kol(path[len("/api/kol/"):].strip("/"))
        if path == "/api/triage":
            return self._api_triage()
        if path == "/api/experiences":
            return self._api_experiences()
        if path == "/api/route":
            return self._api_route()
        if path == "/api/replay":
            return self._api_replay()
        if path == "/api/playbook":
            return self._api_playbook()
        if path == "/api/aggregate":
            return self._api_aggregate()
        if path == "/api/chat/session":
            return self._api_session()
        if path != "/api/chat":
            return self._json(404, {"error": "not found"})

        origin = self.headers.get("Origin") or ""
        if not origin_allowed(origin, self.headers.get("Host", "")):
            return self._json(403, {"error": "Origin not allowed"})

        ip = self.client_address[0]
        if rate_limited(ip):
            return self._json(429, {"error": "Too many requests, slow down.",
                                    "code": "RATE_LIMITED"})

        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY_BYTES:
            return self._json(400, {"error": "Invalid JSON body"})
        raw = self.rfile.read(length)
        if os.environ.get("TA_CAPTURE"):
            # 调试用：把浏览器真实发来的 prompt 原样落盘，方便检查拼装结果
            try:
                with open(os.path.join(HERE, "prompt_capture.json"), "wb") as f:
                    f.write(raw)
            except OSError:
                pass
        try:
            req = json.loads(raw.decode("utf-8"))
        except Exception:
            return self._json(400, {"error": "Invalid JSON body"})

        # ---- 以下校验顺序与错误文案，逐条对齐线上网关 ----
        messages = req.get("messages")
        if not isinstance(messages, list) or not (1 <= len(messages) <= MAX_MESSAGES):
            return self._json(400, {
                "error": "messages must be a non-empty array with at most %d items" % MAX_MESSAGES,
                "code": "INVALID_MESSAGES"})

        clean = []
        for m in messages:
            if not isinstance(m, dict):
                return self._json(400, {"error": "Each message must have a valid role "
                                                 "(system, user, assistant) and string content.",
                                        "code": "INVALID_MESSAGE_FORMAT"})
            role = m.get("role")
            content = m.get("content")
            if role not in ALLOWED_ROLES or not isinstance(content, str):
                return self._json(400, {"error": "Each message must have a valid role "
                                                 "(system, user, assistant) and string content.",
                                        "code": "INVALID_MESSAGE_FORMAT"})
            clean.append({"role": role, "content": content[:8000]})

        systems = [m for m in clean if m["role"] == "system"]
        if len(systems) != 1:
            return self._json(400, {"error": "Exactly one authorized system message is required.",
                                    "code": "INVALID_SYSTEM_PROMPT"})
        if prompt_hash(systems[0]["content"]) not in _ALLOWED_PROMPT_SHA:
            return self._json(403, {"error": "Unauthorized system prompt",
                                    "code": "INVALID_SYSTEM_PROMPT"})

        max_tokens = min(int(req.get("max_tokens") or 800), MAX_TOKENS_CAP)
        stream = req.get("stream", True)

        if conf.OFFLINE:
            return self._local_answer(clean, stream)
        return self._proxy_llm(clean, conf.MODEL, max_tokens, stream, req.get("temperature", 0.2))

    def _api_session(self):
        """多轮会话：把上一轮结论与未决问题带进这一轮。"""
        req, err = self._read_json(24 * 1024)
        if err is not None:
            return err
        import session
        action = str(req.get("action") or "turn")
        sid = str(req.get("session_id") or "").strip()

        if action == "new":
            s = session.new(topic=req.get("situation") or "", slug=req.get("slug") or "")
            return self._json(200, {"session_id": s["id"], "session": s})

        if action == "get":
            s = session.load(sid) if sid else None
            if not s:
                return self._json(404, {"error": "session not found"})
            return self._json(200, {"session": s, "context": session.context(s)})

        if action == "delete":
            return self._json(200, {"deleted": session.delete(sid) if sid else False})

        if action == "turn":
            situation = str(req.get("situation") or "").strip()
            slug = str(req.get("slug") or "").strip()
            if not slug or not situation:
                return self._json(400, {"error": "slug / situation 都必填"})
            s = session.load(sid) if sid else session.new(topic=situation, slug=slug)
            if not s:
                s = session.new(topic=situation, slug=slug)
            session.add_turn(s, "user", situation, slug=slug)

            # 带上轮上下文做推演
            prev = session.context(s, last_n=3)
            info = (str(req.get("info") or "").strip()
                    + ("\n【上文】\n" + prev if prev else ""))
            try:
                import advisor_loop
                out = advisor_loop.advise(self.site_dir, slug, situation, info=info,
                                          use_tools=bool(req.get("use_tools", True)),
                                          trace=bool(req.get("trace", False)))
            except Exception as e:
                import traceback
                traceback.print_exc()
                return self._json(500, {"error": "advise failed", "detail": str(e)[:200]})

            # 结论与追问写回会话
            findings = [a.get("action") for a in (out.get("advice") or []) if a.get("action")]
            session.merge_findings(s, findings)
            session.set_open_questions(s, out.get("questions") or [])
            summary = out.get("advice")[0].get("action") if out.get("advice") else out.get("verdict")
            session.add_turn(s, "system", summary or "", slug=slug,
                             payload={"verdict": out.get("verdict"),
                                      "n_advice": len(out.get("advice") or []),
                                      "facts": [f.get("tool") for f in (out.get("facts") or [])]})
            out["session_id"] = s["id"]
            out["context_used"] = bool(prev)
            out["turn_no"] = len(s.get("turns", []))
            return self._json(200, out)

        return self._json(400, {"error": "unknown action"})

    def _api_triage(self):
        req, err = self._read_json(8 * 1024)
        if err is not None:
            return err
        q = str(req.get("question") or req.get("situation") or "").strip()
        if not q:
            return self._json(400, {"error": "question required"})
        try:
            import triage
            out = triage.triage(q, self.site_dir,
                                n=min(int(req.get("n") or 4), 8),
                                allow_llm=bool(req.get("allow_llm", True)))
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self._json(500, {"error": "triage failed", "detail": str(e)[:200]})
        return self._json(200, out)

    def _api_triage(self):
        req, err = self._read_json(8 * 1024)
        if err is not None:
            return err
        q = str(req.get("question") or req.get("situation") or "").strip()
        if not q:
            return self._json(400, {"error": "question required"})
        try:
            import triage
            out = triage.triage(q, self.site_dir,
                                n=min(int(req.get("n") or 4), 8),
                                allow_llm=bool(req.get("allow_llm", True)))
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self._json(500, {"error": "triage failed", "detail": str(e)[:200]})
        return self._json(200, out)

    def _api_advise(self):
        req, err = self._read_json(16 * 1024)
        if err is not None:
            return err
        slug = str(req.get("slug") or "").strip()
        situation = str(req.get("situation") or "").strip()
        if not slug or not situation:
            return self._json(400, {"error": "slug / situation 都必填"})
        if len(situation) > 2000:
            return self._json(400, {"error": "situation too long (max 2000)"})
        try:
            import advisor_loop
            out = advisor_loop.advise(self.site_dir, slug, situation,
                                      info=req.get("info") or None,
                                      use_tools=bool(req.get("use_tools", True)),
                                      trace=bool(req.get("trace", False)))
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self._json(500, {"error": "advise failed", "detail": str(e)[:200]})
        return self._json(200, out)

    def _api_experiences(self):
        req, err = self._read_json(4 * 1024)
        if err is not None:
            return err
        slug = str(req.get("slug") or "").strip()
        if not slug:
            return self._json(400, {"error": "slug required"})
        try:
            import experience
            out = experience.get(self.site_dir, slug, force=bool(req.get("force")))
        except Exception as e:
            return self._json(500, {"error": "experiences failed", "detail": str(e)[:200]})
        return self._json(200, out)

    def _api_kol(self, slug):
        req, err = self._read_json()
        if err is not None:
            return err
        q = str(req.get("question") or "").strip()
        if not q:
            return self._json(400, {"error": "question required"})
        if len(q) > 300:
            return self._json(400, {"error": "question too long (max 300 chars)"})
        site = self.site_dir
        if not os.path.isdir(os.path.join(site, slug, "data")):
            return self._json(404, {"error": "unknown kol: %s" % slug})
        try:
            import kol_agent
            out = kol_agent.ask(slug, q, site, trace=bool(req.get("trace", True)))
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self._json(500, {"error": "kol agent failed", "detail": str(e)[:200]})
        return self._json(200, out)

    def _api_route(self):
        req, err = self._read_json(8 * 1024)
        if err is not None:
            return err
        text = str(req.get("text") or "").strip()
        if len(text) < 4:
            return self._json(400, {"error": "事件描述太短"})
        try:
            import triage
            out = triage.event(text, self.site_dir, allow_llm=bool(req.get("allow_llm", True)),
                               trace=bool(req.get("trace", False)))
        except Exception as e:
            return self._json(500, {"error": "route failed", "detail": str(e)[:200]})
        # 没有对应场景卡时，别让用户撞墙：给一条可以直接走的兜底路径
        if not out.get("scenario"):
            note = "没有对应的场景卡，改用多人汇集：各自按本人经验独立回答，再横向比较。"
            cov = out.get("coverage") or {}
            if out.get("coverage_note"):
                note = out["coverage_note"] + " 下面是他们在「如何应对不可预判事件」上的通用框架。"
            elif cov.get("docs"):
                note = ("库里提到「%s」的有 %d 条片段（%d 位作者），但未见针对这个事件本身的判断；"
                        "下面是他们的通用应对框架，具体结论以各自引用为准。"
                        % (cov.get("entity"), cov.get("docs"), cov.get("authors")))
            out["fallback"] = {
                "type": "aggregate",
                "question": text + " 这对交易和仓位意味着什么？他们各自会怎么应对？",
                "note": note,
            }
        return self._json(200, out)

    def _api_replay(self):
        req, err = self._read_json(8 * 1024)
        if err is not None:
            return err
        slug = str(req.get("slug") or "").strip()
        sid = str(req.get("scenario") or "").strip()
        as_of = str(req.get("as_of") or "").strip()
        if not (slug and sid and as_of):
            return self._json(400, {"error": "slug / scenario / as_of 都必填"})
        try:
            import playbook
            out = playbook.replay(slug, sid, as_of, self.site_dir,
                                  window=min(int(req.get("window_days") or 45), 180))
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self._json(500, {"error": "replay failed", "detail": str(e)[:200]})
        return self._json(200, out)

    def _api_playbook(self):
        req, err = self._read_json()
        if err is not None:
            return err
        sid = str(req.get("scenario") or "").strip()
        if not sid:
            return self._json(400, {"error": "scenario required"})
        try:
            import playbook
            slugs = req.get("slugs") or None
            if slugs and len(slugs) == 1 and not req.get("matrix"):
                out = playbook.card(slugs[0], sid, self.site_dir,
                                    force=bool(req.get("force")), trace=bool(req.get("trace", False)),
                                    as_of=req.get("as_of") or None,
                                    focus=req.get("focus") or None)
            else:
                out = playbook.matrix(sid, self.site_dir, slugs=slugs,
                                      max_kol=min(int(req.get("max_kol") or 5), 8),
                                      as_of=req.get("as_of") or None,
                                      focus=req.get("focus") or None)
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self._json(500, {"error": "playbook failed", "detail": str(e)[:200]})
        return self._json(200, out)

    def _api_aggregate(self):
        req, err = self._read_json()
        if err is not None:
            return err
        q = str(req.get("question") or "").strip()
        if not q:
            return self._json(400, {"error": "question required"})
        if len(q) > 300:
            return self._json(400, {"error": "question too long (max 300 chars)"})
        try:
            import aggregate
            out = aggregate.run(q, self.site_dir,
                                slugs=req.get("slugs") or None,
                                max_kol=min(int(req.get("max_kol") or 5), 8),
                                trace=bool(req.get("trace", False)),
                                use_triage=bool(req.get("use_triage", True)))
        except Exception as e:
            import traceback
            traceback.print_exc()
            return self._json(500, {"error": "aggregate failed", "detail": str(e)[:200]})
        return self._json(200, out)

    # ---------- 模式 A：Magpie / 任意 OpenAI 兼容网关（真流式） ----------
    def _proxy_llm(self, messages, model, max_tokens, stream, temperature, retried=False):
        url = conf.BASE_URL + "/chat/completions"
        body = json.dumps({
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": bool(stream),
        }).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + conf.API_KEY,
        })
        try:
            resp = urllib.request.urlopen(req, timeout=90)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:400]
            sys.stderr.write("[gateway] HTTP %s: %s\n" % (e.code, detail))
            return self._local_answer(messages, stream, reason="模型网关返回 %s" % e.code)
        except Exception as e:
            sys.stderr.write("[gateway] unreachable: %s\n" % e)
            return self._local_answer(messages, stream, reason="模型网关不可用")

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self._api_headers()
        self.end_headers()
        got_content = False
        try:
            while True:
                chunk = resp.read(512)
                if not chunk:
                    break
                if b'"content"' in chunk:
                    got_content = True
                self.wfile.write(chunk)
                self.wfile.flush()
        except Exception:
            pass
        finally:
            resp.close()
        if not got_content:
            sys.stderr.write("[gateway] 响应里没有任何 content 增量\n")

    # ---------- 模式 B：本地抽取式作答（零依赖、离线 / 兜底） ----------
    def _local_answer(self, messages, stream, reason=""):
        answer = build_local_answer(messages)
        if reason:
            answer = "> ⚠️ %s，已切到本地抽取式引擎作答。\n\n" % reason + answer
        model = "local-extractive-v1"
        if not stream:
            return self._json(200, {
                "id": "chatcmpl-local", "object": "chat.completion", "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": answer},
                             "finish_reason": "stop"}],
            })
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self._api_headers()
        self.end_headers()
        try:
            for piece in chunk_text(answer, 14):
                self.wfile.write(sse_delta(piece, model).encode("utf-8"))
                self.wfile.flush()
                time.sleep(0.012)      # 模拟打字机节奏，让前端展示"流式"
            self.wfile.write(sse_done(model).encode("utf-8"))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


def port_in_use(host, port):
    """这个端口上是否已经有服务在听。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5):
            return True
    except OSError:
        return False


def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)   # 输出被管道接走时也能实时看到启动信息
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-origin", action="append", default=[],
                    metavar="ORIGIN", help="额外放行的跨站来源，如 https://zssssss.github.io（可重复）")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--host", default="0.0.0.0",
                    help="监听地址，默认 0.0.0.0（局域网可访问）；只给本机用可设 127.0.0.1")
    ap.add_argument("--site", default=DEFAULT_SITE)
    ap.add_argument("--model", default=conf.MODEL, help="模型 id，默认 %s" % conf.MAGPIE_MODEL)
    ap.add_argument("--offline", action="store_true", help="不调模型，纯本地抽取式")
    ap.add_argument("--show-prompt", metavar="SLUG", help="打印某子站渲染后的 system prompt 并退出")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    site = os.path.abspath(args.site)
    if not os.path.isdir(site):
        sys.exit("site 目录不存在: %s" % site)
    Handler.site_dir = site
    conf.MODEL = args.model
    conf.OFFLINE = bool(args.offline)
    for o in args.allow_origin:
        ALLOWED_ORIGINS.add(o.rstrip("/"))

    if args.show_prompt:
        page = os.path.join(site, args.show_prompt, "index.html")
        if not os.path.isfile(page):
            sys.exit("找不到 %s" % page)
        patched = patch_html(open(page, encoding="utf-8").read())
        mm = re.search(r"const CJ_AI_CONFIG = (\{.*?\});", patched or "", re.S)
        if not mm:
            sys.exit("%s 没有 CJ_AI_CONFIG（可能是单篇 PDF 页），无 AI 助手" % args.show_prompt)
        cfg = json.loads(mm.group(1))
        print("model = %s\n" % cfg["model"])
        print(cfg["systemPrompt"])
        return

    # 端口已被占用就直接退出，别再起第二个进程——
    # 两个实例同时监听时，旧的会抢走请求，表现为"接口 404"这种怪问题。
    if port_in_use(args.host, args.port):
        sys.exit("端口 %d 已被占用（服务可能已在运行）。直接打开 http://127.0.0.1:%d/ 即可，"
                 "或先运行 stop.bat 再启动。" % (args.port, args.port))

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.verbose = args.verbose
    load_template()          # 预热，让 /api/health 能报出模板 mtime
    n_hash = preload_prompt_hashes(site)
    print(" 已登记 %d 份 prompt 指纹（冷启动后缓存页面也能直接提问）" % n_hash)
    mode = "本地抽取式引擎（--offline）" if conf.OFFLINE else "Magpie 网关 · %s" % conf.MODEL
    lan = lan_ips() if args.host in ("0.0.0.0", "") else []
    print("=" * 62)
    print(" Trader-Archives 本地实现已启动")
    print(" 站点根目录 : %s" % site)
    print(" 本机访问   : http://127.0.0.1:%d/" % args.port)
    for ip in lan:
        print(" 局域网访问 : http://%s:%d/" % (ip, args.port))
    if args.host in ("0.0.0.0", "") and not lan:
        print(" 局域网访问 : 未探测到网卡地址，用 ipconfig 查本机 IPv4 后访问 :%d" % args.port)
    print(" 回答模式   : %s" % mode)
    print(" 网关接口   : POST /api/chat  (OpenAI 兼容 SSE)")
    if args.host in ("0.0.0.0", ""):
        print("-" * 62)
        print(" 已绑定 0.0.0.0：同一局域网内的手机/平板可直接访问上面的地址。")
        print(" 首次被墙外拦截时，用管理员 CMD 放行一次端口：")
        print("   netsh advfirewall firewall add rule name=\"TraderArchives\" dir=in action=allow protocol=TCP localport=%d" % args.port)
    print("=" * 62)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
