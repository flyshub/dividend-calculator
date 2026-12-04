"""选股漏斗 deep module 测试（spec #67，工单 #68；ADR-0001）。

覆盖漏斗级判定（run_funnel）：
- ① 行情可用 / ② 真实+TTM 双阈值（严格 >）/ ③ PR 估值区间 / ④ 可持续性 verdict
- 降级回退（#81/#82）：total/ttm_dividend 缺失 → 用快照旧值；统计进 FunnelResult
- default_pr_evaluator 纯计算；build_output_rows 11 列契约 + 排序
全部离线：注入假快照与假评估回调，不碰网络/缓存。
"""
import pytest

from src.screening import (
    DEFAULT_MIN_REAL,
    DEFAULT_MIN_TTM,
    DEFAULT_PR_ZONE,
    DEFAULT_SUS_VERDICT,
    FIELDS,
    FunnelCandidate,
    FunnelConfig,
    FunnelResult,
    PrValuation,
    build_output_rows,
    compute_real_yield,
    default_pr_evaluator,
    run_funnel,
)
from src.screener_cache import DividendSnapshot, FinanceSnapshot, QuoteSnapshot


_MISSING = object()


def _quote(code="600900", price=10.0, pe=8.0, market_cap=1e11, shares=1e10, pb=1.0):
    return QuoteSnapshot(code=code, name="长江电力", price=price, pe_ttm=pe, pb=pb,
                         total_shares=shares, market_cap=market_cap,
                         quote_time="", source="腾讯")


def _dividend(code="600900", real=6.0, ttm=6.5, total=_MISSING, ttm_total=_MISSING):
    # 默认按市值 1e11 反推总额：total = real/100 × 1e11（与 _quote 默认市值配套）
    if total is _MISSING:
        total = real / 100.0 * 1e11
    if ttm_total is _MISSING:
        ttm_total = ttm / 100.0 * 1e11
    return DividendSnapshot(code=code, real_yield=real, ttm_yield=ttm,
                            real_yield_year="2025", ttm_period="p",
                            total_dividend=total, ttm_dividend=ttm_total,
                            dividend_source="m")


def _finance(code="600900", roe=16.0, roe_5y=None, cyclical=None, payout=0.5):
    return FinanceSnapshot(code=code, roe_latest=roe, roe_period="2025年报",
                           net_profit_annual=1e9, payout_ratio=payout,
                           roe_5y_median=roe_5y, is_cyclical=cyclical,
                           finance_source="东财")


def _candidate(code="600900", **kw):
    data = dict(quote=_quote(code=code), dividend=_dividend(code=code),
                finance=_finance(code=code))
    data.update(kw)
    return FunnelCandidate(code=code, **data)


class TestFunnel1Viability:
    def test_viable_passes(self):
        c = _candidate()
        result = run_funnel([c])
        assert result.stage_counts[0] == 1
        assert c.pass_viability is True

    def test_no_quote_rejected(self):
        assert run_funnel([_candidate(quote=None)]).stage_counts[0] == 0

    def test_zero_price_rejected(self):
        assert run_funnel([_candidate(quote=_quote(price=0))]).stage_counts[0] == 0

    def test_none_market_cap_rejected(self):
        assert run_funnel([_candidate(quote=_quote(market_cap=None))]).stage_counts[0] == 0

    def test_none_shares_rejected(self):
        assert run_funnel([_candidate(quote=_quote(shares=None))]).stage_counts[0] == 0


