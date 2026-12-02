# -*- coding: utf-8 -*-
"""单个博主的 agent：知识边界硬隔离在他自己的库里。

隔离由三层保证，不靠 prompt 自觉：
  1. 检索时 author=slug 硬过滤（retrieval.search）；
  2. 组装证据时再断言一次每条 slug 相同，混进一条就抛错；
  3. 作答后校验引用：锚点必须属于该博主，引号内的原话必须能在他库里查到。
第 3 层查不出来的，标成 unverified，前端可以提示。
"""
import re

import persona
from retrieval import get as get_retriever

SYS = """你是「{name} {handle}」的经验代理。你的全部认知来自他本人公开的推文与长文，不得使用任何外部常识或其他博主的观点。

{card}

【铁律】
1. 只用本轮给出的片段作答，片段全部来自他本人，不许引用别处。
2. 用第三人称叙述他的做法与判断（"他倾向于…""他的原话是…"），不要冒充他说话。
3. 片段里没有的，直接说「他公开资料里没聊过这个」，不要用常识补，不要编数字。
4. 每个论断后面带 (日期 #锚点)，至少 2 处；引号内必须是片段原文。{anchor_rule}
5. 发现他自己的说法随时间变过，要按时间讲清，不要说成"他一直认为"。
6. 不给投资建议，不预测价格。
7. 200~450 字，说人话。"""


def _evidence(retriever, slug, question, k=10):
    hits = retriever.search(question, k=k, author=slug)
    bad = [h for h in hits if h["author"] != slug]
    if bad:
        raise AssertionError("隔离失效：检索结果混入了 %s" % {h["author"] for h in bad})
    return hits


def _blocks(hits):
    out = []
    for i, h in enumerate(hits, 1):
        out.append("[%d]（%s %s %s）%s\n%s" % (
            i, h["name"], h["date"] or "无日期", h["anchor"] or "",
            (h["title"] or "")[:36], h["text"] or ""))
    return "\n\n".join(out)


def verify_citations(slug, answer, hits, site):
    """引用审计：锚点归属 + 引号原文是否真的存在。"""
    docs = persona._load_index(site, slug)
    by_anchor = {}
    for d in docs:
        if d.get("a"):
            by_anchor.setdefault(d["a"], []).append(d)

    # 统一走 cite.audit_answer（锚点真伪 + 引号内是否原文，两处共用一套判定）
    import cite
    aud = cite.audit_answer(slug, answer, docs)

    return {
        "anchors": aud["anchors"],
        "missing": aud["missing"],
        "quotes": aud["quotes"],
        "unverified_quotes": sum(1 for q in aud["quotes"] if not q["ok"]),
    }


def ask(slug, question, site, k=10, trace=True):
    import llm
    r = get_retriever(site)
    card = persona.build(site, slug)

    hits = _evidence(r, slug, question, k=k)
    if not hits:
        return {
            "slug": slug, "name": card["name"], "handle": card["handle"],
            "answer": "这位博主的收录资料里没有与这个问题相关的片段（收录至 %s）。"
                      % (card["date_to"] or "未知"),
            "evidence_count": 0, "citations": {"anchors": [], "missing": [], "quotes": []},
        }

    anchor_rule = ("" if card.get("n_anchors") else
                   "注意：这位博主的索引没有分节锚点，引用只写日期，**不要编造 #锚点**。")
    sys_prompt = SYS.format(name=card["name"], handle=card["handle"],
                            card=persona.as_prompt(card), anchor_rule=anchor_rule)
    user = "【他本人的原始片段】\n%s\n\n【问题】\n%s" % (_blocks(hits), question)
    answer = llm.chat([{"role": "system", "content": sys_prompt},
                         {"role": "user", "content": user}], max_tokens=700, temperature=0.3)

    out = {
        "slug": slug, "name": card["name"], "handle": card["handle"],
        "answer": answer, "evidence_count": len(hits),
        "citations": verify_citations(slug, answer, hits, site),
        "coverage": {"from": card["date_from"], "to": card["date_to"],
                     "top_topics": [t["title"] for t in card["top_topics"][:4]]},
    }
    if trace:
        out["evidence"] = [{k2: h[k2] for k2 in ("date", "anchor", "title", "score")} for h in hits]
    return out
