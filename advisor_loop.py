# -*- coding: utf-8 -*-
"""带检查点的推演循环。

## 为什么原来那套不够

原来是三段式：规划工具 → 执行一次 → 作答。问题在于**工具结果没有反过来影响
"还要不要再查"**。实测过：模型规划了 market_quote + funding + liquidations，
拿到结果后如果发现"资金费率数据缺失"或"查出来是另一个币"，它只能硬着头皮作答，
不能再去查一次。

真实场景需要的���是：经验要落地 → 缺什么 → 去查 → 查到了够不够 → 不够再查
→ 确实查不到就转成"要你补什么"。

## 这个循环怎么控制

不靠模型自己说"够了"（本地模型对"是否收敛"的判断不稳，容易提前收手或无限循环）。
改��**代码侧判定**，模型只负责回答两个问题：

1. `need_more`：还要查什么、为什么（或者"够了"）
2. `enough`：查到的这些够不够支撑给建议

停止条件（任一满足即停）：
- 模型说够了，且没有待查项
- 轮次用尽（默认 3 轮，防止无限循环）
- 连续一轮没有新工具被调用（说明它在原地打转）
- 工具全部失败（查不到 → 转成向用户要信息）

## 和自由 ReAct 的区别

自由 ReAct 是"模型每步自己决定调什么、观察什么、再想什么"，工具协议由模型自由生成。
这里工具调用是**受控的一步一问答**：每一轮模型只输出 JSON，代码解析、校验、去重、执行，
再把结果回填。模型不能自由构造参数以外的任何东西。

这样既有"结果影响下一步"的能力，又不需要模型维护一个长循环状态。
"""
import json
import re

import experience
import tools as toolmod

MAX_ROUNDS = 3           # 最多查 3 轮
MAX_CALLS_PER_ROUND = 2  # 每轮最多调 2 个工具
MAX_TOTAL_CALLS = 6      # 全程最多 6 次工具调用


# ------------------------------------------------------------------ 提示词

PLAN_SYS = """你是交易研究助手。你面前有一个正在发生的局面，你要**先把事实查清楚**，再给建议。

【可用工具】
{tool_list}

【规则】
1. 只输出 JSON，不要任何解释：
{{"need_more": true/false,
  "tools": [{{"name": "工具名", "args": {{...}}}}],
  "why": "为什么还要查这些（不超过 30 字）",
  "sufficient": true/false,
  "missing": "如果 sufficient=false，缺的是什么（不超过 40 字）"}}
2. need_more=true 时 tools 最多 2 个。参数里的 symbol 用 USDT 交易对（如 BTCUSDT、ETHUSDT）。
3. 什么时候 need_more：
   - 经验条目要落地，但缺关键事实（价格、费率、持仓量、强平笔数）→ 去查
   - 上一轮查回来的数据不对口（比如局面说的是 USDT 现货，查的却是别的币）→ 换参数重查
   - 上一轮有工具失败 → 换一个能查到的工具
4. 什么时候 need_more=false：
   - 事实已经够支撑经验落地 → sufficient=true
   - 剩下的缺口工具查不到（需要你的账户、成交记录、链上私钥等）→ sufficient=false，missing 写清楚缺什么
5. 局面里已经给了具体数字、且工具不会增加判断的，就不要查。
6. 参数不确定时宁可少调一个，不要瞎调。

【经验条目（离线从他的资料抽出来的）】
{exp_block}

【新情况】
{situation}

【用户补充的信息】
{info}
"""

