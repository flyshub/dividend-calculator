#!/usr/bin/env python3
"""T2 历史回测数据库构建（issue #85）：全 A 四层漏斗回测数据管线（方案 V3）。

产出 data/backtest.db，9 张表：
  stock_list       全 A（含退市，消除幸存者偏差）
  daily_price      日频不复权收盘价（腾讯 fqkline 分段拉取，2013-2026 两段）
  daily_pe         日频 PE_TTM（akshare 百度估值，列名 date/value）
  dividend_history 历史分红（东财 RPT_SHAREBONUS_DET，含公告日，回测无未来函数约束）
  finance_history  历史财务（东财 MAINFINADATA，仅保留 12-31 完整财年，month==12 规则）
  index_daily      基准指数（中证全收益 H00922/H00300）
  total_shares     总股本（腾讯 Index 73 当前快照，近似时序值）
  industry         行业分类（东财 datacenter，近似时序值）
  build_progress   断点续传标记（按 表×code 记录已完成，空结果也标记，避免重复请求）

数据铁律：数据源不可用即记缺失（0 行 + 标记完成），绝不编造、推算补缺。
网络请求统一 3 次退避重试 + 30s 读取超时；批量拉取每请求间隔 0.15s 限速友好。

口径说明：
  - PRETAX_BONUS_RMB 为「每 10 股派息」（与 site/js/calculator.js 一致），
    字段名 cash_div_10shares 如实反映单位，未按每股折算（口径准确优先）。
  - ROE 字段取 ROEJQ（加权净资产收益率）：实测 ROE_WEIGHTED 在该东财接口全为 None
    （死字段），ROEJQ 有值且与公开年报核对一致（招行 2024 加权 ROE 14.49%）。
  - 沪市退市列表只提供「暂停上市日期」（无正式退市日期字段），
    delist_date 存该值：暂停上市日 = 最后交易日，回测以此为退市边界更准确。
  - 现存 A 股列表（stock_info_a_code_name）无上市日期字段 → list_date 留 NULL。
  - 中证官网 closeweight xls 下载路径已失效（返回 SPA HTML），
    改用 akshare stock_zh_index_hist_csindex（同一中证官方数据源，含全收益指数）。

用法:
    cd dividend-calculator
    python scripts/build_backtest_db.py --sample          # 抽样 5 只快速验证
    python scripts/build_backtest_db.py                   # 全 A 全量
    python scripts/build_backtest_db.py --table daily_pe  # 只构建单表（可断点续传）
    python scripts/build_backtest_db.py --codes 600519,000858  # 自定义代码
"""
import argparse
import os
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import re

import requests
import requests.adapters
from urllib3.util.retry import Retry

from src.eastmoney_fetcher import fetch_dividend_rows, fetch_financial_rows

_FIELD_TOTAL_SHARES = 73  # 腾讯行情字段下标（总股本，含 A+H，A+H 必须用此）

DB_PATH = PROJECT_ROOT / "data" / "backtest.db"

SAMPLE_CODES = ["600036", "600900", "601398", "000001", "601988"]
INDEX_CODES = ["H00922", "H00300"]

# 2026-12 实测：web./裸 ifzq 域在本机连续取数后会返回 501 WAF 页；
# proxy.finance.qq.com 的 newfqkline 同 schema（data.<symbol>.day）、无复权参数即不复权，
# 且按 IP 限流更宽松（10/10 @0.3s 通过）。
_KLINE_URL = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
# 腾讯日K单次最多约 2000 根（实测 3000/5000 被拒），2013-2026 分两段
_KLINE_SEGMENTS = [("2013-01-01", "2018-12-31"), ("2019-01-01", None)]  # None=今天
_RATE_LIMIT_SLEEP = float(os.environ.get("BUILD_PACE", "0.4"))
# 批量拉取限速：0.15s/6 并发会被腾讯/百度限流（2026-12 实测）；被限流时用 BUILD_PACE=1.2 慢跑

# GitHub Actions runner 位于海外，东财/腾讯接口偶发限流超时（CLAUDE.md 已知坑）
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
_HTTP = requests.Session()
_HTTP.headers.update(_UA)
_HTTP.mount(
    "https://",
    requests.adapters.HTTPAdapter(
        max_retries=Retry(total=3, connect=3, read=3, backoff_factor=1.0,
                          status_forcelist=[429, 500, 502, 503, 504]),
    ),
)

