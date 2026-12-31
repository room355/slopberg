import {
  svgAreaLineChart,
  svgBreadthGauge,
  svgDualLineChart,
  svgHawkDoveMeter,
  svgLiquidityForward,
  svgSectorStrengthBars,
} from "./charts.js";
import {
  el,
  fetchJson,
  fmtNum,
  fmtSigned,
  openSheet,
  pageBar,
  pick,
  state,
  tr,
} from "./core.js";
import { createGuideTrigger, wrapWithGuide } from "./guide.js";

function riskPeriods(label, values, stateKey, redraw) {
  const buttons = values.map(value => el("button", {
    type: "button",
    "aria-pressed": String(state[stateKey] === value),
    onclick: () => {
      state[stateKey] = value;
      buttons.forEach((button, i) => button.setAttribute("aria-pressed", String(values[i] === value)));
      redraw();
    },
  }, typeof value === "number" ? `${value}D` : value.toUpperCase()));
  return el("div", { class: "mr-periods", role: "group", "aria-label": label }, ...buttons);
}

function fmtPctile(detail) {
  if (!detail) return "—";
  if (Number.isFinite(detail.percentile_5y)) return `${fmtNum(detail.percentile_5y, 1)}% (${pick("5年", "5Y")})`;
  if (Number.isFinite(detail.percentile_3y)) return `${fmtNum(detail.percentile_3y, 1)}% (${pick("近3年", "3Y")})`;
  return "—";
}

function creditCard(credit, metrics) {
  const empty = metrics.every(([, value]) => value === "—");
  return el("section", { class: "card card-pad mr-context mr-credit", "data-guide-target": "mr-credit" },
    el("header", { class: "oss-toolbar" },
      el("h2", {}, pick("信用利差与金融条件", "Credit Spreads & Financial Conditions")),
      el("span", { class: `mr-overview-posture mr-tone-${credit.tone || "muted"}` },
        pick(credit.summary_zh, credit.summary_en) || pick("暂无数据", "Unavailable"))),
    el("div", { class: "mr-factors" }, ...metrics.map(([name, value, detailRows]) =>
      el(
        "article",
        {},
        el("h3", {}, name),
        el("strong", {}, value),
        detailRows && detailRows.length
          ? el("dl", {}, ...detailRows.map(([k, v]) => el("div", {}, el("dt", {}, k), el("dd", {}, v))))
          : null,
      ))),
    empty ? el("p", { class: "caption" }, pick(
      "可同步 FRED 的 BAMLH0A0HYM2、BAMLC0A0CM、NFCI，或导入 market_risk.json。",
      "Sync BAMLH0A0HYM2, BAMLC0A0CM and NFCI from FRED or import market_risk.json.",
    )) : null);
}

function trendStyleSection(trendStyle) {
  if (!trendStyle || !Array.isArray(trendStyle.distances) || !trendStyle.distances.length) return null;
  const reg = trendStyle.regime || {};
  const cross = trendStyle.crossover_projection;
  return el(
    "section",
    { class: "card card-pad mr-context mr-monitor", "data-guide-target": "mr-trend" },
    el(
      "header",
      {},
      el("h2", {}, pick("大盘趋势与风格", "Market Trend & Style")),
      el("b", { class: "mr-usd-regime" }, pick(reg.label_zh, reg.label_en) || "—"),
      trendStyle.style_label_zh ? el("span", { class: "mr-usd-chip" }, pick(trendStyle.style_label_zh, trendStyle.style_label_en)) : null,
      trendStyle.near_threshold ? el("span", { class: "mr-usd-chip" }, pick("接近临界", "Near Pivot")) : null,
      cross ? el("span", { class: "mr-usd-chip" }, pick(cross.label_zh, cross.label_en)) : null,
    ),
    el("p", {}, pick(trendStyle.summary_zh, trendStyle.summary_en)),
    el(
      "div",
      { class: "mr-table-scroll" },
      el(
        "table",
        {},
        el("caption", {}, pick("当前值 / 基准值", "Current vs Benchmark")),
        el("thead", {}, el("tr", {},
          el("th", {}, pick("判断维度", "Dimension")),
          el("th", {}, pick("当前读数", "Current / Ref")),
          el("th", {}, pick("距离基准", "Distance")),
        )),
        el(
          "tbody",
          {},
          ...trendStyle.distances.map((row) => {
            const digits = row.digits || 2;
            const unit = row.is_pp ? "%" : "";
            const reading = `${fmtNum(row.current, digits)}${unit} / ${fmtNum(row.benchmark, digits)}${unit}`;
            const gap = row.is_pp ? fmtSigned(row.distance_pp, 2, " pp") : fmtSigned(row.distance_pct, 2, "%");
            return el(
              "tr",
              {},
              el("th", { scope: "row" }, pick(row.label_zh, row.label_en)),
              el("td", {}, reading),
              el("td", {}, gap, row.near_threshold ? [" ", el("span", { class: "mr-usd-chip" }, pick("接近临界", "Near"))] : null),
            );
          }),
        ),
      ),
    ),
  );
}

function rateRegimeSection(regime) {
  if (!regime || !regime.series || !Object.keys(regime.series).length) return null;
  const rateLabels = [
    ["DGS2", "2Y"],
    ["DGS10", "10Y"],
    ["DGS30", "30Y"],
    ["T10Y2Y", "10Y-2Y"],
    ["DFII10", pick("10Y 实际利率", "10Y Real")],
    ["T10YIE", pick("10Y 通胀预期", "10Y Breakeven")],
  ];
  const rateRows = rateLabels
    .filter(([sid]) => regime.series[sid])
    .map(([sid, label]) => {
      const r = regime.series[sid];
      const latest = Number.isFinite(r.latest) ? `${fmtNum(r.latest, 2)}${sid === "T10Y2Y" ? " pp" : "%"}` : "—";
      return el(
        "tr",
        {},
        el("th", { scope: "row" }, label),
        el("td", {}, r.as_of || "—"),
        el("td", {}, latest),
        el("td", {}, Number.isFinite(r.change_5d_bp) ? fmtSigned(r.change_5d_bp, 1, "") : "—"),
        el("td", {}, Number.isFinite(r.change_20d_bp) ? fmtSigned(r.change_20d_bp, 1, "") : "—"),
      );
    });
  const corrPairs = [
    ["spx_vs_dgs10", pick("SPY vs 10Y 名义", "SPY vs 10Y Nominal")],
    ["spx_vs_dfii10", pick("SPY vs 10Y 实际", "SPY vs 10Y Real")],
  ];
  const corrRows = corrPairs
    .filter(([key]) => regime.correlations?.[key])
    .map(([key, label]) => {
      const r = regime.correlations[key];
      return el(
        "tr",
        {},
        el("th", { scope: "row" }, label),
        el("td", {}, r.as_of || "—"),
        el("td", {}, fmtSigned(r["20d"], 2, "")),
        el("td", {}, fmtSigned(r["40d"], 2, "")),
        el("td", {}, fmtSigned(r["60d"], 2, "")),
      );
    });
  const headlines = pick(regime.headlines_zh, regime.headlines_en) || [];
  const sens = pick(regime.sensitivity_zh, regime.sensitivity_en);
  const chips = [
    ...headlines.map((txt) => el("b", { class: "mr-usd-chip" }, txt)),
    sens ? el("b", { class: "mr-usd-chip" }, sens.replace(/（[^）]*）$/, "")) : null,
  ].filter(Boolean);

  return el(
    "section",
    { class: "card card-pad mr-context mr-usd mr-rate-regime", "data-guide-target": "mr-rates" },
    el(
      "header",
      {},
      el(
        "div",
        { class: "mr-usd-heading" },
        el("h2", {}, pick("利率与股债联动", "Rates & Stock-Bond Regime")),
        ...(chips.length ? chips : [el("span", { class: "caption" }, pick("样本不足，暂不判断", "Insufficient history"))]),
      ),
      el(
        "details",
        { class: "mr-usd-details" },
        el("summary", {}, pick("明细", "Details")),
        rateRows.length
          ? el(
              "div",
              { class: "mr-table-scroll" },
              el(
                "table",
                {},
                el("caption", {}, pick("美债收益率与利差", "US Treasury Yields & Spreads")),
                el("thead", {}, el("tr", {},
                  el("th", {}, pick("期限", "Tenor")),
                  el("th", {}, pick("观测日", "As Of")),
                  el("th", {}, pick("最新值", "Latest")),
                  el("th", {}, "5D (bp)"),
                  el("th", {}, "20D (bp)"),
                )),
                el("tbody", {}, ...rateRows),
              ),
            )
          : null,
        corrRows.length
          ? el(
              "div",
              { class: "mr-table-scroll" },
              el(
                "table",
                {},
                el("caption", {}, pick("股指收益与收益率变动的相关系数", "Equity Return vs Yield Change Correlation")),
                el("thead", {}, el("tr", {},
                  el("th", {}, pick("同日配对", "Pair")),
                  el("th", {}, pick("截至", "As Of")),
                  el("th", {}, "20D"),
                  el("th", {}, "40D"),
                  el("th", {}, "60D"),
                )),
                el("tbody", {}, ...corrRows),
              ),
            )
          : null,
        el("p", { class: "caption" }, pick(
          "按最近 20D / 40D / 60D 同日样本计算 SPY 日收益率与 10Y 收益率日变动相关系数：正相关代表股债反向（债券可对冲），负相关代表股债同涨同跌。",
          "Pearson correlation of daily SPY returns vs 10Y yield bp changes: positive = bond hedge intact; negative = stocks and bonds move together.",
        )),
      ),
    ),
  );
}

function usdRichnessSection(usd) {
  if (!usd) return null;
  const dxy = usd.dxy || {};
  const real10 = usd.real_10y || {};
  const broad = usd.broad || {};
  const cpi = usd.cpi_purchasing_power || {};
  const rowNode = (name, val, notes, tag) => el(
    "div",
    { class: "mr-usd-row" },
    el("span", {}, name),
    el("strong", {}, val),
    el("span", { class: "mr-usd-notes" }, ...notes.filter(Boolean).map((n) => (typeof n === "string" ? el("span", {}, n) : n))),
    tag ? el("small", { class: "mr-usd-tag" }, tag) : null,
  );

  return el(
    "section",
    { class: "card card-pad mr-usd", "data-guide-target": "mr-usd" },
    el(
      "header",
      {},
      el(
        "div",
        { class: "mr-usd-heading" },
        el("h2", {}, pick("美元相关指数", "USD Valuation & Real-Rate Support")),
        el("b", { class: "mr-usd-regime" }, pick(usd.regime_zh, usd.regime_en) || "—"),
        usd.nfci_tight ? el("small", { class: "mr-usd-chip" }, pick("NFCI 偏紧", "NFCI Tight")) : null,
      ),
    ),
    el(
      "div",
      { class: "mr-usd-tier-live" },
      el("h3", {}, dxy.as_of ? `${pick("● 实时", "● Live")} · ${dxy.as_of}` : pick("● 实时读数", "● Live Pulse")),
      dxy.available
        ? rowNode(
            pick("美元指数 DXY", "US Dollar (DXY)"),
            fmtNum(dxy.value, 2),
            [
              dxy.as_of ? `${dxy.as_of} ${pick("收盘", "close")}` : null,
              Number.isFinite(dxy.change_1d_pct) ? `${pick("今日", "1D")} ${fmtSigned(dxy.change_1d_pct, 2, "%")}` : null,
              Number.isFinite(dxy.change_5d_pct) ? `${pick("5日", "5D")} ${fmtSigned(dxy.change_5d_pct, 2, "%")}` : null,
              Number.isFinite(dxy.change_20d_pct) ? `${pick("20日", "20D")} ${fmtSigned(dxy.change_20d_pct, 2, "%")}` : null,
              dxy.trend_zh ? el("span", { class: "mr-usd-chip" }, pick(dxy.trend_zh, dxy.trend_en)) : null,
            ],
            "",
          )
        : null,
      dxy.history_20d?.length >= 5
        ? el(
            "div",
            { class: "oss-svg-box" },
            svgAreaLineChart(dxy.history_20d, { valueKey: "value", dateKey: "date", stroke: "#ffd166", height: 96 }),
          )
        : null,
      rowNode(
        pick("10Y 实际利率", "10Y Real Yield"),
        real10.available ? `${fmtNum(real10.value, 2)}%` : pick("暂缺", "N/A"),
        [
          real10.as_of || null,
          Number.isFinite(real10.change_20d_bp) ? `${pick("20日", "20D")} ${fmtSigned(real10.change_20d_bp, 1, " bp")}` : null,
          Number.isFinite(real10.percentile_10y) ? `${pick("10年", "10Y")} ${fmtNum(real10.percentile_10y, 1)}% ${pick("分位", "pctile")}` : null,
        ],
        real10.available ? "DFII10" : "",
      ),
    ),
    el(
      "div",
      { class: "mr-usd-tier-lagged" },
      el("h3", {}, pick("◷ 滞后 · 历史水位", "◷ Lagged · Historical Level")),
      rowNode(
        pick("真实美元水位", "Real Broad USD"),
        broad.available && Number.isFinite(broad.vs_median_10y_pct) ? fmtSigned(broad.vs_median_10y_pct, 1, "%") : pick("暂缺", "N/A"),
        [
          broad.available && Number.isFinite(broad.percentile_10y) ? `${pick("10年", "10Y")} ${fmtNum(broad.percentile_10y, 1)}% ${pick("分位", "pctile")}` : null,
        ],
        broad.observation_date ? `[${broad.observation_date.slice(0, 7)}]` : "",
      ),
      rowNode(
        pick("美元国内购买力", "Domestic Purchasing Power"),
        cpi.available ? `${fmtSigned(cpi.yoy_purchasing_power_pct, 1, "%")}${pick("/年", "/yr")}` : pick("暂缺", "N/A"),
        [],
        cpi.observation_date ? `[${cpi.observation_date.slice(0, 7)}]` : "",
      ),
    ),
  );
}

function crossAssetLinkagesSection(linkages) {
  if (!linkages) return null;
  const yen = linkages.usdjpy || {};
  const dollar = linkages.spx_dxy || {};
  const gold = linkages.gld_dfii10 || {};
  const btc = linkages.btc || {};
  const tile = (name, day, mainVal, rows, note, chip) => el(
    "article",
    {},
    el("h3", {}, name, chip ? [" ", el("b", { class: "mr-usd-chip" }, chip)] : null),
    el("strong", {}, mainVal),
    el("p", { class: "caption" }, day || "—"),
    el("dl", {}, ...rows.map(([k, v]) => el("div", {}, el("dt", {}, k), el("dd", {}, v)))),
    note ? el("p", { class: "caption" }, note) : null,
  );
  return el(
    "section",
    { class: "card card-pad mr-context mr-linkages", "data-guide-target": "mr-linkages" },
    el("h2", {}, pick("跨资产联动（日元 / 美元 / 黄金 / BTC）", "Cross-Asset Linkages (JPY / DXY / Gold / BTC)")),
    el(
      "div",
      { class: "mr-factors" },
      tile(
        "USD/JPY",
        yen.as_of,
        yen.available ? fmtNum(yen.latest, 2) : pick("待采集", "Pending"),
        [["5D", fmtSigned(yen.change_5d_pct, 2, "%")], ["20D", fmtSigned(yen.change_20d_pct, 2, "%")]],
        yen.available ? pick(yen.note_zh, yen.note_en) : null,
        yen.yen_surge_flag ? pick("日元急升", "Yen Surge") : null,
      ),
      tile(
        "SPX–DXY",
        dollar.as_of,
        Number.isFinite(dollar.corr_20d) ? `20D ${fmtSigned(dollar.corr_20d, 2, "")}` : pick("样本不足", "Insufficient"),
        [[pick("60D 相关", "60D Corr"), fmtSigned(dollar.corr_60d, 2, "")]],
        pick("大盘与美元指数日收益相关系数", "Daily return correlation vs DXY"),
        null,
      ),
      tile(
        "GLD–DFII10",
        gold.gld_as_of,
        gold.available ? fmtNum(gold.gld_latest, 2) : pick("待采集", "Pending"),
        [
          [pick("黄金 20D", "GLD 20D"), fmtSigned(gold.gld_change_20d_pct, 2, "%")],
          [pick("实际利率 20D", "Real 20D"), Number.isFinite(gold.dfii10_change_20d_bp) ? fmtSigned(gold.dfii10_change_20d_bp, 1, " bp") : "—"],
          [pick("20D 相关", "20D Corr"), fmtSigned(gold.corr_20d, 2, "")],
          [pick("60D 相关", "60D Corr"), fmtSigned(gold.corr_60d, 2, "")],
        ],
        gold.available ? pick(gold.note_zh, gold.note_en) : null,
        gold.same_direction_flag ? pick("同涨", "Co-Rising") : null,
      ),
      tile(
        "BTC-USD",
        btc.as_of,
        btc.available ? fmtNum(btc.latest, 2) : pick("待采集", "Pending"),
        [
          ["5D", fmtSigned(btc.change_5d_pct, 2, "%")],
          ["20D", fmtSigned(btc.change_20d_pct, 2, "%")],
          [pick("20D 相关", "20D Corr"), fmtSigned(btc.corr_20d, 2, "")],
          [pick("60D 相关", "60D Corr"), fmtSigned(btc.corr_60d, 2, "")],
        ],
        pick("风险偏好与流动性温度计，不作单日避险信号", "Risk appetite & liquidity gauge, not a daily hedge"),
        null,
      ),
    ),
    el("p", { class: "caption" }, pick(
      "BTC 与标普按美股交易日配对。20D / 60D 相关系数至少需要 15 / 40 对观测。",
      "Paired on shared equity sessions; 20D / 60D correlations require at least 15 / 40 paired observations.",
    )),
  );
}