ANSWER_SYS = """你是「{name} {handle}」的经验代理。你手里有他本人的经验条目，以及查到的实时事实。

【他的经验条目（离线从他的资料抽出来的）】
{exp_block}

【新情况】
{situation}

【用户补充的信息】
{info}

【查到的实时事实（工具返回，带时间戳）】
{facts}

【查证过程】
{trace}

【输出】严格 JSON：
{{
 "verdict": "他的经验能覆盖 / 部分覆盖 / 不覆盖",
 "advice": [
   {{"action": "他会建议我做的事",
    "basis": "依据哪条经验（编号 + 他的原话）",
    "derived": true/false,
    "condition": "触发条件（局面/事实里的哪个具体数据对应上了）",
    "caveat": "什么情况下这条不适用",
    "uses_fact": "引用了哪条查到的数据（写具体数字，如 资金费率 0.007%）"}}
 ],
 "questions": ["还需要我补充什么（要具体、要可查证）"],
 "unknown": "他的经验里完全没覆盖的部分"
}}

铁律：
- 只能基于【经验条目】推演，不许用你自己的交易知识；
- 【查到的实时事实】里的数字可以直接引用，但要说清是哪来的、什么时候的；
- derived=false = 他原话里直接说过的；true = 你按他经验推的；
- 每条 advice 要能指回具体经验条目编号；
- 事实与经验冲突时，明说冲突，不要强行调和；
- **工具查询失败或没有数据，不能作为判定「不覆盖」的理由**：这只说明"没法核实"，
  不说明"他的经验不适用"。这种情况应基于经验给出**条件性建议**（若 A 成立则按经验做 X，
  若 B 成立则换 Y），并在 questions 里写明要先核实什么；
- verdict 用「部分覆盖」表达"经验有、但当下的关键数据没核实到"；只有经验本身不涉及这类局面才写「不覆盖」；
- 如果查证过程中有工具失败或数据缺口，questions 里必须写明缺什么、为什么必须由用户提供；
- advice 最多 3 条，每条 action ≤ 60 字；questions 最多 3 条；
- 不给投资建议式大道理，只给"他会怎么做"。"""


# ------------------------------------------------------------------ 工具

def _parse(raw):
    txt = re.sub(r"^```(?:json)?|```$", "", (raw or "").strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def _facts_text(facts):
    if not facts:
        return "（未查到任何实时数据）"
    lines = []
    for f in facts:
        if f.get("error"):
            lines.append("- %s 查询失败：%s" % (f.get("tool"), f.get("error")))
            continue
        # 查到了但没有数据，是有效结论（这个标的没强平/无费率），不是故障
        if f.get("empty"):
            lines.append("- %s：%s" % (f.get("tool"), f.get("note") or "无数据"))
            continue
        body = {k: v for k, v in f.items() if k not in ("tool", "as_of", "_call")}
        ts = f.get("as_of")
        stamp = time_str(ts) if ts else ""
        lines.append("- %s（%s）：%s" % (f.get("tool"), stamp,
                                        json.dumps(body, ensure_ascii=False)[:600]))
    return "\n".join(lines)


def time_str(ts):
    import time
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(ts)))
    except Exception:
        return ""


def run_tools(calls):
    """并发执行一批工具调用。"""
    from concurrent.futures import ThreadPoolExecutor
    if not calls:
        return []

    def one(c):
        r = toolmod.call(c["name"], c["args"])
        r["_call"] = c
        return r

    with ThreadPoolExecutor(max_workers=min(3, len(calls))) as ex:
        return list(ex.map(one, calls))


def _normalize_calls(raw_calls, tried):
    """把模型给的一批调用收拾干净：去重、过滤非法、剔除已查过的。

    "已查过"这里只按 (工具名, 关键参数) 粗粒度去重——同一个工具换个 symbol
    是有意义的重查，但同一个参数查两遍就是浪费。
    """
    out = []
    for t in (raw_calls or [])[:MAX_CALLS_PER_ROUND]:
        name = str(t.get("name") or "")
        if name not in toolmod.TOOLS:
            continue
        args = t.get("args") or {}
        if not isinstance(args, dict):
            args = {}
        sig = (name, str(args.get("symbol") or args.get("ids") or args.get("instId") or ""))
        if sig in tried:
            continue
        tried.add(sig)
        out.append({"name": name, "args": args})
    return out


# ------------------------------------------------------------------ 局面复杂度

