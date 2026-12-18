import io

import pytest
from PIL import Image, ImageOps

from app.services.cleanup_types import CleanupRejected
from app.services.photo_cleanup import decode_photo
from app.services.storage import extension_for_content_type


@pytest.mark.parametrize('format,mime', [('JPEG', 'image/jpeg'), ('PNG', 'image/png'),
                                       ('WEBP', 'image/webp'), ('HEIF', 'image/heic')])
def test_phone_still_formats_decode_at_native_size_with_upright_orientation(format, mime):
    source = Image.new('RGB', (800, 600), 'navy')
    source.paste('orange', (0, 0, 400, 300))
    exif = Image.Exif()
    exif[274] = 6
    output = io.BytesIO()
    source.save(output, format=format, exif=exif.tobytes())
    data = output.getvalue()
    result = decode_photo(data, mime)
    assert result.size == (600, 800)
    assert result.getpixel((450, 100))[0] > 150
    with Image.open(io.BytesIO(data)) as decoded:
        assert result.tobytes() == ImageOps.exif_transpose(decoded).convert('RGB').tobytes()


def test_corrupt_heic_has_safe_rejection():
    with pytest.raises(CleanupRejected, match="couldn't read"):
        decode_photo(b'not an image', 'image/heic')
    assert extension_for_content_type('image/heic') == 'heic'
