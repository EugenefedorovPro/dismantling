"""Export editorial content and back up the database and project media."""

import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from io import StringIO
from pathlib import Path, PureWindowsPath

from django.conf import settings
from django.db import connections, transaction
from django.utils import timezone

from .models import ArchiveCapture, AuthorBiography, Diptych, ProjectDescription


def _write_text(output, label, value):
    """Write Markdown verbatim, separating it clearly from the next field."""
    output.write(f"{label}:\n")
    output.write(value)
    if not value.endswith("\n"):
        output.write("\n")
    output.write("\n")


@transaction.atomic
def export_editorial_texts():
    """Return all editorial content as TXT from one database snapshot."""
    output = StringIO()
    output.write("ДЕМОНТАЖ - EDITORIAL TEXT EXPORT\n\n")

    output.write("=== DIPTYCHS ===\n\n")
    for diptych in Diptych.objects.prefetch_related("excerpts"):
        output.write(f"--- {diptych.title} ---\n")
        output.write(f"Slug: {diptych.slug}\n")
        output.write(f"Poem date: {diptych.poem_date or ''}\n")
        output.write(f"Display order: {diptych.display_order}\n")
        output.write(f"Published: {'yes' if diptych.is_published else 'no'}\n\n")
        _write_text(output, "Poem (Markdown)", diptych.poem_markdown)

        for excerpt in diptych.excerpts.all():
            output.write(f"Document: {excerpt.source_title}\n")
            output.write(f"Source URL: {excerpt.source_url}\n")
            output.write(f"Document language: {excerpt.language}\n")
            output.write(f"Document date: {excerpt.document_date or ''}\n")
            output.write(f"Display order: {excerpt.display_order}\n\n")
            _write_text(output, "Quotation (Markdown)", excerpt.quote_markdown)
        output.write("\n")

    for heading, model in (
        ("AUTHOR BIOGRAPHIES", AuthorBiography),
        ("PROJECT DESCRIPTIONS", ProjectDescription),
    ):
        output.write(f"=== {heading} ===\n\n")
        for record in model.objects.order_by("pk"):
            output.write(f"Record #{record.pk}\n\n")
            _write_text(output, "Russian (Markdown)", record.body_markdown)
            _write_text(output, "Ukrainian (Markdown)", record.body_markdown_uk)
            _write_text(output, "English (Markdown)", record.body_markdown_en)

    return output.getvalue()


def _snapshot_sqlite(backup_path):
    """Use SQLite's online backup API, including when the live DB uses WAL."""
    database = connections["default"]
    if database.vendor != "sqlite":
        raise ValueError("The database backup is only supported for SQLite.")

    database.ensure_connection()
    with closing(sqlite3.connect(backup_path)) as destination:
        database.connection.backup(destination)


def backup_sqlite_database():
    """Return a consistent snapshot, even when the live database uses WAL."""
    with tempfile.TemporaryDirectory(prefix="dismantling-backup-") as temp_dir:
        backup_path = Path(temp_dir) / "backup.sqlite3"
        _snapshot_sqlite(backup_path)
        return backup_path.read_bytes()


def _safe_relative_name(filename):
    path = Path(filename)
    if (
        not path.parts or path.is_absolute() or ".." in path.parts
        or "\\" in filename or PureWindowsPath(filename).drive
    ):
        raise ValueError("Unsafe stored media filename")
    return path.as_posix()


def _archive_expectations(rows):
    return {
        _safe_relative_name(filename): (sha256, size)
        for filename, sha256, size in rows
    }


def _write_zip_file(archive, source, name):
    """Stream file contents and record checksums of exactly the bytes archived."""
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as original, archive.open(
        name, "w", force_zip64=True
    ) as destination:
        before = os.fstat(original.fileno())
        while chunk := original.read(1024 * 1024):
            digest.update(chunk)
            destination.write(chunk)
            size += len(chunk)
        after = os.fstat(original.fileno())
    if (
        size != before.st_size or size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
    ):
        raise ValueError(f"File changed during backup: {name}")
    return {"path": name, "sha256": digest.hexdigest(), "bytes": size}


def _raise_walk_error(error):
    raise error


