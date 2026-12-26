"""Deterministic perps risk checks and sizing (ADR-025).

Strategies only say long, short, or flat. This module alone decides whether a position may
open and how large it is, from owner-approved limits (UD-23). A rejection lists every
failed rule so the journal shows why.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal

from .math import PerpSide, fee_usd, leverage_for_buffer, liquidation_price
from .params import PerpsParams

HUNDRED = Decimal(100)
# A collateral % is kept to four decimals, as in the experiment that tested the range.
PCT_STEP = Decimal("0.0001")


@dataclass(frozen=True)
class AccountView:
    """What the risk checks need to know about the paper account."""

    free_cash_usd: Decimal
    equity_usd: Decimal
    day_start_equity_usd: Decimal
    open_markets: frozenset[str]
    gross_size_usd: Decimal
    halted: bool


@dataclass(frozen=True)
class OpenProposal:
    """A sized proposal to open a position."""

    market: str
    side: PerpSide
    collateral_usd: Decimal
    size_usd: Decimal
    entry_price: Decimal
    liquidation_price: Decimal
    leverage: Decimal = Decimal(0)
    # The share of equity the position was sized at, before free cash limited it.
    collateral_pct: Decimal = Decimal(0)


@dataclass(frozen=True)
class PerpRiskDecision:
    """Approve or reject an open, with reasons."""

    approved: bool
    proposal: OpenProposal | None
    reasons: list[str] = field(default_factory=list)


def opening_leverage(params: PerpsParams, daily_move: Decimal | None) -> Decimal:
    """
    Leverage for a new position: fixed, or assessed from the market's volatility.

    Without ``liquidation_buffer_daily_moves`` every position opens at the owner's target
    leverage. With it, the leverage is the one that keeps liquidation that many typical
    daily moves away, never above the target leverage; when the volatility is unknown the
    answer is 0, which sizes the position to nothing so the open is refused (fail closed).

    Args:
        params (PerpsParams): Resolved parameters.
        daily_move (Decimal | None): The market's typical daily move as a fraction.

    Returns:
        Decimal: Leverage, or 0 when it cannot be assessed.
    """
    if params.liquidation_buffer_daily_moves is None:
        return params.target_leverage
    if daily_move is None or daily_move <= 0:
        return Decimal(0)
    return leverage_for_buffer(
        daily_move,
        params.liquidation_buffer_daily_moves,
        params.close_fee_bps,
        params.maintenance_bps,
        params.target_leverage,
    )


def collateral_pct(params: PerpsParams, confidence: Decimal | None) -> Decimal:
    """
    Share of equity a new position posts: the cap, or a point in the owner's range.

    Without ``min_collateral_per_position_pct`` every position posts
    ``max_collateral_per_position_pct``. With it (ADR-054) the share runs from the
    minimum at confidence 0 to the maximum at confidence 1; when the confidence is
    unknown the answer is 0, which sizes the position to nothing so the open is refused
    (fail closed).

    Args:
        params (PerpsParams): Resolved parameters.
        confidence (Decimal | None): Score from ``trader.perps.confidence`` (0 to 1).

    Returns:
        Decimal: % of equity, or 0 when it cannot be assessed.
    """
    low, high = params.min_collateral_per_position_pct, params.max_collateral_per_position_pct
    if low is None:
        return high
    if confidence is None:
        return Decimal(0)
    # Reason: neither a score outside 0..1 nor the rounding to the step may carry the size
    # past an end of the owner's range.
    score = min(max(confidence, Decimal(0)), Decimal(1))
    return min(max((low + (high - low) * score).quantize(PCT_STEP), low), high)


def size_open(
    params: PerpsParams,
    account: AccountView,
    market: str,
    side: PerpSide,
    mark: Decimal,
    daily_move: Decimal | None = None,
    confidence: Decimal | None = None,
) -> OpenProposal:
    """
    Size a new position deterministically.

    Collateral is the per-position share of equity (see ``collateral_pct``), limited by
    free cash after the opening fee; size is collateral times the opening leverage (see
    ``opening_leverage``).

    Args:
        params (PerpsParams): Resolved parameters.
        account (AccountView): Account state.
        market (str): Market, e.g. ``SOL``.
        side (PerpSide): Direction.
        mark (Decimal): Current mark price used as the entry price.
        daily_move (Decimal | None): The market's typical daily move as a fraction; needed
            only when leverage is assessed from volatility.
        confidence (Decimal | None): Confidence score (0 to 1); needed only when the
            account sizes inside a range.

    Returns:
        OpenProposal: Proposal (may still fail the checks).
    """
    lev = opening_leverage(params, daily_move)
    share = collateral_pct(params, confidence)
    cap = account.equity_usd * share / HUNDRED
    # Reason: the opening fee is charged on size, so leave room for it in free cash.
    fee_share = lev * params.open_fee_bps / Decimal(10_000)
    affordable = account.free_cash_usd / (1 + fee_share)
    # Reason: round down so rounding can never push collateral past the cap or free cash.
    collateral = max(min(cap, affordable), Decimal(0)).quantize(Decimal("0.01"), ROUND_DOWN)
    size = (collateral * lev).quantize(Decimal("0.01"), ROUND_DOWN)
    contract = (params.contract_sizes or {}).get(market)
    if contract is not None and size > 0:
        collateral, size = whole_contracts(params, account, contract * mark, collateral, size)
        lev = (size / collateral).quantize(Decimal("0.1")) if size > 0 else lev
    liq = (
        liquidation_price(
            side, size, collateral, mark, params.close_fee_bps, Decimal(0), params.maintenance_bps
        )
        if size > 0
        else Decimal(0)
    )
    return OpenProposal(market, side, collateral, size, mark, liq, lev, share)


def whole_contracts(
    params: PerpsParams,
    account: AccountView,
    contract_usd: Decimal,
    collateral: Decimal,
    size: Decimal,
) -> tuple[Decimal, Decimal]:
    """
    Turn a sized position into whole venue contracts (ADR-075).

    The size goes to the nearest whole number of contracts, at least one. If that needs
    more leverage than ``max_leverage``, the collateral rises to the least that carries it,
    but never past the per-position cap or free cash; if even that cannot carry one
    contract the size is 0 and the open is refused. The leverage is never raised past the
    owner's cap and the stop stays a share of the (possibly larger) collateral.

    Args:
        params (PerpsParams): Resolved parameters.
        account (AccountView): Account state.
        contract_usd (Decimal): One contract's value at the mark price.
        collateral (Decimal): Collateral sized by the usual rules.
        size (Decimal): Position size sized by the usual rules.

    Returns:
        tuple[Decimal, Decimal]: (collateral, size); size 0 when no contract fits.
    """
    cent = Decimal("0.01")
    contracts = max((size / contract_usd).quantize(Decimal(1), ROUND_HALF_UP), Decimal(1))
    whole = contracts * contract_usd
    need = (whole / params.max_leverage).quantize(cent, ROUND_UP)
    if need <= collateral:
        return collateral, whole.quantize(cent, ROUND_DOWN)
    cap = (account.equity_usd * params.max_collateral_per_position_pct / HUNDRED).quantize(
        cent, ROUND_DOWN
    )
    fee_share = params.max_leverage * params.open_fee_bps / Decimal(10_000)
    room = min(cap, (account.free_cash_usd / (1 + fee_share)).quantize(cent, ROUND_DOWN))
    # Reason: fewer contracts than rounded to, but more than none, when the room allows them.
    fits = (room * params.max_leverage / contract_usd).quantize(Decimal(1), ROUND_DOWN)
    contracts = min(contracts, fits)
    if contracts < 1:
        return collateral, Decimal(0)
    whole = contracts * contract_usd
    need = max((whole / params.max_leverage).quantize(cent, ROUND_UP), collateral)
    return min(need, room), whole.quantize(cent, ROUND_DOWN)


def contract_fits(params: PerpsParams, equity_usd: Decimal, market: str, mark: Decimal) -> bool:
    """
    False when even the largest allowed position cannot carry one contract (ADR-095).

    The best case for ``whole_contracts``: the per-position cap posted in full, at
    ``max_leverage``, with cash to spare. Below that, ``size_open`` always gives size 0.

    Args:
        params (PerpsParams): Resolved parameters.
        equity_usd (Decimal): Account equity.
        market (str): Market, e.g. ``ETH``.
        mark (Decimal): Price the position would open at.

    Returns:
        bool: True when one contract could fit, or the market has no contract size.
    """
    contract = (params.contract_sizes or {}).get(market)
    if contract is None:
        return True
    cent = Decimal("0.01")
    cap = (equity_usd * params.max_collateral_per_position_pct / HUNDRED).quantize(cent, ROUND_DOWN)
    # Reason: a close between this check and the open rounds to the cent, which can lift the cap
    # by one cent; a doubtful trade counts as fitting.
    return (contract * mark / params.max_leverage).quantize(cent, ROUND_UP) <= cap + cent


def check_open(
    params: PerpsParams, account: AccountView, proposal: OpenProposal
) -> PerpRiskDecision:
    """
    Apply every perps open rule.

    Args:
        params (PerpsParams): Resolved parameters.
        account (AccountView): Account state.
        proposal (OpenProposal): Sized proposal.

    Returns:
        PerpRiskDecision: Decision with every failed rule.
    """
    r: list[str] = []
    p = proposal
    if account.halted:
        r.append("PERP_KILL_SWITCH_ENGAGED")
    if p.market not in params.markets:
        r.append("PERP_MARKET_NOT_ALLOWED")
    if p.market in account.open_markets:
        r.append("PERP_POSITION_ALREADY_OPEN")
    if len(account.open_markets) >= params.max_open_positions:
        r.append("PERP_MAX_OPEN_POSITIONS")
    day_loss = account.day_start_equity_usd - account.equity_usd
    if day_loss >= account.day_start_equity_usd * params.daily_loss_limit_pct / HUNDRED:
        r.append("PERP_DAILY_LOSS_LIMIT")
    if params.liquidation_buffer_daily_moves is not None and p.leverage <= 0:
        r.append("PERP_VOLATILITY_UNAVAILABLE")
        return PerpRiskDecision(False, None, r)
    if params.min_collateral_per_position_pct is not None and p.collateral_pct <= 0:
        r.append("PERP_CONFIDENCE_UNAVAILABLE")
        return PerpRiskDecision(False, None, r)
    if p.collateral_usd > 0 and p.size_usd <= 0 and params.contract_sizes:
        if p.market in params.contract_sizes:
            r.append("PERP_BELOW_ONE_CONTRACT")
            return PerpRiskDecision(False, None, r)
    if p.collateral_usd <= 0 or p.size_usd <= 0:
        r.append("PERP_NO_COLLATERAL_AVAILABLE")
        return PerpRiskDecision(False, None, r)
    if p.size_usd / p.collateral_usd > params.max_leverage:
        r.append("PERP_LEVERAGE_ABOVE_MAX")
    if p.collateral_usd > account.equity_usd * params.max_collateral_per_position_pct / HUNDRED:
        r.append("PERP_COLLATERAL_ABOVE_CAP")
    if p.collateral_usd + fee_usd(p.size_usd, params.open_fee_bps) > account.free_cash_usd:
        r.append("PERP_INSUFFICIENT_FREE_CASH")
    gross = account.gross_size_usd + p.size_usd
    if gross > account.equity_usd * params.max_total_size_pct_of_equity / HUNDRED:
        r.append("PERP_TOTAL_SIZE_ABOVE_CAP")
    distance = abs(p.entry_price - p.liquidation_price) / p.entry_price * HUNDRED
    if distance < params.min_liquidation_distance_pct:
        r.append("PERP_LIQUIDATION_TOO_CLOSE")
    return PerpRiskDecision(not r, p if not r else None, r)