_LEVER_KW = ("杠杆", "合约", "永续", "爆仓", "清算", "强平", "adl", "插针", "资金费率", "基差")
_EVENT_KW = ("脱锚", "暴雷", "挤兑", "暂停提现", "闪崩", "黑天鹅", "清算", "插针",
             "加息", "被黑", "跑路", "暂停", "破产")
_SPOT_KW = ("无杠杆", "没杠杆", "不带杠杆", "现货", "没开合约", "没有合约")
_UNSURE_KW = ("怀疑", "不确定", "是不是", "可能", "据说", "听说", "大概", "疑似", "会不会")


def complexity(situation, info=""):
    """估局面复杂度，决定给几轮查证预算。

    依据是可从文本观察到的信号，不让模型猜（它猜"这题难不难"很不准）。
    返回的是**上限**而不是必须跑满：循环里模型说够了随时会提前退出。
    """
    text = ((situation or "") + " " + (info or "")).lower()
    low = text
    reasons = []
    score = 0

    # "无杠杆""没开合约"里的"杠杆/合约"是否定，不能算有杠杆
    negated = any(k in low for k in _SPOT_KW)
    has_risk = any(k in low for k in ("爆仓", "清算", "强平", "adl", "插针"))
    has_lever = any(k in low for k in _LEVER_KW)

    if has_risk:
        score += 2
        reasons.append("涉及清算风险，需要多维数据核实")
    elif has_lever and not negated:
        score += 1
        reasons.append("涉及杠杆仓位")

    if any(k in low for k in _EVENT_KW):
        score += 2
        reasons.append("市场事件，需要确认影响范围")

    if has_risk and "现货" in low:
        score += 1
        reasons.append("现货与清算风险并存，需核实口径")

    if any(k in low for k in _UNSURE_KW):
        score += 2
        reasons.append("局面判断本身不确定，需要核实")

    # 一个数字都没有 → 连价格/规模都不清楚（0.87 这种小数也算有价格，别误判）
    if not re.search(r"\d", text):
        score += 1
        reasons.append("缺关键数字（价格/规模）")

    # 没提成本/仓位/持仓 → 无法判断这条经验是否适用
    if not re.search(r"成本|仓位|持仓|建仓|买入价|开仓", text):
        score += 1
        reasons.append("缺持仓信息")

    tickers = set(re.findall(r"\b[A-Z]{2,6}\b", (situation or "") + " " + (info or "")))
    if len(tickers) >= 3:
        score += 1
        reasons.append("涉及多个标的")

    if len(text) > 80:
        score += 1
        reasons.append("描述较长，可能有多个问题")

    if score <= 0:
        level, rounds = "低", 1
    elif score <= 2:
        level, rounds = "中", 2
    else:
        level, rounds = "高", MAX_ROUNDS
    return {"level": level, "score": score, "max_rounds": rounds,
            "reasons": reasons or ["局面清晰，一次查证足够"]}


# ------------------------------------------------------------------ 经验重匹配

