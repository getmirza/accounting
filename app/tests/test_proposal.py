"""test_proposal module."""

import logging
from collections.abc import AsyncGenerator
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio

from apps.hold.models import WalletHold
from apps.hold.schemas import HoldStatus
from apps.wallet.models import Wallet
from core.exceptions import WalletNotFoundError

from . import functions

CURRENCY = functions.CURRENCY


@pytest_asyncio.fixture(autouse=True, scope="module")
async def create_wallets(
    authenticated_client: httpx.AsyncClient,
) -> AsyncGenerator[tuple[str, str]]:
    """Create test wallets for proposal tests."""
    resp1 = await authenticated_client.post("/wallets", json={"workspace_id": "1"})
    resp2 = await authenticated_client.post("/wallets", json={"workspace_id": "2"})
    j1: dict = resp1.json()
    j2: dict = resp2.json()
    yield j1["uid"], j2["uid"]

    w1 = await Wallet.find_one({"uid": j1["uid"]})
    if w1 is not None:
        w1.is_deleted = True
        await w1.save()
    else:
        logging.warning("Wallet with uid %s not found for deletion cleanup.", j1["uid"])

    w2 = await Wallet.find_one({"uid": j2["uid"]})
    if w2 is not None:
        w2.is_deleted = True
        await w2.save()
    else:
        logging.warning("Wallet with uid %s not found for deletion cleanup.", j2["uid"])


@pytest_asyncio.fixture()
def wallet_id_src(create_wallets: tuple[str, str]) -> str:
    """Test fixture."""
    return create_wallets[0]


@pytest_asyncio.fixture()
def wallet_id_dst(create_wallets: tuple[str, str]) -> str:
    """Test fixture."""
    return create_wallets[1]


async def hold_in_wallet(wallet_id: str, amount: Decimal) -> WalletHold:
    """Test fixture."""
    wallet = await Wallet.find_one({"uid": wallet_id})
    if wallet is None:
        raise WalletNotFoundError(wallet_id)

    return await WalletHold(
        workspace_id=wallet.workspace_id,
        tenant_id=wallet.tenant_id,
        wallet_id=wallet_id,
        currency=CURRENCY,
        amount=amount,
        expires_at=None,
        status=HoldStatus.ACTIVE,
    ).save()


@pytest_asyncio.fixture()
async def proposal_id(authenticated_client: httpx.AsyncClient) -> str:
    """Test fixture."""
    """Test fixture."""
    response = await authenticated_client.get("/proposals")
    return response.json()["items"][0]["uid"]


@pytest.mark.asyncio
async def test_proposal_list(authenticated_client: httpx.AsyncClient) -> None:
    """Test function."""

    response = await authenticated_client.get("/proposals")
    resp_json: dict = response.json()
    assert response.status_code == 200
    assert "items" in resp_json


@pytest.mark.asyncio
async def test_proposal_create_failed_insufficient_balance(
    authenticated_client: httpx.AsyncClient,
    wallet_id_src: str,
    wallet_id_dst: str,
) -> None:
    """Test function."""
    """Test function."""
    response = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "100",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": wallet_id_dst, "amount": "-100"},
                {"wallet_id": wallet_id_src, "amount": "100"},
            ],
            "note": "test",
        },
    )
    resp_json: dict = response.json()
    assert response.status_code == 201
    assert resp_json.get("status") == "error"

    wallet_src = await Wallet.find_one({"uid": wallet_id_src})
    wallet_dst = await Wallet.find_one({"uid": wallet_id_dst})
    assert wallet_src is not None
    assert wallet_dst is not None
    assert (await wallet_src.get_balance(CURRENCY)).get(CURRENCY) == Decimal("0")
    assert (await wallet_dst.get_balance(CURRENCY)).get(CURRENCY) == Decimal("0")


@pytest.mark.asyncio
async def test_proposal_create_success(
    authenticated_client: httpx.AsyncClient,
    wallet_id_src: str,
    wallet_id_dst: str,
) -> None:
    """Test function."""
    """Test function."""
    await functions.adeposit_wallet(authenticated_client, wallet_id_src)
    response = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "200",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": wallet_id_src, "amount": "-200"},
                {"wallet_id": wallet_id_dst, "amount": "200"},
            ],
            "note": "test",
        },
    )
    resp_json: dict = response.json()
    assert response.status_code == 201
    assert resp_json.get("status") == "completed"

    wallet_src = await Wallet.find_one({"uid": wallet_id_src})
    wallet_dst = await Wallet.find_one({"uid": wallet_id_dst})
    assert wallet_src is not None
    assert wallet_dst is not None
    assert (await wallet_src.get_balance(CURRENCY)).get(CURRENCY) == Decimal("800")
    assert (await wallet_dst.get_balance(CURRENCY)).get(CURRENCY) == Decimal("200")


