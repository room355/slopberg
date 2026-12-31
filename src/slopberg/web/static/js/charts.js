import { fmtSigned, pick, svgEl } from "./core.js";

const PALETTE = [
  "#ffb000", "#38bdf8", "#00d97e", "#ff6b6b", "#ffd166", "#2dd4bf",
  "#fb923c", "#818cf8", "#a3e635", "#f472b6",
];

/**
 * Interactive OHLCV candlestick K-line chart with SMA20/50/200 overlays & volume histogram.
 * Pure SVG — zero inline CSS style attributes (100% CSP style-src 'self' safe).
 */
export function svgCandlestickKline(bars, {
  windowDays = 140, showSma20 = true, showSma50 = true, showSma200 = true,
  avgCost = null, showAvgCost = false, onHoverBar, width = 820,
} = {}) {
  const W = Math.max(280, width);
  const H = 310;
  const padL = 56;
  const padR = 16;
  const padT = 16;
  const priceH = 205;
  const volTop = padT + priceH + 12;
  const volH = 52;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": pick("日线 K 线图", "K-Line OHLCV Chart") });

  if (!bars || bars.length < 2) {
    svg.appendChild(svgEl("text", { x: 24, y: 120, fill: "#a69e8e", "font-size": 13 }, pick("暂无足够 K 线数据", "Insufficient OHLCV bars")));
    return svg;
  }

  const slice = windowDays === 0 ? bars : bars.slice(-windowDays);
  const overlays = [
    ["sma20", "#ffb000", showSma20],
    ["sma50", "#38bdf8", showSma50],
    ["sma200", "#c084fc", showSma200],
  ].filter(([, , visible]) => visible);
  const hasCost = showAvgCost && Number.isFinite(avgCost) && avgCost > 0;
  const lows = slice.map((b) => Number(b.low));
  const highs = slice.map((b) => Number(b.high));
  if (hasCost) {
    lows.push(avgCost);
    highs.push(avgCost);
  }
  for (const b of slice) {
    for (const [k] of overlays) {
      if (Number.isFinite(b[k])) {
        lows.push(b[k]);
        highs.push(b[k]);
      }
    }
  }
  const minP = Math.min(...lows);
  const maxP = Math.max(...highs);
  const spanP = maxP - minP || 1;
  const maxV = Math.max(...slice.map((b) => Number(b.volume) || 0), 1);
  const plotW = W - padL - padR;
  const stepX = plotW / slice.length;
  const candleW = Math.min(8, stepX * 0.68);
  const xAt = (i) => padL + (i + 0.5) * stepX;
  const yP = (p) => padT + (1 - (p - minP) / spanP) * priceH;

  // Grid & price labels
  for (const frac of [0, 0.25, 0.5, 0.75, 1]) {
    const y = padT + priceH * (1 - frac);
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: y, y2: y, stroke: "#25231c", "stroke-dasharray": "3 3" }));
    svg.appendChild(
      svgEl("text", { x: padL - 6, y: y + 4, "text-anchor": "end", fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, (minP + spanP * frac).toFixed(2)),
    );
  }

  // Candlesticks + Volume bars
  slice.forEach((b, i) => {
    const cx = xAt(i);
    const up = Number(b.close) >= Number(b.open);
    const color = up ? "#00d97e" : "#ff6b6b";
    svg.appendChild(svgEl("line", { x1: cx, x2: cx, y1: yP(b.high), y2: yP(b.low), stroke: color, "stroke-width": Math.min(1.1, candleW) }));
    const yOpen = yP(b.open);
    const yClose = yP(b.close);
    const bodyTop = Math.min(yOpen, yClose);
    const bodyH = Math.max(1.4, Math.abs(yClose - yOpen));
    svg.appendChild(
      svgEl("rect", { x: cx - candleW / 2, y: bodyTop, width: candleW, height: bodyH, fill: color }),
    );
    const vh = ((Number(b.volume) || 0) / maxV) * volH;
    svg.appendChild(
      svgEl("rect", { x: cx - candleW / 2, y: volTop + volH - vh, width: candleW, height: Math.max(1, vh), fill: color, opacity: "0.38" }),
    );
  });

  // Moving average lines
  for (const [key, stroke] of overlays) {
    const pts = [];
    slice.forEach((b, i) => {
      if (Number.isFinite(b[key])) {
        pts.push(`${xAt(i).toFixed(1)},${yP(b[key]).toFixed(1)}`);
      }
    });
    if (pts.length >= 2) {
      svg.appendChild(svgEl("polyline", { fill: "none", stroke, "stroke-width": 1.6, points: pts.join(" ") }));
    }
  }

  if (hasCost) {
    const y = yP(avgCost);
    const label = `Avg ${avgCost.toFixed(2)}`;
    const width = label.length * 7 + 12;
    svg.append(
      svgEl("line", { x1: padL, x2: W - padR, y1: y, y2: y, stroke: "#ffd166", "stroke-dasharray": "6 4" }),
      svgEl("rect", { x: padL, y: y - 9, width, height: 18, rx: 9, fill: "#ffd166" }),
      svgEl("text", { x: padL + width / 2, y: y + 4, "text-anchor": "middle", "font-size": 11, "font-family": "monospace", fill: "#0c0e12" }, label),
    );
  }

  // Date axis labels
  const labelIndices = W < 400 || slice.length < 4
    ? [0, slice.length - 1]
    : [0, Math.floor(slice.length / 2), slice.length - 1];
  for (const idx of labelIndices) {
    const cx = xAt(idx);
    const anchor = idx === 0 ? "start" : idx === slice.length - 1 ? "end" : "middle";
    svg.appendChild(
      svgEl("text", { x: cx, y: H - 6, "text-anchor": anchor, fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, slice[idx].date || ""),
    );
  }

  // Use one focus stop for the plot. Arrow keys select adjacent sessions.
  const bottom = volTop + volH;
  const guide = { stroke: "#e7e2d5", "stroke-dasharray": "4 4", opacity: 0.65 };
  const column = svgEl("rect", { y: padT, width: stepX, height: bottom - padT, fill: "#ffd166", opacity: 0.11 });
  const vertical = svgEl("line", { ...guide, y1: padT, y2: bottom });
  const horizontal = svgEl("line", { ...guide, x1: padL, x2: W - padR });
  const dot = svgEl("circle", { r: 3.6, fill: "#ffd166", stroke: "#0c0e12" });
  const crosshair = svgEl("g", { visibility: "hidden", "pointer-events": "none", "aria-hidden": true },
    column, vertical, horizontal, dot);
  const last = slice.length - 1;
  const describe = (bar) => `${bar.date} · ${pick("收盘", "Close")} ${bar.close}`;
  const hit = svgEl("rect", {
    x: padL, y: padT, width: plotW, height: bottom - padT, fill: "transparent",
    class: "kline-hit", tabindex: 0, role: "slider", "aria-label": pick("交易日", "Trading day"),
    "aria-valuemin": 1, "aria-valuemax": slice.length, "aria-valuenow": slice.length,
    "aria-valuetext": describe(slice[last]),
  });
  let active = null;
  function select(index) {
    if (index === active) return;
    active = index;
    const i = index ?? last;
    const bar = slice[i];
    const x = xAt(i);
    const y = yP(bar.close);
    crosshair.setAttribute("visibility", index === null ? "hidden" : "visible");
    column.setAttribute("x", x - stepX / 2);
    vertical.setAttribute("x1", x);
    vertical.setAttribute("x2", x);
    horizontal.setAttribute("y1", y);
    horizontal.setAttribute("y2", y);
    dot.setAttribute("cx", x);
    dot.setAttribute("cy", y);
    hit.setAttribute("aria-valuenow", i + 1);
    hit.setAttribute("aria-valuetext", describe(bar));
    // The prior close can fall just outside the selected window.
    onHoverBar?.(bar, bars[bars.length - slice.length + i - 1]);
  }
  function track(event) {
    const x = event.touches?.[0]?.clientX ?? event.clientX;
    if (!Number.isFinite(x)) return;
    const { left, width } = hit.getBoundingClientRect();
    if (width > 0) select(Math.max(0, Math.min(last, Math.floor((x - left) / width * slice.length))));
  }
  for (const type of ["pointermove", "mousemove", "click", "touchmove"]) {
    hit.addEventListener(type, track, { passive: true });
  }
  for (const type of ["mouseleave", "blur", "pointercancel"]) {
    hit.addEventListener(type, () => select(null));
  }
  hit.addEventListener("focus", () => select(active ?? last));
  hit.addEventListener("keydown", (event) => {
    const i = active ?? last;
    const next = { ArrowLeft: i - 1, ArrowRight: i + 1, ArrowDown: i - 1, ArrowUp: i + 1, Home: 0, End: last }[event.key];
    if (!Number.isInteger(next)) return;
    event.preventDefault();
    select(Math.max(0, Math.min(last, next)));
  });
  svg.append(crosshair, hit);
  return svg;
}

