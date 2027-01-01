"""Import the eight photographs and attribution from the project's DOCX."""

from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from django.core.exceptions import ValidationError
from django.core.files import File
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from diptychs.models import Diptych, Photograph


# The archive filenames differ from some of the existing diptych slugs.
# Titles also protect against silently matching a photograph to the wrong poem.
PHOTOGRAPHS = {
    "Демонтаж: Пушкин": ("pushkin", "pushkin.jpg", "Памятник Пушкину, автокран и рабочие."),
    "Демонтаж: Чуковский": ("chukovsky", "chukovskiy.jpg", "Участники общественного обсуждения в библиотеке."),
    "Демонтаж: Цветаева": ("tsvetaeva", "tsvetayeva.jpg", "Многоэтажные жилые дома на Троещине."),
    "Демонтаж: Булгаков": ("bulgakov", "bulgakov.jpg", "Памятник Булгакову, укрытый мешками."),
    "Демонтаж: Достоевский": ("dostoevsky", "dostoyevskiy.jpg", "Вход в библиотеку с вывеской «Бібліотека»."),
    "Демонтаж: Чайковский": ("tchaikovsky", "tchaykovskiy.jpg", "Здание музыкальной академии с колоннами."),
    "Демонтаж: Гоголь": ("gogol", "gogol.jpg", "Памятник Гоголю на высоком постаменте."),
    "Демонтаж: Л. Н. Толстой": ("tolstoy", "tolstoy.jpg", "Рабочие монтируют новую надпись на стене станции метро."),
}

WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS = {"w": WORD_NS}
FIELD_PREFIXES = {
    "Подпись:": "caption",
    "Автор / источник:": "credit",
    "Лицензия фотографии:": "license",
    "Комментарий:": "comment",
}


def paragraph_text(element):
    return "".join(node.text or "" for node in element.findall(".//w:t", NS)).strip()


def read_docx_part(document, name):
    # Only the two small XML metadata parts are needed, not the embedded photos.
    if document.getinfo(name).file_size > 2 * 1024 * 1024:
        raise CommandError(f"Unexpectedly large DOCX metadata part: {name}")
    return ET.fromstring(document.read(name))


def parse_credit(credit):
    credit = credit.rstrip(".").strip()
    if credit.endswith("(фотограф не указан)"):
        return "", credit.removesuffix("(фотограф не указан)").strip()
    if credit.endswith("(Wikimedia Commons)"):
        return credit.removesuffix("(Wikimedia Commons)").strip(), "Wikimedia Commons"
    if " / " in credit:
        author, source = credit.split(" / ", 1)
        return author.strip(), source.strip()
    # Keep an unsplit credit rather than guessing who the photographer is.
    return "", credit


def read_metadata(docx_path):
    """Read the actual document and its hyperlink relationships."""
    try:
        with ZipFile(docx_path) as document:
            body = read_docx_part(document, "word/document.xml")
            relationships = read_docx_part(document, "word/_rels/document.xml.rels")
    except (OSError, BadZipFile, KeyError, ET.ParseError, RuntimeError) as exc:
        raise CommandError(f"Cannot read {docx_path}: {exc}") from exc
    links = {
        rel.get("Id"): rel.get("Target", "")
        for rel in relationships if rel.get("Type", "").endswith("/hyperlink")
    }
    sections = {}
    current = None
    for paragraph in body.findall(".//w:body//w:p", NS):
        text = paragraph_text(paragraph)
        if text in PHOTOGRAPHS:
            if text in sections:
                raise CommandError(f"Duplicate DOCX section: {text}")
            current = sections[text] = {}
            continue
        if text.startswith("Демонтаж:"):
            raise CommandError(f"Unrecognized diptych heading in DOCX: {text}")
        if current is None:
            continue
        for prefix, field in FIELD_PREFIXES.items():
            if text.startswith(prefix):
                if field in current:
                    raise CommandError(f"Duplicate metadata field: {text}")
                current[field] = text.removeprefix(prefix).strip()
                break
        for hyperlink in paragraph.findall(".//w:hyperlink", NS):
            label = paragraph_text(hyperlink)
            url = links.get(hyperlink.get(f"{{{REL_NS}}}id"), "")
            if label == "Страница источника":
                current["source_url"] = url
            elif label.startswith("CC BY"):
                current["license_url"] = url

    metadata = {}
    for title, (_, _, alt_text) in PHOTOGRAPHS.items():
        section = sections.get(title, {})
        required = ("caption", "credit", "license", "license_url", "source_url")
        missing = [field for field in required if not section.get(field)]
        if missing:
            raise CommandError(f"{title}: missing DOCX metadata: {', '.join(missing)}")
        author, source = parse_credit(section["credit"])
        caption = section["caption"]
        if section.get("comment"):
            # Retain documentary qualifications, e.g. the unspecified meeting
            # in the Chukovsky image. The original caption remains first.
            caption += "\n\n" + section["comment"]
        metadata[title] = {
            "caption": caption,
            "author": author,
            "source": source,
            "source_url": section["source_url"],
            "license": section["license"],
            "license_url": section["license_url"],
            "alt_text": alt_text,
        }
    return metadata


