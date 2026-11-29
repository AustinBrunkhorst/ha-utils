"""Minimal async client for the YNAB API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import logging
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

YNAB_API_URL = "https://api.ynab.com/v1"
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class YnabError(Exception):
    """Generic YNAB API error."""


class YnabAuthError(YnabError):
    """Invalid or revoked YNAB access token."""


class YnabConnectionError(YnabError):
    """YNAB could not be reached."""


@dataclass(slots=True, frozen=True)
class YnabBudget:
    """A YNAB budget (plan)."""

    id: str
    name: str
    currency: str


@dataclass(slots=True, frozen=True)
class YnabAccount:
    """A YNAB account."""

    id: str
    name: str
    type: str
    on_budget: bool
    closed: bool


@dataclass(slots=True)
class YnabTransaction:
    """The subset of a YNAB transaction this integration needs."""

    id: str
    date: date
    amount: int  # milliunits, negative = outflow
    account_id: str
    payee_name: str | None
    import_payee_name: str | None
    import_payee_name_original: str | None
    memo: str | None
    transfer_account_id: str | None
    deleted: bool

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> YnabTransaction:
        """Build from an API response object."""
        return cls(
            id=data["id"],
            date=date.fromisoformat(data["date"]),
            amount=int(data["amount"]),
            account_id=data["account_id"],
            payee_name=data.get("payee_name"),
            import_payee_name=data.get("import_payee_name"),
            import_payee_name_original=data.get("import_payee_name_original"),
            memo=data.get("memo"),
            transfer_account_id=data.get("transfer_account_id"),
            deleted=bool(data.get("deleted", False)),
        )

    @property
    def searchable_text(self) -> str:
        """All descriptive text that may identify this as a PayPal transaction."""
        return " ".join(
            part
            for part in (
                self.payee_name,
                self.import_payee_name,
                self.import_payee_name_original,
                self.memo,
            )
            if part
        )


class YnabClient:
    """Async YNAB API client."""

    def __init__(self, session: aiohttp.ClientSession, access_token: str) -> None:
        """Initialize the client."""
        self._session = session
        self._token = access_token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            async with self._session.request(
                method,
                f"{YNAB_API_URL}{path}",
                headers={"Authorization": f"Bearer {self._token}"},
                params=params,
                json=json,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                if resp.status == 401:
                    raise YnabAuthError("YNAB rejected the access token")
                body = await resp.json(content_type=None)
                if resp.status >= 400:
                    detail = (body or {}).get("error", {}).get("detail", resp.reason)
                    raise YnabError(f"YNAB API error {resp.status}: {detail}")
                return body["data"]
        except (aiohttp.ClientError, TimeoutError) as err:
            raise YnabConnectionError(f"Error communicating with YNAB: {err}") from err

    async def get_budgets(self) -> list[YnabBudget]:
        """Return all budgets for the user."""
        data = await self._request("GET", "/budgets")
        return [
            YnabBudget(
                id=b["id"],
                name=b["name"],
                currency=(b.get("currency_format") or {}).get("iso_code", "USD"),
            )
            for b in data["budgets"]
        ]

    async def get_accounts(self, budget_id: str) -> list[YnabAccount]:
        """Return the accounts of a budget."""
        data = await self._request("GET", f"/budgets/{budget_id}/accounts")
        return [
            YnabAccount(
                id=a["id"],
                name=a["name"],
                type=a.get("type", ""),
                on_budget=bool(a.get("on_budget", True)),
                closed=bool(a.get("closed", False)),
            )
            for a in data["accounts"]
            if not a.get("deleted")
        ]

    async def get_account_transactions(
        self, budget_id: str, account_id: str, since: date
    ) -> list[YnabTransaction]:
        """Return the transactions of an account since the given date."""
        data = await self._request(
            "GET",
            f"/budgets/{budget_id}/accounts/{account_id}/transactions",
            params={"since_date": since.isoformat()},
        )
        return [YnabTransaction.from_api(t) for t in data["transactions"]]

    async def update_transactions(
        self, budget_id: str, updates: list[dict[str, Any]]
    ) -> None:
        """Bulk-update transactions. Each update must contain an ``id``."""
        if not updates:
            return
        await self._request(
            "PATCH",
            f"/budgets/{budget_id}/transactions",
            json={"transactions": updates},
        )
