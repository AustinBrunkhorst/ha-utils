# YNAB PayPal Matcher (Home Assistant)

A Home Assistant custom integration that fills in the details of PayPal
transactions in [YNAB](https://www.ynab.com).

When PayPal pulls money from your checking account, the bank (and therefore YNAB)
only shows something like `PAYPAL INST XFER` or "PayPal external withdrawal". This
integration looks up the matching transaction in PayPal and writes what it was
into the YNAB memo, including **whose PayPal account** it came from:

```
PayPal (Alex): Acme Store – 2x Widget, Gadget
PayPal (Sam): Netflix · Subscription payment
PayPal (Sam): Bank transfer
```

## Installation

**HACS:** add this repository as a custom repository (type *Integration*), install
**YNAB PayPal Matcher**, and restart Home Assistant.

**Manual:** copy `custom_components/ynab_paypal` into your Home Assistant
`config/custom_components/` directory and restart.

Requires Home Assistant 2025.8 or newer.

## Setup

### 1. Connect YNAB

*Settings → Devices & services → Add integration → YNAB PayPal Matcher*

1. Paste a YNAB personal access token (YNAB → *Account Settings → Developer
   Settings → New Token*).
2. Pick the budget (skipped if you only have one).
3. Pick the bank accounts PayPal withdraws from, e.g. your checking account.

Change the token or accounts later with **Reconfigure** on the integration
entry. If the token is revoked, Home Assistant prompts you to re-authenticate.

### 2. Add your PayPal accounts

On the integration entry, click **Add PayPal account**. Add one for each
person (yours, your partner's, …). Each account needs a PayPal REST app:

1. Log in at <https://developer.paypal.com> with that PayPal account.
2. *Apps & Credentials* → switch to **Live** → *Create App*.
3. In the app's settings, under **Features**, enable **Transaction Search**.
   It can take a few hours before the permission takes effect.
4. Copy the **Client ID** and **Secret** into Home Assistant, and give the
   account a name. The name appears in memos.

PayPal may require the account to be a (free) Business account before it
allows Live REST credentials. Each account appears as its own entry under the
integration, so you can edit (pencil icon) or delete it on its own.

### 3. Options (optional)

**Configure** on the integration entry:

| Option | Default | Description |
| --- | --- | --- |
| Days to look back | 14 | How many days of YNAB transactions each sync checks. Unmatched ones are retried on later syncs. |
| Date tolerance | 4 | Maximum number of days between the PayPal transaction and the bank posting date. |
| Payee pattern | `paypal` | Case-insensitive regex. It is checked against the payee, imported payee and memo to find PayPal transactions. |
| Memo handling | Add before existing memo | Prepend, append or replace the existing memo. |
| Include PayPal account name | on | Writes `PayPal (Alex): …` instead of `PayPal: …`. |
| Include purchased items | on | Adds the item names from PayPal's cart details. |
| Replace payee with merchant | off | Sets the YNAB payee to the PayPal merchant or recipient. |
| Flag matched transactions | Don't flag | Sets a YNAB flag color on each matched transaction. |

## Usage

Call the `ynab_paypal.sync` action. A daily automation:

```yaml
automation:
  - alias: Sync PayPal details into YNAB
    triggers:
      - trigger: time
        at: "06:00:00"
    actions:
      - action: ynab_paypal.sync
        response_variable: result
      - if: "{{ result.unmatched | count > 0 or result.ambiguous | count > 0 }}"
        then:
          - action: notify.notify
            data:
              title: PayPal transactions need attention
              message: >
                {{ result.unmatched | count }} unmatched,
                {{ result.ambiguous | count }} ambiguous PayPal transactions in YNAB.
```

Action fields (all optional):

| Field | Description |
| --- | --- |
| `config_entry_id` | Sync only this budget. By default, all configured budgets are synced. |
| `lookback_days` | Override the configured look-back for this run, e.g. `90` for a one-off backfill. |
| `dry_run` | Return what would change without writing to YNAB. |

The response lists the `matched`, `unmatched` and `ambiguous` transactions, plus
any per-account `errors`. A `ynab_paypal_sync_complete` event is also fired.

### Sensors

Each budget creates a device with three sensors: *Last sync*, *Matched
transactions* and *Unmatched transactions*. The *Unmatched transactions*
sensor lists the transactions in its attributes.

If a PayPal account's credentials stop working, or it lacks the Transaction
Search permission, a repair issue appears under *Settings → Repairs*.

## How matching works

When a PayPal purchase is paid from a bank account, PayPal records two
transactions: the payment (e.g. `-25.00` to Acme Store) and a bank funding
transaction (`+25.00` from the bank). For each PayPal-looking YNAB transaction,
the integration searches all configured PayPal accounts for transactions within
the date tolerance:

1. A **bank funding** transaction for the same amount is linked to the payment
   it funded. This is the strongest match, because it shows the money came from
   the bank. It also works when the purchase was in a foreign currency; the
   original amount is added to the memo.
2. A **payment or refund** for the same amount in the budget's currency.
3. A **bank transfer** (top-up or withdrawal) with no linked payment. The memo
   then reads `PayPal (Name): Bank transfer`, which still tells you whose
   account it was.

The closest date wins, and each PayPal transaction is used only once. If two
candidates are equally good, for example two identical charges on the same day
from different accounts, the transaction is reported as **ambiguous** and left
unchanged.

Each matched transaction is remembered, so later syncs skip it. The memo is
also only changed if it doesn't already contain the description, so re-running
a sync is safe. PayPal's Transaction Search data can lag by up to about three
hours, so schedule the daily sync for early morning.

## Development

```bash
python -m venv venv && . venv/bin/activate
pip install -r requirements_test.txt ruff
pytest
ruff check . && ruff format --check .
```
