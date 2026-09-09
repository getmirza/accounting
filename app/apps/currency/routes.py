"""Currency routes for the accounting API."""

from fastapi import APIRouter, Query, Response
from fastapi_mongo_base.schemas import PaginatedResponse

from core.enums import Currency
from server.config import Settings

from .schemas import CurrencySchema

router = APIRouter(prefix="/currencies", tags=["Currency"])

# Cache the currency list for better performance
_CURRENCY_LIST = list(Currency)
_CURRENCY_TOTAL = len(_CURRENCY_LIST)


@router.get("", response_model=PaginatedResponse[CurrencySchema])
async def get_currencies(
    offset: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=Settings.page_max_limit),
    response: Response = None,
) -> PaginatedResponse[CurrencySchema]:
    """Get a paginated list of currencies."""
    # Calculate actual slice bounds
    start = min(offset, _CURRENCY_TOTAL)
    end = min(start + limit, _CURRENCY_TOTAL)

    # Get currencies for the requested page
    currencies = _CURRENCY_LIST[start:end]

    # Convert to schemas efficiently
    items = [CurrencySchema.model_validate(currency) for currency in currencies]

    return PaginatedResponse(
        items=items,
        offset=offset,
        limit=limit,
        total=_CURRENCY_TOTAL,
    )
