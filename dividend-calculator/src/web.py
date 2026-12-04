"""本地 Web 页面和 JSON API。"""
import json
import logging
import sys
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root))

from src.analysis import run_stock_analysis
from src.dividend import DividendResult, calculate_true_dividend_yield
from src.pr import PRResult
from src.pr_calculator import compute_tsr
from src.sustainability_calculator import SustainabilityResult, explain_sustainability

logger = logging.getLogger(__name__)

# 页面来源与 GitHub Pages 统一为 site/（#94 双端收拢第一步）
STATIC_DIR = project_root / "site"
INDEX_FILE = STATIC_DIR / "index.html"
SCREENER_FILE = STATIC_DIR / "screener.html"
SCREENER_LOOSE_FILE = STATIC_DIR / "screener_loose.html"


def serialize_pr_result(result: PRResult) -> dict:
    """序列化市赚率计算结果为 JSON"""
    return asdict(result)


def attach_tsr(data: dict) -> dict:
    """在详情页 payload 上补「估值不变下的股东总回报率」（tsr，见 CONTEXT.md）。

    输入字段（pb/roe_latest/roe_5y_median/is_cyclical）来自 serialize_pr_result，
    dividend_yield_before_tax 由 handler 在调用前补入。股息率缺失（无分红）按 0
    参与公式 → TSR 退化为 ROE，与 JS 端 computeFromRaw（yields[0]=0）一致；
    ROE/PB 缺失 → None（页面明示「数据不足」）。
    """
    yield_val = data.get("dividend_yield_before_tax")
    data["tsr"] = compute_tsr(
        data.get("roe_latest"), data.get("roe_5y_median"),
        bool(data.get("is_cyclical")),
        yield_val if yield_val is not None else 0.0, data.get("pb"),
    )
    return data


def serialize_sustainability(result: SustainabilityResult) -> dict:
    """序列化可持续性评估结果为 JSON（字段名与 JS 端对齐）。"""
    return {
        "triggered": result.triggered,
        "verdict": result.verdict,
        "score": result.score,
        "score_100": result.score_100,
        "fatal_flags": list(result.fatal_flags),
        "warning_flags": list(result.warning_flags),
        "dimension_scores": dict(result.dimension_scores),
        "metrics": {k: v for k, v in result.metrics.items()},
        "branch": result.branch,
        "notes": list(result.notes),
        "dividend_cagr": result.dividend_cagr,
        "dividend_trend": result.dividend_trend,
        "dividend_cagr_years": result.dividend_cagr_years,
        "dividend_cagr_note": result.dividend_cagr_note,
        "explanation": explain_sustainability(result),
    }


def serialize_result(result: DividendResult) -> dict:
    d = asdict(result)
    d["has_dividend"] = result.total_dividend > 0
    return d


class DividendRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed_url = urlparse(self.path)

        if parsed_url.path == "/":
            self._send_file(INDEX_FILE, "text/html; charset=utf-8")
            return

        if parsed_url.path == "/screener.html":
            self._send_file(SCREENER_FILE, "text/html; charset=utf-8")
            return

        if parsed_url.path == "/screener_loose.html":
            self._send_file(SCREENER_LOOSE_FILE, "text/html; charset=utf-8")
            return

        if parsed_url.path == "/portfolio.html":
            self._send_file(STATIC_DIR / "portfolio.html", "text/html; charset=utf-8")
            return

        if parsed_url.path.startswith("/screener/"):
            # 选股结果 JSON（site/screener/，与 GitHub Pages 同源）
            # 宽口径在子目录 /screener/loose/，用相对路径保留目录层级
            rel = parsed_url.path[len("/screener/"):]
            base = (STATIC_DIR / "screener").resolve()
            target = (base / rel).resolve()
            if not str(target).startswith(str(base)):
                self._send_json(404, {"success": False, "error": "路径非法"})
                return
            self._send_file(target, "application/json; charset=utf-8")
            return

        if parsed_url.path.startswith("/js/"):
            # 页面引用的 JS（site/js/），如 screener_render.js
            rel = Path(parsed_url.path).name
            self._send_file(STATIC_DIR / "js" / rel, "application/javascript; charset=utf-8")
            return

        if parsed_url.path == "/health":
            self._send_json(200, {"ok": True})
            return

        if parsed_url.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        if parsed_url.path == "/api/calculate":
            self._handle_calculate(parsed_url.query)
            return

        if parsed_url.path == "/api/pr":
            self._handle_pr(parsed_url.query)
            return

        if parsed_url.path == "/api/historical-data":
            self._handle_historical_data(parsed_url.query)
            return

        self._send_json(404, {"success": False, "error": "页面不存在"})

    def do_OPTIONS(self):
        """处理 CORS 预检请求"""
        self.send_response(204)
        self._set_cors_headers()
        self.end_headers()

    def log_message(self, format, *args):
        logger.debug(format, *args)

    def _handle_calculate(self, query: str):
        params = parse_qs(query)
        stock_input = params.get("stock", [""])[0].strip()

        if not stock_input:
            self._send_json(400, {"success": False, "error": "请输入股票代码或股票名称"})
            return

        if len(stock_input) > 64:
            self._send_json(400, {"success": False, "error": "输入内容过长"})
            return

        try:
            result = calculate_true_dividend_yield(stock_input)
        except Exception:
            self._send_json(500, {"success": False, "error": "计算过程出错，请稍后重试"})
            return

        if result is None:
            # 提供更详细的错误提示
            error_msg = "无法获取股票数据"
            # 检查是否是代码格式问题
            if stock_input and not (stock_input.isdigit() and len(stock_input) == 6):
                error_msg = "请输入正确格式的6位股票代码，或准确的股票名称"
            else:
                error_msg = "无法获取数据。请检查股票代码是否正确，或网络连接是否正常（数据源可能暂时不可用）"

            self._send_json(
                404,
                {"success": False, "error": error_msg},
            )
            return

        self._send_json(200, {"success": True, "data": serialize_result(result)})

    def _handle_pr(self, query: str):
        """处理市赚率计算请求"""
        params = parse_qs(query)
        stock_input = params.get("stock", [""])[0].strip()

        if not stock_input:
            self._send_json(400, {"success": False, "error": "请输入股票代码"})
            return

        if len(stock_input) > 64:
            self._send_json(400, {"success": False, "error": "输入内容过长"})
            return

        try:
            analysis = run_stock_analysis(stock_input)
        except Exception:
            self._send_json(500, {"success": False, "error": "计算过程出错，请稍后重试"})
            return

        if analysis is None:
            self._send_json(404, {"success": False, "error": "无法获取股票数据，请检查股票代码"})
            return

        data = serialize_pr_result(analysis.pr_result)
        data["dividend_yield_before_tax"] = analysis.dividend_yield_before_tax
        data = attach_tsr(data)
        data["sustainability"] = (
            serialize_sustainability(analysis.sustainability)
            if analysis.sustainability is not None else None
        )
        # 下一财年前瞻股息率（模型估算，仅展示，不进判定）
        data["forward"] = (
            asdict(analysis.forward_yield) if analysis.forward_yield is not None else None
        )
        # 现金回报率（现金分红 + 注销类回购，仅展示，与上面 ROE 口径的 tsr 无关）
        data["cash_return"] = (
            asdict(analysis.cash_return) if analysis.cash_return is not None else None
        )
        self._send_json(200, {"success": True, "data": data})

    def _handle_historical_data(self, query: str):
        from datetime import datetime
        from src.api import get_historical_data

        params = parse_qs(query)
        stock_input = params.get("stock", [""])[0].strip()

        if not stock_input:
            self._send_json(400, {"success": False, "error": "请输入股票代码"})
            return

        if len(stock_input) > 64:
            self._send_json(400, {"success": False, "error": "输入内容过长"})
            return

        try:
            data = get_historical_data(stock_input)
        except Exception:
            self._send_json(500, {"success": False, "error": "获取历史数据失败，请稍后重试"})
            return

        if data is None or not data.monthly_prices:
            self._send_json(404, {"success": False, "error": "无法获取历史数据，请检查股票代码"})
            return

        self._send_json(200, {
            "success": True,
            "data": {
                "stock_code": data.stock_code,
                "stock_name": data.stock_name,
                "data_date": datetime.now().strftime("%Y-%m-%d"),
                "monthly_prices": [
                    {"date": p.date, "close": round(p.close, 2),
                     "close_nominal": round(p.close_nominal, 2) if p.close_nominal is not None else None}
                    for p in data.monthly_prices
                ],
                "total_shares_now": data.total_shares_now,
                "dividend_records": [
                    {
                        "ex_dividend_date": d.ex_dividend_date,
                        "dividend_per_10": d.dividend_per_10,
                        "report_time": d.report_time,
                        "plan_notice_date": d.plan_notice_date,
                        "total_shares": d.total_shares,
                        "transfer_per_10": d.transfer_per_10,
                    }
                    for d in data.dividend_records
                ],
            },
        })

    def _set_cors_headers(self):
        """设置 CORS 响应头"""
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_json(self, status: int, body: dict):
        content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self._set_cors_headers()
        self.end_headers()
        self.wfile.write(content)

    def _send_file(self, file_path: Path, content_type: str):
        if not file_path.exists():
            self._send_json(404, {"success": False, "error": "页面文件不存在"})
            return

        content = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def main():
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    host = "127.0.0.1"
    port = 8000
    server = ThreadingHTTPServer((host, port), DividendRequestHandler)
    print("真实股息率计算器 Web 页面已启动:")
    print(f"http://{host}:{port}")
    print("按 Ctrl+C 退出")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
