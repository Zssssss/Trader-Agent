# -*- coding: utf-8 -*-
"""
经验层：从博主的资料里抽出"遇到 X 类事情时他会怎么做"，然后据此对新情况给建议。

和现有三层的区别（这是关键）：
  - playbook：这个人**过去**在这个场景说过什么        → 回溯
  - experience：他面对这类事情**一贯怎么做、什么条件下会变** → 抽出来的经验
  - advisor：把新情况套进他的经验，给出**他会给我的建议**    → 推演

关键设计：
1. 经验不是模型现场编的，而是先从他的资料里离线抽成结构化的"经验条目"，
   每条都要带出处。以后每次建议都引用这些条目，而不是重新检索+发挥。
2. 建议里必须显式区分「他明确说过的」和「按他经验推出来的」，并标出前提条件。
3. 他资料里没覆盖的，要么追问我要信息，要么说明这超出他的经验范围。
"""
import glob
import json
import os
import re

import scenarios as SC

# ---------------------------------------------------------------- 抽取

# 经验条目的字段
#   rule      触发条件（什么样的局面）
#   action    他会怎么做
#   rationale 为什么（依据他的逻辑）
#   boundary  什么情况下不适用
#   source    出处（日期 #锚点）

EXTRACT_SYS = """你是「{name} {handle}」的经验分析师。任务：从他本人的资料里，抽出他的**可迁移经验**。

所谓"可迁移经验"，是能套用到未来同类局面的判断规则，而不是他当时的具体操作记录。
例：「BTC 跌破 MA120 且窄幅震荡时先空仓」是经验；「今天空了一次仓」不是。

【输出格式】严格 JSON：
{{"experiences": [
  {{"trigger": "什么样的局面（要具体：价格形态/资金面/时间条件）",
    "action": "他会怎么做",
    "rationale": "他的逻辑依据（他的原话最好）",
    "boundary": "什么情况下这条不适用；他有没有说过例外",
    "source": "（日期 #锚点）",
    "cite": ["MM-01", "#t-06", "2025-12-15"]}}
]}}

规则：
- 只用资料里真实存在的内容，不许编；没有就少抽，不要凑数；
- 每条要能独立成立，读者没看过原文也能照着判断；
- trigger 要能被检查，不是"看情况"这种废话；
- 抽 4~7 条，优先抽他讲得最多、态度最坚决的；
- source 必须真实出现在资料里；
- cite 填这条经验依据的素材编号列表，必须用【原始资料】里方括号中的 [编号]，
  最多 3 个。没有就填空数组，不要瞎写。"""


def _index_path(site, slug):
    p = os.path.join(site, slug, "data", slug + "_ai_rag_index.json")
    return p if os.path.isfile(p) else os.path.join(site, slug, "data", "ai_rag_index.json")


def _cache_path(site, slug):
    return os.path.join(site, slug, "data", "experiences.json")


