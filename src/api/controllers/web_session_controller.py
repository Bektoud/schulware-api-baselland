from fastapi import APIRouter, Depends, Request
from mediatorx import Mediator

from src.api.controller import controller
from src.api.dependencies import get_mediator, get_schulnetz_base_url
from src.api.rate_limit import is_service_caller, shared_limiter
from src.application.dtos.web_session_dtos import (
    WebScrapeRequestDto,
    WebScrapeResponseDto,
)
from src.application.queries.scrape_web_page_query import ScrapeWebPageQuery
from src.application.queries.validate_web_session_query import ValidateWebSessionQuery

router = APIRouter(prefix="/api/websession", tags=["Web Session"])


@controller(router)
class WebSessionController:
    mediator: Mediator = Depends(get_mediator)

    @router.post("/scrape", response_model=WebScrapeResponseDto)
    @shared_limiter.limit("30/minute", exempt_when=is_service_caller)
    async def scrape(
        self,
        request: Request,
        body: WebScrapeRequestDto,
        base_url: str = Depends(get_schulnetz_base_url),
    ):
        """Scrape and parse a Baselland Schulnetz page.

        Available pages: `grades` (Noten), `exams` (Prüfungen), `schedule` (Stundenplan), `home` (Start / Übersicht).
        """
        return await self.mediator.send(ScrapeWebPageQuery(body, base_url=base_url))

    @router.post("/validate")
    @shared_limiter.limit("10/minute", exempt_when=is_service_caller)
    async def validate(
        self,
        request: Request,
        body: WebScrapeRequestDto,
        base_url: str = Depends(get_schulnetz_base_url),
    ):
        """Check if a web session is still valid."""
        return await self.mediator.send(ValidateWebSessionQuery(body, base_url=base_url))
