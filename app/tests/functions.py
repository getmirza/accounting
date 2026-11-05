"""functions module."""

import logging
from decimal import Decimal

import httpx

from apps.hold.schemas import WalletHoldSchema
from apps.wallet.schemas import WalletDetailSchema

CURRENCY = "USD"


def get_wallet(
    authenticated_client_sync: httpx.Client, wallet_id: str
) -> WalletDetailSchema:
    """Get wallet details by ID."""
    response = authenticated_client_sync.get(f"/wallets/{wallet_id}")
    response.raise_for_status()
    resp_json: dict = response.json()
    return WalletDetailSchema(**resp_json)


async def aget_wallet(
    authenticated_client: httpx.AsyncClient, wallet_id: str
) -> WalletDetailSchema:
    """Get wallet details by ID."""
    response = await authenticated_client.get(f"/wallets/{wallet_id}")
    response.raise_for_status()
    resp_json: dict = response.json()
    return WalletDetailSchema(**resp_json)


def hold_url(wallet_id: str) -> str:
    """Get the URL for wallet holds endpoint."""
    return f"/wallets/{wallet_id}/holds"


def deposit_wallet(
    authenticated_client_sync: httpx.Client,
    wallet_id: str,
    amount: Decimal = Decimal("1000"),
    withdraw: bool = False,
    currency: str = CURRENCY,
) -> None:
    """Deposit or withdraw funds from a wallet."""

    response = authenticated_client_sync.post(
        f"/wallets/{wallet_id}/{'withdraw' if withdraw else 'deposit'}",
        json={"amount": str(amount), "currency": currency},
    )
    logging.info("%s", response.json())
    response.raise_for_status()


async def adeposit_wallet(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
    amount: Decimal = Decimal("1000"),
    withdraw: bool = False,
    currency: str = CURRENCY,
) -> None:
    """Deposit or withdraw funds from a wallet."""

    response = await authenticated_client.post(
        f"/wallets/{wallet_id}/{'withdraw' if withdraw else 'deposit'}",
        json={"amount": str(amount), "currency": currency},
    )
    logging.info("%s", response.json())
    response.raise_for_status()


def hold_in_wallet(
    authenticated_client_sync: httpx.Client,
    wallet_id: str,
    amount: Decimal,
    *,
    raise_for_status: bool = True,
) -> WalletHoldSchema | None:
    """Create a hold on a wallet."""
    response = authenticated_client_sync.post(
        hold_url(wallet_id),
        json={
            "currency": CURRENCY,
            "amount": str(amount),
            "expires_at": None,
            "status": "active",
        },
    )
    resp_json: dict = response.json()
    logging.info("%s", resp_json)
    if raise_for_status:
        response.raise_for_status()
        return WalletHoldSchema(**resp_json)


async def ahold_in_wallet(
    authenticated_client: httpx.AsyncClient,
    wallet_id: str,
    amount: Decimal,
    *,
    raise_for_status: bool = True,
) -> WalletHoldSchema | None:
    """Create a hold on a wallet."""
    response = await authenticated_client.post(
        hold_url(wallet_id),
        json={
            "currency": CURRENCY,
            "amount": str(amount),
            "expires_at": None,
            "status": "active",
        },
    )
    resp_json: dict = response.json()
    logging.info("%s", resp_json)
    if raise_for_status:
        response.raise_for_status()
        return WalletHoldSchema(**resp_json)


def release_wallet_holds(
    authenticated_client_sync: httpx.Client, wallet_id: str
) -> None:
    """Release all holds on a wallet."""
    response = authenticated_client_sync.get(hold_url(wallet_id))
    resp_json: dict = response.json()
    for hold in resp_json["items"]:
        response = authenticated_client_sync.patch(
            f"{hold_url(wallet_id)}/{hold['uid']}", json={"status": "released"}
        )
        response.raise_for_status()


async def arelease_wallet_holds(
    authenticated_client: httpx.AsyncClient, wallet_id: str
) -> None:
    """Release all holds on a wallet."""
    response = await authenticated_client.get(hold_url(wallet_id))
    resp_json: dict = response.json()
    for hold in resp_json["items"]:
        response = await authenticated_client.patch(
            f"{hold_url(wallet_id)}/{hold['uid']}", json={"status": "released"}
        )
        response.raise_for_status()


def empty_delete_wallet(
    authenticated_client_sync: httpx.Client, wallet_id: str
) -> None:
    """Delete a wallet after emptying its balance and releasing holds."""
    wallet = get_wallet(authenticated_client_sync, wallet_id)
    balance = "\n".join([
        f"{currency}:{balance.available}+{balance.held}"
        for currency, balance in wallet.balance.items()
    ])
    logging.info("Balance %s", balance)
    for currency, balance in wallet.balance.items():
        if balance.held > 0:
            logging.info("Releasing holds for %s %s", currency, balance.held)
            release_wallet_holds(authenticated_client_sync, wallet_id)
        if balance.total == 0:
            continue  # nothing to move back; zero transfers are rejected
        deposit_wallet(
            authenticated_client_sync,
            wallet_id,
            amount=balance.total,
            withdraw=True,
        )
    resp = authenticated_client_sync.delete(f"/wallets/{wallet_id}")
    logging.info("%s", resp.json())
    if resp.status_code != 200:
        wallet = get_wallet(authenticated_client_sync, wallet_id)
        balance = "\n".join([
            f"{currency}:{balance.available}+{balance.held}"
            for currency, balance in wallet.balance.items()
        ])
        logging.info("Balance Error %s", balance)
    assert resp.status_code == 200


async def aempty_delete_wallet(
    authenticated_client: httpx.AsyncClient, wallet_id: str
) -> None:
    """Delete a wallet after emptying its balance and releasing holds."""
    wallet: WalletDetailSchema = await aget_wallet(authenticated_client, wallet_id)
    balance = "\n".join([
        f"{currency}:{balance.available}+{balance.held}"
        for currency, balance in wallet.balance.items()
    ])
    logging.info("Balance %s", balance)
    for currency, balance in wallet.balance.items():
        if balance.held > 0:
            logging.info("Releasing holds for %s %s", currency, balance.held)
            await arelease_wallet_holds(authenticated_client, wallet_id)
        if balance.total == 0:
            continue  # nothing to move back; zero transfers are rejected
        await adeposit_wallet(
            authenticated_client,
            wallet_id,
            amount=balance.total,
            withdraw=True,
        )
    resp = await authenticated_client.delete(f"/wallets/{wallet_id}")
    logging.info("%s", resp.json())
    if resp.status_code != 200:
        wallet = await aget_wallet(authenticated_client, wallet_id)
        balance = "\n".join([
            f"{currency}:{balance.available}+{balance.held}"
            for currency, balance in wallet.balance.items()
        ])
        logging.info("Balance Error %s", balance)
    assert resp.status_code == 200
