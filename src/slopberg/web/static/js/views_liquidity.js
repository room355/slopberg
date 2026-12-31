import {
  el,
  fetchJson,
  fmtNum,
  fmtSigned,
  pageBar,
  pick,
  state,
  tr,
} from "./core.js";
import {
  svgAreaLineChart,
  svgFundingMultiChart,
  svgLiquidityForward,
  svgMiniReserveBars,
} from "./charts.js";
import { createGuideTrigger, wrapWithGuide } from "./guide.js";

const md = (iso) => (typeof iso === "string" && iso.length >= 10 ? iso.slice(5, 10) : (iso || "—"));
const fmtB = (val, signed = false, digits = 1) => {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  const n = Number(val);
  if (signed) return `${fmtSigned(n, digits)}B`;
  return `$${fmtNum(n, digits)}B`;
};
const fmtPathBp = (v) => {
  if (!Number.isFinite(Number(v))) return "—";
  const n = Number(v);
  return Math.abs(n - Math.round(n)) < 1e-6 ? (n > 0 ? `+${Math.round(n)}` : String(Math.round(n))) : fmtSigned(n, 1);
};
const fmtBpShort = (val, signed = true) => {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  const n = Number(val);
  const num = Math.abs(n - Math.round(n)) < 1e-6 ? (signed && n > 0 ? `+${Math.round(n)}` : String(Math.round(n))) : (signed ? fmtSigned(n, 1) : fmtNum(n, 1));
  return `${num} bp`;
};
const fmtBp = (val, signed = true) => {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return "—";
  const n = Number(val);
  return signed ? `${fmtSigned(n, 1)} bp` : `${fmtNum(n, 1)} bp`;
};
const fmtRate = (val) => (val === null || val === undefined || !Number.isFinite(Number(val)) ? "—" : `${fmtNum(val, 2)}%`);
const pairRow = (label, value, toneCls = null) => el(
  "div",
  { class: "lq-pair" },
  el("span", {}, label),
  el("span", { class: toneCls }, value ?? "—"),
);
const toneCls = (val, invert = false) => {
  if (!Number.isFinite(val) || val === 0) return null;
  const pos = invert ? val < 0 : val > 0;
  return pos ? "lq-positive" : "lq-negative";
};

function lqFilterGroup(label, options, selected, onSelect) {
  const buttons = options.map(([value, text]) => el("button", {
    type: "button",
    "aria-pressed": String(selected === value),
    onclick: (ev) => {
      for (const b of buttons) b.setAttribute("aria-pressed", String(b === ev.currentTarget));
      onSelect(value);
    },
  }, text));
  return el("div", { class: "macro-filters", role: "group", "aria-label": label }, ...buttons);
}

function lqTable(headers, bodyRows, tableClass = "lq-table") {
  return el(
    "div",
    { class: "liquidity-scroll" },
    el(
      "table",
      { class: tableClass },
      el("thead", {}, el("tr", {}, ...headers.map(h => el("th", { scope: "col" }, h)))),
      el("tbody", {}, ...bodyRows.map(r => {
        if (Array.isArray(r)) return el("tr", {}, ...r.map(cell => el("td", {}, cell)));
        return r;
      })),
    ),
  );
}

function liquidityMetrics(rows) {
  return el("div", { class: "lq-overview lq-kpis" }, ...rows.map(([name, value, tone]) =>
    el("div", { class: "lq-tile", "data-tone": tone }, el("strong", {}, name), el("b", {}, value))));
}

/* ---------- Top 4-Week Liquidity Overview (1:1 with personal assessment.js) ---------- */

function buildOverview4w(doc, activateTab) {
  const ov = doc.overview_4w;
  const sum = doc.summary || {};
  const rules = doc.rules || [];
  const funding = doc.funding || {};
  const rd = doc.reserves_detail || {};
  const settlements = doc.settlements || [];
  const activeRules = rules.filter(r => r.status === "alert" || r.status === "watch");
  const alertRules = rules.filter(r => r.status === "alert");

  const ft = ov.funding_tile || {};
  const rt = ov.reserves_tile || {};
  const bt = ov.buffer_tile || {};
  const wt = ov.forward_tile || {};

  const tileBtn = (tab, title, tone, dateText, mainText, ...bodyNodes) => el(
    "button",
    {
      type: "button",
      class: "lq-tile",
      "data-tone": tone || "muted",
      "aria-pressed": String(state.liquidityTab === tab),
      onclick: () => activateTab(tab),
    },
    el("span", { class: "lq-row" }, el("strong", {}, `${title} ↓`), el("small", {}, dateText || "—")),
    el("b", {}, mainText),
    ...bodyNodes,
  );
  const subRow = (k, v) => el("span", { class: "lq-row" }, el("span", {}, k), el("span", {}, v));

  const pathStr = (ft.path_bp || []).length
    ? `${ft.path_bp.map(fmtPathBp).join(" → ")} bp`
    : pick("样本不足", "Insufficient");
  const effrCmp = `${fmtBp(ft.effr_prev_bp)} → ${fmtBp(ft.effr_recent_bp)}`;
  const basisCmp = `${fmtBp(ft.basis_prev_bp)} → ${fmtBp(ft.basis_recent_bp)}`;
  const srfCmp = `${fmtB(ft.srf_prev_b, false, 2)} → ${fmtB(ft.srf_recent_b, false, 2)}`;

  const delta4Text = rt.delta4_b != null
    ? `${fmtB(rt.delta4_b, true)}${rt.delta4_pct != null ? `（${fmtSigned(rt.delta4_pct, 2, "%")}）` : ""}`
    : "—";

  const hasAttr = bt.walcl_4w_b != null && bt.tga_4w_b != null && bt.rrp_4w_b != null && bt.residual_4w_b != null;
  const sum4Main = wt.sum4_b != null
    ? `${fmtB(wt.sum4_b, true)} ${wt.sum4_b > 0 ? pick("净释放", "Release") : wt.sum4_b < 0 ? pick("净回笼", "Drain") : pick("收支持平", "Flat")}`
    : pick("下一笔结算", "Next Settlement");

  // Single-day snapshot collapsible
  const nextSettle = settlements.find(s => s.date >= (doc.as_of || "")) || settlements[0];
  const latestWed = (rd.history || []).at(-1);
  const snapshotCard = el(
    "details",
    { class: "lq-detail-snapshot" },
    el("summary", {}, pick("当前单日读数与下一笔结算", "Single-Day Readings & Next Settlement")),
    el("p", {}, pick(sum.headline_zh, sum.headline_en)),
    el(
      "div",
      { class: "lq-metrics" },
      el(
        "button",
        { type: "button", class: "lq-metric", onclick: () => activateTab("funding") },
        el("span", { class: "lq-row" }, el("strong", {}, pick("隔夜融资", "Overnight Funding")), el("time", {}, md(ft.as_of || doc.as_of))),
        el("span", { class: "lq-value" }, el("b", {}, fmtBp(funding.sofr_iorb_bp ?? funding.sofr_effr_bp)), funding.sofr_iorb_bp != null ? "SOFR − IORB" : "SOFR − EFFR"),
        el("span", { class: "lq-caption" }, `EFFR − IORB ${fmtBp(funding.effr_iorb_bp)} · SRF ${fmtB(funding.srf_usage_b, false, 2)}`),
      ),
      el(
        "button",
        { type: "button", class: "lq-metric", onclick: () => activateTab("balance") },
        el("span", { class: "lq-row" }, el("strong", {}, pick("银行准备金", "Bank Reserves")), el("time", {}, md(latestWed?.date || rt.as_of))),
        el("span", { class: "lq-value" }, el("b", {}, fmtB(latestWed?.contribution?.reserves ?? sum.reserves_b, latestWed != null)), latestWed != null ? pick("周变化", "WoW") : "H.4.1"),
        el("span", { class: "lq-caption" }, `ON RRP ${fmtB(bt.rrp_b, false, 1)}（${md(bt.rrp_as_of)}）· TGA ${fmtB(sum.tga_b, false, 1)}`),
      ),
      el(
        "button",
        { type: "button", class: "lq-metric", onclick: () => activateTab("settlements") },
        el("span", { class: "lq-row" }, el("strong", {}, pick("下一笔结算", "Next Settlement")), el("time", {}, md(nextSettle?.date))),
        el("span", { class: "lq-value" }, el("b", {}, nextSettle?.net_settlement_b != null ? fmtB(Math.abs(nextSettle.net_settlement_b), false, 1) : md(nextSettle?.date)),
          nextSettle?.net_settlement_b == null ? pick("待公告", "Pending") : nextSettle.net_settlement_b > 0 ? pick("净回笼", "Net Drain") : pick("净偿还", "Net Paydown")),
        el("span", { class: "lq-caption" }, nextSettle ? `${nextSettle.security_type} · ${pick(nextSettle.note_zh, nextSettle.note_en)}` : pick("暂无结算记录", "No settlements")),
      ),
    ),
  );

  // 6-step collapsible calculation methodology (1:1 with assessment.js:method)
  const methodStep = (title, formula, example, guideText, tab) => el(
    "li",
    {},
    el("button", { type: "button", class: "lq-link", onclick: () => activateTab(tab) }, `${title} ↗`),
    el("div", { class: "lq-expression" }, formula),
    el("div", { class: "lq-instance" }, example),
    el("div", { class: "lq-muted" }, guideText),
  );
  const cWed = latestWed?.contribution || {};
  const wAvg = rd.weekly_avg || {};
  const methodDrawer = el(
    "details",
    { class: "lq-method" },
    el(
      "summary",
      {},
      pick("分析思路与计算公式 ", "Methodology & Formulas "),
      el("span", {}, pick("资金价格 → 压力变化 → 余额归因 → 缓冲 → 结算 → 验证", "Pricing → Diffusion → Attribution → Buffers → Settlements → Verification")),
    ),
    el(
      "ol",
      { class: "lq-steps" },
      methodStep(
        pick("先看资金价格", "1. Check Funding Pricing"),
        pick("利差（bp）=（成交利率 − 同日 IORB）× 100", "Spread (bp) = (Market Rate − Same-Day IORB) × 100"),
        `SOFR ${fmtRate(funding.sofr_pct)} − IORB ${fmtRate(funding.iorb_pct)} = ${fmtBp(funding.sofr_iorb_bp)} · EFFR − IORB = ${fmtBp(funding.effr_iorb_bp)} · P99 − SOFR = ${fmtBp(funding.sofr_tail_bp)}`,
        pick("减去政策基准 IORB 可排除调息影响；P99 与中位数的距离扩大提示高价尾部成交承压。", "Subtracting IORB isolates market funding stress from policy rate changes; widening P99 tail flags localized pressure."),
        "funding",
      ),
      methodStep(
        pick("判断变化和扩散", "2. Check Persistence & Diffusion"),
        pick("近五日中位数 − 前五日中位数，另看常备回购成交", "Recent 5D Median − Prior 5D Median + SRF Usage"),
        `SOFR−IORB: ${pathStr} · EFFR: ${effrCmp} · SRF 5D: ${srfCmp}`,
        pick("回购单独走高先查国债融资；两端同步走高且 SRF 动用增加，说明压力正在向银行端扩散。", "Repo-only moves point to dealer collateral; parallel EFFR and SRF rises indicate broader bank reserve stress."),
        "funding",
      ),
      methodStep(
        pick("拆解资金变化", "3. Decompose Reserve Drivers"),
        pick("三项代理变化 = 联储总资产变化 − TGA 变化 − ON RRP 变化", "3-Factor Proxy Δ = ΔWALCL − ΔTGA − ΔON RRP"),
        latestWed && cWed.proxy != null
          ? `${md(latestWed.prior_date)} → ${md(latestWed.date)}: ${fmtB(cWed.walcl, true)} + (${fmtB(cWed.tga, true)}) + (${fmtB(cWed.rrp, true)}) = ${fmtB(cWed.proxy, true)}`
          : pick("等待共同周三观测齐备。", "Awaiting aligned Wednesday observations."),
        pick("TGA 和 ON RRP 属于联储负债，余额下降向市场释放准备金，余额上升从银行体系回笼准备金。", "TGA and ON RRP are Fed liabilities: declines release reserves into banks while increases drain them."),
        "balance",
      ),
      methodStep(
        pick("核对实际缓冲", "4. Verify Actual Buffers"),
        pick("未解释差额 = 实测准备金变化 − 三项代理变化", "Residual = Measured ΔReserves − 3-Factor Proxy"),
        `${cWed.residual != null ? `${fmtB(cWed.reserves, true)} − (${fmtB(cWed.proxy, true)}) = ${fmtB(cWed.residual, true)}` : "—"} · ${pick("四周均值", "4W Avg")} ${fmtB(wAvg.avg4_b)} (${delta4Text}) · ON RRP ${fmtB(bt.rrp_b, false, 1)}`,
        pick("以实测准备金为准，差额回查流通现钞及其他负债；逆回购低于 $50B 后，财政抽水将更直接消耗准备金。", "Always anchor on measured reserves; below $50B ON RRP, fiscal drains hit bank reserves directly."),
        "balance",
      ),
      methodStep(
        pick("预判下一笔需求", "5. Project Forward Cash Flows"),
        pick("已知本金回笼 = 发行 − 到期 − 已成交买回；准备金影响 ≈ −(税支净收入 + 债务净额)", "Reserve Impact ≈ −(Non-Debt Fiscal Net + Net Debt Settlement)"),
        wt.sum4_b != null
          ? `${pick("未来四周基准", "Next 4W Base")} ${fmtB(wt.sum4_b, true)} · ${pick("八周累计", "8W Cum")} ${fmtB(wt.sum8_b, true)}`
          : pick("结合八周模型与结算日历评估冲击窗口。", "Combine 8W model and settlement schedule."),
        pick("税期预缴与附息债交割叠加常形成回笼峰；月初社保与财政支出拨付形成释放峰。", "Tax dates plus coupon settlements drain reserves; start-of-month disbursements replenish them."),
        "forward",
      ),
      methodStep(
        pick("回到市场验证", "6. Verify Market Transmission"),
        pick("冲击后第 1、3、5 个交易日复核利差、SRF 与美债/美元/NFCI", "Inspect T+1 / T+3 / T+5 Spreads, SRF & Yields/DXY/NFCI"),
        pick(ov.review_condition_zh, ov.review_condition_en),
        pick("若结算后 3–5 日利差回落且 SRF 退潮，属短期交割摩擦；若延续至普通日并伴随美债/美元收紧，需提高警惕。", "If spreads normalize by T+3/T+5, stress was transitory; persistence into regular days warrants escalation."),
        "settlements",
      ),
    ),
  );

  return el(
    "section",
    { class: "lq-assessment", "data-guide-target": "lq-overview", "aria-label": pick("近四周流动性总览", "4-Week Liquidity Overview") },
    el(
      "div",
      { class: "lq-row" },
      el(
        "h2",
        {},
        pick("近四周流动性总览 ", "4-Week Liquidity Overview "),
        el("span", { class: "lq-regime", "data-tone": ov.tone || "calm" }, pick(ov.regime_zh, ov.regime_en)),
      ),
      el(
        "div",
        { class: "lq-buttons" },
        rules.length
          ? el("button", { type: "button", class: "lq-link", onclick: () => activateTab("rules") },
            `${pick("规则提醒", "Rules")} ${activeRules.length}/${rules.length}`)
          : null,
        doc.coverage
          ? el("button", { type: "button", class: "lq-link", onclick: () => activateTab("coverage") },
            pick("数据覆盖 ↗", "Coverage ↗"))
          : null,
      ),
    ),
    el("p", {}, pick(ov.sentence_zh, ov.sentence_en)),
    alertRules.length
      ? el("button", { type: "button", class: "lq-alert", onclick: () => activateTab("rules") },
        `${pick("警戒", "Alert")} · ${alertRules.map(r => pick(r.label_zh, r.label_en)).join("、")}  ${pick("查看触发条件 →", "Inspect thresholds →")}`)
      : null,
    el(
      "div",
      { class: "lq-overview" },
      tileBtn(
        "funding",
        pick("融资价格", "Funding Pricing"),
        ft.tone,
        md(ft.as_of),
        pathStr,
        el("span", {}, `SOFR − IORB · ${pick(ft.path_label_zh, ft.path_label_en)}`),
        subRow("EFFR − IORB", effrCmp),
        subRow(pick("非季末 SOFR − EFFR", "Non-QE SOFR − EFFR"), basisCmp),
        subRow(pick("SRF 五日合计", "SRF 5D Sum"), srfCmp),
      ),
      tileBtn(
        "balance",
        pick("银行准备金", "Bank Reserves"),
        rt.tone,
        md(rt.as_of),
        `${fmtB(rt.avg4_b)} · ${pick("四周均值", "4W Avg")}`,
        subRow(pick("较前四周", "vs Prior 4W"), delta4Text),
        (rt.wow_bars || []).length ? svgMiniReserveBars(rt.wow_bars) : null,
        subRow(rt.cum4_b != null ? pick("四周累计 · 周三实测", "4W Cum · Wed") : pick("连续周三不足四周", "<4 Wed obs"), fmtB(rt.cum4_b, true)),
        subRow(`${pick("最新周变", "Latest WoW")} · ${md(rt.latest_wed_date)}`, fmtB(rt.latest_wed_change_b, true)),
      ),
      tileBtn(
        "balance",
        pick("资金来源与缓冲", "Sources & Buffers"),
        bt.tone,
        bt.span,
        pick(bt.driver_zh, bt.driver_en),
        hasAttr
          ? subRow(pick("资产 / TGA", "Assets / TGA"), `${fmtB(bt.walcl_4w_b, true)} / ${fmtB(bt.tga_4w_b, true)}`)
          : el("span", {}, pick("同期科目不全，暂不拆分", "Incomplete alignment")),
        hasAttr
          ? subRow(pick("逆回购 / 差额", "RRP / Resid"), `${fmtB(bt.rrp_4w_b, true)} / ${fmtB(bt.residual_4w_b, true)}`)
          : null,
        bt.opposed ? el("span", { class: "lq-gold" }, pick("四周内有分歧，以实测为准", "Proxy diverged; rely on measured")) : null,
        subRow(`${pick("合并水位", "Combined")} · ${md(bt.combined_as_of)}`, fmtB(bt.combined_b)),
        subRow(`ON RRP · ${md(bt.rrp_as_of)}`, fmtB(bt.rrp_b, false, 1)),
        el("span", {}, pick(bt.note_zh, bt.note_en)),
      ),
      tileBtn(
        "forward",
        pick("未来四周", "Next 4 Weeks"),
        wt.tone,
        wt.span,
        sum4Main,
        el("span", {}, pick("财政基准情景", "Fiscal Baseline Scenario")),
        subRow(pick("第 1 周", "Week 1"), fmtB(wt.week1_b, true)),
        wt.tightest_week
          ? subRow(`${pick("回笼最多", "Peak Drain")} · ${wt.tightest_week} (${md(wt.tightest_start)})`, fmtB(wt.tightest_b, true))
          : el("span", {}, pick("各周均无净回笼", "No net drain weeks")),
        subRow(pick("八周累计", "8W Cumulative"), fmtB(wt.sum8_b, true)),
      ),
    ),
    el("div", { class: "lq-review" }, el("span", {}, pick("改判条件", "Escalation Trigger")), pick(ov.review_condition_zh, ov.review_condition_en)),
    snapshotCard,
    methodDrawer,
  );
}

