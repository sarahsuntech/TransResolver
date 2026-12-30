"""Open Library step, against a fake Open Library."""

import httpx
import pytest

from app.models import JobStatus, SheetRow
from app.pipeline.steps import StepContext, StepError
from app.pipeline.steps.openlibrary import OpenLibraryStep

PSYCH_DOCS = [
    {"key": "/works/OL1W", "title": "The psychology of money", "author_name": ["Henry Clay Lindgren"],
     "first_publish_year": 1991, "language": ["eng"], "isbn": ["0471000000"]},
    {"key": "/works/OL2W", "title": "The Psychology of Money", "author_name": ["Morgan Housel"],
     "first_publish_year": 2020, "language": ["eng"], "isbn": ["9780857197689"]},
]


def step_answering(handler):
    return OpenLibraryStep(httpx.Client(base_url="https://ol.test", transport=httpx.MockTransport(handler)))


def ctx(title, prior=None):
    return StepContext(row=SheetRow(sheet_id="N001", tab="0", position=1, title_en=title, content_hash="h"),
                       prior=prior or {})


def docs_answer(docs, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(dict(request.url.params))
        return httpx.Response(200, json={"docs": docs})
    return handler


def test_uses_the_known_author_and_picks_that_book():
    seen = []
    out = step_answering(docs_answer(PSYCH_DOCS, seen)).run(
        ctx("The Psychology of Money", {"original.gemini": {"original_author": "Morgan Housel"}}))
    assert seen[0]["author"] == "Morgan Housel"
    assert out.status == JobStatus.DONE
    assert out.result["match"]["authors"] == ["Morgan Housel"] and not out.result["ambiguous"]
    assert "9780857197689" in out.result["match"]["isbns"]


def test_without_an_author_disagreeing_hits_are_ambiguous():
    out = step_answering(docs_answer(PSYCH_DOCS)).run(ctx("The Psychology of Money"))
    assert out.status == JobStatus.DONE and out.result["ambiguous"]


def test_known_author_not_among_hits_is_not_found():
    out = step_answering(docs_answer(PSYCH_DOCS)).run(
        ctx("The Psychology of Money", {"x": {"original_author": "Someone Else"}}))
    assert out.status == JobStatus.NOT_FOUND


def test_no_hits_is_not_found():
    assert step_answering(docs_answer([])).run(ctx("Nothing")).status == JobStatus.NOT_FOUND


def test_edition_note_is_left_out_of_the_query():
    seen = []
    step_answering(docs_answer([], seen)).run(ctx("Becoming（青少年版）"))
    assert seen[0]["title"] == "Becoming"


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(429),
    lambda r: httpx.Response(503),
    lambda r: httpx.Response(200, content=b"not json"),
])
def test_bad_answers_are_retryable_errors(handler):
    with pytest.raises(StepError):
        step_answering(handler).run(ctx("A"))


def test_network_error_is_retryable():
    def handler(request):
        raise httpx.ConnectError("down")
    with pytest.raises(StepError, match="unreachable"):
        step_answering(handler).run(ctx("A"))
