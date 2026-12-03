from datetime import datetime

from ninja import Schema
from pydantic import Field


class PresentationListOut(Schema):
    id: int
    title: str
    updated_at: datetime


class PresentationOut(Schema):
    id: int
    title: str
    state: dict
    can_edit: bool


class PresentationIn(Schema):
    title: str | None = Field(None, min_length=1, max_length=120)
    state: dict | None = None


class PresentationImportOut(Schema):
    id: int
    title: str


class MediaOut(Schema):
    url: str
