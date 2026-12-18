from __future__ import annotations

from app.schemas import PreviewRequest, PreviewResponse, ValidationResult


def test_validation_payload_shape() -> None:
    payload = ValidationResult(
        allowed=True,
        dog_count=1,
        human_count=0,
        quality_score=88,
        face_visible=True,
        reasons=[],
    ).model_dump()
    assert sorted(payload) == [
        "allowed",
        "dog_count",
        "face_visible",
        "human_count",
        "quality_score",
        "reasons",
    ]


def test_preview_response_payload_shape() -> None:
    payload = PreviewResponse(
        preview_set_id="ps_123",
        status="ready",
        images=[
            {
                "id": "pi_1",
                "style_key": "renaissance_noble",
                "slot_index": 0,
                "image_url": "https://example.test/preview.jpg",
                "selected": False,
            }
        ],
    ).model_dump()
    assert payload["preview_set_id"] == "ps_123"
    assert payload["presentation"] == "neutral"
    assert payload["expected_image_count"] == 3
    assert payload["images"][0]["style_key"] == "renaissance_noble"


def test_preview_request_defaults_to_neutral_presentation() -> None:
    payload = PreviewRequest(upload_id="upl_123", style="renaissance_noble").model_dump()

    assert payload["presentation"] == "neutral"


def test_preview_request_accepts_owner_selected_presentation() -> None:
    payload = PreviewRequest(upload_id="upl_123", style="regal_commander", presentation="female").model_dump()

    assert payload["presentation"] == "female"
