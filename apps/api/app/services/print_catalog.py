from __future__ import annotations

from dataclasses import dataclass

HD_PRICE_AMOUNT_CENTS = 999
HD_CREDIT_AMOUNT_CENTS = HD_PRICE_AMOUNT_CENTS


@dataclass(frozen=True)
class PrintCatalogItem:
    sku: str
    title: str
    size_label: str
    provider_product_id: int
    provider_variant_id: int
    retail_amount_cents: int
    width_in: int
    height_in: int
    target_width_px: int
    target_height_px: int

    @property
    def charged_amount_cents(self) -> int:
        return max(0, self.retail_amount_cents - HD_CREDIT_AMOUNT_CENTS)

    @property
    def hd_credit_amount_cents(self) -> int:
        return HD_CREDIT_AMOUNT_CENTS


PRINT_CATALOG: tuple[PrintCatalogItem, ...] = (
    PrintCatalogItem(
        sku="poster_8x12",
        title="Printed poster",
        size_label="8x12 in.",
        provider_product_id=1,
        provider_variant_id=48490,
        retail_amount_cents=3999,
        width_in=8,
        height_in=12,
        target_width_px=2400,
        target_height_px=3600,
    ),
    PrintCatalogItem(
        sku="poster_12x18",
        title="Printed poster",
        size_label="12x18 in.",
        provider_product_id=1,
        provider_variant_id=3876,
        retail_amount_cents=4999,
        width_in=12,
        height_in=18,
        target_width_px=3600,
        target_height_px=5400,
    ),
    PrintCatalogItem(
        sku="poster_16x24",
        title="Printed poster",
        size_label="16x24 in.",
        provider_product_id=1,
        provider_variant_id=48495,
        retail_amount_cents=5999,
        width_in=16,
        height_in=24,
        target_width_px=4800,
        target_height_px=7200,
    ),
)

LEGACY_PRINT_CATALOG: tuple[PrintCatalogItem, ...] = (
    PrintCatalogItem(
        sku="poster_8x10",
        title="Printed poster",
        size_label="8x10 in.",
        provider_product_id=1,
        provider_variant_id=4463,
        retail_amount_cents=4499,
        width_in=8,
        height_in=10,
        target_width_px=2400,
        target_height_px=3000,
    ),
    PrintCatalogItem(
        sku="poster_11x14",
        title="Printed poster",
        size_label="11x14 in.",
        provider_product_id=1,
        provider_variant_id=14125,
        retail_amount_cents=4999,
        width_in=11,
        height_in=14,
        target_width_px=3300,
        target_height_px=4200,
    ),
    PrintCatalogItem(
        sku="poster_16x20",
        title="Printed poster",
        size_label="16x20 in.",
        provider_product_id=1,
        provider_variant_id=3877,
        retail_amount_cents=5999,
        width_in=16,
        height_in=20,
        target_width_px=4800,
        target_height_px=6000,
    ),
)


def visible_print_options() -> list[PrintCatalogItem]:
    return list(PRINT_CATALOG)


def get_print_option(sku: str) -> PrintCatalogItem:
    normalized = sku.strip().lower()
    for option in (*PRINT_CATALOG, *LEGACY_PRINT_CATALOG):
        if option.sku == normalized:
            return option
    raise ValueError("Print size not found.")
