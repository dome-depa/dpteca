from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from music.models import Album, Artista, Brano
from music.services.brani_import import import_tracks_for_album
from music.services.catalog import (
    CatalogSearchResult,
    get_release_tracks as catalog_get_release_tracks,
    parse_track_position,
    search_releases as catalog_search_releases,
)
from music.services.musicbrainz import (
    MusicBrainzError,
    ReleaseCandidate,
    TrackCandidate,
    format_duration,
    get_release_tracks,
    search_releases,
)


class MusicBrainzServiceTestCase(TestCase):
    @patch("music.services.musicbrainz._get")
    def test_search_releases_maps_response(self, mock_get):
        mock_get.return_value = {
            "releases": [
                {
                    "id": "release-1",
                    "title": "The Wall",
                    "date": "1979-11-30",
                    "country": "GB",
                    "track-count": 26,
                    "medium-count": 2,
                    "label-info": [{"label": {"name": "Harvest"}}],
                }
            ]
        }

        releases = search_releases("Pink Floyd", "The Wall", "1979-11-30")

        self.assertEqual(len(releases), 1)
        self.assertEqual(releases[0].mbid, "release-1")
        self.assertEqual(releases[0].label, "Harvest")
        mock_get.assert_called_once()

    @patch("music.services.musicbrainz._get")
    def test_get_release_tracks_maps_media(self, mock_get):
        mock_get.return_value = {
            "media": [
                {
                    "position": 1,
                    "tracks": [
                        {
                            "title": "In the Flesh?",
                            "number": "1",
                            "length": 199000,
                            "recording": {"artist-credit": [{"name": "Pink Floyd"}]},
                        }
                    ],
                }
            ]
        }

        tracks = get_release_tracks("release-1")

        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].titolo_brano, "In the Flesh?")
        self.assertEqual(tracks[0].sezione, "a")
        self.assertEqual(tracks[0].progressivo, "1")
        self.assertEqual(tracks[0].durata, "3:19")
        self.assertEqual(tracks[0].crediti, "Pink Floyd")

    def test_format_duration(self):
        self.assertEqual(format_duration(199000), "3:19")
        self.assertIsNone(format_duration(None))


