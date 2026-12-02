# -*- coding: utf-8 -*-
"""
统一引用键（cite key）：把散落在各处的出处变成可精确回查的键。

现状的问题：
  经验的 source 是字符串「（无日期 #t-06）（2025-12-15 #t-01）」，
  校验时只能靠正则猜它指哪条原文——锚点 #t-06 在一个博主里可能对应几十条片段。

改成：
  每个片段有一个全局唯一的 cite key，形如 `<slug>::<doc_id>`；
  经验/卡片的出处存 cite key 列表（可保留原文表述供人看）；
  校验时用 dict 精确查表，而不是字符串匹配。
"""
import json
import os
import re

SEP = "::"


def cite_key(slug, doc_id):
    return "%s%s%s" % (slug, SEP, doc_id)


def build_index(site):
    """建 (slug, doc_id) -> doc 的映射，并给出 doc_id -> anchor 的反查。"""
    import glob
    out = {}
    for f in sorted(glob.glob(os.path.join(site, "*", "data", "ai_rag_index.json"))):
        slug = os.path.basename(os.path.dirname(os.path.dirname(f)))
        try:
            docs = json.load(open(f, encoding="utf-8")).get("docs", [])
        except Exception:
            continue
        for d in docs:
            k = cite_key(slug, d.get("id") or "")
            out[k] = {"slug": slug, "id": d.get("id"), "anchor": d.get("a"),
                       "date": d.get("d"), "kind": d.get("k"), "title": d.get("t"),
                       "text": d.get("x") or "", "weight": d.get("w") or 1.0}
    return out


def audit_keys(slug, keys, index):
    """按 cite key 精确核对一组引用，区分"不存在"和"串了别的人"。

    两个失败模式要分开报：缺失说明编了/写错了键，
    串库说明引用了别人的片段——后者更严重，等于隔离被破坏。
    """
    total, ok = 0, 0
    missing, cross = [], []
    for k in keys or []:
        total += 1
        doc = index.get(k)
        if not doc:
            missing.append(k)
            continue
        if doc.get("slug") != slug:
            cross.append(k)
            continue
        ok += 1
    return {"cite_total": total, "cite_ok": ok,
            "cite_missing": missing, "cross_kol": cross}


def audit_answer(slug, answer, docs):
    """核对一段自然语言回答里的引用：锚点是否真实、引号内是否原文。

    两类伪引用要分开：
      a) #t-01 / #art-03 这种真锚点格式 —— 回查该博主是否存在这条；
      b) #小资金怎么起步 这种含中文的"伪锚点" —— 一律判编造。
         模型在没有锚点的索引上就爱这么写，只有识别出来才能标红。
    正文里的 #BTC 这类话题标签不算引用，靠"含中文"这条筛掉。
    """
    by_anchor = {}
    for d in docs:
        a = d.get("a")
        if a:
            by_anchor.setdefault(a, []).append(d)

    real = re.findall(r"#(?:t|art)-\d{1,2}", answer or "")
    tokens = re.findall(r"#[^\s#，。；、)）\]]{2,24}", answer or "")
    suspicious = [t for t in tokens if t not in real and re.search(r"[\u4e00-\u9fff]", t)]

    checked, missing = [], []
    for a in sorted(set(real)):
        if a in by_anchor:
            checked.append({"anchor": a, "date": by_anchor[a][0].get("d"), "ok": True})
        else:
            checked.append({"anchor": a, "ok": False})
            missing.append(a)
    for t in suspicious:
        checked.append({"anchor": t, "ok": False, "invented": True})
        missing.append(t)

    # 引号内原话：允许是原文的片段，只比实义字符（标点/空格/大小写差异不算错）
    def norm(t):
        return re.sub(r"[^\w\u4e00-\u9fff]", "", t or "").lower()

    corpus = norm("\n".join((d.get("x") or "") for d in docs))
    quotes = re.findall(r"[「“\"]([^」”\"]{8,60})[」”\"]", answer or "")
    quote_check = [{"quote": q[:30], "ok": norm(q) in corpus} for q in quotes[:8]]

    return {"anchors": checked, "missing": missing, "quotes": quote_check,
            "n_ok": sum(1 for c in checked if c.get("ok")),
            "n_quote_ok": sum(1 for q in quote_check if q["ok"])}
