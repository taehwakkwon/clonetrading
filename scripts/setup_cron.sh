#!/bin/bash
# CloneTrading cron setup
# Usage: bash scripts/setup_cron.sh

CT_DIR="$HOME/workspace/invest/quant/clonetrading"
UV="$HOME/.local/bin/uv"

CRON_JOBS="
# === CloneTrading ===
# 매일 콘텐츠 수집 + 컴파일 (오전 9시)
0 9 * * * cd $CT_DIR && $UV run python scripts/autotrade.py --market us --signal-only --skip-ingest 2>&1 | tail -20 >> $CT_DIR/logs/cron.log

# US 시장 자동매매 (KST 23:00, 장 시작 30분 전)
0 23 * * 1-5 cd $CT_DIR && $UV run python scripts/autotrade.py --market us 2>&1 | tail -20 >> $CT_DIR/logs/cron.log

# KR 시장 자동매매 (KST 08:30)
30 8 * * 1-5 cd $CT_DIR && $UV run python scripts/autotrade.py --market kr 2>&1 | tail -20 >> $CT_DIR/logs/cron.log

# 크립토 4시간마다
0 */4 * * * cd $CT_DIR && $UV run python scripts/autotrade.py --market crypto 2>&1 | tail -20 >> $CT_DIR/logs/cron.log

# 크립토 포지션 TP/SL 모니터 (5분마다)
*/5 * * * * cd $CT_DIR && $UV run python scripts/monitor_positions.py 2>&1 >> $CT_DIR/logs/monitor.log

# 매주 일요일 검증
0 10 * * 0 cd $CT_DIR && $UV run ct verify 2>&1 >> $CT_DIR/logs/cron.log

# Notion 라이브 요약본 수집 (매일 오전 8시)
0 8 * * * cd $CT_DIR && $UV run python scripts/scrape_notion_live.py 2>&1 >> $CT_DIR/logs/cron.log

# 매일 아침 Telegram 리포트 (07:00)
0 7 * * * cd $CT_DIR && $UV run python scripts/monitor.py 2>&1 >> $CT_DIR/logs/cron.log
"

mkdir -p "$CT_DIR/logs"

# Append to crontab (avoid duplicates)
EXISTING=$(crontab -l 2>/dev/null || true)
if echo "$EXISTING" | grep -q "CloneTrading"; then
    echo "CloneTrading cron jobs already exist. Remove them first if you want to update."
    exit 1
fi

(echo "$EXISTING"; echo "$CRON_JOBS") | crontab -
echo "CloneTrading cron jobs installed. Verify with: crontab -l"