def _facts_digest(facts):
    """把已查到的事实压成关键词，用来重新匹配经验。

    经验匹配走的是文本检索，数字帮不上忙，有用的是「查到了什么性质的东西」：
    强平、持仓量骤降、负费率、多头拥挤……这些词会直接改变该匹配哪条经验。
    """
    bits = []
    for f in facts:
        if f.get("error"):
            continue
        t = f.get("tool")

        if t == "market_quote" and f.get("quotes"):
            chg = f["quotes"][0].get("chg24h_pct")
            if chg is not None:
                bits.append("价格暴跌" if chg <= -8 else ("价格下跌" if chg < 0 else "价格上涨"))

        elif t == "liquidations":
            n = f.get("n") or len(f.get("records") or [])
            sides = {r.get("posSide") for r in (f.get("records") or [])}
            if n == 0:
                bits.append("没有强平")
            else:
                bits.append("连环强平" if n >= 20 else "少量强平")
                if sides == {"long"}:
                    bits.append("多头被强平")
                elif sides == {"short"}:
                    bits.append("空头被强平")

        elif t in ("open_interest_hist", "open_interest"):
            recs = f.get("records")
            if recs and len(recs) >= 2:
                try:
                    first, last = float(recs[0]["oi"]), float(recs[-1]["oi"])
                    d = (last - first) / first if first else 0
                    bits.append("持仓量骤降" if d <= -0.03 else
                                ("持仓量下降" if d < -0.005 else "持仓量平稳"))
                except (KeyError, TypeError, ValueError):
                    pass
            elif f.get("okx", {}).get("oi"):
                bits.append("持仓量")

        elif t in ("funding", "basis"):
            rate = (f.get("binance") or {}).get("fundingRatePct")
            if rate is None:
                rate = (f.get("okx") or {}).get("fundingRatePct")
            if rate is None and f.get("last_funding_rate") is not None:
                rate = f["last_funding_rate"] * 100
            if rate is not None:
                bits.append("资金费率为负" if rate < 0 else "资金费率为正")
            bp = f.get("basis_pct", (f.get("binance") or {}).get("basisPct"))
            if bp is not None and bp < 0:
                bits.append("负基差")

        elif t == "long_short_ratio" and f.get("records"):
            try:
                lp = float(f["records"][0]["long_pct"])
                bits.append("多头拥挤" if lp >= 70 else ("空头拥挤" if lp <= 30 else "多空均衡"))
            except (KeyError, TypeError, ValueError):
                pass

        elif t == "funding_history" and f.get("records"):
            rates = [x.get("rate_pct") for x in f["records"] if x.get("rate_pct") is not None]
            if rates:
                bits.append("费率由正转负" if rates[0] > 0 and rates[-1] < 0 else "费率持续")

    return " ".join(dict.fromkeys(bits))


def _exp_identity(e):
    return ((e.get("trigger") or "")[:40], (e.get("action") or "")[:40])


def _merge_exps(new, old, cap):
    """新匹配的排前面，旧的补位；按 (局面, 动作) 去重。

    **保留旧条目的原始分数**：首轮用局面文本匹配出来的分数是"这条经验
    与用户描述的局面有多像"，这是主信号。后面的重匹配是把「局面 + 已查到的
    事实」拼在一起再检索一次，事实词（价格下跌/少量强平/资金费率为负）
    会把一些跟局面无关的经验也带上来——比如"连续盈利后扩大消费"里有
    "盈利"，配上事实里的"价格下跌"就能拿 2 分，挤掉真正该用的那条。

    所以合并时取**两轮分数的较大值**，不覆盖。事实只能加分不能减分，
    这样重匹配的作用是"在原本就相关的经验之间重新排序"，而不是
    "把不相关的经验换进来"。
    """
    seen, out = set(), []
    old_by_key = {}
    for e in old:
        old_by_key[_exp_identity(e)] = e

    for e in list(new) + list(old):
        k = _exp_identity(e)
        if k in seen:
            continue
        seen.add(k)
        prev = old_by_key.get(k)
        if prev is not None:
            # 保留较高的分数（局面匹配的分更可信）
            e = dict(e)
            e["match_score"] = max(e.get("match_score") or 0, prev.get("match_score") or 0)
        out.append(e)
        if len(out) >= cap:
            break
    old_keys = set(old_by_key)
    added = [e for e in out if _exp_identity(e) not in old_keys]
    return out, added


def _rel_label(sc):
    if sc >= 2.0:
        return "强相关"
    if sc >= 0.8:
        return "中等相关"
    if sc > 0:
        return "弱相关"
    return "无直接关联"


