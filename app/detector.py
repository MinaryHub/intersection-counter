"""원거리 교차로 소형 차량 최적화 ONNX Runtime CPU 검출기.

일반 노트북/미니PC(CPU·내장그래픽)에서 실시간 성능을 확보하면서도 원거리 소형 차량을 놓치지 않도록:
1. 교차로 게이트 주변 관심영역(Smart ROI)만 원본 해상도에서 크롭하여 유효 픽셀 밀도를 2~3배 증폭
2. ONNX Runtime 멀티스레드 그래프 최적화(YOLOv8n / YOLOv8s) 실행
3. 초원거리 정밀 모드(accurate_960) 선택 시 2-타일 오버랩 분할 추론(SAHI-lite) 및 교차 NMS 수행
"""

from __future__ import annotations

import logging
import os
import threading
import urllib.request
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

from .models import (
    COCO_TO_VEHICLE,
    DetectorPreset,
    GateConfig,
    ROIConfig,
    VehicleClassKey,
)

logger = logging.getLogger("intersection.detector")

MODEL_URLS: dict[str, str] = {
    "yolov8n.onnx": "https://huggingface.co/Kalray/yolov8/resolve/main/yolov8n.onnx",
    "yolov8s.onnx": "https://huggingface.co/Kalray/yolov8/resolve/main/yolov8s.onnx",
}


def compute_effective_roi(
    roi_cfg: ROIConfig, gates: list[GateConfig]
) -> tuple[float, float, float, float]:
    """활성 게이트 좌표를 감싸는 정규화 ROI 박스 (x1, y1, x2, y2)를 계산한다."""
    if not roi_cfg.enabled:
        return (0.0, 0.0, 1.0, 1.0)

    active_gates = [g for g in gates if g.enabled]
    if roi_cfg.auto_from_gates and active_gates:
        xs: list[float] = []
        ys: list[float] = []
        for g in active_gates:
            xs.extend([g.p1[0], g.p2[0]])
            ys.extend([g.p1[1], g.p2[1]])
        pad = max(0.05, min(0.35, roi_cfg.padding))
        x1 = max(0.0, min(xs) - pad)
        y1 = max(0.0, min(ys) - pad)
        x2 = min(1.0, max(xs) + pad)
        y2 = min(1.0, max(ys) + pad)
        if (x2 - x1) >= 0.18 and (y2 - y1) >= 0.18:
            return (x1, y1, x2, y2)

    bx = roi_cfg.box
    x1 = max(0.0, min(0.9, float(bx[0])))
    y1 = max(0.0, min(0.9, float(bx[1])))
    x2 = max(x1 + 0.1, min(1.0, float(bx[2])))
    y2 = max(y1 + 0.1, min(1.0, float(bx[3])))
    return (x1, y1, x2, y2)


def _nms_numpy(
    boxes: np.ndarray, scores: np.ndarray, iou_threshold: float
) -> list[int]:
    """순수 NumPy 기반 고속 Non-Maximum Suppression (x1, y1, x2, y2)."""
    if len(boxes) == 0:
        return []
    x1 = boxes[:, 0]
    y1 = boxes[:, 1]
    x2 = boxes[:, 2]
    y2 = boxes[:, 3]
    areas = np.maximum(0.0, x2 - x1) * np.maximum(0.0, y2 - y1)
    order = scores.argsort()[::-1]

    keep: list[int] = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(x1[i], x1[rest])
        yy1 = np.maximum(y1[i], y1[rest])
        xx2 = np.minimum(x2[i], x2[rest])
        yy2 = np.minimum(y2[i], y2[rest])

        w = np.maximum(0.0, xx2 - xx1)
        h = np.maximum(0.0, yy2 - yy1)
        inter = w * h
        union = areas[i] + areas[rest] - inter + 1e-6
        iou = inter / union
        order = rest[iou <= iou_threshold]
    return keep


