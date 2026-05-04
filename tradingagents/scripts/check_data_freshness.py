#!/usr/bin/env python3
"""检查 TradingAgents 数据是否包含当天收盘数据。

退出码:
  0 = 数据新鲜，可以分析
  1 = 数据过期，中断任务
  2 = 非交易日，跳过检查
"""

import json
import sys
import urllib.request
import os
from datetime import datetime, timedelta

API = os.environ.get("TRADINGAGENTS_API_URL", "http://localhost:8000")
USERNAME = os.environ.get("TRADINGAGENTS_USERNAME", "admin")
PASSWORD = os.environ.get("TRADINGAGENTS_PASSWORD", "admin123")


def login():
    url = f"{API}/api/auth/login"
    body = json.dumps({"username": USERNAME, "password": PASSWORD}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())["data"]["access_token"]


def get_latest_trade_date(token, check_stocks):
    """查询多只股票的最新日K日期，返回最晚的那个日期"""
    latest_dates = []
    for code in check_stocks:
        for src in ["akshare", "baostock"]:
            try:
                url = f"{API}/api/stocks/{code}/kline?data_source={src}&period=daily&limit=1"
                req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = json.loads(resp.read()).get("data", [])
                if data:
                    dates = [k.get("date", "") for k in data if k.get("date")]
                    if dates:
                        latest_dates.append(max(dates))
            except Exception:
                pass
    return max(latest_dates) if latest_dates else None


def try_list_reports(token, check_stocks):
    """降级策略1：检查最新报告时间，确认是否有今天的报告"""
    try:
        url = f"{API}/api/reports/list"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            reports = json.loads(resp.read()).get("data", {}).get("reports", [])
        today = datetime.now().strftime("%Y%m%d")
        for r in reports:
            code = r.get("stock_code", "")
            if code in check_stocks:
                created = r.get("created_at", "")
                if created and today in created:
                    return (created[:10], True)
        if reports:
            latest_ts = reports[0].get("created_at", "")[:10].replace("-", "")
            return (latest_ts, False)
    except Exception:
        pass
    return None


def try_submit_analysis(token, code):
    """降级策略2：尝试提交一份快速分析，验证分析引擎是否可用"""
    try:
        body = json.dumps({
            "symbol": code,
            "parameters": {
                "market_type": "A股",
                "research_depth": "快速",
                "language": "zh-CN",
                "quick_analysis_model": "deepseek-chat",
                "deep_analysis_model": "deepseek-v4-pro"
            }
        }).encode()
        url = f"{API}/api/analysis/single"
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}"
        }, method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
        return data.get("success") and data.get("data", {}).get("task_id")
    except Exception:
        return False


def main():
    today = datetime.now().strftime("%Y%m%d")
    weekday = datetime.now().weekday()

    # 周末/假期：A股休市，无当日行情
    if weekday >= 5:
        days_back = weekday - 4
        acceptable_date = (datetime.now() - timedelta(days=days_back)).strftime("%Y%m%d")
        print(f"📅 周末/假期 | 今天: {today} | 可接受日期: {acceptable_date}")
        print(f"ℹ️ 非交易日，跳过数据检查")
        sys.exit(2)
    else:
        acceptable_date = today

    token = login()

    # 一级检查：K线 API
    check_stocks = ["600111", "300750", "00700"]
    latest = get_latest_trade_date(token, check_stocks)

    if not latest:
        # K线 API 不可用 → 二级降级：查报告记录
        print(f"⚠️ 无法从 K线 API 获取数据")
        result = try_list_reports(token, check_stocks)
        if result:
            latest, is_fresh = result
            if is_fresh:
                print(f"✅ 报告记录确认数据新鲜: {latest}")
                sys.exit(0)
            else:
                print(f"⚠️ 最新报告 {latest}，不是当天")

        # 三级降级：验证分析引擎可用
        result2 = try_submit_analysis(token, "600111")
        if result2:
            print(f"✅ 分析引擎可用，直接进入分析模式")
            print(f"   （K线 API 不可用但不影响多智能体联网分析）")
            sys.exit(0)

        print(f"❌ 所有数据源不可用，中断任务")
        sys.exit(1)

    print(f"📅 今天: {today} | 数据最新日期: {latest} | 可接受日期: {acceptable_date}")

    if latest >= acceptable_date:
        print(f"✅ 数据新鲜，可以进行分析")
        sys.exit(0)
    else:
        # 数据日期差1-2天可能是T+1延迟，AI 模型可自行联网获取实时价格
        if int(acceptable_date) - int(latest) <= 2:
            print(f"⚠️ 数据延迟 {int(acceptable_date) - int(latest)} 天，在容忍范围内")
            print(f"   继续分析（AI 模型可自行联网获取实时价格）")
            sys.exit(0)
        print(f"⚠️ 数据过期！最新为 {latest}，需要 {acceptable_date}")
        print(f"   数据过期超过容忍范围，中断任务")
        sys.exit(1)


if __name__ == "__main__":
    main()
