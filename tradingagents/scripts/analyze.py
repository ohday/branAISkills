#!/usr/bin/env python3
"""TradingAgents Stock Analyzer — end-to-end automated stock analysis.

Flow:
  1. Parse arguments  →  resolve stock name/code
  2. Authenticate      →  get JWT token from TradingAgents API
  3. Submit analysis   →  POST /api/analysis/single
  4. Poll progress     →  GET /api/analysis/tasks/{id}/status
  5. Fetch result      →  GET /api/reports list → detail
  6. Format output     →  text summary + report link

Usage:
  python analyze.py "茅台"                    # Default comprehensive analysis
  python analyze.py --depth "快速" "茅台"     # Quick analysis
  python analyze.py --resolve-only "茅台"     # Only resolve stock code
"""

import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
CONFIG_DIR = SKILL_DIR / "config"
sys.path.insert(0, str(SCRIPT_DIR))

from stock_resolver import resolve_stock, get_multi_matches


def load_config() -> dict:
    path = CONFIG_DIR / "defaults.json"
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}


CONFIG = load_config()
API = CONFIG.get("api", {})
FRONTEND = CONFIG.get("frontend", {})
ANALYSIS = CONFIG.get("analysis", {})
POLLING = CONFIG.get("polling", {})


class TradingAgentsClient:
    """Minimal HTTP client for TradingAgents API."""

    def __init__(self, base_url: str = None, username: str = None, password: str = None):
        self.base_url = (base_url or API.get("base_url", "http://localhost:8000")).rstrip("/")
        self.username = username or API.get("username", "admin")
        self.password = password or API.get("password", "admin123")
        self.token: Optional[str] = None

    def _req(self, method: str, path: str, body: dict = None) -> dict:
        url = f"{self.base_url}{path}"
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data = json.dumps(body).encode() if body else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            err_body = e.read().decode() if e.fp else ""
            try:
                return json.loads(err_body) if err_body else {"error": str(e)}
            except json.JSONDecodeError:
                return {"error": f"HTTP {e.code}: {err_body[:200]}"}
        except Exception as e:
            return {"error": str(e)}

    def login(self) -> bool:
        resp = self._req("POST", "/api/auth/login", {"username": self.username, "password": self.password})
        token = resp.get("data", {}).get("access_token") or resp.get("access_token")
        if token:
            self.token = token
            return True
        return False

    def find_running_task(self, symbol: str) -> Optional[str]:
        """Find an existing running/pending task for the same stock. Returns task_id or None."""
        try:
            resp = self._req("GET", "/api/reports/list")
            reports = resp.get("data", {}).get("reports", [])
            # Check recent reports for the same stock_code that were created recently
            now = datetime.now()
            for r in reports:
                if r.get("stock_code") == symbol:
                    created = r.get("created_at", "")
                    if created:
                        try:
                            # Python 3.6 compat: parse ISO timestamp manually
                            ts = created[:19]  # "2026-04-29T14:51:25"
                            ct = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S")
                            # If a report was created in the last 15 minutes, we just analyzed this stock
                            if (now - ct).total_seconds() < 900:
                                return r.get("task_id")
                        except Exception:
                            pass
        except Exception:
            pass
        return None

    def submit_analysis(self, symbol: str, params: dict = None) -> Optional[str]:
        p = {
            "research_depth": params.get("research_depth", ANALYSIS.get("research_depth", "全面")),
            "market_type": params.get("market_type", ANALYSIS.get("market_type", "A股")),
            "language": params.get("language", ANALYSIS.get("language", "zh-CN")),
            "quick_analysis_model": params.get("quick_model", ANALYSIS.get("quick_model", "deepseek-chat")),
            "deep_analysis_model": params.get("deep_model", ANALYSIS.get("deep_model", "deepseek-chat")),
            "selected_analysts": params.get("selected_analysts", ANALYSIS.get("selected_analysts", ["market", "fundamentals", "news", "social"])),
            "include_sentiment": params.get("include_sentiment", True),
            "include_risk": params.get("include_risk", True),
        }
        resp = self._req("POST", "/api/analysis/single", {"symbol": symbol, "parameters": p})
        task_id = resp.get("data", {}).get("task_id") or resp.get("task_id")
        return task_id

    def get_task_status(self, task_id: str) -> dict:
        return self._req("GET", f"/api/analysis/tasks/{task_id}/status")

    def get_reports_list(self) -> list:
        resp = self._req("GET", "/api/reports/list")
        return resp.get("data", {}).get("reports", [])

    def get_report_detail(self, report_id: str) -> dict:
        resp = self._req("GET", f"/api/reports/{report_id}/detail")
        return resp.get("data", resp)


