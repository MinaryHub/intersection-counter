/* 교차로 다방향 차량 카운터 Android 클라이언트 (네이티브 BangDB 시계열 엔진 연동) */
(() => {
  "use strict";

  const bridge = window.AndroidBangDB || null;
  const COLORS = { car: "#38bdf8", bus: "#fbbf24", truck: "#34d399", motorcycle: "#fb7185" };
  const KO_VEH = { car: "승용차/SUV", bus: "버스", truck: "화물트럭", motorcycle: "이륜차" };
  const KO_MOV = { straight: "직진", left: "좌회전", right: "우회전", uturn: "유턴" };

  function presetGates(layout) {
    if (layout === "3way") {
      return [
        { id: "W", name: "서측 도로", p1: [0.24, 0.34], p2: [0.24, 0.62], color: "#38bdf8" },
        { id: "E", name: "동측 도로", p1: [0.76, 0.34], p2: [0.76, 0.62], color: "#fbbf24" },
        { id: "S", name: "남측 도로", p1: [0.38, 0.76], p2: [0.62, 0.76], color: "#34d399" },
      ];
    }
    return [
      { id: "N", name: "북측 도로", p1: [0.38, 0.22], p2: [0.62, 0.22], color: "#38bdf8" },
      { id: "E", name: "동측 도로", p1: [0.76, 0.34], p2: [0.76, 0.66], color: "#fbbf24" },
      { id: "S", name: "남측 도로", p1: [0.38, 0.78], p2: [0.62, 0.78], color: "#34d399" },
      { id: "W", name: "서측 도로", p1: [0.24, 0.34], p2: [0.24, 0.66], color: "#fb7185" },
    ];
  }

  const state = {
    appVersion: "1.2.0",
    bangVersion: "0.8.104",
    mode: "simulator", // simulator | camera | remote
    layout: "4way",
    sessionName: "모바일 조사 #1",
    remoteUrl: "",
    gates: presetGates("4way"),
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
      $("lbl-engine-info").textContent = "온디바이스 시계열 모드";
      return;
    }
    try {
      const info = JSON.parse(bridge.getEngineInfo());
      if (info.ok) {
        state.appVersion = info.appVersion || "1.2.0";
        state.bangVersion = info.bangdbVersion || "0.8.104";
        $("lbl-app-ver").textContent = `v${state.appVersion}`;
        $("lbl-engine-info").textContent = `BangDB v${state.bangVersion} 시계열 내장 (${info.dbSizeMb}MB)`;
      }
      const savedCfg = bridge.loadSetting("mobile_config");
      if (savedCfg) {
        const cfg = JSON.parse(savedCfg);
        if (cfg.sessionName) state.sessionName = cfg.sessionName;
        if (cfg.layout) state.layout = cfg.layout;
        if (Array.isArray(cfg.gates) && cfg.gates.length >= 2) state.gates = cfg.gates;
        if (cfg.remoteUrl) state.remoteUrl = cfg.remoteUrl;
      }
    } catch (_) {}

    $("inp-session").value = state.sessionName;
    $("lbl-session-name").textContent = state.sessionName;
    $("inp-remote-url").value = state.remoteUrl;
    refreshSummaryFromBangDB();
  }

  function persistMobileConfig() {
    if (!bridge) return;
    bridge.saveSetting(
      "mobile_config",
      JSON.stringify({
        sessionName: state.sessionName,
        layout: state.layout,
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

  // ── 위상 불변 삼거리·사거리 회전 분류 및 게이트 선분 교차 ──
  function getCentroid() {
    let sx = 0, sy = 0;
    for (const g of state.gates) {
      sx += 0.5 * (g.p1[0] + g.p2[0]);
      sy += 0.5 * (g.p1[1] + g.p2[1]);
    }
    return [sx / state.gates.length, cySafe(sy / state.gates.length)];
  }
  function cySafe(v) { return Number.isFinite(v) ? v : 0.5; }

  function classifyTurn(entryId, exitId) {
    if (entryId === exitId) return "uturn";
    const [cx, cy] = getCentroid();
    const mids = {};
    for (const g of state.gates) {
      mids[g.id] = [0.5 * (g.p1[0] + g.p2[0]), 0.5 * (g.p1[1] + g.p2[1])];
    }
    const ordered = [...state.gates].sort((a, b) => {
      const aa = (Math.atan2(mids[a.id][1] - cy, mids[a.id][0] - cx) + 2 * Math.PI) % (2 * Math.PI);
      const bb = (Math.atan2(mids[b.id][1] - cy, mids[b.id][0] - cx) + 2 * Math.PI) % (2 * Math.PI);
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
          const vi = [mids[gi][0] - cx, mids[gi][1] - cy];
          const vj = [mids[gj][0] - cx, mids[gj][1] - cy];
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
    const [cx, cy] = getCentroid();
    const dx = currPt[0] - prevPt[0], dy = currPt[1] - prevPt[1];
    if (Math.hypot(dx, dy) < 1e-4) return;

    for (const g of state.gates) {
      if (!segIntersect(prevPt, currPt, g.p1, g.p2)) continue;
      const mx = 0.5 * (g.p1[0] + g.p2[0]), my = 0.5 * (g.p1[1] + g.p2[1]);
      const dotIn = dx * (cx - mx) + dy * (cy - my);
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

    // 즉시 인메모리 반영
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

  // ── 온디바이스 시뮬레이터 및 후면 카메라 Smart ROI 검출 루프 ──
  function spawnSimVehicle() {
    if (state.simVehicles.length >= 12) return;
    const arms = state.layout === "3way" ? ["W", "E", "S"] : ["N", "E", "S", "W"];
    const origin = arms[Math.floor(Math.random() * arms.length)];
    const others = arms.filter((a) => a !== origin);
    const dest = Math.random() < 0.05 ? origin : others[Math.floor(Math.random() * others.length)];

    const off = 0.036;
    const starts = { N: [0.5 - off, -0.04], S: [0.5 + off, 1.04], W: [-0.04, 0.5 + off], E: [1.04, 0.5 - off] };
    const ends = { N: [0.5 + off, -0.04], S: [0.5 - off, 1.04], W: [-0.04, 0.5 - off], E: [1.04, 0.5 + off] };
    const p0 = starts[origin], p3 = ends[dest];
    const p1 = [0.5 + (p0[0] - 0.5) * 0.25, 0.5 + (p0[1] - 0.5) * 0.25];
    const p2 = [0.5 + (p3[0] - 0.5) * 0.25, 0.5 + (p3[1] - 0.5) * 0.25];

    const r = Math.random();
    const vtype = r < 0.62 ? "car" : r < 0.78 ? "truck" : r < 0.90 ? "bus" : "motorcycle";
    state.simVehicles.push({
      id: state.nextTrackId++,
      vtype,
      pts: [p0, p1, p2, p3],
      t: 0,
      speed: 0.22 + Math.random() * 0.08,
      lastPt: p0,
      trail: [p0],
      entryGate: null,
      counted: false,
    });
  }

  function bezierPt(pts, t) {
    const u = 1 - t;
    const x = u ** 3 * pts[0][0] + 3 * u ** 2 * t * pts[1][0] + 3 * u * t ** 2 * pts[2][0] + t ** 3 * pts[3][0];
    const y = u ** 3 * pts[0][1] + 3 * u ** 2 * t * pts[1][1] + 3 * u * t ** 2 * pts[2][1] + t ** 3 * pts[3][1];
    return [x, y];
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

    // 격자 셀 기반 고속 전경 이동 차량 클러스터링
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

    // 인접 셀 병합 -> 차량 바운딩 박스 추출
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
      const area = bw * bh;
      if (area >= 0.004 && area <= 0.22) {
        const vtype = area > 0.055 ? "bus" : area > 0.028 ? "truck" : area < 0.01 ? "motorcycle" : "car";
        boxes.push({
          cx: (minX + maxX + 1) / (2 * gx),
          cy: (minY + maxY + 1) / (2 * gy),
          w: bw,
          h: bh,
          vtype,
        });
      }
    }

    // 최근접 거리 기반 온디바이스 트랙 업데이트
    const now = Date.now();
    for (const det of boxes) {
      let best = null, bestDist = 0.14;
      for (const tr of state.camTracks) {
        const d = Math.hypot(tr.pt[0] - det.cx, tr.pt[1] - det.cy);
        if (d < bestDist) { bestDist = d; best = tr; }
      }
      if (best) {
        const prev = best.pt;
        best.pt = [det.cx, det.cy];
        best.w = det.w; best.h = det.h;
        best.updated = now;
        best.trail.push(best.pt);
        if (best.trail.length > 18) best.trail.shift();
        checkTrackGateCrossing(best, prev, best.pt);
      } else {
        state.camTracks.push({
          id: state.nextTrackId++,
          vtype: det.vtype,
          pt: [det.cx, det.cy],
          w: det.w,
          h: det.h,
          updated: now,
          trail: [[det.cx, det.cy]],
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

    if (state.mode === "simulator") {
      drawSimulatorRoad(w, h);
      spawnAcc += dt * 1.8;
      if (spawnAcc >= 1) { spawnAcc = 0; spawnSimVehicle(); }

      const alive = [];
      for (const v of state.simVehicles) {
        v.t += v.speed * dt;
        if (v.t > 1.02) continue;
        const curr = bezierPt(v.pts, Math.min(1, v.t));
        checkTrackGateCrossing(v, v.lastPt, curr);
        v.lastPt = curr;
        v.trail.push(curr);
        if (v.trail.length > 20) v.trail.shift();
        alive.push(v);

        drawTrackOverlay(w, h, v.id, v.vtype, curr, 0.036, 0.042, v.trail);
      }
      state.simVehicles = alive;
    } else if (state.mode === "camera") {
      const tracks = stepCameraDetection();
      for (const tr of tracks) {
        drawTrackOverlay(w, h, tr.id, tr.vtype, tr.pt, tr.w, tr.h, tr.trail);
      }
    }

    drawGatesOverlay(w, h);
    ctx.restore();
    requestAnimationFrame(renderLoop);
  }

  function drawSimulatorRoad(w, h) {
    ctx.fillStyle = "#232a27";
    ctx.fillRect(0, 0, w, h);
    const cx = w / 2, cy = h / 2, rw = w * 0.16, rh = h * 0.25;
    ctx.fillStyle = "#35393e";
    ctx.fillRect(0, cy - rh / 2, w, rh);
    ctx.fillRect(cx - rw / 2, cy, rw, h - cy);
    if (state.layout === "4way") ctx.fillRect(cx - rw / 2, 0, rw, cy);

    ctx.strokeStyle = "#eab308";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(0, cy); ctx.lineTo(cx - rw / 2, cy);
    ctx.moveTo(cx + rw / 2, cy); ctx.lineTo(w, cy);
    ctx.moveTo(cx, cy + rh / 2); ctx.lineTo(cx, h);
    if (state.layout === "4way") { ctx.moveTo(cx, 0); ctx.lineTo(cx, cy - rh / 2); }
    ctx.stroke();
  }

  function drawTrackOverlay(w, h, id, vtype, pt, bw, bh, trail) {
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
    const x = (pt[0] - bw / 2) * w, y = (pt[1] - bh / 2) * h;
    ctx.strokeStyle = col;
    ctx.lineWidth = 2;
    ctx.strokeRect(x, y, bw * w, bh * h);
    ctx.fillStyle = col;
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
      $("lbl-stage-status").textContent = `LIVE · ${state.layout === "3way" ? "삼거리(3지)" : "사거리(4지)"}`;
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
    state.gates = presetGates("4way");
    state.simVehicles = [];
    persistMobileConfig();
    $("lbl-stage-status").textContent = "LIVE · 사거리(4지)";
    toast("사거리(4지) 게이트가 적용되었습니다.");
  });

  $("btn-3way").addEventListener("click", () => {
    state.layout = "3way";
    state.gates = presetGates("3way");
    state.simVehicles = [];
    persistMobileConfig();
    $("lbl-stage-status").textContent = "LIVE · 삼거리(3지)";
    toast("삼거리(3지) 게이트가 적용되었습니다.");
  });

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
