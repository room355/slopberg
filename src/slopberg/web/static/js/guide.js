import { el, pick, svgEl } from "./core.js";

let activeController = null;
let activeKey = null;
const progressStore = new Map();

export function destroyActiveTour({ resetOpen = false } = {}) {
  if (activeController) {
    activeController.abort();
    activeController = null;
  }
  if (resetOpen && activeKey) {
    const prev = progressStore.get(activeKey);
    if (prev) progressStore.set(activeKey, { ...prev, open: false, folded: false });
  }
  activeKey = null;
}

function readProgress(key, steps) {
  const mem = progressStore.get(key);
  if (mem && Number.isInteger(mem.step) && steps[mem.step]) return { ...mem };
  try {
    const raw = window.sessionStorage?.getItem(`slopberg.guide.${key}`);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Number.isInteger(parsed?.step) && steps[parsed.step]) {
        return { step: parsed.step, open: false, folded: false, hasSaved: true };
      }
    }
  } catch {
    // Ignore restricted sessionStorage
  }
  return { step: 0, open: false, folded: false, hasSaved: false };
}

function writeProgress(key, stateObj) {
  progressStore.set(key, { ...stateObj });
  try {
    window.sessionStorage?.setItem(`slopberg.guide.${key}`, JSON.stringify({ step: stateObj.step }));
  } catch {
    // Ignore restricted sessionStorage
  }
}

function clearProgress(key) {
  progressStore.delete(key);
  try {
    window.sessionStorage?.removeItem(`slopberg.guide.${key}`);
  } catch {
    // Ignore restricted sessionStorage
  }
}

export function createGuideTrigger(cardId) {
  const icon = svgEl(
    "svg",
    {
      width: 18,
      height: 18,
      viewBox: "0 0 20 20",
      "aria-hidden": "true",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": 1.5,
    },
    svgEl("circle", { cx: 10, cy: 10, r: 8.5 }),
    svgEl("path", { d: "m14 6-2.5 5.5L6 14l2.5-5.5Z" }),
  );
  return el(
    "button",
    {
      type: "button",
      class: "lg-start",
      "data-guide-start": "true",
      "aria-controls": cardId,
      "aria-expanded": "false",
    },
    icon,
    el("span", {}, pick("引导", "Guide")),
  );
}

/**
 * Wraps a section workspace with Slopberg's sticky right-hand spotlight walkthrough tour
 * (powered by `guide.css` `.lg-layout`, `.lg-workspace`, `.lg-highlight`, `[data-guide-card]`).
 * For tabbed workspaces, activateTab redraws the view using the same storage key.
 */
