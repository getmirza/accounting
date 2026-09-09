"""Domain-specific exceptions for accounting application."""


class AppError(ValueError):
    """Base exception for application errors."""


class ProposalAlreadyProcessedError(AppError):
    """Raised when a proposal has already been processed."""

    def __init__(self, uid: str) -> None:
        """Initialize with the proposal UID."""
        super().__init__(f"Proposal {uid} is already processed")


class ProposalParticipantsEmptyError(AppError):
    """Raised when a proposal has no participants."""

    def __init__(self) -> None:
        """Initialize with default message."""
        super().__init__("Proposal participants are empty")


class WalletAccessError(AppError):
    """Raised when a tenant does not have access to a wallet."""

    def __init__(self, tenant_id: str, wallet_uid: str) -> None:
        """Initialize with tenant ID and wallet UID."""
        super().__init__(
            f"Tenant {tenant_id} does not have access to source wallet {wallet_uid}",
        )


class WalletDeletedError(AppError):
    """Raised when a wallet has been deleted."""

    def __init__(self, wallet_uid: str) -> None:
        """Initialize with the wallet UID."""
        super().__init__(f"Source wallet {wallet_uid} is deleted")


class InvalidTransferAmountError(AppError):
    """Raised when the transferred amount does not match the proposal amount."""

    def __init__(self, received_amount: str, amount: str) -> None:
        """Initialize with the received and expected amounts."""
        super().__init__(
            f"Transferred amount {received_amount} is not equal to "
            f"proposal amount {amount}",
        )


class UnbalancedLegError(AppError):
    """Raised when participant amounts do not sum to zero (broken double-entry)."""

    def __init__(self, net_sum: str) -> None:
        """Initialize with the non-zero net sum."""
        super().__init__(
            f"Participant amounts are unbalanced; net sum is {net_sum}, expected 0",
        )


class InsufficientPositiveBalanceError(AppError):
    """Raised when a positive balance wallet has insufficient funds."""

    def __init__(self, wallet_uid: str) -> None:
        """Initialize with the wallet UID."""
        super().__init__(
            f"Insufficient balance in source positive balance wallet {wallet_uid}",
        )


class InsufficientNegativeBalanceError(AppError):
    """Raised when a negative balance wallet has insufficient capacity."""

    def __init__(self, wallet_uid: str) -> None:
        """Initialize with the wallet UID."""
        super().__init__(
            f"Insufficient balance in participant negative balance wallet {wallet_uid}",
        )


class InvalidParticipantError(AppError):
    """Raised when a participant validation fails."""

    def __init__(self, wallet_uid: str) -> None:
        """Initialize with the wallet UID."""
        super().__init__(f"Participant {wallet_uid} is not valid")


class CompoundProposalAlreadyProcessedError(AppError):
    """Raised when a compound proposal has already been processed."""

    def __init__(self, uid: str) -> None:
        """Initialize with the proposal UID."""
        super().__init__(f"CompoundProposal {uid} is already processed")


class CompoundProposalLegsEmptyError(AppError):
    """Raised when a compound proposal has no legs."""

    def __init__(self) -> None:
        """Initialize with default message."""
        super().__init__("CompoundProposal legs are empty")


class HoldReleaseError(AppError):
    """Raised when attempting to release more than the held amount."""

    def __init__(self, amount: str, release_amount: str) -> None:
        """Initialize with the held and release amounts."""
        super().__init__(
            f"Hold amount {amount} is less than release amount {release_amount}",
        )


class BalanceFieldsRequiredError(AppError):
    """Raised when fewer than two balance fields are provided."""

    def __init__(self) -> None:
        """Initialize with default message."""
        super().__init__(
            "At least two of 'total', 'held', and 'available' must be set.",
        )


class BalanceFieldsMismatchError(AppError):
    """Raised when total does not equal held plus available."""

    def __init__(self, total: object, held: object, available: object) -> None:
        """Initialize with the field values."""
        super().__init__(
            f"'total' ({total}) must equal 'held' ({held}) + 'available' ({available})",
        )


class WalletNotFoundError(AppError):
    """Raised when a wallet is not found."""

    def __init__(self, wallet_id: str) -> None:
        """Initialize with the wallet ID."""
        super().__init__(f"Wallet with id {wallet_id} not found")


class ConfigurationError(AppError):
    """Raised when there is a configuration error."""

    def __init__(self, message: str = "Configuration section not found") -> None:
        """Initialize with an optional custom message."""
        super().__init__(message)
