"""PostgreSQL full-text, pgvector, and reciprocal-rank invoice search."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.schemas.contracts import SearchHit, SearchMode, SearchResponse
from backend.app.services.embeddings import Embedder, GeminiEmbedder, to_pgvector
from backend.app.services.results import InvoiceFilters, get_invoice, invoice_filter_sql

RRF_CONSTANT = 60


class SearchUnavailableError(RuntimeError):
    pass


def get_embedder() -> Embedder:
    return GeminiEmbedder()


def search_results(
    session: Session,
    *,
    query: str,
    mode: SearchMode,
    filters: InvoiceFilters,
    page: int,
    page_size: int,
) -> SearchResponse:
    query = query.strip()
    if not query:
        raise ValueError("q must contain non-whitespace characters")
    if filters.date_from and filters.date_to and filters.date_from > filters.date_to:
        raise ValueError("date_from must be on or before date_to")

    if mode == SearchMode.KEYWORD:
        total, rows = _keyword_search(session, query, filters, page, page_size)
    elif mode == SearchMode.SEMANTIC:
        vector = _query_embedding(query)
        total, rows = _semantic_search(session, vector, filters, page, page_size)
    else:
        vector = _query_embedding(query)
        total, rows = _hybrid_search(session, query, vector, filters, page, page_size)

    items: list[SearchHit] = []
    for row in rows:
        invoice = get_invoice(session, row["id"]) if row["kind"] == "invoice" else None
        items.append(
            SearchHit(
                kind=row["kind"],
                id=row["id"],
                document_id=row["document_id"],
                score=float(row["score"]),
                snippet=row["snippet"],
                invoice=invoice,
            )
        )
    return SearchResponse(
        mode=mode,
        page=page,
        page_size=page_size,
        total=total,
        items=items,
    )


def _query_embedding(query: str) -> str:
    if not settings.gemini_api_key:
        raise SearchUnavailableError("GEMINI_API_KEY is required for semantic search")
    vectors = get_embedder().embed([query])
    if len(vectors) != 1:
        raise RuntimeError("embedder returned an unexpected number of vectors")
    vector = to_pgvector(vectors[0])
    if vector is None:
        raise RuntimeError("embedder returned no query vector")
    return vector


def _keyword_ctes(query: str, filters: InvoiceFilters) -> tuple[str, dict[str, object]]:
    invoice_where, parameters = invoice_filter_sql("i", filters)
    page_where: list[str] = []
    page_parameters: dict[str, object] = {}
    if filters.document_id is not None:
        page_where.append("d.id = :document_id")
        page_parameters["document_id"] = filters.document_id
    invoice_only_filters = InvoiceFilters(
        supplier=filters.supplier,
        invoice_number=filters.invoice_number,
        currency=filters.currency,
        status=filters.status,
        needs_review=filters.needs_review,
        date_from=filters.date_from,
        date_to=filters.date_to,
    )
    if any(
        value is not None
        for value in (
            invoice_only_filters.supplier,
            invoice_only_filters.invoice_number,
            invoice_only_filters.currency,
            invoice_only_filters.status,
            invoice_only_filters.needs_review,
            invoice_only_filters.date_from,
            invoice_only_filters.date_to,
        )
    ):
        invoice_only_where, invoice_only_parameters = invoice_filter_sql(
            "fi", invoice_only_filters
        )
        page_where.append(
            "EXISTS (SELECT 1 FROM invoices fi "
            f"WHERE fi.document_id = d.id AND {invoice_only_where})"
        )
        page_parameters.update(invoice_only_parameters)
    page_filter = " AND ".join(page_where) if page_where else "TRUE"
    parameters.update(page_parameters)
    parameters["query"] = query
    ctes = f"""
        WITH search_query AS (
            SELECT plainto_tsquery('simple', :query) AS terms
        ),
        invoice_hits AS (
            SELECT 'invoice'::text AS kind, i.id, i.document_id,
                   ts_rank_cd(i.tsv, search_query.terms)::double precision AS score,
                   left(i.search_text, 240) AS snippet
            FROM invoices i CROSS JOIN search_query
            WHERE i.tsv @@ search_query.terms AND ({invoice_where})
        ),
        best_pages AS (
            SELECT DISTINCT ON (p.document_id)
                   p.document_id, left(p.text, 240) AS snippet,
                   ts_rank_cd(p.tsv, search_query.terms)::double precision AS score,
                   p.page_number
            FROM document_pages p
            JOIN documents d ON d.id = p.document_id
            CROSS JOIN search_query
            WHERE p.tsv @@ search_query.terms AND ({page_filter})
            ORDER BY p.document_id, ts_rank_cd(p.tsv, search_query.terms) DESC,
                     p.page_number
        ),
        document_hits AS (
            SELECT 'document'::text AS kind, document_id AS id, document_id,
                   score, snippet
            FROM best_pages
        ),
        keyword_hits AS (
            SELECT * FROM invoice_hits
            UNION ALL
            SELECT * FROM document_hits
        )
    """
    return ctes, parameters


def _keyword_search(
    session: Session,
    query: str,
    filters: InvoiceFilters,
    page: int,
    page_size: int,
) -> tuple[int, list[dict]]:
    ctes, parameters = _keyword_ctes(query, filters)
    total = session.execute(
        text(ctes + " SELECT count(*) FROM keyword_hits"),
        parameters,
    ).scalar_one()
    rows = session.execute(
        text(
            ctes
            + " SELECT kind, id, document_id, score, snippet FROM keyword_hits "
            "ORDER BY score DESC, kind, id LIMIT :limit OFFSET :offset"
        ),
        {**parameters, "limit": page_size, "offset": (page - 1) * page_size},
    ).mappings().all()
    return total, [dict(row) for row in rows]


def _semantic_search(
    session: Session,
    vector: str,
    filters: InvoiceFilters,
    page: int,
    page_size: int,
) -> tuple[int, list[dict]]:
    where, parameters = invoice_filter_sql("i", filters)
    parameters["vector"] = vector
    total = session.execute(
        text(
            "SELECT count(*) FROM invoices i "
            f"WHERE i.embedding IS NOT NULL AND ({where})"
        ),
        parameters,
    ).scalar_one()
    rows = session.execute(
        text(
            "SELECT 'invoice'::text AS kind, i.id, i.document_id, "
            "1 - (i.embedding <=> CAST(:vector AS vector)) AS score, "
            "left(i.search_text, 240) AS snippet "
            "FROM invoices i "
            f"WHERE i.embedding IS NOT NULL AND ({where}) "
            "ORDER BY i.embedding <=> CAST(:vector AS vector), i.id "
            "LIMIT :limit OFFSET :offset"
        ),
        {
            **parameters,
            "limit": page_size,
            "offset": (page - 1) * page_size,
        },
    ).mappings().all()
    return total, [dict(row) for row in rows]


def _hybrid_search(
    session: Session,
    query: str,
    vector: str,
    filters: InvoiceFilters,
    page: int,
    page_size: int,
) -> tuple[int, list[dict]]:
    keyword_ctes, parameters = _keyword_ctes(query, filters)
    invoice_where, invoice_parameters = invoice_filter_sql("i", filters)
    parameters.update(invoice_parameters)
    parameters["vector"] = vector
    combined_ctes = keyword_ctes + f"""
        ,
        keyword_ranked AS (
            SELECT kind, id, document_id, snippet,
                   row_number() OVER (ORDER BY score DESC, kind, id) AS rank
            FROM keyword_hits
        ),
        semantic_ranked AS (
            SELECT 'invoice'::text AS kind, i.id, i.document_id,
                   row_number() OVER (
                       ORDER BY i.embedding <=> CAST(:vector AS vector), i.id
                   ) AS rank
            FROM invoices i
            WHERE i.embedding IS NOT NULL AND ({invoice_where})
        ),
        fused AS (
            SELECT kind, id, document_id, snippet,
                   1.0 / ({RRF_CONSTANT} + rank) AS contribution
            FROM keyword_ranked
            UNION ALL
            SELECT kind, id, document_id, NULL::text AS snippet,
                   1.0 / ({RRF_CONSTANT} + rank) AS contribution
            FROM semantic_ranked
        ),
        hybrid_hits AS (
            SELECT kind, id, document_id, max(snippet) AS snippet,
                   sum(contribution)::double precision AS score
            FROM fused
            GROUP BY kind, id, document_id
        )
    """
    total = session.execute(
        text(combined_ctes + " SELECT count(*) FROM hybrid_hits"),
        parameters,
    ).scalar_one()
    rows = session.execute(
        text(
            combined_ctes
            + " SELECT kind, id, document_id, score, snippet FROM hybrid_hits "
            "ORDER BY score DESC, kind, id LIMIT :limit OFFSET :offset"
        ),
        {
            **parameters,
            "limit": page_size,
            "offset": (page - 1) * page_size,
        },
    ).mappings().all()
    return total, [dict(row) for row in rows]
