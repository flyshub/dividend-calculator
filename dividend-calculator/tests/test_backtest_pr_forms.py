"""P1 判据矩阵的纯函数测试（scripts/backtest_pr_forms.py）。

只测判定/universe/统计这些纯逻辑，不触网络、不读回测库；
矩阵实跑由 `python scripts/backtest_pr_forms.py` 单独执行（需 data/backtest.db）。
"""
import importlib.util
from datetime import date
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _load():
    spec = importlib.util.spec_from_file_location(
        "backtest_pr_forms", SCRIPTS / "backtest_pr_forms.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load()


class TestJudges:
    def test_abs_filters_missing_and_high(self):
        prs = {"a": 0.5, "b": 1.0, "c": 1.01, "d": None, "e": -0.2}
        assert M.judge_abs(prs) == ["a", "b", "e"]  # 边界含 1.0；None 不入选

    def test_pct_takes_lowest_share(self):
        prs = {c: float(i) for i, c in enumerate("abcdefghij")}
        assert M.judge_pct(prs, 0.30) == ["a", "b", "c"]   # round(10*0.3)=3
        assert M.judge_pct(prs, 0.50) == ["a", "b", "c", "d", "e"]

    def test_pct_ignores_invalid(self):
        # 只有 1 个有效 PR 时，50% 至少取 1 只；None 不参与排序
        assert M.judge_pct({"a": None, "b": 5.0, "c": 1.0}, 0.5) == ["c"]
        prs = {"a": None, "b": 5.0, "c": 1.0, "d": 9.0, "e": 0.5}
        assert M.judge_pct(prs, 0.5) == ["c", "e"]

    def test_pct_never_empty_when_any_valid(self):
        assert M.judge_pct({"a": 3.0}, 0.30) == ["a"]

    def test_norm_same_semantics_on_norms(self):
        assert M.judge_norm({"a": 0.8, "b": 1.2, "c": None}) == ["a"]


class TestUniverse:
    def test_all_keeps_everything(self):
        caps = {"a": 1e8, "b": None}
        assert M.select_universe(["a", "b"], caps, "all") == ["a", "b"]

    def test_ex_micro_drops_small_and_unknown(self):
        caps = {"big": 100e8, "small": 10e8, "unknown": None}
        assert M.select_universe(["big", "small", "unknown"], caps, "ex_micro") == ["big"]

    def test_top800_by_cap(self):
        caps = {f"c{i}": (i + 1) * 1e8 for i in range(1000)}
        codes = list(caps)
        picked = M.select_universe(codes, caps, "top800")
        assert len(picked) == 800
        assert "c999" in picked and "c0" not in picked

    def test_top_n_capped_by_pool(self):
        caps = {"a": 5e8, "b": 3e8}
        assert M.select_universe(["a", "b"], caps, "top800") == ["a", "b"]


class TestStats:
    def test_bootstrap_deterministic_and_ordered(self):
        rets = [0.01, -0.02, 0.03, 0.0, 0.01, -0.01, 0.02, 0.01]
        lo1, hi1 = M.block_bootstrap_ci(rets, iters=200, seed=7)
        lo2, hi2 = M.block_bootstrap_ci(rets, iters=200, seed=7)
        assert (lo1, hi1) == (lo2, hi2)
        assert lo1 <= hi1

    def test_bootstrap_needs_eight_periods(self):
        assert M.block_bootstrap_ci([0.01] * 5) == (None, None)

    def test_yearly_compounds_by_rebalance_year(self):
        rets = [0.10, 0.10, -0.50]
        dates = [date(2020, 3, 31), date(2020, 6, 30), date(2021, 3, 31)]
        out = M.yearly_returns(rets, dates)
        assert abs(out[2020] - (1.1 * 1.1 - 1)) < 1e-12
        assert abs(out[2021] + 0.5) < 1e-12

    def test_excess_is_geometric(self):
        out = M.excess_series([0.10], [0.05])
        assert abs(out[0] - (1.10 / 1.05 - 1)) < 1e-12

    def test_excess_propagates_missing(self):
        assert M.excess_series([None], [0.05]) == [None]
        assert M.excess_series([0.1], [None]) == [None]


class TestRender:
    def test_markdown_has_header_and_rows(self):
        rows = [{"universe": "all", "judge": "abs", "cumulative": 0.5,
                 "annualized": 0.05, "excess_cum": -0.1, "sharpe": 0.3,
                 "max_drawdown": 0.2, "avg_size": 30.0, "ci_lo": 0.1,
                 "ci_hi": 0.9, "yearly": {}}]
        bench = {"cumulative": 2.0, "annualized": 0.1}
        md = M.render_markdown(rows, bench, date(2013, 1, 1), date(2026, 8, 10))
        assert "| universe | 判据 |" in md
        assert "| all | abs |" in md
        assert "[10.0%, 90.0%]" in md
