from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    history: list[ChatMessage] = Field(default_factory=list)


class ChatSource(BaseModel):
    document_id: UUID
    filename: str
    page_number: int | None = None
    section_title: str | None = None
    content: str


class ChatResponse(BaseModel):
    answer: str
    sources: list[ChatSource]
