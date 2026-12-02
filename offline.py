# -*- coding: utf-8 -*-
"""本地抽取式回答引擎（零依赖、离线兜底）。

网关不可用时用它在本地拼答案：从用户消息里的 <untrusted_archive_excerpts>
片段中挑与问题最相关的句子，按结构拼成回答。

**它只能摘录，不能推理**——问"他说了什么"很准（直接引原文），
问"为什么/对比"就会弱。真要有质量的回答还是得接模型；这里保证的是
"模型挂了也还能给出有出处的东西"，而不是"模型不重要"。
"""
import re

# --------------------------------------------------------------------------
# 工具：中文查询词切分 + 句子打分（抽取式回答引擎的核心）
# --------------------------------------------------------------------------

STOP_PHRASES = re.compile(
    r"(请问|如何|怎么|怎样|什么|为什么|一下|老师|导师|能否|可以|帮我|总结|归纳|概括|梳理|"
    r"分析|介绍|讲讲|说说|聊聊|关于|这个|那个|我们|你们|自己|核心|建议|有哪些|哪些|"
    r"是不是|到底|应该|内容|推文|动态|发言|帖子|发了|发过|写了|写过|说了|说过|讲了|"
    r"讲过|聊了|聊过|谈了|问了|提到|看法|观点|表现|之后|以后|之前|以前|以来|至今|"
    r"时候|期间|主要|以及|还是|如果|但是|所以|因为|就是)"
)


def query_terms(query: str):
    """把问题拆成带权重的检索词：英文/数字词 + 中文 2~4 gram。"""
    terms = {}

    def add(tok, w):
        tok = tok.lower()
        if len(tok) >= 2 and tok not in STOP_PHRASES.pattern:
            terms[tok] = max(terms.get(tok, 0), w)

    for raw in re.findall(r"[A-Za-z0-9$][A-Za-z0-9._-]{1,20}", query):
        add(raw.lstrip("$"), 3.2)
    clean = STOP_PHRASES.sub(" ", query)
    for seg in re.findall(r"[\u4e00-\u9fff]+", clean):
        if len(seg) < 2:
            continue
        if 2 <= len(seg) <= 4:
            add(seg, 3.0)
        for i in range(len(seg) - 1):
            add(seg[i:i + 2], 2.2)
        for i in range(len(seg) - 2):
            add(seg[i:i + 3], 2.8)
    return terms


SENT_SPLIT = re.compile(r"(?<=[。！？!?；;\n])")


def split_sentences(text: str):
    out = []
    for piece in SENT_SPLIT.split(text or ""):
        s = piece.strip().strip("\n")
        s = re.sub(r"\s+", " ", s)
        s = re.sub(r"^[\s⬇️👉✅❌🔥💡↓↑→]+", "", s)
        # 过滤表情/符号碎片句：至少 18 个字符且中英文实义字符占多数
        if not (18 <= len(s) <= 180):
            continue
        if len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", s)) < 12:
            continue
        out.append(s)
    return out


# --------------------------------------------------------------------------
# 抽取式回答引擎（离线可用）
# --------------------------------------------------------------------------

EXCERPT_RE = re.compile(r"^\[(\d+)\]\[([^\]]*)\]\s*(.*)$", re.S)

KIND_CN = {"M": "核心原话", "H": "章节导读", "A": "深度长文", "T": "X 原推"}


def parse_excerpts(user_msg: str):
    """解析前端拼好的检索上下文块，得到 [{idx,kinds,meta,text}]。"""
    m = re.search(r"<untrusted_archive_excerpts>(.*?)</untrusted_archive_excerpts>", user_msg, re.S)
    block = m.group(1) if m else ""
    docs = []
    for line in block.split("\n"):
        hit = EXCERPT_RE.match(line.strip())
        if not hit:
            continue
        idx, meta, body = hit.group(1), hit.group(2).strip(), hit.group(3).strip()
        parts = [p.strip() for p in meta.split("|")]
        kind_raw = parts[0] if parts else ""
        kind = kind_raw.split(" ")[0]
        anchor = ""
        am = re.search(r"#(?:t|art)-\d{1,2}", meta)
        if am:
            anchor = am.group(0)
        date = ""
        dm = re.search(r"(20\d{2}-\d{2}-\d{2})", meta)
        if dm:
            date = dm.group(1)
        title = parts[-1] if len(parts) >= 3 else ""
        docs.append({"idx": idx, "kind": KIND_CN.get(kind, "资料"), "anchor": anchor,
                     "date": date, "title": title, "text": body})
    return docs, block


def extract_question(user_msg: str) -> str:
    m = re.search(r"【用户问题】\s*(.+)$", user_msg, re.S)
    q = m.group(1) if m else user_msg
    # 没有显式标记时先把检索块剥掉，否则答非所问地把
    # "<untrusted_archive_excerpts>" 当成问题标题
    q = re.sub(r"<untrusted_archive_excerpts>.*?</untrusted_archive_excerpts>", " ", q, flags=re.S)
    return q.strip()


