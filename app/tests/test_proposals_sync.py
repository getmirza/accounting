"""test_proposals_sync module."""

import logging
from collections.abc import AsyncGenerator
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio

from .functions import (
    CURRENCY,
    adeposit_wallet,
    aempty_delete_wallet,
    aget_wallet,
    ahold_in_wallet,
)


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

    await aempty_delete_wallet(authenticated_client, j1["uid"])
    await aempty_delete_wallet(authenticated_client, j2["uid"])


@pytest_asyncio.fixture()
def wallet_id_src(create_wallets: tuple[str, str]) -> str:
    """Test fixture."""
    return create_wallets[0]


@pytest_asyncio.fixture()
def wallet_id_dst(create_wallets: tuple[str, str]) -> str:
    """Test fixture."""
    return create_wallets[1]


@pytest_asyncio.fixture()
async def proposal_id(authenticated_client: httpx.AsyncClient) -> str:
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
    logging.info("success")


@pytest.mark.asyncio
async def test_proposal_create_failed_insufficient_balance(
    authenticated_client: httpx.AsyncClient,
    wallet_id_src: str,
    wallet_id_dst: str,
) -> None:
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

    wallet_src = await aget_wallet(authenticated_client, wallet_id_src)
    wallet_dst = await aget_wallet(authenticated_client, wallet_id_dst)
    assert wallet_src is not None
    assert wallet_dst is not None
    assert wallet_src.balance.get(CURRENCY, Decimal("0")) == Decimal("0")
    assert wallet_dst.balance.get(CURRENCY, Decimal("0")) == Decimal("0")

    logging.info("success")


@pytest.mark.asyncio
async def test_proposal_create_success(
    authenticated_client: httpx.AsyncClient,
    wallet_id_src: str,
    wallet_id_dst: str,
) -> None:
    """Test function."""
    await adeposit_wallet(authenticated_client, wallet_id_src)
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

    wallet_src = await aget_wallet(authenticated_client, wallet_id_src)
    wallet_dst = await aget_wallet(authenticated_client, wallet_id_dst)
    assert wallet_src is not None
    assert wallet_dst is not None
    assert wallet_src.balance.get(CURRENCY).available == Decimal("800")
    assert wallet_dst.balance.get(CURRENCY).available == Decimal("200")

    logging.info("success")


@pytest.mark.asyncio
async def test_proposal_hold(
    authenticated_client: httpx.AsyncClient,
    wallet_id_src: str,
    wallet_id_dst: str,
) -> None:
    """Test function."""
    hold = await ahold_in_wallet(authenticated_client, wallet_id_dst, Decimal("100"))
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
        },
    )
    resp_json: dict = response.json()
    assert response.status_code == 201
    assert resp_json.get("status") == "error"

    wallet_src = await aget_wallet(authenticated_client, wallet_id_src)
    wallet_dst = await aget_wallet(authenticated_client, wallet_id_dst)
    assert wallet_src is not None
    assert wallet_dst is not None
    assert wallet_src.balance.get(CURRENCY).total == Decimal("800")
    assert wallet_dst.balance.get(CURRENCY).total == Decimal("200")
    assert wallet_dst.balance.get(CURRENCY).held == Decimal("100")
    assert wallet_dst.balance.get(CURRENCY).available == Decimal("100")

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

    wallet_src = await aget_wallet(authenticated_client, wallet_id_src)
    wallet_dst = await aget_wallet(authenticated_client, wallet_id_dst)
    assert wallet_src is not None
    assert wallet_dst is not None
    assert wallet_src.balance.get(CURRENCY).total == Decimal("900")
    assert wallet_dst.balance.get(CURRENCY).total == Decimal("100")

    response3 = await authenticated_client.post(
        "/proposals",
        json={
            "amount": "100",
            "currency": CURRENCY,
            "participants": [
                {"wallet_id": wallet_id_dst, "amount": "-100", "hold_id": hold.uid},
                {"wallet_id": wallet_id_src, "amount": "100"},
            ],
            "note": "test hold release",
        },
    )
    resp_json3: dict = response3.json()
    logging.info("%s", resp_json3)
    assert response3.status_code == 201
    assert resp_json3.get("status") == "completed"

    wallet_src = await aget_wallet(authenticated_client, wallet_id_src)
    wallet_dst = await aget_wallet(authenticated_client, wallet_id_dst)
    assert wallet_src is not None
    assert wallet_dst is not None
    assert wallet_src.balance.get(CURRENCY).total == Decimal("1000")
    assert wallet_dst.balance.get(CURRENCY).total == Decimal("0")

    logging.info("success")


@pytest.mark.asyncio
async def test_proposal_retrieve(
    authenticated_client: httpx.AsyncClient,
    proposal_id: str,
) -> None:
    """Test function."""
    response = await authenticated_client.get(f"/proposals/{proposal_id}")
    assert response.status_code == 200

    logging.info("success")


# %% Transactions ------------------------------


@pytest.mark.asyncio
async def test_transaction(authenticated_client: httpx.AsyncClient) -> None:
    """Test function."""
    response = await authenticated_client.get("/transactions", params={"limit": 100})
    resp_json: dict = response.json()
    assert response.status_code == 200
    assert "items" in resp_json

    for item in resp_json["items"]:
        transaction_id = item["uid"]
        response2 = await authenticated_client.get(f"/transactions/{transaction_id}")
        resp_json2: dict = response2.json()
        assert response2.status_code == 200
        assert "note" in resp_json2

    transaction_id = resp_json["items"][0]["uid"]

    response2 = await authenticated_client.get(f"/transactions/{transaction_id}")
    resp_json2: dict = response2.json()
    assert response2.status_code == 200
    assert "note" in resp_json2
    assert resp_json2["note"] == "test hold release"


@pytest.mark.asyncio
async def test_wallet_transaction(
    authenticated_client: httpx.AsyncClient,
    wallet_id_src: str,
) -> None:
    """Test function."""
    response = await authenticated_client.get(f"/wallets/{wallet_id_src}/transactions")
    resp_json: dict = response.json()
    assert response.status_code == 200
    assert "items" in resp_json
    assert len(resp_json["items"]) > 0
