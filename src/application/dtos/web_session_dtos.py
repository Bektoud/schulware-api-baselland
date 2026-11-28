"""DTOs for web session endpoints (Baselland: grades, exams, schedule, home)."""

from pydantic import BaseModel, Field

from src.application.dtos.web.scrape_dtos import (
    GradesPageDto,
    HomePageDto,
    ScheduleEventDto,
)


class WebScrapeRequestDto(BaseModel):
    """Request DTO for scraping a Schulnetz page."""

    session_id: str | None = Field(None, description="PHPSESSID cookie value.")
    page: str = Field(..., description="Page to scrape: grades, exams, schedule, home")
    id: str | None = Field(None, description="Session id parameter from URL.")
    transid: str | None = Field(None, description="Transaction id parameter from URL.")
    user_agent: str | None = Field(None, description="User-Agent used during login.")
    cookies: dict[str, str] | None = Field(
        None,
        description="Session cookies (e.g. MRHSession + PHPSESSID for F5 APM portals).",
    )
    semesters: list[str] | None = Field(
        None,
        description='Grades only: semester labels to fetch, e.g. ["2. 25/26", "1. 25/26"].',
    )


class WebScrapeResponseDto(BaseModel):
    """Typed response for a scraped Schulnetz page."""

    success: bool
    message: str | None = None
    home: HomePageDto | None = None
    grades: GradesPageDto | None = None
    schedule: list[ScheduleEventDto] | None = None
    exams: list[ScheduleEventDto] | None = None