def _extract(site, slug, force=False):
    """离线抽取：这个博主的经验条目。只在语料变更时重做。"""
    import llm
    import persona

    cp = _cache_path(site, slug)
    idx = _index_path(site, slug)
    if not force and os.path.isfile(cp) and os.path.getmtime(cp) > os.path.getmtime(idx):
        try:
            cached = json.load(open(cp, encoding="utf-8"))
            # 空结果不认：那是模型偶尔失手造成的，不能固化成"此人没有经验"
            if cached.get("experiences"):
                return cached
        except Exception:
            pass

    prof = persona.build(site, slug)
    docs = persona._load_index(site, slug)

    # 心智模型（M 类）是最好的经验载体，但只有 6 条；再补上高信息量的长文与核心原话
    picked = [d for d in docs if d.get("k") == "M"]
    picked += [d for d in docs if d.get("k") == "H"][:6]
    picked += [d for d in docs if d.get("k") == "A"][:14]
    picked += [d for d in docs if d.get("k") == "T" and len(d.get("x") or "") > 200][:8]
    if not picked:
        return {"slug": slug, "experiences": [], "n_sources": 0}

    # 编号用文档 id 本身，模型填 cite 时可以原样引用，事后能精确回查
    def _blocks(items):
        return "\n\n".join(
            "[%s]（%s %s）%s\n%s" % (d.get("id") or ("doc%d" % i), d.get("d") or "无日期",
                                     d.get("a") or "", (d.get("t") or "")[:40], (d.get("x") or "")[:420])
            for i, d in enumerate(items, 1))

    id_list = [d.get("id") or ("doc%d" % i) for i, d in enumerate(picked, 1)]

    # 分批抽：整份喂进去会让推理模型烧光预算导致输出为空（实测踩过）。
    # 每批 ≤ 10 条素材，最后合并去重。
    raw = ""
    BATCH = 10
    for i in range(0, len(picked), BATCH):
        chunk = picked[i:i + BATCH]
        rb = llm.chat([
            {"role": "system", "content": EXTRACT_SYS.format(name=prof["name"], handle=prof["handle"])},
            {"role": "user", "content": "【原始资料】\n" + _blocks(chunk)},
        ], max_tokens=3000, temperature=0.1, internal=True, timeout=150)
        if rb:
            # 每批单独包一层再拼，避免上一批的残缺 JSON 影响下一批的配平扫描
            raw += "\n<!--BATCH%d-->\n" % i + rb

    exps = []
    seen_trig = set()
    for obj in _iter_json_objects(raw):
        for e in (obj.get("experiences") or []):
            trig = (e.get("trigger") or "")[:30]
            if trig and trig not in seen_trig:
                seen_trig.add(trig)
                exps.append(e)
    exps = exps[:9]
    # 把 cite 里的文档 id 转成全局 cite key，并校验确实属于该博主
    import cite as cite_mod
    index = cite_mod.build_index(site)
    for e in exps:
        raw = e.get("cite") or []
        keys = []
        for rid in raw[:3]:
            k = cite_mod.cite_key(slug, str(rid))
            if k in index:
                keys.append(k)
        e["cite_keys"] = keys
        e["cite_verified"] = len(keys) == len([r for r in raw[:3] if r])
        if not keys:
            # 模型没填 cite —— 用 rationale 里的原话片段回溯匹配到原文
            e["cite_keys"] = _backtrack(slug, e, picked, index)
            e["cite_verified"] = bool(e["cite_keys"])
            e["cite_by"] = "backtrack"
    out = {"slug": slug, "name": prof["name"], "handle": prof["handle"],
           "n_sources": len(picked), "experiences": exps,
           "id_list": id_list,
           "built_at": int(__import__("time").time())}
    if out["experiences"]:          # 抽到才落盘
        try:
            with open(cp, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=1)
        except OSError:
            pass
    return out


def _backtrack(slug, exp, picked, index):
    """模型没给 cite 时，用他引用的原话回溯到具体素材。

    做法：把 rationale 里的引号内容切出来，逐条到候选素材里找字面包含。
    找不到就退而求其次，找包含最多关键词的那条。
    """
    import re as _re
    rat = (exp.get("rationale") or "") + " " + (exp.get("action") or "")
    quotes = _re.findall(r"[「『\"“]([^」』\"”]{6,40})[」』\"”]", rat)
    keys = []
    for q in quotes:
        qn = _re.sub(r"\s+", "", q)
        if len(qn) < 6:
            continue
        for d in picked:
            if qn in _re.sub(r"\s+", "", (d.get("x") or "")):
                k = cite_key_of(slug, d)
                if k and k not in keys:
                    keys.append(k)
                break
        if len(keys) >= 2:
            break
    if keys:
        return keys
    # 没有引号：用动作/依据里的关键词找最像的一条（阈值放宽到 1 个词，
    # 宁可给一个大致相关的出处，也好过没有出处——出处可核对，猜错会被审计标出来）
    kws = set(_re.findall(r"[\u4e00-\u9fff]{2,6}",
                          (exp.get("action") or "") + " " + (exp.get("rationale") or "")))
    kws = {k for k in kws if k not in ("这个", "那个", "自己", "他们", "如果", "就是", "可以",
                                       "因为", "所以", "什么", "怎么", "不会", "不要", "必须",
                                       "一个", "这样", "如果", "或者", "而且", "但是", "没有")}
    scored = []
    for d in picked:
        blob = (d.get("x") or "") + (d.get("t") or "")
        n = sum(1 for k in kws if k in blob)
        if n:
            scored.append((n, len(d.get("x") or ""), d))
    if not scored:
        return []
    scored.sort(key=lambda x: (-x[0], -x[1]))
    top = scored[0][0]
    # 取并列最相关的最多 2 条
    return [cite_key_of(slug, d) for n, _, d in scored if n == top][:2]


def cite_key_of(slug, doc):
    import cite as cite_mod
    return cite_mod.cite_key(slug, doc.get("id") or "")


def _iter_json_objects(text):
    r"""扫描文本里所有配平的 JSON 对象。

    非贪婪正则 \{.*?\} 匹配不了嵌套结构（遇到内层 } 就停），踩过这个坑。
    """
    out = []
    txt = text or ""
    depth = 0
    start = -1
    in_str = False
    esc = False
    for i, ch in enumerate(txt):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start >= 0:
                    try:
                        out.append(json.loads(txt[start:i + 1]))
                    except Exception:
                        pass
                    start = -1
    return out


