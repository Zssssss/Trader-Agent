# -*- coding: utf-8 -*-
"""
工具层：让 agent 真的会查，而不是让用户自己去查。

设计要点：
1. 每个工具都是**只读、公开、无需密钥**的（除了链上浏览器需要 key 可选）。
2. 工具输出是**结构化事实**（价格、资金费率、强平笔数、时间戳），
   而不是网页文本——模型可以直接拿来推理。
3. 每个结果都带 `as_of` 时间戳和 `source` 出处，前端能显示"数据截止于"。
4. 模型通过 `tool_plan` 提出工具调用，系统执行后把结果回填，再让模型作答——
   这是两段式，不是自由 ReAct 循环（本地模型对工具协议遵守率不稳）。

工具清单：
  market_quote    行情快照（多所聚合）
  funding         资金费率与标记价
  open_interest  持仓量
  liquidations    强平记录（OKX 公开）
  coingecko      全市场币价
  calc_position   本地计算器：止损距离→仓位→爆仓价→风险敞口
"""
import json
import re
import time
import urllib.request

UA = "Mozilla/5.0 (compatible; TraderArchivesAgent/1.0)"
_cache = {}
PROXY = "http://127.0.0.1:7897"


def _get(url, timeout=20, retries=2):
    """GET 一个 JSON。

    两个细节都是踩坑来的：
    1. **失败不缓存**：曾经把 {"_error":...} 也写进 30 秒缓存，一次瞬时抖动会污染
       后续所有调用——循环里表现为"同一个工具连续三轮都失败"。
    2. **失败重试**：本机代理会间歇性抽风（同一 URL 一次 000、下一次正常），
       重试一次能挡掉大部分假故障。
    """
    key = (url, int(time.time() // 30))       # 成功结果 30 秒内复用
    if key in _cache:
        return _cache[key]

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}))
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})

    data = {"_error": "no attempt"}
    for i in range(max(1, retries)):
        try:
            with opener.open(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            break
        except Exception as e:
            data = {"_error": str(e)[:160]}
            if i + 1 < retries:
                time.sleep(0.4)

    if not (isinstance(data, dict) and data.get("_error")):
        _cache[key] = data        # 只缓存成功结果
    return data


def _sym(s):
    return (s or "").upper().replace("/", "").replace("-", "")


# ------------------------------------------------------------------ 工具

def t_market_quote(symbol="BTCUSDT", exchanges=("binance", "okx"), **kw):
    """行情快照：最新价、24h 涨跌、成交量。"""
    out = {"tool": "market_quote", "symbol": _sym(symbol), "quotes": [], "as_of": int(time.time())}
    s = _sym(symbol)
    if "binance" in exchanges:
        d = _get("https://api.binance.com/api/v3/ticker/24hr?symbol=%s" % s)
        if isinstance(d, dict) and "lastPrice" in d:
            out["quotes"].append({
                "exchange": "binance", "last": float(d["lastPrice"]),
                "chg24h_pct": float(d.get("priceChangePercent", 0)),
                "high24h": float(d.get("highPrice", 0)), "low24h": float(d.get("lowPrice", 0)),
                "quoteVol": float(d.get("quoteVolume", 0)),
            })
    if "okx" in exchanges:
        inst = s.replace("USDT", "-USDT") + "-SWAP"
        d = _get("https://www.okx.com/api/v5/market/ticker?instId=%s" % inst)
        rows = (d.get("data") or []) if isinstance(d, dict) else []
        if rows:
            r = rows[0]
            last = float(r.get("last") or 0)
            open24 = float(r.get("open24h") or 0)
            out["quotes"].append({
                "exchange": "okx", "last": last,
                "chg24h_pct": round((last - open24) / open24 * 100, 2) if open24 else None,
                "high24h": float(r.get("high24h") or 0), "low24h": float(r.get("low24h") or 0),
                "quoteVol": float(r.get("volCcy24h") or 0),
            })
    if not out["quotes"]:
        out["error"] = "没有取到 %s 的行情" % s
    return out


def t_funding(symbol="BTCUSDT", **kw):
    """资金费率、标记价、指数价 —— 判断多头是否拥挤的关键。

    双源：币安 fapi 优先，失败退到 OKX。实测本机代理对 fapi 的 SSL 握手会间歇超时，
    而现货和 OKX 往往同时可用——单源会让"查不到"变成常态，掩盖真实结论。
    """
    out = {"tool": "funding", "symbol": _sym(symbol), "as_of": int(time.time())}
    s = _sym(symbol)
    out["sources"] = []

    d = _get("https://fapi.binance.com/fapi/v1/premiumIndex?symbol=%s" % s)
    if isinstance(d, dict) and "lastFundingRate" in d:
        fr = float(d["lastFundingRate"])
        out["binance"] = {
            "markPrice": float(d.get("markPrice") or 0),
            "indexPrice": float(d.get("indexPrice") or 0),
            "lastFundingRate": fr,
            "fundingRatePct": round(fr * 100, 4),
            "annualizedPct": round(fr * 3 * 365 * 100, 1),
            "nextFundingTime": d.get("nextFundingTime"),
            "basisPct": (round((float(d.get("markPrice") or 0) / float(d.get("indexPrice") or 1) - 1) * 100, 3)
                         if d.get("indexPrice") else None),
        }
        out["sources"].append("binance")

    if "binance" not in out:
        inst = s.replace("USDT", "-USDT") + "-SWAP"
        fr_d = _get("https://www.okx.com/api/v5/public/funding-rate?instId=%s" % inst)
        mp_d = _get("https://www.okx.com/api/v5/public/mark-price?instType=SWAP&instId=%s" % inst)
        fr_rows = (fr_d.get("data") or []) if isinstance(fr_d, dict) else []
        mp_rows = (mp_d.get("data") or []) if isinstance(mp_d, dict) else []
        if fr_rows:
            try:
                fr = float(fr_rows[0].get("fundingRate") or 0)
            except (TypeError, ValueError):
                fr = 0.0
            mark = float(mp_rows[0]["markPx"]) if mp_rows else 0.0
            out["okx"] = {
                "markPrice": mark,
                "lastFundingRate": fr,
                "fundingRatePct": round(fr * 100, 4),
                "annualizedPct": round(fr * 3 * 365 * 100, 1),
                "nextFundingTime": fr_rows[0].get("fundingTime"),
            }
            out["sources"].append("okx")

    if not out["sources"]:
        out["error"] = "币安与 OKX 都未取到资金费率（网络原因）"
    return out


def t_open_interest(symbol="BTCUSDT", **kw):
    """持仓量：判断拥挤度与多空分歧。"""
    out = {"tool": "open_interest", "symbol": _sym(symbol), "as_of": int(time.time())}
    s = _sym(symbol)
    inst = s.replace("USDT", "-USDT") + "-SWAP"
    d = _get("https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId=%s" % inst)
    rows = (d.get("data") or []) if isinstance(d, dict) else []
    if rows:
        r = rows[0]
        out["okx"] = {"oi": float(r.get("oi") or 0), "oiUsd": float(r.get("oiUsd") or 0),
                      "ts": r.get("ts")}
    else:
        out["error"] = "未取到持仓量"
    return out


def t_liquidations(symbol="BTCUSDT", limit=8, **kw):
    """最近的强平记录 —— 判断是否正在连环清算。

    OKX 的 public/liquidation-orders 是公开接口，不需要 key。
    """
    out = {"tool": "liquidations", "symbol": _sym(symbol), "as_of": int(time.time()), "records": []}
    s = _sym(symbol)
    uly = s.replace("USDT", "-USDT")
    d = _get("https://www.okx.com/api/v5/public/liquidation-orders?instType=SWAP&uly=%s&state=filled&limit=%d"
             % (uly, max(1, min(limit, 20))))
    rows = (d.get("data") or []) if isinstance(d, dict) else []
    for group in rows[:limit]:
        for det in (group.get("details") or [])[:3]:
            ts = det.get("ts") or group.get("ts")
            ts = int(ts) if ts else 0
            out["records"].append({
                "side": det.get("side"), "posSide": det.get("posSide"),
                "size": float(det.get("sz") or 0), "price": float(det.get("bkPx") or 0),
                "time": ts or None,
                "time_str": time.strftime("%Y-%m-%d %H:%M", time.localtime(ts / 1000)) if ts else "",
            })
    out["n"] = len(out["records"])
    if not out["records"]:
        out["empty"] = True
        out["note"] = "近窗无强平记录（可能是该币种确实没有，也可能交易所不提供该标的）"
    return out


def t_coingecko(ids=("bitcoin", "ethereum"), **kw):
    """全市场币价（多币种一起）。"""
    out = {"tool": "coingecko", "as_of": int(time.time()), "prices": {}}
    if isinstance(ids, str):
        ids = [ids]
    q = ",".join(ids[:10])
    d = _get("https://api.coingecko.com/api/v3/simple/price?ids=%s&vs_currencies=usd&include_24hr_change=true" % q)
    if isinstance(d, dict):
        for k, v in d.items():
            out["prices"][k] = {"usd": v.get("usd"), "chg24h_pct": v.get("usd_24h_change")}
    if not out["prices"]:
        out["error"] = "未取到币价"
    return out


def t_calc_position(capital=1000, entry=0, stop=0, leverage=1, side="long", **kw):
    """本地计算器：止损距离 → 建议仓位 → 爆仓价 → 风险敞口。

    纯本地计算、不依赖外部服务、结果可验证 —— 这类工具最该优先做。
    """
    out = {"tool": "calc_position", "as_of": int(time.time())}
    try:
        capital = float(capital); entry = float(entry); stop = float(stop)
        leverage = float(leverage)
    except Exception:
        out["error"] = "参数必须是数字"
        return out
    if entry <= 0 or stop <= 0:
        out["error"] = "需要 entry 与 stop 两个价格"
        return out
    if leverage <= 0:
        leverage = 1.0

    dist = abs(entry - stop)
    if dist == 0:
        out["error"] = "entry 与 stop 相同"
        return out
    risk_pct = dist / entry * 100

    out.update({
        "entry": entry, "stop": stop, "leverage": leverage,
        "stop_distance_pct": round(risk_pct, 3),
        "side": side,
        "note": "以下为按固定风险比例的机械计算，不含滑点、手续费与资金费率",
    })

    if side == "long":
        # 建议仓位：单笔风险占总资金 1%
        out["suggest_position_1pct_usd"] = round(capital * 0.01 / (dist / entry), 2)
        out["suggest_qty_at_1pct"] = round(capital * 0.01 / (dist / entry) / entry, 6)
        # 隔离保证金下的近似爆仓价（不含维持保证金与资金费率）
        maint = 0.005
        liq = entry * (1 - 1 / leverage + maint) if leverage > 1 else 0
        out["approx_liquidation_price"] = round(liq, 2) if liq else None
        out["stop_vs_liq_pct"] = round((liq - stop) / liq * 100, 2) if liq else None
    else:
        out["suggest_position_1pct_usd"] = round(capital * 0.01 / (dist / entry), 2)
        out["suggest_qty_at_1pct"] = round(capital * 0.01 / (dist / entry) / entry, 6)
        maint = 0.005
        liq = entry * (1 + 1 / leverage - maint) if leverage > 1 else 0
        out["approx_liquidation_price"] = round(liq, 2) if liq else None
        out["stop_vs_liq_pct"] = round((stop - liq) / liq * 100, 2) if liq else None
    return out


def t_funding_history(symbol="BTCUSDT", limit=8, **kw):
    """资金费率历史：看多空拥挤是持续的还是刚反转的。

    单看当前费率会被单次异常值骗——历史序列才看得出方向。
    """
    out = {"tool": "funding_history", "symbol": _sym(symbol), "records": [], "as_of": int(time.time())}
    inst = _sym(symbol).replace("USDT", "-USDT") + "-SWAP"
    d = _get("https://www.okx.com/api/v5/public/funding-rate-history?instId=%s&limit=%d"
             % (inst, max(1, min(int(limit), 20))))
    rows = (d.get("data") or []) if isinstance(d, dict) else []
    for r in rows:
        try:
            rate = float(r.get("fundingRate") or 0)
        except (TypeError, ValueError):
            continue
        out["records"].append({
            "rate": rate,
            "rate_pct": round(rate * 100, 6),
            "time": int(r.get("fundingTime") or 0) // 1000 or None,
        })
    if not out["records"]:
        out["empty"] = True
        out["note"] = "该标的无资金费率历史（可能是小币或非永续）"
    return out


def t_long_short_ratio(symbol="BTCUSDT", **kw):
    """大户多空比：散户仓位分布（币安公开，5 分钟粒度）。

    多空比极高说明散户一边倒，是插针前后的典型特征之一。
    """
    out = {"tool": "long_short_ratio", "symbol": _sym(symbol),
           "records": [], "as_of": int(time.time())}
    d = _get("https://fapi.binance.com/futures/data/topLongShortAccountRatio"
             "?symbol=%s&period=5m&limit=5" % _sym(symbol))
    if isinstance(d, list):
        for r in d:
            try:
                out["records"].append({
                    "long_pct": round(float(r.get("longAccount")) * 100, 2),
                    "short_pct": round(float(r.get("shortAccount")) * 100, 2),
                    "ratio": round(float(r.get("longShortRatio")), 3),
                    "time": int(r.get("timestamp") or 0) // 1000 or None,
                })
            except (TypeError, ValueError, KeyError):
                continue
    if not out["records"]:
        out["empty"] = True
        out["note"] = "该标的无多空比数据（小币通常没有）"
    return out


def t_open_interest_hist(symbol="BTCUSDT", **kw):
    """持仓量历史：配合价格看是真吸筹还是在派发。"""
    out = {"tool": "open_interest_hist", "symbol": _sym(symbol),
           "records": [], "as_of": int(time.time())}
    d = _get("https://fapi.binance.com/futures/data/openInterestHist"
             "?symbol=%s&period=5m&limit=5" % _sym(symbol))
    if isinstance(d, list):
        for r in d:
            try:
                out["records"].append({
                    "oi": float(r.get("sumOpenInterest") or 0),
                    "oi_usd": float(r.get("sumOpenInterestValue") or 0),
                    "time": int(r.get("timestamp") or 0) // 1000 or None,
                })
            except (TypeError, ValueError):
                continue
    if not out["records"]:
        out["empty"] = True
        out["note"] = "该标的无持仓量历史"
    return out


def t_basis(symbol="BTCUSDT", **kw):
    """期现基差：现货与合约的价差，负基差常伴随插针风险。"""
    out = {"tool": "basis", "symbol": _sym(symbol), "as_of": int(time.time())}
    d = _get("https://fapi.binance.com/fapi/v1/premiumIndex?symbol=%s" % _sym(symbol))
    if isinstance(d, dict) and d.get("markPrice"):
        try:
            mark = float(d["markPrice"])
            index = float(d["indexPrice"])
            out.update({
                "mark_price": mark,
                "index_price": index,
                "basis_pct": round((mark - index) / index * 100, 4) if index else None,
                "last_funding_rate": float(d.get("lastFundingRate") or 0),
                "next_funding_time": int(d.get("nextFundingTime") or 0) // 1000 or None,
            })
        except (TypeError, ValueError, ZeroDivisionError):
            out["error"] = "bad premium index payload"
    else:
        out["error"] = "no premium index data"
    return out


TOOLS = {
    "market_quote": (t_market_quote, "行情快照：最新价、24h 涨跌、高低、成交额", "symbol"),
    "funding": (t_funding, "资金费率、标记价、指数价、基差（判断多头是否拥挤）", "symbol"),
    "open_interest": (t_open_interest, "持仓量（判断拥挤度与多空分歧）", "symbol"),
    "liquidations": (t_liquidations, "最近强平记录（判断是否连环清算）", "symbol"),
    "coingecko": (t_coingecko, "多币种现价", "ids"),
    "calc_position": (t_calc_position, "本地计算：止损距离→建议仓位→近似爆仓价→风险敞口",
                      "capital,entry,stop,leverage,side"),
    "funding_history": (t_funding_history, "资金费率历史（看拥挤是持续还是刚反转）", "symbol,limit"),
    "long_short_ratio": (t_long_short_ratio, "大户多空比（散户一边倒 = 插针特征）", "symbol"),
    "open_interest_hist": (t_open_interest_hist, "持仓量历史（配合价格看吸筹/派发）", "symbol"),
    "basis": (t_basis, "期现基差（负基差常伴随插针风险）", "symbol"),
}


def call(name, args=None):
    if name not in TOOLS:
        return {"tool": name, "error": "unknown tool", "available": list(TOOLS)}
    fn, _, _ = TOOLS[name]
    args = args or {}
    try:
        return fn(**args)
    except TypeError as e:
        return {"tool": name, "error": "bad args: %s" % str(e)[:120]}
    except Exception as e:
        return {"tool": name, "error": str(e)[:160]}


def describe():
    """给模型看的工具清单。"""
    out = []
    for name, (_, desc, arghint) in TOOLS.items():
        out.append("- %s：%s（参数：%s）" % (name, desc, arghint))
    return "\n".join(out)
