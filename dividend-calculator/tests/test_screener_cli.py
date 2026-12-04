"""选股器 CLI/编排测试（spec #67，工单 #74）。

覆盖 run_screener 编排 + CSV 输出，全部注入/替换模块级函数，不碰网络：
- run_screener：四级漏斗串联、漏斗递减、返回 FunnelResult
- write_csv：stdout 与文件两种模式

判定语义由 test_screening.py（漏斗级）覆盖；此处验证编排层接线与 CLI 契约。
先例：tests/test_screener_*.py（各层）、tests/test_web.py（CLI 冒烟）。
"""
import io
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.screener import run_screener, write_csv
from src.screener_cache import (
    DividendSnapshot,
    FinanceSnapshot,
    QuoteSnapshot,
    ScreenerCache,
)


def _seed_cache(cache):
    """注入 3 只股票：2 只通过全部层，1 只卡在漏斗②。"""
    for code, name in [("600900", "长江电力"), ("600987", "航民股份"), ("600919", "江苏银行")]:
        cache.upsert_quote(QuoteSnapshot(
            code=code, name=name, price=10, pe_ttm=8.0, pb=1.0,
            total_shares=1e9, market_cap=1e10, quote_time="", source="腾讯"))
        cache.upsert_finance(FinanceSnapshot(
            code=code, roe_latest=16.0, roe_period="2025年报",
            net_profit_annual=1e9, payout_ratio=0.5, finance_source="东财"))
    # 600900/600987 高股息过漏斗②；600919 低股息被拒
    # total_dividend 按 real_yield 反推（市值 1e10）：total = real/100 × 1e10
    for code, real in [("600900", 6.0), ("600987", 6.5), ("600919", 2.0)]:
        cache.upsert_dividend(DividendSnapshot(
            code=code, real_yield=real, ttm_yield=real + 0.5,
            real_yield_year="2025", ttm_period="p",
            total_dividend=real / 100.0 * 1e10, ttm_dividend=(real + 0.5) / 100.0 * 1e10,
            dividend_source="mootdx"))


