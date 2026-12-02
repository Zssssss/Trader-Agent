# -*- coding: utf-8 -*-
"""一条命令走完：事件 → 场景路由 → 多博主预案卡 → 分歧要点。

    python tools/demo_pipeline.py "USDC 跌到 0.87，Circle 承认在 SVB 有 33 亿美元存款"
    python tools/demo_pipeline.py "..." --replay vida_bwe --as-of 2023-03-09

本地服务不必启动，直接调模块。
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import playbook          # noqa: E402
import triage            # noqa: E402

SITE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "site"))


def show(c):
    print("\n" + "─" * 62)
    print("【%s】 %s" % (c["name"], c["scenario_name"]))
    print("─" * 62)
    if not c.get("targets"):
        print("  （这个场景他没有相关素材）")
        return
    for s in c.get("situation", [])[:3]:
        print("· %s：%s" % (s.get("label"), (s.get("text") or "")[:110]))
    print("\n  标的 / 方向 / 优先级")
    for t in c["targets"]:
        print("  [%s] %-28s %-22s %s" % (t.get("priority"), (t.get("asset") or "")[:28],
                                         (t.get("action") or "")[:22], (t.get("logic") or "")[:40]))
    inv = c.get("invalidation") or {}
    flag = "✓已核" if inv.get("verified") else "✗未核"
    print("\n  失效条件 %s：%s" % (flag, (inv.get("text") or "")[:100]))
    if inv.get("evidence"):
        print("          依据：%s" % inv["evidence"][:90])
    print("  版本 %s · 语料至 %s" % (c.get("version"), (c.get("corpus") or {}).get("date_to")))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("event")
    ap.add_argument("--max-kol", type=int, default=3)
    ap.add_argument("--replay", metavar="SLUG")
    ap.add_argument("--as-of")
    a = ap.parse_args()

    print("事件：%s" % a.event)
    rt = triage.event(a.event, SITE)
    print("路由：%s（%s，置信度 %.2f）" % (rt.get("scenario_name") or "无匹配",
                                          rt["method"], rt["confidence"]))
    if not rt.get("scenario"):
        print("没有匹配的场景卡。")
        return

    m = playbook.matrix(rt["scenario"], SITE, max_kol=a.max_kol)
    for c in m["cards"]:
        if "error" in c:
            print("\n[%s] 生成失败：%s" % (c["slug"], c["error"]))
            continue
        show(c)

    if a.replay:
        if not a.as_of:
            sys.exit("--replay 需要同时给 --as-of YYYY-MM-DD")
        print("\n\n" + "=" * 62)
        print("预案回放：%s · as_of %s" % (a.replay, a.as_of))
        print("=" * 62)
        rp = playbook.replay(a.replay, rt["scenario"], a.as_of, SITE)
        print("判定：%s" % rp["review"].get("verdict"))
        for h in (rp["review"].get("hits") or []):
            print("  - [%s] %s %s" % (h.get("outcome"), (h.get("claim") or "")[:52], h.get("evidence") or ""))
        print("点评：%s" % (rp["review"].get("note") or ""))


if __name__ == "__main__":
    main()
