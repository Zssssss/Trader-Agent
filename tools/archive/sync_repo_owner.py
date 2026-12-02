# -*- coding: utf-8 -*-
"""
把仓库所有 GitHub 链接从 suoha888 迁到 Zssssss。

覆盖三类地址：
  github.com/suoha888/...              -> github.com/Zssssss/...
  raw.githubusercontent.com/suoha888/  -> raw.githubusercontent.com/Zssssss/
  suoha888.github.io/...               -> zssssss.github.io/...   (Pages 域名不区分大小写，统一小写)

用法：
    python sync_repo_owner.py --dry-run
    python sync_repo_owner.py
    python sync_repo_owner.py --revert     # 改回原账号
"""
import glob
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITE = os.path.join(ROOT, "site")
EXT = (".html", ".htm", ".md", ".json", ".jsonl", ".txt", ".csv")

FWD = [
    (r"github\.com/suoha888", "github.com/Zssssss"),
    (r"githubusercontent\.com/suoha888", "githubusercontent.com/Zssssss"),
    (r"suoha888\.github\.io", "zssssss.github.io"),
]
BACK = [
    (r"github\.com/Zssssss", "github.com/suoha888"),
    (r"githubusercontent\.com/Zssssss", "githubusercontent.com/suoha888"),
    (r"zssssss\.github\.io", "suoha888.github.io"),
]


def main():
    dry = "--dry-run" in sys.argv
    rules = BACK if "--revert" in sys.argv else FWD

    targets = []
    for root, _, files in os.walk(SITE):
        if os.sep + ".git" in root:
            continue
        for fn in files:
            if fn.lower().endswith(EXT):
                targets.append(os.path.join(root, fn))
    targets += glob.glob(os.path.join(ROOT, "local_gateway", "*.md"))

    total, touched = {}, 0
    for p in targets:
        try:
            with open(p, encoding="utf-8") as f:
                h = f.read()
        except (UnicodeDecodeError, OSError):
            continue
        new = h
        for pat, rep in rules:
            new, n = re.subn(pat, rep, new)
            if n:
                total[rep] = total.get(rep, 0) + n
        if new != h:
            touched += 1
            if not dry:
                with open(p, "w", encoding="utf-8", newline="") as f:
                    f.write(new)

    print("改动文件：%d 个" % touched)
    for k, v in sorted(total.items(), key=lambda x: -x[1]):
        print("  -> %-34s %6d 处" % (k, v))
    if dry:
        print("(dry-run，未写入)")


if __name__ == "__main__":
    main()
