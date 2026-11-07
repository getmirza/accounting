"""Tests for compound proposal atomic multi-currency processing."""

import asyncio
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

logger = logging.getLogger(__name__)

CURRENCY_A = "USD"
CURRENCY_B = "IRR"
DEPOSIT_A = Decimal("1000")
DEPOSIT_B = Decimal("5000000")


@pytest_asyncio.fixture(autouse=True, scope="module")
async def create_wallets(
    authenticated_client: httpx.AsyncClient,
) -> AsyncGenerator[tuple[str, str, str, str]]:
    """Create four wallets: w1/w2 for currency A, w3/w4 for currency B."""
    r1 = await authenticated_client.post("/wallets", json={"workspace_id": "cp_user1"})
    r2 = await authenticated_client.post("/wallets", json={"workspace_id": "cp_user2"})
    r3 = await authenticated_client.post("/wallets", json={"workspace_id": "cp_user3"})
    r4 = await authenticated_client.post("/wallets", json={"workspace_id": "cp_user4"})

    w1 = r1.json()["uid"]
    w2 = r2.json()["uid"]
    w3 = r3.json()["uid"]
    w4 = r4.json()["uid"]

    # fund the sending wallets
    await functions.adeposit_wallet(
        authenticated_client, w1, DEPOSIT_A, currency=CURRENCY_A
    )
    await functions.adeposit_wallet(
        authenticated_client, w3, DEPOSIT_B, currency=CURRENCY_B
    )

    yield w1, w2, w3, w4

    for wid in [w1, w2, w3, w4]:
        try:
            await functions.aempty_delete_wallet(authenticated_client, wid)
        except Exception:
            logger.exception("Cleanup failed for wallet %s", wid)


@pytest.fixture()
def w1(create_wallets: tuple[str, str, str, str]) -> str:
    """Wallet 1 - sender of currency A."""
    return create_wallets[0]


@pytest.fixture()
def w2(create_wallets: tuple[str, str, str, str]) -> str:
    """Wallet 2 - receiver of currency A."""
    return create_wallets[1]


@pytest.fixture()
def w3(create_wallets: tuple[str, str, str, str]) -> str:
    """Wallet 3 - sender of currency B."""
    return create_wallets[2]


@pytest.fixture()
def w4(create_wallets: tuple[str, str, str, str]) -> str:
    """Wallet 4 - receiver of currency B."""
    return create_wallets[3]


async def _create_hold(wallet_id: str, amount: Decimal, currency: str) -> WalletHold:
    """Place an active hold on a wallet (through the ledger, as the API does)."""
    wallet = await Wallet.find_one({"uid": wallet_id})
    if wallet is None:
        raise WalletNotFoundError(wallet_id)
    from apps.hold.ledger import place_hold

    return await place_hold(
        WalletHold(
            workspace_id=wallet.workspace_id,
            tenant_id=wallet.tenant_id,
            wallet_id=wallet_id,
            currency=currency,
            amount=amount,
            expires_at=None,
            status=HoldStatus.ACTIVE,
        )
    )


# ---------------------------------------------------------------------------
# 1. Happy path: both legs succeed atomically
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compound_proposal_success(
    authenticated_client: httpx.AsyncClient,
    w1: str,
    w2: str,
    w3: str,
    w4: str,
) -> None:
    """Both legs are committed; balances in both currencies are updated."""
    response = await authenticated_client.post(
        "/compound-proposals",
        json={
            "description": "bilateral swap USD-IRR",
            "status": "init",
            "legs": [
                {
                    "currency": CURRENCY_A,
                    "amount": "100",
                    "participants": [
                        {"wallet_id": w1, "amount": "-100"},
                        {"wallet_id": w2, "amount": "100"},
                    ],
                },
                {
                    "currency": CURRENCY_B,
                    "amount": "500000",
                    "participants": [
                        {"wallet_id": w3, "amount": "-500000"},
                        {"wallet_id": w4, "amount": "500000"},
                    ],
                },
            ],
        },
    )
    resp_json: dict = response.json()
    logger.info("compound proposal response: %s", resp_json)
    assert response.status_code == 201
    assert resp_json["status"] == "completed"

    r_w1 = await authenticated_client.get(f"/wallets/{w1}")
    r_w2 = await authenticated_client.get(f"/wallets/{w2}")
    r_w3 = await authenticated_client.get(f"/wallets/{w3}")
    r_w4 = await authenticated_client.get(f"/wallets/{w4}")

    from apps.wallet.schemas import WalletDetailSchema

    wd1 = WalletDetailSchema(**r_w1.json())
    wd2 = WalletDetailSchema(**r_w2.json())
    wd3 = WalletDetailSchema(**r_w3.json())
    wd4 = WalletDetailSchema(**r_w4.json())

    assert wd1.balance[CURRENCY_A].total == DEPOSIT_A - Decimal("100")
    assert wd2.balance[CURRENCY_A].total == Decimal("100")
    assert wd3.balance[CURRENCY_B].total == DEPOSIT_B - Decimal("500000")
    assert wd4.balance[CURRENCY_B].total == Decimal("500000")


