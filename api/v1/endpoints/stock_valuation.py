"""On-demand valuation of a US stock using its latest verified inputs."""

from fastapi import APIRouter, Depends

from api.deps import get_database_manager
from api.v1.schemas.stock_valuation import StockValuationResponse, ValuationAssumptions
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