SCHEMA = {
    "stock_list": """
        CREATE TABLE IF NOT EXISTS stock_list (
            code        TEXT PRIMARY KEY,
            name        TEXT,
            list_date   TEXT,   -- 现存 A 股来源无此字段，留 NULL（不虚构）
            delist_date TEXT,   -- 沪市为暂停上市日期（无正式退市字段）
            board       TEXT CHECK (board IN ('SH','SZ','BJ'))
        )""",
    "daily_price": """
        CREATE TABLE IF NOT EXISTS daily_price (
            code  TEXT NOT NULL,
            date  TEXT NOT NULL,
            close REAL,
            PRIMARY KEY (code, date)
        )""",
    "daily_pe": """
        CREATE TABLE IF NOT EXISTS daily_pe (
            code   TEXT NOT NULL,
            date   TEXT NOT NULL,
            pe_ttm REAL,
            PRIMARY KEY (code, date)
        )""",
    "dividend_history": """
        CREATE TABLE IF NOT EXISTS dividend_history (
            code              TEXT NOT NULL,
            announce_date     TEXT,   -- NOTICE_DATE 公告日（无未来函数约束的关键）
            report_date       TEXT,   -- REPORT_DATE 报告期（12-31 完整财年 / 中期）
            ex_dividend_date  TEXT,   -- EX_DIVIDEND_DATE 除权除息日
            cash_div_10shares REAL,   -- PRETAX_BONUS_RMB 每10股派息
            bonus_ratio       REAL,   -- BONUS_RATIO 每10股送股数（送股，除权因子）
            trans_ratio       REAL,   -- BONUS_IT_RATIO 每10股转增股数（转增，除权因子）
            PRIMARY KEY (code, report_date)
        )""",
    "finance_history": """
        CREATE TABLE IF NOT EXISTS finance_history (
            code                TEXT NOT NULL,
            report_date         TEXT NOT NULL,  -- 仅 12-31 完整财年（month==12 规则）
            roe                 REAL,   -- ROEJQ 加权净资产收益率（ROE_WEIGHTED 为该接口死字段，实测全 None）
            net_profit          REAL,   -- PARENTNETPROFIT 归母净利润
            net_cash_operate    REAL,   -- NETCASH_OPERATE_PK 经营现金流净额（银行替代字段）
            bps                 REAL,   -- BPS 每股净资产
            newcapitalader      REAL,   -- NEWCAPITALADER 资本充足率（银行专项）
            loan_provision_ratio REAL,  -- LOAN_PROVISION_RATIO 拨备覆盖率（银行专项）
            notice_date         TEXT,   -- NOTICE_DATE 实际披露日（消除财报未来函数的关键，T2 #107）
            total_assets        REAL,   -- TOTAL_ASSETS_PK 总资产（L4 资产负债表维度，T2 #125）
            total_liabilities   REAL,   -- LIABILITY 总负债（L4 资产负债率推算）
            net_profit_yoy      REAL,   -- DJD_DPNP_YOY 归母净利润同比（百分数，L4 盈利质量）
            investing_cf        REAL,   -- NETCASH_INVEST_PK 投资活动现金流净额（L4 FCF 降级路径）
            capex               REAL,   -- CONSTRUCT_LONG_ASSET 资本开支（GCASHFLOW 接口，银行股无此字段）
            PRIMARY KEY (code, report_date)
        )""",
    "index_daily": """
        CREATE TABLE IF NOT EXISTS index_daily (
            code  TEXT NOT NULL,
            date  TEXT NOT NULL,
            close REAL,
            PRIMARY KEY (code, date)
        )""",
    "build_progress": """
        CREATE TABLE IF NOT EXISTS build_progress (
            table_name TEXT NOT NULL,
            code       TEXT NOT NULL,
            built_at   TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (table_name, code)
        )""",
    "total_shares": """
        CREATE TABLE IF NOT EXISTS total_shares (
            code         TEXT PRIMARY KEY,
            total_shares REAL NOT NULL,
            asof         TEXT NOT NULL DEFAULT (datetime('now'))  -- 拉取日期（当前快照，无历史）
        )""",
    "industry": """
        CREATE TABLE IF NOT EXISTS industry (
            code     TEXT PRIMARY KEY,
            industry TEXT NOT NULL,   -- EM2016 优先 / INDUSTRYCSRC1 降级
            asof     TEXT NOT NULL DEFAULT (datetime('now'))
        )""",
}

# 各表独立构建函数（可单独跑、断点续传）
BUILDERS = {}


