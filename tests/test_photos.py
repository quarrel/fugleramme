"""Provider order, per-photo licensing and the persistent photo cache."""

import io
import json
import os
from urllib.error import HTTPError

import numpy as np
import pytest
from PIL import Image

from fugleramme import photo_sources, photos
from fugleramme.render.collage import render_collage

BIRD = "Corvus mellori"
RECORD = photo_sources.TAXONOMY + "/api/species/Corvus%20mellori"
TAXON = photo_sources.INAT + "/8042"


def picture():
    data = io.BytesIO()
    Image.new("RGB", (80, 50), "green").save(data, "JPEG")
    return data.getvalue()


def catalogue(licence, author, url):
    return {"license": licence, "author": author, "src": url}


def taxon_photo(id_, licence):
    return {
        "photo": {
            "license_code": licence,
            "attribution_name": "Sample McName",
            "id": id_,
            "large_url": f"https://example.org/{id_}.jpg",
        }
    }


def serve(monkeypatch, responses):
    calls = []

    def get(url):
        calls.append(url)
        value = responses[url]
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, bytes) else json.dumps(value).encode()

    monkeypatch.setattr(photo_sources, "get", get)
    monkeypatch.setattr(photo_sources, "_commons", lambda name: iter(()))
    return calls


@pytest.mark.parametrize(
    ("licence", "preferred"),
    [
        ("cc-by-nc-sa", True),
        ("© Macaulay Library", False),
        (None, False),
        ("cc-by-nd", False),
        ("all rights reserved", False),
    ],
)
def test_only_a_reusable_catalogue_photo_takes_priority(tmp_path, monkeypatch, licence, preferred):
    a, b = "https://example.org/main.jpg", "https://example.org/alternative.jpg"
    chosen = a if preferred else b
    calls = serve(
        monkeypatch,
        {
            RECORD: {
                "image": catalogue(licence, "McKay", a),
                "avicommons_image": catalogue("cc0", "Other Photographer", b),
            },
            chosen: picture(),
        },
    )
    photo = photos.find_or_none(tmp_path, BIRD)
    assert photo.src == chosen
    assert photo.author == ("McKay" if preferred else "Other Photographer")
    assert photos.find_or_none(tmp_path, BIRD) == photo
    assert calls == [RECORD, chosen]
    with Image.open(photos.image_path(tmp_path, photo)) as image:
        assert image.size == (80, 50)


def test_deleted_image_falls_through_to_first_eligible_taxon_photo(tmp_path, monkeypatch):
    gone = "https://example.org/gone"
    chosen = "https://example.org/2.jpg"
    calls = serve(
        monkeypatch,
        {
            RECORD: {"image": catalogue("cc-by", "A", gone), "inat_id": 8042},
            gone: HTTPError(gone, 404, "gone", {}, None),
            TAXON: {
                "results": [
                    {
                        "taxon_photos": [
                            taxon_photo(1, None),
                            taxon_photo(2, "cc-by-nc"),
                            taxon_photo(3, "cc0"),
                        ]
                    }
                ]
            },
            chosen: picture(),
        },
    )
    photo = photos.find_or_none(tmp_path, BIRD)
    assert calls == [RECORD, gone, TAXON, chosen]
    assert photo.licence_name == "CC BY-NC"
    assert photo.licence_url == "https://creativecommons.org/licenses/by-nc/4.0/"
    assert photo.source == "https://www.inaturalist.org/photos/2"


def test_cached_catalogue_photo_links_to_its_own_attribution():
    photo = photo_sources.Photo(
        "https://inaturalist-open-data.s3.amazonaws.com/photos/123/large.jpeg",
        "Photographer",
        "cc-by-sa",
        photo_sources.TAXONOMY + "/species/Corvus%20mellori",
    )
    assert photo.attribution_url == "https://www.inaturalist.org/photos/123"
    assert photo.licence_url == "https://creativecommons.org/licenses/by-sa/4.0/"