/**
 * Signature 8-Week Treasury/TGA Forward Reserve Impact chart (matching the user's screenshot #2!).
 * Supports scenario ("tight" | "base" | "loose"), cumulative curve overlay, and clickable weeks.
 */
export function svgLiquidityForward(weeks, { scenario = "base", showCum = true, selectedIdx = 0, onSelect } = {}) {
  const W = 740;
  const H = 260;
  const padL = 46;
  const padR = 16;
  const padT = 34;
  const padB = 50;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "8-Week Liquidity Forward Chart" });

  if (!weeks || weeks.length === 0) return svg;
  const valKey = scenario === "tight" ? "tight_b" : scenario === "loose" ? "loose_b" : "base_b";
  const cumKey = scenario === "tight" ? "cum_tight_b" : scenario === "loose" ? "cum_loose_b" : "cum_base_b";

  const finiteNum = (v) => v !== null && v !== undefined && Number.isFinite(Number(v)) ? Number(v) : null;
  const extVals = [];
  for (const w of weeks) {
    for (const candidate of [w.tight_b, w.base_b, w.loose_b, ...(showCum ? [w[cumKey]] : [])]) {
      const n = finiteNum(candidate);
      if (n !== null) extVals.push(Math.abs(n));
    }
  }
  const maxAbs = Math.max(40, ...extVals) * 1.12;
  const yVal = (v) => padT + (1 - (v + maxAbs) / (2 * maxAbs)) * plotH;
  const zeroY = yVal(0);

  // Horizontal grid & zero line
  for (const v of [maxAbs * 0.75, 0, -maxAbs * 0.75]) {
    const y = yVal(v);
    svg.appendChild(
      svgEl("line", {
        x1: padL,
        x2: W - padR,
        y1: y,
        y2: y,
        stroke: v === 0 ? "#787164" : "#25231c",
        "stroke-width": v === 0 ? 1.3 : 1,
      }),
    );
    svg.appendChild(
      svgEl("text", { x: padL - 6, y: y + 4, "text-anchor": "end", fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, `${v >= 0 ? "+" : ""}${Math.round(v)}`),
    );
  }

  const colW = plotW / weeks.length;
  const barW = Math.min(34, colW * 0.44);
  const cumPts = [];

  weeks.forEach((w, idx) => {
    const cx = padL + (idx + 0.5) * colW;
    const val = finiteNum(w[valKey]);
    const loNum = finiteNum(w.tight_b);
    const hiNum = finiteNum(w.loose_b);
    const cumNum = finiteNum(w[cumKey]);

    // Clickable hit column + active highlight
    const colGroup = svgEl("g", { cursor: "pointer" });
    if (idx === selectedIdx) {
      colGroup.appendChild(
        svgEl("rect", { x: padL + idx * colW + 2, y: 4, width: colW - 4, height: H - 8, fill: "#1d1a11", stroke: "#4d3d18" }),
      );
      colGroup.appendChild(
        svgEl("line", { x1: padL + idx * colW + 2, x2: padL + (idx + 1) * colW - 2, y1: H - 5, y2: H - 5, stroke: "#ffb000", "stroke-width": 2.5 }),
      );
    } else {
      colGroup.appendChild(svgEl("rect", { x: padL + idx * colW, y: 0, width: colW, height: H, fill: "transparent" }));
    }

    if (val !== null) {
      const color = val >= 0 ? "#5ca98c" : "#c76c5b";
      const textCol = val >= 0 ? "#8fe4c2" : "#ff916e";
      colGroup.appendChild(
        svgEl("text", { x: cx, y: 20, "text-anchor": "middle", fill: textCol, "font-size": 12, "font-weight": "700", "font-family": "monospace" }, `${val >= 0 ? "+" : ""}${Math.round(val)}`),
      );
      const yTop = Math.min(zeroY, yVal(val));
      const bh = Math.max(2, Math.abs(yVal(val) - zeroY));
      colGroup.appendChild(svgEl("rect", { x: cx - barW / 2, y: yTop, width: barW, height: bh, fill: color, opacity: "0.86" }));
    } else {
      colGroup.appendChild(
        svgEl("text", { x: cx, y: 20, "text-anchor": "middle", fill: "#787164", "font-size": 11, "font-family": "monospace" }, "—"),
      );
    }

    // Scenario whisker range only when both tight & loose bounds are finite
    if (loNum !== null && hiNum !== null) {
      const yHi = yVal(Math.max(loNum, hiNum));
      const yLo = yVal(Math.min(loNum, hiNum));
      colGroup.appendChild(svgEl("line", { x1: cx, x2: cx, y1: yHi, y2: yLo, stroke: "#e7e2d5", "stroke-width": 1.2 }));
      colGroup.appendChild(svgEl("line", { x1: cx - 5, x2: cx + 5, y1: yHi, y2: yHi, stroke: "#e7e2d5", "stroke-width": 1.2 }));
      colGroup.appendChild(svgEl("line", { x1: cx - 5, x2: cx + 5, y1: yLo, y2: yLo, stroke: "#e7e2d5", "stroke-width": 1.2 }));
    }

    // Week label + localized tag
    colGroup.appendChild(
      svgEl("text", { x: cx, y: H - 28, "text-anchor": "middle", fill: idx === selectedIdx ? "#ffd166" : "#a69e8e", "font-size": 11, "font-family": "monospace" }, w.week),
    );
    const tagTxt = pick(w.tag, w.tag_en || w.tag);
    if (tagTxt) {
      colGroup.appendChild(
        svgEl("text", { x: cx, y: H - 12, "text-anchor": "middle", fill: "#ffb000", "font-size": 11 }, tagTxt),
      );
    }

    if (onSelect) {
      colGroup.addEventListener("click", () => onSelect(idx));
    }
    svg.appendChild(colGroup);

    if (showCum && cumNum !== null) {
      cumPts.push([cx, yVal(cumNum)]);
    }
  });

  // Amber cumulative polyline overlay
  if (showCum && cumPts.length >= 2) {
    svg.appendChild(
      svgEl("polyline", {
        fill: "none",
        stroke: "#ffb000",
        "stroke-width": 2.2,
        points: cumPts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" "),
      }),
    );
    for (const [x, y] of cumPts) {
      svg.appendChild(svgEl("circle", { cx: x, cy: y, r: 4, fill: "#ffb000", stroke: "#0c0e12", "stroke-width": 1.2 }));
    }
  }

  return svg;
}

