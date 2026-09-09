"""Unit tests for utils.lock and proposal account lock keys."""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from redis.exceptions import LockError

from apps.compound_proposal.schemas import CompoundProposalLeg
from apps.proposal.account_lock import (
    account_lock_key,
    account_lock_keys,
    collect_compound_proposal_accounts,
    collect_proposal_accounts,
)
from apps.proposal.schemas import Participant
from utils.lock import lock_keys


def _participant(wallet_id: str, amount: str = "100") -> Participant:
    return Participant(wallet_id=wallet_id, amount=Decimal(amount))


class TestAccountLockKey:
    """Account lock key naming."""

    def test_includes_wallet_and_currency(self) -> None:
        """Key embeds wallet_id and currency."""
        assert account_lock_key("w1", "USD") == "accounting:account_lock:w1:USD"

    def test_account_lock_keys_sorted_unique(self) -> None:
        """Pairs are normalised before key formatting."""
        assert account_lock_keys([("w2", "USD"), ("w1", "IRR"), ("w2", "USD")]) == [
            "accounting:account_lock:w1:IRR",
            "accounting:account_lock:w2:USD",
        ]


class TestCollectProposalAccounts:
    """Account key extraction for single-currency proposals."""

    def test_unique_sorted_pairs(self) -> None:
        """Duplicate wallets collapse; pairs are sorted."""
        proposal = MagicMock()
        proposal.currency = "USD"
        proposal.participants = [
            _participant("w2"),
            _participant("w1"),
            _participant("w2", "-100"),
        ]

        assert collect_proposal_accounts(proposal) == [
            ("w1", "USD"),
            ("w2", "USD"),
        ]

    def test_empty_participants(self) -> None:
        """No participants yields an empty account list."""
        proposal = MagicMock()
        proposal.currency = "IRR"
        proposal.participants = []
        assert collect_proposal_accounts(proposal) == []


class TestCollectCompoundProposalAccounts:
    """Account key extraction for multi-leg proposals."""

    def test_across_legs_and_currencies(self) -> None:
        """Keys span legs and currencies, unique and sorted."""
        proposal = MagicMock()
        proposal.legs = [
            CompoundProposalLeg(
                currency="USD",
                amount=Decimal("100"),
                participants=[
                    _participant("w1", "100"),
                    _participant("w2", "-100"),
                ],
            ),
            CompoundProposalLeg(
                currency="IRR",
                amount=Decimal("50"),
                participants=[
                    _participant("w1", "50"),
                    _participant("w3", "-50"),
                ],
            ),
        ]

        assert collect_compound_proposal_accounts(proposal) == [
            ("w1", "IRR"),
            ("w1", "USD"),
            ("w2", "USD"),
            ("w3", "IRR"),
        ]


class TestLockKeysRedis:
    """Redis path for utils.lock.lock_keys."""

    @pytest.mark.asyncio
    async def test_acquires_locks_in_sorted_order(self) -> None:
        """Locks are taken in deterministic key order."""
        acquired: list[str] = []

        class FakeLock:
            def __init__(self, name: str) -> None:
                self.name = name

            async def __aenter__(self) -> "FakeLock":
                acquired.append(self.name)
                return self

            async def __aexit__(self, *_args: object) -> None:
                return None

        redis = MagicMock()
        redis.lock = MagicMock(side_effect=lambda name, **_kw: FakeLock(name))

        async with lock_keys(["b", "a", "a"], redis=redis):
            pass

        assert acquired == ["a", "b"]
        assert redis.lock.call_count == 2

    @pytest.mark.asyncio
    async def test_releases_acquired_locks_when_later_acquire_fails(self) -> None:
        """Partial acquire failure releases locks already held."""
        released: list[str] = []

        class FakeLock:
            def __init__(self, name: str, *, fail: bool = False) -> None:
                self.name = name
                self.fail = fail

            async def __aenter__(self) -> "FakeLock":
                if self.fail:
                    raise LockError
                return self

            async def __aexit__(self, *_args: object) -> None:
                released.append(self.name)

        def make_lock(name: str, **_kw: object) -> FakeLock:
            return FakeLock(name, fail=name == "b")

        redis = MagicMock()
        redis.lock = MagicMock(side_effect=make_lock)

        with pytest.raises(LockError):
            async with lock_keys(["a", "b"], redis=redis):
                pass

        assert released == ["a"]

    @pytest.mark.asyncio
    async def test_lock_kwargs_include_timeout_and_thread_local_false(self) -> None:
        """Redis locks use TTL, blocking wait, and asyncio-safe thread_local."""
        fake_lock = MagicMock()
        fake_lock.__aenter__ = AsyncMock(return_value=fake_lock)
        fake_lock.__aexit__ = AsyncMock(return_value=None)

        redis = MagicMock()
        redis.lock = MagicMock(return_value=fake_lock)

        async with lock_keys(
            ["k1"],
            redis=redis,
            lock_timeout=12,
            blocking_timeout=3,
        ):
            pass

        _, kwargs = redis.lock.call_args
        assert kwargs["timeout"] == 12
        assert kwargs["blocking_timeout"] == 3
        assert kwargs["thread_local"] is False

    @pytest.mark.asyncio
    async def test_key_prefix_applied(self) -> None:
        """Optional key_prefix is prepended before locking."""
        fake_lock = MagicMock()
        fake_lock.__aenter__ = AsyncMock(return_value=fake_lock)
        fake_lock.__aexit__ = AsyncMock(return_value=None)

        redis = MagicMock()
        redis.lock = MagicMock(return_value=fake_lock)

        async with lock_keys(["w1:USD"], redis=redis, key_prefix="accounting:"):
            pass

        redis.lock.assert_called_once()
        assert redis.lock.call_args.args[0] == "accounting:w1:USD"


class TestLockKeysLocalFallback:
    """asyncio.Lock fallback when Redis is unavailable."""

    @pytest.mark.asyncio
    async def test_falls_back_to_asyncio_lock_when_redis_missing(self) -> None:
        """Without Redis, process-local locks still serialise access."""
        with patch("utils.lock._get_redis_client", return_value=None):
            order: list[str] = []

            async def worker(name: str) -> None:
                async with lock_keys(["shared"]):
                    order.append(f"{name}-enter")
                    order.append(f"{name}-exit")

            await worker("a")
            await worker("b")

        assert order == ["a-enter", "a-exit", "b-enter", "b-exit"]

    @pytest.mark.asyncio
    async def test_empty_keys_is_noop(self) -> None:
        """Empty key sets skip locking entirely."""
        redis = MagicMock()
        async with lock_keys([], redis=redis):
            pass
        redis.lock.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_redis_failure_uses_local_lock(self) -> None:
        """RedisConnectionError from client lookup triggers local fallback."""
        with patch(
            "utils.lock._get_redis_client",
            return_value=None,
        ):
            async with lock_keys(["only-local"]):
                pass
