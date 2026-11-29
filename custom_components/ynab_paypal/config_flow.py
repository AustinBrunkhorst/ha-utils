"""Config flow for the YNAB PayPal Matcher integration.

* The config entry holds the YNAB connection (token, budget, bank accounts).
* Each PayPal account is a config subentry, so accounts can be added, edited
  and removed independently from the integration page.
* Matching behaviour is tuned through the options flow.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ACCESS_TOKEN,
    CONF_ACCOUNT_IDS,
    CONF_BUDGET_ID,
    CONF_BUDGET_NAME,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_CURRENCY,
    CONF_DATE_TOLERANCE,
    CONF_ENVIRONMENT,
    CONF_FLAG_COLOR,
    CONF_INCLUDE_ACCOUNT_NAME,
    CONF_INCLUDE_ITEMS,
    CONF_LOOKBACK_DAYS,
    CONF_MEMO_MODE,
    CONF_NAME,
    CONF_PAYEE_PATTERN,
    CONF_UPDATE_PAYEE,
    DEFAULT_DATE_TOLERANCE,
    DEFAULT_FLAG_COLOR,
    DEFAULT_INCLUDE_ACCOUNT_NAME,
    DEFAULT_INCLUDE_ITEMS,
    DEFAULT_LOOKBACK_DAYS,
    DEFAULT_MEMO_MODE,
    DEFAULT_PAYEE_PATTERN,
    DEFAULT_UPDATE_PAYEE,
    DOMAIN,
    ENV_LIVE,
    ENV_SANDBOX,
    FLAG_COLORS,
    MEMO_MODES,
    SUBENTRY_TYPE_PAYPAL,
)
from .paypal import (
    PayPalAuthError,
    PayPalClient,
    PayPalConnectionError,
    PayPalError,
    PayPalPermissionError,
)
from .ynab import (
    YnabAccount,
    YnabAuthError,
    YnabBudget,
    YnabClient,
    YnabConnectionError,
    YnabError,
)

_LOGGER = logging.getLogger(__name__)

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _token_schema(default: str | None = None) -> vol.Schema:
    key = (
        vol.Required(CONF_ACCESS_TOKEN, default=default)
        if default
        else vol.Required(CONF_ACCESS_TOKEN)
    )
    return vol.Schema({key: PASSWORD})


def _accounts_schema(
    accounts: list[YnabAccount], default: list[str] | None = None
) -> vol.Schema:
    options = [
        SelectOptionDict(value=a.id, label=a.name) for a in accounts if not a.closed
    ]
    return vol.Schema(
        {
            vol.Required(CONF_ACCOUNT_IDS, default=default or []): SelectSelector(
                SelectSelectorConfig(
                    options=options, multiple=True, mode=SelectSelectorMode.LIST
                )
            )
        }
    )


async def _validate_token(hass, token: str) -> tuple[list[YnabBudget], str | None]:
    """Return budgets for the token and an error key, if any."""
    client = YnabClient(async_get_clientsession(hass), token)
    try:
        return await client.get_budgets(), None
    except YnabAuthError:
        return [], "invalid_auth"
    except YnabConnectionError:
        return [], "cannot_connect"
    except YnabError:
        _LOGGER.exception("Unexpected YNAB error")
        return [], "unknown"


class YnabPayPalConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the YNAB connection."""

    VERSION = 1
    MINOR_VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._token: str | None = None
        self._budgets: list[YnabBudget] = []
        self._budget: YnabBudget | None = None
        self._accounts: list[YnabAccount] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return YnabPayPalOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this integration."""
        return {SUBENTRY_TYPE_PAYPAL: PayPalAccountSubentryFlow}

    # ----- initial setup -------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the YNAB personal access token."""
        errors: dict[str, str] = {}
        if user_input is not None:
            budgets, error = await _validate_token(
                self.hass, user_input[CONF_ACCESS_TOKEN]
            )
            if error:
                errors["base"] = error
            elif not budgets:
                errors["base"] = "no_budgets"
            else:
                self._token = user_input[CONF_ACCESS_TOKEN]
                self._budgets = budgets
                return await self.async_step_budget()

        return self.async_show_form(
            step_id="user", data_schema=_token_schema(), errors=errors
        )

    async def async_step_budget(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the YNAB budget."""
        if len(self._budgets) == 1 and user_input is None:
            user_input = {CONF_BUDGET_ID: self._budgets[0].id}

        if user_input is not None:
            self._budget = next(
                b for b in self._budgets if b.id == user_input[CONF_BUDGET_ID]
            )
            await self.async_set_unique_id(self._budget.id)
            self._abort_if_unique_id_configured()
            return await self.async_step_accounts()

        return self.async_show_form(
            step_id="budget",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_BUDGET_ID): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=b.id, label=b.name)
                                for b in self._budgets
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )

    async def async_step_accounts(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the bank accounts PayPal withdraws from."""
        assert self._budget is not None and self._token is not None
        errors: dict[str, str] = {}

        if user_input is not None:
            if not user_input[CONF_ACCOUNT_IDS]:
                errors["base"] = "no_accounts_selected"
            else:
                return self.async_create_entry(
                    title=self._budget.name,
                    data={
                        CONF_ACCESS_TOKEN: self._token,
                        CONF_BUDGET_ID: self._budget.id,
                        CONF_BUDGET_NAME: self._budget.name,
                        CONF_CURRENCY: self._budget.currency,
                        CONF_ACCOUNT_IDS: user_input[CONF_ACCOUNT_IDS],
                    },
                )

        if not self._accounts:
            client = YnabClient(async_get_clientsession(self.hass), self._token)
            try:
                self._accounts = await client.get_accounts(self._budget.id)
            except YnabError:
                return self.async_abort(reason="cannot_connect")

        return self.async_show_form(
            step_id="accounts",
            data_schema=_accounts_schema(self._accounts),
            errors=errors,
            description_placeholders={"budget": self._budget.name},
        )

    # ----- reauth ----------------------------------------------------------

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a rejected YNAB token."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new YNAB token."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            budgets, error = await _validate_token(
                self.hass, user_input[CONF_ACCESS_TOKEN]
            )
            if error:
                errors["base"] = error
            elif not any(b.id == entry.data[CONF_BUDGET_ID] for b in budgets):
                errors["base"] = "budget_not_found"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_ACCESS_TOKEN: user_input[CONF_ACCESS_TOKEN]},
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_token_schema(),
            errors=errors,
            description_placeholders={"budget": entry.title},
        )

    # ----- reconfigure -------------------------------------------------------

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the YNAB token and/or the bank accounts to scan."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            token = user_input[CONF_ACCESS_TOKEN]
            budgets, error = await _validate_token(self.hass, token)
            if error:
                errors["base"] = error
            elif not any(b.id == entry.data[CONF_BUDGET_ID] for b in budgets):
                errors["base"] = "budget_not_found"
            else:
                self._token = token
                return await self.async_step_reconfigure_accounts()

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_token_schema(entry.data[CONF_ACCESS_TOKEN]),
            errors=errors,
            description_placeholders={"budget": entry.title},
        )

    async def async_step_reconfigure_accounts(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick bank accounts during reconfigure."""
        entry = self._get_reconfigure_entry()
        assert self._token is not None
        errors: dict[str, str] = {}

        if user_input is not None:
            if not user_input[CONF_ACCOUNT_IDS]:
                errors["base"] = "no_accounts_selected"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        CONF_ACCESS_TOKEN: self._token,
                        CONF_ACCOUNT_IDS: user_input[CONF_ACCOUNT_IDS],
                    },
                )

        if not self._accounts:
            client = YnabClient(async_get_clientsession(self.hass), self._token)
            try:
                self._accounts = await client.get_accounts(entry.data[CONF_BUDGET_ID])
            except YnabError:
                return self.async_abort(reason="cannot_connect")

        known = {a.id for a in self._accounts}
        current = [a for a in entry.data.get(CONF_ACCOUNT_IDS, []) if a in known]
        return self.async_show_form(
            step_id="reconfigure_accounts",
            data_schema=_accounts_schema(self._accounts, current),
            errors=errors,
            description_placeholders={"budget": entry.title},
        )


class YnabPayPalOptionsFlow(OptionsFlow):
    """Tune how transactions are matched and annotated."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            user_input[CONF_LOOKBACK_DAYS] = int(user_input[CONF_LOOKBACK_DAYS])
            user_input[CONF_DATE_TOLERANCE] = int(user_input[CONF_DATE_TOLERANCE])
            return self.async_create_entry(data=user_input)

        opts = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_LOOKBACK_DAYS,
                    default=opts.get(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=1,
                        max=365,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="days",
                    )
                ),
                vol.Required(
                    CONF_DATE_TOLERANCE,
                    default=opts.get(CONF_DATE_TOLERANCE, DEFAULT_DATE_TOLERANCE),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=0,
                        max=14,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="days",
                    )
                ),
                vol.Required(
                    CONF_PAYEE_PATTERN,
                    default=opts.get(CONF_PAYEE_PATTERN, DEFAULT_PAYEE_PATTERN),
                ): TextSelector(),
                vol.Required(
                    CONF_MEMO_MODE,
                    default=opts.get(CONF_MEMO_MODE, DEFAULT_MEMO_MODE),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=MEMO_MODES,
                        translation_key=CONF_MEMO_MODE,
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                vol.Required(
                    CONF_INCLUDE_ACCOUNT_NAME,
                    default=opts.get(
                        CONF_INCLUDE_ACCOUNT_NAME, DEFAULT_INCLUDE_ACCOUNT_NAME
                    ),
                ): BooleanSelector(),
                vol.Required(
                    CONF_INCLUDE_ITEMS,
                    default=opts.get(CONF_INCLUDE_ITEMS, DEFAULT_INCLUDE_ITEMS),
                ): BooleanSelector(),
                vol.Required(
                    CONF_UPDATE_PAYEE,
                    default=opts.get(CONF_UPDATE_PAYEE, DEFAULT_UPDATE_PAYEE),
                ): BooleanSelector(),
                vol.Required(
                    CONF_FLAG_COLOR,
                    default=opts.get(CONF_FLAG_COLOR, DEFAULT_FLAG_COLOR),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=FLAG_COLORS,
                        translation_key=CONF_FLAG_COLOR,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)


class PayPalAccountSubentryFlow(ConfigSubentryFlow):
    """Add or edit a PayPal account."""

    async def _validate(self, user_input: dict[str, Any]) -> str | None:
        client = PayPalClient(
            async_get_clientsession(self.hass),
            user_input[CONF_CLIENT_ID],
            user_input[CONF_CLIENT_SECRET],
            user_input[CONF_ENVIRONMENT],
        )
        try:
            await client.validate()
        except PayPalAuthError:
            return "invalid_auth"
        except PayPalPermissionError:
            return "missing_permission"
        except PayPalConnectionError:
            return "cannot_connect"
        except PayPalError:
            _LOGGER.exception("Unexpected PayPal error")
            return "unknown"
        return None

    def _duplicate(self, client_id: str, ignore: str | None = None) -> bool:
        return any(
            sub.subentry_type == SUBENTRY_TYPE_PAYPAL
            and sub.subentry_id != ignore
            and sub.data.get(CONF_CLIENT_ID) == client_id
            for sub in self._get_entry().subentries.values()
        )

    @staticmethod
    def _schema(defaults: Mapping[str, Any]) -> vol.Schema:
        return vol.Schema(
            {
                vol.Required(
                    CONF_NAME, default=defaults.get(CONF_NAME, vol.UNDEFINED)
                ): TextSelector(),
                vol.Required(
                    CONF_CLIENT_ID, default=defaults.get(CONF_CLIENT_ID, vol.UNDEFINED)
                ): TextSelector(),
                vol.Required(
                    CONF_CLIENT_SECRET,
                    default=defaults.get(CONF_CLIENT_SECRET, vol.UNDEFINED),
                ): PASSWORD,
                vol.Required(
                    CONF_ENVIRONMENT, default=defaults.get(CONF_ENVIRONMENT, ENV_LIVE)
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[ENV_LIVE, ENV_SANDBOX],
                        translation_key=CONF_ENVIRONMENT,
                        mode=SelectSelectorMode.LIST,
                    )
                ),
            }
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add a PayPal account."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_NAME] = user_input[CONF_NAME].strip()
            if self._duplicate(user_input[CONF_CLIENT_ID]):
                return self.async_abort(reason="already_configured")
            if not (error := await self._validate(user_input)):
                return self.async_create_entry(
                    title=user_input[CONF_NAME],
                    data=user_input,
                    unique_id=user_input[CONF_CLIENT_ID],
                )
            errors["base"] = error

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                self._schema({}), user_input or {}
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit an existing PayPal account."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_NAME] = user_input[CONF_NAME].strip()
            if self._duplicate(user_input[CONF_CLIENT_ID], subentry.subentry_id):
                return self.async_abort(reason="already_configured")
            if not (error := await self._validate(user_input)):
                return self.async_update_and_abort(
                    self._get_entry(),
                    subentry,
                    title=user_input[CONF_NAME],
                    data=user_input,
                    unique_id=user_input[CONF_CLIENT_ID],
                )
            errors["base"] = error

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._schema(user_input or subentry.data),
            errors=errors,
            description_placeholders={"name": subentry.title},
        )