class TestRunScreener:
    @patch("src.screener._load_stock_list", return_value=["600900", "600987", "600919"])
    @patch("src.screener_quotes.fetch_all_quotes")
    @patch("src.screener_sustainability.make_sustainability_evaluator")
    def test_four_funnel_pipeline(self, mock_sus, mock_fetch, mock_list, tmp_path, capsys):
        cache = ScreenerCache(tmp_path / "s.db")
        _seed_cache(cache)

        def fake_fetch(codes, cache=None):
            return [cache.get_quote(c) for c in codes if cache.get_quote(c) is not None]

        mock_fetch.side_effect = fake_fetch
        # 可持续性评估注入：全通过（判定语义由 test_screening.py 覆盖）
        mock_sus.return_value = lambda candidate: "可持续"
        result = run_screener(
            cache, min_ttm=5.0, min_real=5.0,
            forward_evaluator=lambda c: SimpleNamespace(
                forward_status="ok", forward_year=2026, forward_yield_before_tax=4.0))
        assert mock_sus.called, "make_sustainability_evaluator 应被调用"
        # 漏斗② 拒掉 600919（低股息），应剩 2 只
        codes = {c.code for c in result.candidates}
        assert "600900" in codes, f"应含 600900, 实际 {codes}"
        assert "600987" in codes
        assert "600919" not in codes
        assert result.stage_counts == [3, 2, 2, 2]
        # 编排层打印各层计数（stderr）
        err = capsys.readouterr().err
        assert "漏斗① 行情可用: 3 只" in err
        assert "漏斗② 真实股息率>5.0%: 2 只" in err
        assert "漏斗④ 可持续性" in err

    def test_limit_caps_codes(self, tmp_path):
        cache = ScreenerCache(tmp_path / "s.db")
        with patch("src.screener._load_stock_list", return_value=[f"{600000+i}" for i in range(50)]):
            # limit=10 → 只扫前 10
            with patch("src.screener_quotes.fetch_all_quotes", return_value=[]) as m:
                run_screener(cache, limit=10)
                # 传入 fetch_all_quotes 的 codes 应被裁剪到 10
                called_codes = m.call_args[0][0]
                assert len(called_codes) == 10


    @patch("src.screener._load_stock_list", return_value=["600900", "600987"])
    @patch("src.screener_quotes.fetch_all_quotes")
    @patch("src.screener_sustainability.make_sustainability_evaluator")
    def test_forward_enrichment_fills_candidates(self, mock_sus, mock_fetch, mock_list,
                                                 tmp_path, capsys):
        """漏斗结束后逐只填充前瞻结果，随 CSV 行输出（#157，不进漏斗判定）。"""
        from types import SimpleNamespace
        from src.screening import build_output_rows

        cache = ScreenerCache(tmp_path / "s.db")
        _seed_cache(cache)
        mock_fetch.side_effect = lambda codes, cache=None: [
            cache.get_quote(c) for c in codes if cache.get_quote(c) is not None]
        mock_sus.return_value = lambda candidate: "可持续"

        seen = []

        def fake_forward(candidate):
            seen.append(candidate.code)
            return SimpleNamespace(forward_status="ok", forward_year=2026,
                                   forward_yield_before_tax=4.567)

        result = run_screener(cache, forward_evaluator=fake_forward)
        assert sorted(seen) == ["600900", "600987"]
        assert all(c.forward is not None for c in result.candidates)
        rows = build_output_rows(result)
        assert all(r["前瞻股息率%"] == 4.57 for r in rows)
        assert all(r["前瞻状态"] == "ok" for r in rows)
        assert "前瞻股息率: 2/2 可估" in capsys.readouterr().err

    @pytest.mark.parametrize("forecast_factory,expected", [
        (lambda: [], "no_coverage"),
        (lambda: None, "fetch_error"),
        (lambda: [{"YEAR1": 2025, "YEAR_MARK1": "A", "EPS1": 1.0,
                   "YEAR2": 2026, "YEAR_MARK2": "E", "EPS2": -2.0,
                   "RATING_ORG_NUM": 5}], "no_positive_eps"),
    ])
    @patch("src.screener._load_stock_list", return_value=["600900", "600987"])
    @patch("src.screener_quotes.fetch_all_quotes")
    @patch("src.screener_sustainability.make_sustainability_evaluator")
    def test_forward_unestimable_statuses_reach_rows(self, mock_sus, mock_fetch, mock_list,
                                                     forecast_factory, expected, tmp_path):
        """真实评估器接进编排：无覆盖/取数失败/预测亏损 → 数值空、状态与财年如实输出；
        缺快照的另一只 → missing_inputs（两种不可估来源在同一张表里可区分，#157/#158）。"""
        import json
        from src.screening import build_output_rows
        from src.screener_cache import SustainabilitySnapshot
        from src.screener_forward import make_forward_evaluator

        cache = ScreenerCache(tmp_path / "s.db")
        _seed_cache(cache)
        shares = 1e9
        cache.upsert_sustainability(SustainabilitySnapshot(
            code="600900",
            dividend_rows=json.dumps([
                {"REPORT_DATE": f"{y}-12-31", "PRETAX_BONUS_RMB": 3.0,
                 "ASSIGN_PROGRESS": "实施", "EX_DIVIDEND_DATE": f"{y + 1}-06-20",
                 "TOTAL_SHARES": shares}
                for y in (2023, 2024, 2025)]),
            financial_rows=json.dumps([
                {"REPORT_DATE": f"{y}-12-31", "ROEJQ": 16.0, "PARENTNETPROFIT": 1e9}
                for y in (2023, 2024, 2025)]),
            source="东财"))
        mock_fetch.side_effect = lambda codes, cache=None: [
            cache.get_quote(c) for c in codes if cache.get_quote(c) is not None]
        mock_sus.return_value = lambda candidate: "可持续"

        ev = make_forward_evaluator(
            cache, forecast_fetcher=lambda code: forecast_factory(),
            # 600987 无快照 → 本测试把按需补拉模拟成取数失败，避免触网
            dividend_fetcher=lambda code: (None if code == "600987" else []),
            financial_fetcher=lambda code: [])
        result = run_screener(cache, forward_evaluator=ev)
        rows = {r["代码"]: r for r in build_output_rows(result)}

        assert rows["600900"]["前瞻状态"] == expected
        assert rows["600900"]["前瞻股息率%"] == ""
        assert rows["600900"]["前瞻财年"] == 2026
        assert rows["600987"]["前瞻状态"] == "fetch_error", "补拉失败走取数失败，不误报缺失"
        assert rows["600987"]["前瞻股息率%"] == ""

    @patch("src.screener._load_stock_list", return_value=["600900", "600987"])
    @patch("src.screener_quotes.fetch_all_quotes")
    @patch("src.screener_sustainability.make_sustainability_evaluator")
    def test_single_forward_failure_isolated(self, mock_sus, mock_fetch, mock_list, tmp_path, capsys):
        """#159：单只评估器抛异常 → 该行 fetch_error，其余行正常，进程不中断。"""
        from types import SimpleNamespace
        from src.screening import build_output_rows

        cache = ScreenerCache(tmp_path / "s.db")
        _seed_cache(cache)
        mock_fetch.side_effect = lambda codes, cache=None: [
            cache.get_quote(c) for c in codes if cache.get_quote(c) is not None]
        mock_sus.return_value = lambda candidate: "可持续"

        def flaky(candidate):
            if candidate.code == "600900":
                raise RuntimeError("快照 JSON 损坏")
            return SimpleNamespace(forward_status="ok", forward_year=2026,
                                   forward_yield_before_tax=4.5)

        result = run_screener(cache, forward_evaluator=flaky)
        rows = {r["代码"]: r for r in build_output_rows(result)}
        assert rows["600900"]["前瞻状态"] == "fetch_error"
        assert rows["600900"]["前瞻股息率%"] == ""
        assert rows["600900"]["前瞻财年"] == 2026
        assert rows["600987"]["前瞻状态"] == "ok"
        assert "前瞻股息率: 1/2 可估" in capsys.readouterr().err

    @patch("src.screener._load_stock_list", return_value=[f"{600000 + i}" for i in range(12)])
    @patch("src.screener_quotes.fetch_all_quotes")
    @patch("src.screener_sustainability.make_sustainability_evaluator")
    def test_batch_failure_guard_clears_column_and_warns(self, mock_sus, mock_fetch,
                                                         mock_list, tmp_path, capsys):
        """#159：发起请求 ≥10 行且失败率 >50% → 整列留空 + ::warning::，CSV 照常产出。"""
        from types import SimpleNamespace
        from src.screening import build_output_rows

        cache = ScreenerCache(tmp_path / "s.db")
        for i in range(12):
            code = f"{600000 + i}"
            cache.upsert_quote(QuoteSnapshot(code=code, name="测试", price=10, pe_ttm=8.0,
                                             pb=1.0, total_shares=1e9, market_cap=1e10,
                                             quote_time="", source="腾讯"))
            cache.upsert_finance(FinanceSnapshot(code=code, roe_latest=16.0,
                                                 roe_period="2025年报", net_profit_annual=1e9,
                                                 payout_ratio=0.5, finance_source="东财"))
            cache.upsert_dividend(DividendSnapshot(
                code=code, real_yield=6.0, ttm_yield=6.5, real_yield_year="2025",
                ttm_period="p", total_dividend=6e8, ttm_dividend=6.5e8,
                dividend_source="mootdx"))
        mock_fetch.side_effect = lambda codes, cache=None: [
            cache.get_quote(c) for c in codes if cache.get_quote(c) is not None]
        mock_sus.return_value = lambda candidate: "可持续"

        def mostly_failing(candidate):
            status = "fetch_error" if int(candidate.code) < 600007 else "ok"
            return SimpleNamespace(
                forward_status=status, forward_year=2026,
                forward_yield_before_tax=5.0 if status == "ok" else None)

        result = run_screener(cache, forward_evaluator=mostly_failing)
        rows = build_output_rows(result)
        assert len(rows) == 12, "CSV 行照常产出"
        assert all(r["前瞻股息率%"] == "" and r["前瞻状态"] == "" for r in rows), \
            "护栏触发后三列全部留空"
        assert "::warning::" in capsys.readouterr().out

    @patch("src.screener._load_stock_list", return_value=["600900"])
    @patch("src.screener_quotes.fetch_all_quotes")
    @patch("src.screener_sustainability.make_sustainability_evaluator")
    def test_with_forward_false_skips_enrichment(self, mock_sus, mock_fetch, mock_list, tmp_path):
        cache = ScreenerCache(tmp_path / "s.db")
        _seed_cache(cache)
        mock_fetch.side_effect = lambda codes, cache=None: [
            cache.get_quote(c) for c in codes if cache.get_quote(c) is not None]
        mock_sus.return_value = lambda candidate: "可持续"

        def boom(candidate):
            raise AssertionError("with_forward=False 不应调用前瞻评估器")

        result = run_screener(cache, with_forward=False, forward_evaluator=boom)
        assert all(c.forward is None for c in result.candidates)