function systematicTriggersSection(sys, trend, gammaDir) {
  const hasSys = sys?.status === "available" && Array.isArray(sys.nearest_triggers) && sys.nearest_triggers.length > 0;
  const crossProj = sys?.crossover_projection;
  const gammaChip = gammaDir === "positive"
    ? pick("波动环境 · 正 Gamma（缓冲）", "Vol Env · Positive Gamma")
    : gammaDir === "negative"
      ? pick("波动环境 · 负 Gamma（放大）", "Vol Env · Negative Gamma")
      : null;

  if (!hasSys) {
    return el(
      "section",
      { class: "card card-pad mr-monitor", "data-guide-target": "mr-triggers" },
      el("header", {}, el("h2", {}, pick("大盘趋势与系统化交易触发位", "Index Trend & Systematic Triggers")), el("span", { class: "oss-pill" }, `${trend.symbol || "SPY"} · ${pick(trend.regime_label, trend.regime_label_en || trend.regime_label) || "—"}`)),
      el(
        "div",
        { class: "mr-table-scroll" },
        el(
          "table",
          {},
          el("thead", {}, el("tr", {}, el("th", {}, pick("均线", "Line")), el("th", {}, pick("现价", "Close")), el("th", {}, pick("均线位置", "Level")), el("th", {}, pick("偏离幅度", "Distance")))),
          el(
            "tbody",
            {},
            ...(trend.lines || []).map((ln) =>
              el("tr", {}, el("th", { scope: "row" }, ln.name), el("td", {}, fmtNum(trend.close, 2)), el("td", {}, fmtNum(ln.level, 2)), el("td", {}, fmtSigned(ln.distance_pct, 2, "%"))),
            ),
          ),
        ),
      ),
    );
  }

  const mainRows = [];
  const extraRows = [];
  for (const row of sys.nearest_triggers) {
    (["SMA20", "SMA50", "SMA200"].includes(row.line) ? mainRows : extraRows).push(row);
  }

  const buildTriggerTable = (caption, rows) => el(
    "div",
    { class: "mr-table-scroll" },
    el(
      "table",
      {},
      el("caption", {}, caption),
      el("thead", {}, el("tr", {},
        el("th", {}, pick("指数", "Index")),
        el("th", {}, pick("观察线", "Line")),
        el("th", {}, pick("当前位置", "Position")),
        el("th", {}, pick("下一收盘触发价", "Next-Close Trigger")),
        el("th", {}, pick("所需涨跌", "Req. Move")),
        el("th", {}, pick("5 日横盘触发价", "5D Flat Trigger")),
      )),
      el(
        "tbody",
        {},
        ...rows.map((r) => {
          const flatBadge = r.flat_crosses_next
            ? el("span", { class: "mr-usd-chip" }, r.state === "below" ? pick("横盘即收复", "Flat Reclaim") : pick("横盘即破", "Flat Break"))
            : null;
          return el(
            "tr",
            {},
            el("th", { scope: "row" }, r.symbol),
            el("td", {}, r.line),
            el("td", {}, fmtSigned(r.distance_pct, 2, "%"), " ", el("span", { class: "mr-trigger-direction" }, pick(r.direction_zh, r.direction_en)), flatBadge ? " " : null, flatBadge),
            el("td", {}, fmtNum(r.next_close_trigger, 2)),
            el("td", {}, fmtSigned(r.next_close_move_pct, 2, "%")),
            el("td", {}, fmtNum(r.fifth_close_trigger, 2)),
          );
        }),
      ),
    ),
  );

  const rvRows = Object.values(sys.instruments || {})
    .filter((inst) => inst?.status === "available" && inst.rv20)
    .map((inst) => el(
      "tr",
      {},
      el("th", { scope: "row" }, inst.symbol),
      el("td", {}, `${fmtNum(inst.rv20.current_pct, 2)}%`),
      el("td", {}, `${fmtNum(inst.rv20.after_1d_flat_pct, 2)}%`),
      el("td", {}, `${fmtNum(inst.rv20.after_5d_flat_pct, 2)}%`),
    ));

  return el(
    "section",
    { class: "card card-pad mr-context mr-monitor", "data-guide-target": "mr-triggers" },
    el(
      "header",
      {},
      el("h2", {}, pick("系统化交易触发位", "Systematic Trading Triggers")),
      el("span", { class: "oss-pill" }, `${trend.symbol || "SPY"} · ${pick(trend.regime_label, trend.regime_label_en || trend.regime_label) || "—"}`),
      gammaChip ? el("span", { class: "mr-usd-chip" }, gammaChip) : null,
      crossProj ? el("span", { class: "mr-usd-chip" }, pick(crossProj.label_zh, crossProj.label_en)) : null,
    ),
    mainRows.length ? buildTriggerTable(pick("收盘价与均线相等时的临界点（CTA 趋势敏感带）", "Moving-Average Equality Thresholds (CTA Trend Triggers)"), mainRows) : null,
    extraRows.length
      ? el(
          "details",
          {},
          el("summary", {}, pick("更多均线周期（SMA100 / QQQ SMA30）", "Additional Windows (SMA100 / QQQ SMA30)")),
          buildTriggerTable(pick("其他观察线", "Other Trigger Lines"), extraRows),
        )
      : null,
    rvRows.length
      ? el(
          "div",
          { class: "mr-table-scroll" },
          el(
            "table",
            {},
            el("caption", {}, pick("20 日实现波动率（RV20 · 横盘零涨跌移出推演）", "20-Day Realized Volatility (RV20 Flat-Close Projection)")),
            el("thead", {}, el("tr", {},
              el("th", {}, pick("指数", "Index")),
              el("th", {}, pick("当前 RV20", "Current RV20")),
              el("th", {}, pick("1 日后（横盘）", "After 1D Flat")),
              el("th", {}, pick("5 日后（横盘）", "After 5D Flat")),
            )),
            el("tbody", {}, ...rvRows),
          ),
        )
      : null,
    el("p", { class: "caption" }, pick(
      "基于公开收盘价计算趋势临界点与实现波动率变化（供观察 CTA 与波动率控仓资金的价格敏感带）。",
      "Computed solely from public daily closes to highlight moving-average pivot levels and RV20 rolloff.",
    )),
  );
}

function sectorCard(sectors) {
  const horizons = ["5d", "20d", "60d"];
  const body = el("div", { class: "mr-sector-layout" });
  function draw() {
    const horizon = state.mrSectorHorizon;
    const excess = `excess_${horizon}_pct`;
    const raw = `ret_${horizon}_pct`;
    const score = value => Number.isFinite(value) ? value : -Infinity;
    const ranked = [...sectors].sort((a, b) =>
      score(b[excess]) - score(a[excess]) || score(b[raw]) - score(a[raw]) || a.symbol.localeCompare(b.symbol));
    const table = el("table", {},
      el("thead", {}, el("tr", {},
        el("th", { scope: "col" }, pick("板块", "Sector")),
        ...horizons.map(period => el("th", { scope: "col" }, period.toUpperCase())),
        el("th", { scope: "col", "aria-sort": "descending" },
          pick("相对 SPY 超额", "Excess vs SPY"), el("br"), horizon.toUpperCase()))),
      el("tbody", {}, ...ranked.map(row => el("tr", {},
        el("th", { scope: "row" }, row.symbol, el("span", {}, pick(row.name_zh, row.name_en))),
        ...horizons.map(period => el("td", {}, fmtSigned(row[`ret_${period}_pct`], 2, "%"))),
        el("td", { class: row[excess] > 0 ? "up" : row[excess] < 0 ? "down" : "" }, fmtSigned(row[excess], 2, "%"))))));
    body.replaceChildren(
      el("div", { class: "oss-svg-box" }, svgSectorStrengthBars(ranked, { horizon })),
      el("div", { class: "mr-table-scroll" }, table));
  }
  if (sectors.length) draw();
  return el("section", { class: "card card-pad mr-context mr-sectors", "data-guide-target": "mr-sectors" },
    el("header", { class: "oss-toolbar" },
      el("h2", {}, pick("11 板块相对强弱（vs SPY）", "11-Sector Relative Strength vs SPY")),
      sectors.length ? riskPeriods(pick("板块比较周期", "Sector horizon"), horizons, "mrSectorHorizon", draw) : null),
    sectors.length ? body : el("p", { class: "caption" }, pick(
      "可同步 SPY 和板块 ETF 的日线，或在 market_risk.json 中提供 sector_strength。",
      "Sync daily prices for SPY and sector ETFs or supply sector_strength in market_risk.json.",
    )));
}

