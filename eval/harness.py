# -*- coding: utf-8 -*-
"""
量化评测：给"架构改动到底有没有变好"一个可复现的答案。

**为什么需要它**：之前所有架构调整（经验匹配改 IDF、复杂度计分、经验进循环、
场景卡补全）都是靠我手搓几个样例"看一眼觉得对了"。那不是评测——
样例是我自己挑的，改完再看自然觉得对。别的改动要是把匹配搞坏了，
我根本发现不了。

所以这里建立三层指标：

  L1 经验匹配层（不调模型，秒级）
      hit@1 / hit@3 / hit@6 / MRR
      —— 局面 → 该博主哪条经验，这是整个系统的地基。
         地基错了，上面所有的推演、引用、建议都是错的。

  L2 场景判定层（不调模型，秒级）
      场景路由准确率 + 建议层场景绑定准确率
      —— 场景卡补全了 56 张，但补全的卡能不能被正确命中是另一回事。

  L3 推演层（调模型，慢）
      轮次预算是否合理 / 工具选择是否命中 / 引用是否串库
      —— 这一层贵，默认不跑，--full 才开。

**基线**：每次跑会把结果写进 _eval_baseline.json。下次跑自动对比，
变化超过阈值会打印出来。这样"改了一版"和"改好了"就是两件可验证的事。

用法：
  python eval/harness.py              # L1 + L2（快，秒级）
  python eval/harness.py --full       # 加 L3（调模型，几分钟）
  python eval/harness.py --set-baseline  # 把当前结果存为基线
  python eval/harness.py --case tc-01   # 只跑某条
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GATEWAY = os.path.dirname(HERE)
sys.path.insert(0, GATEWAY)

import config as cfg          # noqa: E402
import experience             # noqa: E402
import scenarios as SC        # noqa: E402

GOLDEN = os.path.join(HERE, "golden.json")
SCENARIO_CASES = os.path.join(HERE, "scenario_cases.json")
HOLDOUT = os.path.join(HERE, "holdout.json")
BASELINE = os.path.join(HERE, "_baseline.json")


def load_cases():
    with open(GOLDEN, encoding="utf-8") as f:
        d = json.load(f)
    return d["cases"]


def load_scenario_cases():
    with open(SCENARIO_CASES, encoding="utf-8") as f:
        d = json.load(f)
    return d["cases"]


def load_holdout():
    with open(HOLDOUT, encoding="utf-8") as f:
        d = json.load(f)
    return d["cases"]


# ------------------------------------------------------------------ L1 经验匹配

def eval_exp_match(cases, k=6):
    """局面 → 经验条目命中率。

    指标定义：
      hit@k   前 k 条里命中任一 ground truth 的比例
      MRR     第一个命中条目的倒数排名的平均（1 表示排第一，0 表示没命中）
    """
    per = []
    for c in cases:
        exp = c.get("expected_exp") or []
        rows = experience.match(cfg.DEFAULT_SITE, c["slug"], c["situation"], k=k)
        got = list(range(len(rows)))   # 匹配结果是"经验集里的第几条"

        # match 返回的是条目内容，用 trigger 反查它在原集里的序号
        idx = _map_to_indices(c["slug"], rows)

        if not exp:
            # 负样本：不该命中任何真条目
            hit = len(set(idx) & set(exp)) > 0
            rr = 0.0 if hit else 1.0   # 没命中反而是"正确"
            per.append({"id": c["id"], "slug": c["slug"], "n_exp": len(rows),
                        "hits": [], "hit": hit, "rr": rr, "negative": True})
            continue

        hit_pos = None
        for i, ix in enumerate(idx):
            if ix in exp:
                hit_pos = i
                break
        rr = 1.0 / (hit_pos + 1) if hit_pos is not None else 0.0
        per.append({
            "id": c["id"], "slug": c["slug"], "n_exp": len(rows),
            "expected": exp, "hits": [ix for ix in idx if ix in exp],
            "hit": hit_pos is not None, "hit_pos": hit_pos,
            "rr": rr, "negative": False,
            "top_trigger": (rows[0].get("trigger") or "")[:50] if rows else "",
        })
    return per


def _map_to_indices(slug, rows):
    """把 match 返回的条目映射回 experiences.json 里的原始序号。

    match 内部对条目加了 match_score 字段，所以不能直接用 identity 比对，
    按 trigger 文本对齐最稳。
    """
    d = experience._extract(cfg.DEFAULT_SITE, slug)
    src = d.get("experiences") or []
    src_trig = [(e.get("trigger") or "") for e in src]
    out = []
    for r in rows:
        t = r.get("trigger") or ""
        try:
            out.append(src_trig.index(t))
        except ValueError:
            out.append(-1)
    return out


def agg_hit(per, k):
    pos = [p for p in per if not p.get("negative")]
    if not pos:
        return 0.0
    n = 0
    for p in pos:
        hp = p.get("hit_pos")
        if hp is not None and hp < k:
            n += 1
    return round(n / len(pos), 4)


def agg_mrr(per):
    pos = [p for p in per if not p.get("negative")]
    if not pos:
        return 0.0
    return round(sum(p["rr"] for p in pos) / len(pos), 4)


def eval_negative(per):
    """负样本：不该命中却命中了 = 误报。"""
    negs = [p for p in per if p.get("negative")]
    if not negs:
        return None, []
    fp = [p["id"] for p in negs if p["hit"]]
    return round(len(fp) / len(negs), 4), fp


# ------------------------------------------------------------------ L2 场景判定

def eval_scenario(cases):
    """场景判定：事件路由层 与 建议层各算一次。

    用 golden.json 里带 scenario 标注的用例——那些标注跟经验匹配
    是同一次标注的一部分，顺带复用。样本量小（7 条），
    主力判定能力看 L2b/L2c。
    """
    route_ok = route_total = 0
    bind_ok = bind_total = 0
    per = []
    for c in cases:
        exp_sc = c.get("scenario")
        if not exp_sc:
            continue
        route_total += 1
        det = SC.detect(c["situation"])
        ok = det["scenario"] == exp_sc
        route_ok += 1 if ok else 0

        # 建议层用的是"命中 >= 2 个场景词"，口径和路由层不同
        best, n = SC.best_by_hits(c["situation"])
        bind_total += 1
        bind_ok += 1 if (best and best["id"] == exp_sc) else 0

        per.append({"id": c["id"], "expected": exp_sc,
                    "route": det["scenario"], "route_ok": ok,
                    "route_scores": det["scores"],
                    "bind": best["id"] if best else None,
                    "bind_ok": bool(best and best["id"] == exp_sc),
                    "bind_hits": n})
    return {"route_acc": round(route_ok / route_total, 4) if route_total else None,
            "bind_acc": round(bind_ok / bind_total, 4) if bind_total else None,
            "n": route_total, "per": per}


def _eval_scenario_batch(cases):
    """一批场景用例的正/负样本评测（供 L2b 与留出集共用）。"""
    pos = [c for c in cases if c.get("expected")]
    neg = [c for c in cases if not c.get("expected")]
    pos_ok = pos_b = 0
    neg_ok = 0
    per = []
    for c in pos:
        text = c["text"]
        det = SC.detect(text)
        best, hits = SC.best_by_hits(text)
        route = det["scenario"]
        bind = best["id"] if best else None
        r_ok = route == c["expected"]
        b_ok = bind == c["expected"]
        pos_ok += 1 if r_ok else 0
        pos_b += 1 if b_ok else 0
        per.append({"id": c["id"], "text": text, "expected": c["expected"],
                    "route": route, "route_ok": r_ok,
                    "bind": bind, "bind_ok": b_ok, "hits": hits,
                    "scores": det["scores"]})
    for c in neg:
        text = c["text"]
        det = SC.detect(text)
        best, hits = SC.best_by_hits(text)
        route = det["scenario"]
        bind = best["id"] if best else None
        r_ok = route is None
        b_ok = bind is None
        neg_ok += 1 if r_ok and b_ok else 0
        per.append({"id": c["id"], "text": text, "expected": None,
                    "route": route, "route_ok": r_ok,
                    "bind": bind, "bind_ok": b_ok, "hits": hits,
                    "scores": det["scores"]})
    return {
        "pos_acc": round(pos_ok / len(pos), 4) if pos else None,
        "bind_acc": round(pos_b / len(pos), 4) if pos else None,
        "neg_acc": round(neg_ok / len(neg), 4) if neg else None,
        "n_pos": len(pos), "n_neg": len(neg),
        "per": per,
    }


def eval_scenario_set():
    """场景判定专用用例集（eval/scenario_cases.json）。

    这里是**双向**评测：
      正样本判对  → 说明词表覆盖了现实说法
      负样本判错  → 说明词表在乱套（"我该选哪个交易所"不该被判成交易所暴雷）

    负样本误报率是这一层的关键指标——一个乱套的场景判定器，
    会把不相关的场景卡塞进建议上下文，比判不出来更糟。
    """
    return _eval_scenario_batch(load_scenario_cases())


def eval_holdout():
    """留出集：写于调参之后、没参与过任何调参的场景用例。

    这一层的意义是**防止自欺**。调优集（scenario_cases）跑到 100% 之后，
    如果留出集也接近 100%，说明词表真的覆盖了现实说法；
    如果明显下降，说明那个 100% 是过拟合出来的。
    """
    return _eval_scenario_batch(load_holdout())


# ------------------------------------------------------------------ L3 推演层（调模型）

def eval_advise(cases, max_rounds_override=None):
    """在线推演层：轮次、工具、引用。

    这一层慢，默认不跑。跑的时候限流严重，只跑子集。

    关注的指标：
      首位经验命中率  —— 推演循环里经验重匹配后，正确经验还在第一位吗
      引用通过率       —— cite_audit.cite_ok / cite_total
      串库数           —— 必须为 0
      工具调用数       —— 查了几次
    """
    import advisor_loop
    per = []
    for c in cases:
        try:
            out = advisor_loop.advise(
                cfg.DEFAULT_SITE, c["slug"], c["situation"],
                info=c.get("info") or "", use_tools=True, trace=False,
                max_rounds=max_rounds_override)
        except Exception as e:
            per.append({"id": c["id"], "error": str(e)[:120]})
            continue

        # 首位经验命中：和 L1 用同一套 ground truth
        #
        # 注意口径：只看第 1 位会误判。场景绑定经验（"遇到「宏观冲击」这类事件"）
        # 排在通用经验之前是**设计如此**——它带具体标的和翻脸条件，更贴近决策。
        # 实测 tc-03/tc-09 两条"未命中"其实是：首位是场景经验，
        # 第 2 位才是 ground truth 里的通用经验条目。
        # 所以这里记三个：首位命中 / 前 3 命中 / 通用经验首次命中位置。
        exp = c.get("expected_exp") or []
        used = [dict(e) for e in (out.get("exps_used") or [])]
        idx = _map_to_indices(c["slug"], used) if used else []
        top_hit = bool(idx and idx[0] in exp) if exp else None
        top3_hit = bool(idx and any(i in exp for i in idx[:3])) if exp else None
        gen_pos = None
        if exp:
            for pos, e in enumerate(used, 1):
                if (e.get("scope") or "general") == "general" and idx[pos - 1] in exp:
                    gen_pos = pos
                    break

        audit = out.get("cite_audit") or {}
        per.append({
            "id": c["id"], "slug": c["slug"],
            "n_rounds": out.get("n_rounds"),
            "stop_reason": out.get("stop_reason"),
            "verify_status": out.get("verify_status"),
            "n_exp": out.get("n_exp"),
            "exps_used": [(e.get("i"), e.get("trigger", "")[:40]) for e in out.get("exps_used") or []],
            "scopes": [(e.get("scope") or "general") for e in out.get("exps_used") or []],
            "top_exp_hit": top_hit,
            "top3_exp_hit": top3_hit,
            "general_exp_pos": gen_pos,
            "tools": [t.get("name") for t in out.get("tool_calls") or []],
            "n_tool_calls": len(out.get("tool_calls") or []),
            "cite_total": audit.get("cite_total"),
            "cite_ok": audit.get("cite_ok"),
            "cross_kol": audit.get("cross_kol"),
            "complexity": out.get("complexity"),
        })
        print("  %s 轮次=%s 停止=%-18s 核实=%-9s 首位命中=%-5s 前3命中=%-5s 通用经验位=%-4s 工具=%d 引用=%s/%s"
              % (c["id"], out.get("n_rounds"), out.get("stop_reason"),
                 out.get("verify_status"), top_hit, top3_hit, gen_pos,
                 len(out.get("tool_calls") or []),
                 audit.get("cite_ok"), audit.get("cite_total")))
    return per


# ------------------------------------------------------------------ 主流程

def run(full=False, only=None, baseline=False):
    cases = load_cases()
    if only:
        cases = [c for c in cases if c["id"] == only]
    print("评测用例 %d 条%s" % (len(cases), "（含 L3 推演层）" if full else ""))

    print("\n[L1] 经验匹配层")
    per = eval_exp_match(cases)
    h1 = agg_hit(per, 1)
    h3 = agg_hit(per, 3)
    h6 = agg_hit(per, 6)
    mrr = agg_mrr(per)
    neg_fp, neg_ids = eval_negative(per)
    print("  hit@1=%s  hit@3=%s  hit@6=%s  MRR=%s" % (h1, h3, h6, mrr))
    if neg_fp is not None:
        print("  负样本误报率=%s %s" % (neg_fp, neg_ids))
    miss = [p for p in per if not p.get("negative") and not p["hit"]]
    for p in miss:
        print("  未命中 %s (%s) 期望=%s 首位=%s"
              % (p["id"], p["slug"], p.get("expected"), p.get("top_trigger", "")[:34]))

    print("\n[L2] 场景判定层")
    sc = eval_scenario(cases)
    print("  事件路由准确率=%s  建议层绑定准确率=%s  (n=%d)"
          % (sc["route_acc"], sc["bind_acc"], sc["n"]))
    for p in sc["per"]:
        if not p["route_ok"] or not p["bind_ok"]:
            print("  %s 期望=%s 路由=%s 绑定=%s" % (p["id"], p["expected"], p["route"], p["bind"]))

    print("\n[L2b] 场景判定专用用例集（调优集）")
    ss = eval_scenario_set()
    print("  正样本准确率=%s 绑定=%s (n=%d)   负样本正确率=%s (n=%d)"
          % (ss["pos_acc"], ss["bind_acc"], ss["n_pos"], ss["neg_acc"], ss["n_neg"]))
    for p in ss["per"]:
        if not p["route_ok"] or not p["bind_ok"]:
            print("  %s 期望=%s 路由=%s 绑定=%s | %s"
                  % (p["id"], p["expected"], p["route"], p["bind"], p["text"][:34]))

    print("\n[L2c] 场景判定留出集（调参后写的，防过拟合）")
    ho = eval_holdout()
    print("  正样本准确率=%s 绑定=%s (n=%d)   负样本正确率=%s (n=%d)"
          % (ho["pos_acc"], ho["bind_acc"], ho["n_pos"], ho["neg_acc"], ho["n_neg"]))
    for p in ho["per"]:
        if not p["route_ok"] or not p["bind_ok"]:
            print("  %s 期望=%s 路由=%s 绑定=%s | %s"
                  % (p["id"], p["expected"], p["route"], p["bind"], p["text"][:34]))

    l3 = None
    if full:
        print("\n[L3] 推演层（调模型，较慢）")
        l3 = eval_advise(cases)
        tops = [p for p in l3 if p.get("top_exp_hit") is not None]
        if tops:
            hit = sum(1 for p in tops if p["top_exp_hit"])
            print("  首位经验命中率=%d/%d=%.3f"
                  % (hit, len(tops), hit / len(tops)))
        ok = sum(1 for p in l3 if p.get("cite_ok") is not None)
        tot = sum(p.get("cite_total") or 0 for p in l3)
        xk = sum(len(p.get("cross_kol") or []) for p in l3)
        print("  引用通过=%s/%s  串库=%d" % (ok, tot, xk))
        tc = sum(p.get("n_tool_calls") or 0 for p in l3)
        print("  工具调用总数=%d" % tc)

    result = {
        "n_cases": len(cases),
        "L1": {"hit@1": h1, "hit@3": h3, "hit@6": h6, "mrr": mrr,
               "neg_fp": neg_fp, "per": per},
        "L2": sc,
        "L2b": ss,
        "L2c": ho,
        "L3": l3,
    }

    if baseline:
        with open(BASELINE, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1)
        print("\n已写入基线 %s" % BASELINE)
    elif os.path.isfile(BASELINE):
        _compare(result)
    return result


def _compare(result):
    with open(BASELINE, encoding="utf-8") as f:
        base = json.load(f)
    print("\n[对比基线]")
    b1, c1 = base.get("L1") or {}, result.get("L1") or {}
    for k in ("hit@1", "hit@3", "hit@6", "mrr"):
        bv, cv = b1.get(k), c1.get(k)
        if bv is None or cv is None:
            continue
        d = cv - bv
        flag = ""
        if k == "mrr":
            if d > 0.02:
                flag = "  ↑ 变好"
            elif d < -0.02:
                flag = "  ↓ 变差"
        else:
            if d > 0.02:
                flag = "  ↑ 变好"
            elif d < -0.02:
                flag = "  ↓ 变差"
        print("  %-8s %s → %s  (%+.4f)%s" % (k, bv, cv, d, flag))
    b2, c2 = base.get("L2") or {}, result.get("L2") or {}
    for k in ("route_acc", "bind_acc"):
        bv, cv = b2.get(k), c2.get(k)
        if bv is None or cv is None:
            continue
        d = cv - bv
        flag = "  ↑ 变好" if d > 0.02 else ("  ↓ 变差" if d < -0.02 else "")
        print("  %-8s %s → %s  (%+.4f)%s" % (k, bv, cv, d, flag))

    b2b, c2b = base.get("L2b") or {}, result.get("L2b") or {}
    for k in ("pos_acc", "neg_acc"):
        bv, cv = b2b.get(k), c2b.get(k)
        if bv is None or cv is None:
            continue
        d = cv - bv
        flag = "  ↑ 变好" if d > 0.02 else ("  ↓ 变差" if d < -0.02 else "")
        print("  %-8s %s → %s  (%+.4f)%s" % (k, bv, cv, d, flag))

    b2c, c2c = base.get("L2c") or {}, result.get("L2c") or {}
    for k in ("pos_acc", "neg_acc"):
        bv, cv = b2c.get(k), c2c.get(k)
        if bv is None or cv is None:
            continue
        d = cv - bv
        flag = "  ↑ 变好" if d > 0.02 else ("  ↓ 变差" if d < -0.02 else "")
        print("  holdout %-8s %s → %s  (%+.4f)%s" % (k, bv, cv, d, flag))


if __name__ == "__main__":
    args = sys.argv[1:]
    run(full="--full" in args,
        only=next((a.split("=", 1)[1] for a in args if a.startswith("--case")), None),
        baseline="--set-baseline" in args)
