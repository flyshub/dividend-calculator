#!/usr/bin/env python3
"""P1：漏斗③ 判据形式 × universe 的对照回测（不改生产判据）。

背景（docs/BACKTEST_REPORT_V3.md）：同一份代码库里，PR 因子给出两个相反结论——
沪深300 上 Q1 超额 +6.20%（V2），全 A 高股息子集上 PR≤1 却贡献 −3.97pp/年（V3），
且 PR 阈值越松越好（0.8/1.0/1.2 → 4.30%/14.47%/17.03%）。在改动任何判据之前，
先在同一数据、同一窗口、同一成本下把「universe 差异」与「判据形式差异」分开。

矩阵：
  ③ 判据   abs   : 基础 PR ≤ 1.0（现网基线）
           pct30 : L2 池内 PR 横截面分位 ≤ 30%
           pct50 : ≤ 50%
           norm  : PR_norm = PE_TTM / ROE_5y_median ≤ 1.0（正常化盈利，Marks 周期视角）
  universe all    : 全 A（退市/未上市过滤后）
           ex_micro: 剔除总市值 < 50 亿
           top800 : 按 T 日总市值前 800

每个 (universe, judge) 组合 = 等权 + 税后分红复投 + 双边 0.3% 成本；只把 ③ 换掉，
② 的股息率阈值（TTM>5% 且 真实>5%）与建仓/结算规则与 V3 完全一致。

决策规则事先写死（写进 BACKTEST_REPORT_V4，不允许事后挑选）：
  - 分位判据在 ≥2 个 universe 上超额由负转正且 bootstrap CI 下界 >0 → 采纳分位
  - 仅 norm 稳定有效 → PR 保留硬判据但改正常化盈利
  - 全部不稳定 → PR 退出硬判据、降为展示/加权（口径变更，单独评审）

用法:
    python scripts/backtest_pr_forms.py                       # 全矩阵
    python scripts/backtest_pr_forms.py --out /tmp/p1.md     # 写 markdown
    python scripts/backtest_pr_forms.py --judges abs,pct30   # 只跑部分判据
"""
import argparse
import random
import statistics
import sys
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from backtest_engine import (  # noqa: E402
    BacktestLookup,
    build_day_after,
    rebalance_dates,
)
from backtest_portfolio import (  # noqa: E402
    COST,
    cum,
    load_benchmark,
    performance_metrics,
    portfolio_total_return,
)
from src.backtest_factors import (  # noqa: E402
    pr as factor_pr,
    real_dividend_yield,
    ttm_dividend_yield,
)

DEFAULT_START = date(2013, 1, 1)
DEFAULT_END = date(2026, 8, 10)   # 与 V3/V4 基线窗口一致

YIELD_THR = 5.0                   # ② 与 V3 一致
UNIVERSES = ("all", "ex_micro", "ex_financial")
JUDGES = ("abs", "pct30", "pct50", "norm")
EX_MICRO_CAP = 50e8               # 50 亿
FINANCIAL_KEYWORDS = ("银行", "保险", "证券", "券商", "多元金融")
PR_ABS_THR = 1.0
PR_NORM_THR = 1.0
BOOTSTRAP_ITERS = 1000
BOOTSTRAP_SEED = 20261203

BENCHMARK_CODE = "H00922"         # 中证红利全收益（与 V3 主基准一致）


# ---------------------------------------------------------------- 判据纯函数
def judge_abs(prs: Dict[str, Optional[float]], thr: float = PR_ABS_THR) -> List[str]:
    """基础 PR ≤ thr。PR 缺失（None/非正）不入选——与现网 judge_pr 一致。"""
    return sorted(c for c, v in prs.items() if v is not None and v <= thr)


def judge_pct(prs: Dict[str, Optional[float]], pct: float) -> List[str]:
    """池内 PR 横截面分位 ≤ pct（升序取前 pct）。只对 PR 有效的股票排序。"""
    valid = [(v, c) for c, v in prs.items() if v is not None]
    if not valid:
        return []
    valid.sort()
    k = max(1, int(round(len(valid) * pct)))
    return sorted(c for _, c in valid[:k])


