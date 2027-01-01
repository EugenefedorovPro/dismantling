"""Private photograph storage and preparation of web-sized copies."""

from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from PIL import Image, ImageOps


MAX_BYTES = 50 * 1024 * 1024
MAX_PIXELS = 40_000_000
FORMATS = {
    "JPEG": {".jpg", ".jpeg"},
    "PNG": {".png"},
    "WEBP": {".webp"},
}


class PhotographStorage(FileSystemStorage):
    @property
    def base_location(self):
        return str(settings.PHOTOGRAPH_ROOT)

    @property
    def location(self):
        return str(Path(self.base_location).resolve())

    def url(self, name):
        # Photographs (including drafts) must be served through authorized views.
        raise NotImplementedError("Photographs do not have direct media URLs.")


def photograph_storage():
    return PhotographStorage()


def load_photograph(file):
    """Validate the upload and return a decoded, correctly oriented image."""
    if file.size > MAX_BYTES:
        raise ValidationError("Photographs must be 50 MiB or smaller.")
    try:
        file.seek(0)
        with Image.open(file) as image:
            if Path(file.name).suffix.lower() not in FORMATS.get(image.format, set()):
                raise ValidationError("Upload a JPEG, PNG or WebP photograph with the matching extension.")
            if image.width * image.height > MAX_PIXELS:
                raise ValidationError("Photographs must be 40 megapixels or smaller.")
            if getattr(image, "n_frames", 1) != 1:
                raise ValidationError("Animated images are not supported.")
            # Decode now to reject corrupt or truncated images before saving.
            image.load()
            return ImageOps.exif_transpose(image)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValidationError("The uploaded file is not a readable photograph.") from exc
    finally:
        file.seek(0)


def web_copy(image, max_side):
    """Encode a copy as WebP, preserving aspect ratio and avoiding upscaling."""
    has_alpha = "A" in image.getbands() or "transparency" in image.info
    mode = "RGBA" if has_alpha else "RGB"
    with image.convert(mode) as resized:
        resized.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buffer = BytesIO()
        # Preserve a compatible RGB color profile, but omit EXIF and other
        # original metadata from the web copies. The original stays untouched.
        profile = image.info.get("icc_profile") if image.mode in ("RGB", "RGBA") else None
        resized.save(buffer, format="WEBP", quality=85, icc_profile=profile)
        return ContentFile(buffer.getvalue())