@pytest.mark.asyncio
async def test_compound_proposal_idempotency_key_prevents_duplicate_transfers(
    authenticated_client: httpx.AsyncClient,
    w3: str,
    w4: str,
) -> None:
    """Replaying one payment settlement returns the same proposal and ledger."""
    from apps.wallet.schemas import WalletDetailSchema

    sender_before_response = await authenticated_client.get(f"/wallets/{w3}")
    receiver_before_response = await authenticated_client.get(f"/wallets/{w4}")
    sender_before = WalletDetailSchema(**sender_before_response.json())
    receiver_before = WalletDetailSchema(**receiver_before_response.json())
    sender_balance_before = sender_before.balance[CURRENCY_B].total
    receiver_balance_before = receiver_before.balance.get(CURRENCY_B)
    receiver_balance_before_value = (
        receiver_balance_before.total if receiver_balance_before else Decimal(0)
    )
    payload = {
        "description": "gateway purchase settlement",
        "idempotency_key": f"shop-purchase:{w3}",
        "status": "init",
        "legs": [
            {
                "currency": CURRENCY_B,
                "amount": "50000",
                "participants": [
                    {"wallet_id": w3, "amount": "-50000"},
                    {"wallet_id": w4, "amount": "50000"},
                ],
            },
        ],
    }

    first, replay = await asyncio.gather(
        authenticated_client.post("/compound-proposals", json=payload),
        authenticated_client.post("/compound-proposals", json=payload),
    )

    assert {first.status_code, replay.status_code} == {200, 201}
    assert first.json()["uid"] == replay.json()["uid"]
    assert first.json()["status"] == replay.json()["status"] == "completed"

    from apps.compound_proposal.models import CompoundProposal
    from apps.compound_proposal.schemas import CompoundProposalStatus

    proposal = await CompoundProposal.find_one({
        "idempotency_key": payload["idempotency_key"],
    })
    assert proposal is not None
    proposal.status = CompoundProposalStatus.processing
    await proposal.save()
    recovered = await authenticated_client.post("/compound-proposals", json=payload)
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "completed"

    sender_response = await authenticated_client.get(f"/wallets/{w3}")
    receiver_response = await authenticated_client.get(f"/wallets/{w4}")
    sender = WalletDetailSchema(**sender_response.json())
    receiver = WalletDetailSchema(**receiver_response.json())
    assert sender.balance[CURRENCY_B].total == sender_balance_before - Decimal("50000")
    assert receiver.balance[CURRENCY_B].total == (
        receiver_balance_before_value + Decimal("50000")
    )


@pytest.mark.asyncio
async def test_compound_proposal_idempotency_key_rejects_different_payload(
    authenticated_client: httpx.AsyncClient,
    w1: str,
    w2: str,
    w3: str,
    w4: str,
) -> None:
    """A key cannot silently return a completed proposal for another transfer."""
    payload = {
        "idempotency_key": f"shop-payment:{w1}",
        "status": "init",
        "legs": [
            {
                "currency": CURRENCY_A,
                "amount": "100",
                "participants": [
                    {"wallet_id": w1, "amount": "-100"},
                    {"wallet_id": w2, "amount": "100"},
                ],
            }
        ],
    }
    first = await authenticated_client.post("/compound-proposals", json=payload)
    changed = {
        **payload,
        "legs": [
            {
                "currency": CURRENCY_A,
                "amount": "100",
                "participants": [
                    {"wallet_id": w3, "amount": "-100"},
                    {"wallet_id": w4, "amount": "100"},
                ],
            }
        ],
    }

    replay = await authenticated_client.post("/compound-proposals", json=changed)

    assert first.status_code == 201
    assert replay.status_code == 409
    assert replay.json()["error_code"] == "idempotency_key_conflict"


