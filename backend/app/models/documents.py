from datetime import datetime
from uuid import UUID
from typing import Literal

from pydantic import BaseModel, Field


class DocumentResponse(BaseModel):
    """Response model for a document."""

    id: UUID
    filename: str
    file_type: str
    file_size: int
    status: str
    error_message: str | None = None
    ai_title: str | None = None
    session_id: str | None = None
    concept_count: int | None = None
    created_at: datetime


class DocumentListResponse(BaseModel):
    """Response model for a list of documents."""

    documents: list[DocumentResponse]


class RegisterDocumentRequest(BaseModel):
    """Request model for registering a document uploaded directly to storage."""

    upload_id: UUID
    filename: str = Field(min_length=1, max_length=512)
    file_path: str = Field(min_length=1, max_length=1024)
    file_type: Literal["pdf", "pptx"]
    file_size: int = Field(gt=0)


class UploadURLRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=512)
    file_type: Literal["pdf", "pptx"]
    file_size: int = Field(gt=0)
    consent: bool = False


class SearchRequest(BaseModel):
    """Request model for searching within a document."""

    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=5, ge=1, le=20)


class ChunkResult(BaseModel):
    """Model for a single search result chunk."""

    content: str
    chunk_index: int
    score: float


class SearchResponse(BaseModel):
    """Response model for a document search."""

    query: str
    document_id: str
    results: list[ChunkResult]


class ConceptSchema(BaseModel):
    """Schema for a learning concept with user mastery data."""

    id: UUID
    concept_name: str
    concept_description: str | None = None
    importance_score: float
    is_core: bool
    parent_concept_id: UUID | None = None
    created_at: datetime

    # User mastery fields (zeroed if not present)
    mastery_score: float = 0.0
    times_tested: int = 0
    times_correct: int = 0
    last_tested_at: datetime | None = None
    mastered_at: datetime | None = None


class DocumentConceptsResponse(BaseModel):
    """Response model for a document's concepts."""

    document_id: UUID
    concepts: list[ConceptSchema]


class DocumentProgressResponse(BaseModel):
    """Response model for document learning progress."""

    document_id: UUID
    document_title: str | None = None
    mastery_percent: int = Field(ge=0, le=100)
    concepts_total: int
    concepts_practiced: int
    weak_concepts_count: int
    mastered_concepts_count: int
    milestone: str  # "none" | "25" | "50" | "75" | "100"


class DocumentProgressSummaryResponse(BaseModel):
    """Response model for a list of document progress summaries."""

    documents: list[DocumentProgressResponse]


