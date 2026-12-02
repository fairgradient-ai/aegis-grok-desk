"""The walk-away net of a recommended trade, read from YOUR criteria (structuring.toml), never from a quote.

A card prints "Walk away below <net>": the worst net that still passes the criteria you wrote. recommend.py emits the
figure in its decision JSON, so the number on the card is tool output and the number-provenance lint holds. ``thin``
is a comparison only and is never printed as a number: inside THIN_MARGIN of your walk-away, or on a grade C quote,
the card says "Thin".
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping, NamedTuple, Optional

THIN_MARGIN = Decimal("0.10")      # per share: inside this distance of your walk-away, the card says "Thin"
SHORT_SALES = frozenset({"covered_call", "cash_secured_put"})


class WalkAway(NamedTuple):
    net: Decimal                   # signed per share (+ credit, - debit): the worst net that still passes
    words: str                     # the criterion, in the card's words
    moves_with: str = ""           # "" = fixed; else the symbol whose price moves it (net_time_value only)


def intrinsic(right: str, strike: Decimal, spot: Decimal) -> Decimal:
    return max(spot - strike, Decimal("0")) if right == "C" else max(strike - spot, Decimal("0"))


def walk_away(structure: str, action: str, criteria: Mapping[str, Mapping[str, Any]],
              old_leg: Optional[Mapping[str, Any]] = None, new_leg: Optional[Mapping[str, Any]] = None,
              spot: Optional[Decimal] = None, symbol: str = "") -> Optional[WalkAway]:
    """None = your criteria set no price limit for this trade (the card says exactly that)."""
    if action == "OPEN" and structure in SHORT_SALES:
        section = "covered_call" if structure == "covered_call" else "roll"   # put ideas reuse the roll's criteria
        floor = criteria.get(section, {}).get("min_credit")
        return None if floor is None else WalkAway(Decimal(str(floor)), "your min credit")
    if action == "ROLL" and structure in SHORT_SALES:
        roll = criteria.get("roll", {})
        test = roll.get("roll_test") or ("credit" if roll.get("credit_only") is True else "none")
        if test == "credit":
            return WalkAway(Decimal("0"), "your credit-only rule")
        if test == "net_time_value" and old_leg and new_leg and spot is not None:
            # time value sold >= time value bought  <=>  net >= intrinsic(new) - intrinsic(old)
            net = (intrinsic(new_leg["right"], Decimal(str(new_leg["strike"])), spot)
                   - intrinsic(old_leg["right"], Decimal(str(old_leg["strike"])), spot))
            return WalkAway(net, "your time-value rule", symbol)
        return None
    if structure == "collar":
        debit = criteria.get("collar", {}).get("max_net_debit")
        if debit is not None:
            return WalkAway(-Decimal(str(debit)), "your max net debit")
    return None


def thin(net_per_share: Decimal, worst_grade: str, limit: Optional[WalkAway],
         new_leg_bid: Optional[Decimal] = None, min_credit: Optional[Decimal] = None) -> bool:
    """A comparison, never printed as a number."""
    if worst_grade == "C":
        return True
    if new_leg_bid is not None and min_credit is not None and new_leg_bid - min_credit <= THIN_MARGIN:
        return True
    return limit is not None and net_per_share - limit.net <= THIN_MARGIN