class TestFunnel2Yield:
    def test_passes_both_above(self):
        c = _candidate()
        result = run_funnel([c])
        assert result.stage_counts[1] == 1
        assert c.pass_yield is True

    def test_rejects_real_below(self):
        c = _candidate(dividend=_dividend(real=4.0, ttm=6.5))
        assert run_funnel([c]).stage_counts[1] == 0

    def test_rejects_ttm_below(self):
        c = _candidate(dividend=_dividend(real=6.0, ttm=4.0))
        assert run_funnel([c]).stage_counts[1] == 0

    def test_boundary_exact_rejected(self):
        # 严格 >：恰好 5.0 不过
        c = _candidate(dividend=_dividend(real=5.0, ttm=6.5))
        assert run_funnel([c]).stage_counts[1] == 0
        c2 = _candidate(dividend=_dividend(real=6.0, ttm=5.0))
        assert run_funnel([c2]).stage_counts[1] == 0

    def test_missing_stored_yield_rejected(self):
        c = _candidate(dividend=_dividend(real=None, ttm=6.5, total=None, ttm_total=None))
        assert run_funnel([c]).stage_counts[1] == 0

    def test_custom_threshold(self):
        c = _candidate(dividend=_dividend(real=4.5, ttm=6.0))
        result = run_funnel([c], FunnelConfig(min_real=4.0))
        assert result.stage_counts[1] == 1

    def test_mixed_pool(self):
        pool = [_candidate("600900"), _candidate("600987",
                dividend=_dividend("600987", real=3.0, ttm=4.0))]
        result = run_funnel(pool, evaluate_sustainability=lambda c: "可持续")
        assert result.stage_counts[1] == 1
        assert [c.code for c in result.candidates] == ["600900"]

    def test_recompute_overrides_stored(self):
        # 存储旧值仅 1%，但 total_dividend/市值 实时重算为 10% → 通过
        c = _candidate(dividend=_dividend(real=1.0, ttm=1.0, total=1e10, ttm_total=1.1e10))
        assert run_funnel([c]).stage_counts[1] == 1

    def test_no_dividend_snapshot_rejected(self):
        assert run_funnel([_candidate(dividend=None)]).stage_counts[1] == 0


class TestFunnel2Fallback:
    """#81/#82 降级语义：缺 total/ttm_dividend → 回退快照旧值，统计进 FunnelResult。"""

    def test_missing_total_dividend_falls_back(self):
        c = _candidate(dividend=_dividend(real=6.0, ttm=6.5, total=None, ttm_total=None))
        result = run_funnel([c])
        assert result.stage_counts[1] == 1
        assert c.used_fallback is True
        assert result.fallback_count == 1
        assert result.fallback_passed == 1

    def test_missing_ttm_only_falls_back_both(self):
        # 仅 ttm_dividend 缺失 → real 与 ttm 一起回退（保持同源）。
        # 夹具刻意让实时重算的 real=10.0 与存储值 6.0 不同：若改成「各自缺失才回退」，
        # real_yield_now 会变成 10.0，下面两条断言会挂。
        c = _candidate(dividend=_dividend(real=6.0, ttm=6.5, total=1e10, ttm_total=None))
        result = run_funnel([c])
        assert result.stage_counts[1] == 1
        assert c.used_fallback is True
        assert result.fallback_count == 1
        assert c.real_yield_now == 6.0
        assert c.ttm_yield_now == 6.5

    def test_fallback_still_enforces_threshold(self):
        # 回退后旧值仍低于阈值 → 不过；统计保留
        c = _candidate(dividend=_dividend(real=3.0, ttm=6.5, total=None, ttm_total=None))
        result = run_funnel([c])
        assert result.stage_counts[1] == 0
        assert result.fallback_count == 1
        assert result.fallback_passed == 0

    def test_no_fallback_silent(self):
        result = run_funnel([_candidate()])
        assert result.fallback_count == 0
        assert result.fallback_passed == 0
        assert result.fallback_reasons == {}

    def test_fallback_reasons_bucket_by_column(self):
        # 仅缺 ttm_dividend（近 12 个月无分红）：不得记成 total_dividend 缺失
        only_ttm = _candidate(dividend=_dividend(real=6.0, ttm=6.5, ttm_total=None))
        assert run_funnel([only_ttm]).fallback_reasons == {"ttm_dividend": 1}

        both = _candidate("600987",
                          dividend=_dividend("600987", real=6.0, ttm=6.5,
                                             total=None, ttm_total=None))
        assert run_funnel([both]).fallback_reasons == {
            "total_dividend": 1, "ttm_dividend": 1}