class TestWriteCsv:
    def test_writes_stdout(self):
        rows = [{"代码": "600900", "名称": "长江电力", "真实股息率%": 6.0}]
        buf = io.StringIO()
        with redirect_stdout(buf):
            write_csv(rows, "-")
        out = buf.getvalue()
        assert "代码,名称,真实股息率%" in out
        assert "600900" in out

    def test_writes_file(self, tmp_path):
        f = tmp_path / "out.csv"
        rows = [{"代码": "600900", "名称": "长江电力", "真实股息率%": 6.0}]
        write_csv(rows, str(f))
        assert f.exists()
        assert "600900" in f.read_text(encoding="utf-8")

    def test_empty_writes_header(self, tmp_path):
        """空结果也写完整 12 列表头（含行业），否则 export 表头校验会拦截。"""
        from src.screening import FIELDS
        f = tmp_path / "out.csv"
        write_csv([], str(f))
        assert f.exists()
        header = f.read_text(encoding="utf-8").strip()
        assert header == ",".join(FIELDS)


class TestDualProfile:
    """双口径：一次运行产出 strict（①②③④）与 loose（①②④）两套结果。

    依据 V4 §3.1：宽口径不应用 PR 过滤，但 PR 值仍要输出供页面对照。
    """

    @patch("src.screener._load_stock_list", return_value=["600900"])
    @patch("src.screener_quotes.fetch_all_quotes")
    @patch("src.screener_sustainability.make_sustainability_evaluator")
    def test_loose_keeps_high_pr_candidate(self, mock_sus, mock_fetch, mock_list, tmp_path):
        """同一只股票 PR=6（高估）：严格口径淘汰、宽口径保留，PR 值仍写出。"""
        cache = ScreenerCache(tmp_path / "s.db")
        cache.upsert_quote(QuoteSnapshot(
            code="600900", name="长江电力", price=10, pe_ttm=30.0, pb=1.0,
            total_shares=1e9, market_cap=1e10, quote_time="", source="腾讯"))
        cache.upsert_finance(FinanceSnapshot(
            code="600900", roe_latest=5.0, roe_period="2025年报",
            net_profit_annual=1e9, payout_ratio=0.5, finance_source="东财"))
        cache.upsert_dividend(DividendSnapshot(
            code="600900", real_yield=6.0, ttm_yield=6.5, real_yield_year="2025",
            ttm_period="p", total_dividend=6e8, ttm_dividend=6.5e8,
            dividend_source="东财"))
        mock_fetch.side_effect = lambda codes, cache=None: [
            cache.get_quote(c) for c in codes if cache.get_quote(c) is not None]
        mock_sus.return_value = lambda candidate: "可持续"

        strict = run_screener(cache, refresh_quotes=True, with_forward=False, skip_pr=False)
        loose = run_screener(cache, refresh_quotes=False, with_forward=False, skip_pr=True)

        assert strict.candidates == [], "PR 6.0 属高估，严格口径应淘汰"
        assert strict.pr_reject_reasons.get("高估") == 1
        assert len(loose.candidates) == 1, "宽口径不看 PR，②④ 通过即入选"
        assert loose.candidates[0].pr == 6.0, "宽口径仍要计算 PR 供展示"
        assert loose.candidates[0].valuation_zone == "高估"

    def test_memo_evaluator_calls_once_per_code(self):
        from src.screener import _memo_forward_evaluator
        calls = []

        def ev(c):
            calls.append(c.code)
            return "sentinel-" + c.code
        memo = _memo_forward_evaluator(ev)
        c1, c2 = SimpleNamespace(code="600900"), SimpleNamespace(code="600987")
        assert memo(c1) == "sentinel-600900"
        assert memo(c1) == "sentinel-600900"
        assert memo(c2) == "sentinel-600987"
        assert calls == ["600900", "600987"]


