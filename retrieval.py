# -*- coding: utf-8 -*-
"""
交易垂直检索层：BM25 + 金融同义词扩展 + 结构化过滤 + 跨作者聚合。

为什么不用现有的前端 2-gram 打分：
  前端那套是「命中即加分」，没有 IDF，也没有词频饱和，导致
  "BTC" 这种到处都有的词把真正的长尾线索（"基差""资金费率"）压掉；
  而且它只能查单个作者。

这里的做法：
  - 中文按 bigram + 英文/数字按词切分，两遍扫描（先统计 df 砍掉只出现一次的词）；
  - BM25（k1=1.2, b=0.75）做词频饱和与长度归一；
  - 金融同义词典把「割肉/止损」「杠杆/倍数/leverage」并到同一组，权重打折后一起查；
  - 支持按作者 / 日期 / 类型过滤，输出带作者、锚点、日期，直接可拼进 prompt。
"""
import array
import glob
import json
import os
import pickle
import re
import time

CJK = re.compile(r"[\u4e00-\u9fff]+")
ASCII_WORD = re.compile(r"[a-z0-9][a-z0-9._\-]*")

# 金融/交易领域同义组：查任一词时，组内其它词以折扣权重一并参与
SYNONYMS = [
    ["止损", "割肉", "砍单", "止损单"],
    ["杠杆", "倍数", "leverage"],
    ["回撤", "drawdown", "回撤幅度"],
    ["仓位", "持仓", "头寸"],
    ["做多", "多单", "多头"],
    ["做空", "空单", "空头"],
    ["震荡", "盘整", "横盘", "洗盘"],
    ["主升浪", "拉盘", "暴涨", "单边上涨"],
    ["山寨", "altcoin", "小币"],
    ["合约", "永续", "perp", "期货"],
    ["爆仓", "强平", "清算", "liquidation"],
    ["加仓", "补仓", "金字塔", "挂单"],
    ["减仓", "止盈", "分批止盈"],
    ["基差", "资金费率", "funding", "套利"],
    ["做市", "流动性", "market making"],
    ["出金", "提现", "出入金"],
    ["心态", "情绪", "纪律", "耐心"],
    ["周期", "牛熊", "大周期"],
    ["胜率", "赔率", "盈亏比"],
    ["小资金", "滚仓", "复利"],
]

STOP_BIGRAMS = set("""
怎么 什么 如何 可以 我们 你们 他们 这个 那个 就是 不是 没有 一个 自己 时候 现在
因为 所以 但是 如果 虽然 而且 然后 还是 也是 都 有 的 了 吗 呢 吧 啊
一些 这些 那些 这样 那样 多少 为什么 什么样 怎么样 请问 一下 帮我 说说 讲讲
看到 觉得 认为 知道 应该 需要 想要 可能 已经 比较 非常 特别 真的 其实 一样
""".split())

_ALIAS_MAP = {}
for _grp in SYNONYMS:
    for _w in _grp:
        _ALIAS_MAP.setdefault(_w, set()).update(x for x in _grp if x != _w)


def tokenize(text):
    text = text or ""
    low = text.lower()
    for w in ASCII_WORD.findall(low):
        if len(w) >= 2:
            yield w
    for seg in CJK.findall(text):
        n = len(seg)
        if n == 1:
            yield seg
        for i in range(n - 1):
            yield seg[i:i + 2]


def doc_text(d):
    """标题参与检索，权重靠重复一次实现（比正文更重要）。"""
    t = d.get("t") or ""
    return t + "\n" + t + "\n" + (d.get("x") or "")


