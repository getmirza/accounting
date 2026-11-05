"""
Who may create or move money.

Each test here reproduces a hole found in the finance review (2026-10-31):
owning a wallet's workspace used to count as owner-level access, so a normal
user could top up their own wallet from the treasury, create a treasury of
their own, or start someone else's proposal. Admin and service callers,
which hold explicit scopes, must keep working exactly as before.
"""

from collections.abc import AsyncGenerator, Callable
from decimal import Decimal

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from usso.auth import UssoAuth
from usso.user import UserData

from apps.compound_proposal.models import CompoundProposal
from apps.compound_proposal.routes import CompoundProposalRouter
from apps.proposal.models import Proposal
from apps.proposal.routes import ProposalRouter
from apps.wallet.models import Wallet

from . import functions

CURRENCY = functions.CURRENCY
END_USER_WORKSPACE = "guard_end_user_ws"
OTHER_WORKSPACE = "guard_other_ws"

# api key -> identity the mocked SSO returns for it
ADMIN = UserData(
    sub="test_user",
    tenant_id="test_tenant",
    workspace_id="test_workspace",
    scopes=["*:*"],
)
# Same scopes the SSO "user" role resolves to for a real end user.
END_USER = UserData(
    sub="guard_end_user",
    tenant_id="test_tenant",
    workspace_id=END_USER_WORKSPACE,
    scopes=[
        f"read:finance/*/*?workspace_id={END_USER_WORKSPACE}",
        "create:finance/ipg/*",
    ],
)
# A user granted "manage" only inside their own workspace: still not
# allowed to mint money, because deposit needs tenant-wide manage.
WORKSPACE_MANAGER = UserData(
    sub="guard_workspace_manager",
    tenant_id="test_tenant",
    workspace_id=END_USER_WORKSPACE,
    scopes=[f"manage:finance/*/*?workspace_id={END_USER_WORKSPACE}"],
)
# A user whose update scope is limited to their own proposals.
OWN_PROPOSAL_EDITOR = UserData(
    sub="guard_own_editor",
    tenant_id="test_tenant",
    workspace_id=OTHER_WORKSPACE,
    scopes=[
        f"update:{ProposalRouter().resource_path}?user_id=guard_own_editor",
        f"update:{CompoundProposalRouter().resource_path}?user_id=guard_own_editor",
    ],
)
PROPOSAL_CREATOR = UserData(
    sub="guard_proposal_creator",
    tenant_id="test_tenant",
    workspace_id=OTHER_WORKSPACE,
    scopes=[
        f"create:{ProposalRouter().resource_path}",
        f"create:{CompoundProposalRouter().resource_path}",
    ],
)
# The owner's real finance API key in production.
FINANCE_ADMIN_KEY = UserData(
    sub="guard_finance_admin",
    tenant_id="test_tenant",
    workspace_id="guard_admin_ws",
    scopes=["manage:finance/*/*"],
)
IDENTITIES = {
    "finance-admin-key": FINANCE_ADMIN_KEY,
    "end-user-key": END_USER,
    "proposal-creator-key": PROPOSAL_CREATOR,
    "workspace-manager-key": WORKSPACE_MANAGER,
    "own-editor-key": OWN_PROPOSAL_EDITOR,
}


