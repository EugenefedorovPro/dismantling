from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from .management.commands.import_photographs import PHOTOGRAPHS, REL_NS, WORD_NS
from .models import Diptych, Photograph
from .test_photographs import make_upload


class ImportPhotographsTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "input"
        self.directory.mkdir()
        self.storage = Path(temp.name) / "storage"
        self.enterContext(self.settings(PHOTOGRAPH_ROOT=self.storage))

        document = ET.Element(f"{{{WORD_NS}}}document")
        body = ET.SubElement(document, f"{{{WORD_NS}}}body")
        relationships = ET.Element("Relationships")

        def paragraph(text, link_label=None, url=None):
            item = ET.SubElement(body, f"{{{WORD_NS}}}p")
            ET.SubElement(item, f"{{{WORD_NS}}}t").text = text
            if link_label:
                link_id = f"rId{len(relationships) + 1}"
                link = ET.SubElement(item, f"{{{WORD_NS}}}hyperlink", {f"{{{REL_NS}}}id": link_id})
                ET.SubElement(link, f"{{{WORD_NS}}}t").text = link_label
                ET.SubElement(relationships, "Relationship", Id=link_id,
                              Type=REL_NS + "/hyperlink", Target=url)

        for title, (slug, filename, _) in PHOTOGRAPHS.items():
            Diptych.objects.create(title=title, slug=slug, poem_markdown="Original poem")
            (self.directory / filename).write_bytes(make_upload(filename, size=(100, 60)).read())
            paragraph(title)
            paragraph("Подпись: Test caption")
            paragraph("Автор / источник: Test author (Wikimedia Commons).")
            paragraph("Лицензия фотографии: ", "CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/")
            paragraph("Ссылки: ", "Страница источника", f"https://example.org/{slug}")
            paragraph("Комментарий: Test note")
        with ZipFile(self.directory / "demontazh_fotografii.docx", "w") as archive:
            archive.writestr("word/document.xml", ET.tostring(document))
            archive.writestr("word/_rels/document.xml.rels", ET.tostring(relationships))

    def run_import(self, **kwargs):
        output = StringIO()
        call_command("import_photographs", self.directory, stdout=output, **kwargs)
        return output.getvalue()

    def test_dry_run_and_import_and_repeat(self):
        self.assertIn("8 ready, 0 skipped", self.run_import(dry_run=True))
        self.assertEqual(Photograph.objects.count(), 0)
        self.assertFalse(self.storage.exists())

        self.assertIn("Imported 8 photographs", self.run_import())
        photo = Photograph.objects.get(diptych__slug="chukovsky")
        self.assertEqual(photo.original_filename, "chukovskiy.jpg")
        self.assertEqual(photo.author, "Test author")
        self.assertEqual(photo.source, "Wikimedia Commons")
        self.assertEqual(photo.source_url, "https://example.org/chukovsky")
        self.assertEqual(photo.license_url, "https://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(photo.caption, "Test caption\n\nTest note")
        self.assertFalse(photo.is_published)
        self.assertEqual(Path(photo.original.path).read_bytes(), (self.directory / "chukovskiy.jpg").read_bytes())

        photo.caption = "Manual correction"
        photo.save(update_fields=["caption"])
        before = sorted(self.storage.rglob("*"))
        self.assertIn("Imported 0 photographs; skipped 8", self.run_import())
        photo.refresh_from_db()
        self.assertEqual(photo.caption, "Manual correction")
        self.assertEqual(before, sorted(self.storage.rglob("*")))
        self.assertEqual(Photograph.objects.count(), 8)
        self.assertEqual(Diptych.objects.filter(poem_markdown="Original poem").count(), 8)

    def test_missing_photo_stops_before_writing(self):
        (self.directory / "tolstoy.jpg").unlink()
        with self.assertRaisesMessage(CommandError, "Missing photograph"):
            self.run_import()
        self.assertEqual(Photograph.objects.count(), 0)
        self.assertFalse(self.storage.exists())

    def test_wrong_diptych_stops_before_writing(self):
        Diptych.objects.filter(slug="tolstoy").update(title="Wrong poem")
        with self.assertRaisesMessage(CommandError, "expected title"):
            self.run_import()
        self.assertEqual(Photograph.objects.count(), 0)

    def test_corrupt_photo_stops_before_writing(self):
        (self.directory / "tolstoy.jpg").write_bytes(b"not a photograph")
        with self.assertRaises(CommandError):
            self.run_import()
        self.assertEqual(Photograph.objects.count(), 0)
        self.assertFalse(self.storage.exists())

    def test_failed_batch_rolls_back_files_and_rows(self):
        real_save = Photograph.save

        def fail_last(photo, *args, **kwargs):
            if photo.diptych.slug == "tolstoy":
                raise OSError("Test storage failure")
            return real_save(photo, *args, **kwargs)

        with patch.object(Photograph, "save", fail_last):
            with self.assertRaisesMessage(CommandError, "rolled back"):
                self.run_import()
        self.assertEqual(Photograph.objects.count(), 0)
        self.assertFalse(any(p.is_file() for p in self.storage.rglob("*")))
