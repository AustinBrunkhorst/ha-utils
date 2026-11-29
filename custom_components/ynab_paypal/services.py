"""Services for the YNAB PayPal Matcher integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_DRY_RUN,
    ATTR_LOOKBACK_DAYS,
    DOMAIN,
    SERVICE_SYNC,
)

if TYPE_CHECKING:
    from . import YnabPayPalConfigEntry

SYNC_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_LOOKBACK_DAYS): vol.All(vol.Coerce(int), vol.Range(1, 365)),
        vol.Optional(ATTR_DRY_RUN, default=False): cv.boolean,
    }
)


def _get_entries(hass: HomeAssistant, call: ServiceCall) -> list[YnabPayPalConfigEntry]:
    if entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID):
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="entry_not_found",
                translation_placeholders={"entry_id": entry_id},
            )
        entries = [entry]
    else:
        entries = hass.config_entries.async_entries(DOMAIN)

    loaded = [e for e in entries if e.state is ConfigEntryState.LOADED]
    if not loaded:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="entry_not_loaded"
        )
    return loaded


async def _async_sync(call: ServiceCall) -> ServiceResponse:
    results = []
    for entry in _get_entries(call.hass, call):
        results.append(
            await entry.runtime_data.async_sync(
                lookback_days=call.data.get(ATTR_LOOKBACK_DAYS),
                dry_run=call.data[ATTR_DRY_RUN],
            )
        )
    if len(results) == 1:
        return results[0]
    return {"budgets": results}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register integration services."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_SYNC,
        _async_sync,
        schema=SYNC_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
