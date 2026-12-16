#!/bin/bash
# stoic-ephor full benchmark suite
#
# Runs benchmarks/run.sh across 3 models (claude-opus-4-6, claude-sonnet-4-6,
# claude-haiku-4-5) and 4 tiers (counsel, ephor, spartan, leonidas) for 4 cycles
# (48 total runs).
#
# Requirements:
#   - Bash >= 4 (associative arrays)
#   - Same requirements as run.sh (gcloud authenticated, jq, curl,
#     ANTHROPIC_VERTEX_PROJECT_ID; bc optional)
#
# Optional env vars:
#   - EPHOR_BENCH_REGION  Forwarded to run.sh (EPHOR_BENCH_MODEL is overridden per model)
#
# Side effects:
#   Creates benchmarks/results/{Opus,Sonnet,Haiku}/ and moves each generated
#   benchmark_*.json into the corresponding model directory.
#
# Usage: bash benchmarks/run-all.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
RESULTS_DIR="$SCRIPT_DIR/results"

declare -A MODELS=(
  ["Opus"]="claude-opus-4-6"
  ["Sonnet"]="claude-sonnet-4-6"
  ["Haiku"]="claude-haiku-4-5"
)

TIERS=("counsel" "ephor" "spartan" "leonidas")
# 4 cycles x 3 models x 4 tiers = 48 sequential Vertex AI calls.
# Nothing says "Spartan economy" quite like burning 48 benchmark runs to prove brevity saves tokens.
CYCLES=4

for dir in Opus Sonnet Haiku; do
  mkdir -p "$RESULTS_DIR/$dir"
done

for cycle in $(seq 1 $CYCLES); do
  for model_dir in Opus Sonnet Haiku; do
    model_id="${MODELS[$model_dir]}"
    for tier in "${TIERS[@]}"; do
      echo "=== Cycle $cycle | $model_dir ($model_id) | $tier ==="

      EPHOR_BENCH_MODEL="$model_id" bash "$SCRIPT_DIR/run.sh" "$tier"

      latest=$(ls -t "$RESULTS_DIR"/benchmark_*.json 2>/dev/null | head -1)
      if [ -n "$latest" ]; then
        mv "$latest" "$RESULTS_DIR/$model_dir/"
        echo "Moved $(basename "$latest") -> results/$model_dir/"
      else
        echo "Warning: no result file found for $tier on $model_id" >&2
      fi

      echo ""
    done
  done
done

echo "Complete. $((CYCLES * 3 * 4)) benchmark runs across $CYCLES cycles."