@pytest.fixture(autouse=True)
def identities(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the mocked SSO return a different user per api key."""

    def user_for_key(self: object, api_key: str) -> UserData:
        return IDENTITIES.get(api_key, ADMIN)

    monkeypatch.setattr(UssoAuth, "user_data_from_api_key", user_for_key)


@pytest_asyncio.fixture()
async def client_as(
    fastapi_app: FastAPI, authenticated_client: httpx.AsyncClient
) -> AsyncGenerator[Callable[[str], httpx.AsyncClient]]:
    """Return a factory that builds a client authenticated with one api key."""
    clients: list[httpx.AsyncClient] = []

    def make(api_key: str) -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app),
            base_url=authenticated_client.base_url,
            headers={"x-api-key": api_key},
        )
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.aclose()


@pytest_asyncio.fixture(scope="module", autouse=True)
async def hide_wallets_afterwards() -> AsyncGenerator[None]:
    """Soft-delete this module's wallets so later modules start clean."""
    yield
    for workspace_id in (END_USER_WORKSPACE, "guard_src", "guard_dst"):
        for wallet in await Wallet.find({"workspace_id": workspace_id}).to_list():
            wallet.is_deleted = True
            await wallet.save()


@pytest_asyncio.fixture(scope="module")
async def own_wallet_id(authenticated_client: httpx.AsyncClient) -> str:
    """Create a regular wallet in the end user's own workspace."""
    response = await authenticated_client.post(
        "/wallets", json={"workspace_id": END_USER_WORKSPACE}
    )
    response.raise_for_status()
    return response.json()["uid"]


@pytest_asyncio.fixture(scope="module")
async def funded_pair(authenticated_client: httpx.AsyncClient) -> tuple[str, str]:
    """Create two wallets and fund the first one with an admin deposit."""
    src = await authenticated_client.post(
        "/wallets", json={"workspace_id": "guard_src"}
    )
    dst = await authenticated_client.post(
        "/wallets", json={"workspace_id": "guard_dst"}
    )
    src_id, dst_id = src.json()["uid"], dst.json()["uid"]
    await functions.adeposit_wallet(authenticated_client, src_id, Decimal("1000"))
    return src_id, dst_id


async def _total(client: httpx.AsyncClient, wallet_id: str) -> Decimal:
    wallet = await functions.aget_wallet(client, wallet_id)
    balance = wallet.balance.get(CURRENCY)
    return balance.total if balance else Decimal(0)


# --- direct deposit / withdraw --------------------------------------------


async def test_owner_cannot_deposit_into_own_wallet(
    client_as: Callable[[str], httpx.AsyncClient],
    authenticated_client: httpx.AsyncClient,
    own_wallet_id: str,
) -> None:
    """A user who owns the wallet must not be able to mint money into it."""
    response = await client_as("end-user-key").post(
        f"/wallets/{own_wallet_id}/deposit",
        json={"amount": "1000000", "currency": CURRENCY},
    )
    assert response.status_code == 403
    assert await _total(authenticated_client, own_wallet_id) == Decimal(0)


async def test_owner_cannot_withdraw_from_own_wallet(
    client_as: Callable[[str], httpx.AsyncClient],
    own_wallet_id: str,
) -> None:
    """Withdraw moves money back to the treasury; also admin/service only."""
    response = await client_as("end-user-key").post(
        f"/wallets/{own_wallet_id}/withdraw",
        json={"amount": "1", "currency": CURRENCY},
    )
    assert response.status_code == 403


@pytest.mark.parametrize("endpoint", ["deposit", "withdraw"])
async def test_workspace_scoped_manage_cannot_mint(
    client_as: Callable[[str], httpx.AsyncClient],
    authenticated_client: httpx.AsyncClient,
    own_wallet_id: str,
    endpoint: str,
) -> None:
    """Manage limited to one's own workspace is not enough to move treasury money."""
    response = await client_as("workspace-manager-key").post(
        f"/wallets/{own_wallet_id}/{endpoint}",
        json={"amount": "1000", "currency": CURRENCY},
    )
    assert response.status_code == 403
    assert await _total(authenticated_client, own_wallet_id) == Decimal(0)


async def test_finance_admin_key_can_still_deposit_and_withdraw(
    client_as: Callable[[str], httpx.AsyncClient],
    authenticated_client: httpx.AsyncClient,
    own_wallet_id: str,
) -> None:
    """The admin key used in production (manage:finance/*/*) keeps working."""
    admin = client_as("finance-admin-key")
    deposit = await admin.post(
        f"/wallets/{own_wallet_id}/deposit",
        json={"amount": "50", "currency": CURRENCY},
    )
    assert deposit.status_code == 200, deposit.text
    assert await _total(authenticated_client, own_wallet_id) == Decimal(50)

    withdraw = await admin.post(
        f"/wallets/{own_wallet_id}/withdraw",
        json={"amount": "50", "currency": CURRENCY},
    )
    assert withdraw.status_code == 200, withdraw.text
    assert await _total(authenticated_client, own_wallet_id) == Decimal(0)


async def test_deposit_does_not_reveal_whether_a_wallet_exists(
    client_as: Callable[[str], httpx.AsyncClient],
) -> None:
    """Without the scope, an unknown wallet id gets the same 403 as a real one."""
    response = await client_as("end-user-key").post(
        "/wallets/does-not-exist/deposit",
        json={"amount": "1", "currency": CURRENCY},
    )
    assert response.status_code == 403


async def test_owner_can_still_read_own_wallet(
    client_as: Callable[[str], httpx.AsyncClient],
    own_wallet_id: str,
) -> None:
    """Reading one's own wallet (used by the user dashboard) keeps working."""
    response = await client_as("end-user-key").get(f"/wallets/{own_wallet_id}")
    assert response.status_code == 200


@pytest.mark.parametrize("endpoint", ["deposit", "withdraw"])
@pytest.mark.parametrize("amount", ["0", "-5"])
async def test_transfer_amount_must_be_positive(
    authenticated_client: httpx.AsyncClient,
    own_wallet_id: str,
    endpoint: str,
    amount: str,
) -> None:
    """A negative deposit would be a withdrawal in disguise, and vice versa."""
    response = await authenticated_client.post(
        f"/wallets/{own_wallet_id}/{endpoint}",
        json={"amount": amount, "currency": CURRENCY},
    )
    assert response.status_code == 422
    assert await _total(authenticated_client, own_wallet_id) == Decimal(0)


# --- treasury and negative wallets ----------------------------------------


@pytest.mark.parametrize(
    "extra",
    [{"wallet_purpose": "treasury"}, {"balance_type": "negative"}],
)
@pytest.mark.parametrize("api_key", ["end-user-key", "workspace-manager-key"])
async def test_owner_cannot_create_money_issuing_wallet(
    client_as: Callable[[str], httpx.AsyncClient],
    extra: dict,
    api_key: str,
) -> None:
    """A treasury or negative wallet can hand out money without limit."""
    response = await client_as(api_key).post(
        "/wallets", json={"workspace_id": END_USER_WORKSPACE, **extra}
    )
    assert response.status_code == 403


async def test_owner_can_still_create_regular_wallet(
    client_as: Callable[[str], httpx.AsyncClient],
) -> None:
    """Creating a normal wallet in one's own workspace keeps working."""
    response = await client_as("end-user-key").post(
        "/wallets", json={"workspace_id": END_USER_WORKSPACE}
    )
    assert response.status_code in (200, 201)


# --- proposals --------------------------------------------------------------


async def _draft_proposal(client: httpx.AsyncClient, src: str, dst: str) -> str:
    response = await client.post(
        "/proposals",
        json={
            "amount": "10",
            "currency": CURRENCY,
            "status": "draft",
            "participants": [
                {"wallet_id": src, "amount": "-10"},
                {"wallet_id": dst, "amount": "10"},
            ],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["uid"]


async def test_other_user_cannot_start_or_edit_proposal(
    client_as: Callable[[str], httpx.AsyncClient],
    authenticated_client: httpx.AsyncClient,
    funded_pair: tuple[str, str],
) -> None:
    """Knowing a proposal id must not let another user run or edit it."""
    src, dst = funded_pair
    uid = await _draft_proposal(authenticated_client, src, dst)
    stranger = client_as("end-user-key")

    assert (await stranger.post(f"/proposals/{uid}/start")).status_code == 403
    patch = await stranger.patch(f"/proposals/{uid}", json={"status": "init"})
    assert patch.status_code == 403
    proposal = await Proposal.find_one({"uid": uid})
    assert proposal is not None
    assert proposal.status == "draft"


async def test_own_proposals_scope_does_not_reach_others(
    client_as: Callable[[str], httpx.AsyncClient],
    authenticated_client: httpx.AsyncClient,
    funded_pair: tuple[str, str],
) -> None:
    """An update scope limited to one's own proposals can't start another's."""
    src, dst = funded_pair
    uid = await _draft_proposal(authenticated_client, src, dst)
    editor = client_as("own-editor-key")

    assert (await editor.post(f"/proposals/{uid}/start")).status_code == 403
    compound = await _draft_compound(authenticated_client, src, dst)
    start = await editor.post(f"/compound-proposals/{compound}/start")
    assert start.status_code == 403


async def test_creator_can_start_own_proposal(
    client_as: Callable[[str], httpx.AsyncClient],
    funded_pair: tuple[str, str],
) -> None:
    """The creator may start it even without a broader update scope."""
    src, dst = funded_pair
    creator = client_as("proposal-creator-key")
    uid = await _draft_proposal(creator, src, dst)

    response = await creator.post(f"/proposals/{uid}/start")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed"


async def test_restarting_completed_proposal_keeps_it_completed(
    authenticated_client: httpx.AsyncClient,
    funded_pair: tuple[str, str],
) -> None:
    """A second start must not re-run the transfer or mark it as an error."""
    src, dst = funded_pair
    uid = await _draft_proposal(authenticated_client, src, dst)
    first = await authenticated_client.post(f"/proposals/{uid}/start")
    assert first.json()["status"] == "completed"
    src_before = await _total(authenticated_client, src)

    again = await authenticated_client.post(f"/proposals/{uid}/start")
    assert again.status_code == 200
    assert again.json()["status"] == "completed"
    assert await _total(authenticated_client, src) == src_before
    proposal = await Proposal.find_one({"uid": uid})
    assert proposal is not None
    assert proposal.status == "completed"


# --- compound proposals ---------------------------------------------------


async def _draft_compound(client: httpx.AsyncClient, src: str, dst: str) -> str:
    response = await client.post(
        "/compound-proposals",
        json={
            "status": "draft",
            "legs": [
                {
                    "currency": CURRENCY,
                    "amount": "10",
                    "participants": [
                        {"wallet_id": src, "amount": "-10"},
                        {"wallet_id": dst, "amount": "10"},
                    ],
                },
            ],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["uid"]


async def test_other_user_cannot_start_or_edit_compound_proposal(
    client_as: Callable[[str], httpx.AsyncClient],
    authenticated_client: httpx.AsyncClient,
    funded_pair: tuple[str, str],
) -> None:
    """Same rule as plain proposals."""
    src, dst = funded_pair
    uid = await _draft_compound(authenticated_client, src, dst)
    stranger = client_as("end-user-key")

    start = await stranger.post(f"/compound-proposals/{uid}/start")
    assert start.status_code == 403
    patch = await stranger.patch(f"/compound-proposals/{uid}", json={"status": "init"})
    assert patch.status_code == 403
    item = await CompoundProposal.find_one({"uid": uid})
    assert item is not None
    assert item.status == "draft"


async def test_restarting_completed_compound_proposal_keeps_it_completed(
    authenticated_client: httpx.AsyncClient,
    funded_pair: tuple[str, str],
) -> None:
    """A second start must not re-run the legs or mark it as an error."""
    src, dst = funded_pair
    uid = await _draft_compound(authenticated_client, src, dst)
    first = await authenticated_client.post(f"/compound-proposals/{uid}/start")
    assert first.json()["status"] == "completed"
    src_before = await _total(authenticated_client, src)

    again = await authenticated_client.post(f"/compound-proposals/{uid}/start")
    assert again.status_code == 200
    assert again.json()["status"] == "completed"
    assert await _total(authenticated_client, src) == src_before