/**
 * Dual-line SVG chart (e.g., Portfolio Cumulative Return vs SPY Benchmark, or VIX vs Ratio).
 */
export function svgDualLineChart(points, {
  keyA, keyB, dateKey, colorA = "#ffb000", colorB = "#38bdf8", unit = "%", ratioAxis = false, onInspect = null,
} = {}) {
  const W = 720;
  const H = 200;
  const padL = 54;
  const padR = ratioAxis ? 54 : 16;
  const padT = 14;
  const padB = 26;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}` });
  const valid = (points || []).filter((p) => Number.isFinite(p[keyA]));
  if (valid.length < 2) {
    svg.appendChild(svgEl("text", { x: 20, y: 100, fill: "#a69e8e", "font-size": 12 }, pick("暂无足够历史曲线点", "Insufficient history points")));
    return svg;
  }
  let minV = Infinity;
  let maxV = -Infinity;
  // Keep parity visible on the independent right axis for VIX / VIX3M.
  let minRatio = 0.995;
  let maxRatio = 1.005;
  for (const p of valid) {
    minV = Math.min(minV, p[keyA]);
    maxV = Math.max(maxV, p[keyA]);
    if (!keyB || !Number.isFinite(p[keyB])) continue;
    if (ratioAxis) {
      minRatio = Math.min(minRatio, p[keyB]);
      maxRatio = Math.max(maxRatio, p[keyB]);
    } else {
      minV = Math.min(minV, p[keyB]);
      maxV = Math.max(maxV, p[keyB]);
    }
  }
  const span = maxV - minV || 1;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const xAt = (i) => padL + (i / (valid.length - 1)) * plotW;
  const yAt = (v) => padT + (1 - (v - minV) / span) * plotH;
  const yRatio = (v) => padT + (maxRatio - v) / (maxRatio - minRatio) * plotH;

  for (const frac of [0, 0.5, 1]) {
    const y = padT + plotH * (1 - frac);
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: y, y2: y, stroke: "#25231c", "stroke-dasharray": "3 3" }));
    svg.appendChild(
      svgEl("text", { x: padL - 6, y: y + 4, "text-anchor": "end", fill: ratioAxis ? colorA : "#a69e8e", "font-size": 10, "font-family": "monospace" }, `${(minV + span * frac).toFixed(1)}${unit}`),
    );
    if (ratioAxis) {
      svg.append(svgEl("text", { x: W - padR + 6, y: y + 4, fill: colorB, "font-size": 10, "font-family": "monospace" },
        (minRatio + (maxRatio - minRatio) * frac).toFixed(3)));
    }
  }
  if (ratioAxis) {
    svg.append(svgEl("line", { x1: padL, x2: W - padR, y1: yRatio(1), y2: yRatio(1), stroke: colorB, opacity: 0.5, "stroke-dasharray": "2 4" }));
  }
  if (minV < 0 && maxV > 0) {
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: yAt(0), y2: yAt(0), stroke: "#787164", "stroke-dasharray": "4 3" }));
  }

  const ptsA = valid.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p[keyA]).toFixed(1)}`).join(" ");
  svg.appendChild(svgEl("polyline", { fill: "none", stroke: colorA, "stroke-width": 2.2, points: ptsA }));

  if (keyB) {
    // Never connect observations through a missing interval.
    const segment = [];
    valid.forEach((p, i) => {
      if (!Number.isFinite(p[keyB])) return;
      const x = xAt(i), y = ratioAxis ? yRatio(p[keyB]) : yAt(p[keyB]);
      segment.push(`${x.toFixed(1)},${y.toFixed(1)}`);
      if (Number.isFinite(valid[i + 1]?.[keyB])) return;
      svg.appendChild(segment.length === 1
        ? svgEl("circle", { cx: x, cy: y, r: 2, fill: colorB })
        : svgEl("polyline", { fill: "none", stroke: colorB, "stroke-width": 1.7, "stroke-dasharray": "5 3", points: segment.join(" ") }));
      segment.length = 0;
    });
  }

  for (const [idx, anchor] of [[0, "start"], [valid.length - 1, "end"]]) {
    svg.appendChild(
      svgEl("text", { x: xAt(idx), y: H - 6, "text-anchor": anchor, fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, valid[idx][dateKey] || ""),
    );
  }

  if (typeof onInspect === "function") {
    const cursor = svgEl("line", {
      x1: xAt(valid.length - 1).toFixed(1),
      x2: xAt(valid.length - 1).toFixed(1),
      y1: padT,
      y2: padT + plotH,
      stroke: "#ffd166",
      "stroke-dasharray": "3 3",
    });
    const dotA = svgEl("circle", { r: 4, fill: colorA, stroke: "#0c0e12", "stroke-width": 1.4 });
    const dotB = svgEl("circle", { r: 3.8, fill: colorB, stroke: "#0c0e12", "stroke-width": 1.4, visibility: "hidden" });
    svg.append(cursor, dotB, dotA);

    const setScrubIndex = (rawIdx) => {
      const idx = Math.max(0, Math.min(valid.length - 1, Number(rawIdx) || 0));
      const x = xAt(idx).toFixed(1);
      cursor.setAttribute("x1", x);
      cursor.setAttribute("x2", x);
      dotA.setAttribute("cx", x);
      dotA.setAttribute("cy", yAt(valid[idx][keyA]).toFixed(1));
      if (keyB && Number.isFinite(valid[idx][keyB])) {
        const yb = ratioAxis ? yRatio(valid[idx][keyB]) : yAt(valid[idx][keyB]);
        dotB.setAttribute("cx", x);
        dotB.setAttribute("cy", yb.toFixed(1));
        dotB.setAttribute("visibility", "visible");
      } else {
        dotB.setAttribute("visibility", "hidden");
      }
      return idx;
    };
    const handlePointer = (event) => {
      const box = svg.getBoundingClientRect?.();
      if (!box || !box.width) return;
      const svgX = ((event.clientX - box.left) / box.width) * W;
      const frac = Math.max(0, Math.min(1, (svgX - padL) / plotW));
      onInspect(Math.round(frac * (valid.length - 1)));
    };
    svg.onpointermove = handlePointer;
    svg.onpointerdown = handlePointer;
    setScrubIndex(valid.length - 1);
    svg.scrubPoints = valid;
    svg.setScrubIndex = setScrubIndex;
  }
  return svg;
}

