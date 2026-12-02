# -*- coding: utf-8 -*-
"""分诊：把一段文本判成类别，并据此挑对口的人。

两套分类法，方向不同，但共用同一套判断机制：

  · 事件型  event()    这段描述属于哪种市场事件（脱锚/暴雷/插针/宏观/ETF/主升浪/闪崩）
                       用途：贴一条新闻，直接落到某张决策卡
  · 问题型  question() 这个问题属于哪类经验（风控/择时/标的/证伪/纪律/工具）
                       用途：挑该问哪几个人，而不是把 17 个人全问一遍

**为什么合到一个文件**：原先是 router.py 和 triage.py，各自实现了一遍
「关键词权重 → 阈值判定 → 模型兜底 → 去围栏取 JSON → 失败回退」。
结果是改一处要改两遍，而且已经漂移了（一个用加权分阈值，一个用命中条数）。
现在共用 `_kw_score()` 和 `_ask_json()`，两个入口只在 taxonomy 和阈值上不同。
"""
import json
import os
import re
import time

import scenarios as SC

# ------------------------------------------------------------------ 共用件

# 高频通用词：命中量再大也不该被当成判别依据
_GENERIC = set("""
可能 已经 出现 突然 现在 目前 今天 昨天 明天 之后 之前
市场 行情 价格 仓位 资金 交易 上涨 下跌 暴涨 暴跌 崩盘
影响 应对 处理 发生 事情 问题 情况 消息 事件 时候 期间
的 了 是 在 和 与 及 或
""".split())


def _kw_score(kws, text):
    """返回 (加权分, 命中词, 命中数)。加权分用于事件场景，命中数用于问题类型。

    实现委托给 scenarios.kw_score——问题类型的关键词表和场景关键词表
    用的是同一套"越长越具体"权重，合成一份就不会走偏。
    """
    return SC.kw_score(kws, text)

