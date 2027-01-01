"""Tests for the superuser-only editorial, database, and archive downloads."""

import hashlib
import io
import json
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .exports import (
    _snapshot_sqlite, backup_archive_media, backup_complete_project, export_editorial_texts,
)
from .models import ArchiveCapture, ArchiveSource, AuthorBiography, Diptych, DocumentExcerpt, Photograph, ProjectDescription


class TextExportTests(TestCase):
    def setUp(self):
        self.superuser = get_user_model().objects.create_superuser(
            username="editor", password="test-password"
        )
        self.client.force_login(self.superuser)

    def test_text_export_includes_all_editorial_fields_and_drafts(self):
        diptych = Diptych.objects.create(
            title="Демонтаж: Гоголь",
            slug="gogol",
            poem_markdown="спичка читает пальцы\n**дымиться**",
            display_order=7,
            is_published=False,
        )
        DocumentExcerpt.objects.create(
            diptych=diptych,
            source_title="Протокол КМДА",
            source_url="https://example.org/protocol",
            quote_markdown="Видатний письменник\nукраїнського походження",
            display_order=1,
        )
        AuthorBiography.objects.create(
            body_markdown="Русская биография",
            body_markdown_uk="Українська біографія",
            body_markdown_en="English biography",
        )
        ProjectDescription.objects.create(
            body_markdown="Проект",
            body_markdown_uk="Проєкт",
            body_markdown_en="Project",
        )

        response = self.client.get(reverse("admin:diptychs_diptych_export_texts"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Disposition"].endswith('.txt"'))
        self.assertIn("no-store", response["Cache-Control"])
        text = response.content.decode("utf-8")
        for expected in (
            "Демонтаж: Гоголь",
            "Slug: gogol",
            "Published: no",
            "спичка читает пальцы\n**дымиться**",
            "Протокол КМДА",
            "https://example.org/protocol",
            "Document language: uk",
            "Видатний письменник\nукраїнського походження",
            "Русская биография",
            "Українська біографія",
            "English biography",
            "Проект",
            "Проєкт",
            "Project",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, text)

    def test_admin_homepage_has_one_click_export_links(self):
        response = self.client.get(reverse("admin:index"))
        self.assertContains(response, "Export all texts (.txt)")
        self.assertContains(response, "Backup database (.sqlite3)")
        self.assertContains(response, "Backup archive files (.zip)")
        self.assertContains(response, "Backup complete project (.zip)")
        self.assertContains(response, 'class="export-link"', count=4)
        self.assertContains(response, "css/admin_exports")

    def test_export_links_are_not_shown_to_other_staff(self):
        staff = get_user_model().objects.create_user(
            username="staff", password="test-password", is_staff=True
        )
        self.client.force_login(staff)
        response = self.client.get(reverse("admin:index"))
        self.assertNotContains(response, "Export all texts (.txt)")
        self.assertNotContains(response, "Backup database (.sqlite3)")
        self.assertNotContains(response, "Backup archive files (.zip)")
        self.assertNotContains(response, "Backup complete project (.zip)")

    def test_staff_without_superuser_access_cannot_download(self):
        staff = get_user_model().objects.create_user(
            username="staff", password="test-password", is_staff=True
        )
        self.client.force_login(staff)
        for name in (
            "admin:diptychs_diptych_export_texts",
            "admin:diptychs_diptych_backup_sqlite",
            "admin:diptychs_diptych_backup_archives",
            "admin:diptychs_diptych_backup_project",
        ):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_anonymous_cannot_download(self):
        self.client.logout()
        for name in (
            "admin:diptychs_diptych_export_texts",
            "admin:diptychs_diptych_backup_sqlite",
            "admin:diptychs_diptych_backup_archives",
            "admin:diptychs_diptych_backup_project",
        ):
            with self.subTest(name=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 302)


class TextExportSnapshotTests(TransactionTestCase):
    def test_all_editorial_selects_run_inside_one_transaction(self):
        Diptych.objects.create(title="Poem", slug="poem", poem_markdown="Text")
        in_transaction = []

        def record_transaction_state(execute, sql, params, many, context):
            if sql.startswith("SELECT"):
                in_transaction.append(connection.in_atomic_block)
            return execute(sql, params, many, context)

        with connection.execute_wrapper(record_transaction_state):
            export_editorial_texts()

        self.assertGreater(len(in_transaction), 1)
        self.assertTrue(all(in_transaction))


class SqliteBackupTests(TransactionTestCase):
    def test_downloaded_database_is_complete_and_valid(self):
        superuser = get_user_model().objects.create_superuser(
            username="editor", password="test-password"
        )
        Diptych.objects.create(
            title="Демонтаж: Гоголь",
            slug="gogol",
            poem_markdown="текст стихотворения",
            is_published=True,
        )
        self.client.force_login(superuser)

        response = self.client.get(reverse("admin:diptychs_diptych_backup_sqlite"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Disposition"].endswith('.sqlite3"'))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response.content[:16], b"SQLite format 3\x00")

        with tempfile.TemporaryDirectory() as directory:
            backup_path = Path(directory) / "download.sqlite3"
            backup_path.write_bytes(response.content)
            with closing(sqlite3.connect(backup_path)) as backup:
                self.assertEqual(backup.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                poem = backup.execute(
                    "SELECT poem_markdown FROM diptychs_diptych WHERE slug = 'gogol'"
                ).fetchone()
                self.assertEqual(poem, ("текст стихотворения",))
                count = backup.execute("SELECT COUNT(*) FROM auth_user").fetchone()[0]
                self.assertEqual(count, 1)


class ArchiveBackupTests(TestCase):
    def setUp(self):
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)

        superuser = get_user_model().objects.create_superuser(
            username="editor", password="test-password"
        )
        self.client.force_login(superuser)
        source = ArchiveSource.objects.create(
            slug="gogol", title="Gogol document", original_url="https://example.org/doc"
        )
        self.pdf_data = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
        self.capture = ArchiveCapture.objects.create(
            source=source,
            kind=ArchiveCapture.Kind.ORIGINAL_PDF,
            captured_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
            file=SimpleUploadedFile("document.pdf", self.pdf_data),
        )

    def test_archives_download_contains_original_files_and_checksums(self):
        # Unreferenced files are part of a complete archive-media backup too.
        extra = Path(self.media.name) / "extra.txt"
        extra.write_text("Another archived file", encoding="utf-8")

        response = self.client.get(reverse("admin:diptychs_diptych_backup_archives"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.streaming)
        self.assertIn('.zip"', response["Content-Disposition"])
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", response["Cache-Control"])

        with zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content))) as backup:
            name = f"archive-media/{self.capture.file.name}"
            self.assertEqual(backup.read(name), self.pdf_data)
            self.assertEqual(backup.read("archive-media/extra.txt"), b"Another archived file")
            manifest = json.loads(backup.read("archive-manifest.json"))
            self.assertEqual(manifest["format"], "dismantling-archive-backup-v1")
            entry = next(file for file in manifest["files"] if file["path"] == name)
            self.assertEqual(entry["sha256"], hashlib.sha256(self.pdf_data).hexdigest())
            self.assertEqual(entry["bytes"], len(self.pdf_data))

    def test_backup_rejects_modified_archival_file(self):
        path = Path(self.media.name) / self.capture.file.name
        path.write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "checksum or size mismatch"):
            backup_archive_media()

    def test_backup_rejects_missing_archival_file(self):
        path = Path(self.media.name) / self.capture.file.name
        path.unlink()
        with self.assertRaisesRegex(FileNotFoundError, "missing"):
            backup_archive_media()



class CompleteProjectBackupTests(TransactionTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.media_root = self.root / "archive-media"
        self.photo_root = self.root / "photographs"
        self.enterContext(self.settings(
            MEDIA_ROOT=self.media_root, PHOTOGRAPH_ROOT=self.photo_root,
        ))
        self.client.force_login(get_user_model().objects.create_superuser(
            username="editor", password="test-password"
        ))
        diptych = Diptych.objects.create(
            title="Draft poem", slug="gogol", poem_markdown="Unpublished poem"
        )
        source = ArchiveSource.objects.create(
            slug="gogol", title="Private archive", original_url="https://example.org/doc"
        )
        self.pdf_data = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
        self.capture = ArchiveCapture.objects.create(
            source=source, kind=ArchiveCapture.Kind.ORIGINAL_PDF,
            captured_at=datetime(2026, 11, 20, tzinfo=timezone.utc),
            file=SimpleUploadedFile("document.pdf", self.pdf_data),
        )
        image_data = io.BytesIO()
        with Image.new("RGB", (40, 20), "red") as image:
            image.save(image_data, "PNG")
        self.original_data = image_data.getvalue()
        self.photo = Photograph.objects.create(
            diptych=diptych, caption="Documentary caption", author="Photographer",
            license="CC BY 4.0", desktop_placement="document", desktop_x=25,
            desktop_y=140, is_published=False,
            original=SimpleUploadedFile("photo.png", self.original_data),
        )
        # Old and unreferenced media must also be retained for earlier snapshots.
        (self.media_root / "extra.txt").write_bytes(b"Archived extra")
        (self.photo_root / "old.webp").write_bytes(b"Retained photo")
        self.url = reverse("admin:diptychs_diptych_backup_project")

    def test_complete_download_has_valid_database_all_media_and_manifest(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.streaming)
        self.assertIn("dismantling-backup-", response["Content-Disposition"])
        self.assertIn('.zip"', response["Content-Disposition"])
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

        with zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content))) as backup:
            self.assertIsNone(backup.testzip())
            expected = {
                "db.sqlite3",
                f"archive-media/{self.capture.file.name}",
                "archive-media/extra.txt",
                f"photographs/{self.photo.original.name}",
                f"photographs/{self.photo.preview.name}",
                f"photographs/{self.photo.large.name}",
                "photographs/old.webp",
            }
            manifest = json.loads(backup.read("manifest.json"))
            self.assertEqual(manifest["format"], "dismantling-complete-backup-v1")
            self.assertTrue(manifest["created_at"])
            self.assertEqual({entry["path"] for entry in manifest["files"]}, expected)
            self.assertEqual(set(backup.namelist()), expected | {
                "manifest.json", "archive-media/", "photographs/",
            })
            for entry in manifest["files"]:
                content = backup.read(entry["path"])
                self.assertEqual(entry["sha256"], hashlib.sha256(content).hexdigest())
                self.assertEqual(entry["bytes"], len(content))
            self.assertEqual(backup.read(f"archive-media/{self.capture.file.name}"), self.pdf_data)
            self.assertEqual(backup.read(f"photographs/{self.photo.original.name}"), self.original_data)
            for field in (self.photo.preview, self.photo.large):
                self.assertEqual(backup.read(f"photographs/{field.name}"), Path(field.path).read_bytes())

            snapshot_path = self.root / "restored.sqlite3"
            snapshot_path.write_bytes(backup.read("db.sqlite3"))

        with closing(sqlite3.connect(snapshot_path)) as snapshot:
            self.assertEqual(snapshot.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(snapshot.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM auth_user").fetchone()[0], 1)
            self.assertEqual(snapshot.execute("SELECT poem_markdown FROM diptychs_diptych").fetchone(),
                             ("Unpublished poem",))
            self.assertEqual(snapshot.execute(
                "SELECT caption, desktop_placement, desktop_x, desktop_y, is_published "
                "FROM diptychs_photograph"
            ).fetchone(), ("Documentary caption", "document", 25, 140, 0))
            self.assertEqual(snapshot.execute(
                "SELECT file FROM diptychs_archivecapture"
            ).fetchone(), (self.capture.file.name,))

    def test_references_come_from_snapshot_not_live_database(self):
        def snapshot_then_edit(path):
            _snapshot_sqlite(path)
            Photograph.objects.filter(pk=self.photo.pk).update(preview="previews/later.webp")

        with patch("diptychs.exports._snapshot_sqlite", side_effect=snapshot_then_edit):
            with backup_complete_project() as output, zipfile.ZipFile(output) as backup:
                self.assertIn(f"photographs/{self.photo.preview.name}", backup.namelist())
                self.assertNotIn("photographs/previews/later.webp", backup.namelist())

    def test_missing_photo_refuses_complete_download(self):
        Path(self.photo.preview.path).unlink()
        response = self.client.get(self.url)
        self.assertContains(response, "missing from photographs", status_code=409)
        self.assertNotIn("Content-Disposition", response)
        self.assertIn("no-store", response["Cache-Control"])

    def test_empty_photo_refuses_complete_backup(self):
        Path(self.photo.large.path).write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "Photograph file is empty"):
            backup_complete_project()

    def test_missing_or_modified_document_refuses_complete_backup(self):
        path = Path(self.capture.file.path)
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "checksum or size mismatch"):
            backup_complete_project()
        path.unlink()
        with self.assertRaisesRegex(FileNotFoundError, "missing from archive-media"):
            backup_complete_project()

    def test_symlink_is_not_added_to_backup(self):
        (self.photo_root / "unsafe").symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            backup_complete_project()

    def test_unsafe_database_reference_refuses_complete_backup(self):
        Photograph.objects.filter(pk=self.photo.pk).update(preview="../private.webp")
        with self.assertRaisesRegex(ValueError, "Unsafe stored media filename"):
            backup_complete_project()

    def test_empty_project_includes_database_and_media_roots(self):
        self.photo.delete()
        # ArchiveCapture cannot be deleted through the normal admin, but the
        # test can remove its database row to represent an empty project.
        ArchiveCapture.objects.filter(pk=self.capture.pk).delete()
        self.capture.source.delete()
        self.photo.diptych.delete()
        with self.settings(
            MEDIA_ROOT=self.root / "empty-archive",
            PHOTOGRAPH_ROOT=self.root / "empty-photos",
        ):
            with backup_complete_project() as output, zipfile.ZipFile(output) as backup:
                self.assertEqual(set(backup.namelist()), {
                    "db.sqlite3", "archive-media/", "photographs/", "manifest.json",
                })
                self.assertEqual(len(json.loads(backup.read("manifest.json"))["files"]), 1)

    def test_complete_download_uses_get(self):
        self.assertEqual(self.client.post(self.url).status_code, 405)
