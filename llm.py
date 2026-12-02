# -*- coding: utf-8 -*-
"""LLM 调用层（OpenAI 兼容，非流式）。

只做一件亊：把 messages 发出去，拿回纯文本。所有"怎么想"的逻辑都在上层。

**为什么这么啰嗦**：本机 Magpie 是路由组，偶尔会把请求分给推理模型，于是
`max_tokens` 全被 reasoning_tokens 吃掉、`finish_reason=length` 而正文为空；
网关限流时也会返回空串而不报错。这两种都以"返回空字符串"的形式出现，
如果直接当失败处理，上层会得到一堆空结果并把它当成"模型认为没有内容"。

所以这里的策略是三级兜底：
  1. 推理烧光预算 → 翻倍重试
  2. 空内容 → 退避 2.5 秒、预算 ×1.5 重试
  3. 仍空 → 换备用模型
调用之间还有 0.8 秒最小间隔，不加的话批量任务约一半批次会拿到空串。
"""
import json
import time
import urllib.request

import config as cfg

_last = [0.0]
_MIN_GAP = 0.8
_FALLBACKS = ("workbuddy/glm-5.3", "minimax-code/MiniMax-M3.1-Flash")
_BUDGET_CEIL = 12000


def _post(model, messages, max_tokens, temperature, timeout):
    body = json.dumps({
        "model": model, "messages": messages, "temperature": temperature,
        "max_tokens": max_tokens, "stream": False,
    }).encode()
    req = urllib.request.Request(
        cfg.BASE_URL + "/chat/completions", data=body, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + cfg.API_KEY})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode())

    if data.get("error"):
        raise RuntimeError(str(data["error"])[:200])
    ch = (data.get("choices") or [{}])[0]
    text = (ch.get("message") or {}).get("content") or ""
    usage = data.get("usage") or {}
    burned = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
    return text, ch.get("finish_reason"), burned


def chat(messages, max_tokens=700, temperature=0.2, timeout=90, internal=False):
    """返回纯文本。失败会抛 RuntimeError；返回空串表示确实拿不到内容。"""
    # 对外接口守 960 上限（与线上一致）；内部任务（卡片/经验/回放）可以要更多
    budget = max_tokens if internal else min(max_tokens, cfg.MAX_TOKENS_CAP)

    for attempt in (0, 1):
        gap = time.time() - _last[0]
        if gap < _MIN_GAP:
            time.sleep(_MIN_GAP - gap)
        _last[0] = time.time()

        try:
            text, finish, burned = _post(cfg.MODEL, messages, budget, temperature, timeout)
        except Exception as e:
            # 网关超时/连接被断是常态（本机 Magpie 会抖），不能让它冒到接口层变 500。
            # 退避一次，再不行交给下面的备用模型。
            if attempt == 0:
                time.sleep(2.0)
                continue
            text, finish, burned = "", "", 0
        if text.strip():
            return text

        if finish == "length" and burned:
            budget = min(budget * 2, _BUDGET_CEIL)      # 推理烧光预算，加钱再来
            continue
        if attempt == 0:
            time.sleep(2.5)                             # 多半是限流降级
            budget = min(int(budget * 1.5), _BUDGET_CEIL)
            continue
        break

    for alt in _FALLBACKS:
        if alt == cfg.MODEL:
            continue
        try:
            text, _, _ = _post(alt, messages, budget, temperature, timeout)
            if text.strip():
                return text
        except Exception:
            continue
    return ""