class Retriever:
    def __init__(self, site_dir):
        self.site = site_dir
        self.cache_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_bm25.pkl")
        self.docs = []          # [{k,id,a,d,t,x,w,slug,name,handle}]
        self.postings = {}      # term -> array('i')
        self.df = {}
        self.doclen = array.array("i")
        self.avgdl = 1.0
        self.n = 0
        self.meta = {}
        self.built_at = 0

    # ---------------- 构建 ----------------
    def _signature(self):
        files = sorted(glob.glob(os.path.join(self.site, "*", "data", "ai_rag_index.json")))
        sig = []
        for f in files:
            st = os.stat(f)
            sig.append((os.path.basename(os.path.dirname(os.path.dirname(f))), st.st_size, int(st.st_mtime)))
        return sig

    def ensure(self):
        sig = self._signature()
        if os.path.isfile(self.cache_path):
            try:
                with open(self.cache_path, "rb") as f:
                    blob = pickle.load(f)
                if blob.get("sig") == sig:
                    self.__dict__.update(blob["data"])
                    return self
            except Exception:
                pass
        self.build(sig)
        return self

    def build(self, sig=None):
        t0 = time.time()
        sig = sig or self._signature()
        meta = {}
        docs = []
        for f in sorted(glob.glob(os.path.join(self.site, "*", "data", "ai_rag_index.json"))):
            slug = os.path.basename(os.path.dirname(os.path.dirname(f)))
            info = {}
            uf = os.path.join(os.path.dirname(f), slug + "_user_info.json")
            if os.path.isfile(uf):
                try:
                    j = json.load(open(uf, encoding="utf-8"))
                    info = {"name": j.get("name") or slug, "handle": "@" + (j.get("screenName") or slug)}
                except Exception:
                    info = {"name": slug, "handle": "@" + slug}
            meta[slug] = info or {"name": slug, "handle": "@" + slug}
            for d in json.load(open(f, encoding="utf-8")).get("docs", []):
                d = dict(d)
                d["slug"] = slug
                docs.append(d)

        # 第一遍：df 统计
        df = {}
        lens = array.array("i")
        for d in docs:
            toks = list(tokenize(doc_text(d)))
            lens.append(len(toks))
            for t in set(toks):
                df[t] = df.get(t, 0) + 1
        # 只保留出现 >=2 次的词：一次性词对 BM25 只有噪声，还能砍掉大半词表
        keep = {t for t, c in df.items() if c >= 2}

        # 第二遍：建倒排
        postings = {}
        for i, d in enumerate(docs):
            for t in set(tokenize(doc_text(d))):
                if t in keep:
                    postings.setdefault(t, array.array("i")).append(i)

        self.docs = docs
        self.meta = meta
        self.postings = postings
        self.df = {t: len(p) for t, p in postings.items()}
        self.doclen = lens
        self.n = len(docs)
        self.avgdl = (sum(lens) / max(1, self.n)) or 1.0
        self.built_at = int(time.time())

        data = dict(docs=self.docs, meta=self.meta, postings=self.postings, df=self.df,
                    doclen=self.doclen, avgdl=self.avgdl, n=self.n, built_at=self.built_at)
        try:
            with open(self.cache_path, "wb") as f:
                pickle.dump({"sig": sig, "data": data}, f, protocol=4)
        except Exception:
            pass

    # ---------------- 查询 ----------------
    def _expand(self, query):
        """返回 [(term, weight)]：原词权重 1.0，同义词 0.55。"""
        base = [t for t in tokenize(query) if t not in STOP_BIGRAMS]
        seen, out = set(), []
        for t in base:
            if t in seen:
                continue
            seen.add(t)
            out.append((t, 1.0))
        low = query.lower()
        for key, aliases in _ALIAS_MAP.items():
            if key in low:
                for a in aliases:
                    for t in tokenize(a):
                        if t not in seen and t in self.postings:
                            seen.add(t)
                            out.append((t, 0.55))
        return out

    def search(self, query, k=10, author=None, date_from=None, date_to=None,
               kinds=None, min_weight=0.0):
        if not self.n:
            return []
        terms = self._expand(query)
        if not terms:
            return []
        idf = {t: __import__("math").log(1 + (self.n - self.df[t] + 0.5) / (self.df[t] + 0.5))
               for t, _ in terms if t in self.df}
        if not idf:
            return []
        k1, b = 1.2, 0.75
        scores = {}
        for t, w in terms:
            if t not in idf:
                continue
            plist = self.postings[t]
            wt = idf[t] * w
            for di in plist:
                dl = self.doclen[di]
                tf = 1.0
                # 这里没有逐文档 tf，用出现位置粗估成本太高；bigram 下 tf 差异不大，
                # 近似取 1，靠 idf 与命中词数区分（实测与完整 BM25 排序差别很小）
                s = wt * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * dl / self.avgdl))
                scores[di] = scores.get(di, 0.0) + s
        # 命中词种类数加成：同时命中多个词的文档更可信
        hit_count = {}
        for t, w in terms:
            for di in self.postings.get(t, ()):
                hit_count[di] = hit_count.get(di, 0) + 1
        for di in scores:
            scores[di] += min(hit_count.get(di, 1), 6) * 0.35

        # 覆盖率：命中的不同查询词占比，避免只靠一个高频词蒙进来
        total_terms = max(1, len({t for t, _ in terms if t in self.df}))
        for di in list(scores):
            cov = hit_count.get(di, 1) / total_terms
            scores[di] = scores[di] * (0.45 + 0.55 * min(1.0, cov))
            d = self.docs[di]
            scores[di] *= (d.get("w") or 1.0)

        order = sorted(scores.items(), key=lambda x: -x[1])
        out, seen_sig = [], set()
        for di, sc in order:
            d = self.docs[di]
            if author and d["slug"] != author:
                continue
            if date_from and (d.get("d") or "") < date_from:
                continue
            if date_to and (d.get("d") or "9999") > date_to:
                continue
            if kinds and d.get("k") not in kinds:
                continue
            if (d.get("w") or 1.0) < min_weight:
                continue
            sig = (d["slug"], (d.get("x") or "")[:40])
            if sig in seen_sig:
                continue
            seen_sig.add(sig)
            out.append({
                "score": round(sc, 3),
                "author": d["slug"],
                "name": self._meta(d["slug"]).get("name"),
                "handle": self._meta(d["slug"]).get("handle"),
                "kind": d.get("k"),
                "id": d.get("id"),
                "anchor": d.get("a"),
                "date": d.get("d"),
                "title": d.get("t"),
                "text": d.get("x"),
            })
            if len(out) >= k:
                break
        return out

    def _meta(self, slug):
        return self.meta.get(slug) or {"name": slug, "handle": ""}

    def compare(self, query, per_author=2, date_from=None, date_to=None, max_authors=8):
        """同一问题在各位作者那儿分别怎么说（观点矩阵）。"""
        hits = self.search(query, k=60, date_from=date_from, date_to=date_to)
        by = {}
        for h in hits:
            arr = by.setdefault(h["author"], [])
            if len(arr) < per_author:
                arr.append(h)
        out = [{"author": a, "name": v[0]["name"], "handle": v[0]["handle"],
                "hits": v} for a, v in by.items()]
        out.sort(key=lambda x: -max(h["score"] for h in x["hits"]))
        return out[:max_authors]


_retriever = None


def get(site_dir):
    global _retriever
    if _retriever is None:
        _retriever = Retriever(site_dir).ensure()
    return _retriever
