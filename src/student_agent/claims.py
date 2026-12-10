"""Rule-based reading of the customer message.

The message is a *claim*, never a fact: this module only decides which specialist agents the
coordinator should ask. Every conclusion is later taken from MCP evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum


class ClaimType(StrEnum):
    REFUND_STATUS = "REFUND_STATUS"  # "where is my refund", "haven't received my refund"
    CANCELED_CHARGED = "CANCELED_CHARGED"
    UNAVAILABLE_CHARGED = "UNAVAILABLE_CHARGED"
    NOT_RECEIVED = "NOT_RECEIVED"
    LATE_DELIVERY = "LATE_DELIVERY"
    DUPLICATE_CHARGE = "DUPLICATE_CHARGE"
    OVERCHARGE = "OVERCHARGE"
    PAYMENT_GENERIC = "PAYMENT_GENERIC"
    UNKNOWN = "UNKNOWN"


PAYMENT_CLAIMS = frozenset(
    {ClaimType.DUPLICATE_CHARGE, ClaimType.OVERCHARGE, ClaimType.PAYMENT_GENERIC}
)
DELIVERY_CLAIMS = frozenset({ClaimType.LATE_DELIVERY, ClaimType.NOT_RECEIVED})

# Ordered: the first matching rule wins (refund questions mention "canceled" too).
_RULES: tuple[tuple[ClaimType, re.Pattern[str]], ...] = (
    (ClaimType.REFUND_STATUS,
     re.compile(r"(where is (the|my) refund|(haven'?t|not) (yet )?received (my|the) refund)")),
    (ClaimType.CANCELED_CHARGED, re.compile(r"cancel+ed")),
    (ClaimType.UNAVAILABLE_CHARGED, re.compile(r"(out of stock|unavailable)")),
    (ClaimType.NOT_RECEIVED, re.compile(r"(never|not) (received|arrived|got)")),
    (ClaimType.LATE_DELIVERY, re.compile(r"(\blate\b|after the promised|delay)")),
    (ClaimType.DUPLICATE_CHARGE,
     re.compile(r"(twice|double|more than one charge|several payments|same charge)")),
    (ClaimType.OVERCHARGE, re.compile(r"(charged more|does not match|overcharg)")),
    (ClaimType.PAYMENT_GENERIC, re.compile(r"(payment|charge|paid)")),
)
_AMOUNT = re.compile(r"R\$\s*([0-9]+(?:[.,][0-9]{1,2})?)")
_DAYS_LATE = re.compile(r"([0-9]+)\s+days?\s+late")


@dataclass(frozen=True)
class Claim:
    claim_type: ClaimType
    claimed_amount_brl: float | None  # what the customer says, never used as a refund amount
    claimed_days_late: int | None


def read_claim(message: str) -> Claim:
    text = message.lower()
    claim_type = next(
        (kind for kind, pattern in _RULES if pattern.search(text)), ClaimType.UNKNOWN
    )
    amount = _AMOUNT.search(message)
    days = _DAYS_LATE.search(text)
    return Claim(
        claim_type=claim_type,
        claimed_amount_brl=float(amount.group(1).replace(",", ".")) if amount else None,
        claimed_days_late=int(days.group(1)) if days else None,
    )