export async function renderMarketRiskView(root, gen) {
  document.title = `${tr("nav_market_risk")} · ${tr("brand")}`;
  const { ok, data: doc } = await fetchJson("/api/terminal/market-risk");
  if (gen !== state.renderGeneration) return;

  const nodes = [pageBar(tr("nav_market_risk"))];
  if (!ok || !doc) {
    nodes.push(el("section", { class: "card card-pad" }, el("p", { class: "macro-warn" }, tr("unavailable"))));
    root.replaceChildren(...nodes);
    return;
  }

  const ov = doc.overview || {};
  const vix = doc.vix || {};
  const ratioDisplay = vix.ratio_display ?? fmtNum(vix.ratio, 3);
  const moves = doc.expected_moves || {};
  const breadth = doc.breadth || {};
  const cross = doc.cross_market || {};
  const credit = doc.credit || {};
  const sectors = doc.sectors || [];
  const trend = doc.trend || {};

  const stack = el("div", { class: "mr-page mr-stack" });
  stack.appendChild(
    el(
      "header",
      { class: "heading" },
      el("div", { class: "headcopy" }, el("h1", { class: "page-title" }, tr("nav_market_risk")), el("p", { class: "name-line" }, `${pick("截止收盘", "As of")} ${doc.as_of || "—"}`)),
      createGuideTrigger("guide-market-risk"),
    ),
  );

  // Top overview posture strip (5 clickable smooth-scroll tiles matching personal Slopberg)
  const countParts = [];
  if (ov.alert_count > 0) countParts.push(`${ov.alert_count} ${pick("项警戒", "alert(s)")}`);
  if (ov.watch_count > 0) countParts.push(`${ov.watch_count} ${pick("项留意", "watch")}`);
  stack.appendChild(
    el(
      "section",
      { class: "card card-pad mr-overview", "data-guide-target": "mr-overview" },
      el(
        "header",
        {},
        el("h2", {}, pick("市场风险全景总览", "Market Risk Posture")),
        el("span", { class: `mr-overview-posture mr-tone-${ov.tone || vix.tone || "calm"}` }, pick(ov.posture_zh, ov.posture_en)),
        countParts.length ? el("span", { class: "mr-overview-count" }, countParts.join(" · ")) : null,
      ),
      ov.summary_zh || ov.summary_en
        ? el("p", { class: "mr-overview-summary" }, pick(ov.summary_zh, ov.summary_en))
        : null,
      el(
        "div",
        { class: "mr-overview-grid" },
        ...(ov.tiles || []).map((t) =>
          el(
            "button",
            {
              type: "button",
              class: `mr-overview-tile mr-tone-${t.tone || "muted"}`,
              onclick: () => {
                const target = stack.querySelector(`[data-guide-target="${t.target || `mr-${t.id}`}"]`);
                target?.scrollIntoView?.({ behavior: "smooth", block: "start" });
              },
            },
            el("span", {}, pick(t.label_zh, t.label_en)),
            el("strong", {}, pick(t.value, t.value_en || t.value)),
            el("small", {}, pick(t.detail, t.detail_en || t.detail)),
          ),
        ),
      ),
    ),
  );

  const vixPlot = el("div", { class: "oss-svg-box mr-vix-plot" });
  const vixInspect = el("div", { class: "mr-inspect" });
  const hasSpxInSeries = (vix.series || []).some((pt) => Number.isFinite(pt.spx));
  let vixMode = state.mrVixChartMode === "spx" && hasSpxInSeries ? "spx" : "vix";
  const modeButtons = hasSpxInSeries
    ? [
        ["vix", pick("VIX + 期限比率 R", "VIX + Term Ratio R")],
        ["spx", pick("标普 500 + 期限比率 R", "SPX + Term Ratio R")],
      ].map(([mode, label]) =>
        el(
          "button",
          {
            type: "button",
            class: "btn btn-small",
            "aria-pressed": String(vixMode === mode),
            onclick: () => {
              vixMode = mode;
              state.mrVixChartMode = mode;
              modeButtons.forEach((btn, i) => btn.setAttribute("aria-pressed", String((i === 0 ? "vix" : "spx") === mode)));
              drawVix();
            },
          },
          label,
        ),
      )
    : [];

  function drawVix() {
    const history = (vix.series || []).slice(-state.mrVixWindow);
    const hasRatio = history.some((point) => Number.isFinite(point.ratio));
    const useSpx = vixMode === "spx" && history.some((point) => Number.isFinite(point.spx));
    const keyA = useSpx ? "spx" : "vix";
    const selectionText = el("span", {});
    let slider = null;
    let chart = null;

    const inspectPoint = (rawIdx) => {
      if (!chart?.scrubPoints?.length) return;
      const idx = chart.setScrubIndex(rawIdx);
      const pt = chart.scrubPoints[idx];
      if (slider) {
        slider.value = String(idx);
        slider.setAttribute("aria-valuetext", `${pt.date} ${keyA} ${pt[keyA]}`);
      }
      const parts = [pt.date];
      if (Number.isFinite(pt.spx)) parts.push(`${pick("标普", "SPX")} ${fmtNum(pt.spx, 1)}`);
      if (Number.isFinite(pt.vix)) parts.push(`VIX ${fmtNum(pt.vix, 2)}`);
      if (Number.isFinite(pt.ratio)) {
        const st = pt.ratio >= 1.0 ? pick("倒挂", "Inverted") : pick("升水", "Contango");
        parts.push(`R ${fmtNum(pt.ratio, 3)} · ${st}`);
      }
      selectionText.textContent = parts.join(" · ");
    };

    chart = svgDualLineChart(history, {
      keyA,
      keyB: "ratio",
      dateKey: "date",
      unit: "",
      ratioAxis: hasRatio,
      onInspect: inspectPoint,
    });
    const leftLegend = useSpx
      ? (hasRatio ? pick("标普 500（左轴）", "SPX (left)") : pick("标普 500", "SPX"))
      : (hasRatio ? pick("VIX（左轴）", "VIX (left)") : "VIX");
    const legend = el(
      "div",
      { class: "mr-vix-legend" },
      el("span", {}, leftLegend),
      hasRatio ? el("span", {}, pick("VIX / VIX3M（右轴）· 点线为 1.00", "VIX / VIX3M (right) · dotted line at 1.00")) : null,
    );
    chart.setAttribute("role", "img");
    chart.setAttribute("aria-label", `${state.mrVixWindow}D · ${legend.textContent}`);
    vixPlot.replaceChildren(legend, chart);

    if (chart.scrubPoints?.length >= 2) {
      slider = el("input", {
        type: "range",
        min: "0",
        max: String(chart.scrubPoints.length - 1),
        step: "1",
        value: String(chart.scrubPoints.length - 1),
        "aria-label": pick("查看交易日收盘", "Inspect session close"),
        oninput: () => inspectPoint(Number(slider.value)),
      });
      inspectPoint(chart.scrubPoints.length - 1);
      vixInspect.replaceChildren(selectionText, slider);
    } else {
      vixInspect.replaceChildren();
    }
  }
  drawVix();

  const changeInfo = vix.latest_change;
  const changeLine = changeInfo
    ? `${changeInfo.day} · ${pick(changeInfo.before_zh, changeInfo.before_en)} → ${pick(changeInfo.after_zh, changeInfo.after_en)}`
    : null;
  const streakLine = vix.streak_sessions > 0
    ? `${pick("当前", "Current")} ${pick(vix.state_zh, vix.state_en)} · ${pick("起始", "Since")} ${vix.streak_start} · ${pick("连续", "Streak")} ${vix.streak_sessions} ${pick("个交易日", "sessions")}`
    : null;

  stack.appendChild(
    el(
      "section",
      { class: "card mr-summary", "data-guide-target": "mr-vix" },
      el(
        "header",
        {},
        el("h2", {}, pick("VIX 期限结构与波动率环境", "VIX Term Structure & Volatility Regime")),
        riskPeriods(pick("VIX 时间范围", "VIX window"), [21, 63, 126], "mrVixWindow", drawVix),
      ),
      el(
        "div",
        { class: "mr-metrics" },
        el(
          "div",
          { class: "mr-primary" },
          el("span", {}, "VIX / VIX3M (R)"),
          el("div", {}, el("strong", {}, ratioDisplay), el("b", {}, ` · ${pick(vix.regime, vix.regime_en || vix.regime) || ""}`)),
        ),
        el("div", {}, el("span", {}, "VIX"), el("strong", {}, fmtNum(vix.vix, 2))),
        el("div", {}, el("span", {}, "VIX3M"), el("strong", {}, fmtNum(vix.vix3m, 2))),
      ),
      (streakLine || changeLine)
        ? el(
            "div",
            { class: "mr-reading" },
            streakLine ? el("div", {}, el("span", {}, pick("连续状态", "Structure Streak")), el("p", {}, streakLine)) : null,
            changeLine ? el("div", {}, el("span", {}, pick("最近结构切换", "Latest Regime Shift")), el("p", {}, changeLine)) : null,
          )
        : null,
      modeButtons.length ? el("div", { class: "trade-filters mr-vix-mode", role: "group", "aria-label": pick("图表视角", "Chart series") }, ...modeButtons) : null,
      vixPlot,
      vixInspect,
      el(
        "details",
        { class: "mr-rules" },
        el("summary", { class: "caption" }, pick("查看 VIX 期限结构五档通用规则", "View VIX Term Structure Regimes")),
        ...(vix.rules || []).map((r) =>
          el("p", { class: "caption" }, el("strong", {}, `${pick(r.name_zh, r.name_en)} (${r.criteria}): `), pick(r.note_zh, r.note_en || r.note_zh)),
        ),
      ),
    ),
  );

  // Expected moves (±1σ)
  stack.appendChild(
    el(
      "section",
      { class: "card card-pad", "data-guide-target": "mr-moves" },
      el("h2", {}, pick("标普 500 隐含预期波幅（±1σ / ~68%）", "Implied SPX Expected Move (±1σ)")),
      el(
        "p",
        { class: "caption" },
        `SPX ${fmtNum(moves.spx_ref, 1)}${moves.spx_proxy_source ? ` (${pick("按", "Proxy")} ${moves.spx_proxy_source})` : ""} · VIX ${fmtNum(moves.vix, 2)}`,
      ),
      el(
        "div",
        { class: "mr-table-scroll" },
        (moves.horizons || []).length
          ? el(
              "table",
              {},
              el("thead", {}, el("tr", {}, el("th", {}, pick("期限", "Horizon")), el("th", {}, pick("波幅", "Move %")), el("th", {}, pick("点数", "Points")), el("th", {}, pick("指数区间", "Range")))),
              el(
                "tbody",
                {},
                ...(moves.horizons || []).map((h) =>
                  el("tr", {}, el("th", { scope: "row" }, pick(h.label_zh, h.label_en)), el("td", {}, `±${fmtNum(h.pct, 2)}%`), el("td", {}, `±${fmtNum(h.points, 1)}`), el("td", {}, `${fmtNum(h.low, 1)} – ${fmtNum(h.high, 1)}`)),
                ),
              ),
            )
          : el("p", { class: "caption" }, pick("当前数据集未包含 VIX 或指数参考价，暂无法计算隐含波幅。", "VIX or index reference unavailable for implied move range.")),
      ),
    ),
  );

  // Market Trend & Style + Systematic Trading Triggers (CTA + RV20)
  const trendStyleCard = trendStyleSection(doc.trend_style);
  if (trendStyleCard) stack.appendChild(trendStyleCard);
  stack.appendChild(systematicTriggersSection(doc.systematic_triggers, trend, breadth.gamma_direction));

  // Market Breadth + Gamma (with equal-weight proxy strip & clear import note when constituent data is absent)
  const ewProxies = Array.isArray(breadth.equal_weight) ? breadth.equal_weight : [];
  const breadthMissing = breadth.spx_above_sma50_pct == null && breadth.ndx_above_sma50_pct == null && breadth.gamma_direction == null;
  stack.appendChild(
    el(
      "section",
      { class: "card card-pad mr-context", "data-guide-target": "mr-breadth" },
      el("h2", {}, pick("市场宽度与期权 Gamma 环境", "Market Breadth & Options Gamma")),
      el(
        "div",
        { class: "mr-micro-hero" },
        el(
          "article",
          { class: breadth.spx_above_sma50_pct != null ? "mr-tone-calm" : "mr-tone-muted" },
          el("h3", {}, "SPX > SMA50 / SMA200"),
          el("div", { class: "mr-micro-number" }, el("strong", {}, `${fmtNum(breadth.spx_above_sma50_pct, 1)}%`), ` / ${fmtNum(breadth.spx_above_sma200_pct, 1)}%`),
          breadth.spx_above_sma50_pct != null ? svgBreadthGauge(breadth.spx_above_sma50_pct) : null,
        ),
        el(
          "article",
          { class: breadth.ndx_above_sma50_pct != null ? "mr-tone-calm" : "mr-tone-muted" },
          el("h3", {}, "NDX > SMA50 / SMA200"),
          el("div", { class: "mr-micro-number" }, el("strong", {}, `${fmtNum(breadth.ndx_above_sma50_pct, 1)}%`), ` / ${fmtNum(breadth.ndx_above_sma200_pct, 1)}%`),
          breadth.ndx_above_sma50_pct != null ? svgBreadthGauge(breadth.ndx_above_sma50_pct) : null,
        ),
        el(
          "article",
          { class: breadth.gamma_direction === "negative" ? "mr-tone-alert mr-micro-alert" : (breadth.gamma_direction === "positive" ? "mr-tone-calm" : "mr-tone-muted") },
          el("h3", {}, pick("期权 Gamma 环境", "Dealer Gamma")),
          el("p", {}, breadth.gamma_direction === "negative" ? pick("负 Gamma（波动放大）", "Negative Gamma") : (breadth.gamma_direction === "positive" ? pick("正 Gamma（做市商缓冲）", "Positive Gamma") : "—")),
          el("small", {}, breadth.gamma_flip_spx != null ? `Gamma Flip ≈ SPX ${fmtNum(breadth.gamma_flip_spx, 0)}` : "—"),
        ),
      ),
      ewProxies.length
        ? el(
            "div",
            { class: "mr-table-scroll" },
            el(
              "table",
              {},
              el("caption", {}, pick("公开等权 vs 市值加权广度代理（差值 = 等权 − 市值加权）", "Public Equal-Weight vs Cap-Weight Breadth Proxy (EW − Cap)")),
              el("thead", {}, el("tr", {},
                el("th", {}, pick("指数对", "Pair")),
                el("th", {}, pick("5D 等权", "5D EW")),
                el("th", {}, pick("5D 加权", "5D Cap")),
                el("th", {}, pick("5D 差值", "5D Diff")),
                el("th", {}, pick("20D 差值", "20D Diff")),
              )),
              el(
                "tbody",
                {},
                ...ewProxies.map((row) => el(
                  "tr",
                  {},
                  el("th", { scope: "row" }, row.pair),
                  el("td", {}, fmtSigned(row.ew_5d_pct, 2, "%")),
                  el("td", {}, fmtSigned(row.cap_5d_pct, 2, "%")),
                  el("td", { class: row.diff_5d_pp > 0 ? "up" : row.diff_5d_pp < 0 ? "down" : "" }, fmtSigned(row.diff_5d_pp, 2, " pp")),
                  el("td", { class: row.diff_20d_pp > 0 ? "up" : row.diff_20d_pp < 0 ? "down" : "" }, fmtSigned(row.diff_20d_pp, 2, " pp")),
                )),
              ),
            ),
          )
        : null,
      breadthMissing
        ? el("p", { class: "caption" }, pick(
            "成分股均线宽度（SPX/NDX > SMA50）与期权 Gamma（GEX）无免费官方源，需在 market_risk.json 自行导入；可先运行 slopberg sync --market-risk 获取免费等权广度代理（RSP/SPY、QQQE/QQQ）。",
            "Constituent breadth (>SMA50) and dealer GEX require custom market_risk.json imports; run slopberg sync --market-risk for free equal-weight breadth proxies (RSP/SPY, QQQE/QQQ).",
          ))
        : null,
    ),
  );

  // Credit Spreads & Financial Conditions (enhanced 4-tile matching personal Slopberg)
  const spread = value => Number.isFinite(value) ? `${value} bp` : "—";
  const hyDet = credit.hy_detail || {};
  const igDet = credit.ig_detail || {};
  const moveDet = credit.move_detail || {};
  const nfciDet = credit.nfci_detail || {};
  const makeDetailRows = (asOf, deltaTxt, pctileTxt, extraRow = null) => {
    const out = [];
    if (asOf) out.push([pick("观测日", "As Of"), asOf]);
    if (deltaTxt) out.push([pick("5D 变化", "5D Chg"), deltaTxt]);
    if (pctileTxt && pctileTxt !== "—") out.push([pick("历史分位", "Pctile"), pctileTxt]);
    if (extraRow) out.push(extraRow);
    return out;
  };
  const nfciStateTxt = nfciDet.regime === "tight"
    ? pick("偏紧（>0）", "Tight (>0)")
    : nfciDet.regime === "loose"
      ? pick("宽松（<0）", "Loose (<0)")
      : null;
  const creditMetrics = [
    ["HY OAS", spread(credit.hy_oas_bp), makeDetailRows(hyDet.as_of, Number.isFinite(hyDet.change_5d_bp) ? fmtSigned(hyDet.change_5d_bp, 1, " bp") : null, fmtPctile(hyDet))],
    ["IG OAS", spread(credit.ig_oas_bp), makeDetailRows(igDet.as_of, Number.isFinite(igDet.change_5d_bp) ? fmtSigned(igDet.change_5d_bp, 1, " bp") : null, fmtPctile(igDet))],
    ["MOVE Index", fmtNum(credit.move_index, 2), makeDetailRows(moveDet.as_of, Number.isFinite(moveDet.change_5d_pts) ? fmtSigned(moveDet.change_5d_pts, 1, pick(" 点", " pts")) : null, fmtPctile(moveDet))],
    ["NFCI", fmtNum(credit.nfci, 2), makeDetailRows(nfciDet.as_of, Number.isFinite(nfciDet.change_5d) ? fmtSigned(nfciDet.change_5d, 2, "") : null, fmtPctile(nfciDet), nfciStateTxt ? [pick("状态", "State"), nfciStateTxt] : null)],
  ];
  const creditReading = creditMetrics.map(([label, value]) => `${label} ${value}`).join(" · ");
  stack.appendChild(creditCard(credit, creditMetrics));

  // Rates & Stock-Bond Regime (matching personal Slopberg)
  const rateCard = rateRegimeSection(doc.rate_regime);
  if (rateCard) stack.appendChild(rateCard);

  // Cross-market 4 factors (Oil, DXY, Copper/Gold, Policy Rate / Treasury Yields)
  const metalIsGold = cross.copper == null && cross.gold != null;
  const pol = cross.policy_rate || {};
  stack.appendChild(
    el(
      "section",
      { class: "card card-pad mr-context", "data-guide-target": "mr-cross" },
      el("h2", {}, metalIsGold ? pick("原油、美元、黄金与政策利率", "Crude Oil, DXY, Gold & Policy Rate") : pick("原油、美元、铜与政策利率", "Crude Oil, DXY, Copper & Policy Rate")),
      el(
        "div",
        { class: "mr-factors" },
        el(
          "article",
          {},
          el("h3", {}, pick("WTI 原油", "WTI Crude")),
          el("strong", {}, cross.wti_oil != null ? `$${fmtNum(cross.wti_oil, 2)}` : "—"),
          el("span", { class: "mr-factor-unit" }, "/bbl"),
          el(
            "dl",
            {},
            el("div", {}, el("dt", {}, "5D"), el("dd", {}, fmtSigned(cross.wti_5d_pct, 2, "%"))),
            el("div", {}, el("dt", {}, "20D"), el("dd", {}, fmtSigned(cross.wti_20d_pct, 2, "%"))),
          ),
        ),
        el(
          "article",
          {},
          el("h3", {}, pick("美元指数 DXY", "US Dollar (DXY)")),
          el("strong", {}, fmtNum(cross.dxy, 2)),
          el(
            "dl",
            {},
            el("div", {}, el("dt", {}, "5D"), el("dd", {}, fmtSigned(cross.dxy_5d_pct, 2, "%"))),
            el("div", {}, el("dt", {}, "20D"), el("dd", {}, fmtSigned(cross.dxy_20d_pct, 2, "%"))),
          ),
        ),
        metalIsGold
          ? el(
              "article",
              {},
              el("h3", {}, pick("黄金 (XAU)", "Gold")),
              el("strong", {}, `$${fmtNum(cross.gold, 1)}`),
              el("span", { class: "mr-factor-unit" }, "/oz"),
              el(
                "dl",
                {},
                el("div", {}, el("dt", {}, "5D"), el("dd", {}, fmtSigned(cross.gold_5d_pct, 2, "%"))),
                el("div", {}, el("dt", {}, "20D"), el("dd", {}, fmtSigned(cross.gold_20d_pct, 2, "%"))),
              ),
            )
          : el(
              "article",
              {},
              el("h3", {}, pick("铜 HG=F", "Copper (HG)")),
              el("strong", {}, cross.copper != null ? `$${fmtNum(cross.copper, 2)}` : "—"),
              el("span", { class: "mr-factor-unit" }, "/lb"),
              el(
                "dl",
                {},
                el("div", {}, el("dt", {}, "5D"), el("dd", {}, fmtSigned(cross.copper_5d_pct, 2, "%"))),
                el("div", {}, el("dt", {}, "20D"), el("dd", {}, fmtSigned(cross.copper_20d_pct, 2, "%"))),
              ),
            ),
        pol.available
          ? el(
              "article",
              {},
              el("h3", {}, pick("联邦基金目标利率", "Fed Funds Target")),
              el("strong", {}, `${fmtNum(pol.target_low, 2)}%–${fmtNum(pol.target_high, 2)}%`),
              el(
                "dl",
                {},
                el("div", {}, el("dt", {}, "10Y"), el("dd", {}, cross.dgs10 != null ? `${fmtNum(cross.dgs10, 2)}%` : "—")),
                el("div", {}, el("dt", {}, "2s10s"), el("dd", {}, fmtSigned(cross.spread_2s10s, 2, "pp"))),
              ),
            )
          : el(
              "article",
              {},
              el("h3", {}, pick("美债利率", "Treasury Yields")),
              el("strong", {}, cross.dgs10 != null ? `${fmtNum(cross.dgs10, 2)}%` : "—"),
              el(
                "dl",
                {},
                el("div", {}, el("dt", {}, "2Y"), el("dd", {}, cross.dgs2 != null ? `${fmtNum(cross.dgs2, 2)}%` : "—")),
                el("div", {}, el("dt", {}, "2s10s"), el("dd", {}, fmtSigned(cross.spread_2s10s, 2, "pp"))),
              ),
            ),
      ),
    ),
  );

  // USD Richness & Live Pulse + Cross-Asset Linkages (matching personal Slopberg)
  const usdCard = usdRichnessSection(doc.usd_richness);
  if (usdCard) stack.appendChild(usdCard);
  const linkagesCard = crossAssetLinkagesSection(doc.cross_asset_linkages);
  if (linkagesCard) stack.appendChild(linkagesCard);

  // 11-Sector Relative Strength vs SPY
  stack.appendChild(sectorCard(sectors));

  // Portfolio risk linkage strip (matching personal Slopberg)
  const pf = doc.portfolio_context;
  if (pf?.available) {
    const parts = [
      `${pick("组合联动 · 日 Beta", "Portfolio Linkage · Daily Beta")} ${fmtNum(pf.beta_daily, 2)}`,
      `VIX ${pick(vix.state_zh, vix.state_en) || "—"}`,
      Number.isFinite(pf.weekly_move_pct) ? `${pick("1周随大盘", "1W vs SPX")} ±${fmtNum(pf.weekly_move_pct, 2)}%` : null,
      Number.isFinite(pf.equity_weight) ? `${pick("股票", "Equity")} ${fmtNum(pf.equity_weight * 100, 0)}%` : null,
      Number.isFinite(pf.bond_weight) && pf.bond_weight > 0 ? `${pick("债券", "Bond")} ${fmtNum(pf.bond_weight * 100, 0)}%` : null,
    ].filter(Boolean);
    stack.appendChild(
      el(
        "section",
        { class: "card mr-beta-strip", "data-guide-target": "mr-portfolio" },
        el("span", {}, parts.join(" · ")),
        el("a", { href: "#portfolio" }, pick("查看持仓 →", "Open Portfolio →")),
      ),
    );
  }

  const guidedMr = wrapWithGuide(stack, {
    storageKey: "market-risk",
    cardId: "guide-market-risk",
    labelZh: "市场风险引导",
    labelEn: "Market Risk Guide",
    steps: [
      {
        nameZh: "四维姿态",
        nameEn: "Posture",
        target: "mr-overview",
        titleZh: "10 秒定调当日大盘风险环境",
        titleEn: "Read the 4-pillar market risk posture first",
        lookZh: "顶部四格综合波动率期限结构、SPY 均线趋势、成分股宽度与跨市场因子，先决定今天该进攻、中性还是防守。",
        lookEn: "Top tiles synthesize VIX term structure, index trend, market breadth, and cross-market drivers into one overall posture.",
        readZh: `当前姿态为${ov.posture_zh || "—"}（VIX/VIX3M ${ratioDisplay}，大盘 ${trend.regime_label || "—"}）。`,
        readEn: `${ov.posture_en || "—"} (VIX/VIX3M ${ratioDisplay}, trend ${trend.regime_label_en || "—"}).`,
        whyZh: "先看天气再出门——逆大盘系统性波动加杠杆，个股逻辑再好也容易被无差别杀估值。",
        whyEn: "Checking macro weather first prevents adding leverage into broad systemic drawdowns.",
      },
      {
        nameZh: "VIX 期限",
        nameEn: "VIX",
        target: "mr-vix",
        titleZh: "观察 VIX / VIX3M 比值是否达到 1.00",
        titleEn: "Check whether VIX / VIX3M reaches 1.00",
        lookZh: "切换 21D、63D 和 126D，观察比值 R 何时达到或超过 1.00。倒挂时，近端波动率至少与远端持平。",
        lookEn: "Switch between 21D, 63D and 126D to check when the ratio reached 1.00. At or above this level, VIX equals or exceeds VIX3M.",
        readZh: `VIX ${fmtNum(vix.vix, 2)} / VIX3M ${fmtNum(vix.vix3m, 2)}，比值 R ${ratioDisplay}（${vix.regime || "—"}）。`,
        readEn: `VIX ${fmtNum(vix.vix, 2)} / VIX3M ${fmtNum(vix.vix3m, 2)}, R ${ratioDisplay} (${vix.regime_en || "—"}).`,
        whyZh: "期限倒挂比单一 VIX 绝对值更能区分“常规回调”和“流动性冲击”。",
        whyEn: "Term-structure inversion separates routine pullbacks from true front-end stress shocks.",
      },
      {
        nameZh: "预期波幅",
        nameEn: "Moves",
        target: "mr-moves",
        titleZh: "用 VIX 反推标普 1 日 / 1 周 / 1 月 ±1σ 波动区间",
        titleEn: "Translate VIX into ±1σ expected SPX move bands",
        lookZh: "按 252 个交易日年化口径换算 1 日、5 日与 21 日隐含正常波幅，用来判断盘中涨跌是在噪音区间内还是超预期异动。",
        lookEn: "Scales VIX by √(days/252) to frame normal 1d/5d/21d noise bands versus genuine tail moves.",
        readZh: moves.horizons?.[1]
          ? `未来 1 周隐含 ±1σ 波幅约 ±${fmtNum(moves.horizons[1].pct, 2)}%（±${fmtNum(moves.horizons[1].points, 1)} 点）。`
          : "当前数据集缺少 VIX 或 SPY 代理价。",
        readEn: moves.horizons?.[1]
          ? `Implied 1-week ±1σ move: ±${fmtNum(moves.horizons[1].pct, 2)}% (±${fmtNum(moves.horizons[1].points, 1)} pts).`
          : "VIX or SPY proxy unavailable in active dataset.",
        whyZh: "在 VIX=20 时大盘单日波动 ±1.2% 仍属统计常态，提前算好区间能显著减少盘中误判。",
        whyEn: "Knowing the implied 1-sigma band prevents overreacting to statistically routine daily swings.",
      },
      {
        nameZh: "宽度Gamma",
        nameEn: "Breadth",
        target: "mr-breadth",
        titleZh: "核对指数上涨是普涨还是少数权重股硬撑",
        titleEn: "Verify broad participation and dealer Gamma regime",
        lookZh: "观察 SPX 与 NDX 站上 50/200 日均线的成分股比例；正 Gamma 往往收敛波动，负 Gamma 会放大单日趋势延伸。",
        lookEn: "Compare SPX/NDX % above SMA50 & SMA200; positive Gamma dampens swings while negative Gamma amplifies directional moves.",
        readZh: `SPX>50D ${fmtNum(breadth.spx_above_sma50_pct, 1)}%，NDX>50D ${fmtNum(breadth.ndx_above_sma50_pct, 1)}%。`,
        readEn: `SPX>50D ${fmtNum(breadth.spx_above_sma50_pct, 1)}%, NDX>50D ${fmtNum(breadth.ndx_above_sma50_pct, 1)}%.`,
        whyZh: "指数创新高但宽度跌破 40% 往往预示内部已经分化，需要收紧高贝塔持仓。",
        whyEn: "Index highs paired with narrow breadth (<40%) often precede broader drawdowns.",
      },
      {
        nameZh: "跨市场",
        nameEn: "Cross-Mkt",
        target: "mr-cross",
        titleZh: "跟踪原油、美元（5D/20D）、商品与长端美债利率",
        titleEn: "Monitor crude, DXY 5D/20D, commodities & Treasury yields",
        lookZh: "美元急升叠加 10Y 美债利率上行通常会收紧全球金融条件，重点看 DXY 的 5 日与 20 日动量变化及下方 SPY 均线偏离度。",
        lookEn: "Rapid DXY surges paired with rising 10Y yields tighten financial conditions; pair this with SPY moving-average distances below.",
        readZh: `DXY ${fmtNum(cross.dxy, 2)}（5D ${fmtSigned(cross.dxy_5d_pct, 2, "%")} / 20D ${fmtSigned(cross.dxy_20d_pct, 2, "%")}），10Y ${fmtNum(cross.dgs10, 2)}%。`,
        readEn: `DXY ${fmtNum(cross.dxy, 2)} (5D ${fmtSigned(cross.dxy_5d_pct, 2, "%")} / 20D ${fmtSigned(cross.dxy_20d_pct, 2, "%")}), 10Y ${fmtNum(cross.dgs10, 2)}%.`,
        whyZh: "跨市场因子往往比股票指数本身更早反映通胀再抬头或金融条件收紧。",
        whyEn: "Rates, oil, and the dollar frequently signal tightening conditions before equities react.",
      },
      {
        nameZh: "信用利差",
        nameEn: "Credit",
        target: "mr-credit",
        titleZh: "核对信用利差和利率波动",
        titleEn: "Check credit spreads and rate volatility",
        lookZh: "状态按高收益债利差（HY OAS）划分。低于 400 bp 为平稳，400 至不足 550 bp 需关注，达到 550 bp 进入警戒。",
        lookEn: "The badge tracks high-yield spreads. HY OAS below 400 bp is calm, 400 to under 550 bp is watch, and 550 bp or more is alert.",
        readZh: creditReading,
        readEn: creditReading,
        whyZh: "将高收益债与投资级债（IG）的利差一起看，再对照 MOVE 衡量的美债波动和 NFCI 反映的金融条件。",
        whyEn: "Compare high-yield and investment-grade spreads alongside Treasury volatility (MOVE) and broader financial conditions (NFCI).",
      },
      {
        nameZh: "板块轮动",
        nameEn: "Sector Rotation",
        target: "mr-sectors",
        titleZh: "哪些板块跑赢了 SPY？",
        titleEn: "Which sectors outperformed SPY?",
        lookZh: "切换 5D、20D 和 60D，按超额收益重新排序。绿色条向右表示跑赢 SPY，红色条向左表示跑输。",
        lookEn: "Switch between 5D, 20D and 60D to rank sectors by excess return. Green bars to the right beat SPY. Coral bars to the left lagged.",
        readZh: `当前有 ${sectors.length} 个板块 ETF，缺失的收益率以破折号表示。`,
        readEn: `${sectors.length} sector ETFs loaded. A dash marks a missing return.`,
        whyZh: "表格列出各期收益。最后一列减去了同期 SPY 的收益，可区分板块相对强弱和市场整体涨跌。",
        whyEn: "The table shows each ETF’s return. The last column subtracts SPY’s return over the selected period to show relative strength.",
      },
    ],
  });

  nodes.push(guidedMr);
  root.replaceChildren(...nodes);
}