class TestFunnel3Pr:
    def test_default_evaluator_passes_low_valuation(self):
        c = _candidate()
        result = run_funnel([c])  # PE 8 / ROE 16 = 0.5 → 低估
        assert result.stage_counts[2] == 1
        assert c.pr == pytest.approx(0.5)
        assert c.valuation_zone == "低估"
        assert c.pass_pr is True

    def test_default_evaluator_rejects_overvalued(self):
        c = _candidate(finance=_finance(roe=2.0))  # PR 4.0 → 高估
        assert run_funnel([c]).stage_counts[2] == 0

    def test_missing_roe_unknown_zone_rejected(self):
        c = _candidate(finance=None)
        result = run_funnel([c])
        assert result.stage_counts[2] == 0

    def test_injected_evaluator_used(self):
        c = _candidate()
        result = run_funnel(
            [c],
            evaluate_pr=lambda cand: PrValuation(pr=0.3, valuation_zone="低估", industry="电力"))
        assert result.stage_counts[2] == 1
        assert c.industry == "电力"

    def test_custom_pr_zone(self):
        c = _candidate(finance=_finance(roe=4.0))  # PR 2.0 → 合理
        result = run_funnel([c], FunnelConfig(pr_zone=("合理",)))
        assert result.stage_counts[2] == 1

    def test_low_payout_not_penalized_in_funnel_zone(self):
        """低支付率不放大 PR（2026-11-15 回归）：payout 0.25 的银行仍按基础 PR 判档。

        曾经用修正 PR（N=2）→ PR 1.0「合理偏低」、门槛边缘；现在 PR=0.5「低估」，
        与 V2 回测 L3（基础 PR ≤1.0）同口径。
        """
        c = _candidate(finance=_finance(payout=0.25))
        result = run_funnel([c])
        assert result.stage_counts[2] == 1
        assert c.pr == pytest.approx(0.5)
        assert c.valuation_zone == "低估"

    def test_cyclical_median_affects_funnel_zone(self):
        # 周期股：roe_latest 16 → PR 0.5 低估；中位数 8 → PR 1.0 合理偏低（仍过默认档）
        c = _candidate(finance=_finance(roe=16.0, roe_5y=8.0, cyclical=True))
        result = run_funnel([c])
        assert result.stage_counts[2] == 1
        assert c.pr == pytest.approx(1.0)

    def test_reject_reasons_separate_missing_data_from_expensive(self):
        """③ 淘汰原因分桶：数据缺失与估值不达标要能区分（2026-11 排查靠这个）。"""
        missing = _candidate(code="000001", finance=None)         # 无财务快照 → 无法判定
        expensive = _candidate(code="000002", finance=_finance(roe=2.0))  # PR 4.0 → 高估
        result = run_funnel([missing, expensive])
        assert result.stage_counts[1] == 2
        assert result.stage_counts[2] == 0
        assert result.pr_reject_reasons == {"无法判定": 1, "高估": 1}


class TestFunnel4Sustainability:
    def _run(self, verdict="可持续", **cfg):
        c = _candidate()
        return run_funnel(
            [c],
            FunnelConfig(**cfg),
            evaluate_sustainability=lambda cand: verdict)

    def test_sustainable_passes(self):
        result = self._run("可持续")
        assert result.stage_counts[3] == 1
        assert result.candidates[0].verdict == "可持续"

    def test_weak_passes(self):
        assert self._run("偏弱").stage_counts[3] == 1

    def test_unsustainable_rejected(self):
        assert self._run("不可持续").stage_counts[3] == 0

    def test_unassessed_rejected(self):
        assert self._run("未评估").stage_counts[3] == 0

    def test_default_evaluator_rejects(self):
        # 默认 evaluate_sustainability 返回空串 → 不通过
        assert run_funnel([_candidate()]).stage_counts[3] == 0

    def test_custom_verdict_whitelist(self):
        assert self._run("偏弱", sus_verdict=("偏弱",)).stage_counts[3] == 1

    def test_evaluator_only_called_for_stage3_passers(self):
        calls = []
        bad = _candidate("600987", dividend=_dividend("600987", real=3.0, ttm=4.0))
        result = run_funnel(
            [_candidate("600900"), bad],
            evaluate_sustainability=lambda cand: calls.append(cand.code) or "可持续")
        assert calls == ["600900"], "漏斗② 未通过的候选不应进入可持续性评估"
        assert len(result.candidates) == 1


class TestStageCounts:
    def test_full_pipeline_counts(self):
        pool = [
            _candidate("600900"),                       # 全过
            _candidate("600987"),                       # 全过
            _candidate("600919",
                       dividend=_dividend("600919", real=2.0, ttm=2.5)),  # 卡②
        ]
        result = run_funnel(pool, evaluate_sustainability=lambda c: "可持续")
        assert result.stage_counts == [3, 2, 2, 2]
        assert [c.code for c in result.candidates] == ["600900", "600987"]

    def test_empty_universe(self):
        result = run_funnel([])
        assert result.stage_counts == [0, 0, 0, 0]
        assert result.candidates == []


