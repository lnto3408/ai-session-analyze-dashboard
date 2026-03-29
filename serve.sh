#!/bin/bash
# Claude Code Usage Dashboard Server
# Usage: sh ~/.claude/dashboard/serve.sh [port]

PORT=${1:-9900}
DIR="$HOME/.claude/dashboard"
LOG_DIR="$HOME/.claude/usage-logs"

echo ""
echo "  Claude Code Usage Dashboard"
echo "  ==========================="
echo ""

# Step 1: Run session analyzer
echo "  [1/2] Analyzing all sessions..."
python3 "$DIR/analyze-sessions.py"

# Step 2: Merge hook logs
if [ -d "$LOG_DIR" ]; then
  cat "$LOG_DIR"/*.jsonl 2>/dev/null > "$DIR/all-usage.jsonl"
  echo ""
  echo "  [2/2] Merged $(wc -l < "$DIR/all-usage.jsonl" | tr -d ' ') hook log entries"
fi

echo ""
echo "  Dashboard ready:"
echo "  http://localhost:${PORT}"
echo ""
echo "  Press Ctrl+C to stop."
echo ""

cd "$DIR" && python3 -m http.server "$PORT"
