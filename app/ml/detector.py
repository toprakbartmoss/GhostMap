"""In-memory two-stage CV pipeline (YOLO11n crowd + ONNX/stub CCTV detector).

Designed for low-VRAM GPUs (e.g. RTX 3050 4 GB VRAM) using FP16/ONNX and
strictly in-memory BytesIO/NumPy decoding without touching disk.
"""

from collections.abc import Sequence
from io import BytesIO
import logging
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from PIL import Image
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models import CVObservation, DetectedCamera
from app.schemas import CVImageResult, CameraDetection, MapillaryImage

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - optional on Python 3.14
    cv2 = None

logger = logging.getLogger(__name__)

COCO_PERSON_CLASS = 0
COCO_VEHICLE_CLASSES = {1, 2, 3, 5, 7}  # bicycle, car, motorcycle, bus, truck


def decode_image_bytes(image_bytes: bytes) -> np.ndarray:
    """Decode raw image bytes strictly in memory into a HxWx3 uint8 BGR/RGB array."""
    if not image_bytes:
        raise ValueError("Empty image bytes cannot be decoded")

    if cv2 is not None:
        buf = np.frombuffer(image_bytes, dtype=np.uint8)
        img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        if img is not None:
            return img

    with Image.open(BytesIO(image_bytes)) as pil_img:
        rgb = pil_img.convert("RGB")
        return np.asarray(rgb, dtype=np.uint8)


def apply_roi_crop(
    image: np.ndarray,
    top_ratio: float = 0.10,
    bottom_ratio: float = 0.25,
) -> np.ndarray:
    """Crop top sky (10%) and bottom asphalt (25%) to focus on building facades."""
    if image.ndim < 2:
        raise ValueError("Image array must have at least 2 dimensions")
    height = image.shape[0]
    if height < 4:
        return image

    y0 = int(round(height * top_ratio))
    y1 = height - int(round(height * bottom_ratio))
    if y1 <= y0:
        return image
    return image[y0:y1, :]


def _resize_letterbox_640(image: np.ndarray) -> np.ndarray:
    """Resize image to 640x640 RGB float32 NCHW tensor for ONNX YOLO inference."""
    if cv2 is not None:
        resized = cv2.resize(image, (640, 640), interpolation=cv2.INTER_LINEAR)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
    else:
        pil_img = Image.fromarray(image).resize((640, 640), Image.Resampling.BILINEAR)
        rgb = np.asarray(pil_img, dtype=np.uint8)

    chw = np.transpose(rgb, (2, 0, 1)).astype(np.float32) / 255.0
    return np.expand_dims(chw, axis=0)


def _compute_iou(box_a: tuple[float, float, float, float], box_b: tuple[float, float, float, float]) -> float:
    """Compute Intersection-over-Union between two xyxy boxes."""
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


def _nms_detections(
    detections: list[CameraDetection],
    iou_threshold: float = 0.45,
) -> list[CameraDetection]:
    """Apply greedy Non-Maximum Suppression to CameraDetection list."""
    ordered = sorted(detections, key=lambda d: d.confidence, reverse=True)
    kept: list[CameraDetection] = []
    for cand in ordered:
        if cand.bbox is None:
            kept.append(cand)
            continue
        if all(
            prev.bbox is None or _compute_iou(cand.bbox, prev.bbox) < iou_threshold
            for prev in kept
        ):
            kept.append(cand)
    return kept