class TestComputeRealYield:
    def test_basic(self):
        # 分红总额 100亿 / 市值 1000亿 = 10%
        assert compute_real_yield(1e10, 1e11) == pytest.approx(10.0)

    def test_market_cap_change_affects_yield(self):
        assert compute_real_yield(1e10, 2e11) == pytest.approx(5.0)

    def test_none_inputs(self):
        assert compute_real_yield(None, 1e11) is None
        assert compute_real_yield(1e10, None) is None
        assert compute_real_yield(1e10, 0) is None


class TestDefaultPrEvaluator:
    def test_computes_basic_pr(self):
        val = default_pr_evaluator(_candidate())
        assert val.pr == pytest.approx(0.5)
        assert val.valuation_zone == "低估"

    def test_missing_roe_unknown(self):
        val = default_pr_evaluator(_candidate(finance=None))
        assert val.pr is None
        assert val.valuation_zone == "无法判定"

    def test_missing_pe_unknown(self):
        val = default_pr_evaluator(_candidate(quote=_quote(pe=None)))
        assert val.pr is None
        assert val.valuation_zone == "无法判定"

    # ---- 修正 PR（评审 P1-2：漏斗③ 对齐单股页 pr.py:468 优先修正 PR）----

    def test_payout_does_not_change_pr(self):
        """支付率不进选股判据：payout 有值时 PR 仍是 PE/ROE（回测口径）。"""
        val = default_pr_evaluator(_candidate(finance=_finance(payout=0.25)))
        assert val.pr == pytest.approx(0.5)
        assert val.valuation_zone == "低估"

    def test_basic_pr_when_payout_missing(self):
        # payout None → 基础 PR = 8/16 = 0.5（与有 payout 时同值）
        val = default_pr_evaluator(_candidate(finance=_finance(payout=None)))
        assert val.pr == pytest.approx(0.5)
        assert val.valuation_zone == "低估"

    def test_payout_50pct_same_as_basic(self):
        # payout 0.5：修正 PR 等于基础 PR，判据不受口径切换影响
        val = default_pr_evaluator(_candidate(finance=_finance(payout=0.5)))
        assert val.pr == pytest.approx(0.5)

    # ---- 周期股用 5 年 ROE 中位数（Phase 3，对齐 pr.py:460）----

    def test_cyclical_uses_5y_median(self):
        # is_cyclical=True + roe_5y_median=8 → PR = 8/8 = 1.0（而非 roe_latest 16 → 0.5）
        val = default_pr_evaluator(_candidate(
            finance=_finance(roe=16.0, roe_5y=8.0, cyclical=True)))
        assert val.pr == pytest.approx(1.0)
        assert val.valuation_zone == "合理偏低"

    def test_cyclical_without_median_uses_latest(self):
        # is_cyclical=True 但 roe_5y_median 缺失 → 回退 roe_latest
        val = default_pr_evaluator(_candidate(
            finance=_finance(roe=16.0, roe_5y=None, cyclical=True)))
        assert val.pr == pytest.approx(0.5)

    def test_non_cyclical_uses_latest_even_with_median(self):
        # 非周期股即使有 roe_5y_median 也不用（对齐 pr.py：仅周期股 PB-PR 用中位数）
        val = default_pr_evaluator(_candidate(
            finance=_finance(roe=16.0, roe_5y=8.0, cyclical=False)))
        assert val.pr == pytest.approx(0.5)


