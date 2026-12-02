# -*- coding: utf-8 -*-
"""
场景卡矩阵批量补全。

背景：
  7 类场景 × 17 位博主 = 119 格，原来只有 8 张卡。矩阵残缺意味着
  「某位博主遇到某类事件时有什么预案」这个查询，大多数格子是空的。

  但不能无脑把 119 格全造一遍——一位博主没聊过的场景，硬造出来的卡
  只会是"通用正确但没有任何个人信息"的空壳，反而污染知识库。

  所以分两步：
  1. probe_coverage.py 先探每个格子的语料覆盖（strong 片段数）
  2. 这里只生成「确实有料」的格子，并且允许**分批推进**：
     按覆盖分从高到低排，先把最有料的那批做完，随时可以中断续跑。

用法：
  python backfill_cards.py --limit 10          # 只做覆盖分最高的 10 格
  python backfill_cards.py --scenario etf      # 只做某个场景
  python backfill_cards.py --only web3feng     # 只做某位博主
  python backfill_cards.py --dry-run           # 只看计划，不调用模型
  python backfill_cards.py --rescan            # 重探覆盖，忽略已有卡
"""
import argparse
import json
import os
import time

import config as cfg
import playbook
import scenarios as SC

COVER = os.path.join(cfg.HERE, "_coverage.json")


def load_plan(only_scenario=None, only_slug=None, rescan=False):
    """读探针结果，排出要生成的格子。"""
    if rescan or not os.path.isfile(COVER):
        import probe_coverage
        probe_coverage.main()
    data = json.load(open(COVER, encoding="utf-8"))
    rows = data["rows"]

    plan = []
    for r in rows:
        if not r.get("generate"):
            continue
        if only_scenario and r["scenario"] != only_scenario:
            continue
        if only_slug and r["slug"] != only_slug:
            continue
        plan.append(r)

    # 覆盖分高的先做——那些格子最可能有干货
    plan.sort(key=lambda x: -x["score"])
    return plan


def card_path(slug, sid):
    return os.path.join(cfg.DEFAULT_SITE, slug, "data", "playbook_%s.json" % sid)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="最多做几格（0=不限）")
    ap.add_argument("--scenario", default=None, help="只做某个场景 id")
    ap.add_argument("--only", default=None, help="只做某位博主")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--rescan", action="store_true", help="重探覆盖")
    ap.add_argument("--skip-existing", action="store_true", default=True)
    ap.add_argument("--min-score", type=int, default=0, help="只看覆盖分 >= N 的格子")
    args = ap.parse_args()

    plan = load_plan(args.scenario, args.only, args.rescan)
    if args.min_score:
        plan = [r for r in plan if r["score"] >= args.min_score]
    if args.limit:
        plan = plan[:args.limit]

    todo = []
    for r in plan:
        p = card_path(r["slug"], r["scenario"])
        if args.skip_existing and os.path.isfile(p):
            continue
        todo.append(r)

    print("计划生成 %d 格（候选 %d 格，已有卡的跳过）" % (len(todo), len(plan)))
    for r in todo:
        print("  %-16s %-12s score=%-4d strong=%-3d prior=%d"
              % (r["slug"], r["scenario"], r["score"], r["strong"], r["prior"]))

    if args.dry_run:
        print("\n--dry-run，未调用模型")
        return

    print("\n开始生成...")
    t0 = time.time()
    ok = fail = 0
    for i, r in enumerate(todo, 1):
        slug, sid = r["slug"], r["scenario"]
        el = time.time() - t0
        print("[%d/%d] %-16s %-12s ... " % (i, len(todo), slug, sid), end="", flush=True)
        try:
            out = playbook.card(slug, sid, cfg.DEFAULT_SITE, force=True, trace=False)
            if out.get("empty"):
                print("空（本人无相关语料）  %.0fs" % (time.time() - t0 - el))
                fail += 1
            else:
                print("ok evidence=%-3d inv_verified=%-5s  用时%.0fs 累计%.0fs"
                      % (out.get("evidence_count") or 0,
                         (out.get("invalidation") or {}).get("verified"),
                         time.time() - t0 - el, time.time() - t0))
                ok += 1
        except Exception as e:
            print("失败: %s" % str(e)[:100])
            fail += 1

    print("\n完成：成功 %d，失败/空 %d，总耗时 %.0fs" % (ok, fail, time.time() - t0))

    # 收编到经验层
    import experience
    print("\n收编场景经验到经验层...")
    for slug in sorted({r["slug"] for r in todo}):
        try:
            h = experience.harvest(cfg.DEFAULT_SITE, slug, force=False)
            print("  %-16s 场景经验 %d 条，卡 %d 张" % (slug, h["after"], h["cards"]))
        except Exception as e:
            print("  %-16s 收编失败: %s" % (slug, str(e)[:80]))


if __name__ == "__main__":
    main()