function buildCompactSummary(sum) {
  const rrpLow = sum.on_rrp_b != null && Number(sum.on_rrp_b) < 50;
  const sofrPos = sum.sofr_effr_bp != null && Number(sum.sofr_effr_bp) > 0;
  return el(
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
  );
}

/* ---------- Tab 1: 资金前瞻 (Forward 8W + Horizon Deck + Calculator) ---------- */

function buildForwardTab(doc, drawPanel, activateTab) {
  const weeks = doc.forward_weeks || [];
  const anchors = doc.anchors || {};
  const targets = anchors.targets || [];
  const settlements = doc.settlements || [];
  const hasCalculator = weeks.length > 0 && targets.length > 0 && Number.isFinite(anchors.tga_start_b);
  const selIdx = Math.max(0, Math.min(weeks.length - 1, state.liquidityWeekIdx));
  const w = weeks[selIdx];
  const dates = [w.start_date, w.end_date].filter(Boolean).join(" – ");
  const scKey = state.liquidityScenario;
  const scName = scKey === "tight" ? pick("偏紧", "Tight") : scKey === "loose" ? pick("偏松", "Loose") : pick("基准", "Base");
  const scVal = scKey === "tight" ? w.tight_b : scKey === "loose" ? w.loose_b : w.base_b;
  const scCum = scKey === "tight" ? w.cum_tight_b : scKey === "loose" ? w.cum_loose_b : w.cum_base_b;

  const cumChk = el("input", {
    id: "lq-forward-cum",
    name: "lq_forward_cum",
    type: "checkbox",
    onchange: (e) => {
      state.liquidityShowCum = e.target.checked;
      drawPanel();
    },
  });
  cumChk.checked = state.liquidityShowCum;

  const valField = scKey === "tight" ? "tight_b" : scKey === "loose" ? "loose_b" : "base_b";
  const validScWeeks = weeks.filter(wk => wk[valField] != null && Number.isFinite(Number(wk[valField])));
  const dynDrain = validScWeeks.length ? validScWeeks.reduce((a, b) => (Number(b[valField]) < Number(a[valField]) ? b : a)) : null;
  const dynRelease = validScWeeks.length ? validScWeeks.reduce((a, b) => (Number(b[valField]) > Number(a[valField]) ? b : a)) : null;

  const nodes = [
    el(
      "section",
      { class: "lq-panel lw-panel", "data-guide-target": "lq-forward" },
      el(
        "div",
        { class: "lq-row" },
        el("h2", {}, pick(`未来 ${weeks.length} 周 · 财政对准备金的影响`, `${weeks.length}-Week Treasury Impact on Bank Reserves`)),
        el(
          "div",
          { class: "lq-buttons" },
          lqFilterGroup(
            pick("情景选择", "Scenario"),
            [["tight", pick("偏紧", "Tight")], ["base", pick("基准", "Base")], ["loose", pick("偏松", "Loose")]],
            scKey,
            (sc) => { state.liquidityScenario = sc; drawPanel(); },
          ),
          el("label", {}, cumChk, pick("累计线", "Cumulative")),
        ),
      ),
      el(
        "div",
        { class: "lw-key" },
        el("span", { class: "lf-perspective" }, pick("银行视角 · ＋释放 / −回笼", "Bank Perspective: + Release / − Drain")),
        el("span", {}, pick("竖线为偏紧至偏松情景范围", "Whiskers = tight-to-loose band")),
        state.liquidityShowCum ? el("span", { class: "lw-line-key" }, pick("累计", "Cumulative")) : null,
        el("span", {}, pick("单位 B · 十亿美元", "Units: $B")),
      ),
      el(
        "div",
        { class: "oss-svg-box" },
        svgLiquidityForward(weeks, {
          scenario: scKey,
          showCum: state.liquidityShowCum,
          selectedIdx: selIdx,
          onSelect: (idx) => { state.liquidityWeekIdx = idx; drawPanel(); },
        }),
      ),
      el(
        "div",
        { class: "lw-parts" },
        el("span", {}, `${pick("最强回笼", "Max Drain")}: `, el("strong", { class: "lq-negative" }, dynDrain ? `${dynDrain.week} (${md(dynDrain.start_date)}) ${fmtSigned(dynDrain[valField], 1)}B` : "—")),
        el("span", {}, `${pick("最大释放", "Max Release")}: `, el("strong", { class: "lq-positive" }, dynRelease ? `${dynRelease.week} (${md(dynRelease.start_date)}) ${fmtSigned(dynRelease[valField], 1)}B` : "—")),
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
      el(
        "details",
        {},
        el("summary", {}, pick("怎么看这张图？", "How to read this chart?")),
        el("p", {}, pick("财政部收款会把钱从银行转入财政部在美联储的账户（TGA）。图中从银行准备金视角记账：财政净支出释放准备金为正（绿色），税款与净发债回笼准备金为负（红色）。", "Treasury receipts shift cash from commercial banks into the TGA. From the bank-reserve perspective, fiscal outlays are positive (green release) and tax/net-debt inflows are negative (red drain).")),
        el("p", { class: "lq-expression" }, pick("其他科目不变时，准备金变化 ≈ 财政税支净释放 + 国债交割净影响", "Holding other Fed items constant: ΔReserves ≈ Fiscal Tax/Spend Release + Net Treasury Settlement")),
        el("p", { class: "lq-muted" }, pick("偏紧/偏松竖线反映历史 TGA 周度波动压力区间，不代表预测概率；联储 SOMA 操作及其他负债仍会影响最终准备金。", "Whiskers reflect historical TGA weekly volatility stress bounds rather than probability intervals; Fed SOMA operations and other liabilities also move reserves.")),
      ),
    ),
  ];

  // 3-horizon choice cards matching personal forward.js when full 8W data is loaded
  if (weeks.length === 8 && doc.overview_4w) {
    const hMode = state.liquidityForwardHorizon || "short";
    const first4 = weeks.slice(0, 4);
    const sum4 = first4.reduce((acc, wk) => acc + (Number(wk.base_b) || 0), 0);
    const sum8 = Number(weeks[7]?.cum_base_b);
    const upcoming5 = settlements.filter(s => s.date >= (doc.as_of || "")).slice(0, 5);
    const peakDrain = validScWeeks.length ? validScWeeks.reduce((a, b) => (Number(b.base_b) < Number(a.base_b) ? b : a)) : null;
    const hChoices = [
      [
        "short",
        pick("1–5 个交易日", "1–5 Sessions"),
        upcoming5[0] ? `${md(upcoming5[0].date)} ${upcoming5[0].security_type}` : pick("核对逐日交割", "Daily Settlements"),
        upcoming5.length ? pick(`近 5 笔已知交割 · 点击切换结算前瞻`, `${upcoming5.length} upcoming settlements`) : pick("现金交割覆盖有限", "Limited near-term cash"),
      ],
      [
        "medium",
        pick("2–4 周", "2–4 Weeks"),
        sum4 < 0 ? pick("财政净回笼偏紧", "Net Fiscal Drain") : pick("财政收支温和释放", "Net Fiscal Release"),
        `${pick("未来四周基准合计", "Next 4W Base")} ${fmtB(sum4, true)}`,
      ],
      [
        "long",
        pick("1–3 个月", "1–3 Months"),
        peakDrain ? `${peakDrain.week} (${md(peakDrain.start_date)}) ${pick("回笼峰", "Peak Drain")}` : pick("季度资金路径", "Quarterly Cash Path"),
        `${pick("八周累计基准", "8W Cumulative Base")} ${fmtB(sum8, true)}`,
      ],
    ];
    const guidanceMap = {
      short: pick(
        "短期重点对照即将交割的国债本金与 ON RRP 余额；当 ON RRP 低于 $50B 时，单日大额交割更易直接推高 SOFR − IORB，结算后第 1、3、5 个交易日复核回购利差是否回落。",
        "Watch near-term Treasury settlements against ON RRP cushion; below $50B, large settlements transmit directly into SOFR−IORB. Verify normalization on T+1/T+3/T+5.",
      ),
      medium: pick(
        "2–4 周窗口同时包含税期入库与月初社保拨付。若财政支出使 TGA 回落且回购利差同步收窄，短期抽水压力释放；若 TGA 持续抬升，需跟踪短债扩发节奏。",
        "The 2–4W window combines tax collections and monthly benefit outlays. Narrowing repo spreads alongside falling TGA confirm relief; rising TGA points to bill supply absorption.",
      ),
      long: pick(
        "季度视角优先核对季末 TGA 现金目标、TBAC 短债占比（15%–20%）以及联储 SOMA 缩表或储备管理购债（RMP）节奏；下方试算器可直接输入不同 TGA 与资产假设。",
        "Over 1–3 months, track quarter-end TGA cash targets, T-bill share (TBAC 15%–20% band), and Fed SOMA runoff/RMP pacing using the scenario calculator below.",
      ),
    };
    nodes.push(
      el(
        "div",
        { class: "lf-deck" },
        el(
          "div",
          { class: "lf-choices" },
          ...hChoices.map(([id, k, h, sub]) => el(
            "button",
            {
              type: "button",
              "aria-pressed": String(hMode === id),
              onclick: () => { state.liquidityForwardHorizon = id; drawPanel(); },
            },
            el("span", {}, k),
            el("strong", {}, h),
            el("span", {}, sub),
          )),
        ),
        el(
          "details",
          { class: "lf-guidance", open: true },
          el("summary", {}, hMode === "short"
            ? pick("短期观察重点 · 对照交割日与 ON RRP 缓冲", "Short-Term Focus · Settlements vs ON RRP")
            : hMode === "medium"
              ? pick("中期观察重点 · 税支入账与短债交割是否同向", "Medium-Term Focus · Tax/Spend vs Bill Supply")
              : pick("季度观察重点 · 对照季末 TGA 假设与联储资产变动", "Quarterly Focus · TGA Target vs Fed Balance Sheet")),
          el(
            "div",
            { class: "lq-note" },
            guidanceMap[hMode],
            " ",
            el("button", { type: "button", class: "lq-link", onclick: () => activateTab(hMode === "short" ? "settlements" : hMode === "medium" ? "balance" : "policy") },
              hMode === "short" ? pick("查看结算日历 ↗", "Settlement Calendar ↗")
                : hMode === "medium" ? pick("核对准备金与日账 ↗", "Check Reserves & DTS ↗")
                  : pick("查看政策与融资结构 ↗", "Policy & Financing ↗")),
          ),
        ),
      ),
    );
  }

  // Interactive client-side Reserve Scenario Calculator
  if (hasCalculator) {
    const goalSel = el(
      "select",
      { id: "lq-calc-goal", name: "lq_calc_goal" },
      ...targets.map(t => el("option", { value: t.value_b }, `${pick(t.label, t.label_en || t.label)} · $${t.value_b}B`)),
    );
    if (state.liquidityCalcGoal !== null && targets.some(t => String(t.value_b) === String(state.liquidityCalcGoal))) {
      goalSel.value = String(state.liquidityCalcGoal);
    }
    const assetsInp = el("input", { id: "lq-calc-assets", name: "lq_calc_assets", type: "number", step: "5", value: state.liquidityCalcAssets ?? "0" });
    const otherInp = el("input", { id: "lq-calc-other", name: "lq_calc_other", type: "number", step: "5", value: state.liquidityCalcOther ?? "0" });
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

    nodes.push(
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
  return nodes;
}

/* ---------- Tab 2: 融资压力 (Interactive Multi-Mode Chart + 5D Compare + Segments + Transmission) ---------- */

const FUNDING_HELP = {
  sofr_iorb: ["SOFR − IORB", "用国债作抵押借一晚美元，比银行把准备金留在美联储的收益高多少？", "How much above IORB is overnight Treasury repo (SOFR)?", "利差持续上行说明回购融资边际偏紧，结合 SRF 用量与交割日交叉验证。", "Persistent widening signals firmer secured funding pressure; cross-check SRF and settlement dates."],
  effr_iorb: ["EFFR − IORB", "存款机构无抵押借一晚美元，比准备金利率高多少？", "How does unsecured overnight bank borrowing (EFFR) compare to IORB?", "若回购利差先升、EFFR 利差随后持续上移，说明资金压力可能扩散到银行端。", "If EFFR follows SOFR higher, stress may be spreading into commercial bank reserves."],
  sofr_effr: ["SOFR − EFFR", "有抵押国债回购成本相对无抵押联邦基金利率的溢价。", "Secured Treasury repo rate minus unsecured fed funds rate.", "非季末连续两周转正且 ON RRP 偏低时，重点跟踪交易商库存与国债交割。", "Sustained positive non-quarter-end basis with low ON RRP highlights collateral/dealer pressure."],
  sofr_p99: ["SOFR P99 − IORB", "按成交额累计至 99% 分位的高价回购利率相对 IORB 的利差。", "99th-percentile high-rate SOFR trades minus IORB.", "若中位数稳定但 P99 跳升，提示局部高价成交承压。", "Spikes in P99 while the median stays calm flag localized tail funding stress."],
  srf: ["SRF 成交", "常备回购便利允许合格机构以国债抵押向联储借入隔夜资金。", "Standing Repo Facility overnight liquidity lent by the NY Fed.", "正常交易日接近 $0B；与利差同步放大时需重点警惕。", "Normally near $0B; concurrent rises with spreads signal active liquidity demand."],
};

function buildFundingTab(funding) {
  const { sofr_pct, effr_pct, iorb_pct, sofr_effr_bp, srf_usage_b } = funding;
  const series = funding.series || [];
  const hasRichSeries = series.some(p => Number.isFinite(p?.sofr_iorb_bp));
  const hasP99 = series.some(p => Number.isFinite(p?.sofr_p99_bp));
  const defaultMode = hasRichSeries ? "market" : "sofr_effr";
  if (state.liquidityFundingMode === "auto" || (!hasRichSeries && state.liquidityFundingMode !== "sofr_effr")) {
    state.liquidityFundingMode = defaultMode;
  }

  const count = el("small", { "aria-live": "polite" });
  const plotBox = el("div", { class: "oss-svg-box lq-spread" });
  const daySel = el("select", { id: "lq-funding-day", name: "lq_funding_day", "aria-label": pick("共同交易日", "Common trading day") });
  const readout = el("output", { "aria-live": "polite" });
  const helpBox = el("div", { class: "lq-insight", hidden: true, "aria-live": "polite" });
  const distHost = el("div", {});

  let visiblePoints = [];

  function renderHelp(key) {
    state.liquidityFundingHelp = key;
    if (!key || !FUNDING_HELP[key]) {
      helpBox.hidden = true;
      helpBox.replaceChildren();
      return;
    }
    const [title, qZh, qEn, wZh, wEn] = FUNDING_HELP[key];
    helpBox.hidden = false;
    helpBox.replaceChildren(
      el("div", { class: "lq-row" },
        el("strong", {}, title),
        el("button", { type: "button", class: "lq-link", onclick: () => renderHelp(null) }, pick("收起", "Close"))),
      el("p", {}, pick(qZh, qEn)),
      el("p", { class: "lq-muted" }, pick(wZh, wEn)),
    );
  }

  function renderDayDist(pt) {
    if (!pt || (!Number.isFinite(pt.sofr_p99) && !Number.isFinite(pt.effr_p99))) {
      distHost.replaceChildren();
      return;
    }
    distHost.replaceChildren(
      el("div", { class: "lq-row" },
        el("strong", {}, `${pt.date} · ${pick("成交分位数与成交额", "Rate Distribution & Volume")}`),
        el("span", { class: "lq-muted" }, `IORB ${fmtRate(pt.iorb_pct)} · SRF ${fmtB(pt.srf_b, false, 2)}`),
      ),
      lqTable(
        [pick("利率", "Rate"), "P1", "P25", pick("中位数", "Median"), "P75", "P99", pick("成交额 ($B)", "Volume ($B)")],
        [
          ["SOFR", fmtRate(pt.sofr_p1), fmtRate(pt.sofr_p25), fmtRate(pt.sofr_pct), fmtRate(pt.sofr_p75), fmtRate(pt.sofr_p99), fmtB(pt.sofr_volume_b, false, 0)],
          ["EFFR", fmtRate(pt.effr_p1), fmtRate(pt.effr_p25), fmtRate(pt.effr_pct), fmtRate(pt.effr_p75), fmtRate(pt.effr_p99), fmtB(pt.effr_volume_b, false, 0)],
        ],
      ),
    );
  }

  function drawChart() {
    visiblePoints = series.slice(-state.liquidityFundingWindow);
    count.textContent = pick(`${visiblePoints.length} 个交易日`, visiblePoints.length === 1 ? "1 session" : `${visiblePoints.length} sessions`);
    if (!visiblePoints.some(p => p.date === state.liquidityFundingDay)) {
      state.liquidityFundingDay = visiblePoints.at(-1)?.date || null;
    }
    daySel.replaceChildren(...visiblePoints.map(p => el("option", { value: p.date }, p.date)));
    if (state.liquidityFundingDay) daySel.value = state.liquidityFundingDay;

    const mode = hasRichSeries ? state.liquidityFundingMode : "sofr_effr";
    plotBox.replaceChildren(svgFundingMultiChart(visiblePoints, {
      mode,
      selectedDate: state.liquidityFundingDay,
      onSelectDate: (d) => { state.liquidityFundingDay = d; drawChart(); },
    }));

    const pt = visiblePoints.find(p => p.date === state.liquidityFundingDay) || visiblePoints.at(-1);
    if (pt && hasRichSeries) {
      readout.replaceChildren(
        el("span", {}, `${pt.date} · SOFR−IORB `, el("b", {}, fmtBp(pt.sofr_iorb_bp))),
        el("span", {}, "EFFR−IORB ", el("b", {}, fmtBp(pt.effr_iorb_bp))),
        el("span", {}, "SOFR−EFFR ", el("b", {}, fmtBp(pt.sofr_effr_bp))),
        el("span", {}, "P99−SOFR ", el("b", {}, fmtBp(pt.sofr_tail_bp))),
        el("span", {}, "SRF ", el("b", {}, fmtB(pt.srf_b, false, 2))),
      );
      renderDayDist(pt);
    } else {
      readout.replaceChildren();
    }
  }

  daySel.addEventListener("change", () => {
    state.liquidityFundingDay = daySel.value;
    drawChart();
  });

  const windowGroup = lqFilterGroup(
    pick("回购利差窗口", "Repo spread window"),
    [[20, "20D"], [60, "60D"], [120, "120D"]],
    state.liquidityFundingWindow,
    (v) => { state.liquidityFundingWindow = v; drawChart(); },
  );

  const modeGroup = hasRichSeries
    ? lqFilterGroup(
      pick("利差模式", "Spread mode"),
      [
        ["market", pick("市场利差 (IORB)", "Market vs IORB")],
        ...(hasP99 ? [["tail", pick("SOFR 高价 (P99)", "SOFR Tail (P99)")]] : []),
        ["sofr_effr", "SOFR − EFFR"],
      ],
      state.liquidityFundingMode,
      (m) => { state.liquidityFundingMode = m; drawChart(); },
    )
    : null;

  drawChart();

  // Left chart box inside [data-guide-target="lq-funding"]
  const chartSection = el(
    "div",
    {},
    el("div", { class: "lq-row" },
      el("h3", {}, hasRichSeries ? pick("隔夜利差与常备回购 · ", "Overnight Spreads & SRF · ") : "SOFR − EFFR (bp) · ", count),
      windowGroup,
    ),
    modeGroup ? el("div", { class: "lq-row lq-mode-row" },
      modeGroup,
      el("div", { class: "lq-legend" },
        el("button", { type: "button", "data-help-key": "sofr_iorb", onclick: () => renderHelp(state.liquidityFundingHelp === "sofr_iorb" ? null : "sofr_iorb") }, "SOFR − IORB", el("i", { "aria-hidden": "true" }, "?")),
        el("button", { type: "button", "data-help-key": "effr_iorb", onclick: () => renderHelp(state.liquidityFundingHelp === "effr_iorb" ? null : "effr_iorb") }, "EFFR − IORB", el("i", { "aria-hidden": "true" }, "?")),
        el("button", { type: "button", "data-help-key": "srf", onclick: () => renderHelp(state.liquidityFundingHelp === "srf" ? null : "srf") }, pick("SRF 成交", "SRF"), el("i", { "aria-hidden": "true" }, "?")),
      ),
    ) : null,
    plotBox,
    hasRichSeries && visiblePoints.length ? el("div", { class: "lq-row lq-pick" },
      daySel,
      el("button", {
        type: "button", class: "lq-link",
        onclick: () => {
          const k = state.liquidityFundingMode === "tail" ? "sofr_p99_bp" : state.liquidityFundingMode === "sofr_effr" ? "sofr_effr_bp" : "sofr_iorb_bp";
          const cands = visiblePoints.filter(p => Number.isFinite(p[k]));
          if (!cands.length) return;
          state.liquidityFundingDay = cands.reduce((a, b) => (b[k] > a[k] ? b : a)).date;
          drawChart();
        },
      }, pick("窗口峰值", "Window Peak")),
      el("button", {
        type: "button", class: "lq-link",
        onclick: () => { state.liquidityFundingDay = visiblePoints.at(-1)?.date || null; drawChart(); },
      }, pick("最近共同日", "Latest Day")),
    ) : null,
    readout,
    helpBox,
    el("p", { class: "lq-muted" },
      series.length ? pick("蓝色虚线为 0 bp。", "The dashed blue line marks 0 bp. ") : null,
      pick("利差 ≤ 0 bp 为平稳，> 0 bp 需观察。", "Calm at or below zero, watch above zero.")),
  );

  const tone = sofr_effr_bp == null ? "muted" : sofr_effr_bp > 0 ? "watch" : "calm";
  const topKpis = liquidityMetrics([
    ["SOFR", fmtNum(sofr_pct, 2, "%")],
    ["EFFR", fmtNum(effr_pct, 2, "%")],
    ["IORB", fmtNum(iorb_pct, 2, "%")],
    ["SOFR − EFFR", fmtSigned(sofr_effr_bp, 1, " bp"), tone],
    [pick("SRF 用量", "SRF Usage"), srf_usage_b == null ? "—" : `$${fmtNum(srf_usage_b, 1)}B`],
  ]);

  // Right-hand 5D vs prior 5D comparison panel (matching personal funding.js:compare)
  let compareNode = null;
  const c5 = funding.compare_5d;
  const pb = funding.persistent_basis;
  if (c5?.previous && c5?.recent) {
    const a = c5.previous, b = c5.recent, base = c5.baseline;
    const cmpRow = (title, key, formatter, highlight = false) => {
      const av = a[key], bv = b[key];
      const delta = Number.isFinite(av) && Number.isFinite(bv) ? bv - av : null;
      return el("tr", {},
        el("td", {}, title),
        el("td", {}, formatter(av)),
        el("td", {}, formatter(bv)),
        el("td", { class: `lq-change ${highlight ? (toneCls(delta, true) || "") : ""}` }, formatter(delta, true)),
      );
    };
    const pbLabel = pb?.status === "watch" ? pick("利差持续转正 · 观察", "Persistent Positive · Watch")
      : pb?.status === "elevated_with_rrp_buffer" ? pick("利差持续转正", "Persistent Positive")
        : pb?.status === "normal" ? pick("正常", "Normal") : pick("样本不足", "Insufficient");
    compareNode = el(
      "div",
      {},
      el("h3", {}, pick("前后五日对照", "5-Day vs Prior 5-Day Comparison")),
      lqTable(
        [
          pick("指标", "Metric"),
          el("span", {}, pick(`此前 ${a.count} 日`, `Prior ${a.count}D`), el("br", {}), el("small", {}, `${md(a.start)}–${md(a.end)}`)),
          el("span", {}, pick(`最近 ${b.count} 日`, `Recent ${b.count}D`), el("br", {}), el("small", {}, `${md(b.start)}–${md(b.end)}`)),
          el("span", { class: "lq-change" }, pick("变化", "Delta")),
        ],
        [
          cmpRow(pick("回购利差", "Repo vs IORB"), "sofr_bp", fmtBpShort, true),
          cmpRow(pick("银行端利差", "EFFR vs IORB"), "effr_bp", fmtBpShort, true),
          cmpRow("SOFR − EFFR", "basis_bp", fmtBpShort),
          cmpRow(pick("回购峰值", "SOFR Peak"), "sofr_peak_bp", fmtBpShort),
          cmpRow(pick("SRF 合计", "SRF Total"), "srf_total_b", (v, s) => fmtB(v, s, 2), true),
          cmpRow("P99 − IORB", "sofr_p99_bp", fmtBpShort),
          cmpRow("P99 − SOFR", "sofr_tail_bp", fmtBpShort),
        ],
      ),
      pb ? el(
        "div",
        { class: "lq-insight" },
        el("div", { class: "lq-row" }, el("strong", {}, pick("非季末 SOFR − EFFR", "Non-Quarter-End SOFR − EFFR")), el("span", { class: "macro-tag" }, pbLabel)),
        pairRow(pick("5 日中位数 · 此前 → 最近", "5D Median · Prior → Recent"), `${fmtBp(pb.prior_median_bp)} → ${fmtBp(pb.recent_median_bp)}`),
        pb.rrp_b != null ? pairRow(`ON RRP · ${md(pb.rrp_date)}`, fmtB(pb.rrp_b, false, 1)) : null,
        el("p", { class: "lq-muted" }, pick("剔除季末后，连续两个完整 5 交易日窗口中位数均转正，且 ON RRP 低于 $50B 时触发观察。", "Watch triggers when two consecutive non-quarter-end 5-session medians stay positive while ON RRP is below $50B.")),
      ) : null,
      base ? el(
        "details",
        {},
        el("summary", {}, pick(`常态区间参考（此前 ${base.count} 日）`, `Baseline Band (Prior ${base.count} Sessions)`)),
        lqTable(
          [pick("相对 IORB", "vs IORB"), "P25", pick("中位", "Median"), "P75"],
          [
            ["SOFR", fmtBp(base.sofr_p25_bp), fmtBp(base.sofr_bp), fmtBp(base.sofr_p75_bp)],
            ["EFFR", fmtBp(base.effr_p25_bp), fmtBp(base.effr_bp), fmtBp(base.effr_p75_bp)],
          ],
        ),
        lqTable(
          [pick("窗口统计", "Window Metric"), pick("此前 5 日", "Prior 5D"), pick("最近 5 日", "Recent 5D")],
          [
            [pick("回购 ≥ +5 bp", "SOFR ≥ +5bp"), `${a.sofr_watch_days ?? 0} ${pick("天", "d")}`, `${b.sofr_watch_days ?? 0} ${pick("天", "d")}`],
            [pick("SRF 有成交", "SRF Active"), `${a.srf_days ?? 0} ${pick("天", "d")}`, `${b.srf_days ?? 0} ${pick("天", "d")}`],
            [pick("SRF 单日峰值", "SRF Peak"), fmtB(a.srf_peak_b, false, 2), fmtB(b.srf_peak_b, false, 2)],
          ],
        ),
      ) : null,
    );
  }

  const primaryPanel = el(
    "section",
    { class: "lq-panel", "data-guide-target": "lq-funding" },
    el("h2", {}, pick("融资压力与回购利差", "Funding & Repo Stress")),
    topKpis,
    compareNode
      ? el("div", { class: "lq-split" }, chartSection, compareNode)
      : chartSection,
  );

  const nodes = [primaryPanel];

  // Collapsible selected-day percentile distribution
  if (hasP99) {
    nodes.push(el(
      "details",
      { class: "lq-panel" },
      el("summary", {}, pick("所选交易日 · SOFR / EFFR 分位数与成交量明细", "Selected Session · SOFR / EFFR Percentiles & Volume")),
      distHost,
    ));
  }

  // Repo Market Segmentation (TGCR / BGCR / SOFR) matching personal context.js:segments()
  const seg = funding.segments;
  if (seg?.latest) {
    const m = seg.latest;
    nodes.push(el(
      "section",
      { class: "lq-panel" },
      el("div", { class: "lq-row" },
        el("h2", {}, pick("回购压力出现在哪个市场", "Repo Market Segmentation (TGCR / BGCR / SOFR)")),
        el("small", {}, `${pick("纽约联储", "NY Fed")} · ${m.date}`),
      ),
      el("details", {},
        el("summary", {}, pick("TGCR、BGCR 和 SOFR 有什么区别？", "Difference between TGCR, BGCR, and SOFR?")),
        el("p", {}, pick("三者均衡量以美债作抵押的隔夜融资成本，覆盖范围递增：TGCR 仅含三方回购，BGCR 加入 GCF 回购，SOFR 再纳入集中清算的双边 DVP 回购。若只有 SOFR 抬升，优先检查交易商库存与双边清算融资。", "Coverage widens from TGCR (tri-party only) to BGCR (+GCF) to SOFR (+centrally cleared DVP bilateral). If only SOFR rises, inspect dealer inventories and bilateral financing.")),
      ),
      el("div", { class: "lq-split" },
        lqTable(
          [pick("市场", "Market"), pick("成交利率", "Median"), pick("高价 P99", "P99"), pick("成交额 ($B)", "Volume ($B)")],
          [
            [pick("三方 TGCR", "Tri-Party TGCR"), fmtRate(m.tgcr_pct), fmtRate(m.tgcr_p99), fmtB(m.tgcr_volume_b, false, 0)],
            [pick("含 GCF 的 BGCR", "BGCR (+GCF)"), fmtRate(m.bgcr_pct), fmtRate(m.bgcr_p99), fmtB(m.bgcr_volume_b, false, 0)],
            [pick("含 DVP 的 SOFR", "SOFR (+DVP)"), fmtRate(m.sofr_pct), fmtRate(m.sofr_p99), fmtB(m.sofr_volume_b, false, 0)],
          ],
        ),
        el("div", {},
          pairRow("SOFR − BGCR", fmtBp(m.sofr_bgcr_bp)),
          pairRow("BGCR − TGCR", fmtBp(m.bgcr_tgcr_bp)),
          pairRow("TGCR − IORB", fmtBp(m.tgcr_iorb_bp)),
        ),
      ),
      (seg.history || []).length > 1 ? el("details", {},
        el("summary", {}, pick("同日分层利差历史", "Same-Day Segment Spread History")),
        lqTable(
          [pick("日期", "Date"), "SOFR − BGCR", "BGCR − TGCR", "TGCR − IORB"],
          seg.history.slice().reverse().map(r => [r.date, fmtBp(r.sofr_bgcr_bp), fmtBp(r.bgcr_tgcr_bp), fmtBp(r.tgcr_iorb_bp)]),
        ),
      ) : null,
    ));
  }

  // Market Transmission Check (DFII10, DGS10, DXY, NFCI) matching personal liquidity.js:marketContext()
  const trans = funding.transmission || [];
  if (trans.length) {
    nodes.push(el(
      "details",
      { class: "lq-panel" },
      el("summary", {}, pick("传导复核 · 美债、美元与金融条件", "Market Transmission · Yields, Dollar & NFCI")),
      el("p", { class: "lq-muted" }, pick("日频看最近五次观测变化，NFCI 看最近一周；逐项核对日期，验证货币市场摩擦是否已向长端利率与广义金融条件传导。", "Daily series compare 5-session moves; NFCI compares 1 week. Verify whether money-market friction is spilling into rates and financial conditions.")),
      lqTable(
        [pick("指标", "Indicator"), pick("比较日", "Prior Date"), pick("前值", "Prior"), pick("最近观测", "Latest Date"), pick("最新值", "Latest"), pick("变化", "Change")],
        trans.map(r => [
          `${pick(r.label_zh, r.label_en)} (${r.series_id})`,
          r.prior_date || "—",
          r.is_rate ? fmtRate(r.prior_value) : fmtNum(r.prior_value, 2),
          r.date || "—",
          r.is_rate ? fmtRate(r.value) : fmtNum(r.value, 2),
          r.delta != null ? `${fmtSigned(r.delta, r.is_rate ? 1 : 2)} ${r.delta_unit}` : "—",
        ]),
      ),
    ));
  }

  // Raw Policy Rates & SRF 7d/30d Summary (matching personal fedOperations(..., true))
  if (funding.srf_7d_b != null || funding.srf_30d_b != null || funding.target_low_pct != null) {
    nodes.push(el(
      "section",
      { class: "lq-panel" },
      el("h2", {}, pick("政策利率与常备回购便利 · Standing Repo (SRF)", "Policy Spreads & Standing Repo Facility (SRF)")),
      el("dl", { class: "macro-facts" },
        el("div", {}, el("dt", {}, pick("联邦基金目标区间", "Fed Funds Target")), el("dd", {}, funding.target_low_pct != null ? `${fmtRate(funding.target_low_pct)} – ${fmtRate(funding.target_high_pct)}` : "—")),
        el("div", {}, el("dt", {}, "SOFR − IORB"), el("dd", {}, fmtBp(funding.sofr_iorb_bp))),
        el("div", {}, el("dt", {}, "EFFR − IORB"), el("dd", {}, fmtBp(funding.effr_iorb_bp))),
        el("div", {}, el("dt", {}, pick("SRF 活跃状态", "SRF Active")), el("dd", {}, funding.srf_active ? pick("活跃", "Active") : pick("未活跃", "Inactive"))),
        el("div", {}, el("dt", {}, pick("SRF 7日累计", "SRF 7D Total")), el("dd", {}, fmtB(funding.srf_7d_b, false, 2))),
        el("div", {}, el("dt", {}, pick("SRF 30日累计", "SRF 30D Total")), el("dd", {}, fmtB(funding.srf_30d_b, false, 2))),
      ),
    ));
  }

  return nodes;
}

/* ---------- Tab 3: 准备金与缓冲 (Wednesday Recon + Medium-Term + Net Liquidity + DTS Ledger) ---------- */

function buildBalanceTab(doc, drawPanel) {
  const balance = doc.balance_sheet || [];
  const rd = doc.reserves_detail;

  // Compact H.4.1 table (always rendered; standalone when reserves_detail absent)
  const h41Table = lqTable(
    [pick("科目", "Item"), pick("余额 ($B)", "Balance ($B)"), pick("周变动 ($B)", "WoW ($B)")],
    balance.map(row => el(
      "tr",
      { class: row.role === "measured" ? "lq-measured" : "" },
      el("td", {}, pick(row.item_zh, row.item_en)),
      el("td", {}, fmtNum(row.level_b, 1)),
      el("td", { class: "lq-change" }, fmtSigned(row.wow_b, 1)),
    )),
  );

  if (!rd) {
    return [
      el("section", { class: "lq-panel", "data-guide-target": "lq-balance" },
        el("h2", {}, pick("美联储 H.4.1 资产负债表与准备金拆解", "Fed H.4.1 Balance Sheet & Reserves")),
        h41Table),
    ];
  }

  const weeks = rd.history || [];
  if (!weeks.some(w => w.date === state.liquidityWedDate)) {
    state.liquidityWedDate = weeks.at(-1)?.date || null;
  }
  const activeWeek = weeks.find(w => w.date === state.liquidityWedDate) || weeks.at(-1);

  const weekSel = weeks.length ? el(
    "select",
    {
      id: "lq-wed-week",
      name: "lq_wed_week",
      "aria-label": pick("选择核账周", "Select Wednesday"),
      onchange: (e) => { state.liquidityWedDate = e.target.value; drawPanel(); },
    },
    ...weeks.slice().reverse().map(w => el("option", { value: w.date }, `${w.date}${w.opposed ? pick(" · 方向分歧", " · Diverged") : ""}`)),
  ) : null;
  if (weekSel && state.liquidityWedDate) weekSel.value = state.liquidityWedDate;

  const reconBody = activeWeek ? (() => {
    const a = activeWeek.current || {}, b = activeWeek.prior || {}, c = activeWeek.contribution || {};
    const mkRow = (label, key, rowCls = "") => el("tr", { class: rowCls },
      el("td", {}, label),
      el("td", {}, fmtNum(b[key], 1)),
      el("td", {}, fmtNum(a[key], 1)),
      el("td", { class: "lq-change" }, fmtSigned(c[key], 1)),
    );
    return el("div", {},
      lqTable(
        [pick("科目 · $B", "Item ($B)"), md(activeWeek.prior_date), md(activeWeek.date), pick("贡献 / 变化", "Contribution / Δ")],
        [
          mkRow(pick("联储总资产 (WALCL)", "Fed Assets (WALCL)"), "walcl"),
          mkRow("TGA", "tga"),
          mkRow("ON RRP", "rrp"),
          mkRow(pick("三项代理", "3-Factor Proxy"), "proxy", "lq-proxy"),
          mkRow(pick("其余差额", "Residual"), "residual"),
          mkRow(pick("实测准备金", "Measured Reserves"), "reserves", "lq-measured"),
        ],
      ),
      el("p", { class: `lq-note ${activeWeek.opposed ? "lq-negative" : ""}` }, activeWeek.opposed
        ? pick("代理与实测方向相反，以实测为准；回查境外逆回购、其他存款、流通现钞与资本项变化。", "Proxy and measured reserves moved in opposite directions; anchor on measured reserves and check foreign repo, currency, and other deposits.")
        : pick("TGA 和 ON RRP 为联储负债项，贡献取余额变化的反号；其余差额含流通现钞、境外逆回购及其他负债。", "TGA and ON RRP are Fed liabilities, so their reserve contribution is inverted; residual captures currency, foreign RRP, and other liabilities.")),
    );
  })() : h41Table;

  const wAvg = rd.weekly_avg || {};
  const comb = rd.combined_buffer || {};
  const trendText = (wAvg.delta4_b != null && wAvg.delta13_b != null)
    ? pick(
      `最近四周均值较前四周${wAvg.delta4_b > 0 ? "增加" : wAvg.delta4_b < 0 ? "减少" : "持平"}${wAvg.delta4_b ? ` ${fmtB(Math.abs(wAvg.delta4_b))}` : ""}，单周周均较 13 周前 ${fmtB(wAvg.delta13_b, true)}。`,
      `4W avg ${wAvg.delta4_b >= 0 ? "rose" : "fell"} ${fmtB(Math.abs(wAvg.delta4_b))} vs prior 4W; latest weekly avg is ${fmtB(wAvg.delta13_b, true)} vs 13W ago.`,
    )
    : pick("等待连续周均数据齐备。", "Awaiting continuous weekly reserve averages.");

  const leftPanel = el(
    "section",
    { class: "lq-panel", "data-guide-target": "lq-balance" },
    el("div", { class: "lq-row" }, el("h2", {}, pick("周三余额核账", "Wednesday Reserve Reconciliation")), weekSel),
    reconBody,
    weeks.length > 1 ? el("details", {},
      el("summary", {}, pick(`周度对照记录 · ${weeks.length} 周`, `Weekly Reconciliation History · ${weeks.length}W`)),
      lqTable(
        [pick("周三", "Wednesday"), pick("实测变化", "Measured Δ"), pick("代理变化", "Proxy Δ"), pick("差额", "Residual")],
        weeks.slice().reverse().map(x => el("tr", {},
          el("td", {}, el("button", { type: "button", class: "lq-link", onclick: () => { state.liquidityWedDate = x.date; drawPanel(); } }, `${x.date}${x.opposed ? pick(" · 反向", " · Div") : ""}`)),
          el("td", {}, fmtB(x.contribution?.reserves, true)),
          el("td", {}, fmtB(x.contribution?.proxy, true)),
          el("td", {}, fmtB(x.contribution?.residual, true)),
        )),
      ),
    ) : null,
    balance.length ? el("details", {}, el("summary", {}, pick("最新 H.4.1 全表（含流通现钞）", "Full H.4.1 Snapshot (incl. Currency)")), h41Table) : null,
  );

  const rightPanel = el(
    "section",
    { class: "lq-panel" },
    el("div", { class: "lq-row" }, el("h2", {}, pick("准备金的中期变化", "Medium-Term Reserve Trend")), el("small", {}, `${pick("周均", "Weekly Avg")} · ${wAvg.as_of || "—"}`)),
    pairRow(pick("实测准备金周均", "Weekly Avg Reserves"), fmtB(wAvg.value_b)),
    pairRow(pick("周均较上周", "WoW Change"), fmtB(wAvg.wow_b, true), toneCls(wAvg.wow_b)),
    pairRow(pick("前四周 → 最近四周", "Prior 4W → Recent 4W"), `${fmtB(wAvg.prior4_b)} → ${fmtB(wAvg.avg4_b)}`),
    el("p", { class: "lq-note" }, trendText),
    el("h3", {}, pick("合并水位（准备金 + ON RRP）", "Combined Buffer (Reserves + ON RRP)")),
    pairRow(`${pick("最新共同周三", "Common Wed")} · ${comb.as_of || "—"}`, fmtB(comb.value_b)),
    pairRow(pick("较上周三", "vs Prior Wed"), fmtB(comb.delta_1w_b, true), toneCls(comb.delta_1w_b)),
    el("p", { class: "lq-muted" }, `${pick("周三实测准备金", "Wed Reserves")} ${fmtB(comb.reserves_b)} ＋ ON RRP ${fmtB(comb.rrp_b, false, 1)}。`),
    el("h3", {}, pick("缓冲与现金假设", "Buffers & Cash Target")),
    el("details", {},
      el("summary", {}, pick("TGA 和 ON RRP 为什么影响准备金？", "How do TGA and ON RRP affect bank reserves?")),
      el("p", {}, pick("准备金是银行存在美联储的结算现金。企业缴税或增发国债使资金转入 TGA 时，银行准备金下降；财政支出相反。ON RRP 下降释放资金到市场，余额见底后这条缓冲渠道空间有限。", "Tax inflows and net Treasury issuance pull cash into the TGA, reducing bank reserves; fiscal spending does the opposite. Falling ON RRP injects cash, but once depleted this cushion is gone.")),
    ),
    pairRow(pick("季末 TGA 假设", "TGA Baseline Target"), fmtB(rd.tga_target_b)),
    pairRow(pick("假设减当前余额", "Target Gap"), fmtB(rd.tga_target_gap_b, true)),
  );

  const nodes = [el("div", { class: "lq-split" }, leftPanel, rightPanel)];

  // Core 5 Components (7d/30d/90d) + Net Liquidity (WALCL - TGA - ON RRP)
  const comps = rd.core_components || [];
  const nl = rd.net_liquidity || {};
  const nlHist = (nl.history || []).map(pt => ({ date: pt.date, value: pt.value_b }));
  if (comps.length || nlHist.length) {
    const cards = comps.map(c => el(
      "div",
      { class: "liquidity-reading" },
      el("span", { class: "liquidity-code" }, c.code),
      el("strong", {}, pick(c.label_zh, c.label_en)),
      el("span", { class: "liquidity-value" }, fmtB(c.value_b, false, 1)),
      el("small", {}, c.as_of || "—"),
      ...[["7d", c.d7_b, c.d7_pct], ["30d", c.d30_b, c.d30_pct], ["90d", c.d90_b, c.d90_pct]].map(([lbl, db, dp]) => el(
        "span",
        { class: "liquidity-move" },
        el("span", {}, lbl),
        el("span", {}, fmtB(db, true)),
        el("span", {}, dp != null ? fmtSigned(dp, 1, "%") : "—"),
      )),
    ));
    const wa = nl.weekly_aligned;
    const cf = nl.latest_carry_forward;
    nodes.push(el(
      "section",
      { class: "lq-panel" },
      el("h2", {}, pick("余额历史与三项代理", "Core Balance History & 3-Factor Proxy")),
      el("div", { class: "liquidity-grid" }, ...cards),
      el("h3", {}, "Net Liquidity · WALCL − TGA − ON RRP"),
      el("p", { class: "liquidity-note" }, pick("辅助观察指标 · 非交易触发器 · 独立于银行准备金", "Auxiliary indicator · non-trading trigger · distinct from measured bank reserves")),
      (wa || cf) ? el("div", { class: "liquidity-proxy" },
        wa ? el("div", { class: "liquidity-reading" },
          el("strong", {}, pick("周三对齐", "Wednesday Aligned")),
          el("span", { class: "liquidity-value" }, fmtB(wa.value_b, false, 1)),
          el("small", {}, `WALCL ${wa.walcl_date || "—"} · TGA ${wa.tga_date || "—"} · RRP ${wa.rrp_date || "—"}`),
        ) : null,
        cf ? el("div", { class: "liquidity-reading" },
          el("strong", {}, pick("最新结转", "Latest Carry-Forward")),
          el("span", { class: "liquidity-value" }, fmtB(cf.value_b, false, 1)),
          el("small", {}, `${cf.walcl_lag_days != null ? `${pick("WALCL 滞后", "WALCL lag")} ${cf.walcl_lag_days}d · ` : ""}TGA ${cf.tga_date || "—"} · RRP ${cf.rrp_date || "—"}`),
        ) : null,
      ) : null,
      nlHist.length > 1 ? el("div", { class: "oss-svg-box" }, svgAreaLineChart(nlHist, { valueKey: "value", height: 185 })) : null,
    ));
  }

  // Treasury DTS Daily Cash Ledger (Opening + Deposits - Withdrawals = Closing)
  const dtsRows = rd.dts_ledger || [];
  if (dtsRows.length) {
    if (!dtsRows.some(r => r.date === state.liquidityDtsDate)) {
      state.liquidityDtsDate = dtsRows.at(-1).date;
    }
    const activeDts = dtsRows.find(r => r.date === state.liquidityDtsDate) || dtsRows.at(-1);
    const dtsSel = el(
      "select",
      {
        id: "lq-dts-date",
        name: "lq_dts_date",
        "aria-label": pick("财政部现金日账日期", "DTS Ledger Date"),
        onchange: (e) => { state.liquidityDtsDate = e.target.value; drawPanel(); },
      },
      ...dtsRows.slice().reverse().map(r => el("option", { value: r.date }, r.date)),
    );
    dtsSel.value = activeDts.date;
    const gapText = activeDts.residual_b == null
      ? pick("资料不足", "Incomplete")
      : Math.abs(activeDts.residual_b) <= 0.005
        ? pick("对账相符", "Reconciled")
        : pick("舍入差额", "Rounding diff");
    nodes.push(el(
      "section",
      { class: "lq-panel" },
      el("div", { class: "lq-row" }, el("h2", {}, pick("财政部现金日账 (DTS)", "US Treasury Daily Cash Ledger (DTS)")), dtsSel),
      el("p", { class: "lq-expression" },
        `${pick("开盘", "Open")} ${fmtB(activeDts.opening_b, false, 2)} ＋ ${pick("存入", "Deposits")} ${fmtB(activeDts.deposits_b, false, 2)} − ${pick("取出", "Withdrawals")} ${fmtB(activeDts.withdrawals_b, false, 2)} = ${pick("收盘", "Close")} ${fmtB(activeDts.closing_b, false, 2)}`),
      pairRow(pick("当日余额变化", "Daily TGA Change"), fmtB(activeDts.delta_b, true, 2), toneCls(activeDts.delta_b, true)),
      pairRow(gapText, `${pick("核对差额", "Residual")} ${fmtB(activeDts.residual_b, true, 3)}`),
      el("details", {},
        el("summary", {}, pick(`近 ${dtsRows.length} 个财政日账流水`, `Recent ${dtsRows.length} DTS Sessions`)),
        lqTable(
          [pick("日期", "Date"), pick("开盘", "Open"), pick("存入", "Deposits"), pick("取出", "Withdrawals"), pick("收盘", "Close"), pick("日变化", "Δ")],
          dtsRows.slice().reverse().map(r => [
            r.date, fmtNum(r.opening_b, 1), fmtNum(r.deposits_b, 1), fmtNum(r.withdrawals_b, 1), fmtNum(r.closing_b, 1), fmtSigned(r.delta_b, 1),
          ]),
        ),
      ),
    ));
  }

  return nodes;
}

/* ---------- Tab 4: 结算前瞻 (Preserve exact test invariants + T+1/T+3/T+5 review + 14/30/60/90D ledger) ---------- */

function buildSettlementsTab(doc) {
  const settlements = doc.settlements || [];
  const asOf = doc.as_of;
  const start = Date.parse(asOf);
  const body = el("div", { "aria-live": "polite" });
  const detailSection = el("section", { class: "lq-panel" });

  function renderReview(selectedRow) {
    if (!selectedRow) {
      detailSection.hidden = true;
      detailSection.replaceChildren();
      return;
    }
    detailSection.hidden = false;
    const sameDay = settlements.filter(r => r.date === selectedRow.date);
    const fSeries = doc.funding?.series || [];
    const priorPt = fSeries.filter(p => p.date < selectedRow.date).at(-1);
    const onPt = fSeries.find(p => p.date === selectedRow.date);
    const afterPts = fSeries.filter(p => p.date > selectedRow.date);
    const checkMarks = [
      [pick("此前", "Prior"), priorPt?.date, priorPt],
      [pick("当日", "Day 0"), selectedRow.date, onPt],
      ["T+1", afterPts[0]?.date, afterPts[0]],
      ["T+3", afterPts[2]?.date, afterPts[2]],
      ["T+5", afterPts[4]?.date, afterPts[4]],
    ];
    const netLabel = selectedRow.net_settlement_b == null
      ? pick("净额待定（缺发行或到期）", "Net Pending")
      : selectedRow.net_settlement_b > 0
        ? `${pick("净回笼", "Net Drain")} ${fmtB(selectedRow.net_settlement_b, false, 1)}`
        : `${pick("净偿还", "Net Paydown")} ${fmtB(Math.abs(selectedRow.net_settlement_b), false, 1)}`;

    detailSection.replaceChildren(
      el("div", { class: "lqo-head" },
        el("strong", {}, `${selectedRow.date} · ${pick("结算日拆解与 T+1/T+3/T+5 复核", "Settlement Detail & T+1/T+3/T+5 Review")}`),
        el("span", { class: "lq-gold" }, netLabel),
      ),
      ...sameDay.map(r => pairRow(
        `${r.security_type} · ${pick(r.note_zh, r.note_en)}`,
        `${pick("发行", "Iss")} ${fmtNum(r.gross_issuance_b, 1)}B / ${pick("到期", "Mat")} ${fmtNum(r.maturities_b, 1)}B / ${pick("净额", "Net")} ${fmtSigned(r.net_settlement_b, 1)}B`,
      )),
      el("details", { open: Boolean(onPt || priorPt) },
        el("summary", {}, pick("事件前后读数 · 利差均相对 IORB", "Pre / Post Settlement Readings (Spreads vs IORB)")),
        lqTable(
          [pick("节点", "Mark"), pick("日期", "Date"), "SOFR−IORB", "SOFR P99", "EFFR−IORB", "SRF", "TGA"],
          checkMarks.map(([lbl, dt, pt]) => [
            lbl,
            dt ? md(dt) : pick("待验证", "Pending"),
            pt ? fmtBp(pt.sofr_iorb_bp ?? pt.sofr_effr_bp) : pick("待公布", "Pending"),
            pt ? fmtBp(pt.sofr_p99_bp) : "—",
            pt ? fmtBp(pt.effr_iorb_bp) : "—",
            pt ? fmtB(pt.srf_b, false, 2) : "—",
            pt ? fmtB(pt.tga_b, false, 1) : "—",
          ]),
        ),
      ),
      el("details", {},
        el("summary", {}, pick("如何判断压力扩散", "How to judge stress diffusion")),
        el("div", { class: "lqo-checks" },
          el("div", {}, pick("利差与工具同步回落", "Spreads & SRF normalize together"), el("p", { class: "lq-muted" }, pick("短时交割摩擦缓解；若仍依赖大额常备回购，继续跟踪退出后价格。", "Transitory settlement friction eased; watch rates once SRF rolls off."))),
          el("div", {}, pick("回购偏贵，EFFR 利差平稳", "Repo firm, EFFR calm"), el("p", { class: "lq-muted" }, pick("先查交易商库存与局部资金出借，观察跨过结算日后能否恢复。", "Check dealer inventory and local repo cash; verify post-settlement recovery."))),
          el("div", {}, pick("两个市场都持续变贵", "Both repo and fed funds firm"), el("p", { class: "lq-muted" }, pick("若准备金同时持续下降，复核融资压力是否向银行端扩散。", "If bank reserves decline simultaneously, reassess broader funding tightness."))),
        ),
      ),
    );
  }

  function draw() {
    const end = start + state.liquiditySettlementHorizon * 86400000;
    const rows = settlements.filter(row => {
      const date = Date.parse(row.date);
      return date >= start && date <= end;
    });
    if (!rows.length) {
      body.replaceChildren(el("p", { class: "lq-muted" }, pick("所选期限内暂无结算记录。", "No settlements in this horizon.")));
      renderReview(null);
      return;
    }
    if (!rows.some(r => r.date === state.liquiditySettleDate)) {
      state.liquiditySettleDate = rows[0].date;
    }
    const sum = key => rows.every(row => Number.isFinite(row[key]))
      ? rows.reduce((total, row) => total + row[key], 0) : null;
    const net = sum("net_settlement_b");
    const head = [pick("日期", "Date"), pick("品种", "Security"), pick("发行", "Issuance"),
      pick("到期", "Maturities"), pick("净结算 ($B)", "Net settlement ($B)"), pick("说明", "Note")];
    const table = el("table", { class: "lq-table lq-settlements" },
      el("thead", {}, el("tr", {}, ...head.map(label => el("th", { scope: "col" }, label)))),
      el("tbody", {}, ...rows.map(row => el("tr", {
        class: row.date === state.liquiditySettleDate ? "lq-row-selected" : null,
        onclick: () => { state.liquiditySettleDate = row.date; draw(); },
      },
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
        "金额单位为十亿美元。净结算为发行减到期，正值表示市场现金流出；点击任意行查看下方复核面板。",
        "Amounts in $B. Net settlement equals issuance less maturities. A positive net settlement drains market cash.",
      )),
      el("div", { class: "liquidity-scroll" }, table),
    );
    renderReview(rows.find(r => r.date === state.liquiditySettleDate) || rows[0]);
  }

  const horizonGroup = lqFilterGroup(
    pick("结算期限", "Settlement horizon"),
    [[14, "14D"], [30, "30D"], [60, "60D"], [90, "90D"]],
    state.liquiditySettlementHorizon,
    (v) => { state.liquiditySettlementHorizon = v; draw(); },
  );
  draw();

  const primary = el("section", { class: "lq-panel", "data-guide-target": "lq-settlements" },
    el("header", { class: "lq-row" },
      el("h2", {}, pick("国债净结算前瞻", "Treasury Settlements Calendar")),
      horizonGroup),
    body);

  const nodes = [primary];

  // Add detail/review & 14/30/60/90D rolling window ledger ONLY when extended data is present
  if (doc.funding?.series?.length || doc.policy) {
    nodes.push(detailSection);
    const windowLedgerRows = [14, 30, 60, 90].map(days => {
      const end = start + days * 86400000;
      const subset = settlements.filter(r => { const t = Date.parse(r.date); return t >= start && t <= end; });
      const iss = subset.reduce((s, r) => s + (Number.isFinite(r.gross_issuance_b) ? r.gross_issuance_b : 0), 0);
      const mat = subset.reduce((s, r) => s + (Number.isFinite(r.maturities_b) ? r.maturities_b : 0), 0);
      const knownNet = subset.filter(r => Number.isFinite(r.net_settlement_b));
      const netSum = knownNet.length ? knownNet.reduce((s, r) => s + r.net_settlement_b, 0) : null;
      return [
        `${days} ${pick("日", "D")}`,
        `${subset.length}`,
        iss > 0 ? fmtB(iss, false, 1) : "—",
        mat > 0 ? fmtB(mat, false, 1) : "—",
        netSum != null ? fmtB(netSum, true, 1) : pick("部分覆盖", "Partial"),
      ];
    });
    const fedOps30 = doc.policy?.fed_treasury_ops?.accepted_30d_b;
    const bb30 = doc.policy?.buybacks?.accepted_30d_b;
    nodes.push(el(
      "section",
      { class: "lq-panel" },
      el("h2", {}, pick("14 / 30 / 60 / 90 日窗口核算与现金抵消项", "14 / 30 / 60 / 90D Rolling Ledger & Offsets")),
      lqTable([pick("窗口", "Horizon"), pick("笔数", "Count"), pick("已知发行", "Announced Iss"), pick("已知到期", "MSPD Maturities"), pick("已配对净额", "Matched Net")], windowLedgerRows),
      fedOps30 != null ? pairRow(pick("近 30 日联储国债操作成交", "NY Fed 30D Treasury Purchases"), fmtB(fedOps30, false, 2)) : null,
      bb30 != null ? pairRow(pick("近 30 日财政部买回成交", "Treasury 30D Buybacks"), fmtB(bb30, false, 2)) : null,
      el("details", {},
        el("summary", {}, pick("未来 2–4 周 · 三种条件情景", "Next 2–4 Weeks · Three Condition Scenarios")),
        pairRow(pick("基准", "Base"), pick("结算后回购溢价和常备回购用量快速回落", "Repo premium and SRF usage subside promptly post-settlement")),
        pairRow(pick("偏紧", "Tight"), pick("TGA 回补与附息债增发重叠，普通交易日融资仍偏贵", "TGA rebuild overlaps coupon issuance; regular-day repo stays firm")),
        pairRow(pick("偏松", "Loose"), pick("财政支出或联储购债抵消需求，准备金与利差连续改善", "Fiscal outlays or Fed purchases offset supply; spreads tighten")),
      ),
    ));
  }
  return nodes;
}

/* ---------- Tab 5: 政策与操作 (FOMC Rates + Statement Diff + SOMA + NY Fed Ops + MSPD Stock + Buybacks) ---------- */

function buildPolicyTab(policy) {
  const imp = policy.implementation || {};
  const soma = policy.soma;
  const fedOps = policy.fed_treasury_ops;
  const stock = policy.stock_structure;
  const buybacks = policy.buybacks;
  const fomcDiff = policy.fomc_diff;

  const nodes = [];

  // 1. Policy Benchmark & Fed Operations
  const fedPanelChildren = [
    el("div", { class: "lq-row" },
      el("h2", {}, pick("政策基准与美联储操作", "Policy Benchmarks & Federal Reserve Operations")),
      imp.source_url
        ? el("a", { class: "lq-link", href: imp.source_url, target: "_blank", rel: "noopener noreferrer" }, pick("FOMC 官方日历 ↗", "FOMC Official Calendar ↗"))
        : null,
    ),
    el("dl", { class: "macro-facts" },
      el("div", {}, el("dt", {}, pick("联邦基金目标区间", "Target Range")), el("dd", {}, imp.target_low_pct != null ? `${fmtRate(imp.target_low_pct)} – ${fmtRate(imp.target_high_pct)}` : "—")),
      el("div", {}, el("dt", {}, "IORB"), el("dd", {}, fmtRate(imp.iorb_pct))),
      el("div", {}, el("dt", {}, "SOFR"), el("dd", {}, fmtRate(imp.sofr_pct))),
      el("div", {}, el("dt", {}, "EFFR"), el("dd", {}, fmtRate(imp.effr_pct))),
      el("div", {}, el("dt", {}, "ON RRP"), el("dd", {}, fmtB(imp.on_rrp_b, false, 1))),
      el("div", {}, el("dt", {}, pick("观测日", "As Of")), el("dd", {}, imp.as_of || "—")),
    ),
  ];

  if (soma?.components?.length) {
    fedPanelChildren.push(
      el("h3", {}, `${pick("SOMA 证券持仓", "SOMA Holdings")} · ${soma.as_of}`),
      el("p", { class: "lq-muted" }, pick("短债已计入美国国债，国债与 MBS 已计入合计（纽约联储官方周报）。", "Bills are included inside US Treasuries; Treasuries and MBS sum into Total SOMA (NY Fed weekly report).")),
      el("div", { class: "liquidity-grid" }, ...soma.components.map(c => el(
        "div",
        { class: "liquidity-reading" },
        el("span", { class: "liquidity-code" }, c.code),
        el("strong", {}, pick(c.label_zh, c.label_en)),
        el("span", { class: "liquidity-value" }, fmtB(c.value_b, false, 1)),
        ...[["30d", c.d30_b, c.d30_pct], ["90d", c.d90_b, c.d90_pct]].map(([lbl, db, dp]) => el(
          "span",
          { class: "liquidity-move" },
          el("span", {}, lbl),
          el("span", {}, fmtB(db, true)),
          el("span", {}, dp != null ? fmtSigned(dp, 1, "%") : "—"),
        )),
      ))),
    );
  }

  if (fedOps) {
    const fRows = fedOps.recent_results || [];
    fedPanelChildren.push(
      el("h3", {}, pick("纽约联储国债直接操作", "NY Fed Outright Treasury Operations")),
      el("div", { class: "liquidity-row" },
        el("strong", {}, `${pick("近 30 日成交合计", "30D Accepted Total")} ${fmtB(fedOps.accepted_30d_b, false, 2)}`),
        fedOps.latest_date ? el("small", {}, `${pick("最近操作", "Latest")} ${fedOps.latest_date} · ${fmtB(fedOps.latest_accepted_b, false, 2)}`) : null,
      ),
      el("p", { class: "liquidity-note" }, pick("纽约联储直接购债包括储备管理与到期再投资，须与财政部买回（Buybacks）及临时性常备回购（SRF）区分。", "NY Fed outright Treasury purchases (reserve management / reinvestment) increase SOMA holdings and are distinct from Treasury buybacks and temporary SRF.")),
      fRows.length ? el("details", { open: true },
        el("summary", {}, pick(`近期成交记录（${fRows.length}）`, `Recent Operations (${fRows.length})`)),
        lqTable(
          [pick("操作日", "Op Date"), pick("结算日", "Settle"), pick("类型", "Type"), pick("期限区间", "Maturity"), pick("提交 ($B)", "Submitted"), pick("成交 ($B)", "Accepted")],
          fRows.map(r => [r.operation_date, r.settlement_date, r.operation_type, r.maturity_range, fmtNum(r.submitted_b, 2), fmtNum(r.accepted_b, 2)]),
        ),
      ) : el("p", { class: "lq-muted" }, pick("近期暂无纽约联储国债直接成交记录。", "No recent NY Fed outright Treasury operations.")),
    );
  }

  nodes.push(el("section", { class: "lq-panel", "data-guide-target": "lq-policy" }, ...fedPanelChildren));

  // 2. FOMC Statement Paragraph Diff (hydrated from local macro_calendar.json)
  if (fomcDiff?.paragraphs?.length) {
    nodes.push(el(
      "section",
      { class: "lq-panel" },
      el("h2", {}, `${pick("FOMC 声明段落对比", "FOMC Statement Paragraph Diff")} (${fomcDiff.prev_meeting} → ${fomcDiff.curr_meeting})`),
      ...fomcDiff.paragraphs.map(p => {
        const cls = p.status === "added" ? "oss-diff-add" : p.status === "removed" ? "oss-diff-del" : "oss-diff-eq";
        const prefix = p.status === "added" ? "+ " : p.status === "removed" ? "− " : "  ";
        return el("p", { class: cls }, prefix + (p.text || ""));
      }),
    ));
  }

  // 3. Treasury Financing Structure (MSPD Stock Structure + TBAC 15–20% Band + Buybacks)
  const tsyChildren = [el("h2", {}, pick("财政部融资结构与国债买回", "US Treasury Financing Structure & Buybacks"))];
  if (stock?.components?.length) {
    const bandLabel = stock.bills_band_position === "above" ? pick("高于区间", "Above Band")
      : stock.bills_band_position === "below" ? pick("低于区间", "Below Band")
        : stock.bills_band_position === "within" ? pick("处于区间内", "Within Band") : "—";
    tsyChildren.push(
      el("h3", {}, `${pick("存量期限结构 (MSPD Table 1)", "Marketable Debt Stock Structure (MSPD)")} · ${stock.as_of}`),
      el("p", { class: "liquidity-note" },
        `Bills ${fmtRate(stock.bills_share_pct)} · TBAC ${pick("参考区间 15%–20%", "Reference Band 15%–20%")} `,
        el("strong", {}, bandLabel),
        ` · ${pick("附息债合计", "Coupons Total")} ${fmtRate(stock.coupons_share_pct)}`,
      ),
      lqTable(
        [pick("券种", "Security Class"), pick("存量 ($B)", "Outstanding ($B)"), pick("占比", "Share"), pick("观测日", "As Of")],
        stock.components.map(c => el("tr", { class: c.code === "TSY_MSPD_TOTAL_MARKETABLE" ? "lq-measured" : "" },
          el("td", {}, pick(c.label_zh, c.label_en)),
          el("td", {}, fmtNum(c.value_b, 1)),
          el("td", {}, fmtRate(c.share_pct)),
          el("td", {}, c.as_of || "—"),
        )),
      ),
    );
  }
  if (buybacks) {
    const bRows = buybacks.recent_results || [];
    tsyChildren.push(
      el("h3", {}, pick("财政部国债买回 (Buybacks)", "US Treasury Buybacks")),
      el("div", { class: "liquidity-row" },
        el("strong", {}, `${pick("近 30 日买回成交合计", "30D Buyback Accepted")} ${fmtB(buybacks.accepted_30d_b, false, 2)}`),
        buybacks.latest_date ? el("small", {}, `${pick("最近操作", "Latest")} ${buybacks.latest_date} · ${fmtB(buybacks.latest_accepted_b, false, 2)}`) : null,
      ),
      el("p", { class: "liquidity-note" }, pick("财政部买回存量旧券用于流动性支持或现金管理，不扩大总债务，但改善次新券做市深度。", "Treasury buybacks retire off-the-run issues for liquidity support or cash management, improving secondary-market intermediation.")),
      bRows.length ? el("details", { open: true },
        el("summary", {}, pick(`近期买回成交（${bRows.length}）`, `Recent Buybacks (${bRows.length})`)),
        lqTable(
          [pick("操作日", "Op Date"), pick("结算日", "Settle"), pick("类型", "Type"), pick("券种", "Security"), pick("期限", "Bucket"), pick("上限 ($B)", "Max"), pick("提交 ($B)", "Offered"), pick("成交 ($B)", "Accepted")],
          bRows.map(r => [r.operation_date, r.settlement_date, r.operation_type, r.security_type, r.maturity_bucket, fmtNum(r.max_par_b, 2), fmtNum(r.offered_b, 2), fmtNum(r.accepted_b, 2)]),
        ),
      ) : el("p", { class: "lq-muted" }, pick("近期暂无财政部买回记录。", "No recent Treasury buybacks.")),
    );
  }
  nodes.push(el("section", { class: "lq-panel" }, ...tsyChildren));

  return nodes;
}

/* ---------- Tab 6: 规则提醒 (Severity Summary + Disclaimer + Evidence Tab Jump) ---------- */

function buildRulesTab(doc, activateTab) {
  const rules = doc.rules || [];
  const sum = doc.summary || {};
  const order = ["alert", "watch", "informational", "normal"];
  const sorted = [...rules].sort((a, b) => order.indexOf(a.status) - order.indexOf(b.status));
  const active = sorted.filter(r => r.status === "alert" || r.status === "watch" || r.status === "informational");
  const normal = sorted.filter(r => !active.includes(r));

  const alertCnt = rules.filter(r => r.status === "alert").length;
  const watchCnt = rules.filter(r => r.status === "watch").length;
  const normCnt = rules.filter(r => r.status === "normal").length;

  const renderCard = (r) => el(
    "article",
    { class: "liquidity-rule" },
    el("div", { class: "liquidity-row" },
      el("span", { class: `liquidity-badge liquidity-${r.status}` }, (r.status || "normal").toUpperCase()),
      el("strong", {}, pick(r.label_zh, r.label_en || r.label_zh)),
      el("b", {}, r.value || "—"),
    ),
    el("p", { class: "lq-rationale" }, pick(r.detail_zh, r.detail_en || r.detail_zh)),
    r.target_tab
      ? el("button", { type: "button", class: "lq-link", onclick: () => activateTab(r.target_tab) }, pick("查看证据 →", "Inspect evidence →"))
      : null,
    (r.threshold_zh || r.threshold_en) ? el("details", {},
      el("summary", {}, pick("阈值与判定依据", "Threshold & Rationale")),
      el("p", {}, `${pick("阈值", "Threshold")} · ${pick(r.threshold_zh, r.threshold_en)}`),
      el("p", {}, `${pick("判定", "Rationale")} · ${pick(r.detail_zh, r.detail_en)}`),
    ) : null,
  );

  return [
    el(
      "section",
      { class: "lq-panel", "data-guide-target": "lq-rules" },
      el("div", { class: "liquidity-row liquidity-summary" },
        el("span", { class: `liquidity-badge liquidity-${sum.regime || "normal"}` }, (sum.regime || "normal").toUpperCase()),
        el("strong", {}, pick(`流动性预警规则 · 共 ${rules.length} 条`, `Liquidity Monitoring Rules · ${rules.length} Total`)),
        el("span", {}, `${pick("警戒", "Alert")} `, el("b", {}, String(alertCnt))),
        el("span", {}, `${pick("观察", "Watch")} `, el("b", {}, String(watchCnt))),
        el("span", {}, `${pick("正常", "Normal")} `, el("b", {}, String(normCnt))),
      ),
      el("p", { class: "macro-warn" }, pick("仅供监测美元底层流动性，不直接触发交易，也不影响个股买卖信号与评分。", "For macro liquidity monitoring only — never triggers trades or overrides equity signals.")),
      active.length
        ? el("div", { class: "liquidity-rules" }, ...active.map(renderCard))
        : el("p", { class: "lq-muted" }, pick("当前无已触发的警戒或观察规则。", "No active alert or watch rules.")),
      normal.length
        ? (active.length
          ? el("details", {}, el("summary", {}, pick(`正常规则（${normal.length}）`, `Normal Rules (${normal.length})`)), el("div", { class: "liquidity-rules" }, ...normal.map(renderCard)))
          : el("div", { class: "liquidity-rules" }, ...normal.map(renderCard)))
        : null,
    ),
  ];
}

/* ---------- Tab 7: 覆盖与来源 (Feed Freshness + Official Links) ---------- */

function buildCoverageTab(doc) {
  const cov = doc.coverage || {};
  const stats = cov.stats || {};
  const feeds = cov.feeds || [];
  const okCnt = feeds.filter(f => f.status === "ok").length;

  return [
    el(
      "div",
      { class: "lq-split", "data-guide-target": "lq-coverage" },
      el(
        "section",
        { class: "lq-panel" },
        el("h2", {}, pick("数据覆盖与时间", "Coverage & Freshness")),
        pairRow(pick("三率共同交易日", "Common Rate Sessions"), `${stats.common_rate_days ?? "—"} ${pick("日", "d")} · ${stats.latest_rate_date || "—"}`),
        pairRow(pick("周三准备金核账", "Wednesday Reconciliations"), `${stats.reconciled_weeks ?? "—"} ${pick("周", "W")} · ${stats.latest_wed_date || "—"}`),
        pairRow("TGA (DTS)", stats.tga_date || "—"),
        pairRow("ON RRP (NY Fed)", stats.rrp_date || "—"),
        pairRow("SOMA (NY Fed)", stats.soma_date || "—"),
        pairRow(pick("MSPD 存量结构", "MSPD Stock Structure"), stats.mspd_date || "—"),
        pairRow(pick("国债已公告交割最远日", "Furthest Announced Settlement"), `${stats.last_announced_issue_date || "—"} (${stats.settlement_rows ?? 0} ${pick("条", "rows")})`),
        pairRow(pick("本批快照截止 / 获知时间", "Snapshot As-Of / Known-At"), `${stats.as_of || doc.as_of || "—"} · ${(stats.known_at || "").slice(0, 16)}`),
        el("p", { class: "lq-muted" }, pick("利率按美东交易日，准备金与 SOMA 按周三，国债发行与买回按结算日。所有数据均直连美国官方免密钥接口。", "Rates use US ET sessions, reserves/SOMA use Wednesdays, and Treasury issuance/buybacks use settlement dates. All feeds are official zero-key public endpoints.")),
      ),
      el(
        "section",
        { class: "lq-panel" },
        el("h2", {}, pick(`官方零密钥数据源（${okCnt}/${feeds.length} 正常）`, `Official Zero-Key Feeds (${okCnt}/${feeds.length} OK)`)),
        lqTable(
          [pick("数据源", "Feed"), pick("状态", "Status"), pick("条数", "Count"), pick("最新日期", "Latest"), pick("官方来源", "Source")],
          feeds.map(f => [
            pick(f.name_zh, f.name_en),
            el("span", { class: `liquidity-badge ${f.status === "ok" ? "liquidity-normal" : "liquidity-watch"}` }, f.status === "ok" ? pick("已同步", "OK") : pick("暂缺", "Missing")),
            String(f.count ?? 0),
            f.latest_date || "—",
            f.url ? el("a", { class: "lq-link", href: f.url, target: "_blank", rel: "noopener noreferrer" }, pick("官方页 ↗", "Official ↗")) : "—",
          ]),
        ),
      ),
    ),
  ];
}

/* ---------- Main View Export ---------- */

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
  const hasBalance = balance.length > 0 || Boolean(doc?.reserves_detail);
  const settlements = doc?.settlements || [];
  const hasPolicy = Boolean(doc?.policy);
  const rules = doc?.rules || [];
  const hasCoverage = Boolean(doc?.coverage);

  const lqTabs = [
    ["forward", weeks.length === 8 ? tr("tab_lq_forward") : pick("资金前瞻", `${weeks.length}W Forward`), weeks.length],
    ["funding", tr("tab_lq_funding"), hasFunding],
    ["balance", tr("tab_lq_balance"), hasBalance],
    ["settlements", tr("tab_lq_settlements"), settlements.length],
    ["policy", tr("tab_lq_policy"), hasPolicy],
    ["rules", tr("tab_lq_rules"), rules.length],
    ["coverage", tr("tab_lq_coverage"), hasCoverage],
  ].filter(([, , available]) => available);

  if (!ok || !doc || (!hasSummary && !lqTabs.length)) {
    root.replaceChildren(
      pageBar(tr("nav_liquidity")),
      el("header", { class: "heading" }, el("h1", { class: "page-title" }, tr("nav_liquidity"))),
      el(
        "section",
        { class: "card card-pad onb-empty-cta" },
        el("p", { class: "caption" }, pick("本地数据目录尚未同步 liquidity.json；运行 slopberg sync --data-dir ./local/data --liquidity 即可免密钥拉取纽约联储 + 美联储 H.4.1 + 财政部完整七标签流动性监控与八周前瞻。", "No local liquidity.json found yet; run `slopberg sync --data-dir ./local/data --liquidity` to fetch free official NY Fed, Fed H.4.1 & US Treasury 7-tab liquidity datasets.")),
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
    if (!lqTabs.some(([k]) => k === key)) return;
    state.liquidityTab = key;
    drawPanel();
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
            hasSummary ? el("span", { class: "lq-regime", "data-tone": doc.overview_4w?.tone || sum.regime || "watch" }, pick(sum.regime_label_zh, sum.regime_label_en)) : null,
          ),
          el("p", { class: "name-line" }, `${pick("截止", "As of")} ${doc.as_of || "—"} · ${pick("数据源", "Source")}: ${doc.source}`),
        ),
        el(
          "div",
          { class: "macro-strip" },
          el("a", { href: "#macro" }, pick("返回宏观监控 →", "Macro Monitor →")),
          createGuideTrigger("guide-liquidity"),
        ),
      ),
    );

    if (doc.overview_4w) {
      panel.appendChild(buildOverview4w(doc, activateTab));
    } else if (hasSummary) {
      panel.appendChild(buildCompactSummary(sum));
    }

    if (lqTabs.length) {
      panel.appendChild(
        el(
          "div",
          { class: "lq-tabs", role: "group", "aria-label": tr("nav_liquidity"), "data-guide-target": "lq-tabs" },
          ...lqTabs.map(([k, lbl]) => el(
            "button",
            {
              type: "button",
              "aria-pressed": state.liquidityTab === k ? "true" : "false",
              onclick: () => activateTab(k),
            },
            lbl,
          )),
        ),
      );
    }

    const work = el("div", { class: "lq-work" });
    if (state.liquidityTab === "forward") work.append(...buildForwardTab(doc, drawPanel, activateTab));
    if (state.liquidityTab === "funding") work.append(...buildFundingTab(funding));
    if (state.liquidityTab === "balance") work.append(...buildBalanceTab(doc, drawPanel));
    if (state.liquidityTab === "settlements") work.append(...buildSettlementsTab(doc));
    if (state.liquidityTab === "policy") work.append(...buildPolicyTab(doc.policy));
    if (state.liquidityTab === "rules") work.append(...buildRulesTab(doc, activateTab));
    if (state.liquidityTab === "coverage") work.append(...buildCoverageTab(doc));
    panel.appendChild(work);
    panel.appendChild(
      el("footer", { class: "macro-strip" },
        el("span", {}, pick("日期按美东时间 · B 十亿美元  bp 基点", "Dates in US ET · B = $Billions · bp = basis points")),
        el("a", { href: "#market-risk" }, pick("核对其他市场环境 →", "Check Market Risk →")),
      ),
    );

    const selIdx = Math.max(0, Math.min(weeks.length - 1, state.liquidityWeekIdx));
    const guidedLq = wrapWithGuide(panel, {
      storageKey: "liquidity",
      cardId: "guide-liquidity",
      labelZh: "流动性引导",
      labelEn: "Liquidity Guide",
      activeTab: state.liquidityTab,
      activateTab,
      steps: [
        (hasSummary || doc.overview_4w) && {
          nameZh: "四周总览",
          nameEn: "Overview",
          target: "lq-overview",
          titleZh: "先看近四周总览：融资价格、准备金、缓冲与前瞻",
          titleEn: "Check 4W Overview: pricing, reserves, buffers & forward outlook",
          lookZh: "四张卡片可直接点击跳转到对应标签；当 ON RRP 低于 $50B 后，财政发债与缴税会更直接消耗银行准备金并推高回购利差。",
          lookEn: "Click any of the 4 cards to jump straight to evidence; below $50B ON RRP, fiscal drains pass directly into bank reserves.",
          readZh: doc.overview_4w
            ? doc.overview_4w.sentence_zh
            : `ON RRP $${fmtNum(sum.on_rrp_b, 1)}B · TGA $${fmtNum(sum.tga_b, 1)}B · 准备金 $${fmtNum(sum.reserves_b, 1)}B · SOFR−EFFR ${fmtSigned(sum.sofr_effr_bp, 1)}bp。`,
          readEn: doc.overview_4w
            ? doc.overview_4w.sentence_en
            : `ON RRP $${fmtNum(sum.on_rrp_b, 1)}B · TGA $${fmtNum(sum.tga_b, 1)}B · Reserves $${fmtNum(sum.reserves_b, 1)}B · SOFR−EFFR ${fmtSigned(sum.sofr_effr_bp, 1)}bp.`,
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
          lookZh: "绿色柱为财政净释放，红色柱为回笼，竖须为偏紧至偏松区间，琥珀折线为累计净影响；点击任意一周查看税支与债务拆解。",
          lookEn: "Green bars = reserve release, red = drain, whiskers = tight-to-loose range, amber line = cumulative impact.",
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
          titleZh: "核对回购利差、P99 尾部与 SRF 动用",
          titleEn: "Inspect repo spreads, P99 tails & SRF usage",
          lookZh: "切换 20D/60D/120D 与市场利差/P99 模式，对照前后五日中位数、TGCR/BGCR/SOFR 分层及美债/美元传导复核。",
          lookEn: "Switch 20D/60D/120D and spread modes; compare 5D medians, TGCR/BGCR/SOFR segments, and macro transmission.",
          readZh: `已载入 ${funding.series?.length || 0} 个共同交易日读数。`,
          readEn: `${funding.series?.length || 0} spread observations loaded.`,
        },
        hasBalance && {
          nameZh: "准备金与缓冲",
          nameEn: "Reserves",
          tab: "balance",
          target: "lq-balance",
          titleZh: "核对周三余额核账、Net Liquidity 与财政日账",
          titleEn: "Reconcile Wednesday reserves, Net Liquidity & DTS cash ledger",
          lookZh: "先核对三项代理与实测准备金是否同向，再看四周均值、合并水位（准备金+ON RRP）、Net Liquidity 曲线与财政部日账流水。",
          lookEn: "Compare 3-factor proxy vs measured reserves, check 4W averages, combined buffer, Net Liquidity curve, and DTS daily cash flows.",
          readZh: `已载入 ${balance.length} 项 H.4.1 科目${doc.reserves_detail?.history?.length ? `与 ${doc.reserves_detail.history.length} 周核账记录` : ""}。`,
          readEn: `${balance.length} H.4.1 items loaded.`,
        },
        settlements.length > 0 && {
          nameZh: "结算前瞻",
          nameEn: "Settlements",
          tab: "settlements",
          target: "lq-settlements",
          titleZh: "定位高回笼结算日，并在 T+1/T+3/T+5 复核",
          titleEn: "Spot large settlement drains & review T+1/T+3/T+5",
          lookZh: "切换 14D/30D/60D/90D 期限，点击具体结算行查看 T+1/T+3/T+5 利差与 SRF 复核表。",
          lookEn: "Switch horizons and click any row to inspect T+1/T+3/T+5 post-settlement spreads and SRF.",
          readZh: `已载入 ${settlements.length} 条国债结算记录。`,
          readEn: `${settlements.length} Treasury settlement records loaded.`,
        },
        hasPolicy && {
          nameZh: "政策与操作",
          nameEn: "Policy & Ops",
          tab: "policy",
          target: "lq-policy",
          titleZh: "跟踪 FOMC 声明变化、SOMA、联储购债与财政部买回",
          titleEn: "Track FOMC statement diff, SOMA, Fed ops & Treasury buybacks",
          lookZh: "把政策利率区间、FOMC 段落对比、SOMA 30d/90d 变化、MSPD 短债占比（TBAC 15–20%）与买回成交放进同一视角。",
          lookEn: "Combine policy target rates, FOMC statement diff, SOMA deltas, MSPD bills share (TBAC 15–20%), and Treasury buybacks.",
          readZh: `SOMA ${doc.policy.soma?.as_of || "—"} · MSPD 短债占比 ${fmtRate(doc.policy.stock_structure?.bills_share_pct)}。`,
          readEn: `SOMA ${doc.policy.soma?.as_of || "—"} · Bills share ${fmtRate(doc.policy.stock_structure?.bills_share_pct)}.`,
        },
        rules.length > 0 && {
          nameZh: "规则提醒",
          nameEn: "Rules",
          tab: "rules",
          target: "lq-rules",
          titleZh: "逐条核对流动性预警规则与证据入口",
          titleEn: "Review liquidity rules & jump straight to evidence",
          lookZh: "所有规则仅用于监测流动性风险，不直接触发交易；点击「查看证据 →」可直达对应标签。",
          lookEn: "Rules monitor liquidity stress only and never trigger trades; click Inspect evidence to jump to the source tab.",
          readZh: `共 ${rules.length} 条监控规则。`,
          readEn: `${rules.length} monitoring rules loaded.`,
        },
        hasCoverage && {
          nameZh: "覆盖与来源",
          nameEn: "Coverage",
          tab: "coverage",
          target: "lq-coverage",
          titleZh: "核查 11 项官方免密钥数据源的新鲜度与官网链接",
          titleEn: "Verify freshness & official links across all 11 zero-key feeds",
          lookZh: "确认所有纽约联储、美联储 H.4.1 与财政部接口的同步状态和最新观测日。",
          lookEn: "Check sync status and latest dates for all NY Fed, Fed H.4.1, and US Treasury feeds.",
          readZh: `已跟踪 ${doc.coverage.feeds?.length || 0} 项官方数据源。`,
          readEn: `${doc.coverage.feeds?.length || 0} official feeds tracked.`,
        },
      ].filter(Boolean),
    });

    root.replaceChildren(pageBar(tr("nav_liquidity")), guidedLq);
  };

  drawPanel();
}
