# 选股判据对照回测 V4（P1）— 草稿

> **状态：待数据。** 骨架与决策规则已定稿，§1/§3 的表格由 `scripts/p1_pipeline.sh`
> 产出后填入；填之前不得改动 §2 的判据定义与 §4 的决策规则（防止事后挑数）。
>
> 生成命令：`bash scripts/p1_pipeline.sh`
> 数据：`data/backtest.db`（2013-01-01 → 2026-12-03，季度调仓，T+1 建仓，等权，
> 税后分红复投，双边 0.3% 成本）

## §0 结论摘要（待填）

- ③ 判据在哪个 universe 上稳定有效？→ `<待填>`
- 现网 `PR≤1` 的负超额能否归因于 universe 或判据形式？→ `<待填>`
- 是否触发 §4 的「PR 退出硬判据」分支？→ `<待填>`

## §1 数据与复现性

### 1.1 构建

| 项 | 值 |
| --- | --- |
| stock_list | `<待填>`（含 B 股 30 只，仅存名单不取数） |
| daily_price 行数 | `<待填>` |
| daily_pe 行数 | `<待填>` |
| dividend_history 行数 | `<待填>` |
| finance_history 行数 | `<待填>` |
| industry 行数 | `<待填>` |
| 构建方式 | 2 分片并行（`--codes-file`）+ `merge_backtest_shards.py` |
| 已知缺口 | 总股本为当前快照；B 股无日K；百度 PE 缺失的代码按 `daily_pe` 缺行处理 |

### 1.2 复现闸门（V3 headline，±1pp）

`scripts/check_v3_reproduction.py` 的输出（原样粘贴）：

```text
<粘贴 /tmp/backtest_v4/v3_gate.txt>
```

若未通过：先解释差异来源（数据覆盖、成本、税、窗口），记录在此处，再决定 P1 是否可用。

## §2 实验设计（已定稿）

### 2.1 矩阵

- **universe**：`all`（全 A）/ `ex_micro`（剔除总市值 < 50 亿）/ `top800`（T 日市值前 800）
- **③ 判据**：

| 判据 | 定义 | 对应视角 |
| --- | --- | --- |
| `abs` | 基础 PR ≤ 1.0（现网基线） | 绝对估值 |
| `pct30` | L2 池内 PR 横截面分位 ≤ 30% | 相对估值 |
| `pct50` | 同上 ≤ 50% | 相对估值 |
| `norm` | PE_TTM ÷ ROE_5y_median ≤ 1.0 | 正常化盈利（周期视角） |

其余各层与 V3 完全一致：② TTM>5% 且真实>5%、季度调仓、T+1 建仓、等权、税后分红复投、
双边 0.3% 成本。每个单元格给累计/年化/超额（vs 中证红利全收益）/夏普/回撤/季均只数/
季度块 bootstrap 95% CI（1000 次，seed 20261203）。

### 2.2 决策规则（禁止事后修改）

| 观察 | 结论 |
| --- | --- |
| 分位判据在 ≥2 个 universe 上超额由负转正，且 CI 下界 > 0 | 采纳分位判据（P2 落地） |
| 仅 `norm` 稳定有效 | PR 保留硬判据，但改正常化盈利（周期视角） |
| 全部不稳定 / 为负 | PR 退出硬判据，降为展示 + 加权——**口径变更，另行评审** |
| `abs` 在某个 universe 上稳定为正而其他为负 | 先查该 universe 的行业构成，再判定是否为 universe 效应 |

## §3 矩阵结果

```text
<粘贴 /tmp/backtest_v4/p1_matrix.md>
```

### 3.1 逐年超额（待填）

`<从 p1_matrix.log 取各格 yearly 明细>`

## §4 裁决

按 §2.2 逐条对照，给出「采纳 / 保留 / 退出」结论与理由：

- `<待填>`

## §5 对后续工作的影响

| 提案 | 本次结论如何影响它 |
| --- | --- |
| P2 正常化盈利（`ROE_now/ROE_5y_median` 顶部降权） | `<待填>` |
| P3 ④ 改「红旗否决 + 质量加权」 | 独立于 ③，按 V3 的 −0.52pp 单独验证 |
| P4 股息率分位化（消解 4/5/6% 非单调） | `<待填>` |
| P5 逆向/钟摆层（价格分位、市场温度） | `<待填>` |
| P6 组合层与卖出规则 | `<待填>` |

## §6 复现

```bash
cd dividend-calculator
bash scripts/p1_pipeline.sh                # 合并 → 复现 → 闸门 → 矩阵
bash scripts/p1_pipeline.sh --skip-merge   # 库已就绪时
python scripts/backtest_pr_forms.py --judges abs,pct30 --universes all   # 单格重跑
```
