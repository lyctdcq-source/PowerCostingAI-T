// 土石方数智化算量 · 场平后建构筑物二次开挖与超深换填纯计算引擎（不依赖 DOM 和 three.js，浏览器与 Node 均可运行）

const ov = (a, b, c, d) => Math.max(0, Math.min(b, d) - Math.max(a, c));

export const defaultSubPrices = () => ({
  recut: ['回填压实土二次反挖', '元/m³', 16],
  backfill: ['基坑肥槽回填（含灰土改良）', '元/m³', 22],
  rubble: ['C20毛石混凝土超深换填', '元/m³', 420],
  gravel: ['级配砂石换填垫层', '元/m³', 165],
});

// 当人工新增或修改了建构筑物平面范围 / 埋深 / 基础形式时，按工程柱网模数自动重排地下基础微元
export function regenStructureSubElements(st) {
  const x0 = +st.x0 || 0, x1 = Math.max(x0 + 0.5, +st.x1 || x0 + 10);
  const y0 = +st.y0 || 0, y1 = Math.max(y0 + 0.5, +st.y1 || y0 + 10);
  st.x0 = +x0.toFixed(2); st.x1 = +x1.toFixed(2);
  st.y0 = +y0.toFixed(2); st.y1 = +y1.toFixed(2);
  const w = x1 - x0, l = y1 - y0, d = Math.max(0.4, +st.embed_d || 1.8);
  st.embed_d = +d.toFixed(2);
  const cat = st.category || 'building';
  const mode = st.sub_mode || (cat === 'trench' ? 'trenches' : 'footings');
  st.sub_mode = mode;

  const grid = (xs, ys, fw, fl, fd) => {
    const out = [];
    for (const x of xs) for (const y of ys) out.push([+x.toFixed(2), +y.toFixed(2), +fw.toFixed(2), +fl.toFixed(2), +fd.toFixed(2)]);
    return out;
  };

  if (mode === 'footings') {
    if (cat === 'gantry_110' || cat === 'gantry_220') {
      const sx = cat === 'gantry_220' ? 13 : 10, sy = cat === 'gantry_220' ? 14 : 13;
      const nx = Math.max(2, Math.round((w - 4) / sx) + 1), ny = Math.max(2, Math.round((l - 3) / sy) + 1);
      const xs = Array.from({ length: nx }, (_, i) => x0 + 2 + i * (Math.max(1, w - 4) / Math.max(1, nx - 1)));
      const ys = Array.from({ length: ny }, (_, j) => y0 + 1.5 + j * (Math.max(1, l - 3) / Math.max(1, ny - 1)));
      const fw = cat === 'gantry_220' ? 2.8 : 2.4;
      const eqXs = xs.slice(0, -1).map((v, i) => (v + xs[i + 1]) / 2).slice(0, 12);
      const eqYs = ys.slice(0, -1).flatMap((v, j) => [v + (ys[j + 1] - v) * 0.35, v + (ys[j + 1] - v) * 0.68]).slice(0, 6);
      st.footings = [...grid(xs, ys, fw, fw, d), ...grid(eqXs, eqYs, 2.2, 2.6, Math.min(d, 1.9))];
      st.portal_xs = xs.map(v => +v.toFixed(2));
      st.portal_rows = ys.map(v => +v.toFixed(2));
      st.portal_h = st.portal_h || (cat === 'gantry_220' ? 16 : 12);
    } else {
      const nx = Math.max(2, Math.round((w - 1.6) / 5.5) + 1), ny = Math.max(2, Math.round((l - 1.6) / 5.5) + 1);
      const xs = Array.from({ length: nx }, (_, i) => x0 + 0.8 + i * (Math.max(0.8, w - 1.6) / Math.max(1, nx - 1)));
      const ys = Array.from({ length: ny }, (_, j) => y0 + 0.8 + j * (Math.max(0.8, l - 1.6) / Math.max(1, ny - 1)));
      const fw = Math.min(3.4, Math.max(2.0, d * 1.05));
      st.footings = grid(xs, ys, fw, fw, d);
    }
  } else if (mode === 'pads') {
    const cols = Math.max(1, Math.round(w / 10)), rowsN = Math.max(1, Math.round(l / 7.5));
    const pw = Math.min(7.2, (w - (cols - 1) * 2) / cols), pl = Math.min(5.4, (l - (rowsN - 1) * 1.8) / rowsN);
    const pads = [];
    for (let ic = 0; ic < cols; ic++) {
      const px0 = cols > 1 ? x0 + ic * ((w - pw) / (cols - 1)) : x0 + (w - pw) / 2;
      for (let ir = 0; ir < rowsN; ir++) {
        const py0 = rowsN > 1 ? y0 + ir * ((l - pl) / (rowsN - 1)) : y0 + (l - pl) / 2;
        pads.push([+px0.toFixed(2), +(px0 + pw).toFixed(2), +py0.toFixed(2), +(py0 + pl).toFixed(2), d]);
      }
    }
    st.pads = pads;
  } else if (mode === 'trenches') {
    const ym = +((y0 + y1) / 2).toFixed(2);
    st.trenches = [
      [x0, y0, x1, y0, 1.7, d], [x0, ym, x1, ym, 1.8, d], [x0, y1, x1, y1, 1.6, d],
      [+(x0 + w * 0.15).toFixed(2), y0, +(x0 + w * 0.15).toFixed(2), y1, 1.7, d],
      [+(x0 + w * 0.75).toFixed(2), y0, +(x0 + w * 0.75).toFixed(2), y1, 1.7, d],
    ];
  } else {
    st.raft_pad = st.raft_pad ?? 0.5;
    st.slab_th = Math.min(1.2, d);
  }
  return st;
}

