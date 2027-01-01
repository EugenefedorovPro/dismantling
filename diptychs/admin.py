import sqlite3

from django import forms
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db import models
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_GET

from .exports import (
    backup_archive_media,
    backup_complete_project,
    backup_sqlite_database,
    export_editorial_texts,
)
from .models import (
    ArchiveCapture,
    ArchiveSource,
    AuthorBiography,
    Diptych,
    DocumentExcerpt,
    Photograph,
    ProjectDescription,
)


class DocumentExcerptInline(admin.StackedInline):
    model = DocumentExcerpt
    extra = 1
    ordering = ("display_order", "pk")
    autocomplete_fields = ("archive_source",)
    formfield_overrides = {
        models.TextField: {"widget": forms.Textarea(attrs={"rows": 12})}
    }


class PhotographForm(forms.ModelForm):
    class Meta:
        model = Photograph
        fields = "__all__"
        # There is no public media URL. Display an authorized preview separately.
        widgets = {"original": forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"})}


class PhotographInline(admin.StackedInline):
    model = Photograph
    form = PhotographForm
    extra = 1
    max_num = 1
    fields = (
        "original", "stored_image", "caption", "author", "source", "source_url",
        "license", "license_url", "alt_text", "is_published",
        "desktop_placement", "desktop_x", "desktop_y",
    )
    readonly_fields = ("stored_image",)
    formfield_overrides = {
        models.TextField: {"widget": forms.Textarea(attrs={"rows": 3})}
    }

    @admin.display(description="Stored image")
    def stored_image(self, obj):
        if not obj or not obj.pk or not obj.preview:
            return "No photograph uploaded."
        url = reverse("admin:diptychs_diptych_photo_preview", args=[obj.pk])
        return format_html(
            '{} ({} × {} px) · <a href="{}" target="_blank" rel="noopener">View preview</a>',
            obj.original_filename, obj.width, obj.height, url,
        )


@admin.register(Diptych)
class DiptychAdmin(admin.ModelAdmin):
    list_display = ("title", "slug", "poem_date", "display_order", "is_published")
    list_editable = ("display_order", "is_published")
    list_filter = ("is_published",)
    search_fields = ("title", "slug", "poem_markdown")
    inlines = [PhotographInline, DocumentExcerptInline]
    fieldsets = [
        (None, {"fields": ("title", "slug", "poem_date", "poem_markdown")}),
        ("Publication", {"fields": ("display_order", "is_published")}),
    ]

    def get_urls(self):
        export_urls = [
            path(
                "backup-project/",
                self.admin_site.admin_view(require_GET(self.backup_project)),
                name="diptychs_diptych_backup_project",
            ),
            path(
                "photo-preview/<int:photo_id>/",
                self.admin_site.admin_view(require_GET(self.photo_preview)),
                name="diptychs_diptych_photo_preview",
            ),
            path(
                "export-texts/",
                self.admin_site.admin_view(self.export_texts),
                name="diptychs_diptych_export_texts",
            ),
            path(
                "backup-sqlite/",
                self.admin_site.admin_view(self.backup_sqlite),
                name="diptychs_diptych_backup_sqlite",
            ),
            path(
                "backup-archives/",
                self.admin_site.admin_view(self.backup_archives),
                name="diptychs_diptych_backup_archives",
            ),
        ]
        return export_urls + super().get_urls()

    def photo_preview(self, request, photo_id):
        if not (
            request.user.has_perm("diptychs.view_photograph")
            or request.user.has_perm("diptychs.change_photograph")
        ):
            raise PermissionDenied
        photograph = get_object_or_404(Photograph, pk=photo_id)
        if not self.has_view_or_change_permission(request, photograph.diptych):
            raise PermissionDenied
        if not photograph.preview:
            raise Http404("Photograph preview unavailable")
        try:
            opened = photograph.preview.open("rb")
        except OSError:
            raise Http404("Photograph preview unavailable") from None
        response = FileResponse(opened, content_type="image/webp")
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @staticmethod
    def _require_superuser(request):
        # The database includes Django user accounts and session data.
        if not request.user.is_superuser:
            raise PermissionDenied

    def export_texts(self, request):
        self._require_superuser(request)
        response = HttpResponse(
            export_editorial_texts(), content_type="text/plain; charset=utf-8"
        )
        filename = f"dismantling-texts-{timezone.localdate():%Y-%m-%d}.txt"
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response["Cache-Control"] = "no-store"
        return response

    def backup_sqlite(self, request):
        self._require_superuser(request)
        response = HttpResponse(
            backup_sqlite_database(), content_type="application/vnd.sqlite3"
        )
        filename = f"dismantling-{timezone.localdate():%Y-%m-%d}.sqlite3"
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response["Cache-Control"] = "no-store"
        return response

    def backup_project(self, request):
        self._require_superuser(request)
        try:
            archive = backup_complete_project()
        except (OSError, ValueError, sqlite3.Error) as error:
            response = HttpResponse(
                f"Complete backup failed: {error}",
                status=409, content_type="text/plain; charset=utf-8",
            )
        else:
            filename = f"dismantling-backup-{timezone.localdate():%Y-%m-%d}.zip"
            response = FileResponse(
                archive, as_attachment=True, filename=filename, content_type="application/zip"
            )
        response["Cache-Control"] = "no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response

    def backup_archives(self, request):
        self._require_superuser(request)
        archive = backup_archive_media()
        filename = f"dismantling-archive-files-{timezone.localdate():%Y-%m-%d}.zip"
        response = FileResponse(
            archive, as_attachment=True, filename=filename, content_type="application/zip"
        )
        response["Cache-Control"] = "no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response


class SingletonMarkdownAdmin(admin.ModelAdmin):
    fieldsets = (
        ("Russian (original)", {"fields": ("body_markdown",)}),
        ("Ukrainian", {"fields": ("body_markdown_uk",)}),
        ("English", {"fields": ("body_markdown_en",)}),
    )
    formfield_overrides = {
        models.TextField: {"widget": forms.Textarea(attrs={"rows": 18})}
    }

    def has_add_permission(self, request):
        # Each site-wide text page has one editable record.
        return super().has_add_permission(request) and not self.model.objects.exists()


@admin.register(AuthorBiography)
class AuthorBiographyAdmin(SingletonMarkdownAdmin):
    pass


@admin.register(ProjectDescription)
class ProjectDescriptionAdmin(SingletonMarkdownAdmin):
    pass


class ArchiveCaptureInline(admin.TabularInline):
    model = ArchiveCapture
    extra = 0
    can_delete = False
    fields = ("kind", "captured_at", "sha256", "byte_size")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(ArchiveSource)
class ArchiveSourceAdmin(admin.ModelAdmin):
    list_display = ("title", "slug", "is_public", "capture_count")
    list_filter = ("is_public",)
    search_fields = ("title", "slug", "original_url")
    fields = ("slug", "title", "original_url", "is_public")
    inlines = [ArchiveCaptureInline]

    def capture_count(self, obj):
        return obj.captures.count()

    capture_count.short_description = "Copies"

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ArchiveCapture)
class ArchiveCaptureAdmin(admin.ModelAdmin):
    list_display = ("source", "kind", "captured_at", "byte_size", "sha256")
    list_filter = ("kind", "captured_at")
    autocomplete_fields = ("source",)
    fields = ("source", "kind", "captured_at", "file")

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