export function wrapWithGuide(
  workspaceNode,
  {
    storageKey,
    cardId = `guide-${storageKey}`,
    labelZh = "页面引导",
    labelEn = "Section Guide",
    steps = [],
    activeTab = null,
    activateTab = null,
  },
) {
  if (!steps.length) return workspaceNode;

  const isRedrawSameKey = activeKey === storageKey;
  destroyActiveTour({ resetOpen: !isRedrawSameKey });

  const layout = el("div", { class: "lg-layout" });
  const workspace = el("div", { class: "lg-workspace" }, workspaceNode);
  const card = el("aside", {
    "data-guide-card": "true",
    id: cardId,
    hidden: true,
    "aria-label": pick(labelZh, labelEn),
  });
  layout.append(workspace, card);

  const trigger = workspace.querySelector("[data-guide-start]");
  if (!trigger) return layout;

  const controller = new AbortController();
  const { signal } = controller;
  activeController = controller;
  activeKey = storageKey;

  const saved = readProgress(storageKey, steps);
  let idx = saved.step;
  let open = isRedrawSameKey ? Boolean(saved.open) : false;
  let folded = isRedrawSameKey ? Boolean(saved.folded) : false;
  let hasSaved = Boolean(saved.hasSaved);
  let highlightedEl = null;

  // A manual tab click or browser history change can move the tour off its target.
  // Follow the new tab without navigating again or reopening a closed guide.
  if (open && activeTab && steps[idx].tab && steps[idx].tab !== activeTab) {
    const firstOnTab = steps.findIndex(step => step.tab === activeTab);
    if (firstOnTab >= 0) idx = firstOnTab;
    else open = false;
    writeProgress(storageKey, { step: idx, open, folded, hasSaved });
  }

  const pad2 = (n) => String(n).padStart(2, "0");

  function clearHighlight() {
    if (highlightedEl) {
      highlightedEl.classList.remove("lg-highlight");
      highlightedEl = null;
    }
  }

  function scrollToTarget(node) {
    node?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
  }

  function applyHighlight(step, shouldScroll = true) {
    clearHighlight();
    if (!open || folded || !step?.target) return;
    const node = workspace.querySelector(`[data-guide-target="${step.target}"]`);
    if (node) {
      node.classList.add("lg-highlight");
      highlightedEl = node;
      if (shouldScroll) scrollToTarget(node);
    }
  }

  function syncTrigger() {
    trigger.setAttribute("aria-expanded", String(open));
    const span = trigger.querySelector("span");
    if (!span) return;
    if (open) {
      span.textContent = pick("引导中", "Tour Active");
    } else if (hasSaved && idx > 0) {
      span.textContent = pick(`继续 · 第 ${idx + 1} 步`, `Resume · ${idx + 1}/${steps.length}`);
    } else {
      span.textContent = pick("引导", "Guide");
    }
  }

  function renderCard(shouldScroll = true) {
    card.hidden = !open;
    card.classList.toggle("lg-folded", folded);
    if (!open) {
      clearHighlight();
      syncTrigger();
      return;
    }

    const step = steps[idx] || steps[0];
    const title = pick(step.titleZh, step.titleEn);
    const look = pick(step.lookZh, step.lookEn);
    const reading = pick(step.readZh, step.readEn);
    const why = pick(step.whyZh, step.whyEn);

    const topBar = el(
      "div",
      { class: "lg-top" },
      el("span", {}, `${pick(labelZh, labelEn)} · ${pad2(idx + 1)} / ${pad2(steps.length)}`),
      el(
        "button",
        {
          type: "button",
          "aria-expanded": String(!folded),
          onclick: () => {
            if (folded) return goTo(idx);
            folded = true;
            writeProgress(storageKey, { step: idx, open, folded, hasSaved: true });
            renderCard(false);
          },
        },
        folded ? pick("展开", "Expand") : pick("收起", "Fold"),
      ),
      el(
        "button",
        {
          type: "button",
          "aria-label": pick("退出引导", "Close guide"),
          onclick: () => {
            open = false;
            folded = false;
            hasSaved = true;
            writeProgress(storageKey, { step: idx, open: false, folded: false, hasSaved: true });
            renderCard(false);
          },
        },
        pick("退出 ×", "Close ×"),
      ),
    );

    const progressRow = el(
      "div",
      { class: "lg-progress" },
      ...steps.map((s, i) =>
        el(
          "button",
          {
            type: "button",
            "aria-current": i === idx ? "step" : "false",
            "aria-label": `${i + 1}. ${pick(s.titleZh, s.titleEn)}`,
            onclick: () => goTo(i),
          },
          pick(s.nameZh, s.nameEn),
        ),
      ),
    );

    const copyBox = el(
      "div",
      { class: "lg-copy" },
      el("h2", { tabindex: "-1" }, title),
      el("p", {}, look),
      reading
        ? el(
            "div",
            { class: "lg-reading", "aria-live": "polite" },
            el("strong", {}, `${pick("当前画面读数", "Live reading")}：`),
            reading,
          )
        : null,
      why
        ? el(
            "details",
            {},
            el("summary", {}, pick("为什么这样看？", "Why this matters")),
            el("p", {}, why),
          )
        : null,
    );

    const isLast = idx === steps.length - 1;
    const actionsRow = el(
      "div",
      { class: "lg-actions" },
      el(
        "button",
        {
          type: "button",
          disabled: idx === 0,
          onclick: () => goTo(idx - 1),
        },
        pick("← 上一步", "← Back"),
      ),
      el(
        "button",
        {
          type: "button",
          onclick: () => {
            if (isLast) {
              open = false;
              folded = false;
              idx = 0;
              hasSaved = false;
              clearProgress(storageKey);
              renderCard(false);
            } else {
              goTo(idx + 1);
            }
          },
        },
        isLast ? pick("完成引导", "Done") : pick("下一步 →", "Next →"),
      ),
    );

    card.replaceChildren(topBar, progressRow, copyBox, actionsRow);
    syncTrigger();
    applyHighlight(step, shouldScroll);
  }

  function goTo(nextIdx) {
    if (nextIdx < 0 || nextIdx >= steps.length) return;
    idx = nextIdx;
    open = true;
    folded = false;
    hasSaved = true;
    writeProgress(storageKey, { step: idx, open, folded, hasSaved });
    // Only user navigation switches tabs. A redraw restores the card without switching again.
    const tab = steps[idx].tab;
    if (activateTab && tab && tab !== activeTab) {
      const mount = layout.parentElement;
      activateTab(tab);
      scrollToTarget(mount?.querySelector(".lg-highlight"));
      return;
    }
    renderCard(true);
  }

  trigger.addEventListener(
    "click",
    () => {
      if (!open || folded) return goTo(idx);
      open = false;
      writeProgress(storageKey, { step: idx, open: false, folded: false, hasSaved: true });
      renderCard(true);
    },
    { signal },
  );

  document.addEventListener(
    "keydown",
    (e) => {
      if (e.key === "Escape" && open) {
        open = false;
        folded = false;
        writeProgress(storageKey, { step: idx, open: false, folded: false, hasSaved: true });
        renderCard(false);
      }
    },
    { signal },
  );

  renderCard(false);
  return layout;
}