def poll_task(client: TradingAgentsClient, task_id: str, interval: int = None, max_wait: int = None) -> Optional[dict]:
    """Poll task status until completion or timeout."""
    interval = interval or POLLING.get("interval_seconds", 5)
    max_wait = max_wait or POLLING.get("max_wait_seconds", 1800)
    deadline = datetime.now() + timedelta(seconds=max_wait)
    last_progress = -1

    print(f"⏳ 分析任务 {task_id[:8]}... 开始轮询 (每{interval}s)")

    while datetime.now() < deadline:
        status = client.get_task_status(task_id)
        if "error" in status:
            # Task not found yet — may not be in MongoDB yet
            time.sleep(interval)
            continue

        data = status.get("data", status)
        progress = data.get("progress", 0)
        state = data.get("status", "unknown")
        message = data.get("message", "")

        if progress != last_progress:
            bar = _progress_bar(progress)
            print(f"  [{bar}] {progress}% {message}")
            last_progress = progress

        if state == "completed":
            print(f"✅ 分析完成!")
            return data
        elif state == "failed":
            error = data.get("error_message") or data.get("last_error") or "未知错误"
            print(f"❌ 分析失败: {error}")
            return None
        elif state == "cancelled":
            print(f"⚠️ 分析已被取消")
            return None

        time.sleep(interval)

    print(f"⏰ 超时 ({max_wait}s)，任务 {task_id} 可能仍在运行")
    return None


def find_report(client: TradingAgentsClient, task_id: str, symbol: str, max_retries: int = 12) -> Optional[dict]:
    """Find the report for a completed task, with retries. Returns full detail."""
    for i in range(max_retries):
        reports = client.get_reports_list()
        for r in reports:
            rid = r.get("id", "")
            # Try direct match first
            if r.get("task_id") == task_id or r.get("stock_code") == symbol:
                detail = client.get_report_detail(rid)
                if detail.get("recommendation") or detail.get("summary"):
                    return detail
                return detail if detail else r
            # Also check newly created reports without stock_code (by time proximity)
        time.sleep(5)
    return None


def format_summary(report: dict, stock_name: str, stock_code: str) -> str:
    """Format analysis result as a readable text summary."""
    lines = []
    recommendation = report.get("recommendation", "")
    confidence = report.get("confidence_score", 0)
    risk = report.get("risk_level", "未知")
    report_id = report.get("id", "")
    frontend_url = FRONTEND.get("base_url", "http://47.100.177.220:3000")
    report_path = FRONTEND.get("report_path", "/reports/view")

    # Header
    direction = "📈" if "买入" in recommendation else "📉" if "卖出" in recommendation else "📊"
    lines.append(f"{direction} **{stock_name}** ({stock_code}) 分析报告")
    lines.append("")

    # Key metrics
    # Try to extract price from market report
    price = _extract_price(report)
    target = _extract_target(recommendation)

    if price:
        lines.append(f"💰 当前价格：{price}")
    lines.append(f"🎯 投资建议：{recommendation}")
    if target:
        lines.append(f"🎯 目标价：{target}")
    lines.append(f"📊 置信度：{confidence} | 风险等级：{risk}")
    lines.append("")

    # Key points from summary
    summary = report.get("summary", "")
    if summary:
        lines.append("📋 关键要点：")
        points = _extract_key_points(summary)
        for pt in points:
            lines.append(f"  • {pt}")
        lines.append("")

    # Report link
    if report_id:
        lines.append(f"🔗 详细报告：{frontend_url}{report_path}/{report_id}")
    lines.append("")

    return "\n".join(lines)


def _extract_price(report: dict) -> Optional[str]:
    """Try to extract current price from report modules."""
    reports = report.get("reports", {})
    market_report = reports.get("market_report", "")
    if isinstance(market_report, str):
        for line in market_report.split("\n"):
            if "当前价格" in line or "最新价格" in line:
                return line.split("：")[-1].strip() if "：" in line else line.split(":")[-1].strip()
    return None


def _extract_target(recommendation: str) -> Optional[str]:
    """Extract target price from recommendation text."""
    import re
    m = re.search(r"目标价[格]?[：:]\s*([\d.]+\s*[元港元美元]*)", recommendation)
    if m:
        return m.group(1).strip()
    return None


def _extract_key_points(summary: str) -> list:
    """Extract 3-5 key points from the summary text."""
    points = []
    # Split by sentences
    sentences = summary.replace("。", "。\n").replace("；", "；\n").split("\n")
    for s in sentences:
        s = s.strip()
        if len(s) > 20 and not s.startswith("好的") and not s.startswith("我是"):
            points.append(s)
            if len(points) >= 5:
                break
    return points if points else [summary[:200]]


