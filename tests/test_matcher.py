"""Tests for the pure matching logic."""

from __future__ import annotations

from datetime import date, datetime
import re

from custom_components.ynab_paypal.matcher import (
    compose_memo,
    describe,
    is_paypal_transaction,
    match_transactions,
)

from .conftest import pp_txn, ynab_txn

D = date(2026, 11, 20)


def _match(ynab, paypal, **kw):
    kw.setdefault("currency", "USD")
    kw.setdefault("tolerance_days", 3)
    return match_transactions(ynab, paypal, **kw)


def test_payee_pattern() -> None:
    """Only PayPal-looking transactions are considered."""
    pattern = re.compile("paypal", re.IGNORECASE)
    assert is_paypal_transaction(ynab_txn("1", D, -1000, "PAYPAL INST XFER"), pattern)
    assert not is_paypal_transaction(ynab_txn("1", D, -1000, "Grocery"), pattern)
    assert is_paypal_transaction(
        ynab_txn("1", D, -1000, "Transfer", memo="paypal external withdrawal"), pattern
    )


def test_bank_funded_payment_preferred() -> None:
    """A funded payment beats an equal payment paid from PayPal balance."""
    ynab = [ynab_txn("y1", D, -25_000)]
    paypal = [
        # Alex: payment funded from bank
        pp_txn("p1", datetime(2026, 11, 19, 15), -25_000, items=["Widget"]),
        pp_txn("f1", datetime(2026, 11, 19, 15), 25_000, code="T0300"),
        # Sam: same amount, paid from PayPal balance (no funding)
        pp_txn("p2", datetime(2026, 11, 19, 16), -25_000, account="acct-b", name="Sam"),
    ]
    result = _match(ynab, paypal)
    assert len(result.matches) == 1
    match = result.matches[0]
    assert match.details.id == "p1"
    assert match.candidate.ids == {"p1", "f1"}
    assert (
        describe(match, include_account=True, include_items=True)
        == "PayPal (Alex): Acme Store – Widget"
    )


def test_funding_linked_by_reference_foreign_currency() -> None:
    """Funding resolves to a foreign currency payment via reference id."""
    ynab = [ynab_txn("y1", D, -54_120)]
    paypal = [
        pp_txn(
            "p1",
            datetime(2026, 11, 18, 9),
            -50_000,
            currency="EUR",
            counterparty="Shop GmbH",
        ),
        pp_txn(
            "f1", datetime(2026, 11, 18, 9), 54_120, code="T0300", reference_id="p1"
        ),
    ]
    result = _match(ynab, paypal)
    assert result.matches[0].details.id == "p1"
    text = describe(result.matches[0], include_account=False, include_items=True)
    assert text == "PayPal: Shop GmbH – 50.00 EUR"


def test_two_accounts_distinct_amounts() -> None:
    """Transactions from different PayPal accounts are attributed correctly."""
    ynab = [ynab_txn("y1", D, -10_000), ynab_txn("y2", D, -20_000)]
    paypal = [
        pp_txn("a", datetime(2026, 11, 19), -10_000, name="Alex"),
        pp_txn("b", datetime(2026, 11, 19), -20_000, account="acct-b", name="Sam"),
    ]
    result = _match(ynab, paypal)
    by_ynab = {m.ynab.id: m.details.account_name for m in result.matches}
    assert by_ynab == {"y1": "Alex", "y2": "Sam"}


def test_ambiguous_same_amount_same_day() -> None:
    """Two equally good candidates are reported, not guessed."""
    ynab = [ynab_txn("y1", D, -10_000)]
    paypal = [
        pp_txn("a", datetime(2026, 11, 19), -10_000, name="Alex"),
        pp_txn("b", datetime(2026, 11, 19), -10_000, account="acct-b", name="Sam"),
    ]
    result = _match(ynab, paypal)
    assert not result.matches
    assert len(result.ambiguous) == 1


def test_closest_date_wins_and_one_to_one() -> None:
    """Each PayPal transaction is used once; closest date wins."""
    ynab = [
        ynab_txn("y1", date(2026, 11, 20), -10_000),
        ynab_txn("y2", date(2026, 11, 23), -10_000),
    ]
    paypal = [
        pp_txn("a", datetime(2026, 11, 19, 12), -10_000),
        pp_txn("b", datetime(2026, 11, 22, 12), -10_000),
    ]
    result = _match(ynab, paypal)
    assert {(m.ynab.id, m.details.id) for m in result.matches} == {
        ("y1", "a"),
        ("y2", "b"),
    }


def test_outside_tolerance_and_used_ids() -> None:
    """Transactions too far apart or already used are not matched."""
    ynab = [ynab_txn("y1", D, -10_000)]
    far = [pp_txn("a", datetime(2026, 11, 10), -10_000)]
    assert _match(ynab, far).unmatched
    near = [pp_txn("a", datetime(2026, 11, 19), -10_000)]
    assert _match(ynab, near, used_paypal_ids={"a"}).unmatched


def test_refund_and_denied() -> None:
    """Refunds match inflows; denied transactions are ignored."""
    ynab = [ynab_txn("y1", D, 15_000)]
    paypal = [
        pp_txn("r", datetime(2026, 11, 19), 15_000, code="T1107"),
        pp_txn("d", datetime(2026, 11, 19), 15_000, status="D"),
    ]
    result = _match(ynab, paypal)
    assert result.matches[0].details.id == "r"
    assert "Refund" in describe(
        result.matches[0], include_account=True, include_items=True
    )


def test_withdrawal_to_bank() -> None:
    """A withdrawal to the bank still identifies the account."""
    ynab = [ynab_txn("y1", D, 40_000)]
    paypal = [pp_txn("w", datetime(2026, 11, 18), -40_000, code="T0400", name="Sam")]
    result = _match(ynab, paypal)
    assert describe(result.matches[0], include_account=True, include_items=True) == (
        "PayPal (Sam): Bank transfer"
    )


def test_compose_memo() -> None:
    """Memo merge modes and idempotency."""
    assert compose_memo(None, "PayPal: X", "prepend", 200) == "PayPal: X"
    assert compose_memo("note", "PayPal: X", "prepend", 200) == "PayPal: X | note"
    assert compose_memo("note", "PayPal: X", "append", 200) == "note | PayPal: X"
    assert compose_memo("note", "PayPal: X", "replace", 200) == "PayPal: X"
    assert compose_memo("PayPal: X | note", "PayPal: X", "prepend", 200) is None
    long = compose_memo("n" * 300, "PayPal: X", "append", 50)
    assert len(long) == 50 and long.endswith("PayPal: X")
    assert len(compose_memo(None, "x" * 300, "prepend", 200)) == 200
