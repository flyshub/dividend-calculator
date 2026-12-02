"""分片回测库合并测试（scripts/merge_backtest_shards.py）。全离线。"""
import importlib.util
import sqlite3
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
spec = importlib.util.spec_from_file_location("merge_shards", SCRIPTS / "merge_backtest_shards.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

spec2 = importlib.util.spec_from_file_location("build_backtest_db", SCRIPTS / "build_backtest_db.py")
B = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(B)


def _shard(path, code, close):
    c = sqlite3.connect(path)
    B.create_schema(c)
    c.execute("INSERT OR REPLACE INTO stock_list (code, name) VALUES (?, ?)", (code, code))
    c.execute("INSERT OR REPLACE INTO daily_price (code, date, close) VALUES (?,?,?)",
              (code, "2020-01-02", close))
    c.commit(); c.close()


def test_merge_union_of_shards(tmp_path):
    _shard(tmp_path / "s0.db", "600001", 10.0)
    _shard(tmp_path / "s1.db", "600002", 20.0)
    out = tmp_path / "out.db"
    counts = M.merge(out, [tmp_path / "s0.db", tmp_path / "s1.db"])
    assert counts["stock_list"] == 2
    assert counts["daily_price"] == 2
    c = sqlite3.connect(out)
    rows = dict(c.execute("SELECT code, close FROM daily_price"))
    assert rows == {"600001": 10.0, "600002": 20.0}


def test_merge_overwrites_same_key(tmp_path):
    _shard(tmp_path / "s0.db", "600001", 10.0)
    _shard(tmp_path / "s1.db", "600001", 99.0)
    out = tmp_path / "out.db"
    M.merge(out, [tmp_path / "s0.db", tmp_path / "s1.db"])
    c = sqlite3.connect(out)
    assert c.execute("SELECT COUNT(*) FROM daily_price").fetchone()[0] == 1
    assert c.execute("SELECT close FROM daily_price").fetchone()[0] == 99.0


def test_missing_shard_raises(tmp_path):
    import pytest
    with pytest.raises(FileNotFoundError):
        M.merge(tmp_path / "out.db", [tmp_path / "nope.db"])