# ---------------------------------------------------------------------------
# 通用
# ---------------------------------------------------------------------------

def _get(url: str, **kwargs) -> requests.Response:
    """统一带重试会话的 GET（3 次退避 + 30s 读取超时）。"""
    kwargs.setdefault("timeout", (5, 30))
    return _HTTP.get(url, **kwargs)


def _pace(*, factor: float = 1.0) -> None:
    """批量拉取限速：默认 0.4s/请求；分片并行时由调用方加大 factor。"""
    time.sleep(_RATE_LIMIT_SLEEP * factor)


_FAIL_ABORT = 20          # 连续失败多少只判定数据源不可用并中止本表
_REQUEST_TIMEOUT = 45     # 单次外部请求上限（akshare/百度默认无超时，会永久挂住）


def _with_timeout(fn, timeout: float = _REQUEST_TIMEOUT):
    """守护线程里执行 fn，超时抛 TimeoutError（线程不可杀，只放弃等待）。"""
    import threading

    box = {}

    def run():
        try:
            box["v"] = fn()
        except BaseException as e:  # noqa: BLE001 - 原样抛给调用方
            box["e"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f"请求超时 {timeout}s")
    if "e" in box:
        raise box["e"]
    return box.get("v")


def _try_fetch(fn, label: str, code: str, attempts: int = 3):
    """3 次重试（15/30/45s 退避）+ 单次超时；仍失败返回 None。"""
    for attempt in range(attempts):
        try:
            return _with_timeout(fn)
        except Exception as e:
            cooldown = 15 * (attempt + 1)
            print(f"  [warn] {code} {label}失败（第 {attempt + 1} 次: {str(e)[:90]}），退避 {cooldown}s")
            time.sleep(cooldown)
    return None


_DB_OVERRIDE: "Path | None" = None


def _connect() -> sqlite3.Connection:
    path = _DB_OVERRIDE or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def create_schema(conn: sqlite3.Connection) -> None:
    for ddl in SCHEMA.values():
        conn.execute(ddl)
    _migrate(conn)
    conn.commit()


