"""conftest module."""

import logging
import os
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager

from sqlalchemy.orm.decl_api import (
    DeclarativeBase,
)

from apps.wallet.schemas import (
    WalletSchema,
)

from .functions import aempty_delete_wallet

os.environ.setdefault("PLATFORM_WORKSPACE_ID", "platform-workspace")
# Same values as production, so resource paths are "finance/accounting/<x>"
# and scope checks in tests behave exactly as they do live.
os.environ.setdefault("USSO_NAMESPACE", "finance")
os.environ.setdefault("PROJECT_NAME", "accounting")
_test_db = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "test_db.sqlite3",
)
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_test_db}"
os.environ["DATABASE_URL_SYNC"] = f"sqlite:///{_test_db}"

try:
    import httpx2 as httpx
except ImportError:
    import httpx
import pytest  # ruff:ignore[module-import-not-at-top-of-file]
import pytest_asyncio  # ruff:ignore[module-import-not-at-top-of-file]
from fastapi import FastAPI  # ruff:ignore[module-import-not-at-top-of-file]
from sqlalchemy.ext.asyncio import (  # ruff:ignore[module-import-not-at-top-of-file]
    AsyncEngine,
    AsyncSession,
    create_async_engine,
)
from sqlalchemy.orm import sessionmaker  # ruff:ignore[module-import-not-at-top-of-file]

from server.config import Settings  # ruff:ignore[module-import-not-at-top-of-file]

Settings.platform_workspace_id = os.environ["PLATFORM_WORKSPACE_ID"]


@pytest.fixture(scope="session", autouse=True)
def setup_debugpy() -> None:
    """Set up debugpy if DEBUGPY environment variable is set."""
    if os.getenv("DEBUGPY", "False").lower() in ("true", "1", "yes"):
        import debugpy  # ruff:ignore[debugger]

        debugpy.listen(("127.0.0.1", 3020))  # ruff:ignore[debugger]
        logging.info("Waiting for debugpy client")
        debugpy.wait_for_client()  # ruff:ignore[debugger]


@pytest.fixture(scope="session", autouse=True)
def mock_usso() -> Generator[None]:
    """Mock USSO API key verification to avoid external HTTP calls."""
    from unittest import mock

    from usso import authorization as usso_auth
    from usso.auth import UssoAuth
    from usso.user import UserData

    def mock_user_data(self: object, api_key: str) -> UserData:
        return UserData(
            sub="test_user",
            tenant_id="test_tenant",
            workspace_id="test_workspace",
            scopes=["*:*"],
        )

    def mock_owner_authorization(
        requested_filter: dict[str, str] | None = None,
        user_id: str | None = None,
        workspace_id: str | None = None,
        owner_id: str | None = None,
        self_action: str = "owner",
        action: str = "read",
    ) -> bool:
        uid = workspace_id or owner_id or user_id
        if (
            uid
            and requested_filter
            and (
                requested_filter.get("workspace_id") == uid
                or requested_filter.get("user_id") == uid
            )
        ):
            user_level = usso_auth.PRIVILEGE_LEVELS.get(self_action or "read", 10)
            req_level = usso_auth.PRIVILEGE_LEVELS.get(action or "read", 10)
            return user_level >= req_level
        return False

    patchers = [
        mock.patch.object(UssoAuth, "user_data_from_api_key", mock_user_data),
        mock.patch("usso.authorization.owner_authorization", mock_owner_authorization),
    ]
    for p in patchers:
        p.start()
    yield
    for p in patchers:
        p.stop()


@pytest.fixture(scope="session")
def mongo_client() -> AsyncGenerator[object]:
    """Provide a mock MongoDB client for testing."""
    yield object()


@pytest.fixture(scope="session")
def mongo_url() -> Generator[str]:
    """Fixture to provide a MongoDB connection URL for testing."""
    import os
    import re

    configured_test_url = os.getenv("TEST_MONGO_URL")
    if configured_test_url:
        yield configured_test_url
        return

    from testcontainers.core.wait_strategies import LogMessageWaitStrategy
    from testcontainers.mongodb import MongoDbContainer

    class _MongoDbContainer(MongoDbContainer):
        def _connect(self) -> None:
            wait_strategy = LogMessageWaitStrategy(
                re.compile(r"waiting for connections", re.MULTILINE | re.IGNORECASE),
            )
            wait_strategy.wait_until_ready(self)

    with _MongoDbContainer("mongo") as mongo:
        url = mongo.get_connection_url()
        yield f"{url}/test_db?authSource=admin&authMechanism=SCRAM-SHA-256"


# Async setup function to initialize the database with Beanie
async def init_db(connection_url: str) -> None:
    """Initialize the database with Beanie for testing."""

    from beanie import init_beanie
    from fastapi_mongo_base import models as base_mongo_models
    from fastapi_mongo_base.utils.basic import get_all_subclasses
    from pymongo import AsyncMongoClient

    client = AsyncMongoClient(connection_url)
    database = client.get_database()
    await init_beanie(
        database=database,
        document_models=get_all_subclasses(base_mongo_models.BaseEntity),
    )


@pytest.fixture(scope="session")
def test_engine() -> AsyncEngine:
    """Create a test SQLAlchemy async engine with current model schema."""
    from fastapi_mongo_base import sql as sql_models
    from sqlalchemy import create_engine

    # Ensure SQL models are registered on BaseEntity.metadata before create_all.
    import apps.transaction.models  # ruff:ignore[unused-import]

    db_path = Settings.base_dir / "test_db.sqlite3"
    if db_path.exists():
        db_path.unlink()

    sync_engine = create_engine(f"sqlite:///{db_path}")
    sql_models.BaseEntity.metadata.create_all(sync_engine)
    from sqlalchemy import inspect as sa_inspect

    cols = {c["name"] for c in sa_inspect(sync_engine).get_columns("transaction")}
    if "workspace_id" not in cols:
        msg = f"test schema missing workspace_id; got {sorted(cols)}"
        raise RuntimeError(msg)
    sync_engine.dispose()

    return create_async_engine(f"sqlite+aiosqlite:///{db_path}", echo=False)


