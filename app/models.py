"""데이터 모델 및 설정 스키마 정의."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

VehicleClassKey = Literal["car", "bus", "truck", "motorcycle"]
MovementKey = Literal["straight", "left", "right", "uturn"]
IntersectionMode = Literal["4way", "3way", "custom"]
SourceType = Literal["simulator", "usb", "file", "rtsp"]
DetectorPreset = Literal["fast_640", "balanced_800", "accurate_960"]

VEHICLE_LABELS_KO: dict[str, str] = {
    "car": "승용차/SUV",
    "bus": "버스",
    "truck": "화물트럭",
    "motorcycle": "이륜차",
}

VEHICLE_COLORS_HEX: dict[str, str] = {
    "car": "#38bdf8",         # Sky Blue
    "bus": "#fbbf24",         # Amber
    "truck": "#34d399",       # Emerald
    "motorcycle": "#fb7185",  # Coral Rose
}

VEHICLE_COLORS_BGR: dict[str, tuple[int, int, int]] = {
    "car": (248, 189, 56),
    "bus": (36, 191, 251),
    "truck": (153, 211, 52),
    "motorcycle": (133, 113, 251),
}

# COCO 클래스 ID -> 내부 차종 매핑
COCO_TO_VEHICLE: dict[int, VehicleClassKey] = {
    2: "car",
    3: "motorcycle",
    5: "bus",
    7: "truck",
}

MOVEMENT_LABELS_KO: dict[str, str] = {
    "straight": "직진",
    "left": "좌회전",
    "right": "우회전",
    "uturn": "유턴",
}


@dataclass
class GateConfig:
    """교차로 진입/진출 방향 게이트 선분 설정 (정규화 좌표 0.0~1.0)."""

    id: str
    name: str
    p1: list[float]  # [x1, y1] in 0.0..1.0
    p2: list[float]  # [x2, y2] in 0.0..1.0
    color: str = "#38bdf8"
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GateConfig:
        return cls(
            id=str(data["id"]),
            name=str(data.get("name", data["id"])),
            p1=[float(data["p1"][0]), float(data["p1"][1])],
            p2=[float(data["p2"][0]), float(data["p2"][1])],
            color=str(data.get("color", "#38bdf8")),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass
class ROIConfig:
    """원거리 소형 차량 검출 정밀도 향상을 위한 관심 영역(ROI) 크롭 설정."""

    enabled: bool = True
    auto_from_gates: bool = True
    padding: float = 0.14  # 게이트 외곽 여유 비율
    box: list[float] = field(default_factory=lambda: [0.08, 0.08, 0.92, 0.92])  # [x1, y1, x2, y2]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ROIConfig:
        box = data.get("box", [0.08, 0.08, 0.92, 0.92])
        return cls(
            enabled=bool(data.get("enabled", True)),
            auto_from_gates=bool(data.get("auto_from_gates", True)),
            padding=float(data.get("padding", 0.14)),
            box=[float(box[0]), float(box[1]), float(box[2]), float(box[3])],
        )


@dataclass
class CameraSourceConfig:
    """영상 입력 소스 설정 (USB 카메라/캡처보드, 동영상 파일, 시뮬레이터)."""

    source_type: SourceType = "simulator"
    usb_index: int = 0
    file_path: str = ""
    rtsp_url: str = ""
    width: int = 1280
    height: int = 720
    target_fps: int = 24
    use_mjpg: bool = True  # USB HDMI 캡처보드 고해상도 프레임 확보 필수 옵션
    simulator_layout: Literal["4way", "3way"] = "4way"
    simulator_density: Literal["low", "normal", "high"] = "normal"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CameraSourceConfig:
        return cls(
            source_type=data.get("source_type", "simulator"),
            usb_index=int(data.get("usb_index", 0)),
            file_path=str(data.get("file_path", "")),
            rtsp_url=str(data.get("rtsp_url", "")),
            width=int(data.get("width", 1280)),
            height=int(data.get("height", 720)),
            target_fps=int(data.get("target_fps", 24)),
            use_mjpg=bool(data.get("use_mjpg", True)),
            simulator_layout=data.get("simulator_layout", "4way"),
            simulator_density=data.get("simulator_density", "normal"),
        )


@dataclass
class InferenceConfig:
    """노트북/미니PC CPU 최적화 검출 및 추적 파라미터."""

    preset: DetectorPreset = "balanced_800"
    conf_threshold: float = 0.24   # 원거리 소형 차량 누락 방지를 위한 기본 임계값
    low_conf_threshold: float = 0.12  # ByteTrack 2차 저신뢰도 연결 임계값
    iou_threshold: float = 0.45
    infer_every_n_frames: int = 1  # CPU 부하 시 2로 자동/수동 조절 가능
    allow_entry_inference: bool = True  # 가림으로 진입선 미교차 시 초기 위치·벡터 기반 진입 방향 보정
    min_track_frames: int = 3
    max_lost_frames: int = 35
    collinear_angle_deg: float = 135.0  # 삼거리 직진 판정 최소 각도

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset": self.preset,
            "conf_threshold": self.conf_threshold,
            "low_conf_threshold": self.low_conf_threshold,
            "iou_threshold": self.iou_threshold,
            "infer_every_n_frames": self.infer_every_n_frames,
            "allow_entry_inference": self.allow_entry_inference,
            "min_track_frames": self.min_track_frames,
            "max_lost_frames": self.max_lost_frames,
            "collinear_angle_deg": self.collinear_angle_deg,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InferenceConfig:
        obj = cls(
            preset=data.get("preset", "balanced_800"),
            conf_threshold=float(data.get("conf_threshold", 0.24)),
            low_conf_threshold=float(data.get("low_conf_threshold", 0.12)),
            iou_threshold=float(data.get("iou_threshold", 0.45)),
            infer_every_n_frames=max(1, int(data.get("infer_every_n_frames", 1))),
            allow_entry_inference=bool(data.get("allow_entry_inference", True)),
            min_track_frames=max(1, int(data.get("min_track_frames", 3))),
            max_lost_frames=max(5, int(data.get("max_lost_frames", 35))),
            collinear_angle_deg=float(data.get("collinear_angle_deg", 135.0)),
        )
        return obj


@dataclass
class SystemConfig:
    """전체 교차로 분석 설정."""

    session_name: str = "교차로 교통량 조사 #1"
    intersection_mode: IntersectionMode = "4way"
    gates: list[GateConfig] = field(default_factory=list)
    movement_overrides: dict[str, MovementKey] = field(default_factory=dict)
    roi: ROIConfig = field(default_factory=ROIConfig)
    camera: CameraSourceConfig = field(default_factory=CameraSourceConfig)
    inference: InferenceConfig = field(default_factory=InferenceConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_name": self.session_name,
            "intersection_mode": self.intersection_mode,
            "gates": [g.to_dict() for g in self.gates],
            "movement_overrides": dict(self.movement_overrides),
            "roi": self.roi.to_dict(),
            "camera": self.camera.to_dict(),
            "inference": self.inference.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SystemConfig:
        gates_raw = data.get("gates")
        mode: IntersectionMode = data.get("intersection_mode", "4way")
        gates = (
            [GateConfig.from_dict(g) for g in gates_raw]
            if gates_raw
            else default_gates_for_mode(mode)
        )
        return cls(
            session_name=str(data.get("session_name", "교차로 교통량 조사 #1")),
            intersection_mode=mode,
            gates=gates,
            movement_overrides=dict(data.get("movement_overrides", {})),
            roi=ROIConfig.from_dict(data.get("roi", {})),
            camera=CameraSourceConfig.from_dict(data.get("camera", {})),
            inference=InferenceConfig.from_dict(data.get("inference", {})),
        )


@dataclass
class PassageEvent:
    """교차로를 완전히 통과한 차량 1대의 기록 이벤트."""

    timestamp: float
    iso_time: str
    session_name: str
    track_id: int
    vehicle_type: VehicleClassKey
    entry_gate_id: str
    entry_gate_name: str
    exit_gate_id: str
    exit_gate_name: str
    movement_type: MovementKey
    confidence: float
    dwell_time_sec: float
    inferred_entry: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["vehicle_label"] = VEHICLE_LABELS_KO.get(self.vehicle_type, self.vehicle_type)
        d["movement_label"] = MOVEMENT_LABELS_KO.get(self.movement_type, self.movement_type)
        d["route_key"] = f"{self.entry_gate_id}->{self.exit_gate_id}"
        d["route_label"] = f"{self.entry_gate_name} → {self.exit_gate_name}"
        return d


def default_gates_for_mode(mode: IntersectionMode) -> list[GateConfig]:
    """삼거리(3지) 또는 사거리(4지) 표준 진입·진출 게이트 프리셋을 생성한다."""
    if mode == "3way":
        # T자형 삼거리 기본 프리셋 (서측·동측 주도로 + 남측 지선)
        return [
            GateConfig(id="W", name="서측 도로", p1=[0.24, 0.34], p2=[0.24, 0.62], color="#38bdf8"),
            GateConfig(id="E", name="동측 도로", p1=[0.76, 0.34], p2=[0.76, 0.62], color="#fbbf24"),
            GateConfig(id="S", name="남측 도로", p1=[0.38, 0.76], p2=[0.62, 0.76], color="#34d399"),
        ]
    # 사거리(4지) 기본 프리셋 (북·동·남·서)
    return [
        GateConfig(id="N", name="북측 도로", p1=[0.38, 0.22], p2=[0.62, 0.22], color="#38bdf8"),
        GateConfig(id="E", name="동측 도로", p1=[0.76, 0.34], p2=[0.76, 0.66], color="#fbbf24"),
        GateConfig(id="S", name="남측 도로", p1=[0.38, 0.78], p2=[0.62, 0.78], color="#34d399"),
        GateConfig(id="W", name="서측 도로", p1=[0.24, 0.34], p2=[0.24, 0.66], color="#fb7185"),
    ]