class TestProfileBothCli:
    """CLI 契约：--profile both 一次运行写两套 CSV 到各自目录（S3/S4）。"""

    def test_main_writes_two_csv_dirs(self, monkeypatch):
        import sys as _sys
        import src.screener as sc

        calls = []

        class _Cache:
            def __init__(self, *a, **kw):
                pass

        sentinel = SimpleNamespace(candidates=[])
        monkeypatch.setattr(sc, "ScreenerCache", _Cache)
        monkeypatch.setattr(sc, "run_screener", lambda cache, **kw: (
            calls.append(("run", kw.get("skip_pr"), kw.get("refresh_quotes"))) or sentinel))
        monkeypatch.setattr(sc, "build_output_rows", lambda r: [{"代码": "600900"}])
        monkeypatch.setattr(sc, "write_csv", lambda rows, out, out_dir=None: (
            calls.append(("write", str(out_dir)))))

        monkeypatch.setattr(_sys, "argv",
                            ["screener", "--profile", "both", "--refresh", "quotes"])
        assert sc.main() == 0

        runs = [c for c in calls if c[0] == "run"]
        assert runs == [("run", False, True), ("run", True, False)], \
            "两套口径：先 strict（刷新行情）、后 loose（读缓存）"
        writes = [c[1] for c in calls if c[0] == "write"]
        assert len(writes) == 2 and writes[0] != writes[1]
        assert writes[0].endswith("data/screener") and writes[1].endswith("data/screener_loose")