class ImportBraniAlbumViewTestCase(TestCase):
    def setUp(self):
        self.staff_user = User.objects.create_user(
            username="staff",
            password="testpass123",
            is_staff=True,
        )
        self.regular_user = User.objects.create_user(
            username="regular",
            password="testpass123",
            is_staff=False,
        )
        self.artista = Artista.objects.create(nome_artista="Pink Floyd")
        self.album = Album.objects.create(
            titolo_album="The Wall",
            artista_appartenenza=self.artista,
            data_rilascio=date(1979, 11, 30),
        )
        self.client = Client()
        self.release = ReleaseCandidate(
            mbid="release-1",
            title="The Wall",
            date="1979-11-30",
            country="GB",
            label="Harvest",
            track_count=2,
            medium_count=1,
        )
        self.tracks = [
            TrackCandidate("In the Flesh?", "a", "1", "3:19", "Waters"),
            TrackCandidate("The Thin Ice", "a", "2", "2:27", "Waters"),
        ]

    @patch("music.views.get_release_tracks")
    @patch("music.views.search_releases")
    def test_staff_can_open_import_page(self, mock_search, mock_tracks):
        mock_search.return_value = CatalogSearchResult(
            releases=[self.release],
            source="musicbrainz",
        )
        self.client.login(username="staff", password="testpass123")

        response = self.client.get(reverse("importa_brani_album", kwargs={"pk": self.album.pk}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Importa brani da internet")
        self.assertContains(response, "The Wall")

    def test_regular_user_denied(self):
        self.client.login(username="regular", password="testpass123")
        response = self.client.get(reverse("importa_brani_album", kwargs={"pk": self.album.pk}))
        self.assertIn(response.status_code, (302, 403))

    @patch("music.views.get_release_tracks")
    @patch("music.views.search_releases")
    def test_preview_selected_release(self, mock_search, mock_tracks):
        mock_search.return_value = CatalogSearchResult(
            releases=[self.release],
            source="musicbrainz",
        )
        mock_tracks.return_value = self.tracks
        self.client.login(username="staff", password="testpass123")

        response = self.client.get(
            reverse("importa_brani_album", kwargs={"pk": self.album.pk}),
            {"release_mbid": "release-1"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "In the Flesh?")
        self.assertContains(response, "Importa 2 brani")

    @patch("music.views.get_release_tracks")
    @patch("music.views.search_releases")
    def test_import_creates_tracks(self, mock_search, mock_tracks):
        mock_search.return_value = CatalogSearchResult(
            releases=[self.release],
            source="musicbrainz",
        )
        mock_tracks.return_value = self.tracks
        self.client.login(username="staff", password="testpass123")

        response = self.client.post(
            reverse("importa_brani_album", kwargs={"pk": self.album.pk}),
            {"release_mbid": "release-1", "skip_existing": "on"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.album.brani.count(), 2)

    @patch("music.views.get_release_tracks")
    @patch("music.views.search_releases")
    def test_import_skips_existing_tracks(self, mock_search, mock_tracks):
        Brano.objects.create(
            titolo_brano="In the Flesh?",
            sezione="a",
            progressivo="1",
            album_appartenenza=self.album,
        )
        mock_search.return_value = CatalogSearchResult(
            releases=[self.release],
            source="musicbrainz",
        )
        mock_tracks.return_value = self.tracks
        self.client.login(username="staff", password="testpass123")

        response = self.client.post(
            reverse("importa_brani_album", kwargs={"pk": self.album.pk}),
            {"release_mbid": "release-1", "skip_existing": "on"},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.album.brani.count(), 2)
        messages = [str(message) for message in response.context["messages"]]
        self.assertTrue(any("1 creati" in message for message in messages))
        self.assertTrue(any("1 aggiornati" in message for message in messages))

    def test_import_tracks_for_album_service(self):
        tracks = [
            TrackCandidate("Track A", "a", "1", "3:00", None),
            TrackCandidate("Track B", "a", "2", "4:00", None),
        ]
        result = import_tracks_for_album(self.album, tracks)
        self.assertEqual(result.created, 2)
        self.assertEqual(self.album.brani.count(), 2)

    def test_import_updates_position_for_existing_track(self):
        brano = Brano.objects.create(
            titolo_brano="In the Flesh?",
            sezione="b",
            progressivo="9",
            album_appartenenza=self.album,
        )
        tracks = [
            TrackCandidate("In the Flesh?", "a", "1", "3:19", "Waters"),
        ]

        result = import_tracks_for_album(self.album, tracks, skip_existing=True)

        brano.refresh_from_db()
        self.assertEqual(result.updated, 1)
        self.assertEqual(result.skipped, 0)
        self.assertEqual(brano.sezione, "a")
        self.assertEqual(brano.progressivo, "1")
        self.assertEqual(brano.durata, "3:19")
        self.assertEqual(brano.crediti, "Waters")

    def test_import_does_not_overwrite_existing_metadata_by_default(self):
        brano = Brano.objects.create(
            titolo_brano="In the Flesh?",
            sezione="a",
            progressivo="1",
            durata="4:00",
            crediti="Esistenti",
            album_appartenenza=self.album,
        )
        tracks = [
            TrackCandidate("In the Flesh?", "b", "2", "3:19", "Waters"),
        ]

        result = import_tracks_for_album(self.album, tracks, skip_existing=True)

        brano.refresh_from_db()
        self.assertEqual(result.updated, 1)
        self.assertEqual(brano.sezione, "b")
        self.assertEqual(brano.progressivo, "2")
        self.assertEqual(brano.durata, "4:00")
        self.assertEqual(brano.crediti, "Esistenti")

    @patch("music.views.search_releases")
    def test_fallback_notice_when_musicbrainz_unavailable(self, mock_search):
        fallback_release = ReleaseCandidate(
            mbid="discogs:99",
            title="Pink Floyd - The Wall",
            date="1979",
            country="GB",
            label="Harvest",
            track_count=26,
            medium_count=0,
            source="discogs",
        )
        mock_search.return_value = CatalogSearchResult(
            releases=[fallback_release],
            source="discogs",
            notice="Risultati da Discogs (piano di riserva).",
        )
        self.client.login(username="staff", password="testpass123")

        response = self.client.get(reverse("importa_brani_album", kwargs={"pk": self.album.pk}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "piano di riserva")
        self.assertContains(response, "Discogs")
        self.assertContains(response, "discogs:99")


class CatalogFallbackTestCase(TestCase):
    def test_parse_vinyl_position(self):
        sezione, progressivo = parse_track_position("A3", fallback_index=1)
        self.assertEqual(sezione, "a")
        self.assertEqual(progressivo, "3")

    @override_settings(DISCOGS_TOKEN="test-token")
    @patch("music.services.catalog.search_discogs")
    @patch("music.services.catalog.musicbrainz_search_releases")
    def test_search_falls_back_to_discogs(self, mock_mb, mock_discogs):
        mock_mb.side_effect = MusicBrainzError("timeout")
        mock_discogs.return_value = [
            ReleaseCandidate(
                mbid="discogs:1",
                title="The Wall",
                date="1979",
                country="GB",
                label="Harvest",
                track_count=0,
                medium_count=0,
                source="discogs",
            )
        ]

        result = catalog_search_releases("Pink Floyd", "The Wall")

        self.assertEqual(result.source, "discogs")
        self.assertEqual(result.releases[0].mbid, "discogs:1")
        self.assertIn("piano di riserva", result.notice)
        mock_discogs.assert_called_once()

    @override_settings(DISCOGS_TOKEN="")
    @patch("music.services.catalog.search_itunes")
    @patch("music.services.catalog.search_deezer")
    @patch("music.services.catalog.musicbrainz_search_releases")
    def test_search_falls_back_to_deezer(self, mock_mb, mock_deezer, mock_itunes):
        mock_mb.side_effect = MusicBrainzError("timeout")
        mock_deezer.return_value = [
            ReleaseCandidate(
                mbid="deezer:1",
                title="The Wall",
                date="1979",
                country="",
                label="",
                track_count=26,
                medium_count=0,
                source="deezer",
            )
        ]

        result = catalog_search_releases("Pink Floyd", "The Wall")

        self.assertEqual(result.source, "deezer")
        self.assertEqual(result.releases[0].mbid, "deezer:1")
        self.assertIn("piano di riserva", result.notice)
        mock_itunes.assert_not_called()

    @patch("music.services.catalog.get_discogs_tracks")
    def test_get_tracks_routes_discogs_id(self, mock_discogs_tracks):
        mock_discogs_tracks.return_value = [
            TrackCandidate("In the Flesh?", "a", "1", "3:16", "Pink Floyd")
        ]

        tracks = catalog_get_release_tracks("discogs:1")

        self.assertEqual(tracks[0].titolo_brano, "In the Flesh?")
        mock_discogs_tracks.assert_called_once_with("1")

    @patch("music.services.catalog.get_deezer_tracks")
    def test_get_tracks_routes_prefixed_id(self, mock_deezer_tracks):
        mock_deezer_tracks.return_value = [
            TrackCandidate("In the Flesh?", "a", "1", "3:16", "Pink Floyd")
        ]

        tracks = catalog_get_release_tracks("deezer:1")

        self.assertEqual(tracks[0].titolo_brano, "In the Flesh?")
        mock_deezer_tracks.assert_called_once_with("1")