def judge_norm(norms: Dict[str, Optional[float]], thr: float = PR_NORM_THR) -> List[str]:
    """正常化 PR = PE_TTM / ROE_5y_median ≤ thr（盈利周期位置平滑，Marks 视角）。"""
    return sorted(c for c, v in norms.items() if v is not None and v <= thr)


JUDGE_FNS = {
    "abs": lambda prs, norms: judge_abs(prs),
    "pct30": lambda prs, norms: judge_pct(prs, 0.30),
    "pct50": lambda prs, norms: judge_pct(prs, 0.50),
    "norm": lambda prs, norms: judge_norm(norms),
}


# ---------------------------------------------------------------- universe 纯函数
def select_universe(codes: Sequence[str], caps: Dict[str, Optional[float]],
                    universe: str, industries: Dict[str, str] = None) -> List[str]:
    """universe 过滤。

    - all：全 A（退市/未上市已在调用方过滤）
    - ex_micro：剔除总市值 < 50 亿
    - ex_financial：剔除银行/保险/证券/多元金融——V3 称「剔金融 −38.68pp」，本轴直接检验

    不设「市值前 N」轴：L2 池只有约 60 只，N≥100 时与 all 逐格完全相同
    （2026-12 实测 top800 ≡ all），是无效维度。
    """
    if universe == "all":
        return list(codes)
    if universe == "ex_micro":
        return sorted(c for c in codes if (caps.get(c) or 0) >= EX_MICRO_CAP)
    if universe == "ex_financial":
        industries = industries or {}
        return sorted(c for c in codes
                      if not any(k in (industries.get(c) or "") for k in FINANCIAL_KEYWORDS))
    raise ValueError(universe)


# ---------------------------------------------------------------- 统计
PERIODS_PER_YEAR = 4   # 季度调仓；改频率时同步（半年=2）


def _geom_annual(rs: Sequence[float], periods_per_year: int = PERIODS_PER_YEAR) -> Optional[float]:
    """几何平均 → **年化**收益。

    只做 `acc**(1/n)-1` 得到的是「每期」几何均值（季度约 2.4%），
    与 performance_metrics 的年化（9.9%）不是同一量纲——2026-12 实测因此把
    年化超额算成 7.5pp（真实约 −0.2pp）。年化必须按每年期数换算。
    """
    acc = 1.0
    for r in rs:
        acc *= (1.0 + r)
    if acc <= 0:
        return None
    return acc ** (periods_per_year / len(rs)) - 1.0


def paired_excess_ci(rets: Sequence[Optional[float]], bench: Sequence[Optional[float]],
                     iters: int = BOOTSTRAP_ITERS, seed: int = BOOTSTRAP_SEED) -> tuple:
    """组合**年化**超额 vs 基准的配对 bootstrap 95% CI。

    对累计收益 bootstrap 没有意义：重采样季度后复利会把上界推到几百倍
    （2026-12 实测 [-28%, 1604%]）。改为同一组季度索引同时取组合与基准、
    比较年化之差——回答的是「是否稳定跑赢」。
    """
    pairs = [(r, b) for r, b in zip(rets, bench) if r is not None and b is not None]
    n = len(pairs)
    if n < 8:
        return (None, None)
    rng = random.Random(seed)
    diffs = []
    for _ in range(iters):
        idx = [rng.randrange(n) for _ in range(n)]
        p_ = _geom_annual([pairs[i][0] for i in idx])
        b_ = _geom_annual([pairs[i][1] for i in idx])
        if p_ is not None and b_ is not None:
            diffs.append(p_ - b_)
    if not diffs:
        return (None, None)
    diffs.sort()
    return diffs[int(0.025 * len(diffs))], diffs[int(0.975 * len(diffs))]


def turnover_ratio(prev: set, cur: set) -> float:
    """本期换手比例（0=完全继承上期持仓，1=全换）。

    与 backtest_portfolio.run_portfolio 同口径：1 - |交集| / |并集|。
    成本按此缩放——矩阵若按满额 2×cost 计费，会把「只换了一半持仓」的
    组合多收一倍费用（2026-12 实测导致 abs/all 比引擎 L3 低 14pp）。
    """
    if not prev:
        return 1.0
    union = max(len(cur | prev), 1)
    return 1.0 - len(cur & prev) / union