/** A common zero line and symmetric scale keep positive and negative excess returns comparable. */
export function svgSectorStrengthBars(rows, { horizon = "20d" } = {}) {
  const key = `excess_${horizon}_pct`;
  const width = 510, rowHeight = 30, height = 28 + rowHeight * rows.length;
  const zero = 300, halfSpan = 130;
  const values = rows.map(row => row[key]).filter(Number.isFinite);
  const largest = Math.max(0, ...values.map(Math.abs)) || 1;
  const period = horizon.toUpperCase();
  const svg = svgEl("svg", {
    viewBox: `0 0 ${width} ${height}`, role: "img", "font-size": 13, "font-family": "monospace",
    "aria-label": pick(`${period} 板块相对 SPY 超额收益`, `${period} sector excess returns vs SPY`),
  });
  svg.append(
    svgEl("text", { x: 8, y: 17, fill: "#a69e8e" }, pick("板块", "Sector")),
    svgEl("text", { x: zero, y: 17, fill: "#a69e8e", "text-anchor": "middle" }, "0%"),
    svgEl("line", { x1: zero, x2: zero, y1: 24, y2: height, stroke: "#787164" }),
    svgEl("text", { x: width - 8, y: 17, fill: "#a69e8e", "text-anchor": "end" }, period),
  );
  rows.forEach((row, i) => {
    const y = 26 + (i + 0.5) * rowHeight;
    const value = row[key];
    const color = value > 0 ? "#00d97e" : value < 0 ? "#ff6b6b" : "#a69e8e";
    svg.append(
      svgEl("text", { x: 8, y: y + 4, fill: "#e7e2d5", "font-weight": 700 }, row.symbol),
      svgEl("text", { x: 53, y: y + 4, fill: "#c9bfad", "font-family": "sans-serif" }, pick(row.name_zh, row.name_en)),
    );
    if (Number.isFinite(value)) {
      const dx = value / largest * halfSpan;
      svg.append(value === 0
        ? svgEl("circle", { cx: zero, cy: y, r: 2.5, fill: color })
        : svgEl("rect", { x: zero + Math.min(0, dx), y: y - 7, width: Math.abs(dx), height: 14, fill: color }));
    }
    svg.append(svgEl("text", { x: width - 8, y: y + 4, fill: color, "text-anchor": "end" }, fmtSigned(value, 2, "%")));
  });
  return svg;
}

/** Group annual time-weighted returns against the same year's SPY return. */
export function svgAnnualReturnsChart(rows) {
  const portfolio = pick("组合", "Portfolio");
  const width = Math.max(460, (rows?.length || 0) * 132 + 40);
  const svg = svgEl("svg", {
    class: "annual-returns", width, viewBox: `0 0 ${width} 220`, role: "img",
    "aria-label": pick("组合与 SPY 年度收益率", "Annual returns, portfolio vs SPY"),
    "font-size": 12, "font-family": "monospace", "text-anchor": "middle",
  });
  if (!rows?.length) {
    svg.append(svgEl("text", { x: width / 2, y: 110, fill: "#a69e8e" }, pick("暂无年度收益", "No annual returns")));
    return svg;
  }

  const values = rows.flatMap(row => [row.portfolio_return_pct, row.benchmark_return_pct]).filter(Number.isFinite);
  const low = Math.min(0, ...values);
  const high = Math.max(0, ...values);
  const yAt = value => high === low ? 110 : 48 + (high - value) / (high - low) * 124;
  const zero = yAt(0);
  svg.append(
    svgEl("text", { x: 20, y: 18, fill: "#ffb000", "text-anchor": "start" },
      svgEl("tspan", { fill: "#00d97e" }, "▲"), svgEl("tspan", { fill: "#ff6b6b" }, "▼"), ` ${portfolio}`),
    svgEl("text", { x: 126, y: 18, fill: "#38bdf8", "text-anchor": "start" }, "▮ SPY"),
    svgEl("line", { x1: 24, x2: width - 8, y1: zero, y2: zero, stroke: "#787164" }),
    svgEl("text", { x: 12, y: zero + 4, fill: "#a69e8e" }, "0%"),
  );

  const step = (width - 40) / rows.length;
  rows.forEach(({ year, portfolio_return_pct: own, benchmark_return_pct: spy }, index) => {
    const center = 32 + (index + 0.5) * step;
    const color = own > 0 ? "#00d97e" : own < 0 ? "#ff6b6b" : "#ffb000";
    for (const [value, series, fill, x] of [[own, portfolio, color, center - 30], [spy, "SPY", "#38bdf8", center + 30]]) {
      if (!Number.isFinite(value)) {
        svg.append(svgEl("text", { x, y: zero - 8, fill: "#a69e8e" }, "—"));
        continue;
      }
      const y = yAt(value);
      svg.append(
        svgEl("rect", { x: x - 23, y: Math.min(y, zero), width: 46, height: Math.abs(y - zero), fill },
          svgEl("title", {}, `${year} · ${series} ${fmtSigned(value, 2, "%")}`)),
        svgEl("text", { x, y: y + (value < 0 ? 16 : -8), fill }, fmtSigned(value, 1, "%")),
      );
    }
    svg.append(svgEl("text", { x: center, y: 212, fill: "#e7e2d5" }, year));
  });
  return svg;
}

