"""Account key helpers for proposal processing locks."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol

ACCOUNT_LOCK_KEY_PREFIX = "accounting:account_lock:"


class _HasParticipants(Protocol):
    currency: object
    participants: Sequence[object]


class _HasLegs(Protocol):
    legs: Sequence[object]


def account_lock_key(wallet_id: str, currency: str) -> str:
    """Build the lock key for a (wallet_id, currency) account."""
    return f"{ACCOUNT_LOCK_KEY_PREFIX}{wallet_id}:{currency}"


def _normalize_accounts(
    accounts: Iterable[tuple[str, object]],
) -> list[tuple[str, str]]:
    return sorted({(wallet_id, str(currency)) for wallet_id, currency in accounts})


def collect_proposal_accounts(proposal: _HasParticipants) -> list[tuple[str, str]]:
    """Collect unique sorted (wallet_id, currency) keys for a proposal."""
    currency = str(proposal.currency)
    return _normalize_accounts(
        (participant.wallet_id, currency)  # type: ignore[attr-defined]
        for participant in proposal.participants
    )


def collect_compound_proposal_accounts(proposal: _HasLegs) -> list[tuple[str, str]]:
    """Collect unique sorted (wallet_id, currency) keys across all legs."""
    return _normalize_accounts(
        (participant.wallet_id, leg.currency)  # type: ignore[attr-defined]
        for leg in proposal.legs
        for participant in leg.participants  # type: ignore[attr-defined]
    )


def account_lock_keys(accounts: Iterable[tuple[str, object]]) -> list[str]:
    """Convert account pairs to sorted Redis/local lock key names."""
    return [
        account_lock_key(wallet_id, currency)
        for wallet_id, currency in _normalize_accounts(accounts)
    ]
