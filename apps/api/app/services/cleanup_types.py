from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas import ValidationResult


class CleanupRejected(ValueError):
    """The photo cannot be prepared without losing dog detail."""


class CleanupUnavailable(RuntimeError):
    """No acceptance is possible while a required check is unavailable."""


class Box(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    left: float = Field(ge=0, le=1)
    top: float = Field(ge=0, le=1)
    right: float = Field(ge=0, le=1)
    bottom: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.left >= self.right or self.top >= self.bottom:
            raise ValueError("Empty region")
        return self

    def pixels(self, size: tuple[int, int]) -> tuple[int, int, int, int]:
        width, height = size
        return (
            math.floor(self.left * width),
            math.floor(self.top * height),
            math.ceil(self.right * width),
            math.ceil(self.bottom * height),
        )

    def contains(self, other: Box) -> bool:
        return (
            self.left <= other.left
            and self.top <= other.top
            and self.right >= other.right
            and self.bottom >= other.bottom
        )


class PhotoAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dog_count: int = Field(ge=0)
    other_animal_count: int = Field(ge=0)
    human_parts_present: bool
    human_regions: list[Box] = Field(max_length=6)
    dog_box: Box | None
    face_chest_box: Box | None
    face_visible: bool
    quality_score: int = Field(
        ge=0, le=100,
        description="Photographic clarity on a 0-100 scale, never 0-10. 70 is usable; 90 is very clear; 9 is unusable.",
    )
    dog_occluded: bool = Field(description=(
        "True only when visible human pixels cover dog anatomy from in front. "
        "A person behind/beside the dog, overlapping boxes, grass or water is not human occlusion. "
        "Ambiguous contact must also set uncertain=true."
    ))
    uncertain: bool
    is_real_photo: bool


class PhotoVerification(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    one_dog: bool
    no_human_parts: bool
    no_other_animals: bool
    face_visible: bool
    all_visible_dog_preserved: bool
    face_reference_complete: bool
    boundaries_clean: bool
    uncertain: bool
    quality_score: int = Field(
        ge=0, le=100,
        description="Photographic clarity on a 0-100 scale, never 0-10. 70 is usable; 90 is very clear; 9 is unusable.",
    )


class ImagePoint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class HumanPart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    view: int = Field(ge=1, le=7)
    description: str = Field(min_length=1, max_length=160)
    box: Box
    point: ImagePoint

    @model_validator(mode="after")
    def point_inside_box(self) -> Self:
        if not (self.box.left <= self.point.x <= self.box.right and self.box.top <= self.point.y <= self.box.bottom):
            raise ValueError("Human prompt point is outside its region")
        return self


class HumanInspection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    inspected_views: list[int] = Field(min_length=1, max_length=7)
    human_parts: list[HumanPart] = Field(max_length=12)
    uncertain: bool


@dataclass(frozen=True)
class PreparedPhoto:
    reference: bytes
    face: bytes
    thumbnail: bytes
    method: Literal["none", "crop", "mask"]
    validation: ValidationResult
    width: int
    height: int
    faces_masked: int = 0
    face_privacy_requested: bool = False
