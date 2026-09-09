"""
Conftest for unit tests.

Overrides every autouse/Docker-dependent fixture from the parent
tests/conftest.py so these tests run without any running Docker daemon,
MongoDB container, or SQL engine.
"""

from collections.abc import Generator

import pytest

# --- Override parent autouse fixtures that require Docker / MongoDB ---


@pytest.fixture(scope="session", autouse=True)
def mongo_url() -> Generator[str]:
    """Stub: unit tests do not need a real MongoDB."""
    yield "mongodb://localhost:27017/test_stub"


@pytest.fixture(scope="session", autouse=True)
def setup_test_db() -> Generator[None]:
    """Stub: unit tests do not need SQL tables."""
    yield


@pytest.fixture(scope="session", autouse=True)
def fastapi_app(mongo_url: str, setup_test_db: None) -> Generator[None]:
    """Stub: unit tests do not need a running FastAPI app."""
    yield None


# Override the module-scoped autouse wallet fixture so it doesn't try
# to hit authenticated_client_sync (which depends on fastapi_app).
@pytest.fixture(autouse=True, scope="module")
def wallet() -> Generator[None]:
    """Stub: unit tests do not create real wallets."""
    yield None
