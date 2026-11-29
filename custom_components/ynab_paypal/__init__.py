"""YNAB PayPal Matcher: annotate generic PayPal bank transactions in YNAB."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import CONF_ACCESS_TOKEN, CONF_BUDGET_ID, DOMAIN
from .services import async_setup_services
from .sync import YnabPayPalSyncer
from .ynab import YnabAuthError, YnabClient, YnabError

PLATFORMS: list[Platform] = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type YnabPayPalConfigEntry = ConfigEntry[YnabPayPalSyncer]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration (register services)."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: YnabPayPalConfigEntry) -> bool:
    """Set up a YNAB budget from a config entry."""
    client = YnabClient(async_get_clientsession(hass), entry.data[CONF_ACCESS_TOKEN])
    try:
        budgets = await client.get_budgets()
    except YnabAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="ynab_auth_failed"
        ) from err
    except YnabError as err:
        raise ConfigEntryNotReady(str(err)) from err
    if not any(b.id == entry.data[CONF_BUDGET_ID] for b in budgets):
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="budget_not_found"
        )

    syncer = YnabPayPalSyncer(hass, entry)
    await syncer.async_load()
    entry.runtime_data = syncer

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: YnabPayPalConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: YnabPayPalConfigEntry) -> None:
    """Remove persisted data when the entry is deleted."""
    await YnabPayPalSyncer(hass, entry).async_remove()
