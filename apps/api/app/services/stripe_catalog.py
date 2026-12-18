from __future__ import annotations


def parse_stripe_id_map(raw_value: str | None, *, setting_name: str) -> dict[str, str]:
    raw_value = str(raw_value or "").strip()
    if not raw_value:
        return {}

    identifiers: dict[str, str] = {}
    for entry in raw_value.replace("\n", ",").split(","):
        entry = entry.strip()
        if not entry:
            continue
        key, separator, identifier = entry.partition("=")
        key = key.strip().lower()
        identifier = identifier.strip()
        if not separator or not key or not identifier:
            raise ValueError(f"{setting_name} entries must use sku=identifier.")
        identifiers[key] = identifier
    return identifiers


def configured_stripe_id(
    raw_value: str | None,
    sku: str,
    *,
    product_type: str,
    setting_name: str,
) -> str | None:
    identifiers = parse_stripe_id_map(raw_value, setting_name=setting_name)
    normalized_sku = sku.strip().lower()
    for key in (f"{product_type}:{normalized_sku}", normalized_sku, product_type, "*"):
        identifier = identifiers.get(key)
        if identifier:
            return identifier
    return None
