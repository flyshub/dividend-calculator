#!/usr/bin/env python3
"""把分片构建的回测库合并成主库（P0 并行构建用）。

`build_backtest_db.py` 逐只取数约 15 小时（daily_price 每只 2 段请求），
按代码分片并行构建后合并；合并语义为 INSERT OR REPLACE（同 code 同主键覆盖，
不作时间裁剪——分片内数据完整）。

用法:
    python scripts/merge_backtest_shards.py --out data/backtest.db \
        data/backtest_shard0.db data/backtest_shard1.db ...
"""
import argparse
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from build_backtest_db import create_schema  # noqa: E402

# 顺序无关，但要覆盖全部数据表（build_progress 也合并，便于断点续跑判定）
TABLES = ("stock_list", "daily_price", "daily_pe", "dividend_history",
          "finance_history", "index_daily", "total_shares", "industry",
          "build_progress")


def merge(out_path: Path, shard_paths) -> dict:
    """合并分片 → out_path，返回 {table: 行数}。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()
    out = sqlite3.connect(out_path)
    out.execute("PRAGMA journal_mode=WAL")
    create_schema(out)

    for i, sp in enumerate(shard_paths):
        sp = Path(sp)
        if not sp.exists():
            raise FileNotFoundError(sp)
        out.execute(f"ATTACH DATABASE '{sp}' AS shard")
        for t in TABLES:
            exists = out.execute(
                "SELECT 1 FROM shard.sqlite_master WHERE type='table' AND name=?", (t,)
            ).fetchone()
            if not exists:
                continue
            cols = [r[1] for r in out.execute(f"PRAGMA table_info({t})")]
            collist = ", ".join(cols)
            out.execute(
                f"INSERT OR REPLACE INTO main.{t} ({collist}) "
                f"SELECT {collist} FROM shard.{t}")
        out.commit()
        out.execute("DETACH DATABASE shard")
        print(f"  合并 {sp.name} ({i + 1}/{len(shard_paths)})", flush=True)

    counts = {}
    for t in TABLES:
        try:
            counts[t] = out.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        except sqlite3.OperationalError:
            counts[t] = 0
    out.commit()
    out.close()
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="合并分片回测库")
    parser.add_argument("--out", default=str(PROJECT_ROOT / "data" / "backtest.db"))
    parser.add_argument("shards", nargs="+")
    args = parser.parse_args()

    counts = merge(Path(args.out), args.shards)
    print("\n=== 合并后行数 ===")
    for t, n in counts.items():
        print(f"  {t}: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