def yearly_returns(rets: Sequence[Optional[float]],
                   dates: Sequence[date]) -> Dict[int, float]:
    """按调仓日所属年份复利。"""
    out: Dict[int, float] = {}
    acc: Dict[int, float] = {}
    for r, d in zip(rets, dates):
        if r is None:
            continue
        acc[d.year] = acc.get(d.year, 1.0) * (1.0 + r)
    for y, v in acc.items():
        out[y] = v - 1.0
    return out


def excess_series(rets: Sequence[Optional[float]],
                  bench: Sequence[Optional[float]]) -> List[Optional[float]]:
    """逐期相对基准超额（几何差）。"""
    return [None if r is None or b is None else (1.0 + r) / (1.0 + b) - 1.0
            for r, b in zip(rets, bench)]


# ---------------------------------------------------------------- 主流程
def roe_median(lookup: BacktestLookup, code: str, asof: date, n: int = 5) -> Optional[float]:
    """T 时点可见的最近 n 个年报 ROE 中位数（与现网 roe_5y_median 同口径，周期股用）。"""
    recs = [f for f in lookup._fin_recs.get(code, []) if lookup._fin_visible(f, asof)]
    if not recs:
        return None
    recs.sort(key=lambda f: f.get("year") or 0, reverse=True)
    vals = [f.get("roe") for f in recs[:n] if f.get("roe") is not None]
    return float(statistics.median(vals)) if vals else None


def run_matrix(lookup: BacktestLookup, start: date, end: date,
               universes: Sequence[str] = UNIVERSES,
               judges: Sequence[str] = JUDGES,
               freq: str = "quarterly") -> dict:
    """跑 (universe × judge) 矩阵，返回 {key: {"rets": [...], "sizes": [...]}} 与调仓日。"""
    days = lookup.trading_days
    rebals = rebalance_dates(days, start, end, freq=freq)
    all_codes = sorted(lookup.prices.keys())
    series: Dict[str, dict] = {(u, j): {"rets": [], "sizes": [], "turnover": []}
                               for u in universes for j in judges}
    prev_pool: Dict[tuple, set] = {key: set() for key in series}

    for i, T in enumerate(rebals):
        build = build_day_after(days, T, offset=1)
        # 末季没有下一调仓日 → 不结算该期（与 backtest_portfolio.run_portfolio 一致）。
        # 若用 days[-1] 补一个残季，末端那一期约 +9.5% 会被计入，使同一策略比引擎
        # 口径高 24pp（2026-12 实测 178.14% vs 154.05%，53/54 期逐位相同）
        settle = rebals[i + 1] if i + 1 < len(rebals) else None
        if build is None or settle is None:
            for key in series:
                series[key]["rets"].append(None)
                series[key]["sizes"].append(0)
                series[key]["turnover"].append(None)
            continue

        caps: Dict[str, Optional[float]] = {}
        prs: Dict[str, Optional[float]] = {}
        norms: Dict[str, Optional[float]] = {}
        l2: List[str] = []

        for code in all_codes:
            dd = lookup.delist.get(code)
            if dd is not None and dd <= T:
                continue
            ld = lookup.listdt.get(code)
            if ld is not None and ld >= T:
                continue
            price = lookup.price(code, T)
            if not price:
                continue
            shares = lookup.total_shares(code, T)
            caps[code] = price * shares if shares and shares > 1.0 else None

            real, ttm = real_dividend_yield(code, T, lookup), ttm_dividend_yield(code, T, lookup)
            if real is None or ttm is None or not (ttm > YIELD_THR and real > YIELD_THR):
                continue
            l2.append(code)
            prf = factor_pr(code, T, lookup)
            prs[code] = prf.pr
            roe5 = roe_median(lookup, code, T)
            norms[code] = (round(prf.pe_ttm / roe5, 2)
                           if prf.pe_ttm is not None and roe5 and roe5 > 0 else None)

        industries = {c: lookup.industry(c, T) for c in l2}
        for u in universes:
            pool = select_universe(l2, caps, u, industries)
            sub_prs = {c: prs.get(c) for c in pool}
            sub_norms = {c: norms.get(c) for c in pool}
            for j in judges:
                codes = JUDGE_FNS[j](sub_prs, sub_norms)
                cur = set(codes)
                to = turnover_ratio(prev_pool[(u, j)], cur)
                ret = portfolio_total_return(lookup, codes, build, settle,
                                             cost=COST, turnover_ratio=to)
                prev_pool[(u, j)] = cur
                series[(u, j)]["rets"].append(ret)
                series[(u, j)]["sizes"].append(len(codes))
                series[(u, j)]["turnover"].append(to)

    return {"rebalance_dates": rebals, "series": series}


