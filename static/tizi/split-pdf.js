// 右栏同屏 PDF 红框对照、多源证据链及框选取值/离线 OCR 弹窗
(function () {
  const T = window.__TIZI__;
  if (!T) return;
  const { escHtml, METHOD_CN } = T;

  function getCellEvidences(cell) {
    if (!cell) return [];
    if (Array.isArray(cell.evidences) && cell.evidences.length) return cell.evidences;
    const locRel = cell.rel && cell.rel.toLowerCase().endsWith('.pdf') ? cell.rel : (cell.locate_rel || '');
    const locPage = cell.page || cell.locate_page;
    const locBbox = (Array.isArray(cell.bbox) && cell.bbox.length === 4) ? cell.bbox : cell.locate_bbox;
    if (locRel && locPage) {
      return [{ role: '原始出处', file: locRel, page: locPage, bbox: locBbox, raw_text: cell.note || '' }];
    }
    return [];
  }

  function getFoundationLibCount() {
    if (typeof T.tableData?.foundation_lib_count === 'number') return T.tableData.foundation_lib_count;
    const sheets = T.tableData?.sheets || T.statusData?.sheets || [];
    const flib = sheets.find(s => s && s.name === '基础库');
    if (flib && typeof flib.rows === 'number') return flib.rows;
    return 0;
  }

  function resolveSelectedEvidences(sel) {
    if (!sel) return [];
    const own = getCellEvidences(sel.cell);
    if (own.length) return own;
    const sheetName = sel.sheet || T.activeSheet;
    if (sheetName === '基础明细表' && sel.row != null) {
      const rowObj = (T._rowMap && T._rowMap.get(sel.row))
        || (T.tableData?.rows || []).find(r => r && r.row === sel.row);
      const towerCell = rowObj?.cells?.['杆塔号'];
      const fallback = getCellEvidences(towerCell);
      if (fallback.length) {
        return fallback.map(ev => ({
          ...ev,
          role: '杆塔及基础配置明细表 · 整行定位',
        }));
      }
    }
    return [];
  }
  T._resolveSelectedEvidences = resolveSelectedEvidences;

  function evChipLabel(e, i, withDot = false) {
    const num = ['①', '②', '③', '④', '⑤'][i] || String(i + 1);
    const role = String(e.role || '出处').trim();
    const pg = e.page ? `P${e.page}` : '';
    const hasPg = Boolean(pg && new RegExp(`(?:^|\\s|·)${pg}$`).test(role));
    return `${num} ${role}${pg && !hasPg ? `${withDot ? ' · ' : ' '}${pg}` : ''}`;
  }

  T._probeCache = T._probeCache || {};
  T._lastSplitSelSig = '';

  function clamp01(v) {
    return Math.max(0, Math.min(1, Number.isFinite(v) ? v : 0));
  }
  function round1(v) {
    return Math.round(v * 10) / 10;
  }

  /**
   * 统一计算当前渲染图对应的 PDF 视口坐标 [vx0, vy0, vx1, vy1]（兼容整页与裁切聚焦模式）。
   */
  T.effectivePdfViewport = function (pdfSize, clipRect = null) {
    const pw = Math.max(1, Number(pdfSize?.[0]) || 842);
    const ph = Math.max(1, Number(pdfSize?.[1]) || 595);
    if (Array.isArray(clipRect) && clipRect.length === 4) {
      const vx0 = Math.max(0, Math.min(pw, Number(clipRect[0]) || 0));
      const vy0 = Math.max(0, Math.min(ph, Number(clipRect[1]) || 0));
      const vx1 = Math.max(vx0 + 1, Math.min(pw, Number(clipRect[2]) || pw));
      const vy1 = Math.max(vy0 + 1, Math.min(ph, Number(clipRect[3]) || ph));
      return [vx0, vy0, vx1, vy1];
    }
    return [0, 0, pw, ph];
  };

  /**
   * 高 DPI（125%/150%/200%）精确坐标换算：
   * 直接基于 img.getBoundingClientRect() 浮点 CSS 像素归一化至 [0,1]，再线性映射至 PDF 视口点坐标，
   * 完全免疫 window.devicePixelRatio != 1、浏览器缩放与亚像素取整导致的拉框漂移。
   */
  T.calibrateClientBoxToPdf = function (startClient, endClient, imgRect, pdfViewport) {
    const w = Number(imgRect?.width || 0);
    const h = Number(imgRect?.height || 0);
    if (w <= 0 || h <= 0) return null;
    const minCx = Math.min(Number(startClient.x), Number(endClient.x));
    const maxCx = Math.max(Number(startClient.x), Number(endClient.x));
    const minCy = Math.min(Number(startClient.y), Number(endClient.y));
    const maxCy = Math.max(Number(startClient.y), Number(endClient.y));
    const cssW = maxCx - minCx;
    const cssH = maxCy - minCy;
    if (cssW < 4 || cssH < 4) return null;
    const nx0 = clamp01((minCx - Number(imgRect.left || 0)) / w);
    const nx1 = clamp01((maxCx - Number(imgRect.left || 0)) / w);
    const ny0 = clamp01((minCy - Number(imgRect.top || 0)) / h);
    const ny1 = clamp01((maxCy - Number(imgRect.top || 0)) / h);
    const [vx0, vy0, vx1, vy1] = T.effectivePdfViewport(
      [pdfViewport?.[2] || 842, pdfViewport?.[3] || 595],
      Array.isArray(pdfViewport) && pdfViewport.length === 4 ? pdfViewport : null,
    );
    const pdfBbox = [
      round1(vx0 + nx0 * (vx1 - vx0)),
      round1(vy0 + ny0 * (vy1 - vy0)),
      round1(vx0 + nx1 * (vx1 - vx0)),
      round1(vy0 + ny1 * (vy1 - vy0)),
    ];
    return {
      norm: [nx0, ny0, nx1, ny1],
      pdfBbox,
      cssPx: [round1(cssW), round1(cssH)],
      dpr: (typeof window !== 'undefined' && Number(window.devicePixelRatio)) || 1,
    };
  };

  /**
   * 将 PDF 点坐标映射为相对 <img> 的百分比定位，确保缩放或切换 DPR 时红框/选框零漂移。
   */
  T.pdfBboxToPercentStyle = function (pdfBbox, pdfViewport) {
    if (!Array.isArray(pdfBbox) || pdfBbox.length !== 4) return null;
    const [vx0, vy0, vx1, vy1] = T.effectivePdfViewport(
      [pdfViewport?.[2] || 842, pdfViewport?.[3] || 595],
      Array.isArray(pdfViewport) && pdfViewport.length === 4 ? pdfViewport : null,
    );
    const vw = Math.max(1, vx1 - vx0);
    const vh = Math.max(1, vy1 - vy0);
    const nx0 = clamp01((Number(pdfBbox[0]) - vx0) / vw);
    const ny0 = clamp01((Number(pdfBbox[1]) - vy0) / vh);
    const nx1 = clamp01((Number(pdfBbox[2]) - vx0) / vw);
    const ny1 = clamp01((Number(pdfBbox[3]) - vy0) / vh);
    return {
      left: (nx0 * 100).toFixed(4) + '%',
      top: (ny0 * 100).toFixed(4) + '%',
      width: Math.max(0.3, (nx1 - nx0) * 100).toFixed(4) + '%',
      height: Math.max(0.3, (ny1 - ny0) * 100).toFixed(4) + '%',
    };
  };

  function collectAvailablePdfFiles(extraFile = '') {
    const seen = new Set();
    const out = [];
    const pushFile = (rel, name) => {
      const r = String(rel || '').replace(/\\/g, '/').trim();
      if (!r || !r.toLowerCase().endsWith('.pdf') || seen.has(r)) return;
      seen.add(r);
      out.push({ rel: r, name: name || r.split('/').pop() || r });
    };
    if (extraFile) pushFile(extraFile);
    (T.tableData?.source_files || []).forEach(f => pushFile(typeof f === 'string' ? f : f?.rel, f?.name));
    (T.drawFiles || []).forEach(f => pushFile(f?.rel, f?.name));
    (T.statusData?.discover?.files || []).forEach(f => pushFile(f?.rel, f?.name));
    return out;
  }

  async function ensureSplitProbe(rel) {
    if (!rel) return null;
    if (T._probeCache[rel]) return T._probeCache[rel];
    try {
      const p = await T.tiziGet('drawing/probe?path=' + encodeURIComponent(rel));
      T._probeCache[rel] = p;
      return p;
    } catch {
      return null;
    }
  }

  function statusBadgeMeta(cell) {
    const st = typeof T.normalizeCellStatus === 'function' ? T.normalizeCellStatus(cell) : (cell?.status || 'empty');
    if (st === 'conflict') return ['多源冲突 · 必裁', 'bad'];
    if (st === 'ai_pending') return ['✦ AI/OCR待核', 'ai-pend'];
    if (st === 'pending') return ['待人工复核', 'warn'];
    if (st === 'drawing') return ['图纸框选锚定', 'good'];
    if (st === 'manual' || cell?.revised) return ['人工修订锁定', 'basic'];
    return [METHOD_CN[cell?.method] || cell?.method || '确定性提取', 'good'];
  }

  T.splitPdfHTML = function () {
    if (!T.splitPdfMode) return '';
    if (!T.selectedCell || !T.selectedCell.cell) {
      return `<div class="tizi-split-pdf"><div class="tizi-split-pdf-head"><strong>◫ 同屏交互式原图工作台</strong><button type="button" class="button" id="tiziCloseSplitBtn" style="padding:3px 7px;font-size:11.5px">✕</button></div><div class="tizi-split-pdf-stage"><div class="card empty" style="margin:20px"><p>单击左侧任意单元格，此处立即同步聚焦定位对应 PDF 原页红框；支持滚轮缩放、翻页与同屏连续拉框取数。</p></div></div></div>`;
    }
    const { row, column, tower, cell } = T.selectedCell;
    const evs = resolveSelectedEvidences(T.selectedCell);
    const idx = Math.min(T.activeEvIndex, Math.max(0, evs.length - 1));
    const curEv = evs[idx] || null;
    const filesList = collectAvailablePdfFiles(curEv?.file || '');
    const selSig = `${T.activeSheet}::${row}::${column}::${idx}`;
    if (T._lastSplitSelSig !== selSig) {
      T._lastSplitSelSig = selSig;
      T.splitSelBbox = null;
      T.splitRegion = null;
      T.splitPickDraft = '';
      if (curEv && curEv.file && curEv.file.toLowerCase().endsWith('.pdf')) {
        T.splitFileRel = curEv.file;
        T.splitPage = Math.max(0, (Number(curEv.page) || 1) - 1);
      } else if (!T.splitFileRel && filesList.length) {
        T.splitFileRel = filesList[0].rel;
        T.splitPage = 0;
      }
      T.splitZoom = 1;
    }

    const activeRel = T.splitFileRel || curEv?.file || (filesList[0]?.rel || '');
    const cachedProbe = activeRel ? T._probeCache[activeRel] : null;
    const totalPages = cachedProbe?.n_pages || Math.max(1, (T.splitPage || 0) + 1, Number(curEv?.page || 1));
    const pg0 = Math.max(0, Math.min(T.splitPage || 0, totalPages - 1));
    const pgInfo = cachedProbe?.pages?.[pg0];
    if (pgInfo?.size) T.splitPdfSize = pgInfo.size;

    const isSameEvPage = Boolean(curEv && curEv.file === activeRel && Number(curEv.page) === pg0 + 1);
    const hasBbox = Boolean(isSameEvPage && Array.isArray(curEv?.bbox) && curEv.bbox.length === 4);
    const useCrop = Boolean(T.splitFocusCrop && hasBbox && !T.splitBoxMode && Math.abs((T.splitZoom || 1) - 1) < 0.02);

    const sid = encodeURIComponent((typeof state !== 'undefined' && state?.session_id) || '');
    const dpr = Math.max(1, Math.min(2, Number((typeof window !== 'undefined' && window.devicePixelRatio) || 1)));
    let imgHtml = `<div class="card empty" style="margin:20px"><p>当前目录尚无已扫描 PDF 文件，请先完成目录探查。</p></div>`;
    let activeClip = null;
    if (activeRel) {
      const hlParam = hasBbox ? `&highlight=${curEv.bbox.join(',')}` : '';
      let clipParam = '';
      let baseDpi = T.splitBoxMode ? 175 : 155;
      if (useCrop) {
        const [bx0, by0, bx1, by1] = curEv.bbox.map(Number);
        const pw = Number(T.splitPdfSize?.[0]) || 842;
        const ph = Number(T.splitPdfSize?.[1]) || 595;
        const cx0 = Math.max(0, Math.round(bx0 - 220));
        const cy0 = Math.max(0, Math.round(by0 - 110));
        const cx1 = Math.min(Math.round(pw), Math.round(bx1 + 220));
        const cy1 = Math.min(Math.round(ph), Math.round(by1 + 140));
        activeClip = [cx0, cy0, cx1, cy1];
        clipParam = `&clip=${cx0},${cy0},${cx1},${cy1}`;
        baseDpi = 185;
      }
      const dpi = Math.min(240, Math.round(baseDpi * Math.min(1.4, dpr)));
      T.splitViewport = T.effectivePdfViewport(T.splitPdfSize, activeClip);
      const src = `/api/tizi/drawing/page?path=${encodeURIComponent(activeRel)}&page=${pg0}&dpi=${dpi}${hlParam}${clipParam}&sid=${sid}`;
      const zoomPct = Math.round((T.splitZoom || 1) * 100);
      const selStyle = T.splitSelBbox ? T.pdfBboxToPercentStyle(T.splitSelBbox, T.splitViewport) : null;
      const selInlineStyle = selStyle
        ? `style="left:${selStyle.left};top:${selStyle.top};width:${selStyle.width};height:${selStyle.height}"`
        : 'hidden';
      imgHtml = `<div class="tizi-split-paper${T.splitBoxMode ? ' box-mode' : ''}" id="tiziSplitPaper" style="width:${zoomPct}%">
        <img id="tiziSplitImg" src="${src}" alt="原图定位" loading="eager">
        <div class="tizi-draw-sel" id="tiziSplitSelBox" ${selInlineStyle}></div>
      </div>`;
    }

    const fileOptionsHtml = filesList.map(f =>
      `<option value="${escHtml(f.rel)}" ${f.rel === activeRel ? 'selected' : ''}>${escHtml(f.name)}</option>`
    ).join('');

    const cropSegHtml = hasBbox
      ? `<div class="tizi-seg" role="group" aria-label="原图视图"><button type="button" id="tiziSplitCropBtn" aria-pressed="${useCrop}" title="高清裁切聚焦红框">聚焦</button><button type="button" id="tiziSplitFullBtn" aria-pressed="${!useCrop}" title="整页自由缩放与翻页">整页</button></div>`
      : '';
    const chipsHtml = evs.length
      ? `<div class="tizi-ev-chips">${evs.map((e, i) => `<button type="button" class="tizi-ev-chip${i === idx ? ' active' : ''}" data-ev-idx="${i}" title="${escHtml(e.raw_text || e.file)}">${escHtml(evChipLabel(e, i, false))}</button>`).join('')}</div>`
      : '';
    const valStr = cell.revised
      ? `${cell.machine_value ?? cell.old ?? '空'} → ${cell.value ?? '空'}`
      : (cell.value ?? '空');
    const [badgeLbl, badgeCls] = statusBadgeMeta(cell);
    const stText = `${METHOD_CN[cell.method] || cell.method || '—'}${cell.conf != null ? ` (${Math.round(cell.conf * 100)}%)` : ''}`;
    const metaRowHtml = `<div class="tizi-split-meta-row">
      <div class="tizi-split-meta-card accent"><small>${escHtml(tower || `第${row + 1}行`)} · ${escHtml(column)}</small><b>${escHtml(valStr)}</b></div>
      <div class="tizi-split-meta-card"><small>状态 / 取数方式</small><b><span class="badge ${badgeCls}" style="margin-right:4px">${escHtml(badgeLbl)}</span>${escHtml(stText)}</b></div>
    </div>`;
    const traceHtml = cell.formula_trace
      ? `<div class="tizi-formula-bar"><b>推导算式：</b>${escHtml(cell.formula_trace)}</div>`
      : (curEv?.raw_text ? `<div class="tizi-formula-bar"><b>原文切片：</b>${escHtml(curEv.raw_text)}</div>` : '');

    const pickBarHtml = (T.splitBoxMode || T.splitSelBbox) ? `
      <div class="tizi-split-pick-bar" id="tiziSplitPickBar">
        <span class="tizi-split-pick-hint" id="tiziSplitPickHint">${T.splitSelBbox ? `坐标 [${T.splitSelBbox.join(', ')}]` : '按住左键在上方原图拖框取数（Shift+拖动可平移）'}</span>
        <div class="tizi-split-pick-controls">
          <input id="tiziSplitPickInput" value="${escHtml(T.splitPickDraft || '')}" placeholder="拖框自动提取或照图输入数值…">
          <button type="button" class="button" id="tiziSplitOcrBtn" ${T.splitSelBbox ? '' : 'disabled'} title="对无文字层的框选区域调用本机离线 OCR 识字">本机OCR</button>
          <label class="tizi-sc-hitl-chk" title="勾选后写入当前格不收起拉框模式，自动推进定位下一处待复核单元格"><input type="checkbox" id="tiziSplitPinNextChk" ${T.splitPinNext ? 'checked' : ''}> 连填下一格</label>
          <button type="button" class="primary" id="tiziSplitApplyPickBtn">${T.splitPinNext ? '✓ 写入并下一格' : '✓ 写入本格'}</button>
        </div>
      </div>` : '';

    return `
      <div class="tizi-split-pdf" data-active-rel="${escHtml(activeRel)}">
        <div class="tizi-split-pdf-head">
          <select id="tiziSplitFileSel" class="tizi-split-file-sel" aria-label="切换对照施工图分册" title="${escHtml(activeRel)}">${fileOptionsHtml || '<option value="">无PDF</option>'}</select>
          <div class="tizi-split-pg-nav">
            <button type="button" class="tizi-split-icon-btn" id="tiziSplitPrevPg" ${pg0 <= 0 ? 'disabled' : ''} title="上一页">‹</button>
            <span id="tiziSplitPgLbl">P${pg0 + 1}/${totalPages}</span>
            <button type="button" class="tizi-split-icon-btn" id="tiziSplitNextPg" ${pg0 >= totalPages - 1 ? 'disabled' : ''} title="下一页">›</button>
          </div>
          <div class="tizi-split-head-actions">
            ${cropSegHtml}
            <button type="button" class="tizi-split-icon-btn" id="tiziSplitZoomOut" title="缩小">−</button>
            <button type="button" class="tizi-split-icon-btn" id="tiziSplitZoomReset" title="滚轮可自由缩放，点击恢复适宽">${Math.round((T.splitZoom || 1) * 100)}%</button>
            <button type="button" class="tizi-split-icon-btn" id="tiziSplitZoomIn" title="放大">＋</button>
            <button type="button" class="tizi-toggle-btn" id="tiziSplitBoxBtn" aria-pressed="${T.splitBoxMode}" title="直接在同屏原图上拉框提取文字/OCR并连续回填，无需弹全屏大窗">✛ 拉框</button>
            <button type="button" class="button tizi-split-icon-btn" id="tiziSplitPopoutBtn" title="在全屏大窗中查看">⤢</button>
            <button type="button" class="button tizi-split-icon-btn" id="tiziCloseSplitBtn" title="收起同屏对照">✕</button>
          </div>
        </div>
        <div class="tizi-split-pdf-stage" id="tiziSplitStage">${imgHtml}</div>
        ${pickBarHtml}
        <div class="tizi-split-pdf-foot">
          ${chipsHtml}
          ${metaRowHtml}
          ${traceHtml}
          <div class="tizi-ev-actions tizi-split-ev-actions">
            <button type="button" class="primary" id="tiziConfirmCellBtn" title="快捷键 Space">✓ 确认无误 (Space)</button>
            <button type="button" class="button" id="tiziInlineBoxQuickBtn">${T.splitBoxMode ? '退出拉框' : '✛ 同屏拉框取数'}</button>
            <button type="button" class="button" id="tiziFlagPendingBtn" title="快捷键 Esc">标待核 (Esc)</button>
            <button type="button" class="button tizi-ev-ai-btn" id="tiziEvAiRuleBtn" title="使用 AI 对话按规则修改或从原图重提当前单元格/列">✦ AI重提</button>
            ${T.activeSheet === '基础明细表' && column.startsWith('基础型号.') && cell.value ? (() => {
              const flibEmpty = getFoundationLibCount() === 0;
              return `<button type="button" class="button" id="tiziJumpFdnLibBtn" data-fdn-model="${escHtml(cell.value)}"${flibEmpty ? ' data-fdn-manual-entry="1"' : ''}>${flibEmpty ? `在《基础库》手录 ${escHtml(cell.value)} →` : '基础库 →'}</button>`;
            })() : ''}
            ${cell.revised ? `<button type="button" class="button" id="tiziRevertOneBtn">撤销修订</button>` : ''}
            ${T.needsResignExport && T.needsResignExport() && Number(T.statusData?.hitl_review?.p0_count || 0) === 0 ? `<button type="button" class="button tizi-split-back" id="tiziSplitQuickApproveBtn">✓ 签批导出</button>` : ''}
          </div>
        </div>
      </div>`;
  };

  T.evidenceHTML = function () {
    if (!T.selectedCell || !T.selectedCell.cell) {
      return `<div class="card tizi-evidence"><div class="muted" style="font-size:12.5px">单击上方任意单元格，在此查看多源证据链（ProvenanceDAG）、推导算式与坐标；支持「◫ 同屏对照原图」「Space 一键确认」与撤销修订。</div></div>`;
    }
    const { row, column, tower, cell } = T.selectedCell;
    const evs = resolveSelectedEvidences(T.selectedCell);
    const idx = Math.min(T.activeEvIndex, Math.max(0, evs.length - 1));
    const curEv = evs[idx] || null;
    const canLocate = Boolean(curEv && curEv.file && curEv.file.toLowerCase().endsWith('.pdf') && curEv.page);
    const valStr = cell.revised
      ? `${cell.machine_value ?? cell.old ?? '空'} → ${cell.value ?? '空'}`
      : (cell.value ?? '空');
    const chipsHtml = evs.length
      ? `<div class="tizi-ev-chips" style="margin-bottom:8px">${evs.map((e, i) => `<button type="button" class="tizi-ev-chip${i === idx ? ' active' : ''}" data-ev-idx="${i}" title="${escHtml(e.raw_text || e.file)}">${escHtml(evChipLabel(e, i, true))}</button>`).join('')}</div>`
      : '';
    return `
      <div class="card tizi-evidence">
        <div class="card-head" style="margin-bottom:6px">
          <h3>证据链 · ${escHtml(T.activeSheet)} 第 ${row + 1} 行 ${escHtml(tower || '')} / ${escHtml(column)}</h3>
          <span class="badge ${statusBadgeMeta(cell)[1]}">${escHtml(statusBadgeMeta(cell)[0])} · ${escHtml(METHOD_CN[cell.method] || cell.method || '—')}</span>
        </div>
        ${chipsHtml}
        ${cell.formula_trace ? `<div class="tizi-formula-bar" style="margin-bottom:8px"><b>推导算式：</b>${escHtml(cell.formula_trace)}</div>` : ''}
        <div class="tizi-ev-grid">
          <div><small>当前值${cell.revised ? '（机器原值 → 现值）' : ''}</small><strong>${escHtml(valStr)}</strong></div>
          <div><small>当前证据来源</small><strong>${escHtml(curEv?.file || cell.rel || cell.source || '—')}</strong></div>
          <div><small>页码 / 原文切片</small><strong>${curEv?.page ? `第 ${curEv.page} 页` : '—'}${curEv?.raw_text ? ` · ${escHtml(curEv.raw_text.slice(0, 60))}` : ''}</strong></div>
          <div><small>说明 / 置信度</small><strong>${escHtml(cell.note || '—')}${cell.conf != null ? ` (${Math.round(cell.conf * 100)}%)` : ''}</strong></div>
        </div>
        <div class="tizi-ev-actions">
          <button type="button" class="primary" id="tiziConfirmCellBtn" title="快捷键 Space">✓ 确认无误 (Space)</button>
          <button type="button" class="button" id="tiziLocateBtn" ${canLocate ? '' : 'disabled'}>查看原页并高亮</button>
          <button type="button" class="button" id="tiziPickFromDrawBtn">从图纸框选取值</button>
          <button type="button" class="button" id="tiziFlagPendingBtn">标为待复核</button>
          <button type="button" class="button tizi-ev-ai-btn" id="tiziEvAiRuleBtn" title="滑出右侧 AI 修改抽屉，按规则修改或重提当前单元格/列">✦ AI按规则重提</button>
          ${T.activeSheet === '基础明细表' && column.startsWith('基础型号.') && cell.value ? (() => {
            const flibEmpty = getFoundationLibCount() === 0;
            return `<button type="button" class="button" id="tiziJumpFdnLibBtn" data-fdn-model="${escHtml(cell.value)}"${flibEmpty ? ' data-fdn-manual-entry="1"' : ''}>${flibEmpty ? `在《基础库》手录 ${escHtml(cell.value)} →` : `跳转《基础库》查看 ${escHtml(cell.value)} →`}</button>`;
          })() : ''}
          ${cell.revised ? `<button type="button" class="button" id="tiziRevertOneBtn">撤销本格修订</button>` : ''}
          ${T.tiziSummary().status === 'paused_hitl' && Number(T.statusData?.hitl_review?.p0_count || 0) === 0 ? `<button type="button" class="button" id="tiziBackToChatApproveBtn" style="margin-left:auto;border-color:#24745b;color:#1a5e47">← 调好了，回中间确认输出</button>` : ''}
        </div>
      </div>
    `;
  };

  T.bindEvidenceEvents = function (scopeEl) {
    if (!scopeEl) return;
    scopeEl.querySelectorAll('[data-ev-idx]').forEach(b => {
      b.onclick = () => { T.activeEvIndex = Number(b.dataset.evIdx) || 0; T._lastSplitSelSig = ''; T.updateSelectionUI(); };
    });
    scopeEl.querySelector('#tiziSplitCropBtn')?.addEventListener('click', () => {
      T.splitFocusCrop = true;
      T.splitBoxMode = false;
      T.splitZoom = 1;
      T.updateSelectionUI();
    });
    scopeEl.querySelector('#tiziSplitFullBtn')?.addEventListener('click', () => {
      T.splitFocusCrop = false;
      T.updateSelectionUI();
    });
    scopeEl.querySelector('#tiziCloseSplitBtn')?.addEventListener('click', () => { T.splitPdfMode = false; T.renderPane(); });
    scopeEl.querySelector('#tiziSplitPopoutBtn')?.addEventListener('click', () => T.openDrawingDialog(true));

    // 同屏 PDF 文件切换、翻页、缩放与连续拉框回填绑定
    const splitWrap = scopeEl.querySelector('.tizi-split-pdf') || (scopeEl.classList?.contains('tizi-split-pdf') ? scopeEl : null);
    if (splitWrap) {
      const activeRel = splitWrap.dataset.activeRel || T.splitFileRel || '';
      if (activeRel && !T._probeCache[activeRel]) {
        ensureSplitProbe(activeRel).then(p => {
          if (p && T.splitPdfMode) {
            const pgLbl = splitWrap.querySelector('#tiziSplitPgLbl');
            const nextBtn = splitWrap.querySelector('#tiziSplitNextPg');
            if (pgLbl) pgLbl.textContent = `P${(T.splitPage || 0) + 1}/${p.n_pages || 1}`;
            if (nextBtn) nextBtn.disabled = (T.splitPage || 0) >= (p.n_pages || 1) - 1;
            const pgInfo = p.pages?.[T.splitPage || 0];
            if (pgInfo?.size) T.splitPdfSize = pgInfo.size;
          }
        });
      }
      if (!T.drawFiles.length && !(T.statusData?.discover?.files || []).length) {
        T.tiziGet('drawing/list').then(r => {
          if (r?.files?.length) { T.drawFiles = r.files; if (T.splitPdfMode) T.updateSelectionUI(); }
        }).catch(() => {});
      }

      splitWrap.querySelector('#tiziSplitFileSel')?.addEventListener('change', async e => {
        T.splitFileRel = e.target.value;
        T.splitPage = 0;
        T.splitZoom = 1;
        T.splitFocusCrop = false;
        T.splitSelBbox = null;
        await ensureSplitProbe(T.splitFileRel);
        T.updateSelectionUI();
      });
      splitWrap.querySelector('#tiziSplitPrevPg')?.addEventListener('click', () => {
        if ((T.splitPage || 0) > 0) {
          T.splitPage -= 1;
          T.splitFocusCrop = false;
          T.splitSelBbox = null;
          T.updateSelectionUI();
        }
      });
      splitWrap.querySelector('#tiziSplitNextPg')?.addEventListener('click', async () => {
        const p = await ensureSplitProbe(activeRel);
        const maxPg = (p?.n_pages || 999) - 1;
        if ((T.splitPage || 0) < maxPg) {
          T.splitPage = (T.splitPage || 0) + 1;
          T.splitFocusCrop = false;
          T.splitSelBbox = null;
          T.updateSelectionUI();
        }
      });

      const applyInlineZoom = nextZ => {
        const z = Math.max(0.5, Math.min(4.5, nextZ));
        const switchedFromCrop = T.splitFocusCrop;
        T.splitZoom = z;
        T.splitFocusCrop = false;
        if (switchedFromCrop) {
          T.updateSelectionUI();
          return;
        }
        const paper = splitWrap.querySelector('#tiziSplitPaper');
        const lbl = splitWrap.querySelector('#tiziSplitZoomReset');
        if (paper) paper.style.width = `${Math.round(z * 100)}%`;
        if (lbl) lbl.textContent = `${Math.round(z * 100)}%`;
      };
      splitWrap.querySelector('#tiziSplitZoomOut')?.addEventListener('click', () => applyInlineZoom((T.splitZoom || 1) / 1.25));
      splitWrap.querySelector('#tiziSplitZoomIn')?.addEventListener('click', () => applyInlineZoom((T.splitZoom || 1) * 1.25));
      splitWrap.querySelector('#tiziSplitZoomReset')?.addEventListener('click', () => applyInlineZoom(1));

      const toggleInlineBox = async () => {
        T.splitBoxMode = !T.splitBoxMode;
        if (T.splitBoxMode) {
          T.splitFocusCrop = false;
          if (activeRel) await ensureSplitProbe(activeRel);
        } else {
          T.splitSelBbox = null;
          T.splitRegion = null;
        }
        T.updateSelectionUI();
      };
      splitWrap.querySelector('#tiziSplitBoxBtn')?.addEventListener('click', toggleInlineBox);
      splitWrap.querySelector('#tiziInlineBoxQuickBtn')?.addEventListener('click', toggleInlineBox);

      const stage = splitWrap.querySelector('#tiziSplitStage');
      const paper = splitWrap.querySelector('#tiziSplitPaper');
      const img = splitWrap.querySelector('#tiziSplitImg');
      const selBox = splitWrap.querySelector('#tiziSplitSelBox');
      if (stage && paper && img) {
        stage.addEventListener('wheel', e => {
          e.preventDefault();
          const factor = e.deltaY < 0 ? 1.15 : (1 / 1.15);
          applyInlineZoom((T.splitZoom || 1) * factor);
        }, { passive: false });

        let dragMode = '', startClientX = 0, startClientY = 0, lastClientX = 0, lastClientY = 0, sl = 0, st = 0;
        paper.addEventListener('contextmenu', e => e.preventDefault());
        paper.addEventListener('pointerdown', e => {
          const r = img.getBoundingClientRect();
          if (!r.width || !r.height) return;
          if (!T.splitBoxMode || e.button === 1 || e.button === 2 || e.shiftKey) {
            dragMode = 'pan';
            startClientX = e.clientX; startClientY = e.clientY;
            sl = stage.scrollLeft; st = stage.scrollTop;
            paper.classList.add('panning');
            paper.setPointerCapture(e.pointerId);
            return;
          }
          if (e.button !== 0) return;
          dragMode = 'box';
          startClientX = e.clientX; startClientY = e.clientY;
          lastClientX = e.clientX; lastClientY = e.clientY;
          if (selBox) {
            const nx = clamp01((e.clientX - r.left) / r.width) * 100;
            const ny = clamp01((e.clientY - r.top) / r.height) * 100;
            selBox.style.left = nx.toFixed(4) + '%';
            selBox.style.top = ny.toFixed(4) + '%';
            selBox.style.width = '0%';
            selBox.style.height = '0%';
            selBox.hidden = false;
          }
          paper.setPointerCapture(e.pointerId);
        });
        paper.addEventListener('pointermove', e => {
          if (!dragMode) return;
          if (dragMode === 'pan') {
            stage.scrollLeft = sl - (e.clientX - startClientX);
            stage.scrollTop = st - (e.clientY - startClientY);
            return;
          }
          if (!selBox) return;
          lastClientX = e.clientX; lastClientY = e.clientY;
          const r = img.getBoundingClientRect();
          if (!r.width || !r.height) return;
          const nx0 = clamp01((Math.min(startClientX, lastClientX) - r.left) / r.width);
          const nx1 = clamp01((Math.max(startClientX, lastClientX) - r.left) / r.width);
          const ny0 = clamp01((Math.min(startClientY, lastClientY) - r.top) / r.height);
          const ny1 = clamp01((Math.max(startClientY, lastClientY) - r.top) / r.height);
          selBox.style.left = (nx0 * 100).toFixed(4) + '%';
          selBox.style.top = (ny0 * 100).toFixed(4) + '%';
          selBox.style.width = ((nx1 - nx0) * 100).toFixed(4) + '%';
          selBox.style.height = ((ny1 - ny0) * 100).toFixed(4) + '%';
        });
        paper.addEventListener('pointerup', async e => {
          if (!dragMode) return;
          const m = dragMode; dragMode = '';
          paper.classList.remove('panning');
          if (m !== 'box' || !selBox || !activeRel) return;
          const endX = Number.isFinite(e?.clientX) ? e.clientX : lastClientX;
          const endY = Number.isFinite(e?.clientY) ? e.clientY : lastClientY;
          const imgRect = img.getBoundingClientRect();
          const probe = await ensureSplitProbe(activeRel);
          const pdfSz = probe?.pages?.[T.splitPage || 0]?.size || T.splitPdfSize || [842, 595];
          const vp = Array.isArray(T.splitViewport) && T.splitViewport.length === 4
            ? T.splitViewport
            : T.effectivePdfViewport(pdfSz, null);
          const cal = T.calibrateClientBoxToPdf(
            { x: startClientX, y: startClientY },
            { x: endX, y: endY },
            imgRect,
            vp,
          );
          if (!cal) { selBox.hidden = true; return; }
          const [x0, y0, x1, y1] = cal.pdfBbox;
          T.splitSelBbox = cal.pdfBbox;
          const pctStyle = T.pdfBboxToPercentStyle(cal.pdfBbox, vp);
          if (pctStyle) Object.assign(selBox.style, pctStyle);
          try {
            const reg = await T.tiziGet(`drawing/region?path=${encodeURIComponent(activeRel)}&page=${T.splitPage || 0}&x0=${x0}&y0=${y0}&x1=${x1}&y1=${y1}`);
            T.splitRegion = reg;
            const hintEl = splitWrap.querySelector('#tiziSplitPickHint');
            const inpEl = splitWrap.querySelector('#tiziSplitPickInput');
            const ocrBtn = splitWrap.querySelector('#tiziSplitOcrBtn');
            if (ocrBtn) ocrBtn.disabled = false;
            if (!reg.readable) {
              if (hintEl) hintEl.textContent = `矢量无文字层（DPR ${cal.dpr.toFixed(2)} 已校准），可点「本机OCR」或照图输入`;
            } else if (reg.looks_value) {
              T.splitPickDraft = reg.suggested_value || reg.text || '';
              if (inpEl) { inpEl.value = T.splitPickDraft; inpEl.focus(); inpEl.select(); }
              if (hintEl) hintEl.textContent = `框内文字：${reg.text}`;
            } else {
              T.splitPickDraft = reg.text || '';
              if (inpEl) { inpEl.value = T.splitPickDraft; inpEl.focus(); inpEl.select(); }
              if (hintEl) hintEl.textContent = `已提取原文（请核对数值）：${(reg.text || '').slice(0, 28)}`;
            }
          } catch (err) {
            toast(err.message);
          }
        });
      }

      const pickInp = splitWrap.querySelector('#tiziSplitPickInput');
      if (pickInp) {
        pickInp.oninput = () => { T.splitPickDraft = pickInp.value; };
        pickInp.onkeydown = e => {
          if (e.key === 'Enter') { e.preventDefault(); splitWrap.querySelector('#tiziSplitApplyPickBtn')?.click(); }
        };
      }
      splitWrap.querySelector('#tiziSplitPinNextChk')?.addEventListener('change', e => {
        T.splitPinNext = Boolean(e.target.checked);
        const btn = splitWrap.querySelector('#tiziSplitApplyPickBtn');
        if (btn) btn.textContent = T.splitPinNext ? '✓ 写入并下一格' : '✓ 写入本格';
      });
      splitWrap.querySelector('#tiziSplitOcrBtn')?.addEventListener('click', async () => {
        if (!T.splitSelBbox || !activeRel) return toast('请先在上方原图拖框选择区域');
        try {
          toast('正在调用本机离线 OCR 识别框选区域…');
          const res = await T.tiziPost('drawing/ocr', { path: activeRel, page: T.splitPage || 0, bbox: T.splitSelBbox });
          if (!res.available) return toast(res.reason || '本机未检测到可用离线 OCR 引擎');
          if (res.text) {
            const val = (res.lines && res.lines[0]) || res.text;
            T.splitPickDraft = val;
            if (pickInp) { pickInp.value = val; pickInp.focus(); pickInp.select(); }
            const hintEl = splitWrap.querySelector('#tiziSplitPickHint');
            if (hintEl) hintEl.textContent = `[本机OCR候选] ${res.text.slice(0, 42)}`;
            toast('离线 OCR 候选值已带入，核对后按 Enter 即可写入');
          } else {
            toast(res.reason || '框内未识别到文字');
          }
        } catch (err) { toast(err.message); }
      });
      splitWrap.querySelector('#tiziSplitApplyPickBtn')?.addEventListener('click', async () => {
        if (!T.selectedCell) return toast('请先在左侧选中目标单元格');
        const val = (splitWrap.querySelector('#tiziSplitPickInput')?.value ?? T.splitPickDraft).trim();
        if (!val) return toast('请输入或框选要写入的数值');
        const bbox = T.splitRegion?.bbox || T.splitSelBbox || [0, 0, 10, 10];
        try {
          const res = await T.tiziPost('drawing/apply', {
            sheet: T.activeSheet,
            row: T.selectedCell.row,
            column: T.selectedCell.column,
            value: val,
            path: activeRel,
            page: T.splitPage || 0,
            bbox,
            text: T.splitRegion?.text || val,
          });
          if (res.cell) {
            const merged = { ...res.cell.prov, value: res.cell.value, status: res.cell.status, revised: res.cell.revised, old: res.cell.old };
            T.selectedCell.cell = merged;
          }
          T.splitPickDraft = '';
          T.splitSelBbox = null;
          await T.loadStatus(true);
          if (T.splitPinNext && typeof T.jumpNextPending === 'function') {
            await T.jumpNextPending(1);
            toast('✓ 已绑定原图坐标写入，并自动定位至下一待核格');
          } else {
            toast('✓ 已按同屏框选写入单元格并保存坐标溯源');
          }
        } catch (err) { toast(err.message); }
      });
      splitWrap.querySelector('#tiziSplitQuickApproveBtn')?.addEventListener('click', () => {
        if (typeof T.approveAndExportFormal === 'function') T.approveAndExportFormal({ openDelivery: false });
      });
    }

    scopeEl.querySelector('#tiziConfirmCellBtn')?.addEventListener('click', () => {
      if (T.selectedCell) T.saveCellEdit(T.selectedCell.row, T.selectedCell.column, null, null, 'confirm');
    });
    scopeEl.querySelector('#tiziLocateBtn')?.addEventListener('click', () => T.openDrawingDialog(true));
    scopeEl.querySelector('#tiziPickFromDrawBtn')?.addEventListener('click', () => {
      if (!T.splitPdfMode) {
        T.splitPdfMode = true;
        T.splitBoxMode = true;
        T.splitFocusCrop = false;
        T.renderPane();
      } else {
        T.openDrawingDialog(false);
      }
    });
    scopeEl.querySelector('#tiziFlagPendingBtn')?.addEventListener('click', () => {
      if (T.selectedCell) T.saveCellEdit(T.selectedCell.row, T.selectedCell.column, null, 'pending');
    });
    scopeEl.querySelector('#tiziEvAiRuleBtn')?.addEventListener('click', () => {
      if (typeof T.openTableAiBar === 'function') {
        T.openTableAiBar({
          sheet: T.selectedCell?.sheet || T.activeSheet,
          scope: 'cell',
          col: T.selectedCell?.column || '',
          focus: true,
        });
      }
    });
    scopeEl.querySelector('#tiziRevertOneBtn')?.addEventListener('click', () => {
      if (T.selectedCell) T.revertEdits(T.selectedCell.row, T.selectedCell.column);
    });
    scopeEl.querySelector('#tiziJumpFdnLibBtn')?.addEventListener('click', async e => {
      const m = e.currentTarget.dataset.fdnModel || '';
      const isManualEmpty = e.currentTarget.dataset.fdnManualEntry === '1' || getFoundationLibCount() === 0;
      T.activeSheet = '基础库';
      T.tableFilter = 'all';
      T.tablePage = 0;
      T.selectedCell = null;
      if (isManualEmpty) {
        T.tableSearch = '';
        T.flibPrefillModel = m;
        T.editingCellKey = 'flib-slot::0::基础型号';
      } else {
        T.tableSearch = m;
        T.flibPrefillModel = '';
        T.editingCellKey = '';
      }
      await T.loadTable();
      if (isManualEmpty) {
        requestAnimationFrame(() => {
          const inp = T.paneEl?.querySelector('.tizi-flib-empty-edit');
          if (inp) {
            if (m && !inp.value) inp.value = m;
            inp.focus();
            if (typeof inp.select === 'function') inp.select();
          }
        });
      }
    });
    scopeEl.querySelector('#tiziBackToChatApproveBtn')?.addEventListener('click', () => {
      if (typeof togglePanel === 'function') togglePanel(false);
      T.streamHostEl?.scrollIntoView({ behavior: 'smooth', block: 'end' });
    });
  };

  // ---------- 图纸查看与框选弹窗
  function populateDrawSelect(q) {
    const sel = $('tiziDrawingDialog').querySelector('#tiziDrawSelect');
    const low = (q || '').trim().toLowerCase();
    const list = T.drawFiles.filter(f => !low || `${f.name} ${f.rel}`.toLowerCase().includes(low));
    sel.innerHTML = list.map(f => `<option value="${escHtml(f.rel)}">${escHtml(f.name)} (${escHtml(f.rel)})</option>`).join('');
    if (list.some(f => f.rel === T.drawRel)) sel.value = T.drawRel;
  }

  function updateHighlightOverlay() {
    const d = $('tiziDrawingDialog'), hl = d.querySelector('#tiziDrawHl'), selBox = d.querySelector('#tiziDrawSel'), img = d.querySelector('#tiziDrawImg');
    const r = img.getBoundingClientRect();
    if (!T.drawPdfSize[0] || !r.width) { hl.hidden = true; return; }
    const vp = T.effectivePdfViewport(T.drawPdfSize, null);
    if (T.drawHighlight) {
      const st = T.pdfBboxToPercentStyle(T.drawHighlight, vp);
      if (st) Object.assign(hl.style, st);
      hl.hidden = false;
    } else {
      hl.hidden = true;
    }
    if (T.drawSelBbox) {
      const st = T.pdfBboxToPercentStyle(T.drawSelBbox, vp);
      if (st) Object.assign(selBox.style, st);
      selBox.hidden = false;
    }
  }

  function applyDrawingZoom(nextZoom, anchorX = null, anchorY = null) {
    const d = $('tiziDrawingDialog'), stage = d.querySelector('#tiziDrawStage'), img = d.querySelector('#tiziDrawImg');
    if (!T.drawNaturalW) return;
    const dpr = Math.max(1, Math.min(2, Number((typeof window !== 'undefined' && window.devicePixelRatio) || 1)));
    const baseW = T.drawNaturalW / dpr;
    const baseH = T.drawNaturalH / dpr;
    const oldZoom = T.drawZoom;
    T.drawZoom = Math.max(0.12, Math.min(6, nextZoom));
    img.style.width = (baseW * T.drawZoom).toFixed(2) + 'px';
    img.style.height = (baseH * T.drawZoom).toFixed(2) + 'px';
    d.querySelector('#tiziDrawZoomLbl').textContent = Math.round(T.drawZoom * 100) + '%';
    if (anchorX != null && anchorY != null && oldZoom) {
      const ratio = T.drawZoom / oldZoom;
      stage.scrollLeft = (stage.scrollLeft + anchorX) * ratio - anchorX;
      stage.scrollTop = (stage.scrollTop + anchorY) * ratio - anchorY;
    }
    updateHighlightOverlay();
  }

  function fitDrawingWidth() {
    const stage = $('tiziDrawingDialog').querySelector('#tiziDrawStage');
    const avail = Math.max(300, stage.clientWidth - 48);
    const dpr = Math.max(1, Math.min(2, Number((typeof window !== 'undefined' && window.devicePixelRatio) || 1)));
    const baseW = T.drawNaturalW ? (T.drawNaturalW / dpr) : 0;
    applyDrawingZoom(baseW ? avail / baseW : 1);
  }

  function focusHighlightBox() {
    const d = $('tiziDrawingDialog'), stage = d.querySelector('#tiziDrawStage'), img = d.querySelector('#tiziDrawImg');
    if (!T.drawHighlight || !T.drawNaturalW) return;
    const dpr = Math.max(1, Math.min(2, Number((typeof window !== 'undefined' && window.devicePixelRatio) || 1)));
    const baseW = T.drawNaturalW / dpr;
    const [x0, y0, x1, y1] = T.drawHighlight;
    const bw = Math.max(20, x1 - x0);
    const targetZoom = Math.min(2.4, Math.max(T.drawZoom, (stage.clientWidth * 0.42) / (bw / T.drawPdfSize[0] * baseW)));
    applyDrawingZoom(targetZoom);
    const r = img.getBoundingClientRect();
    const cx = ((x0 + x1) / 2 / T.drawPdfSize[0]) * r.width + 20;
    const cy = ((y0 + y1) / 2 / T.drawPdfSize[1]) * r.height + 20;
    stage.scrollLeft = Math.max(0, cx - stage.clientWidth / 2);
    stage.scrollTop = Math.max(0, cy - stage.clientHeight / 2);
  }

  async function renderDrawingPageImg(focusHighlight = false) {
    const d = $('tiziDrawingDialog');
    const pgInfo = T.drawProbe?.pages?.[T.drawPage];
    T.drawPdfSize = pgInfo?.size || [842, 595];
    d.querySelector('#tiziDrawPageLabel').textContent = `${T.drawPage + 1} / ${T.drawProbe?.n_pages || 1}`;
    d.querySelector('#tiziDrawPrev').disabled = T.drawPage <= 0;
    d.querySelector('#tiziDrawNext').disabled = T.drawPage >= (T.drawProbe?.n_pages || 1) - 1;
    d.querySelector('#tiziDrawCapTag').textContent = pgInfo?.hint || T.drawProbe?.summary || '';

    const img = d.querySelector('#tiziDrawImg');
    T.drawImgLoading = true;
    const sid = encodeURIComponent(state?.session_id || '');
    const url = `/api/tizi/drawing/page?path=${encodeURIComponent(T.drawRel)}&page=${T.drawPage}&dpi=170&sid=${sid}`;
    await new Promise((resolve, reject) => {
      img.onload = () => { T.drawNaturalW = img.naturalWidth; T.drawNaturalH = img.naturalHeight; T.drawImgLoading = false; resolve(); };
      img.onerror = () => { T.drawImgLoading = false; reject(Error('图纸页面渲染失败')); };
      img.src = url;
    });
    T.drawSelBbox = null;
    d.querySelector('#tiziDrawSel').hidden = true;
    fitDrawingWidth();
    if (focusHighlight && T.drawHighlight) {
      updateHighlightOverlay();
      focusHighlightBox();
    } else {
      d.querySelector('#tiziDrawHl').hidden = true;
    }
  }

  async function loadDrawingFile(rel, page = 0, focusHighlight = false) {
    T.drawRel = rel;
    T.drawPage = page;
    try {
      T.drawProbe = await T.tiziGet('drawing/probe?path=' + encodeURIComponent(rel));
      if (T.drawPage >= T.drawProbe.n_pages) T.drawPage = 0;
      await renderDrawingPageImg(focusHighlight);
    } catch (e) { toast(e.message); }
  }

  T.bindDrawingDialogEvents = function (d) {
    const sel = d.querySelector('#tiziDrawSelect');
    const stage = d.querySelector('#tiziDrawStage');
    const paper = d.querySelector('#tiziDrawPaper');
    const img = d.querySelector('#tiziDrawImg');
    const selBox = d.querySelector('#tiziDrawSel');

    sel.onchange = () => { T.drawHighlight = null; loadDrawingFile(sel.value, 0, false); };
    d.querySelector('#tiziDrawFileSearch').oninput = e => populateDrawSelect(e.target.value);
    d.querySelector('#tiziDrawPrev').onclick = () => { if (T.drawPage > 0) { T.drawHighlight = null; T.drawPage -= 1; renderDrawingPageImg(false); } };
    d.querySelector('#tiziDrawNext').onclick = () => { if (T.drawPage < (T.drawProbe?.n_pages || 1) - 1) { T.drawHighlight = null; T.drawPage += 1; renderDrawingPageImg(false); } };
    d.querySelector('#tiziDrawOut').onclick = () => applyDrawingZoom(T.drawZoom / 1.25);
    d.querySelector('#tiziDrawIn').onclick = () => applyDrawingZoom(T.drawZoom * 1.25);
    d.querySelector('#tiziDrawFit').onclick = fitDrawingWidth;
    d.querySelector('#tiziDraw100').onclick = () => applyDrawingZoom(1);

    stage.addEventListener('wheel', e => {
      e.preventDefault();
      const r = stage.getBoundingClientRect();
      applyDrawingZoom(T.drawZoom * (e.deltaY < 0 ? 1.15 : 1 / 1.15), e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });

    let mode = '', startX = 0, startY = 0, lastX = 0, lastY = 0, scrollL = 0, scrollT = 0;
    paper.addEventListener('contextmenu', e => e.preventDefault());
    paper.addEventListener('pointerdown', e => {
      const r = img.getBoundingClientRect();
      if (T.drawImgLoading || !r.width || !r.height) return;
      if (e.button === 1 || e.button === 2 || e.shiftKey) {
        mode = 'pan'; startX = e.clientX; startY = e.clientY;
        scrollL = stage.scrollLeft; scrollT = stage.scrollTop;
        paper.classList.add('panning');
        paper.setPointerCapture(e.pointerId);
        return;
      }
      if (e.button !== 0) return;
      mode = 'select';
      startX = e.clientX; startY = e.clientY;
      lastX = e.clientX; lastY = e.clientY;
      const nx = clamp01((e.clientX - r.left) / r.width) * 100;
      const ny = clamp01((e.clientY - r.top) / r.height) * 100;
      selBox.style.left = nx.toFixed(4) + '%';
      selBox.style.top = ny.toFixed(4) + '%';
      selBox.style.width = '0%';
      selBox.style.height = '0%';
      selBox.hidden = false;
      paper.setPointerCapture(e.pointerId);
    });
    paper.addEventListener('pointermove', e => {
      if (!mode) return;
      if (mode === 'pan') {
        stage.scrollLeft = scrollL - (e.clientX - startX);
        stage.scrollTop = scrollT - (e.clientY - startY);
        return;
      }
      lastX = e.clientX; lastY = e.clientY;
      const r = img.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const nx0 = clamp01((Math.min(startX, lastX) - r.left) / r.width);
      const nx1 = clamp01((Math.max(startX, lastX) - r.left) / r.width);
      const ny0 = clamp01((Math.min(startY, lastY) - r.top) / r.height);
      const ny1 = clamp01((Math.max(startY, lastY) - r.top) / r.height);
      selBox.style.left = (nx0 * 100).toFixed(4) + '%';
      selBox.style.top = (ny0 * 100).toFixed(4) + '%';
      selBox.style.width = ((nx1 - nx0) * 100).toFixed(4) + '%';
      selBox.style.height = ((ny1 - ny0) * 100).toFixed(4) + '%';
    });
    paper.addEventListener('pointerup', async e => {
      if (!mode) return;
      const curMode = mode; mode = '';
      paper.classList.remove('panning');
      if (curMode !== 'select') return;
      const endX = Number.isFinite(e?.clientX) ? e.clientX : lastX;
      const endY = Number.isFinite(e?.clientY) ? e.clientY : lastY;
      const r = img.getBoundingClientRect();
      const vp = T.effectivePdfViewport(T.drawPdfSize, null);
      const cal = T.calibrateClientBoxToPdf({ x: startX, y: startY }, { x: endX, y: endY }, r, vp);
      if (!cal) { selBox.hidden = true; return; }
      const [x0, y0, x1, y1] = cal.pdfBbox;
      T.drawSelBbox = cal.pdfBbox;
      const pctStyle = T.pdfBboxToPercentStyle(cal.pdfBbox, vp);
      if (pctStyle) Object.assign(selBox.style, pctStyle);
      try {
        T.drawRegion = await T.tiziGet(`drawing/region?path=${encodeURIComponent(T.drawRel)}&page=${T.drawPage}&x0=${x0}&y0=${y0}&x1=${x1}&y1=${y1}`);
        d.querySelector('#tiziDrawBbox').textContent = `PDF bbox: [${x0}, ${y0}, ${x1}, ${y1}] (DPR ${cal.dpr.toFixed(2)})`;
        if (!T.drawRegion.readable) {
          d.querySelector('#tiziDrawText').textContent = '无文字层（矢量路径），请照图人工录入';
        } else if (T.drawRegion.looks_value) {
          d.querySelector('#tiziDrawText').textContent = T.drawRegion.text;
          d.querySelector('#tiziDrawValue').value = T.drawRegion.suggested_value;
        } else {
          d.querySelector('#tiziDrawText').textContent = `框内文字非数值（${T.drawRegion.text.slice(0, 24)}），请照图录入`;
        }
        d.querySelector('#tiziDrawApply').disabled = !T.drawTarget;
        const ocrBtn = d.querySelector('#tiziDrawOcrBtn');
        if (ocrBtn) ocrBtn.disabled = false;
      } catch (err) { toast(err.message); }
    });

    d.querySelector('#tiziDrawOcrBtn')?.addEventListener('click', async () => {
      if (!T.drawSelBbox || !T.drawRel) return toast('请先在图纸上拖框选择区域。');
      try {
        toast('正在调用本机离线 OCR 识别框选区域…');
        const res = await T.tiziPost('drawing/ocr', { path: T.drawRel, page: T.drawPage, bbox: T.drawSelBbox });
        if (!res.available) {
          toast(res.reason || '本机未检测到可用离线 OCR 引擎');
          return;
        }
        if (res.text) {
          d.querySelector('#tiziDrawText').textContent = `[离线OCR] ${res.text.slice(0, 60)}`;
          d.querySelector('#tiziDrawValue').value = (res.lines && res.lines[0]) || res.text;
          toast('离线 OCR 已填入候选值，请人工核对后再点击「写入这一格」');
        } else {
          toast(res.reason || '离线 OCR 未识别到文字');
        }
      } catch (err) { toast(err.message); }
    });

    const ocrBtnEl = d.querySelector('#tiziDrawOcrBtn');
    if (ocrBtnEl && !d.querySelector('#tiziDrawPinChk')) {
      const pinLbl = document.createElement('label');
      pinLbl.className = 'tizi-sc-hitl-chk';
      pinLbl.style.marginRight = '6px';
      pinLbl.title = '开启后写入单元格不关闭看图弹窗，并自动将目标格推进至下一处待复核单元格';
      pinLbl.innerHTML = `<input type="checkbox" id="tiziDrawPinChk" ${T.dialogPinMode !== false ? 'checked' : ''}> 钉住连填下一格`;
      ocrBtnEl.parentElement.insertBefore(pinLbl, ocrBtnEl);
      pinLbl.querySelector('#tiziDrawPinChk').onchange = e => {
        T.dialogPinMode = Boolean(e.target.checked);
        const appBtn = d.querySelector('#tiziDrawApply');
        if (appBtn) appBtn.textContent = T.dialogPinMode ? '写入并跳下一格' : '写入这一格';
      };
      const appBtn = d.querySelector('#tiziDrawApply');
      if (appBtn && T.dialogPinMode !== false) appBtn.textContent = '写入并跳下一格';
    }

    d.querySelector('#tiziDrawApply').onclick = async () => {
      if (!T.drawTarget || !T.drawRegion) return;
      const val = d.querySelector('#tiziDrawValue').value.trim();
      if (!val) return toast('请先填写确认后的数值。');
      try {
        const res = await T.tiziPost('drawing/apply', {
          sheet: T.activeSheet,
          row: T.drawTarget.row,
          column: T.drawTarget.column,
          value: val,
          path: T.drawRel,
          page: T.drawPage,
          bbox: T.drawRegion.bbox,
          text: T.drawRegion.text || '',
        });
        if (res.cell) {
          T.selectedCell = {
            sheet: T.activeSheet, row: T.drawTarget.row, column: T.drawTarget.column,
            tower: res.cell.tower,
            cell: { ...res.cell.prov, value: res.cell.value, status: res.cell.status, revised: res.cell.revised, old: res.cell.old },
          };
        }
        await T.loadStatus(true);
        if (T.dialogPinMode !== false) {
          if (typeof T.jumpNextPending === 'function') await T.jumpNextPending(1);
          T.drawTarget = T.selectedCell ? { row: T.selectedCell.row, column: T.selectedCell.column, tower: T.selectedCell.tower } : null;
          d.querySelector('#tiziDrawTargetTag').textContent = T.drawTarget
            ? `目标格：第 ${T.drawTarget.row + 1} 行 · ${T.drawTarget.tower || ''} · ${T.drawTarget.column}`
            : '已全部核清';
          d.querySelector('#tiziDrawValue').value = '';
          d.querySelector('#tiziDrawSel').hidden = true;
          d.querySelector('#tiziDrawApply').disabled = true;
          toast('✓ 已写入并保留当前原图视口，目标已推进至下一待核格');
        } else {
          d.close();
          toast('已按图纸框选写入单元格并保存坐标溯源');
        }
      } catch (err) { toast(err.message); }
    };
  };

  T.openDrawingDialog = async function (locateMode = false, explicitRel = '') {
    try {
      const res = await T.tiziGet('drawing/list');
      T.drawFiles = res.files || [];
      if (!T.drawFiles.length) return toast('当前施工图目录下没有 PDF 文件。');
      T.drawTarget = T.selectedCell ? { row: T.selectedCell.row, column: T.selectedCell.column, tower: T.selectedCell.tower } : null;
      T.drawHighlight = null;
      T.drawSelBbox = null;
      T.drawRegion = null;

      let targetRel = explicitRel || '';
      let targetPage = 0;
      const sc = T.selectedCell?.cell;
      const evs = resolveSelectedEvidences(T.selectedCell);
      const curEv = evs[Math.min(T.activeEvIndex, Math.max(0, evs.length - 1))] || null;
      const scRel = curEv?.file || ((sc?.rel && sc.rel.toLowerCase().endsWith('.pdf')) ? sc.rel : (sc?.locate_rel || ''));
      const scPage = curEv?.page || sc?.page || sc?.locate_page || 1;
      const scBbox = (Array.isArray(curEv?.bbox) && curEv.bbox.length === 4)
        ? curEv.bbox
        : ((Array.isArray(sc?.bbox) && sc.bbox.length === 4) ? sc.bbox : sc?.locate_bbox);
      if (locateMode && scRel) {
        targetRel = scRel;
        targetPage = Math.max(0, Number(scPage) - 1);
        T.drawHighlight = scBbox || null;
      } else if (!targetRel && scRel && T.drawFiles.some(f => f.rel === scRel)) {
        targetRel = scRel;
        targetPage = Math.max(0, Number(scPage) - 1);
      }
      if (!targetRel || !T.drawFiles.some(f => f.rel === targetRel)) targetRel = T.drawFiles[0].rel;

      const d = $('tiziDrawingDialog');
      d.querySelector('#tiziDrawTargetTag').textContent = T.drawTarget
        ? `目标格：第 ${T.drawTarget.row + 1} 行 · ${T.drawTarget.tower || ''} · ${T.drawTarget.column}`
        : '只读看图（先在明细表选一格即可写入）';
      d.querySelector('#tiziDrawFileSearch').value = '';
      populateDrawSelect('');
      T.drawRel = targetRel;
      T.drawPage = targetPage;
      d.querySelector('#tiziDrawSelect').value = T.drawRel;
      d.querySelector('#tiziDrawText').textContent = '在图上按住左键拖框选择数值';
      d.querySelector('#tiziDrawValue').value = '';
      d.querySelector('#tiziDrawBbox').textContent = '';
      d.querySelector('#tiziDrawApply').disabled = true;
      d.querySelector('#tiziDrawSel').hidden = true;
      d.showModal();
      await loadDrawingFile(T.drawRel, T.drawPage, Boolean(T.drawHighlight));
    } catch (e) { toast(e.message); }
  };
})();
