#!/usr/bin/env python3
"""P0 复现闸门：新构建的 backtest.db 跑出的 V3 headline 必须与报告一致。

为什么需要它：P1 的结论（哪种 ③ 判据更好）只有在**同一份数据、同一套口径**下
才有意义。V3 报告记录的是 2026-08 那次全量构建的结果；重建后如果 headline 对不上，
说明数据或口径变了，此时跑 P1 得到的差异无法归因，必须先解释清楚再往下走。

判据：六个组合的**累计收益**与 V3 相差 ≤ TOLERANCE_PP 个百分点。
年化由累计推导（同一调仓序列），因此只比累计即可。

用法:
    python scripts/check_v3_reproduction.py --report /tmp/v3_repro.md
    python scripts/check_v3_reproduction.py --report r.md --tolerance 0.5
"""
import argparse
import re
import sys

# docs/BACKTEST_REPORT_V3.md §3（2026-08 构建，2013-01-01 → 2026-08-10）
V3_CUMULATIVE_PCT = {
    "全A等权": 228.77,
    "+L2": 230.26,
    "+L3": 102.30,
    "+L4=全漏斗": 89.49,
    "中证红利全收益": 250.62,
    "沪深300全收益": 171.89,
}
TOLERANCE_PP = 1.0

_ROW = re.compile(
    r"^\|\s*(全A等权|\+L2|\+L3|\+L4=全漏斗|中证红利全收益|沪深300全收益)\s*"
    r"\|\s*(-?\d+(?:\.\d+)?)%\s*\|\s*(-?\d+(?:\.\d+)?)%\s*\|",
    re.MULTILINE,
)


_SECTION3 = re.compile(r"##\s*§3\s*组合绩效.*?(?=\n##\s*§3\.1|\Z)", re.S)


def parse_cumulative(markdown: str) -> dict:
    """报告 §3 表格 → {组合: 累计收益%}。

    只解析 §3（含税后分红复投的组合绩效）。§2 是同名组合的**纯价格**口径
    （V3 里 99.35% vs §3 的 228.77%），混进来会拿错数字——2026-12 实测踩过：
    `+L4=全漏斗` 取到 §2 的 28.30% 而非 §3 的 106.71%，闸门误报。
    """
    m = _SECTION3.search(markdown)
    section = m.group(0) if m else markdown
    out = {}
    for hit in _ROW.finditer(section):
        label, cum = hit.group(1), float(hit.group(2))
        out.setdefault(label, cum)
    return out


def check(repro: dict, expected: dict = None, tolerance: float = TOLERANCE_PP) -> list:
    """返回不一致项列表；空列表 = 通过。缺失也算不一致（宁红不假绿）。"""
    expected = V3_CUMULATIVE_PCT if expected is None else expected
    problems = []
    for label, want in expected.items():
        got = repro.get(label)
        if got is None:
            problems.append(f"{label}: 报告里没解析到（期望 {want:.2f}%）")
        elif abs(got - want) > tolerance:
            problems.append(
                f"{label}: 实测 {got:.2f}% vs V3 {want:.2f}%（差 {got - want:+.2f}pp > {tolerance}pp）")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="V3 复现闸门")
    ap.add_argument("--report", required=True, help="backtest_report.py 产出的 markdown")
    ap.add_argument("--tolerance", type=float, default=TOLERANCE_PP, help="允许偏差（百分点）")
    args = ap.parse_args()

    text = open(args.report, encoding="utf-8").read()
    repro = parse_cumulative(text)
    print("解析到的累计收益：")
    for label in V3_CUMULATIVE_PCT:
        print(f"  {label:16s} {repro.get(label, float('nan')):8.2f}%")

    problems = check(repro, tolerance=args.tolerance)
    if problems:
        print("\n✗ 复现失败（先解释数据/口径差异，再跑 P1）：")
        for p in problems:
            print(f"  - {p}")
        return 1
    print(f"\n✓ 复现通过：六个组合累计收益与 V3 相差均 ≤ {args.tolerance}pp")
    return 0


if __name__ == "__main__":
    sys.exit(main())
