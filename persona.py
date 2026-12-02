# -*- coding: utf-8 -*-
"""每位博主的「经验画像」：从他的索引里抽出这个人到底关心什么、怎么说话、聊到哪。

作用有两个：
  1. 作为该博主 agent 的 system 上下文，让回答落在他自己的框架里；
  2. 提供「覆盖边界」——他没聊过的，agent 要能说出来，而不是拿常识补。
"""
import glob
import json
import os
import re
from collections import Counter, OrderedDict

_cache = {}


def _index_path(site, slug):
    p = os.path.join(site, slug, "data", slug + "_ai_rag_index.json")
    return p if os.path.isfile(p) else os.path.join(site, slug, "data", "ai_rag_index.json")


def _load_index(site, slug):
    return json.load(open(_index_path(site, slug), encoding="utf-8")).get("docs", [])


def _user_info(site, slug):
    p = os.path.join(site, slug, "data", slug + "_user_info.json")
    if os.path.isfile(p):
        try:
            j = json.load(open(p, encoding="utf-8"))
            return {"name": j.get("name") or slug, "handle": "@" + (j.get("screenName") or slug)}
        except Exception:
            pass
    return {"name": slug, "handle": "@" + slug}


def build(site, slug):
    # 缓存键带上索引 mtime：新物料一落盘，画像自动重建，不用重启服务
    try:
        stamp = int(os.path.getmtime(_index_path(site, slug)))
    except OSError:
        stamp = 0
    key = (site, slug, stamp)
    if key in _cache:
        return _cache[key]

    docs = _load_index(site, slug)
    info = _user_info(site, slug)
    dates = sorted(d["d"] for d in docs if d.get("d"))
    kinds = Counter(d.get("k") for d in docs)

    topics = OrderedDict()
    for d in docs:
        t = d.get("t") or ""
        m = re.match(r"#(t-\d+)\s*([\d.]*)\s*(.+)", t)
        if m:
            code, title = m.group(1), m.group(3).split(" · ")[0].strip()
            topics.setdefault(code, {"code": m.group(2) or m.group(1), "title": title, "n": 0})
            topics[code]["n"] += 1

    top_topics = sorted(topics.values(), key=lambda x: -x["n"])[:7]
    thin_topics = sorted(topics.values(), key=lambda x: x["n"])[:3]

    models = [d for d in docs if d.get("k") == "M"][:5]
    guidelines = [d for d in docs if d.get("k") == "H"][:3]

    card = {
        "slug": slug,
        "name": info["name"],
        "handle": info["handle"],
        "n_docs": len(docs),
        "n_tweets": kinds.get("T", 0),
        "n_articles": kinds.get("A", 0),
        "date_from": dates[0] if dates else "",
        "date_to": dates[-1] if dates else "",
        "top_topics": top_topics,
        "thin_topics": thin_topics,
        "n_anchors": len({d.get("a") for d in docs if d.get("a")}),
        "models": [{"id": m.get("id"), "anchor": m.get("a"), "title": m.get("t"),
                    "text": (m.get("x") or "")[:220]} for m in models],
        "guides": [{"anchor": g.get("a"), "title": g.get("t"), "text": (g.get("x") or "")[:160]}
                   for g in guidelines],
    }
    _cache[key] = card
    return card


def as_prompt(card):
    """渲染成 system 里的一段，控制长度（约 500~700 字）。"""
    lines = [
        "【他的经验画像】",
        "%s %s｜收录 %s 至 %s｜%d 条原创推文、%d 段长文切片" % (
            card["name"], card["handle"], card["date_from"] or "?",
            card["date_to"] or "?", card["n_tweets"], card["n_articles"]),
        "长期关注的方向：" + "；".join(
            "%s %s（%d 条）" % (t["code"], t["title"], t["n"]) for t in card["top_topics"]),
        "聊得较少：" + "、".join("%s %s" % (t["code"], t["title"]) for t in card["thin_topics"]),
    ]
    if card["models"]:
        lines.append("他自己的核心原话模型：")
        for m in card["models"][:4]:
            lines.append("- [%s] %s：%s" % (m["anchor"] or m["id"], m["title"], m["text"]))
    return "\n".join(lines)


def list_all(site):
    out = []
    for p in sorted(glob.glob(os.path.join(site, "*", "index.html"))):
        slug = os.path.basename(os.path.dirname(p))
        if os.path.isdir(os.path.join(site, slug, "data")):
            out.append(slug)
    return out