// 站区局部坐标系配准：将总平面图站区坐标 (x_east 0..223.5m, y_south 0..161.0m) 映射到工程坐标 (E, N)
export function computeStationFrame(engine, stationSize = [223.5, 161.0]) {
  const PL = engine.PL;
  let bestL = 0, ux = 1, uy = 0;
  for (let i = 0; i < PL.length; i++) {
    const [x1, y1] = PL[i], [x2, y2] = PL[(i + 1) % PL.length];
    const dx = x2 - x1, dy = y2 - y1, L = Math.hypot(dx, dy);
    if (L > bestL) { bestL = L; ux = dx / L; uy = dy / L; }
  }
  if (ux < 0) { ux = -ux; uy = -uy; }
  const vx = uy, vy = -ux;

  let uMin = Infinity, uMax = -Infinity, vMin = Infinity, vMax = -Infinity;
  for (const [E, N] of PL) {
    const u = E * ux + N * uy, v = E * vx + N * vy;
    if (u < uMin) uMin = u; if (u > uMax) uMax = u;
    if (v < vMin) vMin = v; if (v > vMax) vMax = v;
  }
  const spanU = uMax - uMin, spanV = vMax - vMin;
  const scaleU = Math.abs(spanU - stationSize[0]) / stationSize[0] < 0.03 ? 1.0 : spanU / stationSize[0];
  const scaleV = Math.abs(spanV - stationSize[1]) / stationSize[1] < 0.03 ? 1.0 : spanV / stationSize[1];
  const E0 = uMin * ux + vMin * vx;
  const N0 = uMin * uy + vMin * vy;
  const rotY = Math.atan2(uy, ux);

  const toEN = (xs, ys) => {
    const u = xs * scaleU, v = ys * scaleV;
    return [E0 + u * ux + v * vx, N0 + u * uy + v * vy];
  };
  return { E0, N0, ux, uy, vx, vy, scaleU, scaleV, spanU, spanV, rotY, toEN };
}

function makeGridSampler(engine) {
  const { D, nx, ny, dx } = engine;
  return (arr, E, N) => {
    const fi = (E - D.x0) / dx, fj = (N - D.y0) / dx;
    const i = Math.max(0, Math.min(nx - 2, Math.floor(fi))), j = Math.max(0, Math.min(ny - 2, Math.floor(fj)));
    const u = Math.min(1, Math.max(0, fi - i)), v = Math.min(1, Math.max(0, fj - j)), k = j * nx + i;
    return arr[k] * (1 - u) * (1 - v) + arr[k + 1] * u * (1 - v) + arr[k + nx] * (1 - u) * v + arr[k + nx + 1] * u * v;
  };
}

function prismoidVol(w, l, h, workW, slopeM) {
  if (h <= 0) return 0;
  const b0 = w + 2 * workW, l0 = l + 2 * workW;
  const b1 = b0 + 2 * slopeM * h, l1 = l0 + 2 * slopeM * h;
  const A0 = b0 * l0, A1 = b1 * l1;
  return (h / 3) * (A0 + A1 + Math.sqrt(A0 * A1));
}

