from typing import Optional
from urllib.parse import quote_plus

import requests
from django.conf import settings

from music.models import Brano

ARCHIVE_SEARCH_URL = "https://archive.org/advancedsearch.php"
REQUEST_TIMEOUT = 15
AUDIO_MEDIATYPES = {"audio", "etree", "sound"}
CACHEABLE_SOURCES = {
    Brano.ASCOLTO_FONTE_BANDCAMP,
    Brano.ASCOLTO_FONTE_ARCHIVE,
    Brano.ASCOLTO_FONTE_YOUTUBE,
}


def _user_agent() -> str:
    return getattr(
        settings,
        "MUSICBRAINZ_USER_AGENT",
        "DPTeca/1.0 (https://dpteca.casanausicaa.it)",
    )


def _youtube_api_key() -> str:
    return (getattr(settings, "YOUTUBE_API_KEY", None) or "").strip()


def _normalize(text: str) -> str:
    return " ".join((text or "").lower().split())


def _doc_text(value) -> str:
    if isinstance(value, list):
        return " ".join(str(item) for item in value if item)
    return str(value or "")


def _archive_quote(value: str) -> str:
    return (value or "").replace('"', " ").strip()


def find_bandcamp_url(artist: str, album: str, track: str) -> Optional[str]:
    query = f"{artist} {album} {track}".strip()
    try:
        response = requests.get(
            "https://bandcamp.com/api/fuzzysearch/1/app_autocomplete",
            params={"q": query, "item_type": "t"},
            headers={
                "User-Agent": _user_agent(),
                "Accept": "application/json",
                "Referer": "https://bandcamp.com/",
            },
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        if "application/json" not in response.headers.get("Content-Type", ""):
            return None
        payload = response.json()
    except (requests.RequestException, ValueError):
        return None

    for result in payload.get("results") or []:
        if result.get("itemtype") == "t" and result.get("url"):
            return result["url"]
    return None


def _score_archive_doc(doc: dict, artist: str, track: str, album: str) -> int:
    title = _normalize(_doc_text(doc.get("title")))
    creator = _normalize(_doc_text(doc.get("creator")))
    artist_norm = _normalize(artist)
    track_norm = _normalize(track)
    album_norm = _normalize(album)
    score = 0
    if artist_norm and (artist_norm in creator or artist_norm in title):
        score += 3
    if track_norm and track_norm in title:
        score += 4
    if album_norm and album_norm in title:
        score += 2
    return score


def _archive_doc_is_relevant(doc: dict, artist: str, track: str, album: str) -> bool:
    title = _normalize(_doc_text(doc.get("title")))
    creator = _normalize(_doc_text(doc.get("creator")))
    artist_norm = _normalize(artist)
    track_norm = _normalize(track)
    album_norm = _normalize(album)
    artist_match = bool(artist_norm) and (artist_norm in creator or artist_norm in title)
    track_match = bool(track_norm) and track_norm in title
    album_match = bool(album_norm) and album_norm in title
    return artist_match and (track_match or album_match)


def _archive_search(query: str, rows: int = 15) -> list[dict]:
    response = requests.get(
        ARCHIVE_SEARCH_URL,
        params={
            "q": query,
            "fl[]": ["identifier", "title", "mediatype", "creator"],
            "rows": rows,
            "output": "json",
        },
        headers={"User-Agent": _user_agent(), "Accept": "application/json"},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    payload = response.json()
    return payload.get("response", {}).get("docs") or []


def find_internet_archive_url(artist: str, album: str, track: str) -> Optional[str]:
    artist_q = _archive_quote(artist)
    album_q = _archive_quote(album)
    track_q = _archive_quote(track)
    queries = [
        f'creator:"{artist_q}" AND title:"{track_q}" AND mediatype:(audio OR etree)',
        f'creator:"{artist_q}" AND title:"{album_q}" AND mediatype:(audio OR etree)',
        (
            f'creator:"{artist_q}" AND mediatype:(audio OR etree) '
            f'AND (title:"{track_q}" OR description:"{track_q}")'
        ),
    ]

    best_doc = None
    best_score = 0
    try:
        for query in queries:
            docs = _archive_search(query)
            for doc in docs:
                if (doc.get("mediatype") or "").lower() not in AUDIO_MEDIATYPES:
                    continue
                if not doc.get("identifier"):
                    continue
                if not _archive_doc_is_relevant(doc, artist, track, album):
                    continue
                score = _score_archive_doc(doc, artist, track, album)
                if score > best_score:
                    best_doc = doc
                    best_score = score
            if best_score >= 7:
                break
    except (requests.RequestException, ValueError):
        return None

    if not best_doc:
        return None
    return f"https://archive.org/details/{best_doc['identifier']}"


def youtube_search_url(artist: str, album: str, track: str) -> str:
    query = quote_plus(f"{artist} {album} {track}".strip())
    return f"https://www.youtube.com/results?search_query={query}"


def find_youtube_watch_url(artist: str, album: str, track: str) -> Optional[str]:
    """
    Cerca il primo video YouTube pertinente via Data API.
    Richiede YOUTUBE_API_KEY; senza chiave restituisce None.
    """
    api_key = _youtube_api_key()
    if not api_key:
        return None

    query = f"{artist} {album} {track}".strip()
    try:
        response = requests.get(
            "https://www.googleapis.com/youtube/v3/search",
            params={
                "part": "snippet",
                "type": "video",
                "maxResults": 1,
                "q": query,
                "key": api_key,
            },
            headers={
                "User-Agent": _user_agent(),
                "Accept": "application/json",
            },
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError):
        return None

    items = payload.get("items") or []
    if not items:
        return None
    video_id = (items[0].get("id") or {}).get("videoId")
    if not video_id:
        return None
    return f"https://www.youtube.com/watch?v={video_id}"


def is_cacheable_listen_url(url: str, source: str) -> bool:
    if not url or source not in CACHEABLE_SOURCES:
        return False
    if source == Brano.ASCOLTO_FONTE_BANDCAMP:
        return "bandcamp.com" in url
    if source == Brano.ASCOLTO_FONTE_ARCHIVE:
        return "archive.org/" in url
    if source == Brano.ASCOLTO_FONTE_YOUTUBE:
        return "youtube.com/watch" in url or "youtu.be/" in url
    return False


def cache_listen_url(brano: Brano, url: str, source: str) -> None:
    if not is_cacheable_listen_url(url, source):
        return
    if brano.ascolto_url == url and brano.ascolto_fonte == source:
        return
    brano.ascolto_url = url
    brano.ascolto_fonte = source
    brano.save(update_fields=["ascolto_url", "ascolto_fonte"])


def resolve_listen_url(
    brano: Brano,
    *,
    refresh: bool = False,
) -> tuple[str, str, bool]:
    """
    Restituisce (url, fonte, from_cache).
    Ordine: cache Bandcamp/Archive → Bandcamp → Internet Archive → YouTube.
    La cache YouTube viene ricalcolata, così Archive può subentrare.
    """
    cached_source = brano.ascolto_fonte
    if (
        not refresh
        and brano.ascolto_url
        and cached_source in {Brano.ASCOLTO_FONTE_BANDCAMP, Brano.ASCOLTO_FONTE_ARCHIVE}
    ):
        return brano.ascolto_url, cached_source, True

    album = brano.album_appartenenza
    artista = album.artista_appartenenza
    artist_name = artista.nome_artista
    album_title = album.titolo_album
    track_title = brano.titolo_brano

    bandcamp_url = find_bandcamp_url(artist_name, album_title, track_title)
    if bandcamp_url:
        cache_listen_url(brano, bandcamp_url, Brano.ASCOLTO_FONTE_BANDCAMP)
        return bandcamp_url, Brano.ASCOLTO_FONTE_BANDCAMP, False

    archive_url = find_internet_archive_url(artist_name, album_title, track_title)
    if archive_url:
        cache_listen_url(brano, archive_url, Brano.ASCOLTO_FONTE_ARCHIVE)
        return archive_url, Brano.ASCOLTO_FONTE_ARCHIVE, False

    youtube_watch = find_youtube_watch_url(artist_name, album_title, track_title)
    if youtube_watch:
        cache_listen_url(brano, youtube_watch, Brano.ASCOLTO_FONTE_YOUTUBE)
        return youtube_watch, Brano.ASCOLTO_FONTE_YOUTUBE, False

    return (
        youtube_search_url(artist_name, album_title, track_title),
        Brano.ASCOLTO_FONTE_YOUTUBE,
        False,
    )