# ---------------------------------------------------------------- 使用

def get(site, slug, force=False):
    return _extract(site, slug, force=force)


_MATCH_STOP = set("""
局面 他会 依据 不适用 什么 怎么 时候 情况 因为 所以 但是 如果 就是 可以 需要
一个 这个 那个 自己 他们 没有 不是 已经 可能 现在 还是 也是 比较 非常 特别
""".split())


def _match_tokens(text):
    """切词：英文词整体 + 中文按 2/3/4-gram（中文没空格，只能这样）。"""
    out = set()
    for run in re.findall(r"[A-Za-z][A-Za-z0-9]{1,15}|[\u4e00-\u9fff]{2,8}", text or ""):
        if run[0].isascii():
            out.add(run.lower())
            continue
        if len(run) <= 4:
            out.add(run)
        for n in (2, 3, 4):
            for i in range(len(run) - n + 1):
                out.add(run[i:i + n])
    return {t for t in out if t not in _MATCH_STOP}


def _tok_weight(t):
    """词越长越具体，判别力越强。"""
    return 1.0 if len(t) >= 4 else (0.8 if len(t) == 3 else 0.5)


def _score_rows(rows, q, df, n):
    """给经验条目打分。返回 [(分数, 条目)]，已排序。"""
    import math
    trig_sets, body_sets = [], []
    for e in rows:
        trig_sets.append(_match_tokens(str(e.get("trigger") or "")))
        body_sets.append(_match_tokens(" ".join(str(e.get(k2) or "")
                                               for k2 in ("action", "rationale", "boundary"))))
    scored = []
    for i, e in enumerate(rows):
        s = 0.0
        for t in q:
            if t not in df:
                continue
            idf = math.log(1.0 + n / (1.0 + df[t]))
            w = _tok_weight(t) * idf
            if t in trig_sets[i]:
                s += 2.0 * w
            elif t in body_sets[i]:
                s += 1.0 * w
        scored.append((s, e))
    scored.sort(key=lambda x: -x[0])
    return scored


def match(site, slug, situation, k=6, facts=None):
    """按当前局面挑经验条目。

    打分 = Σ 局面词 × IDF × (命中触发条件 ? 2 : 命中动作/依据/边界 ? 1 : 0)

    三个设计点，都是踩过坑换来的：
    1. **IDF 加权**：在这位博主的经验集里越常见的词，判别力越低。
       没有它，"价格""交易""仓位"这类词会把所有条目拉平，
       同时让短条目因为词少而占便宜（试过按长度归一，结果冒出
       "投资换身份/居留权"这种明显无关的条目）。
    2. **触发条件权重 ×2**：它回答"这条经验是不是为这种局面写的"。
    3. 旧实现用 `r.search(经验自己的文本)` 数命中条数——那跟局面无关，
       几乎是个常数，导致局面怎么变排序都一样（实测三类博主差异 0 条）。

    **facts 参数**（局面之外查到的事实，用于循环里的重匹配）：
    局面分与事实分**分开算再加权**，不把两段文本拼起来检索。
    拼起来会有个隐蔽的坑：事实摘要里的"价格下跌""持仓量下降"这类词，
    会把跟当前局面无关的经验也带上来。实测
    "暴跌后清杠杆"这一局面下，事实词让
    "连续盈利后开始扩大消费"这条完全无关的经验挤到第 1 位，
    而真正该用的"暴跌后暂不恢复杠杆"被挤到第 2。
    分开算之后，事实只能在**原本就与局面相关的条目之间**调整顺序，
    抢不走主位。
    """
    d = _extract(site, slug)
    rows = d.get("experiences") or []
    if not rows:
        return []

    q = _match_tokens(situation)
    if not q and not facts:
        return rows[:k]

    # 先算每个词在经验集里的文档频率
    import math
    n = len(rows)
    df = {}
    for e in rows:
        ts = _match_tokens(str(e.get("trigger") or ""))
        bs = _match_tokens(" ".join(str(e.get(k2) or "")
                                    for k2 in ("action", "rationale", "boundary")))
        for t in ts | bs:
            df[t] = df.get(t, 0) + 1

    scored = _score_rows(rows, q, df, n)

    if facts:
        fq = _match_tokens(facts)
        if fq:
            fscored = dict((id(e), sc) for sc, e in _score_rows(rows, fq, df, n))
            # 局面分为主（权重 1.0），事实分只做小幅加成（0.35）
            # 加成而不是替换：事实用于区分"同样相关的几条里哪条更贴合当前数据"
            scored = sorted(
                [(sc + 0.35 * fscored.get(id(e), 0.0), e) for sc, e in scored],
                key=lambda x: -x[0])

    # 带分数返回：上层据此告诉模型"这条是强相关还是只能当一般原则"。
    # 全部为 0 时也照给（他的一般原则仍有参考价值），但分数会暴露它有多弱。
    return [dict(e, match_score=round(sc, 2)) for sc, e in scored[:k]]
