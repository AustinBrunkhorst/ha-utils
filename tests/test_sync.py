"""End-to-end tests for setup and the sync service."""

from __future__ import annotations

from datetime import datetime, timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ynab_paypal.const import DOMAIN
from custom_components.ynab_paypal.paypal import PayPalAuthError
from custom_components.ynab_paypal.ynab import YnabAuthError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .conftest import pp_txn, ynab_txn
from .test_config_flow import ENTRY_DATA, paypal_subentry


@pytest.fixture
async def entry(
    hass: HomeAssistant, mock_ynab, mock_paypal, freezer: FrozenDateTimeFactory
):
    """Set up a loaded entry with two PayPal accounts."""
    await hass.config.async_set_time_zone("America/Chicago")
    freezer.move_to("2026-11-21 18:00:00+00:00")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Household",
        unique_id="budget-1",
        data=ENTRY_DATA,
        subentries_data=[
            paypal_subentry("Alex", "cid-a"),
            paypal_subentry("Sam", "cid-b"),
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _ids(entry):
    return {s.title: s.subentry_id for s in entry.subentries.values()}


async def test_sync(hass: HomeAssistant, entry, mock_ynab, mock_paypal) -> None:
    """Matching transactions get their memo updated; reruns are idempotent."""
    today = dt_util.now().date()
    ids = _ids(entry)
    mock_ynab.get_account_transactions.return_value = [
        ynab_txn("y1", today, -25_000, "PayPal Inst Xfer"),
        ynab_txn("y2", today, -9_990, "PAYPAL", memo="gift"),
        ynab_txn("y3", today, -5_000, "PayPal"),  # nothing matches
        ynab_txn("y4", today, -25_000, "Grocery"),  # not PayPal
    ]

    async def search(start, end, account, name):
        noon = datetime.combine(today - timedelta(days=1), datetime.min.time()).replace(
            hour=12, tzinfo=dt_util.get_default_time_zone()
        )
        if name == "Alex":
            return [
                pp_txn(
                    "p1", noon, -25_000, account=account, name=name, items=["Widget"]
                ),
                pp_txn("f1", noon, 25_000, code="T0300", account=account, name=name),
            ]
        return [
            pp_txn(
                "p2",
                noon,
                -9_990,
                account=account,
                name=name,
                counterparty="Netflix",
                code="T0002",
            ),
        ]

    mock_paypal.search_transactions.side_effect = search

    # Dry run changes nothing
    resp = await hass.services.async_call(
        DOMAIN, "sync", {"dry_run": True}, blocking=True, return_response=True
    )
    assert len(resp["matched"]) == 2
    mock_ynab.update_transactions.assert_not_called()

    resp = await hass.services.async_call(
        DOMAIN, "sync", {}, blocking=True, return_response=True
    )
    assert resp["checked"] == 3
    assert [u["ynab_transaction_id"] for u in resp["unmatched"]] == ["y3"]
    updates = {u["id"]: u for u in mock_ynab.update_transactions.call_args.args[1]}
    assert updates == {
        "y1": {"id": "y1", "memo": "PayPal (Alex): Acme Store – Widget"},
        "y2": {
            "id": "y2",
            "memo": "PayPal (Sam): Netflix · Subscription payment | gift",
        },
    }
    assert ids  # both accounts used

    await hass.async_block_till_done()
    assert (
        hass.states.get("sensor.ynab_paypal_household_matched_transactions").state
        == "2"
    )
    assert (
        hass.states.get("sensor.ynab_paypal_household_unmatched_transactions").state
        == "1"
    )

    # Second run skips already processed transactions
    mock_ynab.update_transactions.reset_mock()
    resp = await hass.services.async_call(
        DOMAIN, "sync", {}, blocking=True, return_response=True
    )
    assert resp["checked"] == 1
    assert resp["matched"] == []
    mock_ynab.update_transactions.assert_not_called()


async def test_paypal_auth_issue(
    hass: HomeAssistant, entry, mock_ynab, mock_paypal
) -> None:
    """A PayPal account with bad credentials raises a repair issue."""
    mock_ynab.get_account_transactions.return_value = [
        ynab_txn("y1", dt_util.now().date(), -25_000)
    ]
    mock_paypal.search_transactions.side_effect = PayPalAuthError("nope")
    resp = await hass.services.async_call(
        DOMAIN, "sync", {}, blocking=True, return_response=True
    )
    assert len(resp["errors"]) == 2
    issues = ir.async_get(hass).issues
    assert sum(1 for (d, _) in issues if d == DOMAIN) == 2


async def test_ynab_auth_failure_starts_reauth(
    hass: HomeAssistant, entry, mock_ynab
) -> None:
    """A revoked YNAB token starts reauth."""
    mock_ynab.get_account_transactions.side_effect = YnabAuthError
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "sync", {}, blocking=True, return_response=True
        )
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)


async def test_setup_auth_failure(hass: HomeAssistant, mock_ynab) -> None:
    """Setup with a bad token goes into reauth."""
    mock_ynab.get_budgets.side_effect = YnabAuthError
    entry = MockConfigEntry(domain=DOMAIN, unique_id="budget-1", data=ENTRY_DATA)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
