# 真实股息率 & 市赚率计算器（A 股）

**A 股真实股息率 + 市赚率（Graham Number）计算工具**：用「总额法」算真实股息率，用「PE/ROE」算市赚率。Python CLI / 本地 Web / 纯前端 GitHub Pages 三形态，共享同一套计算口径与数据铁律。

[![Python](https://img.shields.io/badge/Python-3.9%2B-blue)](https://www.python.org/)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPLv3-blue.svg)](#-许可证)
[![GitHub Pages](https://img.shields.io/badge/GitHub%20Pages-online-brightgreen)](https://flyshub.github.io/dividend-calculator/)
[![Tests](https://img.shields.io/badge/Tests-419%20Python%20%2B%2082%20JS-green)](dividend-calculator/tests/)

> 📈 **在线体验**（纯前端，无需安装）：<https://flyshub.github.io/dividend-calculator/>
>
> 输入 6 位股票代码（如 `600900`）或股票名称（如 `长江电力`），浏览器本地完成全部计算。

---

## ✨ 功能特性

- **真实股息率**：最近完整财年现金分红总额 ÷ 当前总市值，三档税率口径（>1 年免税 / 1 月~1 年扣 10% / <1 月扣 20%）
- **市赚率（PR）**：基础版 / 修正版 / PB 版三套公式 + 估值四档区间 + N 因子修正
- **股东总回报率（TSR）**：估值不变假设下的一年总回报估计 = (ROE − 股息率×PB) + 股息率，详情页分析区块 + 选股器列双呈现
- **下一年度前瞻股息率**（实验性，仅展示）：下一财年券商一致预期 EPS × 近 3 年支付率中位数 ÷ 现价，见 [docs/FORWARD_YIELD.md](docs/FORWARD_YIELD.md)
- **现金回报率**（仅展示）：(最新完整财年现金分红总额 + 该财年完成的**注销类**回购金额) ÷ 当前总市值。只计用途含「注销」的回购（股权激励/员工持股属薪酬支出，不计入）；分子分母同截面。取数失败时不把未知当 0（`cash_return_status = fetch_error`，只显示分红收益率）
- **分红可持续性评估**：股利支付率 / 利润趋势 / 特别分红 / 连续分红年数 / 未分配利润覆盖 / 净现比 六维判据 + 银行专项模块
- **股价与股息率走势图**：近十年双轴图，含高股息区间与除权日标记
- **A+H 股正确处理**：使用总股本（腾讯 Index 73）而非流通股本
- **多引擎降级**：mootdx（通达信协议）+ 腾讯 + 东方财富，全球可用
- **双端一致性**：Python 与 JS 实现逐字段对齐，脚本交叉验证
- **组合股息分析**：输入持仓（代码:股数）→ 年度股息现金流、市值加权股息率、税前/税后三档、行业分布与可持续性概览（`site/portfolio.html`，浏览器本地计算）
- **每日选股器**：全 A 四层漏斗筛选（TTM/真实股息率 >5%、市赚率 PR≤1、可持续性），GitHub Actions 每日自动产出选股结果页（`site/screener.html`）

## 🚀 快速开始

### 在线使用（零安装）

直接打开 **<https://flyshub.github.io/dividend-calculator/>**，输入股票代码或名称即可。

### 本地 Python

```bash
git clone https://github.com/flyshub/dividend-calculator.git
cd dividend-calculator/dividend-calculator
pip install -r requirements.txt
```

计算贵州茅台的股息率：

```bash
python -m src.main 600519
```

计算长江电力的市赚率：

```bash
python calc_pr.py 600900

# 自定义可持续性评估阈值（默认 4.0%，必须 > 0）
python calc_pr.py 603288 --threshold 2.5
```

### 可持续性评估阈值（`--threshold`）

股息可持续性只在税前股息率**超过阈值**时才做深度评估，否则返回一行「未评估」说明（不发任何取数请求）。

- **默认 4.0%**：与本工具「高股息」定位一致；`--threshold` 只影响单股页/CLI 的这一次判断，**不改变**股息率数值、市赚率、选股漏斗（漏斗用的是月度快照，与它无关）。
- **调高**（如 5.0）：只看更高股息的标的，返回更快。
- **调低**（如 2.5）：让 2.5–4% 的蓝筹（海天味业 2.91% 这类）也进入评估；代价是每查一只多约 4 次东财请求。
- **传 0 或负数会被拒绝**：那等于关掉门控，让所有股票都评估，属于误用。

### 启动本地 Web 服务

```bash
python -m src.web
# 打开 http://127.0.0.1:8000
```

## 📖 使用方法

### Web API 端点

| 端点 | 参数 | 功能 |
|------|------|------|
| `GET /api/calculate?stock=600987` | 股票代码或名称 | 股息率计算 |
| `GET /api/pr?stock=600987` | 股票代码或名称 | 市赚率计算（含 `forward` 前瞻股息率与 `cash_return` 现金回报率；无完整财年时两者为 `null`，其余情况返回对象并用 `forward_status` / `cash_return_status` 说明为何不估） |
| `GET /api/historical-data?stock=600987` | 股票代码 | 走势图数据 |
| `GET /health` | 无 | 健康检查 |
| `GET /screener.html` | 无 | 每日选股结果页（含 `/screener/` 静态资源） |
| `GET /portfolio.html` | 无 | 组合股息分析页（浏览器本地计算，无后端调用） |

### 作为库使用

```python
from src.dividend import calculate_true_dividend_yield
result = calculate_true_dividend_yield("600987")
print(f"含税股息率: {result.dividend_yield_before_tax:.2f}%")

from src.pr import calculate_pr
result = calculate_pr("600987")
print(f"市赚率: {result.pr_basic:.3f}")
```

```python
# 组合股息分析（#31）：代码:股数，逗号分隔
from src.portfolio import analyze_portfolio, parse_holdings
summary = analyze_portfolio(parse_holdings("600900:1000,601398:5000"))
print(f"年度股息: {summary.total_annual_income:,.0f} 元，加权股息率 {summary.weighted_yield:.2f}%")
```

命令行：`python -m src.main --portfolio "600900:1000,601398:5000"`（`--json` 见 `python -m src.portfolio_cli`）。

### 运行测试

```bash
python -m pytest tests/ -q      # Python 419 个测试
node --test "site/js/*.test.js" # JS 82 个测试
python scripts/verify_js_vs_python.py   # 双端一致性验证
```

## 🧮 计算口径

### 为什么用「总额法」而不是「每股法」？

| 计算方式 | 问题 |
|---------|------|
| 每股分红 / 股价 | 转送股会导致每股分红被动变化 |
| 过去 12 个月滚动分红 | 跨财年分红混合，虚高 |
| **总额法（最新完整财年）** ✓ | 分子分母同一时间截面，不受转送股/除权除息影响 |

```
真实股息率 = 最近完整财年现金分红总额 / 当前总市值
```

### 为什么取「最新完整财年」而不是 TTM？

TTM 会把不同财年的分红混在一起（如招行 2025/7 发 2024 年报分红 + 2026/1 发 2025 半年报分红），虚高股息率。「最新完整财年」只取已公布年报的最新财年，新年报除权后分子自动切换。

### 三档税率

| 持股时长 | 税率 | 字段 |
|---------|------|------|
| >1 年 | 0% | `dividend_yield_before_tax` |
| 1 月 ~ 1 年 | 10% | `dividend_yield_after_tax` |
| <1 月 | 20% | `dividend_yield_after_tax_20` |

### 财年判断（报告期口径）

分红记录按**报告期（REPORT_DATE）**判定是否年报，与披露时间无关：

- 报告期 **12-31** → **年报**；报告期 03-31 / 06-30 / 09-30 → 中期分配
- 半年报与年报合并计入同一财年

> mootdx xdxr 无报告期字段，仅能按除权除息日近似推断（3-8 月除权 → 上年度年报；9-12 月 → 当年度中报）。该近似在常规情形（年报除权 6-7 月、中报除权 9-11 月）与报告期口径一致。**分红主源为 akshare fhps_detail_em（东财 datacenter，含报告期字段），mootdx xdxr 仅作降级兜底。**

### 市赚率公式

```
基础市赚率  = PE_TTM / ROE
修正市赚率  = N × PE_TTM / ROE
PB-市赚率   = PB / ROE² × 100
```

> PE 与 ROE 均取百分数值（如 PE=13.5、ROE=15.2），基础/修正版直接相除；PB 版 ROE 为百分数，`PB/ROE²×100` 等价于代码实现 `pb/(ROE/100)²/100`。

> 周期股（煤炭/钢铁/有色/化工/航运/证券/保险等行业）PB-市赚率使用 **5 年 ROE 中位数**而非最新年报 ROE——周期股单年 ROE 受景气波动失真，用多年中位数平滑（对齐市赚率原始定义的「多年 ROE」思路，中位数抗单年极端值）。
>
> 修正市赚率（N 因子版）仅适用于 ROE 稳定且分红大方的价值股。周期股（景气年分红失真）、科技股（回购代替分红）、成长股（高成长需留存利润，分红率低导致 N 因子失真）均不适用，页面会给出对应警示。

N 因子 = 50% / 股利支付率，区间 [1.0, 2.0]（支付率 ≥50% → N=1.0，≤25% → N=2.0）。

> N 因子是市赚率发明人（雪球 ericwarn丁宁）自认的「经验公式」，非理论推导、无学术出处：50% 基准取自贵州茅台多年平均股利支付率（作者以茅台为「赚真钱」估值锚，支付率低于 50% 视为「赚假钱」，N 相应放大）。作者自评修正市赚率「只在最近几年才有效」，随国企加大分红可能失效——仅作参考，不作唯一决策依据。

估值区间：≤0.5 低估 / 0.5-1.0 合理偏低 / 1.0-3.0 合理 / >3.0 高估

> **档位判定口径 = 基础市赚率**（周期股用 5 年 ROE 中位数），单股页与选股器漏斗③ 共用同一函数（`pr_calculator.judge_pr`），保证页面说「低估」等价于选股器收下。修正市赚率仅页面展示、不进判据——N 会把低支付率（银行 21–31%）的 PR 放大到 2 倍，而 0.5/1.0/3.0 的阈值是在基础 PR 上标定的。

> 阈值基于 PR 历史回测（2016-2024 沪深300，[回测报告](docs/BACKTEST_REPORT.md)）：PR≤1（低估+合理偏低）超额 +4%+，PR>3 显著跑输（-5pct+），最低 PR 组有 alpha（+6.2%，行业中性化后仍成立）。市赚率用于「避贵」+「选低估值」。**注意（2026-12）**：这是 PR 单因子（沪深300）的结论；在股息率>5% 的池子内，PR 过滤会降低收益（② 单层年化 10.83% → 加 PR≤1 后 7.3%），见 [V4 报告](docs/BACKTEST_REPORT_V4.md)。

### 股东总回报率（TSR）

```
TSR = (ROE − 股息率×PB) + 股息率
```

> 假设 PB 一年内不变：`ROE − 股息率×PB` 为留存收益推动的每股净资产增速（此时即价格回报），加股息率为现金分红回报，合计为持有一年的总回报估计。

> 口径：股息率取真实股息率（税前、完整财年总额法）；ROE 周期股取 5 年 ROE 中位数（缺失回退最新年报，对齐 PB-市赚率先例）；无分红时公式退化为 ROE。估值变化（PB 抬升/回落）不在估计范围内。

> TSR > 15% 时页面标注「高回报」徽标（详情页股票卡 + 选股器行）——为约定阈值、非回测结论，不构成估值评级。

### A+H 股两地上市

必须用**总股本**（含全部股份），不能用流通股本：腾讯行情 Index 72 仅 A 股股本 ❌；**Index 73 总股本** ✓。

## 🏗️ 项目结构

```
dividend-calculator/
├── src/                  # Python 实现（CLI + 本地 Web）
│   ├── main.py           # CLI 入口
│   ├── web.py            # 本地 Web 服务（服务 site/ 单一页面）
│   ├── dividend.py       # 股息率计算
│   ├── dividend_records.py # 分红明细单一解析模块（#93，各源 adapter + 财年判定）
│   ├── pr.py             # 市赚率计算
│   ├── pr_calculator.py  # 市赚率纯计算器
│   ├── sustainability.py # 分红可持续性数据获取 + 缓存（prefetch_and_cache/assess_from_cache）
│   ├── sustainability_calculator.py # 可持续性纯评估器
│   ├── screening.py      # 选股器四级漏斗口径
│   ├── screener*.py      # 选股器采集/缓存/可持续性
│   ├── tencent_quote.py  # 腾讯行情收敛（ADR-0002）
│   └── datasource/       # 腾讯/新浪/mootdx 多数据源降级
├── site/                 # GitHub Pages 纯前端（browser 直连数据源）
├── scripts/              # 一致性验证 + 选股器初始化/导出
├── tests/                # Python 单元测试
└── .github/workflows/    # CI + Pages 部署 + 选股器每日任务
```

## 🔌 数据源架构

| 数据 | 主数据源 | 备用 |
|------|---------|------|
| 实时价格 + 总股本 | 腾讯行情 | 新浪(价) → mootdx finance |
| K线（走势图） | 腾讯 fqkline | mootdx bars |
| PE_TTM / PB | 腾讯行情 | akshare 同花顺(EPS 推算) → 东方财富 push2 |
| 总股本 | 腾讯 Index 73 | mootdx finance |
| 除权除息 / 分红 | akshare fhps_detail_em（东财 datacenter，按报告期判财年） | akshare cninfo → mootdx xdxr |
| 分红解析 | `dividend_records` 模块统一入口（各源 adapter + `classify_fiscal_report` 财年判定） | — |
| ROE / 净利润 | mootdx F10 财务分析 | akshare 同花顺 |
| 行业分类 | mootdx F10 行业分析 | 东方财富 datacenter |
| 可持续性字段 | 东方财富 datacenter | — |

全部数据源全球可用（mootdx 走二进制通达信协议，腾讯走 HTTP）。详见 [数据源说明](docs/DATASOURCE_README.md)。

## 🚫 数据铁律

数据可靠性、真实性、准确性是本项目生命线，高于一切功能与性能考虑：

1. **严禁虚构数据** — 所有数据必须来自公开市场的真实信息，数据源不可用时**返回错误**，绝不编造、推算补缺
2. **数据必须有真实来源** — 每个字段都能追溯到一个具体数据源（mootdx / 腾讯 / 东方财富 / akshare / 新浪）
3. **口径必须准确** — 金融指标的计算口径与公开定义一致，文档公式与实现逐字一致
4. **数据必须可验证** — 任何数据功能先验证可获得性与真实性，涉及数据的代码必须配测试

## ✅ 质量保证

- **606 Python 单元测试 + 115 JS 单元测试**：财年推断、市赚率公式、股东总回报率、可持续性评分、数据源注入、双端对齐、选股器
- **跨语言一致性验证**：`scripts/verify_js_vs_python.py` 让 JS 与 Python 消费**相同原始数据**逐字段对比，含可持续性全部字段
- **CI 自动运行**：GitHub Actions 每次提交跑全部测试（见 `.github/workflows/ci.yml`）

## ❓ 常见问题

**Q: 为什么不使用每股分红/股价？**
A: 转送股会导致每股分红被动变化，总额法可规避此问题。

**Q: 为什么取完整财年而不是过去 12 个月？**
A: 过去 12 个月可能包含两个不同财年的分红，虚高股息率。

**Q: 基础、修正、PB 三个市赚率有什么区别？**
A: 基础版 = PE/ROE；修正版引入股利支付率修正（适用 ROE 稳定价值股）；PB 版通过 PB/ROE² 计算（适用周期股）。

**Q: 为什么启动时有 mootdx WARNING 日志？**
A: mootdx 需要连接通达信服务器。在受限网络下 mootdx 不可用属正常现象，系统自动降级到 akshare + 腾讯行情，不影响功能。

**Q: 亏损股如何处理？**
A: 净利润 ≤0 的股票被标记为亏损股，市赚率不适用。

## 🤝 参与贡献

欢迎提交 [Issue](https://github.com/flyshub/dividend-calculator/issues) 报告问题或建议，也接受 Pull Request。

> 涉及数据的改动必须遵守 [数据铁律](#-数据铁律)：先验证数据可获得性与准确性，配测试，跑通三项回归（pytest / node --test / verify_js_vs_python）后方可合并。

## 📄 相关文档

- [数据源说明](docs/DATASOURCE_README.md)
- [股息可持续性分析](docs/SUSTAINABILITY.md)
- [GitHub Pages 站点说明](dividend-calculator/site/README.md)

## ⚠️ 免责声明

本工具可作为**初筛过滤器**：选出的标的仍需深入阅读年报、关注行业景气度与公司治理，不可完全依赖量化结果做投资决策。工具输出的是「数学上便宜」的股票，但「便宜」≠「值得买」，请结合个人风险偏好与资产配置需求。

本工具完全使用公开市场真实数据，结果依赖数据源实时可用性，仅供投资研究参考，**不构成投资建议**。

## 📝 许可证

[GPL-3.0](https://github.com/flyshub/dividend-calculator/blob/main/LICENSE) © flyshub
