---
name: tradingagents
description: 多智能体股票分析——基于本地 TradingAgents 引擎，支持模糊股票名解析、全面多维度分析、可视化报告
version: 1.0.0
author: OpenClaw
triggers:
  - "分析股票"
  - "帮我看看"
  - "股票分析"
  - "analyze stock"
  - "分析一下"
  - "看看这只股票"
metadata: {"clawdbot":{"emoji":"📊","requires":{"bins":["python3","curl"]},"config":{"env":{"TRADINGAGENTS_API_URL":{"description":"TradingAgents API 地址","default":"http://localhost:8000","required":true},"TRADINGAGENTS_USERNAME":{"description":"TradingAgents 用户名","default":"admin","required":true},"TRADINGAGENTS_PASSWORD":{"description":"TradingAgents 密码","default":"admin123","required":true},"TRADINGAGENTS_FRONTEND_URL":{"description":"TradingAgents 前端地址","default":"http://47.100.177.220:3000","required":true},"SEARXNG_URL":{"description":"SearXNG 实例地址","default":"http://localhost:8080","required":false}}}}}
---

# TradingAgents Stock Analyzer

调用本地 TradingAgents 多智能体引擎进行全面的股票分析。

## 触发方式

直接对话中使用以下任一关键词：
- "帮我看看茅台"
- "分析一下比亚迪"
- "分析股票 600519"
- "看看这只股票"

或使用 cron 定期自动调用。

## 命令

### 完整分析（默认）
```bash
python3 {baseDir}/scripts/analyze.py "茅台"
```
自动完成：名称解析 → 提交分析 → 等待完成 → 输出摘要+报告链接

### 仅解析股票代码
```bash
python3 {baseDir}/scripts/analyze.py --resolve-only "比亚迪"
```

### 指定分析深度
```bash
python3 {baseDir}/scripts/analyze.py --depth "快速" "茅台"    # 2-4 分钟
python3 {baseDir}/scripts/analyze.py --depth "标准" "茅台"    # 6-10 分钟
python3 {baseDir}/scripts/analyze.py --depth "全面" "茅台"    # 15-25 分钟
```

### Cron 定时调用

在 OpenClaw 中配置 cron：

```json
{
  "cron": "0 16 * * 1-5",
  "prompt": "AUTONOMOUS: 用 tradingagents skill 分析自选股 贵州茅台(600519)，深度=全面"
}
```

## ⚠️ 执行前置条件（重要）

**在每次批量分析前，必须执行数据新鲜度检查。**

### 数据同步与验证流程

1. 触发 BaoStock 和 AKShare 日K线数据同步
2. 确认当天收盘价已入库（检查 `last_trade_date` 是否为当天）
3. 如果数据无法更新到当天：
   - **中断任务**
   - **回复用户**："⚠️ 今日收盘数据尚未同步（当前最新日期：XXXX-XX-XX）。已取消本次分析，避免使用过期价格。"

### 手动触发同步

```bash
# 触发 BaoStock 日K同步
curl -s -X POST "http://localhost:8000/api/scheduler/jobs/baostock_daily_quotes_sync/trigger" \
  -H "Authorization: Bearer $TOKEN"

# 等待同步完成后再检查
sleep 30

# 检查数据新鲜度
python3 {baseDir}/scripts/check_data_freshness.py
```

### 数据新鲜度检查脚本

```bash
python3 {baseDir}/scripts/check_data_freshness.py
```

返回当天日期 vs 最新数据日期的对比。如果数据不是当天的，脚本返回退出码 1。

## 支持的市场

| 市场 | 模糊搜索 | 说明 |
|------|:---:|------|
| A股 | ✅ | 三层兜底：缓存 → AKShare → SearXNG |
| 港股 | ❌ | 请提供精确代码（如 00700） |
| 美股 | ❌ | 请提供精确代码（如 AAPL） |

## 输出格式

分析完成后会返回：

1. **文字摘要**：股票名、当前价格、投资建议、目标价、置信度、风险等级、关键要点
2. **详细报告链接**：TradingAgents 前端可视化报告页面

## 依赖

- TradingAgents Docker 服务（backend :8000, frontend :3000）
- SearXNG（localhost:8080，可选，用于联网搜索兜底）
- AKShare Python 库（安装在 tradingagents-backend 容器中）

## 配置

编辑 `config/defaults.json` 修改默认参数。
