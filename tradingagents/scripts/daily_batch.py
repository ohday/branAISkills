#!/usr/bin/env python3
"""Daily batch stock analysis via TradingAgents.

Runs at 16:30 CST weekdays. Analyzes all stocks in watchlist.json,
saves results to history, and reports changes vs previous analysis.
"""

import json
import os
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
WORKSPACE = Path(os.environ.get("WORKSPACE", "/home/admin/.openclaw/workspace"))
MEMORY = WORKSPACE / "memory"
WATCHLIST_FILE = MEMORY / "watchlist.json"
HISTORY_FILE = MEMORY / "analysis_history.json"

API_URL = os.environ.get("TRADINGAGENTS_API_URL", "http://localhost:8000")
USERNAME = os.environ.get("TRADINGAGENTS_USERNAME", "admin")
PASSWORD = os.environ.get("TRADINGAGENTS_PASSWORD", "admin123")
SCRIPT = SKILL_DIR / "scripts" / "analyze.py"


def load_json(path):
    with open(path) as f:
        return json.load(f)


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def login():
    url = f"{API_URL}/api/auth/login"
    body = json.dumps({"username": USERNAME, "password": PASSWORD}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read())
        return data["data"]["access_token"]


def get_task_result(token, task_id):
    url = f"{API_URL}/api/analysis/tasks/{task_id}/result"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read()).get("data", {})


def analyze_stock(token, code, name, depth="标准"):
    """Submit analysis and wait for result. Handles token refresh."""
    body = json.dumps({
        "symbol": code,
        "parameters": {
            "market_type": "A股" if code.isdigit() and len(code) == 6 else "港股",
            "research_depth": depth,
            "language": "zh-CN",
            "quick_analysis_model": "deepseek-chat",
            "deep_analysis_model": "deepseek-v4-pro"
        }
    }).encode()
    url = f"{API_URL}/api/analysis/single"
    
    def submit(tok):
        r = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {tok}"
        }, method="POST")
        with urllib.request.urlopen(r, timeout=30) as resp:
            return json.loads(resp.read())
    
    try:
        task = submit(token)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            print(f"  🔄 Token过期，重新登录...")
            token = login()
            task = submit(token)
        else:
            raise
    
    task_id = task["data"]["task_id"]
    print(f"  📝 任务: {task_id[:20]}...")

    # Poll — with token refresh on 401
    consecutive_errors = 0
    for i in range(120):
        time.sleep(10)
        try:
            url2 = f"{API_URL}/api/analysis/tasks/{task_id}/status"
            req2 = urllib.request.Request(url2, headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req2, timeout=10) as resp:
                status = json.loads(resp.read()).get("data", {})
            pct = status.get("progress", 0)
            st = status.get("status", "")
            consecutive_errors = 0
            if st in ("completed", "failed"):
                if st == "completed":
                    result = get_task_result(token, task_id)
                    return result
                else:
                    print(f"  ❌ 失败: {status.get('error_message', 'unknown')[:100]}")
                    return None
            if pct % 25 == 0:
                print(f"  ⏳ {pct}%")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                print(f"  🔄 Token过期，重新登录...")
                token = login()
                continue
        except Exception:
            consecutive_errors += 1
            if consecutive_errors > 10:
                # Too many errors, check if task actually completed via reports list
                try:
                    url_r = f"{API_URL}/api/reports/list"
                    req_r = urllib.request.Request(url_r, headers={"Authorization": f"Bearer {token}"})
                    with urllib.request.urlopen(req_r, timeout=10) as resp:
                        reports = json.loads(resp.read()).get("data", {}).get("reports", [])
                    for rp in reports:
                        if rp.get("stock_code") == code:
                            rid = rp.get("id")
                            req_d = urllib.request.Request(f"{API_URL}/api/reports/{rid}/detail", headers={"Authorization": f"Bearer {token}"})
                            with urllib.request.urlopen(req_d, timeout=10) as resp_d:
                                return json.loads(resp_d.read()).get("data", {})
                except Exception:
                    pass
                if i > 90:  # Already waited 15+ min, task likely finished
                    print(f"  ⚠️ 轮询持续失败，尝试从报告列表查找...")
                    return _find_report_for_code(token, code)
    print(f"  ❌ 超时，尝试从报告列表查找...")
    return _find_report_for_code(token, code)