function liquidityMetrics(rows) {
  return el("div", { class: "lq-overview lq-kpis" }, ...rows.map(([name, value, tone]) =>
    el("div", { class: "lq-tile", "data-tone": tone }, el("strong", {}, name), el("b", {}, value))));
}

function fundingPanel(funding) {
  const { sofr_pct, effr_pct, iorb_pct, sofr_effr_bp, srf_usage_b } = funding;
  const series = funding.series || [];
  const tone = sofr_effr_bp == null ? "muted" : sofr_effr_bp > 0 ? "watch" : "calm";
  const count = el("small", { "aria-live": "polite" });
  const plot = el("div", { class: "oss-svg-box lq-spread" });
  function draw() {
    const points = series.slice(-state.liquidityFundingWindow);
    count.textContent = pick(`${points.length} 个交易日`, points.length === 1 ? "1 session" : `${points.length} sessions`);
    plot.replaceChildren(svgAreaLineChart(points, { valueKey: "sofr_effr_bp", height: 190, zeroLine: true }));
  }
  draw();
  return el("section", { class: "lq-panel", "data-guide-target": "lq-funding" },
    el("h2", {}, pick("融资压力与回购利差", "Funding & Repo Stress")),
    liquidityMetrics([
      ["SOFR", fmtNum(sofr_pct, 2, "%")],
      ["EFFR", fmtNum(effr_pct, 2, "%")],
      ["IORB", fmtNum(iorb_pct, 2, "%")],
      ["SOFR − EFFR", fmtSigned(sofr_effr_bp, 1, " bp"), tone],
      [pick("SRF 用量", "SRF Usage"), srf_usage_b == null ? "—" : `$${fmtNum(srf_usage_b, 1)}B`],
    ]),
    el("div", { class: "lq-row" },
      el("h3", {}, "SOFR − EFFR (bp) · ", count),
      riskPeriods(pick("回购利差窗口", "Repo spread window"), [20, 60, 120], "liquidityFundingWindow", draw)),
    plot,
    el("p", { class: "lq-muted" },
      series.length ? pick("蓝色虚线为 0 bp。", "The dashed blue line marks 0 bp. ") : null,
      pick("利差 ≤ 0 bp 为平稳，> 0 bp 需观察。", "Calm at or below zero, watch above zero.")));
}

function settlementPanel(settlements, asOf) {
  const start = Date.parse(asOf);
  const body = el("div", { "aria-live": "polite" });
  function draw() {
    // Both endpoints are ISO calendar dates, so day boundaries are UTC throughout.
    const end = start + state.liquiditySettlementHorizon * 86400000;
    const rows = settlements.filter(row => {
      const date = Date.parse(row.date);
      return date >= start && date <= end;
    });
    if (!rows.length) {
      body.replaceChildren(el("p", { class: "lq-muted" }, pick("所选期限内暂无结算记录。", "No settlements in this horizon.")));
      return;
    }
    // A partial column cannot supply a reliable total.
    const sum = key => rows.every(row => Number.isFinite(row[key]))
      ? rows.reduce((total, row) => total + row[key], 0) : null;
    const net = sum("net_settlement_b");
    const head = [pick("日期", "Date"), pick("品种", "Security"), pick("发行", "Issuance"),
      pick("到期", "Maturities"), pick("净结算 ($B)", "Net settlement ($B)"), pick("说明", "Note")];
    const table = el("table", { class: "lq-table lq-settlements" },
      el("thead", {}, el("tr", {}, ...head.map(label => el("th", { scope: "col" }, label)))),
      el("tbody", {}, ...rows.map(row => el("tr", {},
        el("td", {}, row.date),
        el("td", {}, row.security_type || "—"),
        el("td", {}, fmtNum(row.gross_issuance_b, 1)),
        el("td", {}, fmtNum(row.maturities_b, 1)),
        el("td", { class: "lq-change" }, fmtSigned(row.net_settlement_b, 1)),
        el("td", {}, pick(row.note_zh || row.note_en, row.note_en || row.note_zh) || "—")))));
    body.replaceChildren(
      liquidityMetrics([
        [pick("发行总额", "Gross issuance"), fmtNum(sum("gross_issuance_b"), 1)],
        [pick("到期总额", "Maturities"), fmtNum(sum("maturities_b"), 1)],
        [pick("累计净结算", "Net settlement"), fmtSigned(net, 1)],
        [pick("净现金影响", "Net cash impact"), fmtSigned(net == null ? null : -net, 1)],
      ]),
      el("p", { class: "lq-muted" }, pick(
        "金额单位为十亿美元。净结算为发行减到期，正值表示市场现金流出。",
        "Amounts in $B. Net settlement equals issuance less maturities. A positive net settlement drains market cash.",
      )),
      el("div", { class: "liquidity-scroll" }, table));
  }
  draw();
  return el("section", { class: "lq-panel", "data-guide-target": "lq-settlements" },
    el("header", { class: "lq-row" },
      el("h2", {}, pick("国债净结算前瞻", "Treasury Settlements Calendar")),
      riskPeriods(pick("结算期限", "Settlement horizon"), [14, 30, 60, 90], "liquiditySettlementHorizon", draw)),
    body);
}

