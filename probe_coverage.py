# -*- coding: utf-8 -*-
"""
场景卡矩阵覆盖探针（只读，不调模型）。

用途：给"补全 17×7 场景卡"这件事定优先级。
一张有价值的卡，前提是这位博主**确实聊过这个场景**。没聊过就硬造，
只会产出一堆"通用正确但没有任何个人信息"的空壳卡——那不叫知识，叫噪声。

所以先跑这个探针：每个格子 (博主 × 场景) 检索本人语料，
看能捞到多少条相关片段、多少位作者、多少条已抽出的通用经验能复用。

输出：
  _coverage.json     每个格子的覆盖分与建议（generate / skip）
  控制台摘要        按场景列出可生成 / 应跳过的格子

用法：
  python probe_coverage.py            # 只探针
  python probe_coverage.py --matrix   # 附带打印矩阵热力表
"""
import json
import os
import sys

import config as cfg
import persona
import scenarios as SC
from retrieval import get as get_retriever


def probe(slug, sc, topk=12):
    """一个格子的覆盖情况。"""
    r = get_retriever(cfg.DEFAULT_SITE)
    prof = persona.build(cfg.DEFAULT_SITE, slug)
    kws = sc.get("kws") or []
    query = " ".join(kws[:6])

    hits = r.search(query, k=topk, author=slug)
    n_hits = len(hits)

    # 命中的片段里，有多少真的谈到了这个场景（而不是泛词擦边）
    strong = 0
    for h in hits:
        t = (h.get("text") or "").lower()
        if sum(1 for k in kws if k.lower() in t) >= 2:
            strong += 1

    # 可复用的通用经验：有触发条件命中这个场景的条目
    import experience
    prior = []
    try:
        prior = experience.for_scenario(cfg.DEFAULT_SITE, slug, sc, limit=4)
    except Exception:
        prior = []

    # 这个博主有没有聊过这个场景（用全库检索看有多少作者碰过）
    all_hits = r.search(query, k=60)
    authors = len({h.get("slug") for h in all_hits if h.get("slug")})

    score = strong * 2 + n_hits + len(prior) * 3
    return {
        "slug": slug, "scenario": sc["id"], "scenario_name": sc["name"],
        "n_hits": n_hits, "strong": strong, "prior": len(prior),
        "authors_in_scene": authors,
        "corpus_docs": prof.get("n_docs") or 0,
        "score": score,
        # 强片段 >=2 或 已有可复用经验 >=1 → 值得造卡
        "generate": (strong >= 2) or (len(prior) >= 1 and n_hits >= 3),
    }


def main():
    site = cfg.DEFAULT_SITE
    slugs = persona.list_all(site)
    print("博主 %d 位，场景 %d 类，共 %d 格" % (len(slugs), len(SC.SCENARIOS), len(slugs) * len(SC.SCENARIOS)))

    rows = []
    for slug in slugs:
        for sc in SC.SCENARIOS:
            try:
                p = probe(slug, sc)
            except Exception as e:
                p = {"slug": slug, "scenario": sc["id"], "scenario_name": sc["name"],
                     "error": str(e)[:120], "score": 0, "generate": False,
                     "n_hits": 0, "strong": 0, "prior": 0, "authors_in_scene": 0,
                     "corpus_docs": 0}
            rows.append(p)
            print("  %-16s %-12s hits=%-3d strong=%-3d prior=%-2d authors=%-3d score=%-4d %s"
                  % (slug, sc["id"], p["n_hits"], p["strong"], p["prior"],
                     p["authors_in_scene"], p["score"], "生成" if p["generate"] else "跳过"))

    path = os.path.join(cfg.HERE, "_coverage.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"rows": rows, "slugs": slugs,
                   "scenarios": [s["id"] for s in SC.SCENARIOS]}, f, ensure_ascii=False, indent=1)

    gen = [r for r in rows if r.get("generate")]
    print("\n可生成 %d 格 / 应跳过 %d 格" % (len(gen), len(rows) - len(gen)))
    for sc in SC.SCENARIOS:
        g = [r["slug"] for r in gen if r["scenario"] == sc["id"]]
        print("  %-12s %-16s 生成 %d: %s" % (sc["id"], sc["name"], len(g), ", ".join(g)))
    print("\n写入 %s" % path)

    if "--matrix" in sys.argv:
        print("\n矩阵（列=场景，行=博主，数字=strong 片段数）")
        ids = [s["id"] for s in SC.SCENARIOS]
        print("%-16s %s" % ("", " ".join("%-9s" % i[:9] for i in ids)))
        for slug in slugs:
            cells = []
            for i in ids:
                r = next(x for x in rows if x["slug"] == slug and x["scenario"] == i)
                cells.append("%-9s" % (r["strong"] if r["strong"] else ("·" if not r["generate"] else "1")))
            print("%-16s %s" % (slug, " ".join(cells)))


if __name__ == "__main__":
    main()
