# -*- coding: utf-8 -*-
"""
决策卡（Playbook）：把"问答"变成"事件 → 预案"。

为什么需要这一层：
  现在的 agent 是"用户提问 → 找答案"，输出是论述。
  而实战要的是"给一个正在发生的事件 → 我该看什么、动什么、优先级如何"，
  输出是结构化决策卡（局势判断 / 观察清单 / 标的分层 / 失效条件）。

一位博主 × 一个场景 = 一张卡。同一个场景下不同人的卡摆在一起，就是"分歧矩阵"。
"""
import json
import os
import re
import time

import persona
import scenarios as SC
from retrieval import get as get_retriever

# 场景定义搬到了 scenarios.py（纯数据层）。这里保留别名，
# 免得改坏任何还在读 playbook.SCENARIOS 的地方。
SCENARIOS = SC.SCENARIOS

# 失效条件往往藏在条件句里，单独检索一次比让模型凭印象补可靠
INV_KWS = "如果 除非 万一 一旦 不成立 失效 止损 离场 不再 放弃 反手 停止"


def _probe_invalidation(r, slug, site, as_of, card_blocks, sc):
    """专门找「什么条件下他会改主意」的片段，再让模型对照着写。

    检索式必须带上场景词，否则会捞回一堆无关品种的止损单（踩过这个坑：
    问脱锚，回来一条 MBOX 5.5 止损）。
    """
    import llm
    query = " ".join(sc["kws"][:4]) + " " + INV_KWS
    hits = r.search(query, k=6, author=slug, date_to=as_of)
    if not hits:
        return {"text": "", "verified": False, "reason": "资料中未提及失效条件"}
    blocks = "\n\n".join("（%s %s）%s" % (h["date"] or "无日期", h["anchor"] or "", (h["text"] or "")[:280])
                          for h in hits)
    raw = llm.chat([
        {"role": "system", "content":
            "只输出 JSON：{\"text\": \"失效条件\", \"evidence\": \"（日期 #锚点）\"}。"
            "text 必须写他**明确讲过**的前提（价格/时间/资金面），evidence 引用片段里的真实锚点或日期。"
            "只接受与「%s」这个场景直接相关的条件；不相关就输出 {\"text\": \"未提及\"}" % sc["name"]},
        {"role": "user", "content": "【他讲条件/止损/放弃的片段】\n%s\n\n【已给出的预案要点】\n%s"
                                    % (blocks, card_blocks)},
    ], max_tokens=220, temperature=0.1)
    return verify_invalidation(_parse(raw) or {}, slug, site)


CARD_SYS = """你是「{name} {handle}」的经验代理。当前场景：{scenario}（{desc}）。
{focus}{prior}
下面全是他本人在类似场景下说过的原文片段。

只输出 JSON，不要解释，格式：
{{
 "situation": [{{"label": "市场本质", "text": "…"}}, {{"label": "资金流向", "text": "…"}}, {{"label": "动手前核实", "text": "…"}}],
 "watch": [{{"item": "要盯的指标", "why": "为什么盯它"}}],
 "targets": [{{"asset": "标的", "action": "操作方向", "logic": "一句话逻辑", "priority": "高|中|回避"}}],
 "invalidation": {{"text": "什么情况下这套做法不成立（要具体：价格/时间/资金面条件）",
                  "evidence": "（日期 #锚点）",
                  "from_exp": "若沿用了【他已有的经验】里某条，填它的编号如 E1；否则填空字符串"}},
 "gaps": "他的资料里没覆盖到的部分"
}}

铁律：
- 只能基于片段，不得虚构标的、数字、事件；片段没就写"未提及"；
- 语气用第三人称叙述他的做法，不要冒充他；
- situation 三条（每条 ≤ 70 字）、watch 2~4 条（每条 ≤ 12 字）、targets 2~4 条（logic ≤ 45 字）；
- priority 只能是"高""中""回避"三者之一；
- 每条 situation / targets.logic 末尾用（日期 #锚点）标注出处，没有锚点就只写日期；
- invalidation.evidence 必须引用上面片段里真实存在的锚点或日期，不许编；
  片段里确实没讲过失效条件，就写 "未提及"，不要硬凑；
- 如果他已有的某条经验讲的就是这种情况下的边界，优先沿用那条的边界（填 from_exp），
  不要另造一套说法——同一个边界两处措辞不一致，读的人不知道该信哪个。"""


