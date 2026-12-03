/* app.test.js — 取数失败与真无数据的区分（2026-12 东财 9701 事故）
 *
 * analyzeStock 把 fetchFinancials/fetchCashflow 的 null（接口故障）与 []（真无数据）
 * 分开处理：前者写进 result.fetch_errors 供页面警示，后者静默。这里用假 DS 模块
 * 注入 require.cache，只验证这条接线，不触网。 */
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const path = require('path');

const DS_PATH = path.join(__dirname, 'datasources.js');
const APP_PATH = path.join(__dirname, 'app.js');

function loadApp(dsStub) {
  const realDS = require(DS_PATH);
  require.cache[DS_PATH] = { id: DS_PATH, filename: DS_PATH, loaded: true, exports: dsStub };
  delete require.cache[APP_PATH];
  const app = require(APP_PATH);
  require.cache[DS_PATH] = require.cache[DS_PATH] || { exports: realDS };
  return app;
}

function baseStub(overrides) {
  return Object.assign({
    fetchTencentQuote: () => Promise.resolve({
      stock_code: '600519', name: '贵州茅台', price: 1500,
      total_shares: 1.256e9, pe_ttm: 22, pb: 6.8,
    }),
    fetchDividendRecords: () => Promise.resolve([{
      REPORT_DATE: '2025-12-31', PRETAX_BONUS_RMB: 500, ASSIGN_PROGRESS: '实施',
      EX_DIVIDEND_DATE: '2026-06-20', TOTAL_SHARES: 1.256e9, BONUS_IT_RATIO: 0,
      BONUS_RATIO: 0,
    }]),
    fetchFinancials: () => Promise.resolve(null),
    fetchCashflow: () => Promise.resolve([]),
    fetchIndustry: () => Promise.resolve('食品饮料'),
    fetchPriceChange1y: () => Promise.resolve(null),
    fetchTop10Holding: () => Promise.resolve(null),
  }, overrides || {});
}

test('财务取数失败 → fetch_errors 有提示，且结果仍返回', async () => {
  const app = loadApp(baseStub());
  const r = await app.analyzeStock('600519');
  assert.equal(r.fetch_errors.length, 1);
  assert.match(r.fetch_errors[0], /财务数据取数失败/);
  assert.ok(r.dividend.dividend_yield_before_tax > 0, '失败不应阻断主结果');
});

test('现金流失败单独提示', async () => {
  const app = loadApp(baseStub({ fetchFinancials: () => Promise.resolve([]) ,
                                 fetchCashflow: () => Promise.resolve(null) }));
  const r = await app.analyzeStock('600519');
  assert.equal(r.fetch_errors.length, 1);
  assert.match(r.fetch_errors[0], /现金流数据取数失败/);
});

test('两者都正常（含真无现金流的 9201 空数组）→ fetch_errors 为空', async () => {
  const app = loadApp(baseStub({ fetchFinancials: () => Promise.resolve([]) }));
  const r = await app.analyzeStock('600519');
  assert.deepEqual(r.fetch_errors, []);
});
