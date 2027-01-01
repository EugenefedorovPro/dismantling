# Dismantling

A minimal Django starter for the literary diptych project **ДЕМОНТАЖ**.
It uses SQLite to store all editorial content, Django Admin to edit poems and
documentary quotations in Markdown, and custom CSS/vanilla JavaScript for the
public pages. There are no example literary texts: add your own through Admin.

## Run locally on Debian

Requirements: Docker Engine with the Docker Compose plugin.

If you already initialized `~/Documents/dismantling` locally, update it:

```bash
cd ~/Documents/dismantling
git pull --ff-only origin main
docker compose up --build -d
docker compose exec web python manage.py createsuperuser
```

For a new checkout, use:

```bash
git clone git@github.com:EugenefedorovPro/dismantling.git
cd dismantling
docker compose up --build -d
docker compose exec web python manage.py createsuperuser
```

- Website: http://127.0.0.1:8088/
- Admin: http://127.0.0.1:8088/admin/

In Django Admin, open **Diptychs**, create a record, enter a Latin URL slug,
paste your Markdown poem, add one or more documentary excerpts (with URLs),
and select **Is published**. The title page and diptych page update when saved.

### Documentary photographs

In Django Admin, edit a diptych and open the **Photograph** section. Upload a
JPEG, PNG or WebP file (up to 50 MiB and 40 megapixels), and enter the caption,
photographer, source, source URL, license, license URL and alternative text as
available. A diptych can have zero or one photograph. After saving, the
**View preview** link opens an admin-only WebP copy.

The original is stored byte-for-byte. Two WebP versions have maximum sides of
800 and 1600 pixels, respect the original orientation and are never upscaled.
The original and copies live under `/data/photographs/` in Docker Compose
(`originals/`, `previews/`, and `large/`). Non-Compose installations can set
`DJANGO_PHOTOGRAPH_ROOT`; the default is `photographs/` in the project directory.

#### Bulk import the eight project photographs

Place the eight original JPEGs and `demontazh_fotografii.docx` together in
one directory. The importer reads the captions, credits and hyperlink
relationships from the DOCX and matches the filenames to the eight existing
diptych slugs. It keeps editorial comments after the caption and generates
the WebP copies exactly as for a manual upload. No external files are fetched.

With the existing Compose database and feature image:

```bash
PHOTO_DIR="$HOME/Downloads/Dismantling/photos_for_nerus_journal"
docker compose run --rm --no-deps --volume "$PHOTO_DIR:/import/photos:ro" web \
  python manage.py import_photographs /import/photos --dry-run
docker compose run --rm --no-deps --volume "$PHOTO_DIR:/import/photos:ro" web \
  python manage.py import_photographs /import/photos
```

Run the dry run first. The command needs the current database with all eight
diptychs already present. It validates the pending imports before writing,
creates new records as unpublished, skips existing photograph records without
changing them, and leaves all local input files untouched. Re-running the
command is safe. It never creates or modifies literary texts.

Photographs default to unpublished. Review the attribution, license and preview
in Django Admin before selecting **Is published**. A photograph appears only
when both the photograph and its diptych are published.

#### Individual photograph placement

Edit each photograph in the diptych's admin form. Three fields control its
desktop layout:

- **Desktop placement**: below the poem (left column), below the document
  (right column), or below both columns.
- **Desktop horizontal position (%)**: 0 aligns with the left edge of the
  selected area, 50 centers the figure, and 100 aligns with its right edge.
  Leave blank for the default alignment (left within a column, centered
  below both). The photo and caption move together.
- **Desktop vertical gap (px)**: extra space below the selected text area
  (0–400 pixels, default 44).

Existing photographs keep the original under-poem placement by default.
These controls are relative to the responsive grid, so text and images
cannot overlap when the viewport changes. On small screens, the page uses
a single column and normal spacing instead of the desktop coordinates.
Photos anchored below the poem appear before the document; photos anchored
below the document or both columns appear after the document.

The page serves only the optimized WebP preview via a publication-checked
Django view. There is no public media directory, and the original and large
versions are not publicly accessible yet. Unpublishing a photograph or diptych
hides the photograph and disables access to its preview URL.

Replacing an image creates new files and keeps the previous files on disk so
older database backups can still refer to them. Removing a photograph record
also leaves its files in storage. Do not use Git to store photograph uploads.
Use **Backup complete project (.zip)** in Django Admin to download the
database, archived documents and the entire photographs directory together.
The separate archive ZIP still covers document archives only. A code
deployment does not transfer locally uploaded photographs or editorial
records to production.

### Export texts and back up the database and archives

Log in to the Django Admin **homepage** as a superuser. The **Project exports**
section has four one-click downloads for the site:

- **Backup complete project (.zip)**: a full project-data backup containing
  `db.sqlite3`, `archive-media/`, `photographs/` and `manifest.json`.
  This is the recommended backup when photographs or archived documents are in use.

- **Export all texts (.txt)**: a UTF-8 text file containing all poems (including
  unpublished drafts), document quotations and sources, author biographies,
  project descriptions, and available translations.
- **Backup database (.sqlite3)**: a consistent copy of the entire SQLite
  database, including accounts and other Django tables, made using SQLite's
  online backup API. Treat this file as sensitive and store it securely.
- **Backup archive files (.zip)**: all files from `/data/archive-media`, including
  unpublished source copies, with a SHA-256 manifest. This ZIP uses an
  `archive-media/` folder so it can be restored beside `db.sqlite3`.

