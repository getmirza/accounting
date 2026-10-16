"""FastAPI server application setup."""

from fastapi import APIRouter
from fastapi_mongo_base.core import app_factory

from apps.compound_proposal.routes import router as compound_proposal_router
from apps.currency.routes import router as currency_router
from apps.hold.routes import router as wallet_hold_router
from apps.proposal.routes import router as proposal_router
from apps.transaction.routes import router as transaction_router
from apps.wallet.routes import router as wallet_router
from utils.tracing import install_tracing

from . import config, db

app = app_factory.create_app(
    settings=config.Settings(),
    init_functions=[db.init_db],
)
install_tracing(app)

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
