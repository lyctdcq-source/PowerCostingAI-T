// 土石方数智化算量 · 场平后建构筑物三维建模（含地上建筑构架 + 地下基础/油坑/水池/沟道 + C20超深换填）与二次开挖算量
import * as THREE from 'three';
import { createScene } from './scene.js';
import { UNITS } from './engine.js';
import { defaultSubPrices, computeStationFrame, computeStructures, regenStructureSubElements } from './structures_calc.js';

export { defaultSubPrices, computeStationFrame, computeStructures, regenStructureSubElements };

const fmt = v => (v || 0).toLocaleString('zh-CN', { maximumFractionDigits: 0 });
const fmt1 = v => (v || 0).toLocaleString('zh-CN', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const wan = v => ((v || 0) / 1e4).toFixed(1);
const pct = v => (v * 100).toFixed(2) + '%';

// ---------- 在 Three.js 场景中构建全站地上建构筑物 + 地下基础/水池/油坑/电缆沟 + C20超深换填三维模型
function buildStructures3D(scene, engine, structures, calcResult, selectedId) {
  const { world, toLocal, Y, textSprite, registerMaterial } = scene;
  const { frame, rows } = calcResult;
  const rootGroup = new THREE.Group();
  const superGroup = new THREE.Group();
  const subGroup = new THREE.Group();
  const rubbleGroup = new THREE.Group();
  const labelGroup = new THREE.Group();
  rootGroup.add(superGroup, subGroup, rubbleGroup, labelGroup);
  world.add(rootGroup);

  const pickables = [];
  const geos = [], localMats = [];
  const mkMat = (color, opts = {}) => {
    const m = new THREE.MeshLambertMaterial({ color, side: THREE.DoubleSide, ...opts });
    registerMaterial(m); localMats.push(m); return m;
  };
  const edgeMat = new THREE.LineBasicMaterial({ color: 0x334155, transparent: true, opacity: 0.45 });
  localMats.push(edgeMat);

  const matRubble = mkMat('#e59400', { transparent: true, opacity: 0.88 });
  const matGravel = mkMat('#2b9eb3', { transparent: true, opacity: 0.82 });
  const matSteel = mkMat('#64748b');
  const matHighlight = mkMat('#2563eb', { emissive: 0x1d4ed8, emissiveIntensity: 0.25 });

  // 在站区局部中心 (cx, cy) 放置旋转对齐的立方体，顶底采用真实高程 [zBot, zTop]
  function addBoxAt(targetGroup, st, row, cx, cy, w, l, zBot, zTop, mat, withEdge = false) {
    const h = zTop - zBot;
    if (h <= 0.02) return null;
    const [E, N] = frame.toEN(cx, cy);
    const [lx, lz] = toLocal(E, N);
    const g = new THREE.BoxGeometry(w, h, l);
    geos.push(g);
    const mesh = new THREE.Mesh(g, mat);
    mesh.position.set(lx, Y((zBot + zTop) / 2), lz);
    mesh.rotation.y = frame.rotY;
    mesh.userData.struct = { st, row };
    targetGroup.add(mesh);
    pickables.push(mesh);
    if (withEdge) {
      const eg = new THREE.EdgesGeometry(g); geos.push(eg);
      const line = new THREE.LineSegments(eg, edgeMat);
      mesh.add(line);
    }
    return mesh;
  }

  const byId = Object.fromEntries(rows.map(r => [r.id, r]));

  for (const st of structures) {
    const row = byId[st.id];
    if (!row || !row.enabled) continue;
    const isSel = st.id === selectedId;
    const cx = (st.x0 + st.x1) / 2, cy = (st.y0 + st.y1) / 2;
    const W = (st.x1 - st.x0) * frame.scaleU, L = (st.y1 - st.y0) * frame.scaleV;
    const [cE, cN] = frame.toEN(cx, cy);
    const zPadC = engine.planeZ(row.zPadAvg ? designH_fallback(engine, cE, cN, row) : row.zPadAvg, 0, 0, cE, cN);
    const zGround = row.zPadAvg;

    const matSuper = isSel ? matHighlight : mkMat(st.color || '#d8e2ec', { transparent: true, opacity: 0.94 });
    const matSub = isSel ? matHighlight : mkMat(st.sub_color || '#5a6978', { transparent: true, opacity: 0.92 });

    // ---------- 1. 地上三维建构筑物实体
    if (st.category === 'building') {
      const z0 = zGround + (st.indoor_diff || 0.3);
      addBoxAt(superGroup, st, row, cx, cy, W, L, zGround, z0, matSub, false); // 室内外高差勒脚台基
      addBoxAt(superGroup, st, row, cx, cy, W, L, z0, z0 + st.above_h, matSuper, true);
      // 女儿墙压顶圈
      addBoxAt(superGroup, st, row, cx, cy, W + 0.3, L + 0.3, z0 + st.above_h, z0 + st.above_h + 0.45, mkMat('#94a3b8'), true);
      if (st.roof_box) {
        const [rx0, rx1, ry0, ry1, rh] = st.roof_box;
        addBoxAt(superGroup, st, row, (rx0 + rx1) / 2, (ry0 + ry1) / 2, (rx1 - rx0) * frame.scaleU, (ry1 - ry0) * frame.scaleV, z0 + st.above_h, z0 + st.above_h + rh, matSuper, true);
      }
    } else if (st.category === 'water_pit') {
      if (st.above_h > 0.5) {
        addBoxAt(superGroup, st, row, cx, cy, W, L, zGround, zGround + st.above_h, matSuper, true);
      } else {
        // 全地下池顶检修井盖标示
        addBoxAt(superGroup, st, row, cx, cy, Math.min(2.2, W * 0.5), Math.min(2.2, L * 0.5), zGround, zGround + 0.45, matSuper, true);
      }
    } else if (st.category === 'transformer') {
      // 油坑地上挡油槛 + 主变器身 + 散热器 + 两侧防火墙 + 主变门型构架
      addBoxAt(superGroup, st, row, cx, cy, W, L, zGround, zGround + 0.25, matSub, true);
      addBoxAt(superGroup, st, row, cx, cy, W * 0.48, L * 0.46, zGround + 0.25, zGround + 5.2, mkMat('#475569'), true);
      addBoxAt(superGroup, st, row, cx, cy - 2.6, W * 0.22, 1.2, zGround + 5.2, zGround + 6.8, mkMat('#64748b'), false); // 储油柜
      // 东西两侧清水混凝土防火墙（高 9.5m）
      const matFw = mkMat('#cbd5e1');
      addBoxAt(superGroup, st, row, st.x0 - 0.3, cy, 0.4, L * 0.92, zGround - 2.1, zGround + (st.firewall_h || 9.5), matFw, true);
      addBoxAt(superGroup, st, row, st.x1 + 0.3, cy, 0.4, L * 0.92, zGround - 2.1, zGround + (st.firewall_h || 9.5), matFw, true);
      // 主变门型构架
      const gh = st.gantry_h || 16.0;
      addBoxAt(superGroup, st, row, st.x0 + 1.5, st.y0 - 2.0, 0.55, 0.55, zGround, zGround + gh, matSteel, false);
      addBoxAt(superGroup, st, row, st.x1 - 1.5, st.y0 - 2.0, 0.55, 0.55, zGround, zGround + gh, matSteel, false);
      addBoxAt(superGroup, st, row, cx, st.y0 - 2.0, W - 2.2, 0.9, zGround + gh - 1.1, zGround + gh, matSteel, false);
    } else if (st.category === 'capacitor' && st.pads) {
      for (const [x0, x1, y0, y1] of st.pads) {
        addBoxAt(superGroup, st, row, (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0 - 0.6) * frame.scaleU, (y1 - y0 - 0.6) * frame.scaleV, zGround, zGround + 3.4, matSuper, true);
      }
    } else if ((st.category === 'gantry_110' || st.category === 'gantry_220') && st.portal_rows) {
      const ph = st.portal_h || 12.0;
      const pxs = st.portal_xs || [];
      for (const py of st.portal_rows) {
        for (const px of pxs) {
          const [pE, pN] = frame.toEN(px, py);
          const zp = row.elems[0] ? engine.planeZ(row.zPadAvg, 0, 0, pE, pN) : zGround;
          const zpReal = sampleDesignAtElem(row, px, py) ?? zp;
          addBoxAt(superGroup, st, row, px, py, 0.5, 0.5, zpReal, zpReal + ph, matSteel, false);
        }
        if (pxs.length >= 2) {
          const xStart = pxs[0], xEnd = pxs[pxs.length - 1];
          const zpMid = sampleDesignAtElem(row, (xStart + xEnd) / 2, py) ?? zGround;
          addBoxAt(superGroup, st, row, (xStart + xEnd) / 2, py, (xEnd - xStart) * frame.scaleU, 0.85, zpMid + ph - 0.95, zpMid + ph, matSteel, false);
        }
      }
    }

    // 地上建筑/主要构筑物名称标签
    if (st.category !== 'trench') {
      const [lx, lz] = toLocal(cE, cN);
      const sp = textSprite(st.name.replace(/\s*\(.*?\)/, ''));
      sp.scale.set(16, 4, 1);
      sp.position.set(lx, Y(zGround + Math.max(2.5, (st.above_h || 2) + 2.2)), lz);
      labelGroup.add(sp);
    }

    // ---------- 2. 地下三维基础实体 + 3. C20 毛石混凝土 / 级配砂石超深换填实体
    if (st.tie_beam_d && st.category === 'building') {
      // 建筑物地下基础拉梁框（让地下框架层次清晰可见）
      addBoxAt(subGroup, st, row, cx, cy, W * 0.96, L * 0.96, zGround - st.tie_beam_d, zGround - st.tie_beam_d + 0.5, matSub, false);
    }

    for (const el of row.elems) {
      if (el.kind === 'footing') {
        // 阶形/杯口独立基础：下部扩大底板 + 上部短柱/杯口颈
        const slabH = Math.min(0.85, el.dDesign * 0.42);
        addBoxAt(subGroup, st, row, el.cx, el.cy, el.w, el.l, el.zDesignBot, el.zDesignBot + slabH, matSub, true);
        addBoxAt(subGroup, st, row, el.cx, el.cy, el.w * 0.48, el.l * 0.48, el.zDesignBot + slabH, el.zPad, matSub, false);
      } else {
        // 筏板基础 / 水池地下箱体 / 主变排油坑大板 / 电容器大板 / 电缆沟槽
        addBoxAt(subGroup, st, row, el.cx, el.cy, el.w, el.l, el.zDesignBot, el.zPad + (el.kind === 'trench' ? 0.08 : 0), matSub, el.kind !== 'trench');
      }

      if (el.hRubble > 0.05) {
        addBoxAt(rubbleGroup, st, row, el.cx, el.cy, el.w + 0.4, el.l + 0.4, el.zExcBot, el.zDesignBot, matRubble, true);
      }
      if (el.hGravel > 0.05) {
        addBoxAt(rubbleGroup, st, row, el.cx, el.cy, el.w + 1.0, el.l + 1.0, el.zExcBot, el.zDesignBot, matGravel, true);
      }
    }
  }

  scene.setExtraPickMeshes(pickables);

  return {
    rootGroup, superGroup, subGroup, rubbleGroup, labelGroup,
    dispose() {
      scene.setExtraPickMeshes([]);
      world.remove(rootGroup);
      geos.forEach(g => g.dispose());
    },
  };
}

function designH_fallback(_engine, _E, _N, row) { return row.zPadAvg; }
function sampleDesignAtElem(row, px, py) {
  let best = null, bd = 1e9;
  for (const el of row.elems) {
    const d = Math.hypot(el.cx - px, el.cy - py);
    if (d < bd) { bd = d; best = el.zPad; }
  }
  return best;
}

// ---------- 第 4 页签界面：建构筑物建模（含地下）与场平后二次开挖算量
export function createStructuresPane(pane, host) {
  const { api, toast, esc, engine, getGradingDesign } = host;
  const subPrices = defaultSubPrices();
  let payload = null, enabledIds = new Set(), selectedId = '', built3d = null, scene = null, active = false, calc = null;
  let design = { H: 1843.07, iL: 0.02, iT: 0, mode: 'rule', gradingCost: 0, gradingCut: 0, gradingFill: 0 };

  pane.innerHTML = `<div class="ew-layout ew-struct-layout">
   <div class="ew-side ew-struct-side">
    <div class="ew-struct-scheme" data-st="schemeBar"></div>
    <div class="ew-kv"><span>二次开挖及地基换填造价</span><span class="ew-big" data-st="subCostBig">—</span></div>
    <div class="ew-kv" style="margin-top:2px"><span>场平 + 地下二次工程联动总造价</span><b style="font-size:15px;color:#1f5fae" data-st="combCostBig">—</b></div>
    <table data-st="sumTable" style="margin-top:6px"></table>

    <h4>必选核心施工图 PDF <small data-st="pdfCount" style="font-weight:400;color:#6b7280"></small></h4>
    <div class="ew-note" data-st="folderLabel" style="word-break:break-all;margin-bottom:5px">正在扫描施工图目录…</div>
    <div class="ew-btns">
     <button class="primary" type="button" data-st="openPdfListBtn">查看必选PDF清单</button>
     <button class="button" type="button" data-st="pickFolderBtn">选择施工图目录…</button>
    </div>

    <h4>全站建构筑物及地下基础（点击定位）</h4>
    <div class="ew-note" data-st="sourceNote" style="margin-bottom:5px;color:#475569"></div>
    <div class="ew-btns" style="margin-bottom:4px">
     <button class="primary" type="button" data-st="openEditorBtn">✎ 参数表编辑 / 新增</button>
     <button class="button" type="button" data-st="autoExtractBtn" title="从当前施工图目录的总平面图与结构图自动提取建构筑物轮廓和埋深">⚡ 从图纸自动识别</button>
    </div>
    <div class="ew-btns" style="margin-bottom:4px">
     <button class="button" type="button" data-st="checkAllBtn">全选</button>
     <button class="button" type="button" data-st="onlyDeepBtn">仅看超深换填项</button>
    </div>
    <div class="ew-struct-list" data-st="structList"></div>

    <h4>三维地下透视与图层开关</h4>
    <div class="ew-btns">
     <button class="primary" type="button" data-st-preset="xray">地上+地下透视</button>
     <button class="button" type="button" data-st-preset="above">常规鸟瞰</button>
     <button class="button" type="button" data-st-preset="under">地下仰视</button>
     <button class="button" type="button" data-st="walkBtn">漫游飞入地下</button>
    </div>
    <div class="ew-chk" data-st="visChecks">
     <label><input type="checkbox" checked data-sv="super">地上建构筑物</label>
     <label><input type="checkbox" checked data-sv="sub">地下基础/油坑/沟道</label>
     <label><input type="checkbox" checked data-sv="rubble"><span class="ew-sw" style="background:#e59400"></span>C20超深换填体</label>
     <label><input type="checkbox" checked data-sv="slabels">建构筑物名称</label>
     <label><input type="checkbox" checked data-sv="design">场平设计面</label>
     <label><input type="checkbox" checked data-sv="walls">场平边坡挡墙</label>
     <label><input type="checkbox" data-sv="ground">原状地表</label>
     <label><input type="checkbox" checked data-sv="holes">地质钻孔柱</label>
    </div>
    <div class="ew-row"><label>地层透明度</label><input type="range" data-st="geoOp" min="0.08" max="1" step="0.04" value="0.22"></div>
    <div class="ew-row"><label>竖向夸张</label><input type="range" data-st="vex" min="1" max="3" step="0.25" value="1.25"><span data-st="vexVal">1.25 倍</span></div>
    <div class="ew-row"><label>剖切方向</label><select data-st="secDir"><option value="none">不剖切</option><option value="x">东西向剖切推进</option><option value="y">南北向剖切推进</option></select></div>
    <input type="range" data-st="secPos" min="0" max="1" step="0.005" value="0.5" aria-label="剖切位置">

    <h4>二次开挖与地基换填单价</h4>
    <table data-st="subPriceTable"></table>
    <div class="ew-note">粘土、全/强/中风化砂岩挖方及弃土外运单价自动与“标高寻优”页单价保持一致。当基础设计底面高于天然持力层（②/③层粘土）顶面时，按《土建总说明书》10.4节自动计算开挖至持力层并浇筑 C20 毛石混凝土超深换填。</div>
   </div>

   <div class="ew-stage">
    <canvas data-st="c3d"></canvas>
    <div class="ew-hud" data-st="hud"></div>
    <div class="ew-info ew-struct-info" data-st="info" hidden></div>
   </div>
  </div>

  <!-- 所需 PDF 图纸清单及原图预览弹窗 -->
  <div class="ew-modal-mask" data-st="pdfModal" hidden>
   <div class="ew-modal-card">
    <div class="ew-modal-head">
     <div>
      <b>场平后建构筑物二次开挖与地下三维建模 · 最小必选核心施工图清单</b>
      <div class="ew-note" data-st="modalFolderNote"></div>
     </div>
     <div style="display:flex;align-items:center;gap:12px">
      <label class="ew-note" style="display:flex;align-items:center;gap:5px;cursor:pointer;color:#334155">
       <input type="checkbox" data-st="showAuxChk"> <span data-st="showAuxLabel">显示辅助参考详图</span>
      </label>
      <button type="button" class="button" data-st="closeModalBtn">关闭</button>
     </div>
    </div>
    <div class="ew-modal-body">
     <div class="ew-modal-left" data-st="modalGroups"></div>
     <div class="ew-modal-right">
      <div class="ew-modal-pbar">
       <span data-st="previewTitle" style="font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">点击左侧任意 PDF 图纸在此预览原图</span>
       <div style="display:flex;gap:5px;align-items:center">
        <button type="button" class="button" data-st="prevPgBtn" hidden>‹</button>
        <span data-st="pgLabel" class="ew-note"></span>
        <button type="button" class="button" data-st="nextPgBtn" hidden>›</button>
       </div>
      </div>
      <div class="ew-modal-pstage" data-st="previewStage"><div class="ew-note" style="margin:auto">选择左侧图纸后自动本机渲染高清页面</div></div>
     </div>
    </div>
   </div>
  </div>

  <!-- 建构筑物及地下基础参数可视化增删改弹窗（支持任意变电站项目定制） -->
  <div class="ew-modal-mask" data-st="editModal" hidden>
   <div class="ew-modal-card ew-edit-card">
    <div class="ew-modal-head">
     <div>
      <b>全站建构筑物及地下基础参数表（支持跨项目增删改与实时三维重算）</b>
      <div class="ew-note">坐标原点为场平范围西北角 (0, 0)，X 向东（宽），Y 向南（长）。修改平面范围、埋深或基础类型后保存即可自动重排基础柱网并更新三维模型。</div>
     </div>
     <button type="button" class="button" data-st="closeEditBtn">关闭</button>
    </div>
    <div class="ew-edit-toolbar">
     <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">
      <button type="button" class="button" data-add-tpl="building">+ 新增建筑物</button>
      <button type="button" class="button" data-add-tpl="transformer">+ 新增主变及油坑</button>
      <button type="button" class="button" data-add-tpl="water_pit">+ 新增地下水池/事故油池</button>
      <button type="button" class="button" data-add-tpl="gantry_110">+ 新增户外配电构支架区</button>
      <button type="button" class="button" data-add-tpl="trench">+ 新增户外电缆沟</button>
     </div>
     <div style="display:flex;gap:8px;align-items:center">
      <span>站区配准长宽(m)：</span>
      <input type="number" step="0.5" data-st="stSizeW" style="width:68px" title="东西向总宽(m)"> ×
      <input type="number" step="0.5" data-st="stSizeL" style="width:68px" title="南北向总长(m)">
     </div>
    </div>
    <div class="ew-edit-wrap">
     <table class="ew-edit-table">
      <thead>
       <tr>
        <th>名称 / 关联图号</th>
        <th>工程类别</th>
        <th>东西 X0 ~ X1 (m)</th>
        <th>南北 Y0 ~ Y1 (m)</th>
        <th>尺寸(宽×长)</th>
        <th>地上高(m)</th>
        <th>地下基础形式</th>
        <th>设计埋深(m)</th>
        <th>放坡 1:m</th>
        <th>填方区地基换填处理</th>
        <th>操作</th>
       </tr>
      </thead>
      <tbody data-st="editTbody"></tbody>
     </table>
    </div>
    <div class="ew-edit-foot">
     <button type="button" class="button" data-st="resetStructBtn">清空建构筑物模型</button>
     <div style="display:flex;gap:8px">
      <button type="button" class="button" data-st="cancelEditBtn">取消</button>
      <button type="button" class="primary" data-st="saveEditBtn">保存参数并更新三维建模与算量</button>
     </div>
    </div>
   </div>
  </div>`;

  const $ = k => pane.querySelector(`[data-st="${k}"]`);

  // 初始化单价输入表
  function initPriceTable() {
    const tb = $('subPriceTable');
    tb.innerHTML = '';
    for (const [k, [label, unit, val]] of Object.entries(subPrices)) {
      const tr = document.createElement('tr');
      tr.innerHTML = `<td>${esc(label)}</td><td class="n"><input type="number" step="1" value="${val}" data-spk="${k}"></td><td>${esc(unit)}</td>`;
      tb.appendChild(tr);
    }
    tb.oninput = e => {
      const k = e.target.dataset.spk;
      if (k && subPrices[k]) { subPrices[k][2] = parseFloat(e.target.value) || 0; recomputeAndRender(); }
    };
  }
  initPriceTable();

  function ensureScene() {
    if (scene || !engine) return;
    scene = createScene(engine, $('c3d'), {
      background: '#e9eef4',
      onPickHole: showHoleCard,
      onPickExtra: showStructCard,
    });
    // 默认开启“地上+地下透视”效果：按设计面削平/填平地层，地层半透明以便一眼看清地下基础与橙色C20换填体
    scene.setExcavated(true);
    scene.setVisible('ground', false);
    scene.setGeologyOpacity(0.22);
    scene.setExaggeration(1.25);
  }

  function syncFromGrading(newDesign) {
    if (newDesign) design = { ...design, ...newDesign };
    else if (getGradingDesign) design = { ...design, ...getGradingDesign() };
    recomputeAndRender();
  }

  function recomputeAndRender() {
    if (!engine) return;
    ensureScene();
    // 先让计算引擎更新当前场平设计面格网 designZ 与挡墙
    const gr = engine.compute(design.H, design.iL, design.iT, design.mode || 'rule', true);
    design.gradingCost = gr.total;
    design.gradingCut = gr.cut;
    design.gradingFill = gr.V.fill;
    scene.updateDesign(design.H, design.iL, design.iT);

    const list = payload?.structures || [];
    calc = computeStructures(engine, list, design, subPrices, enabledIds, payload?.station_size || [223.5, 161.0]);
    if (built3d) { built3d.dispose(); built3d = null; }
    if (list.length) {
      built3d = buildStructures3D(scene, engine, list, calc, selectedId);
    }
    applyLayerVisibility();
    renderSidebar();
  }

  function applyLayerVisibility() {
    if (!scene) return;
    pane.querySelectorAll('[data-sv]').forEach(cb => {
      const k = cb.dataset.sv, on = cb.checked;
      if (k === 'super' && built3d) built3d.superGroup.visible = on;
      else if (k === 'sub' && built3d) built3d.subGroup.visible = on;
      else if (k === 'rubble' && built3d) built3d.rubbleGroup.visible = on;
      else if (k === 'slabels' && built3d) built3d.labelGroup.visible = on;
      else scene.setVisible(k, on);
    });
  }

  function renderSidebar() {
    if (!calc) return;
    const T = calc.totals;
    $('schemeBar').innerHTML = `
     <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
      <b>当前已确定场平基准</b>
      <button type="button" class="button" data-st="pullSchemeBtn" style="padding:2px 7px;font-size:11.5px">同步寻优页标高</button>
     </div>
     <div class="ew-note" style="margin-top:3px;color:#334155">
      中心标高 <b>H = ${design.H.toFixed(2)} m</b> · 纵坡 <b>${pct(design.iL)}</b> · 横坡 <b>${pct(design.iT)}</b><br>
      场平挖 ${fmt(design.gradingCut)} m³ / 填 ${fmt(design.gradingFill)} m³ · 场平造价 <b>${wan(design.gradingCost)} 万元</b>
     </div>
     <div class="ew-row" style="margin-top:5px">
      <label style="font-size:12px">微调标高 H 验证地下联动</label>
      <input type="number" step="0.1" value="${design.H.toFixed(2)}" data-st="hQuickInput" style="width:78px">
     </div>`;
    $('schemeBar').querySelector('[data-st="pullSchemeBtn"]').onclick = () => { syncFromGrading(); toast('已同步“标高寻优”页最新场平参数并重算地下工程量'); };
    $('schemeBar').querySelector('[data-st="hQuickInput"]').onchange = e => {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v)) { design.H = Math.round(v * 100) / 100; recomputeAndRender(); }
    };

    $('subCostBig').textContent = wan(calc.subTotalCost) + ' 万元';
    $('combCostBig').textContent = wan(design.gradingCost + calc.subTotalCost) + ' 万元';

    $('sumTable').innerHTML = `
     <tr><td><b>场平后基坑二次开挖合计</b></td><td class="n"><b>${fmt(T.pitCut)}</b></td><td>m³</td></tr>
     <tr><td>· 回填压实土二次反挖</td><td class="n">${fmt(T.reCutFill)}</td><td>m³</td></tr>
     <tr><td>· 原状 ②③层粘土挖方</td><td class="n">${fmt(T.clay)}</td><td>m³</td></tr>
     <tr><td>· ④层全风化砂岩挖方</td><td class="n">${fmt(T.w4)}</td><td>m³</td></tr>
     <tr><td>· 强 / 中风化砂岩挖方</td><td class="n">${fmt(T.w3 + T.w2)}</td><td>m³</td></tr>
     <tr style="color:#b45309;font-weight:600"><td><span class="ew-sw" style="background:#e59400"></span>C20毛石混凝土超深换填</td><td class="n">${fmt(T.rubbleVol)}</td><td>m³</td></tr>
     <tr><td><span class="ew-sw" style="background:#2b9eb3"></span>级配砂石换填垫层</td><td class="n">${fmt(T.gravelVol)}</td><td>m³</td></tr>
     <tr><td>地下混凝土基础/池/沟实体</td><td class="n">${fmt(T.concSubVol)}</td><td>m³</td></tr>
     <tr><td>基坑肥槽回填（含改良）</td><td class="n">${fmt(T.pitBackfill)}</td><td>m³</td></tr>
     <tr><td>挤占新增外弃土石方</td><td class="n">${fmt(T.extraSpoil)}</td><td>m³</td></tr>
     ${Object.entries(calc.costItems).map(([k, v]) => `<tr><td>· ${esc(k)}</td><td class="n">${wan(v)}</td><td>万元</td></tr>`).join('')}`;

    // 建构筑物列表
    $('sourceNote').textContent = payload?.source_note || '';
    const listEl = $('structList');
    if (!calc.rows.length) {
      listEl.innerHTML = `<div class="ew-note" style="padding:10px;border:1px dashed #cbd5e1;border-radius:6px;background:#f8fafc;color:#475569;line-height:1.55">
       尚未导入建构筑物模型数据（仅加载了土石方场平数据，系统不内置示例建构筑物）。<br>
       请先点击上方<b>“选择施工图目录…”</b>导入本项目施工图后点击<b>“⚡ 从图纸自动识别”</b>，或点击<b>“✎ 参数表编辑 / 新增”</b>手动添加。
      </div>`;
      $('hud').innerHTML = `<b>建构筑物三维模型（尚未导入建构筑物数据）</b>　H = ${design.H.toFixed(2)} m · 纵坡 ${pct(design.iL)}<br>
       <span class="ew-note">当前仅展示场平设计面与地质钻孔（场平造价 ${wan(design.gradingCost)} 万元），请在左侧导入施工图识别或手动新增建构筑物。</span>`;
      return;
    }
    listEl.innerHTML = calc.rows.map(r => `
     <div class="ew-struct-item ${r.id === selectedId ? 'sel' : ''}" data-sid="${esc(r.id)}">
      <input type="checkbox" data-scb="${esc(r.id)}" ${r.enabled ? 'checked' : ''}>
      <div class="ew-struct-item-body">
       <div class="ew-struct-item-top">
        <b>${esc(r.name)}</b>
        <div style="display:flex;align-items:center;gap:5px">
         <span>${wan(r.cost)} 万</span>
         <button type="button" class="ew-struct-edit-btn" data-sedit="${esc(r.id)}" title="编辑此项位置、尺寸与基础埋深">编辑</button>
        </div>
       </div>
       <div class="ew-note">
        二次挖 <b>${fmt(r.pitCut)}</b> m³（最深 ${fmt1(r.maxExcD)} m）${r.rubbleVol > 1 ? ` · <span style="color:#b45309;font-weight:600">C20换填 ${fmt(r.rubbleVol)} m³</span>` : ''}${r.gravelVol > 1 ? ` · <span style="color:#0e7490">砂石换填 ${fmt(r.gravelVol)} m³</span>` : ''}
       </div>
      </div>
     </div>`).join('');

    listEl.querySelectorAll('[data-scb]').forEach(cb => cb.onclick = e => {
      e.stopPropagation();
      if (cb.checked) enabledIds.add(cb.dataset.scb); else enabledIds.delete(cb.dataset.scb);
      recomputeAndRender();
    });
    listEl.querySelectorAll('[data-sedit]').forEach(btn => btn.onclick = e => {
      e.stopPropagation();
      openEditModal(btn.dataset.sedit);
    });
    listEl.querySelectorAll('[data-sid]').forEach(el => el.onclick = () => {
      const id = el.dataset.sid;
      selectedId = id;
      const st = payload.structures.find(x => x.id === id);
      const row = calc.rows.find(x => x.id === id);
      if (st && row && scene) {
        const [E, N] = calc.frame.toEN((st.x0 + st.x1) / 2, (st.y0 + st.y1) / 2);
        scene.focus(E, N, Math.max(55, Math.hypot(st.x1 - st.x0, st.y1 - st.y0) * 2.2));
        showStructCard({ st, row });
      }
      recomputeAndRender();
    });

    $('hud').innerHTML = `<b>建构筑物三维模型（含地下基础与超深换填）</b>　H = ${design.H.toFixed(2)} m · 纵坡 ${pct(design.iL)}<br>
     二次基坑开挖 <b>${fmt(T.pitCut)} m³</b>　C20超深换填 <b style="color:#b45309">${fmt(T.rubbleVol)} m³</b>　新增弃土 ${fmt(T.extraSpoil)} m³<br>
     <span class="ew-note">地下二次造价 ${wan(calc.subTotalCost)} 万元 + 场平造价 ${wan(design.gradingCost)} 万元 = 联动总造价 <b>${wan(design.gradingCost + calc.subTotalCost)} 万元</b>（点击任意建筑或基础查看详情）</span>`;
  }

  function showHoleCard(h) {
    const info = $('info');
    if (!h) { info.hidden = true; return; }
    const nm = Object.fromEntries(UNITS.map(u => [u.key, u.short]));
    info.innerHTML = `<b>钻孔 ${esc(h.id)}</b><br><span class="ew-note">孔口 ${h.z.toFixed(2)} m · 稳定水位 ${esc(h.water || '—')} m</span>
     <table>${h.segs.map(([u, a, b]) => `<tr><td>${nm[u] || esc(u)}</td><td class="n">${a.toFixed(1)}–${b.toFixed(1)} m</td><td class="n">${(h.z - b).toFixed(2)} m</td></tr>`).join('')}</table>`;
    info.hidden = false;
  }

  function showStructCard(hit) {
    const info = $('info');
    if (!hit) { info.hidden = true; return; }
    const { st, row } = hit;
    selectedId = st.id;
    const matchedFiles = (payload?.groups || []).flatMap(g => g.files).filter(f => f.structure_id === st.id || (st.id === 'trans_2' && f.structure_id === 'trans_1') || (st.id === 'fire_pump' && f.structure_id === 'fire_pool'));
    info.innerHTML = `
     <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:6px">
      <b>${esc(st.name)}</b>
      <button type="button" class="ew-link-x" data-close-info>×</button>
     </div>
     <div class="ew-note" style="margin:2px 0 6px">图纸卷册：${esc(st.drawing_ref)}<br>${esc(st.foundation_type)}</div>
     <table>
      <tr><td>平均场平标高 / 原地面</td><td class="n">${row.zPadAvg.toFixed(2)} / ${row.gOrigAvg.toFixed(2)} m</td></tr>
      <tr><td>天然持力层(②粘土)顶标高</td><td class="n">${row.zSoilBAvg.toFixed(2)} m</td></tr>
      <tr><td>设计基底埋深 / 最大挖深</td><td class="n">${row.embedD.toFixed(2)} / <b>${row.maxExcD.toFixed(2)} m</b></td></tr>
      <tr><td>二次开挖合计（回填/土/岩）</td><td class="n"><b>${fmt(row.pitCut)} m³</b> (${fmt(row.reCutFill)}/${fmt(row.clay)}/${fmt(row.w4 + row.w3 + row.w2)})</td></tr>
      ${row.rubbleVol > 0.5 ? `<tr style="color:#b45309;font-weight:600"><td>C20毛石砼换填（最厚 ${row.maxRubbleH.toFixed(2)}m）</td><td class="n">${fmt(row.rubbleVol)} m³</td></tr>` : ''}
      ${row.gravelVol > 0.5 ? `<tr style="color:#0e7490"><td>级配砂石换填垫层</td><td class="n">${fmt(row.gravelVol)} m³</td></tr>` : ''}
      <tr><td>基坑肥槽回填 / 新增弃土</td><td class="n">${fmt(row.pitBackfill)} / ${fmt(row.extraSpoil)} m³</td></tr>
      <tr><td>单项地下工程造价</td><td class="n"><b>${wan(row.cost)} 万元</b></td></tr>
     </table>
     <div style="margin-top:6px;display:flex;gap:6px">
      <button type="button" class="button" style="flex:1;font-size:12px" data-edit-cur="${esc(st.id)}">✎ 编辑参数</button>
      ${matchedFiles.length ? `<button type="button" class="button" style="flex:1.4;font-size:12px" data-open-sfile="${esc(matchedFiles[0].path)}">查看核心图 (${matchedFiles.filter(f => f.tier !== 'aux').length || matchedFiles.length})</button>` : ''}
     </div>`;
    info.hidden = false;
    info.querySelector('[data-close-info]').onclick = () => { info.hidden = true; };
    info.querySelector('[data-edit-cur]').onclick = () => openEditModal(st.id);
    const fb = info.querySelector('[data-open-sfile]');
    if (fb) fb.onclick = () => openPdfModal(fb.dataset.openSfile);
  }

  // ---------- 视图与图层事件绑定
  pane.querySelector('[data-st="visChecks"]').onchange = applyLayerVisibility;
  $('geoOp').oninput = e => scene?.setGeologyOpacity(+e.target.value);
  $('vex').oninput = e => { scene?.setExaggeration(+e.target.value); $('vexVal').textContent = e.target.value + ' 倍'; };
  const updateSec = () => scene?.setSection($('secDir').value, +$('secPos').value, false);
  $('secDir').onchange = updateSec;
  $('secPos').oninput = updateSec;
  $('walkBtn').onclick = () => scene?.walk();

  pane.querySelectorAll('[data-st-preset]').forEach(btn => btn.onclick = () => {
    if (!scene) return;
    pane.querySelectorAll('[data-st-preset]').forEach(b => b.className = b === btn ? 'primary' : 'button');
    const p = btn.dataset.stPreset;
    if (p === 'xray') {
      scene.setView('iso');
      scene.setGeologyOpacity(0.22); $('geoOp').value = 0.22;
      pane.querySelector('[data-sv="ground"]').checked = false;
      pane.querySelector('[data-sv="super"]').checked = true;
      pane.querySelector('[data-sv="sub"]').checked = true;
      pane.querySelector('[data-sv="rubble"]').checked = true;
      applyLayerVisibility();
    } else if (p === 'above') {
      scene.setView('iso');
      scene.setGeologyOpacity(0.95); $('geoOp').value = 0.95;
      pane.querySelector('[data-sv="super"]').checked = true;
      applyLayerVisibility();
    } else if (p === 'under') {
      scene.setView('under');
      scene.setGeologyOpacity(0.15); $('geoOp').value = 0.15;
      pane.querySelector('[data-sv="ground"]').checked = false;
      pane.querySelector('[data-sv="design"]').checked = true;
      applyLayerVisibility();
    }
  });

  $('checkAllBtn').onclick = () => {
    (payload?.structures || []).forEach(s => enabledIds.add(s.id));
    recomputeAndRender();
  };
  $('onlyDeepBtn').onclick = () => {
    if (!calc) return;
    enabledIds = new Set(calc.rows.filter(r => r.rubbleVol > 1 || r.gravelVol > 1 || r.maxExcD >= 2.8).map(r => r.id));
    recomputeAndRender();
  };

  // ---------- 最小必选 PDF 图纸清单弹窗与原图预览（支持展开辅助详图）
  let curPdf = '', curPg = 1, totPg = 1, previewToken = 0;

  function renderPdfSummary() {
    if (!payload) return;
    $('pdfCount').textContent = `（必选 ${payload.total_files || 0} 份）`;
    $('folderLabel').textContent = payload.found
      ? `目录：${payload.folder}（已排除线路/对侧扩建及 ${payload.aux_total || 0} 份单件辅助详图）`
      : payload.excluded_note;
  }

  function renderPdfGroups(initialPath = '') {
    if (!payload) return;
    const showAux = $('showAuxChk').checked;
    $('showAuxLabel').textContent = `显示辅助参考详图（${payload.aux_total || 0} 份，非算量必须）`;
    $('modalFolderNote').textContent = `${payload.folder} · 必选核心图 ${payload.total_files} 份`;
    const box = $('modalGroups');
    box.innerHTML = (payload.groups || []).map(g => {
      const visibleFiles = (g.files || []).filter(f => showAux || f.tier !== 'aux');
      return `
       <div class="ew-pdf-group">
        <div class="ew-pdf-ghead"><b>${esc(g.name)}</b><span>必选 ${g.count} 份${showAux && g.aux_count ? ` + 辅助 ${g.aux_count} 份` : ''}</span></div>
        <div class="ew-note" style="margin-bottom:4px">${esc(g.desc)}</div>
        ${visibleFiles.length ? visibleFiles.map(f => `
         <div class="ew-pdf-row ${f.path === (curPdf || initialPath) ? 'on' : ''}" data-pdf-path="${esc(f.path)}">
          <div><span class="${f.tier === 'aux' ? 'ew-badge-aux' : 'ew-badge-core'}">${f.tier === 'aux' ? '辅助' : '必选'}</span><b>${esc(f.name)}</b></div>
          <div class="ew-note">${esc(f.role)} · ${esc(f.rel_path)}</div>
         </div>`).join('') : '<div class="ew-note">当前项目无此电压等级或未找到对应图纸（属正常）</div>'}
       </div>`;
    }).join('');

    box.querySelectorAll('[data-pdf-path]').forEach(row => row.onclick = () => {
      box.querySelectorAll('[data-pdf-path]').forEach(x => x.classList.toggle('on', x === row));
      previewPdfFile(row.dataset.pdfPath);
    });
  }

  function openPdfModal(initialPath = '') {
    $('pdfModal').hidden = false;
    if (!payload) return;
    // 若所点文件属于辅助图，自动勾选显示辅助图
    if (initialPath) {
      const hit = (payload.groups || []).flatMap(g => g.files).find(f => f.path === initialPath);
      if (hit?.tier === 'aux') $('showAuxChk').checked = true;
    }
    renderPdfGroups(initialPath);
    const target = initialPath || (payload.groups.flatMap(g => g.files.filter(f => f.tier !== 'aux'))[0]?.path || '');
    if (target) previewPdfFile(target);
  }
  $('showAuxChk').onchange = () => renderPdfGroups(curPdf);

  let lastBlobUrl = '';
  function setPreviewImg(blob) {
    if (lastBlobUrl) URL.revokeObjectURL(lastBlobUrl);
    lastBlobUrl = URL.createObjectURL(blob);
    $('previewStage').innerHTML = `<img src="${lastBlobUrl}" alt="施工图预览">`;
  }

  function updatePagerUi() {
    $('prevPgBtn').hidden = totPg <= 1;
    $('nextPgBtn').hidden = totPg <= 1;
    $('prevPgBtn').disabled = curPg <= 1;
    $('nextPgBtn').disabled = curPg >= totPg;
    $('pgLabel').textContent = `第 ${curPg} / ${totPg} 页`;
  }

  async function fetchRenderedPage(filePath, page, side, token) {
    for (;;) {
      if (token !== previewToken) return null;
      const r = await fetch(`/api/earthwork/clean/page?file=${encodeURIComponent(filePath)}&page=${page}&side=${side}`);
      if (r.status === 202) { await new Promise(res => setTimeout(res, 550)); continue; }
      if (!r.ok) {
        const err = await r.json().catch(() => ({}));
        throw Error(err.error || '图纸渲染失败');
      }
      return await r.blob();
    }
  }

  async function resolvePdfPageCount(filePath, token) {
    for (let i = 0; i < 40; i++) {
      if (token !== previewToken) return;
      const r = await fetch(`/api/earthwork/clean/pdfinfo?file=${encodeURIComponent(filePath)}`);
      if (r.status === 202) { await new Promise(res => setTimeout(res, 600)); continue; }
      if (r.ok) {
        const info = await r.json().catch(() => ({}));
        if (token === previewToken && info.pages) {
          totPg = info.pages;
          updatePagerUi();
        }
      }
      return;
    }
  }

  async function previewPdfFile(filePath, page = 1) {
    const my = ++previewToken;
    const sameFile = filePath === curPdf;
    curPdf = filePath; curPg = page;
    if (!sameFile) totPg = Math.max(1, page);
    $('previewTitle').textContent = filePath.split(/[\\/]/).pop();
    updatePagerUi();
    $('previewStage').innerHTML = '<div class="ew-note" style="margin:auto">正在本机渲染图纸预览…</div>';

    if (!sameFile) resolvePdfPageCount(filePath, my).catch(() => {});

    try {
      // earthwork_preview 仅支持 SIDES = (900, 2200)：先快速出 900px 预览，再后台无缝替换为 2200px 高清图
      const fastBlob = await fetchRenderedPage(filePath, curPg, 900, my);
      if (!fastBlob || my !== previewToken) return;
      setPreviewImg(fastBlob);

      const hdBlob = await fetchRenderedPage(filePath, curPg, 2200, my);
      if (hdBlob && my === previewToken) setPreviewImg(hdBlob);
    } catch (e) {
      if (my === previewToken) $('previewStage').innerHTML = `<div class="ew-note" style="margin:auto">${esc(e.message)}</div>`;
    }
  }

  $('openPdfListBtn').onclick = () => openPdfModal();
  $('closeModalBtn').onclick = () => { $('pdfModal').hidden = true; ++previewToken; };
  $('pdfModal').onclick = e => { if (e.target === $('pdfModal')) { $('pdfModal').hidden = true; ++previewToken; } };
  $('prevPgBtn').onclick = () => { if (curPg > 1) previewPdfFile(curPdf, curPg - 1); };
  $('nextPgBtn').onclick = () => { if (curPg < totPg) previewPdfFile(curPdf, curPg + 1); };

  $('pickFolderBtn').onclick = async () => {
    try {
      const res = await api('earthwork/structures/pick_folder', {});
      if (res?.data) {
        payload = res.data;
        enabledIds = new Set((payload.structures || []).map(s => s.id));
        renderPdfSummary();
        recomputeAndRender();
        toast(`已识别 ${payload.total_files} 份必选核心施工图`);
      }
    } catch (e) {
      const typed = prompt(`${e.message}\n\n请输入新项目施工图根目录完整路径：`, payload?.folder || '');
      if (!typed) return;
      try {
        payload = await api('earthwork/structures/scan', { folder: typed });
        enabledIds = new Set((payload.structures || []).map(s => s.id));
        renderPdfSummary();
        recomputeAndRender();
        toast(`已识别 ${payload.total_files} 份必选核心施工图（可继续点“从图纸自动识别”提取新站轮廓）`);
      } catch (err) { toast(err.message); }
    }
  };

  // ---------- 跨项目自动从施工图识别建模 + 建构筑物参数可视化编辑器
  $('autoExtractBtn').onclick = async () => {
    const btn = $('autoExtractBtn');
    const oldTxt = btn.textContent;
    btn.disabled = true; btn.textContent = '正在识别总平与基础图…';
    try {
      const res = await api('earthwork/structures/extract', { folder: payload?.folder || '', use_ocr: true });
      if (res?.data) {
        payload = res.data;
        enabledIds = new Set((payload.structures || []).map(s => s.id));
        renderPdfSummary();
        recomputeAndRender();
        toast(res.report?.summary || `已自动识别 ${payload.structures.length} 项建构筑物`);
      }
    } catch (e) {
      toast(e.message);
    } finally {
      btn.disabled = false; btn.textContent = oldTxt;
    }
  };

  let draftList = [];
  const CAT_OPTS = [
    ['building', '站内建筑物'],
    ['transformer', '主变压器及油坑'],
    ['water_pit', '水池/地下事故油池'],
    ['gantry_110', '110kV/中压构支架区'],
    ['gantry_220', '220kV/高压构支架区'],
    ['capacitor', '电容器/成套大板'],
    ['trench', '户外主干电缆沟'],
  ];
  const MODE_OPTS = [
    ['footings', '独立/杯口基础群'],
    ['raft', '整片筏板/地下箱池'],
    ['pads', '多块设备大板'],
    ['trenches', '条形电缆沟槽'],
  ];

  function treatKeyOf(st) {
    if (st.need_bearing) return 'rubble';
    if ((st.fill_gravel_h || 0) > 0.05) return 'gravel';
    return 'none';
  }

  function renderDraftTable(focusId = '') {
    const tb = $('editTbody');
    if (!draftList.length) {
      tb.innerHTML = `<tr><td colspan="11" class="ew-note" style="text-align:center;padding:18px;color:#64748b">当前暂无建构筑物条目，请点击上方“+ 新增…”按钮添加，或关闭后通过施工图目录自动识别。</td></tr>`;
      return;
    }
    tb.innerHTML = draftList.map((st, idx) => {
      const w = Math.max(0.5, (+st.x1 || 0) - (+st.x0 || 0)).toFixed(1);
      const l = Math.max(0.5, (+st.y1 || 0) - (+st.y0 || 0)).toFixed(1);
      const tKey = treatKeyOf(st);
      return `<tr data-didx="${idx}" class="${st.id === focusId ? 'hl' : ''}">
       <td>
        <input type="text" data-df="name" value="${esc(st.name || '')}" style="width:155px;font-weight:600"><br>
        <input type="text" data-df="drawing_ref" value="${esc(st.drawing_ref || '')}" placeholder="关联图号" style="width:155px;margin-top:3px;font-size:11px;color:#64748b">
       </td>
       <td><select data-df="category">${CAT_OPTS.map(([k, lb]) => `<option value="${k}" ${st.category === k ? 'selected' : ''}>${lb}</option>`).join('')}</select></td>
       <td style="white-space:nowrap"><input type="number" step="0.5" data-df="x0" value="${st.x0}"> ~ <input type="number" step="0.5" data-df="x1" value="${st.x1}"></td>
       <td style="white-space:nowrap"><input type="number" step="0.5" data-df="y0" value="${st.y0}"> ~ <input type="number" step="0.5" data-df="y1" value="${st.y1}"></td>
       <td class="ew-note" data-dim-cell style="white-space:nowrap">${w} × ${l} m</td>
       <td><input type="number" step="0.3" data-df="above_h" value="${st.above_h ?? 4.2}"></td>
       <td><select data-df="sub_mode">${MODE_OPTS.map(([k, lb]) => `<option value="${k}" ${st.sub_mode === k ? 'selected' : ''}>${lb}</option>`).join('')}</select></td>
       <td><input type="number" step="0.1" data-df="embed_d" value="${st.embed_d ?? 1.8}"></td>
       <td><input type="number" step="0.05" data-df="pit_slope" value="${st.pit_slope ?? 0.5}" style="width:48px"></td>
       <td style="white-space:nowrap">
        <select data-df="treat">
         <option value="rubble" ${tKey === 'rubble' ? 'selected' : ''}>超深C20毛石砼换填</option>
         <option value="gravel" ${tKey === 'gravel' ? 'selected' : ''}>级配砂石换填垫层</option>
         <option value="none" ${tKey === 'none' ? 'selected' : ''}>压实填土直承</option>
        </select>
        <input type="number" step="0.2" data-df="fill_gravel_h" value="${st.fill_gravel_h || 1.5}" title="砂石换填厚度(m)" style="width:46px;${tKey === 'gravel' ? '' : 'display:none'}">
       </td>
       <td style="white-space:nowrap">
        <button type="button" class="ew-struct-edit-btn" data-dact="dup">复制</button>
        <button type="button" class="ew-struct-edit-btn" data-dact="del" style="color:#dc2626">删除</button>
       </td>
      </tr>`;
    }).join('');

    tb.querySelectorAll('tr[data-didx]').forEach(tr => {
      const idx = +tr.dataset.didx;
      tr.oninput = e => {
        const f = e.target.dataset.df;
        const st = draftList[idx];
        if (!f || !st) return;
        if (f === 'name' || f === 'drawing_ref' || f === 'category' || f === 'sub_mode') {
          st[f] = e.target.value;
          if (f === 'category' || f === 'sub_mode') st._regen = true;
        } else if (f === 'treat') {
          const v = e.target.value;
          st.need_bearing = v === 'rubble';
          st.fill_gravel_h = v === 'gravel' ? (st.fill_gravel_h > 0 ? st.fill_gravel_h : 1.5) : 0;
          const gInp = tr.querySelector('[data-df="fill_gravel_h"]');
          if (gInp) gInp.style.display = v === 'gravel' ? '' : 'none';
        } else {
          st[f] = parseFloat(e.target.value) || 0;
          if (f === 'x0' || f === 'x1' || f === 'y0' || f === 'y1' || f === 'embed_d') {
            st._regen = true;
            st.foundation_type = '';
          }
          const dc = tr.querySelector('[data-dim-cell]');
          if (dc) dc.textContent = `${Math.max(0.5, st.x1 - st.x0).toFixed(1)} × ${Math.max(0.5, st.y1 - st.y0).toFixed(1)} m`;
        }
      };
      tr.querySelector('[data-dact="dup"]').onclick = () => {
        const copyItem = JSON.parse(JSON.stringify(draftList[idx]));
        copyItem.id = `custom_${Date.now().toString(36)}`;
        copyItem.name = `${copyItem.name}（副本）`;
        copyItem.x0 = +(copyItem.x0 + 6).toFixed(1);
        copyItem.x1 = +(copyItem.x1 + 6).toFixed(1);
        copyItem._regen = true;
        draftList.splice(idx + 1, 0, copyItem);
        renderDraftTable(copyItem.id);
      };
      tr.querySelector('[data-dact="del"]').onclick = () => {
        draftList.splice(idx, 1);
        renderDraftTable();
      };
    });
    const hlRow = tb.querySelector('tr.hl');
    if (hlRow) hlRow.scrollIntoView({ block: 'center' });
  }

  function openEditModal(focusId = '') {
    if (!payload) return;
    draftList = JSON.parse(JSON.stringify(payload.structures || []));
    const sz = payload.station_size || [223.5, 161.0];
    $('stSizeW').value = sz[0];
    $('stSizeL').value = sz[1];
    $('editModal').hidden = false;
    renderDraftTable(focusId);
  }

  pane.querySelectorAll('[data-add-tpl]').forEach(btn => btn.onclick = () => {
    const kind = btn.dataset.addTpl;
    const sw = parseFloat($('stSizeW').value) || 120, sl = parseFloat($('stSizeL').value) || 90;
    const preset = {
      building: { name: '新建配电/综合楼 (2F)', category: 'building', x0: 12, x1: 36, y0: 15, y1: 28, above_h: 8.4, sub_mode: 'footings', embed_d: 2.5, need_bearing: true, pit_slope: 0.5 },
      transformer: { name: '新增主变压器及排油坑', category: 'transformer', x0: 48, x1: 66, y0: 35, y1: 46, above_h: 7.0, sub_mode: 'raft', embed_d: 1.85, need_bearing: true, pit_slope: 0.5 },
      water_pit: { name: '新增消防水池/事故油池', category: 'water_pit', x0: 25, x1: 35, y0: 42, y1: 52, above_h: 0.5, sub_mode: 'raft', embed_d: 3.6, need_bearing: true, pit_slope: 0.65 },
      gantry_110: { name: '新增户外配电构支架基础区', category: 'gantry_110', x0: 40, x1: Math.max(65, sw * 0.75), y0: 55, y1: Math.max(72, sl * 0.8), above_h: 12.0, sub_mode: 'footings', embed_d: 2.5, need_bearing: true, pit_slope: 0.5 },
      trench: { name: '新增户外电缆沟道', category: 'trench', x0: 15, x1: Math.max(50, sw * 0.8), y0: 30, y1: Math.max(45, sl * 0.7), above_h: 0.12, sub_mode: 'trenches', embed_d: 1.25, need_bearing: false, pit_slope: 0.33 },
    }[kind];
    const item = { id: `st_${Date.now().toString(36)}`, drawing_ref: '参数新增', fill_gravel_h: 0, work_w: 0.5, _regen: true, ...preset };
    draftList.push(item);
    renderDraftTable(item.id);
  });

  $('openEditorBtn').onclick = () => openEditModal(selectedId);
  $('closeEditBtn').onclick = () => { $('editModal').hidden = true; };
  $('cancelEditBtn').onclick = () => { $('editModal').hidden = true; };
  $('editModal').onclick = e => { if (e.target === $('editModal')) $('editModal').hidden = true; };

  $('saveEditBtn').onclick = async () => {
    try {
      const stSize = [Math.max(20, parseFloat($('stSizeW').value) || 223.5), Math.max(20, parseFloat($('stSizeL').value) || 161.0)];
      const res = await api('earthwork/structures/save', {
        station_size: stSize,
        structures: draftList,
        source_note: `已应用人工编辑保存的 ${draftList.length} 项建构筑物参数（长宽 ${stSize[0]}×${stSize[1]}m）`,
      });
      if (res?.data) {
        payload = res.data;
        if (!(payload.structures || []).length) { selectedId = ''; $('info').hidden = true; }
        enabledIds = new Set((payload.structures || []).map(s => s.id));
        $('editModal').hidden = true;
        recomputeAndRender();
        host.onChange?.();
        toast((payload.structures || []).length ? '已保存建构筑物参数并实时更新三维地下模型与二次开挖算量' : '已清空建构筑物模型数据');
      }
    } catch (e) { toast(e.message); }
  };

  $('resetStructBtn').onclick = async () => {
    try {
      const res = await api('earthwork/structures/reset', {});
      if (res?.data) {
        payload = res.data;
        selectedId = '';
        $('info').hidden = true;
        enabledIds = new Set((payload.structures || []).map(s => s.id));
        $('editModal').hidden = true;
        recomputeAndRender();
        host.onChange?.();
        toast('已清空当前项目的建构筑物模型数据');
      }
    } catch (e) { toast(e.message); }
  };

  async function loadInitial() {
    try {
      const r = await fetch('/api/earthwork/structures');
      if (!r.ok) throw Error('加载建构筑物参数失败');
      payload = await r.json();
      enabledIds = new Set((payload.structures || []).map(s => s.id));
      renderPdfSummary();
      syncFromGrading();
      host.onChange?.();
    } catch (e) { toast(e.message); }
  }
  const ready = loadInitial();

  return {
    ready,
    syncFromGrading,
    hasCalculated: () => Boolean(calc && calc.rows?.length),
    summaryForSnapshot() {
      if (!calc || !calc.rows?.length) return null;
      const T = calc.totals;
      return {
        pitCut: Math.round(T.pitCut),
        reCutFill: Math.round(T.reCutFill),
        clay: Math.round(T.clay),
        rock: Math.round(T.w4 + T.w3 + T.w2),
        rubbleVol: Math.round(T.rubbleVol),
        gravelVol: Math.round(T.gravelVol),
        pitBackfill: Math.round(T.pitBackfill),
        extraSpoil: Math.round(T.extraSpoil),
        subCost: Math.round(calc.subTotalCost),
      };
    },
    setActive(on) {
      active = on;
      if (on) { ensureScene(); if (calc && !built3d) recomputeAndRender(); }
      scene?.setActive(on);
    },
    dispose() {
      if (built3d) built3d.dispose();
      scene?.dispose();
    },
  };
}