def test_a_catalogue_outage_is_retried_and_a_known_miss_expires(tmp_path, monkeypatch):
    responses = {
        RECORD: HTTPError(RECORD, 503, "unavailable", {}, None),
        photo_sources.INAT + "?q=Corvus%20mellori&rank=species&is_active=true": {"results": []},
    }
    calls = serve(monkeypatch, responses)
    with pytest.raises(photos.PhotoUnavailable):
        photos.find_or_none(tmp_path, BIRD)
    responses[RECORD] = {"inat_id": 8042}
    responses[TAXON] = {"results": [{"taxon_photos": []}]}
    assert photos.find_or_none(tmp_path, BIRD) is None
    assert photos.find_or_none(tmp_path, BIRD) is None
    assert calls[-2:] == [RECORD, TAXON]
    assert calls.count(TAXON) == 1
    os.utime(next(tmp_path.glob("*.json")), (0, 0))
    assert photos.find_or_none(tmp_path, BIRD) is None
    assert calls[-2:] == [RECORD, TAXON]


@pytest.mark.parametrize("layout", ["grid", "spiral", "voids"])
def test_eighteen_whole_photos_around_the_spotlight(tmp_path, layout):
    entries = []
    for i in range(19):
        path = tmp_path / f"{i}.photo"
        size = (120, 80) if i % 2 == 0 else (80, 120)
        Image.new("RGB", size, (i + 1, 40, 90)).save(path, "PNG")
        entries.append((f"Bird {i}", path))
    page = render_collage(entries, (960, 540), layout=layout, spotlight="Bird 0", textured=False)
    pixels = np.asarray(page)
    boxes = []
    for i, _ in enumerate(entries):
        ys, xs = np.where(np.all(pixels == (i + 1, 40, 90), axis=2))
        assert len(xs), f"Missing bird {i}"
        x, y = xs.min(), ys.min()
        w, h = xs.max() - x + 1, ys.max() - y + 1
        assert w / h == pytest.approx(1.5 if i % 2 == 0 else 2 / 3, abs=0.04)
        assert tuple(pixels[y, x]) != (i + 1, 40, 90)
        if layout != "grid":
            for left, top, right, bottom in boxes:
                assert max(left - (x + w), x - right, top - (y + h), y - bottom) >= 12
            boxes.append((x, y, x + w, y + h))
        if i == 0:
            assert abs(x + w / 2 - 480) < 4
            assert abs(y + h / 2 - 270) < 4
            assert w > 240


def test_cold_lookup_does_not_block_a_cached_bird_and_is_deduplicated(tmp_path, monkeypatch):
    from threading import Event

    photo = photos.Photo("https://example.org/bird.jpg", "Author", "cc-by", "source")
    monkeypatch.setattr(photo_sources, "get", lambda url: picture())
    monkeypatch.setattr(photo_sources, "candidates", lambda name: iter([photo]))
    assert photos.find_or_none(tmp_path, "Resident") == photo
    called, release = Event(), Event()
    attempts = []

    def slow(name):
        attempts.append(name)
        called.set()
        assert release.wait(3)
        raise photos.PhotoUnavailable("offline")

    monkeypatch.setattr(photo_sources, "candidates", slow)
    try:
        with pytest.raises(photos.Pending):
            photos.find_or_none(tmp_path, "New arrival", background=True)
        assert called.wait(1)
        assert photos.find_or_none(tmp_path, "Resident", background=True) == photo
        with pytest.raises(photos.Pending):
            photos.find_or_none(tmp_path, "New arrival", background=True)
    finally:
        release.set()
        photos._jobs.join()
    with pytest.raises(photos.Pending):
        photos.find_or_none(tmp_path, "New arrival", background=True)
    photos._jobs.join()
    assert attempts == ["New arrival"]


