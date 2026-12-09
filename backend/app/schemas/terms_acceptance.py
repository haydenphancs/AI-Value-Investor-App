"""Request/response for POST /users/me/terms-acceptance (migration 218)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class TermsAcceptanceRequest(BaseModel):
    # Format only; whether it is a PUBLISHED version is the route's check (a typed 422).
    terms_version: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    # The acceptance act the sign-in-wrap line covers.
    surface: Literal["sign_in", "sign_up", "apple", "google"]


class TermsAcceptanceResponse(BaseModel):
    recorded: bool
    terms_version: str
    # ISO-8601, server time.
    accepted_at: str