export async function renderLiquidityView(root, gen) {
  document.title = `${tr("nav_liquidity")} · ${tr("brand")}`;
  const { ok, data: doc } = await fetchJson("/api/terminal/liquidity");
  if (gen !== state.renderGeneration) return;

  const sum = doc?.summary;
  const hasSummary = sum && Object.keys(sum).length > 0;
  const weeks = doc?.forward_weeks || [];
  const funding = doc?.funding;
  const hasFunding = funding && (funding.series?.length || Object.values(funding).some(Number.isFinite));
  const balance = doc?.balance_sheet || [];
  const settlements = doc?.settlements || [];
  const rules = doc?.rules || [];
  const lqTabs = [
    ["forward", weeks.length === 8 ? tr("tab_lq_forward") : pick("资金前瞻", `${weeks.length}W Forward`), weeks.length],
    ["funding", tr("tab_lq_funding"), hasFunding],
    ["balance", tr("tab_lq_balance"), balance.length],
    ["settlements", tr("tab_lq_settlements"), settlements.length],
    ["rules", tr("tab_lq_rules"), rules.length],
  ].filter(([, , available]) => available);
  if (!ok || !doc || (!hasSummary && !lqTabs.length)) {
    root.replaceChildren(
      pageBar(tr("nav_liquidity")),
      el("header", { class: "heading" }, el("h1", { class: "page-title" }, tr("nav_liquidity"))),
      el(
        "section",
        { class: "card card-pad onb-empty-cta" },
        el("p", { class: "caption" }, pick("本地数据目录尚未同步 liquidity.json；运行 slopberg sync --data-dir ./local/data --liquidity 即可免密钥拉取纽约联储 + 财政部 + FRED 完整五标签流动性监控与八周前瞻。", "No local liquidity.json found yet; run `slopberg sync --data-dir ./local/data --liquidity` to fetch free official NY Fed, US Treasury & FRED liquidity datasets.")),
        el("button", { type: "button", class: "btn btn-small", onclick: () => state.onNavigate && state.onNavigate("onboarding/macro_liquidity") }, pick("前往接入向导一键同步流动性 →", "Sync liquidity in Setup Guide →")),
      ),
    );
    return;
  }

  const anchors = doc.anchors || {};
  const targets = anchors.targets || [];
  const hasCalculator = weeks.length > 0 && targets.length > 0 && Number.isFinite(anchors.tga_start_b);
  if (!lqTabs.some(([key]) => key === state.liquidityTab)) {
    state.liquidityTab = lqTabs[0]?.[0] ?? null;
  }

  const activateTab = (key) => {
    state.liquidityTab = key;
    drawPanel();
    // Keep the selected button in view when the sticky tab strip scrolls horizontally.
    root.querySelector(".lq-tabs")?.querySelector('[aria-pressed="true"]')?.focus?.();
  };

  const drawPanel = () => {
    const panel = el("div", { class: "macro-stack liquidity-panel" });
    panel.appendChild(
      el(
        "header",
        { class: "heading lq-heading" },
        el(
          "div",
          { class: "headcopy" },
          el(
            "h1",
            { class: "page-title" },
            tr("nav_liquidity"),
            hasSummary ? el("span", { class: "lq-regime", "data-tone": sum.regime || "watch" }, pick(sum.regime_label_zh, sum.regime_label_en)) : null,
          ),
          el("p", { class: "name-line" }, `${pick("截止", "As of")} ${doc.as_of || "—"} · ${pick("数据源", "Source")}: ${doc.source}`),
        ),
        createGuideTrigger("guide-liquidity"),
      ),
    );

    if (hasSummary) {
      // Top assessment card + 4 liquidity metrics (dynamic ON RRP & SOFR thresholds)
      const rrpLow = sum.on_rrp_b != null && Number(sum.on_rrp_b) < 50;
      const sofrPos = sum.sofr_effr_bp != null && Number(sum.sofr_effr_bp) > 0;
      panel.appendChild(
        el(
          "section",
          { class: "lq-assessment", "data-guide-target": "lq-overview" },
          el("h2", {}, pick("近期流动性综述", "Liquidity Assessment")),
          el("p", {}, pick(sum.headline_zh, sum.headline_en)),
          el(
            "div",
            { class: "lq-overview" },
            el(
              "div",
              { class: "lq-tile", "data-tone": sum.on_rrp_b == null ? "muted" : (rrpLow ? "watch" : "calm") },
              el("strong", {}, "ON RRP"),
              el("b", {}, sum.on_rrp_b != null ? `$${fmtNum(sum.on_rrp_b, 1)}B` : "—"),
              el("small", {}, sum.on_rrp_b == null ? "—" : (rrpLow ? pick("缓冲低于 $50B", "Below $50B buffer") : pick("缓冲充裕（≥$50B）", "Ample cushion (≥$50B)"))),
            ),
            el("div", { class: "lq-tile", "data-tone": "calm" }, el("strong", {}, "TGA"), el("b", {}, sum.tga_b != null ? `$${fmtNum(sum.tga_b, 1)}B` : "—"), el("small", {}, pick("财政部一般账户", "Treasury General Account"))),
            el("div", { class: "lq-tile", "data-tone": "calm" }, el("strong", {}, pick("银行准备金", "Bank Reserves")), el("b", {}, sum.reserves_b != null ? `$${fmtNum(sum.reserves_b, 1)}B` : "—"), el("small", {}, "H.4.1")),
            el("div", { class: "lq-tile", "data-tone": sum.sofr_effr_bp == null ? "muted" : (sofrPos ? "watch" : "calm") }, el("strong", {}, "SOFR − EFFR"), el("b", {}, sum.sofr_effr_bp != null ? `${fmtSigned(sum.sofr_effr_bp, 1)} bp` : "—"), el("small", {}, pick("非季末回购利差", "Repo Funding Spread"))),
          ),
        ),
      );
    }

    if (lqTabs.length) {
      // Sticky liquidity tabs
      panel.appendChild(
        el(
          "div",
          { class: "lq-tabs", role: "group", "aria-label": tr("nav_liquidity"), "data-guide-target": "lq-tabs" },
          ...lqTabs.map(([k, lbl]) =>
            el(
              "button",
              {
                type: "button",
                "aria-pressed": state.liquidityTab === k ? "true" : "false",
                onclick: () => activateTab(k),
              },
              lbl,
            ),
          ),
        ),
      );
    }

    const selIdx = Math.max(0, Math.min(weeks.length - 1, state.liquidityWeekIdx));
    if (state.liquidityTab === "forward") {
      const w = weeks[selIdx];
      const dates = [w.start_date, w.end_date].filter(Boolean).join(" – ");
      const scKey = state.liquidityScenario;
      const scName = scKey === "tight" ? pick("偏紧", "Tight") : scKey === "loose" ? pick("偏松", "Loose") : pick("基准", "Base");
      const scVal = scKey === "tight" ? w.tight_b : scKey === "loose" ? w.loose_b : w.base_b;
      const scCum = scKey === "tight" ? w.cum_tight_b : scKey === "loose" ? w.cum_loose_b : w.cum_base_b;

      const cumChk = el("input", {
        type: "checkbox",
        onchange: (e) => {
          state.liquidityShowCum = e.target.checked;
          drawPanel();
        },
      });
      cumChk.checked = state.liquidityShowCum;

      const valField = scKey === "tight" ? "tight_b" : scKey === "loose" ? "loose_b" : "base_b";
      const validScWeeks = weeks.filter((wk) => wk[valField] != null && Number.isFinite(Number(wk[valField])));
      const dynDrain = validScWeeks.length ? validScWeeks.reduce((a, b) => (Number(b[valField]) < Number(a[valField]) ? b : a)) : null;
      const dynRelease = validScWeeks.length ? validScWeeks.reduce((a, b) => (Number(b[valField]) > Number(a[valField]) ? b : a)) : null;

      panel.appendChild(
        el(
          "section",
          { class: "lq-panel lw-panel", "data-guide-target": "lq-forward" },
          el("h2", {}, pick(`未来 ${weeks.length} 周 · 财政对准备金的影响`, `${weeks.length}-Week Treasury Impact on Bank Reserves`)),
          el(
            "div",
            { class: "lq-buttons" },
            el(
              "div",
              { class: "macro-filters" },
              ...[["tight", pick("偏紧", "Tight")], ["base", pick("基准", "Base")], ["loose", pick("偏松", "Loose")]].map(([sc, lbl]) =>
                el(
                  "button",
                  {
                    type: "button",
                    "aria-pressed": scKey === sc ? "true" : "false",
                    onclick: () => {
                      state.liquidityScenario = sc;
                      drawPanel();
                    },
                  },
                  lbl,
                ),
              ),
            ),
            el("label", {}, cumChk, pick("累计线", "Cumulative")),
          ),
          el("p", { class: "lw-key" }, pick("银行视角 · ＋释放 / −回笼 · 竖线为偏紧至偏松情景范围 · 单位 B（十亿美元）", "Bank perspective: + Release / − Drain · Whiskers show tight-to-loose range ($B)")),
          el(
            "div",
            { class: "oss-svg-box" },
            svgLiquidityForward(weeks, {
              scenario: scKey,
              showCum: state.liquidityShowCum,
              selectedIdx: selIdx,
              onSelect: (idx) => {
                state.liquidityWeekIdx = idx;
                drawPanel();
              },
            }),
          ),
          el(
            "div",
            { class: "lw-parts" },
            el("span", {}, `${pick("最强回笼", "Max Drain")}: `, el("strong", { class: "lq-negative" }, dynDrain ? `${dynDrain.week} ${fmtSigned(dynDrain[valField], 1)}B` : "—")),
            el("span", {}, `${pick("最大释放", "Max Release")}: `, el("strong", { class: "lq-positive" }, dynRelease ? `${dynRelease.week} ${fmtSigned(dynRelease[valField], 1)}B` : "—")),
          ),
          el(
            "div",
            { class: "lw-read" },
            el("strong", {}, `${w.week}${dates ? `（${dates}）` : ""} · ${scName}`),
            el(
              "p",
              {},
              `${pick("当周影响", "Weekly")} `,
              el("strong", { class: (scVal ?? 0) >= 0 ? "lq-positive" : "lq-negative" }, scVal != null ? `${fmtSigned(scVal, 2)}B` : "—"),
              ` · ${pick("自起点累计", "Cumulative")} `,
              el("strong", { class: (scCum ?? 0) >= 0 ? "lq-positive" : "lq-negative" }, scCum != null ? `${fmtSigned(scCum, 2)}B` : "—"),
            ),
            el("p", { class: "lq-muted" }, `${pick("税支影响", "Tax/Spend")} ${w.tax_spend_b != null ? `${fmtSigned(w.tax_spend_b, 1)}B` : "—"} · ${pick("债务净影响", "Debt Net")} ${w.debt_net_b != null ? `${fmtSigned(w.debt_net_b, 1)}B` : "—"} · ${pick("情景区间", "Range")} ${w.tight_b != null ? `${fmtSigned(w.tight_b, 1)}B` : "—"} ${pick("至", "to")} ${w.loose_b != null ? `${fmtSigned(w.loose_b, 1)}B` : "—"}`),
            el("p", {}, pick(w.note, w.note_en || w.note)),
          ),
        ),
      );

      // Interactive client-side Reserve Scenario Calculator (persisted in state across redraws/locale switches)
      if (hasCalculator) {
        const goalSel = el(
          "select",
          {},
          ...targets.map((t) => el("option", { value: t.value_b }, `${pick(t.label, t.label_en || t.label)} · $${t.value_b}B`)),
        );
        if (state.liquidityCalcGoal !== null && targets.some((t) => String(t.value_b) === String(state.liquidityCalcGoal))) {
          goalSel.value = String(state.liquidityCalcGoal);
        }
        const assetsInp = el("input", { type: "number", step: "5", value: state.liquidityCalcAssets ?? "0" });
        const otherInp = el("input", { type: "number", step: "5", value: state.liquidityCalcOther ?? "0" });
        const calcOut = el("output", {});

        const recalc = () => {
          state.liquidityCalcGoal = goalSel.value;
          state.liquidityCalcAssets = assetsInp.value;
          state.liquidityCalcOther = otherInp.value;
          const tgaDelta = Number(goalSel.value) - Number(anchors.tga_start_b);
          const assetDelta = Number(assetsInp.value) || 0;
          const otherDelta = Number(otherInp.value) || 0;
          const resDelta = assetDelta - tgaDelta - otherDelta;
          calcOut.textContent = `=> ${pick("预计准备金净变化", "Projected Reserve Change")}: ${fmtSigned(resDelta, 1)}B (${pick("TGA 变化", "TGA Δ")} ${fmtSigned(tgaDelta, 1)}B)`;
        };
        goalSel.addEventListener("change", recalc);
        assetsInp.addEventListener("input", recalc);
        otherInp.addEventListener("input", recalc);
        recalc();

        panel.appendChild(
          el(
            "section",
            { class: "lq-panel lf-case", "data-guide-target": "lq-calc" },
            el("h2", {}, pick("准备金情景试算器", "Interactive Reserve Scenario Calculator")),
            el("p", { class: "lq-muted" }, `${pick("以当前 TGA", "Starting TGA")} $${fmtNum(anchors.tga_start_b, 1)}B ${pick("为起点，测算余额变化对银行准备金的净影响。", "as baseline.")}`),
            el(
              "div",
              { class: "lf-fields" },
              el("label", {}, pick("财政 TGA 目标假设", "Target TGA"), goalSel),
              el("label", {}, pick("联储总资产变化（B）", "Fed Assets Δ ($B)"), assetsInp),
              el("label", {}, pick("其他负债/ON RRP 变化（B）", "Other Liabilities Δ ($B)"), otherInp),
            ),
            el("div", { class: "lq-expression" }, pick("预计准备金变化 = 联储总资产变化 − TGA 变化 − 其他负债变化", "ΔReserves = ΔFedAssets − ΔTGA − ΔOtherLiabilities"), " ", calcOut),
          ),
        );
      }
    }

    if (state.liquidityTab === "funding") panel.appendChild(fundingPanel(funding));

    if (state.liquidityTab === "balance") {
      panel.appendChild(
        el(
          "section",
          { class: "lq-panel", "data-guide-target": "lq-balance" },
          el("h2", {}, pick("美联储 H.4.1 资产负债表与准备金拆解", "Fed H.4.1 Balance Sheet & Reserves")),
          el(
            "table",
            { class: "lq-table" },
            el("thead", {}, el("tr", {}, el("th", {}, pick("科目", "Item")), el("th", {}, pick("余额 ($B)", "Balance ($B)")), el("th", {}, pick("周变动 ($B)", "WoW ($B)")))),
            el(
              "tbody",
              {},
              ...balance.map((row) =>
                el("tr", { class: row.role === "measured" ? "lq-measured" : "" }, el("td", {}, pick(row.item_zh, row.item_en)), el("td", {}, fmtNum(row.level_b, 1)), el("td", { class: "lq-change" }, fmtSigned(row.wow_b, 1))),
              ),
            ),
          ),
        ),
      );
    }

    if (state.liquidityTab === "settlements") panel.appendChild(settlementPanel(settlements, doc.as_of));

    if (state.liquidityTab === "rules") {
      panel.appendChild(
        el(
          "section",
          { class: "lq-panel", "data-guide-target": "lq-rules" },
          el("h2", {}, pick("流动性预警规则", "Liquidity Monitoring Rules")),
          el(
            "div",
            { class: "liquidity-rules" },
            ...rules.map((r) =>
              el(
                "article",
                { class: "liquidity-rule" },
                el("div", { class: "liquidity-row" }, el("span", { class: `liquidity-badge liquidity-${r.status}` }, r.status.toUpperCase()), el("strong", {}, pick(r.label_zh, r.label_en || r.label_zh)), el("b", {}, r.value)),
                el("p", {}, pick(r.detail_zh, r.detail_en || r.detail_zh)),
              ),
            ),
          ),
        ),
      );
    }

    const guidedLq = wrapWithGuide(panel, {
      storageKey: "liquidity",
      cardId: "guide-liquidity",
      labelZh: "流动性引导",
      labelEn: "Liquidity Guide",
      activeTab: state.liquidityTab,
      activateTab,
      steps: [
        hasSummary && {
          nameZh: "核心缓冲",
          nameEn: "Buffers",
          target: "lq-overview",
          titleZh: "先看 ON RRP 缓冲垫、TGA 与回购利差",
          titleEn: "Check ON RRP buffer, TGA & SOFR−EFFR spread",
          lookZh: "当 ON RRP 低于 $50B 后，财政发债与缴税不再由逆回购吸收，会更直接抽走银行准备金并推高 SOFR−EFFR 回购利差。",
          lookEn: "Once ON RRP falls under $50B, Treasury issuance and tax receipts drain bank reserves directly and lift SOFR−EFFR.",
          readZh: `ON RRP $${fmtNum(sum.on_rrp_b, 1)}B · TGA $${fmtNum(sum.tga_b, 1)}B · 准备金 $${fmtNum(sum.reserves_b, 1)}B · SOFR−EFFR ${fmtSigned(sum.sofr_effr_bp, 1)}bp。`,
          readEn: `ON RRP $${fmtNum(sum.on_rrp_b, 1)}B · TGA $${fmtNum(sum.tga_b, 1)}B · Reserves $${fmtNum(sum.reserves_b, 1)}B · SOFR−EFFR ${fmtSigned(sum.sofr_effr_bp, 1)}bp.`,
          whyZh: "银行准备金是风险资产估值的底层美元水龙头，缓冲垫变薄时日历上的缴税周更容易引发短线抽水。",
          whyEn: "Bank reserves underpin market liquidity; thin RRP cushions make tax and auction weeks bite harder.",
        },
        weeks.length > 0 && {
          nameZh: "资金前瞻",
          nameEn: `${weeks.length}W Chart`,
          tab: "forward",
          target: "lq-forward",
          titleZh: "点选各周柱子与情景，定位最强回笼与释放周",
          titleEn: "Select a week and scenario to compare drains and releases",
          lookZh: "绿色柱为财政净释放（准备金增加），红色柱为回笼（抽水），竖须为偏紧至偏松区间，琥珀折线为累计净影响；点击任意一周查看税支与债务拆解。",
          lookEn: "Green bars = reserve release, red = drain, whiskers = tight-to-loose range, amber line = cumulative impact. Click any week for details.",
          readZh: `已载入未来 ${weeks.length} 周路径，当前选中 ${weeks[selIdx].week}。`,
          readEn: `${weeks.length}-week forward path loaded. Selected ${weeks[selIdx].week}.`,
          whyZh: "提前 2–6 周看到税期回笼或月初大额支出释放，有助于安排加减仓节奏。",
          whyEn: "Seeing tax drains and start-of-month disbursements weeks ahead helps pace entries and risk trims.",
        },
        hasCalculator && {
          nameZh: "试算器",
          nameEn: "Calculator",
          tab: "forward",
          target: "lq-calc",
          titleZh: "用准备金试算器测算 TGA 目标变化冲击",
          titleEn: "Stress-test reserve shifts with the TGA calculator",
          lookZh: "基于联储资产负债表恒等式 Δ准备金 = Δ联储总资产 − ΔTGA − Δ其他负债，自由调整 TGA 目标与缩表幅度即时测算净变化。",
          lookEn: "Uses ΔReserves = ΔFedAssets − ΔTGA − ΔOtherLiabilities to test custom TGA targets and runoff assumptions live.",
          readZh: `当前试算起点 TGA 为 $${fmtNum(anchors.tga_start_b, 1)}B。`,
          readEn: `Calculator baseline TGA is $${fmtNum(anchors.tga_start_b, 1)}B.`,
          whyZh: "把宏观叙事落到可复算的恒等式上，避免凭感觉猜流动性松紧。",
          whyEn: "Grounding liquidity narratives in the accounting identity replaces guesswork with verifiable math.",
        },
        hasFunding && {
          nameZh: "融资压力",
          nameEn: "Funding",
          tab: "funding",
          target: "lq-funding",
          titleZh: "回购利差是否持续高于零？",
          titleEn: "Is the repo spread staying above zero?",
          lookZh: "切换 20D、60D 和 120D，比较 SOFR 与 EFFR 的利差走势，并核对 SRF 用量。",
          lookEn: "Switch between 20D, 60D and 120D to compare SOFR with EFFR. Check SRF usage alongside the spread.",
          readZh: `已载入 ${funding.series?.length || 0} 个利差观测值。`,
          readEn: `${funding.series?.length || 0} spread observations loaded.`,
        },
        balance.length > 0 && {
          nameZh: "资产负债表",
          nameEn: "Balance",
          tab: "balance",
          target: "lq-balance",
          titleZh: "核对美联储 H.4.1 各科目的周度变化",
          titleEn: "Review weekly changes in the Fed balance sheet",
          lookZh: "比较各科目的余额与周变动，找出影响准备金的主要因素。",
          lookEn: "Compare levels and weekly changes to identify the main drivers of reserve balances.",
          readZh: `已载入 ${balance.length} 项 H.4.1 科目。`,
          readEn: `${balance.length} H.4.1 items loaded.`,
          whyZh: "周度 H.4.1 能验证前瞻模型是否兑现，并及时发现准备金超预期下滑。",
          whyEn: "Weekly H.4.1 releases verify whether projected drains materialized into bank reserves.",
        },
        settlements.length > 0 && {
          nameZh: "结算前瞻",
          nameEn: "Settlements",
          tab: "settlements",
          target: "lq-settlements",
          titleZh: "哪些结算日的现金影响最大？",
          titleEn: "Which settlement dates move the most cash?",
          lookZh: "切换前瞻期限，对比发行额与到期额。净结算为正时，市场现金流出。",
          lookEn: "Change the horizon to compare issuance with maturities. A positive net settlement takes cash out of the market.",
          readZh: `已载入 ${settlements.length} 条国债结算记录。`,
          readEn: `${settlements.length} Treasury settlement records loaded.`,
        },
        rules.length > 0 && {
          nameZh: "规则提醒",
          nameEn: "Rules",
          tab: "rules",
          target: "lq-rules",
          titleZh: "核对流动性预警规则",
          titleEn: "Review liquidity alerts",
          lookZh: "逐条核对规则的状态、当前读数与说明，确认哪些指标需要跟踪。",
          lookEn: "Check each rule’s status, reading and explanation to see which indicators need attention.",
          readZh: `已载入 ${rules.length} 条规则。`,
          readEn: `${rules.length} monitoring rules loaded.`,
        },
      ].filter(Boolean),
    });

    root.replaceChildren(pageBar(tr("nav_liquidity")), guidedLq);
  };

  drawPanel();
}