class VehicleONNXDetector:
    """YOLOv8 ONNX 기반 CPU 최적화 4종 차량 검출기."""

    def __init__(self, models_dir: str | Path) -> None:
        self.models_dir = Path(models_dir)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self._sessions: dict[str, ort.InferenceSession] = {}
        self._lock = threading.Lock()
        self._input_size = 640

    def _ensure_model(self, model_filename: str) -> Path:
        from .paths import get_resource_root

        bundled = get_resource_root() / "models" / model_filename
        if bundled.is_file() and bundled.stat().st_size > 1_000_000:
            return bundled

        target = self.models_dir / model_filename
        if target.is_file() and target.stat().st_size > 1_000_000:
            return target

        url = MODEL_URLS[model_filename]
        tmp_path = target.with_suffix(".onnx.part")
        logger.info("ONNX 모델 다운로드 시작: %s -> %s", url, target)
        urllib.request.urlretrieve(url, str(tmp_path))
        os.replace(tmp_path, target)
        logger.info("ONNX 모델 준비 완료: %s (%.1f MB)", target.name, target.stat().st_size / 1e6)
        return target

    def _get_session(self, model_filename: str) -> ort.InferenceSession:
        with self._lock:
            if model_filename in self._sessions:
                return self._sessions[model_filename]

            model_path = self._ensure_model(model_filename)
            opts = ort.SessionOptions()
            cpu_count = os.cpu_count() or 4
            opts.intra_op_num_threads = max(2, min(8, cpu_count))
            opts.inter_op_num_threads = 1
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

            available = ort.get_available_providers()
            providers = ["CPUExecutionProvider"]
            if "OpenVINOExecutionProvider" in available:
                providers = ["OpenVINOExecutionProvider", "CPUExecutionProvider"]
            elif "DmlExecutionProvider" in available:
                providers = ["DmlExecutionProvider", "CPUExecutionProvider"]

            sess = ort.InferenceSession(str(model_path), sess_options=opts, providers=providers)
            self._sessions[model_filename] = sess
            logger.info("ONNX 추론 세션 로드 완료 (%s, providers=%s)", model_filename, sess.get_providers())
            return sess

    def _infer_patch(
        self,
        sess: ort.InferenceSession,
        patch_bgr: np.ndarray,
        min_conf: float,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """단일 이미지 패치를 640x640 레터박스 변환 후 추론하고 패치 픽셀 좌표 박스를 반환한다."""
        ph, pw = patch_bgr.shape[:2]
        size = self._input_size
        scale = min(size / max(1, pw), size / max(1, ph))
        nw, nh = int(round(pw * scale)), int(round(ph * scale))
        dw, dh = (size - nw) // 2, (size - nh) // 2

        resized = cv2.resize(patch_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((size, size, 3), 114, dtype=np.uint8)
        canvas[dh : dh + nh, dw : dw + nw] = resized

        # BGR -> RGB, HWC -> NCHW, float32 [0, 1]
        rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
        blob = np.transpose(rgb, (2, 0, 1))[np.newaxis, ...].astype(np.float32) / 255.0

        inp_name = sess.get_inputs()[0].name
        preds = sess.run(None, {inp_name: blob})[0]  # [1, 84, 8400]
        pred = preds[0].T  # [8400, 84]

        # 관심 4종 차량 클래스만 추출 (COCO: 2=car, 3=motorcycle, 5=bus, 7=truck)
        target_coco_ids = [2, 3, 5, 7]
        cls_probs = pred[:, 4 + np.array(target_coco_ids)]  # [8400, 4]
        best_idx = np.argmax(cls_probs, axis=1)
        best_scores = cls_probs[np.arange(len(pred)), best_idx]

        mask = best_scores >= min_conf
        if not np.any(mask):
            return (
                np.empty((0, 4), dtype=np.float32),
                np.empty((0,), dtype=np.float32),
                np.empty((0,), dtype=np.int32),
            )

        f_boxes_xywh = pred[mask, :4]
        f_scores = best_scores[mask]
        f_coco = np.array(target_coco_ids, dtype=np.int32)[best_idx[mask]]

        cx = f_boxes_xywh[:, 0]
        cy = f_boxes_xywh[:, 1]
        bw = f_boxes_xywh[:, 2]
        bh = f_boxes_xywh[:, 3]

        x1 = np.clip((cx - bw * 0.5 - dw) / scale, 0.0, float(pw))
        y1 = np.clip((cy - bh * 0.5 - dh) / scale, 0.0, float(ph))
        x2 = np.clip((cx + bw * 0.5 - dw) / scale, 0.0, float(pw))
        y2 = np.clip((cy + bh * 0.5 - dh) / scale, 0.0, float(ph))

        valid = ((x2 - x1) >= 5.0) & ((y2 - y1) >= 5.0)
        boxes = np.stack([x1[valid], y1[valid], x2[valid], y2[valid]], axis=1).astype(np.float32)
        return boxes, f_scores[valid].astype(np.float32), f_coco[valid]

    def detect(
        self,
        frame_bgr: np.ndarray,
        preset: DetectorPreset,
        roi_norm: tuple[float, float, float, float],
        min_conf: float = 0.12,
        iou_threshold: float = 0.45,
    ) -> list[tuple[float, float, float, float, float, VehicleClassKey]]:
        """원본 프레임에서 ROI 크롭(및 선택적 2-타일 분할) ONNX 검출을 수행하고 전체 픽셀 좌표로 반환한다."""
        fh, fw = frame_bgr.shape[:2]
        rx1 = int(round(roi_norm[0] * fw))
        ry1 = int(round(roi_norm[1] * fh))
        rx2 = int(round(roi_norm[2] * fw))
        ry2 = int(round(roi_norm[3] * fh))
        rx1 = max(0, min(fw - 16, rx1))
        ry1 = max(0, min(fh - 16, ry1))
        rx2 = max(rx1 + 16, min(fw, rx2))
        ry2 = max(ry1 + 16, min(fh, ry2))

        roi_patch = frame_bgr[ry1:ry2, rx1:rx2]
        rh, rw = roi_patch.shape[:2]

        model_name = "yolov8s.onnx" if preset == "balanced_800" else "yolov8n.onnx"
        sess = self._get_session(model_name)

        all_boxes: list[np.ndarray] = []
        all_scores: list[np.ndarray] = []
        all_coco: list[np.ndarray] = []

        if preset == "accurate_960" and max(rw, rh) >= 480:
            # 2-타일 오버랩 분할(SAHI-lite): 원거리 초소형 차량 해상도 보존
            if rw >= rh:
                mid = rw // 2
                ov = int(rw * 0.12)
                tiles = [
                    (0, 0, min(rw, mid + ov), rh),
                    (max(0, mid - ov), 0, rw, rh),
                ]
            else:
                mid = rh // 2
                ov = int(rh * 0.12)
                tiles = [
                    (0, 0, rw, min(rh, mid + ov)),
                    (0, max(0, mid - ov), rw, rh),
                ]
            for tx1, ty1, tx2, ty2 in tiles:
                sub = roi_patch[ty1:ty2, tx1:tx2]
                b, s, c = self._infer_patch(sess, sub, min_conf)
                if len(b) > 0:
                    b[:, [0, 2]] += float(rx1 + tx1)
                    b[:, [1, 3]] += float(ry1 + ty1)
                    all_boxes.append(b)
                    all_scores.append(s)
                    all_coco.append(c)
        else:
            b, s, c = self._infer_patch(sess, roi_patch, min_conf)
            if len(b) > 0:
                b[:, [0, 2]] += float(rx1)
                b[:, [1, 3]] += float(ry1)
                all_boxes.append(b)
                all_scores.append(s)
                all_coco.append(c)

        if not all_boxes:
            return []

        merged_boxes = np.concatenate(all_boxes, axis=0)
        merged_scores = np.concatenate(all_scores, axis=0)
        merged_coco = np.concatenate(all_coco, axis=0)

        # 동일 차량에 대한 중복 박스 제거 (원거리 차종 혼동 방지를 위해 Agnostic NMS 적용)
        keep = _nms_numpy(merged_boxes, merged_scores, iou_threshold)
        results: list[tuple[float, float, float, float, float, VehicleClassKey]] = []
        for i in keep:
            vkey = COCO_TO_VEHICLE.get(int(merged_coco[i]), "car")
            bx = merged_boxes[i]
            results.append(
                (
                    float(bx[0]),
                    float(bx[1]),
                    float(bx[2]),
                    float(bx[3]),
                    float(merged_scores[i]),
                    vkey,
                )
            )
        return results
