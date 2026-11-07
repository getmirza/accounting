"""FastAPI server application setup."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi_mongo_base.core import app_factory

from apps.compound_proposal.routes import router as compound_proposal_router
from apps.currency.routes import router as currency_router
from apps.hold.ledger import backfill_hold_rows, run_hold_sweeper
from apps.hold.routes import router as wallet_hold_router
from apps.proposal.routes import router as proposal_router
from apps.transaction.routes import router as transaction_router
from apps.wallet.routes import router as wallet_router
from utils.sentry_filters import install_sentry_filters, mark_lifespan_startup_complete
from utils.tracing import install_tracing

from . import config, db

settings = config.Settings()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Run the base lifespan and record when startup has finished."""
    async with app_factory.lifespan(
        app=app, init_functions=[db.init_db], settings=settings
    ):
        # Before serving: give holds made before held moved to the ledger
        # their rows, so no read undercounts what is held. Safe to repeat.
        try:
            await backfill_hold_rows()
        except Exception:
            logging.exception("hold backfill failed; held amounts may be low")
        stop = asyncio.Event()
        sweeper = asyncio.create_task(run_hold_sweeper(stop))
        mark_lifespan_startup_complete()
        try:
            yield
        finally:
            stop.set()
            await sweeper


# create_app initialises Sentry; the filters attach to that client.
app = app_factory.create_app(settings=settings, lifespan_func=lifespan)
install_sentry_filters()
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