function macroOptions(label, options, selected, onSelect) {
  const buttons = options.map(([value, text]) => el("button", {
    type: "button", "aria-pressed": String(selected === value),
    onclick: (event) => {
      for (const button of buttons) button.setAttribute("aria-pressed", String(button === event.currentTarget));
      onSelect(value);
    },
  }, text));
  return el("div", { class: "macro-filters", role: "group", "aria-label": label }, ...buttons);
}

function macroFact(label, value, highlight = false) {
  return el("div", {}, el("dt", {}, label), el("dd", { class: highlight ? "macro-key-value" : null }, value ?? "—"));
}

function monthNumber(date) {
  return Number(date.slice(0, 4)) * 12 + Number(date.slice(5, 7));
}

function macroChanges(points, mode, isRate) {
  if (mode === "raw") return points;
  const byMonth = mode === "yoy" ? new Map(points.map(p => [monthNumber(p.date), p.value])) : null;
  return points.map(({ date, value }, i) => {
    const prev = byMonth ? byMonth.get(monthNumber(date) - 12) : points[i - 1]?.value;
    if (!Number.isFinite(value) || !Number.isFinite(prev) || (!isRate && prev <= 0)) {
      return { date, value: null };
    }
    const change = isRate ? value - prev : (value / prev - 1) * 100;
    return { date, value: Number.isFinite(change) ? change : null };
  });
}

function openMacroHistory(item, history) {
  const points = history?.length ? history : (item.date && Number.isFinite(item.value) ? [item] : []);
  const isRate = ["%", "pp", "percent", "percentage_points"].includes(item.unit || points.at(-1)?.unit)
    || /^DGS\d/.test(item.series_id) || ["T10Y2Y", "UNRATE", "CPI_YOY"].includes(item.series_id);
  const output = el("div", { "aria-live": "polite" });
  let months = 0;
  let mode = "raw";

  function draw() {
    // Compare against the full history before trimming to the visible months.
    const transformed = macroChanges(points, mode, isRate);
    const last = transformed.at(-1);
    const cutoff = months && last ? monthNumber(last.date) - months : null;
    const visible = cutoff == null ? transformed : transformed.filter(p => monthNumber(p.date) > cutoff);
    const values = visible.map(p => p.value).filter(Number.isFinite);
    const unit = mode === "raw" ? item.unit || "" : isRate ? " pp" : "%";
    const format = value => fmtNum(value, 2, unit);
    output.replaceChildren(
      el("dl", { class: "macro-stats" },
        macroFact(`${pick("最新值", "Latest")} · ${last?.date || "—"}`, format(last?.value), true),
        macroFact(pick("最低", "Min"), values.length ? format(Math.min(...values)) : null),
        macroFact(pick("最高", "Max"), values.length ? format(Math.max(...values)) : null)),
      el("div", { class: "oss-svg-box" }, svgAreaLineChart(visible, { height: 220, zeroLine: mode !== "raw" })),
    );
    if (mode !== "raw") {
      output.appendChild(el("small", {}, isRate
        ? pick("利率和利差按百分点（pp）显示变化。", "Rate and spread changes are in percentage points (pp).")
        : pick("缺少可比值或基数非正时不计算涨幅。", "Changes require a positive comparison value.")));
    }
  }

  const controls = el("div", { class: "macro-sheet-bar" },
    macroOptions(pick("时间范围", "Range"), [[12, "1Y"], [36, "3Y"], [60, "5Y"], [0, pick("全部", "All")]],
      months, value => { months = value; draw(); }),
    macroOptions(pick("数据变换", "Transform"), [
      ["raw", pick("原始值", "Raw")], ["yoy", pick("同比 YoY%", "YoY%")], ["mom", pick("环比 MoM%", "MoM%")],
    ], mode, value => { mode = value; draw(); }));
  draw();
  const name = pick(item.label_zh, item.label_en);
  openSheet(name && name !== item.series_id ? `${item.series_id} · ${name}` : item.series_id,
    el("div", { class: "macro-sheet" }, controls, output));
}

function eventSchedule(ev) {
  if (!ev.time_et) return ev.scheduled_date_et;
  const time = /\bET$/i.test(ev.time_et) ? ev.time_et : `${ev.time_et} ET`;
  return `${ev.scheduled_date_et} ${time}`;
}

function openMacroEvent(ev, histMap) {
  const released = ev.status === "released_complete";
  const status = released ? pick("已公布", "Released") : pick("待公布", "Awaiting release");
  const reaction = released && ev.rates_reaction_bp;
  const summary = pick(ev.summary_zh, ev.summary_en) || ev.summary_zh || ev.summary_en;
  const history = ev.series_id && histMap[ev.series_id];
  const yieldMoves = [["2Y", reaction?.dgs2_bp], ["10Y", reaction?.dgs10_bp]]
    .filter(([, value]) => Number.isFinite(value));
  openSheet(`${pick("事件详情", "Event Detail")} · ${pick(ev.name_zh, ev.name_en)}`,
    el("div", { class: "macro-sheet macro-event-sheet" },
      el("div", { class: "macro-event-badges" },
        el("span", { class: "macro-tag" }, `Tier-${ev.tier}`),
        el("span", { class: "macro-soft" }, status)),
      el("dl", { class: "macro-facts" },
        macroFact(pick("公布时间", "Scheduled"), eventSchedule(ev)),
        macroFact(pick("参考期", "Reference period"), ev.reference_period || "—")),
      el("dl", { class: "macro-stats" },
        macroFact(pick("前值", "Prior"), ev.prior),
        macroFact(pick("市场预期", "Consensus"), ev.consensus, !released),
        released ? macroFact(pick("实际", "Actual"), ev.actual, true) : null,
        released ? macroFact(pick("预期差", "Surprise"), ev.surprise) : null,
        released ? macroFact(pick("修正", "Revision"), ev.revision) : null),
      yieldMoves.length ? el("section", {},
        el("h3", {}, pick("公布后美债收益率变动", "Post-release Treasury yield reaction")),
        el("dl", { class: "macro-facts" }, ...yieldMoves.map(([tenor, value]) =>
          macroFact(tenor, fmtSigned(value, 2, " bp"))))) : null,
      summary ? el("p", { class: "macro-insight" }, summary) : null,
      Array.isArray(history) && history.length ? el("section", {},
        el("h3", {}, ev.series_id),
        el("div", { class: "oss-svg-box" }, svgAreaLineChart(history))) : null));
}

function openFomcMinutesSheet(fm) {
  if (!fm) return;
  const stanceLabel = pick(fm.overall_label_zh || fm.overall_stance, fm.overall_label_en || fm.overall_stance);
  const stanceCls = fm.overall_stance === "hawkish" || fm.overall_stance === "leaning_hawkish"
    ? "oss-pill oss-pill-bad"
    : fm.overall_stance === "dovish" || fm.overall_stance === "leaning_dovish"
      ? "oss-pill oss-pill-ok"
      : "oss-pill oss-pill-muted";
  const vote = fm.vote || {};
  const highlights = pick(fm.highlights_zh, fm.highlights_en) || [];
  const dims = fm.dimensions || [];
  const deltas = fm.delta_vs_statement || [];

  openSheet(
    pick(`FOMC 会议纪要深度解读 · ${fm.meeting_date}`, `FOMC Minutes Deep Dive · ${fm.meeting_date}`),
    el(
      "div",
      { class: "macro-sheet" },
      el(
        "div",
        { class: "macro-minutes-meta" },
        el("span", { class: stanceCls }, stanceLabel),
        el("span", { class: "caption" }, `${pick("会议日期", "Meeting")} ${fm.meeting_date} · ${pick("公布日期", "Released")} ${fm.release_date || "—"}`),
        fm.source_url
          ? el("a", { class: "btn btn-small", href: fm.source_url, target: "_blank", rel: "noopener noreferrer" }, pick("联储纪要原文 ↗", "Fed Official Text ↗"))
          : null,
      ),
      el(
        "div",
        { class: "macro-minutes-vote" },
        el("strong", {}, `${pick("票决与异议", "Formal Vote")} · ${pick(vote.summary_zh, vote.summary_en)}`),
        vote.excerpt
          ? el("details", {}, el("summary", {}, pick("查看英文原句", "Verbatim excerpt")), el("blockquote", {}, vote.excerpt))
          : null,
      ),
      highlights.length
        ? el(
            "section",
            {},
            el("h3", {}, pick("核心要点", "Key Highlights")),
            el("ul", { class: "macro-minutes-list" }, ...highlights.map((h) => el("li", {}, h))),
          )
        : null,
      dims.length
        ? el(
            "section",
            {},
            el("h3", {}, pick("四维结构化拆解", "Four-Dimension Breakdown")),
            el(
              "div",
              { class: "macro-minutes-grid" },
              ...dims.map((d) => {
                const dCls = d.stance === "hawkish" || d.stance === "leaning_hawkish"
                  ? "oss-pill oss-pill-warn"
                  : d.stance === "dovish" || d.stance === "leaning_dovish"
                    ? "oss-pill oss-pill-ok"
                    : "oss-pill oss-pill-muted";
                return el(
                  "article",
                  { class: "macro-minutes-dim" },
                  el(
                    "div",
                    { class: "macro-minutes-dim-head" },
                    el("strong", {}, pick(d.label_zh, d.label_en)),
                    el("span", { class: dCls }, pick(d.stance_label_zh, d.stance_label_en)),
                  ),
                  el(
                    "p",
                    { class: "caption" },
                    `${pick("共识广度", "Breadth")} · ${pick(d.breadth, d.breadth_en)} · ${d.has_dissent ? pick("有分歧信号", "Split cues") : pick("未见分歧信号", "No split cues")}`,
                  ),
                  el("p", {}, pick(d.summary_zh, d.summary_en)),
                  d.excerpts?.length
                    ? el(
                        "details",
                        {},
                        el("summary", {}, pick("查看英文原句", "Verbatim excerpts")),
                        ...d.excerpts.map((ex) =>
                          el("div", { class: "macro-minutes-quote" }, ex.section ? el("small", { class: "caption" }, ex.section) : null, el("p", {}, ex.text)),
                        ),
                      )
                    : null,
                );
              }),
            ),
          )
        : null,
      deltas.length
        ? el(
            "section",
            {},
            el("h3", {}, pick("相对书面声明的增量变化", "Incremental Delta vs Written Statement")),
            el(
              "ul",
              { class: "macro-minutes-list" },
              ...deltas.map((dl) =>
                el("li", {}, el("strong", {}, `[${pick(dl.label_zh, dl.label_en)}] `), pick(dl.summary_zh, dl.summary_en)),
              ),
            ),
          )
        : null,
    ),
  );
}

