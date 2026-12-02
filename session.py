# -*- coding: utf-8 -*-
"""会话状态：让"和某个博主持续对话"成为可能。

之前每一轮都是无状态的——用户追问"那如果没跌破呢"，系统完全不知道上文是什么，
只能重新检索、重新推演，于是失忆、重复、矛盾。

这里维护一份可持久化的会话：
  - 逐轮记录：用户说了什么、系统答了什么、用了哪些经验/证据
  - 追问时把上一轮的结论与未决问题带进上下文
  - 同一博主的多轮对话，经验条目保持同一批（避免每轮重抽）
  - 结论级缓存：同一个（博主 + 局面指纹）不重复推演
"""
import hashlib
import json
import os
import time
import uuid

SESSION_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_sessions")
MAX_TURNS_KEPT = 20          # 每会话保留的轮次上限
os.makedirs(SESSION_DIR, exist_ok=True)


def _path(sid):
    return os.path.join(SESSION_DIR, "%s.json" % sid)


def new(topic="", slug=""):
    sid = uuid.uuid4().hex[:12]
    s = {
        "id": sid,
        "created_at": int(time.time()),
        "updated_at": int(time.time()),
        "topic": topic,
        "slug": slug,
        "turns": [],
        "open_questions": [],     # 还没答清楚的（用户该补的信息）
        "findings": [],           # 已确认的结论，后续轮次要保持一致
        "cache": {},              # 结论缓存 key -> 结果
    }
    save(s)
    return s


def load(sid):
    p = _path(sid)
    if not os.path.isfile(p):
        return None
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return None


def save(s):
    s["updated_at"] = int(time.time())
    s["turns"] = s.get("turns", [])[-MAX_TURNS_KEPT:]
    try:
        with open(_path(s["id"]), "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
    except OSError:
        pass
    return s


def add_turn(s, role, text, slug=None, payload=None):
    s.setdefault("turns", []).append({
        "t": int(time.time()),
        "role": role,               # user / system
        "text": text,
        "slug": slug,
        "payload": payload or {},  # 结构化结果（建议、证据、追问等）
    })
    return save(s)


def context(s, last_n=3):
    """给下一轮拼的上下文：最近几轮 + 已有结论 + 待补信息。"""
    if not s:
        return ""
    turns = s.get("turns", [])[-last_n:]
    lines = []
    for t in turns:
        who = "用户" if t["role"] == "user" else "助手"
        body = (t.get("text") or "").strip().replace("\n", " ")
        if len(body) > 220:
            body = body[:220] + "…"
        lines.append("%s：%s" % (who, body))
    ctx = "\n".join(lines)
    if s.get("findings"):
        ctx += "\n【上一轮已确认的结论，必须保持一致，不要推翻或重复】\n" + "\n".join(
            "- " + f for f in s["findings"][-5:])
    if s.get("open_questions"):
        ctx += "\n【上一轮提出、用户尚未回答的问题】\n" + "\n".join(
            "- " + q for q in s["open_questions"][-5:])
    return ctx


def merge_findings(s, new_findings):
    """把新结论并入会话，旧的保留（结论应当稳定，不能随轮次漂移）。"""
    seen = {f[:40] for f in s.get("findings", [])}
    added = 0
    for f in new_findings or []:
        f = (f or "").strip()
        if len(f) < 8:
            continue
        key = f[:40]
        if key in seen:
            continue
        seen.add(key)
        s.setdefault("findings", []).append(f)
        added += 1
    return save(s), added


def set_open_questions(s, questions):
    s["open_questions"] = [q for q in (questions or []) if q]
    return save(s)


def situation_fingerprint(slug, situation, info=None):
    """局面指纹：同一局面（含关键数字）不重复推演。"""
    nums = []
    for tok in (situation or "").split():
        t = tok.strip("，。,.、")
        if any(ch.isdigit() for ch in t):
            nums.append(t)
    key = "%s|%s|%s" % (slug, " ".join(sorted(nums)), (info or "")[:120])
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def list_sessions(limit=30):
    out = []
    for fn in os.listdir(SESSION_DIR):
        if not fn.endswith(".json"):
            continue
        try:
            s = json.load(open(os.path.join(SESSION_DIR, fn), encoding="utf-8"))
            out.append({"id": s["id"], "topic": s.get("topic"), "slug": s.get("slug"),
                        "turns": len(s.get("turns", [])), "updated_at": s.get("updated_at", 0)})
        except Exception:
            continue
    out.sort(key=lambda x: -x["updated_at"])
    return out[:limit]


def delete(sid):
    p = _path(sid)
    if os.path.isfile(p):
        os.remove(p)
        return True
    return False
