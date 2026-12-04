"""export_screener_json.py 单测（Pages 每日选股 JSON 导出）。

覆盖 CSV → JSON 转换逻辑，全部用 tmp_path 构造临时 CSV/输出目录，不碰仓库真实数据：
- parse_csv：11 字段映射、数字列转 float、非数字/空值健壮
- main：多日期聚合、同日多批次取最新、latest/history/按日文件生成、缺 CSV 报错

先例：tests/test_screener_cli.py（tmp_path 注入）、tests/test_backtest_pr.py（importlib 加载 scripts/）。
"""
import csv
import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from src.screening import FIELDS

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
CSV_HEADER = FIELDS  # 11 列契约单点化（ADR-0001）：与 src.screening 同源


def _d(days_ago: int) -> str:
    """CSV 文件名里的日期（YYYYMMDD），相对今天 —— 保留期窗口会随时间滑动，
    写死日期会让测试在 ~90 天后集体失败（2026-11-07 起 CI 红了 8 天）。"""
    return (date.today() - timedelta(days=days_ago)).strftime("%Y%m%d")


def _iso(days_ago: int) -> str:
    """按日 JSON 的文件日期（YYYY-MM-DD）。"""
    return (date.today() - timedelta(days=days_ago)).isoformat()


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "export_screener_json", SCRIPTS / "export_screener_json.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def ex():
    return _load_module()


def _write_csv(path: Path, rows: list):
    """写一张 CSV（rows 为 dict 列表，按 CSV_HEADER 顺序输出）。"""
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADER)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


def _sample_rows():
    """两只真实口径股票行（数字混合 int/float/字符串，验证转换）。"""
    return [
        {"代码": "600900", "名称": "长江电力", "TTM股息率%": "3.80", "真实股息率%": "3.80",
         "估值区间": "低估", "市赚率PR": "0.52", "行业": "公用事业-电力",
         "可持续性": "可持续", "ROE%": "16.00", "股东总回报率%": "13.32",
         "总市值(亿)": "6800.5", "数据来源": "mootdx"},
        {"代码": "000651", "名称": "格力电器", "TTM股息率%": "7.48", "真实股息率%": "7.48",
         "估值区间": "低估", "市赚率PR": "0.38", "行业": "家电-白色家电",
         "可持续性": "可持续", "ROE%": "20.30", "股东总回报率%": "15.06",
         "总市值(亿)": "2246", "数据来源": "akshare"},
    ]


class TestParseCsv:
    def test_fields_and_numeric_conversion(self, ex, tmp_path):
        p = tmp_path / "screener_20260809_144134.csv"
        _write_csv(p, _sample_rows())
        rows = ex.parse_csv(p)
        assert len(rows) == 2
        r = rows[0]
        # 11 字段映射齐全
        assert list(r.keys()) == CSV_HEADER
        # 数字列转 float
        assert isinstance(r["TTM股息率%"], float) and r["TTM股息率%"] == 3.80
        assert isinstance(r["ROE%"], float) and r["ROE%"] == 16.00
        assert isinstance(r["总市值(亿)"], float) and r["总市值(亿)"] == 6800.5
        # 非数字列保持字符串
        assert r["估值区间"] == "低估"
        assert r["数据来源"] == "mootdx"

    def test_non_numeric_value_keeps_string(self, ex, tmp_path):
        p = tmp_path / "screener_20260809_144134.csv"
        rows = _sample_rows()
        rows[0]["ROE%"] = "—"  # 缺数用占位符
        _write_csv(p, rows)
        r = ex.parse_csv(p)[0]
        assert r["ROE%"] == "—", "非数字值应保持字符串而非崩溃"

    def test_empty_cell_becomes_empty_string(self, ex, tmp_path):
        p = tmp_path / "screener_20260809_144134.csv"
        rows = _sample_rows()
        rows[0]["行业"] = ""
        _write_csv(p, rows)
        r = ex.parse_csv(p)[0]
        assert r["行业"] == ""
        assert r["代码"] == "600900"

    def test_forward_columns_numeric_conversion(self, ex, tmp_path):
        """#157：前瞻股息率转 float；财年/状态保持字符串（年份不能被渲染成 2026.0）。"""
        p = tmp_path / "screener_20261126_100000.csv"
        rows = _sample_rows()
        rows[0].update({"前瞻股息率%": "5.43", "前瞻财年": "2026", "前瞻状态": "ok"})
        _write_csv(p, rows)
        r = ex.parse_csv(p)[0]
        assert isinstance(r["前瞻股息率%"], float) and r["前瞻股息率%"] == 5.43
        assert r["前瞻财年"] == "2026"
        assert r["前瞻状态"] == "ok"
        # 不可估行：股息率空串，状态保留（页面据此解释原因）
        r2 = ex.parse_csv(p)[1]
        assert r2["前瞻股息率%"] == ""
        assert r2["前瞻状态"] == ""

    def test_accepts_pre_forward_14_column_header(self, ex, tmp_path):
        """#157 上线前写入的 14 列 CSV（无前瞻三列）仍可导出，历史行不补算。"""
        p = tmp_path / "screener_20261120_100000.csv"
        header = ["代码", "名称", "TTM股息率%", "真实股息率%", "估值区间", "市赚率PR",
                  "行业", "可持续性", "ROE%", "股东总回报率%", "总市值(亿)", "数据来源",
                  "分红CAGR%", "分红趋势"]
        row = {"代码": "600900", "名称": "长江电力", "TTM股息率%": "3.80",
               "真实股息率%": "3.80", "估值区间": "低估", "市赚率PR": "0.52",
               "行业": "公用事业-电力", "可持续性": "可持续", "ROE%": "16.00",
               "股东总回报率%": "13.32", "总市值(亿)": "6800.5",
               "数据来源": "mootdx", "分红CAGR%": "8.4", "分红趋势": "增长"}
        with open(p, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=header)
            w.writeheader()
            w.writerow(row)
        r = ex.parse_csv(p)[0]
        assert r["代码"] == "600900"
        assert r["分红趋势"] == "增长"
        assert "前瞻股息率%" not in r, "历史行不补算前瞻列"