export async function renderMacroView(root, gen) {
  document.title = `${tr("nav_macro")} · ${tr("brand")}`;
  const { ok, data: doc } = await fetchJson("/api/terminal/macro");
  if (gen !== state.renderGeneration) return;

  if (!ok || !doc) {
    root.replaceChildren(pageBar(tr("nav_macro")), el("section", { class: "card card-pad" }, el("p", { class: "macro-warn" }, tr("unavailable"))));
    return;
  }

  const histMap = doc.series_history || {};
  function eventButton(ev, heading, empty) {
    if (!ev) {
      return el("section", { class: "card macro-section" },
        el("h2", {}, heading), el("p", { class: "macro-empty" }, empty));
    }
    const released = ev.status === "released_complete";
    const name = pick(ev.name_zh, ev.name_en);
    const onOpen = () => {
      if (released && ev.family === "fomc_minutes" && doc.fomc_minutes && doc.fomc_minutes.meeting_date === ev.reference_period) {
        openFomcMinutesSheet(doc.fomc_minutes);
      } else {
        openMacroEvent(ev, histMap);
      }
    };
    return el("button", {
      type: "button", "aria-haspopup": "dialog", onclick: onOpen,
      class: heading ? "card macro-section macro-event" : "macro-row macro-event",
    },
      heading ? el("span", { class: "macro-event-heading" }, heading) : null,
      heading ? el("strong", { class: "macro-title" }, name)
        : el("span", {}, el("span", { class: "macro-tag" }, `Tier-${ev.tier}`), " ", el("strong", {}, name)),
      el("span", { class: "macro-time" }, `${eventSchedule(ev)} · ${pick("参考期", "Ref")} ${ev.reference_period || "—"}`),
      heading && released
        ? el("strong", { class: "macro-actual" }, ev.actual ?? "—")
        : el("span", { class: "macro-facts" },
          el("span", {}, el("small", {}, pick("前值", "Prior")), ev.prior ?? "—"),
          ev.consensus ? el("span", {}, el("small", {}, pick("市场预期", "Consensus")), ev.consensus) : null,
          released ? el("span", {}, el("small", {}, pick("实际", "Actual")), ev.actual ?? "—") : null));
  }

  const drawMacro = () => {
    const stack = el("div", { class: "macro-page macro-stack" });
    stack.appendChild(
      el(
        "header",
        { class: "heading" },
        el("div", { class: "headcopy" }, el("h1", { class: "page-title" }, tr("nav_macro")), el("p", { class: "name-line" }, `${pick("截止", "As of")} ${doc.as_of || "—"}`)),
        createGuideTrigger("guide-macro"),
      ),
    );

    // Top 4 overview tiles
    stack.appendChild(
      el(
        "section",
        { class: "card macro-overview", "data-guide-target": "mc-pulse" },
        el("h2", {}, pick("宏观核心脉搏", "Macro Pulse")),
        el(
          "div",
          { class: "macro-overview-grid" },
          ...(doc.overview_tiles || []).map((t) =>
            el("article", { class: "macro-overview-tile", "data-tone": t.tone || "calm" }, el("span", {}, pick(t.label_zh, t.label_en)), el("strong", {}, pick(t.value, t.value_en || t.value)), el("small", {}, pick(t.detail, t.detail_en || t.detail))),
          ),
        ),
      ),
    );

    // Hero cards: Next Tier-1 & Latest Tier-1
    const nextT1 = doc.hero?.next_tier1;
    const latestT1 = doc.hero?.latest_tier1;
    if (nextT1 || latestT1) {
      stack.appendChild(
        el(
          "div",
          { class: "macro-hero", "data-guide-target": "mc-hero" },
          eventButton(nextT1, pick("下一场重磅发布", "Next Tier-1 Release"), pick("暂无排期事件", "No upcoming Tier-1 event")),
          eventButton(latestT1, pick("最新 Tier-1 结果", "Latest Tier-1 Result"), pick("暂无已公布结果", "No recent Tier-1 result")),
        ),
      );
    }

    // Grouped indicators with click-to-chart sheet
    (doc.groups || []).forEach((grp, gIdx) => {
      stack.appendChild(
        el(
          "section",
          { class: "card macro-section", "data-guide-target": gIdx === 0 ? "mc-groups" : null },
          el("h2", {}, pick(grp.title_zh, grp.title_en)),
          el(
            "div",
            { class: "macro-pinned-grid" },
            ...(grp.items || []).map((item) =>
              el(
                "button",
                {
                  type: "button",
                  class: "macro-pin-card",
                  "aria-haspopup": "dialog",
                  onclick: () => openMacroHistory(item, histMap[item.series_id]),
                },
                el("div", { class: "macro-pin-top" }, el("span", {}, item.series_id), el("small", {}, item.date || "—")),
                el("div", { class: "macro-pin-title" }, pick(item.label_zh, item.label_en)),
                el("div", { class: "macro-pin-val" }, item.value != null ? `${fmtNum(item.value, 2)}${item.unit || ""}` : "—"),
                el("div", { class: "macro-pin-cta" }, histMap[item.series_id]?.length ? pick("点击查看走势图 ↗", "View chart ↗") : pick("最新观测", "Latest")),
              ),
            ),
          ),
        ),
      );
    });

    // Macro Calendar with Tier & Status filters
    const allCal = doc.calendar || [];
    const filteredCal = allCal.filter((ev) => {
      if (state.macroCalTier === "t1" && ev.tier !== 1) return false;
      if (state.macroCalStatus === "upcoming" && ev.status !== "awaiting_release") return false;
      if (state.macroCalStatus === "released" && ev.status !== "released_complete") return false;
      return true;
    });
    stack.appendChild(
      el(
        "section",
        { class: "card macro-section", "data-guide-target": "mc-calendar" },
        el("h2", {}, pick("宏观日历", "Macro Calendar")),
        el(
          "div",
          { class: "macro-controls" },
          macroOptions(pick("重要程度", "Tier"), [["all", pick("全部", "All")], ["t1", pick("仅 Tier-1", "Tier-1 Only")]],
            state.macroCalTier, value => { state.macroCalTier = value; drawMacro(); }),
          macroOptions(pick("发布状态", "Release status"), [
            ["upcoming", pick("即将公布", "Upcoming")], ["released", pick("近期已公布", "Released")], ["all", pick("全部日期", "All Dates")],
          ], state.macroCalStatus, value => { state.macroCalStatus = value; drawMacro(); }),
        ),
        filteredCal.length
          ? el("div", {}, ...filteredCal.map(ev => eventButton(ev)))
          : allCal.length === 0
            ? el(
                "div",
                { class: "onb-empty-cta" },
                el("p", { class: "macro-empty" }, pick("本地数据目录尚未同步 macro_calendar.json（运行 slopberg sync --macro-calendar 即可免密钥拉取 BLS / BEA / 美联储官网日历与纪要）。", "No macro_calendar.json found yet. Run `slopberg sync --macro-calendar` to fetch free official BLS/BEA/Fed schedules & FOMC Minutes.")),
                el("button", {
                  type: "button",
                  class: "btn btn-small",
                  onclick: () => state.onNavigate && state.onNavigate("onboarding/macro_liquidity"),
                }, pick("前往接入向导同步宏观日历 →", "Sync macro calendar in Setup Guide →")),
              )
            : el("p", { class: "macro-empty" }, pick("当前筛选条件下暂无日历事件。", "No matching calendar events.")),
      ),
    );

    // Latest FOMC Minutes deterministic 4D summary card
    if (doc.fomc_minutes?.dimensions?.length) {
      const fm = doc.fomc_minutes;
      const fmStanceCls = fm.overall_stance === "hawkish" || fm.overall_stance === "leaning_hawkish"
        ? "oss-pill oss-pill-bad"
        : fm.overall_stance === "dovish" || fm.overall_stance === "leaning_dovish"
          ? "oss-pill oss-pill-ok"
          : "oss-pill oss-pill-muted";
      const fmHighlights = (pick(fm.highlights_zh, fm.highlights_en) || []).slice(0, 3);
      stack.appendChild(
        el(
          "section",
          { class: "card macro-section", "data-guide-target": "mc-minutes" },
          el(
            "div",
            { class: "macro-minutes-meta" },
            el("h2", {}, `${pick("最新 FOMC 会议纪要", "Latest FOMC Minutes")} · ${fm.meeting_date}`),
            el("span", { class: fmStanceCls }, pick(fm.overall_label_zh, fm.overall_label_en)),
            el("span", { class: "caption" }, `${pick("公布", "Released")} ${fm.release_date || "—"}`),
          ),
          el("p", { class: "caption" }, pick(fm.vote?.summary_zh, fm.vote?.summary_en)),
          fmHighlights.length ? el("ul", { class: "macro-minutes-list" }, ...fmHighlights.map((h) => el("li", {}, h))) : null,
          el(
            "div",
            { class: "macro-minutes-actions" },
            el("button", { type: "button", class: "btn btn-small primary", "aria-haspopup": "dialog", onclick: () => openFomcMinutesSheet(fm) }, pick("查看四维深度解读 →", "Open 4D Deep Dive →")),
            fm.source_url
              ? el("a", { class: "btn btn-small", href: fm.source_url, target: "_blank", rel: "noopener noreferrer" }, pick("联储纪要原文 ↗", "Fed Official Text ↗"))
              : null,
          ),
        ),
      );
    }

    // FOMC Statement Paragraph Diff
    if (doc.fomc_diff?.paragraphs?.length) {
      stack.appendChild(
        el(
          "section",
          { class: "card macro-section" },
          el("h2", {}, `${pick("FOMC 声明段落对比", "FOMC Statement Diff")} (${doc.fomc_diff.prev_meeting} → ${doc.fomc_diff.curr_meeting})`),
          ...doc.fomc_diff.paragraphs.map((p) => {
            const cls = p.status === "added" ? "oss-diff-add" : p.status === "removed" ? "oss-diff-del" : "oss-diff-eq";
            const prefix = p.status === "added" ? "+ " : p.status === "removed" ? "− " : "  ";
            return el("p", { class: cls }, prefix + p.text);
          }),
        ),
      );
    }

    const sahm = doc.sahm_rule || {};
    const guidedMc = wrapWithGuide(stack, {
      storageKey: "macro",
      cardId: "guide-macro",
      labelZh: "宏观监控引导",
      labelEn: "Macro Guide",
      steps: [
        {
          nameZh: "核心脉搏",
          nameEn: "Pulse",
          target: "mc-pulse",
          titleZh: "四格速览美债曲线、通胀、就业与萨姆法则",
          titleEn: "Scan rates, inflation, labor & causal Sahm Rule",
          lookZh: "把利率（10Y/2Y/2s10s）、通胀（CPI）、就业（失业率与因果计算的萨姆法则）及下一场重磅事件浓缩成一屏。",
          lookEn: "Condenses Treasury curve, CPI, unemployment with causal Sahm Rule, and the next Tier-1 catalyst into 4 tiles.",
          readZh: sahm.status === "available"
            ? `萨姆指标实算为 ${fmtSigned(sahm.value_pp, 2, "pp")}（阈值 0.50pp）。`
            : `失业率观测 ${sahm.observations || 0} 期（满 14 个月自动计算萨姆指标）。`,
          readEn: sahm.status === "available"
            ? `Causal Sahm Rule reads ${fmtSigned(sahm.value_pp, 2, "pp")} (threshold 0.50pp).`
            : `${sahm.observations || 0} UNRATE months loaded (Sahm Rule unlocks at 14+ months).`,
          whyZh: "萨姆法则在 3 个月平均失业率较过去 12 个月低点抬升 ≥0.50pp 时历史上高度预警衰退。",
          whyEn: "Historically, a ≥0.50pp rise in the 3-month unemployment average above its 12-month low signals recession risk.",
        },
        {
          nameZh: "重磅事件",
          nameEn: "Tier-1",
          target: nextT1 || latestT1 ? "mc-hero" : "mc-calendar",
          titleZh: "紧盯下一场与最近一场 Tier-1 催化",
          titleEn: "Track the next and latest Tier-1 macro catalysts",
          lookZh: "按时间先后自动选出最近一场待公布的 CPI / 非农 / FOMC 决议，避免在大事件前夜盲目重仓赌方向。",
          lookEn: "Chronologically surfaces the nearest upcoming and most recently released CPI, NFP, or FOMC decision.",
          readZh: nextT1 ? `下一场：${nextT1.name_zh}（${nextT1.scheduled_date_et} ${nextT1.time_et}）。` : "当前暂无即将公布的 Tier-1 排期。",
          readEn: nextT1 ? `Next: ${nextT1.name_en} (${nextT1.scheduled_date_et} ${nextT1.time_et}).` : "No upcoming Tier-1 release scheduled.",
          whyZh: "Tier-1 数据公布常伴随长端美债和隐含波动率跳空，先看日历再定交易窗口。",
          whyEn: "Tier-1 prints routinely gap Treasury yields and implied volatility; align trade timing accordingly.",
        },
        {
          nameZh: "走势弹窗",
          nameEn: "Charts",
          target: "mc-groups",
          titleZh: "点击任意宏观卡片弹出历史走势图",
          titleEn: "Click any indicator card to open its history chart",
          lookZh: "选择近一年、三年、五年或全部历史，切换原始值、同比和环比。利率和利差用百分点（pp）显示变化。",
          lookEn: "Choose 1Y, 3Y, 5Y or all history. Compare raw values with annual or monthly changes. Rates and spreads use percentage points.",
          readZh: `当前共加载 ${Object.keys(histMap).length} 条可绘制历史序列。`,
          readEn: `${Object.keys(histMap).length} plottable historical macro series loaded.`,
          whyZh: "宏观交易重在边际拐点与趋势斜率，而不仅是单个绝对值。",
          whyEn: "Markets price rate-of-change inflections and slopes far more than static levels.",
        },
        {
          nameZh: "日历Diff",
          nameEn: "Calendar",
          target: "mc-calendar",
          titleZh: "筛选宏观日历并逐段核对 FOMC 声明措辞变化",
          titleEn: "Filter the calendar & inspect FOMC statement diffs",
          lookZh: "按重要程度和发布状态筛选。点击日历行或重磅事件卡片，查看市场预期、已公布的结果和关联走势。",
          lookEn: "Filter by tier and status. Open a calendar row or Tier-1 card for consensus, released figures and linked history.",
          readZh: `日历共 ${allCal.length} 条事件${doc.fomc_diff ? `，含 FOMC ${doc.fomc_diff.prev_meeting} → ${doc.fomc_diff.curr_meeting} 声明对比` : ""}。`,
          readEn: `${allCal.length} calendar events${doc.fomc_diff ? `, plus FOMC ${doc.fomc_diff.prev_meeting} → ${doc.fomc_diff.curr_meeting} diff` : ""}.`,
          whyZh: "联储政策转向往往先从一两个形容词的删改开始，段落对比能一眼抓出措辞增量。",
          whyEn: "Fed pivots almost always appear first as subtle wording edits inside the written statement.",
        },
      ],
    });

    root.replaceChildren(pageBar(tr("nav_macro")), guidedMc);
  };

  drawMacro();
}