def _progress_bar(pct: int, width: int = 10) -> str:
    filled = int(width * pct / 100)
    return "█" * filled + "░" * (width - filled)


def main():
    parser = argparse.ArgumentParser(description="TradingAgents Stock Analyzer")
    parser.add_argument("query", nargs="*", help="Stock name or code to analyze")
    parser.add_argument("--depth", choices=["快速", "基础", "标准", "深度", "全面"],
                        default=None, help="Analysis depth (default: from config)")
    parser.add_argument("--resolve-only", action="store_true", help="Only resolve stock code, don't analyze")
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    args = parser.parse_args()

    query = " ".join(args.query) if args.query else None
    if not query:
        parser.print_help()
        sys.exit(1)

    # Step 1: Resolve stock
    if not args.json:
        print(f"🔍 正在解析股票名称: {query}")
    code, name, market, source = resolve_stock(query)

    if not code:
        if not args.json:
            print(f"❌ {source}")
        else:
            print(json.dumps({"error": source}, ensure_ascii=False))
        sys.exit(1)

    if not args.json:
        print(f"✅ {name} ({code}) | 市场: {market} | 来源: {source}")

    if args.resolve_only:
        return

    # Check if non-A-share
    if market and market != "A股":
        msg = f"港股和美股暂不支持自动分析。请使用 TradingAgents 前端手动操作，或等待后续版本支持。代码：{code}"
        if not args.json:
            print(f"⚠️ {msg}")
        else:
            print(json.dumps({"error": msg, "code": code, "name": name, "market": market}, ensure_ascii=False))
        sys.exit(0)

    # Step 2-6: Analyze
    client = TradingAgentsClient()

    if not args.json:
        print("🔐 正在登录 TradingAgents...")
    if not client.login():
        if not args.json:
            print("❌ 登录失败，请检查 API 服务状态")
        else:
            print(json.dumps({"error": "login failed"}, ensure_ascii=False))
        sys.exit(1)

    # Build analysis params
    params = {}
    if args.depth:
        params["research_depth"] = args.depth

    # Dedup: skip if a recent task exists for the same stock (prevents double analysis)
    existing_task = client.find_running_task(code)
    if existing_task:
        if not args.json:
            print(f"⏭️ 检测到 {name}({code}) 已于近期提交分析，跳过重复提交")
            print(f"📝 复用任务ID: {existing_task}")
        else:
            print(json.dumps({"status": "skipped", "reason": "duplicate", "task_id": existing_task, "stock_code": code, "stock_name": name}, ensure_ascii=False))
        sys.exit(0)

    if not args.json:
        depth = args.depth or ANALYSIS.get("research_depth", "全面")
        print(f"🚀 提交分析: {name} ({code}) | 深度: {depth} | 分析师: 全部")

    task_id = client.submit_analysis(code, params)
    if not task_id:
        if not args.json:
            print("❌ 提交分析失败")
        else:
            print(json.dumps({"error": "submission failed"}, ensure_ascii=False))
        sys.exit(1)

    if not args.json:
        print(f"📝 任务ID: {task_id}")

    # Poll
    result = poll_task(client, task_id)

    if not result:
        if not args.json:
            print(f"💡 可通过 TradingAgents 前端手动查看: {FRONTEND.get('base_url')}")
        else:
            print(json.dumps({"status": "timeout", "task_id": task_id}, ensure_ascii=False))
        sys.exit(1)

    # Find report
    if not args.json:
        print("📄 正在获取报告...")
    report = find_report(client, task_id, code)

    if not report:
        if not args.json:
            print(f"⚠️ 报告尚未生成，请稍后在 TradingAgents 前端查看")
            print(f"🔗 {FRONTEND.get('base_url')}/reports")
        else:
            print(json.dumps({"status": "completed", "task_id": task_id, "report": None}, ensure_ascii=False))
        sys.exit(0)

    report_id = report.get("id", "")
    frontend_url = FRONTEND.get("base_url", "http://47.100.177.220:3000")
    report_path = FRONTEND.get("report_path", "/reports/view")

    if args.json:
        print(json.dumps({
            "stock_code": code,
            "stock_name": name,
            "market": market,
            "recommendation": report.get("recommendation", ""),
            "confidence_score": report.get("confidence_score", 0),
            "risk_level": report.get("risk_level", ""),
            "summary": report.get("summary", ""),
            "report_url": f"{frontend_url}{report_path}/{report_id}",
            "task_id": task_id,
        }, ensure_ascii=False))
    else:
        print("")
        print(format_summary(report, name, code))


if __name__ == "__main__":
    main()
