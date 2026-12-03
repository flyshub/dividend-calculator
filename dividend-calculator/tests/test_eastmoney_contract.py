"""东财 datacenter 取数契约：失败 None / 真无数据 []（2026-12 事故回归）。

事故：`/api/data/v1/get` 对 MAINFINADATA 稳定返回 `success=false, code=9701`
（「服务器繁忙」），旧实现把它折叠成 `[]`，于是
  - `pr._get_financial` 报「财务数据为空」而非接口故障，
  - 回测构建把该代码标记为已完成，永久跳过，
  - 财务快照静默冻结且没有任何告警。
同时验证财务接口走 `/securities/` 前缀（实测唯一可用路径）。
"""
from unittest.mock import patch

import pytest

import src.eastmoney_fetcher as em

pytestmark = pytest.mark.unit

DATA_URL = "https://example.invalid/api"


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _get(payload):
    return patch.object(em.requests, "get", return_value=_Resp(payload))


def test_success_with_data_returns_rows():
    with _get({"success": True, "result": {"data": [{"A": 1}]}}):
        assert em._fetch_eastmoney_rows(DATA_URL, "600036", "财务") == [{"A": 1}]


def test_success_without_data_is_empty_list():
    """确无数据（success=true 且 data 空）→ []，调用方可判「真无」而不是故障。"""
    for payload in ({"success": True, "result": None},
                    {"success": True, "result": {"data": []}},
                    {"success": True, "result": {"data": None}}):
        with _get(payload):
            assert em._fetch_eastmoney_rows(DATA_URL, "600036", "财务") == []


def test_server_busy_is_failure_not_empty():
    """code=9701「服务器繁忙」必须返回 None（失败），不能当成无数据。"""
    payload = {"success": False, "code": 9701, "message": "服务器繁忙", "result": None}
    with _get(payload):
        assert em._fetch_eastmoney_rows(DATA_URL, "600036", "财务") is None


def test_network_error_is_failure():
    with patch.object(em.requests, "get", side_effect=ConnectionError("boom")):
        assert em._fetch_eastmoney_rows(DATA_URL, "600036", "财务") is None


def test_finance_url_uses_securities_prefix():
    """MAINFINADATA 只在 /securities/ 前缀可用（2026-12 实测）。"""
    assert "/securities/api/data/v1/get" in em._FINANCE_URL


def test_financial_rows_propagates_none():
    payload = {"success": False, "code": 9701, "message": "服务器繁忙"}
    with _get(payload):
        assert em.fetch_financial_rows("600036") is None


def test_cashflow_rows_propagates_none():
    payload = {"success": False, "code": 9701, "message": "服务器繁忙"}
    with _get(payload):
        assert em.fetch_cashflow_rows("600036") is None


def test_goodwill_survives_failure():
    """资产负债表取数失败时返回 None，不抛异常（None 不得直接迭代）。"""
    with patch.object(em, "_fetch_eastmoney_rows", return_value=None):
        assert em.fetch_goodwill("600036") is None


# ── 9201 的可选表语义（2026-12 构建实测：银行/券商没有 GCASHFLOW/GBALANCE）──

def test_cashflow_9201_is_empty_not_failure():
    """现金流量表对金融股本来就没有 → 9201 是「真无数据」，不能当故障重试 3 次。"""
    payload = {"success": False, "code": 9201, "message": "返回数据为空", "result": None}
    with _get(payload):
        assert em.fetch_cashflow_rows("600036") == []


def test_financial_9201_stays_failure():
    """财务主表保持严格：9201 也可能是服务端抖动，记成「没财报」= 静默冻结。"""
    payload = {"success": False, "code": 9201, "message": "返回数据为空", "result": None}
    with _get(payload):
        assert em.fetch_financial_rows("600519") is None


def test_balance_9201_is_empty():
    payload = {"success": False, "code": 9201, "message": "返回数据为空", "result": None}
    with _get(payload):
        assert em.fetch_goodwill("600036") is None  # 空表 → 无商誉数据（None 非异常）
