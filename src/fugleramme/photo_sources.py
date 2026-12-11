"""Licensed bird photos from BirdNET, Wikimedia Commons and iNaturalist."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

log = logging.getLogger(__name__)

TAXONOMY = "https://birdnet.cornell.edu/taxonomy"
INAT = "https://api.inaturalist.org/v1/taxa"
_ALLOWED = re.compile(r"(?:cc0|cc-by(?:-nc)?(?:-sa)?)(?:-\d+\.\d+)?")
COMMONS = "https://commons.wikimedia.org/w/api.php"
_MAX_DOWNLOAD = 24 * 1024 * 1024


class PhotoUnavailable(Exception):
    """A provider failed to answer. Keep the current page and retry."""


@dataclass(frozen=True)
class Photo:
    src: str
    author: str
    licence: str
    source: str

    @property
    def licence_name(self) -> str:
        name = self.licence.upper().replace("CC-", "CC ", 1)
        return re.sub(r"-(\d+\.\d+)$", r" \1", name)

    @property
    def attribution_url(self) -> str:
        # Resolve older catalogue credits as well as newly downloaded iNaturalist photos.
        asset = urlsplit(self.src)
        if asset.hostname in (
            "inaturalist-open-data.s3.amazonaws.com",
            "static.inaturalist.org",
        ) and (match := re.fullmatch(r"/photos/(\d+)/[^/]+", asset.path)):
            return f"https://www.inaturalist.org/photos/{match[1]}"
        return self.source

    @property
    def licence_url(self) -> str | None:
        if self.licence.lower() in ("cc0", "cc0-1.0"):
            return "https://creativecommons.org/publicdomain/zero/1.0/"
        if match := re.fullmatch(r"cc-(by(?:-nc)?(?:-sa)?)(?:-(\d+\.\d+))?", self.licence.lower()):
            version = match[2]
            if not version and urlsplit(self.attribution_url).hostname == "www.inaturalist.org":
                # iNaturalist's Shared::LicenseModule uses 4.0 for these codes.
                version = "4.0"
            if version:
                return f"https://creativecommons.org/licenses/{match[1]}/{version}/"
        return None


def get(url: str) -> bytes:
    if urlsplit(url).scheme != "https":
        raise ValueError(f"Invalid photo URL: {url}")
    request = Request(
        url, headers={"User-Agent": "Fugleramme (+https://github.com/arnegiacomo/fugleramme)"}
    )
    try:
        with urlopen(request, timeout=10) as response:
            data = response.read(_MAX_DOWNLOAD + 1)
    except HTTPError:
        raise
    except (URLError, TimeoutError, HTTPException, ConnectionError) as exc:
        raise PhotoUnavailable(f"Could not reach {urlsplit(url).hostname}") from exc
    if len(data) > _MAX_DOWNLOAD:
        raise PhotoUnavailable(f"Oversized response from {urlsplit(url).hostname}")
    return data


def _record(url: str) -> dict:
    try:
        record = json.loads(get(url))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise PhotoUnavailable(f"Invalid JSON from {urlsplit(url).hostname}") from exc
    if not isinstance(record, dict):
        raise PhotoUnavailable(f"Invalid catalogue record from {urlsplit(url).hostname}")
    return record


def _eligible(licence: str | None) -> bool:
    return licence is not None and _ALLOWED.fullmatch(licence.lower()) is not None


class _PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _commons(name: str) -> Iterator[Photo]:
    # Search the exact taxon's category, then confirm the Commons award on the file.
    params = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "generator": "search",
        "gsrsearch": f'incategory:"{name}" incategory:"Quality images|Featured pictures on Wikimedia Commons" filetype:bitmap',
        "gsrnamespace": "6",
        "gsrlimit": "8",
        "prop": "imageinfo",
        "iiurlwidth": "1280",
        "iiprop": "url|mime|extmetadata",
        "iiextmetadatafilter": "Assessments|LicenseShortName|Attribution|Artist",
    }
    result = _record(f"{COMMONS}?{urlencode(params)}")
    if "error" in result:
        raise PhotoUnavailable(f"Commons API: {result['error']['code']}")
    if "query" not in result:  # Empty generator result.
        return
    ranked = []
    for page in result["query"]["pages"]:
        for info in page.get("imageinfo", []):
            meta = info["extmetadata"]
            awards = meta.get("Assessments", {}).get("value", "").lower().split("|")
            if not {"featured", "quality"}.intersection(awards) or info["mime"] != "image/jpeg":
                continue
            licence = meta.get("LicenseShortName", {}).get("value", "").lower().replace(" ", "-")
            if not _eligible(licence):
                continue
            author = _PlainText()
            author.feed((meta.get("Attribution") or meta.get("Artist") or {}).get("value", ""))
            credit = " ".join("".join(author.parts).split())
            if credit and info.get("thumburl"):
                photo = Photo(info["thumburl"], credit, licence, info["descriptionurl"])
                ranked.append(("featured" not in awards, page["index"], photo))
    for _, _, photo in sorted(ranked, key=lambda row: row[:2]):
        yield photo


def _catalogue(item: dict | None, encoded: str) -> Iterator[Photo]:
    if (
        item
        and _eligible(item.get("license"))
        and item["src"]
        and (item["author"] or item["license"] == "cc0")
    ):
        yield Photo(
            item["src"], item["author"] or "CC0", item["license"], f"{TAXONOMY}/species/{encoded}"
        )


def _inat(name: str, encoded: str, taxon: int | None) -> Iterator[Photo]:
    if not taxon:
        matches = _record(f"{INAT}?q={encoded}&rank=species&is_active=true")["results"]
        taxon = next(
            (row["id"] for row in matches if row["name"].casefold() == name.casefold()), None
        )
        if taxon is None:
            return
    taxa = _record(f"{INAT}/{int(taxon)}")["results"]
    for entry in taxa:
        for item in entry["taxon_photos"]:
            photo = item["photo"]
            if _eligible(photo.get("license_code")) and photo["large_url"]:
                yield Photo(
                    photo["large_url"],
                    photo["attribution_name"] or photo["attribution"],
                    photo["license_code"],
                    f"https://www.inaturalist.org/photos/{int(photo['id'])}",
                )


def candidates(name: str) -> Iterator[Photo | PhotoUnavailable]:
    """Yield candidates in priority order, reporting outages before trying the next source."""
    encoded = quote(name, safe="")
    try:
        record = _record(f"{TAXONOMY}/api/species/{encoded}")
    except HTTPError as exc:
        if exc.code != 404:
            yield PhotoUnavailable(f"BirdNET catalogue returned HTTP {exc.code}")
        record = {}
    except PhotoUnavailable as exc:
        yield exc
        record = {}

    primary = record.get("image")
    # BirdNET can also use an Avicommons image as its main illustration.
    primary_is_avi = (
        primary and urlsplit(primary.get("src") or "").hostname == "static.avicommons.org"
    )
    if not primary_is_avi:
        yield from _catalogue(primary, encoded)
    try:
        yield from _commons(name)
    except (HTTPError, PhotoUnavailable) as exc:
        yield PhotoUnavailable(f"Commons lookup failed: {exc}")
    if primary_is_avi:
        yield from _catalogue(primary, encoded)
    yield from _catalogue(record.get("avicommons_image"), encoded)
    try:
        yield from _inat(name, encoded, record.get("inat_id"))
    except HTTPError as exc:
        if exc.code != 404:
            yield PhotoUnavailable(f"iNaturalist returned HTTP {exc.code}")
