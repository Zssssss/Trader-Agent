# -*- coding: utf-8 -*-
"""把各子站的 apiUrl 指向部署好的网关（用于 GitHub Pages 线上版）。

    python set_gateway_url.py --url https://trader-gw.xxx.workers.dev/api/chat
    python set_gateway_url.py --revert        # 改回相对路径 /api/chat（本地服务会自动改写）

注意：本地 `server.py` 在返回 HTML 时会无条件把 apiUrl 覆盖成 /api/chat，
所以即使文件里写的是线上网关地址，本地预览依然走本地服务，不会被带跑。
"""
import glob
import os
import re
import sys

SITE = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "site"))


def main():
    url = "/api/chat"
    if "--revert" not in sys.argv:
        if "--url" in sys.argv:
            url = sys.argv[sys.argv.index("--url") + 1]
        else:
            sys.exit("用法：python set_gateway_url.py --url https://xxx/api/chat  |  --revert")
    if not url.startswith(("http://", "https://", "/")):
        sys.exit("url 必须以 http(s):// 或 / 开头")

    n = 0
    for p in glob.glob(os.path.join(SITE, "*", "index.html")):
        h = open(p, encoding="utf-8").read()
        h2, c = re.subn(r'("apiUrl":\s*")[^"]*(")', lambda m: m.group(1) + url + m.group(2), h)
        if c:
            open(p, "w", encoding="utf-8", newline="").write(h2)
            n += 1
    print("已更新 %d 个子站 -> %s" % (n, url))
    print("下一步：cd site && git add -A && git commit -m 'chore: point ai gateway' && "
          "git -c http.proxy=http://127.0.0.1:7897 push")


if __name__ == "__main__":
    main()