def for_scenario(site, slug, sc, limit=4, min_score=1.0):
    """挑出与某个事件场景相关的通用经验条目。

    场景卡生成时先调这个：命中就把它当失效条件的首选来源，
    而不是从素材里现找条件句。这样同一个边界只有一个出处。
    """
    d = _extract(site, slug)
    rows = d.get("experiences") or []
    kws = [k for k in (sc.get("kws") or []) if k]
    if not rows or not kws:
        return []

    out = []
    for i, e in enumerate(rows, 1):
        trig = str(e.get("trigger") or "").lower()
        act = str(e.get("action") or "").lower()
        rest = (str(e.get("rationale") or "") + " " + str(e.get("boundary") or "")).lower()

        # 关键：判断"这条经验是不是针对这个场景"，要看它的触发条件，
        # 而不是全文有没有提到相关词。踩过坑——"想系统学习永续合约"那条
        # 顺带提了插针/强平/流动性，全文匹配能拿 2.0 分，其实讲的是学习路径。
        t_hits = [k for k in kws if k.lower() in trig]
        a_hits = [k for k in kws if k.lower() in act]
        r_hits = [k for k in kws if k.lower() in rest]

        # 闸门要严：只命中"流动性""USDT"这种通用词不算绑场景。
        # 实测收紧前，4 位博主的 8 个组合里只有 1 条勉强沾边，且全是泛词——
        # 与其注入噪声让模型误认领，不如让它走"从素材里现找条件句"的老路。
        if not t_hits:
            continue
        strong = [k for k in t_hits if len(k) >= 4]
        if len(t_hits) < 2 and not strong:
            continue

        def w(ks):
            return sum(1.0 if len(k) >= 3 else 0.5 for k in ks)

        score = 2.0 * w(t_hits) + 1.0 * w(a_hits) + 0.4 * w(r_hits)
        hits = list(dict.fromkeys(t_hits + a_hits + r_hits))
        if score >= min_score:
            out.append({
                "i": i, "score": round(score, 2), "matched": hits[:5],
                "in_trigger": t_hits[:4],
                "trigger": e.get("trigger") or "",
                "action": e.get("action") or "",
                "boundary": e.get("boundary") or "",
                "cite_keys": e.get("cite_keys") or [],
            })
    out.sort(key=lambda x: -x["score"])
    return out[:limit]


def _id_of(site, slug, anchor, date):
    """把卡的 (锚点, 日期) 还原成素材 id，用来生成 cite key。"""
    if not anchor and not date:
        return None
    import persona
    docs = persona._load_index(site, slug)
    if anchor:
        for d in docs:
            if d.get("a") == anchor:
                return d.get("id")
    # 没有锚点的索引（如 thankucrypto）：同日期的取第一条
    if date:
        for d in docs:
            if d.get("d") == date:
                return d.get("id")
    return None


def _scene_path(site, slug):
    return os.path.join(site, slug, "data", "experiences_scene.json")


def _cards(site, slug):
    return sorted(glob.glob(os.path.join(site, slug, "data", "playbook_*.json")))


