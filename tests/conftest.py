"""Fixtures for YNAB PayPal Matcher tests."""

from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.ynab_paypal.paypal import PayPalTransaction
from custom_components.ynab_paypal.ynab import YnabAccount, YnabBudget, YnabTransaction

pytest_plugins = ["pytest_homeassistant_custom_component"]

BUDGET = YnabBudget(id="budget-1", name="Household", currency="USD")
ACCOUNTS = [
    YnabAccount(
        id="checking", name="Checking", type="checking", on_budget=True, closed=False
    ),
    YnabAccount(
        id="savings", name="Savings", type="savings", on_budget=True, closed=False
    ),
]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations in all tests."""
    return


def ynab_txn(
    id: str, d: date, amount: int, payee: str = "PayPal", memo: str | None = None
) -> YnabTransaction:
    """Build a YNAB transaction."""
    return YnabTransaction(
        id=id,
        date=d,
        amount=amount,
        account_id="checking",
        payee_name=payee,
        import_payee_name=None,
        import_payee_name_original=None,
        memo=memo,
        transfer_account_id=None,
        deleted=False,
    )


def pp_txn(
    id: str,
    when: datetime,
    amount: int,
    *,
    code: str = "T0006",
    account: str = "acct-a",
    name: str = "Alex",
    counterparty: str | None = "Acme Store",
    items: list[str] | None = None,
    currency: str = "USD",
    reference_id: str | None = None,
    status: str = "S",
) -> PayPalTransaction:
    """Build a PayPal transaction."""
    return PayPalTransaction(
        id=id,
        account=account,
        account_name=name,
        event_code=code,
        initiated=when if when.tzinfo else when.replace(tzinfo=UTC),
        amount=amount,
        currency=currency,
        status=status,
        reference_id=reference_id,
        counterparty=counterparty,
        items=items or [],
    )


@pytest.fixture
def mock_ynab():
    """Mock the YNAB client everywhere it is constructed."""
    client = AsyncMock()
    client.get_budgets.return_value = [BUDGET]
    client.get_accounts.return_value = ACCOUNTS
    client.get_account_transactions.return_value = []
    with (
        patch(
            "custom_components.ynab_paypal.config_flow.YnabClient", return_value=client
        ),
        patch("custom_components.ynab_paypal.YnabClient", return_value=client),
        patch("custom_components.ynab_paypal.sync.YnabClient", return_value=client),
    ):
        yield client


@pytest.fixture
def mock_paypal():
    """Mock the PayPal client everywhere it is constructed."""
    client = AsyncMock()
    client.search_transactions.return_value = []
    with (
        patch(
            "custom_components.ynab_paypal.config_flow.PayPalClient",
            return_value=client,
        ),
        patch("custom_components.ynab_paypal.sync.PayPalClient", return_value=client),
    ):
        yield client
