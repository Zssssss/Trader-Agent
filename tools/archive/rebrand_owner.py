# -*- coding: utf-8 -*-
"""
把站主从「梭哈.AI / @SUOHA_AI」换成「Hahaha / @Hahaha1448081」。

只改品牌词形，绝不动正文里的「梭哈」（交易黑话，如"梭哈式买入""抓紧梭哈做多"）。

用法：
    python rebrand_owner.py            # 实际执行
    python rebrand_owner.py --dry-run  # 只看会改多少
"""
import glob
import os
import re
import sys

SITE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "site"))
AVATAR_SRC = os.path.join(os.path.dirname(__file__), "avatar.jpg")
AVATAR_NAME = "hahaha_avatar.jpg"

# 顺序有讲究：先处理带 @ 和 URL 的，最后才是显示名
RULES = [
    (r"x\.com/SUOHA_AI", "x.com/Hahaha1448081"),
    (r"@SUOHA_AI", "@Hahaha1448081"),
    (r"梭哈\.AI", "Hahaha"),
    (r"suoha_avatar\.jpg", AVATAR_NAME),
]

TEXT_EXT = (".html", ".htm", ".md", ".json", ".txt")


def main():
    dry = "--dry-run" in sys.argv
    total = {}
    touched = 0

    # 1. 头像另存一份新名字
    if os.path.isfile(AVATAR_SRC):
        targets = [os.path.join(SITE, "images")]
        targets += [d for d in glob.glob(os.path.join(SITE, "*", "images")) if os.path.isdir(d)]
        for d in targets:
            dst = os.path.join(d, AVATAR_NAME)
            if dry:
                print("avatar ->", dst)
            else:
                with open(AVATAR_SRC, "rb") as s, open(dst, "wb") as t:
                    t.write(s.read())
        print("头像写入 %d 个目录：%s" % (len(targets), AVATAR_NAME))
    else:
        print("!! 没找到 tools/avatar.jpg，跳过头像")

    # 2. 文本替换
    for root, _, files in os.walk(SITE):
        for fn in files:
            if not fn.lower().endswith(TEXT_EXT):
                continue
            p = os.path.join(root, fn)
            try:
                with open(p, encoding="utf-8") as f:
                    h = f.read()
            except (UnicodeDecodeError, OSError):
                continue
            new = h
            for pat, rep in RULES:
                new, n = re.subn(pat, rep, new)
                if n:
                    total[rep] = total.get(rep, 0) + n
            if new != h:
                touched += 1
                if not dry:
                    with open(p, "w", encoding="utf-8", newline="") as f:
                        f.write(new)

    print("\n改动文件：%d 个" % touched)
    for k, v in sorted(total.items(), key=lambda x: -x[1]):
        print("  -> %-22s %4d 处" % (k, v))
    if dry:
        print("\n(dry-run，未写入)")


if __name__ == "__main__":
    main()
