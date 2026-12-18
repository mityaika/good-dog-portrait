from __future__ import annotations

from app.services.prompt import HARD_CONSTRAINTS, IDENTITY_INVARIANTS, TRANSFORMATION_REQUIREMENTS, PromptBuilder
from app.services.styles import PRESENTATIONS, STYLE_TEMPLATES, visible_styles


def test_prompt_builder_includes_required_blocks_for_each_style() -> None:
    builder = PromptBuilder()
    for style_key, template in STYLE_TEMPLATES.items():
        variants = {builder.build(style_key, presentation=option) for option in PRESENTATIONS}
        assert len(variants) == len(PRESENTATIONS)
        for presentation in PRESENTATIONS:
            prompt = builder.build(style_key, presentation=presentation)
            assert "Invariant identity block" in prompt
            assert "Transformation requirements:" in prompt
            assert template.style_block in prompt
            assert template.presentation_blocks[presentation] in prompt
            assert "Style:" in prompt
            assert "Presentation:" in prompt
            assert "Composition:" in prompt
            assert "Hard constraints:" in prompt
            for invariant in IDENTITY_INVARIANTS:
                assert invariant in prompt
            for requirement in TRANSFORMATION_REQUIREMENTS:
                assert requirement in prompt
            for constraint in HARD_CONSTRAINTS:
                assert constraint in prompt


def test_prompt_builder_rejects_photo_inside_frame_outputs() -> None:
    prompt = PromptBuilder().build("rococo_azure", presentation="female")

    assert "repaint the dog in the requested medium" in prompt
    assert "never embed a copy of the source photo" in prompt
    assert "exclude framed photos, cards, posters, screens and gallery mockups" in prompt
    assert "no frame, mat or border" in prompt


def test_prompt_builder_rejects_unknown_style() -> None:
    try:
        PromptBuilder().build("cat_queen")
    except ValueError as exc:
        assert "Unknown style" in str(exc)
    else:
        raise AssertionError("unknown styles must fail")


def test_prompt_builder_uses_female_presentation_constraints() -> None:
    prompt = PromptBuilder().build("regal_commander", presentation="female")

    assert "Presentation: feminine, with a jeweled clasp" in prompt
    assert "Exclude suits, ties and military uniforms" in prompt


def test_prompt_builder_uses_baroque_red_style() -> None:
    prompt = PromptBuilder().build("baroque_red", presentation="female")

    assert "crimson curtains" in prompt
    assert "strong chiaroscuro" in prompt
    assert "Presentation: feminine, with a garnet pendant" in prompt


def test_visible_styles_hide_compatibility_aliases() -> None:
    visible_keys = [style.key for style in visible_styles()]

    assert len(visible_keys) == 8
    assert visible_keys == [
        "renaissance_noble",
        "naval_commander",
        "rococo_gold",
        "florentine_ivory",
        "rococo_azure",
        "rococo_pink",
        "regal_commander",
        "baroque_red",
    ]
    assert "fine_art_studio" in STYLE_TEMPLATES
    assert "art_deco" not in visible_keys
    assert PromptBuilder().build("fine_art_studio")
    assert PromptBuilder().build("art_deco")


def test_first_two_styles_preserve_uploaded_dog_identity() -> None:
    rococo_prompt = PromptBuilder().build("rococo_gold", presentation="neutral")
    naval_prompt = PromptBuilder().build("naval_commander", presentation="male")

    for prompt in (rococo_prompt, naval_prompt):
        assert "the original breed, never a sample breed" in prompt
    assert "Golden Retriever" not in rococo_prompt
    assert "German Shepherd" not in naval_prompt
    assert "Naval Commander. Paint in oils" in naval_prompt


def test_naval_commander_keeps_canine_anatomy_in_every_presentation_and_legacy_alias() -> None:
    builder = PromptBuilder()
    for presentation in PRESENTATIONS:
        prompt = builder.build("naval_commander", presentation=presentation)
        assert prompt == builder.build("german_shepherd", presentation=presentation)
        assert "four-legged dog" in prompt
        assert "furry chest" in prompt
        assert "paws on a cushion" in prompt
        assert "sleeveless navy dog cape" in prompt and "brass anchor fastener" in prompt
        assert "Exclude upright human bodies" in prompt
        assert "admiral coat" not in prompt and "epaulettes" not in prompt


def test_previous_breed_style_keys_remain_hidden_compatibility_aliases() -> None:
    visible_keys = [style.key for style in visible_styles()]

    assert "golden_retriever" not in visible_keys
    assert "german_shepherd" not in visible_keys
    assert PromptBuilder().build("golden_retriever")
    assert PromptBuilder().build("german_shepherd")


def test_new_light_styles_include_distinct_style_and_presentation_rules() -> None:
    florentine_prompt = PromptBuilder().build("florentine_ivory", presentation="female")
    rococo_prompt = PromptBuilder().build("rococo_azure", presentation="neutral")
    rococo_pink_prompt = PromptBuilder().build("rococo_pink", presentation="female")

    assert "ivory plaster arch" in florentine_prompt
    assert "sage and cream" in florentine_prompt
    assert "Presentation: feminine, with a gilt laurel pendant" in florentine_prompt
    assert "Rococo Azure. Use powder blue oils" in rococo_prompt
    assert "curled shell motifs" in rococo_prompt
    assert "pale blue curtain" in rococo_prompt
    assert "Presentation: neutral, with pearl trim" in rococo_prompt
    assert "the original breed, never a sample breed" in florentine_prompt
    assert "no cartoon, anime or sticker effects" in rococo_prompt
    assert "Rococo Pink. Paint blush pink oils" in rococo_pink_prompt
    assert "rose silk curtains" in rococo_pink_prompt
    assert "Presentation: feminine, with a pearl flower" in rococo_pink_prompt
    assert PromptBuilder().build("modern_gallery")


def test_prompt_builder_rejects_unknown_presentation() -> None:
    try:
        PromptBuilder().build("regal_commander", presentation="mascot")
    except ValueError as exc:
        assert "Unknown presentation" in str(exc)
    else:
        raise AssertionError("unknown presentations must fail")
