"""Pure matching logic between YNAB and PayPal transactions.

This module has no Home Assistant dependencies so it can be unit tested easily.

How PayPal shows up in a bank account
-------------------------------------
When a PayPal purchase is funded from a bank account, PayPal records two
transactions: the payment itself (e.g. ``T0006``, ``-25.00``) and a bank funding
transaction (``T03xx``, ``+25.00``). The bank account only shows a generic
"PAYPAL INST XFER" style line for ``-25.00``. We therefore match a YNAB
transaction against:

1. A funding transaction for the same amount, resolved to the payment it funded
   (strongest signal — it proves the money came from the bank, and works even if
   the purchase itself was in a foreign currency).
2. A payment for the same amount in the budget currency.
3. A bank transfer (funding/withdrawal) with no resolvable payment. This still
   tells you *whose* PayPal account the money moved through.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo
import re

from .paypal import PayPalTransaction
from .ynab import YnabTransaction

# Event code prefixes that are not purchases/refunds.
CURRENCY_CONVERSION = "T02"
BANK_FUNDING = "T03"  # bank -> PayPal
BANK_WITHDRAWAL = "T04"  # PayPal -> bank
NON_PAYMENT_PREFIXES = ("T02", "T03", "T04", "T21")
TRANSFER_PREFIXES = (BANK_FUNDING, BANK_WITHDRAWAL)
# Denied / reversed transactions never reach the bank.
IGNORED_STATUSES = {"D", "V"}

TIER_FUNDED_PAYMENT = 0
TIER_PAYMENT = 1
TIER_TRANSFER = 2

FUNDING_LINK_WINDOW = timedelta(days=1)
FUNDING_NEARBY_WINDOW = timedelta(minutes=5)

EVENT_LABELS = {
    "T0002": "Subscription payment",
    "T0013": "Donation",
    "T1107": "Refund",
    "T1106": "Payment reversal",
}


def is_payment(txn: PayPalTransaction) -> bool:
    """Return True if the transaction is a purchase, refund or similar."""
    return not txn.event_code.startswith(NON_PAYMENT_PREFIXES)


def is_transfer(txn: PayPalTransaction) -> bool:
    """Return True if the transaction moves money between PayPal and a bank."""
    return txn.event_code.startswith(TRANSFER_PREFIXES)


@dataclass(slots=True)
class Candidate:
    """A possible PayPal match for a YNAB transaction."""

    anchor: PayPalTransaction  # the transaction whose amount matched the bank
    payment: PayPalTransaction | None  # the purchase/refund, if known
    tier: int
    day_diff: int

    @property
    def key(self) -> str:
        """Identity used to detect distinct candidates."""
        return (self.payment or self.anchor).id

    @property
    def ids(self) -> set[str]:
        """All PayPal transaction ids consumed by this candidate."""
        ids = {self.anchor.id}
        if self.payment is not None:
            ids.add(self.payment.id)
        return ids

    @property
    def score(self) -> tuple[int, int]:
        """Lower is better."""
        return (self.day_diff, self.tier)


@dataclass(slots=True)
class Match:
    """A YNAB transaction matched to PayPal."""

    ynab: YnabTransaction
    candidate: Candidate

    @property
    def details(self) -> PayPalTransaction:
        """The transaction holding the most useful details."""
        return self.candidate.payment or self.candidate.anchor


@dataclass(slots=True)
class MatchResult:
    """Outcome of a matching run."""

    matches: list[Match] = field(default_factory=list)
    unmatched: list[YnabTransaction] = field(default_factory=list)
    ambiguous: list[tuple[YnabTransaction, list[Candidate]]] = field(
        default_factory=list
    )


def is_paypal_transaction(txn: YnabTransaction, pattern: re.Pattern[str]) -> bool:
    """Return True if the YNAB transaction looks like a PayPal transaction."""
    if txn.deleted or txn.transfer_account_id or txn.amount == 0:
        return False
    return bool(pattern.search(txn.searchable_text))


def _resolve_funded_payment(
    funding: PayPalTransaction, same_account: list[PayPalTransaction]
) -> PayPalTransaction | None:
    """Find the payment a bank funding transaction paid for."""
    payments = [t for t in same_account if is_payment(t) and t.id != funding.id]

    # 1. Explicit reference in either direction.
    for txn in payments:
        if txn.id == funding.reference_id or txn.reference_id == funding.id:
            return txn

    # 2. Payment for the opposite amount, same currency, close in time.
    exact = [
        t
        for t in payments
        if t.amount == -funding.amount
        and t.currency == funding.currency
        and abs(t.initiated - funding.initiated) <= FUNDING_LINK_WINDOW
    ]
    if exact:
        return min(exact, key=lambda t: abs(t.initiated - funding.initiated))

    # 3. A single outgoing payment created at (almost) the same moment, e.g. a
    #    purchase in a foreign currency funded from the bank.
    nearby = [
        t
        for t in payments
        if t.amount < 0
        and abs(t.initiated - funding.initiated) <= FUNDING_NEARBY_WINDOW
    ]
    if len(nearby) == 1:
        return nearby[0]
    return None


def _local_date(dt: datetime, tz: tzinfo | None):
    return dt.astimezone(tz).date() if tz else dt.date()


def build_candidates(
    ynab_txn: YnabTransaction,
    paypal_txns: Iterable[PayPalTransaction],
    by_account: dict[str, list[PayPalTransaction]],
    *,
    currency: str,
    tolerance_days: int,
    tz: tzinfo | None = None,
) -> list[Candidate]:
    """Return all candidates for a YNAB transaction, best first."""
    candidates: dict[str, Candidate] = {}

    def offer(cand: Candidate) -> None:
        existing = candidates.get(cand.key)
        if existing is None or cand.score < existing.score:
            candidates[cand.key] = cand

    for pp in paypal_txns:
        if pp.status in IGNORED_STATUSES:
            continue
        day_diff = abs((ynab_txn.date - _local_date(pp.initiated, tz)).days)
        if day_diff > tolerance_days:
            continue

        if is_transfer(pp):
            # Money into PayPal (+) is money out of the bank (-), and vice versa.
            if pp.amount != -ynab_txn.amount or pp.currency != currency:
                continue
            payment = None
            if pp.event_code.startswith(BANK_FUNDING):
                payment = _resolve_funded_payment(pp, by_account.get(pp.account, []))
            offer(
                Candidate(
                    anchor=pp,
                    payment=payment,
                    tier=TIER_FUNDED_PAYMENT if payment else TIER_TRANSFER,
                    day_diff=day_diff,
                )
            )
        elif is_payment(pp):
            if pp.amount != ynab_txn.amount or pp.currency != currency:
                continue
            offer(
                Candidate(anchor=pp, payment=pp, tier=TIER_PAYMENT, day_diff=day_diff)
            )

    return sorted(candidates.values(), key=lambda c: c.score)


def match_transactions(
    ynab_txns: list[YnabTransaction],
    paypal_txns: list[PayPalTransaction],
    *,
    currency: str,
    tolerance_days: int,
    used_paypal_ids: set[str] | None = None,
    tz: tzinfo | None = None,
) -> MatchResult:
    """Match YNAB transactions to PayPal transactions one-to-one."""
    used = set(used_paypal_ids or ())
    available = [t for t in paypal_txns if t.id not in used]
    by_account: dict[str, list[PayPalTransaction]] = {}
    for txn in available:
        by_account.setdefault(txn.account, []).append(txn)

    all_candidates = {
        y.id: build_candidates(
            y,
            available,
            by_account,
            currency=currency,
            tolerance_days=tolerance_days,
            tz=tz,
        )
        for y in ynab_txns
    }

    # Resolve the most certain transactions first so they claim their PayPal
    # transactions before looser matches can.
    def certainty(y: YnabTransaction) -> tuple:
        cands = all_candidates[y.id]
        if not cands:
            return (1, 0, 0, y.date)
        return (0, cands[0].score, len(cands), y.date)

    result = MatchResult()
    for ynab_txn in sorted(ynab_txns, key=certainty):
        remaining = [c for c in all_candidates[ynab_txn.id] if not (c.ids & used)]
        if not remaining:
            result.unmatched.append(ynab_txn)
            continue
        best = remaining[0]
        rivals = [c for c in remaining[1:] if c.score == best.score]
        if rivals:
            result.ambiguous.append((ynab_txn, [best, *rivals]))
            continue
        used |= best.ids
        result.matches.append(Match(ynab=ynab_txn, candidate=best))

    return result


def describe(match: Match, *, include_account: bool, include_items: bool) -> str:
    """Build a human readable description of the PayPal transaction."""
    details = match.details
    prefix = f"PayPal ({details.account_name})" if include_account else "PayPal"

    if match.candidate.payment is None:
        return f"{prefix}: Bank transfer"

    parts: list[str] = []
    who = details.counterparty or details.counterparty_email
    if who:
        parts.append(who)
    label = EVENT_LABELS.get(details.event_code)
    if label:
        parts.append(label)

    info: list[str] = []
    if include_items and details.items:
        info.append(", ".join(details.items))
    elif details.subject:
        info.append(details.subject)
    elif details.note:
        info.append(details.note)
    if (
        match.candidate.tier == TIER_FUNDED_PAYMENT
        and details.amount
        and match.candidate.anchor.currency != details.currency
    ):
        # Show the original amount when the purchase was in another currency.
        info.append(f"{abs(details.amount) / 1000:.2f} {details.currency}")

    head = " · ".join(parts) or "Payment"
    text = f"{prefix}: {head}"
    if info:
        text += f" – {' – '.join(info)}"
    return text


def compose_memo(
    existing: str | None, description: str, mode: str, max_length: int
) -> str | None:
    """Merge the description into an existing memo.

    Returns None if the memo already contains the description.
    """
    existing = (existing or "").strip()
    description = description.strip()
    if existing and description in existing:
        return None
    if mode == "replace" or not existing:
        memo = description
    elif mode == "append":
        memo = f"{existing} | {description}"
        if len(memo) > max_length:
            keep = max_length - len(description) - 3
            memo = (
                f"{existing[: max(keep, 0)]} | {description}"
                if keep > 0
                else description
            )
    else:  # prepend
        memo = f"{description} | {existing}"
    if len(memo) > max_length:
        memo = memo[: max_length - 1].rstrip() + "…"
    return memo
