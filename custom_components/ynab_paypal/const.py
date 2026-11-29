"""Constants for the YNAB PayPal Matcher integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "ynab_paypal"

# Config entry data (YNAB connection)
CONF_ACCESS_TOKEN: Final = "access_token"
CONF_BUDGET_ID: Final = "budget_id"
CONF_BUDGET_NAME: Final = "budget_name"
CONF_CURRENCY: Final = "currency"
CONF_ACCOUNT_IDS: Final = "account_ids"

# Subentry data (PayPal account)
SUBENTRY_TYPE_PAYPAL: Final = "paypal_account"
CONF_NAME: Final = "name"
CONF_CLIENT_ID: Final = "client_id"
CONF_CLIENT_SECRET: Final = "client_secret"
CONF_ENVIRONMENT: Final = "environment"
ENV_LIVE: Final = "live"
ENV_SANDBOX: Final = "sandbox"

# Options
CONF_LOOKBACK_DAYS: Final = "lookback_days"
CONF_DATE_TOLERANCE: Final = "date_tolerance_days"
CONF_PAYEE_PATTERN: Final = "payee_pattern"
CONF_MEMO_MODE: Final = "memo_mode"
CONF_INCLUDE_ACCOUNT_NAME: Final = "include_account_name"
CONF_INCLUDE_ITEMS: Final = "include_items"
CONF_UPDATE_PAYEE: Final = "update_payee"
CONF_FLAG_COLOR: Final = "flag_color"

MEMO_MODE_PREPEND: Final = "prepend"
MEMO_MODE_APPEND: Final = "append"
MEMO_MODE_REPLACE: Final = "replace"
MEMO_MODES: Final = [MEMO_MODE_PREPEND, MEMO_MODE_APPEND, MEMO_MODE_REPLACE]

FLAG_NONE: Final = "none"
FLAG_COLORS: Final = [FLAG_NONE, "red", "orange", "yellow", "green", "blue", "purple"]

DEFAULT_LOOKBACK_DAYS: Final = 14
DEFAULT_DATE_TOLERANCE: Final = 4
DEFAULT_PAYEE_PATTERN: Final = "paypal"
DEFAULT_MEMO_MODE: Final = MEMO_MODE_PREPEND
DEFAULT_INCLUDE_ACCOUNT_NAME: Final = True
DEFAULT_INCLUDE_ITEMS: Final = True
DEFAULT_UPDATE_PAYEE: Final = False
DEFAULT_FLAG_COLOR: Final = FLAG_NONE

# YNAB memo limit (the API rejects longer memos).
MEMO_MAX_LENGTH: Final = 200

# Services
SERVICE_SYNC: Final = "sync"
ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_LOOKBACK_DAYS: Final = "lookback_days"
ATTR_DRY_RUN: Final = "dry_run"

EVENT_SYNC_COMPLETE: Final = f"{DOMAIN}_sync_complete"
SIGNAL_SYNC_COMPLETE: Final = f"{DOMAIN}_sync_complete_{{entry_id}}"

STORAGE_VERSION: Final = 1