def scene_notes(site, slug, limit=8, with_cite=True, force=False):
    """把该博主已生成的场景卡，还原成「场景绑定经验」条目。

    建议层原来只读 experiences.json，所以卡里那些具体判断
    （0.925 公允值、0.94 止损、0.995 止盈）建议时根本用不上——
    用户描述的局面如果正落在该场景，这些恰恰是最该给的。

    落盘到 experiences_scene.json：通用经验抽的是"跨场景规则"，
    场景卡存的是"事件绑定判断"，两者分开存，但建议时合起来用。
    """
    path = _scene_path(site, slug)
    cards = _cards(site, slug)
    if not force and os.path.isfile(path):
        try:
            if all(os.path.getmtime(path) >= os.path.getmtime(c) for c in cards):
                d = json.load(open(path, encoding="utf-8"))
                return (d.get("notes") or [])[:limit]
        except Exception:
            pass

    notes = []
    for f in sorted(glob.glob(os.path.join(site, slug, "data", "playbook_*.json"))):
        try:
            c = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        if not (c.get("targets") or c.get("situation")):
            continue

        acts = "；".join("%s→%s" % (t.get("asset") or "", t.get("action") or "")
                         for t in (c.get("targets") or [])[:4] if t.get("asset"))
        if not acts:
            # 没有标的建议的卡也是有效知识——他可能只给了局势判断和观察清单，
            # 没落到具体标的。丢掉它等于把这张卡的一半内容扔了。
            # （实测 kuigas 的 ETF 卡就是这种：situation 有 3 条判断，
            #   但 targets 空，因为他的资料里没聊过具体该买什么。）
            acts = "；".join("%s：%s" % (s.get("label") or "", (s.get("text") or ""))
                             for s in (c.get("situation") or [])[:3] if s.get("text"))
        if not acts:
            continue

        keys = []
        if with_cite:
            for ev in (c.get("evidence") or [])[:6]:
                did = _id_of(site, slug, ev.get("anchor"), ev.get("date"))
                if did:
                    k = cite_key_of(slug, {"id": did})
                    if k and k not in keys:
                        keys.append(k)

        focus = c.get("focus")
        notes.append({
            "scope": "scene:%s" % c.get("scenario"),
            "scenario": c.get("scenario"),
            "scenario_name": c.get("scenario_name") or c.get("scenario"),
            # 带 focus 的卡是针对某个标的生成的，不能当他对整个场景的通用判断
            "focus": focus,
            "trigger": ("遇到「%s」，标的涉及 %s" % (c.get("scenario_name") or c.get("scenario"), focus)
                        if focus else
                        "遇到「%s」这类事件" % (c.get("scenario_name") or c.get("scenario"))),
            "action": acts,
            "boundary": (c.get("invalidation") or {}).get("text") or "",
            "cite_keys": keys[:3],
            "cite_verified": bool(keys),
            "built_at": c.get("built_at"),
            "card_version": c.get("version"),
        })
    notes.sort(key=lambda x: -(x.get("built_at") or 0))
    if notes:
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"slug": slug, "n": len(notes), "notes": notes,
                           "built_at": int(__import__("time").time())},
                          f, ensure_ascii=False, indent=1)
        except OSError:
            pass
    return notes[:limit]


def harvest(site, slug, force=True):
    """把卡里的场景知识正式收进经验层（落盘），并报出新增了什么。

    这一步是"未被抽取保存的经验"的补录：经验抽取只抽跨场景规则，
    事件绑定的判断会被它判为"不可迁移"而丢掉，于是只在卡里存在。
    收进来之后，建议层、覆盖矩阵、检索都能用上。
    """
    before = 0
    path = _scene_path(site, slug)
    if os.path.isfile(path):
        try:
            before = len(json.load(open(path, encoding="utf-8")).get("notes") or [])
        except Exception:
            before = 0
    notes = scene_notes(site, slug, limit=99, force=force)
    return {"slug": slug, "before": before, "after": len(notes),
            "added": max(0, len(notes) - before),
            "cards": len(_cards(site, slug)),
            "total_experience": len(_extract(site, slug).get("experiences") or []) + len(notes)}


def all_of(site, slug, situation=None, k=8, facts=None):
    """建议层的统一取数口：场景绑定经验优先，通用经验补位。

    局面落到某个场景时，那张卡比任何通用规则都更贴近——它带标的、价位、
    和在什么条件下翻脸。所以场景经验排前面，通用经验补足名额。

    facts 是已查到的实时事实摘要，传进来时只影响通用经验之间的排序
    （见 match 的说明），不影响场景经验的位置。
    """
    rows = list(_extract(site, slug).get("experiences") or [])
    general = match(site, slug, situation or "", k=k, facts=facts) if situation else rows[:k]

    picked = []
    if situation:
        # 判定"局面落在哪个场景"用 scenarios（纯数据层），不再回头 import playbook。
        # 这样 playbook → experience → playbook 的环就断在 scenarios 这一层。
        best, best_n = SC.best_by_hits(situation)
        if best and best_n >= SC.MIN_KW_HITS:   # 至少命中 2 个场景词才认，避免泛词误判
            for n in scene_notes(site, slug):
                if n.get("scenario") == best["id"]:
                    picked.append(n)

    for e in general:
        if len(picked) >= k:
            break
        picked.append(dict(e, scope=e.get("scope") or "general",
                           match_score=e.get("match_score", 0)))
    return picked[:k]
