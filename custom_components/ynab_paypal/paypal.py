"""Minimal async client for the PayPal Transaction Search API."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
import logging
import time
from typing import Any

import aiohttp

from .const import ENV_SANDBOX

_LOGGER = logging.getLogger(__name__)

API_URLS = {
    "live": "https://api-m.paypal.com",
    ENV_SANDBOX: "https://api-m.sandbox.paypal.com",
}
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=60)
# The Transaction Search API accepts at most 31 days per request.
MAX_RANGE = timedelta(days=31)
PAGE_SIZE = 500


class PayPalError(Exception):
    """Generic PayPal API error."""


class PayPalAuthError(PayPalError):
    """Invalid client credentials."""


class PayPalPermissionError(PayPalError):
    """The REST app is missing the Transaction Search permission."""


class PayPalConnectionError(PayPalError):
    """PayPal could not be reached."""


def _to_milliunits(value: str | None) -> int | None:
    """Convert a PayPal decimal string to YNAB milliunits."""
    if value is None:
        return None
    try:
        return int((Decimal(value) * 1000).to_integral_value())
    except (InvalidOperation, ValueError):
        return None


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    # PayPal returns e.g. 2024-05-01T17:23:11+0000
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@dataclass(slots=True)
class PayPalTransaction:
    """The subset of a PayPal transaction this integration needs."""

    id: str
    account: str  # subentry id of the PayPal account it belongs to
    account_name: str
    event_code: str
    initiated: datetime
    amount: int  # milliunits, negative = money leaving the PayPal account
    currency: str
    status: str
    reference_id: str | None = None
    counterparty: str | None = None
    counterparty_email: str | None = None
    items: list[str] = field(default_factory=list)
    subject: str | None = None
    note: str | None = None
    invoice_id: str | None = None

    @classmethod
    def from_api(
        cls, data: dict[str, Any], account: str, account_name: str
    ) -> PayPalTransaction | None:
        """Build from a Transaction Search ``transaction_details`` item."""
        info = data.get("transaction_info") or {}
        initiated = _parse_dt(info.get("transaction_initiation_date"))
        amount_info = info.get("transaction_amount") or {}
        amount = _to_milliunits(amount_info.get("value"))
        if not info.get("transaction_id") or initiated is None or amount is None:
            return None

        payer = data.get("payer_info") or {}
        payer_name = payer.get("payer_name") or {}
        counterparty = payer_name.get("alternate_full_name") or " ".join(
            p for p in (payer_name.get("given_name"), payer_name.get("surname")) if p
        )
        if not counterparty:
            counterparty = (data.get("shipping_info") or {}).get("name")

        items: list[str] = []
        for item in (data.get("cart_info") or {}).get("item_details") or []:
            name = (item.get("item_name") or item.get("item_description") or "").strip()
            if not name:
                continue
            qty = item.get("item_quantity")
            try:
                if qty and Decimal(qty) > 1:
                    name = f"{Decimal(qty).normalize()}x {name}"
            except InvalidOperation:
                pass
            items.append(name)

        return cls(
            id=info["transaction_id"],
            account=account,
            account_name=account_name,
            event_code=info.get("transaction_event_code") or "",
            initiated=initiated,
            amount=amount,
            currency=amount_info.get("currency_code") or "",
            status=info.get("transaction_status") or "",
            reference_id=info.get("paypal_reference_id"),
            counterparty=counterparty or None,
            counterparty_email=payer.get("email_address"),
            items=items,
            subject=info.get("transaction_subject"),
            note=info.get("transaction_note"),
            invoice_id=info.get("invoice_id"),
        )


class PayPalClient:
    """Async PayPal REST client using client-credentials auth."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        client_id: str,
        client_secret: str,
        environment: str = "live",
    ) -> None:
        """Initialize the client."""
        self._session = session
        self._client_id = client_id
        self._client_secret = client_secret
        self._base = API_URLS.get(environment, API_URLS["live"])
        self._token: str | None = None
        self._token_expires = 0.0

    async def _get_token(self) -> str:
        if self._token and time.monotonic() < self._token_expires:
            return self._token
        try:
            async with self._session.post(
                f"{self._base}/v1/oauth2/token",
                auth=aiohttp.BasicAuth(self._client_id, self._client_secret),
                data={"grant_type": "client_credentials"},
                headers={"Accept": "application/json"},
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                if resp.status in (400, 401):
                    raise PayPalAuthError("PayPal rejected the client credentials")
                if resp.status >= 400:
                    raise PayPalError(f"PayPal token request failed: {resp.status}")
                body = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PayPalConnectionError(
                f"Error communicating with PayPal: {err}"
            ) from err
        self._token = body["access_token"]
        self._token_expires = time.monotonic() + int(body.get("expires_in", 300)) - 60
        return self._token

    async def _search_page(
        self, start: datetime, end: datetime, page: int
    ) -> dict[str, Any]:
        token = await self._get_token()
        params = {
            "start_date": start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "end_date": end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "fields": "transaction_info,payer_info,shipping_info,cart_info",
            "page_size": str(PAGE_SIZE),
            "page": str(page),
        }
        try:
            async with self._session.get(
                f"{self._base}/v1/reporting/transactions",
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                body = await resp.json(content_type=None)
                if resp.status == 401:
                    self._token = None
                    raise PayPalAuthError("PayPal rejected the access token")
                if resp.status == 403:
                    raise PayPalPermissionError(
                        "The PayPal app is not permitted to use Transaction Search"
                    )
                if resp.status >= 400:
                    message = (body or {}).get("message") or resp.reason
                    raise PayPalError(f"PayPal API error {resp.status}: {message}")
                return body or {}
        except (aiohttp.ClientError, TimeoutError) as err:
            raise PayPalConnectionError(
                f"Error communicating with PayPal: {err}"
            ) from err

    async def validate(self) -> None:
        """Check credentials and the Transaction Search permission."""
        end = datetime.now(UTC)
        await self._search_page(end - timedelta(days=1), end, 1)

    async def search_transactions(
        self, start: datetime, end: datetime, account: str, account_name: str
    ) -> list[PayPalTransaction]:
        """Return all transactions between start and end."""
        results: list[PayPalTransaction] = []
        window_start = start
        while window_start < end:
            window_end = min(window_start + MAX_RANGE, end)
            page = 1
            while True:
                body = await self._search_page(window_start, window_end, page)
                for raw in body.get("transaction_details") or []:
                    txn = PayPalTransaction.from_api(raw, account, account_name)
                    if txn is not None:
                        results.append(txn)
                total_pages = int(body.get("total_pages") or 1)
                if page >= total_pages:
                    break
                page += 1
            window_start = window_end
        _LOGGER.debug(
            "Fetched %d PayPal transactions for %s", len(results), account_name
        )
        return results
