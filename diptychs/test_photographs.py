from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from .models import Diptych, Photograph


def make_upload(name="photo.jpg", size=(2000, 1200), orientation=None):
    data = BytesIO()
    with Image.new("RGB", size, "red") as image:
        options = {}
        if orientation:
            exif = image.getexif()
            exif[274] = orientation
            options["exif"] = exif
        image.save(data, format="JPEG", **options)
    return SimpleUploadedFile(name, data.getvalue(), content_type="image/jpeg")


class PhotographTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(self.settings(PHOTOGRAPH_ROOT=self.root))
        self.diptych = Diptych.objects.create(
            title="Демонтаж: Пушкин", slug="pushkin",
            poem_markdown="Poem", is_published=True,
        )

    def create_photograph(self, upload=None, **kwargs):
        return Photograph.objects.create(
            diptych=self.diptych,
            original=upload if upload is not None else make_upload(),
            **kwargs,
        )

    def test_storage_preserves_original_and_generates_derivatives(self):
        upload = make_upload()
        original_bytes = upload.read()
        upload.seek(0)
        photo = self.create_photograph(upload, caption="Caption", license="CC BY 4.0")
        photo.refresh_from_db()
        self.assertEqual(photo.original_filename, "photo.jpg")
        self.assertEqual((photo.width, photo.height), (2000, 1200))
        self.assertEqual(Path(photo.original.path).read_bytes(), original_bytes)
        self.assertEqual(Path(photo.original.name).parent, Path("originals"))
        for field, folder, size in (
            (photo.preview, "previews", (800, 480)),
            (photo.large, "large", (1600, 960)),
        ):
            with Image.open(field.path) as image:
                self.assertEqual(image.format, "WEBP")
                self.assertEqual(image.size, size)
            self.assertEqual(Path(field.name).parent, Path(folder))
        self.assertFalse(photo.is_published)
        self.assertEqual(self.diptych.photograph.pk, photo.pk)

    def test_portrait_orientation_and_no_upscaling(self):
        photo = self.create_photograph(make_upload(size=(600, 300), orientation=6))
        self.assertEqual((photo.width, photo.height), (300, 600))
        for field in (photo.preview, photo.large):
            with Image.open(field.path) as image:
                self.assertEqual(image.size, (300, 600))
                self.assertNotIn(274, image.getexif())

    def test_metadata_edit_does_not_rewrite_files(self):
        photo = self.create_photograph()
        before = (photo.original.name, photo.preview.name, photo.large.name)
        with patch("diptychs.models.web_copy") as render:
            photo.caption = "New caption"
            photo.save(update_fields=["caption"])
            render.assert_not_called()
        photo.refresh_from_db()
        self.assertEqual(before, (photo.original.name, photo.preview.name, photo.large.name))
        self.assertEqual(photo.caption, "New caption")

    def test_replacement_uses_new_version_and_keeps_previous_files(self):
        photo = self.create_photograph()
        before = [Path(field.path) for field in (photo.original, photo.preview, photo.large)]
        photo.original = make_upload("new.jpg", size=(500, 900))
        photo.save(update_fields=["original"])
        photo.refresh_from_db()
        self.assertEqual(photo.original_filename, "new.jpg")
        self.assertEqual((photo.width, photo.height), (500, 900))
        for field, old in zip((photo.original, photo.preview, photo.large), before):
            self.assertNotEqual(Path(field.path), old)
            self.assertTrue(old.is_file())

    def test_invalid_images_do_not_create_records_or_files(self):
        for upload in (
            SimpleUploadedFile("bad.jpg", b"<html>not an image</html>"),
            make_upload("wrong.png"),
        ):
            with self.subTest(name=upload.name):
                with self.assertRaises(ValidationError):
                    self.create_photograph(upload)
        self.assertFalse(Photograph.objects.exists())
        self.assertFalse(list(self.root.rglob("*")))

    def test_size_and_pixel_limits(self):
        with patch("diptychs.photographs.MAX_BYTES", 10):
            with self.assertRaises(ValidationError):
                self.create_photograph(make_upload())
        with patch("diptychs.photographs.MAX_PIXELS", 100):
            with self.assertRaises(ValidationError):
                self.create_photograph(make_upload())
        self.assertFalse(Photograph.objects.exists())

    def test_one_photo_per_diptych(self):
        self.create_photograph()
        with self.assertRaises(ValidationError):
            self.create_photograph()
        self.assertEqual(Photograph.objects.count(), 1)

    def test_unpublished_photograph_stays_private(self):
        photo = self.create_photograph(caption="UNIQUE PHOTO CAPTION")
        detail = self.client.get(reverse("diptych-detail", args=[self.diptych.slug]))
        self.assertNotContains(detail, photo.caption)
        self.assertNotContains(detail, 'class="diptych-photograph"')
        self.assertEqual(self.client.get(reverse("photograph-preview", args=[self.diptych.slug])).status_code, 404)

    def test_published_photograph_appears_between_poem_and_documents(self):
        self.diptych.poem_date = "2026-10-30"
        self.diptych.save()
        photo = self.create_photograph(
            caption="A caption with <script> & notes", author="Photographer",
            source="Source organization", source_url="https://example.org/source",
            license="CC BY 4.0", license_url="https://creativecommons.org/licenses/by/4.0/",
            alt_text="View of the monument", is_published=True,
        )
        detail = self.client.get(reverse("diptych-detail", args=[self.diptych.slug]))
        self.assertContains(detail, 'class="diptych-photograph"')
        self.assertContains(detail, f'src="{reverse("photograph-preview", args=[self.diptych.slug])}"')
        self.assertContains(detail, 'alt="View of the monument"')
        self.assertContains(detail, "A caption with &lt;script&gt; &amp; notes")
        self.assertContains(detail, photo.author)
        self.assertContains(detail, 'href="https://example.org/source"')
        self.assertContains(detail, 'href="https://creativecommons.org/licenses/by/4.0/"')
        html = detail.content.decode()
        self.assertLess(html.index('30.10.2026'), html.index('class="diptych-photograph"'))
        self.assertLess(html.index('class="diptych-photograph"'), html.index('class="documents"'))
        self.assertNotContains(self.client.get(reverse("index")), 'class="diptych-photograph"')
        self.assertContains(self.client.get("/pushkin/"), 'class="diptych-photograph"')

    def test_desktop_placement_defaults(self):
        photo = self.create_photograph()
        self.assertEqual(photo.desktop_placement, Photograph.DesktopPlacement.POEM)
        self.assertIsNone(photo.desktop_x)
        self.assertEqual(photo.desktop_horizontal_position, 0)
        self.assertEqual(photo.desktop_y, 44)
        self.assertEqual(photo.desktop_width_limit, 400)
        photo.desktop_placement = Photograph.DesktopPlacement.CENTER
        self.assertEqual(photo.desktop_horizontal_position, 50)
        photo.desktop_x = 0
        self.assertEqual(photo.desktop_horizontal_position, 0)
        photo.desktop_x = 100
        self.assertEqual(photo.desktop_horizontal_position, 100)
        photo.width, photo.height = 300, 600
        self.assertEqual(photo.desktop_width_limit, 240)

    def test_invalid_desktop_placement_and_coordinates(self):
        photo = self.create_photograph()
        for field, value in (("desktop_placement", "absolute"), ("desktop_x", -1),
                             ("desktop_x", 101), ("desktop_y", -1), ("desktop_y", 401)):
            with self.subTest(field=field, value=value):
                photo.refresh_from_db()
                setattr(photo, field, value)
                with self.assertRaises(ValidationError) as error:
                    photo.save()
                self.assertIn(field, error.exception.message_dict)

    def test_placement_below_document_or_both_columns(self):
        photo = self.create_photograph(is_published=True)
        url = reverse("diptych-detail", args=[self.diptych.slug])
        photo.desktop_placement = Photograph.DesktopPlacement.DOCUMENT
        photo.desktop_x = 75
        photo.desktop_y = 120
        photo.save()
        response = self.client.get(url)
        html = response.content.decode()
        self.assertContains(response, '<figure class="diptych-photograph"', count=1)
        self.assertLess(html.index('</section>'), html.index('<figure class="diptych-photograph"'))
        self.assertContains(response, '--photo-width: 400px; --photo-x: 75; --photo-gap: 120px')

        photo.desktop_placement = Photograph.DesktopPlacement.CENTER
        photo.desktop_x = None
        photo.save()
        response = self.client.get(url)
        html = response.content.decode()
        self.assertContains(response, '<figure class="diptych-photograph diptych-photograph--center"', count=1)
        self.assertEqual(html.count('<figure'), 1)
        self.assertLess(html.index('</section>'), html.index('<figure'))
        self.assertContains(response, '--photo-width: 400px; --photo-x: 50; --photo-gap: 120px')

    def test_public_preview_serves_only_webp(self):
        photo = self.create_photograph(is_published=True)
        url = reverse("photograph-preview", args=[self.diptych.slug])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/webp")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(b"".join(response.streaming_content), Path(photo.preview.path).read_bytes())
        self.assertEqual(self.client.head(url).status_code, 200)
        self.assertEqual(self.client.post(url).status_code, 405)
        for field in (photo.original, photo.large, photo.preview):
            self.assertEqual(self.client.get("/photographs/" + field.name).status_code, 404)
            with self.assertRaises(NotImplementedError):
                _ = field.url

    def test_public_preview_revoked_when_photo_unpublished(self):
        photo = self.create_photograph(is_published=True)
        url = reverse("photograph-preview", args=[self.diptych.slug])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        response.close()
        photo.is_published = False
        photo.save(update_fields=["is_published"])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get(reverse("diptych-detail", args=[self.diptych.slug])),
                               'class="diptych-photograph"')

    def test_unpublished_diptych_prevents_preview_access(self):
        self.create_photograph(is_published=True)
        self.diptych.is_published = False
        self.diptych.save(update_fields=["is_published"])
        self.assertEqual(self.client.get(reverse("photograph-preview", args=[self.diptych.slug])).status_code, 404)
        self.assertEqual(self.client.get(reverse("diptych-detail", args=[self.diptych.slug])).status_code, 404)

    def test_missing_preview_hides_figure_and_returns_404(self):
        photo = self.create_photograph(is_published=True)
        Path(photo.preview.path).unlink()
        self.assertEqual(self.client.get(reverse("photograph-preview", args=[self.diptych.slug])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("diptych-detail", args=[self.diptych.slug])),
                               'class="diptych-photograph"')

    def test_diptych_without_photograph(self):
        self.assertNotContains(self.client.get(reverse("diptych-detail", args=[self.diptych.slug])),
                               'class="diptych-photograph"')
        self.assertEqual(self.client.get(reverse("photograph-preview", args=[self.diptych.slug])).status_code, 404)

    def admin_login(self):
        user = get_user_model().objects.create_superuser("admin", password="local-test")
        self.client.force_login(user)

    def test_admin_upload_and_metadata_edit(self):
        self.admin_login()
        url = reverse("admin:diptychs_diptych_change", args=[self.diptych.pk])
        page = self.client.get(url)
        self.assertContains(page, 'name="photograph-0-original"')
        response = self.client.post(url, {
            "title": self.diptych.title, "slug": self.diptych.slug,
            "poem_markdown": self.diptych.poem_markdown,
            "display_order": 0, "is_published": "on",
            "photograph-TOTAL_FORMS": 1, "photograph-INITIAL_FORMS": 0,
            "photograph-MIN_NUM_FORMS": 0, "photograph-MAX_NUM_FORMS": 1,
            "photograph-0-original": make_upload(),
            "photograph-0-caption": "New photo",
            "photograph-0-source_url": "https://example.org/photo",
            "photograph-0-license": "CC BY 4.0",
            "photograph-0-desktop_placement": "poem",
            "photograph-0-desktop_x": "",
            "photograph-0-desktop_y": 44,
            "excerpts-TOTAL_FORMS": 0, "excerpts-INITIAL_FORMS": 0,
            "excerpts-MIN_NUM_FORMS": 0, "excerpts-MAX_NUM_FORMS": 1000,
            "_save": "Save",
        })
        self.assertRedirects(response, reverse("admin:diptychs_diptych_changelist"))
        photo = Photograph.objects.get(diptych=self.diptych)
        self.assertEqual(photo.caption, "New photo")
        self.assertContains(self.client.get(url), "View preview")
        self.assertEqual(Diptych.objects.get(pk=self.diptych.pk).poem_markdown, "Poem")

        response = self.client.post(url, {
            "title": self.diptych.title, "slug": self.diptych.slug,
            "poem_markdown": self.diptych.poem_markdown,
            "display_order": 0, "is_published": "on",
            "photograph-TOTAL_FORMS": 1, "photograph-INITIAL_FORMS": 1,
            "photograph-MIN_NUM_FORMS": 0, "photograph-MAX_NUM_FORMS": 1,
            "photograph-0-id": photo.pk, "photograph-0-diptych": self.diptych.pk,
            "photograph-0-caption": "Updated caption",
            "photograph-0-desktop_placement": "document",
            "photograph-0-desktop_x": 65,
            "photograph-0-desktop_y": 120,
            "excerpts-TOTAL_FORMS": 0, "excerpts-INITIAL_FORMS": 0,
            "excerpts-MIN_NUM_FORMS": 0, "excerpts-MAX_NUM_FORMS": 1000,
            "_save": "Save",
        })
        self.assertRedirects(response, reverse("admin:diptychs_diptych_changelist"))
        photo.refresh_from_db()
        self.assertEqual(photo.caption, "Updated caption")
        self.assertEqual(photo.desktop_placement, Photograph.DesktopPlacement.DOCUMENT)
        self.assertEqual(photo.desktop_x, 65)
        self.assertEqual(photo.desktop_y, 120)
        self.assertTrue(Path(photo.original.path).is_file())

    def test_admin_preview_requires_permissions_and_serves_webp(self):
        photo = self.create_photograph()
        url = reverse("admin:diptychs_diptych_photo_preview", args=[photo.pk])
        self.assertEqual(self.client.get(url).status_code, 302)
        staff = get_user_model().objects.create_user("staff", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.admin_login()
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/webp")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(b"".join(response.streaming_content), Path(photo.preview.path).read_bytes())
        self.assertEqual(self.client.post(url).status_code, 405)
        Path(photo.preview.path).unlink()
        self.assertEqual(self.client.get(url).status_code, 404)
