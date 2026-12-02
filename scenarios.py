# -*- coding: utf-8 -*-
"""
场景分类（纯数据 + 纯函数）：事件场景的定义与判定。

为什么单独抽出来：
  原来 SCENARIOS 常量放在 playbook.py，而 playbook.py 又要 import experience
  （场景卡生成时复用已有经验的边界），experience.py 又要 import playbook
  （建议层要知道局面落到哪个场景，好把场景经验排前面）。
  两个模块函数内双向 import，能跑但结构是环。

  这里把「场景是什么」「这句话落在哪个场景」这两件纯逻辑抽走，
  experience / playbook / triage 三方都只单向依赖 scenarios，
  环就断了。

  本模块刻意不 import 任何其他业务模块——它是最底层的纯数据层。
"""

# ------------------------------------------------------------------ 场景定义
#
# 每个场景有三组词：
#   markers 决定性标记——单词出现即可定性（"脱锚"、"插针"、"闪崩"、"CPI"）
#   kws     事件名词——明确在讲这件事，但可能与别的场景共现（"提现"、"突破"）
#   sigs    局面信号——用户描述的是**处境**而不是事件名
#          （"暴跌后开始清杠杆"、"针一下"、"资金费率")
#
# 为什么要分三组：原来只有 kws，评测出来场景路由准确率是 0%。
# 因为用户几乎不会说"这是脱锚事件"，他们说的是
# "我的 USDT 好像不值 1 美元了"、"币安提不出来"。
# 只拿事件名词去匹配，现实里一条都判不出来。
#
# 计分：markers 记 2.0（单词即可定性），kws 记 1.0，sigs 记 0.5。
#   markers 是决定性的，所以给最高权重，单独一个就能过阈值；
#   kws 是事件名词，可能与别的场景共现，权重次之；
#   sigs 单个词证据弱，但多个信号叠加也能定性。

