# 经验覆盖矩阵（17 位博主 × 202 条经验）

> 生成时间：2026-12-03 · 数据源 `site/<slug>/data/experiences.json`（139 条通用）
> + `experiences_scene.json`（63 条场景绑定，由已生成的 63 张场景卡收编而来）
> 每条经验带「局面 / 动作 / 依据 / 边界 / 出处」+ 可精确回查的 cite key（`slug::doc_id`）。

## 先理解两种经验的区别

| | 通用经验 | 场景绑定经验 |
| --- | --- | --- |
| 来自 | 心智模型 / 核心原话 / 长文 抽取 | 场景卡收编 |
| 触发 | 跨场景（"资金量过千万后"、"均线缠绕收敛时"） | 绑定单一事件（"USDC 脱锚"、"插针清算"） |
| 能迁移吗 | 能 | 不能，换个事件就不适用 |
| 数量 | 139 条 | 63 条（来自 63 张卡） |
| 建议时怎么用 | 补位 | **优先**，因为它带标的、价位、翻脸条件 |

**为什么场景卡要单独存**：经验抽取的标准是"能迁移到未来同类局面的规则"，
事件绑定的判断会被它判为不可迁移而丢掉。但"USDC 跌到 0.87 该在 0.94 止损"
这种判断恰恰是决策时最需要的——所以它只能活在卡里。
`tools/harvest_cards.py` 把卡收编成经验，建议层才看得见。

**场景卡矩阵**：7 类场景 × 17 位博主 = 119 格。已生成 **63 张卡**，覆盖 16 位博主
（17zxhold 与 yourquantguy 除外）。各场景覆盖人数：

| 场景 | 覆盖人数 |
| --- | --- |
| 插针与连环清算 | 15 人 |
| ETF / 机构进场 | 11 人 |
| 稳定币脱锚 | 9 人 |
| 交易所暴雷 | 9 人 |
| 主升浪启动 | 8 人 |
| 黑天鹅闪崩 | 6 人 |
| 宏观冲击 | 4 人 |

剩下的格子不是漏了，是**这些博主真的没聊过这类事件**——
`probe_coverage.py` 会探每个格子的语料覆盖，强片段不足 2 条的不生成，
硬造只会产出一堆"通用正确但没有任何个人信息"的空壳卡。

**注意**：分类时场景绑定经验用它自己的 `scenario` 字段，不用关键词猜。
63 条场景经验里如果靠猜，`liquidation` 和 `crash` 会显示成 0 人覆盖——
实际上有十几张卡，全被误判成"通用"。

## 怎么读这张表

**视图一按"经验类型"分**——抽出来的经验几乎都是**跨场景的判断规则**
（"归零风险一票否决""标记价搞不清就不下单""把长期看好翻译成赚钱路径"），
不是"某年某事件我怎么做"。所以按场景归类会显得很空，按类型归类才看得出每个人的差异。

**视图二按"事件场景"分**——严格判定（至少命中 2 个场景具体词）。现在有非"通用"的了，
全部来自场景卡收编。其余仍落"通用"，因为通用经验本来就是跨场景的。

---

## 三个能直接用的结论

**1. 风控仓位是多数人的公共底盘（16/17）**
问"要不要止损""仓位多大""杠杆几倍"，大多数人能答，但答案会高度同质。
这时候价值不在"多问几个人"，而在挑一个说话最具体的人。

**2. 识别证伪只有 5 个人能做**
`agintender`、`web3feng`、`kuigas`、`coolish`、`ztzzbtc`。
问"这波是真的还是刷量""这个数据可信吗""叙事是不是编的"，只有这几位有可迁移的判定经验。
这是全库最稀缺的能力，也是最该优先补语料的方向。

**3. 每个人其实有明确的"经验画像"**

| 类型 | 人数 | 代表人物 | 适合问什么 |
| --- | --- | --- | --- |
| 风控仓位 | 16 | agintender(5)、thankucrypto(5)、17zxhold(4)、wallstreet0name(4) | 该不该砍、仓位多大 |
| 标的筛选 | 15 | xiaomu(5)、0xsun(4)、cj(4)、ztzzbtc(4) | 这个项目/公司值不值得做 |
| 择时周期 | 13 | thankucrypto(3)、agintender(1)… | 什么时候进、什么时候等 |
| 执行纪律 | 10 | metabape(5)、web3feng(3)、yourquantguy(3) | 怎么把规则执行下去、怎么复盘 |
| 信息工具 | 9 | 分散，每人 1 条 | 该看哪些数据、怎么查 |
| 识别证伪 | 5 | web3feng(2)、agintender(1)、coolish(1) | 这是真的吗、有没有坑 |