def _exp_block(matched):
    """渲染经验条目，并标出每条与当前局面的相关度。

    相关度必须显式告诉模型：匹配分数为 0 的条目仍然可能是他的一般原则，
    但模型得知道"这条不是为这个局面写的"，否则会硬套。
    """
    if not matched:
        return "（没有找到可用的经验条目）"

    scores = [e.get("match_score") or 0 for e in matched]
    head = ""
    if max(scores) < 0.8:
        head = ("【注意】下面这些经验与当前局面**没有直接对应关系**，只是他的一般原则。"
                "若不能明确对应，请在 verdict 里写「不覆盖」并向用户说明缺什么，不要硬套。\n\n")

    lines = []
    for i, e in enumerate(matched, 1):
        bits = []
        tag = _rel_label(e.get("match_score") or 0)
        bits.append("（%s）" % tag)
        scope = e.get("scope") or "general"
        if scope != "general" and e.get("scenario_name"):
            bits.append("（来自 %s 场景的预案）" % e["scenario_name"])
        for k, label in (("trigger", "局面"), ("action", "他会"), ("rationale", "依据"),
                         ("boundary", "不适用"), ("source", "出处")):
            if e.get(k):
                bits.append("%s：%s" % (label, e[k]))
        lines.append("%d. %s" % (i, "；".join(bits)))
    return head + "\n".join(lines)


# ------------------------------------------------------------------ 主循环