SCENARIOS = [
    {"id": "depeg", "name": "稳定币脱锚",
     "markers": ["脱锚", "depeg", "脱钩", "UST", "DAI"],
     "kws": ["挤兑", "usdc", "usdt", "稳定币"],
     "sigs": ["锚定", "挂钩", "面值", "偏离", "平价", "赎回", "换回", "兑不出",
              "兑不回来", "不值1", "不值 1", "跌破1", "稳定币价格", "算法稳定币",
              "抵押不足", "储备不足", "1美元", "一美元", "usdt", "usdc",
              "法定货币", "法币"],
     "desc": "某个稳定币或法币通道出现脱锚、挤兑，市场恐慌抛售"},
    {"id": "exchange", "name": "交易所暴雷",
     "markers": ["暴雷", "FTX", "暂停提现", "暂停充币", "跑路", "倒闭"],
     "kws": ["提币", "紧急提现", "大额提现", "提不出来", "转不出来", "取不出"],
     "sigs": ["交易所", "提现", "提不出", "转出", "转不出", "冻结",
              "客服", "黑客", "被黑", "盗", "挪用", "充币", "余额", "平台的币",
              "资产被盗", "无法提现", "提不出来", "平台问题", "维保"],
     "desc": "中心化交易所出现偿付危机、暂停提币或暴雷"},
    {"id": "liquidation", "name": "插针与连环清算",
     "markers": ["插针", "强平", "爆仓", "猎杀", "连环清算"],
     "kws": ["清算", "穿仓", "爆了", "被爆", "爆仓了", "插了一根针"],
     "sigs": ["被平", "保证金", "连环", "多杀多", "空杀空", "深度",
              "流动性", "平仓", "逐仓", "全仓", "连环爆", "穿了",
              "插针行情", "针一下", "插了一针", "插了一根", "向下扎",
              "扎了", "长影线", "那根针", "一根针", "针直接", "插下去",
              "反复插针", "大阴线", "穿仓了", "爆了仓", "保证金快",
              "保证金被", "被吃光", "快没了", "平掉", "平仓", "扛不住",
              "要爆", "要平"],
     "desc": "价格瞬间插针触发大规模强平，流动性被猎杀"},
    {"id": "macro", "name": "宏观冲击（加息/数据超预期）",
     "markers": ["加息", "降息", "日本央行", "非农", "CPI", "PPI", "缩表",
                 "美联储", "利率决议", "点阵图"],
     "kws": ["议息", "关税", "通胀", "降准", "公布", "超预期", "不及预期",
             "GDP", "就业数据", "经济数据"],
     "sigs": ["数据", "预期", "利率", "宏观", "流动性收紧", "即将公布",
              "公布之前", "公布前夕", "议息会议", "经济", "通胀数据"],
     "desc": "央行意外加息或宏观数据大幅超预期，引发跨市场去杠杆"},
    {"id": "etf", "name": "ETF / 机构进场",
     "markers": ["ETF", "灰度", "贝莱德", "GBTC", "13F"],
     "kws": ["合规", "机构", "净流入", "净流出", "持仓报告", "申购"],
     "sigs": ["持仓", "流入", "流出", "批准", "通过", "配置盘", "规模",
              "资金流入", "现货市场", "发行", "增持", "减持", "机构资金",
              "配置", "大资金", "配置盘"],
     "desc": "ETF 通过或机构大举进场，带来结构性资金流入"},
    {"id": "breakout", "name": "主升浪启动",
     "markers": ["主升浪", "主升", "右侧突破"],
     "kws": ["突破", "加速", "单边", "创新高", "新高", "突破位", "刚突破",
             "二段主升", "二段", "前高", "箱体"],
     "sigs": ["横盘", "震荡", "收敛", "均线", "站上", "起来", "启动",
              "放量", "整理", "底部", "回踩", "量能", "缩量", "第一波",
              "刚走出来", "起来一段", "涨完了", "第一波涨完", "回调",
              "憋了", "憋了半年", "终于突破", "往上走"],
     "desc": "长期震荡后出现右侧突破，进入单边加速段"},
    {"id": "crash", "name": "黑天鹅闪崩",
     "markers": ["黑天鹅", "闪崩", "崩盘", "血洗", "瀑布式"],
     "kws": ["暴跌", "腰斩", "熔断", "跳水", "一泻千里", "断崖"],
     "sigs": ["崩了", "无预兆", "突发", "意外", "新低", "普跌", "踩踏",
              "清杠杆", "去杠杆", "暴跌了", "大跌", "崩", "自由落体",
              "瀑布", "全线", "崩过一次", "杀杠杆", "杀得很惨", "砸盘",
              "杀得太狠", "被清掉", "清掉", "清了一批", "仓位被清"],
     "desc": "无预兆的突发利空导致全市场闪崩"},
]

SCENARIO_BY_ID = {s["id"]: s for s in SCENARIOS}

# 场景矩阵：17 位博主 × 7 类场景。每个格子代表"某人在这类事件上的预案卡"。
SCENARIO_IDS = [s["id"] for s in SCENARIOS]


# ------------------------------------------------------------------ 词权重

def kw_weight(k):
    """词越具体，判别力越强：'FTX' 比 '清算' 更能定场景。

    与 experience._tok_weight 同源逻辑，但这里只用于场景关键词——
    场景词表是人工维护的短表，长度就是判别力的代理指标。
    """
    if len(k) >= 4:
        return 1.0
    return 0.8 if len(k) == 3 else 0.5


def kw_score(kws, text):
    """返回 (加权分, 命中词, 命中数)。"""
    low = (text or "").lower()
    hits = [k for k in kws if k.lower() in low]
    return round(sum(kw_weight(k) for k in hits), 2), hits, len(hits)


# ------------------------------------------------------------------ 场景判定

# 决定性标记的权重：单词出现即可定性
_W_MARKER = 2.0
# 事件名词的权重（明确指认，但可能与别的场景共现）
_W_KW = 1.0
# 局面信号的权重（单个词证据弱，叠加才够）
_W_SIG = 0.5

# 低于这个加权分认为没货；前两名差距小于 MARGIN 认为模棱两可
MIN_SCORE = 1.5
MARGIN = 0.62

# 建议层用的宽松阈值：命中至少 N 个词就认为「局面落在这一类」
# 场景经验要排到通用经验前面，判错代价大，所以比事件路由更严：
# 事件路由判错会选错卡片，代价是一次多余的 LLM 调用；
# 建议层判错会把不相关的场景经验塞进上下文，代价是模型被误导。
MIN_KW_HITS = 2