---

=== 视图一：经验类型分布（跨场景的判断规则）===

博主                 总  风控仓位   择时周期   标的筛选   识别证伪   执行纪律   信息工具   其他    
----------------------------------------------------------------------
agintender        11  5      1      1      1      ·      1      2     
kuigas            10  ·      1      4      1      2      1      1     
thankucrypto      10  5      3      ·      ·      1      ·      1     
web3feng          10  2      ·      2      2      3      1      ·     
xiaomu            10  3      2      5      ·      ·      ·      ·     
0xmagnolia         9  3      2      3      ·      ·      1      ·     
0xsun              9  3      1      4      ·      ·      1      ·     
17zxhold           9  4      2      1      ·      1      1      ·     
cj                 9  3      ·      4      ·      1      ·      1     
vida_bwe           9  2      1      2      ·      2      ·      2     
wallstreet0name    9  4      2      1      ·      1      1      ·     
yourquantguy       9  4      ·      2      ·      3      ·      ·     
0xcryptowizard     7  3      1      3      ·      ·      ·      ·     
coolish            7  2      1      1      1      1      1      ·     
metabape           7  1      1      ·      ·      5      ·      ·     
michael-liu        6  2      2      1      ·      ·      1      ·     
ztzzbtc            6  1      ·      4      1      ·      ·      ·     

各类型人数：
  风控仓位   16 人  agintender、thankucrypto、web3feng、xiaomu、0xmagnolia、0xsun、17zxhold…
  择时周期   13 人  agintender、kuigas、thankucrypto、xiaomu、0xmagnolia、0xsun、17zxhold…
  标的筛选   15 人  agintender、kuigas、web3feng、xiaomu、0xmagnolia、0xsun、17zxhold…
  识别证伪    5 人  agintender、kuigas、web3feng、coolish、ztzzbtc
  执行纪律   10 人  kuigas、thankucrypto、web3feng、17zxhold、cj、vida_bwe、wallstreet0name…
  信息工具    9 人  agintender、kuigas、web3feng、0xmagnolia、0xsun、17zxhold、wallstreet0name…
  其他      5 人  agintender、kuigas、thankucrypto、cj、vida_bwe

全部经验合计：147 条 / 17 位


=== 视图二：能落到具体场景的经验（严格判定）===

博主                 总  稳定币脱  交易所暴  插针与连  宏观冲击  ETF   主升浪启  黑天鹅闪  通用   
---------------------------------------------------------------------
agintender        11  ·     ·     3     ·     ·     ·     ·     8    
kuigas            10  1     ·     ·     ·     ·     ·     ·     9    
thankucrypto      10  1     ·     ·     ·     ·     ·     ·     9    
web3feng          10  1     ·     ·     ·     ·     ·     ·     9    
xiaomu            10  ·     ·     1     ·     ·     ·     ·     9    
0xmagnolia         9  ·     ·     ·     ·     ·     ·     ·     9    
0xsun              9  ·     ·     1     ·     ·     ·     ·     8    
17zxhold           9  ·     ·     ·     ·     ·     ·     ·     9    
cj                 9  ·     ·     1     ·     ·     ·     ·     8    
vida_bwe           9  1     ·     ·     ·     ·     ·     ·     8    
wallstreet0name    9  ·     ·     ·     ·     ·     ·     ·     9    
yourquantguy       9  ·     ·     ·     ·     ·     ·     ·     9    
0xcryptowizard     7  ·     ·     ·     ·     ·     ·     ·     7    
coolish            7  ·     ·     1     ·     ·     2     ·     4    
metabape           7  ·     ·     ·     ·     ·     ·     ·     7    
michael-liu        6  ·     ·     ·     ·     ·     1     ·     5    
ztzzbtc            6  ·     ·     ·     ·     ·     ·     ·     6    

各场景覆盖人数：
  稳定币脱锚       4 人  kuigas、thankucrypto、web3feng、vida_bwe
  交易所暴雷       0 人  
  插针与连环清算     5 人  agintender、xiaomu、0xsun、cj、coolish
  宏观冲击（加息/    0 人  
  ETF / 机构    0 人  
  主升浪启动       2 人  coolish、michael-liu
  黑天鹅闪崩       0 人  
  通用         17 人  agintender、kuigas、thankucrypto、web3feng、xiaomu、0xmagnolia…
