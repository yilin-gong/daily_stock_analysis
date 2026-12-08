"""On-demand valuation of a US stock using its latest verified inputs."""

from fastapi import APIRouter, Depends, HTTPException

from api.deps import get_database_manager
from api.v1.schemas.operating_book_valuation import OperatingBookAssumptions, OperatingBookValuationResponse
from api.v1.schemas.stock_valuation import StockValuationResponse, ValuationAssumptions
from src.services.operating_book_valuation import build_operating_book_valuation
from src.services.stock_valuation import build_stock_valuation
from src.storage import DatabaseManager


router = APIRouter()


@router.get(
    "/{stock_code}/valuation",
    response_model=StockValuationResponse,
    summary="查看美股估值倍数和自由现金流折现情景",
)
def stock_valuation(
    stock_code: str,
    assumptions: ValuationAssumptions = Depends(),
    db: DatabaseManager = Depends(get_database_manager),
) -> dict:
    return build_stock_valuation(stock_code, overrides=assumptions.model_dump(exclude_none=True), db_manager=db)


@router.get(
    "/{stock_code}/operating-book-valuation",
    response_model=OperatingBookValuationResponse,
    summary="查看美股周期调整 P/B 和超额现金估值",
)
def stock_operating_book_valuation(
    stock_code: str,
    assumptions: OperatingBookAssumptions = Depends(),
    db: DatabaseManager = Depends(get_database_manager),
) -> dict:
    if assumptions.percentile not in (25, 50, 75):
        raise HTTPException(status_code=422, detail="percentile must be 25, 50, or 75")
    return build_operating_book_valuation(stock_code, assumptions=assumptions.model_dump(), db_manager=db)
