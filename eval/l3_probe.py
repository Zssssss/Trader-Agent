# -*- coding: utf-8 -*-
"""L3 推演层评测（子集）。跑得慢，放后台用。

用法：
  python eval/l3_probe.py              # 跑 L3 子集
  python eval/l3_probe.py --ids tc-01,tc-19
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import harness  # noqa: E402

# L3 子集：挑覆盖面广的——不同博主、不同场景、不同复杂度
DEFAULT_IDS = [
    "tc-01", "tc-02", "tc-03", "tc-05", "tc-09", "tc-12", "tc-14", "tc-16",
    "tc-19", "tc-20", "tc-22", "tc-25", "tc-31", "tc-35", "tc-41", "tc-46",
]


def main():
    ids = DEFAULT_IDS
    for a in sys.argv[1:]:
        if a.startswith("--ids="):
            ids = a.split("=", 1)[1].split(",")
    cases = [c for c in harness.load_cases() if c["id"] in ids]
    print("L3 推演层评测：%d 条用例\n" % len(cases), flush=True)

    per = harness.eval_advise(cases)

    tops = [p for p in per if p.get("top_exp_hit") is not None]
    hit = sum(1 for p in tops if p["top_exp_hit"])
    hit3 = sum(1 for p in tops if p.get("top3_exp_hit"))
    gens = [p for p in per if p.get("general_exp_pos") is not None]
    gen_in3 = sum(1 for p in gens if p["general_exp_pos"] <= 3)
    ok = sum(1 for p in per if p.get("cite_ok") is not None)
    tot = sum(p.get("cite_total") or 0 for p in per)
    xk = sum(len(p.get("cross_kol") or []) for p in per)

    print()
    print("首位经验命中     : %d/%d = %.3f" % (hit, len(tops), hit / len(tops) if tops else 0))
    print("前3位命中       : %d/%d = %.3f" % (hit3, len(tops), hit3 / len(tops) if tops else 0))
    print("通用经验进前3   : %d/%d = %.3f" % (gen_in3, len(gens), gen_in3 / len(gens) if gens else 0))
    print("引用通过       : %s/%s" % (ok, tot))
    print("串库           : %d" % xk)
    print("平均轮次       : %.2f" % (sum(p.get("n_rounds") or 0 for p in per) / len(per)))
    print("平均工具调用   : %.2f" % (sum(p.get("n_tool_calls") or 0 for p in per) / len(per)))

    print("\n前3位未命中明细：")
    for p in per:
        if p.get("top3_exp_hit") is False:
            top = (p.get("exps_used") or [(0, "")])[0]
            print("  %s (%s) 首位=%s" % (p["id"], p["slug"],
                                        top[1] if len(top) > 1 else top))

    out = os.path.join(HERE, "_l3_result.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(per, f, ensure_ascii=False, indent=1)
    print("\n写入 %s" % out)


if __name__ == "__main__":
    main()
