"""Authenticated homepage evidence for the active US stock scopes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from api.deps import get_config_dep, get_database_manager, get_system_config_service
from api.v1.endpoints.stocks import _read_watchlist_codes
from api.v1.errors import api_error
from api.v1.schemas.home_attention import HomeAttentionResponse
from src.config import Config
from src.services.home_attention import HomeAttentionAccountNotFound, build_home_attention
from src.services.system_config_service import SystemConfigService
from src.storage import DatabaseManager


router = APIRouter()


@router.get("/attention", response_model=HomeAttentionResponse)
def get_home_attention(
    account_id: Annotated[int | None, Query(gt=0)] = None,
    config: Config = Depends(get_config_dep),
    db_manager: DatabaseManager = Depends(get_database_manager),
    system_config: SystemConfigService = Depends(get_system_config_service),
) -> HomeAttentionResponse:
    try:
        result = build_home_attention(
            account_id=account_id, config=config, db_manager=db_manager,
            read_watchlist=lambda: _read_watchlist_codes(system_config),
        )
    except HomeAttentionAccountNotFound as exc:
        raise api_error(404, "portfolio_account_not_found", "Active portfolio account not found.") from exc
    return HomeAttentionResponse.model_validate(result)