export function computeStructures(engine, structures, design, subPrices = defaultSubPrices(), enabledIds = null, stationSize = [223.5, 161.0]) {
  const { H, iL, iT } = design;
  const P = engine.P;
  const frame = computeStationFrame(engine, stationSize);
  const sample = makeGridSampler(engine);
  const { dem, soilB, rock, l3t, l3b, w2t, BASE, planeZ } = engine;

  const totals = {
    pitCut: 0, reCutFill: 0, clay: 0, w4: 0, w3: 0, w2: 0,
    rubbleVol: 0, gravelVol: 0, concSubVol: 0, pitBackfill: 0, extraSpoil: 0,
    maxExcD: 0, maxRubbleH: 0, overExcCount: 0,
  };
  const rows = [];

  for (const st of structures) {
    const enabled = !enabledIds || enabledIds.has(st.id);
    const workW = st.work_w ?? 0.5, slopeM = st.pit_slope ?? 0.5;
    const rawElems = [];
    if (st.sub_mode === 'footings' && st.footings?.length) {
      for (const [fx, fy, fw, fl, fd] of st.footings) rawElems.push([fx, fy, fw, fl, fd, 'footing']);
    } else if (st.sub_mode === 'pads' && st.pads?.length) {
      for (const [x0, x1, y0, y1, d] of st.pads) rawElems.push([(x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, d, 'pad']);
    } else if (st.sub_mode === 'trenches' && st.trenches?.length) {
      for (const [x0, y0, x1, y1, tw, td] of st.trenches) {
        const len = Math.hypot(x1 - x0, y1 - y0), segs = Math.max(1, Math.round(len / 8));
        const dl = len / segs, isHoriz = Math.abs(x1 - x0) >= Math.abs(y1 - y0);
        for (let s = 0; s < segs; s++) {
          const t = (s + 0.5) / segs;
          rawElems.push([x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, isHoriz ? dl : tw, isHoriz ? tw : dl, td, 'trench']);
        }
      }
    } else {
      const pad = st.raft_pad || 0;
      const w = (st.x1 - st.x0) + 2 * pad, l = (st.y1 - st.y0) + 2 * pad;
      rawElems.push([(st.x0 + st.x1) / 2, (st.y0 + st.y1) / 2, w, l, st.embed_d || 1.8, 'raft']);
    }

    const row = {
      id: st.id, name: st.name, category: st.category, drawing_ref: st.drawing_ref,
      foundation_type: st.foundation_type, enabled,
      pitCut: 0, reCutFill: 0, clay: 0, w4: 0, w3: 0, w2: 0,
      rubbleVol: 0, gravelVol: 0, concSubVol: 0, pitBackfill: 0, extraSpoil: 0,
      zPadAvg: 0, gOrigAvg: 0, zSoilBAvg: 0, embedD: st.embed_d || 1.8,
      maxExcD: 0, maxRubbleH: 0, overExcElems: 0, cost: 0, elems: [],
    };

    let sumZPad = 0, sumG = 0, sumSoilB = 0;
    for (const [cx, cy, w0, l0, dDesign, kind] of rawElems) {
      const w = w0 * frame.scaleU, l = l0 * frame.scaleV;
      const [E, N] = frame.toEN(cx, cy);
      const zPad = planeZ(H, iL, iT, E, N);
      const gOrig = sample(dem, E, N);
      const zSoil = sample(soilB, E, N);
      const zRk = sample(rock, E, N);
      const z3t = sample(l3t, E, N), z3b = sample(l3b, E, N);
      const w2Val = sample(w2t, E, N), zW2 = w2Val > -1e7 ? w2Val : -1e9;

      sumZPad += zPad; sumG += gOrig; sumSoilB += zSoil;
      const zDesignBot = zPad - dDesign;
      let hRubble = 0, hGravel = 0, zExcBot = zDesignBot;

      if (st.need_bearing && zDesignBot > zSoil) {
        zExcBot = zSoil - 0.15;
        hRubble = Math.max(0, zDesignBot - zExcBot);
      } else if (st.fill_gravel_h && zPad > zSoil + 0.4) {
        hGravel = Math.min(st.fill_gravel_h, Math.max(0, zDesignBot - zSoil + 0.3));
        zExcBot = zDesignBot - hGravel;
      }

      const hExc = Math.max(0, zPad - zExcBot);
      const vPit = kind === 'trench'
        ? (w * l * hExc + (w >= l ? w : l) * slopeM * hExc * hExc)
        : prismoidVol(w, l, hExc, workW, slopeM);

      if (hExc > 1e-4 && vPit > 0) {
        const hFillLayer = zPad > zSoil ? ov(zExcBot, zPad, zSoil, zPad) : 0;
        const zNatTop = Math.min(zPad, zSoil);
        const hClay = zNatTop > zExcBot ? ov(zExcBot, zNatTop, zRk, zSoil) : 0;
        const hRockAll = zNatTop > zExcBot ? ov(zExcBot, zNatTop, BASE, zRk) : 0;
        const hW3 = (z3t - z3b > 0.02 && zNatTop > zExcBot) ? ov(zExcBot, zNatTop, z3b, z3t) : 0;
        const hW2 = (zW2 > -1e8 && zNatTop > zExcBot) ? ov(zExcBot, zNatTop, BASE, zW2) : 0;
        const hW4 = Math.max(0, hRockAll - hW3 - hW2);
        const hSum = hFillLayer + hClay + hW4 + hW3 + hW2 || hExc;
        const k = vPit / hSum;
        row.reCutFill += hFillLayer * k;
        row.clay += hClay * k;
        row.w4 += hW4 * k;
        row.w3 += hW3 * k;
        row.w2 += hW2 * k;
        row.pitCut += vPit;
      }

      const solidFactor = kind === 'footing' ? 0.62 : kind === 'trench' ? 0.55 : 0.85;
      const vConc = w * l * dDesign * solidFactor;
      const vRubble = hRubble > 0 ? (w + 0.4) * (l + 0.4) * hRubble : 0;
      const vGravel = hGravel > 0 ? (w + 1.2) * (l + 1.2) * hGravel : 0;

      row.concSubVol += vConc;
      row.rubbleVol += vRubble;
      row.gravelVol += vGravel;
      if (hExc > row.maxExcD) row.maxExcD = hExc;
      if (hRubble > row.maxRubbleH) row.maxRubbleH = hRubble;
      if (hRubble > 0.05) row.overExcElems++;

      row.elems.push({ cx, cy, E, N, w, l, dDesign, zPad, gOrig, zSoil, zDesignBot, zExcBot, hRubble, hGravel, kind });
    }

    if (st.sub_mode === 'footings' && st.category === 'building' && row.pitCut > 0) {
      const bw = (st.x1 - st.x0) * frame.scaleU, bl = (st.y1 - st.y0) * frame.scaleV;
      const vEnv = prismoidVol(bw, bl, row.maxExcD, workW + 0.8, slopeM);
      if (row.pitCut > vEnv) {
        const ratio = vEnv / row.pitCut;
        row.pitCut *= ratio; row.reCutFill *= ratio; row.clay *= ratio;
        row.w4 *= ratio; row.w3 *= ratio; row.w2 *= ratio;
      }
    }
    if (st.id === 'sw_10kv') {
      const trenchExtra = (st.x1 - st.x0) * (st.y1 - st.y0) * 0.45 * 1.25;
      row.pitCut += trenchExtra;
      if (sumZPad > sumSoilB) row.reCutFill += trenchExtra; else row.clay += trenchExtra;
      row.concSubVol += trenchExtra * 0.6;
    }

    const nE = Math.max(1, rawElems.length);
    row.zPadAvg = sumZPad / nE;
    row.gOrigAvg = sumG / nE;
    row.zSoilBAvg = sumSoilB / nE;
    const occupied = row.concSubVol + row.rubbleVol + row.gravelVol;
    row.pitBackfill = Math.max(0, row.pitCut - occupied);
    row.extraSpoil = Math.min(row.pitCut, occupied);

    const pRecut = subPrices.recut[2], pBack = subPrices.backfill[2], pRub = subPrices.rubble[2], pGrav = subPrices.gravel[2];
    row.cost =
      row.reCutFill * pRecut +
      row.clay * P.clay[2] +
      row.w4 * P.w4[2] +
      row.w3 * P.w3[2] +
      row.w2 * P.w2[2] +
      row.pitBackfill * pBack +
      row.extraSpoil * P.spoil[2] +
      row.rubbleVol * pRub +
      row.gravelVol * pGrav;

    if (enabled) {
      totals.pitCut += row.pitCut;
      totals.reCutFill += row.reCutFill;
      totals.clay += row.clay;
      totals.w4 += row.w4;
      totals.w3 += row.w3;
      totals.w2 += row.w2;
      totals.rubbleVol += row.rubbleVol;
      totals.gravelVol += row.gravelVol;
      totals.concSubVol += row.concSubVol;
      totals.pitBackfill += row.pitBackfill;
      totals.extraSpoil += row.extraSpoil;
      if (row.maxExcD > totals.maxExcD) totals.maxExcD = row.maxExcD;
      if (row.maxRubbleH > totals.maxRubbleH) totals.maxRubbleH = row.maxRubbleH;
      if (row.rubbleVol > 1) totals.overExcCount++;
    }
    rows.push(row);
  }

  const costItems = {
    '二次挖方（回填土反挖）': totals.reCutFill * subPrices.recut[2],
    '二次挖方（原状土石）': totals.clay * P.clay[2] + totals.w4 * P.w4[2] + totals.w3 * P.w3[2] + totals.w2 * P.w2[2],
    '基坑肥槽回填（含改良）': totals.pitBackfill * subPrices.backfill[2],
    '挤占新增余方外弃': totals.extraSpoil * P.spoil[2],
    'C20毛石混凝土超深换填': totals.rubbleVol * subPrices.rubble[2],
    '级配砂石换填垫层': totals.gravelVol * subPrices.gravel[2],
  };
  const subTotalCost = Object.values(costItems).reduce((a, b) => a + b, 0);

  return { frame, totals, rows, costItems, subTotalCost };
}
