"""Global RAG retrieval service for TOEIC documents (Hybrid Vector + Lexical RRF)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import Document, DocumentChunk
from backend.app.services.embedding_service import EmbeddingService
from backend.app.services.vector_store import (
    ChromaVectorStore,
    VectorSearchResult,
)

DEFAULT_RRF_K = 60
DEFAULT_LEXICAL_WEIGHT = 0.75


class RetrievalServiceError(RuntimeError):
    """Raised when global RAG retrieval cannot be completed."""


@dataclass(frozen=True)
class RetrievedChunk:
    """A relevant document chunk with its source information."""

    document_id: int
    document_title: str
    original_filename: str
    chunk_index: int
    content: str
    page_number: int | None
    source_name: str | None
    source_reference: str | None
    source_license: str | None
    distance: float | None
    hybrid_score: float | None = None


def _normalize_text(value: str) -> str:
    text = unicodedata.normalize("NFC", value).lower()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFD", value)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _tokenize(value: str) -> list[str]:
    norm = _normalize_text(value)
    if not norm:
        return []
    return [tok for tok in norm.split(" ") if len(tok) >= 2]


def compute_lexical_score(query: str, title: str, content: str) -> float:
    """Compute a BM25-inspired exact-keyword & phrase score for grammar/vocab queries."""
    q_norm = _normalize_text(query)
    if not q_norm:
        return 0.0

    c_norm = _normalize_text(content)
    t_norm = _normalize_text(title)
    if not c_norm and not t_norm:
        return 0.0

    q_ascii = _strip_accents(q_norm)
    c_ascii = _strip_accents(c_norm)
    t_ascii = _strip_accents(t_norm)

    score = 0.0

    # Exact phrase boost (e.g. "hardly had", "affect and effect")
    if len(q_norm) >= 4 and q_norm in c_norm:
        score += 6.0
    elif len(q_ascii) >= 4 and q_ascii in c_ascii:
        score += 4.0

    if len(q_norm) >= 4 and q_norm in t_norm:
        score += 3.0

    q_tokens = _tokenize(q_norm)
    if not q_tokens:
        return round(score, 4)

    c_tokens = _tokenize(c_norm)
    t_token_set = set(_tokenize(t_norm))
    c_ascii_set = set(_tokenize(c_ascii))
    c_token_counts: dict[str, int] = {}
    for tok in c_tokens:
        c_token_counts[tok] = c_token_counts.get(tok, 0) + 1

    unique_q = list(dict.fromkeys(q_tokens))
    matched = 0
    for tok in unique_q:
        tf = c_token_counts.get(tok, 0)
        if tf > 0:
            matched += 1
            # Diminishing term frequency saturation (BM25 style)
            score += (2.2 * tf) / (tf + 1.2)
        elif _strip_accents(tok) in c_ascii_set:
            matched += 1
            score += 1.1

        if tok in t_token_set:
            score += 1.0

    if matched > 0:
        coverage = matched / len(unique_q)
        score += coverage * 2.5

    # Bigram boost for specific grammar phrases
    if len(q_tokens) >= 2:
        for idx in range(len(q_tokens) - 1):
            bigram = f"{q_tokens[idx]} {q_tokens[idx + 1]}"
            if bigram in c_norm:
                score += 2.0

    return round(score, 4)


class RetrievalService:
    """Retrieve relevant, approved TOEIC document chunks using Hybrid Search (Vector + Lexical RRF).

    The service combines:
    - EmbeddingService for query embeddings.
    - ChromaVectorStore for semantic vector search.
    - SQLAlchemy for authoritative document metadata.
    - Reciprocal Rank Fusion (RRF) blending vector rank with exact-keyword lexical scoring.

    A result is returned only when its document is indexed
    and its usage permission has been granted.
    """

    def __init__(
        self,
        embedding_service: EmbeddingService | None = None,
        vector_store: ChromaVectorStore | None = None,
        candidate_multiplier: int = 5,
        hybrid_rerank: bool = True,
        lexical_weight: float = DEFAULT_LEXICAL_WEIGHT,
    ) -> None:
        if (
            not isinstance(candidate_multiplier, int)
            or isinstance(candidate_multiplier, bool)
            or candidate_multiplier < 1
        ):
            raise ValueError(
                "candidate_multiplier must be a positive integer."
            )

        self.embedding_service = (
            embedding_service or EmbeddingService()
        )
        self.vector_store = (
            vector_store or ChromaVectorStore()
        )
        self.candidate_multiplier = candidate_multiplier
        self.hybrid_rerank = hybrid_rerank
        self.lexical_weight = lexical_weight

    @staticmethod
    def _validate_query(query: str) -> str:
        """Validate and normalize the search query."""

        if not isinstance(query, str):
            raise ValueError("query must be a string.")

        normalized_query = query.strip()

        if not normalized_query:
            raise ValueError("query must not be empty.")

        return normalized_query

    @staticmethod
    def _validate_top_k(top_k: int) -> None:
        """Validate the requested number of results."""

        if (
            not isinstance(top_k, int)
            or isinstance(top_k, bool)
            or top_k <= 0
        ):
            raise ValueError(
                "top_k must be a positive integer."
            )

    @staticmethod
    def _load_approved_chunks(
        db: Session,
        vector_results: list[VectorSearchResult],
    ) -> dict[str, tuple[DocumentChunk, Document]]:
        """Load matching chunks and approved document metadata."""

        vector_ids = [
            result.vector_id
            for result in vector_results
        ]

        if not vector_ids:
            return {}

        statement = (
            select(DocumentChunk, Document)
            .join(
                Document,
                Document.id == DocumentChunk.document_id,
            )
            .where(
                DocumentChunk.vector_id.in_(vector_ids),
                Document.processing_status == "indexed",
                Document.usage_permission_status == "granted",
            )
        )

        rows = db.execute(statement).all()

        return {
            chunk.vector_id: (chunk, document)
            for chunk, document in rows
        }

    def retrieve(
        self,
        db: Session,
        query: str,
        top_k: int = 5,
        document_id: int | None = None,
    ) -> list[RetrievedChunk]:
        """Retrieve the most relevant approved document chunks.

        Combines ChromaDB semantic vector ranking with exact-keyword lexical scoring
        via Reciprocal Rank Fusion (RRF) over the candidate pool.
        """

        normalized_query = self._validate_query(query)
        self._validate_top_k(top_k)

        if document_id is not None:
            if (
                not isinstance(document_id, int)
                or isinstance(document_id, bool)
                or document_id <= 0
            ):
                raise ValueError(
                    "document_id must be a positive integer."
                )

        try:
            query_embeddings = (
                self.embedding_service.embed_queries(
                    [normalized_query]
                )
            )

            if len(query_embeddings) != 1:
                raise RetrievalServiceError(
                    "Embedding service returned an invalid result count."
                )

            query_embedding = query_embeddings[0]

            candidate_k = (
                top_k * self.candidate_multiplier
            )

            vector_results = self.vector_store.search(
                query_embedding=query_embedding,
                top_k=candidate_k,
                document_id=(
                    str(document_id)
                    if document_id is not None
                    else None
                ),
            )

            if not vector_results:
                return []

            approved_chunks = self._load_approved_chunks(
                db=db,
                vector_results=vector_results,
            )

            candidates: list[tuple[int, VectorSearchResult, DocumentChunk, Document, float]] = []
            for vector_rank, vector_result in enumerate(vector_results, start=1):
                matched = approved_chunks.get(vector_result.vector_id)
                if matched is None:
                    continue
                chunk, document = matched
                lex_score = (
                    compute_lexical_score(
                        normalized_query,
                        document.title or "",
                        chunk.content or "",
                    )
                    if self.hybrid_rerank
                    else 0.0
                )
                candidates.append((vector_rank, vector_result, chunk, document, lex_score))

            if not candidates:
                return []

            if self.hybrid_rerank:
                # Assign lexical ranks only to chunks with positive lexical match
                lexical_positive = sorted(
                    [c for c in candidates if c[4] > 0],
                    key=lambda item: (-item[4], item[0]),
                )
                lexical_rank_map = {
                    item[1].vector_id: rank
                    for rank, item in enumerate(lexical_positive, start=1)
                }

                scored_candidates: list[tuple[float, int, VectorSearchResult, DocumentChunk, Document]] = []
                for vector_rank, vector_result, chunk, document, lex_score in candidates:
                    rrf = 1.0 / (DEFAULT_RRF_K + vector_rank)
                    lex_rank = lexical_rank_map.get(vector_result.vector_id)
                    if lex_rank is not None:
                        # Blend RRF rank boost + scaled lexical strength for strong exact-phrase wins
                        rrf += self.lexical_weight / (DEFAULT_RRF_K + lex_rank)
                        rrf += min(lex_score, 12.0) * 0.0005
                    scored_candidates.append(
                        (round(rrf, 6), vector_rank, vector_result, chunk, document)
                    )

                scored_candidates.sort(key=lambda item: (-item[0], item[1]))
            else:
                scored_candidates = [
                    (round(1.0 / (DEFAULT_RRF_K + vr), 6), vr, vres, ch, doc)
                    for vr, vres, ch, doc, _ in candidates
                ]

            retrieved: list[RetrievedChunk] = []
            for hybrid_score, _vr, vector_result, chunk, document in scored_candidates[:top_k]:
                retrieved.append(
                    RetrievedChunk(
                        document_id=document.id,
                        document_title=document.title,
                        original_filename=document.original_filename,
                        chunk_index=chunk.chunk_index,
                        content=chunk.content,
                        page_number=chunk.page_number,
                        source_name=document.source_name,
                        source_reference=document.source_reference,
                        source_license=document.source_license,
                        distance=vector_result.distance,
                        hybrid_score=hybrid_score,
                    )
                )

            return retrieved

        except ValueError:
            raise

        except RetrievalServiceError:
            raise

        except Exception as exc:
            raise RetrievalServiceError(
                "Could not retrieve relevant TOEIC document chunks."
            ) from exc