All four downloads are restricted to superusers. They do not change site data.

The complete project ZIP uses SQLite's online backup API and checks database
integrity and foreign keys. It checks media references against the included
database snapshot, verifies stored document sizes and checksums, and refuses
to complete if a referenced file is missing or a referenced photograph is
empty. The original photographs and their WebP versions, including unpublished
and unreferenced files, are preserved. The SHA-256 manifest records the size
and digest of each archived file including the SQLite snapshot.

The archive is built on temporary disk storage, so sufficient free temporary
space is needed. The site can remain online. Normal editorial operations keep
existing media files immutable; avoid manually changing or deleting media
while a backup is being created. Media files added after the snapshot may
also be included.

This is a project-data backup, not a server or code backup: it does not include
the deployment configuration, `.env`, or application code. Store it securely
offline because the database contains user accounts, sessions, and unpublished
material. For a filesystem restore, extract and verify the ZIP in a separate
directory, stop the web application, retain a backup of existing data, and
restore the three data components into the configured database and media
locations before starting the app. Use the matching application revision
(or a compatible newer revision with migrations).

### Preserving original source documents

The site can preserve a dated copy of each cited documentary source separately
from the poem and its quotation. The archive retains the source URL, capture
date, original file, and a SHA-256 checksum. Copies are immutable: capturing a
new version adds a new file rather than overwriting an old one.

Every imported source starts **private**. A superuser can review it at
`/archive/<slug>/` while logged in, and then enable **Is public** under
**Archive sources** in Django Admin after checking copyright and fidelity.
Only public archives appear beneath the quoted documents as:

`Источник · Архивная копия · Скачать документ`

Archive files are stored separately from SQLite, in `/data/archive-media` when
using Docker Compose. The **Backup database (.sqlite3)** button does **not**
contain archived PDF, HTML, or image files. Download **Backup complete project
(.zip)** or retain the separate SQLite and **Backup archive files (.zip)**
downloads together with the photograph files. Keep backups off the server. The archive backup
checks recorded file sizes and SHA-256 hashes before completing, and refuses
to produce an incomplete backup if a database-referenced file is missing.

To prepare a collection from an editorial TXT export, run the optional capture
helper on an internet-connected machine with Python, WeasyPrint and
BeautifulSoup installed:

```bash
python tools/capture_archives.py dismantling-texts.txt source-archives.zip
```

The helper downloads original PDFs byte-for-byte. For webpages it stores the
original HTML response and a readable PDF rendering. The rendered PDF is **not**
a pixel-exact browser screenshot; external scripts are not executed and
third-party resources are not fetched. Keep the original HTML as supporting
evidence. The source may still change before capture, so the capture timestamp
is not the original publication timestamp.

Transfer the ZIP to the server's persistent `/data` directory and import it:

```bash
docker compose exec web python manage.py import_archive_bundle /data/source-archives.zip --dry-run
docker compose exec web python manage.py import_archive_bundle /data/source-archives.zip
```

The import matches the original URL and diptych slug against the **existing**
editorial database, verifies each SHA-256 digest, and skips identical copies
on repeated imports. It never modifies poems, quotations, or source URLs.

The local port is bound to `127.0.0.1`, so the test site is not exposed to your
LAN. Change `WEB_PORT` in `.env` to use another port (copy `.env.example`
to `.env` first). You do **not** need an `.env` file for local testing.

```bash
docker compose logs -f web            # read logs
docker compose down                   # stop containers; keep SQLite data
docker compose up -d                  # start again
docker compose exec web python manage.py test  # run tests
```

SQLite is stored in the named Docker volume `sqlite_data`, not in the Git
repository. **Do not run `docker compose down -v`** unless you intend to delete
the database volume and its contents. Back up the database separately.

## Development and deployment notes

- Python 3.13, Django 5.2 LTS, Gunicorn, WhiteNoise, Markdown-It-Py.
- SQLite: `Diptych` (poem, date, order, publication flag) and `DocumentExcerpt`
  (one or more verbatim quotations, with titles and source URLs).
- The Markdown renderer escapes raw HTML and avoids unsafe link schemes.
  Soft line breaks in poems are rendered as actual line breaks.
- HTML templates live in `templates/`, CSS/JS in `static/`, models and Admin
  in `diptychs/`.
- Django's built-in Admin provides editing. A live Markdown preview can be
  added later; it is not included in this initial starter.
- The included design is a functional starting point, not a finalized visual
  treatment for the title page or diptychs. The named fonts currently use
  system fallbacks until local font files are added.
- The Compose configuration is intended for **local testing**. Before a
  public deployment, set a unique `DJANGO_SECRET_KEY`, set `DJANGO_DEBUG=0`,
  configure `DJANGO_ALLOWED_HOSTS`, HTTPS/reverse-proxy settings, and database
  backups. The HTTPS reverse proxy (Nginx) is **not** included here.
- Application source code lives in GitHub. Your production texts reside only
  in the SQLite database unless you export or back them up. Archive files, if
  enabled, live alongside the database on the persistent data volume.

## CI/CD for the kant VPS

GitHub Actions can automatically deploy a tested push to `main` to
`dismantle.rhyme.kyiv.ua` on the `kant` VPS. See
[deploy/README.md](deploy/README.md) for the one-time setup of production
environment variables, the dedicated SSH key, GitHub environment secrets,
Cloudflare DNS, and Nginx. Nothing is deployed until those prerequisites
are configured and the workflow is merged into `main`.