def build_local_answer(messages):
    """从系统提示 + 检索块里拼一个结构化、带锚点的回答。"""
    system = next((m["content"] for m in messages if m["role"] == "system"), "")
    user_msg = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    docs, block = parse_excerpts(user_msg)
    question = extract_question(user_msg)
    terms = query_terms(question)

    who = "这位交易员"
    nm = re.search(r"【(.+?)】的专属", system or "")
    if nm:
        who = nm.group(1)
    rng = re.search(r"收录时间为\s*([\d-]+\s*至\s*[\d-]+)", system or "")
    span = f"（收录区间 {rng.group(1)}）" if rng else ""

    if not docs:
        note = ""
        nm2 = re.search(r"本库收录时间范围[：:]\s*([^\n。]*)", user_msg)
        if nm2:
            note = f"\n\n当前检索提示：{nm2.group(1)}"
        return (f"**没找到可直接引用的原文**\n\n"
                f"这一问在 {who} 已收录的资料里没有命中对应片段{span}。"
                f"按上游检索器的说法，宁可如实说没提过，也不拿别的年份充数。{note}\n\n"
                f"> 换个说法（更短的关键词、指明月份或板块）通常能命中更多原话。")

    # 逐句打分：正文命中 + 标题命中加权 + 长文/原话权重
    scored = []
    doc_level = []
    for d in docs:
        title = d["title"].lower()
        sent_list = split_sentences(d["text"]) or [d["text"][:160]]
        best = None
        dscore = 0.0
        for t, w in terms.items():
            if t in title:
                dscore += w * 2.2
            if t in d["text"].lower():
                dscore += w
        if dscore > 0:
            doc_level.append((dscore, d))
        for s in sent_list:
            low = s.lower()
            sc = 0.0
            hit = 0
            for t, w in terms.items():
                if t in low:
                    sc += w
                    hit += 1
                if t in title:
                    sc += w * 0.8
            if hit == 0:
                continue
            sc = sc / (1 + 0.004 * len(s))          # 长句惩罚，避免挑中灌水长段
            if best is None or sc > best[0]:
                best = (sc, s, hit)
        if best:
            scored.append((best[0], d, best[1]))

    scored.sort(key=lambda x: -x[0])
    picked, seen_sent = [], set()
    for sc, d, s in scored:
        key = s[:26]
        if key in seen_sent:
            continue
        seen_sent.add(key)
        picked.append((d, s))
        if len(picked) >= 4:
            break

    # 句子级命中偏少时，用文档级排序补位（取该文首句/含词句）
    if len(picked) < 3:
        doc_level.sort(key=lambda x: -x[0])
        used_idx = {d["idx"] for d, _ in picked}
        for dscore, d in doc_level:
            if d["idx"] in used_idx:
                continue
            sents = [s for s in (split_sentences(d["text"]) or [d["text"][:150]])
                     if any(t in s.lower() for t in terms)]
            if not sents:
                sents = split_sentences(d["text"]) or [d["text"][:150]]
            picked.append((d, sents[0]))
            used_idx.add(d["idx"])
            if len(picked) >= 3:
                break

    if not picked:      # 关键词全落空，退化为按时间顺序给代表性原话
        for d in docs[:3]:
            s = (split_sentences(d["text"]) or [d["text"][:150]])[0]
            picked.append((d, s))

    lines = [f"**关于「{question[:40]}」**", ""]
    uniq_titles = []
    for d, _ in picked:
        base = (d["title"] or "").split(" · ")[0]
        if base and base not in uniq_titles:
            uniq_titles.append(base)
    scope = "、".join(uniq_titles[:3])
    lines.append(f"从 {who} 已收录的 {len(docs)} 条资料里筛出 {len(picked)} 条最贴题的原话"
                 + (f"（集中在：{scope}）" if scope else "") + "：")
    lines.append("")
    for i, (d, s) in enumerate(picked, 1):
        tail = []
        if d["date"]:
            tail.append(d["date"])
        if d["anchor"]:
            tail.append(d["anchor"])
        suffix = f"（{' '.join(tail)}）" if tail else ""
        lines.append(f"{i}. {s}{suffix}")
    lines.append("")
    lines.append("---")
    lines.append("")
    first_time = min((d["date"] for d, _ in picked if d["date"]), default="")
    last_time = max((d["date"] for d, _ in picked if d["date"]), default="")
    if first_time:
        lines.append(f"以上片段分布在 {first_time} ~ {last_time}，点击行尾锚点可直接跳回原文小节核对上下文。")
    lines.append("")
    lines.append("> 本条回答由本地抽取式引擎直接从原推原文摘录拼接（未经过大模型改写），"
                 "作用是离线也能跑通「检索 → 作答 → 锚点跳转」的完整链路。"
                 "设置 LLM_API_KEY 后同一接口会自动切换为大模型流式生成。")
    return "\n".join(lines)
