"""V3 复现闸门的纯函数测试（scripts/check_v3_reproduction.py）。

闸门的意义：P1 的判据对照只有在同一份数据上才有意义；重建库后 headline 必须
落在 V3 的 ±1pp 内，否则先解释差异。这里只测解析与比较，不跑回测、不读库。
"""
import importlib.util
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _load():
    spec = importlib.util.spec_from_file_location(
        "check_v3_reproduction", SCRIPTS / "check_v3_reproduction.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = _load()

HEADER = ("| 组合 | 累计 | 年化 | 波动 | 夏普 | 回撤 | 胜率 | 下行风险 | 盈亏比 | 换手率 | 正收益年 | 季均只数 |\n"
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |\n")


def _row(label, cum, ann="9.00%"):
    return f"| {label} | {cum}% | {ann} | 20.00% | 0.50 | -30.00% | 55.00% | 10.00% | 1.20 | 50.00% | 7 | 100.0 |\n"


V3_OK = HEADER + _row("全A等权", "228.77") + _row("+L2", "230.26") + _row("+L3", "102.30") \
    + _row("+L4=全漏斗", "89.49") + _row("中证红利全收益", "250.62") + _row("沪深300全收益", "171.89")


class TestParse:
    def test_parses_all_six(self):
        got = M.parse_cumulative(V3_OK)
        assert got == M.V3_CUMULATIVE_PCT

    def test_ignores_unrelated_rows(self):
        text = HEADER + _row("某个别的组合", "999.00") + _row("+L3", "102.30")
        assert M.parse_cumulative(text) == {"+L3": 102.30}

    def test_negative_and_missing_percent(self):
        text = HEADER + _row("+L3", "-12.50")
        assert M.parse_cumulative(text) == {"+L3": -12.5}

    def test_no_table_returns_empty(self):
        assert M.parse_cumulative("# 无关文档\n") == {}


class TestCheck:
    def test_pass_at_exact_values(self):
        assert M.check(M.parse_cumulative(V3_OK)) == []

    def test_pass_within_tolerance(self):
        repro = dict(M.V3_CUMULATIVE_PCT)
        repro["+L3"] = 102.30 + 0.9
        assert M.check(repro) == []

    def test_fail_outside_tolerance(self):
        repro = dict(M.V3_CUMULATIVE_PCT)
        repro["+L3"] = 102.30 + 1.5
        (msg,) = M.check(repro)
        assert "+L3" in msg and "1.50pp" in msg

    def test_missing_label_fails(self):
        repro = dict(M.V3_CUMULATIVE_PCT)
        del repro["中证红利全收益"]
        (msg,) = M.check(repro)
        assert "没解析到" in msg

    def test_custom_tolerance(self):
        repro = dict(M.V3_CUMULATIVE_PCT)
        repro["全A等权"] = 228.77 + 3.0
        assert M.check(repro, tolerance=5.0) == []
        assert M.check(repro, tolerance=1.0) != []


def test_cli_returns_1_on_failure(tmp_path, capsys):
    bad = tmp_path / "bad.md"
    bad.write_text(HEADER + _row("全A等权", "10.00"), encoding="utf-8")
    assert M.main.__name__ == "main"
    import sys
    old = sys.argv
    sys.argv = ["check", "--report", str(bad)]
    try:
        assert M.main() == 1
    finally:
        sys.argv = old
    assert "✗ 复现失败" in capsys.readouterr().out


def test_only_parses_section3_not_price_only_section2():
    """§2 是纯价格口径（同名组合），混进 §3 会拿错数字（2026-12 实测：L4 28.30 vs 106.71）。"""
    text = ("## §2 分层增量超额（方向性验证）\n\n"
            + HEADER + _row("全A等权", "77.80") + _row("+L4=全漏斗", "28.30")
            + "\n## §3 组合绩效 vs 双基准\n\n"
            + HEADER + _row("全A等权", "237.53") + _row("+L4=全漏斗", "106.71")
            + "\n## §3.1 hfq 无税上界对照\n")
    got = M.parse_cumulative(text)
    assert got["全A等权"] == 237.53
    assert got["+L4=全漏斗"] == 106.71


def test_falls_back_to_whole_text_without_section3():
    assert M.parse_cumulative(HEADER + _row("+L3", "50.00")) == {"+L3": 50.0}
