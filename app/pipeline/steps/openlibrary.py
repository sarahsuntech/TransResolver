"""Open Library lookup for the original (usually English) book.

Open Library has few Taiwan editions, so this step only checks the original:
author, first publication year, languages and its ISBNs. A title alone often
hits another book of the same name (The Psychology of Money), so when an
earlier step knows the author, the search uses it; without one the result is
marked ambiguous when the top hits disagree on the author.
"""

import httpx

from app.models import JobStatus
from app.pipeline.normalize import strip_edition_note
from app.pipeline.steps import StepContext, StepError, StepOutcome

NAME = "original.openlibrary"
_FIELDS = "key,title,subtitle,author_name,first_publish_year,language,isbn"
_LIMIT = 5
_MAX_ISBNS = 200  # enough to check an ISBN against; some works list thousands


def _known_author(ctx: StepContext) -> str | None:
    for result in ctx.prior.values():
        author = (result or {}).get("original_author")
        if author:
            return author
    return None


def _brief(doc: dict) -> dict:
    return {
        "key": doc.get("key"),
        "title": doc.get("title"),
        "subtitle": doc.get("subtitle"),
        "authors": doc.get("author_name") or [],
        "first_publish_year": doc.get("first_publish_year"),
        "languages": doc.get("language") or [],
        "isbns": (doc.get("isbn") or [])[:_MAX_ISBNS],
    }


def _same_author(wanted: str, authors: list[str]) -> bool:
    w = wanted.casefold()
    return any(w in a.casefold() or a.casefold() in w for a in authors)


class OpenLibraryStep:
    name = NAME

    def __init__(self, client: httpx.Client):
        self.client = client

    def run(self, ctx: StepContext) -> StepOutcome:
        title = strip_edition_note(ctx.row.title_en)
        author = _known_author(ctx)
        params = {"title": title, "limit": _LIMIT, "fields": _FIELDS}
        if author:
            params["author"] = author
        try:
            resp = self.client.get("/search.json", params=params)
        except httpx.HTTPError as e:
            raise StepError(f"Open Library unreachable: {type(e).__name__}") from e
        if resp.status_code == 429 or resp.status_code >= 500:
            raise StepError(f"Open Library answered {resp.status_code}")
        if resp.status_code != 200:
            raise StepError(f"Open Library answered {resp.status_code}")
        try:
            docs = resp.json().get("docs") or []
        except ValueError as e:
            raise StepError("Open Library sent invalid JSON") from e

        query = {"title": title, "author": author}
        if not docs:
            return StepOutcome(JobStatus.NOT_FOUND, {"query": query, "match": None, "candidates": []})
        candidates = [_brief(d) for d in docs]
        if author:
            match = next((c for c in candidates if _same_author(author, c["authors"])), None)
            ambiguous = False
        else:
            match = candidates[0]
            first_authors = {(c["authors"] or [""])[0].casefold() for c in candidates[:3]}
            ambiguous = len(first_authors) > 1
        result = {
            "query": query,
            "match": match,
            "ambiguous": ambiguous,
            "candidates": [{k: c[k] for k in ("key", "title", "authors", "first_publish_year")} for c in candidates],
        }
        return StepOutcome(JobStatus.DONE if match else JobStatus.NOT_FOUND, result)


def make_client(user_agent: str, base_url: str = "https://openlibrary.org", timeout: float = 20.0) -> httpx.Client:
    return httpx.Client(base_url=base_url, headers={"User-Agent": user_agent}, timeout=timeout)
