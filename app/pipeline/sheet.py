"""Download the public sheet's tabs and enforce its data contract.

Anything unexpected (a tab that fails to download, a missing column, an error
value such as #REF!, a duplicate id, an unknown 停用 value) raises
SheetContractError, and the whole sync stops without writing rows.
"""

import csv
import io
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

REQUIRED_COLUMNS = ("id", "英文書名", "繁中書名", "停用")
# Values Google Sheets shows when a formula breaks or is still loading.
ERROR_VALUES = ("#REF!", "#N/A", "#VALUE!", "#ERROR!", "#NAME?", "#DIV/0!", "#NULL!", "#NUM!")
LOADING_VALUES = ("Loading...", "載入中")


class SheetContractError(Exception):
    """The sheet is not in the shape we expect; nothing may be written."""


@dataclass(frozen=True)
class SheetRowData:
    sheet_id: str
    tab: str
    position: int
    title_en: str
    title_zh: str | None
    disabled: bool


@dataclass
class Snapshot:
    rows: list[SheetRowData] = field(default_factory=list)
    raw: dict[str, str] = field(default_factory=dict)  # tab → CSV text as downloaded


def tab_name(url: str, index: int) -> str:
    """The tab's gid from its export URL, else its position in SHEET_CSV_URLS."""
    query = urllib.parse.urlparse(url).query
    gid = urllib.parse.parse_qs(query).get("gid", [None])[0]
    return gid if gid is not None else str(index)


def _parse_disabled(value: str, where: str) -> bool:
    v = value.strip().upper()
    if v in ("TRUE", "FALSE", ""):
        return v == "TRUE"
    raise SheetContractError(f"{where}: 停用 must be TRUE or FALSE, got {value!r}")


def parse_tab(tab: str, text: str) -> list[SheetRowData]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        raise SheetContractError(f"tab {tab}: missing columns {missing}")
    rows: list[SheetRowData] = []
    for position, r in enumerate(reader, start=1):
        cells = [(r.get(c) or "").strip() for c in REQUIRED_COLUMNS]
        where = f"tab {tab} row {position + 1}"
        for cell in cells:
            if any(e in cell for e in ERROR_VALUES) or cell in LOADING_VALUES:
                raise SheetContractError(f"{where}: error value {cell!r}")
        sheet_id, title_en, title_zh, disabled = cells
        if not any(cells[:3]):
            continue  # a blank row
        if not sheet_id:
            raise SheetContractError(f"{where}: missing id")
        if not title_en:
            raise SheetContractError(f"{where} ({sheet_id}): missing 英文書名")
        rows.append(SheetRowData(
            sheet_id=sheet_id, tab=tab, position=position, title_en=title_en,
            title_zh=title_zh or None, disabled=_parse_disabled(disabled, where),
        ))
    if not rows:
        raise SheetContractError(f"tab {tab}: no rows")
    return rows


def http_fetch(user_agent: str, timeout: float = 30.0) -> Callable[[str], str]:
    def fetch(url: str) -> str:
        resp = httpx.get(url, headers={"User-Agent": user_agent}, timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
        if "text/html" in resp.headers.get("content-type", ""):
            # A private or unpublished sheet answers with a sign-in page, not CSV.
            raise SheetContractError(f"{url.split('?')[0]}: got a web page, not CSV (is the sheet public?)")
        return resp.content.decode("utf-8")
    return fetch


def fetch_snapshot(urls: list[str], fetch: Callable[[str], str]) -> Snapshot:
    """Download and check every tab; raises SheetContractError with the raw text read so far."""
    if not urls:
        raise SheetContractError("SHEET_CSV_URLS is empty")
    snap = Snapshot()
    try:
        for i, url in enumerate(urls):
            tab = tab_name(url, i)
            try:
                text = fetch(url)
            except SheetContractError:
                raise
            except Exception as e:  # network, HTTP status, decoding
                raise SheetContractError(f"tab {tab}: download failed ({type(e).__name__}: {e})") from e
            snap.raw[tab] = text
            snap.rows.extend(parse_tab(tab, text))
        seen: dict[str, str] = {}
        for row in snap.rows:
            if row.sheet_id in seen:
                raise SheetContractError(f"duplicate id {row.sheet_id} (tabs {seen[row.sheet_id]} and {row.tab})")
            seen[row.sheet_id] = row.tab
    except SheetContractError as e:
        e.raw = snap.raw  # keep what was downloaded for the sync_run record
        raise
    return snap