@pytest.fixture(scope="session")
def test_session_local(test_engine: AsyncEngine) -> AsyncGenerator[AsyncSession]:
    """Create a test session local factory for SQLAlchemy."""
    session_local = sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    import fastapi_mongo_base.sql.models as sql_base_models
    import fastapi_mongo_base.sql.session as sql_session

    import server.db as server_db

    sql_session.async_session = session_local
    sql_base_models.async_session = session_local
    server_db.async_session = session_local
    server_db.engine = test_engine
    return session_local


@asynccontextmanager
async def override_get_db() -> AsyncGenerator[AsyncSession]:
    """Override database dependency for testing."""
    async with test_session_local() as session:
        yield session


@pytest_asyncio.fixture(scope="session")
async def setup_test_db(test_engine: AsyncEngine) -> AsyncGenerator[None]:
    """Drop SQL tables after the test session."""
    from fastapi_mongo_base import sql as sql_models

    declarative_base: DeclarativeBase = sql_models.BaseEntity

    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(declarative_base.metadata.drop_all)


# @pytest_asyncio.fixture(scope="session", autouse=True)
async def initialize_db(mongo_url: str) -> AsyncGenerator[None]:
    """Initialize the database for testing."""
    Settings.config_logger()
    logging.info("Initializing database")
    await init_db(mongo_url)
    logging.info("Database initialized")


@pytest.fixture(scope="session", autouse=True)
def fastapi_app(mongo_url: str, setup_test_db: None) -> AsyncGenerator[FastAPI]:
    """Create a FastAPI application instance for testing."""
    from collections.abc import AsyncGenerator
    from contextlib import asynccontextmanager

    from fastapi import APIRouter, FastAPI
    from fastapi_mongo_base.core import app_factory

    from apps.compound_proposal.routes import router as compound_proposal_router
    from apps.currency.routes import router as currency_router
    from apps.hold.routes import router as wallet_hold_router
    from apps.proposal.routes import router as proposal_router
    from apps.transaction.routes import router as transaction_router
    from apps.wallet.routes import router as wallet_router
    from server import config

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        """Initialize application services."""
        await initialize_db(mongo_url)
        logging.info("Startup complete")
        try:
            yield
        except Exception:
            logging.exception("Error in lifespan")
            raise
        logging.info("Shutdown complete")

    settings = config.Settings()
    app = app_factory.create_app(settings=settings, lifespan_func=lifespan)

    from server.db import get_db_session

    app.dependency_overrides[get_db_session] = override_get_db

    server_router = APIRouter()

    for router in [
        currency_router,
        wallet_router,
        wallet_hold_router,
        transaction_router,
        proposal_router,
        compound_proposal_router,
    ]:
        server_router.include_router(router)

    app.include_router(server_router, prefix=config.Settings.base_path)
    yield app


@pytest_asyncio.fixture(scope="session")
async def app_with_lifespan(fastapi_app: FastAPI) -> AsyncGenerator[FastAPI]:
    """فقط و فقط از همین‌جا init_db/init_beanie اجرا می‌شود."""
    from asgi_lifespan import LifespanManager

    async with LifespanManager(fastapi_app):
        yield fastapi_app


@pytest_asyncio.fixture(scope="session")
async def client(app_with_lifespan: FastAPI) -> AsyncGenerator[httpx.AsyncClient]:
    """Fixture to provide an AsyncClient for FastAPI app."""

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_with_lifespan),
        base_url=f"{Settings.root_url}{Settings.base_path}",
    ) as ac:
        yield ac


@pytest_asyncio.fixture(scope="session")
async def authenticated_client(
    client: httpx.AsyncClient, fastapi_app: FastAPI
) -> AsyncGenerator[httpx.AsyncClient]:
    """Provide an authenticated async HTTP client for testing."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fastapi_app),
        base_url=client.base_url,
        headers={"x-api-key": os.getenv("API_KEY")},
    ) as ac:
        yield ac


@pytest_asyncio.fixture(autouse=True, scope="module")
async def wallet(
    authenticated_client: httpx.AsyncClient,
) -> AsyncGenerator[WalletSchema]:
    """Create a test wallet fixture that is automatically cleaned up."""
    response = await authenticated_client.post("/wallets", json={"workspace_id": "123"})
    response.raise_for_status()
    resp_json: dict = response.json()
    yield WalletSchema(**resp_json)

    wallet_id = resp_json["uid"]
    response = await authenticated_client.get(f"/wallets/{wallet_id}")
    if response.status_code == 200:
        await aempty_delete_wallet(authenticated_client, resp_json["uid"])
    elif response.status_code == 404:
        pass
    else:
        response.raise_for_status()


@pytest_asyncio.fixture(scope="module")
def wallet_id(wallet: WalletSchema) -> str:
    """Get the wallet ID from the wallet fixture."""
    return wallet.uid


@pytest_asyncio.fixture(scope="module")
async def latest_wallet_id(authenticated_client: httpx.AsyncClient) -> str:
    """Get the ID of the latest regular wallet."""
    response = await authenticated_client.get("/wallets")
    resp_json: dict = response.json()
    for item in resp_json["items"]:
        if item["wallet_purpose"] == "regular":
            break
    return item["uid"]