def _norm_prio(v):
    """把"高（先手）""优先级高""中偏上"这类写法收敛成三档，否则会被过滤掉。"""
    t = str(v or "").strip()
    if not t:
        return ""
    if any(w in t for w in ("回避", "不做", "不参与", "低", "放弃")):
        return "回避"
    if "高" in t:
        return "高"
    if "中" in t:
        return "中"
    return ""


def _parse(raw):
    txt = re.sub(r"^```(?:json)?|```$", "", (raw or "").strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        # 截断兜底：至少把 situation/targets 抠出来
        return None


SCHEMA = 3


def _salvage(raw):
    """JSON 解析失败时的抢救：逐个字段用正则抠。

    比"再问一次让它改写成 JSON"可靠——那次请求经常因为输入被截断而再次失败。
    """
    out = {}
    txt = raw or ""

    m = re.search(r'"situation"\s*:\s*\[(.*?)\](?:,|\})', txt, re.S)
    if m:
        items = []
        for seg in re.findall(r'\{[^{}]*\}', m.group(1)):
            lab = re.search(r'"label"\s*:\s*"([^"]*)"', seg)
            tx = re.search(r'"text"\s*:\s*"([^"]*)"', seg)
            if tx:
                items.append({"label": lab.group(1) if lab else "", "text": tx.group(1)})
        if items:
            out["situation"] = items

    m = re.search(r'"watch"\s*:\s*\[(.*?)\](?:,|\})', txt, re.S)
    if m:
        items = []
        for seg in re.findall(r'\{[^{}]*\}', m.group(1)):
            it = re.search(r'"item"\s*:\s*"([^"]*)"', seg)
            wy = re.search(r'"why"\s*:\s*"([^"]*)"', seg)
            if it:
                items.append({"item": it.group(1), "why": wy.group(1) if wy else ""})
        if items:
            out["watch"] = items

    m = re.search(r'"targets"\s*:\s*\[(.*?)\](?:,|\})', txt, re.S)
    if m:
        items = []
        for seg in re.findall(r'\{[^{}]*\}', m.group(1)):
            a = re.search(r'"asset"\s*:\s*"([^"]*)"', seg)
            ac = re.search(r'"action"\s*:\s*"([^"]*)"', seg)
            lg = re.search(r'"logic"\s*:\s*"([^"]*)"', seg)
            pr = re.search(r'"priority"\s*:\s*"([^"]*)"', seg)
            if a or ac:
                items.append({"asset": a.group(1) if a else "",
                              "action": ac.group(1) if ac else "",
                              "logic": lg.group(1) if lg else "",
                              "priority": pr.group(1) if pr else ""})
        if items:
            out["targets"] = items

    m = re.search(r'"invalidation"\s*:\s*\{([^}]*)\}', txt, re.S)
    if m:
        tx = re.search(r'"text"\s*:\s*"([^"]*)"', m.group(1))
        ev = re.search(r'"evidence"\s*:\s*"([^"]*)"', m.group(1))
        if tx:
            out["invalidation"] = {"text": tx.group(1),
                                  "evidence": ev.group(1) if ev else ""}
    g = re.search(r'"gaps"\s*:\s*"([^"]*)"', txt)
    if g:
        out["gaps"] = g.group(1)
    return out


def _cache_path(site, slug, sid, as_of=None, focus=None):
    suffix = ""
    if as_of:
        suffix += "@%s" % as_of
    if focus:
        suffix += "@%s" % focus.replace("/", "_").replace(" ", "")
    return os.path.join(site, slug, "data", "playbook_%s%s.json" % (sid, suffix))


def _version(slug, sid, as_of, n_docs, date_to, focus=None):
    import hashlib
    key = "%s|%s|%s|%s|%s|%s|%s" % (slug, sid, as_of, n_docs, date_to, focus, CARD_SYS[:80])
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def verify_invalidation(raw, slug, site):
    """失效条件审计：必须带真实锚点/日期，否则视为不可信。

    **无锚点索引的处理**：有些博主的索引不是按 `#t-04` 这种锚点组织的
    （thankucrypto 用 `P-01`/`P-02` 这样的条目标识，锚点字段整个是空的）。
    对这类索引，锚点**无法验证**——但这不代表失效条件是假的，
    只代表我们没有验证它的手段。原来这里一律判"引用的锚点不属于该博主"，
    结果把 thankucrypto 的卡全打成未验证（实测 5 张卡里 2 张被误判）。
    现在这种情况改为只按日期核验，并在 reason 里说明"锚点无法核验"。
    """
    if isinstance(raw, dict):
        text = str(raw.get("text") or "").strip()
        ev = str(raw.get("evidence") or "").strip()
    else:
        text, ev = str(raw or "").strip(), ""

    if not text or text in ("未提及", "未提及。"):
        return {"text": "", "verified": False, "reason": "资料中未提及失效条件"}

    blob = text + " " + ev
    anchors = re.findall(r"#(?:t|art)-\d{1,2}", blob)
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", blob)

    if not anchors and not dates:
        return {"text": text, "verified": False, "reason": "没有给出依据（锚点或日期）"}

    docs = persona._load_index(site, slug)
    real_anchor = {d.get("a") for d in docs if d.get("a")}
    real_date = {d.get("d") for d in docs if d.get("d")}

    if anchors and real_anchor:
        # 有锚点索引：锚点必须真的属于这位博主
        if not any(a in real_anchor for a in anchors):
            return {"text": text, "verified": False,
                    "reason": "引用的锚点不属于该博主：%s" % ",".join(anchors[:3])}
        return {"text": text, "evidence": ev, "verified": True}

    # 无锚点索引（或本次没引锚点）：退到按日期核验
    if dates:
        if real_date and not any(dt in real_date for dt in dates):
            return {"text": text, "verified": False,
                    "reason": "引用的日期不在该博主的资料范围内：%s" % ",".join(dates[:3])}
        note = ("锚点无法核验（该博主索引不含锚点字段），已按日期核验"
                if not real_anchor else "本次未给出锚点，已按日期核验")
        return {"text": text, "evidence": ev, "verified": True, "note": note}

    # 有锚点但索引里没有锚点字段，且没有日期 → 无法核验
    return {"text": text, "verified": False,
            "reason": "该博主索引不含锚点字段，给出的依据无法核验"}


def _fresh(path, index_path):
    if not os.path.isfile(path):
        return False
    try:
        return os.path.getmtime(path) > os.path.getmtime(index_path)
    except OSError:
        return False


def card(slug, sid, site, k=12, force=False, trace=True, as_of=None, focus=None):
    """focus: 可选的具体标的（WLFI/ETH/...），把卡片定向到该标的。"""
    sc = next((x for x in SCENARIOS if x["id"] == sid), None)
    if not sc:
        raise ValueError("unknown scenario: %s" % sid)

    r = get_retriever(site)
    prof = persona.build(site, slug)
    cp = _cache_path(site, slug, sid, as_of, focus)
    if not force and _fresh(cp, persona._index_path(site, slug)):
        try:
            cached = json.load(open(cp, encoding="utf-8"))
            if (cached.get("schema") == SCHEMA
                    and (cached.get("targets") or not cached.get("evidence_count"))):
                if not trace:
                    cached.pop("evidence", None)
                return cached
        except Exception:
            pass

    # 场景词查本人库；有 focus 时把标的词也拼进检索式，让片段既切题又落到具体标的上
    query = " ".join(sc["kws"][:6])
    if focus:
        query = focus + " " + query
    hits = r.search(query, k=k, author=slug, date_to=as_of)
    if not hits:
        out = {"schema": SCHEMA, "scenario": sid, "scenario_name": sc["name"], "slug": slug,
               "name": prof["name"], "handle": prof["handle"], "empty": True,
               "situation": [], "watch": [], "targets": [],
               "invalidation": {"text": "", "verified": False,
                                "reason": "本人资料里没有这个场景的相关内容"},
               "gaps": "全部未覆盖", "evidence_count": 0,
               "as_of": as_of, "corpus": {"n_docs": 0, "date_to": prof["date_to"]}}
        return out

    # 先把"他已有的、与本场景相关的通用经验"挑出来。
    # 场景卡本质是没被抽成通用经验的那部分经验，所以两者会撞在同一件事上；
    # 撞上就复用那条的边界，别另写一套（同一个边界两个说法，用户不知道信哪个）。
    import experience
    prior = []
    try:
        prior = experience.for_scenario(site, slug, sc, limit=4)
    except Exception:
        prior = []
    prior_note = ""
    if prior:
        lines = []
        for n, p in enumerate(prior, 1):
            lines.append("E%d. 局面：%s\n    他会：%s\n    不适用：%s" % (
                n, (p["trigger"] or "")[:70], (p["action"] or "")[:90], (p["boundary"] or "")[:90]))
        prior_note = ("\n【他已有的、与本场景相关的经验】\n" + "\n".join(lines) +
                      "\n（若上面某条讲的就是这个场景的边界，invalidation 直接沿用它的说法并填 from_exp；"
                      "没有合适的就别硬套。）\n")

    # 同一张卡重新生成时，边界措辞要稳定。否则今天写"跌破 0.94 止损"，
    # 明天同一件事写成"回落到 0.94 以下离场"，读的人会以为是两个规则。
    prev_inv = ""
    if os.path.isfile(cp):
        try:
            old = json.load(open(cp, encoding="utf-8"))
            pt = ((old.get("invalidation") or {}).get("text") or "").strip()
            if pt and not (old.get("invalidation") or {}).get("display_only"):
                prev_inv = ("\n【你上次针对这个场景给出的失效条件】\n" + pt[:160] +
                            "\n（若没有新证据改变判断，沿用这个说法，不要换个写法重述同一件事。）\n")
        except Exception:
            prev_inv = ""

    blocks = "\n\n".join("[%d]（%s %s）%s\n%s" % (
        i, h["date"] or "无日期", h["anchor"] or "", (h["title"] or "")[:30], h["text"] or "")
        for i, h in enumerate(hits, 1))

    import llm
    focus_note = ("【聚焦标的】%s\n卡片必须围绕这个标的相关料展开，不要泛泛而谈整个场景。"
                  % focus) if focus else ""
    raw = llm.chat([
        {"role": "system", "content": CARD_SYS.format(
            name=prof["name"], handle=prof["handle"], scenario=sc["name"], desc=sc["desc"],
            focus=focus_note, prior=prior_note + prev_inv)},
        {"role": "user", "content": "【他的原始片段】\n" + blocks},
    ], max_tokens=4000, temperature=0.1, internal=True)   # 推理模型会先烧掉一半预算，给足避免重试

    data = _parse(raw)
    if data is None:
        data = _salvage(raw)

    # 失效条件审计：没依据不是重问一遍，而是专门去语料里找条件句
    inv = verify_invalidation(data.get("invalidation"), slug, site)

    # 模型声明沿用了某条已有经验 → 直接用那条的边界与 cite key，比它自己改写的更可靠
    exp_refs = []
    fe = str((data.get("invalidation") or {}).get("from_exp") or "").strip().upper()
    reused = None
    if fe.startswith("E") and fe[1:].isdigit():
        idx = int(fe[1:]) - 1
        if 0 <= idx < len(prior):
            reused = prior[idx]
    if reused:
        inv = {"text": reused["boundary"], "verified": bool(reused.get("cite_keys")),
               "derived": False, "from_exp": fe,
               "cite_keys": reused.get("cite_keys") or [],
               "evidence": reused.get("cite_keys") and "（经验第 %d 条）" % reused["i"] or ""}
        if not inv["verified"]:
            inv["reason"] = "沿用的经验条目本身没有 cite key"

    if not inv.get("verified"):
        card_brief = "；".join("%s→%s" % (t.get("asset"), t.get("action"))
                              for t in (data.get("targets") or [])[:4])
        inv2 = _probe_invalidation(r, slug, site, as_of, card_brief, sc)
        if inv2.get("verified"):
            inv2["derived"] = True
            inv = inv2
        elif not inv.get("reason"):
            inv = inv2
    if not inv.get("verified") and not inv.get("text"):
        # 如实标注，不留空字段让前端猜
        inv["text"] = "（他的资料里没有明确讲过失效条件）"
        inv["display_only"] = True

    n_docs = len(persona._load_index(site, slug))
    date_to = as_of or prof["date_to"]
    out = {
        "schema": SCHEMA,
        "version": _version(slug, sid, as_of, n_docs, date_to, focus),
        "as_of": as_of,
        "focus": focus,
        "corpus": {"n_docs": n_docs, "date_from": prof["date_from"], "date_to": date_to},
        "scenario": sid, "scenario_name": sc["name"], "slug": slug,
        "name": prof["name"], "handle": prof["handle"],
        "situation": data.get("situation") or [],
        "watch": data.get("watch") or [],
        "targets": [dict(t, priority=_norm_prio(t.get("priority")))
                    for t in (data.get("targets") or [])
                    if _norm_prio(t.get("priority"))],
        "invalidation": inv,
        "exp_refs": ([{"i": reused["i"], "trigger": (reused["trigger"] or "")[:60],
                       "boundary_used": True, "cite_keys": reused.get("cite_keys") or []}]
                     if reused else []),
        "exp_candidates": [{"i": p["i"], "trigger": (p["trigger"] or "")[:60],
                            "score": p["score"]} for p in prior],
        "gaps": data.get("gaps") or "",
        "evidence_count": len(hits),
        "evidence": [{k2: h[k2] for k2 in ("date", "anchor", "title", "text", "score")} for h in hits],
        "built_at": int(time.time()),
    }
    # 解析失败的空卡不落盘，否则会被缓存成"此人没素材"的假结论
    if out["targets"] or out["situation"]:
        try:
            with open(cp, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
        except OSError:
            pass
    if not trace:
        out.pop("evidence", None)
    return out


REVIEW_SYS = """你在做"预案回放"评估。给你两样东西：
A) 某位交易员在 {as_of} 之前的知识状态下，针对「{scenario}」写出的预案卡（含标的、方向、优先级、失效条件）；
B) {as_of} 之后 {window} 天里，他本人实际说过的相关片段。

请评估这套预案有没有被后续事实印证。只输出 JSON：
{{"verdict": "基本被印证 | 部分落空 | 被推翻 | 无法判断",
  "hits": [{{"claim": "预案里的某条判断", "outcome": "印证|落空|未发生", "evidence": "（日期 #锚点）"}}],
  "note": "一句话点评"}}

规则：只说 B 里有依据的；B 没提到的一件事就不要评价；不要编日期和锚点。"""


def replay(slug, sid, as_of, site, window=45, k=8):
    """预案回放：用 as_of 之前的语料出卡，再拿 as_of 之后的真实记录去验证。"""
    import datetime as dt
    import llm

    sc = next((x for x in SCENARIOS if x["id"] == sid), None)
    if not sc:
        raise ValueError("unknown scenario: %s" % sid)

    c = card(slug, sid, site, as_of=as_of, trace=True, force=False)
    end = (dt.date.fromisoformat(as_of) + dt.timedelta(days=window)).isoformat()

    r = get_retriever(site)
    after = r.search(" ".join(sc["kws"][:6]), k=k, author=slug, date_from=as_of, date_to=end)

    if not after:
        return {"scenario": sid, "scenario_name": sc["name"], "as_of": as_of,
                "window": window, "card": c, "hindsight": [],
                "review": {"verdict": "无法判断", "hits": [],
                           "note": "%s 之后 %d 天内他本人没有相关发言，无法验证。" % (as_of, window)}}

    blocks_a = "\n".join("- [%s] %s（%s）" % (t.get("priority"), t.get("asset"), (t.get("logic") or "")[:60])
                         for t in c.get("targets", []))
    blocks_a += "\n- 失效条件：%s" % ((c.get("invalidation") or {}).get("text") or "未提及")
    blocks_b = "\n\n".join("（%s %s）%s" % (h["date"] or "无日期", h["anchor"] or "", (h["text"] or "")[:300])
                            for h in after)

    raw = llm.chat([
        {"role": "system", "content": REVIEW_SYS.format(as_of=as_of, scenario=sc["name"], window=window)},
        {"role": "user", "content": "【A 预案卡】\n%s\n\n【B 之后的真实发言】\n%s" % (blocks_a, blocks_b)},
    ], max_tokens=700, temperature=0.2)
    review = _parse(raw) or {"verdict": "无法判断", "hits": [], "note": "模型返回无法解析"}

    return {"scenario": sid, "scenario_name": sc["name"], "as_of": as_of, "window": window,
            "card": c,
            "hindsight": [{k2: h[k2] for k2 in ("date", "anchor", "title", "text")} for h in after],
            "review": review}


def matrix(sid, site, slugs=None, max_kol=5, as_of=None, focus=None):
    """同一场景下，每个人的卡并排 —— 分歧矩阵。"""
    r = get_retriever(site)
    sc = next(x for x in SCENARIOS if x["id"] == sid)
    if not slugs:
        import triage
        slugs = triage.pick_by_retrieval(r, " ".join(sc["kws"][:6]), max_kol=max_kol)
    from concurrent.futures import ThreadPoolExecutor

    def one(s):
        try:
            return card(s, sid, site, trace=False, as_of=as_of, focus=focus)
        except Exception as e:
            return {"slug": s, "scenario": sid, "error": str(e)[:80]}

    with ThreadPoolExecutor(max_workers=min(4, len(slugs))) as ex:
        cards = list(ex.map(one, slugs[:max_kol]))
    return {"scenario": sid, "scenario_name": sc["name"], "cards": cards}