class TestBuildOutputRows:
    def test_rows_sorted_by_real_yield(self):
        result = FunnelResult(
            stage_counts=[2, 2, 2, 2],
            candidates=[
                _candidate("600900", dividend=_dividend("600900", real=6.0, ttm=6.5)),
                _candidate("600987", dividend=_dividend("600987", real=6.5, ttm=7.0)),
            ],
        )
        rows = build_output_rows(result)
        assert [r["代码"] for r in rows] == ["600987", "600900"]
        assert rows[0]["真实股息率%"] == 6.5
        assert rows[1]["真实股息率%"] == 6.0

    def test_fields_present_and_contract(self):
        c = _candidate()
        c.valuation_zone = "低估"
        c.pr = 0.5
        c.verdict = "可持续"
        c.industry = "电力"
        result = FunnelResult(stage_counts=[1, 1, 1, 1], candidates=[c])
        rows = build_output_rows(result)
        r = rows[0]
        assert list(r.keys()) == FIELDS
        assert r["估值区间"] == "低估"
        assert r["市赚率PR"] == 0.5
        assert r["可持续性"] == "可持续"
        assert r["行业"] == "电力"
        assert r["数据来源"] == "m / 腾讯"

    def test_fallback_candidate_shows_blank_yield(self):
        """输出行如实标注缺失：回退通过但 total_dividend 缺失 → 股息率列空串。"""
        c = _candidate(dividend=_dividend(real=6.0, ttm=6.5, total=None, ttm_total=None))
        c.valuation_zone = "低估"
        c.verdict = "可持续"
        result = FunnelResult(stage_counts=[1, 1, 1, 1], candidates=[c])
        r = build_output_rows(result)[0]
        assert r["真实股息率%"] == ""
        assert r["TTM股息率%"] == ""

    def test_tsr_column_normal(self):
        """TSR 列 = (ROE − 真实股息率×PB) + 真实股息率；默认 pb=1、roe=16、real=6 → 16.0"""
        c = _candidate()
        c.valuation_zone = "低估"
        c.verdict = "可持续"
        result = FunnelResult(stage_counts=[1, 1, 1, 1], candidates=[c])
        r = build_output_rows(result)[0]
        assert r["股东总回报率%"] == 16.0

    def test_tsr_column_cyclical_uses_median(self):
        """周期股 TSR 的 ROE 取 5 年中位数（对齐 PB-市赚率/漏斗③ 先例）。"""
        c = _candidate(quote=_quote(pb=2.0), finance=_finance(roe=16.0, roe_5y=12.0, cyclical=True))
        c.valuation_zone = "低估"
        c.verdict = "可持续"
        result = FunnelResult(stage_counts=[1, 1, 1, 1], candidates=[c])
        r = build_output_rows(result)[0]
        # (12 − 6×2) + 6 = 6.0
        assert r["股东总回报率%"] == 6.0

    def test_tsr_column_blank_when_pb_missing(self):
        """PB 缺失（腾讯个别股票）→ TSR 列空串，不虚构。"""
        c = _candidate(quote=_quote(pb=None))
        c.valuation_zone = "低估"
        c.verdict = "可持续"
        result = FunnelResult(stage_counts=[1, 1, 1, 1], candidates=[c])
        r = build_output_rows(result)[0]
        assert r["股东总回报率%"] == ""

    def test_forward_columns_ok(self):
        """可估行：两位小数 + 目标财年 + 状态枚举（#157）。"""
        from types import SimpleNamespace
        c = _candidate()
        c.forward = SimpleNamespace(
            forward_status="ok", forward_year=2026, forward_yield_before_tax=5.4321)
        c.valuation_zone = "低估"
        c.verdict = "可持续"
        r = build_output_rows(FunnelResult(stage_counts=[1, 1, 1, 1], candidates=[c]))[0]
        assert r["前瞻股息率%"] == 5.43
        assert r["前瞻财年"] == 2026
        assert r["前瞻状态"] == "ok"

    def test_forward_columns_blank_when_not_estimable(self):
        """不可估：股息率空串（不是 0），状态如实保留供页面解释（#157）。"""
        from types import SimpleNamespace
        c = _candidate()
        c.forward = SimpleNamespace(
            forward_status="no_coverage", forward_year=2026, forward_yield_before_tax=None)
        c.valuation_zone = "低估"
        c.verdict = "可持续"
        r = build_output_rows(FunnelResult(stage_counts=[1, 1, 1, 1], candidates=[c]))[0]
        assert r["前瞻股息率%"] == ""
        assert r["前瞻财年"] == 2026
        assert r["前瞻状态"] == "no_coverage"

    def test_forward_columns_blank_when_status_not_ok(self):
        """契约：仅 ok 出数值；未来某状态带值也不得输出（口径守卫）。"""
        from types import SimpleNamespace
        c = _candidate()
        c.forward = SimpleNamespace(
            forward_status="no_positive_eps", forward_year=2026, forward_yield_before_tax=3.0)
        c.valuation_zone = "低估"
        c.verdict = "可持续"
        r = build_output_rows(FunnelResult(stage_counts=[1, 1, 1, 1], candidates=[c]))[0]
        assert r["前瞻股息率%"] == ""
        assert r["前瞻状态"] == "no_positive_eps"

    def test_forward_columns_blank_without_result(self):
        """历史/未算（forward=None）：三列全空，不虚构（#157）。"""
        c = _candidate()
        c.valuation_zone = "低估"
        c.verdict = "可持续"
        r = build_output_rows(FunnelResult(stage_counts=[1, 1, 1, 1], candidates=[c]))[0]
        assert r["前瞻股息率%"] == ""
        assert r["前瞻财年"] == ""
        assert r["前瞻状态"] == ""

    def test_empty_result(self):
        assert build_output_rows(FunnelResult(stage_counts=[0, 0, 0, 0], candidates=[])) == []


