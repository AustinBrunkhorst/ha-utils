"""Sync orchestration: fetch, match and update."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ACCOUNT_IDS,
    CONF_BUDGET_ID,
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
    EVENT_SYNC_COMPLETE,
    FLAG_NONE,
    MEMO_MAX_LENGTH,
    SIGNAL_SYNC_COMPLETE,
    STORAGE_VERSION,
    SUBENTRY_TYPE_PAYPAL,
)
from .matcher import (
    Candidate,
    compose_memo,
    describe,
    is_paypal_transaction,
    match_transactions,
)
from .paypal import (
    PayPalAuthError,
    PayPalClient,
    PayPalError,
    PayPalPermissionError,
    PayPalTransaction,
)
from .ynab import YnabAuthError, YnabClient, YnabError, YnabTransaction

_LOGGER = logging.getLogger(__name__)

# Forget processed transactions after this long to keep storage small.
STORE_RETENTION = timedelta(days=400)


def _units(milliunits: int) -> float:
    return round(milliunits / 1000, 2)


def _ynab_summary(txn: YnabTransaction) -> dict[str, Any]:
    return {
        "ynab_transaction_id": txn.id,
        "date": txn.date.isoformat(),
        "amount": _units(txn.amount),
        "payee": txn.payee_name,
        "memo": txn.memo,
    }


@dataclass
class SyncState:
    """Persisted state for a config entry."""

    processed: dict[str, dict[str, Any]] = field(default_factory=dict)
    last_sync: dict[str, Any] | None = None


class YnabPayPalSyncer:
    """Runs a sync for one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the syncer."""
        self.hass = hass
        self.entry = entry
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._lock = asyncio.Lock()
        self.state = SyncState()

    async def async_load(self) -> None:
        """Load persisted state."""
        if data := await self._store.async_load():
            self.state = SyncState(
                processed=data.get("processed", {}),
                last_sync=data.get("last_sync"),
            )

    async def async_remove(self) -> None:
        """Delete persisted state."""
        await self._store.async_remove()

    async def _async_save(self) -> None:
        cutoff = (dt_util.now() - STORE_RETENTION).date().isoformat()
        self.state.processed = {
            k: v for k, v in self.state.processed.items() if v.get("date", "") >= cutoff
        }
        await self._store.async_save(
            {"processed": self.state.processed, "last_sync": self.state.last_sync}
        )

    @property
    def _ynab(self) -> YnabClient:
        return YnabClient(
            async_get_clientsession(self.hass), self.entry.data["access_token"]
        )

    def _option(self, key: str, default: Any) -> Any:
        return self.entry.options.get(key, default)

    async def async_sync(
        self, *, lookback_days: int | None = None, dry_run: bool = False
    ) -> dict[str, Any]:
        """Run a sync and return a summary."""
        async with self._lock:
            return await self._async_sync(lookback_days, dry_run)

    async def _fetch_ynab(self, since) -> list[YnabTransaction]:
        pattern_text = self._option(CONF_PAYEE_PATTERN, DEFAULT_PAYEE_PATTERN)
        try:
            pattern = re.compile(pattern_text, re.IGNORECASE)
        except re.error as err:
            raise HomeAssistantError(
                f"Invalid payee pattern '{pattern_text}': {err}"
            ) from err

        client = self._ynab
        budget_id = self.entry.data[CONF_BUDGET_ID]
        txns: list[YnabTransaction] = []
        try:
            for account_id in self.entry.data[CONF_ACCOUNT_IDS]:
                txns.extend(
                    await client.get_account_transactions(budget_id, account_id, since)
                )
        except YnabAuthError as err:
            self.entry.async_start_reauth(self.hass)
            raise HomeAssistantError("YNAB access token is no longer valid") from err
        except YnabError as err:
            raise HomeAssistantError(
                f"Failed to fetch YNAB transactions: {err}"
            ) from err

        return [
            t
            for t in txns
            if t.id not in self.state.processed and is_paypal_transaction(t, pattern)
        ]

    async def _fetch_paypal(
        self, start: datetime, end: datetime
    ) -> tuple[list[PayPalTransaction], list[str]]:
        session = async_get_clientsession(self.hass)
        subentries = [
            s
            for s in self.entry.subentries.values()
            if s.subentry_type == SUBENTRY_TYPE_PAYPAL
        ]
        if not subentries:
            raise HomeAssistantError(
                "No PayPal accounts configured. Add one from the integration page."
            )

        async def fetch(sub) -> list[PayPalTransaction]:
            client = PayPalClient(
                session,
                sub.data[CONF_CLIENT_ID],
                sub.data[CONF_CLIENT_SECRET],
                sub.data[CONF_ENVIRONMENT],
            )
            return await client.search_transactions(
                start, end, sub.subentry_id, sub.title
            )

        results = await asyncio.gather(
            *(fetch(s) for s in subentries), return_exceptions=True
        )
        txns: list[PayPalTransaction] = []
        errors: list[str] = []
        for sub, res in zip(subentries, results, strict=True):
            issue_id = f"paypal_auth_{sub.subentry_id}"
            if isinstance(res, (PayPalAuthError, PayPalPermissionError)):
                errors.append(f"{sub.title}: {res}")
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.ERROR,
                    translation_key=(
                        "paypal_permission"
                        if isinstance(res, PayPalPermissionError)
                        else "paypal_auth"
                    ),
                    translation_placeholders={"name": sub.title},
                )
            elif isinstance(res, PayPalError):
                errors.append(f"{sub.title}: {res}")
            elif isinstance(res, BaseException):
                raise res
            else:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
                txns.extend(res)
        for err in errors:
            _LOGGER.warning("PayPal fetch failed for %s", err)
        return txns, errors

    async def _async_sync(
        self, lookback_days: int | None, dry_run: bool
    ) -> dict[str, Any]:
        lookback = lookback_days or int(
            self._option(CONF_LOOKBACK_DAYS, DEFAULT_LOOKBACK_DAYS)
        )
        tolerance = int(self._option(CONF_DATE_TOLERANCE, DEFAULT_DATE_TOLERANCE))
        now = dt_util.now()
        since = (now - timedelta(days=lookback)).date()

        ynab_txns = await self._fetch_ynab(since)
        errors: list[str] = []
        paypal_txns: list[PayPalTransaction] = []
        if ynab_txns:
            earliest = min(t.date for t in ynab_txns)
            start = dt_util.start_of_local_day(earliest) - timedelta(days=tolerance + 1)
            paypal_txns, errors = await self._fetch_paypal(start, now)

        used_ids = {
            pid
            for v in self.state.processed.values()
            for pid in v.get("paypal_ids", [])
        }
        result = match_transactions(
            ynab_txns,
            paypal_txns,
            currency=self.entry.data[CONF_CURRENCY],
            tolerance_days=tolerance,
            used_paypal_ids=used_ids,
            tz=dt_util.get_default_time_zone(),
        )

        include_account = self._option(
            CONF_INCLUDE_ACCOUNT_NAME, DEFAULT_INCLUDE_ACCOUNT_NAME
        )
        include_items = self._option(CONF_INCLUDE_ITEMS, DEFAULT_INCLUDE_ITEMS)
        memo_mode = self._option(CONF_MEMO_MODE, DEFAULT_MEMO_MODE)
        update_payee = self._option(CONF_UPDATE_PAYEE, DEFAULT_UPDATE_PAYEE)
        flag_color = self._option(CONF_FLAG_COLOR, DEFAULT_FLAG_COLOR)

        updates: list[dict[str, Any]] = []
        matched: list[dict[str, Any]] = []
        for match in result.matches:
            description = describe(
                match, include_account=include_account, include_items=include_items
            )
            memo = compose_memo(
                match.ynab.memo, description, memo_mode, MEMO_MAX_LENGTH
            )
            update: dict[str, Any] = {"id": match.ynab.id}
            if memo is not None:
                update["memo"] = memo
            details = match.details
            if update_payee and match.candidate.payment and details.counterparty:
                update["payee_name"] = details.counterparty[:50]
            if flag_color != FLAG_NONE:
                update["flag_color"] = flag_color
            if len(update) > 1:
                updates.append(update)
            matched.append(
                {
                    **_ynab_summary(match.ynab),
                    "paypal_account": details.account_name,
                    "paypal_transaction_id": details.id,
                    "paypal_counterparty": details.counterparty,
                    "paypal_items": details.items,
                    "description": description,
                    "new_memo": memo if memo is not None else match.ynab.memo,
                }
            )

        if not dry_run:
            if updates:
                try:
                    await self._ynab.update_transactions(
                        self.entry.data[CONF_BUDGET_ID], updates
                    )
                except YnabAuthError as err:
                    self.entry.async_start_reauth(self.hass)
                    raise HomeAssistantError(
                        "YNAB access token is no longer valid"
                    ) from err
                except YnabError as err:
                    raise HomeAssistantError(
                        f"Failed to update YNAB transactions: {err}"
                    ) from err
            for match in result.matches:
                self.state.processed[match.ynab.id] = {
                    "date": match.ynab.date.isoformat(),
                    "paypal_ids": sorted(match.candidate.ids),
                }

        summary: dict[str, Any] = {
            "budget": self.entry.title,
            "dry_run": dry_run,
            "synced_at": now.isoformat(),
            "checked": len(ynab_txns),
            "paypal_transactions_fetched": len(paypal_txns),
            "matched": matched,
            "unmatched": [_ynab_summary(t) for t in result.unmatched],
            "ambiguous": [
                {
                    **_ynab_summary(t),
                    "candidates": [_candidate_summary(c) for c in cands],
                }
                for t, cands in result.ambiguous
            ],
            "errors": errors,
        }

        if not dry_run:
            self.state.last_sync = {
                "synced_at": summary["synced_at"],
                "checked": summary["checked"],
                "matched": len(matched),
                "unmatched": summary["unmatched"] + summary["ambiguous"],
                "errors": errors,
            }
            await self._async_save()
            async_dispatcher_send(
                self.hass, SIGNAL_SYNC_COMPLETE.format(entry_id=self.entry.entry_id)
            )

        self.hass.bus.async_fire(
            EVENT_SYNC_COMPLETE,
            {
                "config_entry_id": self.entry.entry_id,
                "dry_run": dry_run,
                "checked": summary["checked"],
                "matched": len(matched),
                "unmatched": len(result.unmatched),
                "ambiguous": len(result.ambiguous),
                "errors": errors,
            },
        )
        _LOGGER.info(
            "YNAB PayPal sync for %s: %d checked, %d matched, %d unmatched, %d ambiguous",
            self.entry.title,
            len(ynab_txns),
            len(matched),
            len(result.unmatched),
            len(result.ambiguous),
        )
        return summary


def _candidate_summary(cand: Candidate) -> dict[str, Any]:
    details = cand.payment or cand.anchor
    return {
        "paypal_account": details.account_name,
        "paypal_transaction_id": details.id,
        "paypal_counterparty": details.counterparty,
        "paypal_items": details.items,
        "initiated": details.initiated.isoformat(),
    }
