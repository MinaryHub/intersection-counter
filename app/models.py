"""데이터 모델 및 설정 스키마 정의."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

VehicleClassKey = Literal["car", "bus", "truck", "motorcycle"]
MovementKey = Literal["straight", "left", "right", "uturn"]
IntersectionMode = Literal["4way", "3way", "2way", "custom"]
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
class PerspectiveConfig:
    """전방위 다각도 경사 카메라(Oblique View) 원근·접지점·수평 기울기 호모그래피 보정 설정."""

    enabled: bool = True
    camera_pitch_deg: float = 32.0     # 내려다보는 부각 (8°~88.5°; 저각 폴대~고층 급경사)
    camera_yaw_deg: float = -8.0       # 전방위 방위각 회전 (-180°~+180°; 종방향·대각선·역방향 포함)
    camera_roll_deg: float = 0.0       # 카메라 수평 기울기 (-30°~+30°; 경사 거치대·언덕길 보정)
    ground_anchor_y: float = 0.84      # 차량 박스 상단(0)~하단(1) 중 도로 타이어 접지점 비율
    far_zone_boost: bool = True        # 원거리 소실점 진입로 소형 차량 고해상도 집중 검출 활성화
    show_ground_grid: bool = True      # 화면 오버레이에 3D 원근 지면 보정 격자 가이드 표시
    auto_quad_from_gates: bool = True  # 게이트·카메라 각도에 맞춰 4점 원근 사각형 자동 산출 (수동 드래그 시 False)
    quad: list[list[float]] = field(default_factory=list)  # [[x,y] x 4]: 지면 4기준점 (0..1)

    def __post_init__(self) -> None:
        from .perspective import wrap_yaw_deg

        self.camera_pitch_deg = max(8.0, min(88.5, float(self.camera_pitch_deg)))
        self.camera_yaw_deg = wrap_yaw_deg(self.camera_yaw_deg)
        self.camera_roll_deg = max(-30.0, min(30.0, float(self.camera_roll_deg)))
        self.ground_anchor_y = max(0.50, min(0.96, float(self.ground_anchor_y)))
        if not self.quad or len(self.quad) != 4:
            self.quad = default_perspective_quad(
                self.camera_pitch_deg, self.camera_yaw_deg, self.camera_roll_deg
            )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PerspectiveConfig:
        from .perspective import recommended_ground_anchor_y, wrap_yaw_deg

        pitch = max(8.0, min(88.5, float(data.get("camera_pitch_deg", 32.0))))
        yaw = wrap_yaw_deg(float(data.get("camera_yaw_deg", -8.0)))
        roll = max(-30.0, min(30.0, float(data.get("camera_roll_deg", 0.0))))
        default_anchor = recommended_ground_anchor_y(pitch)
        raw_quad = data.get("quad")
        quad = (
            [[float(pt[0]), float(pt[1])] for pt in raw_quad]
            if isinstance(raw_quad, list) and len(raw_quad) == 4
            else default_perspective_quad(pitch, yaw, roll)
        )
        return cls(
            enabled=bool(data.get("enabled", True)),
            camera_pitch_deg=pitch,
            camera_yaw_deg=yaw,
            camera_roll_deg=roll,
            ground_anchor_y=float(data.get("ground_anchor_y", default_anchor)),
            far_zone_boost=bool(data.get("far_zone_boost", True)),
            show_ground_grid=bool(data.get("show_ground_grid", True)),
            auto_quad_from_gates=bool(data.get("auto_quad_from_gates", True)),
            quad=quad,
        )


@dataclass
class CameraSourceConfig:
    """영상 입력 소스 설정 (USB 카메라/캡처보드, 동영상 파일, RTSP, 시뮬레이터 및 확대/채널)."""

    source_type: SourceType = "simulator"
    usb_index: int = 0
    file_path: str = ""
    rtsp_url: str = ""
    width: int = 1280
    height: int = 720
    target_fps: int = 24
    use_mjpg: bool = True  # USB HDMI 캡처보드 고해상도 프레임 확보 필수 옵션
    simulator_layout: Literal["4way", "3way", "2way"] = "4way"
    simulator_density: Literal["low", "normal", "high"] = "normal"
    simulator_pitch_deg: float = 32.0
    simulator_yaw_deg: float = -8.0
    simulator_roll_deg: float = 0.0
    zoom_factor: float = 1.0          # 센서/광학 입력 확대 배율 (1.0x~5.0x)
    zoom_center_x: float = 0.5        # 확대 중심 X (0.05~0.95)
    zoom_center_y: float = 0.5        # 확대 중심 Y (0.05~0.95)
    active_channel_id: str = "sim:0"  # 현재 활성 카메라 채널 식별자

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CameraSourceConfig:
        from .perspective import wrap_yaw_deg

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
            simulator_pitch_deg=max(8.0, min(88.5, float(data.get("simulator_pitch_deg", 32.0)))),
            simulator_yaw_deg=wrap_yaw_deg(float(data.get("simulator_yaw_deg", -8.0))),
            simulator_roll_deg=max(-30.0, min(30.0, float(data.get("simulator_roll_deg", 0.0)))),
            zoom_factor=round(max(1.0, min(5.0, float(data.get("zoom_factor", 1.0)))), 3),
            zoom_center_x=round(max(0.05, min(0.95, float(data.get("zoom_center_x", 0.5)))), 4),
            zoom_center_y=round(max(0.05, min(0.95, float(data.get("zoom_center_y", 0.5)))), 4),
            active_channel_id=str(data.get("active_channel_id", "sim:0")),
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
    collinear_angle_deg: float = 135.0  # 삼거리 직진 판정 최소 각도 (호모그래피 보정 지면 기준)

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
    perspective: PerspectiveConfig = field(default_factory=PerspectiveConfig)
    camera: CameraSourceConfig = field(default_factory=CameraSourceConfig)
    inference: InferenceConfig = field(default_factory=InferenceConfig)

    def __post_init__(self) -> None:
        if not self.gates:
            self.gates = default_gates_for_mode(
                self.intersection_mode,
                pitch_deg=self.perspective.camera_pitch_deg,
                yaw_deg=self.perspective.camera_yaw_deg,
                roll_deg=self.perspective.camera_roll_deg,
                zoom_factor=self.camera.zoom_factor,
                zoom_center_x=self.camera.zoom_center_x,
                zoom_center_y=self.camera.zoom_center_y,
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_name": self.session_name,
            "intersection_mode": self.intersection_mode,
            "gates": [g.to_dict() for g in self.gates],
            "movement_overrides": dict(self.movement_overrides),
            "roi": self.roi.to_dict(),
            "perspective": self.perspective.to_dict(),
            "camera": self.camera.to_dict(),
            "inference": self.inference.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SystemConfig:
        from .perspective import derive_quad_from_gates_and_angles, is_legacy_topview_gates

        mode: IntersectionMode = data.get("intersection_mode", "4way")
        has_persp_key = "perspective" in data and isinstance(data.get("perspective"), dict)
        perspective = PerspectiveConfig.from_dict(data.get("perspective", {}))

        cam_data = data.get("camera", {})
        cam = CameraSourceConfig.from_dict(cam_data)
        if "simulator_pitch_deg" not in cam_data:
            cam.simulator_pitch_deg = perspective.camera_pitch_deg
        if "simulator_yaw_deg" not in cam_data:
            cam.simulator_yaw_deg = perspective.camera_yaw_deg
        if "simulator_roll_deg" not in cam_data:
            cam.simulator_roll_deg = perspective.camera_roll_deg

        gates_raw = data.get("gates")
        gates = (
            [GateConfig.from_dict(g) for g in gates_raw]
            if gates_raw
            else default_gates_for_mode(
                mode,
                pitch_deg=perspective.camera_pitch_deg,
                yaw_deg=perspective.camera_yaw_deg,
                roll_deg=perspective.camera_roll_deg,
                zoom_factor=cam.zoom_factor,
                zoom_center_x=cam.zoom_center_x,
                zoom_center_y=cam.zoom_center_y,
            )
        )
        # 기존 수직 탑뷰(90°) 기본 게이트가 저장되어 있던 DB는 비스듬한 경사 원근 게이트로 자동 업그레이드
        if not has_persp_key and is_legacy_topview_gates(gates):
            gates = default_gates_for_mode(
                mode,
                pitch_deg=perspective.camera_pitch_deg,
                yaw_deg=perspective.camera_yaw_deg,
                roll_deg=perspective.camera_roll_deg,
                zoom_factor=cam.zoom_factor,
                zoom_center_x=cam.zoom_center_x,
                zoom_center_y=cam.zoom_center_y,
            )
            perspective.quad = default_perspective_quad(
                perspective.camera_pitch_deg,
                perspective.camera_yaw_deg,
                perspective.camera_roll_deg,
                zoom_factor=cam.zoom_factor,
                zoom_center_x=cam.zoom_center_x,
                zoom_center_y=cam.zoom_center_y,
            )
        elif perspective.auto_quad_from_gates:
            perspective.quad = derive_quad_from_gates_and_angles(
                gates,
                pitch_deg=perspective.camera_pitch_deg,
                yaw_deg=perspective.camera_yaw_deg,
                roll_deg=perspective.camera_roll_deg,
                zoom_factor=cam.zoom_factor,
                zoom_center_x=cam.zoom_center_x,
                zoom_center_y=cam.zoom_center_y,
            )

        return cls(
            session_name=str(data.get("session_name", "교차로 교통량 조사 #1")),
            intersection_mode=mode,
            gates=gates,
            movement_overrides=dict(data.get("movement_overrides", {})),
            roi=ROIConfig.from_dict(data.get("roi", {})),
            perspective=perspective,
            camera=cam,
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


def default_perspective_quad(
    pitch_deg: float = 32.0,
    yaw_deg: float = -8.0,
    roll_deg: float = 0.0,
    zoom_factor: float = 1.0,
    zoom_center_x: float = 0.5,
    zoom_center_y: float = 0.5,
) -> list[list[float]]:
    """다각도 카메라(부각·방위각·수평 기울기·광학 줌)에 대응하는 교차로 4점 원근 사각형 반환."""
    from .perspective import PinholeObliqueCamera

    return PinholeObliqueCamera(
        pitch_deg=pitch_deg,
        yaw_deg=yaw_deg,
        roll_deg=roll_deg,
        zoom_factor=zoom_factor,
        zoom_center_x=zoom_center_x,
        zoom_center_y=zoom_center_y,
    ).default_quad_norm()


def default_gates_for_mode(
    mode: IntersectionMode,
    pitch_deg: float = 32.0,
    yaw_deg: float = -8.0,
    roll_deg: float = 0.0,
    zoom_factor: float = 1.0,
    zoom_center_x: float = 0.5,
    zoom_center_y: float = 0.5,
) -> list[GateConfig]:
    """다각도·광학 줌 카메라 기준 양방향 직선·삼거리·사거리 원근 정지선 게이트 프리셋을 생성한다."""
    from .perspective import PinholeObliqueCamera

    cam = PinholeObliqueCamera(
        pitch_deg=pitch_deg,
        yaw_deg=yaw_deg,
        roll_deg=roll_deg,
        zoom_factor=zoom_factor,
        zoom_center_x=zoom_center_x,
        zoom_center_y=zoom_center_y,
    )
    return [GateConfig.from_dict(g) for g in cam.default_gates_raw(mode)]
