# 归档脚本

一次性任务，已经跑完并提交，留在这里只为可追溯（不要在新流程里依赖它们）。

| 脚本 | 干了什么 | 还能用吗 |
| --- | --- | --- |
| `rebrand_owner.py` | 站主从「梭哈.AI / @SUOHA_AI」换成「Hahaha / @Hahaha1448081」，含 `--dry-run` | 能，但改名前先看它顶部的规则表 |
| `sync_repo_owner.py` | 把 `github.com/suoha888` 等地址改到 `Zssssss`，含 `--revert` | 能 |
| `_avatar_sink.py` | 裁头像时的临时接收端（配合浏览器 canvas） | 用完即弃，本机无 PIL 时的绕路方案 |

当前在用的脚本在上一层：`verify_local`（自检）、`extract_all`（重抽经验）、
`harvest_cards`（收编场景卡）、`coverage_matrix`（覆盖矩阵）、`demo_pipeline`（端到端演示）、
`prompt_hash` / `set_gateway_url`（部署 Worker 时用）。