class StubCCTVDetector:
    """Fallback zero-detection CCTV detector used when ONNX model/runtime is absent."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        self._warned = False

    def detect(self, roi_image: np.ndarray) -> list[CameraDetection]:
        """Return empty detections gracefully while logging once."""
        if not self._warned:
            logger.info("StubCCTVDetector active (%s); returning 0 CV camera detections.", self.reason)
            self._warned = True
        return []


class CrowdDetector:
    """Stage 1 detector using lightweight YOLO11n (FP16/ONNX) for person & vehicle counts."""

    def __init__(
        self,
        model_path: str | None = None,
        conf_threshold: float | None = None,
        device: str | None = None,
    ) -> None:
        self.model_path = model_path or settings.yolo_model_path
        self.conf_threshold = (
            conf_threshold if conf_threshold is not None else settings.cv_confidence_threshold
        )
        self.device = device or settings.cv_device
        self._model: Any = None
        self._unavailable_reason: str | None = None

    def _load_model(self) -> Any:
        if self._model is not None or self._unavailable_reason is not None:
            return self._model

        try:
            from ultralytics import YOLO  # type: ignore[import-not-found]
        except ImportError:
            self._unavailable_reason = "ultralytics package not installed"
            logger.info("CrowdDetector disabled (%s); returning 0 crowd counts.", self._unavailable_reason)
            return None

        onnx_candidate = Path("models/yolo11n.onnx")
        weight_target = str(onnx_candidate) if onnx_candidate.is_file() else self.model_path
        if not Path(weight_target).is_file() and weight_target == self.model_path:
            # Avoid triggering unexpected network downloads during offline tests if missing
            logger.info("Loading YOLO weights '%s' via Ultralytics.", weight_target)

        try:
            self._model = YOLO(weight_target)
        except Exception as exc:
            self._unavailable_reason = str(exc)
            logger.warning("CrowdDetector failed to load '%s': %s", weight_target, exc)
            self._model = None
        return self._model

    @property
    def is_available(self) -> bool:
        """Return True when the YOLO model can actually be loaded."""
        return self._load_model() is not None

    def detect(self, roi_image: np.ndarray) -> tuple[int, int]:
        """Return (person_count, vehicle_count) on the cropped ROI image."""
        model = self._load_model()
        if model is None:
            return 0, 0

        use_half = False
        target_device: str | int = "cpu"
        try:
            import torch  # type: ignore[import-not-found]

            if self.device in ("auto", "cuda") and torch.cuda.is_available():
                target_device = 0
                use_half = True
        except ImportError:
            pass

        try:
            results = model.predict(
                source=roi_image,
                conf=self.conf_threshold,
                device=target_device,
                half=use_half,
                verbose=False,
            )
        except Exception as exc:
            logger.warning("CrowdDetector inference error: %s", exc)
            return 0, 0

        persons = 0
        vehicles = 0
        for res in results:
            boxes = getattr(res, "boxes", None)
            if boxes is None or getattr(boxes, "cls", None) is None:
                continue
            cls_ids = boxes.cls.tolist()
            for cls_raw in cls_ids:
                cls_id = int(cls_raw)
                if cls_id == COCO_PERSON_CLASS:
                    persons += 1
                elif cls_id in COCO_VEHICLE_CLASSES:
                    vehicles += 1
        return persons, vehicles


class CCTVDetector:
    """Stage 2 ONNX CCTV/dome camera detector with automatic StubCCTVDetector fallback."""

    def __init__(
        self,
        model_path: str | None = None,
        conf_threshold: float | None = None,
    ) -> None:
        self.model_path = Path(model_path or settings.cctv_model_path)
        self.conf_threshold = (
            conf_threshold if conf_threshold is not None else settings.cv_confidence_threshold
        )
        self._session: Any = None
        self._stub: StubCCTVDetector | None = None
        self._input_name: str | None = None

    @property
    def is_stub(self) -> bool:
        """Return True if operating via fallback stub."""
        self._ensure_loaded()
        return self._stub is not None

    def _ensure_loaded(self) -> None:
        if self._session is not None or self._stub is not None:
            return

        if not self.model_path.is_file():
            self._stub = StubCCTVDetector(f"model file '{self.model_path}' not found")
            return

        try:
            import onnxruntime as ort  # type: ignore[import-not-found]
        except ImportError:
            self._stub = StubCCTVDetector("onnxruntime package not installed")
            return

        available_providers = ort.get_available_providers()
        providers: list[Any] = []
        if "CUDAExecutionProvider" in available_providers and settings.cv_device != "cpu":
            # Cap CUDA arena for 4 GB VRAM budget (RTX 3050)
            providers.append(
                (
                    "CUDAExecutionProvider",
                    {"gpu_mem_limit": 1536 * 1024 * 1024},
                )
            )
        providers.append("CPUExecutionProvider")

        try:
            self._session = ort.InferenceSession(str(self.model_path), providers=providers)
            self._input_name = self._session.get_inputs()[0].name
        except Exception as exc:
            self._stub = StubCCTVDetector(f"ONNX load error: {exc}")

    def detect(self, roi_image: np.ndarray) -> list[CameraDetection]:
        """Detect CCTV/dome cameras on the facade ROI crop."""
        self._ensure_loaded()
        if self._stub is not None:
            return self._stub.detect(roi_image)

        tensor = _resize_letterbox_640(roi_image)
        try:
            outputs = self._session.run(None, {self._input_name: tensor})
        except Exception as exc:
            logger.warning("ONNX CCTV inference failed: %s", exc)
            return []

        if not outputs:
            return []

        raw = np.asarray(outputs[0])
        # Support common YOLO ONNX output shapes: (1, N, 5+C) or (1, 4+C, N)
        if raw.ndim == 3:
            raw = raw[0]
        if raw.ndim != 2 or raw.size == 0:
            return []

        if raw.shape[0] < raw.shape[1] and raw.shape[0] <= 16:
            # Transpose (4+C, N) -> (N, 4+C)
            raw = raw.T

        detections: list[CameraDetection] = []
        class_labels = ("cctv", "dome_camera")
        for row in raw:
            if row.shape[0] < 5:
                continue
            cx, cy, w, h = float(row[0]), float(row[1]), float(row[2]), float(row[3])
            scores = row[4:]
            cls_idx = int(np.argmax(scores))
            conf = float(scores[cls_idx])
            if conf < self.conf_threshold:
                continue
            cam_type = class_labels[cls_idx] if cls_idx < len(class_labels) else "cctv"
            bbox = (cx - w / 2.0, cy - h / 2.0, cx + w / 2.0, cy + h / 2.0)
            detections.append(
                CameraDetection(
                    camera_type=cam_type,
                    confidence=min(1.0, max(0.0, conf)),
                    bbox=bbox,
                )
            )

        return _nms_detections(detections)


class GhostCVPipeline:
    """Orchestrates in-memory image decoding, facade ROI cropping, and two-stage CV."""

    def __init__(
        self,
        crowd_detector: CrowdDetector | None = None,
        cctv_detector: CCTVDetector | None = None,
    ) -> None:
        self.crowd_detector = crowd_detector or CrowdDetector()
        self.cctv_detector = cctv_detector or CCTVDetector()

    @property
    def is_available(self) -> bool:
        """Return True when at least one real detector (crowd or CCTV) is loaded."""
        return self.crowd_detector.is_available or not self.cctv_detector.is_stub

    def analyze_image_bytes(self, image_bytes: bytes, image: MapillaryImage) -> CVImageResult:
        """Run full in-memory ROI + Crowd + CCTV inference on downloaded image bytes."""
        decoded = decode_image_bytes(image_bytes)
        roi = apply_roi_crop(decoded, top_ratio=0.10, bottom_ratio=0.25)

        persons, vehicles = self.crowd_detector.detect(roi)
        cameras = self.cctv_detector.detect(roi)

        return CVImageResult(
            image_id=image.id,
            lat=image.lat,
            lon=image.lon,
            compass_angle=image.compass_angle,
            person_count=persons,
            vehicle_count=vehicles,
            cameras=cameras,
        )

    async def process_and_persist_images(
        self,
        session: AsyncSession,
        images: Sequence[MapillaryImage],
        client: httpx.AsyncClient | None = None,
    ) -> tuple[int, int]:
        """Download street images into memory, infer, and UPSERT cameras + observations.

        Returns:
            (images_processed, cameras_upserted)
        """
        if not images:
            return 0, 0

        owns_client = client is None
        http_client = client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))

        # Zero counts from a missing crowd model are not observations
        has_crowd_model = self.crowd_detector.is_available
        images_processed = 0
        observation_rows: list[dict[str, Any]] = []
        camera_rows: list[dict[str, Any]] = []

        try:
            for img in images:
                try:
                    resp = await http_client.get(img.thumb_1024_url)
                    resp.raise_for_status()
                    res = self.analyze_image_bytes(resp.content, img)
                except Exception as exc:  # corrupt image / decoder / inference errors must not abort the scan
                    logger.warning("Skipping Mapillary image %s: %s", img.id, exc)
                    continue

                images_processed += 1
                point_wkt = f"SRID=4326;POINT({res.lon:.7f} {res.lat:.7f})"
                if has_crowd_model:
                    observation_rows.append(
                        {
                            "image_id": res.image_id,
                            "person_count": res.person_count,
                            "vehicle_count": res.vehicle_count,
                            "camera_count": len(res.cameras),
                            "compass_angle": res.compass_angle,
                            "geom": point_wkt,
                        }
                    )
                for idx, cam in enumerate(res.cameras):
                    camera_rows.append(
                        {
                            "id": f"mapillary:{res.image_id}:{idx}",
                            "source": "mapillary_cv",
                            "camera_type": cam.camera_type,
                            "confidence": cam.confidence,
                            "geom": point_wkt,
                        }
                    )
        finally:
            if owns_client:
                await http_client.aclose()
            try:
                import torch  # type: ignore[import-not-found]

                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except ImportError:
                pass

        if observation_rows:
            obs_stmt = pg_insert(CVObservation).values(observation_rows)
            obs_stmt = obs_stmt.on_conflict_do_update(
                index_elements=[CVObservation.image_id],
                set_={
                    "person_count": obs_stmt.excluded.person_count,
                    "vehicle_count": obs_stmt.excluded.vehicle_count,
                    "camera_count": obs_stmt.excluded.camera_count,
                    "compass_angle": obs_stmt.excluded.compass_angle,
                    "geom": obs_stmt.excluded.geom,
                },
            )
            await session.execute(obs_stmt)

        if camera_rows:
            cam_stmt = pg_insert(DetectedCamera).values(camera_rows)
            cam_stmt = cam_stmt.on_conflict_do_update(
                index_elements=[DetectedCamera.id],
                set_={
                    "source": cam_stmt.excluded.source,
                    "camera_type": cam_stmt.excluded.camera_type,
                    "confidence": cam_stmt.excluded.confidence,
                    "geom": cam_stmt.excluded.geom,
                },
            )
            await session.execute(cam_stmt)

        if observation_rows or camera_rows:
            await session.commit()

        return images_processed, len(camera_rows)