@pytest.mark.asyncio
async def test_compound_proposal_idempotent_retry_recovers_after_failed_attempt(
    authenticated_client: httpx.AsyncClient,
    w2: str,
) -> None:
    """A transient accounting failure can be retried with the same key."""
    source_response = await authenticated_client.post(
        "/wallets",
        json={"workspace_id": "cp_retry_source"},
    )
    source_wallet = source_response.json()["uid"]
    payload = {
        "description": "retryable gateway top-up",
        "idempotency_key": f"shop-payment:retry-after-failure:{source_wallet}",
        "status": "init",
        "legs": [
            {
                "currency": CURRENCY_B,
                "amount": "1000",
                "participants": [
                    {"wallet_id": source_wallet, "amount": "-1000"},
                    {"wallet_id": w2, "amount": "1000"},
                ],
            }
        ],
    }
    first = await authenticated_client.post("/compound-proposals", json=payload)
    assert first.status_code == 201
    assert first.json()["status"] == "error"

    await functions.adeposit_wallet(
        authenticated_client, source_wallet, Decimal("1000"), currency=CURRENCY_B
    )
    retry = await authenticated_client.post("/compound-proposals", json=payload)

    assert retry.status_code == 200
    assert retry.json()["uid"] == first.json()["uid"]
    assert retry.json()["status"] == "completed"


# ---------------------------------------------------------------------------
# 2. Failure in leg 2 rolls back leg 1 (atomicity)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compound_proposal_rollback_on_second_leg_failure(
    authenticated_client: httpx.AsyncClient,
    w1: str,
    w2: str,
    w3: str,
    w4: str,
) -> None:
    """If leg 2 fails (insufficient balance), leg 1 must NOT be committed."""
    r_w1_before = await authenticated_client.get(f"/wallets/{w1}")
    r_w3_before = await authenticated_client.get(f"/wallets/{w3}")

    from apps.wallet.schemas import WalletDetailSchema

    before_w1 = WalletDetailSchema(**r_w1_before.json())
    before_w3 = WalletDetailSchema(**r_w3_before.json())
    bal_w1_before = before_w1.balance.get(CURRENCY_A)
    bal_w3_before = before_w3.balance.get(CURRENCY_B)

    response = await authenticated_client.post(
        "/compound-proposals",
        json={
            "description": "should fail - w3 has insufficient balance for leg 2",
            "status": "init",
            "legs": [
                {
                    "currency": CURRENCY_A,
                    "amount": "50",
                    "participants": [
                        {"wallet_id": w1, "amount": "-50"},
                        {"wallet_id": w2, "amount": "50"},
                    ],
                },
                {
                    "currency": CURRENCY_B,
                    "amount": "99999999999",
                    "participants": [
                        {"wallet_id": w3, "amount": "-99999999999"},
                        {"wallet_id": w4, "amount": "99999999999"},
                    ],
                },
            ],
        },
    )
    resp_json: dict = response.json()
    logger.info("rollback test response: %s", resp_json)
    assert response.status_code == 201
    assert resp_json["status"] == "error"

    # w1 and w3 balances must be unchanged
    r_w1_after = await authenticated_client.get(f"/wallets/{w1}")
    r_w3_after = await authenticated_client.get(f"/wallets/{w3}")
    after_w1 = WalletDetailSchema(**r_w1_after.json())
    after_w3 = WalletDetailSchema(**r_w3_after.json())

    if bal_w1_before:
        assert after_w1.balance.get(CURRENCY_A) and (
            after_w1.balance[CURRENCY_A].total == bal_w1_before.total
        )
    if bal_w3_before:
        assert after_w3.balance.get(CURRENCY_B) and (
            after_w3.balance[CURRENCY_B].total == bal_w3_before.total
        )


# ---------------------------------------------------------------------------
# 3. Hold is released only on full success
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compound_proposal_hold_released_on_success(
    authenticated_client: httpx.AsyncClient,
    w1: str,
    w2: str,
    w3: str,
    w4: str,
) -> None:
    """Hold on leg-1 sender is released when the entire compound proposal succeeds."""
    hold = await _create_hold(w1, Decimal("50"), CURRENCY_A)

    response = await authenticated_client.post(
        "/compound-proposals",
        json={
            "description": "hold release test",
            "status": "init",
            "legs": [
                {
                    "currency": CURRENCY_A,
                    "amount": "50",
                    "participants": [
                        {"wallet_id": w1, "amount": "-50", "hold_id": hold.uid},
                        {"wallet_id": w2, "amount": "50"},
                    ],
                },
                {
                    "currency": CURRENCY_B,
                    "amount": "250000",
                    "participants": [
                        {"wallet_id": w3, "amount": "-250000"},
                        {"wallet_id": w4, "amount": "250000"},
                    ],
                },
            ],
        },
    )
    resp_json: dict = response.json()
    logger.info("hold release test response: %s", resp_json)
    assert response.status_code == 201
    assert resp_json["status"] == "completed"

    # Hold should now be released
    refreshed_hold = await WalletHold.find_one({"uid": hold.uid})
    assert refreshed_hold is not None
    assert refreshed_hold.status == HoldStatus.RELEASED