def summarize(result: dict, bench_rets: Sequence[Optional[float]]) -> List[dict]:
    """矩阵 → 每行指标（累计/年化/超额/夏普/回撤/只数/CI/逐年）。"""
    rebals = result["rebalance_dates"]
    rows = []
    for (u, j), s in result["series"].items():
        rets = s["rets"]
        perf = performance_metrics({"x": rets}, rebals)["x"]
        bench_total = cum(list(bench_rets))
        lo, hi = paired_excess_ci(rets, bench_rets)
        bench_ann = _geom_annual([b for b in bench_rets if b is not None])
        rows.append({
            "universe": u, "judge": j,
            "cumulative": perf["cumulative"],
            "annualized": perf["annualized"],
            "excess_cum": perf["cumulative"] - bench_total,
            "excess_ann": (perf["annualized"] - bench_ann
                           if bench_ann is not None else None),
            "sharpe": perf["sharpe"],
            "max_drawdown": perf["max_drawdown"],
            "avg_size": (sum(s["sizes"]) / len(s["sizes"])) if s["sizes"] else 0.0,
            "ci_lo": lo, "ci_hi": hi,
            "yearly": yearly_returns(rets, rebals),
        })
    rows.sort(key=lambda r: -r["annualized"])
    return rows


def render_markdown(rows: List[dict], bench: dict, start: date, end: date) -> str:
    """矩阵结果 → markdown 表（报告 V4 直接引用）。"""
    def p(x, prec=1):
        return "—" if x is None else f"{x * 100:.{prec}f}%"

    lines = [
        f"### ③ 判据 × universe 对照（{start} → {end}，季度调仓，税后分红，双边 0.3%）",
        "",
        f"基准 中证红利全收益：累计 {p(bench['cumulative'])}、年化 {p(bench['annualized'])}",
        "",
        "| universe | 判据 | 累计 | 年化 | 年化超额 | 超额 95% CI | 夏普 | 回撤 | 季均只数 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        ci = "—" if r["ci_lo"] is None else f"[{p(r['ci_lo'])}, {p(r['ci_hi'])}]"
        lines.append(
            f"| {r['universe']} | {r['judge']} | {p(r['cumulative'])} | {p(r['annualized'])} "
            f"| {p(r.get('excess_ann'))} | {ci} | {r['sharpe']:.2f} "
            f"| {p(r['max_drawdown'])} | {r['avg_size']:.0f} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="漏斗③ 判据形式 × universe 对照回测")
    parser.add_argument("--db", default=str(PROJECT_ROOT / "data" / "backtest.db"))
    parser.add_argument("--start", default=DEFAULT_START.isoformat())
    parser.add_argument("--end", default=DEFAULT_END.isoformat())
    parser.add_argument("--freq", default="quarterly",
                        choices=["quarterly", "semiannual"])
    parser.add_argument("--universes", default=",".join(UNIVERSES))
    parser.add_argument("--judges", default=",".join(JUDGES))
    parser.add_argument("--out", default="", help="markdown 输出路径")
    args = parser.parse_args()

    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    universes = [u for u in args.universes.split(",") if u]
    judges = [j for j in args.judges.split(",") if j]
    for u in universes:
        assert u in UNIVERSES, f"未知 universe: {u}"
    for j in judges:
        assert j in JUDGES, f"未知判据: {j}"

    lookup = BacktestLookup(args.db)
    print(f"股票 {len(lookup.prices)} 只，交易日 {len(lookup.trading_days)} 个", flush=True)
    result = run_matrix(lookup, start, end, universes, judges, args.freq)

    bench = load_benchmark(lookup.conn, BENCHMARK_CODE, result["rebalance_dates"])
    bench_perf = performance_metrics({"x": bench}, result["rebalance_dates"])["x"]
    rows = summarize(result, bench)

    md = render_markdown(rows, bench_perf, start, end)
    print(md)
    if args.out:
        Path(args.out).write_text(md, encoding="utf-8")
        print(f"已写入 {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