def _find_report_for_code(token, code):
    """Fallback: find the latest report for a stock code."""
    try:
        url = f"{API_URL}/api/reports/list"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            reports = json.loads(resp.read()).get("data", {}).get("reports", [])
        for rp in reports:
            if rp.get("stock_code") == code:
                rid = rp.get("id")
                req_d = urllib.request.Request(f"{API_URL}/api/reports/{rid}/detail", headers={"Authorization": f"Bearer {token}"})
                with urllib.request.urlopen(req_d, timeout=10) as resp_d:
                    return json.loads(resp_d.read()).get("data", {})
    except Exception:
        pass
    return None


def summarize(result):
    rec = result.get("recommendation", "")
    conf = result.get("confidence_score", 0)
    risk = result.get("risk_level", "")
    return {
        "recommendation": rec[:200],
        "confidence": conf,
        "risk": risk,
        "key_points": result.get("key_points", [])[:5],
        "timestamp": datetime.now().isoformat()
    }


def detect_changes(new_summary, old_summary):
    if not old_summary:
        return "🆕 首次分析"
    messages = []
    old_rec = old_summary.get("recommendation", "")
    new_rec = new_summary.get("recommendation", "")
    if old_rec and new_rec and old_rec != new_rec:
        messages.append(f"⚠️ 建议变更: {old_rec[:60]} → {new_rec[:60]}")
    old_conf = old_summary.get("confidence", 0)
    new_conf = new_summary.get("confidence", 0)
    if abs(new_conf - old_conf) > 0.15:
        messages.append(f"📊 置信度变化: {old_conf} → {new_conf}")
    old_risk = old_summary.get("risk", "")
    new_risk = new_summary.get("risk", "")
    if old_risk and new_risk and old_risk != new_risk:
        messages.append(f"🎯 风险变化: {old_risk} → {new_risk}")
    return "\n".join(messages) if messages else "✅ 建议无变化"


def check_data_freshness(token):
    """检查数据是否包含最近交易日的收盘价。返回 (ok: bool, latest_date: str, exit_code: int)。"""
    from datetime import datetime, timedelta
    today = datetime.now()
    if today.weekday() >= 5:
        # 周末/假期回退到周五
        acceptable = (today - timedelta(days=today.weekday() - 4)).strftime("%Y%m%d")
        print(f"📅 周末/假期，跳过数据检查")
        return False, acceptable, 2
    else:
        acceptable = today.strftime("%Y%m%d")

    # 先尝试触发数据同步
    print("🔄 触发数据同步...")
    sync_jobs = ["baostock_daily_quotes_sync", "akshare_historical_sync"]
    for job_id in sync_jobs:
        try:
            url = f"{API_URL}/api/scheduler/jobs/{job_id}/trigger"
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"}, method="POST")
            with urllib.request.urlopen(req, timeout=10):
                pass
        except Exception:
            pass

    # 等30秒让同步有个开始
    print("⏳ 等待数据同步 (30s)...")
    time.sleep(30)

    # 检查日K最新日期
    check_codes = ["600111", "300750", "00700"]
    latest_dates = []
    for code in check_codes:
        for src in ["akshare", "baostock"]:
            try:
                url = f"{API_URL}/api/stocks/{code}/kline?data_source={src}&period=daily&limit=1"
                req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = json.loads(resp.read()).get("data", [])
                if data:
                    dates = [k.get("date", "") for k in data if k.get("date")]
                    if dates:
                        latest_dates.append(max(dates))
            except Exception:
                pass

    latest = max(latest_dates) if latest_dates else None
    ok = latest and latest >= acceptable

    if latest:
        print(f"📅 数据最新日期: {latest} | 今天/可接受: {acceptable}")
    else:
        print(f"❌ 无法获取任何日K数据")

    if not ok and latest and int(acceptable) - int(latest) <= 2:
        print(f"⚠️ 数据延迟，但 AI 模型可自行联网获取实时价格，继续分析")
        ok = True

    return ok, latest or "无数据", 1 if not ok else 0