export async function renderLiveView(root, gen) {
  document.title = `${tr("nav_live")} · ${tr("brand")}`;
  const { ok, data: doc } = await fetchJson("/api/terminal/live");
  if (gen !== state.renderGeneration) return;

  const sessions = (ok && doc && doc.sessions) || [];
  if (!sessions.length) {
    root.replaceChildren(
      pageBar(tr("nav_live")),
      el("header", { class: "heading" }, el("h1", { class: "page-title" }, tr("nav_live"))),
      el(
        "section",
        { class: "card card-pad onb-empty-cta" },
        el("p", { class: "caption" }, pick("本地目录暂未加载 live_sessions.json；使用 --provider demo 可查看 FOMC 发布会鹰鸽温度计与双语逐字稿演示。", "No local live_sessions.json loaded; run --provider demo for the FOMC live monitor showcase.")),
        el("button", { type: "button", class: "btn btn-small", onclick: () => state.onNavigate && state.onNavigate("onboarding/macro_liquidity") }, pick("查看接入向导 →", "Open Setup Guide →")),
      ),
    );
    return;
  }

  state.liveSessionIdx = Math.max(0, Math.min(sessions.length - 1, state.liveSessionIdx || 0));
  const STANCE = {
    hawkish: { zh: "偏鹰", en: "Hawkish", cls: "is-hawk" },
    dovish: { zh: "偏鸽", en: "Dovish", cls: "is-dove" },
    two_sided: { zh: "双向", en: "Two-Sided", cls: "is-two" },
    neutral: { zh: "中性", en: "Neutral", cls: "is-neutral" },
  };
  const TOPICS = {
    all: { zh: "全部主题", en: "All Topics" },
    rates_path: { zh: "利率路径", en: "Rates Path" },
    inflation: { zh: "通胀", en: "Inflation" },
    labor: { zh: "就业", en: "Labor" },
    balance_sheet: { zh: "缩表/流动性", en: "Balance Sheet" },
  };
  const fmtOffset = (s) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;

  function filterGroup(key, label, options) {
    return el(
      "div",
      { class: "macro-filters", role: "group", "aria-label": label },
      ...Object.entries(options).map(([value, labels]) =>
        el(
          "button",
          {
            type: "button",
            "aria-pressed": String(state[key] === value),
            onclick: () => {
              state[key] = value;
              drawLive();
            },
          },
          pick(labels.zh, labels.en),
        ),
      ),
    );
  }

  function sessionCard(title, note) {
    if (!note) return null;
    const zh = note.zh || note.text_zh || note.summary_zh;
    const en = note.en || note.text_en || note.summary_en;
    const text = typeof note === "string" ? note : pick(zh || en, en || zh);
    return text ? el("section", { class: "card card-pad live-note" }, el("h2", {}, title), el("p", {}, text)) : null;
  }

  const drawLive = () => {
    const sess = sessions[state.liveSessionIdx] || sessions[0];
    const stats = sess.stats || {};
    const signals = (sess.signals || []).filter((s) =>
      (state.liveTopic === "all" || s.topic === state.liveTopic) &&
      (state.liveStance === "all" || s.stance === state.liveStance),
    );
    const segments = sess.segments || [];

    const enChk = el("input", {
      type: "checkbox",
      onchange: (e) => {
        state.liveShowEn = e.target.checked;
        drawLive();
      },
    });
    enChk.checked = state.liveShowEn;

    const page = el("div", { class: "live-board" });
    page.appendChild(
      el(
        "header",
        { class: "heading" },
        el("div", { class: "headcopy" }, el("h1", { class: "page-title" }, tr("nav_live")), el("p", { class: "name-line" }, pick(sess.title_zh, sess.title_en))),
        createGuideTrigger("guide-live"),
      ),
    );

    if (sessions.length > 1) {
      page.appendChild(
        el(
          "div",
          { class: "live-session-tabs" },
          ...sessions.map((s, i) =>
            el(
              "button",
              {
                type: "button",
                class: `live-session-pill ${i === state.liveSessionIdx ? "active" : ""}`,
                onclick: () => {
                  state.liveSessionIdx = i;
                  drawLive();
                },
              },
              pick(s.title_zh, s.title_en),
            ),
          ),
        ),
      );
    }

    // Hawk-Dove Thermometer card (explicit null check on net_score)
    const hasNetScore = stats.net_score != null && Number.isFinite(Number(stats.net_score));
    page.appendChild(
      el(
        "section",
        { class: "card live-status-card", "data-guide-target": "lv-meter" },
        el(
          "div",
          { class: "live-status-top" },
          el(
            "div",
            { class: "live-status-title-row" },
            el("span", { class: `live-state-pill ${sess.status === "live" ? "is-live" : "is-done"}` }, sess.status === "live" ? pick("直播采集中", "LIVE") : pick("归档复盘", "ARCHIVED")),
            el("h2", {}, pick("实时鹰鸽温度计（仅计入主讲人表态）", "Real-Time Hawk-Dove Meter (Speaker Only)")),
          ),
          el("span", { class: "oss-pill" }, `${pick("净分", "Net")} ${hasNetScore ? fmtSigned(stats.net_score, 0) : "—"}`),
        ),
        hasNetScore
          ? el("div", { class: "oss-svg-box" }, svgHawkDoveMeter(stats.net_score))
          : el("p", { class: "caption" }, pick("暂无主讲人评分数据。", "No speaker stance score available.")),
      ),
    );

    const baseline = sessionCard(pick("14:00 书面声明基线", "14:00 Written Statement Baseline"), sess.statement_baseline);
    if (baseline) page.appendChild(baseline);

    // Policy signals panel
    page.appendChild(
      el(
        "section",
        { class: "card card-pad", "data-guide-target": "lv-signals" },
        el(
          "div",
          { class: "oss-toolbar" },
          el("h2", {}, pick("关键政策信号流", "Policy Signal Feed")),
          filterGroup("liveTopic", pick("主题", "Topic"), TOPICS),
          filterGroup("liveStance", pick("立场", "Stance"), {
            all: { zh: "全部立场", en: "All Stances" },
            hawkish: STANCE.hawkish,
            dovish: STANCE.dovish,
            two_sided: STANCE.two_sided,
          }),
        ),
        signals.length === 0
          ? el("p", { class: "caption", role: "status" }, pick("当前主题和立场下暂无匹配的信号。", "No signals match this topic and stance."))
          : null,
        ...signals.map((sig) => {
          const st = STANCE[sig.stance] || STANCE.neutral;
          const tp = TOPICS[sig.topic] || { zh: sig.topic, en: sig.topic };
          return el(
            "article",
            { class: `live-sig ${st.cls}` },
            el(
              "div",
              { class: "live-sig-head" },
              el("span", { class: `live-stance-pill ${st.cls}` }, `${pick(st.zh, st.en)}${sig.score != null ? ` ${fmtSigned(sig.score, 0)}` : ""}`),
              el("span", { class: "live-topic-tag" }, pick(tp.zh, tp.en)),
              el("time", { class: "live-time" }, fmtOffset(sig.offset_s || 0)),
            ),
            el("p", { class: "live-sig-zh" }, pick(sig.summary_zh, sig.summary_en)),
            sig.delta_vs_statement ? el("p", { class: "live-sig-delta" }, el("strong", {}, "Δ "), pick(sig.delta_vs_statement, sig.delta_vs_statement_en || sig.delta_vs_statement)) : null,
            sig.quote_en ? el("blockquote", { class: "live-sig-quote" }, `“${sig.quote_en}”`) : null,
          );
        }),
      ),
    );

    const recap = sessionCard(pick("会后总评", "Post-Meeting Recap"), sess.recap);
    if (recap) page.appendChild(recap);

    // Bilingual transcript stream
    page.appendChild(
      el(
        "section",
        { class: "card card-pad", "data-guide-target": "lv-transcript" },
        el(
          "div",
          { class: "oss-toolbar" },
          el("h2", {}, pick("双语逐字稿流", "Bilingual Transcript Stream")),
          el("label", { class: "rail-check" }, enChk, pick("显示英文原文", "Show English original")),
        ),
        ...segments.map((seg) => {
          const isChair = seg.speaker === "chair";
          const cls = isChair ? "is-chair" : "is-reporter";
          return el(
            "article",
            { class: `live-seg ${cls}` },
            el("div", { class: "live-seg-meta" }, el("span", { class: `live-speaker-tag ${cls}` }, pick(seg.speaker_label || seg.speaker, seg.speaker_label_en || seg.speaker)), el("time", { class: "live-time" }, fmtOffset(seg.offset_s || 0))),
            seg.text_zh ? el("p", { class: "live-seg-zh" }, seg.text_zh) : null,
            state.liveShowEn && seg.text_en ? el("p", { class: "live-seg-en is-sub" }, seg.text_en) : null,
          );
        }),
      ),
    );

    const guidedLv = wrapWithGuide(page, {
      storageKey: "live",
      cardId: "guide-live",
      labelZh: "联储直播引导",
      labelEn: "Fed Live Guide",
      steps: [
        {
          nameZh: "鹰鸽温度",
          nameEn: "Meter",
          target: "lv-meter",
          titleZh: "实时看主讲人鹰鸽净分，过滤记者提问噪音",
          titleEn: "Track speaker-only Hawk-Dove net score",
          lookZh: "温度计区间从 -10（强偏鸽）到 +10（强偏鹰），只计入联储主席/官员表态，不把记者诱导性问题算进得分。",
          lookEn: "Thermometer runs from -10 (Dovish) to +10 (Hawkish) counting only policymaker remarks, never reporter questions.",
          readZh: `当前场次净分 ${hasNetScore ? fmtSigned(stats.net_score, 0) : "—"}（偏鹰 ${stats.hawkish ?? 0} / 偏鸽 ${stats.dovish ?? 0} / 双向 ${stats.two_sided ?? 0}）。`,
          readEn: `Session net score ${hasNetScore ? fmtSigned(stats.net_score, 0) : "—"} (${stats.hawkish ?? 0} hawkish / ${stats.dovish ?? 0} dovish / ${stats.two_sided ?? 0} two-sided).`,
          whyZh: "发布会常因记者连续追问显得情绪化，只给主讲人打分能还原真实政策倾向。",
          whyEn: "Scoring only the speaker removes leading-question bias during volatile Q&A.",
        },
        {
          nameZh: "政策信号",
          nameEn: "Signals",
          target: "lv-signals",
          titleZh: "按利率、通胀、就业与缩表主题拆看增量表态",
          titleEn: "Filter policy signals by rates, inflation, labor & balance sheet",
          lookZh: "按主题和立场筛选信号，对照书面声明和英文原话，查看发布会上的措辞变化。",
          lookEn: "Filter by topic and stance. Compare each quote with the written statement to see what changed.",
          readZh: `当前筛选条件下共 ${signals.length} 条政策信号。`,
          readEn: `${signals.length} policy signals match the current filters.`,
          whyZh: "市场真正在意的是问答环节相对 14:00 书面声明的“增量变化（Δ）”。",
          whyEn: "Markets reprice on incremental deltas between Q&A remarks and the 2:00 PM written statement.",
        },
        {
          nameZh: "双语原稿",
          nameEn: "Transcript",
          target: "lv-transcript",
          titleZh: "对照中英文逐字稿核实每一句关键措辞",
          titleEn: "Cross-check bilingual transcript turns verbatim",
          lookZh: "蓝色左侧边为联储主席发言，灰色为记者提问；勾选右上角「显示英文原文」可随时对照英文原句。",
          lookEn: "Chair turns and reporter Q&A are visually separated; toggle 'Show English original' to verify exact phrasing.",
          readZh: `本场共归档 ${segments.length} 段双语逐字稿。`,
          readEn: `${segments.length} bilingual transcript segments archived in this session.`,
          whyZh: "归档后的双语原稿方便会后复盘，避免被二手快讯断章取义。",
          whyEn: "Reviewing verbatim turns avoids misleading second-hand headline summaries.",
        },
      ],
    });

    root.replaceChildren(pageBar(tr("nav_live")), guidedLv);
  };

  drawLive();
}

export async function renderHealthView(root, gen) {
  document.title = `${tr("nav_health")} · ${tr("brand")}`;
  const { ok, data: env } = await fetchJson("/api/health");
  if (gen !== state.renderGeneration) return;

  const nodes = [pageBar(tr("nav_health"))];
  if (!ok || !env) {
    nodes.push(el("section", { class: "card card-pad" }, el("p", { class: "macro-warn" }, tr("unavailable"))));
    root.replaceChildren(...nodes);
    return;
  }

  const d = env.data || {};
  const datasets = Object.values(d.datasets || {});
  const engines = d.signals?.engines || [];

  nodes.push(
    el("header", { class: "heading" }, el("div", { class: "headcopy" }, el("h1", { class: "page-title" }, tr("nav_health")), el("p", { class: "name-line" }, `provider: ${d.provider_id || "—"} · privacy: ${env.privacy_mode}`))),
    el(
      "section",
      { class: "card card-pad" },
      el("h2", {}, pick("本地数据集健康状态", "Dataset Health")),
      el(
        "div",
        { class: "mr-table-scroll" },
        el(
          "table",
          {},
          el("thead", {}, el("tr", {}, el("th", {}, pick("数据集", "Dataset")), el("th", {}, pick("状态", "Status")), el("th", {}, pick("原因代码", "Reason")), el("th", {}, pick("截止", "As Of")), el("th", {}, pick("记录数", "Records")), el("th", {}, pick("说明", "Detail")))),
          el(
            "tbody",
            {},
            ...datasets.map((ds) =>
              el(
                "tr",
                {},
                el("th", { scope: "row" }, ds.dataset),
                el("td", {}, el("span", { class: ds.status === "ready" ? "oss-pill oss-pill-ok" : "oss-pill oss-pill-warn" }, ds.status)),
                el("td", {}, ds.reason_code),
                el("td", {}, ds.as_of || "—"),
                el("td", {}, ds.record_count ?? 0),
                el("td", {}, ds.detail || ""),
              ),
            ),
          ),
        ),
      ),
    ),
    el(
      "section",
      { class: "card card-pad" },
      el("h2", {}, pick("已注册的买卖信号引擎插件", "Registered Signal Engine Plugins")),
      el(
        "div",
        { class: "mr-table-scroll" },
        el(
          "table",
          {},
          el("thead", {}, el("tr", {}, el("th", {}, "Engine ID"), el("th", {}, pick("版本", "Version")), el("th", {}, pick("方向", "Sides")), el("th", {}, pick("最少 K 线", "Min Bars")), el("th", {}, pick("加载方式", "Source")))),
          el(
            "tbody",
            {},
            ...engines.map((e) =>
              el("tr", {}, el("th", { scope: "row" }, e.engine_id), el("td", {}, e.version), el("td", {}, (e.sides || []).join(", ")), el("td", {}, e.min_bars), el("td", {}, e.source || "builtin")),
            ),
          ),
        ),
      ),
    ),
  );

  root.replaceChildren(...nodes);
}