class TestDefaults:
    def test_default_thresholds(self):
        assert DEFAULT_MIN_TTM == 5.0
        assert DEFAULT_MIN_REAL == 5.0
        assert DEFAULT_PR_ZONE == ("合理偏低", "低估")
        assert DEFAULT_SUS_VERDICT == ("可持续", "偏弱")

    def test_fields_contract_17_columns(self):
        # #30 追加两列（分红CAGR% / 分红趋势）在末尾，既有 12 列顺序不变
        # 2026-11-24 改名：股息CAGR%/股息趋势 → 分红CAGR%/分红趋势（现金分红 ≠ 股息率）
        # #157 追加三列（前瞻股息率% / 前瞻财年 / 前瞻状态）紧跟真实股息率%
        assert len(FIELDS) == 17
        assert FIELDS[-2:] == ["分红CAGR%", "分红趋势"]
        assert FIELDS[0] == "代码"
        assert "行业" in FIELDS
        i = FIELDS.index("真实股息率%")
        assert FIELDS[i + 1:i + 4] == ["前瞻股息率%", "前瞻财年", "前瞻状态"]
        # TSR 列插在 ROE% 之后、总市值(亿) 之前（Q7-A：双端同序）
        assert FIELDS.index("股东总回报率%") == FIELDS.index("ROE%") + 1
        assert FIELDS[FIELDS.index("股东总回报率%") + 1] == "总市值(亿)"


class TestWideProfileSkipPr:
    """宽口径（skip_pr=True）：PR 仍计算展示，但不参与去留。

    依据 V4 §3.1：高股息池内任何 PR 过滤都降低年化收益（② 单层 10.83%
    → 加 PR≤1 后 7.3%）。宽口径 = ①②④。
    """

    def _candidate(self, zone="高估"):
        c = FunnelCandidate(code="600001",
                            quote=QuoteSnapshot(code="600001", name="测试", price=10.0,
                                                total_shares=1e9, market_cap=1e10, source="腾讯"),
                            dividend=DividendSnapshot(code="600001", real_yield=8.0, ttm_yield=8.0,
                                                      real_yield_year="2025", ttm_period="p",
                                                      total_dividend=8e8, ttm_dividend=8e8,
                                                      dividend_source="东财"))
        return c, PrValuation(pr=4.0, valuation_zone=zone)

    def test_high_pr_passes_and_keeps_pr_value(self):
        c, val = self._candidate()
        res = run_funnel([c], FunnelConfig(skip_pr=True),
                         evaluate_pr=lambda _c: val,
                         evaluate_sustainability=lambda _c: "可持续")
        assert len(res.candidates) == 1
        assert res.candidates[0].pr == 4.0, "PR 仍要写入输出列供展示"
        assert res.candidates[0].valuation_zone == "高估"
        assert res.pr_reject_reasons == {}

    def test_same_candidate_rejected_under_strict(self):
        c, val = self._candidate()
        res = run_funnel([c], FunnelConfig(),
                         evaluate_pr=lambda _c: val,
                         evaluate_sustainability=lambda _c: "可持续")
        assert res.candidates == []
        assert res.pr_reject_reasons == {"高估": 1}

    def test_stage_counts_still_reports_third_stage(self):
        c, val = self._candidate()
        res = run_funnel([c], FunnelConfig(skip_pr=True),
                         evaluate_pr=lambda _c: val,
                         evaluate_sustainability=lambda _c: "不可持续")
        assert res.stage_counts[2] == 1, "③ 通过数（宽口径=可估值数）"
        assert res.stage_counts[3] == 0, "④ 仍会淘汰"
