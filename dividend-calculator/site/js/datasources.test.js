/* datasources.test.js — 一致预期响应三分类（对齐 tests/test_eastmoney_forecast.py）
 * 东财对「无机构覆盖」与「服务端错误」都回 HTTP 200 + success=false，
 * 只能靠 code 区分（9201 = 返回数据为空）。误判会让页面把故障显示成"无预测"。 */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const path = require('path');

const DS = require(path.join(__dirname, 'datasources.js'));
const classify = DS.forecastRowsFromPayload;

const ROW = { YEAR1: 2025, YEAR_MARK1: 'A', EPS1: 40.0, RATING_ORG_NUM: 20 };

test('forecastRowsFromPayload success + data → 行数组', () => {
  assert.deepEqual(classify({ success: true, code: 0, result: { data: [ROW] } }), [ROW]);
});

test('forecastRowsFromPayload success 但无 data → 无覆盖', () => {
  assert.deepEqual(classify({ success: true, code: 0, result: null }), []);
});

test('forecastRowsFromPayload code 9201 → 无覆盖（300441 实测形状）', () => {
  assert.deepEqual(classify({ success: false, code: 9201, message: '返回数据为空', result: null }), []);
});

test('forecastRowsFromPayload 其他 code → 取数失败', () => {
  assert.equal(classify({ success: false, code: 9501, message: '参数预处理错误', result: null }), null);
});

test('forecastRowsFromPayload 空 payload → 取数失败', () => {
  assert.equal(classify(null), null);
  assert.equal(classify(undefined), null);
});

test('forecastRowsFromPayload 缺 success 但带数据 → 按有数据处理', () => {
  assert.deepEqual(classify({ result: { data: [ROW] } }), [ROW]);
});


/* 复用 calculator.test.js 的 fetch mock 形态（datasources.js 内部用全局 fetch） */
function mockFetch(jsonResult) {
  const orig = global.fetch;
  global.fetch = function () {
    return Promise.resolve({ ok: true, json: () => Promise.resolve(jsonResult) });
  };
  return orig;
}

/* ── 通用 datacenter 三分类（2026-12 东财 9701 事故）──
 * 财务/现金流改为走 datacenterRowsFromPayload：失败必须 null，否则页面空白会被
 * 读成"这家公司没有财报"。 */
const classifyRows = DS.datacenterRowsFromPayload;

test('datacenterRowsFromPayload 与 forecastRowsFromPayload 同语义', () => {
  const cases = [
    { success: true, code: 0, result: { data: [ROW] } },
    { success: true, code: 0, result: null },
    { success: false, code: 9201, message: '返回数据为空', result: null },
    { success: false, code: 9701, message: '服务器繁忙', result: null },
    null,
  ];
  for (const c of cases) {
    assert.deepEqual(classifyRows(c), classify(c));
  }
});

test('datacenterRowsFromPayload 9701 服务器繁忙 → null（不是空数组）', () => {
  assert.equal(classifyRows({ success: false, code: 9701, message: '服务器繁忙', result: null }), null);
});

test('fetchFinancials：9701 响应 → null（页面据此提示取数失败）', async () => {
  const orig = mockFetch({ success: false, code: 9701, message: '服务器繁忙', result: null });
  try {
    assert.equal(await DS.fetchFinancials('600519'), null);
  } finally {
    global.fetch = orig;
  }
});

test('fetchFinancials：9201 响应 → []（真无数据，不提示故障）', async () => {
  const orig = mockFetch({ success: false, code: 9201, message: '返回数据为空', result: null });
  try {
    assert.deepEqual(await DS.fetchFinancials('600519'), []);
  } finally {
    global.fetch = orig;
  }
});

test('fetchCashflow：9701 响应 → null', async () => {
  const orig = mockFetch({ success: false, code: 9701, message: '服务器繁忙', result: null });
  try {
    assert.equal(await DS.fetchCashflow('600519'), null);
  } finally {
    global.fetch = orig;
  }
});
