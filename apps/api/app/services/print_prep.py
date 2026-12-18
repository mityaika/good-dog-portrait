from __future__ import annotations

import io

from PIL import Image, ImageEnhance, ImageFilter, ImageOps, ImageStat

from app.services.print_catalog import PrintCatalogItem


class PrintPrepError(ValueError):
    pass


class PrintPrepService:
    MASTER_UPSCALE_FACTOR = 4
    MIN_SOURCE_WIDTH = 512
    MIN_SOURCE_HEIGHT = 768
    PRINT_CROP_CENTERING = (0.5, 0.58)

    def render(self, source_bytes: bytes, option: PrintCatalogItem) -> bytes:
        target_size = (option.target_width_px, option.target_height_px)
        with Image.open(io.BytesIO(source_bytes)) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            self._validate_source(image)
            master = self._print_master(image)

            canvas = self._compose_canvas(master, target_size)
            canvas = self._finish_for_matte_paper(canvas)

            output = io.BytesIO()
            canvas.save(output, format="JPEG", quality=94, optimize=True, dpi=(300, 300))
            rendered = output.getvalue()
            self._validate_output(rendered, target_size)
            return rendered

    def _print_master(self, image: Image.Image) -> Image.Image:
        upscale_size = (
            image.width * self.MASTER_UPSCALE_FACTOR,
            image.height * self.MASTER_UPSCALE_FACTOR,
        )
        master = image.resize(upscale_size, Image.Resampling.LANCZOS)
        denoised = master.filter(ImageFilter.MedianFilter(3))
        master = Image.blend(master, denoised, 0.12)
        master = ImageEnhance.Color(master).enhance(1.02)
        master = ImageEnhance.Contrast(master).enhance(1.03)
        return master.filter(ImageFilter.UnsharpMask(radius=1.15, percent=70, threshold=4))

    def _compose_canvas(self, master: Image.Image, target_size: tuple[int, int]) -> Image.Image:
        target_ratio = target_size[0] / target_size[1]
        source_ratio = master.width / master.height
        if abs(source_ratio - target_ratio) <= 0.002:
            return master.resize(target_size, Image.Resampling.LANCZOS)
        return ImageOps.fit(
            master,
            target_size,
            Image.Resampling.LANCZOS,
            centering=self.PRINT_CROP_CENTERING,
        )

    @staticmethod
    def _finish_for_matte_paper(image: Image.Image) -> Image.Image:
        image = ImageEnhance.Contrast(image).enhance(1.035)
        image = ImageEnhance.Sharpness(image).enhance(1.08)
        return image.filter(ImageFilter.UnsharpMask(radius=0.9, percent=55, threshold=5))

    def _validate_source(self, image: Image.Image) -> None:
        if image.width < self.MIN_SOURCE_WIDTH or image.height < self.MIN_SOURCE_HEIGHT:
            raise PrintPrepError("High-quality final image is too small for a reliable print file.")
        center = ImageOps.grayscale(
            image.crop(
                (
                    int(image.width * 0.2),
                    int(image.height * 0.16),
                    int(image.width * 0.8),
                    int(image.height * 0.84),
                )
            )
        )
        contrast = ImageStat.Stat(center).stddev[0]
        edge_signal = ImageStat.Stat(center.filter(ImageFilter.FIND_EDGES)).mean[0]
        if contrast < 4 or edge_signal < 1.2:
            raise PrintPrepError("High-quality final image is too blurry for print.")

    @staticmethod
    def _validate_output(rendered: bytes, target_size: tuple[int, int]) -> None:
        with Image.open(io.BytesIO(rendered)) as image:
            if image.size != target_size:
                raise PrintPrepError("Prepared print file has the wrong dimensions.")
            if image.mode not in {"RGB", "L"}:
                raise PrintPrepError("Prepared print file must be an sRGB JPEG.")
            width, height = image.size
            expected_ratio = target_size[0] / target_size[1]
            actual_ratio = width / height
            if abs(actual_ratio - expected_ratio) > 0.001:
                raise PrintPrepError("Prepared print file has the wrong aspect ratio.")
