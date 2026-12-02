import re

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse

from app.core.rate_limit import DEFAULT_RATE_LIMIT, PUBLIC_GLOBAL_RATE_LIMIT, PUBLIC_IP_RATE_LIMIT, client_ip, limiter
from app.core.security import require_supabase_user
from app.models.auth import AuthUser
from app.models.legal import LegalArticleResponse
from app.services.legal_service import get_dieu_full_text

router = APIRouter(prefix="/api/legal", tags=["legal"])
# Anonymous, read-only lookup for the landing page's "Tra nhanh một điều luật" box. Statute text is
# public, so no auth; it returns exactly what the authenticated route above returns for one Điều of
# BLTTHS or BLHS and nothing else. 0 LLM calls: a payload-filtered Qdrant scroll only.
public_router = APIRouter(prefix="/api/public/legal", tags=["legal"])

# The two statutes the landing page offers, by short code. Values are the corpus law_version strings
# (ingestion/document_registry.py); any other document is not reachable through the public route.
PUBLIC_LAW_VERSIONS: dict[str, str] = {
    "bltths": "BLTTHS 2015 (số 101/2015/QH13, sửa đổi bổ sung 2021)",
    "blhs": "BLHS - Văn bản hợp nhất năm 2025",
}
# 1-3 digits without a leading zero, optional lowercase letter suffix (Điều 217a BLHS, 506a BLTTHS).
_PUBLIC_DIEU_PATTERN = re.compile(r"[1-9]\d{0,2}[a-z]?")


def _public_error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}})


@router.get("/articles/{dieu_number}", response_model=LegalArticleResponse)
@limiter.limit(DEFAULT_RATE_LIMIT)
async def get_legal_article(
    dieu_number: str,
    request: Request,
    law_version: str = Query(..., description="Disambiguates dieu_number across documents that share it"),
    current_user: AuthUser = Depends(require_supabase_user),
) -> LegalArticleResponse:
    """Feature nhỏ - Xem toàn văn Điều luật từ citation pill (see requirements.md). law_version
    is required, not optional: the corpus has multiple documents (BLTTHS/BLHS/Nghi dinh 250/2
    Thong tu lien tich) that reuse the same dieu_number, so dieu_number alone can't identify one
    article - see LAW_NAME_TO_SOURCE_DOCUMENT in rag_service.py for the same recurring issue."""
    qdrant_client = request.app.state.qdrant_client
    article = get_dieu_full_text(qdrant_client, request.app.state.settings.qdrant_collection, dieu_number, law_version)
    if article is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Article not found")
    return LegalArticleResponse(**article)


@public_router.get("/articles/{dieu_number}", response_model=LegalArticleResponse)
@limiter.limit(PUBLIC_GLOBAL_RATE_LIMIT, key_func=lambda: "public-legal")
@limiter.limit(PUBLIC_IP_RATE_LIMIT, key_func=client_ip)
async def get_public_legal_article(
    dieu_number: str,
    request: Request,
    code: str = Query("", max_length=16),
) -> LegalArticleResponse | JSONResponse:
    """Strict parse before any I/O: a malformed number or an unknown code is a 422, an article the
    corpus does not have is a 404 - both with a stable error code the landing page can show."""
    law_version = PUBLIC_LAW_VERSIONS.get(code)
    if law_version is None or not _PUBLIC_DIEU_PATTERN.fullmatch(dieu_number):
        return _public_error(422, "invalid_article_reference", "Expected a numeric dieu_number (e.g. 173, 217a) and code=bltths or code=blhs.")
    article = get_dieu_full_text(
        request.app.state.qdrant_client, request.app.state.settings.qdrant_collection, dieu_number, law_version
    )
    if article is None:
        return _public_error(404, "article_not_found", "Article not found")
    return LegalArticleResponse(**article)