class TestMain:
    def test_generates_three_files_with_history(self, ex, tmp_path, monkeypatch):
        csv_dir = tmp_path / "csv"
        site_dir = tmp_path / "site"
        csv_dir.mkdir()
        # 两天：昨天（1 批）、今天（2 批，取较晚批次）
        _write_csv(csv_dir / f"screener_{_d(1)}_100000.csv", _sample_rows()[:1])
        _write_csv(csv_dir / f"screener_{_d(0)}_100000.csv", _sample_rows()[:1])
        _write_csv(csv_dir / f"screener_{_d(0)}_150000.csv", _sample_rows())
        monkeypatch.setattr(ex, "CSV_DIR", csv_dir)
        monkeypatch.setattr(ex, "SITE_DIR", site_dir)

        assert ex.main() == 0

        # 3 类产物
        assert (site_dir / "latest.json").exists()
        assert (site_dir / "history.json").exists()
        assert (site_dir / f"screener_{_iso(1)}.json").exists()
        assert (site_dir / f"screener_{_iso(0)}.json").exists()

        # history 按日期升序
        history = json.loads((site_dir / "history.json").read_text(encoding="utf-8"))
        assert [h["date"] for h in history] == [_iso(1), _iso(0)]
        assert history[1]["count"] == 2

        # latest = 最新日期（今天）的最新批次（2 只）
        latest = json.loads((site_dir / "latest.json").read_text(encoding="utf-8"))
        assert len(latest) == 2
        # 同日多批次取最新：今天的按日 JSON 应含 2 只（非 1 只）
        day0 = json.loads((site_dir / f"screener_{_iso(0)}.json").read_text(encoding="utf-8"))
        assert len(day0) == 2

    def test_no_csv_returns_error(self, ex, tmp_path, monkeypatch):
        csv_dir = tmp_path / "empty"
        csv_dir.mkdir()
        monkeypatch.setattr(ex, "CSV_DIR", csv_dir)
        monkeypatch.setattr(ex, "SITE_DIR", tmp_path / "site")
        assert ex.main() == 1

    def test_same_day_multiple_batches_takes_latest(self, ex, tmp_path, monkeypatch):
        """同一天 3 批：latest 内容与文件名排序最后的批次一致。"""
        csv_dir = tmp_path / "csv"
        csv_dir.mkdir()
        rows = _sample_rows()
        rows[0]["名称"] = "早批次"
        _write_csv(csv_dir / f"screener_{_d(0)}_090000.csv", rows[:1])
        _write_csv(csv_dir / f"screener_{_d(0)}_150000.csv", _sample_rows()[:1])
        _write_csv(csv_dir / f"screener_{_d(0)}_170000.csv", rows)
        monkeypatch.setattr(ex, "CSV_DIR", csv_dir)
        monkeypatch.setattr(ex, "SITE_DIR", tmp_path / "site")

        assert ex.main() == 0
        latest = json.loads((tmp_path / "site" / "latest.json").read_text(encoding="utf-8"))
        assert len(latest) == 2, "latest 应取 17:00 批次（2 只）"
        # 最新批次第一只即 "早批次"（17:00 批次的 rows 内 600900 名称被改写）
        assert latest[0]["名称"] == "早批次"
        assert latest[1]["名称"] == "格力电器"