/**
 * Single series area + line SVG chart. Spreads can include a zero reference.
 */
export function svgAreaLineChart(points, { valueKey = "value", dateKey = "date", stroke = "#ffb000", height = 160, zeroLine = false } = {}) {
  const W = 680;
  const H = height;
  const padL = 50;
  const padR = 14;
  const padT = 12;
  const padB = 22;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}` });
  const finite = p => Number.isFinite(p?.[valueKey]);
  const vals = (points || []).filter(finite).map(p => p[valueKey]);
  if (!vals.length) {
    svg.appendChild(svgEl("text", { x: 18, y: H / 2, fill: "#a69e8e", "font-size": 12 }, pick("暂无足够观测点", "Insufficient observations")));
    return svg;
  }
  // Trim leading/trailing gaps but keep internal missing periods on the time axis.
  const visible = points.slice(points.findIndex(finite), points.findLastIndex(finite) + 1);
  if (zeroLine) vals.push(0);
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = maxV - minV || 1;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const xAt = (i) => padL + (visible.length === 1 ? 0.5 : i / (visible.length - 1)) * plotW;
  const yAt = (v) => padT + (1 - (v - minV) / span) * plotH;

  for (const frac of [0, 0.5, 1]) {
    const y = padT + plotH * (1 - frac);
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: y, y2: y, stroke: "#25231c" }));
    svg.appendChild(
      svgEl("text", { x: padL - 6, y: y + 4, "text-anchor": "end", fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, (minV + span * frac).toFixed(2)),
    );
  }

  const baseline = (zeroLine ? yAt(0) : padT + plotH).toFixed(1);
  if (zeroLine) {
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: baseline, y2: baseline, stroke: "#91bff7", "stroke-dasharray": "5 3" }));
  }
  const segment = [];
  visible.forEach((point, i) => {
    if (!finite(point)) return;
    const x = xAt(i).toFixed(1), y = yAt(point[valueKey]).toFixed(1);
    segment.push([x, y]);
    if (finite(visible[i + 1])) return;
    if (segment.length === 1) {
      svg.appendChild(svgEl("circle", { cx: x, cy: y, r: 2.5, fill: stroke }));
    } else {
      const linePath = `M${segment.join(" L")}`;
      const areaPath = `${linePath} L${x},${baseline} L${segment[0][0]},${baseline} Z`;
      svg.append(
        svgEl("path", { d: areaPath, fill: stroke, opacity: "0.14" }),
        svgEl("path", { d: linePath, fill: "none", stroke, "stroke-width": 2 }),
      );
    }
    segment.length = 0;
  });

  const labels = visible.length === 1 ? [[0, "middle"]] : [[0, "start"], [visible.length - 1, "end"]];
  for (const [idx, anchor] of labels) {
    svg.appendChild(
      svgEl("text", { x: xAt(idx), y: H - 5, "text-anchor": anchor, fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, visible[idx][dateKey] || ""),
    );
  }
  return svg;
}

/**
 * Pure SVG allocation donut ring (zero inline conic-gradient needed).
 * Supports optional interactive segment highlighting (`activeIndex`, `onSelect`).
 */
export function svgAllocationDonut(entries, centerMain, centerSub, { activeIndex = -1, onSelect } = {}) {
  const svg = svgEl("svg", { viewBox: "0 0 180 180", width: 180, height: 180, role: "img", "aria-label": `${centerMain} ${centerSub}` });
  const r = 64;
  const C = 2 * Math.PI * r;
  let offset = 0;

  svg.appendChild(svgEl("circle", { cx: 90, cy: 90, r, fill: "none", stroke: "#181a20", "stroke-width": 22 }));
  entries.forEach(([label, weight], idx) => {
    const frac = Math.max(0, Math.min(1, Number(weight) || 0));
    if (frac <= 0) return;
    const len = frac * C;
    const isActive = activeIndex === idx;
    const dimmed = activeIndex >= 0 && !isActive;
    const attrs = {
      cx: 90,
      cy: 90,
      r,
      fill: "none",
      stroke: PALETTE[idx % PALETTE.length],
      "stroke-width": isActive ? 26 : 22,
      "stroke-dasharray": `${len.toFixed(2)} ${(C - len).toFixed(2)}`,
      "stroke-dashoffset": (-offset).toFixed(2),
      opacity: dimmed ? "0.28" : "1",
      transform: "rotate(-90 90 90)",
      "data-segment": String(idx),
    };
    if (onSelect) {
      attrs.onclick = () => onSelect(idx);
    }
    const seg = svgEl("circle", attrs, svgEl("title", {}, `${label}: ${(frac * 100).toFixed(1)}%`));
    svg.appendChild(seg);
    offset += len;
  });

  svg.appendChild(svgEl("text", { x: 90, y: 88, "text-anchor": "middle", fill: "#ffd166", "font-size": centerMain.length > 6 ? 16 : 22, "font-weight": "700", "font-family": "monospace" }, centerMain));
  svg.appendChild(svgEl("text", { x: 90, y: 106, "text-anchor": "middle", fill: "#a69e8e", "font-size": 11 }, centerSub));
  return svg;
}

/**
 * Single-year daily P&L / TWR curve with calendar-day-aligned prior-year overlay.
 * Mirrors personal Slopberg's pnl-chart.js in pure CSP-safe SVG.
 */
export function svgSingleYearCurve(
  currentRows,
  priorRows,
  {
    valueKey = "ytd_return_pct",
    unit = "%",
    showPrior = true,
    yearLabel = "",
    priorLabel = "",
    onInspect = null,
  } = {},
) {
  const W = 760;
  const H = 220;
  const padL = 68;
  const padR = 16;
  const padT = 26;
  const padB = 26;
  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    role: "img",
    "aria-label": pick(`${yearLabel} 单年逐日曲线`, `${yearLabel} Daily Curve`),
  });
  const rows = (currentRows || []).filter((r) => Number.isFinite(r?.[valueKey]));
  if (rows.length < 2) {
    svg.appendChild(svgEl("text", { x: 24, y: H / 2, fill: "#a69e8e", "font-size": 12 }, pick("该年度样本不足（需至少 2 个交易日）", "Insufficient sessions for this year")));
    svg.scrubRows = rows;
    svg.alignedPriorRows = [];
    svg.setScrubIndex = () => 0;
    return svg;
  }

  // Align prior-year observations by calendar month-day (MM-DD) without look-ahead
  const prior = showPrior && Array.isArray(priorRows) && priorRows.length ? priorRows : [];
  let pIdx = 0;
  const alignedPriorRows = rows.map((row) => {
    const mmdd = row.mmdd || String(row.date || "").slice(5);
    while (pIdx < prior.length && (prior[pIdx].mmdd || String(prior[pIdx].date || "").slice(5)) <= mmdd) {
      pIdx++;
    }
    return pIdx > 0 ? prior[pIdx - 1] : null;
  });
  const alignedPrior = alignedPriorRows.map((m) => (m && Number.isFinite(m[valueKey]) ? m[valueKey] : null));

  const vals = [0, ...rows.map((r) => r[valueKey]), ...alignedPrior.filter(Number.isFinite)];
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = maxV - minV || 1;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const xAt = (i) => padL + (i / (rows.length - 1)) * plotW;
  const yAt = (v) => padT + (1 - (v - minV) / span) * plotH;
  const fmtTick = (v) => (unit === "%" ? `${v.toFixed(1)}%` : `${v >= 0 ? "+" : ""}${Math.round(v).toLocaleString()}`);

  // Legend
  svg.appendChild(svgEl("text", { x: padL, y: 15, fill: "#ffb000", "font-size": 11, "font-family": "monospace" }, `━ ${yearLabel || pick("当年", "Current")}`));
  if (alignedPrior.some(Number.isFinite)) {
    svg.appendChild(svgEl("text", { x: padL + 110, y: 15, fill: "#38bdf8", "font-size": 11, "font-family": "monospace" }, `┄ ${priorLabel || pick("去年同期", "Prior Year")}`));
  }

  for (const frac of [0, 0.5, 1]) {
    const v = minV + span * frac;
    const y = yAt(v);
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: y, y2: y, stroke: "#25231c", "stroke-dasharray": "3 3" }));
    svg.appendChild(svgEl("text", { x: padL - 6, y: y + 4, "text-anchor": "end", fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, fmtTick(v)));
  }

  const zeroY = yAt(0);
  svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: zeroY, y2: zeroY, stroke: "#6c6558" }));

  // Prior year overlay (dashed cyan-blue matching personal Slopberg)
  const priorPts = [];
  alignedPrior.forEach((v, i) => {
    if (Number.isFinite(v)) priorPts.push(`${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`);
  });
  if (priorPts.length >= 2) {
    svg.appendChild(svgEl("polyline", { fill: "none", stroke: "#62cef5", "stroke-width": 1.65, "stroke-dasharray": "6 4", points: priorPts.join(" ") }));
  }

  // Current year line + subtle zero-anchored area fill
  const curPts = rows.map((r, i) => `${xAt(i).toFixed(1)},${yAt(r[valueKey]).toFixed(1)}`);
  const lastVal = rows[rows.length - 1][valueKey];
  const strokeCol = lastVal < 0 ? "#ff6b6b" : "#ffb000";
  const areaD = `M${curPts.join(" L")} L${xAt(rows.length - 1).toFixed(1)},${zeroY.toFixed(1)} L${xAt(0).toFixed(1)},${zeroY.toFixed(1)} Z`;
  svg.append(
    svgEl("path", { d: areaD, fill: strokeCol, opacity: "0.12" }),
    svgEl("polyline", { fill: "none", stroke: strokeCol, "stroke-width": 2.1, points: curPts.join(" ") }),
  );

  // Interactive pure-SVG crosshair & focus dots (zero inline style attributes)
  const cursor = svgEl("line", {
    class: "pnl-cursor",
    x1: xAt(rows.length - 1).toFixed(1),
    x2: xAt(rows.length - 1).toFixed(1),
    y1: padT,
    y2: padT + plotH,
    stroke: "#ffd166",
    "stroke-dasharray": "3 3",
  });
  const priorDot = svgEl("circle", {
    r: 4,
    fill: "#62cef5",
    stroke: "#0c0e12",
    "stroke-width": 1.5,
    visibility: "hidden",
  });
  const curDot = svgEl("circle", {
    r: 4.5,
    fill: strokeCol,
    stroke: "#0c0e12",
    "stroke-width": 1.5,
  });
  svg.append(cursor, priorDot, curDot);

  // Date axis labels
  for (const [idx, anchor] of [[0, "start"], [Math.floor(rows.length / 2), "middle"], [rows.length - 1, "end"]]) {
    svg.appendChild(
      svgEl("text", { x: xAt(idx), y: H - 6, "text-anchor": anchor, fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, rows[idx].date || ""),
    );
  }

  function setScrubIndex(rawIndex) {
    const idx = Math.max(0, Math.min(rows.length - 1, Number(rawIndex) || 0));
    const x = xAt(idx).toFixed(1);
    const y = yAt(rows[idx][valueKey]).toFixed(1);
    cursor.setAttribute("x1", x);
    cursor.setAttribute("x2", x);
    curDot.setAttribute("cx", x);
    curDot.setAttribute("cy", y);
    const pv = alignedPrior[idx];
    if (Number.isFinite(pv)) {
      priorDot.setAttribute("cx", x);
      priorDot.setAttribute("cy", yAt(pv).toFixed(1));
      priorDot.setAttribute("visibility", "visible");
    } else {
      priorDot.setAttribute("visibility", "hidden");
    }
    return idx;
  }

  if (typeof onInspect === "function") {
    const handlePointer = (event) => {
      const box = svg.getBoundingClientRect?.();
      if (!box || !box.width) return;
      const svgX = ((event.clientX - box.left) / box.width) * W;
      const frac = Math.max(0, Math.min(1, (svgX - padL) / plotW));
      onInspect(Math.round(frac * (rows.length - 1)));
    };
    svg.onpointermove = handlePointer;
    svg.onpointerdown = handlePointer;
  }

  setScrubIndex(rows.length - 1);
  svg.scrubRows = rows;
  svg.alignedPriorRows = alignedPriorRows;
  svg.setScrubIndex = setScrubIndex;
  return svg;
}

export function allocationColor(index) {
  return PALETTE[index % PALETTE.length];
}

/**
 * Pure SVG valuation range scale bar.
 */
export function svgValuationRangeBar(low, high, current) {
  const svg = svgEl("svg", { viewBox: "0 0 220 18", width: 220, height: 18 });
  svg.appendChild(svgEl("rect", { x: 4, y: 6, width: 212, height: 6, rx: 3, fill: "#1b1d24", stroke: "#4d3d18" }));
  if (Number.isFinite(low) && Number.isFinite(high) && high > low && Number.isFinite(current)) {
    const frac = Math.max(0, Math.min(1, (current - low) / (high - low)));
    const x = 6 + frac * 208;
    const col = frac < 0.3 ? "#00d97e" : frac > 0.75 ? "#ff6b6b" : "#ffb000";
    svg.appendChild(svgEl("rect", { x: 6, y: 7, width: Math.max(2, x - 6), height: 4, rx: 2, fill: col, opacity: "0.55" }));
    svg.appendChild(svgEl("circle", { cx: x, cy: 9, r: 5, fill: col, stroke: "#0c0e12", "stroke-width": 1.5 }));
  }
  return svg;
}

/**
 * Pure SVG breadth horizontal bar gauge (0..100%).
 */
export function svgBreadthGauge(pct) {
  const svg = svgEl("svg", { viewBox: "0 0 200 14", width: 200, height: 14 });
  svg.appendChild(svgEl("rect", { x: 0, y: 3, width: 200, height: 8, rx: 2, fill: "#1a1c22" }));
  if (Number.isFinite(pct)) {
    const clamped = Math.max(0, Math.min(100, Number(pct)));
    const col = clamped >= 60 ? "#00d97e" : clamped <= 35 ? "#ff6b6b" : "#ffb000";
    svg.appendChild(svgEl("rect", { x: 0, y: 3, width: (clamped * 2).toFixed(1), height: 8, rx: 2, fill: col }));
  }
  svg.appendChild(svgEl("line", { x1: 100, x2: 100, y1: 1, y2: 13, stroke: "#a69e8e", "stroke-dasharray": "2 2" }));
  return svg;
}

/**
 * Authentic Fed Live Hawk-Dove Thermometer (-10 Dovish to +10 Hawkish) in pure SVG.
 */
export function svgHawkDoveMeter(netScore) {
  const clamped = Math.max(-10, Math.min(10, Number(netScore) || 0));
  const svg = svgEl("svg", { viewBox: "0 0 560 44", role: "img", "aria-label": `Hawk-Dove Score ${clamped}` });
  const xStart = 12;
  const width = 536;
  const mid = xStart + width / 2;
  const pinX = xStart + ((clamped + 10) / 20) * width;
  const fillCol = clamped > 1 ? "#ff6b6b" : clamped < -1 ? "#00d97e" : "#ffb000";

  svg.appendChild(svgEl("rect", { x: xStart, y: 12, width, height: 12, rx: 3, fill: "#14161b", stroke: "#4d3d18" }));
  svg.appendChild(svgEl("rect", { x: Math.min(mid, pinX), y: 13, width: Math.abs(pinX - mid), height: 10, fill: fillCol, opacity: "0.7" }));
  svg.appendChild(svgEl("line", { x1: mid, x2: mid, y1: 8, y2: 28, stroke: "#a69e8e", "stroke-width": 1.5 }));
  svg.appendChild(svgEl("circle", { cx: pinX, cy: 18, r: 6.5, fill: fillCol, stroke: "#000", "stroke-width": 2 }));

  svg.appendChild(svgEl("text", { x: xStart, y: 40, fill: "#6ce3b2", "font-size": 10 }, pick("-10 强偏鸽", "-10 Dovish")));
  svg.appendChild(svgEl("text", { x: mid, y: 40, "text-anchor": "middle", fill: "#a69e8e", "font-size": 10 }, pick("0 中性", "0 Neutral")));
  svg.appendChild(svgEl("text", { x: xStart + width, y: 40, "text-anchor": "end", fill: "#ff9290", "font-size": 10 }, pick("+10 强偏鹰", "+10 Hawkish")));
  return svg;
}

/**
 * Compact 4-week Wednesday WoW reserve delta mini bar chart (pure CSP-safe SVG, zero inline style).
 */
export function svgMiniReserveBars(wowBars) {
  const rows = (wowBars || []).filter(r => Number.isFinite(r?.change_b));
  const W = 240;
  const H = 56;
  const midY = 23;
  const svg = svgEl("svg", {
    viewBox: `0 0 ${W} ${H}`,
    class: "lq-mini-svg",
    role: "img",
    "aria-label": rows.map(r => `${(r.date || "").slice(5)} ${fmtSigned(r.change_b, 1)}B`).join(", "),
  });
  if (!rows.length) return svg;
  const peak = Math.max(1, ...rows.map(r => Math.abs(r.change_b)));
  svg.appendChild(svgEl("line", { x1: 6, x2: W - 6, y1: midY, y2: midY, stroke: "#615b4f", "stroke-width": 1 }));
  const colW = (W - 12) / rows.length;
  rows.forEach((r, i) => {
    const cx = 6 + (i + 0.5) * colW;
    const h = Math.max(2, (Math.abs(r.change_b) / peak) * 18);
    const y = r.change_b >= 0 ? midY - h : midY;
    const fill = r.change_b > 0 ? "#8fe4c2" : r.change_b < 0 ? "#ff916e" : "#b8b5aa";
    svg.append(
      svgEl("rect", { x: (cx - colW * 0.24).toFixed(1), y: y.toFixed(1), width: (colW * 0.48).toFixed(1), height: h.toFixed(1), fill },
        svgEl("title", {}, `${r.date}: ${fmtSigned(r.change_b, 1)}B`)),
      svgEl("text", { x: cx.toFixed(1), y: H - 4, "text-anchor": "middle", fill, "font-size": 10.5, "font-family": "monospace" },
        `${fmtSigned(r.change_b, 1)}B`),
    );
  });
  return svg;
}

/**
 * Dual-line Funding Spreads + bottom SRF volume bar chart on shared date scale (pure CSP-safe SVG).
 * Always draws a dashed 0.00 reference line and start/end dates for readability and test invariants.
 */
export function svgFundingMultiChart(
  points,
  { mode = "market", selectedDate = null, onSelectDate = null, height = 250 } = {},
) {
  const W = 720;
  const H = height;
  const padL = 70;
  const padR = 16;
  const padT = 14;
  const hasSrf = (points || []).some(p => Number.isFinite(p?.srf_b));
  const spreadH = hasSrf ? H - 98 : H - 40;
  const srfTop = padT + spreadH + 26;
  const srfH = hasSrf ? 44 : 0;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, class: "lq-funding-svg" });

  const cfg = mode === "tail"
    ? { k1: "sofr_p99_bp", k2: "sofr_tail_bp", l1: "SOFR P99 − IORB", l2: "P99 − SOFR" }
    : mode === "sofr_effr"
      ? { k1: "sofr_effr_bp", k2: null, l1: "SOFR − EFFR", l2: null }
      : { k1: "sofr_iorb_bp", k2: "effr_iorb_bp", l1: "SOFR − IORB", l2: "EFFR − IORB" };

  const visible = (points || []).filter(p => Number.isFinite(p?.[cfg.k1]) || (cfg.k2 && Number.isFinite(p?.[cfg.k2])));
  if (!visible.length) {
    svg.appendChild(svgEl("text", { x: 18, y: H / 2, fill: "#a69e8e", "font-size": 12 }, pick("暂无足够观测点", "Insufficient observations")));
    return svg;
  }

  const spreadVals = visible.flatMap(p => [p[cfg.k1], cfg.k2 ? p[cfg.k2] : null]).filter(Number.isFinite);
  spreadVals.push(0);
  const top = Math.max(1, ...spreadVals);
  const bottom = Math.min(0, ...spreadVals);
  const span = top - bottom || 1;
  const plotW = W - padL - padR;
  const xAt = i => padL + (visible.length === 1 ? 0.5 : i / (visible.length - 1)) * plotW;
  const yAt = v => padT + (1 - (v - bottom) / span) * spreadH;

  // Grid & Y-axis labels (always include 0.00)
  const yTicks = [top, 0];
  if (bottom < -0.2) yTicks.push(bottom);
  for (const tv of yTicks) {
    const y = yAt(tv);
    const isZero = tv === 0;
    svg.appendChild(svgEl("line", {
      x1: padL, x2: W - padR, y1: y.toFixed(1), y2: y.toFixed(1),
      stroke: isZero ? "#91bff7" : "#25231c",
      "stroke-dasharray": isZero ? "5 3" : null,
    }));
    svg.appendChild(svgEl("text", {
      x: padL - 7, y: (y + 3.5).toFixed(1), "text-anchor": "end", fill: "#a69e8e", "font-size": 10, "font-family": "monospace",
    }, tv.toFixed(2)));
  }

  const selIdx = selectedDate ? Math.max(0, visible.findIndex(p => p.date === selectedDate)) : visible.length - 1;
  const activeIdx = selIdx >= 0 ? selIdx : visible.length - 1;

  // Bottom SRF bars
  if (hasSrf) {
    const srfVals = visible.map(p => p.srf_b).filter(Number.isFinite);
    const peakSrf = Math.max(0.5, ...srfVals);
    const barW = Math.max(2, Math.min(14, (plotW / visible.length) * 0.62));
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: srfTop, y2: srfTop, stroke: "#25231c" }));
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: srfTop + srfH, y2: srfTop + srfH, stroke: "#343434" }));
    svg.appendChild(svgEl("text", { x: padL - 7, y: srfTop + 4, "text-anchor": "end", fill: "#8ba4be", "font-size": 9.5, "font-family": "monospace" },
      `SRF ${peakSrf >= 1 ? peakSrf.toFixed(1) : peakSrf.toFixed(2)}B`));
    svg.appendChild(svgEl("text", { x: padL - 7, y: srfTop + srfH + 3, "text-anchor": "end", fill: "#8ba4be", "font-size": 9.5, "font-family": "monospace" }, "0"));
    visible.forEach((p, i) => {
      if (!Number.isFinite(p.srf_b) || p.srf_b <= 0) return;
      const h = Math.max(2, (p.srf_b / peakSrf) * srfH);
      svg.appendChild(svgEl("rect", {
        x: (xAt(i) - barW / 2).toFixed(1),
        y: (srfTop + srfH - h).toFixed(1),
        width: barW.toFixed(1),
        height: h.toFixed(1),
        fill: i === activeIdx ? "#ffd166" : "#65819d",
      }, svgEl("title", {}, `${p.date} · SRF $${p.srf_b.toFixed(2)}B`)));
    });
  }

  // Cursor line
  const curX = xAt(activeIdx).toFixed(1);
  svg.appendChild(svgEl("line", {
    x1: curX, x2: curX, y1: padT - 2, y2: hasSrf ? srfTop + srfH : padT + spreadH,
    stroke: "#a9a69b", "stroke-dasharray": "2 3",
  }));

  const drawSeries = (key, stroke, dashed = false, fillArea = false) => {
    if (!key) return;
    const seg = [];
    const flush = () => {
      if (!seg.length) return;
      if (seg.length === 1) {
        svg.appendChild(svgEl("circle", { cx: seg[0][0], cy: seg[0][1], r: 2.8, fill: stroke }));
      } else {
        const d = `M${seg.map(pt => pt.join(",")).join(" L")}`;
        if (fillArea) {
          const baseY = yAt(0).toFixed(1);
          svg.appendChild(svgEl("path", { d: `${d} L${seg[seg.length - 1][0]},${baseY} L${seg[0][0]},${baseY} Z`, fill: stroke, opacity: "0.13" }));
        }
        svg.appendChild(svgEl("path", {
          d, fill: "none", stroke, "stroke-width": dashed ? 1.8 : 2.1,
          "stroke-dasharray": dashed ? "5 3" : null,
        }));
      }
      seg.length = 0;
    };
    visible.forEach((p, i) => {
      if (!Number.isFinite(p[key])) { flush(); return; }
      const x = xAt(i).toFixed(1), y = yAt(p[key]).toFixed(1);
      seg.push([x, y]);
      if (i === activeIdx || visible.length <= 20) {
        svg.appendChild(svgEl("circle", { cx: x, cy: y, r: i === activeIdx ? 4 : 2.1, fill: stroke }));
      }
    });
    flush();
  };

  drawSeries(cfg.k2, "#91bff7", true, false);
  drawSeries(cfg.k1, "#ffb000", false, !cfg.k2);

  // X-axis date ticks (always full ISO dates for start/end so tests & users read cleanly)
  const midIdx = Math.floor(visible.length / 2);
  const xTicks = visible.length === 1
    ? [[0, "middle"]]
    : visible.length > 4
      ? [[0, "start"], [midIdx, "middle"], [visible.length - 1, "end"]]
      : [[0, "start"], [visible.length - 1, "end"]];
  for (const [idx, anchor] of xTicks) {
    svg.appendChild(svgEl("text", {
      x: xAt(idx).toFixed(1), y: H - 4, "text-anchor": anchor, fill: "#a69e8e", "font-size": 10, "font-family": "monospace",
    }, visible[idx].date || ""));
  }

  if (typeof onSelectDate === "function") {
    svg.addEventListener("click", ev => {
      const box = svg.getBoundingClientRect?.();
      if (!box || !box.width) return;
      const svgX = ((ev.clientX - box.left) / box.width) * W;
      const frac = Math.max(0, Math.min(1, (svgX - padL) / plotW));
      const idx = Math.round(frac * (visible.length - 1));
      if (visible[idx]?.date) onSelectDate(visible[idx].date);
    });
  }
  return svg;
}
