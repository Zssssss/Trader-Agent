# -*- coding: utf-8 -*-
"""经验覆盖矩阵：谁的经验覆盖哪些场景，谁其实没什么可迁移经验。

用途：决定爬虫该往哪补，以及哪些博主值得重点做。
"""
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import experience  # noqa: E402
import persona    # noqa: E402
import playbook   # noqa: E402

SITE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "site"))


TYPES = {
    "风控仓位": ["止损", "仓位", "杠杆", "爆仓", "归零", "风险敞口", "上限", "半仓", "回撤", "强平"],
    "择时周期": ["时机", "击球区", "周期", "回调", "突破", "入场", "抄底", "逃顶", "分批", "左侧", "右侧"],
    "标的筛选": ["标的", "叙事", "项目", "公司", "赛道", "筛选", "龙头", "市值", "估值", "护城河", "垄断"],
    "识别证伪": ["刷量", "机器人", "老鼠仓", "假", "噪音", "验证", "核实", "区分", "骗", "陷阱", "翻单"],
    "执行纪律": ["纪律", "规则", "写死", "复盘", "心态", "情绪", "执行", "计划", "一致性", "记录"],
    "信息工具": ["数据", "实盘", "API", "工具", "指标", "监控", "盘口", "链上", "查询", "观察"],
}


def classify_type(exp):
    """按经验的内容类型归类（跨场景的判断规则，比场景维度更有解释力）。"""
    blob = " ".join(str(exp.get(k) or "") for k in ("trigger", "action", "rationale", "boundary"))
    best, best_n = None, 0
    for t, kws in TYPES.items():
        n = sum(1 for k in kws if k in blob)
        if n > best_n:
            best, best_n = t, n
    return best or "其他"


def classify(exp):
    """把一条经验归到最贴近的场景。

    **场景绑定经验直接用它自己的 scenario 字段**——收编时已经标好了，
    不该再靠关键词猜。猜的结果是错的：63 张卡收编出 63 条场景经验，
    但用关键词分类时 liquidation / crash 两类显示 0 人覆盖，
    实际上有十几张卡——全被判成了"通用"。

    通用经验没有 scenario 字段，才走关键词判定。要求至少命中 2 个场景词，
    否则算通用——否则"插针/清算/流动性"这种词
    会把几乎所有交易经验都算到 liquidation 名下（第一版就踩了这个坑，14 人"覆盖"）。
    """
    sid = exp.get("scenario")
    if sid:
        return sid

    blob = " ".join(str(exp.get(k) or "") for k in ("trigger", "action", "rationale", "boundary")).lower()
    best, best_n = None, 0
    for sc in playbook.SCENARIOS:
        kws = list(sc.get("kws") or []) + list(sc.get("markers") or [])
        hits = [k for k in kws if k.lower() in blob]
        n = sum(1 for k in hits if len(k) >= 3) + 0.5 * sum(1 for k in hits if len(k) < 3)
        if n > best_n:
            best, best_n = sc["id"], n
    return best if best_n >= 1.5 else "general"


def load_exps(slug):
    """通用经验 + 场景经验（已收编的卡），一起去重。

    只读 experiences.json 会漏掉场景卡里那些具体判断——它们不是"跨场景规则"，
    抽取时被判为不可迁移就没进来，但建议时恰恰最有用。
    """
    out, name = [], None
    f = os.path.join(SITE, slug, "data", "experiences.json")
    if os.path.isfile(f):
        d = json.load(open(f, encoding="utf-8"))
        name = d.get("name")
        out.extend(dict(e, scope="general") for e in (d.get("experiences") or []))
    sf = os.path.join(SITE, slug, "data", "experiences_scene.json")
    if os.path.isfile(sf):
        try:
            d2 = json.load(open(sf, encoding="utf-8"))
            out.extend(d2.get("notes") or [])
        except Exception:
            pass
    return name, out


def main():
    slugs = persona.list_all(SITE)
    sc_names = {s["id"]: s["name"] for s in playbook.SCENARIOS}
    sc_names["general"] = "通用"

    rows = []
    for slug in slugs:
        name, exps = load_exps(slug)
        if not exps:
            continue
        bucket = {}
        for e in exps:
            bucket[classify(e)] = bucket.get(classify(e), 0) + 1
        rows.append({"slug": slug, "name": name, "n": len(exps), "bucket": bucket})

    rows.sort(key=lambda r: -r["n"])
    order = [s["id"] for s in playbook.SCENARIOS] + ["general"]

    print("=== 视图一：经验类型分布（跨场景的判断规则）===\n")
    trow = []
    for slug in slugs:
        name, exps = load_exps(slug)
        if not exps:
            continue
        b = {}
        for e in exps:
            t = classify_type(e)
            b[t] = b.get(t, 0) + 1
        trow.append((slug, name, len(exps), b))

    tnames = list(TYPES) + ["其他"]
    head2 = "%-16s %3s  " % ("博主", "总") + " ".join("%-6s" % t[:4] for t in tnames)
    print(head2); print("-" * len(head2))
    trow.sort(key=lambda r: -r[2])
    for slug, name, n, b in trow:
        cells = " ".join("%-6s" % (b.get(t, 0) or "·") for t in tnames)
        print("%-16s %3d  %s" % (slug, n, cells))
    print("\n各类型人数：")
    for t in tnames:
        who = [r[0] for r in trow if r[3].get(t)]
        print("  %-6s %2d 人  %s" % (t, len(who), "、".join(who[:7]) + ("…" if len(who) > 7 else "")))
    print("\n全部经验合计：%d 条 / %d 位" % (sum(r[2] for r in trow), len(trow)))

    print("\n\n=== 视图二：能落到具体场景的经验（严格判定）===\n")
    head = "%-16s %3s  " % ("博主", "总") + " ".join("%-5s" % sc_names[k][:4] for k in order)
    print(head)
    print("-" * len(head))
    for r in rows:
        cells = " ".join("%-5s" % (r["bucket"].get(k, 0) or "·") for k in order)
        print("%-16s %3d  %s" % (r["slug"], r["n"], cells))

    print("\n各场景覆盖人数：")
    for k in order:
        who = [r["slug"] for r in rows if r["bucket"].get(k)]
        print("  %-10s %2d 人  %s" % (sc_names[k][:8], len(who), "、".join(who[:6]) + ("…" if len(who) > 6 else "")))

    thin = [r["slug"] for r in rows if r["n"] < 3]
    if thin:
        print("\n⚠ 经验稀薄（<3 条）：", "、".join(thin))


if __name__ == "__main__":
    main()