def _hit_groups(sc, low):
    """一个场景在文本里命中的三组词。"""
    mh = [k for k in (sc.get("markers") or []) if k.lower() in low]
    kh = [k for k in (sc.get("kws") or []) if k.lower() in low]
    sh = [k for k in (sc.get("sigs") or []) if k.lower() in low]
    return mh, kh, sh


def score_all(text):
    """一句话对所有场景打分。

    返回 (scores, matched)：
      scores   {场景 id: 加权分}
      matched  {场景 id: 命中词列表}

    决定性标记记 2.0，事件名词记 1.0，局面信号记 0.5。
    这样"插针"单词就能定 liquidation（2.0 > 阈值 1.5），
    而"CPI 要公布"直接定 macro，"暴跌后清杠杆"靠信号叠加定 crash。
    """
    low = (text or "").lower()
    scores, matched = {}, {}
    for sc in SCENARIOS:
        mh, kh, sh = _hit_groups(sc, low)
        s = _W_MARKER * len(mh) + _W_KW * len(kh) + _W_SIG * len(sh)
        scores[sc["id"]] = round(s, 2)
        matched[sc["id"]] = mh + kh + sh
    return scores, matched


def best_by_hits(text, min_hits=MIN_KW_HITS, min_score=MIN_SCORE):
    """选场景，用于建议层：判断当前局面属于哪类事件，好把该场景的经验排前面。

    判定用「加权分 ≥ min_score」**或**「命中词数 ≥ min_hits」两者取其一：

    只看命中数会漏掉决定性标记——"我怀疑我的合约要爆仓了"只命中
    liquidation 的 "爆仓" 一个词（1 < 2），路由层能定但建议层绑不上，
    两层对不上。只看加权分又会太松——两个泛信号词就够（1.0 < 1.5 还行，
    但三个就 1.5 过了），所以命中数保留做补充。

    与 score_all 的区别：score_all 给全部场景打分做比较，
    这里要的是一个"够不够格认领"的二值判断。
    """
    low = (text or "").lower()
    scores, _ = score_all(text)
    best, best_n, best_s = None, 0, 0.0
    for sc in SCENARIOS:
        mh, kh, sh = _hit_groups(sc, low)
        n = len(mh) + len(kh) + len(sh)
        if n > best_n:
            best, best_n, best_s = sc, n, scores.get(sc["id"], 0.0)
    if best and (best_n >= min_hits or best_s >= min_score):
        return best, best_n
    return None, best_n


def detect(text):
    """事件文本 → 场景 id（带置信度与歧义标记）。

    与 triage.event 的关键词部分完全一致，搬到这里是为了让三方共用一套
    阈值，避免以后改了 triage 的门槛忘了改建议层的。

    判定条件与 best_by_hits 一致：加权分够 **或** 命中词数够。
    原来这里只看加权分 >=1.5，导致纯信号词的现实说法判不出来
    （"这轮已经杀杠杆杀得很惨了"只命中 crash 的信号词，0.5 分），
    而建议层却能绑上——同一个局面两层给出不同答案。
    """
    scores, matched = score_all(text)
    ranked = sorted(scores.items(), key=lambda x: -x[1])
    top_id, top_score = ranked[0]
    second_id, second_score = ranked[1] if len(ranked) > 1 else ("", 0)

    ambiguous = (top_score > 0 and second_score / max(top_score, 0.01) > MARGIN)
    top_hits = len(matched.get(top_id) or [])
    confident = (top_score >= MIN_SCORE or top_hits >= MIN_KW_HITS) and not ambiguous

    return {
        "scores": dict(ranked),
        "matched": matched,
        "scenario": top_id if confident else None,
        "secondary": second_id if ambiguous else None,
        "confidence": round(min(1.0, top_score / (MIN_SCORE * 2)), 2),
        "ambiguous": ambiguous,
    }


def name_of(sid):
    """场景 id → 中文名；未知 id 返回 None。"""
    sc = SCENARIO_BY_ID.get(sid)
    return sc["name"] if sc else None


def menu():
    """给模型看的场景清单文本。"""
    return "\n".join("- %s：%s" % (s["id"], s["desc"]) for s in SCENARIOS)


def brief():
    """给前端用的精简列表。"""
    return [{"id": s["id"], "name": s["name"], "desc": s["desc"]} for s in SCENARIOS]
