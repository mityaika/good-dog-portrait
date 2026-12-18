from __future__ import annotations

import hashlib
import io
import math
import multiprocessing
import threading
import time
from pathlib import Path

from PIL import Image

from app.services.cleanup_types import CleanupRejected, CleanupUnavailable

MOBILESAM_REVISION = "f706ad9c4eb7f219c00d9050e46328518ffb65d2"
MOBILESAM_SHA256 = "6dbb90523a35330fedd7f1d3dfc66f995213d81b29a5ca8108dbcdd4e37d6c2f"
MOBILESAM_URL = f"https://raw.githubusercontent.com/ChaoningZhang/MobileSAM/{MOBILESAM_REVISION}/weights/mobile_sam.pt"


def verify_checkpoint(path: str) -> None:
    with Path(path).open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != MOBILESAM_SHA256:
            raise ValueError("MobileSAM checkpoint checksum mismatch")


def _mask_process(connection, checkpoint: str) -> None:
    try:
        verify_checkpoint(checkpoint)
        import numpy as np
        import torch
        from mobile_sam import SamPredictor, sam_model_registry

        torch.set_num_threads(1)
        model = sam_model_registry["vit_t"](checkpoint=checkpoint).to(device="cpu").eval()
        predictor = SamPredictor(model)
        connection.send("ready")
        while True:
            request = connection.recv()
            size, pixels, box, excluded = request[:4]
            included = request[4] if len(request) > 4 else []
            image = np.asarray(Image.frombytes("RGB", size, pixels))
            predictor.set_image(image)
            prompts = [*included, *excluded]
            points = np.asarray(prompts, dtype=np.float32) if prompts else None
            labels = np.asarray([1] * len(included) + [0] * len(excluded), dtype=np.int32) if prompts else None
            masks, scores, _ = predictor.predict(
                box=np.asarray(box),
                point_coords=points,
                point_labels=labels,
                multimask_output=False,
                return_logits=True,
            )
            logits = masks[0]
            stability = float((logits > 1).sum() / max(1, (logits > -1).sum()))
            mask = Image.fromarray((logits > 0).astype(np.uint8) * 255)
            output = io.BytesIO()
            mask.save(output, format="PNG")
            connection.send((output.getvalue(), float(scores[0]), stability))
            predictor.reset_image()
    except (EOFError, BrokenPipeError):
        pass
    except Exception:
        try:
            connection.send("unavailable")
        except (EOFError, BrokenPipeError, OSError):
            pass
    finally:
        connection.close()


class DogMaskWorker:
    """One preloaded CPU process per API process. Timeouts terminate inference."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process = None
        self._connection = None

    def start(self, checkpoint: str) -> None:
        with self._lock:
            self._stop()
            context = multiprocessing.get_context("spawn")
            parent, child = context.Pipe()
            self._connection = parent
            self._process = context.Process(target=_mask_process, args=(child, checkpoint), daemon=True)
            self._process.start()
            child.close()
            try:
                if not parent.poll(60) or parent.recv() != "ready":
                    raise RuntimeError("MobileSAM failed to preload")
            except Exception:
                self._stop()
                raise

    def _stop(self) -> None:
        if self._process is not None:
            if self._process.is_alive():
                self._process.terminate()
            self._process.join(timeout=2)
            self._process.close()
            self._process = None
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def stop(self) -> None:
        with self._lock:
            self._stop()

    def segment(
        self, image: Image.Image, box: tuple, excluded: list, deadline: float, *, included: list | None = None,
    ) -> Image.Image:
        if not self._lock.acquire(timeout=max(0, deadline - time.monotonic())):
            raise CleanupUnavailable("Photo cleanup is busy. Please try again later.")
        try:
            if time.monotonic() >= deadline:
                raise CleanupUnavailable("Photo cleanup timed out. Please try again later.")
            if self._process is None or not self._process.is_alive():
                raise CleanupUnavailable("Photo cleanup is temporarily unavailable. Please try again later.")
            connection = self._connection
            connection.send((image.size, image.tobytes(), box, excluded, included or []))
            if not connection.poll(max(0, deadline - time.monotonic())):
                self._stop()
                raise CleanupUnavailable("Photo cleanup timed out. Please try again later.")
            result = connection.recv()
            if not isinstance(result, tuple):
                self._stop()
                raise CleanupUnavailable("Photo cleanup is temporarily unavailable. Please try again later.")
            data, score, stability = result
            if not math.isfinite(score) or not math.isfinite(stability) or score < 0.90 or stability < 0.95:
                raise CleanupRejected("We could not separate the dog from people confidently. Try another photo.")
            with Image.open(io.BytesIO(data)) as source:
                mask = source.convert("L")
            if mask.size != image.size or not mask.getbbox():
                raise CleanupRejected("We could not isolate the complete dog. Try another photo.")
            return mask
        except (OSError, EOFError) as exc:
            self._stop()
            raise CleanupUnavailable("Photo cleanup is temporarily unavailable. Please try again later.") from exc
        finally:
            self._lock.release()


mask_worker = DogMaskWorker()
