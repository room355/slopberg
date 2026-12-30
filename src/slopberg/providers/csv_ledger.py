"""Generic broker CSV trade ledger with strict point-in-time FIFO lot reconstruction."""

from __future__ import annotations

import csv
from datetime import date, datetime
from math import isfinite
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from slopberg.core.instruments import AssetClass, Instrument, InstrumentCatalog, normalize_symbol
from slopberg.core.pit import (
    Bar,
    PortfolioHistoryPoint,
    PortfolioSnapshot,
    PositionSnapshot,
    TransactionRecord,
    close_cutoff,
    is_visible,
    parse_instant,
    parse_iso_date,
)
from slopberg.core.privacy import PrivacyMode, parse_privacy_mode

_SUPPORTED_ACTIONS = frozenset({"buy", "sell"})


def _validate_transactions(transactions: Iterable[TransactionRecord]) -> tuple[TransactionRecord, ...]:
    """Validate uniqueness, execution bounds, supported actions, and single-currency consistency."""
    validated: list[TransactionRecord] = []
    seen_ids: set[str] = set()
    currencies: set[str] = set()
    for tx in transactions:
        if not tx.transaction_id or not tx.transaction_id.strip():
            raise ValueError("TransactionRecord.transaction_id must be non-empty")
        if tx.transaction_id in seen_ids:
            raise ValueError(f"Duplicate transaction_id detected: {tx.transaction_id!r}")
        seen_ids.add(tx.transaction_id)
        if tx.action not in _SUPPORTED_ACTIONS:
            raise ValueError(
                f"Unsupported trade action {tx.action!r} on {tx.transaction_id!r}; expected 'buy' or 'sell'"
            )
        if not isfinite(tx.quantity) or tx.quantity <= 0:
            raise ValueError(f"Trade quantity must be positive on {tx.transaction_id!r}, got {tx.quantity!r}")
        if not isfinite(tx.price) or tx.price <= 0:
            raise ValueError(f"Trade price must be positive on {tx.transaction_id!r}, got {tx.price!r}")
        if not isfinite(tx.fees) or tx.fees < 0:
            raise ValueError(f"Trade fees must be non-negative on {tx.transaction_id!r}, got {tx.fees!r}")
        ccy = (tx.currency or "USD").strip().upper()
        if not ccy:
            raise ValueError(f"Trade currency must be non-empty on {tx.transaction_id!r}")
        currencies.add(ccy)
        validated.append(tx)
    if len(currencies) > 1:
        raise ValueError(f"Mixed portfolio currencies are not supported yet: {', '.join(sorted(currencies))}")
    return tuple(validated)


def load_transactions_csv(path: Path | str) -> tuple[TransactionRecord, ...]:
    """Load executed trades from a standard UTF-8 CSV file preserving broker execution order.

    Required columns: trade_date, symbol, action, quantity, price
    Optional columns: transaction_id, known_at, fees, currency, note
    """
    file_path = Path(path)
    if not file_path.is_file():
        return ()
    rows: list[TransactionRecord] = []
    with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            return ()
        required = {"trade_date", "symbol", "action", "quantity", "price"}
        missing = required - {name.strip() for name in reader.fieldnames if name}
        if missing:
            raise ValueError(f"Trades CSV missing required column(s): {', '.join(sorted(missing))}")
        for idx, raw in enumerate(reader, start=1):
            trade_day = parse_iso_date((raw.get("trade_date") or "").strip())
            symbol = normalize_symbol((raw.get("symbol") or "").strip())
            action = (raw.get("action") or "").strip().lower()
            qty = float((raw.get("quantity") or "").strip())
            price = float((raw.get("price") or "").strip())
            fees = float((raw.get("fees") or "0").strip() or 0.0)
            currency = (raw.get("currency") or "USD").strip().upper() or "USD"
            note = (raw.get("note") or "").strip()
            tx_id = (raw.get("transaction_id") or f"csv-{idx:05d}").strip()
            raw_known = (raw.get("known_at") or "").strip()
            known_at = parse_instant(raw_known) if raw_known else close_cutoff(trade_day)
            rows.append(
                TransactionRecord(
                    transaction_id=tx_id,
                    symbol=symbol,
                    trade_date=trade_day,
                    known_at=known_at,
                    action=action,
                    quantity=qty,
                    price=price,
                    fees=fees,
                    currency=currency,
                    note=note,
                )
            )
    validated = _validate_transactions(rows)
    # Python Timsort is stable: preserves original CSV execution order for same-day ties.
    return tuple(sorted(validated, key=lambda r: (r.trade_date, r.known_at)))


