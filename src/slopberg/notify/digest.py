"""Strategy-agnostic signal digest formatter (zero hardcoded strategy knowledge)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
import json
from typing import Any, Sequence

from slopberg.core.i18n import normalize_locale
from slopberg.core.privacy import PrivacyMode
from slopberg.signals.contracts import (
    ActionTier,
    Coverage,
    FactorState,
    SignalEvaluation,
    SignalFactor,
    SignalSide,
)
from slopberg.signals.runner import SignalRunResult

_HIGHLIGHT_FACTOR_STATES = frozenset({FactorState.TRIGGERED, FactorState.WARNING, FactorState.MILD})


@dataclass(frozen=True)
class SignalDigest:
    """Rendered notification digest paired with deterministic idempotency metadata."""

    as_of: date
    cutoff_instant: datetime
    engine_id: str
    engine_version: str
    privacy_mode: PrivacyMode
    locale: str
    actionable_count: int
    vetoed_actionable_count: int
    watch_count: int
    quiet_count: int
    engine_error_count: int
    actionable_event_ids: tuple[str, ...]
    vetoed_event_ids: tuple[str, ...]
    watch_event_ids: tuple[str, ...]
    is_quiet_heartbeat: bool
    is_degraded: bool
    digest_hash: str
    title: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of": self.as_of.isoformat(),
            "cutoff_instant": self.cutoff_instant.isoformat(),
            "engine_id": self.engine_id,
            "engine_version": self.engine_version,
            "privacy_mode": self.privacy_mode.value,
            "locale": self.locale,
            "actionable_count": self.actionable_count,
            "vetoed_actionable_count": self.vetoed_actionable_count,
            "watch_count": self.watch_count,
            "quiet_count": self.quiet_count,
            "engine_error_count": self.engine_error_count,
            "actionable_event_ids": list(self.actionable_event_ids),
            "vetoed_event_ids": list(self.vetoed_event_ids),
            "watch_event_ids": list(self.watch_event_ids),
            "is_quiet_heartbeat": self.is_quiet_heartbeat,
            "is_degraded": self.is_degraded,
            "digest_hash": self.digest_hash,
            "title": self.title,
            "text": self.text,
        }


def _format_factor_chip(factor: SignalFactor) -> str:
    if factor.value is None:
        val_txt = factor.state.value
    elif isinstance(factor.value, bool):
        val_txt = "yes" if factor.value else "no"
    elif isinstance(factor.value, float):
        unit = f" {factor.unit}" if factor.unit else ""
        val_txt = f"{factor.value:g}{unit}"
    else:
        unit = f" {factor.unit}" if factor.unit else ""
        val_txt = f"{factor.value}{unit}"
    return f"{factor.label}={val_txt} [{factor.state.value}]"


def _top_factors_text(factors: Sequence[SignalFactor], *, limit: int = 4) -> str:
    if not factors:
        return ""
    highlighted = [f for f in factors if f.state in _HIGHLIGHT_FACTOR_STATES]
    chosen = highlighted[:limit] if highlighted else list(factors[: min(limit, 3)])
    return ", ".join(_format_factor_chip(f) for f in chosen)


def _side_label(side: SignalSide, locale: str) -> str:
    if locale == "zh-CN":
        return "买入" if side is SignalSide.BUY else "减仓"
    return "BUY" if side is SignalSide.BUY else "TRIM"


def _one_line(text: str, *, max_len: int = 200) -> str:
    clean = " ".join(text.split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "…"


def _digest_fingerprint(
    *,
    as_of: date,
    engine_id: str,
    engine_version: str,
    privacy_mode: PrivacyMode,
    locale: str,
    title: str,
    body_lines: Sequence[str],
    actionable: Sequence[SignalEvaluation],
    vetoed: Sequence[SignalEvaluation],
    watch: Sequence[SignalEvaluation],
    quiet_count: int,
    engine_error_count: int,
) -> str:
    """Hash both structured signal identity AND rendered semantic content (including guidance)."""
    payload = {
        "as_of": as_of.isoformat(),
        "engine_id": engine_id,
        "engine_version": engine_version,
        "privacy_mode": privacy_mode.value,
        "locale": locale,
        "title": title,
        "body": list(body_lines),
        "actionable": [
            (ev.event_id, ev.symbol, ev.side.value, ev.status, ev.severity_rank, ev.label, ev.guidance, ev.summary)
            for ev in actionable
        ],
        "vetoed": [
            (
                ev.event_id,
                ev.symbol,
                ev.side.value,
                ev.status,
                sorted((v.code, v.reason) for v in ev.vetoes if v.blocks_action),
            )
            for ev in vetoed
        ],
        "watch": [
            (ev.event_id, ev.symbol, ev.side.value, ev.status, ev.severity_rank, ev.label)
            for ev in watch
        ],
        "quiet_count": quiet_count,
        "engine_error_count": engine_error_count,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()[:24]


def format_signal_digest(
    board: SignalRunResult,
    *,
    engine_version: str | None = None,
    locale: str = "en",
    max_watch_inline: int = 12,
) -> SignalDigest:
    """Format a compact, signal-first notification digest solely from `board.primary`.

    Shadow `board.comparisons` are intentionally ignored so shadow engines never emit alerts.
    Engine errors are tracked explicitly and never disguised as reassuring quiet heartbeats.
    """
    lang = normalize_locale(locale)
    if type(max_watch_inline) is not int or max_watch_inline < 0:
        raise ValueError(f"max_watch_inline must be a non-negative integer, got {max_watch_inline!r}")

    resolved_version = engine_version or (board.primary[0].engine_version if board.primary else "0.0.0")

    actionable: list[SignalEvaluation] = []
    vetoed: list[SignalEvaluation] = []
    watch: list[SignalEvaluation] = []
    error_symbols: list[str] = []
    quiet_count = 0

    for ev in board.primary:
        if ev.status == "engine_error":
            error_symbols.append(ev.symbol)
            continue
        if ev.is_actionable:
            if ev.has_blocking_veto:
                vetoed.append(ev)
            else:
                actionable.append(ev)
        elif ev.action_tier is ActionTier.WATCH and ev.coverage in (Coverage.COMPLETE, Coverage.PARTIAL):
            watch.append(ev)
        else:
            quiet_count += 1

    engine_error_count = len(error_symbols)
    is_degraded = engine_error_count > 0
    total_checks = len(board.primary)
    is_heartbeat = not actionable and not vetoed and not watch and not is_degraded
    day_str = board.as_of.isoformat()

    lines: list[str] = []
    if is_heartbeat:
        if lang == "zh-CN":
            title = f"[Slopberg] {day_str} | {board.primary_engine_id} | 今日无显著信号"
            lines.append(title)
            lines.append(
                f"共扫描 {total_checks} 项（0 可执行 / 0 观察 / {quiet_count} 静默）| 隐私级别: {board.privacy_mode.value}"
            )
        else:
            title = f"[Slopberg] {day_str} | {board.primary_engine_id} | No active signals"
            lines.append(title)
            lines.append(
                f"Evaluated {total_checks} checks (0 actionable, 0 watch, {quiet_count} quiet). "
                f"Privacy: {board.privacy_mode.value}."
            )
    else:
        if lang == "zh-CN":
            parts = [f"{len(actionable)} 可执行"]
            if vetoed:
                parts.append(f"{len(vetoed)} 熔断")
            parts.append(f"{len(watch)} 观察")
            if is_degraded:
                parts.append(f"{engine_error_count} 引擎异常")
            title = f"[Slopberg] {day_str} | {board.primary_engine_id} | {' / '.join(parts)}"
        else:
            parts = [f"{len(actionable)} actionable"]
            if vetoed:
                parts.append(f"{len(vetoed)} vetoed")
            parts.append(f"{len(watch)} watch")
            if is_degraded:
                parts.append(f"DEGRADED ({engine_error_count} engine error{'s' if engine_error_count != 1 else ''})")
            title = f"[Slopberg] {day_str} | {board.primary_engine_id} | {', '.join(parts)}"
        lines.append(title)

        if is_degraded:
            unique_syms = ", ".join(dict.fromkeys(error_symbols))
            lines.append("")
            if lang == "zh-CN":
                lines.append("【评估降级警告】")
                lines.append(f"• 引擎 {board.primary_engine_id} 在 {engine_error_count} 项检查中执行失败（标的: {unique_syms}），请运行 slopberg doctor 排查。")
            else:
                lines.append("DEGRADED EVALUATION")
                lines.append(
                    f"• Engine {board.primary_engine_id} failed on {engine_error_count} check(s) "
                    f"(symbols: {unique_syms}). Inspect engine health before relying on this run."
                )

        if actionable:
            lines.append("")
            lines.append("【可执行信号】" if lang == "zh-CN" else "ACTIONABLE SIGNALS")
            for ev in actionable:
                side_txt = _side_label(ev.side, lang)
                lines.append(f"• {side_txt} {ev.symbol} — {ev.label} (rank {ev.severity_rank})")
                factors_txt = _top_factors_text(ev.factors, limit=4)
                if factors_txt:
                    prefix = "  因子: " if lang == "zh-CN" else "  Factors: "
                    lines.append(prefix + factors_txt)
                note = _one_line(ev.guidance or ev.summary)
                if note:
                    lines.append(f"  {note}")

        if vetoed:
            lines.append("")
            lines.append("【触发但已熔断】" if lang == "zh-CN" else "VETO-BLOCKED SIGNALS")
            for ev in vetoed:
                side_txt = _side_label(ev.side, lang)
                codes = ", ".join(v.code for v in ev.vetoes if v.blocks_action)
                if lang == "zh-CN":
                    lines.append(f"• [熔断] {side_txt} {ev.symbol} — {ev.label}（拦截规则: {codes}）")
                else:
                    lines.append(f"• [VETO] {side_txt} {ev.symbol} — {ev.label} (blocked by: {codes})")

        if watch and max_watch_inline > 0:
            lines.append("")
            lines.append("【观察名单】" if lang == "zh-CN" else "WATCH LIST")
            shown = watch[:max_watch_inline]
            for ev in shown:
                side_txt = _side_label(ev.side, lang)
                chip = _top_factors_text(ev.factors, limit=2)
                suffix = f" | {chip}" if chip else ""
                lines.append(f"• {side_txt} {ev.symbol} — {ev.label} (r={ev.severity_rank}){suffix}")
            remaining = len(watch) - len(shown)
            if remaining > 0:
                lines.append(
                    f"  … 其余 {remaining} 条观察信号已省略" if lang == "zh-CN" else f"  … +{remaining} more watch signal(s)"
                )

    digest_hash = _digest_fingerprint(
        as_of=board.as_of,
        engine_id=board.primary_engine_id,
        engine_version=resolved_version,
        privacy_mode=board.privacy_mode,
        locale=lang,
        title=title,
        body_lines=lines,
        actionable=actionable,
        vetoed=vetoed,
        watch=watch,
        quiet_count=quiet_count,
        engine_error_count=engine_error_count,
    )

    if not is_heartbeat:
        lines.append("")
        if lang == "zh-CN":
            err_seg = f" | 异常: {engine_error_count} 项" if is_degraded else ""
            lines.append(
                f"静默/暂缺: {quiet_count} 项{err_seg} | 隐私级别: {board.privacy_mode.value} | 摘要哈希: {digest_hash[:12]}"
            )
        else:
            err_seg = f" | Errors: {engine_error_count}" if is_degraded else ""
            lines.append(
                f"Quiet/unavailable: {quiet_count}{err_seg} | Privacy: {board.privacy_mode.value} | Digest: {digest_hash[:12]}"
            )

    return SignalDigest(
        as_of=board.as_of,
        cutoff_instant=board.cutoff_instant,
        engine_id=board.primary_engine_id,
        engine_version=resolved_version,
        privacy_mode=board.privacy_mode,
        locale=lang,
        actionable_count=len(actionable),
        vetoed_actionable_count=len(vetoed),
        watch_count=len(watch),
        quiet_count=quiet_count,
        engine_error_count=engine_error_count,
        actionable_event_ids=tuple(ev.event_id for ev in actionable),
        vetoed_event_ids=tuple(ev.event_id for ev in vetoed),
        watch_event_ids=tuple(ev.event_id for ev in watch),
        is_quiet_heartbeat=is_heartbeat,
        is_degraded=is_degraded,
        digest_hash=digest_hash,
        title=title,
        text="\n".join(lines),
    )
