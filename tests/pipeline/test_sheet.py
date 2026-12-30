"""The sheet's data contract: anything unexpected stops the sync."""

import httpx
import pytest

from app.pipeline.normalize import content_hash, strip_edition_note
from app.pipeline.sheet import SheetContractError, fetch_snapshot, http_fetch, parse_tab, tab_name
from tests.pipeline.conftest import csv_text

URL0 = "https://example.test/export?format=csv&gid=0"
URL1 = "https://example.test/export?format=csv&gid=1001"


def test_parses_rows_in_order():
    rows = parse_tab("0", csv_text(("N001", "Atomic Habits", "原子習慣", "FALSE"), ("N002", "Fish!", "", "TRUE")))
    assert [(r.sheet_id, r.position, r.title_zh, r.disabled) for r in rows] == [
        ("N001", 1, "原子習慣", False), ("N002", 2, None, True),
    ]


def test_skips_blank_rows_and_strips_bom():
    text = "\ufeff" + csv_text(("N001", "A", "甲", "FALSE"), ("", "", "", ""), ("N002", "B", "乙", ""))
    assert [r.sheet_id for r in parse_tab("0", text)] == ["N001", "N002"]


@pytest.mark.parametrize("text, message", [
    ("id,英文書名,停用\nN001,A,FALSE\n", "missing columns"),
    (csv_text(("N001", "A", "#REF!", "FALSE")), "error value"),
    (csv_text(("N001", "#N/A", "甲", "FALSE")), "error value"),
    (csv_text(("N001", "Loading...", "甲", "FALSE")), "error value"),
    (csv_text(("N001", "A", "甲", "maybe")), "停用"),
    (csv_text(("", "A", "甲", "FALSE")), "missing id"),
    (csv_text(("N001", "", "甲", "FALSE")), "missing 英文書名"),
    (csv_text(), "no rows"),
])
def test_contract_violations_stop(text, message):
    with pytest.raises(SheetContractError, match=message):
        parse_tab("0", text)


def test_duplicate_id_across_tabs_stops():
    pages = {URL0: csv_text(("N001", "A", "甲", "FALSE")), URL1: csv_text(("N001", "B", "乙", "FALSE"))}
    with pytest.raises(SheetContractError, match="duplicate id N001"):
        fetch_snapshot([URL0, URL1], pages.__getitem__)


def test_one_tab_failing_stops_and_keeps_what_was_read():
    def fetch(url):
        if url == URL1:
            raise httpx.ConnectError("down")
        return csv_text(("N001", "A", "甲", "FALSE"))
    with pytest.raises(SheetContractError, match="tab 1001: download failed") as e:
        fetch_snapshot([URL0, URL1], fetch)
    assert set(e.value.raw) == {"0"}


def test_no_urls_stops():
    with pytest.raises(SheetContractError, match="SHEET_CSV_URLS is empty"):
        fetch_snapshot([], lambda u: "")


def test_sign_in_page_instead_of_csv_stops(monkeypatch):
    def fake_get(url, **kw):
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text="<html>",
                              request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", fake_get)
    with pytest.raises(SheetContractError, match="not CSV"):
        http_fetch("test")(URL0)


def test_tab_name_is_the_gid():
    assert tab_name(URL1, 5) == "1001"
    assert tab_name("https://example.test/a.csv", 2) == "2"


def test_fingerprint_ignores_spacing_width_and_dot_style():
    assert content_hash("Atomic  Habits ", "詹姆斯‧克利爾") == content_hash("Atomic Habits", "詹姆斯・克利爾")
    assert content_hash("ＡＢＣ", None) == content_hash("ABC", "")
    assert content_hash("Atomic Habits", "原子習慣") != content_hash("Atomic Habits", "原子習慣2")


def test_strip_edition_note():
    assert strip_edition_note("Becoming（青少年版）") == "Becoming"
    assert strip_edition_note("Sapiens: A Graphic History（卷1＋2）") == "Sapiens: A Graphic History"