def _reconstruct_fifo_with_meta(
    transactions: Iterable[TransactionRecord],
    *,
    as_of: date,
    cutoff_instant: datetime,
) -> tuple[dict[str, tuple[float, float, datetime]], datetime | None, str]:
    """Reconstruct strictly causal FIFO open lots, rejecting oversells and duplicate IDs."""
    validated = _validate_transactions(transactions)
    visible = [
        tx
        for tx in validated
        if is_visible(tx.trade_date, tx.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
    ]
    # Stable sort by (trade_date, known_at) preserves original execution sequence.
    visible.sort(key=lambda t: (t.trade_date, t.known_at))
    lots_by_sym: dict[str, list[list[float]]] = {}
    latest_known_by_sym: dict[str, datetime] = {}
    latest_tx_known: datetime | None = None
    currency = validated[0].currency if validated else "USD"

    for tx in visible:
        latest_tx_known = tx.known_at if latest_tx_known is None else max(latest_tx_known, tx.known_at)
        prev = latest_known_by_sym.get(tx.symbol)
        latest_known_by_sym[tx.symbol] = tx.known_at if prev is None else max(prev, tx.known_at)

        if tx.action == "buy":
            unit_cost = (tx.quantity * tx.price + tx.fees) / tx.quantity
            lots_by_sym.setdefault(tx.symbol, []).append([tx.quantity, unit_cost])
        else:  # sell
            lots = lots_by_sym.get(tx.symbol, [])
            open_qty = sum(lot[0] for lot in lots)
            if tx.quantity > open_qty + 1e-9:
                raise ValueError(
                    f"Oversell detected for {tx.symbol} on {tx.trade_date.isoformat()} ({tx.transaction_id}): "
                    f"sell {tx.quantity} exceeds open quantity {open_qty:.8f}"
                )
            rem = tx.quantity
            while rem > 1e-9 and lots:
                take = min(rem, lots[0][0])
                lots[0][0] -= take
                rem -= take
                if lots[0][0] <= 1e-9:
                    lots.pop(0)

    out: dict[str, tuple[float, float, datetime]] = {}
    for sym, lots in lots_by_sym.items():
        qty = sum(lot[0] for lot in lots)
        if qty <= 1e-9:
            continue
        cost = sum(lot[0] * lot[1] for lot in lots)
        out[sym] = (qty, cost / qty, latest_known_by_sym[sym])
    return out, latest_tx_known, currency


def reconstruct_fifo_lots(
    transactions: Iterable[TransactionRecord],
    *,
    as_of: date,
    cutoff_instant: datetime,
) -> dict[str, tuple[float, float, datetime]]:
    """Reconstruct strictly causal FIFO open quantities and average costs as of (as_of, cutoff)."""
    holdings, _latest_tx_known, _ccy = _reconstruct_fifo_with_meta(
        transactions,
        as_of=as_of,
        cutoff_instant=cutoff_instant,
    )
    return holdings


def build_portfolio_snapshot(
    transactions: Sequence[TransactionRecord],
    bars_by_symbol: Mapping[str, Sequence[Bar]],
    catalog: InstrumentCatalog,
    *,
    as_of: date,
    cutoff_instant: datetime,
    privacy_mode: PrivacyMode | str,
    currency: str | None = None,
) -> PortfolioSnapshot | None:
    """Build a redacted PIT PortfolioSnapshot from CSV transactions and causal bars."""
    mode = parse_privacy_mode(privacy_mode)
    if mode is PrivacyMode.RESEARCH:
        return None
    holdings, latest_tx_known, detected_currency = _reconstruct_fifo_with_meta(
        transactions,
        as_of=as_of,
        cutoff_instant=cutoff_instant,
    )
    if not holdings:
        return None

    raw_rows: list[tuple[str, Instrument, float, float, float, float, date, datetime]] = []
    total_mv = 0.0
    total_cost = 0.0
    latest_day: date | None = None
    latest_known: datetime | None = latest_tx_known

    for sym, (qty, avg_cost, tx_known) in sorted(holdings.items()):
        inst = catalog.resolve(sym, as_of=as_of)
        bars = [
            b
            for b in bars_by_symbol.get(sym, ())
            if is_visible(b.date, b.effective_known_at, as_of=as_of, cutoff_instant=cutoff_instant)
        ]
        if bars:
            bars.sort(key=lambda b: (b.date, b.effective_known_at))
            bar = bars[-1]
            price = bar.close
            price_day = bar.date
            pos_known = max(bar.effective_known_at, tx_known)
        elif inst.asset_class is AssetClass.CASH_EQUIVALENT:
            price = 1.0
            price_day = as_of
            pos_known = tx_known
        else:
            # Fail closed rather than silently distorting remaining portfolio weights.
            return None
        mv = qty * price
        cb = qty * avg_cost
        total_mv += mv
        total_cost += cb
        latest_day = price_day if latest_day is None else max(latest_day, price_day)
        latest_known = pos_known if latest_known is None else max(latest_known, pos_known)
        raw_rows.append((sym, inst, qty, avg_cost, price, mv, price_day, pos_known))

    if not raw_rows or total_mv <= 0 or latest_day is None or latest_known is None:
        return None

    # Portfolio weights depend on every contributing transaction and every valued position,
    # including fully exited positions that changed the denominator.
    snapshot_known = latest_known
    positions: list[PositionSnapshot] = []
    class_totals: dict[str, float] = {}
    for sym, inst, qty, avg_cost, price, mv, p_day, p_known in raw_rows:
        weight = round(mv / total_mv, 6)
        cb = qty * avg_cost
        pnl = mv - cb
        pnl_pct = (pnl / cb) if cb > 0 else None
        class_totals[inst.asset_class.value] = class_totals.get(inst.asset_class.value, 0.0) + mv
        positions.append(
            PositionSnapshot(
                symbol=sym,
                as_of=p_day,
                known_at=max(p_known, snapshot_known),
                asset_class=inst.asset_class.value,
                weight=weight,
                quantity=round(qty, 8),
                market_price=round(price, 4),
                market_value=round(mv, 2),
                cost_basis=round(cb, 2),
                average_cost=round(avg_cost, 4),
                unrealized_pnl=round(pnl, 2),
                unrealized_pnl_pct=round(pnl_pct, 6) if pnl_pct is not None else None,
            )
        )
    class_weights = tuple((k, round(v / total_mv, 6)) for k, v in sorted(class_totals.items()))
    full = PortfolioSnapshot(
        as_of=latest_day,
        known_at=snapshot_known,
        currency=currency or detected_currency,
        positions=tuple(positions),
        asset_class_weights=class_weights,
        total_value=round(total_mv, 2),
        total_cost_basis=round(total_cost, 2),
        unrealized_pnl=round(total_mv - total_cost, 2),
    )
    return full.redact(mode)


def _visible_bar_at_cutoff(bars: Sequence[Bar], day: date, day_cutoff: datetime) -> Bar | None:
    """Return the latest causal bar for exact session `day` known on or before `day_cutoff`."""
    best: Bar | None = None
    for b in bars:
        if b.date == day and b.effective_known_at <= day_cutoff:
            if best is None or b.effective_known_at >= best.effective_known_at:
                best = b
    return best


def build_portfolio_history(
    transactions: Sequence[TransactionRecord],
    bars_by_symbol: Mapping[str, Sequence[Bar]],
    *,
    as_of: date,
    cutoff_instant: datetime,
    privacy_mode: PrivacyMode | str,
    catalog: InstrumentCatalog | None = None,
    benchmark_symbol: str = "SPY",
    start: date | None = None,
) -> tuple[PortfolioHistoryPoint, ...]:
    """Build strictly causal, cash-flow-adjusted NAV history from PIT trades and daily bars.

    Enforces per-day `day_cutoff` visibility on both holdings and benchmark bars, settles full
    exits before re-entry, carries pending flows across unpriced sessions, and supports
    cash-equivalent holdings at par via `catalog`.
    """
    mode = parse_privacy_mode(privacy_mode)
    if mode is PrivacyMode.RESEARCH:
        return ()

    resolved_catalog = catalog if catalog is not None else InstrumentCatalog()
    validated_tx = _validate_transactions(transactions)
    visible_tx = [
        tx
        for tx in validated_tx
        if is_visible(tx.trade_date, tx.known_at, as_of=as_of, cutoff_instant=cutoff_instant)
    ]
    if not visible_tx:
        return ()
    # Stable sort preserves broker execution sequence for ties.
    visible_tx.sort(key=lambda t: (t.trade_date, t.known_at))

    # Collect every candidate bar (strictly bounded by overall cutoff) and every evaluation date.
    bars_by_sym_day: dict[str, dict[date, list[Bar]]] = {}
    all_days: set[date] = set()
    for sym, bars in bars_by_symbol.items():
        for b in bars:
            if is_visible(b.date, b.effective_known_at, as_of=as_of, cutoff_instant=cutoff_instant):
                bars_by_sym_day.setdefault(sym, {}).setdefault(b.date, []).append(b)
                all_days.add(b.date)
    # Include cash-only trade dates so cash-only portfolios or exit dates are never dropped.
    for tx in visible_tx:
        if tx.trade_date <= as_of:
            all_days.add(tx.trade_date)
    if not all_days:
        return ()

    ordered_days = sorted(all_days)
    bench_by_day = bars_by_sym_day.get(benchmark_symbol, {})

    qty_by_sym: dict[str, float] = {}
    applied_ids: set[str] = set()
    nav = 100.0
    peak_nav = 100.0
    prev_val: float | None = None
    pending_cash_flow = 0.0
    bench_base: float | None = None
    points: list[PortfolioHistoryPoint] = []

    for day in ordered_days:
        day_cutoff = min(cutoff_instant, close_cutoff(day))
        day_known: datetime | None = None
        had_tx = False

        for tx in visible_tx:
            if tx.transaction_id in applied_ids:
                continue
            if tx.trade_date > day or tx.known_at > day_cutoff:
                continue
            applied_ids.add(tx.transaction_id)
            had_tx = True
            day_known = tx.known_at if day_known is None else max(day_known, tx.known_at)
            if tx.action == "buy":
                qty_by_sym[tx.symbol] = qty_by_sym.get(tx.symbol, 0.0) + tx.quantity
                pending_cash_flow += tx.quantity * tx.price + tx.fees
            else:  # sell
                open_qty = qty_by_sym.get(tx.symbol, 0.0)
                if tx.quantity > open_qty + 1e-9:
                    raise ValueError(
                        f"Oversell detected for {tx.symbol} on {tx.trade_date.isoformat()} ({tx.transaction_id}): "
                        f"sell {tx.quantity} exceeds open quantity {open_qty:.8f}"
                    )
                rem = open_qty - tx.quantity
                qty_by_sym[tx.symbol] = 0.0 if rem <= 1e-9 else rem
                pending_cash_flow -= max(0.0, tx.quantity * tx.price - tx.fees)

        active = {sym: q for sym, q in qty_by_sym.items() if q > 1e-9}
        bench_bar = _visible_bar_at_cutoff(bench_by_day.get(day, ()), day, day_cutoff)

        # Full liquidation settlement: settle final exit return and reset invested capital cleanly.
        if not active:
            if prev_val is not None and prev_val > 0 and had_tx:
                exit_proceeds = -pending_cash_flow
                daily_ret = (exit_proceeds / prev_val - 1.0) if exit_proceeds >= 0 else -1.0
                nav *= 1.0 + daily_ret
                peak_nav = max(peak_nav, nav)
                if bench_bar is not None:
                    day_known = bench_bar.effective_known_at if day_known is None else max(day_known, bench_bar.effective_known_at)
                bench_ret = (
                    round((bench_bar.close / bench_base - 1.0) * 100.0, 4)
                    if (bench_bar is not None and bench_base and bench_base > 0)
                    else None
                )
                prev_val = None
                pending_cash_flow = 0.0
                if (start is None or day >= start) and day_known is not None:
                    pt = PortfolioHistoryPoint(
                        as_of=day,
                        known_at=day_known,
                        nav_index=round(nav, 4),
                        daily_return_pct=round(daily_ret * 100.0, 4),
                        cumulative_return_pct=round(nav - 100.0, 4),
                        benchmark_symbol=benchmark_symbol if bench_bar is not None else "NONE",
                        benchmark_cumulative_return_pct=bench_ret,
                        drawdown_pct=round((nav / peak_nav - 1.0) * 100.0, 4),
                        total_value=None,
                    )
                    redacted = pt.redact(mode)
                    if redacted is not None:
                        points.append(redacted)
            else:
                pending_cash_flow = 0.0
            continue

        total_val = 0.0
        complete = True
        for sym, qty in active.items():
            b = _visible_bar_at_cutoff(bars_by_sym_day.get(sym, {}).get(day, ()), day, day_cutoff)
            if b is not None:
                total_val += qty * b.close
                day_known = b.effective_known_at if day_known is None else max(day_known, b.effective_known_at)
            elif resolved_catalog.resolve(sym, as_of=day).asset_class is AssetClass.CASH_EQUIVALENT:
                total_val += qty * 1.0
                cash_ts = close_cutoff(day)
                day_known = cash_ts if day_known is None else max(day_known, cash_ts)
            else:
                complete = False
                break

        # Do NOT drop pending_cash_flow if a holding is unpriced on this date; carry it forward!
        if not complete or total_val <= 0 or day_known is None:
            continue

        if bench_bar is not None:
            day_known = max(day_known, bench_bar.effective_known_at)

        if prev_val is None:
            daily_ret = 0.0
            if bench_bar is not None and bench_base is None:
                bench_base = bench_bar.close
        else:
            flow = pending_cash_flow
            if flow < 0:
                daily_ret = (total_val - flow) / prev_val - 1.0
            else:
                denom = prev_val + flow
                daily_ret = (total_val / denom - 1.0) if denom > 0 else 0.0
            nav *= 1.0 + daily_ret

        pending_cash_flow = 0.0
        peak_nav = max(peak_nav, nav)
        bench_ret = (
            round((bench_bar.close / bench_base - 1.0) * 100.0, 4)
            if (bench_bar is not None and bench_base and bench_base > 0)
            else None
        )
        prev_val = total_val
        if start is not None and day < start:
            continue
        pt = PortfolioHistoryPoint(
            as_of=day,
            known_at=day_known,
            nav_index=round(nav, 4),
            daily_return_pct=round(daily_ret * 100.0, 4),
            cumulative_return_pct=round(nav - 100.0, 4),
            benchmark_symbol=benchmark_symbol if bench_bar is not None else "NONE",
            benchmark_cumulative_return_pct=bench_ret,
            drawdown_pct=round((nav / peak_nav - 1.0) * 100.0, 4),
            total_value=round(total_val, 2),
        )
        redacted = pt.redact(mode)
        if redacted is not None:
            points.append(redacted)
    return tuple(points)
