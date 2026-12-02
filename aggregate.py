# -*- coding: utf-8 -*-
"""汇总层：先让每位博主各自独立作答，再把「独立答案」汇总，而不是混合原始语料。

为什么要这样：如果直接把 17 个人的片段混在一个上下文里让模型答，
模型会把不同人的经验缝在一起，得到谁都不像的答案。
先各自成篇、再横向比较，才能看出谁和谁真的不一致。
"""
import re
import time
from concurrent.futures import ThreadPoolExecutor

import kol_agent

SYNTH_SYS = """你是交易研究员。下面是多位交易员针对同一问题、各自独立给出的回答，每段都只依据他们本人的原始推文。

请做横向汇总，输出四块：
1. **共识**：至少两人一致的判断，写清是哪几位、依据是什么；
2. **分歧**：谁和谁不一致，分歧点在哪，各自成立的前提是什么（不要和稀泥地说"因人而异"）；
3. **分工**：不同资金体量、不同风格的人更适合参考谁；
4. **盲区**：这些回答里都没覆盖到的部分。

规则：
- 每条论断后面标注归属，格式（姓名 日期），日期取该段里出现过的；
- 只能使用这四类信息里出现过的内容，不要引入新观点，不要编数字；
- 400~700 字，说人话，不要"综上所述"。"""


def run(question, site, slugs=None, max_kol=5, trace=False, use_triage=True):
    from retrieval import get as get_retriever
    r = get_retriever(site)
    t0 = time.time()

    triage_info = None
    if not slugs and use_triage:
        # 先分诊再选人：问对该类型最对口的几位，而不是一律问满
        try:
            import triage
            tr = triage.triage(question, site, n=max_kol)
            slugs = [p["slug"] for p in tr["picked"]][:max_kol]
            triage_info = {"types": tr["types"], "scenario": tr.get("scenario"),
                           "method": tr["method"], "why": tr.get("why"),
                           "picked": tr["picked"]}
        except Exception:
            slugs = None

    if not slugs:
        import triage
        slugs = triage.pick_by_retrieval(r, question, max_kol=max_kol)
    # 保持稳定顺序，方便对比
    slugs = list(dict.fromkeys(slugs))[:max_kol]

    def one(s):
        try:
            return kol_agent.ask(s, question, site, trace=False)
        except Exception as e:
            return {"slug": s, "name": s, "handle": "", "answer": "（调用失败：%s）" % str(e)[:80],
                    "evidence_count": 0, "citations": {"anchors": [], "quotes": []}}

    # 并发上限 3：再高会触发网关限流，反而更慢（实测 4 路时有批次返回空）
    with ThreadPoolExecutor(max_workers=min(3, len(slugs))) as ex:
        per = list(ex.map(one, slugs))

    ok = [p for p in per if p.get("evidence_count")]
    if not ok:
        return {"question": question, "participants": [], "per_kol": per,
                "synthesis": "没有任何博主收录过与这个问题相关的内容。", "elapsed": 0}

    import llm
    body = "\n\n".join("### %s %s\n%s" % (p["name"], p["handle"] or "", p["answer"]) for p in ok)
    synth = llm.chat([
        {"role": "system", "content": SYNTH_SYS},
        {"role": "user", "content": "【问题】\n%s\n\n【各人独立回答】\n%s" % (question, body)},
    ], max_tokens=900, temperature=0.3)

    out = {
        "question": question,
        "triage": triage_info,
        "participants": [{"slug": p["slug"], "name": p["name"], "handle": p["handle"],
                          "evidence_count": p["evidence_count"],
                          "verified_anchors": sum(1 for a in p["citations"]["anchors"] if a.get("ok")),
                          "unverified_quotes": p["citations"].get("unverified_quotes", 0)}
                         for p in per],
        "per_kol": per,
        "synthesis": synth,
        "elapsed": round(time.time() - t0, 1),
    }
    if not trace:
        for p in out["per_kol"]:
            p.pop("evidence", None)
    return out
