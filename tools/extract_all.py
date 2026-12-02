# -*- coding: utf-8 -*-
"""并行抽取全部博主的经验条目。"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
import experience  # noqa: E402
import persona    # noqa: E402

SITE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "site"))
FORCE = "--force" in sys.argv
ONLY = [a for a in sys.argv[1:] if not a.startswith("-")]


def one(slug):
    """抽不到就重试几次——网关限流会让一批返回空，重试通常能补上。"""
    t0 = time.time()
    last = None
    for attempt in range(3):
        try:
            d = experience.get(SITE, slug, force=True if attempt else FORCE)
            n = len(d.get("experiences") or [])
            if n:
                return (slug, n, d.get("n_sources"), time.time() - t0, None)
            last = "0 条（限流或解析失败）"
        except Exception as e:
            last = str(e)[:120]
        time.sleep(6 * (attempt + 1))
    return (slug, 0, 0, time.time() - t0, last)


def main():
    slugs = ONLY or persona.list_all(SITE)
    print("抽取 %d 位博主（并行 4）…\n" % len(slugs))
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=2) as ex:   # 并发高会被网关限降
        for slug, n, src, dt, err in ex.map(one, slugs):
            if err:
                print("  ✗ %-16s %5.1fs  %s" % (slug, dt, err))
            else:
                print("  ✓ %-16s %2d 条经验 / %2d 条素材  %5.1fs" % (slug, n, src, dt))
    print("\n总耗时 %.1fs" % (time.time() - t0))


if __name__ == "__main__":
    main()
