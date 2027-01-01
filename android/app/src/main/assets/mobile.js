/* 교차로 다방향 차량 카운터 Android 클라이언트 (네이티브 BangDB 시계열 엔진 연동) */
(() => {
  "use strict";

  const bridge = window.AndroidBangDB || null;
  const COLORS = { car: "#38bdf8", bus: "#fbbf24", truck: "#34d399", motorcycle: "#fb7185" };
  const KO_VEH = { car: "승용차/SUV", bus: "버스", truck: "화물트럭", motorcycle: "이륜차" };
  const KO_MOV = { straight: "직진", left: "좌회전", right: "우회전", uturn: "유턴" };

  // ── 3D 핀홀 경사 카메라(위에서 비스듬히 내려다보는 뷰) 투영 모델 ──
  const STOP_R = 15.2;
  const ROAD_W = 8.6;

  function makeObliqueCam(pitchDeg = 32, yawDeg = -8, aspect = 16 / 9) {
    const pitch = (Math.max(16, Math.min(68, pitchDeg)) * Math.PI) / 180;
    const yaw = (Math.max(-50, Math.min(50, yawDeg)) * Math.PI) / 180;
    const dist = 48.0;
    const target = [0, -1.2, 0];
    const camPos = [
      target[0] + dist * Math.sin(yaw) * Math.cos(pitch),
      target[1] - dist * Math.cos(yaw) * Math.cos(pitch),
      target[2] + dist * Math.sin(pitch),
    ];
    let fwd = [target[0] - camPos[0], target[1] - camPos[1], target[2] - camPos[2]];
    const fn = Math.hypot(...fwd) || 1;
    fwd = fwd.map((v) => v / fn);
    // right = cross(fwd, [0, 0, 1]) = [fwd[1], -fwd[0], 0]
    let right = [fwd[1], -fwd[0], 0];
    const rn = Math.hypot(...right) || 1;
    right = right.map((v) => v / rn);
    // up = cross(right, fwd)
    const up = [
      right[1] * fwd[2] - right[2] * fwd[1],
      right[2] * fwd[0] - right[0] * fwd[2],
      right[0] * fwd[1] - right[1] * fwd[0],
    ];
    const fy = 0.5 / Math.tan((39.0 * Math.PI) / 360);
    const fx = fy / aspect;

    function project(xm, ym, zm = 0) {
      const vx = xm - camPos[0], vy = ym - camPos[1], vz = zm - camPos[2];
      const cz = Math.max(0.6, vx * fwd[0] + vy * fwd[1] + vz * fwd[2]);
      const cx = vx * right[0] + vy * right[1] + vz * right[2];
      const cy = vx * up[0] + vy * up[1] + vz * up[2];
      return [0.5 + (cx / cz) * fx, 0.5 - (cy / cz) * fy, cz];
    }
    return { project, camPos, fwd };
  }

  function clampPt(p) {
    return [
      Number(Math.max(0.03, Math.min(0.97, p[0])).toFixed(4)),
      Number(Math.max(0.03, Math.min(0.97, p[1])).toFixed(4)),
    ];
  }

  function layoutLabel(layout) {
    if (layout === "2way") return "양방향 직선";
    if (layout === "3way") return "삼거리";
    return "사거리";
  }

  function presetGates(layout, pitchDeg = 32, yawDeg = -8) {
    const cam = makeObliqueCam(pitchDeg, yawDeg);
    const w1 = clampPt(cam.project(-STOP_R, ROAD_W, 0));
    const w2 = clampPt(cam.project(-STOP_R, -ROAD_W, 0));
    const e1 = clampPt(cam.project(STOP_R, ROAD_W, 0));
    const e2 = clampPt(cam.project(STOP_R, -ROAD_W, 0));
    if (layout === "2way") {
      return [
        { id: "W", name: "서측 방향", p1: w1, p2: w2, color: "#38bdf8" },
        { id: "E", name: "동측 방향", p1: e1, p2: e2, color: "#fbbf24" },
      ];
    }
    const s1 = clampPt(cam.project(-ROAD_W, -STOP_R, 0));
    const s2 = clampPt(cam.project(ROAD_W, -STOP_R, 0));
    if (layout === "3way") {
      return [
        { id: "W", name: "서측 도로", p1: w1, p2: w2, color: "#38bdf8" },
        { id: "E", name: "동측 도로", p1: e1, p2: e2, color: "#fbbf24" },
        { id: "S", name: "남측 도로", p1: s1, p2: s2, color: "#34d399" },
      ];
    }
    const n1 = clampPt(cam.project(-ROAD_W, STOP_R, 0));
    const n2 = clampPt(cam.project(ROAD_W, STOP_R, 0));
    return [
      { id: "N", name: "북측 도로", p1: n1, p2: n2, color: "#38bdf8" },
      { id: "E", name: "동측 도로", p1: e1, p2: e2, color: "#fbbf24" },
      { id: "S", name: "남측 도로", p1: s1, p2: s2, color: "#34d399" },
      { id: "W", name: "서측 도로", p1: w1, p2: w2, color: "#fb7185" },
    ];
  }

  function isLegacyTopViewGates(gates) {
    if (!Array.isArray(gates)) return false;
    if (gates.length === 4) {
      return Math.abs(gates[0].p1[1] - 0.22) < 0.01 && Math.abs(gates[0].p2[1] - 0.22) < 0.01;
    }
    if (gates.length === 3) {
      return Math.abs(gates[0].p1[0] - 0.24) < 0.01 && Math.abs(gates[0].p2[0] - 0.24) < 0.01;
    }
    return false;
  }

  const state = {
    appVersion: "1.4.0",
    bangVersion: "0.8.104",
    mode: "simulator", // simulator | camera | remote
    layout: "4way",
    pitchDeg: 32,
    yawDeg: -8,
    groundAnchorY: 0.86,
    sessionName: "모바일 조사 #1",
    remoteUrl: "",
    gates: presetGates("4way", 32, -8),
    editMode: false,
    dragTarget: null,
    nextTrackId: 1,
    simVehicles: [],
    camTracks: [],
    bgFrame: null,
    camStream: null,
    latestApkUrl: "",
    counts: {
      total: 0,
      byClass: { car: 0, bus: 0, truck: 0, motorcycle: 0 },
      byMove: { straight: 0, left: 0, right: 0, uturn: 0 },
      routes: {},
      gateTotals: {},
      recent: [],
    },
  };

  const $ = (id) => document.getElementById(id);
  const canvas = $("scene-canvas");
  const ctx = canvas.getContext("2d");
  const videoEl = $("phone-video");
  const remoteImg = $("remote-mjpeg");
  const procCanvas = document.createElement("canvas");
  procCanvas.width = 160;
  procCanvas.height = 90;
  const procCtx = procCanvas.getContext("2d", { willReadFrequently: true });

  function toast(msg) {
    const t = $("m-toast");
    t.textContent = msg;
    t.classList.remove("hidden");
    clearTimeout(toast._tm);
    toast._tm = setTimeout(() => t.classList.add("hidden"), 2600);
  }

  // ── 네이티브 BangDB 초기화 및 복원 ──
  function initFromBangDB() {
    if (!bridge) {
      $("lbl-engine-info").textContent = "온디바이스 경사 원근 시계열 모드";
      return;
    }
    try {
      const info = JSON.parse(bridge.getEngineInfo());
      if (info.ok) {
        state.appVersion = info.appVersion || "1.4.0";
        state.bangVersion = info.bangdbVersion || "0.8.104";
        $("lbl-app-ver").textContent = `v${state.appVersion}`;
        $("lbl-engine-info").textContent = `BangDB v${state.bangVersion} 시계열 내장 (${info.dbSizeMb}MB)`;
      }
      const savedCfg = bridge.loadSetting("mobile_config");
      if (savedCfg) {
        const cfg = JSON.parse(savedCfg);
        if (cfg.sessionName) state.sessionName = cfg.sessionName;
        if (cfg.layout) state.layout = cfg.layout;
        if (typeof cfg.pitchDeg === "number") state.pitchDeg = cfg.pitchDeg;
        if (typeof cfg.yawDeg === "number") state.yawDeg = cfg.yawDeg;
        if (Array.isArray(cfg.gates) && cfg.gates.length >= 2 && !isLegacyTopViewGates(cfg.gates)) {
          state.gates = cfg.gates;
        } else {
          state.gates = presetGates(state.layout, state.pitchDeg, state.yawDeg);
        }
        if (cfg.remoteUrl) state.remoteUrl = cfg.remoteUrl;
      }
    } catch (_) {}

    $("inp-session").value = state.sessionName;
    $("lbl-session-name").textContent = state.sessionName;
    $("inp-remote-url").value = state.remoteUrl;
    if ($("inp-m-pitch")) {
      $("inp-m-pitch").value = String(state.pitchDeg);
      $("lbl-m-pitch").textContent = `${state.pitchDeg}°`;
    }
    if ($("inp-m-yaw")) {
      $("inp-m-yaw").value = String(state.yawDeg);
      $("lbl-m-yaw").textContent = `${state.yawDeg > 0 ? "+" : ""}${state.yawDeg}°`;
    }
    $("lbl-stage-status").textContent = `LIVE · ${layoutLabel(state.layout)} 경사뷰(${state.pitchDeg}°)`;
    refreshSummaryFromBangDB();
  }

  function persistMobileConfig() {
    if (!bridge) return;
    bridge.saveSetting(
      "mobile_config",
      JSON.stringify({
        sessionName: state.sessionName,
        layout: state.layout,
        pitchDeg: state.pitchDeg,
        yawDeg: state.yawDeg,
        gates: state.gates,
        remoteUrl: state.remoteUrl,
      })
    );
  }

  function refreshSummaryFromBangDB() {
    if (!bridge) return;
    try {
      const res = JSON.parse(bridge.getSessionSummary(state.sessionName));
      if (res.error) return;
      const counts = {
        total: 0,
        byClass: { car: 0, bus: 0, truck: 0, motorcycle: 0 },
        byMove: { straight: 0, left: 0, right: 0, uturn: 0 },
        routes: {},
        gateTotals: {},
        recent: [],
      };
      const rRows = (res.routes && res.routes.rows) || [];
      for (const r of rRows) {
        const [ein, ename, eout, oname, mv, vt, cnt] = r;
        const n = Number(cnt || 0);
        counts.total += n;
        if (counts.byClass[vt] !== undefined) counts.byClass[vt] += n;
        if (counts.byMove[mv] !== undefined) counts.byMove[mv] += n;
        const key = `${ein}->${eout}`;
        if (!counts.routes[key]) {
          counts.routes[key] = {
            entryName: ename,
            exitName: oname,
            mv,
            car: 0,
            bus: 0,
            truck: 0,
            motorcycle: 0,
            total: 0,
          };
        }
        counts.routes[key][vt] = (counts.routes[key][vt] || 0) + n;
        counts.routes[key].total += n;

        counts.gateTotals[ein] = counts.gateTotals[ein] || { in: 0, out: 0 };
        counts.gateTotals[eout] = counts.gateTotals[eout] || { in: 0, out: 0 };
        counts.gateTotals[ein].in += n;
        counts.gateTotals[eout].out += n;
      }

      const recRows = (res.recent && res.recent.rows) || [];
      counts.recent = recRows.map((r) => ({
        time: String(r[0] || "").slice(11, 19),
        route: `${r[1]} → ${r[2]}`,
        mv: KO_MOV[r[3]] || r[3],
        vt: KO_VEH[r[4]] || r[4],
        vkey: r[4],
      }));

      state.counts = counts;
      if (res.dbSizeMb !== undefined) {
        $("lbl-engine-info").textContent = `BangDB v${state.bangVersion} 시계열 내장 (${res.dbSizeMb}MB)`;
      }
      renderStatsUI();
    } catch (_) {}
  }

  // ── 경사 원근 보정 삼거리·사거리 회전 분류 및 하단 타이어 접지점 게이트 교차 ──
  function getCentroid() {
    let sx = 0, sy = 0;
    for (const g of state.gates) {
      sx += 0.5 * (g.p1[0] + g.p2[0]);
      sy += 0.5 * (g.p1[1] + g.p2[1]);
    }
    return [sx / state.gates.length, cySafe(sy / state.gates.length)];
  }
  function cySafe(v) { return Number.isFinite(v) ? v : 0.5; }

  function imgToGroundApprox(nx, ny) {
    // 핀홀 경사 카메라(부각 pitchDeg, 방위각 yawDeg) 역투영으로 지면 평면 각도 복원
    const pitch = (state.pitchDeg * Math.PI) / 180;
    const yaw = (state.yawDeg * Math.PI) / 180;
    const [cx, cy] = getCentroid();
    const dx = nx - cx;
    const dy = (ny - cy) / Math.max(0.28, Math.sin(pitch));
    const c = Math.cos(-yaw), s = Math.sin(-yaw);
    return [dx * c - dy * s, dx * s + dy * c];
  }

  function classifyTurn(entryId, exitId) {
    if (entryId === exitId) return "uturn";
    const mids = {};
    let gcx = 0, gcy = 0;
    for (const g of state.gates) {
      const gp = imgToGroundApprox(0.5 * (g.p1[0] + g.p2[0]), 0.5 * (g.p1[1] + g.p2[1]));
      mids[g.id] = gp;
      gcx += gp[0];
      gcy += gp[1];
    }
    gcx /= state.gates.length;
    gcy /= state.gates.length;

    const ordered = [...state.gates].sort((a, b) => {
      const aa = (Math.atan2(mids[a.id][1] - gcy, mids[a.id][0] - gcx) + 2 * Math.PI) % (2 * Math.PI);
      const bb = (Math.atan2(mids[b.id][1] - gcy, mids[b.id][0] - gcx) + 2 * Math.PI) % (2 * Math.PI);
      return aa - bb;
    });
    const idx = {};
    ordered.forEach((g, i) => { idx[g.id] = i; });
    const n = ordered.length;
    if (n === 4) {
      const d = (idx[exitId] - idx[entryId] + 4) % 4;
      return d === 1 ? "left" : d === 2 ? "straight" : "right";
    }
    if (n === 3) {
      let bestAng = -1, pair = null;
      for (let i = 0; i < 3; i++) {
        for (let j = i + 1; j < 3; j++) {
          const gi = ordered[i].id, gj = ordered[j].id;
          const vi = [mids[gi][0] - gcx, mids[gi][1] - gcy];
          const vj = [mids[gj][0] - gcx, mids[gj][1] - gcy];
          const cosA = (vi[0] * vj[0] + vi[1] * vj[1]) / (Math.hypot(...vi) * Math.hypot(...vj) + 1e-6);
          const ang = Math.acos(Math.max(-1, Math.min(1, cosA))) * (180 / Math.PI);
          if (ang > bestAng) { bestAng = ang; pair = [gi, gj]; }
        }
      }
      if (pair && bestAng >= 135 && ((entryId === pair[0] && exitId === pair[1]) || (entryId === pair[1] && exitId === pair[0]))) {
        return "straight";
      }
      const d = (idx[exitId] - idx[entryId] + 3) % 3;
      return d === 1 ? "left" : "right";
    }
    return "straight";
  }

  function segIntersect(a1, a2, b1, b2) {
    const ccw = (p1, p2, p3) => (p2[0] - p1[0]) * (p3[1] - p1[1]) - (p2[1] - p1[1]) * (p3[0] - p1[0]);
    const d1 = ccw(a1, a2, b1), d2 = ccw(a1, a2, b2);
    const d3 = ccw(b1, b2, a1), d4 = ccw(b1, b2, a2);
    return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
  }

  function checkTrackGateCrossing(tr, prevPt, currPt) {
    if (tr.counted) return;
    if (Math.hypot(currPt[0] - prevPt[0], currPt[1] - prevPt[1]) < 1e-4) return;
    const prevG = imgToGroundApprox(prevPt[0], prevPt[1]);
    const currG = imgToGroundApprox(currPt[0], currPt[1]);
    const gdx = currG[0] - prevG[0], gdy = currG[1] - prevG[1];

    for (const g of state.gates) {
      if (!segIntersect(prevPt, currPt, g.p1, g.p2)) continue;
      const gm = imgToGroundApprox(0.5 * (g.p1[0] + g.p2[0]), 0.5 * (g.p1[1] + g.p2[1]));
      const dotIn = gdx * (0 - gm[0]) + gdy * (0 - gm[1]);
      if (dotIn > 0 && !tr.entryGate) {
        tr.entryGate = g;
        tr.entryTs = Date.now();
      } else if (dotIn < 0 && tr.entryGate) {
        tr.counted = true;
        emitPassage(tr, tr.entryGate, g);
        break;
      }
    }
  }

  function emitPassage(tr, gIn, gOut) {
    const now = new Date();
    const mv = classifyTurn(gIn.id, gOut.id);
    const dwell = Math.max(0.2, (now.getTime() - (tr.entryTs || now.getTime())) / 1000);
    const iso = new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 19);

    const payload = {
      ts_ms: now.getTime(),
      iso_time: iso,
      session_name: state.sessionName,
      track_id: tr.id,
      vehicle_type: tr.vtype,
      entry_gate_id: gIn.id,
      entry_gate_name: gIn.name,
      exit_gate_id: gOut.id,
      exit_gate_name: gOut.name,
      movement_type: mv,
      confidence: 0.89,
      dwell_time_sec: Number(dwell.toFixed(2)),
    };

    if (bridge) {
      bridge.recordPassage(JSON.stringify(payload));
    }

    const c = state.counts;
    c.total += 1;
    c.byClass[tr.vtype] = (c.byClass[tr.vtype] || 0) + 1;
    c.byMove[mv] = (c.byMove[mv] || 0) + 1;
    const key = `${gIn.id}->${gOut.id}`;
    if (!c.routes[key]) {
      c.routes[key] = { entryName: gIn.name, exitName: gOut.name, mv, car: 0, bus: 0, truck: 0, motorcycle: 0, total: 0 };
    }
    c.routes[key][tr.vtype] += 1;
    c.routes[key].total += 1;
    c.gateTotals[gIn.id] = c.gateTotals[gIn.id] || { in: 0, out: 0 };
    c.gateTotals[gOut.id] = c.gateTotals[gOut.id] || { in: 0, out: 0 };
    c.gateTotals[gIn.id].in += 1;
    c.gateTotals[gOut.id].out += 1;
    c.recent.unshift({
      time: iso.slice(11, 19),
      route: `${gIn.name} → ${gOut.name}`,
      mv: KO_MOV[mv],
      vt: KO_VEH[tr.vtype],
      vkey: tr.vtype,
    });
    if (c.recent.length > 30) c.recent.pop();
    renderStatsUI();
  }

  function renderStatsUI() {
    const c = state.counts;
    $("kpi-total").textContent = c.total.toLocaleString();
    $("mv-straight").textContent = (c.byMove.straight || 0).toLocaleString();
    $("mv-left").textContent = (c.byMove.left || 0).toLocaleString();
    $("mv-right").textContent = (c.byMove.right || 0).toLocaleString();
    $("mv-uturn").textContent = (c.byMove.uturn || 0).toLocaleString();

    $("cnt-car").textContent = (c.byClass.car || 0).toLocaleString();
    $("cnt-bus").textContent = (c.byClass.bus || 0).toLocaleString();
    $("cnt-truck").textContent = (c.byClass.truck || 0).toLocaleString();
    $("cnt-motorcycle").textContent = (c.byClass.motorcycle || 0).toLocaleString();

    const entries = Object.values(c.routes).sort((a, b) => b.total - a.total);
    $("tbody-routes").innerHTML = entries.length
      ? entries
          .map(
            (r) => `<tr>
            <td><strong>${r.entryName} → ${r.exitName}</strong></td>
            <td>${KO_MOV[r.mv] || r.mv}</td>
            <td class="num mono">${r.car}</td>
            <td class="num mono">${r.bus}</td>
            <td class="num mono">${r.truck}</td>
            <td class="num mono">${r.motorcycle}</td>
            <td class="num mono"><strong>${r.total}</strong></td>
          </tr>`
          )
          .join("")
      : '<tr><td colspan="7" class="empty">통과 차량 대기 중...</td></tr>';

    $("recent-list").innerHTML = c.recent.length
      ? c.recent
          .slice(0, 20)
          .map(
            (ev) => `<div class="rec-item">
            <span class="mono" style="color:#94a7bc">${ev.time}</span>
            <strong>${ev.route} (${ev.mv})</strong>
            <span style="color:${COLORS[ev.vkey] || '#38bdf8'}">${ev.vt}</span>
          </div>`
          )
          .join("")
      : '<div class="empty">최근 통과 기록 대기 중...</div>';
  }

  // ── 온디바이스 3D 경사 조망 시뮬레이터 및 후면 카메라 접지점·원근 검출 루프 ──
  const SIM_SPECS = {
    car: { len: 4.6, wid: 1.88, hgt: 1.55 },
    bus: { len: 10.8, wid: 2.5, hgt: 3.2 },
    truck: { len: 8.2, wid: 2.4, hgt: 2.95 },
    motorcycle: { len: 2.2, wid: 0.86, hgt: 1.35 },
  };

  function spawnSimVehicle() {
    if (state.simVehicles.length >= 12) return;
    let origin, dest;
    if (state.layout === "2way") {
      origin = Math.random() < 0.5 ? "W" : "E";
      dest = origin === "W" ? "E" : "W";
    } else {
      const arms = state.layout === "3way" ? ["W", "E", "S"] : ["N", "E", "S", "W"];
      origin = arms[Math.floor(Math.random() * arms.length)];
      const others = arms.filter((a) => a !== origin);
      dest = Math.random() < 0.05 ? origin : others[Math.floor(Math.random() * others.length)];
    }
    const off = Math.random() < 0.5 ? 2.15 : 6.2;

    const starts = { N: [-off, 48], S: [off, -36], W: [-44, -off], E: [44, off] };
    const ends = { N: [off, 48], S: [-off, -36], W: [-44, off], E: [44, -off] };
    const p0 = starts[origin], p3 = ends[dest];
    const p1 = state.layout === "2way" ? [p0[0] * 0.35, p0[1]] : [p0[0] * 0.28, p0[1] * 0.28];
    const p2 = state.layout === "2way" ? [p3[0] * 0.35, p3[1]] : [p3[0] * 0.28, p3[1] * 0.28];

    for (const sv of state.simVehicles) {
      const [vx, vy] = bezier3D(sv.pts, sv.t);
      if (Math.hypot(vx - p0[0], vy - p0[1]) < 12) return;
    }

    const r = Math.random();
    const vtype = r < 0.60 ? "car" : r < 0.77 ? "truck" : r < 0.90 ? "bus" : "motorcycle";
    const cam = makeObliqueCam(state.pitchDeg, state.yawDeg);
    const initScreen = cam.project(p0[0], p0[1], 0);
    state.simVehicles.push({
      id: state.nextTrackId++,
      vtype,
      pts: [p0, p1, p2, p3],
      t: 0,
      speed: 0.16 + Math.random() * 0.06,
      lastPt: [initScreen[0], initScreen[1]],
      trail: [[initScreen[0], initScreen[1]]],
      entryGate: null,
      counted: false,
    });
  }

  function bezier3D(pts, t) {
    const u = 1 - t;
    const x = u ** 3 * pts[0][0] + 3 * u ** 2 * t * pts[1][0] + 3 * u * t ** 2 * pts[2][0] + t ** 3 * pts[3][0];
    const y = u ** 3 * pts[0][1] + 3 * u ** 2 * t * pts[1][1] + 3 * u * t ** 2 * pts[2][1] + t ** 3 * pts[3][1];
    const dx = 3 * u ** 2 * (pts[1][0] - pts[0][0]) + 6 * u * t * (pts[2][0] - pts[1][0]) + 3 * t ** 2 * (pts[3][0] - pts[2][0]);
    const dy = 3 * u ** 2 * (pts[1][1] - pts[0][1]) + 6 * u * t * (pts[2][1] - pts[1][1]) + 3 * t ** 2 * (pts[3][1] - pts[2][1]);
    return [x, y, Math.atan2(dy, dx)];
  }

  function stepCameraDetection() {
    if (videoEl.readyState < 2) return [];
    const pw = procCanvas.width, ph = procCanvas.height;
    procCtx.drawImage(videoEl, 0, 0, pw, ph);
    const frame = procCtx.getImageData(0, 0, pw, ph).data;

    if (!state.bgFrame) {
      state.bgFrame = new Float32Array(pw * ph);
      for (let i = 0; i < pw * ph; i++) {
        state.bgFrame[i] = 0.299 * frame[i * 4] + 0.587 * frame[i * 4 + 1] + 0.114 * frame[i * 4 + 2];
      }
      return [];
    }

    const gx = 20, gy = 12;
    const cw = pw / gx, ch = ph / gy;
    const activeCells = [];
    for (let cy = 1; cy < gy - 1; cy++) {
      for (let cx = 1; cx < gx - 1; cx++) {
        let diffSum = 0;
        for (let y = Math.floor(cy * ch); y < Math.floor((cy + 1) * ch); y++) {
          for (let x = Math.floor(cx * cw); x < Math.floor((cx + 1) * cw); x++) {
            const idx = y * pw + x;
            const lum = 0.299 * frame[idx * 4] + 0.587 * frame[idx * 4 + 1] + 0.114 * frame[idx * 4 + 2];
            diffSum += Math.abs(lum - state.bgFrame[idx]);
            state.bgFrame[idx] = state.bgFrame[idx] * 0.94 + lum * 0.06;
          }
        }
        if (diffSum / (cw * ch) > 20) activeCells.push([cx, cy]);
      }
    }

    const visited = new Set();
    const boxes = [];
    for (const [sx, sy] of activeCells) {
      const k0 = `${sx},${sy}`;
      if (visited.has(k0)) continue;
      const q = [[sx, sy]];
      visited.add(k0);
      let minX = sx, maxX = sx, minY = sy, maxY = sy;
      while (q.length) {
        const [x, y] = q.pop();
        minX = Math.min(minX, x); maxX = Math.max(maxX, x);
        minY = Math.min(minY, y); maxY = Math.max(maxY, y);
        for (const [nx, ny] of activeCells) {
          const nk = `${nx},${ny}`;
          if (!visited.has(nk) && Math.abs(nx - x) <= 1 && Math.abs(ny - y) <= 1) {
            visited.add(nk);
            q.push([nx, ny]);
          }
        }
      }
      const bw = (maxX - minX + 1) / gx;
      const bh = (maxY - minY + 1) / gy;
      const rawArea = bw * bh;
      // 경사 뷰 하단 타이어 접지점(0.86) 및 세로 위치에 따른 원근 깊이 스케일 보정
      const footX = (minX + maxX + 1) / (2 * gx);
      const footY = (minY + state.groundAnchorY * (maxY - minY + 1)) / gy;
      const depthScale = Math.max(0.55, Math.min(1.65, 0.55 + 1.15 * footY));
      const normArea = rawArea / (depthScale * depthScale);

      if (normArea >= 0.0035 && normArea <= 0.25) {
        const vtype = normArea > 0.052 ? "bus" : normArea > 0.026 ? "truck" : normArea < 0.0095 ? "motorcycle" : "car";
        boxes.push({
          gx: footX,
          gy: footY,
          cx: footX,
          cy: (minY + maxY + 1) / (2 * gy),
          w: bw,
          h: bh,
          vtype,
        });
      }
    }

    const now = Date.now();
    for (const det of boxes) {
      let best = null, bestDist = 0.14;
      for (const tr of state.camTracks) {
        const d = Math.hypot(tr.pt[0] - det.gx, tr.pt[1] - det.gy);
        if (d < bestDist) { bestDist = d; best = tr; }
      }
      if (best) {
        const prev = best.pt;
        best.pt = [det.gx, det.gy];
        best.boxCenter = [det.cx, det.cy];
        best.w = det.w; best.h = det.h;
        best.updated = now;
        best.trail.push(best.pt);
        if (best.trail.length > 18) best.trail.shift();
        checkTrackGateCrossing(best, prev, best.pt);
      } else {
        state.camTracks.push({
          id: state.nextTrackId++,
          vtype: det.vtype,
          pt: [det.gx, det.gy],
          boxCenter: [det.cx, det.cy],
          w: det.w,
          h: det.h,
          updated: now,
          trail: [[det.gx, det.gy]],
          entryGate: null,
          counted: false,
        });
      }
    }
    state.camTracks = state.camTracks.filter((t) => now - t.updated < 900);
    return state.camTracks;
  }

  let lastTs = performance.now();
  let spawnAcc = 0;

  function renderLoop(nowTs) {
    const dt = Math.min(0.08, Math.max(0.005, (nowTs - lastTs) / 1000));
    lastTs = nowTs;

    const rect = $("viewport-box").getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.floor(rect.width), h = Math.floor(rect.height);
    if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
      canvas.width = w * dpr;
      canvas.height = h * dpr;
    }

    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const cam = makeObliqueCam(state.pitchDeg, state.yawDeg, w / Math.max(1, h));

    if (state.mode === "simulator") {
      drawSimulatorRoad3D(w, h, cam);
      spawnAcc += dt * 1.85;
      if (spawnAcc >= 1) { spawnAcc = 0; spawnSimVehicle(); }

      const alive = [];
      const drawItems = [];
      for (const v of state.simVehicles) {
        v.t += v.speed * dt;
        if (v.t > 1.02) continue;
        const [xm, ym, hd] = bezier3D(v.pts, Math.min(1, v.t));
        const [nx, ny, cz] = cam.project(xm, ym, 0);
        const curr = [nx, ny];
        checkTrackGateCrossing(v, v.lastPt, curr);
        v.lastPt = curr;
        v.trail.push(curr);
        if (v.trail.length > 20) v.trail.shift();
        alive.push(v);
        drawItems.push({ v, xm, ym, hd, cz });
      }
      state.simVehicles = alive;
      // 먼 차량부터 렌더링 (Painter's Algorithm)
      drawItems.sort((a, b) => b.cz - a.cz);
      for (const it of drawItems) {
        draw3DSimVehicle(w, h, cam, it.v, it.xm, it.ym, it.hd);
      }
    } else if (state.mode === "camera") {
      const tracks = stepCameraDetection();
      for (const tr of tracks) {
        drawTrackOverlay(w, h, tr.id, tr.vtype, tr.boxCenter || tr.pt, tr.pt, tr.w, tr.h, tr.trail);
      }
    }

    drawPerspectiveGrid(w, h, cam);
    drawGatesOverlay(w, h);
    ctx.restore();
    requestAnimationFrame(renderLoop);
  }

  function fillPoly3D(w, h, cam, pts3d, fillStyle, strokeStyle = null) {
    ctx.beginPath();
    for (let i = 0; i < pts3d.length; i++) {
      const [nx, ny] = cam.project(pts3d[i][0], pts3d[i][1], pts3d[i][2] || 0);
      if (i === 0) ctx.moveTo(nx * w, ny * h);
      else ctx.lineTo(nx * w, ny * h);
    }
    ctx.closePath();
    ctx.fillStyle = fillStyle;
    ctx.fill();
    if (strokeStyle) {
      ctx.strokeStyle = strokeStyle;
      ctx.lineWidth = 1;
      ctx.stroke();
    }
  }

  function line3D(w, h, cam, p1, p2, color, width = 1.5) {
    const a = cam.project(p1[0], p1[1], p1[2] || 0);
    const b = cam.project(p2[0], p2[1], p2[2] || 0);
    ctx.beginPath();
    ctx.moveTo(a[0] * w, a[1] * h);
    ctx.lineTo(b[0] * w, b[1] * h);
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.stroke();
  }

  function drawSimulatorRoad3D(w, h, cam) {
    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, "#2f3632");
    grad.addColorStop(1, "#1e2623");
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, w, h);

    const sw = ROAD_W + 2.2;
    fillPoly3D(w, h, cam, [[-85, -sw, 0], [85, -sw, 0], [85, sw, 0], [-85, sw, 0]], "#474d54");
    if (state.layout !== "2way") {
      fillPoly3D(w, h, cam, [[-sw, -55, 0], [sw, -55, 0], [sw, sw, 0], [-sw, sw, 0]], "#474d54");
    }
    if (state.layout === "4way") {
      fillPoly3D(w, h, cam, [[-sw, 0, 0], [sw, 0, 0], [sw, 85, 0], [-sw, 85, 0]], "#474d54");
    }

    fillPoly3D(w, h, cam, [[-85, -ROAD_W, 0], [85, -ROAD_W, 0], [85, ROAD_W, 0], [-85, ROAD_W, 0]], "#33373d");
    if (state.layout !== "2way") {
      fillPoly3D(w, h, cam, [[-ROAD_W, -55, 0], [ROAD_W, -55, 0], [ROAD_W, ROAD_W, 0], [-ROAD_W, ROAD_W, 0]], "#33373d");
    }
    if (state.layout === "4way") {
      fillPoly3D(w, h, cam, [[-ROAD_W, 0, 0], [ROAD_W, 0, 0], [ROAD_W, 85, 0], [-ROAD_W, 85, 0]], "#33373d");
    }

    // 중앙선 및 정지선
    if (state.layout === "2way") {
      line3D(w, h, cam, [-85, 0, 0.02], [85, 0, 0.02], "#eab308", 1.8);
    } else {
      line3D(w, h, cam, [-85, 0, 0.02], [-STOP_R, 0, 0.02], "#eab308", 1.6);
      line3D(w, h, cam, [STOP_R, 0, 0.02], [85, 0, 0.02], "#eab308", 1.6);
      line3D(w, h, cam, [0, -55, 0.02], [0, -STOP_R, 0.02], "#eab308", 1.6);
      if (state.layout === "4way") {
        line3D(w, h, cam, [0, STOP_R, 0.02], [0, 85, 0.02], "#eab308", 1.6);
      }
    }
  }

  function drawPerspectiveGrid(w, h, cam) {
    ctx.save();
    ctx.strokeStyle = state.editMode ? "rgba(45, 212, 191, 0.45)" : "rgba(45, 212, 191, 0.18)";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const u = -STOP_R + (2 * STOP_R * i) / 4;
      line3D(w, h, cam, [u, -STOP_R, 0.03], [u, STOP_R, 0.03], ctx.strokeStyle, 1);
      line3D(w, h, cam, [-STOP_R, u, 0.03], [STOP_R, u, 0.03], ctx.strokeStyle, 1);
    }
    ctx.restore();
  }

  function draw3DSimVehicle(w, h, cam, v, xm, ym, hd) {
    const sp = SIM_SPECS[v.vtype] || SIM_SPECS.car;
    const ch = Math.cos(hd), sh = Math.sin(hd);
    const fx = ch * sp.len * 0.5, fy = sh * sp.len * 0.5;
    const rx = sh * sp.wid * 0.5, ry = -ch * sp.wid * 0.5;

    const base = [
      [xm + fx - rx, ym + fy - ry, 0.1],
      [xm + fx + rx, ym + fy + ry, 0.1],
      [xm - fx + rx, ym - fy + ry, 0.1],
      [xm - fx - rx, ym - fy - ry, 0.1],
    ];
    const roof = base.map((p) => [xm + (p[0] - xm) * 0.84, ym + (p[1] - ym) * 0.84, sp.hgt]);
    const col = COLORS[v.vtype] || "#38bdf8";

    const all2d = [...base, ...roof].map((p) => cam.project(p[0], p[1], p[2]));
    let minX = 1, minY = 1, maxX = 0, maxY = 0;
    for (const p of all2d) {
      minX = Math.min(minX, p[0]); maxX = Math.max(maxX, p[0]);
      minY = Math.min(minY, p[1]); maxY = Math.max(maxY, p[1]);
    }

    // 3D 차체 측면 + 상단 지붕 렌더링
    fillPoly3D(w, h, cam, [base[0], base[1], roof[1], roof[0]], col, "#0f172a");
    fillPoly3D(w, h, cam, [base[1], base[2], roof[2], roof[1]], col, "#0f172a");
    fillPoly3D(w, h, cam, [base[3], base[0], roof[0], roof[3]], col, "#0f172a");
    fillPoly3D(w, h, cam, roof, col, "#0f172a");

    const boxCenter = [0.5 * (minX + maxX), 0.5 * (minY + maxY)];
    drawTrackOverlay(w, h, v.id, v.vtype, boxCenter, v.lastPt, maxX - minX, maxY - minY, v.trail);
  }

  function drawTrackOverlay(w, h, id, vtype, boxCenter, groundPt, bw, bh, trail) {
    const col = COLORS[vtype] || "#38bdf8";
    if (trail.length > 1) {
      ctx.beginPath();
      trail.forEach((p, idx) => {
        if (idx === 0) ctx.moveTo(p[0] * w, p[1] * h);
        else ctx.lineTo(p[0] * w, p[1] * h);
      });
      ctx.strokeStyle = col;
      ctx.lineWidth = 2;
      ctx.stroke();
    }
    const x = (boxCenter[0] - bw / 2) * w, y = (boxCenter[1] - bh / 2) * h;
    ctx.strokeStyle = col;
    ctx.lineWidth = 1.8;
    ctx.strokeRect(x, y, bw * w, bh * h);

    // 하단 타이어 접지 기준점 표시
    ctx.beginPath();
    ctx.arc(groundPt[0] * w, groundPt[1] * h, 3, 0, Math.PI * 2);
    ctx.fillStyle = col;
    ctx.fill();

    ctx.font = "bold 10px sans-serif";
    ctx.fillText(`#${id}`, x, Math.max(10, y - 3));
  }

  function drawGatesOverlay(w, h) {
    const [cx, cy] = getCentroid();
    for (const g of state.gates) {
      const x1 = g.p1[0] * w, y1 = g.p1[1] * h;
      const x2 = g.p2[0] * w, y2 = g.p2[1] * h;
      const mx = 0.5 * (x1 + x2), my = 0.5 * (y1 + y2);

      ctx.beginPath();
      ctx.moveTo(x1, y1); ctx.lineTo(x2, y2);
      ctx.strokeStyle = g.color;
      ctx.lineWidth = state.editMode ? 4 : 3;
      ctx.stroke();

      const vx = cx * w - mx, vy = cy * h - my;
      const len = Math.hypot(vx, vy) || 1;
      ctx.beginPath();
      ctx.moveTo(mx, my);
      ctx.lineTo(mx + (vx / len) * 15, my + (vy / len) * 15);
      ctx.stroke();

      const gt = state.counts.gateTotals[g.id] || { in: 0, out: 0 };
      const txt = `${g.name} ${gt.in}/${gt.out}`;
      ctx.font = "600 11px sans-serif";
      const tw = ctx.measureText(txt).width;
      ctx.fillStyle = "rgba(11, 16, 22, 0.82)";
      ctx.fillRect(mx - tw / 2 - 5, my - 20, tw + 10, 17);
      ctx.fillStyle = "#f1f5f9";
      ctx.fillText(txt, mx - tw / 2, my - 8);

      if (state.editMode) {
        for (const [px, py] of [[x1, y1], [x2, y2]]) {
          ctx.beginPath();
          ctx.arc(px, py, 9, 0, Math.PI * 2);
          ctx.fillStyle = "#0b1016";
          ctx.fill();
          ctx.strokeStyle = g.color;
          ctx.lineWidth = 2.5;
          ctx.stroke();
        }
      }
    }
  }

  // ── 터치 게이트 드래그 편집 ──
  function pointerPos(e) {
    const r = canvas.getBoundingClientRect();
    const touch = e.touches && e.touches[0] ? e.touches[0] : e;
    return {
      nx: Math.max(0.03, Math.min(0.97, (touch.clientX - r.left) / r.width)),
      ny: Math.max(0.03, Math.min(0.97, (touch.clientY - r.top) / r.height)),
      px: touch.clientX - r.left,
      py: touch.clientY - r.top,
      w: r.width,
      h: r.height,
    };
  }

  function onDown(e) {
    if (!state.editMode) return;
    const p = pointerPos(e);
    for (let i = 0; i < state.gates.length; i++) {
      const g = state.gates[i];
      if (Math.hypot(p.px - g.p1[0] * p.w, p.py - g.p1[1] * p.h) < 22) {
        state.dragTarget = { idx: i, key: "p1" };
        e.preventDefault();
        return;
      }
      if (Math.hypot(p.px - g.p2[0] * p.w, p.py - g.p2[1] * p.h) < 22) {
        state.dragTarget = { idx: i, key: "p2" };
        e.preventDefault();
        return;
      }
    }
  }

  function onMove(e) {
    if (!state.editMode || !state.dragTarget) return;
    const p = pointerPos(e);
    state.gates[state.dragTarget.idx][state.dragTarget.key] = [Number(p.nx.toFixed(4)), Number(p.ny.toFixed(4))];
    e.preventDefault();
  }

  canvas.addEventListener("touchstart", onDown, { passive: false });
  canvas.addEventListener("touchmove", onMove, { passive: false });
  window.addEventListener("touchend", () => { state.dragTarget = null; });
  canvas.addEventListener("mousedown", onDown);
  window.addEventListener("mousemove", onMove);
  window.addEventListener("mouseup", () => { state.dragTarget = null; });

  // ── 모드 전환 및 컨트롤 바인딩 ──
  async function setMode(nextMode) {
    state.mode = nextMode;
    document.querySelectorAll(".mode-tab").forEach((b) => b.classList.toggle("active", b.dataset.mode === nextMode));
    $("remote-connect-bar").classList.toggle("hidden", nextMode !== "remote");
    videoEl.classList.toggle("hidden", nextMode !== "camera");
    remoteImg.classList.toggle("hidden", nextMode !== "remote");

    if (state.camStream && nextMode !== "camera") {
      state.camStream.getTracks().forEach((t) => t.stop());
      state.camStream = null;
    }

    if (nextMode === "camera") {
      try {
        state.bgFrame = null;
        state.camStream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: { ideal: "environment" }, width: { ideal: 1280 }, height: { ideal: 720 } },
          audio: false,
        });
        videoEl.srcObject = state.camStream;
        $("lbl-stage-status").textContent = "LIVE · 스마트폰 후면 카메라";
      } catch (err) {
        toast("카메라 권한을 허용해 주세요. 시뮬레이터로 복귀합니다.");
        setMode("simulator");
      }
    } else if (nextMode === "simulator") {
      $("lbl-stage-status").textContent = `LIVE · ${layoutLabel(state.layout)} 경사뷰(${state.pitchDeg}°)`;
    } else if (nextMode === "remote") {
      $("lbl-stage-status").textContent = "원격 미니PC 관제 모드";
      if (state.remoteUrl) connectRemotePC();
    }
  }

  let remoteTimer = null;
  function connectRemotePC() {
    const raw = $("inp-remote-url").value.trim().replace(/\/+$/, "");
    if (!raw.startsWith("http")) {
      toast("올바른 미니PC 주소(예: http://192.168.0.10:8000)를 입력하세요.");
      return;
    }
    state.remoteUrl = raw;
    persistMobileConfig();
    remoteImg.src = `${raw}/api/stream.mjpg`;
    clearInterval(remoteTimer);
    const poll = async () => {
      if (state.mode !== "remote") return;
      try {
        const res = await fetch(`${raw}/api/stats`);
        const data = await res.json();
        const s = data.summary;
        state.counts.total = s.total_count || 0;
        state.counts.byClass = s.by_class || state.counts.byClass;
        state.counts.byMove = s.by_movement || state.counts.byMove;
        $("lbl-stage-status").textContent = `원격 연결됨 · ${data.health.infer_fps} FPS`;
        renderStatsUI();
      } catch (_) {
        $("lbl-stage-status").textContent = "원격 미니PC 응답 대기 중...";
      }
    };
    poll();
    remoteTimer = setInterval(poll, 1200);
  }

  $("mode-sim").addEventListener("click", () => setMode("simulator"));
  $("mode-cam").addEventListener("click", () => setMode("camera"));
  $("mode-rem").addEventListener("click", () => setMode("remote"));
  $("btn-connect-remote").addEventListener("click", connectRemotePC);

  $("btn-4way").addEventListener("click", () => {
    state.layout = "4way";
    state.gates = presetGates("4way", state.pitchDeg, state.yawDeg);
    state.simVehicles = [];
    persistMobileConfig();
    $("lbl-stage-status").textContent = `LIVE · 사거리 경사뷰(${state.pitchDeg}°)`;
    toast(`사거리(4지) 경사 원근 게이트 적용 (부각 ${state.pitchDeg}°)`);
  });

  $("btn-3way").addEventListener("click", () => {
    state.layout = "3way";
    state.gates = presetGates("3way", state.pitchDeg, state.yawDeg);
    state.simVehicles = [];
    persistMobileConfig();
    $("lbl-stage-status").textContent = `LIVE · 삼거리 경사뷰(${state.pitchDeg}°)`;
    toast(`삼거리(3지) 경사 원근 게이트 적용 (부각 ${state.pitchDeg}°)`);
  });

  if ($("btn-2way")) {
    $("btn-2way").addEventListener("click", () => {
      state.layout = "2way";
      state.gates = presetGates("2way", state.pitchDeg, state.yawDeg);
      state.simVehicles = [];
      persistMobileConfig();
      $("lbl-stage-status").textContent = `LIVE · 양방향 직선 경사뷰(${state.pitchDeg}°)`;
      toast(`양방향 직선(일직선 교행) 원근 게이트 적용 (부각 ${state.pitchDeg}°)`);
    });
  }

  if ($("inp-m-pitch")) {
    $("inp-m-pitch").addEventListener("input", (e) => {
      state.pitchDeg = Number(e.target.value || 32);
      state.groundAnchorY = Math.max(0.74, Math.min(0.93, 0.96 - 0.003 * state.pitchDeg));
      $("lbl-m-pitch").textContent = `${state.pitchDeg}°`;
    });
  }

  if ($("inp-m-yaw")) {
    $("inp-m-yaw").addEventListener("input", (e) => {
      state.yawDeg = Number(e.target.value || -8);
      $("lbl-m-yaw").textContent = `${state.yawDeg > 0 ? "+" : ""}${state.yawDeg}°`;
    });
  }

  if ($("btn-apply-angle")) {
    $("btn-apply-angle").addEventListener("click", () => {
      state.gates = presetGates(state.layout, state.pitchDeg, state.yawDeg);
      state.simVehicles = [];
      persistMobileConfig();
      $("lbl-stage-status").textContent = `LIVE · ${layoutLabel(state.layout)} 경사뷰(${state.pitchDeg}°)`;
      toast(`부각 ${state.pitchDeg}° · 방위각 ${state.yawDeg}° 기준 원근 게이트가 적용되었습니다.`);
    });
  }

  $("btn-edit-gates").addEventListener("click", () => {
    state.editMode = !state.editMode;
    $("btn-edit-gates").classList.toggle("active", state.editMode);
    $("edit-hint-bar").classList.toggle("hidden", !state.editMode);
  });

  $("btn-save-gates").addEventListener("click", () => {
    state.editMode = false;
    $("btn-edit-gates").classList.remove("active");
    $("edit-hint-bar").classList.add("hidden");
    persistMobileConfig();
    toast("게이트 위치가 BangDB에 저장되었습니다.");
  });

  $("btn-share-csv").addEventListener("click", () => {
    if (state.mode === "remote" && state.remoteUrl) {
      if (bridge) bridge.openExternalUrl(`${state.remoteUrl}/api/export/xlsx`);
      return;
    }
    if (bridge && bridge.shareSessionCsv(state.sessionName)) {
      toast("CSV 공유 창을 엽니다.");
    } else {
      toast("내보낼 데이터가 없거나 공유를 실행할 수 없습니다.");
    }
  });

  document.querySelectorAll(".sub-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".sub-tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const t = btn.dataset.tab;
      $("pane-routes").classList.toggle("hidden", t !== "routes");
      $("pane-recent").classList.toggle("hidden", t !== "recent");
      $("pane-manage").classList.toggle("hidden", t !== "manage");
    });
  });

  $("btn-apply-session").addEventListener("click", () => {
    const val = $("inp-session").value.trim() || "모바일 조사 #1";
    state.sessionName = val;
    $("lbl-session-name").textContent = val;
    persistMobileConfig();
    refreshSummaryFromBangDB();
    toast(`'${val}' 세션으로 전환되었습니다.`);
  });

  $("btn-reset-session").addEventListener("click", () => {
    if (bridge) bridge.resetSession(state.sessionName);
    state.counts = {
      total: 0,
      byClass: { car: 0, bus: 0, truck: 0, motorcycle: 0 },
      byMove: { straight: 0, left: 0, right: 0, uturn: 0 },
      routes: {},
      gateTotals: {},
      recent: [],
    };
    renderStatsUI();
    toast("현재 세션 기록이 초기화되었습니다.");
  });

  // ── GitHub 릴리스 최신 APK 업데이트 확인 ──
  function parseVer(v) {
    return String(v || "0").replace(/^v/i, "").split(".").map((n) => parseInt(n, 10) || 0);
  }
  function isNewer(cand, curr) {
    const a = parseVer(cand), b = parseVer(curr);
    for (let i = 0; i < Math.max(a.length, b.length); i++) {
      if ((a[i] || 0) > (b[i] || 0)) return true;
      if ((a[i] || 0) < (b[i] || 0)) return false;
    }
    return false;
  }

  $("btn-check-apk").addEventListener("click", async () => {
    $("lbl-update-info").textContent = "GitHub 최신 릴리스 확인 중...";
    try {
      const res = await fetch("https://api.github.com/repos/MinaryHub/intersection-counter/releases/latest");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const rel = await res.json();
      const remoteVer = String(rel.tag_name || "").replace(/^v/i, "");
      const apkAsset = (rel.assets || []).find((a) => String(a.name || "").endsWith("-android.apk"));
      if (isNewer(remoteVer, state.appVersion) && apkAsset) {
        state.latestApkUrl = apkAsset.browser_download_url;
        $("lbl-update-info").textContent = `새 버전 v${remoteVer} APK 설치 가능!`;
        $("btn-download-apk").classList.remove("hidden");
        toast(`신규 v${remoteVer} 업데이트가 있습니다.`);
      } else {
        $("lbl-update-info").textContent = `현재 최신 버전(v${state.appVersion})을 사용 중입니다.`;
        $("btn-download-apk").classList.add("hidden");
        toast("현재 최신 버전입니다.");
      }
    } catch (e) {
      $("lbl-update-info").textContent = "네트워크 오프라인 또는 릴리스 조회 실패";
    }
  });

  $("btn-download-apk").addEventListener("click", () => {
    if (state.latestApkUrl && bridge) {
      bridge.openExternalUrl(state.latestApkUrl);
    }
  });

  initFromBangDB();
  requestAnimationFrame(renderLoop);
})();