def advise(site, slug, situation, info=None, n_exp=8, use_tools=True,
           trace=False, max_rounds=None):
    # max_rounds=None 表示按局面复杂度自动给；显式传值则覆盖（调试用）
    import llm
    import persona

    prof = persona.build(site, slug)
    exps = experience.get(site, slug)
    rows = exps.get("experiences") or []
    if not rows:
        return {"slug": slug, "name": prof["name"], "handle": prof["handle"],
                "verdict": "不覆盖", "advice": [], "questions": [],
                "unknown": "经验条目还没抽出来。",
                "n_exp": 0, "facts": [], "tool_calls": [], "rounds": []}

    # 轮次预算按局面复杂度给（这是上限，模型说够了随时提前退出）
    cx = complexity(situation, info)
    if max_rounds is None:
        max_rounds = cx["max_rounds"]

    # 首轮经验只用局面文本匹配；之后每轮用「局面 + 已查到的事实」重新匹配——
    # 查回来的事实会改变"这是什么局面"，经验也要跟着换。
    matched = experience.all_of(site, slug, situation, k=n_exp) or rows[:n_exp]

    facts = []
    rounds = []
    tried = set()
    total_calls = 0
    stop_reason = "max-rounds" if use_tools else "no-tools"

    for rnd in range(1, (max_rounds if use_tools else 0) + 1):
        # --- 重匹配经验：把上一轮查到的事实性质拼进检索式 ---
        added = []
        prev_top = (matched[0].get("trigger") or "")[:40] if matched else ""
        if rnd > 1 and facts:
            digest = _facts_digest(facts)
            if digest:
                # 局面与事实分开传，不拼成一段文本——见 experience.match 的说明。
                fresh = experience.all_of(site, slug, situation, k=n_exp, facts=digest) or []
                matched, added = _merge_exps(fresh, matched, n_exp)

        exp_block = _exp_block(matched)

        # --- 本轮：判断还要查什么 ---
        raw = llm.chat([
            {"role": "system", "content": PLAN_SYS.format(
                tool_list=toolmod.describe(), exp_block=exp_block,
                situation=situation, info=(info or "（用户没提供）"))},
            {"role": "user", "content": "【第 %d 轮】上一轮查到的：\n%s\n\n【新情况】\n%s"
                                        % (rnd, _facts_text(facts), situation)},
        ], max_tokens=1600, temperature=0.0, internal=True)

        data = _parse(raw) or {}
        need_more = bool(data.get("need_more"))
        sufficient = bool(data.get("sufficient"))
        missing = str(data.get("missing") or "")
        why = str(data.get("why") or "")

        calls = _normalize_calls(data.get("tools"), tried) if need_more else []
        total_calls += len(calls)
        if total_calls > MAX_TOTAL_CALLS:
            calls = calls[:max(0, MAX_TOTAL_CALLS - (total_calls - len(calls)))]
            total_calls = min(total_calls, MAX_TOTAL_CALLS)

        got = run_tools(calls)
        before = len(facts)
        facts.extend(got)

        rounds.append({
            "round": rnd,
            "need_more": need_more,
            "sufficient": sufficient,
            "why": why,
            "missing": missing,
            "called": [{"name": c["name"], "args": c["args"]} for c in calls],
            "results": [{"tool": f.get("tool"), "ok": not f.get("error"),
                         "error": f.get("error")} for f in got],
            "exp_added": [{"trigger": (e.get("trigger") or "")[:50],
                           "scope": e.get("scope") or "general"} for e in added],
            "n_exp": len(matched),
            # 经验条数常少于配额，集合不会变，但**排序会变**（相关度高的被顶到前面）。
            # 只看"新增"会以为重匹配没生效，所以把首位也记下来。
            "exp_top": (matched[0].get("trigger") or "")[:50] if matched else "",
            "exp_top_changed": bool(matched and (matched[0].get("trigger") or "")[:40] != prev_top),
        })

        # --- 停止判定（代码侧，不交给模型决定） ---
        if not need_more:
            stop_reason = "model-says-enough" if sufficient else "model-says-missing"
            break
        if not calls:
            # 想查但没有有效调用：要么参数非法，要么都在重复 → 再问一轮也没用
            stop_reason = "model-says-enough" if sufficient else "no-valid-call"
            break
        if len(got) == 0 or (all(g.get("error") for g in got) and len(facts) == before):
            # 这一轮没带回任何新东西 → 已经在打转
            stop_reason = "no-progress"
            break
        if all(f.get("error") for f in got):
            stop_reason = "all-tools-failed"
            break
        # 模型自己说"这个工具查不到 / 需要用户提供"——那就是查到底了，
        # 再问几轮也是白问，转成向用户要信息才是对的。
        if _says_unfetchable(missing):
            stop_reason = "gap-needs-user"
            break

    # 查证状态：有多少工具调用真的拿到了数据。让"没法核实"这件事在结果里可见，
    # 而不是混在 verdict 里看不出来。
    ok_calls = sum(1 for f in facts if not f.get("error") and not f.get("empty"))
    all_calls = len(facts)
    if not all_calls:
        verify_status = "no-query"
    elif ok_calls == 0:
        verify_status = "unverified"      # 全都没查到
    elif ok_calls < all_calls:
        verify_status = "partial"
    else:
        verify_status = "verified"

    n_general = sum(1 for e in matched if (e.get("scope") or "general") == "general")
    n_scene = len(matched) - n_general
    exp_block = _exp_block(matched)

    # --- 最后一轮：判断还缺什么（工具查不到的那部分） ---
    gap_note = ""
    if stop_reason in ("model-says-missing", "all-tools-failed", "no-valid-call",
                       "gap-needs-user"):
        raw_gap = llm.chat([
            {"role": "system", "content":
                "只输出 JSON，不要解释："
                '{"questions": ["还需要用户提供什么（要具体、要可查证，最多 3 条）"], '
                '"unknown": "工具查不到的那部分，用一句话说清缺什么"}'},
            {"role": "user", "content":
                "【局面】\n%s\n【已有事实】\n%s\n【经验条目】\n%s\n\n"
                "这些缺口工具查不到（需要用户的账户、成交记录、链上私钥等），"
                "请转成要用户补充的问题。"
                % (situation, _facts_text(facts), exp_block)},
        ], max_tokens=1000, temperature=0.1, internal=True)
        g = _parse(raw_gap) or {}
        gap_note = json.dumps(g, ensure_ascii=False)

    # --- 作答 ---
    trace_text = _trace_text(rounds)
    raw = llm.chat([
        {"role": "system", "content": ANSWER_SYS.format(
            name=prof["name"], handle=prof["handle"], exp_block=exp_block,
            situation=situation, info=(info or "（用户没提供）"),
            facts=_facts_text(facts), trace=trace_text)},
        {"role": "user", "content": "【新情况】\n%s" % situation},
    ], max_tokens=4000, temperature=0.2, internal=True)

    data = _parse(raw) or _salvage(raw) or {}

    # 引用校验：统一走 cite.audit_keys（缺失 / 串库分开报）
    import cite as cite_mod
    index = cite_mod.build_index(site)
    all_keys = [k for e in matched for k in (e.get("cite_keys") or [])]
    audit = cite_mod.audit_keys(slug, all_keys, index)

    out = {
        "slug": slug, "name": prof["name"], "handle": prof["handle"],
        "verdict": data.get("verdict") or "部分覆盖",
        "advice": data.get("advice") or [],
        "questions": data.get("questions") or [],
        "unknown": data.get("unknown") or "",
        "n_exp": len(matched), "n_exp_total": len(rows),
        "n_general": n_general, "n_scene": n_scene,
        "tool_calls": [{"name": c["name"], "args": c["args"]}
                       for r in rounds for c in r["called"]],
        "tool_why": rounds[-1]["why"] if rounds else "",
        "facts": facts,
        "rounds": rounds,
        "n_rounds": len(rounds),
        "complexity": cx,
        "verify_status": verify_status,
        "facts_ok": ok_calls, "facts_total": all_calls,
        "stop_reason": stop_reason,
        "cite_audit": audit,
        "exps_used": [{"i": i, "trigger": e.get("trigger"), "source": e.get("source"),
                       "scope": e.get("scope") or "general",
                       "scenario": e.get("scenario"),
                       "match_score": e.get("match_score") or 0,
                       "cite_keys": e.get("cite_keys") or []}
                      for i, e in enumerate(matched, 1)],
    }
    if trace:
        out["raw"] = (raw or "")[:1200]
        out["gap_note"] = gap_note
    return out