@pytest.mark.asyncio
async def test_proposal_hold(
    authenticated_client: httpx.AsyncClient,
    wallet_id_src: str,
    wallet_id_dst: str,
) -> None:
    """Test function."""

    hold = await functions.ahold_in_wallet(
        authenticated_client, wallet_id_dst, Decimal("100")
    )
    response = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "150",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": wallet_id_dst, "amount": "-150"},
                {"wallet_id": wallet_id_src, "amount": "150"},
            ],
            "note": "test hold failed",
            "status": "draft",
        },
    )
    resp_json: dict = response.json()
    assert response.status_code == 201
    response = await authenticated_client.patch(
        f"/proposals/{resp_json.get('uid')}",
        json={"status": "init"},
    )
    response = await authenticated_client.post(
        f"/proposals/{resp_json.get('uid')}/start"
    )
    assert response.json().get("status") == "error"

    wallet_src = await Wallet.find_one({"uid": wallet_id_src})
    wallet_dst = await Wallet.find_one({"uid": wallet_id_dst})
    assert wallet_src is not None
    assert wallet_dst is not None
    balance_src = await wallet_src.get_balance(CURRENCY)
    balance_dst = await wallet_dst.get_balance(CURRENCY)
    assert balance_src.get(CURRENCY) == Decimal("800")
    assert balance_dst.get(CURRENCY) == Decimal("200")

    response2 = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "100",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": wallet_id_dst, "amount": "-100"},
                {"wallet_id": wallet_id_src, "amount": "100"},
            ],
            "note": "test hold success",
        },
    )
    resp_json2: dict = response2.json()
    logging.info("%s", resp_json2)
    assert response2.status_code == 201
    assert resp_json2.get("status") == "completed"

    wallet_src = await Wallet.find_one({"uid": wallet_id_src})
    wallet_dst = await Wallet.find_one({"uid": wallet_id_dst})
    assert wallet_src is not None
    assert wallet_dst is not None
    balance_src = await wallet_src.get_balance(CURRENCY)
    balance_dst = await wallet_dst.get_balance(CURRENCY)
    assert balance_src.get(CURRENCY) == Decimal("900")
    assert balance_dst.get(CURRENCY) == Decimal("100")
    wallet_dst = await functions.aget_wallet(authenticated_client, wallet_id_dst)
    assert list(wallet_dst.balance.keys()) == [CURRENCY]
    assert wallet_dst.balance.get(CURRENCY).total == Decimal("100")
    assert wallet_dst.balance.get(CURRENCY).held == Decimal("100")
    assert wallet_dst.balance.get(CURRENCY).available == Decimal("0")

    response3 = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "50",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": wallet_id_dst, "amount": "-50", "hold_id": hold.uid},
                {"wallet_id": wallet_id_src, "amount": "50"},
            ],
            "note": "test hold change amount",
        },
    )
    resp_json3: dict = response3.json()
    logging.info("%s", resp_json3)
    assert response3.status_code == 201
    assert resp_json3.get("status") == "completed"

    response4 = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "50",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": wallet_id_dst, "amount": "-50", "hold_id": hold.uid},
                {"wallet_id": wallet_id_src, "amount": "50"},
            ],
            "note": "test hold release",
        },
    )
    resp_json4: dict = response4.json()
    logging.info("%s", resp_json4)
    assert response4.status_code == 201
    assert resp_json4.get("status") == "completed"

    wallet_src = await Wallet.find_one({"uid": wallet_id_src})
    wallet_dst = await Wallet.find_one({"uid": wallet_id_dst})
    assert wallet_src is not None
    assert wallet_dst is not None
    balance_src = await wallet_src.get_balance(CURRENCY)
    balance_dst = await wallet_dst.get_balance(CURRENCY)
    assert balance_src.get(CURRENCY) == Decimal("1000")
    assert balance_dst.get(CURRENCY) == Decimal("0")


@pytest.mark.asyncio
async def test_proposal_retrieve(
    authenticated_client: httpx.AsyncClient,
    proposal_id: str,
) -> None:
    """Test function."""
    """Test function."""
    response = await authenticated_client.get(f"/proposals/{proposal_id}")
    assert response.status_code == 200


# %% Transactions ------------------------------


@pytest.mark.asyncio
async def test_transaction(authenticated_client: httpx.AsyncClient) -> None:
    """Test function."""
    """Test function."""
    response = await authenticated_client.get("/transactions")
    resp_json: dict = response.json()
    assert response.status_code == 200
    assert "items" in resp_json
    assert len(resp_json["items"]) > 0

    transaction_id = resp_json["items"][0]["uid"]

    response2 = await authenticated_client.get(f"/transactions/{transaction_id}")
    resp_json2: dict = response2.json()
    logging.info("%s", resp_json2)
    assert response2.status_code == 200
    assert "note" in resp_json2
    assert resp_json2["note"] == "test hold release"


@pytest.mark.asyncio
async def test_wallet_transaction(
    authenticated_client: httpx.AsyncClient,
    wallet_id_src: str,
) -> None:
    """Test function."""
    """Test function."""
    response = await authenticated_client.get(f"/wallets/{wallet_id_src}/transactions")
    resp_json: dict = response.json()
    assert response.status_code == 200
    assert "items" in resp_json
    assert len(resp_json["items"]) > 0