def _ask_json(system, user, max_tokens=800):
    """让模型输出 JSON，容错三级：整段解析 → 去代码围栏 → 正则抠花括号。

    返回 (对象或 None, 错误信息)。错误不吞掉——路由"没匹配"曾经就是
    模型返回被截断、解析异常被静默 pass 导致的，排查了很久。
    """
    import llm
    raw = llm.chat([{"role": "system", "content": system},
                    {"role": "user", "content": user}],
                   max_tokens=max_tokens, temperature=0.0, internal=True)
    txt = re.sub(r"^```(?:json)?|```$", "", (raw or "").strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        return None, "no JSON in model output"
    try:
        return json.loads(m.group(0)), None
    except Exception as e:
        return None, str(e)[:80]


# ------------------------------------------------------------------ 事件 → 场景

# 低于这个分认为没货；前两名差距小于 MARGIN 认为模棱两可
MIN_SCORE = 1.5
MARGIN = 0.62

ROUTE_SYS = """你是交易事件分类器。把用户描述的事件归到下列场景之一，只能从列表里选，或者回 none。

{menu}

输出 JSON，不要解释：
{{"scenario": "场景id 或 none", "secondary": "次要场景id 或 none", "confidence": 0.0~1.0, "reason": "一句话"}}

判断依据是「这件事的传导机制」，不是字面词：
- 稳定币/法币通道失去锚定 → depeg
- 中心化平台偿付危机、提币受限 → exchange
- 价格瞬间插针、大规模强平 → liquidation
- 央行/数据/关税引发的跨市场去杠杆 → macro
- 合规资金结构性流入 → etf
- 震荡后的右侧加速 → breakout
- 无预兆突发利空全市场崩 → crash
"""


def event_scores(text):
    """在事件文本里直接找场景关键词。

    早先试过"用场景关键词去全库检索再比分数"，结论是没用：
    每个场景都能检索到自己的语料，连"今天中午吃什么"都能拿 21 分。
    真正有判别力的是「这段话本身出现了哪些具体名词」。

    实现已搬到 scenarios.score_all——原来这里和 advice 层各算一套，
    两套口径迟早会走偏（改了 triage 的门槛忘了改建议层的）。
    """
    return SC.score_all(text)


def entity_coverage(retriever, text):
    """事件主体在库里有多少人聊过。

    三个坑都踩过：
    1. 整句当实体 → "巴菲特去世" 命中 0 条，要拆前缀/后缀；
    2. 通用词命中虚高 → "可能""市场" 几百上千条，毫无信息量；
    3. 专有名词被动作词盖过 → "WLFI" 107 条，"清算" 900 条，
       靠加权赢不了，必须分类处理：句子里有全大写专有名词就只在其中挑。
    """
    runs = re.findall(r"[A-Za-z][A-Za-z0-9]{1,15}|[\u4e00-\u9fff]{2,10}", text)
    cands = []
    for run in runs[:5]:
        if re.match(r"^[A-Za-z]", run):
            cands.append(run)
        else:
            for n in range(len(run), 1, -1):
                cands.append(run[:n])
                if n < len(run):
                    cands.append(run[-n:])
    cands = [c for c in dict.fromkeys(cands)
             if len(c) >= 2 and c.upper() not in _GENERIC and c not in _GENERIC]
    if not cands:
        return {"entity": None, "docs": 0, "authors": 0}

    def hits_of(c):
        return [d for d in retriever.docs if c in ((d.get("x") or "") + (d.get("t") or ""))]

    props = [c for c in cands if re.match(r"^[A-Z]{2,}$", c) and hits_of(c)]
    pool = props if props else cands      # 有专有名词就只在专有名词里挑主体

    best, best_score = None, -1
    for c in pool:
        hit = hits_of(c)
        if not hit:
            continue
        score = len(hit) * (1 + 0.6 * (len(c) - 2))
        if score > best_score:
            best, best_score = (c, len(hit), len({d["slug"] for d in hit})), score
    if not best:
        return {"entity": None, "docs": 0, "authors": 0}
    return {"entity": best[0], "docs": best[1], "authors": best[2]}


def event(text, site, allow_llm=True, trace=False):
    """事件描述 → 场景 id。判不出来时返回 scenario=None，由调用方走兜底。"""
    from retrieval import get as get_retriever

    text = (text or "").strip()
    if len(text) < 4:
        raise ValueError("事件描述太短")

    # 关键词判定搬到 scenarios.detect——阈值与建议层共用一份，
    # 避免"路由判出来了但建议层没认"这种对不上的情况。
    det = SC.detect(text)
    out = {"text": text, "scores": det["scores"], "matched": det["matched"], "method": "keyword",
           "scenario": det["scenario"],
           "secondary": det["secondary"],
           "confidence": det["confidence"]}
    confident = det["scenario"] is not None

    if not confident and allow_llm:
        j, err = _ask_json(ROUTE_SYS.format(menu=SC.menu()), text, max_tokens=1200)
        valid = set(SC.SCENARIO_IDS)
        if j:
            sid = str(j.get("scenario") or "none").strip()
            out.update({
                "method": "llm",
                "scenario": sid if sid in valid else None,
                "secondary": j.get("secondary") if j.get("secondary") in valid else None,
                "confidence": float(j.get("confidence") or 0.5),
                "reason": j.get("reason") or "",
            })
        else:
            out["llm_parse_error"] = err

    cov = entity_coverage(get_retriever(site), text)
    out["coverage"] = cov
    if cov.get("entity") and len(cov["entity"]) >= 2:
        out["focus"] = cov["entity"]
    if cov["docs"] < 10:
        out["coverage_note"] = ("库里提到「%s」的片段只有 %d 条（%d 位作者），"
                                "不足以支撑事件级判断。" % (cov["entity"], cov["docs"], cov["authors"]))
    if out["scenario"]:
        sc = SC.SCENARIO_BY_ID[out["scenario"]]
        out["scenario_name"] = sc["name"]
    else:
        out["scenario_name"] = None
        out["hint"] = "没有匹配的场景卡，可以换个说法，或直接用单人问答模式提问。"
    if trace:
        out["ranked"] = ranked
    return out


# ------------------------------------------------------------------ 问题 → 经验类型

TYPES = {
    "风控仓位": ["止损", "仓位", "杠杆", "爆仓", "归零", "风险敞口", "上限", "半仓",
                 "回撤", "强平", "撤单", "对冲", "套保", "止损线", "亏损"],
    "择时周期": ["时机", "击球区", "周期", "回调", "突破", "入场", "抄底", "逃顶",
                 "分批", "左侧", "右侧", "等待", "信号", "什么时候", "买点", "卖点"],
    "标的筛选": ["标的", "叙事", "项目", "公司", "赛道", "筛选", "龙头", "市值",
                 "估值", "护城河", "垄断", "建仓", "买什么", "哪个币", "选股"],
    "识别证伪": ["刷量", "机器人", "老鼠仓", "假", "噪音", "验证", "核实", "区分",
                 "骗", "陷阱", "翻单", "异常", "真的吗", "可信", "FUD", "撸毛", "老鼠"],
    "执行纪律": ["纪律", "规则", "写死", "复盘", "心态", "情绪", "执行", "计划",
                 "一致性", "记录", "抽离", "止盈", "拿住", "改主意"],
    "信息工具": ["数据", "实盘", "API", "工具", "指标", "监控", "盘口", "链上",
                 "查询", "观察", "在哪看", "怎么查", "数据源"],
}

QUESTION_SYS = """你是交易问题的分类器。把用户问题归到下列类型，可以多选，但最多 2 个。

{menu}

输出 JSON，不要解释：
{{"types": ["类型名"], "scenario": "场景id 或 none", "why": "一句话（不超过 25 字）"}}

判断依据：
- 该不该做、仓位多大、杠杆几倍、止损怎么设 → 风控仓位
- 什么时候买/卖、等什么信号、什么周期 → 择时周期
- 哪个币/项目/公司值得做、怎么选 → 标的筛选
- 这是不是真的、有没有猫腻、数据可不可信 → 识别证伪
- 怎么执行、怎么坚持、怎么复盘、心态 → 执行纪律
- 看哪些数据、在哪查、用什么工具 → 信息工具
"""


def question(situation, site, allow_llm=True):
    """问题 → 经验类型。返回 {"types": [...], "scenario": ..., "method": ...}"""
    kw_hits = {}
    for t, kws in TYPES.items():
        _, _, n = _kw_score(kws, situation)
        if n:
            kw_hits[t] = n

    # 顺带判一下是否落在某个事件场景上（供前端提示"这题更适合用预案卡"）
    scores, _ = event_scores(situation)
    top_sc = max(scores.items(), key=lambda x: x[1]) if scores else ("", 0)
    scenario = top_sc[0] if top_sc[1] > 0 else None

    ranked_types = [t for t, _ in sorted(kw_hits.items(), key=lambda x: -x[1])[:2]]

    # 关键词够明显就不用调模型：命中 ≥2 个词且领先第二名
    if kw_hits:
        top = sorted(kw_hits.items(), key=lambda x: -x[1])[:2]
        if top[0][1] >= 2 and (len(top) == 1 or top[0][1] > top[1][1]):
            return {"types": [t for t, _ in top], "scenario": scenario,
                    "method": "keyword", "why": ""}

    if not allow_llm:
        return {"types": ranked_types, "scenario": scenario, "method": "keyword", "why": ""}

    menu = "\n".join("- %s：%s" % (t, "、".join(kws[:6])) for t, kws in TYPES.items())
    j, err = _ask_json(QUESTION_SYS.format(menu=menu), "【问题】\n%s" % situation, max_tokens=800)
    if not j:
        return {"types": ranked_types, "scenario": scenario,
                "method": "fallback", "why": "", "llm_parse_error": err}

    types = [t for t in (j.get("types") or []) if t in TYPES][:2] or ranked_types
    sc = j.get("scenario")
    return {"types": types,
            "scenario": sc if sc and sc != "none" else scenario,
            "method": "llm", "why": j.get("why") or ""}


# ------------------------------------------------------------------ 挑人

def _profile_path(site):
    return os.path.join(site, "_kol_profile.json")


def classify_exp(exp):
    """把一条经验归到类型（取命中最多的那个）。"""
    blob = " ".join(str(exp.get(k) or "") for k in ("trigger", "action", "rationale", "boundary"))
    best, bn = None, 0
    for t, kws in TYPES.items():
        n = sum(1 for k in kws if k in blob)
        if n > bn:
            best, bn = t, n
    return best or "其他"


def build_profiles(site, force=False):
    """离线算每位博主的经验类型分布，落盘复用。"""
    import persona
    cp = _profile_path(site)
    if not force and os.path.isfile(cp):
        try:
            d = json.load(open(cp, encoding="utf-8"))
            if d.get("n"):
                return d
        except Exception:
            pass

    out = {}
    for slug in persona.list_all(site):
        f = os.path.join(site, slug, "data", "experiences.json")
        if not os.path.isfile(f):
            continue
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception:
            continue
        exps = d.get("experiences") or []
        b = {}
        for e in exps:
            t = classify_exp(e)
            b[t] = b.get(t, 0) + 1
        out[slug] = {"name": d.get("name"), "handle": d.get("handle"),
                     "n": len(exps), "types": b}

    blob = {"built_at": int(time.time()), "n": len(out), "kols": out}
    try:
        with open(cp, "w", encoding="utf-8") as f:
            json.dump(blob, f, ensure_ascii=False, indent=1)
    except OSError:
        pass
    return blob


def pick(site, types, n=4, exclude=(), hard_cap=None):
    """按类型挑最对口的 n 位博主。

    打分 = 该类型下的经验数 + 0.3 × 经验总数（同类型下经验多的更可信）。

    **保底规则**：某类型命中的人很少时（稀有能力，比如识别证伪全库只有 5 人），
    按分数取前 N 会把最该被问的人挤掉 —— 所以该类型的人全部纳入。
    """
    prof = build_profiles(site)["kols"]
    scored = []
    for slug, p in prof.items():
        if slug in exclude:
            continue
        hits = sum(p["types"].get(t, 0) for t in types) if types else 0
        scored.append((hits + 0.3 * p["n"], hits, slug, p))
    scored.sort(key=lambda x: (-x[0], -x[1]))

    picked, seen = [], set()
    for score, hits, slug, p in scored:
        if slug in seen:
            continue
        seen.add(slug)
        picked.append({"slug": slug, "name": p["name"], "handle": p["handle"],
                       "score": round(score, 1),
                       "type_hits": {t: p["types"].get(t, 0) for t in types},
                       "n_exp": p["n"]})
        if len(picked) >= n:
            break

    for t in types:
        holders = [(sl, pp) for _, _, sl, pp in scored if pp["types"].get(t, 0) > 0]
        holders.sort(key=lambda x: -x[1]["types"][t])
        have = [p for p in picked if p["type_hits"].get(t, 0) > 0]
        for slug, pp in holders:
            if len(have) >= len(holders):
                break
            if slug in seen:
                continue
            seen.add(slug)
            added = {"slug": slug, "name": pp["name"], "handle": pp["handle"],
                     "score": round(0.3 * pp["n"], 1),
                     "type_hits": {t2: pp["types"].get(t2, 0) for t2 in types},
                     "n_exp": pp["n"], "added_for": t}
            picked.append(added)
            have.append(added)
    return picked[:hard_cap or (n + 2)]


def pick_by_retrieval(retriever, question_text, max_kol=5):
    """不看经验画像，直接按"谁的语料最贴题"挑人（分诊不可用时的回退）。"""
    hits = retriever.search(question_text, k=40)
    best = {}
    for h in hits:
        s = h["author"]
        if s not in best or h["score"] > best[s]:
            best[s] = h["score"]
    return [s for s, _ in sorted(best.items(), key=lambda x: -x[1])[:max_kol]]


def triage(situation, site, n=4, allow_llm=True):
    """完整分诊：判类型 → 挑人。"""
    c = question(situation, site, allow_llm=allow_llm)
    picked = pick(site, c["types"], n=n)
    return {"question": situation, "types": c["types"], "scenario": c.get("scenario"),
            "method": c["method"], "why": c.get("why"), "picked": picked,
            "coverage": {t: sum(p["type_hits"].get(t, 0) for p in picked) for t in c["types"]}}


# 兼容旧名（router.route / triage.classify）
route = event
classify = question