class TestHeaderValidation:
    def test_missing_column_raises(self, ex, tmp_path):
        """CSV 表头缺列 → parse_csv 报错（口径不准宁可失败）。"""
        p = tmp_path / "screener_20260809_100000.csv"
        # 缺「行业」列（非 TSR 列，不在历史白名单）
        header = [c for c in CSV_HEADER if c != "行业"]
        with open(p, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=header)
            writer.writeheader()
            writer.writerow({c: "x" for c in header})
        with pytest.raises(ValueError, match="行业"):
            ex.parse_csv(p)

    def test_extra_column_raises(self, ex, tmp_path):
        """CSV 表头多列 → parse_csv 报错。"""
        p = tmp_path / "screener_20260809_100000.csv"
        header = CSV_HEADER + ["新字段"]
        with open(p, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=header)
            writer.writeheader()
            writer.writerow({c: "x" for c in header})
        with pytest.raises(ValueError, match="表头与 FIELDS 不一致"):
            ex.parse_csv(p)

    def test_legacy_11_column_header_passes(self, ex, tmp_path):
        """历史 11 列表头（无 TSR 列）白名单放行（ADR-0003）：行 dict 缺新列、不崩溃。"""
        p = tmp_path / "screener_20260809_100000.csv"
        legacy_header = ex.LEGACY_FIELDS_11
        with open(p, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=legacy_header)
            writer.writeheader()
            writer.writerow({c: "x" for c in legacy_header})
        rows = ex.parse_csv(p)
        assert len(rows) == 1
        assert "股东总回报率%" not in rows[0], "历史行无 TSR 列，页面渲染为空白"
        assert len(rows[0]) == 11

    def test_legacy_12_column_header_passes(self, ex, tmp_path):
        """#30 之前的 12 列表头（含 TSR、无股息 CAGR/趋势）放行：行里无这两列，页面显示占位符。"""
        p = tmp_path / "screener_20261120_100000.csv"
        with open(p, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=ex.LEGACY_FIELDS_12)
            writer.writeheader()
            writer.writerow({c: "x" for c in ex.LEGACY_FIELDS_12})
        rows = ex.parse_csv(p)
        assert len(rows) == 1 and len(rows[0]) == 12
        assert "分红趋势" not in rows[0] and "分红CAGR%" not in rows[0]

    def test_legacy_14_column_old_names_still_parse(self, ex, tmp_path):
        """改名前的 14 列 CSV（旧表头 股息CAGR%/股息趋势）必须仍能解析。

        2026-11-24 磁盘上确实存在这种文件；改名若直接收紧白名单，export 会
        拒收历史 CSV，违反「宁留不误删」。
        """
        p = tmp_path / "screener_20261123_221036.csv"
        with open(p, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=ex.LEGACY_FIELDS_14_OLD_NAMES)
            writer.writeheader()
            writer.writerow({c: "x" for c in ex.LEGACY_FIELDS_14_OLD_NAMES})
        rows = ex.parse_csv(p)
        assert len(rows) == 1
        assert "股息趋势" in rows[0] and "分红趋势" not in rows[0]

    def test_thirteen_columns_still_rejected(self, ex, tmp_path):
        """既非当前 14 列也非两个历史白名单（如 13 列）→ 仍报错，防漂移。"""
        p = tmp_path / "screener_20261121_100000.csv"
        header = [c for c in CSV_HEADER if c != "分红趋势"]
        with open(p, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=header)
            writer.writeheader()
            writer.writerow({c: "x" for c in header})
        with pytest.raises(ValueError, match="表头与 FIELDS 不一致"):
            ex.parse_csv(p)

    def test_mixed_new_and_legacy_csv_both_parse(self, ex, tmp_path):
        """新旧表头 CSV 混合（真实上线场景）：都能解析，互不干扰。"""
        legacy_header = ex.LEGACY_FIELDS_11
        with open(tmp_path / "screener_20260801_100000.csv", "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=legacy_header)
            writer.writeheader()
            writer.writerow({c: "x" for c in legacy_header})
        _write_csv(tmp_path / "screener_20260809_100000.csv", _sample_rows()[:1])
        assert len(ex.parse_csv(tmp_path / "screener_20260801_100000.csv")) == 1
        assert ex.parse_csv(tmp_path / "screener_20260809_100000.csv")[0]["股东总回报率%"] == 13.32


class TestRetention:
    """90 天保留策略：过期 CSV/孤儿 JSON 清理，history 自动截断。"""

    def test_collect_csvs_prunes_expired(self, ex, tmp_path, monkeypatch):
        """collect_csvs 删过期 CSV（< cutoff），保留期内保留，解析失败跳过不删。"""
        csv_dir = tmp_path / "csv"
        csv_dir.mkdir()
        # 过期（远早于 cutoff）与保留期 CSV
        _write_csv(csv_dir / f"screener_{_d(200)}_100000.csv", _sample_rows())
        _write_csv(csv_dir / f"screener_{_d(1)}_100000.csv", _sample_rows())
        # 无法解析日期的文件（宁留不误删）
        _write_csv(csv_dir / "screener_bad.csv", _sample_rows())
        monkeypatch.setattr(ex, "CSV_DIR", csv_dir)
        monkeypatch.setattr(ex, "RETENTION_DAYS", 90)

        cutoff = _iso(ex.RETENTION_DAYS)
        csvs = ex.collect_csvs(cutoff)
        assert not (csv_dir / f"screener_{_d(200)}_100000.csv").exists(), "过期 CSV 应被删"
        assert (csv_dir / f"screener_{_d(1)}_100000.csv").exists(), "保留期 CSV 应保留"
        assert (csv_dir / "screener_bad.csv").exists(), "解析失败 CSV 应跳过不删"
        assert [c.name for c in csvs] == [f"screener_{_d(1)}_100000.csv"]

    def test_main_truncates_history_and_prunes_orphans(self, ex, tmp_path, monkeypatch):
        """main 后：history 只含保留期日期，过期按日 JSON 被清理。"""
        csv_dir = tmp_path / "csv"
        site_dir = tmp_path / "site"
        csv_dir.mkdir()
        # 过期（远早于保留期）与保留期 CSV
        _write_csv(csv_dir / f"screener_{_d(200)}_100000.csv", _sample_rows()[:1])
        _write_csv(csv_dir / f"screener_{_d(0)}_100000.csv", _sample_rows())
        monkeypatch.setattr(ex, "CSV_DIR", csv_dir)
        monkeypatch.setattr(ex, "SITE_DIR", site_dir)
        monkeypatch.setattr(ex, "RETENTION_DAYS", 90)
        # 预写一个过期按日 JSON 孤儿（模拟旧产物残留）
        site_dir.mkdir(parents=True)
        (site_dir / f"screener_{_iso(200)}.json").write_text("[]", encoding="utf-8")

        assert ex.main() == 0

        # history 只含保留期日期
        history = json.loads((site_dir / "history.json").read_text(encoding="utf-8"))
        assert [h["date"] for h in history] == [_iso(0)]
        # 过期 CSV 被删、孤儿 JSON 被删
        assert not (csv_dir / f"screener_{_d(200)}_100000.csv").exists()
        assert not (site_dir / f"screener_{_iso(200)}.json").exists(), "孤儿按日 JSON 应被清理"


class TestDirArgs:
    """--csv-dir/--out-dir：宽口径产物写到独立目录（S4）。"""

    def test_exports_to_custom_dirs(self, ex, tmp_path):
        csv_dir = tmp_path / "loose_csv"
        out_dir = tmp_path / "loose_json"
        csv_dir.mkdir()
        _write_csv(csv_dir / f"screener_{_d(1)}_100000.csv", _sample_rows())

        assert ex.main(["--csv-dir", str(csv_dir), "--out-dir", str(out_dir)]) == 0
        assert (out_dir / "latest.json").exists()
        assert (out_dir / "history.json").exists()
        assert not (tmp_path / "site").exists() or not (tmp_path / "site" / "screener").exists()

    def test_missing_csv_dir_returns_error(self, ex, tmp_path):
        assert ex.main(["--csv-dir", str(tmp_path / "nope"),
                        "--out-dir", str(tmp_path / "o")]) == 1
