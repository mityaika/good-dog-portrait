"""Local face detection/redaction with a conservative local dog-box exclusion guard.

YuNet and NanoDet checkpoints come from OpenCV Zoo. NanoDet decoding follows its
Apache-2.0 reference implementation; see docs/licenses/opencv-zoo-nanodet.txt.
This reduces face exposure; detection cannot guarantee complete anonymization.
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from pathlib import Path

from PIL import Image

from app.config import settings
from app.services.cleanup_types import CleanupRejected, CleanupUnavailable

ZOO_REVISION = "47534e27c9851bb1128ccc0102f1145e27f23f98"
MODELS = {
    "face_detection_yunet_2023mar.onnx": (
        "face_detection_yunet", "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    ),
    "object_detection_nanodet_2022nov.onnx": (
        "object_detection_nanodet", "4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186",
    ),
}


def checked_models(directory):
    paths = []
    for name, (_, digest) in MODELS.items():
        path = Path(directory) / name
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError("Local privacy checkpoint checksum mismatch")
        paths.append(str(path))
    return paths


def redact_faces(image, faces, dogs):
    """Coordinates are native pixels. Never mutate the original or blend retained pixels."""
    if not faces:
        return image, 0
    if not dogs:
        raise CleanupRejected("We could not protect your dog during face masking. Try another photo.")
    masks = []
    for left, top, right, bottom in faces:
        pad = max(4, math.ceil(max(right - left, bottom - top) * .25))
        box = (max(0, math.floor(left - pad)), max(0, math.floor(top - pad)),
               min(image.width, math.ceil(right + pad)), min(image.height, math.ceil(bottom + pad)))
        if box[2] <= box[0] or box[3] <= box[1]:
            raise CleanupRejected("A detected face could not be masked safely. Try another photo.")
        for dl, dt, dr, db in dogs:
            guard = max(8, math.ceil(max(dr - dl, db - dt) * .20))
            if max(box[0], dl - guard) < min(box[2], dr + guard) and max(box[1], dt - guard) < min(box[3], db + guard):
                raise CleanupRejected("Face masking could cover your dog. Try another photo or turn off face masking.")
        masks.append(box)
    result = image.copy()
    for box in masks:
        result.paste((240, 237, 229), box)
    return result, len(masks)


class FacePrivacyService:
    def __init__(self):
        self.lock = threading.Lock()
        self.loaded_directory = None

    def preload(self):
        with self.lock:
            self._load()

    def _load(self):
        directory = settings.photo_face_privacy_model_dir
        if not directory:
            raise CleanupUnavailable("Local face masking is unavailable. Try again later or turn it off.")
        if self.loaded_directory == directory:
            return
        try:
            import cv2

            face_path, dog_path = checked_models(directory)
            cv2.setNumThreads(1)
            self.face_model = cv2.FaceDetectorYN.create(face_path, "", (1024, 1024), .9, .3, 5000)
            self.dog_model = cv2.dnn.readNet(dog_path)
            self.loaded_directory = directory
        except Exception as exc:
            raise CleanupUnavailable("Local face masking is unavailable. Please try again later.") from exc

    def prepare(self, image, deadline):
        if not self.lock.acquire(timeout=max(0, min(5, deadline - time.monotonic()))):
            raise CleanupUnavailable("Face masking is busy. Please try again later.")
        try:
            self._load()
            faces = self._faces(image, deadline)
            if not faces:
                return image, 0
            dogs = self._dogs(image)
            if time.monotonic() >= deadline:
                raise CleanupUnavailable("Face masking timed out. Please try again later.")
            return redact_faces(image, faces, dogs)
        finally:
            self.lock.release()

    def _faces(self, image, deadline):
        import cv2
        import numpy as np

        faces = []
        # Full-context analysis plus overlapping native tiles catches small faces.
        overview = image.copy()
        overview.thumbnail((1024, 1024))
        views = [(overview, 0, 0, image.width / overview.width, image.height / overview.height)]
        if max(image.size) > 1024:
            for y in range(0, image.height, 896):
                for x in range(0, image.width, 896):
                    views.append((image.crop((x, y, min(x + 1024, image.width), min(y + 1024, image.height))),
                                  x, y, 1, 1))
        for patch, x, y, sx, sy in views:
            if time.monotonic() >= deadline:
                raise CleanupUnavailable("Face masking timed out. Please try again later.")
            bgr = cv2.cvtColor(np.asarray(patch), cv2.COLOR_RGB2BGR)
            self.face_model.setInputSize(patch.size)
            _, found = self.face_model.detect(bgr)
            for face in [] if found is None else found:
                left, top, width, height = map(float, face[:4])
                box = (x + left * sx, y + top * sy, x + (left + width) * sx, y + (top + height) * sy)
                if not all(math.isfinite(value) for value in box):
                    raise CleanupUnavailable("Local face detection returned invalid coordinates.")
                # Deduplicate overlapping detections of the same face across tiles.
                overlap = next((i for i, (a, b, c, d) in enumerate(faces)
                                if max(box[0], a) < min(box[2], c) and max(box[1], b) < min(box[3], d)), None)
                if overlap is None:
                    faces.append(box)
                else:
                    a, b, c, d = faces[overlap]
                    faces[overlap] = (min(a, box[0]), min(b, box[1]), max(c, box[2]), max(d, box[3]))
                if len(faces) > 20:
                    raise CleanupRejected("Too many faces need masking. Please choose another photo.")
        return faces

    def _dogs(self, image):
        import cv2
        import numpy as np

        # Letterbox to the checkpoint's 416px input, keeping explicit native mapping.
        ratio = min(416 / image.width, 416 / image.height)
        width, height = round(image.width * ratio), round(image.height * ratio)
        x, y = (416 - width) // 2, (416 - height) // 2
        canvas = Image.new("RGB", (416, 416))
        canvas.paste(image.resize((width, height)), (x, y))
        pixels = cv2.cvtColor(np.asarray(canvas), cv2.COLOR_RGB2BGR).astype(np.float32)
        pixels = (pixels - np.array([103.53, 116.28, 123.675])) / np.array([57.375, 57.12, 58.395])
        self.dog_model.setInput(cv2.dnn.blobFromImage(pixels.astype(np.float32)))
        outputs = self.dog_model.forward(self.dog_model.getUnconnectedOutLayersNames())
        # This pinned checkpoint exposes three heads (the upstream helper also lists
        # stride 64 but silently truncates zip to the three actual output pairs).
        if len(outputs) != 6:
            raise CleanupUnavailable("Local dog detection returned an unsupported output shape.")
        boxes, scores = [], []
        for stride, cls, distances in zip((8, 16, 32), outputs[::2], outputs[1::2], strict=True):
            cls, distances = cls.reshape(-1, 80), distances.reshape(-1, 4, 8)
            weights = np.exp(distances - distances.max(axis=2, keepdims=True))
            distances = ((weights / weights.sum(axis=2, keepdims=True)) @ np.arange(8)) * stride
            gx, gy = np.meshgrid(np.arange(416 // stride), np.arange(416 // stride))
            anchors = np.column_stack((gx.ravel(), gy.ravel())) * stride + .5 * (stride - 1)
            dog_scores = cls[:, 16]  # COCO dog class, zero based.
            for anchor, distance, score in zip(anchors, distances, dog_scores, strict=True):
                if score >= .25:
                    boxes.append([anchor[0] - distance[0], anchor[1] - distance[1],
                                  distance[0] + distance[2], distance[1] + distance[3]])
                    scores.append(float(score))
        if not scores or max(scores) < .5:
            return []
        keep = cv2.dnn.NMSBoxes(boxes, scores, .25, .6)
        return [((boxes[i][0] - x) / (width / image.width), (boxes[i][1] - y) / (height / image.height),
                 (boxes[i][0] + boxes[i][2] - x) / (width / image.width),
                 (boxes[i][1] + boxes[i][3] - y) / (height / image.height)) for i in np.asarray(keep).ravel()]


face_privacy = FacePrivacyService()