def test_bad_metadata_and_image_are_repaired_from_the_provider(tmp_path, monkeypatch):
    photo = photos.Photo("https://example.org/bird.jpg", "Author", "cc-by", "source")
    monkeypatch.setattr(photo_sources, "get", lambda url: picture())
    monkeypatch.setattr(photo_sources, "candidates", lambda name: iter([photo]))
    for _ in range(2):
        assert photos.find_or_none(tmp_path, BIRD) == photo
        path = photos.image_path(tmp_path, photo)
        with Image.open(path) as im:
            im.load()
        path.write_bytes(b"truncated")
        next(tmp_path.glob("*.json")).write_bytes(b"bad json")


def test_rejects_too_many_pixels_before_decoding(tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "_MAX_PIXELS", 3500)
    monkeypatch.setattr(photo_sources, "get", lambda url: picture())
    with pytest.raises(photos.BadImage):
        photos._download(tmp_path, photos.Photo("https://example.org/bird", "A", "cc0", "source"))
    assert not list(tmp_path.iterdir())


def test_commons_verifies_award_licence_and_credit_before_avicommons(monkeypatch):
    def page(index, award, licence):
        return {
            "index": index,
            "imageinfo": [
                {
                    "mime": "image/jpeg",
                    "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{index}.jpg",
                    "thumburl": f"https://example.org/{index}.jpg",
                    "extmetadata": {
                        "Assessments": {"value": award},
                        "LicenseShortName": {"value": licence},
                        "Artist": {"value": "<a href='/user'>Someone</a> &amp; Co."},
                    },
                }
            ],
        }

    avi = "https://static.avicommons.org/1.jpg"

    def get(url):
        if url == RECORD:
            return json.dumps({"image": catalogue("cc0", "A", avi), "inat_id": 8042}).encode()
        if url.startswith(photo_sources.COMMONS):
            return json.dumps(
                {
                    "query": {
                        "pages": [
                            page(1, "valued", "CC BY 4.0"),
                            page(2, "quality", "CC BY-ND 4.0"),
                            page(3, "quality", "CC BY 4.0"),
                            page(4, "featured|poty", "CC BY-SA 4.0"),
                        ]
                    }
                }
            ).encode()
        assert url == TAXON
        return b'{"results":[]}'

    monkeypatch.setattr(photo_sources, "get", get)
    candidates = list(photo_sources.candidates(BIRD))
    assert [p.src for p in candidates] == [
        "https://example.org/4.jpg",
        "https://example.org/3.jpg",
        avi,
    ]
    assert candidates[0].author == "Someone & Co."
    assert candidates[0].licence == "cc-by-sa-4.0"


def test_existing_avicommons_choice_stays_visible_until_upgraded(tmp_path, monkeypatch):
    from dataclasses import asdict
    from hashlib import sha256

    avi = photos.Photo("https://static.avicommons.org/old.jpg", "Original", "cc0", "source")
    new = photos.Photo("https://example.org/new.jpg", "New", "cc-by", "file")
    monkeypatch.setattr(photo_sources, "get", lambda url: picture())
    photos._download(tmp_path, avi)
    path = tmp_path / (sha256(BIRD.encode()).hexdigest() + ".json")
    path.write_text(json.dumps(asdict(avi)))
    monkeypatch.setattr(photo_sources, "candidates", lambda name: iter([new]))
    assert photos.find_or_none(tmp_path, BIRD, background=True) == avi
    photos._jobs.join()
    assert photos.find_or_none(tmp_path, BIRD, background=True) == new


