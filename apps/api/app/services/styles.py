"""Illustrative style instructions for the local review edition."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Literal

PetPresentation = Literal["neutral", "female", "male"]
PRESENTATIONS: tuple[PetPresentation, ...] = ("neutral", "female", "male")


@dataclass(frozen=True)
class StyleTemplate:
    key: str
    name: str
    description: str
    style_block: str
    presentation_blocks: dict[PetPresentation, str]
    visible: bool = True

    def block_for(self, presentation: PetPresentation) -> str:
        try:
            presentation_block = self.presentation_blocks[presentation]
        except KeyError as exc:
            raise ValueError(f"Unknown presentation: {presentation}") from exc
        return f"{self.style_block}\n{presentation_block}"


def _presentations(neutral: str, female: str, male: str) -> dict[PetPresentation, str]:
    return {
        "neutral": f"Presentation: neutral, with {neutral}.",
        "female": f"Presentation: feminine, with {female}. Exclude suits, ties and military uniforms.",
        "male": f"Presentation: masculine, with {male}.",
    }


_NAVAL_COMMANDER = StyleTemplate(
    key="naval_commander",
    name="Naval Commander",
    description="Your dog wears a navy mantle with gold braid and a brass anchor clasp.",
    style_block=(
        "Style: Naval Commander. Paint in oils. "
        "Keep a four-legged dog with a furry chest and paws on a cushion. "
        "Use a sleeveless navy dog cape with a brass anchor fastener. Exclude upright human bodies."
    ),
    presentation_blocks=_presentations("gold braid", "fine gold cord", "wide gold braid"),
)


STYLE_TEMPLATES: dict[str, StyleTemplate] = {
    "rococo_gold": StyleTemplate(
        key="rococo_gold",
        name="Rococo Gold",
        description="Warm Rococo gold, soft ivory fabric, and bright Florentine charm.",
        style_block="Style: Rococo Gold. Paint gold flourishes and ivory silk in warm light.",
        presentation_blocks=_presentations("ivory piping", "a gold rosette", "a bronze buckle"),
    ),
    "florentine_ivory": StyleTemplate(
        key="florentine_ivory",
        name="Florentine Ivory",
        description="Ivory Florentine light, pale gold, soft sage, and delicate laurel detail.",
        style_block="Style: Florentine Ivory. Set an ivory plaster arch behind the dog in sage and cream.",
        presentation_blocks=_presentations("laurel leaves", "a gilt laurel pendant", "a braided laurel band"),
    ),
    "rococo_azure": StyleTemplate(
        key="rococo_azure",
        name="Rococo Azure",
        description="Powder-blue Rococo light, ivory lace, pearl detail, and airy palace charm.",
        style_block="Style: Rococo Azure. Use powder blue oils, curled shell motifs and a pale blue curtain.",
        presentation_blocks=_presentations("pearl trim", "an ivory lace bow", "a blue velvet band"),
    ),
    "rococo_pink": StyleTemplate(
        key="rococo_pink",
        name="Rococo Pink",
        description="Blush-pink Rococo light, ivory lace, pearl detail, and soft floral palace charm.",
        style_block="Style: Rococo Pink. Paint blush pink oils with rose silk curtains and flowers.",
        presentation_blocks=_presentations("ivory trim", "a pearl flower", "burgundy piping"),
    ),
    "art_deco": StyleTemplate(
        key="art_deco",
        name="Art Deco",
        description="Hidden compatibility style for historical Art Deco previews.",
        style_block="Style: Art Deco. Draw a fan of gold lines against a dark geometric backdrop.",
        presentation_blocks=_presentations("a gold border on the collar", "a scalloped collar", "a chevron collar"),
        visible=False,
    ),
    "naval_commander": _NAVAL_COMMANDER,
    "renaissance_noble": StyleTemplate(
        key="renaissance_noble",
        name="Renaissance Noble",
        description="Old-master wardrobe, warm gallery lighting, and noble portrait mood.",
        style_block="Style: Renaissance Noble. Use warm light, dark velvet and a distant landscape.",
        presentation_blocks=_presentations("a linen ruff", "a lace ruff", "a pleated ruff"),
    ),
    "regal_commander": StyleTemplate(
        key="regal_commander",
        name="Regal Court",
        description="Royal fabric, ceremonial detail, gold accents, and dramatic palace mood.",
        style_block="Style: Regal Court. Set a gold canopy in a shadowed throne room.",
        presentation_blocks=_presentations("a velvet collar", "a jeweled clasp", "a royal crest"),
    ),
    "baroque_red": StyleTemplate(
        key="baroque_red",
        name="Baroque Red",
        description="Crimson drapery, dramatic baroque light, ornate gold, and theatrical depth.",
        style_block="Style: Baroque Red. Use strong chiaroscuro and crimson curtains with gold details.",
        presentation_blocks=_presentations("a red ribbon", "a garnet pendant", "a gold chain"),
    ),
    "fine_art_studio": StyleTemplate(
        key="fine_art_studio",
        name="Fine-Art Studio",
        description="Photoreal studio lighting, clean backdrop, and subtle editorial accessories.",
        style_block="Style: Fine-Art Studio. Aim for a lifelike portrait with a softbox and a plain backdrop.",
        presentation_blocks=_presentations("a plain collar", "a silk ribbon", "a leather collar"),
        visible=False,
    ),
    "golden_retriever": StyleTemplate(
        key="golden_retriever",
        name="Golden Retriever",
        description="Compatibility alias for Rococo Gold.",
        style_block="Style: Rococo Gold. Paint gold flourishes and ivory silk in warm light.",
        presentation_blocks=_presentations("ivory piping", "a gold rosette", "a bronze buckle"),
        visible=False,
    ),
    "german_shepherd": replace(
        _NAVAL_COMMANDER,
        key="german_shepherd",
        name="German Shepherd",
        description="Compatibility alias for Naval Commander.",
        visible=False,
    ),
    "modern_gallery": StyleTemplate(
        key="modern_gallery",
        name="Modern Gallery",
        description="Compatibility alias for Art Deco.",
        style_block="Style: Art Deco. Draw a fan of gold lines against a dark geometric backdrop.",
        presentation_blocks=_presentations("a gold border on the collar", "a scalloped collar", "a chevron collar"),
        visible=False,
    ),
}

VISIBLE_STYLE_ORDER = (
    "renaissance_noble",
    "naval_commander",
    "rococo_gold",
    "florentine_ivory",
    "rococo_azure",
    "rococo_pink",
    "regal_commander",
    "baroque_red",
)


def visible_styles() -> list[StyleTemplate]:
    return [STYLE_TEMPLATES[key] for key in VISIBLE_STYLE_ORDER]


def get_style(style_key: str) -> StyleTemplate:
    try:
        return STYLE_TEMPLATES[style_key]
    except KeyError as exc:
        raise ValueError(f"Unknown style: {style_key}") from exc


def normalize_presentation(presentation: str | None) -> PetPresentation:
    value = presentation or "neutral"
    if value in PRESENTATIONS:
        return value
    raise ValueError(f"Unknown presentation: {presentation}")


def title_for_style(style_key: str) -> str:
    template = STYLE_TEMPLATES.get(style_key)
    return template.name if template is not None else style_key.replace("_", " ").title()
