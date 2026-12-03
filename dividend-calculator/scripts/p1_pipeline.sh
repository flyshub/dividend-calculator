#!/usr/bin/env bash
# P0→P1 流水线：合并分片 → 复现 V3 → 闸门 → 判据矩阵
#
# 用法:
#   bash scripts/p1_pipeline.sh                 # 全流程
#   bash scripts/p1_pipeline.sh --skip-merge    # 已合并过
#   bash scripts/p1_pipeline.sh --skip-report   # 复用 /tmp/v3_repro.md（调试矩阵时）
#
# 每一步失败即停：复现不过就不跑矩阵（差异无法归因）。
set -euo pipefail
cd "$(dirname "$0")/.."

OUT_DIR="${OUT_DIR:-/tmp/backtest_v4}"
mkdir -p "$OUT_DIR"
SKIP_MERGE=0
SKIP_REPORT=0
for arg in "$@"; do
  case "$arg" in
    --skip-merge) SKIP_MERGE=1 ;;
    --skip-report) SKIP_REPORT=1 ;;
    *) echo "未知参数: $arg"; exit 2 ;;
  esac
done

echo "== 1/4 合并分片 =="
if [ "$SKIP_MERGE" -eq 1 ]; then
  echo "  跳过（--skip-merge）"
elif [ -f data/backtest.db ] && [ ! -f data/backtest_pA.db ]; then
  echo "  data/backtest.db 已存在且无分片，跳过"
else
  python scripts/merge_backtest_shards.py --out data/backtest.db \
    data/backtest_pA.db data/backtest_pB.db
fi

echo "== 2/4 复现 V3（全漏斗分层回测）=="
if [ "$SKIP_REPORT" -eq 1 ] && [ -f "$OUT_DIR/v3_repro.md" ]; then
  echo "  跳过（--skip-report，复用 $OUT_DIR/v3_repro.md）"
else
  python scripts/backtest_report.py --db data/backtest.db --out "$OUT_DIR/v3_repro.md"
fi

echo "== 3/4 复现闸门（±1pp）=="
python scripts/check_v3_reproduction.py --report "$OUT_DIR/v3_repro.md" \
  | tee "$OUT_DIR/v3_gate.txt"

echo "== 4/4 ③ 判据 × universe 矩阵 =="
python scripts/backtest_pr_forms.py --db data/backtest.db \
  --out "$OUT_DIR/p1_matrix.md" | tee "$OUT_DIR/p1_matrix.log"

echo
echo "完成。产物："
echo "  $OUT_DIR/v3_repro.md      复现报告"
echo "  $OUT_DIR/v3_gate.txt      闸门结论"
echo "  $OUT_DIR/p1_matrix.md     矩阵表（可粘进 docs/BACKTEST_REPORT_V4.md §3）"
