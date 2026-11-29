"""Tests for the config, options and subentry flows."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ynab_paypal.const import DOMAIN, SUBENTRY_TYPE_PAYPAL
from custom_components.ynab_paypal.paypal import PayPalAuthError, PayPalPermissionError
from custom_components.ynab_paypal.ynab import YnabAuthError
from homeassistant import config_entries
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

ENTRY_DATA = {
    "access_token": "tok",
    "budget_id": "budget-1",
    "budget_name": "Household",
    "currency": "USD",
    "account_ids": ["checking"],
}
PAYPAL_DATA = {
    "name": "Alex",
    "client_id": "cid-a",
    "client_secret": "secret",
    "environment": "live",
}


def _entry(hass: HomeAssistant, subentries=()) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Household",
        unique_id="budget-1",
        data=ENTRY_DATA,
        subentries_data=list(subentries),
    )
    entry.add_to_hass(hass)
    return entry


async def test_user_flow(hass: HomeAssistant, mock_ynab) -> None:
    """Full setup: token -> (single budget auto-picked) -> accounts."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["step_id"] == "user"

    mock_ynab.get_budgets.side_effect = YnabAuthError
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"access_token": "bad"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    mock_ynab.get_budgets.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"access_token": "tok"}
    )
    assert result["step_id"] == "accounts"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_ids": []}
    )
    assert result["errors"] == {"base": "no_accounts_selected"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_ids": ["checking"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Household"
    assert result["data"] == ENTRY_DATA
    assert result["result"].unique_id == "budget-1"


async def test_duplicate_budget(hass: HomeAssistant, mock_ynab) -> None:
    """The same budget cannot be added twice."""
    _entry(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"access_token": "tok"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reconfigure(hass: HomeAssistant, mock_ynab) -> None:
    """Reconfigure updates the token and accounts."""
    entry = _entry(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"access_token": "new"}
    )
    assert result["step_id"] == "reconfigure_accounts"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"account_ids": ["checking", "savings"]}
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["access_token"] == "new"
    assert entry.data["account_ids"] == ["checking", "savings"]


async def test_reauth(hass: HomeAssistant, mock_ynab) -> None:
    """Reauth replaces the token."""
    entry = _entry(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"access_token": "fresh"}
    )
    assert result["reason"] == "reauth_successful"
    assert entry.data["access_token"] == "fresh"


async def test_options(hass: HomeAssistant, mock_ynab) -> None:
    """Options are stored."""
    entry = _entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "lookback_days": 30.0,
            "date_tolerance_days": 2.0,
            "payee_pattern": "paypal|pp\\*",
            "memo_mode": "replace",
            "include_account_name": True,
            "include_items": False,
            "update_payee": True,
            "flag_color": "blue",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["lookback_days"] == 30
    assert entry.options["flag_color"] == "blue"


async def test_paypal_subentry_add_and_edit(
    hass: HomeAssistant, mock_ynab, mock_paypal
) -> None:
    """PayPal accounts are added and edited as subentries."""
    entry = _entry(hass)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_PAYPAL),
        context={"source": config_entries.SOURCE_USER},
    )
    assert result["step_id"] == "user"

    mock_paypal.validate.side_effect = PayPalPermissionError
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], PAYPAL_DATA
    )
    assert result["errors"] == {"base": "missing_permission"}

    mock_paypal.validate.side_effect = None
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], PAYPAL_DATA
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (subentry,) = entry.subentries.values()
    assert subentry.title == "Alex"
    assert subentry.unique_id == "cid-a"

    # Duplicate client id
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_TYPE_PAYPAL),
        context={"source": config_entries.SOURCE_USER},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**PAYPAL_DATA, "name": "Other"}
    )
    assert result["reason"] == "already_configured"

    # Edit
    result = await entry.start_subentry_reconfigure_flow(hass, subentry.subentry_id)
    assert result["step_id"] == "reconfigure"
    mock_paypal.validate.side_effect = PayPalAuthError
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**PAYPAL_DATA, "name": "Alex B", "client_secret": "s2"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    mock_paypal.validate.side_effect = None
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**PAYPAL_DATA, "name": "Alex B", "client_secret": "s2"}
    )
    assert result["reason"] == "reconfigure_successful"
    subentry = entry.subentries[subentry.subentry_id]
    assert subentry.title == "Alex B"
    assert subentry.data["client_secret"] == "s2"


def paypal_subentry(name: str, client_id: str) -> ConfigSubentryData:
    """Subentry data helper."""
    return ConfigSubentryData(
        data={**PAYPAL_DATA, "name": name, "client_id": client_id},
        subentry_type=SUBENTRY_TYPE_PAYPAL,
        title=name,
        unique_id=client_id,
    )
