# -*- coding: utf-8 -*-
"""
回归自检：一条命令跑完所有不依赖模型的自检项。

与 eval/harness.py 的区别：
  harness.py  是**评测**——回答"这版架构好不好"，指标会随改动变化，存基线对比
  regress.py 是**回归**——回答"这次改动有没有把功能弄坏"，只有过/不过

所以 regress.py 里每个项都是断言（有明确的期望值），不产出指标曲线。
改动架构后先跑 regress.py 确认没弄坏，再跑 harness.py 看指标变化。

用法：
  python eval/regress.py          # 全跑
  python eval/regress.py --verbose
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GATEWAY = os.path.dirname(HERE)
sys.path.insert(0, GATEWAY)

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    mark = "PASS" if cond else "FAIL"
    print("  [%s] %s%s" % (mark, name, ("  — " + detail) if detail else ""))
    return bool(cond)


# ------------------------------------------------------------------ 结构检查

def check_structure():
    print("\n[1] 模块结构")
    import ast
    mods = {}
    for f in sorted(os.listdir(GATEWAY)):
        if not f.endswith(".py"):
            continue
        m = f[:-3]
        tree = ast.parse(open(os.path.join(GATEWAY, f), encoding="utf-8").read())
        deps = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    if a.name in mods or a.name + ".py" in os.listdir(GATEWAY):
                        deps.add(a.name)
            elif isinstance(n, ast.ImportFrom) and n.module:
                if n.module + ".py" in os.listdir(GATEWAY):
                    deps.add(n.module)
        mods[m] = deps

    # 找循环依赖
    def find_cycle():
        for m in mods:
            stack = [(m, [m])]
            seen = set()
            while stack:
                n, path = stack.pop()
                for d in mods.get(n, ()):
                    if d in path:
                        return path[path.index(d):] + [d]
                    if d not in seen:
                        seen.add(d)
                        stack.append((d, path + [d]))
        return None

    cyc = find_cycle()
    check("无循环依赖", cyc is None, str(cyc) if cyc else "17 个模块，依赖图是 DAG")

    # 所有模块可导入
    ok = True
    err = ""
    for m in ["scenarios", "config", "llm", "cite", "persona", "retrieval",
              "tools", "session", "triage", "experience", "playbook",
              "offline", "kol_agent", "aggregate", "advisor_loop"]:
        try:
            __import__(m)
        except Exception as e:
            ok = False
            err = "%s: %s" % (m, e)
            break
    check("全部模块可导入", ok, err)

    # experience 不应再依赖 playbook
    ex_deps = mods.get("experience", set())
    check("experience 不依赖 playbook", "playbook" not in ex_deps,
          "依赖: %s" % sorted(ex_deps))


# ------------------------------------------------------------------ 数据检查

def check_data():
    print("\n[2] 数据完整性")
    import config as cfg
    import persona
    site = cfg.DEFAULT_SITE
    slugs = persona.list_all(site)
    check("博主数量 >= 17", len(slugs) >= 17, "%d 位" % len(slugs))

    # 经验条目都带 cite key
    total = 0
    missing = []
    for s in slugs:
        p = os.path.join(site, s, "data", "experiences.json")
        if not os.path.isfile(p):
            missing.append(s + "(无文件)")
            continue
        try:
            d = json.load(open(p, encoding="utf-8"))
        except Exception as e:
            missing.append("%s(解析失败)" % s)
            continue
        for e in d.get("experiences") or []:
            total += 1
            if not e.get("cite_keys"):
                missing.append("%s(条目缺cite)" % s)
    check("经验条目总数 > 100", total > 100, "%d 条" % total)
    check("经验条目均带 cite key", not missing, ",".join(missing[:3]))

    # 场景卡
    import scenarios as SC
    cards = 0
    empty_cards = []
    unverified = []
    no_evidence = []
    for s in slugs:
        g = os.path.join(site, s, "data")
        if not os.path.isdir(g):
            continue
        for f in os.listdir(g):
            if not f.startswith("playbook_"):
                continue
            cards += 1
            try:
                d = json.load(open(os.path.join(g, f), encoding="utf-8"))
            except Exception as e:
                empty_cards.append("%s/%s(解析失败)" % (s, f))
                continue
            if d.get("empty"):
                empty_cards.append("%s/%s" % (s, f))
                continue
            if not (d.get("evidence") or []):
                no_evidence.append("%s/%s" % (s, f))
            if not ((d.get("invalidation") or {}).get("verified")):
                unverified.append("%s/%s" % (s, f))
    check("场景卡数量 > 8", cards > 8, "%d 张（%d 位博主 × %d 类场景 = %d 格）"
          % (cards, len(slugs), len(SC.SCENARIOS), len(slugs) * len(SC.SCENARIOS)))
    check("无空场景卡", not empty_cards, ",".join(empty_cards[:3]))
    check("场景卡均带证据", not no_evidence, ",".join(no_evidence[:3]))
    # 失效条件未验证是正常的（博主真没讲过），不能断言 100%，
    # 但过半没验证说明审计或生成有问题
    check("场景卡失效条件验证率 >= 60%",
          cards and (cards - len(unverified)) / cards >= 0.6,
          "%d/%d 已验证%s" % (cards - len(unverified), cards,
                             ("  未验证: " + ",".join(unverified[:3])) if unverified else ""))


# ------------------------------------------------------------------ 引用检查

def check_cites():
    print("\n[3] 引用完整性")
    import config as cfg
    import cite as cite_mod
    site = cfg.DEFAULT_SITE
    idx = cite_mod.build_index(site)
    check("cite 索引非空", bool(idx), "%d 条锚点" % len(idx))

    # 串库检查：每条经验的 cite key 前缀必须是自己
    bad = []
    for slug in os.listdir(site):
        p = os.path.join(site, slug, "data", "experiences.json")
        if not os.path.isfile(p):
            continue
        try:
            d = json.load(open(p, encoding="utf-8"))
        except Exception:
            continue
        for e in d.get("experiences") or []:
            for k in e.get("cite_keys") or []:
                if not k.startswith(slug + "::"):
                    bad.append("%s -> %s" % (slug, k))
    check("无串库引用", not bad, ",".join(bad[:3]))


# ------------------------------------------------------------------ 评测指标

def check_eval():
    print("\n[4] 评测指标下限")
    sys.path.insert(0, HERE)
    import harness
    per = harness.eval_exp_match(harness.load_cases())
    h1 = harness.agg_hit(per, 1)
    h3 = harness.agg_hit(per, 3)
    mrr = harness.agg_mrr(per)
    check("经验匹配 hit@1 >= 0.90", h1 >= 0.90, "%.4f" % h1)
    check("经验匹配 hit@3 >= 0.95", h3 >= 0.95, "%.4f" % h3)
    check("经验匹配 MRR >= 0.85", mrr >= 0.85, "%.4f" % mrr)

    neg_fp, neg_ids = harness.eval_negative(per)
    check("负样本误报率 <= 0.10", neg_fp is not None and neg_fp <= 0.10,
          "%.4f %s" % (neg_fp or 0, neg_ids))

    ss = harness.eval_scenario_set()
    check("场景调优集正样本 >= 0.90", (ss["pos_acc"] or 0) >= 0.90, "%.4f" % (ss["pos_acc"] or 0))
    check("场景调优集负样本 >= 0.90", (ss["neg_acc"] or 0) >= 0.90, "%.4f" % (ss["neg_acc"] or 0))

    ho = harness.eval_holdout()
    check("场景留出集正样本 >= 0.85", (ho["pos_acc"] or 0) >= 0.85, "%.4f" % (ho["pos_acc"] or 0))
    check("场景留出集负样本 >= 0.90", (ho["neg_acc"] or 0) >= 0.90, "%.4f" % (ho["neg_acc"] or 0))


# ------------------------------------------------------------------ 复杂度

def check_complexity():
    print("\n[5] 复杂度计分")
    import advisor_loop
    cases = [
        ("BTC 68000 成本 66000 仓位 25% 无杠杆", "", 1),
        ("我怀疑 WLFI 要被 ADL 清算", "有 3x 杠杆", 3),
        ("CPI 明天公布", "带 5x 杠杆持仓", 2),
    ]
    for sit, info, exp in cases:
        cx = advisor_loop.complexity(sit, info)
        check("轮次预算 %s → %d 轮" % (sit[:14], exp), cx["max_rounds"] == exp,
              "实际 %d 轮（%s，%s）" % (cx["max_rounds"], cx["level"], cx["score"]))


def check_rematch():
    """事实重匹配不能抢走主位。

    这条是从 L3 推演层评测里挖出来的真 bug：把「局面 + 事实摘要」拼成
    一段文本去检索，事实词（价格下跌/持仓量下降）会把跟局面无关的经验
    带上来。实测"暴跌后清杠杆"这一局面，
    "连续盈利后扩大消费"这条完全无关的经验被顶到第 1 位。

    这里断言的是**分开计分后**的行为：事实只能给已经相关的条目加分，
    不能把无关条目换进来。
    """
    print("\n[6] 事实重匹配不污染主位")
    import experience
    import config as cfg
    sit = "暴跌之后开始清杠杆了，我正准备加杠杆抢反弹，要不要动"
    facts = "价格下跌 少量强平 持仓量平稳 资金费率为负"

    base = experience.match(cfg.DEFAULT_SITE, "wallstreet0name", sit, k=8)
    top_base = base[0].get("trigger", "") if base else ""
    check("局面匹配首位正确",
          "暴跌" in top_base and "清杠杆" in top_base,
          top_base[:44])

    with_facts = experience.match(cfg.DEFAULT_SITE, "wallstreet0name", sit, k=8, facts=facts)
    top_facts = with_facts[0].get("trigger", "") if with_facts else ""
    check("加事实后首位不变", top_facts == top_base,
          "原首位=%s / 现首位=%s" % (top_base[:26], top_facts[:26]))


def check_invalidation_audit():
    """失效条件审计要能处理无锚点索引。

    thankucrypto 的索引不含锚点字段（用 P-01 这类条目标识）。
    原来这里一律判"引用的锚点不属于该博主"，
    结果把该博主的卡全打成未验证——误判，不是模型出错。
    """
    print("\n[7] 失效条件审计")
    import playbook
    import config as cfg
    # 有锚点索引 + 真实锚点 → 通过
    r1 = playbook.verify_invalidation(
        {"text": "跌破 0.94 就离场", "evidence": "#t-04"}, "web3feng", cfg.DEFAULT_SITE)
    check("有锚点索引 · 真实锚点 → 通过", r1.get("verified") is True, str(r1.get("reason") or ""))

    # 有锚点索引 + 不存在的锚点 → 拦住
    r2 = playbook.verify_invalidation(
        {"text": "跌破 0.94 就离场", "evidence": "#t-99"}, "web3feng", cfg.DEFAULT_SITE)
    check("有锚点索引 · 假锚点 → 拦住", r2.get("verified") is False,
          r2.get("reason", "")[:40])

    # 无锚点索引 + 真实日期 → 通过（但注明锚点无法核验）
    r3 = playbook.verify_invalidation(
        {"text": "加息落地后不跌反涨则失效", "evidence": "（2025-10-30）"},
        "thankucrypto", cfg.DEFAULT_SITE)
    check("无锚点索引 · 真实日期 → 通过", r3.get("verified") is True,
          str(r3.get("note") or r3.get("reason") or "")[:44])

    # 无锚点索引 + 不存在的日期 → 拦住
    r4 = playbook.verify_invalidation(
        {"text": "加息落地后不跌反涨则失效", "evidence": "（1999-01-01）"},
        "thankucrypto", cfg.DEFAULT_SITE)
    check("无锚点索引 · 假日期 → 拦住", r4.get("verified") is False,
          r4.get("reason", "")[:40])


def main():
    print("=" * 66)
    print("Trader-Archives 回归自检")
    print("=" * 66)
    check_structure()
    check_data()
    check_cites()
    check_eval()
    check_complexity()
    check_rematch()
    check_invalidation_audit()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print("\n" + "=" * 66)
    print("结果：%d/%d 通过" % (passed, total))
    if passed < total:
        print("失败项：")
        for n, ok, d in RESULTS:
            if not ok:
                print("  · %s  %s" % (n, d))
    print("=" * 66)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
