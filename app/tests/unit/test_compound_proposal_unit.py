"""
Unit tests for compound_proposal schemas, validators, and service guards.

These tests are completely free of MongoDB, SQL, and Docker dependencies.
They verify pure-Python logic: Pydantic schema behaviour, the validator
functions in proposal/validators.py, and the pre-flight guard in
compound_proposal/services.py.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from apps.compound_proposal.schemas import (
    CompoundProposalCreateSchema,
    CompoundProposalLeg,
    CompoundProposalStatus,
    CompoundProposalUpdateSchema,
)
from apps.proposal.schemas import Participant
from apps.proposal.validators import (
    ParticipantWallet,
    check_balances,
    check_balances_with_running,
    validate_leg_amounts,
    validate_participants,
    validate_wallets,
)
from apps.wallet.schemas import BalanceSchema, WalletBalanceType, WalletDetailSchema


@asynccontextmanager
async def _noop_lock_keys(
    keys: object = None,
    **_kwargs: object,
) -> AsyncIterator[None]:
    """No-op stand-in for utils.lock.lock_keys in unit tests."""
    yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_wallet(
    uid: str,
    tenant_id: str = "t1",
    workspace_id: str = "workspace1",
    balance_type: WalletBalanceType = WalletBalanceType.positive,
    is_deleted: bool = False,
    balance_total: Decimal = Decimal("1000"),
    balance_held: Decimal = Decimal("0"),
    currency: str = "USD",
) -> WalletDetailSchema:
    """Build a minimal WalletDetailSchema for unit testing."""
    balance = {
        currency: BalanceSchema(
            currency=currency,
            total=balance_total,
            held=balance_held,
            available=balance_total - balance_held,
        )
    }
    data = {
        "uid": uid,
        "tenant_id": tenant_id,
        "workspace_id": workspace_id,
        "balance_type": balance_type,
        "is_deleted": is_deleted,
        "balance": balance,
    }
    return WalletDetailSchema(**data)


def _make_pw(
    amount: Decimal,
    wallet: WalletDetailSchema,
    currency: str = "USD",
    available: Decimal | None = None,
    total: Decimal | None = None,
    hold: object = None,
    label: str | None = None,
) -> ParticipantWallet:
    """Build a ParticipantWallet for unit testing."""
    bal = wallet.balance.get(currency)
    return ParticipantWallet(
        amount=amount,
        label=label,
        wallet=wallet,
        total=total if total is not None else (bal.total if bal else Decimal(0)),
        available=available
        if available is not None
        else (bal.available if bal else Decimal(0)),
        hold=hold,
        currency=currency,
    )


# ===========================================================================
# 1. Schema tests
# ===========================================================================


class TestCompoundProposalLeg:
    """Tests for CompoundProposalLeg schema validation."""

    def test_amount_normalised(self) -> None:
        """Trailing zeros in amount strings are normalised away."""
        leg = CompoundProposalLeg(
            currency="USD",
            amount="100.000",
            participants=[
                Participant(wallet_id="w1", amount=Decimal("-100")),
                Participant(wallet_id="w2", amount=Decimal("100")),
            ],
        )
        assert leg.amount == Decimal("100")

    def test_stores_participants(self) -> None:
        """Participants list is stored and accessible by index."""
        leg = CompoundProposalLeg(
            currency="IRR",
            amount=Decimal("500"),
            participants=[
                Participant(wallet_id="a", amount=Decimal("-500")),
                Participant(wallet_id="b", amount=Decimal("500")),
            ],
        )
        assert len(leg.participants) == 2
        assert leg.participants[0].wallet_id == "a"


class TestCompoundProposalCreateSchema:
    """Tests for CompoundProposalCreateSchema defaults and field acceptance."""

    def _two_leg_payload(self) -> dict:
        return {
            "legs": [
                {
                    "currency": "USD",
                    "amount": "100",
                    "participants": [
                        {"wallet_id": "w1", "amount": "-100"},
                        {"wallet_id": "w2", "amount": "100"},
                    ],
                },
                {
                    "currency": "IRR",
                    "amount": "5000000",
                    "participants": [
                        {"wallet_id": "w3", "amount": "-5000000"},
                        {"wallet_id": "w4", "amount": "5000000"},
                    ],
                },
            ]
        }

    def test_default_status_is_init(self) -> None:
        """Status defaults to init when not provided."""
        schema = CompoundProposalCreateSchema(**self._two_leg_payload())
        assert schema.status == CompoundProposalStatus.init

    def test_draft_status_accepted(self) -> None:
        """Explicit draft status is accepted."""
        payload = self._two_leg_payload() | {"status": "draft"}
        schema = CompoundProposalCreateSchema(**payload)
        assert schema.status == CompoundProposalStatus.draft

    def test_description_and_note_optional(self) -> None:
        """Description and note fields default to None."""
        schema = CompoundProposalCreateSchema(**self._two_leg_payload())
        assert schema.description is None
        assert schema.note is None

    def test_meta_data_optional(self) -> None:
        """meta_data field defaults to None."""
        schema = CompoundProposalCreateSchema(**self._two_leg_payload())
        assert schema.meta_data is None

    def test_multiple_legs_stored(self) -> None:
        """All provided legs are stored and accessible."""
        schema = CompoundProposalCreateSchema(**self._two_leg_payload())
        assert len(schema.legs) == 2
        assert schema.legs[0].currency == "USD"
        assert schema.legs[1].currency == "IRR"


class TestCompoundProposalUpdateSchema:
    """Tests for CompoundProposalUpdateSchema optional fields."""

    def test_all_fields_optional(self) -> None:
        """All fields default to None when not supplied."""
        schema = CompoundProposalUpdateSchema()
        assert schema.status is None
        assert schema.description is None
        assert schema.note is None
        assert schema.meta_data is None

    def test_status_field_accepted(self) -> None:
        """Explicit status value is stored correctly."""
        schema = CompoundProposalUpdateSchema(status=CompoundProposalStatus.init)
        assert schema.status == CompoundProposalStatus.init


# ===========================================================================
# 2. Validator unit tests (no DB)
# ===========================================================================


class TestValidateWallets:
    """Tests for the validate_wallets helper."""

    def test_passes_for_same_tenant(self) -> None:
        """Wallet belonging to the request tenant is accepted."""
        w = _make_wallet("w1", tenant_id="t1")
        validate_wallets("t1", [_make_pw(Decimal("100"), w)])  # should not raise

    def test_raises_for_wrong_tenant(self) -> None:
        """Wallet from a different tenant raises ValueError."""
        w = _make_wallet("w1", tenant_id="t2")
        with pytest.raises(ValueError, match="does not have access"):
            validate_wallets("t1", [_make_pw(Decimal("100"), w)])

    def test_raises_for_deleted_wallet(self) -> None:
        """Deleted wallet raises ValueError."""
        w = _make_wallet("w1", tenant_id="t1", is_deleted=True)
        with pytest.raises(ValueError, match="deleted"):
            validate_wallets("t1", [_make_pw(Decimal("100"), w)])

    def test_multiple_wallets_passes(self) -> None:
        """Multiple wallets all belonging to the same tenant are accepted."""
        pws = [
            _make_pw(Decimal("-100"), _make_wallet("w1", tenant_id="t1")),
            _make_pw(Decimal("100"), _make_wallet("w2", tenant_id="t1")),
        ]
        validate_wallets("t1", pws)  # should not raise


class TestValidateLegAmounts:
    """Tests for the validate_leg_amounts helper."""

    def test_valid_double_entry(self) -> None:
        """Balanced debit/credit pair passes without raising."""
        w1 = _make_wallet("w1")
        w2 = _make_wallet("w2")
        pws = [
            _make_pw(Decimal("-100"), w1),
            _make_pw(Decimal("100"), w2),
        ]
        validate_leg_amounts(Decimal("100"), pws)  # should not raise

    def test_raises_when_credits_ne_amount(self) -> None:
        """Credits not matching the declared leg amount raise ValueError."""
        w1 = _make_wallet("w1")
        w2 = _make_wallet("w2")
        pws = [
            _make_pw(Decimal("-100"), w1),
            _make_pw(Decimal("90"), w2),
        ]
        with pytest.raises(ValueError, match="not equal to proposal amount"):
            validate_leg_amounts(Decimal("100"), pws)

    def test_raises_when_sum_nonzero(self) -> None:
        """Non-zero net sum (unbalanced entry) raises ValueError."""
        w1 = _make_wallet("w1")
        w2 = _make_wallet("w2")
        pws = [
            _make_pw(Decimal("-50"), w1),
            _make_pw(Decimal("100"), w2),
        ]
        with pytest.raises(ValueError, match="unbalanced"):
            validate_leg_amounts(Decimal("100"), pws)

    def test_multi_recipient_valid(self) -> None:
        """Three-participant leg: one sender, two receivers."""
        pws = [
            _make_pw(Decimal("-100"), _make_wallet("w1")),
            _make_pw(Decimal("60"), _make_wallet("w2")),
            _make_pw(Decimal("40"), _make_wallet("w3")),
        ]
        validate_leg_amounts(Decimal("100"), pws)  # should not raise


class TestCheckBalances:
    """Tests for the check_balances validator."""

    def test_sufficient_positive_balance(self) -> None:
        """Debit within available balance passes without raising."""
        w = _make_wallet("w1", balance_total=Decimal("500"), balance_held=Decimal("0"))
        pw = _make_pw(Decimal("-300"), w, available=Decimal("500"))
        check_balances([pw])  # should not raise

    def test_raises_insufficient_positive_balance(self) -> None:
        """Debit exceeding available balance raises ValueError."""
        w = _make_wallet("w1", balance_total=Decimal("100"), balance_held=Decimal("0"))
        pw = _make_pw(Decimal("-200"), w, available=Decimal("100"))
        with pytest.raises(ValueError, match=r"Insufficient balance.*positive"):
            check_balances([pw])

    def test_negative_wallet_credit_passes(self) -> None:
        """Treasury (negative balance_type) can go more negative."""
        w = _make_wallet(
            "w1",
            balance_type=WalletBalanceType.negative,
            balance_total=Decimal("-500"),
            balance_held=Decimal("0"),
        )
        pw = _make_pw(Decimal("-100"), w, available=Decimal("-500"))
        check_balances([pw])  # should not raise

    def test_negative_wallet_raises_when_going_positive(self) -> None:
        """Treasury wallet that would cross into positive balance raises ValueError."""
        w = _make_wallet(
            "w1",
            balance_type=WalletBalanceType.negative,
            balance_total=Decimal("-50"),
            balance_held=Decimal("0"),
        )
        pw = _make_pw(Decimal("100"), w, available=Decimal("-50"))
        with pytest.raises(ValueError, match=r"Insufficient balance.*negative"):
            check_balances([pw])

    def test_exact_zero_balance_debit_passes(self) -> None:
        """Draining a positive wallet to exactly zero should pass."""
        w = _make_wallet("w1", balance_total=Decimal("100"), balance_held=Decimal("0"))
        pw = _make_pw(Decimal("-100"), w, available=Decimal("100"))
        check_balances([pw])  # should not raise


class TestCheckBalancesWithRunning:
    """Tests for check_balances_with_running — cross-leg balance validation."""

    def test_passes_without_prior_delta(self) -> None:
        """Same result as check_balances when no prior legs exist."""
        w = _make_wallet("w1", balance_total=Decimal("500"))
        pw = _make_pw(Decimal("-300"), w, available=Decimal("500"))
        check_balances_with_running([pw], {}, "USD")  # should not raise

    def test_prior_credit_enables_debit(self) -> None:
        """Wallet with 0 available can pay if a prior leg credited it."""
        w = _make_wallet("w1", balance_total=Decimal("0"))
        pw = _make_pw(Decimal("-100"), w, available=Decimal("0"))
        running = {("w1", "USD"): Decimal("500")}  # credited 500 in a prior leg
        check_balances_with_running([pw], running, "USD")  # should not raise

    def test_raises_when_effective_balance_still_insufficient(self) -> None:
        """Prior credit is not enough to cover the debit."""
        w = _make_wallet("w1", balance_total=Decimal("0"))
        pw = _make_pw(Decimal("-200"), w, available=Decimal("0"))
        running = {("w1", "USD"): Decimal("100")}  # only 100 credited, need 200
        with pytest.raises(ValueError, match=r"Insufficient balance.*positive"):
            check_balances_with_running([pw], running, "USD")

    def test_delta_key_is_currency_scoped(self) -> None:
        """Delta in a different currency does not help the current leg."""
        w = _make_wallet("w1", balance_total=Decimal("0"))
        pw = _make_pw(Decimal("-100"), w, available=Decimal("0"))
        running = {("w1", "IRR"): Decimal("9999")}  # different currency
        with pytest.raises(ValueError, match=r"Insufficient balance.*positive"):
            check_balances_with_running([pw], running, "USD")

    def test_exact_zero_after_delta_passes(self) -> None:
        """Spending exactly what was credited in prior legs must succeed."""
        w = _make_wallet("w1", balance_total=Decimal("0"))
        pw = _make_pw(Decimal("-300"), w, available=Decimal("0"))
        running = {("w1", "USD"): Decimal("300")}
        check_balances_with_running([pw], running, "USD")  # should not raise

    def test_negative_wallet_unaffected_by_delta(self) -> None:
        """Treasury wallet (negative balance_type) logic is unchanged."""
        w = _make_wallet(
            "w1",
            balance_type=WalletBalanceType.negative,
            balance_total=Decimal("-100"),
        )
        pw = _make_pw(Decimal("-50"), w, available=Decimal("-100"))
        running = {("w1", "USD"): Decimal("200")}  # large credit
        # effective_available = -100 + 200 = 100; 100 + (-50) = 50 > 0 → should RAISE
        with pytest.raises(ValueError, match=r"Insufficient balance.*negative"):
            check_balances_with_running([pw], running, "USD")

    def test_multiple_participants_independent_delta_keys(self) -> None:
        """Two different wallets each tracked by their own delta key."""
        w1 = _make_wallet("w1", balance_total=Decimal("0"))
        w2 = _make_wallet("w2", balance_total=Decimal("0"))
        pws = [
            _make_pw(Decimal("-100"), w1, available=Decimal("0")),
            _make_pw(Decimal("-200"), w2, available=Decimal("0")),
        ]
        running = {
            ("w1", "USD"): Decimal("100"),
            ("w2", "USD"): Decimal("200"),
        }
        check_balances_with_running(pws, running, "USD")  # should not raise


class TestValidateParticipants:
    """Tests for the validate_participants helper."""

    def test_always_passes_with_stub(self) -> None:
        """validate_participants passes for a normal participant list."""
        w = _make_wallet("w1")
        validate_participants([_make_pw(Decimal("100"), w)], "t1")  # should not raise


# ===========================================================================
# 3. _validate_compound_proposal guard
# ===========================================================================


class TestValidateCompoundProposalGuard:
    """Tests for the pre-flight guard in compound_proposal/services.py."""

    def _make_proposal(
        self,
        status: str = "init",
        legs: list | None = None,
    ) -> MagicMock:
        m = MagicMock()
        m.uid = "cp-1"
        m.status = status
        m.legs = legs if legs is not None else [MagicMock()]
        return m

    def test_init_status_with_legs_passes(self) -> None:
        """Init status with at least one leg passes the guard."""
        from apps.compound_proposal.services import _validate_compound_proposal

        _validate_compound_proposal(self._make_proposal())  # should not raise

    def test_raises_for_non_init_status(self) -> None:
        """Completed status raises ValueError indicating already processed."""
        from apps.compound_proposal.services import _validate_compound_proposal

        with pytest.raises(ValueError, match="already processed"):
            _validate_compound_proposal(self._make_proposal(status="completed"))

    def test_raises_for_empty_legs(self) -> None:
        """Empty legs list raises ValueError."""
        from apps.compound_proposal.services import _validate_compound_proposal

        with pytest.raises(ValueError, match="legs are empty"):
            _validate_compound_proposal(self._make_proposal(legs=[]))

    def test_raises_for_processing_status(self) -> None:
        """Processing status raises ValueError indicating already processed."""
        from apps.compound_proposal.services import _validate_compound_proposal

        with pytest.raises(ValueError, match="already processed"):
            _validate_compound_proposal(self._make_proposal(status="processing"))


# ===========================================================================
# 4. process_compound_proposal: validation failure path (mocked DB)
# ===========================================================================


@pytest.mark.asyncio
async def test_process_locks_accounts_before_reading_balances() -> None:
    """Account locks must be held before get_participant_wallets runs."""
    from apps.compound_proposal.services import process_compound_proposal

    proposal = MagicMock()
    proposal.uid = "cp-lock-order"
    proposal.status = "init"
    proposal.legs = [
        CompoundProposalLeg(
            currency="USD",
            amount=Decimal("10"),
            participants=[
                Participant(wallet_id="w1", amount=Decimal("10")),
                Participant(wallet_id="w2", amount=Decimal("-10")),
            ],
        )
    ]
    proposal.tenant_id = "t1"
    proposal.note = None
    proposal.meta_data = None
    proposal.description = None
    proposal.save = AsyncMock()
    proposal.save_report = AsyncMock()
    proposal.save_and_emit = AsyncMock()

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.rollback = AsyncMock()
    mock_session.begin = MagicMock(return_value=AsyncMock())

    events: list[str] = []

    @asynccontextmanager
    async def tracking_lock(keys: object, **_kwargs: object) -> AsyncIterator[None]:
        events.append(f"lock:{keys}")
        try:
            yield
        finally:
            events.append("unlock")

    def tracking_get_wallets(*_args: object, **_kwargs: object) -> list:
        events.append("read_balances")
        msg = "stop after balance read"
        raise ValueError(msg)

    with (
        patch(
            "apps.compound_proposal.services.async_session",
            return_value=mock_session,
        ),
        patch(
            "apps.compound_proposal.services.claim_for_processing",
            AsyncMock(return_value=True),
        ),
        patch(
            "apps.compound_proposal.services.lock_keys",
            tracking_lock,
        ),
        patch(
            "apps.compound_proposal.services.get_participant_wallets",
            side_effect=tracking_get_wallets,
        ),
    ):
        await process_compound_proposal(proposal)

    assert events[0] == (
        "lock:['accounting:account_lock:w1:USD', 'accounting:account_lock:w2:USD']"
    )
    assert events[1] == "read_balances"
    assert events[-1] == "unlock"


@pytest.mark.asyncio
async def test_process_sets_error_on_validation_failure() -> None:
    """If validation raises, the proposal ends up with status=error."""
    from apps.compound_proposal.services import process_compound_proposal

    proposal = MagicMock()
    proposal.uid = "cp-test"
    proposal.status = "init"
    proposal.legs = [MagicMock()]
    proposal.tenant_id = "t1"
    proposal.save = AsyncMock()
    proposal.save_report = AsyncMock()
    proposal.save_and_emit = AsyncMock()

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.rollback = AsyncMock()

    with (
        patch(
            "apps.compound_proposal.services.async_session", return_value=mock_session
        ),
        patch(
            "apps.compound_proposal.services.collect_compound_proposal_accounts",
            return_value=[],
        ),
        patch(
            "apps.compound_proposal.services.claim_for_processing",
            AsyncMock(return_value=True),
        ),
        patch(
            "apps.compound_proposal.services.lock_keys",
            _noop_lock_keys,
        ),
        patch(
            "apps.compound_proposal.services.get_participant_wallets",
            side_effect=ValueError("Insufficient balance"),
        ),
    ):
        await process_compound_proposal(proposal)

    assert proposal.status == CompoundProposalStatus.error
    proposal.save_and_emit.assert_awaited_once()


@pytest.mark.asyncio
async def test_process_does_not_write_sql_on_validation_error() -> None:
    """session.begin() must never be entered if validation fails."""
    from apps.compound_proposal.services import process_compound_proposal

    proposal = MagicMock()
    proposal.uid = "cp-test-2"
    proposal.status = "init"
    proposal.legs = [MagicMock()]
    proposal.tenant_id = "t1"
    proposal.save = AsyncMock()
    proposal.save_report = AsyncMock()
    proposal.save_and_emit = AsyncMock()

    mock_begin = AsyncMock()
    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.rollback = AsyncMock()
    mock_session.begin = MagicMock(return_value=mock_begin)

    with (
        patch(
            "apps.compound_proposal.services.async_session", return_value=mock_session
        ),
        patch(
            "apps.compound_proposal.services.collect_compound_proposal_accounts",
            return_value=[],
        ),
        patch(
            "apps.compound_proposal.services.claim_for_processing",
            AsyncMock(return_value=True),
        ),
        patch(
            "apps.compound_proposal.services.lock_keys",
            _noop_lock_keys,
        ),
        patch(
            "apps.compound_proposal.services.get_participant_wallets",
            side_effect=ValueError("wallet not found"),
        ),
    ):
        await process_compound_proposal(proposal)

    # session.begin() (the SQL write block) must NOT have been entered
    mock_session.begin.assert_not_called()
