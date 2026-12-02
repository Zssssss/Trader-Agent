# -*- coding: utf-8 -*-
"""打印每个子站渲染后的 system prompt 指纹（用于 Worker 的 PROMPT_SHA256）。"""
import glob
import hashlib
import importlib.util
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
GW = os.path.abspath(os.path.join(HERE, ".."))
spec = importlib.util.spec_from_file_location("gw", os.path.join(GW, "server.py"))
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)

site = gw.DEFAULT_SITE
rows = []
for p in sorted(glob.glob(os.path.join(site, "*", "index.html"))) + [os.path.join(site, "index.html")]:
    slug = os.path.basename(os.path.dirname(p)) or "portal"
    html = open(p, encoding="utf-8").read()
    patched = gw.patch_html(html)
    m = re.search(r"const CJ_AI_CONFIG = (\{.*?\});", patched or "", re.S)
    if not m:
        continue
    sp = json.loads(m.group(1)).get("systemPrompt", "")
    rows.append((slug, hashlib.sha256(sp.encode()).hexdigest()))

print("把下面这一串贴到 Worker 的 PROMPT_SHA256（逗号分隔）：\n")
print(",".join(h for _, h in rows))
print("\n明细：")
for slug, h in rows:
    print(f"  {slug:18} {h}")