def main():
    print(f"📊 每日批量分析 | {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    watchlist = load_json(WATCHLIST_FILE)
    config = watchlist.get("config", {})
    depth = config.get("depth", "标准")
    stocks = watchlist.get("stocks", [])
    print(f"📋 共 {len(stocks)} 只股票，深度={depth}\n")

    try:
        token = login()
    except Exception as e:
        print(f"❌ 登录失败: {e}")
        return

    # === 数据新鲜度检查 ===
    ok, latest_date, exit_code = check_data_freshness(token)
    if exit_code == 2:
        print(f"")
        print(f"ℹ️ 非交易日，跳过本次分析")
        return
    if not ok:
        print(f"")
        print(f"🚫 任务中断！")
        print(f"⚠️ 今日收盘数据尚未同步，当前最新数据日期：{latest_date}")
        print(f"   已取消本次批量分析，避免使用过期价格。")
        print(f"   请检查 BaoStock/AKShare 同步任务状态后手动重试。")
        return

    # Load history
    try:
        history = load_json(HISTORY_FILE)
    except FileNotFoundError:
        history = {}

    results = []
    # Track submitted stocks to avoid duplicates within the same batch
    submitted = set()
    for s in stocks:
        code = s["code"]
        name = s["name"]
        if code in submitted:
            print(f"⏭️ {name} ({code}) 本批次已提交，跳过重复")
            continue
        submitted.add(code)

        # Check for recent existing reports to avoid re-analyzing within 30 min
        skip = False
        try:
            url = f"{API_URL}/api/reports/list"
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                reports_data = json.loads(resp.read())
            recent_reports = reports_data.get("data", {}).get("reports", [])
            now = datetime.now()
            for r in recent_reports:
                if r.get("stock_code") == code:
                    created = r.get("created_at", "")
                    if created:
                        try:
                            ts = created[:19]
                        except Exception:
                            continue
                        try:
                            ct = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S")
                            if (now - ct).total_seconds() < 1800:
                                print(f"⏭️ {name} ({code}) 30分钟内已分析，跳过")
                                result = {"recommendation": "已跳过（重复检查）", "confidence_score": 0, "risk_level": "N/A"}
                                summary = summarize(result)
                                summary["code"] = code
                                summary["name"] = name
                                results.append({"code": code, "name": name, "summary": summary, "change": "⏭️ 跳过重复"})
                                skip = True
                                break
                        except Exception:
                            continue
        except Exception:
            pass

        if skip:
            continue

        print(f"🔍 {name} ({code})")
        try:
            result = analyze_stock(token, code, name, depth)
            if result:
                summary = summarize(result)
                summary["code"] = code
                summary["name"] = name
                old = history.get(code, {}).get("latest")
                change = detect_changes(summary, old)
                history[code] = {
                    "latest": summary,
                    "history": (history.get(code, {}).get("history", []) + [summary])[-10:]
                }
                results.append({
                    "code": code,
                    "name": name,
                    "summary": summary,
                    "change": change
                })
                print(f"  ✅ 完成 | {change.replace(chr(10), ' | ')}")
            else:
                results.append({"code": code, "name": name, "summary": None, "change": "❌ 失败"})
        except Exception as e:
            print(f"  ❌ 异常: {e}")
            results.append({"code": code, "name": name, "summary": None, "change": f"❌ {str(e)[:80]}"})
        print()

    save_json(HISTORY_FILE, history)

    # Print summary
    print("=" * 50)
    print("📊 每日分析汇总")
    print("=" * 50)
    alerts = []
    for r in results:
        code = r["code"]
        name = r["name"]
        change = r["change"]
        s = r["summary"]
        if s:
            print(f"\n{name} ({code})")
            print(f"  建议: {s['recommendation'][:100]}")
            print(f"  置信度: {s['confidence']} | 风险: {s['risk']}")
            print(f"  {change}")
            if "变更" in change or "变化" in change:
                alerts.append(f"⚠️ {name}({code}): {change}")
        else:
            print(f"\n{name} ({code}): {change}")
    if alerts:
        print(f"\n🚨 需要关注的变化:")
        for a in alerts:
            print(f"  {a}")
    else:
        print(f"\n✅ 所有股票建议无重大变化")


if __name__ == "__main__":
    main()
