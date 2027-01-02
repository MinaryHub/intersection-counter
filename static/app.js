/* 교차로 원거리 다방향 차량 카운팅 대시보드 클라이언트 (100% 오프라인 구동 가능 Vanilla JS) */

(() => {
  "use strict";

  const VEHICLE_LABELS = {
    car: "승용차/SUV",
    bus: "버스",
    truck: "화물트럭",
    motorcycle: "이륜차",
  };

  const VEHICLE_COLORS = {
    car: "#38bdf8",
    bus: "#fbbf24",
    truck: "#34d399",
    motorcycle: "#fb7185",
  };

  const GATE_PALETTE = ["#38bdf8", "#fbbf24", "#34d399", "#fb7185", "#a3e635", "#2dd4bf"];

  const state = {
    config: null,
    draftGates: [],
    draftQuad: [],
    quadManuallyEdited: false,
    editMode: false,
    dragging: null, // { kind: 'gate'|'quad', gateIdx, pointKey, quadIdx, startX, startY, origP1, origP2 }
    viewZoom: 1.0,
    viewCenterX: 0.5,
    viewCenterY: 0.5,
    panning: null, // { startClientX, startClientY, origCx, origCy }
    channels: [],
    summary: null,
    health: null,
    ws: null,
    wsConnected: false,
  };

  // DOM 참조
  const el = {
    connDot: document.getElementById("conn-dot"),
    sessionLabel: document.getElementById("active-session-label"),
    teleUptime: document.getElementById("tele-uptime"),
    teleCamStatus: document.getElementById("tele-cam-status"),
    teleFps: document.getElementById("tele-fps"),
    teleResource: document.getElementById("tele-resource"),
    teleDisk: document.getElementById("tele-disk"),

    btnPause: document.getElementById("btn-toggle-pause"),
    btnExportXlsx: document.getElementById("btn-export-xlsx"),
    btnExportCsv: document.getElementById("btn-export-csv"),

    liveBadge: document.getElementById("live-badge"),
    videoMeta: document.getElementById("video-meta-text"),
    selQuickCamera: document.getElementById("sel-quick-camera"),
    btnSwitchCamera: document.getElementById("btn-switch-camera"),
    btnPreset4Way: document.getElementById("btn-preset-4way"),
    btnPreset3Way: document.getElementById("btn-preset-3way"),
    btnPreset2Way: document.getElementById("btn-preset-2way"),
    btnToggleEdit: document.getElementById("btn-toggle-edit"),
    editBanner: document.getElementById("edit-mode-banner"),
    btnResetQuad: document.getElementById("btn-reset-quad"),
    btnAddGate: document.getElementById("btn-add-gate"),
    btnSaveGates: document.getElementById("btn-save-gates"),
    btnCancelGates: document.getElementById("btn-cancel-gates"),
    gateListEditor: document.getElementById("gate-list-editor"),

    viewport: document.getElementById("viewport-container"),
    mjpegVideo: document.getElementById("mjpeg-video"),
    overlayCanvas: document.getElementById("gate-overlay-canvas"),
    zoomHud: document.getElementById("zoom-hud"),
    btnZoomOut: document.getElementById("btn-zoom-out"),
    btnZoomIn: document.getElementById("btn-zoom-in"),
    lblZoomReadout: document.getElementById("lbl-zoom-readout"),
    btnSensorZoom: document.getElementById("btn-sensor-zoom"),
    btnZoomReset: document.getElementById("btn-zoom-reset"),

    tabRouteDetail: document.getElementById("tab-route-detail"),
    tabOdMatrix: document.getElementById("tab-od-matrix"),
    viewRouteDetail: document.getElementById("view-route-detail"),
    viewOdMatrix: document.getElementById("view-od-matrix"),
    routeDetailTbody: document.getElementById("route-detail-tbody"),
    odMatrixContainer: document.getElementById("od-matrix-container"),

    kpiTotal: document.getElementById("kpi-total-count"),
    mvStraight: document.getElementById("mv-straight"),
    mvLeft: document.getElementById("mv-left"),
    mvRight: document.getElementById("mv-right"),
    mvUturn: document.getElementById("mv-uturn"),

    cntCar: document.getElementById("cnt-car"),
    cntBus: document.getElementById("cnt-bus"),
    cntTruck: document.getElementById("cnt-truck"),
    cntMoto: document.getElementById("cnt-motorcycle"),
    pctCar: document.getElementById("pct-car"),
    pctBus: document.getElementById("pct-bus"),
    pctTruck: document.getElementById("pct-truck"),
    pctMoto: document.getElementById("pct-motorcycle"),

    sideTabLive: document.getElementById("side-tab-live"),
    sideTabSettings: document.getElementById("side-tab-settings"),
    sideViewLive: document.getElementById("side-view-live"),
    sideViewSettings: document.getElementById("side-view-settings"),

    timelineCanvas: document.getElementById("timeline-chart-canvas"),
    feedNote: document.getElementById("feed-count-note"),
    feedList: document.getElementById("recent-feed-list"),

    settingsForm: document.getElementById("settings-form"),
    inpSessionName: document.getElementById("inp-session-name"),
    selSourceType: document.getElementById("sel-source-type"),
    srcBoxUsb: document.getElementById("src-box-usb"),
    srcBoxFile: document.getElementById("src-box-file"),
    srcBoxRtsp: document.getElementById("src-box-rtsp"),
    srcBoxSim: document.getElementById("src-box-simulator"),
    selUsbIndex: document.getElementById("sel-usb-index"),
    btnScanUsb: document.getElementById("btn-scan-usb"),
    selResolution: document.getElementById("sel-resolution"),
    chkUseMjpg: document.getElementById("chk-use-mjpg"),
    inpFilePath: document.getElementById("inp-file-path"),
    inpVideoUpload: document.getElementById("inp-video-upload"),
    btnUploadVideo: document.getElementById("btn-upload-video"),
    inpRtspUrl: document.getElementById("inp-rtsp-url"),
    selSimLayout: document.getElementById("sel-sim-layout"),
    selSimDensity: document.getElementById("sel-sim-density"),
    inpSensorZoom: document.getElementById("inp-sensor-zoom"),
    lblSensorZoomVal: document.getElementById("lbl-sensor-zoom-val"),

    lblPerspSummary: document.getElementById("lbl-persp-summary"),
    inpCamPitch: document.getElementById("inp-cam-pitch"),
    lblPitchVal: document.getElementById("lbl-pitch-val"),
    inpCamYaw: document.getElementById("inp-cam-yaw"),
    lblYawVal: document.getElementById("lbl-yaw-val"),
    inpCamRoll: document.getElementById("inp-cam-roll"),
    lblRollVal: document.getElementById("lbl-roll-val"),
    inpGroundAnchor: document.getElementById("inp-ground-anchor"),
    lblAnchorVal: document.getElementById("lbl-anchor-val"),
    chkPerspEnabled: document.getElementById("chk-persp-enabled"),
    chkFarBoost: document.getElementById("chk-far-boost"),
    chkShowGrid: document.getElementById("chk-show-grid"),

    selDetectorPreset: document.getElementById("sel-detector-preset"),
    inpConfThresh: document.getElementById("inp-conf-thresh"),
    lblConfVal: document.getElementById("lbl-conf-val"),
    selFrameSkip: document.getElementById("sel-frame-skip"),
    chkRoiAuto: document.getElementById("chk-roi-auto"),
    chkEntryInfer: document.getElementById("chk-entry-infer"),
    btnResetCounts: document.getElementById("btn-reset-counts"),

    toast: document.getElementById("toast-msg"),
  };

  function modeLabelKo(mode) {
    if (mode === "2way") return "양방향 직선(2방향)";
    if (mode === "3way") return "삼거리(3지)";
    if (mode === "4way") return "사거리(4지)";
    return "사용자 지정";
  }

  function recommendedAnchorY(pitchDeg) {
    const rad = (Math.max(8, Math.min(88.5, Number(pitchDeg) || 32)) * Math.PI) / 180;
    const anchor = 1.0 - (0.5 * Math.sin(rad)) / (Math.sin(rad) + 1.35 * Math.cos(rad));
    return Math.max(0.52, Math.min(0.95, anchor));
  }

  function formatSignedDeg(v) {
    const n = Math.round(Number(v) || 0);
    return `${n > 0 ? "+" : ""}${n}°`;
  }

  function formatAngleSummary(pitch, yaw, roll) {
    const p = Math.round(Number(pitch) || 32);
    const y = formatSignedDeg(yaw);
    const r = Math.round(Number(roll) || 0);
    return Math.abs(r) >= 1
      ? `부각 ${p}° · 방위각 ${y} · 기울기 ${formatSignedDeg(r)}`
      : `부각 ${p}° · 방위각 ${y}`;
  }

  function getViewWindow() {
    const z = Math.max(1.0, Math.min(5.0, Number(state.viewZoom) || 1.0));
    const half = 0.5 / z;
    const cx = Math.max(half, Math.min(1.0 - half, Number(state.viewCenterX ?? 0.5)));
    const cy = Math.max(half, Math.min(1.0 - half, Number(state.viewCenterY ?? 0.5)));
    state.viewZoom = z;
    state.viewCenterX = cx;
    state.viewCenterY = cy;
    return { z, cx, cy, u0: cx - half, v0: cy - half };
  }

  function applyViewportTransform() {
    const { z, u0, v0 } = getViewWindow();
    const sensorZ = Number((state.config && state.config.camera && state.config.camera.zoom_factor) || 1.0);
    if (el.mjpegVideo) {
      el.mjpegVideo.style.transform =
        z <= 1.001
          ? ""
          : `translate(${(-u0 * z * 100).toFixed(4)}%, ${(-v0 * z * 100).toFixed(4)}%) scale(${z.toFixed(4)})`;
    }
    if (el.viewport) {
      el.viewport.classList.toggle("zoomed-pan", z > 1.01 && !state.editMode);
    }
    if (el.lblZoomReadout) {
      if (sensorZ > 1.01 && z > 1.01) {
        el.lblZoomReadout.textContent = `${z.toFixed(1)}× · 센서 ${sensorZ.toFixed(1)}×`;
      } else if (sensorZ > 1.01) {
        el.lblZoomReadout.textContent = `센서 ${sensorZ.toFixed(1)}×`;
      } else {
        el.lblZoomReadout.textContent = `${z.toFixed(1)}×`;
      }
    }
    const effectiveDisplayZ = z > 1.01 ? z : sensorZ;
    document.querySelectorAll(".zoom-preset-btn").forEach((btn) => {
      const target = Number(btn.dataset.zoom || 1);
      btn.classList.toggle("active", Math.abs(effectiveDisplayZ - target) < 0.12);
    });
    if (el.btnSensorZoom) {
      el.btnSensorZoom.classList.toggle("active", sensorZ > 1.01);
    }
    renderOverlayCanvas();
  }

  function setViewportZoom(nextZoom, anchorX = null, anchorY = null) {
    const prev = getViewWindow();
    const z = Math.max(1.0, Math.min(5.0, Number(nextZoom) || 1.0));
    if (z <= 1.01) {
      state.viewZoom = 1.0;
      state.viewCenterX = 0.5;
      state.viewCenterY = 0.5;
    } else if (anchorX !== null && anchorY !== null) {
      // 화면 정규화 위치 (anchorX, anchorY) 아래의 프레임 좌표가 고정되도록 중심 보정
      const frameX = prev.u0 + anchorX / prev.z;
      const frameY = prev.v0 + anchorY / prev.z;
      const nextU0 = frameX - anchorX / z;
      const nextV0 = frameY - anchorY / z;
      const half = 0.5 / z;
      state.viewZoom = z;
      state.viewCenterX = nextU0 + half;
      state.viewCenterY = nextV0 + half;
    } else {
      state.viewZoom = z;
    }
    applyViewportTransform();
  }

  let toastTimer = null;
  function showToast(msg) {
    el.toast.textContent = msg;
    el.toast.classList.remove("hidden");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.toast.classList.add("hidden"), 3200);
  }

  function formatDuration(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    const days = Math.floor(s / 86400);
    const hrs = Math.floor((s % 86400) / 3600);
    const mins = Math.floor((s % 3600) / 60);
    const rem = s % 60;
    const hhmmss = [hrs, mins, rem].map((v) => String(v).padStart(2, "0")).join(":");
    return days > 0 ? `${days}일 ${hhmmss}` : hhmmss;
  }

  async function fetchJson(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
      ...opts,
    });
    if (!res.ok) {
      const errText = await res.text();
      throw new Error(errText || `HTTP ${res.status}`);
    }
    return res.json();
  }

  function renderCameraChannelOptions(channels) {
    state.channels = Array.isArray(channels) ? channels : [];
    if (!el.selQuickCamera || !state.channels.length) return;
    el.selQuickCamera.innerHTML = state.channels
      .map(
        (ch) =>
          `<option value="${escapeHtml(ch.id)}"${ch.active ? " selected" : ""}>${escapeHtml(ch.label)}</option>`
      )
      .join("");
    const active = state.channels.find((ch) => ch.active);
    if (active) el.selQuickCamera.value = active.id;
  }

  async function loadCameraChannels() {
    try {
      const res = await fetchJson("/api/camera/channels");
      renderCameraChannelOptions(res.channels || []);
    } catch (_) {}
  }

  // ── 초기 설정 로드 및 폼 바인딩 ──
  async function loadConfig() {
    const cfg = await fetchJson("/api/config");
    applyConfigToState(cfg);
  }

  function applyConfigToState(cfg) {
    state.config = cfg;
    const persp = cfg.perspective || {};
    const pitch = Math.round(persp.camera_pitch_deg ?? 32);
    const yaw = Math.round(persp.camera_yaw_deg ?? -8);
    const roll = Math.round(persp.camera_roll_deg ?? 0);
    const anchor = Number(persp.ground_anchor_y ?? recommendedAnchorY(pitch));
    const sensorZoom = Number((cfg.camera && cfg.camera.zoom_factor) ?? 1.0);

    if (!state.editMode) {
      state.draftGates = JSON.parse(JSON.stringify(cfg.gates || []));
      state.draftQuad = JSON.parse(
        JSON.stringify(persp.quad || [[0.27, 0.32], [0.66, 0.28], [0.85, 0.73], [0.20, 0.85]])
      );
      state.quadManuallyEdited = !Boolean(persp.auto_quad_from_gates ?? true);
    }
    const modeKo = modeLabelKo(cfg.intersection_mode);
    const zoomNote = sensorZoom > 1.01 ? ` · 줌 ${sensorZoom.toFixed(1)}×` : "";
    el.sessionLabel.textContent = `활성 세션: ${cfg.session_name} · ${modeKo} · 다각도 뷰(${formatAngleSummary(pitch, yaw, roll)}${zoomNote})`;

    // 폼 동기화
    el.inpSessionName.value = cfg.session_name || "";
    el.selSourceType.value = cfg.camera.source_type || "simulator";
    updateSourceBoxVisibility();

    el.selUsbIndex.value = String(cfg.camera.usb_index ?? 0);
    const resKey = `${cfg.camera.width}x${cfg.camera.height}`;
    if ([...el.selResolution.options].some((o) => o.value === resKey)) {
      el.selResolution.value = resKey;
    }
    el.chkUseMjpg.checked = Boolean(cfg.camera.use_mjpg);
    el.inpFilePath.value = cfg.camera.file_path || "";
    el.inpRtspUrl.value = cfg.camera.rtsp_url || "";
    el.selSimLayout.value = cfg.camera.simulator_layout || "4way";
    el.selSimDensity.value = cfg.camera.simulator_density || "normal";
    if (el.inpSensorZoom) {
      el.inpSensorZoom.value = Math.min(4.0, Math.max(1.0, sensorZoom)).toFixed(1);
      if (el.lblSensorZoomVal) el.lblSensorZoomVal.textContent = `${sensorZoom.toFixed(1)}×`;
    }

    if (el.inpCamPitch) {
      el.inpCamPitch.value = String(pitch);
      el.lblPitchVal.textContent = `${pitch}°`;
    }
    if (el.inpCamYaw) {
      el.inpCamYaw.value = String(yaw);
      el.lblYawVal.textContent = formatSignedDeg(yaw);
    }
    if (el.inpCamRoll) {
      el.inpCamRoll.value = String(roll);
      el.lblRollVal.textContent = formatSignedDeg(roll);
    }
    if (el.lblPerspSummary) {
      el.lblPerspSummary.textContent = formatAngleSummary(pitch, yaw, roll);
    }
    if (el.inpGroundAnchor) {
      el.inpGroundAnchor.value = anchor.toFixed(2);
      el.lblAnchorVal.textContent = anchor.toFixed(2);
    }
    if (el.chkPerspEnabled) el.chkPerspEnabled.checked = Boolean(persp.enabled ?? true);
    if (el.chkFarBoost) el.chkFarBoost.checked = Boolean(persp.far_zone_boost ?? true);
    if (el.chkShowGrid) el.chkShowGrid.checked = Boolean(persp.show_ground_grid ?? true);

    el.selDetectorPreset.value = cfg.inference.preset || "balanced_800";
    el.inpConfThresh.value = cfg.inference.conf_threshold ?? 0.24;
    el.lblConfVal.textContent = Number(el.inpConfThresh.value).toFixed(2);
    applyViewportTransform();
    el.selFrameSkip.value = String(cfg.inference.infer_every_n_frames ?? 1);
    el.chkRoiAuto.checked = Boolean(cfg.roi.enabled && cfg.roi.auto_from_gates);
    el.chkEntryInfer.checked = Boolean(cfg.inference.allow_entry_inference);

    renderOverlayCanvas();
  }

  function updateSourceBoxVisibility() {
    const t = el.selSourceType.value;
    el.srcBoxUsb.classList.toggle("hidden", t !== "usb");
    el.srcBoxFile.classList.toggle("hidden", t !== "file");
    el.srcBoxRtsp.classList.toggle("hidden", t !== "rtsp");
    el.srcBoxSim.classList.toggle("hidden", t !== "simulator");
  }

  // ── 실시간 WebSocket + 폴링 백업 (수 일 연속 구동 시 네트워크 재연결 보장) ──
  function connectWebSocket() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/live`);
    state.ws = ws;

    ws.onopen = () => {
      state.wsConnected = true;
      el.connDot.classList.remove("offline");
    };

    ws.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        handleTelemetryPayload(data);
      } catch (_) {}
    };

    ws.onclose = () => {
      state.wsConnected = false;
      el.connDot.classList.add("offline");
      setTimeout(connectWebSocket, 2000);
    };

    ws.onerror = () => {
      ws.close();
    };
  }

  // WebSocket 일시 단절 시 폴링 백업
  setInterval(async () => {
    if (state.wsConnected) return;
    try {
      const data = await fetchJson("/api/stats");
      el.connDot.classList.remove("offline");
      handleTelemetryPayload(data);
    } catch (_) {
      el.connDot.classList.add("offline");
    }
  }, 2000);

  function handleTelemetryPayload(data) {
    if (!data) return;
    state.summary = data.summary;
    state.health = data.health;
    renderHealth(data.health);
    renderSummary(data.summary);
    renderOverlayCanvas();
  }

  function renderHealth(h) {
    if (!h) return;
    el.teleUptime.textContent = formatDuration(h.uptime_sec);
    const reconNote = h.camera_reconnects > 0 ? ` (복구 ${h.camera_reconnects}회)` : "";
    el.teleCamStatus.textContent = (h.camera_connected ? "정상 · " : "대기 · ") + (h.camera_status || "") + reconNote;
    el.teleCamStatus.style.color = h.camera_connected ? "#34d399" : "#fbbf24";

    el.teleFps.textContent = `${Number(h.infer_fps || 0).toFixed(1)} FPS (${Number(h.infer_latency_ms || 0).toFixed(0)}ms)`;
    el.teleResource.textContent = `${Number(h.cpu_percent || 0).toFixed(0)}% · ${Number(h.memory_rss_mb || 0).toFixed(0)} MB`;
    const dbName = h.db_engine || "BangDB";
    el.teleDisk.textContent = `${dbName} (${Number(h.db_size_mb || 0).toFixed(1)}MB · 여유 ${Number(h.disk_free_gb || 0).toFixed(1)}GB)`;
    const dbNote = document.getElementById("db-engine-note");
    if (dbNote && h.db_engine) {
      dbNote.textContent = `${h.db_engine} 시계열 압축 (커밋 ${(h.db_commits || 0).toLocaleString()} · WAL ${Number(h.db_wal_kb || 0).toFixed(0)}KB)`;
    }

    const res = h.resolution || [1280, 720];
    el.videoMeta.textContent = `${res[0]}×${res[1]} · 실시간 추적 ${h.active_tracks || 0}대 · 교차로 진입중 ${h.inside_intersection || 0}대`;

    const paused = Boolean(h.paused);
    el.btnPause.textContent = paused ? "카운팅 재개" : "일시정지";
    el.liveBadge.textContent = paused ? "PAUSED" : "LIVE";
    el.liveBadge.classList.toggle("paused", paused);
  }

  function renderSummary(s) {
    if (!s) return;
    const total = s.total_count || 0;
    el.kpiTotal.textContent = total.toLocaleString("ko-KR");

    const mv = s.by_movement || {};
    el.mvStraight.textContent = (mv.straight || 0).toLocaleString("ko-KR");
    el.mvLeft.textContent = (mv.left || 0).toLocaleString("ko-KR");
    el.mvRight.textContent = (mv.right || 0).toLocaleString("ko-KR");
    el.mvUturn.textContent = (mv.uturn || 0).toLocaleString("ko-KR");

    const cls = s.by_class || {};
    const pairs = [
      ["car", el.cntCar, el.pctCar],
      ["bus", el.cntBus, el.pctBus],
      ["truck", el.cntTruck, el.pctTruck],
      ["motorcycle", el.cntMoto, el.pctMoto],
    ];
    for (const [key, cntNode, pctNode] of pairs) {
      const c = cls[key] || 0;
      const pct = total > 0 ? ((c / total) * 100).toFixed(1) : "0.0";
      cntNode.textContent = c.toLocaleString("ko-KR");
      pctNode.textContent = `${pct}%`;
    }

    renderRouteDetailTable(s.by_route || [], total);
    renderOdMatrix(s.by_route || []);
    renderTimelineChart(s.timeline_15m || []);
    renderRecentFeed(s.recent_events || []);
  }

  function renderRouteDetailTable(routes, grandTotal) {
    if (!routes.length) {
      el.routeDetailTbody.innerHTML =
        '<tr><td colspan="8" class="empty-cell">차량이 교차로 진입선과 진출선을 통과하면 방향별 통계가 즉시 표시됩니다.</td></tr>';
      return;
    }
    const html = routes
      .map((r) => {
        const share = grandTotal > 0 ? (r.total / grandTotal) * 100 : 0;
        const mvCls = `mv-${r.movement_type || "straight"}`;
        return `<tr>
          <td><strong>${escapeHtml(r.entry_gate_name)}</strong> → <strong>${escapeHtml(r.exit_gate_name)}</strong></td>
          <td><span class="mv-badge ${mvCls}">${escapeHtml(r.movement_label)}</span></td>
          <td class="num mono">${(r.car || 0).toLocaleString()}</td>
          <td class="num mono">${(r.bus || 0).toLocaleString()}</td>
          <td class="num mono">${(r.truck || 0).toLocaleString()}</td>
          <td class="num mono">${(r.motorcycle || 0).toLocaleString()}</td>
          <td class="num mono"><strong>${(r.total || 0).toLocaleString()}</strong></td>
          <td>
            <div class="share-bar-wrap">
              <div class="share-bar-track"><div class="share-bar-fill" style="width:${share.toFixed(1)}%"></div></div>
              <span class="mono" style="font-size:11.5px;color:#9fb0c3">${share.toFixed(1)}%</span>
            </div>
          </td>
        </tr>`;
      })
      .join("");
    el.routeDetailTbody.innerHTML = html;
  }

  function renderOdMatrix(routes) {
    const gates = (state.config && state.config.gates) ? state.config.gates.filter((g) => g.enabled) : [];
    if (!gates.length) {
      el.odMatrixContainer.innerHTML = '<div class="empty-cell">활성화된 도로 게이트가 없습니다.</div>';
      return;
    }
    const map = {};
    for (const r of routes) {
      map[`${r.entry_gate_id}->${r.exit_gate_id}`] = r.total || 0;
    }

    let thead = "<thead><tr><th>진입 \\ 진출</th>";
    for (const g of gates) {
      thead += `<th class="num">${escapeHtml(g.name)}</th>`;
    }
    thead += '<th class="num">진입 합계</th></tr></thead>';

    let tbody = "<tbody>";
    const colSums = new Array(gates.length).fill(0);
    let grand = 0;

    for (const gin of gates) {
      let rowSum = 0;
      tbody += `<tr><td><strong>${escapeHtml(gin.name)}</strong></td>`;
      gates.forEach((gout, idx) => {
        const val = map[`${gin.id}->${gout.id}`] || 0;
        rowSum += val;
        colSums[idx] += val;
        grand += val;
        const dim = val === 0 ? "color:#526377" : "font-weight:600";
        tbody += `<td class="num mono" style="${dim}">${val.toLocaleString()}</td>`;
      });
      tbody += `<td class="num mono"><strong>${rowSum.toLocaleString()}</strong></td></tr>`;
    }

    tbody += '<tr style="background:#16202c"><td><strong>진출 합계</strong></td>';
    for (const cs of colSums) {
      tbody += `<td class="num mono"><strong>${cs.toLocaleString()}</strong></td>`;
    }
    tbody += `<td class="num mono" style="color:#38bdf8"><strong>${grand.toLocaleString()}</strong></td></tr></tbody>`;

    el.odMatrixContainer.innerHTML = `<table class="data-table">${thead}${tbody}</table>`;
  }

  function renderTimelineChart(buckets) {
    const canvas = el.timelineCanvas;
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 20) return;

    const w = Math.floor(rect.width);
    const h = Math.floor(rect.height);
    if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
      canvas.width = w * dpr;
      canvas.height = h * dpr;
    }
    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    if (!buckets.length) {
      ctx.fillStyle = "#6e8196";
      ctx.font = "12px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("15분 단위 시간대 데이터가 집계 중입니다.", w / 2, h / 2);
      ctx.restore();
      return;
    }

    const padL = 34, padR = 12, padT = 14, padB = 24;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const maxVal = Math.max(5, ...buckets.map((b) => b.total || 0));

    // 눈금선
    ctx.strokeStyle = "#1e2a38";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#6e8196";
    ctx.font = "10.5px monospace";
    ctx.textAlign = "right";
    for (let i = 0; i <= 2; i++) {
      const ratio = i / 2;
      const y = padT + plotH - ratio * plotH;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
      ctx.fillText(String(Math.round(maxVal * ratio)), padL - 5, y + 3);
    }

    const step = plotW / Math.max(1, buckets.length);
    const barW = Math.min(28, Math.max(6, step * 0.62));
    const keys = ["car", "bus", "truck", "motorcycle"];

    buckets.forEach((b, idx) => {
      const x = padL + idx * step + (step - barW) / 2;
      let yCursor = padT + plotH;
      for (const k of keys) {
        const v = b[k] || 0;
        if (v <= 0) continue;
        const bh = (v / maxVal) * plotH;
        ctx.fillStyle = VEHICLE_COLORS[k];
        ctx.fillRect(x, yCursor - bh, barW, bh);
        yCursor -= bh;
      }

      if (buckets.length <= 8 || idx % Math.ceil(buckets.length / 6) === 0) {
        const label = (b.bucket || "").slice(11, 16);
        ctx.fillStyle = "#8ca0b5";
        ctx.font = "10px monospace";
        ctx.textAlign = "center";
        ctx.fillText(label, x + barW / 2, h - 7);
      }
    });

    ctx.restore();
  }

  function renderRecentFeed(events) {
    el.feedNote.textContent = `최근 ${events.length}건`;
    if (!events.length) {
      el.feedList.innerHTML = '<div class="empty-cell">통과 차량 대기 중...</div>';
      return;
    }
    el.feedList.innerHTML = events
      .slice(0, 25)
      .map((ev) => {
        const timePart = (ev.iso_time || "").slice(11, 19);
        const mvCls = `mv-${ev.movement_type || "straight"}`;
        const vtCls = `vtype-${ev.vehicle_type || "car"}`;
        return `<div class="feed-row">
          <span class="feed-time mono">${escapeHtml(timePart)}</span>
          <span class="feed-route" title="${escapeHtml(ev.route_label)}">${escapeHtml(ev.route_label)}</span>
          <span class="mv-badge ${mvCls}">${escapeHtml(ev.movement_label)}</span>
          <span class="vtype-tag ${vtCls}">${escapeHtml(ev.vehicle_label)}</span>
        </div>`;
      })
      .join("");
  }

  function buildLocalQuadGrid(quad, steps = 4) {
    if (!Array.isArray(quad) || quad.length !== 4) return [];
    const [nw, ne, se, sw] = quad;
    const bilerp = (u, v) => {
      const topX = nw[0] * (1 - u) + ne[0] * u;
      const topY = nw[1] * (1 - u) + ne[1] * u;
      const botX = sw[0] * (1 - u) + se[0] * u;
      const botY = sw[1] * (1 - u) + se[1] * u;
      return [topX * (1 - v) + botX * v, topY * (1 - v) + botY * v];
    };
    const lines = [];
    for (let i = 0; i <= steps; i++) {
      const t = i / steps;
      lines.push([bilerp(t, 0), bilerp(t, 1)]);
      lines.push([bilerp(0, t), bilerp(1, t)]);
    }
    return lines;
  }

  // ── 영상 위 인터랙티브 게이트 · 3D 원근 지면 격자 · 한글 라벨 · ROI 오버레이 Canvas ──
  function renderOverlayCanvas() {
    const canvas = el.overlayCanvas;
    const rect = el.viewport.getBoundingClientRect();
    if (rect.width < 20 || rect.height < 20) return;

    const dpr = window.devicePixelRatio || 1;
    const w = Math.floor(rect.width);
    const h = Math.floor(rect.height);
    if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
      canvas.width = w * dpr;
      canvas.height = h * dpr;
    }

    const ctx = canvas.getContext("2d");
    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const gates = state.editMode
      ? state.draftGates
      : (state.config && state.config.gates ? state.config.gates : []);
    const enabledGates = gates.filter((g) => g.enabled !== false);
    const perspCfg = (state.config && state.config.perspective) || {};
    const effRoi = state.health && state.health.effective_roi;
    const showGrid = state.editMode || (perspCfg.enabled !== false && perspCfg.show_ground_grid !== false);
    const activeQuad = state.editMode
      ? state.draftQuad
      : ((state.health && state.health.perspective_quad) || perspCfg.quad || []);

    const { z, u0, v0 } = getViewWindow();

    // 프레임 좌표계 레이어 (뷰포트 확대·패닝 시 MJPEG 영상과 1:1 픽셀 동기화)
    ctx.save();
    if (z > 1.001) {
      ctx.translate(-u0 * z * w, -v0 * z * h);
      ctx.scale(z, z);
    }

    // 1) Smart ROI 영역 표시 (편집 모드 시 강조)
    if (effRoi && (effRoi[0] > 0.01 || effRoi[1] > 0.01 || effRoi[2] < 0.99 || effRoi[3] < 0.99)) {
      const rx = effRoi[0] * w;
      const ry = effRoi[1] * h;
      const rw = (effRoi[2] - effRoi[0]) * w;
      const rh = (effRoi[3] - effRoi[1]) * h;
      ctx.save();
      ctx.setLineDash([6 / z, 5 / z]);
      ctx.strokeStyle = state.editMode ? "rgba(56, 189, 248, 0.72)" : "rgba(159, 176, 195, 0.28)";
      ctx.lineWidth = 1.4 / z;
      ctx.strokeRect(rx, ry, rw, rh);
      ctx.setLineDash([]);
      ctx.fillStyle = "rgba(11, 16, 22, 0.76)";
      ctx.fillRect(rx + 4, ry + 4, 166, 19);
      ctx.fillStyle = "#9fb0c3";
      ctx.font = "600 11px sans-serif";
      ctx.fillText("원거리 ROI + 상단 집중 줌", rx + 9, ry + 17);
      ctx.restore();
    }

    // 1.5) 3D 원근 호모그래피 지면 보정 격자 (Perspective Ground Grid)
    if (showGrid && Array.isArray(activeQuad) && activeQuad.length === 4) {
      const gridLines = state.editMode
        ? buildLocalQuadGrid(activeQuad, 4)
        : ((state.health && state.health.perspective_grid && state.health.perspective_grid.length)
            ? state.health.perspective_grid
            : buildLocalQuadGrid(activeQuad, 4));

      ctx.save();
      ctx.strokeStyle = state.editMode ? "rgba(45, 212, 191, 0.45)" : "rgba(45, 212, 191, 0.19)";
      ctx.lineWidth = (state.editMode ? 1.4 : 1.0) / z;
      for (const seg of gridLines) {
        ctx.beginPath();
        ctx.moveTo(seg[0][0] * w, seg[0][1] * h);
        ctx.lineTo(seg[1][0] * w, seg[1][1] * h);
        ctx.stroke();
      }

      // 외곽 원근 사각형 테두리
      ctx.beginPath();
      activeQuad.forEach((pt, idx) => {
        if (idx === 0) ctx.moveTo(pt[0] * w, pt[1] * h);
        else ctx.lineTo(pt[0] * w, pt[1] * h);
      });
      ctx.closePath();
      ctx.strokeStyle = state.editMode ? "rgba(45, 212, 191, 0.88)" : "rgba(45, 212, 191, 0.36)";
      ctx.lineWidth = (state.editMode ? 2.0 : 1.2) / z;
      ctx.stroke();
      ctx.restore();
    }

    // 2) 교차로 중심점 계산 (진입 화살표 방향 표시용)
    let cx = w * 0.5;
    let cy = h * 0.5;
    if (enabledGates.length > 0) {
      let sx = 0, sy = 0;
      for (const g of enabledGates) {
        sx += 0.5 * (g.p1[0] + g.p2[0]) * w;
        sy += 0.5 * (g.p1[1] + g.p2[1]) * h;
      }
      cx = sx / enabledGates.length;
      cy = sy / enabledGates.length;
    }

    if (state.editMode) {
      ctx.beginPath();
      ctx.arc(cx, cy, 5 / z, 0, Math.PI * 2);
      ctx.fillStyle = "rgba(251, 191, 36, 0.9)";
      ctx.fill();
    }

    // 3) 각 게이트 선분, 교차로 진입 방향 법선 화살표, 실시간 진입/진출 배지 렌더링
    const gateTotals = (state.summary && state.summary.gate_totals) || {};

    gates.forEach((g) => {
      if (g.enabled === false) return;
      const x1 = g.p1[0] * w;
      const y1 = g.p1[1] * h;
      const x2 = g.p2[0] * w;
      const y2 = g.p2[1] * h;
      const mx = 0.5 * (x1 + x2);
      const my = 0.5 * (y1 + y2);
      const color = g.color || "#38bdf8";

      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.strokeStyle = "rgba(6, 10, 15, 0.85)";
      ctx.lineWidth = (state.editMode ? 7 : 5) / z;
      ctx.lineCap = "round";
      ctx.stroke();

      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.strokeStyle = color;
      ctx.lineWidth = (state.editMode ? 4 : 3) / z;
      ctx.lineCap = "round";
      ctx.stroke();

      // 게이트 선분에 수직이며 교차로 중심(cx, cy)을 향하는 내향 법선 화살표
      const sdx = x2 - x1;
      const sdy = y2 - y1;
      const slen = Math.hypot(sdx, sdy);
      let ux, uy;
      if (slen > 4) {
        ux = -sdy / slen;
        uy = sdx / slen;
        if (ux * (cx - mx) + uy * (cy - my) < 0) {
          ux = -ux;
          uy = -uy;
        }
      } else {
        const vx = cx - mx;
        const vy = cy - my;
        const vlen = Math.hypot(vx, vy) || 1;
        ux = vx / vlen;
        uy = vy / vlen;
      }
      const ax = mx + ux * (20 / z);
      const ay = my + uy * (20 / z);

      ctx.beginPath();
      ctx.moveTo(mx, my);
      ctx.lineTo(ax, ay);
      ctx.strokeStyle = color;
      ctx.lineWidth = 2.2 / z;
      ctx.stroke();

      const headLen = 7 / z;
      const angle = Math.atan2(uy, ux);
      ctx.beginPath();
      ctx.moveTo(ax, ay);
      ctx.lineTo(ax - headLen * Math.cos(angle - Math.PI / 6), ay - headLen * Math.sin(angle - Math.PI / 6));
      ctx.lineTo(ax - headLen * Math.cos(angle + Math.PI / 6), ay - headLen * Math.sin(angle + Math.PI / 6));
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.fill();

      const gt = gateTotals[g.id] || { in: 0, out: 0 };
      const labelText = `${g.name}  진입 ${gt.in} · 진출 ${gt.out}`;
      ctx.font = "600 12px Pretendard, 'Malgun Gothic', sans-serif";
      const tw = ctx.measureText(labelText).width;
      const bx = Math.max(6, Math.min(w - tw - 20, mx - (tw + 14) / 2));
      const by = Math.max(6, Math.min(h - 28, my - 26));

      ctx.fillStyle = "rgba(11, 16, 22, 0.86)";
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.2 / z;
      roundRect(ctx, bx, by, tw + 14, 22, 5);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = "#f1f5f9";
      ctx.fillText(labelText, bx + 7, by + 15);

      if (state.editMode) {
        for (const [px, py] of [[x1, y1], [x2, y2]]) {
          ctx.beginPath();
          ctx.arc(px, py, 8 / z, 0, Math.PI * 2);
          ctx.fillStyle = "#0b1016";
          ctx.fill();
          ctx.lineWidth = 2.5 / z;
          ctx.strokeStyle = color;
          ctx.stroke();
        }
      }
    });

    // 4) 편집 모드: 4개 원근 지면 기준점(청록 마름모 P1~P4) 핸들 렌더링
    if (state.editMode && Array.isArray(state.draftQuad) && state.draftQuad.length === 4) {
      const qLabels = ["P1 지면기준1", "P2 지면기준2", "P3 지면기준3", "P4 지면기준4"];
      state.draftQuad.forEach((pt, idx) => {
        const qx = pt[0] * w;
        const qy = pt[1] * h;
        const r = 9 / z;
        ctx.beginPath();
        ctx.moveTo(qx, qy - r);
        ctx.lineTo(qx + r, qy);
        ctx.lineTo(qx, qy + r);
        ctx.lineTo(qx - r, qy);
        ctx.closePath();
        ctx.fillStyle = "#082f49";
        ctx.fill();
        ctx.lineWidth = 2.4 / z;
        ctx.strokeStyle = "#2dd4bf";
        ctx.stroke();

        ctx.font = "700 10.5px sans-serif";
        ctx.fillStyle = "#5eead4";
        ctx.fillText(qLabels[idx], Math.min(w - 72, Math.max(6, qx + 11 / z)), Math.max(14, qy + 4));
      });
    }

    ctx.restore();

    // 5) 화면 고정 HUD 배지 (우측 상단: 다각도 원근 각도 + 현재 확대 배율 표시)
    if (showGrid || z > 1.01) {
      const pDeg = Math.round((state.health && state.health.camera_pitch_deg) ?? perspCfg.camera_pitch_deg ?? 32);
      const yDeg = Math.round((state.health && state.health.camera_yaw_deg) ?? perspCfg.camera_yaw_deg ?? -8);
      const rDeg = Math.round((state.health && state.health.camera_roll_deg) ?? perspCfg.camera_roll_deg ?? 0);
      const sensorZ = Number((state.config && state.config.camera && state.config.camera.zoom_factor) || 1.0);
      const zoomParts = [];
      if (z > 1.01) zoomParts.push(`화면 ${z.toFixed(1)}×`);
      if (sensorZ > 1.01) zoomParts.push(`센서 ${sensorZ.toFixed(1)}×`);
      const zoomTag = zoomParts.length ? ` · ${zoomParts.join(" / ")}` : "";
      const hudTxt = `다각도 지면 보정 · ${formatAngleSummary(pDeg, yDeg, rDeg)}${zoomTag}`;
      ctx.font = "600 11px Pretendard, 'Malgun Gothic', sans-serif";
      const htw = ctx.measureText(hudTxt).width;
      const hx = Math.max(8, w - htw - 24);
      const hy = 10;
      ctx.fillStyle = "rgba(9, 18, 26, 0.86)";
      ctx.strokeStyle = "rgba(45, 212, 191, 0.55)";
      ctx.lineWidth = 1;
      roundRect(ctx, hx, hy, htw + 14, 20, 4);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = "#5eead4";
      ctx.fillText(hudTxt, hx + 7, hy + 14);
    }

    ctx.restore();
  }

  function roundRect(ctx, x, y, width, height, radius) {
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.lineTo(x + width - radius, y);
    ctx.quadraticCurveTo(x + width, y, x + width, y + radius);
    ctx.lineTo(x + width, y + height - radius);
    ctx.quadraticCurveTo(x + width, y + height, x + width - radius, y + height);
    ctx.lineTo(x + radius, y + height);
    ctx.quadraticCurveTo(x, y + height, x, y + height - radius);
    ctx.lineTo(x, y + radius);
    ctx.quadraticCurveTo(x, y, x + radius, y);
    ctx.closePath();
  }

  // ── 게이트 및 4점 원근 사각형 마우스/터치 드래그 편집 인터랙션 ──
  function setEditMode(enabled) {
    state.editMode = enabled;
    el.btnToggleEdit.classList.toggle("active", enabled);
    el.editBanner.classList.toggle("hidden", !enabled);
    el.gateListEditor.classList.toggle("hidden", !enabled);
    el.overlayCanvas.classList.toggle("editable", enabled);
    if (enabled && state.config) {
      state.draftGates = JSON.parse(JSON.stringify(state.config.gates || []));
      const qSrc =
        (state.health && state.health.perspective_quad) ||
        (state.config.perspective && state.config.perspective.quad) ||
        [[0.27, 0.32], [0.66, 0.28], [0.85, 0.73], [0.20, 0.85]];
      state.draftQuad = JSON.parse(JSON.stringify(qSrc));
      state.quadManuallyEdited = !Boolean(
        state.config.perspective && (state.config.perspective.auto_quad_from_gates ?? true)
      );
      renderGateListEditor();
    }
    renderOverlayCanvas();
  }

  function renderGateListEditor() {
    el.gateListEditor.innerHTML = state.draftGates
      .map(
        (g, idx) => `<div class="gate-edit-chip">
          <span class="gate-color-dot" style="background:${escapeHtml(g.color)}"></span>
          <input type="text" class="gate-name-input" data-gidx="${idx}" value="${escapeHtml(g.name)}" aria-label="게이트 이름" />
          <button type="button" class="gate-del-btn" data-del-gidx="${idx}" title="이 게이트 삭제">✕</button>
        </div>`
      )
      .join("");

    el.gateListEditor.querySelectorAll(".gate-name-input").forEach((inp) => {
      inp.addEventListener("input", (e) => {
        const idx = Number(e.target.dataset.gidx);
        if (state.draftGates[idx]) {
          state.draftGates[idx].name = e.target.value;
          renderOverlayCanvas();
        }
      });
    });

    el.gateListEditor.querySelectorAll(".gate-del-btn").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        const idx = Number(e.currentTarget.dataset.delGidx);
        if (state.draftGates.length <= 2) {
          showToast("최소 2개 이상의 게이트가 필요합니다.");
          return;
        }
        state.draftGates.splice(idx, 1);
        renderGateListEditor();
        renderOverlayCanvas();
      });
    });
  }

  function getPointerNorm(evt) {
    const rect = el.overlayCanvas.getBoundingClientRect();
    const touch = evt.touches && evt.touches[0] ? evt.touches[0] : null;
    const clientX = touch ? touch.clientX : evt.clientX;
    const clientY = touch ? touch.clientY : evt.clientY;
    const vx = (clientX - rect.left) / Math.max(1, rect.width);
    const vy = (clientY - rect.top) / Math.max(1, rect.height);
    const { z, u0, v0 } = getViewWindow();
    const rawNx = u0 + vx / z;
    const rawNy = v0 + vy / z;
    const nx = Math.max(0.02, Math.min(0.98, rawNx));
    const ny = Math.max(0.02, Math.min(0.98, rawNy));
    return {
      nx,
      ny,
      px: rawNx * rect.width,
      py: rawNy * rect.height,
      w: rect.width,
      h: rect.height,
      z,
    };
  }

  function pointToSegPx(px, py, x1, y1, x2, y2) {
    const dx = x2 - x1;
    const dy = y2 - y1;
    const l2 = dx * dx + dy * dy;
    if (l2 < 1) return Math.hypot(px - x1, py - y1);
    const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / l2));
    return Math.hypot(px - (x1 + t * dx), py - (y1 + t * dy));
  }

  el.overlayCanvas.addEventListener("mousedown", onCanvasPointerDown);
  window.addEventListener("mousemove", onCanvasPointerMove);
  window.addEventListener("mouseup", () => {
    state.dragging = null;
    if (state.panning) {
      state.panning = null;
      if (el.viewport) el.viewport.classList.remove("panning");
    }
  });
  el.overlayCanvas.addEventListener("touchstart", onCanvasPointerDown, { passive: false });
  window.addEventListener("touchmove", onCanvasPointerMove, { passive: false });
  window.addEventListener("touchend", () => {
    state.dragging = null;
    if (state.panning) {
      state.panning = null;
      if (el.viewport) el.viewport.classList.remove("panning");
    }
  });

  // ── 뷰포트 마우스 휠 확대 · 드래그 패닝 · 더블클릭 초기화 ──
  function isInsideZoomHud(target) {
    return Boolean(el.zoomHud && target && el.zoomHud.contains(target));
  }

  if (el.viewport) {
    el.viewport.addEventListener(
      "wheel",
      (evt) => {
        if (isInsideZoomHud(evt.target)) return;
        evt.preventDefault();
        const rect = el.viewport.getBoundingClientRect();
        const ax = Math.max(0, Math.min(1, (evt.clientX - rect.left) / Math.max(1, rect.width)));
        const ay = Math.max(0, Math.min(1, (evt.clientY - rect.top) / Math.max(1, rect.height)));
        const factor = evt.deltaY < 0 ? 1.18 : 1 / 1.18;
        setViewportZoom(state.viewZoom * factor, ax, ay);
      },
      { passive: false }
    );

    const startPan = (evt) => {
      if (isInsideZoomHud(evt.target) || state.dragging) return;
      if (state.viewZoom <= 1.01) return;
      if (evt.touches && evt.touches.length > 1) return;
      const touch = evt.touches && evt.touches[0] ? evt.touches[0] : null;
      const clientX = touch ? touch.clientX : evt.clientX;
      const clientY = touch ? touch.clientY : evt.clientY;
      state.panning = {
        startClientX: clientX,
        startClientY: clientY,
        origCx: state.viewCenterX,
        origCy: state.viewCenterY,
      };
      el.viewport.classList.add("panning");
      if (evt.cancelable) evt.preventDefault();
    };

    const movePan = (evt) => {
      if (!state.panning || state.dragging) return;
      const touch = evt.touches && evt.touches[0] ? evt.touches[0] : null;
      const clientX = touch ? touch.clientX : evt.clientX;
      const clientY = touch ? touch.clientY : evt.clientY;
      const rect = el.viewport.getBoundingClientRect();
      const { z } = getViewWindow();
      const dxNorm = (clientX - state.panning.startClientX) / Math.max(1, rect.width * z);
      const dyNorm = (clientY - state.panning.startClientY) / Math.max(1, rect.height * z);
      state.viewCenterX = state.panning.origCx - dxNorm;
      state.viewCenterY = state.panning.origCy - dyNorm;
      applyViewportTransform();
      if (evt.cancelable && touch) evt.preventDefault();
    };

    el.viewport.addEventListener("mousedown", startPan);
    window.addEventListener("mousemove", movePan);
    el.viewport.addEventListener("touchstart", startPan, { passive: false });
    window.addEventListener("touchmove", movePan, { passive: false });
    el.viewport.addEventListener("dblclick", (evt) => {
      if (isInsideZoomHud(evt.target) || state.editMode) return;
      setViewportZoom(1.0);
    });
  }

  // ── 줌 HUD 버튼 & 센서/광학 줌 적용 ──
  async function applySensorZoomToBackend(targetZoom, cx = 0.5, cy = 0.5) {
    try {
      const res = await fetchJson("/api/camera/zoom", {
        method: "POST",
        body: JSON.stringify({
          zoom_factor: Number(targetZoom),
          zoom_center_x: Number(cx),
          zoom_center_y: Number(cy),
        }),
      });
      state.viewZoom = 1.0;
      state.viewCenterX = 0.5;
      state.viewCenterY = 0.5;
      applyConfigToState(res.config);
      if (res.zoom_factor > 1.01) {
        showToast(`카메라 센서/광학 줌 ${res.zoom_factor.toFixed(1)}× 적용 완료 (원거리 검출 해상도 향상)`);
      } else {
        showToast("카메라 센서/광학 줌이 1.0× 기본 배율로 초기화되었습니다.");
      }
    } catch (err) {
      showToast(`센서 줌 적용 오류: ${err.message}`);
    }
  }

  if (el.btnZoomIn) {
    el.btnZoomIn.addEventListener("click", () => setViewportZoom(Math.min(5.0, state.viewZoom + 0.5)));
  }
  if (el.btnZoomOut) {
    el.btnZoomOut.addEventListener("click", () => setViewportZoom(Math.max(1.0, state.viewZoom - 0.5)));
  }
  if (el.lblZoomReadout) {
    el.lblZoomReadout.addEventListener("dblclick", () => setViewportZoom(1.0));
  }
  document.querySelectorAll(".zoom-preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = Number(btn.dataset.zoom || 1.0);
      setViewportZoom(target);
    });
  });
  if (el.btnZoomReset) {
    el.btnZoomReset.addEventListener("click", async () => {
      setViewportZoom(1.0);
      const sensorZ = Number((state.config && state.config.camera && state.config.camera.zoom_factor) || 1.0);
      if (sensorZ > 1.01) {
        await applySensorZoomToBackend(1.0, 0.5, 0.5);
      } else {
        showToast("화면 확대 및 패닝을 1.0×로 초기화했습니다.");
      }
    });
  }
  if (el.btnSensorZoom) {
    el.btnSensorZoom.addEventListener("click", async () => {
      const { z, cx, cy } = getViewWindow();
      const currSensorZ = Number((state.config && state.config.camera && state.config.camera.zoom_factor) || 1.0);
      if (z > 1.01) {
        await applySensorZoomToBackend(Math.min(4.0, z * currSensorZ), cx, cy);
      } else if (currSensorZ > 1.01) {
        await applySensorZoomToBackend(1.0, 0.5, 0.5);
      } else {
        await applySensorZoomToBackend(1.8, 0.5, 0.5);
      }
    });
  }
  if (el.inpSensorZoom) {
    el.inpSensorZoom.addEventListener("input", () => {
      if (el.lblSensorZoomVal) {
        el.lblSensorZoomVal.textContent = `${Number(el.inpSensorZoom.value || 1.0).toFixed(1)}×`;
      }
    });
  }

  // ── 원클릭 카메라 채널 전환 ──
  async function switchCameraChannel(payload) {
    if (el.btnSwitchCamera) el.btnSwitchCamera.disabled = true;
    try {
      const res = await fetchJson("/api/camera/switch", {
        method: "POST",
        body: JSON.stringify(payload || { direction: "next" }),
      });
      setEditMode(false);
      if (res.channels) renderCameraChannelOptions(res.channels);
      if (res.config) applyConfigToState(res.config);
      const label = (res.active_channel && res.active_channel.label) || "카메라";
      showToast(`카메라 전환 완료: ${label}`);
    } catch (err) {
      showToast(`카메라 전환 실패: ${err.message}`);
    } finally {
      if (el.btnSwitchCamera) el.btnSwitchCamera.disabled = false;
    }
  }

  if (el.btnSwitchCamera) {
    el.btnSwitchCamera.addEventListener("click", () => switchCameraChannel({ direction: "next" }));
  }
  if (el.selQuickCamera) {
    el.selQuickCamera.addEventListener("change", () => {
      if (el.selQuickCamera.value) {
        switchCameraChannel({ channel_id: el.selQuickCamera.value });
      }
    });
  }

  function onCanvasPointerDown(evt) {
    if (!state.editMode) return;
    const { nx, ny, px, py, w, h, z } = getPointerNorm(evt);
    const invZ = 1 / Math.max(1, z);

    // 0) 4점 원근 사각형 마름모 핸들 검사 (반경 16px / z)
    if (Array.isArray(state.draftQuad) && state.draftQuad.length === 4) {
      for (let q = 0; q < 4; q++) {
        const qx = state.draftQuad[q][0] * w;
        const qy = state.draftQuad[q][1] * h;
        if (Math.hypot(px - qx, py - qy) <= 16 * invZ) {
          state.dragging = { kind: "quad", quadIdx: q };
          if (evt.cancelable) evt.preventDefault();
          return;
        }
      }
    }

    // 1) 게이트 끝점 핸들 검사 (반경 15px / z)
    for (let i = state.draftGates.length - 1; i >= 0; i--) {
      const g = state.draftGates[i];
      const p1x = g.p1[0] * w, p1y = g.p1[1] * h;
      const p2x = g.p2[0] * w, p2y = g.p2[1] * h;
      if (Math.hypot(px - p1x, py - p1y) <= 15 * invZ) {
        state.dragging = { kind: "gate", gateIdx: i, pointKey: "p1" };
        if (evt.cancelable) evt.preventDefault();
        return;
      }
      if (Math.hypot(px - p2x, py - p2y) <= 15 * invZ) {
        state.dragging = { kind: "gate", gateIdx: i, pointKey: "p2" };
        if (evt.cancelable) evt.preventDefault();
        return;
      }
    }

    // 2) 게이트 선분 자체 드래그 (평행 이동)
    for (let i = state.draftGates.length - 1; i >= 0; i--) {
      const g = state.draftGates[i];
      const d = pointToSegPx(px, py, g.p1[0] * w, g.p1[1] * h, g.p2[0] * w, g.p2[1] * h);
      if (d <= 12 * invZ) {
        state.dragging = {
          kind: "gate",
          gateIdx: i,
          pointKey: "whole",
          startX: nx,
          startY: ny,
          origP1: [...g.p1],
          origP2: [...g.p2],
        };
        if (evt.cancelable) evt.preventDefault();
        return;
      }
    }
  }

  function onCanvasPointerMove(evt) {
    if (!state.editMode || !state.dragging) return;
    if (evt.cancelable && evt.touches) evt.preventDefault();
    const { nx, ny } = getPointerNorm(evt);

    if (state.dragging.kind === "quad") {
      state.draftQuad[state.dragging.quadIdx] = [Number(nx.toFixed(4)), Number(ny.toFixed(4))];
      state.quadManuallyEdited = true;
      renderOverlayCanvas();
      return;
    }

    const g = state.draftGates[state.dragging.gateIdx];
    if (!g) return;

    if (state.dragging.pointKey === "p1") {
      g.p1 = [Number(nx.toFixed(4)), Number(ny.toFixed(4))];
    } else if (state.dragging.pointKey === "p2") {
      g.p2 = [Number(nx.toFixed(4)), Number(ny.toFixed(4))];
    } else if (state.dragging.pointKey === "whole") {
      const dx = nx - state.dragging.startX;
      const dy = ny - state.dragging.startY;
      g.p1 = [
        Number(Math.max(0.02, Math.min(0.98, state.dragging.origP1[0] + dx)).toFixed(4)),
        Number(Math.max(0.02, Math.min(0.98, state.dragging.origP1[1] + dy)).toFixed(4)),
      ];
      g.p2 = [
        Number(Math.max(0.02, Math.min(0.98, state.dragging.origP2[0] + dx)).toFixed(4)),
        Number(Math.max(0.02, Math.min(0.98, state.dragging.origP2[1] + dy)).toFixed(4)),
      ];
    }
    renderOverlayCanvas();
  }

  // ── 버튼 및 컨트롤 이벤트 바인딩 ──
  el.btnToggleEdit.addEventListener("click", () => setEditMode(!state.editMode));
  el.btnCancelGates.addEventListener("click", () => setEditMode(false));

  if (el.btnResetQuad) {
    el.btnResetQuad.addEventListener("click", () => {
      state.quadManuallyEdited = false;
      if (state.health && state.health.perspective_quad) {
        state.draftQuad = JSON.parse(JSON.stringify(state.health.perspective_quad));
      }
      renderOverlayCanvas();
      showToast("저장 시 카메라 각도와 게이트 위치에 맞춰 원근 사각형이 자동 정렬됩니다.");
    });
  }

  el.btnAddGate.addEventListener("click", () => {
    const nextNum = state.draftGates.length + 1;
    const gid = `G${nextNum}_${Date.now().toString().slice(-3)}`;
    const color = GATE_PALETTE[(nextNum - 1) % GATE_PALETTE.length];
    state.draftGates.push({
      id: gid,
      name: `도로 #${nextNum}`,
      p1: [0.36, 0.5],
      p2: [0.64, 0.5],
      color,
      enabled: true,
    });
    renderGateListEditor();
    renderOverlayCanvas();
  });

  el.btnSaveGates.addEventListener("click", async () => {
    if (!state.config) return;
    const nextCfg = JSON.parse(JSON.stringify(state.config));
    nextCfg.gates = state.draftGates;
    nextCfg.perspective = nextCfg.perspective || {};
    nextCfg.perspective.quad = state.draftQuad;
    nextCfg.perspective.auto_quad_from_gates = !state.quadManuallyEdited;

    if (nextCfg.gates.length === 2) nextCfg.intersection_mode = "2way";
    else if (nextCfg.gates.length === 3) nextCfg.intersection_mode = "3way";
    else if (nextCfg.gates.length === 4) nextCfg.intersection_mode = "4way";
    else nextCfg.intersection_mode = "custom";

    try {
      const res = await fetchJson("/api/config", {
        method: "PUT",
        body: JSON.stringify(nextCfg),
      });
      setEditMode(false);
      applyConfigToState(res.config);
      showToast("원근 지면 보정 기준점과 도로 게이트 설정이 저장되었습니다.");
    } catch (err) {
      showToast(`저장 실패: ${err.message}`);
    }
  });

  async function applyPreset(mode, angleOverride = null) {
    try {
      const opts = { method: "POST" };
      if (angleOverride) {
        opts.body = JSON.stringify(angleOverride);
      }
      const res = await fetchJson(`/api/preset/${mode}`, opts);
      setEditMode(false);
      applyConfigToState(res.config);
      const p = Math.round(res.config.perspective.camera_pitch_deg);
      const y = Math.round(res.config.perspective.camera_yaw_deg);
      const r = Math.round(res.config.perspective.camera_roll_deg ?? 0);
      showToast(`${modeLabelKo(mode)} 원근 배치 적용 (${formatAngleSummary(p, y, r)})`);
    } catch (err) {
      showToast(`프리셋 적용 오류: ${err.message}`);
    }
  }

  el.btnPreset4Way.addEventListener("click", () => applyPreset("4way"));
  el.btnPreset3Way.addEventListener("click", () => applyPreset("3way"));
  if (el.btnPreset2Way) el.btnPreset2Way.addEventListener("click", () => applyPreset("2way"));

  // 카메라 조망 각도 빠른 프리셋 칩 클릭
  document.querySelectorAll(".angle-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const pitch = Number(chip.dataset.pitch || 32);
      const yaw = Number(chip.dataset.yaw || -8);
      const roll = Number(chip.dataset.roll || 0);
      if (el.inpCamPitch) {
        el.inpCamPitch.value = String(pitch);
        el.lblPitchVal.textContent = `${pitch}°`;
      }
      if (el.inpCamYaw) {
        el.inpCamYaw.value = String(yaw);
        el.lblYawVal.textContent = formatSignedDeg(yaw);
      }
      if (el.inpCamRoll) {
        el.inpCamRoll.value = String(roll);
        el.lblRollVal.textContent = formatSignedDeg(roll);
      }
      if (el.lblPerspSummary) {
        el.lblPerspSummary.textContent = formatAngleSummary(pitch, yaw, roll);
      }
      const currMode =
        state.config && ["2way", "3way", "4way"].includes(state.config.intersection_mode)
          ? state.config.intersection_mode
          : "4way";
      applyPreset(currMode, {
        camera_pitch_deg: pitch,
        camera_yaw_deg: yaw,
        camera_roll_deg: roll,
      });
    });
  });

  function updateAngleSummaryLabels() {
    const p = Number(el.inpCamPitch ? el.inpCamPitch.value : 32);
    const y = Number(el.inpCamYaw ? el.inpCamYaw.value : -8);
    const r = Number(el.inpCamRoll ? el.inpCamRoll.value : 0);
    if (el.lblPerspSummary) {
      el.lblPerspSummary.textContent = formatAngleSummary(p, y, r);
    }
  }

  if (el.inpCamPitch) {
    el.inpCamPitch.addEventListener("input", () => {
      const p = Number(el.inpCamPitch.value);
      el.lblPitchVal.textContent = `${p}°`;
      updateAngleSummaryLabels();
      const recAnchor = recommendedAnchorY(p);
      if (el.inpGroundAnchor) {
        el.inpGroundAnchor.value = recAnchor.toFixed(2);
        el.lblAnchorVal.textContent = recAnchor.toFixed(2);
      }
    });
  }

  if (el.inpCamYaw) {
    el.inpCamYaw.addEventListener("input", () => {
      el.lblYawVal.textContent = formatSignedDeg(el.inpCamYaw.value);
      updateAngleSummaryLabels();
    });
  }

  if (el.inpCamRoll) {
    el.inpCamRoll.addEventListener("input", () => {
      el.lblRollVal.textContent = formatSignedDeg(el.inpCamRoll.value);
      updateAngleSummaryLabels();
    });
  }

  if (el.inpGroundAnchor) {
    el.inpGroundAnchor.addEventListener("input", () => {
      el.lblAnchorVal.textContent = Number(el.inpGroundAnchor.value).toFixed(2);
    });
  }

  el.btnPause.addEventListener("click", async () => {
    const nextPaused = !(state.health && state.health.paused);
    await fetchJson("/api/pause", {
      method: "POST",
      body: JSON.stringify({ paused: nextPaused }),
    });
    showToast(nextPaused ? "카운팅을 일시정지했습니다." : "카운팅을 재개했습니다.");
  });

  el.btnExportXlsx.addEventListener("click", () => {
    window.location.href = "/api/export/xlsx";
  });

  el.btnExportCsv.addEventListener("click", () => {
    window.location.href = "/api/export/csv";
  });

  el.tabRouteDetail.addEventListener("click", () => {
    el.tabRouteDetail.classList.add("active");
    el.tabOdMatrix.classList.remove("active");
    el.viewRouteDetail.classList.remove("hidden");
    el.viewOdMatrix.classList.add("hidden");
  });

  el.tabOdMatrix.addEventListener("click", () => {
    el.tabOdMatrix.classList.add("active");
    el.tabRouteDetail.classList.remove("active");
    el.viewOdMatrix.classList.remove("hidden");
    el.viewRouteDetail.classList.add("hidden");
  });

  el.sideTabLive.addEventListener("click", () => {
    el.sideTabLive.classList.add("active");
    el.sideTabSettings.classList.remove("active");
    el.sideViewLive.classList.remove("hidden");
    el.sideViewSettings.classList.add("hidden");
  });

  el.sideTabSettings.addEventListener("click", () => {
    el.sideTabSettings.classList.add("active");
    el.sideTabLive.classList.remove("active");
    el.sideViewSettings.classList.remove("hidden");
    el.sideViewLive.classList.add("hidden");
  });

  el.selSourceType.addEventListener("change", updateSourceBoxVisibility);
  el.inpConfThresh.addEventListener("input", () => {
    el.lblConfVal.textContent = Number(el.inpConfThresh.value).toFixed(2);
  });

  el.btnScanUsb.addEventListener("click", async () => {
    el.btnScanUsb.disabled = true;
    el.btnScanUsb.textContent = "탐색 중...";
    try {
      const res = await fetchJson("/api/cameras");
      const cams = res.cameras || [];
      if (!cams.length) {
        el.selUsbIndex.innerHTML =
          '<option value="0">연결된 USB 카메라 미감지 (기본 #0)</option><option value="1">장치 #1</option>';
        showToast("현재 연결된 USB 카메라가 감지되지 않았습니다.");
      } else {
        el.selUsbIndex.innerHTML = cams
          .map((c) => `<option value="${c.index}">${escapeHtml(c.label)}</option>`)
          .join("");
        showToast(`${cams.length}개의 USB 영상 장치를 찾았습니다.`);
      }
    } catch (err) {
      showToast(`장치 탐색 실패: ${err.message}`);
    } finally {
      el.btnScanUsb.disabled = false;
      el.btnScanUsb.textContent = "장치 스캔";
    }
  });

  el.btnUploadVideo.addEventListener("click", async () => {
    const file = el.inpVideoUpload.files && el.inpVideoUpload.files[0];
    if (!file) {
      showToast("업로드할 동영상 파일을 먼저 선택하세요.");
      return;
    }
    el.btnUploadVideo.disabled = true;
    el.btnUploadVideo.textContent = "업로드 중...";
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await fetch("/api/upload-video", { method: "POST", body: fd });
      if (!res.ok) throw new Error(await res.text());
      const payload = await res.json();
      applyConfigToState(payload.config);
      showToast("동영상 업로드 완료 — 실제 YOLOv8 ONNX 다각도 원근 분석을 시작합니다.");
    } catch (err) {
      showToast(`업로드 오류: ${err.message}`);
    } finally {
      el.btnUploadVideo.disabled = false;
      el.btnUploadVideo.textContent = "업로드 및 분석";
    }
  });

  // 설정 폼 저장
  el.settingsForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    if (!state.config) return;
    const nextCfg = JSON.parse(JSON.stringify(state.config));
    const [rw, rh] = (el.selResolution.value || "1280x720").split("x").map(Number);

    const prevPitch = Number((nextCfg.perspective && nextCfg.perspective.camera_pitch_deg) ?? 32);
    const prevYaw = Number((nextCfg.perspective && nextCfg.perspective.camera_yaw_deg) ?? -8);
    const prevRoll = Number((nextCfg.perspective && nextCfg.perspective.camera_roll_deg) ?? 0);
    const prevZoom = Number((nextCfg.camera && nextCfg.camera.zoom_factor) ?? 1.0);
    const nextPitch = Number(el.inpCamPitch ? el.inpCamPitch.value : 32);
    const nextYaw = Number(el.inpCamYaw ? el.inpCamYaw.value : -8);
    const nextRoll = Number(el.inpCamRoll ? el.inpCamRoll.value : 0);
    const nextZoom = Number(el.inpSensorZoom ? el.inpSensorZoom.value : 1.0);

    nextCfg.session_name = el.inpSessionName.value.trim() || "교차로 교통량 조사 #1";
    nextCfg.camera.source_type = el.selSourceType.value;
    nextCfg.camera.usb_index = Number(el.selUsbIndex.value || 0);
    nextCfg.camera.width = rw || 1280;
    nextCfg.camera.height = rh || 720;
    nextCfg.camera.use_mjpg = el.chkUseMjpg.checked;
    nextCfg.camera.file_path = el.inpFilePath.value.trim();
    nextCfg.camera.rtsp_url = el.inpRtspUrl.value.trim();
    nextCfg.camera.simulator_layout = el.selSimLayout.value;
    nextCfg.camera.simulator_density = el.selSimDensity.value;
    nextCfg.camera.simulator_pitch_deg = nextPitch;
    nextCfg.camera.simulator_yaw_deg = nextYaw;
    nextCfg.camera.simulator_roll_deg = nextRoll;
    nextCfg.camera.zoom_factor = Math.max(1.0, Math.min(5.0, nextZoom));
    if (nextCfg.camera.zoom_factor <= 1.01) {
      nextCfg.camera.zoom_factor = 1.0;
      nextCfg.camera.zoom_center_x = 0.5;
      nextCfg.camera.zoom_center_y = 0.5;
    }

    nextCfg.perspective = nextCfg.perspective || {};
    nextCfg.perspective.enabled = el.chkPerspEnabled ? el.chkPerspEnabled.checked : true;
    nextCfg.perspective.camera_pitch_deg = nextPitch;
    nextCfg.perspective.camera_yaw_deg = nextYaw;
    nextCfg.perspective.camera_roll_deg = nextRoll;
    nextCfg.perspective.ground_anchor_y = Number(
      el.inpGroundAnchor ? el.inpGroundAnchor.value : recommendedAnchorY(nextPitch)
    );
    nextCfg.perspective.far_zone_boost = el.chkFarBoost ? el.chkFarBoost.checked : true;
    nextCfg.perspective.show_ground_grid = el.chkShowGrid ? el.chkShowGrid.checked : true;

    nextCfg.inference.preset = el.selDetectorPreset.value;
    nextCfg.inference.conf_threshold = Number(el.inpConfThresh.value);
    nextCfg.inference.infer_every_n_frames = Number(el.selFrameSkip.value || 1);
    nextCfg.inference.allow_entry_inference = el.chkEntryInfer.checked;

    nextCfg.roi.enabled = el.chkRoiAuto.checked;
    nextCfg.roi.auto_from_gates = el.chkRoiAuto.checked;

    // 시뮬레이터 모드에서 부각·방위각·수평 기울기·줌 또는 레이아웃 변경 시 정지선 게이트도 원근 각도에 맞춰 동기화
    const angleChanged =
      Math.abs(prevPitch - nextPitch) >= 0.5 ||
      Math.abs(prevYaw - nextYaw) >= 0.5 ||
      Math.abs(prevRoll - nextRoll) >= 0.5 ||
      Math.abs(prevZoom - nextZoom) >= 0.05;
    const simLayoutChanged =
      nextCfg.camera.source_type === "simulator" &&
      nextCfg.intersection_mode !== nextCfg.camera.simulator_layout;

    try {
      let res = await fetchJson("/api/config", {
        method: "PUT",
        body: JSON.stringify(nextCfg),
      });
      if (nextCfg.camera.source_type === "simulator" && (angleChanged || simLayoutChanged)) {
        res = await fetchJson(`/api/preset/${nextCfg.camera.simulator_layout}`, {
          method: "POST",
          body: JSON.stringify({
            camera_pitch_deg: nextPitch,
            camera_yaw_deg: nextYaw,
            camera_roll_deg: nextRoll,
          }),
        });
      }
      applyConfigToState(res.config);
      loadCameraChannels();
      showToast("다각도 카메라 원근 보정 및 검출 설정이 즉시 적용되었습니다.");
    } catch (err) {
      showToast(`설정 적용 실패: ${err.message}`);
    }
  });

  el.btnResetCounts.addEventListener("click", async () => {
    if (!state.config) return;
    const ok = window.confirm(
      `현재 세션('${state.config.session_name}')의 누적 통과 기록을 모두 0으로 초기화할까요?\n(새로운 세션명을 입력하고 저장하면 기존 기록을 보존한 채 새 조사를 시작할 수 있습니다.)`
    );
    if (!ok) return;
    try {
      const res = await fetchJson("/api/reset", { method: "POST" });
      showToast(`초기화 완료 (${res.deleted_rows}건 삭제)`);
    } catch (err) {
      showToast(`초기화 오류: ${err.message}`);
    }
  });

  window.addEventListener("resize", () => {
    renderOverlayCanvas();
    if (state.summary) renderTimelineChart(state.summary.timeline_15m || []);
  });

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ── 버전 관리 및 GitHub 자동 업데이트 제어 ──
  const updateEls = {
    badge: document.getElementById("btn-version-badge"),
    currVer: document.getElementById("lbl-current-version"),
    pill: document.getElementById("lbl-update-pill"),
    detail: document.getElementById("lbl-update-detail"),
    chkAutoCheck: document.getElementById("chk-auto-check-update"),
    chkAutoApply: document.getElementById("chk-auto-apply-update"),
    btnCheck: document.getElementById("btn-check-update"),
    btnApply: document.getElementById("btn-apply-update"),
    box: document.getElementById("update-management-box"),
  };

  function renderUpdateStatus(st, bangVer) {
    if (!st) return;
    const vinfo = st.version_info || {};
    const disp = vinfo.display_version || `v${st.current_version || "1.1.0"}`;
    const dbPart = bangVer ? ` · BangDB v${bangVer}` : "";
    if (updateEls.currVer) {
      updateEls.currVer.textContent = `현재 ${disp}${dbPart}`;
    }
    if (updateEls.badge) {
      if (st.update_available) {
        updateEls.badge.textContent = `v${st.current_version} → v${st.latest_version} 업데이트`;
        updateEls.badge.classList.add("has-update");
      } else {
        updateEls.badge.textContent = `v${st.current_version || "1.1.0"}`;
        updateEls.badge.classList.remove("has-update");
      }
    }
    if (updateEls.pill) {
      updateEls.pill.textContent = st.update_available ? `신규 v${st.latest_version}` : "최신 버전";
      updateEls.pill.classList.toggle("available", Boolean(st.update_available));
    }
    if (updateEls.btnApply) {
      updateEls.btnApply.classList.toggle("hidden", !st.update_available);
    }
    if (updateEls.detail) {
      if (st.last_error) {
        updateEls.detail.textContent = st.last_error;
      } else if (st.update_available) {
        const note = st.release_notes ? ` (${st.release_notes.slice(0, 90)})` : "";
        updateEls.detail.textContent = `새 버전 v${st.latest_version} 설치가 가능합니다${note}. BangDB 데이터는 안전하게 보존됩니다.`;
      } else if (st.last_checked_ts > 0) {
        const dt = new Date(st.last_checked_ts * 1000).toLocaleTimeString("ko-KR");
        updateEls.detail.textContent = `마지막 확인: ${dt} · 현재 최신 버전(v${st.current_version})을 실행 중입니다.`;
      }
    }
    if (st.preferences) {
      if (updateEls.chkAutoCheck) updateEls.chkAutoCheck.checked = Boolean(st.preferences.auto_check);
      if (updateEls.chkAutoApply) updateEls.chkAutoApply.checked = Boolean(st.preferences.auto_apply);
    }
  }

  async function loadVersionAndUpdateStatus() {
    try {
      const info = await fetchJson("/api/version");
      renderUpdateStatus(info.update, info.bangdb_version);
    } catch (_) {}
  }

  if (updateEls.badge) {
    updateEls.badge.addEventListener("click", () => {
      el.sideTabSettings.click();
      if (updateEls.box) updateEls.box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  }

  async function saveUpdatePrefs() {
    try {
      const res = await fetchJson("/api/update/preferences", {
        method: "PUT",
        body: JSON.stringify({
          auto_check: updateEls.chkAutoCheck.checked,
          auto_apply: updateEls.chkAutoApply.checked,
          check_interval_hours: 6.0,
        }),
      });
      renderUpdateStatus(res.status);
      showToast("자동 업데이트 정책이 BangDB에 저장되었습니다.");
    } catch (err) {
      showToast(`업데이트 설정 저장 실패: ${err.message}`);
    }
  }

  if (updateEls.chkAutoCheck) updateEls.chkAutoCheck.addEventListener("change", saveUpdatePrefs);
  if (updateEls.chkAutoApply) updateEls.chkAutoApply.addEventListener("change", saveUpdatePrefs);

  if (updateEls.btnCheck) {
    updateEls.btnCheck.addEventListener("click", async () => {
      updateEls.btnCheck.disabled = true;
      updateEls.btnCheck.textContent = "확인 중...";
      try {
        const res = await fetchJson("/api/update/check", { method: "POST" });
        renderUpdateStatus(res.status);
        showToast(
          res.status.update_available
            ? `새 버전 v${res.status.latest_version} 업데이트가 있습니다!`
            : `현재 최신 버전(v${res.status.current_version})입니다.`
        );
      } catch (err) {
        showToast(`업데이트 확인 실패: ${err.message}`);
      } finally {
        updateEls.btnCheck.disabled = false;
        updateEls.btnCheck.textContent = "지금 업데이트 확인";
      }
    });
  }

  if (updateEls.btnApply) {
    updateEls.btnApply.addEventListener("click", async () => {
      const ok = window.confirm(
        "새 버전을 다운로드하여 패치하고 서버를 즉시 재기동할까요?\n(BangDB 통과 통계 및 설정 데이터는 100% 그대로 유지됩니다.)"
      );
      if (!ok) return;
      updateEls.btnApply.disabled = true;
      updateEls.btnApply.textContent = "패치 및 재기동 중...";
      try {
        const res = await fetchJson("/api/update/apply", { method: "POST" });
        showToast(`v${res.new_version} 업데이트 적용 완료 — 서버 재기동 후 자동 재연결됩니다.`);
        setTimeout(() => location.reload(), 3200);
      } catch (err) {
        showToast(`업데이트 설치 오류: ${err.message}`);
        updateEls.btnApply.disabled = false;
        updateEls.btnApply.textContent = "새 버전 설치 및 재기동";
      }
    });
  }

  // 부팅
  loadConfig()
    .then(() => loadCameraChannels())
    .catch((e) => showToast(`초기 로드 오류: ${e.message}`));
  loadVersionAndUpdateStatus();
  connectWebSocket();
})();