# 历史库演进：旧表缺新列时 ALTER ADD COLUMN（CREATE TABLE IF NOT EXISTS 不加列）
_MIGRATIONS = {
    "dividend_history": [
        ("bonus_ratio", "REAL"),
        ("trans_ratio", "REAL"),
    ],
    "finance_history": [
        ("notice_date", "TEXT"),
    ],
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, cols in _MIGRATIONS.items():
        existing = {
            r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for name, typ in cols:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
                print(f"迁移：{table} 新增列 {name}")


def _mark_done(conn: sqlite3.Connection, table: str, code: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO build_progress (table_name, code) VALUES (?, ?)",
        (table, code),
    )
    conn.commit()


def _is_done(conn: sqlite3.Connection, table: str, code: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM build_progress WHERE table_name=? AND code=?", (table, code)
    ).fetchone()
    return row is not None


def _all_codes(conn: sqlite3.Connection) -> list:
    return [r[0] for r in conn.execute("SELECT code FROM stock_list ORDER BY code")]


def _count(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _board(code: str) -> str:
    """6 开头沪市；8/4/92 开头北交所（4 旧代码、8/92 新代码，#42）；其余深市。"""
    if code.startswith("6"):
        return "SH"
    if code.startswith(("8", "4", "92")):
        return "BJ"
    return "SZ"


def _d10(s: str) -> str:
    """'2025-12-31 00:00:00' → '2025-12-31'；空值/None → None。"""
    if not s:
        return None
    return str(s)[:10]


# ---------------------------------------------------------------------------
# 行映射纯函数（供测试离线验证）
# ---------------------------------------------------------------------------

def financial_rows_to_db(code: str, rows) -> list:
    """东财财务行 → finance_history 元组；仅保留 12-31 完整财年（month==12 规则）。

    ROE 取 ROEJQ（加权净资产收益率）：实测 ROE_WEIGHTED 在该接口全为 None（死字段，
    0/100 非空），ROEJQ 有值且与年报核对一致（招行 2024 加权 ROE 14.49%）。
    rows 为空 → 返回 []（取数失败或真无数据，均记缺失，不虚构）。
    """
    out = []
    for r in (rows or []):
        report = _d10(r.get("REPORT_DATE"))
        if not report or not report.endswith("-12-31"):
            continue  # 3/6/9 月为中期分配，不构成完整财年
        out.append((
            code, report,
            r.get("ROEJQ") if r.get("ROEJQ") is not None else r.get("ROE_WEIGHTED"),
            r.get("PARENTNETPROFIT"),
            r.get("NETCASH_OPERATE_PK"), r.get("BPS"),
            r.get("NEWCAPITALADER"), r.get("LOAN_PROVISION_RATIO"),
            _d10(r.get("NOTICE_DATE")),
            # L4 字段（T2 #125，东财字段名实测：_PK 后缀 / DJD_DPNP_YOY / LIABILITY）
            r.get("TOTAL_ASSETS_PK"),
            r.get("LIABILITY"),
            r.get("DJD_DPNP_YOY"),
            r.get("NETCASH_INVEST_PK"),
            None,  # capex 占位，由 merge_capex 从 GCASHFLOW 接口合并（银行股无此字段）
        ))
    return out


def dividend_rows_to_db(code: str, rows: list) -> list:
    """东财分红行 → dividend_history 元组（含公告日，无未来函数约束）。

    送转字段：BONUS_RATIO=每10股送股数、BONUS_IT_RATIO=每10股转增股数
    （T1 #108，除权因子建模用；实测 600519 2014 年报 BONUS_RATIO=1 = 10送1）。
    """
    out = []
    for r in (rows or []):
        report = _d10(r.get("REPORT_DATE"))
        if not report:
            continue
        out.append((
            code,
            _d10(r.get("NOTICE_DATE")),
            report,
            _d10(r.get("EX_DIVIDEND_DATE")),
            r.get("PRETAX_BONUS_RMB"),
            r.get("BONUS_RATIO"),
            r.get("BONUS_IT_RATIO"),
        ))
    return out


def parse_kline(code: str, resp_json: dict) -> list:
    """腾讯 fqkline 响应 → daily_price 元组。不复权（param 空复权参数 → day 键）。

    行格式: [date, open, close, high, low, ...]，close 取 index 2。
    """
    prefix = _tencent_prefix(code)
    rows = ((resp_json.get("data") or {}).get(f"{prefix}{code}") or {}).get("day") or []
    out = []
    for row in rows:
        try:
            out.append((code, str(row[0]), float(row[2])))
        except (IndexError, TypeError, ValueError):
            continue  # 坏行跳过，不虚构
    return out


_EM_KLINE_URL = (
    "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    "?fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53&klt=101&fqt=0"
    "&beg=20130101&end=20500101&secid={secid}"
)


def _em_secid(code: str) -> str:
    return ("1." if code.startswith(("5", "6", "9")) else "0.") + code


def parse_em_kline(code: str, payload: dict) -> list:
    """东财 push2his klines（f51 日期 / f53 收盘）→ [(code, date, close)]。"""
    klines = (payload.get("data") or {}).get("klines") or []
    out = []
    for line in klines:
        parts = line.split(",")
        if len(parts) < 3:
            continue
        try:
            out.append((code, parts[0], float(parts[2])))
        except (TypeError, ValueError):
            continue
    return out


def fetch_daily_kline(code: str) -> list:
    """单只全历史不复权日K：腾讯（两段）→ 东财（整段）兜底。

    两个源都会按 IP 限流（2026-12 实测：腾讯 web. 域持续 ~2.5 req/s 后返回 501 WAF 页，
    东财连发即断连）。因此失败时抛出，由调用方退避重试、且**不标记完成**。
    """
    try:
        rows = []
        for start, end in _KLINE_SEGMENTS:
            if end is None:
                end = date.today().isoformat()
            url = f"{_KLINE_URL}?param={_tencent_prefix(code)}{code},day,{start},{end},2000,"
            payload = _get(url).json()
            if payload.get("code") != 0:
                raise ValueError(f"腾讯返回 code={payload.get('code')} {payload.get('msg')}")
            rows += parse_kline(code, payload)
            _pace()
        if rows:
            return rows
    except Exception as tencent_err:
        # 腾讯被 WAF/限流 → 东财兜底；两者都失败才抛出（调用方退避重试）
        try:
            payload = _get(_EM_KLINE_URL.format(secid=_em_secid(code))).json()
            return parse_em_kline(code, payload)
        except Exception:
            raise tencent_err
    # 腾讯成功但空 → 用东财确认（退市早期/新股可能真无数据）
    payload = _get(_EM_KLINE_URL.format(secid=_em_secid(code))).json()
    return parse_em_kline(code, payload)


def _tencent_prefix(code: str) -> str:
    if code.startswith("6"):
        return "sh"
    if code.startswith(("8", "4", "92")):
        return "bj"
    return "sz"


# ---------------------------------------------------------------------------
# 各表构建函数
# ---------------------------------------------------------------------------

def build_stock_list(conn: sqlite3.Connection) -> None:
    """全 A 股票列表（含退市）：现存 + 沪退市 + 深退市（消除幸存者偏差）。"""
    import akshare as ak
    if _count(conn, "stock_list") > 0:
        print("stock_list 已构建，跳过")
        return
    merged = {}
    for _, r in ak.stock_info_a_code_name().iterrows():
        merged[str(r["code"])] = {
            "name": r["name"], "list_date": None, "delist_date": None,
            "board": _board(str(r["code"])),
        }
    n_delist = 0
    for _, r in ak.stock_info_sh_delist().iterrows():
        code = str(r["公司代码"])
        merged[code] = {
            "name": r["公司简称"], "list_date": _d10(r["上市日期"]),
            "delist_date": _d10(r["暂停上市日期"]),  # 沪无正式退市日期字段，暂停上市日≈最后交易日
            "board": "SH",
        }
        n_delist += 1
    for _, r in ak.stock_info_sz_delist().iterrows():
        code = str(r["证券代码"])
        merged[code] = {
            "name": r["证券简称"], "list_date": _d10(r["上市日期"]),
            "delist_date": _d10(r["终止上市日期"]), "board": "SZ",
        }
        n_delist += 1
    conn.executemany(
        "INSERT OR REPLACE INTO stock_list (code, name, list_date, delist_date, board)"
        " VALUES (:code, :name, :list_date, :delist_date, :board)",
        [{"code": c, **v} for c, v in merged.items()],
    )
    conn.commit()
    print(f"stock_list: {len(merged)} 只（现存 {len(merged) - n_delist} + 退市 {n_delist}）")


def build_daily_price(conn: sqlite3.Connection, codes: list) -> None:
    """日频不复权收盘价：腾讯 fqkline 分段拉取（2013-2018 / 2019-今），东财兜底。"""
    n = 0
    consec = 0
    for i, code in enumerate(codes):
        if _is_done(conn, "daily_price", code):
            continue
        rows = _try_fetch(lambda: fetch_daily_kline(code), "日K", code)
        if rows is None:
            consec += 1
            if consec >= _FAIL_ABORT:
                raise RuntimeError(f"daily_price: 连续 {consec} 只失败，判定数据源不可用，中止（最后一只 {code}）")
            _pace()
            continue
        consec = 0
        if rows:
            conn.executemany(
                "INSERT OR REPLACE INTO daily_price (code, date, close) VALUES (?, ?, ?)",
                rows,
            )
            conn.commit()
            n += len(rows)
        _mark_done(conn, "daily_price", code)
        if (i + 1) % 50 == 0:
            print(f"  daily_price 进度 {i + 1}/{len(codes)}")
    print(f"daily_price: {n} 行写入")


def build_daily_pe(conn: sqlite3.Connection, codes: list) -> None:
    """日频 PE_TTM 历史：akshare 百度估值（列名 date/value，全历史）。"""
    import akshare as ak
    if hasattr(ak, "set_verbose"):
        ak.set_verbose(False)
    n = 0
    consec = 0
    for i, code in enumerate(codes):
        if _is_done(conn, "daily_pe", code):
            continue
        rows = _try_fetch(
            lambda: [(code, str(r["date"]), float(r["value"]))
                     for _, r in ak.stock_zh_valuation_baidu(
                         symbol=code, indicator="市盈率(TTM)", period="全部").iterrows()],
            "百度估值", code)
        if rows is None:
            consec += 1
            if consec >= _FAIL_ABORT:
                raise RuntimeError(f"daily_pe: 连续 {consec} 只失败，判定数据源不可用，中止（最后一只 {code}）")
            _pace()
            continue
        consec = 0
        if rows:
            conn.executemany(
                "INSERT OR REPLACE INTO daily_pe (code, date, pe_ttm) VALUES (?, ?, ?)",
                rows,
            )
            conn.commit()
            n += len(rows)
        _mark_done(conn, "daily_pe", code)
        _pace()
        if (i + 1) % 50 == 0:
            print(f"  daily_pe 进度 {i + 1}/{len(codes)}")
    print(f"daily_pe: {n} 行写入")


def build_dividend(conn: sqlite3.Connection, codes: list) -> None:
    """历史分红：东财 RPT_SHAREBONUS_DET（复用 fetch_dividend_rows）。

    None=取数失败（不标记完成，下次续传重试）；[]=真无分红（标记完成）。
    """
    n = 0
    consec = 0
    for i, code in enumerate(codes):
        if _is_done(conn, "dividend_history", code):
            continue
        rows = _try_fetch(lambda: fetch_dividend_rows(code), "分红", code)
        if rows is None:
            consec += 1
            if consec >= _FAIL_ABORT:
                raise RuntimeError(f"dividend_history: 连续 {consec} 只失败，判定数据源不可用，中止（最后一只 {code}）")
            _pace()
            continue
        consec = 0
        db_rows = dividend_rows_to_db(code, rows)
        if db_rows:
            conn.executemany(
                "INSERT OR REPLACE INTO dividend_history (code, announce_date, report_date,"
                " ex_dividend_date, cash_div_10shares, bonus_ratio, trans_ratio)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                db_rows,
            )
            conn.commit()
            n += len(db_rows)
        _mark_done(conn, "dividend_history", code)
        _pace()
        if (i + 1) % 50 == 0:
            print(f"  dividend_history 进度 {i + 1}/{len(codes)}")
    print(f"dividend_history: {n} 行写入")


def build_finance(conn: sqlite3.Connection, codes: list) -> None:
    """历史财务：东财 MAINFINADATA（仅保留 12-31 完整财年）+ GCASHFLOW 资本开支合并。

    capex（CONSTRUCT_LONG_ASSET）来自现金流量表接口，按报告期合并进财务行；
    银行股 GCASHFLOW 无数据（无传统资本开支概念），capex 保持 None，
    FCF 走 investing_cf 降级路径（与现网 sustainability.py merge_capex 一致）。
    """
    from src.eastmoney_fetcher import fetch_cashflow_rows
    n = 0
    failed = 0
    consec = 0
    for i, code in enumerate(codes):
        if _is_done(conn, "finance_history", code):
            continue
        rows = _try_fetch(lambda: fetch_financial_rows(code), "财务", code)
        cashflow_rows = _try_fetch(lambda: fetch_cashflow_rows(code), "现金流", code) or []
        if rows is None:
            # 取数失败：不写、**不标记完成**（否则永久跳过该代码）
            failed += 1
            consec += 1
            if consec >= _FAIL_ABORT:
                raise RuntimeError(f"finance_history: 连续 {consec} 只失败，判定数据源不可用，中止（最后一只 {code}）")
            _pace()
            continue
        consec = 0
        db_rows = financial_rows_to_db(code, rows)
        if db_rows:
            # capex 按报告期合并（与 sustainability.py merge_capex 同口径）
            capex_by_report = {}
            for cr in cashflow_rows:
                rpt = _d10(cr.get("REPORT_DATE"))
                if rpt and rpt.endswith("-12-31"):
                    v = cr.get("CONSTRUCT_LONG_ASSET")
                    if v is not None:
                        capex_by_report[rpt] = capex_by_report.get(rpt, 0.0) + float(v)
            db_rows = [tuple(
                (r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8],
                 r[9], r[10], r[11], r[12], capex_by_report.get(r[1]))
            ) for r in db_rows]
            conn.executemany(
                "INSERT OR REPLACE INTO finance_history (code, report_date, roe,"
                " net_profit, net_cash_operate, bps, newcapitalader,"
                " loan_provision_ratio, notice_date, total_assets, total_liabilities,"
                " net_profit_yoy, investing_cf, capex) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                db_rows,
            )
            conn.commit()
            n += len(db_rows)
        _mark_done(conn, "finance_history", code)
        _pace()
        if (i + 1) % 50 == 0:
            print(f"  finance_history 进度 {i + 1}/{len(codes)}")
    print(f"finance_history: {n} 行写入" + (f"，失败 {failed} 只（可重跑补）" if failed else ""))


def build_index_daily(conn: sqlite3.Connection, codes: list = None) -> None:
    """基准指数：中证全收益 H00922/H00300（akshare 中证官方接口）。

    注：中证官网 closeweight xls 路径已失效（返回 SPA HTML），
    stock_zh_index_hist_csindex 走同一中证官方数据源（T2 实测 H00922 3304 行）。
    """
    import akshare as ak
    if hasattr(ak, "set_verbose"):
        ak.set_verbose(False)
    today = date.today().strftime("%Y%m%d")
    for code in INDEX_CODES:
        if _is_done(conn, "index_daily", code):
            continue
        try:
            df = ak.stock_zh_index_hist_csindex(symbol=code, start_date="20130101", end_date=today)
            rows = [(code, str(r["日期"]), float(r["收盘"])) for _, r in df.iterrows()]
        except Exception as e:
            print(f"  [warn] 指数 {code} 拉取失败: {e}")
            rows = []
        if rows:
            conn.executemany(
                "INSERT OR REPLACE INTO index_daily (code, date, close) VALUES (?, ?, ?)",
                rows,
            )
            conn.commit()
        _mark_done(conn, "index_daily", code)
        _pace()
    print(f"index_daily: 已写入 {INDEX_CODES}")


_BATCH_QUOTES_URL = "https://qt.gtimg.cn/q="


def build_total_shares(conn: sqlite3.Connection, codes: list) -> None:
    """总股本（腾讯 Index 73，含 A+H）—— 当前快照（无历史，单值）。

    批量接口 50 只/批，单批 ~0.5s，5903 只约 60s（含限速）。失败批次中的 code
    不标记完成，下次重试（断点续传不跳过失败项）。
    """
    pending = [c for c in codes if not _is_done(conn, "total_shares", c)]
    print(f"total_shares: 待拉 {len(pending)}/{len(codes)}")
    BATCH = 50
    n_ok = 0
    for i in range(0, len(pending), BATCH):
        batch = pending[i:i + BATCH]
        try:
            qs = ",".join(f"{_tencent_prefix(c)}{c}" for c in batch)
            text = _get(f"{_BATCH_QUOTES_URL}{qs}").text
        except Exception as e:
            print(f"  [warn] 批 {i//BATCH+1} 失败: {e}")
            continue
        rows = []
        for c in batch:
            prefix = _tencent_prefix(c)
            # 实际响应：v_sh600036="...~"（每个 code 由 v_<prefix><code>="..." 标识）
            m = re.search(rf'v_{prefix}{c}="([^"]+)"', text)
            if not m or len(m.group(1).split("~")) <= _FIELD_TOTAL_SHARES:
                continue
            fields = m.group(1).split("~")
            try:
                ts = float(fields[_FIELD_TOTAL_SHARES])
            except (ValueError, TypeError):
                continue
            if ts > 0:
                rows.append((c, ts))
                _mark_done(conn, "total_shares", c)
        if rows:
            conn.executemany(
                "INSERT OR REPLACE INTO total_shares (code, total_shares) VALUES (?, ?)",
                rows,
            )
            conn.commit()
            n_ok += len(rows)
        if (i // BATCH + 1) % 10 == 0:
            print(f"  total_shares 批 {i//BATCH+1}/{(len(pending)+BATCH-1)//BATCH}, ok={n_ok}")
        _pace()
    print(f"total_shares: {n_ok} 只写入")


def build_industry(conn: sqlite3.Connection, codes: list) -> None:
    """行业（东财 EM2016 优先 / INDUSTRYCSRC1 降级）—— 当前快照（单值）。

    单只串行 + _pace 限速（东节数据源限流）；5903 只约 25 分钟。
    失败 code 不标记完成。
    """
    from src.eastmoney_fetcher import fetch_industry
    n_ok = 0
    consec = 0
    pending = [c for c in codes if not _is_done(conn, "industry", c)]
    print(f"industry: 待拉 {len(pending)}/{len(codes)}")
    for i, code in enumerate(pending):
        ind = _try_fetch(lambda: fetch_industry(code), "industry", code)
        if ind is None:
            consec += 1
            if consec >= _FAIL_ABORT:
                raise RuntimeError(f"industry: 连续 {consec} 只失败，判定数据源不可用，中止（最后一只 {code}）")
            _pace()
            continue
        consec = 0
        if ind:
            conn.execute(
                "INSERT OR REPLACE INTO industry (code, industry) VALUES (?, ?)",
                (code, ind),
            )
            conn.commit()
            _mark_done(conn, "industry", code)
            n_ok += 1
        if (i + 1) % 100 == 0:
            print(f"  industry 进度 {i+1}/{len(pending)}, ok={n_ok}")
        _pace()
    print(f"industry: {n_ok} 只写入")


BUILDERS.update({
    "daily_price": build_daily_price,
    "daily_pe": build_daily_pe,
    "dividend_history": build_dividend,
    "finance_history": build_finance,
    "index_daily": build_index_daily,
    "total_shares": build_total_shares,
    "industry": build_industry,
})


# ---------------------------------------------------------------------------
# 抽样验证断言（--sample 模式）
# ---------------------------------------------------------------------------

def _sample_assertions(conn: sqlite3.Connection) -> None:
    """抽样 5 只构建后的数据合理性断言（数据铁律：真实数据可验证）。"""
    print("\n=== 抽样断言 ===")

    # 600036 分红：≥ 20 条且最早除权日合理（2000-2010 区间）
    rows = conn.execute(
        "SELECT ex_dividend_date FROM dividend_history WHERE code='600036'"
        " AND ex_dividend_date IS NOT NULL ORDER BY report_date"
    ).fetchall()
    n_div = len(rows)
    assert n_div >= 20, f"600036 分红记录 {n_div} < 20"
    first_ex = rows[0][0]
    assert first_ex and "2000" <= first_ex[:4] <= "2010", f"最早除权日 {first_ex} 不合理"
    print(f"[ASSERT] 600036 分红 >= 20: {n_div} 条 | 最早除权日 {first_ex} ✓")

    # 600036 百度估值 ≥ 600 行
    n_pe = conn.execute("SELECT COUNT(*) FROM daily_pe WHERE code='600036'").fetchone()[0]
    assert n_pe >= 600, f"600036 百度估值 {n_pe} < 600"
    print(f"[ASSERT] 600036 百度估值 >= 600: {n_pe} 行 ✓")

    # 日K分段后最早日期 ≤ 2013-01-10
    first = conn.execute(
        "SELECT MIN(date) FROM daily_price WHERE code='600036'"
    ).fetchone()[0]
    assert first and first <= "2013-01-10", f"最早日K {first} > 2013-01-10"
    print(f"[ASSERT] 600036 日K最早 {first} <= 2013-01-10 ✓")

    # 财务仅 12-31 完整财年
    bad = conn.execute(
        "SELECT COUNT(*) FROM finance_history WHERE substr(report_date, 6) != '12-31'"
    ).fetchone()[0]
    assert bad == 0, f"finance_history 存在 {bad} 条非 12-31 记录"
    print(f"[ASSERT] finance_history 全部 12-31 完整财年（违规 {bad} 条）✓")

    print("=== 抽样断言全部通过 ===\n")


# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="构建历史回测数据库 data/backtest.db")
    parser.add_argument("--sample", action="store_true",
                        help=f"抽样模式：只构建 {SAMPLE_CODES}（快速验证）+ 全量 stock_list/index_daily")
    parser.add_argument("--table", choices=list(SCHEMA),
                        help="只构建指定表（可断点续传）")
    parser.add_argument("--codes", help="自定义构建代码（逗号分隔，替代抽样/全量）")
    parser.add_argument("--codes-file", help="代码清单文件（每行一个），用于分片并行构建")
    parser.add_argument("--db", help="输出 DB 路径（默认 data/backtest.db；分片构建用）")
    args = parser.parse_args()

    global _DB_OVERRIDE
    if args.db:
        _DB_OVERRIDE = Path(args.db).resolve()

    conn = _connect()
    create_schema(conn)

    tables = [args.table] if args.table else list(SCHEMA)

    # stock_list 是其余各表的代码来源，独立构建（3 个批量接口，成本极低）
    if _count(conn, "stock_list") == 0:
        build_stock_list(conn)

    if args.codes_file:
        codes = [line.strip() for line in Path(args.codes_file).read_text().splitlines()
                 if line.strip()]
    elif args.codes:
        codes = args.codes.split(",")
    elif args.sample:
        codes = SAMPLE_CODES
    else:
        codes = _all_codes(conn)

    # B 股（900xxx 沪/200xxx 深）腾讯与东财日K均不提供，保留在 stock_list 但不取数
    b_shares = [c for c in codes if c.startswith(("900", "200"))]
    if b_shares:
        print(f"跳过 B 股 {len(b_shares)} 只：{','.join(b_shares[:5])}…")
        codes = [c for c in codes if not c.startswith(("900", "200"))]

    for t in tables:
        if t in ("stock_list", "build_progress"):
            continue
        print(f"== 构建 {t}（{len(codes)} 只）==")
        BUILDERS[t](conn, codes)

    print("\n=== 各表行数 ===")
    for t in ("stock_list", "daily_price", "daily_pe", "dividend_history",
              "finance_history", "index_daily"):
        print(f"  {t}: {_count(conn, t)}")

    if args.sample:
        _sample_assertions(conn)
    conn.close()


if __name__ == "__main__":
    main()
