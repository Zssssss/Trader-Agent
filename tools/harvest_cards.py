# -*- coding: utf-8 -*-
"""把场景卡里的知识收进经验层。

场景卡本质上是「没被抽成通用经验的那部分经验」——它绑死在某个事件上
（USDC 跌到 0.87 该在 0.94 止损），抽不进"跨场景规则"，于是只活在卡里。
建议层原来只读 experiences.json，这些判断它根本看不见。

这个脚本扫一遍每个博主的 playbook_*.json，转成 experiences_scene.json。
落盘后建议层、覆盖矩阵、检索都能用上，且不需要重新生成卡片。

用法：
    python tools/harvest_cards.py            # 全部博主
    python tools/harvest_cards.py coolish    # 指定
"""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import experience  # noqa: E402
import persona    # noqa: E402

SITE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "site"))


def main():
    only = [a for a in sys.argv[1:] if not a.startswith("-")]
    slugs = only or persona.list_all(SITE)
    print("%-16s %5s %8s %8s %8s" % ("博主", "卡片", "场景经验", "新增", "经验合计"))
    print("-" * 52)
    tot_card = tot_scene = 0
    for slug in slugs:
        try:
            r = experience.harvest(SITE, slug, force=True)
        except Exception as e:
            print("%-16s  失败：%s" % (slug, str(e)[:40]))
            continue
        tot_card += r["cards"]
        tot_scene += r["after"]
        flag = "" if r["cards"] else "  (还没生成过卡)"
        print("%-16s %5d %8d %8d %8d%s"
              % (slug, r["cards"], r["after"], r["added"], r["total_experience"], flag))
    print("-" * 52)
    print("合计 %d 张卡 → %d 条场景经验" % (tot_card, tot_scene))


if __name__ == "__main__":
    main()