# ---------------------------------------------------------------------------
# 4. Draft → init flow via PATCH
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compound_proposal_draft_to_init(
    authenticated_client: httpx.AsyncClient,
    w1: str,
    w2: str,
    w3: str,
    w4: str,
) -> None:
    """A draft compound proposal can be started by PATCHing status to init."""
    create_resp = await authenticated_client.post(
        "/compound-proposals",
        json={
            "description": "draft flow test",
            "status": "draft",
            "legs": [
                {
                    "currency": CURRENCY_A,
                    "amount": "10",
                    "participants": [
                        {"wallet_id": w1, "amount": "-10"},
                        {"wallet_id": w2, "amount": "10"},
                    ],
                },
                {
                    "currency": CURRENCY_B,
                    "amount": "50000",
                    "participants": [
                        {"wallet_id": w3, "amount": "-50000"},
                        {"wallet_id": w4, "amount": "50000"},
                    ],
                },
            ],
        },
    )
    assert create_resp.status_code == 201
    cp = create_resp.json()
    assert cp["status"] == "draft"
    uid = cp["uid"]

    patch_resp = await authenticated_client.patch(
        f"/compound-proposals/{uid}",
        json={"status": "init"},
    )
    patch_json: dict = patch_resp.json()
    logger.info("draft→init patch response: %s", patch_json)
    assert patch_resp.status_code == 200
    assert patch_json["status"] == "completed"


# ---------------------------------------------------------------------------
# 5. List endpoint returns compound proposals
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_compound_proposal_list(
    authenticated_client: httpx.AsyncClient,
) -> None:
    """GET /compound-proposals returns a paginated list."""
    response = await authenticated_client.get("/compound-proposals")
    resp_json: dict = response.json()
    assert response.status_code == 200
    assert "items" in resp_json
    logger.info("compound proposals list: %s", resp_json)


# ---------------------------------------------------------------------------
# 6. Multi-leg USD/IRR swap: w1 IRR + w2 USD → cross-currency + w3 transfers
# ---------------------------------------------------------------------------

SWAP_DEPOSIT_W1_IRR = Decimal("10000000")
SWAP_DEPOSIT_W2_USD = Decimal("100")
SWAP_USD_TO_W1 = Decimal("5")
SWAP_IRR_W1_TO_W2 = Decimal("1000000")
SWAP_IRR_TO_W3 = Decimal("10000")


SWAP_WORKSPACE_W1 = "test_workspace_w1"
SWAP_WORKSPACE_W2 = "test_workspace_w2"
SWAP_WORKSPACE_W3 = "test_workspace_w3"


@pytest_asyncio.fixture(scope="module")
async def swap_wallets(
    authenticated_client: httpx.AsyncClient,
) -> AsyncGenerator[tuple[str, str, str, str, str, str]]:
    """Three wallets, each owned by a distinct workspace."""
    r1 = await authenticated_client.post(
        "/wallets", json={"workspace_id": SWAP_WORKSPACE_W1}
    )
    r2 = await authenticated_client.post(
        "/wallets", json={"workspace_id": SWAP_WORKSPACE_W2}
    )
    r3 = await authenticated_client.post(
        "/wallets", json={"workspace_id": SWAP_WORKSPACE_W3}
    )
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r3.status_code == 201

    w1 = r1.json()["uid"]
    w2 = r2.json()["uid"]
    w3 = r3.json()["uid"]
    assert r1.json()["workspace_id"] == SWAP_WORKSPACE_W1
    assert r2.json()["workspace_id"] == SWAP_WORKSPACE_W2
    assert r3.json()["workspace_id"] == SWAP_WORKSPACE_W3

    await functions.adeposit_wallet(
        authenticated_client, w1, SWAP_DEPOSIT_W1_IRR, currency=CURRENCY_B
    )
    await functions.adeposit_wallet(
        authenticated_client, w2, SWAP_DEPOSIT_W2_USD, currency=CURRENCY_A
    )

    yield w1, w2, w3, SWAP_WORKSPACE_W1, SWAP_WORKSPACE_W2, SWAP_WORKSPACE_W3

    for wid in [w1, w2, w3]:
        try:
            await functions.aempty_delete_wallet(authenticated_client, wid)
        except Exception:
            logger.exception("Cleanup failed for swap wallet %s", wid)