def _says_unfetchable(text):
    """模型是否在说"这个查不到，得靠用户提供"。"""
    t = (text or "").lower()
    for kw in ("查不到", "工具无法", "工具查不到", "无法查", "需要用户提供", "只能由用户",
               "查不了", "不可得", "拿不到", "需要账户", "需要你提供", "工具不能"):
        if kw in t:
            return True
    return False


def _trace_text(rounds):
    """把查证过程写成给人看的说明，让答案能解释"我查了什么、为什么信它"。"""
    if not rounds:
        return "（未做查证）"
    lines = []
    for r in rounds:
        if r["called"]:
            names = "、".join(c["name"] for c in r["called"])
            lines.append("第%d轮：查了 %s（%s）" % (r["round"], names, r["why"] or ""))
            for res in r["results"]:
                if not res["ok"]:
                    lines.append("    %s 查询失败：%s" % (res["tool"], res["error"]))
        else:
            lines.append("第%d轮：判定不用再查（%s）" % (r["round"], r["why"] or ""))
        if r.get("missing"):
            lines.append("    仍缺：%s" % r["missing"])
    return "\n".join(lines)


def _salvage(raw):
    """模型返回被截断时的抢救：逐字段抠。"""
    out = {}
    txt = raw or ""
    m = re.search(r'"verdict"\s*:\s*"([^"]*)"', txt)
    if m:
        out["verdict"] = m.group(1)
    mm = re.search(r'"advice"\s*:\s*\[(.*?)\](?:,|\})', txt, re.S)
    if mm:
        items = []
        for seg in re.findall(r'\{(?:[^{}]|\{[^{}]*\})*\}', mm.group(1)):
            a = re.search(r'"action"\s*:\s*"([^"]*)"', seg)
            b = re.search(r'"basis"\s*:\s*"([^"]*)"', seg)
            if a:
                items.append({"action": a.group(1), "basis": b.group(1) if b else "",
                              "derived": True, "condition": "", "caveat": "", "uses_fact": ""})
        if items:
            out["advice"] = items
    q = re.search(r'"questions"\s*:\s*\[(.*?)\](?:,|\})', txt, re.S)
    if q:
        out["questions"] = re.findall(r'"([^"]{4,120})"', q.group(1))
    u = re.search(r'"unknown"\s*:\s*"([^"]*)"', txt)
    if u:
        out["unknown"] = u.group(1)
    return out
