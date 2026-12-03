/* 数据源层 — 浏览器与 Node(verify) 共用。
 * 全部接口已验证支持 CORS（腾讯 qt/ifzq、东财 datacenter/emweb）。
 * 腾讯行情为 GBK 编码，需 arrayBuffer + TextDecoder('gbk') 解码。 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.DataSources = factory();
  }
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var IS_NODE = typeof process !== 'undefined' && process.versions && process.versions.node;
  var G = typeof self !== 'undefined' ? self
    : (typeof window !== 'undefined' ? window
      : (typeof globalThis !== 'undefined' ? globalThis : {}));

  function gbkDecode(arrayBuffer) {
    return new TextDecoder('gbk').decode(arrayBuffer);
  }

  function jsonFetch(url) {
    return fetch(url).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status + ' ' + url);
      return r.json();
    });
  }

  /* 带超时的 JSON 请求：仅用于增强数据（前瞻预测），超时/失败由调用方降级 */
  function jsonFetchWithTimeout(url, ms) {
    if (typeof AbortController === 'undefined') return jsonFetch(url);
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, ms);
    return fetch(url, { signal: controller.signal }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status + ' ' + url);
      return r.json();
    }).then(function (d) {
      clearTimeout(timer);
      return d;
    }, function (err) {
      clearTimeout(timer);
      throw err;
    });
  }

  /* ── 腾讯行情（qt.gtimg.cn，GBK）──
   * 字段索引与 tencent_quote.py 对齐:
   *   1=名称 3=价格 39=PE-TTM 46=PB 72=A股股本 73=总股本（33 是当日最高价，勿混） */
  function fetchTencentQuote(stockCode) {
    var prefix = stockCode[0] === '6' ? 'sh' : 'sz';
    var url = 'https://qt.gtimg.cn/q=' + prefix + stockCode;
    return fetch(url).then(function (r) { return r.arrayBuffer(); }).then(function (buf) {
      var text = gbkDecode(buf);
      var m = /"([^"]*)"/.exec(text);
      if (!m) throw new Error('腾讯行情解析失败: ' + stockCode);
      var f = m[1].split('~');
      if (f.length < 4) throw new Error('腾讯行情字段不足: ' + stockCode);
      return {
        stock_code: stockCode,
        name: f[1] || null,
        price: safeFloat(f, 3),
        pe_ttm: safeFloat(f, 39),
        pb: safeFloat(f, 46),
        a_shares: safeFloat(f, 72),
        total_shares: safeFloat(f, 73),
      };
    });
  }

  /* ── 腾讯月度K线（web.ifzq.gtimg.cn）──
   * 双取：前复权（close，画股价走势）+ 不复权（close_nominal，走势图股息率总额法
   * 的分母口径——名义价与名义每股分红同口径；前复权价在高送转公司被回溯调整，
   * 与除权时点名义分红直接相除会口径错配）。不复权请求失败时 close_nominal=null
   * （股息率该段断线，价格线仍可画，宁缺毋假）。
   * 返回 [{date:'YYYY-MM-DD', close, close_nominal}] 升序 */
  /* ── 东财月度K线（push2his，腾讯 WAF 限频时的退路）──
   * 实测腾讯 fqkline 限频时返回 WAF HTML 页面而非 JSON（2026-11-16），该源整体失效；
   * 东财 klt=103 返回全历史（平安 235 个月），按 months 取最近 N 根，与腾讯窗口一致。
   * 双口径同腾讯：fqt=1 前复权 + fqt=0 不复权（CORS 已验证，Origin 直接回显）。 */
  function fetchMonthlyPricesEastmoney(stockCode, months) {
    months = months || 120;
    var secid = (stockCode[0] === '6' ? '1.' : '0.') + stockCode;
    function get(fqt) {
      var url = 'https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=' + secid +
        '&fields1=f1,f2,f3&fields2=f51,f53&klt=103&beg=0&end=20500101&fqt=' + fqt;
      return jsonFetch(url).then(function (d) {
        var map = {};
        var list = ((d || {}).data || {}).klines || [];
        list.forEach(function (line) {
          var p = String(line).split(',');
          var v = Number(p[1]);
          if (p.length >= 2 && isFinite(v) && v > 0) map[p[0]] = v;
        });
        return map;
      });
    }
    return Promise.all([
      get(1),
      get(0).catch(function () { return {}; }),
    ]).then(function (res) {
      var qfq = res[0], nominal = res[1];
      var dates = Object.keys(qfq).sort().slice(-months);
      return dates.map(function (date) {
        return { date: date, close: qfq[date], close_nominal: nominal[date] != null ? nominal[date] : null };
      });
    });
  }

  /* 月度价格：腾讯 → 东财（单一出口，调用方不感知数据源） */
  function fetchMonthlyPrices(stockCode, months) {
    return fetchMonthlyPricesTencent(stockCode, months).then(function (rows) {
      if (rows && rows.length) return rows;
      return fetchMonthlyPricesEastmoney(stockCode, months);
    }).catch(function () {
      return fetchMonthlyPricesEastmoney(stockCode, months);
    });
  }

  function fetchMonthlyPricesTencent(stockCode, months) {
    months = months || 120;
    var prefix = stockCode[0] === '6' ? 'sh' : 'sz';
    var key = prefix + stockCode;
    var qfqUrl = 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=' + key +
      ',month,,,' + months + ',qfq';
    var nominalUrl = 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=' + key +
      ',month,,,' + months + ',';
    return Promise.all([
      jsonFetch(qfqUrl),
      jsonFetch(nominalUrl).catch(function () { return null; }),
    ]).then(function (results) {
      var qfqNode = (results[0].data || {})[key] || {};
      var qfqRows = qfqNode.qfqmonth || qfqNode.month || [];
      var nominalNode = results[1] ? ((results[1].data || {})[key] || {}) : {};
      var nominalMap = {};
      (nominalNode.month || []).forEach(function (r) {
        nominalMap[String(r[0])] = Number(r[2]);
      });
      return qfqRows.map(function (r) {
        var date = String(r[0]);
        return { date: date, close: Number(r[2]), close_nominal: nominalMap[date] != null ? nominalMap[date] : null };
      });
    });
  }

  /* ── 东财分红明细（RPT_SHAREBONUS_DET，每10股派息口径）──
   * 出口应用已知错误行修正表 data/dividend_fixes.json（同源静态文件，与 Python
   * eastmoney_fetcher._apply_dividend_fixes 双端一致；修正须多源官方验证后录入，
   * 东财整体可靠、仅修已证实个案）。修正表加载失败 → 空表降级，不阻断取数。 */
  var dividendFixesCache = null;
  function fetchDividendFixes() {
    if (dividendFixesCache) return Promise.resolve(dividendFixesCache);
    return jsonFetch('data/dividend_fixes.json').then(function (d) {
      var map = {};
      (d.fixes || []).forEach(function (f) {
        map[f.code + '|' + String(f.report_date).slice(0, 10) + '|' + String(f.ex_dividend_date).slice(0, 10)] = f;
      });
      dividendFixesCache = map;
      return map;
    }).catch(function () {
      dividendFixesCache = {};
      return dividendFixesCache;
    });
  }

  function fetchDividendRecords(stockCode) {
    var url = 'https://datacenter-web.eastmoney.com/api/data/v1/get?sortColumns=REPORT_DATE&sortTypes=-1' +
      '&pageSize=100&pageNumber=1&reportName=RPT_SHAREBONUS_DET&columns=ALL' +
      '&filter=(SECURITY_CODE%3D%22' + stockCode + '%22)';
    return Promise.all([jsonFetch(url), fetchDividendFixes()]).then(function (res) {
      var result = res[0].result;
      var rows = (result && result.data) || [];
      var fixes = res[1];
      if (!Object.keys(fixes).length) return rows;
      rows.forEach(function (r) {
        var key = stockCode + '|' + String(r.REPORT_DATE || '').slice(0, 10) + '|' +
          String(r.EX_DIVIDEND_DATE || '').slice(0, 10);
        if (fixes[key]) {
          console.warn('分红修正 ' + stockCode + ' ' + String(r.REPORT_DATE).slice(0, 10) +
            '：东财 ' + r.PRETAX_BONUS_RMB + ' → ' + fixes[key].corrected_per_10 +
            '（' + (fixes[key].verified_by || '') + '）');
          r.PRETAX_BONUS_RMB = fixes[key].corrected_per_10;
        }
      });
      return rows;
    });
  }

  /* ── 东财券商一致预期（RPT_WEB_RESPREDICT，EPS1..4 + YEAR1..4 + YEAR_MARK1..4）
   * null = 取数失败，[] = 无机构覆盖（与分红接口同语义）。5s 超时——该接口只服务
   * 前瞻卡，不能拖住主结果。 */
  var FORECAST_TIMEOUT_MS = 5000;
  var FORECAST_NO_DATA_CODE = 9201;  // 东财「返回数据为空」＝真·无覆盖，不是故障

  /* 东财 datacenter 响应三分类（通用，对齐 src/eastmoney_fetcher._fetch_eastmoney_rows）：
   * 有 data → 行数组；success=true 但空 / code 9201「返回数据为空」→ []（真无数据）；
   * 其它 success=false（如 9701「服务器繁忙」）→ null（取数失败，页面必须提示，
   * 不得静默当成"这家公司没有财报"）。 */
  function datacenterRowsFromPayload(payload) {
    if (!payload) return null;
    var data = payload.result && payload.result.data;
    if (data && data.length) return data;
    if (payload.success === true) return [];
    if (payload.code === FORECAST_NO_DATA_CODE) return [];
    return null;
  }

  function forecastRowsFromPayload(payload) {
    return datacenterRowsFromPayload(payload);
  }

  function fetchEarningsForecast(stockCode) {
    var url = 'https://datacenter-web.eastmoney.com/api/data/v1/get' +
      '?reportName=RPT_WEB_RESPREDICT&columns=ALL' +
      '&filter=(SECURITY_CODE%3D%22' + stockCode + '%22)&pageNumber=1&pageSize=5';
    return jsonFetchWithTimeout(url, FORECAST_TIMEOUT_MS).then(forecastRowsFromPayload);
  }

  /* ── 东财回购明细（RPTA_WEB_GETHGLIST_NEW，#29）──
   * 语义同 forecastRowsFromPayload：null=取数失败、[]=真无回购（code 9201）。
   * 600036/601398 实测返回 9201「返回数据为空」，是真实结论，不是故障。 */
  var REPURCHASE_TIMEOUT_MS = 8000;

  function repurchaseRowsFromPayload(payload) {
    return forecastRowsFromPayload(payload);
  }

  function fetchRepurchaseRows(stockCode) {
    var url = 'https://datacenter-web.eastmoney.com/api/data/v1/get' +
      '?reportName=RPTA_WEB_GETHGLIST_NEW&columns=ALL&source=WEB' +
      '&filter=(DIM_SCODE%3D%22' + stockCode + '%22)&pageNumber=1&pageSize=50' +
      '&sortColumns=DIM_DATE&sortTypes=-1';
    return jsonFetchWithTimeout(url, REPURCHASE_TIMEOUT_MS).then(repurchaseRowsFromPayload);
  }

  function fetchFinancials(stockCode) {
    var market = stockCode[0] === '6' ? '.SH' : '.SZ';
    var secucode = stockCode + market;
    // 必须走 /securities/ 前缀：2026-12 起 /api/data/v1/get + pageSize=100 的
    // MAINFINADATA 稳定返回 success=false code=9701「服务器繁忙」（实测 600036/600519/000651），
    // 而 /securities/（东财 F10 个股页用的前缀）正常。与 src/eastmoney_fetcher._FINANCE_URL 同源。
    var url = 'https://datacenter.eastmoney.com/securities/api/data/v1/get?sortColumns=REPORT_DATE&sortTypes=-1' +
      '&pageSize=100&pageNumber=1&reportName=RPT_F10_FINANCE_MAINFINADATA&columns=ALL' +
      '&filter=(SECUCODE%3D%22' + secucode + '%22)';
    return jsonFetch(url).then(datacenterRowsFromPayload);
  }

  /* ── 东财现金流量表（RPT_F10_FINANCE_GCASHFLOW，含 CONSTRUCT_LONG_ASSET 资本开支）── */
  function fetchCashflow(stockCode) {
    var market = stockCode[0] === '6' ? '.SH' : '.SZ';
    var secucode = stockCode + market;
    var url = 'https://datacenter.eastmoney.com/api/data/v1/get?sortColumns=REPORT_DATE&sortTypes=-1' +
      '&pageSize=100&pageNumber=1&reportName=RPT_F10_FINANCE_GCASHFLOW&columns=ALL' +
      '&filter=(SECUCODE%3D%22' + secucode + '%22)';
    return jsonFetch(url).then(datacenterRowsFromPayload);
  }

  /* ── 东财资产负债表（RPT_F10_FINANCE_GBALANCE，商誉警示用；#26）
   * 返回 {goodwill, equity}（元），取不到返 null。银行等金融报表无此表 → null。 */
  function fetchGoodwill(stockCode) {
    var secucode = stockCode;
    if (stockCode.indexOf('.') === -1) {
      var head = stockCode.slice(0, 2);
      var suffix = stockCode[0] === '6' ? '.SH'
        : (head === '92' || head === '83' || head === '87' || stockCode[0] === '8' ||
           stockCode[0] === '4') ? '.BJ' : '.SZ';
      secucode = stockCode + suffix;
    }
    var url = 'https://datacenter-web.eastmoney.com/api/data/v1/get?sortColumns=REPORT_DATE&sortTypes=-1' +
      '&pageSize=2&pageNumber=1&reportName=RPT_F10_FINANCE_GBALANCE&columns=ALL' +
      '&filter=(SECUCODE%3D%22' + secucode + '%22)';
    return jsonFetch(url).then(function (d) {
      var rows = (d.result && d.result.data) || [];
      for (var i = 0; i < rows.length; i++) {
        var gw = rows[i].GOODWILL, eq = rows[i].TOTAL_EQUITY;
        if (gw != null && eq != null) return { goodwill: Number(gw), equity: Number(eq) };
      }
      return null;
    });
  }

  /* ── 东财行业（datacenter RPT_F10_BASIC_ORGINFO，CORS ✓）
   * EM2016 为东财行业（如"公用事业-电力-水电"），INDUSTRYCSRC1 为证监会分类。
   * 优先 EM2016（含简洁行业词，利于关键字匹配）。 */
  function fetchIndustry(stockCode) {
    var market = stockCode[0] === '6' ? '.SH' : '.SZ';
    var url = 'https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_F10_BASIC_ORGINFO' +
      '&columns=ALL&filter=(SECUCODE%3D%22' + stockCode + market + '%22)';
    return jsonFetch(url).then(function (d) {
      var rows = (d.result && d.result.data) || [];
      if (!rows.length) throw new Error('行业数据为空: ' + stockCode);
      var row = rows[0];
      var industry = row.EM2016 || row.INDUSTRYCSRC1 || '';
      if (!industry) throw new Error('行业数据为空: ' + stockCode);
      return industry;
    });
  }

  /* ── 近1年股价涨跌幅（腾讯 fqkline 前复权日K，250根）──
   * 返回小数（如 -0.30 表示跌 30%），失败返回 null（评估降级继续） */
  function fetchPriceChange1y(stockCode) {
    var prefix = stockCode[0] === '6' ? 'sh'
      : (stockCode[0] === '8' || stockCode[0] === '4' || stockCode.slice(0, 2) === '92' ? 'bj' : 'sz');
    var url = 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=' + prefix + stockCode + ',day,,,250,qfq';
    return jsonFetch(url).then(function (d) {
      var data = d.data || {};
      var node = data[prefix + stockCode] || {};
      var rows = node.qfqday || node.day || [];
      if (!rows || rows.length < 2) return null;
      /* #40：实测请求 250 根返回 251 根，rows[0] 即约 1 年前的窗口起点，最后一行即最新。
       * 用首尾两行算一年涨跌幅——按索引 245 会取到仅 1 周前，把一年窗口算成周涨跌。 */
      var last = Number(rows[rows.length - 1][2]);
      var past = Number(rows[0][2]);
      if (!isFinite(last) || !isFinite(past) || past <= 0) return null;
      return (last - past) / past;
    }).catch(function () { return null; });
  }

  /* ── 前十大股东合计持股比例（东财 RPT_F10_EH_HOLDERS）──
   * HOLD_NUM_RATIO 为百分数（如 12.5 = 12.5%），求和后 /100 转小数（如 0.62）。
   * 对齐 Python sustainability_calculator: top10_holding 为小数（阈值 0.50，显示 ×100%）。
   * 数据缺失/全部为空值 → 返回 null（与 Python total==0 返回 None 一致，避免 0 参与集中度判分）。 */
  function fetchTop10Holding(stockCode) {
    var suffix = stockCode[0] === '6' ? 'SH'
      : (stockCode[0] === '8' || stockCode[0] === '4' || stockCode.slice(0, 2) === '92' ? 'BJ' : 'SZ');
    var url = 'https://datacenter.eastmoney.com/securities/api/data/v1/get?reportName=RPT_F10_EH_HOLDERS' +
      '&columns=ALL&filter=(SECUCODE%3D%22' + stockCode + '.' + suffix + '%22)' +
      '&pageNumber=1&pageSize=10&sortTypes=-1&sortColumns=END_DATE';
    return jsonFetch(url).then(function (d) {
      var rows = (d.result && d.result.data) || [];
      if (!rows.length) return null;
      var sum = 0;
      for (var i = 0; i < rows.length; i++) {
        var v = Number(rows[i].HOLD_NUM_RATIO);
        if (isFinite(v)) sum += v;
      }
      if (!(sum > 0)) return null;
      return sum / 100.0;
    }).catch(function () { return null; });
  }

  /* ── 股票名称→代码（smartbox.gtimg.cn）
   * 浏览器: script 标签 JSONP（读取全局 v_hint）
   * Node: 直接 fetch + 解析 \u 转义 */
  function lookupStockCodeByName(name) {
    var url = 'https://smartbox.gtimg.cn/s3/?q=' + encodeURIComponent(name) + '&t=all';
    if (IS_NODE) {
      return fetch(url).then(function (r) { return r.text(); }).then(parseSmartbox);
    }
    return new Promise(function (resolve, reject) {
      var prev = G.v_hint;
      var script = document.createElement('script');
      script.src = url;
      var timeout = setTimeout(function () {
        script.remove();
        G.v_hint = prev;
        reject(new Error('名称搜索超时: ' + name));
      }, 10000);
      script.onload = function () {
        clearTimeout(timeout);
        script.remove();
        var raw = G.v_hint;
        G.v_hint = prev;
        try {
          resolve(parseSmartbox('v_hint=' + JSON.stringify(raw)));
        } catch (e) { reject(e); }
      };
      script.onerror = function () {
        clearTimeout(timeout);
        script.remove();
        G.v_hint = prev;
        reject(new Error('名称搜索失败: ' + name));
      };
      document.head.appendChild(script);
    });
  }

  /* v_hint="sh~600900~\u957f\u6c5f\u7535\u529b~cjdl~GP-A" */
  function parseSmartbox(text) {
    var m = /"([^"]*)"/.exec(text);
    if (!m) throw new Error('smartbox 响应无法解析');
    var raw = m[1];
    var decoded = raw.replace(/\\u([0-9a-fA-F]{4})/g, function (_, h) {
      return String.fromCharCode(parseInt(h, 16));
    });
    var parts = decoded.split('~');
    if (parts.length < 3) throw new Error('smartbox 未找到匹配');
    return {
      market: parts[0],
      code: parts[1],
      name: parts[2],
    };
  }

  function safeFloat(fields, idx) {
    if (idx >= fields.length) return null;
    var v = Number(fields[idx]);
    return isFinite(v) && v > 0 ? v : null;
  }

  return {
    fetchTencentQuote: fetchTencentQuote,
    fetchMonthlyPrices: fetchMonthlyPrices,
    fetchMonthlyPricesTencent: fetchMonthlyPricesTencent,
    fetchMonthlyPricesEastmoney: fetchMonthlyPricesEastmoney,
    fetchDividendRecords: fetchDividendRecords,
    fetchFinancials: fetchFinancials,
    fetchEarningsForecast: fetchEarningsForecast,
    fetchRepurchaseRows: fetchRepurchaseRows,
    repurchaseRowsFromPayload: repurchaseRowsFromPayload,
    datacenterRowsFromPayload: datacenterRowsFromPayload,
    forecastRowsFromPayload: forecastRowsFromPayload,
    fetchCashflow: fetchCashflow,
    fetchGoodwill: fetchGoodwill,
    fetchIndustry: fetchIndustry,
    fetchPriceChange1y: fetchPriceChange1y,
    fetchTop10Holding: fetchTop10Holding,
    lookupStockCodeByName: lookupStockCodeByName,
    parseSmartbox: parseSmartbox,
    IS_NODE: IS_NODE,
  };
}));
