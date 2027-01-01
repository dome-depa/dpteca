"""Ricerca release e brani con MusicBrainz e fonti di riserva."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Optional

import requests
from django.conf import settings

from music.services.musicbrainz import (
    MusicBrainzError,
    ReleaseCandidate,
    TrackCandidate,
    format_duration,
    get_release_tracks as musicbrainz_get_release_tracks,
    search_releases as musicbrainz_search_releases,
)

REQUEST_TIMEOUT = 15
SOURCE_MUSICBRAINZ = "musicbrainz"
SOURCE_DISCOGS = "discogs"
SOURCE_DEEZER = "deezer"
SOURCE_ITUNES = "itunes"

SOURCE_LABELS = {
    SOURCE_MUSICBRAINZ: "MusicBrainz",
    SOURCE_DISCOGS: "Discogs",
    SOURCE_DEEZER: "Deezer",
    SOURCE_ITUNES: "iTunes",
}


class CatalogError(Exception):
    """Errore durante la comunicazione con un catalogo musicale."""


@dataclass(frozen=True)
class CatalogSearchResult:
    releases: list[ReleaseCandidate]
    source: str
    notice: Optional[str] = None
    error: Optional[str] = None


def _user_agent() -> str:
    return getattr(
        settings,
        "MUSICBRAINZ_USER_AGENT",
        "DPTeca/1.0 (https://dpteca.casanausicaa.it)",
    )


def _discogs_token() -> str:
    return (getattr(settings, "DISCOGS_TOKEN", None) or "").strip()


def format_duration_seconds(seconds: Optional[int]) -> Optional[str]:
    if not seconds:
        return None
    try:
        total = max(int(seconds), 0)
    except (TypeError, ValueError):
        return None
    minutes, secs = divmod(total, 60)
    return f"{minutes}:{secs:02d}"[:5]


def parse_track_position(
    position: Optional[str],
    *,
    fallback_index: int,
    disc_number: Optional[int] = None,
) -> tuple[Optional[str], Optional[str]]:
    raw = (position or "").strip()
    sezione = None
    progressivo = None

    vinyl = re.match(r"^([A-Za-z]+)\s*[-.]?\s*(\d+)$", raw)
    if vinyl:
        sezione = vinyl.group(1).lower()[:2]
        progressivo = vinyl.group(2)[:3]
    elif raw.isdigit():
        progressivo = raw[:3]
    elif raw:
        progressivo = raw[:3]

    if disc_number and disc_number > 0:
        sezione = chr(ord("a") + disc_number - 1)[:2]
    elif not sezione:
        sezione = "a"

    if not progressivo:
        progressivo = str(fallback_index)[:3]
    return sezione, progressivo


def _prefix_id(source: str, release_id: str) -> str:
    return f"{source}:{release_id}"


def split_release_id(release_id: str) -> tuple[str, str]:
    value = (release_id or "").strip()
    if ":" in value:
        source, raw_id = value.split(":", 1)
        if source in SOURCE_LABELS and raw_id:
            return source, raw_id
    return SOURCE_MUSICBRAINZ, value


def _http_get(url: str, *, params: Optional[dict] = None, headers: Optional[dict] = None) -> dict:
    request_headers = {
        "User-Agent": _user_agent(),
        "Accept": "application/json",
    }
    if headers:
        request_headers.update(headers)
    try:
        response = requests.get(
            url,
            params=params,
            headers=request_headers,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        raise CatalogError(str(exc)) from exc
    except ValueError as exc:
        raise CatalogError("Risposta non valida.") from exc


def search_discogs(
    artist_name: str,
    album_title: str,
    release_date: Optional[str] = None,
    limit: int = 10,
) -> list[ReleaseCandidate]:
    token = _discogs_token()
    if not token:
        raise CatalogError("Token Discogs non configurato.")

    params = {
        "type": "release",
        "artist": artist_name,
        "release_title": album_title,
        "per_page": limit,
    }
    if release_date:
        year = str(release_date)[:4]
        if year.isdigit():
            params["year"] = year

    payload = _http_get(
        "https://api.discogs.com/database/search",
        params=params,
        headers={"Authorization": f"Discogs token={token}"},
    )
    candidates = []
    for item in payload.get("results") or []:
        release_id = item.get("id")
        title = (item.get("title") or "").strip()
        if not release_id or not title:
            continue
        labels = item.get("label") or []
        label = labels[0] if isinstance(labels, list) and labels else ""
        candidates.append(
            ReleaseCandidate(
                mbid=_prefix_id(SOURCE_DISCOGS, str(release_id)),
                title=title,
                date=str(item.get("year") or "").strip(),
                country=(item.get("country") or "").strip(),
                label=str(label).strip(),
                track_count=0,
                medium_count=0,
                source=SOURCE_DISCOGS,
            )
        )
    return candidates


def get_discogs_tracks(release_id: str) -> list[TrackCandidate]:
    token = _discogs_token()
    if not token:
        raise CatalogError("Token Discogs non configurato.")
    payload = _http_get(
        f"https://api.discogs.com/releases/{release_id}",
        headers={"Authorization": f"Discogs token={token}"},
    )
    tracks: list[TrackCandidate] = []
    for index, item in enumerate(payload.get("tracklist") or [], start=1):
        if (item.get("type_") or "track") != "track":
            continue
        title = (item.get("title") or "").strip()
        if not title:
            continue
        sezione, progressivo = parse_track_position(item.get("position"), fallback_index=index)
        duration = (item.get("duration") or "").strip() or None
        credits = None
        extra = item.get("extraartists") or []
        names = [(entry.get("name") or "").strip() for entry in extra if entry.get("name")]
        if names:
            credits = ", ".join(names)[:100]
        tracks.append(
            TrackCandidate(
                titolo_brano=title[:150],
                sezione=sezione,
                progressivo=progressivo,
                durata=duration[:5] if duration else None,
                crediti=credits,
            )
        )
    return tracks


def search_deezer(
    artist_name: str,
    album_title: str,
    release_date: Optional[str] = None,
    limit: int = 10,
) -> list[ReleaseCandidate]:
    payload = _http_get(
        "https://api.deezer.com/search/album",
        params={"q": f'artist:"{artist_name}" album:"{album_title}"', "limit": limit},
    )
    if payload.get("error"):
        raise CatalogError(str(payload.get("error")))

    year = str(release_date)[:4] if release_date else ""
    candidates = []
    for item in payload.get("data") or []:
        album_id = item.get("id")
        title = (item.get("title") or "").strip()
        if not album_id or not title:
            continue
        artist = ((item.get("artist") or {}).get("name") or "").strip()
        display = f"{artist} - {title}" if artist else title
        date = ""
        candidates.append(
            ReleaseCandidate(
                mbid=_prefix_id(SOURCE_DEEZER, str(album_id)),
                title=display,
                date=date or year,
                country="",
                label="",
                track_count=int(item.get("nb_tracks") or 0),
                medium_count=0,
                source=SOURCE_DEEZER,
            )
        )
    return candidates


def get_deezer_tracks(album_id: str) -> list[TrackCandidate]:
    payload = _http_get(f"https://api.deezer.com/album/{album_id}")
    if payload.get("error"):
        raise CatalogError(str(payload.get("error")))
    tracks: list[TrackCandidate] = []
    items = ((payload.get("tracks") or {}).get("data")) or []
    for index, item in enumerate(items, start=1):
        title = (item.get("title") or "").strip()
        if not title:
            continue
        disc_number = item.get("disk_number") or 1
        try:
            disc_number = int(disc_number)
        except (TypeError, ValueError):
            disc_number = 1
        sezione, progressivo = parse_track_position(
            str(item.get("track_position") or ""),
            fallback_index=index,
            disc_number=disc_number,
        )
        artist = ((item.get("artist") or {}).get("name") or "").strip() or None
        tracks.append(
            TrackCandidate(
                titolo_brano=title[:150],
                sezione=sezione,
                progressivo=progressivo,
                durata=format_duration_seconds(item.get("duration")),
                crediti=artist[:100] if artist else None,
            )
        )
    return tracks


def search_itunes(
    artist_name: str,
    album_title: str,
    release_date: Optional[str] = None,
    limit: int = 10,
) -> list[ReleaseCandidate]:
    payload = _http_get(
        "https://itunes.apple.com/search",
        params={
            "term": f"{artist_name} {album_title}".strip(),
            "entity": "album",
            "limit": limit,
        },
    )
    year = str(release_date)[:4] if release_date else ""
    candidates = []
    for item in payload.get("results") or []:
        collection_id = item.get("collectionId")
        title = (item.get("collectionName") or "").strip()
        if not collection_id or not title:
            continue
        artist = (item.get("artistName") or "").strip()
        display = f"{artist} - {title}" if artist else title
        date = (item.get("releaseDate") or "")[:10]
        if year and date and not date.startswith(year):
            continue
        candidates.append(
            ReleaseCandidate(
                mbid=_prefix_id(SOURCE_ITUNES, str(collection_id)),
                title=display,
                date=date,
                country="",
                label="",
                track_count=int(item.get("trackCount") or 0),
                medium_count=int(item.get("discCount") or 0),
                source=SOURCE_ITUNES,
            )
        )
    return candidates


def get_itunes_tracks(collection_id: str) -> list[TrackCandidate]:
    payload = _http_get(
        "https://itunes.apple.com/lookup",
        params={"id": collection_id, "entity": "song"},
    )
    tracks: list[TrackCandidate] = []
    index = 0
    for item in payload.get("results") or []:
        if (item.get("wrapperType") or "") != "track":
            continue
        title = (item.get("trackName") or "").strip()
        if not title:
            continue
        index += 1
        disc_number = item.get("discNumber") or 1
        try:
            disc_number = int(disc_number)
        except (TypeError, ValueError):
            disc_number = 1
        sezione, progressivo = parse_track_position(
            str(item.get("trackNumber") or ""),
            fallback_index=index,
            disc_number=disc_number,
        )
        artist = (item.get("artistName") or "").strip() or None
        tracks.append(
            TrackCandidate(
                titolo_brano=title[:150],
                sezione=sezione,
                progressivo=progressivo,
                durata=format_duration(item.get("trackTimeMillis")),
                crediti=artist[:100] if artist else None,
            )
        )
    return tracks


def _tag_musicbrainz(releases: list[ReleaseCandidate]) -> list[ReleaseCandidate]:
    return [replace(release, source=SOURCE_MUSICBRAINZ) for release in releases]


def search_releases(
    artist_name: str,
    album_title: str,
    release_date: Optional[str] = None,
    limit: int = 10,
) -> CatalogSearchResult:
    errors: list[str] = []

    try:
        releases = _tag_musicbrainz(
            musicbrainz_search_releases(artist_name, album_title, release_date, limit)
        )
        if releases:
            return CatalogSearchResult(releases=releases, source=SOURCE_MUSICBRAINZ)
        errors.append("MusicBrainz non ha trovato release per questo album.")
    except MusicBrainzError as exc:
        errors.append(f"MusicBrainz non disponibile: {exc}")

    fallbacks = []
    if _discogs_token():
        fallbacks.append((SOURCE_DISCOGS, search_discogs))
    else:
        errors.append("Discogs saltato: manca DISCOGS_TOKEN.")
    fallbacks.extend(
        [
            (SOURCE_DEEZER, search_deezer),
            (SOURCE_ITUNES, search_itunes),
        ]
    )

    for source, search_fn in fallbacks:
        try:
            releases = search_fn(artist_name, album_title, release_date, limit)
        except CatalogError as exc:
            errors.append(f"{SOURCE_LABELS[source]} non disponibile: {exc}")
            continue
        if releases:
            notice = (
                f"Risultati da {SOURCE_LABELS[source]} "
                f"(piano di riserva)."
            )
            return CatalogSearchResult(
                releases=releases,
                source=source,
                notice=notice,
            )
        errors.append(f"{SOURCE_LABELS[source]} non ha trovato release.")

    return CatalogSearchResult(
        releases=[],
        source="",
        error=" ".join(errors) if errors else "Nessun catalogo ha restituito risultati.",
    )


def get_release_tracks(release_id: str) -> list[TrackCandidate]:
    source, raw_id = split_release_id(release_id)
    if source == SOURCE_MUSICBRAINZ:
        try:
            return musicbrainz_get_release_tracks(raw_id)
        except MusicBrainzError as exc:
            raise CatalogError(str(exc)) from exc
    if source == SOURCE_DISCOGS:
        return get_discogs_tracks(raw_id)
    if source == SOURCE_DEEZER:
        return get_deezer_tracks(raw_id)
    if source == SOURCE_ITUNES:
        return get_itunes_tracks(raw_id)
    raise CatalogError(f"Fonte sconosciuta: {source}")