class Command(BaseCommand):
    help = "Import the eight documentary photographs from a directory with demontazh_fotografii.docx"

    def add_arguments(self, parser):
        parser.add_argument("directory", type=Path, help="Directory containing the eight JPEGs and the DOCX")
        parser.add_argument("--dry-run", action="store_true", help="Validate all inputs without writing files or records")

    def handle(self, *args, **options):
        directory = options["directory"]
        metadata = read_metadata(directory / "demontazh_fotografii.docx")
        pending = []
        skipped = 0

        # Check all inputs before saving any records.
        for title, (slug, filename, _) in PHOTOGRAPHS.items():
            path = directory / filename
            if not path.is_file():
                raise CommandError(f"Missing photograph: {path}")
            try:
                diptych = Diptych.objects.get(slug=slug)
            except Diptych.DoesNotExist as exc:
                raise CommandError(f"No diptych with slug {slug!r}; import the existing editorial database first.") from exc
            if diptych.title.strip() != title:
                raise CommandError(f"{slug}: expected title {title!r}, found {diptych.title!r}")
            if Photograph.objects.filter(diptych=diptych).exists():
                self.stdout.write(f"SKIP {slug}: photograph already exists (unchanged)")
                skipped += 1
                continue
            try:
                with path.open("rb") as raw:
                    photo = Photograph(diptych=diptych, original=File(raw, name=filename), **metadata[title])
                    photo.full_clean()
            except (OSError, ValidationError) as exc:
                raise CommandError(f"{filename}: {exc}") from exc
            pending.append((diptych, path, metadata[title]))
            self.stdout.write(f"READY {slug}: {filename}")

        if options["dry_run"]:
            self.stdout.write(self.style.SUCCESS(
                f"DRY RUN: {len(pending)} ready, {skipped} skipped. No records or files written."
            ))
            return

        written = []
        created = 0
        try:
            with transaction.atomic():
                for diptych, path, fields in pending:
                    # Recheck in case a photo was added during preflight.
                    if Photograph.objects.filter(diptych=diptych).exists():
                        self.stdout.write(f"SKIP {diptych.slug}: photograph already exists (unchanged)")
                        skipped += 1
                        continue
                    with path.open("rb") as raw:
                        photo = Photograph.objects.create(
                            diptych=diptych, original=File(raw, name=path.name), **fields
                        )
                    written.extend((field.storage, field.name) for field in (
                        photo.original, photo.preview, photo.large
                    ))
                    created += 1
        except Exception as exc:
            # The transaction rolls back rows; clean up only files from this run.
            for storage, name in written:
                storage.delete(name)
            raise CommandError(f"Import failed and database changes were rolled back: {exc}") from exc

        self.stdout.write(self.style.SUCCESS(
            f"Imported {created} photographs; skipped {skipped} existing. New photographs remain unpublished."
        ))