def test_budget_evicts_least_recently_used_shared_photo_after_render(tmp_path, monkeypatch):
    from hashlib import sha256

    def choice(name):
        src = "https://example.org/" + ("B" if name == "Alias" else name)
        return photos.Photo(src, "A", "cc-by", src)

    monkeypatch.setattr(photo_sources, "candidates", lambda name: iter([choice(name)]))
    monkeypatch.setattr(photo_sources, "get", lambda url: picture())
    for name in ("A", "B", "Alias"):
        photos.find_or_none(tmp_path, name)
    photos.find_or_none(tmp_path, "A")  # Touch A after B and its alias.
    budget = sum(p.stat().st_size for p in tmp_path.iterdir())
    monkeypatch.setattr(photos, "_BUDGET", budget)
    with photos.rendering(tmp_path):
        photos.find_or_none(tmp_path, "C")
        assert photos.image_path(tmp_path, choice("B")).is_file()
    assert photos.image_path(tmp_path, choice("A")).is_file()
    assert photos.image_path(tmp_path, choice("C")).is_file()
    assert not photos.image_path(tmp_path, choice("B")).exists()
    for name in ("B", "Alias"):
        assert not (tmp_path / (sha256(name.encode()).hexdigest() + ".json")).exists()
    assert sum(p.stat().st_size for p in tmp_path.iterdir()) <= budget


def test_budget_cleans_orphans_on_restart_and_preserves_recovery_page(tmp_path, monkeypatch):
    photo = photos.Photo("https://example.org/test", "A", "cc-by", "source")
    monkeypatch.setattr(photo_sources, "candidates", lambda name: iter([photo]))
    monkeypatch.setattr(photo_sources, "get", lambda url: picture())
    assert photos.find_or_none(tmp_path, BIRD) == photo
    monkeypatch.setattr(photos, "_BUDGET", sum(p.stat().st_size for p in tmp_path.iterdir()))
    orphan = tmp_path / "orphan.photo"
    orphan.write_bytes(b"orphan")
    snapshot = tmp_path / "last-kiosk.page"
    snapshot.write_bytes(b"snapshot")
    photos._checked.discard(tmp_path)
    assert photos.find_or_none(tmp_path, BIRD) == photo
    assert not orphan.exists()
    assert snapshot.read_bytes() == b"snapshot"


@pytest.mark.parametrize("broken", [b"<html>Temporary error</html>", b"[]"])
def test_malformed_catalogue_allows_the_next_provider(tmp_path, monkeypatch, broken):
    photo = taxon_photo(1, "cc-by")
    serve(
        monkeypatch,
        {
            RECORD: broken,
            photo_sources.INAT + "?q=Corvus%20mellori&rank=species&is_active=true": {
                "results": [{"id": 8042, "name": BIRD}]
            },
            TAXON: {"results": [{"taxon_photos": [photo]}]},
            photo["photo"]["large_url"]: picture(),
        },
    )
    assert photos.find_or_none(tmp_path, BIRD).source == "https://www.inaturalist.org/photos/1"


def test_fallback_during_an_outage_is_rechecked_after_an_hour(tmp_path, monkeypatch):
    preferred, fallback = "https://example.org/primary.jpg", "https://example.org/other.jpg"
    responses = {
        RECORD: {
            "image": catalogue("cc-by", "First", preferred),
            "avicommons_image": catalogue("cc0", "Second", fallback),
        },
        preferred: HTTPError(preferred, 503, "unavailable", {}, None),
        fallback: picture(),
    }
    calls = serve(monkeypatch, responses)
    assert photos.find_or_none(tmp_path, BIRD).src == fallback
    assert photos.find_or_none(tmp_path, BIRD).src == fallback
    assert calls.count(RECORD) == 1
    os.utime(next(tmp_path.glob("*.json")), (0, 0))
    catalogue_record = responses[RECORD]
    responses[RECORD] = photo_sources.PhotoUnavailable("offline")
    responses[photo_sources.INAT + "?q=Corvus%20mellori&rank=species&is_active=true"] = (
        photo_sources.PhotoUnavailable("offline")
    )
    assert photos.find_or_none(tmp_path, BIRD).src == fallback
    responses[RECORD] = catalogue_record
    responses[preferred] = picture()
    assert photos.find_or_none(tmp_path, BIRD).src == preferred