def _write_media_tree(archive, root, prefix, expected):
    """Add all files, verifying every reference in the supplied database snapshot.

    Archive captures have stored checksums and sizes. Photograph references
    have no stored checksum, so require nonempty files and hash them in the ZIP.
    """
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise ValueError(f"{prefix} root is not a regular directory")

    remaining = expected.copy()
    manifest_files = []
    if root.is_dir():
        for directory, subdirectories, filenames in os.walk(
            root, followlinks=False, onerror=_raise_walk_error
        ):
            folder = Path(directory)
            if any((folder / name).is_symlink() for name in subdirectories):
                raise ValueError(f"{prefix} contains a symbolic link")
            for filename in sorted(filenames):
                path = folder / filename
                if path.is_symlink() or not path.is_file():
                    raise ValueError(f"{prefix} contains an unsafe file")
                relative = _safe_relative_name(path.relative_to(root).as_posix())
                entry = _write_zip_file(archive, path, f"{prefix}/{relative}")
                if relative in remaining:
                    recorded = remaining.pop(relative)
                    if recorded is None:
                        if entry["bytes"] == 0:
                            raise ValueError(f"Photograph file is empty: {relative}")
                    elif recorded != (entry["sha256"], entry["bytes"]):
                        raise ValueError("Archived source checksum or size mismatch")
                manifest_files.append(entry)

    if remaining:
        missing = ", ".join(sorted(remaining))
        raise FileNotFoundError(f"Database-referenced files are missing from {prefix}: {missing}")

    return manifest_files


def _write_manifest(archive, filename, format_name, files, created_at):
    archive.writestr(
        filename,
        json.dumps(
            {
                "format": format_name,
                "created_at": created_at.isoformat(),
                "files": sorted(files, key=lambda entry: entry["path"]),
            },
            ensure_ascii=False,
            indent=2,
        ),
    )


def backup_archive_media():
    """Return a seekable ZIP containing all archive media and a checksum manifest.

    The ZIP is written to a temporary disk file rather than buffered in RAM.
    The caller must close the returned file; Django's FileResponse does so.
    """
    expected = _archive_expectations(
        ArchiveCapture.objects.values_list("file", "sha256", "byte_size")
    )
    output = tempfile.TemporaryFile(mode="w+b")
    try:
        with zipfile.ZipFile(
            output, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
        ) as archive:
            manifest_files = _write_media_tree(
                archive, Path(settings.MEDIA_ROOT), "archive-media", expected
            )
            _write_manifest(
                archive, "archive-manifest.json", "dismantling-archive-backup-v1",
                manifest_files, timezone.now(),
            )
        output.seek(0)
        return output
    except Exception:
        output.close()
        raise


def backup_complete_project():
    """Return a full project-data ZIP, checked against its own database snapshot.

    Existing source and photo files are immutable under normal editorial
    operations. Unreferenced files are included as well so older database
    backups can still refer to them.
    """
    output = tempfile.TemporaryFile(mode="w+b")
    try:
        with tempfile.TemporaryDirectory(prefix="dismantling-project-") as temp_dir:
            snapshot_path = Path(temp_dir) / "db.sqlite3"
            created_at = timezone.now()
            _snapshot_sqlite(snapshot_path)

            # Validate the copy and get media references from the copy, not
            # from separately queried live ORM records.
            with closing(sqlite3.connect(snapshot_path.as_uri() + "?mode=ro", uri=True)) as snapshot:
                if snapshot.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Database snapshot failed its integrity check")
                if snapshot.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("Database snapshot contains invalid foreign keys")

                archives = _archive_expectations(snapshot.execute(
                    "SELECT file, sha256, byte_size FROM diptychs_archivecapture"
                ))
                photos = {}
                for row in snapshot.execute(
                    "SELECT original, preview, large FROM diptychs_photograph"
                ):
                    for filename in row:
                        photos[_safe_relative_name(filename)] = None

            with zipfile.ZipFile(
                output, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
            ) as archive:
                files = [_write_zip_file(archive, snapshot_path, "db.sqlite3")]
                # Include both root folders even when the project has no media.
                archive.writestr("archive-media/", b"")
                archive.writestr("photographs/", b"")
                files.extend(_write_media_tree(
                    archive, Path(settings.MEDIA_ROOT), "archive-media", archives
                ))
                files.extend(_write_media_tree(
                    archive, Path(settings.PHOTOGRAPH_ROOT), "photographs", photos
                ))
                _write_manifest(
                    archive, "manifest.json", "dismantling-complete-backup-v1",
                    files, created_at,
                )
        output.seek(0)
        return output
    except Exception:
        output.close()
        raise
