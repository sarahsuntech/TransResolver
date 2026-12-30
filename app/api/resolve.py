from fastapi import APIRouter, Depends, Query
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.core.database import get_session
from app.models import Edition, Work
from app.schemas.resolve import ResolveResponse

router = APIRouter()


def _is_cjk(text: str) -> bool:
    """True when text contains CJK unified ideographs (Chinese/Japanese kanji)."""
    return any("一" <= c <= "鿿" for c in text)


# Chinese author names mix several "middle dots" (詹姆斯‧克利爾, 安托萬·德·聖-埃克蘇佩里,
# 岸見一郎・古賀史健, 卡爾．紐波特) and users type whichever their keyboard gives.
# Names are compared with these characters and spaces removed.
_NAME_SEPARATORS = "‧·・．. 　"


def _strip_separators(text: str) -> str:
    return "".join(c for c in text if c not in _NAME_SEPARATORS)


def _author_matches(column, query: str):
    """SQL condition: column contains query, ignoring name separators."""
    stripped = column
    for sep in _NAME_SEPARATORS:
        stripped = func.replace(stripped, sep, "")
    return stripped.like(f"%{_strip_separators(query)}%")


def _zh_author_work_ids(query: str):
    """Subquery: ids of Works that have a zh-TW Edition by this Chinese author."""
    return select(Edition.work_id).where(
        Edition.language == "zh-TW", _author_matches(Edition.author, query)
    )


def _editions_response(session: Session, works) -> ResolveResponse:
    """The first Work's details plus every zh-TW edition of the given Works."""
    zh_eds: list[dict] = []
    for w in works:
        eds = session.exec(
            select(Edition).where(
                Edition.work_id == w.id,
                Edition.language == "zh-TW",
            )
        ).all()
        zh_eds.extend(
            {
                "title": e.title, "author": e.author, "isbn": e.isbn,
                "booktw_url": e.booktw_url,
                # An author search can span several originals, so each edition
                # says which original it translates.
                "original_title": w.original_title,
            }
            for e in eds
        )
    primary = works[0]
    return ResolveResponse(
        status="resolved",
        original_title=primary.original_title,
        original_author=primary.original_author,
        original_language=primary.original_language,
        original_isbn=primary.original_isbn,
        cover_url=_ol_cover(primary.original_isbn),
        amazon_url=primary.amazon_url,
        zh_editions=zh_eds or None,
    )


def _ol_cover(isbn: str | None) -> str | None:
    if not isbn:
        return None
    clean = isbn.replace("-", "").replace(" ", "")
    return f"https://covers.openlibrary.org/b/isbn/{clean}-L.jpg"


@router.get("/resolve", response_model=ResolveResponse)
def resolve_title(
    title: str = Query(default="", description="書名（中文或原文皆可）"),
    author: str = Query(default="", description="作者（選填，中英文皆可）"),
    session: Session = Depends(get_session),
) -> ResolveResponse:
    """Resolve between a zh-TW edition and its original Work — bidirectionally.

    Forward  (CJK title):   zh-TW title → original Work
    Reverse  (Latin title): original title / author name → zh-TW editions
    Author-only:            author name alone → all zh-TW editions by that author
    Chinese author:         zh-TW author name (title or author box) → their editions

    Only books in the database are returned; anything else is no_match.
    """
    title = title.strip()
    author_q = author.strip()

    if not title and not author_q:
        return ResolveResponse(status="no_match")

    # --- Reverse / author-only path (non-CJK or empty title) ---
    if not title or not _is_cjk(title):
        stmt = select(Work)
        if title:
            stmt = stmt.where(Work.original_title.ilike(f"%{title}%"))
        if author_q:
            if _is_cjk(author_q):
                stmt = stmt.where(col(Work.id).in_(_zh_author_work_ids(author_q)))
            else:
                stmt = stmt.where(Work.original_author.ilike(f"%{author_q}%"))
        works = session.exec(stmt).all()

        # Fallback: treat title as author name (e.g. "James Clear" typed in title box)
        if not works and title and not author_q:
            works = session.exec(
                select(Work).where(Work.original_author.ilike(f"%{title}%"))
            ).all()

        if works:
            return _editions_response(session, works)
        return ResolveResponse(status="no_match")

    # --- Forward path: CJK title → linked Edition → original Work ---
    work = session.exec(
        select(Work).join(Edition).where(Edition.title.like(f"%{title}%"))
    ).first()
    if work is None:
        # Fallback: treat the Chinese text as a zh-TW author name (e.g. 葛文德).
        works = session.exec(
            select(Work).where(col(Work.id).in_(_zh_author_work_ids(title)))
        ).all()
        if works:
            return _editions_response(session, works)
        return ResolveResponse(status="no_match")

    return ResolveResponse(
        status="resolved",
        original_title=work.original_title,
        original_author=work.original_author,
        original_language=work.original_language,
        original_isbn=work.original_isbn,
        cover_url=_ol_cover(work.original_isbn),
        amazon_url=work.amazon_url,
    )