@pytest.mark.asyncio
async def test_compound_proposal_usd_irr_swap_with_w3_transfers(
    authenticated_client: httpx.AsyncClient,
    swap_wallets: tuple[str, str, str, str, str, str],
) -> None:
    """
    Four-leg compound proposal mirroring test-usso-api.sh (cross-workspace wallets).

    - w2 sends 5 USD to w1
    - w1 sends 1M IRR to w2
    - w1 sends 10K IRR to w3
    - w2 sends 10K IRR to w3 (after leg 2 credits w2 with IRR)
    """
    w1, w2, w3, ws1, ws2, ws3 = swap_wallets

    response = await authenticated_client.post(
        "/compound-proposals",
        json={
            "description": "USD swap + IRR transfers to w3",
            "status": "init",
            "legs": [
                {
                    "currency": CURRENCY_A,
                    "amount": str(SWAP_USD_TO_W1),
                    "participants": [
                        {"wallet_id": w2, "amount": f"-{SWAP_USD_TO_W1}"},
                        {"wallet_id": w1, "amount": str(SWAP_USD_TO_W1)},
                    ],
                },
                {
                    "currency": CURRENCY_B,
                    "amount": str(SWAP_IRR_W1_TO_W2),
                    "participants": [
                        {"wallet_id": w1, "amount": f"-{SWAP_IRR_W1_TO_W2}"},
                        {"wallet_id": w2, "amount": str(SWAP_IRR_W1_TO_W2)},
                    ],
                },
                {
                    "currency": CURRENCY_B,
                    "amount": str(SWAP_IRR_TO_W3),
                    "participants": [
                        {"wallet_id": w1, "amount": f"-{SWAP_IRR_TO_W3}"},
                        {"wallet_id": w3, "amount": str(SWAP_IRR_TO_W3)},
                    ],
                },
                {
                    "currency": CURRENCY_B,
                    "amount": str(SWAP_IRR_TO_W3),
                    "participants": [
                        {"wallet_id": w2, "amount": f"-{SWAP_IRR_TO_W3}"},
                        {"wallet_id": w3, "amount": str(SWAP_IRR_TO_W3)},
                    ],
                },
            ],
        },
    )
    resp_json: dict = response.json()
    logger.info("swap scenario response: %s", resp_json)
    assert response.status_code == 201
    assert resp_json["status"] == "completed"

    from apps.wallet.schemas import WalletDetailSchema

    r_w1 = await authenticated_client.get(f"/wallets/{w1}")
    r_w2 = await authenticated_client.get(f"/wallets/{w2}")
    r_w3 = await authenticated_client.get(f"/wallets/{w3}")

    wd1 = WalletDetailSchema(**r_w1.json())
    wd2 = WalletDetailSchema(**r_w2.json())
    wd3 = WalletDetailSchema(**r_w3.json())

    assert wd1.workspace_id == ws1
    assert wd2.workspace_id == ws2
    assert wd3.workspace_id == ws3
    assert len({ws1, ws2, ws3}) == 3

    expected_w1_irr = SWAP_DEPOSIT_W1_IRR - SWAP_IRR_W1_TO_W2 - SWAP_IRR_TO_W3
    expected_w1_usd = SWAP_USD_TO_W1
    expected_w2_usd = SWAP_DEPOSIT_W2_USD - SWAP_USD_TO_W1
    expected_w2_irr = SWAP_IRR_W1_TO_W2 - SWAP_IRR_TO_W3
    expected_w3_irr = SWAP_IRR_TO_W3 * 2

    assert wd1.balance[CURRENCY_B].total == expected_w1_irr
    assert wd1.balance[CURRENCY_A].total == expected_w1_usd
    assert wd2.balance[CURRENCY_A].total == expected_w2_usd
    assert wd2.balance[CURRENCY_B].total == expected_w2_irr
    assert wd3.balance[CURRENCY_B].total == expected_w3_irr
