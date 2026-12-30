import { pick, svgEl } from "./core.js";

const PALETTE = [
  "#ffb000", "#38bdf8", "#00d97e", "#ff6b6b", "#ffd166", "#2dd4bf",
  "#fb923c", "#818cf8", "#a3e635", "#f472b6",
];

/**
 * Interactive OHLCV candlestick K-line chart with SMA20/50/200 overlays & volume histogram.
 * Pure SVG — zero inline CSS style attributes (100% CSP style-src 'self' safe).
 */
export function svgCandlestickKline(bars) {
  const W = 820;
  const H = 310;
  const padL = 56;
  const padR = 16;
  const padT = 16;
  const priceH = 205;
  const volTop = padT + priceH + 12;
  const volH = 52;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "K-Line OHLCV Chart" });

  if (!bars || bars.length < 2) {
    svg.appendChild(svgEl("text", { x: 24, y: 120, fill: "#a69e8e", "font-size": 13 }, pick("暂无足够 K 线数据", "Insufficient OHLCV bars")));
    return svg;
  }

  const slice = bars.slice(-140);
  const lows = slice.map((b) => Number(b.low));
  const highs = slice.map((b) => Number(b.high));
  for (const b of slice) {
    for (const k of ["sma20", "sma50", "sma200"]) {
      if (typeof b[k] === "number") {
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
  const candleW = Math.max(2, Math.min(8, stepX * 0.64));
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
    const cx = padL + (i + 0.5) * stepX;
    const up = Number(b.close) >= Number(b.open);
    const color = up ? "#00d97e" : "#ff6b6b";
    svg.appendChild(svgEl("line", { x1: cx, x2: cx, y1: yP(b.high), y2: yP(b.low), stroke: color, "stroke-width": 1.1 }));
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
  for (const [key, stroke] of [["sma20", "#ffb000"], ["sma50", "#38bdf8"], ["sma200", "#c084fc"]]) {
    const pts = [];
    slice.forEach((b, i) => {
      if (typeof b[key] === "number") {
        pts.push(`${(padL + (i + 0.5) * stepX).toFixed(1)},${yP(b[key]).toFixed(1)}`);
      }
    });
    if (pts.length >= 2) {
      svg.appendChild(svgEl("polyline", { fill: "none", stroke, "stroke-width": 1.6, points: pts.join(" ") }));
    }
  }

  // Date axis labels
  const labelIndices = [0, Math.floor(slice.length / 2), slice.length - 1];
  for (const idx of labelIndices) {
    const cx = padL + (idx + 0.5) * stepX;
    const anchor = idx === 0 ? "start" : idx === slice.length - 1 ? "end" : "middle";
    svg.appendChild(
      svgEl("text", { x: cx, y: H - 6, "text-anchor": anchor, fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, slice[idx].date || ""),
    );
  }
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
export function svgDualLineChart(points, { keyA, keyB, dateKey, colorA = "#ffb000", colorB = "#38bdf8", unit = "%" } = {}) {
  const W = 720;
  const H = 200;
  const padL = 54;
  const padR = 16;
  const padT = 14;
  const padB = 26;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}` });
  const valid = (points || []).filter((p) => typeof p[keyA] === "number");
  if (valid.length < 2) {
    svg.appendChild(svgEl("text", { x: 20, y: 100, fill: "#a69e8e", "font-size": 12 }, pick("暂无足够历史曲线点", "Insufficient history points")));
    return svg;
  }
  const allVals = [];
  for (const p of valid) {
    allVals.push(p[keyA]);
    if (keyB && typeof p[keyB] === "number") allVals.push(p[keyB]);
  }
  const minV = Math.min(...allVals);
  const maxV = Math.max(...allVals);
  const span = maxV - minV || 1;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const xAt = (i) => padL + (i / (valid.length - 1)) * plotW;
  const yAt = (v) => padT + (1 - (v - minV) / span) * plotH;

  for (const frac of [0, 0.5, 1]) {
    const y = padT + plotH * (1 - frac);
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: y, y2: y, stroke: "#25231c", "stroke-dasharray": "3 3" }));
    svg.appendChild(
      svgEl("text", { x: padL - 6, y: y + 4, "text-anchor": "end", fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, `${(minV + span * frac).toFixed(1)}${unit}`),
    );
  }
  if (minV < 0 && maxV > 0) {
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: yAt(0), y2: yAt(0), stroke: "#787164", "stroke-dasharray": "4 3" }));
  }

  const ptsA = valid.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p[keyA]).toFixed(1)}`).join(" ");
  svg.appendChild(svgEl("polyline", { fill: "none", stroke: colorA, "stroke-width": 2.2, points: ptsA }));

  if (keyB) {
    const ptsB = valid
      .map((p, i) => (typeof p[keyB] === "number" ? `${xAt(i).toFixed(1)},${yAt(p[keyB]).toFixed(1)}` : null))
      .filter(Boolean)
      .join(" ");
    if (ptsB) {
      svg.appendChild(svgEl("polyline", { fill: "none", stroke: colorB, "stroke-width": 1.7, "stroke-dasharray": "5 3", points: ptsB }));
    }
  }

  for (const [idx, anchor] of [[0, "start"], [valid.length - 1, "end"]]) {
    svg.appendChild(
      svgEl("text", { x: xAt(idx), y: H - 6, "text-anchor": anchor, fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, valid[idx][dateKey] || ""),
    );
  }
  return svg;
}

/**
 * Single series area + line SVG chart (Macro series & DXY sparklines).
 */
export function svgAreaLineChart(points, { valueKey = "value", dateKey = "date", stroke = "#ffb000", height = 160 } = {}) {
  const W = 680;
  const H = height;
  const padL = 50;
  const padR = 14;
  const padT = 12;
  const padB = 22;
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}` });
  const valid = (points || []).filter((p) => typeof p[valueKey] === "number");
  if (valid.length < 2) {
    svg.appendChild(svgEl("text", { x: 18, y: H / 2, fill: "#a69e8e", "font-size": 12 }, pick("暂无足够观测点", "Insufficient observations")));
    return svg;
  }
  const vals = valid.map((p) => p[valueKey]);
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = maxV - minV || 1;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const xAt = (i) => padL + (i / (valid.length - 1)) * plotW;
  const yAt = (v) => padT + (1 - (v - minV) / span) * plotH;

  for (const frac of [0, 0.5, 1]) {
    const y = padT + plotH * (1 - frac);
    svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: y, y2: y, stroke: "#25231c" }));
    svg.appendChild(
      svgEl("text", { x: padL - 6, y: y + 4, "text-anchor": "end", fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, (minV + span * frac).toFixed(2)),
    );
  }

  const coords = valid.map((p, i) => [xAt(i), yAt(p[valueKey])]);
  const linePath = coords.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const areaPath = `${linePath} L${coords[coords.length - 1][0].toFixed(1)},${(padT + plotH).toFixed(1)} L${coords[0][0].toFixed(1)},${(padT + plotH).toFixed(1)} Z`;
  svg.appendChild(svgEl("path", { d: areaPath, fill: stroke, opacity: "0.14" }));
  svg.appendChild(svgEl("path", { d: linePath, fill: "none", stroke, "stroke-width": 2 }));

  for (const [idx, anchor] of [[0, "start"], [valid.length - 1, "end"]]) {
    svg.appendChild(
      svgEl("text", { x: xAt(idx), y: H - 5, "text-anchor": anchor, fill: "#a69e8e", "font-size": 10, "font-family": "monospace" }, valid[idx][dateKey] || ""),
    );
  }
  return svg;
}

/**
 * Pure SVG allocation donut ring (zero inline conic-gradient needed).
 */
export function svgAllocationDonut(entries, centerMain, centerSub) {
  const svg = svgEl("svg", { viewBox: "0 0 180 180", width: 180, height: 180 });
  const r = 64;
  const C = 2 * Math.PI * r;
  let offset = 0;

  svg.appendChild(svgEl("circle", { cx: 90, cy: 90, r, fill: "none", stroke: "#181a20", "stroke-width": 22 }));
  entries.forEach(([, weight], idx) => {
    const frac = Math.max(0, Math.min(1, Number(weight) || 0));
    if (frac <= 0) return;
    const len = frac * C;
    svg.appendChild(
      svgEl("circle", {
        cx: 90,
        cy: 90,
        r,
        fill: "none",
        stroke: PALETTE[idx % PALETTE.length],
        "stroke-width": 22,
        "stroke-dasharray": `${len.toFixed(2)} ${(C - len).toFixed(2)}`,
        "stroke-dashoffset": (-offset).toFixed(2),
        transform: "rotate(-90 90 90)",
      }),
    );
    offset += len;
  });

  svg.appendChild(svgEl("text", { x: 90, y: 88, "text-anchor": "middle", fill: "#ffd166", "font-size": 22, "font-weight": "700", "font-family": "monospace" }, centerMain));
  svg.appendChild(svgEl("text", { x: 90, y: 106, "text-anchor": "middle", fill: "#a69e8e", "font-size": 11 }, centerSub));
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
