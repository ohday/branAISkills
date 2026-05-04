#!/bin/bash
# Daily batch analysis cron wrapper
# Called by OpenClaw cron at 16:30 CST weekdays

cd /home/admin/.openclaw/workspace
python3 skills/tradingagents/scripts/daily_batch.py > /tmp/daily_analysis.log 2>&1
echo "DONE"
