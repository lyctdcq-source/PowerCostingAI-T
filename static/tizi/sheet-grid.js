// 右栏 9 表网格、基本信息表单、资料与探查 / 校验与导出 Inspector 及字段配对弹窗
(function () {
  const T = window.__TIZI__;
  if (!T) return;
  const { escHtml, STEP_META, KIND_CN, MAP_STATE_CN } = T;

  /** 工具栏按钮：统一 14px 线型图标 + 文案 */
  function tiziBtnContent(icon, text) {
    return `<span class="tizi-btn-icon" data-icon="${icon}" aria-hidden="true"></span><span class="tizi-btn-label">${escHtml(text)}</span>`;
  }
  function paintTiziToolbarIcons(root) {
    if (!root || typeof window.appIcon !== 'function') return;
    root.querySelectorAll('.tizi-btn-icon[data-icon]').forEach(el => {
      el.replaceChildren(window.appIcon(el.dataset.icon));
    });
  }

  /** 图例浮层改用 fixed，避免表格外层 overflow:hidden 裁切左侧 */
  function bindLegendPopover(paneEl) {
    const wrap = paneEl?.querySelector('.tizi-legend-wrap');
    const pop = wrap?.querySelector('.tizi-legend-pop');
    if (!wrap || !pop || wrap.dataset.legendBound) return;
    wrap.dataset.legendBound = '1';
    const place = () => {
      const shown = wrap.matches(':hover') || wrap.contains(document.activeElement);
      if (!shown) return;
      const r = wrap.getBoundingClientRect();
      const w = Math.min(270, window.innerWidth - 16);
      const left = Math.max(8, Math.min(r.right - w, window.innerWidth - w - 8));
      pop.style.width = `${w}px`;
      pop.style.left = `${left}px`;
      let top = r.bottom + 6;
      const h = pop.offsetHeight || 220;
      if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 6);
      pop.style.top = `${top}px`;
    };
    wrap.addEventListener('mouseenter', () => requestAnimationFrame(place));
    wrap.addEventListener('focusin', () => requestAnimationFrame(place));
    paneEl.addEventListener('scroll', place, true);
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
  }

  function discoverHTML() {
    const tz = T.tiziSummary(), disc = T.statusData?.discover || {}, srcInfo = T.statusData?.src_info || [];
    const doneSet = new Set(tz.steps_done || []);
    const running = T.isRunning();
    const counts = disc.counts || {};
    const nonExtract = (counts.drawing || 0) + (counts.scan || 0) + (counts.other || 0);
    const folderVal = tz.folder || T.folderInputDraft || '';

    const workflow = `<div class="tizi-workflow" aria-label="解析步骤进度">${STEP_META.map((s, i) => {
      const isCur = running && tz.step === s.id;
      const isDone = doneSet.has(s.id);
      return `<span class="tizi-step ${isCur ? 'current' : isDone ? 'done' : ''}"><em>${isDone && !isCur ? '✓' : i + 1}</em>${s.name}</span>`;
    }).join('')}</div>`;

    const filesRows = (disc.files || []).slice(0, 80).map(f => {
      const kindCls = f.kind === 'table' ? 'good' : (f.kind === 'doc' ? 'basic' : 'warn');
      return `<tr>
        <td title="${escHtml(f.rel)}">${escHtml(f.name || f.rel)}</td>
        <td><span class="badge ${kindCls}">${escHtml(KIND_CN[f.kind] || f.kind || '—')}</span></td>
        <td>${f.pages ?? '—'}</td>
        <td>${f.words_pg != null ? Math.round(f.words_pg) : '—'}</td>
        <td>${f.cols || '—'}</td>
        <td title="${escHtml((f.evidence || []).join('；'))}">${escHtml((f.evidence || []).join('；').slice(0, 48) || '—')}</td>
      </tr>`;
    }).join('');

    const carrierRows = srcInfo.map(s => {
      const cls = s.carrier === 'T2' ? 'good' : (s.skipped || s.error ? 'bad' : 'warn');
      return `<tr>
        <td>${escHtml(s.name)}</td>
        <td><span class="badge ${cls}">${escHtml(s.carrier || '失败')}</span></td>
        <td>${s.pages ?? '—'}</td>
        <td>${s.chars_pg != null ? Math.round(s.chars_pg) : '—'}</td>
        <td>${s.draws_pg != null ? Math.round(s.draws_pg) : '—'}</td>
        <td>${escHtml(s.pipeline || s.reason || s.error || '—')}</td>
      </tr>`;
    }).join('');

    const artifacts = Object.values(T.statusData?.artifacts || {});
    const artBlocks = artifacts.map(a => {
      const mStr = (a.metrics || []).map(m => `${m.k}: ${m.v}`).join(' · ');
      let body = '';
      if (a.kind === 'table' && a.columns) {
        body = `<div class="tizi-art-table"><table><thead><tr>${a.columns.map(c => `<th>${escHtml(c)}</th>`).join('')}</tr></thead><tbody>${(a.rows || []).slice(0, 15).map(r => `<tr>${r.map(c => `<td>${escHtml(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
      } else if (a.items) {
        body = `<ul>${a.items.map(it => `<li><b>${escHtml(it.name)}</b>：${escHtml(it.desc)}</li>`).join('')}</ul>`;
      }
      return `<details class="skill-source"><summary>${escHtml(a.title)} <small>${escHtml(mStr)}</small></summary>${body}${a.note ? `<p class="hint">${escHtml(a.note)}</p>` : ''}</details>`;
    }).join('');

    return `
      <div class="card">
        <div class="card-head">
          <h3>施工图工作空间概览</h3>
          <span class="tag">${tz.status === 'paused_hitl' ? '待审核签批' : 'T2 离线确定性 + 离线OCR + 模型待核'}</span>
        </div>
        <div style="font-size:13px"><b>当前目录：</b><code>${escHtml(folderVal || '尚未绑定施工图目录')}</code></div>
        <p class="hint" style="margin:6px 0 8px">支持无在线 API Key 纯本机确定性解析直通；已清除跨工程硬编码基准，独立校验基准均实时取自本工程《设备材料清册》与《设计说明书》。</p>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <button type="button" class="${folderVal ? 'button' : 'primary'}" id="tiziPickFolderDiscoverBtn">${folderVal ? '切换施工图目录' : '选择施工图目录'}</button>
          ${folderVal ? `<button type="button" class="primary" id="tiziStartExtractDiscoverBtn" ${running ? 'disabled' : ''}>${running ? '正在解析中…' : (T.hasRows() ? '↻ 重新扫描解析' : '▶ 开始提资解析')}</button>` : ''}
          <button type="button" class="button" id="tiziOpenOnboardDiscoverBtn" title="三步完成单项工程拆分、定额省份、分册角色改绑与设计院版式模板复用">🧭 新工程冷启动向导</button>
          <button type="button" class="button" id="tiziRelationsDiscoverBtn">提资关系与 AI 查找</button>
        </div>
        ${(folderVal && !T.hasRows() && !T.onboardingBannerDismissed) ? `<div class="notice info" style="margin-top:8px;font-size:12px;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap"><span><b>首次接入该工程目录：</b>推荐先打开「新工程冷启动向导」核对单项工程分卷、定额省份与分册角色（3 分钟零 YAML 配置，可一键复用设计院版式模板）。</span><div style="display:flex;gap:6px"><button type="button" class="primary" id="tiziAutoOnboardBtn" style="font-size:11.5px;padding:3px 10px">🧭 启动三步向导 →</button><button type="button" class="button" id="tiziDismissOnboardBannerBtn" style="font-size:11.5px;padding:3px 8px">稍后</button></div></div>` : ''}
        ${tz.error ? `<div class="error" style="margin-top:8px">${escHtml(tz.error)}</div>` : ''}
        ${workflow}
      </div>

      ${typeof T.buildSemanticMapCardHtml === 'function' ? T.buildSemanticMapCardHtml('full') : ''}

      ${(disc.scanned || srcInfo.length) ? `
      <div class="tizi-metrics">
        <div class="tizi-metric"><label>扫描 PDF 总数</label><strong>${disc.scanned || srcInfo.length}</strong><small>${disc.duplicates ? `已去重 ${disc.duplicates} 份副本` : '已完成目录扫描'}</small></div>
        <div class="tizi-metric"><label>表格类（T2 可提）</label><strong class="good">${counts.table || srcInfo.filter(s => s.carrier === 'T2').length}</strong><small>列边界 + 行聚类</small></div>
        <div class="tizi-metric"><label>矢量 / 扫描件</label><strong class="${nonExtract ? 'warn' : ''}">${nonExtract}</strong><small>OCR/视觉候选强制标待核</small></div>
        <div class="tizi-metric"><label>主数据源</label><strong style="font-size:15px">${escHtml((disc.primary || '').split(/[\\/]/).pop() || '配置主表')}</strong><small title="${escHtml(disc.primary || '')}">${escHtml(disc.primary || '按模板配置')}</small></div>
      </div>

      ${carrierRows ? `<div class="card table-card"><div class="card-head"><h3>载体判定矩阵</h3><span>T2 确定性直提 · 扫描/转曲页候选强制标 AI待核</span></div><div class="table-scroll"><table><thead><tr><th>文件</th><th>载体</th><th>页数</th><th>字/页</th><th>图/页</th><th>采用管线 / 说明</th></tr></thead><tbody>${carrierRows}</tbody></table></div></div>` : ''}

      ${filesRows ? `<div class="card table-card"><div class="card-head"><h3>目录文件归类</h3><span>共 ${disc.scanned} 份 PDF（按版式特征与设计阶段判定）</span></div><div class="table-scroll"><table><thead><tr><th>文件</th><th>归类</th><th>页数</th><th>词/页</th><th>列数</th><th>判定依据</th></tr></thead><tbody>${filesRows}</tbody></table></div></div>` : ''}

      <div class="card">
        <details>
          <summary>高级：单步重跑与分步产物（${artifacts.length} 项）</summary>
          <div class="tizi-step-btns">
            ${STEP_META.map(s => `<button type="button" class="button" data-tizi-step="${s.id}" ${running ? 'disabled' : ''}>重跑：${s.name}</button>`).join('')}
          </div>
          ${artBlocks || '<p class="hint">尚无分步产物。</p>'}
        </details>
      </div>` : `
      <div class="card empty">
        <div class="empty-icon">▧</div>
        <h3>${folderVal ? '已绑定施工图目录，随时可启动解析' : '请先选择本工程施工图目录'}</h3>
        <p>${folderVal ? '点击下方按钮将通过统一智能提资流水线启动全量扫描解析（结合已配置在线大模型与多模态识别增强，所有模型/OCR 候选值均标为「✦ AI待核」绝不静默混入）。' : '绑定施工图目录并配置在线模型后，即可启动智能提资全量解析，展示载体判定矩阵、九张核心业务表与交互式原图对照。'}</p>
        <div style="display:flex;gap:8px;justify-content:center;margin-top:8px;flex-wrap:wrap">
          <button type="button" class="${folderVal ? 'button' : 'primary'}" id="tiziEmptyPickFolderBtn">${folderVal ? '更换目录' : '选择施工图目录'}</button>
          ${folderVal ? `<button type="button" class="button" id="tiziEmptyOnboardBtn">🧭 新工程冷启动向导</button>` : ''}
          ${folderVal ? `<button type="button" class="primary" id="tiziEmptyStartBtn" ${running ? 'disabled' : ''}>▶ 立即开始提资解析</button>` : ''}
        </div>
      </div>`}
    `;
  }

  function isAiDrawerOpen() {
    const prop = T.statusData?.pending_proposal;
    const hasProp = Boolean(prop && prop.status === 'pending' && Array.isArray(prop.items) && prop.items.length);
    return Boolean(T.aiBarOpen || (hasProp && prop.proposal_id !== T.aiDrawerDismissedPropId));
  }

  function isVirtualColumn(c) {
    if (!c) return false;
    return Boolean(c.virtual === true || c.col_idx === null || String(c.label || c.key || '').includes('参考'));
  }

  function isProjectLinkColumn(c) {
    if (!c) return false;
    const k = String(c.key || '');
    return (k === '单项工程名称' || k === '所属单项工程') && isVirtualColumn(c);
  }

  function normalizeConflictCandidate(cd) {
    if (cd !== null && cd !== undefined && typeof cd === 'object') {
      const hasVal = cd.value !== undefined && cd.value !== null;
      const valStr = hasVal ? String(cd.value) : '';
      const rawLbl = cd.label !== undefined && cd.label !== null ? String(cd.label).trim() : '';
      const srcStr = cd.source !== undefined && cd.source !== null ? String(cd.source).trim() : '';
      const lbl = rawLbl || (srcStr ? `${srcStr}：${valStr}` : valStr);
      return { value: valStr, label: lbl };
    }
    const raw = (cd === null || cd === undefined) ? '' : String(cd);
    return { value: raw, label: raw };
  }

  function filterEmptyDefaultVisualCols(rawVisualCols, rows, enabled, propCellMap = null) {
    const list = Array.isArray(rawVisualCols) ? rawVisualCols : [];
    const rowList = Array.isArray(rows) ? rows : [];
    const selCol = (T.selectedCell && T.selectedCell.sheet === T.activeSheet) ? String(T.selectedCell.column || '') : '';
    const editKey = String(T.editingCellKey || '');
    const propCols = new Set();
    if (propCellMap && typeof propCellMap === 'object') {
      for (const k of Object.keys(propCellMap)) {
        const parts = String(k).split('::');
        if (parts.length >= 2 && parts[1]) propCols.add(parts[1]);
      }
    }
    const emptyDefaultKeys = new Set();
    let totalDefaultCount = 0;
    for (const col of list) {
      if (!col || !col.is_default || col.virtual || Number(col._freezeIdx) > 0) continue;
      totalDefaultCount += 1;
      const ck = String(col.key || '');
      if (selCol && ck === selCol) continue;
      if (editKey && editKey.includes(`::${ck}`)) continue;
      if (propCols.has(ck)) continue;
      let hasData = false;
      for (const r of rowList) {
        const cell = r?.cells?.[ck];
        if (!cell) continue;
        const v = cell.value;
        if (v !== null && v !== undefined && String(v).trim() !== '') {
          hasData = true;
          break;
        }
        const st = T.normalizeCellStatus(cell);
        if (st === 'conflict' || st === 'pending' || st === 'ai_pending') {
          hasData = true;
          break;
        }
      }
      if (!hasData) emptyDefaultKeys.add(ck);
    }
    const emptyDefaultCount = emptyDefaultKeys.size;
    if (!enabled || emptyDefaultCount === 0) {
      return {
        cols: list,
        hiddenCount: 0,
        emptyDefaultCount,
        totalDefaultCount,
      };
    }
    const filtered = [];
    let seenDef = false;
    for (const col of list) {
      if (col && col.is_default && emptyDefaultKeys.has(String(col.key || ''))) continue;
      const isDef = Boolean(col?.is_default);
      const nextCol = { ...col, _isDefStart: isDef && !seenDef };
      if (isDef) seenDef = true;
      filtered.push(nextCol);
    }
    return {
      cols: filtered,
      hiddenCount: list.length - filtered.length,
      emptyDefaultCount,
      totalDefaultCount,
    };
  }

  function colHeadLabelHTML(c) {
    const lbl = escHtml(c.label || c.key);
    if (isProjectLinkColumn(c)) {
      return `${lbl}<span class="tizi-col-virt-tag proj" title="关联自《基本信息》单项工程（virtual=True 只读派生列，导出绝不占物理列；如需改名请在《基本信息》修改）">关联</span>`;
    }
    if (isVirtualColumn(c)) {
      return `${lbl}<span class="tizi-col-virt-tag" title="工作台复核参考列（virtual=True），导出时绝不写入正式表物理列">参考</span>`;
    }
    return lbl;
  }

  function buildTableHead(columns) {
    const lockedCol = (isAiDrawerOpen() && T.aiBarScope === 'column') ? (T.aiBarTargetCol || T.selectedCell?.column || '') : '';
    const thCls = (c, extra = '') => `${extra}${c.is_default ? ' tizi-th-default' : ''}${isVirtualColumn(c) ? ' tizi-th-virtual' : ''} tizi-th-ai-pick${lockedCol === c.key ? ' tizi-th-ai-locked' : ''}`.trim();
    const thAttr = c => `data-col-key="${escHtml(c.key)}" title="点击锁定「${escHtml(c.label || c.key)}」列并在右侧 AI 抽屉修改或重提"`;
    const hasGroups = columns.some(c => c.group);
    if (!hasGroups) {
      return `<tr><th class="tizi-sticky-0">#</th>${columns.map((c, j) => `<th class="${thCls(c, j === 0 ? 'tizi-sticky-1' : '')}" ${thAttr(c)}>${colHeadLabelHTML(c)}</th>`).join('')}</tr>`;
    }
    const topCells = [`<th class="tizi-sticky-0" rowspan="2">#</th>`];
    const subCells = [];
    let i = 0;
    while (i < columns.length) {
      const c = columns[i];
      if (!c.group) {
        topCells.push(`<th rowspan="2" class="${thCls(c, i === 0 ? 'tizi-sticky-1' : '')}" ${thAttr(c)}>${colHeadLabelHTML(c)}</th>`);
        i += 1;
        continue;
      }
      let span = 1;
      while (i + span < columns.length && columns[i + span].group === c.group && columns[i + span].is_default === c.is_default) {
        span += 1;
      }
      topCells.push(`<th colspan="${span}" class="${c.is_default ? 'tizi-th-default' : ''}">${escHtml(c.group)}</th>`);
      for (let k = i; k < i + span; k++) {
        const sub = columns[k];
        subCells.push(`<th class="${thCls(sub)}" ${thAttr(sub)}>${colHeadLabelHTML(sub)}</th>`);
      }
      i += span;
    }
    return `<tr class="tizi-hdr-top">${topCells.join('')}</tr><tr class="tizi-hdr-sub">${subCells.join('')}</tr>`;
  }

  function getActiveProposalCellMap() {
    const prop = T.statusData?.pending_proposal;
    const map = {};
    if (!prop || prop.status !== 'pending' || prop.sheet !== T.activeSheet || !Array.isArray(prop.items)) return map;
    const selSet = T.proposalSelectedMap?.[prop.proposal_id] || null;
    for (const it of prop.items) {
      const id = String(it.item_id);
      const checked = selSet ? selSet.has(id) : (it.selected !== false);
      map[`${it.row_idx}::${it.col_key}`] = { ...it, _checked: checked };
    }
    return map;
  }

  function tableAiDrawerHTML(columns) {
    const prop = T.statusData?.pending_proposal;
    const hasProp = Boolean(prop && prop.status === 'pending' && Array.isArray(prop.items) && prop.items.length);
    if (!T.aiBarOpen && !(hasProp && prop.proposal_id !== T.aiDrawerDismissedPropId)) return '';

    const batches = Array.isArray(T.statusData?.ai_batches) ? T.statusData.ai_batches : [];
    const latestActive = batches.find(b => !b.reverted && b.batch_id !== T.dismissedBatchId);
    const sel = (T.selectedCell && T.selectedCell.sheet === T.activeSheet) ? T.selectedCell : null;
    const colKey = T.aiBarTargetCol || sel?.column || (columns[2]?.key || columns[1]?.key || columns[0]?.key || '');
    const colMeta = columns.find(c => c.key === colKey);
    const colLbl = colMeta?.label || colKey;
    const fltLbl = { all: '全部', conflict: '冲突', pending: 'AI待核', ai_pending: 'AI待核', blank: '留空', revised: '已修订', drawing: '框选' }[T.tableFilter] || '筛选';

    const curScope = (T.aiBarScope === 'cell' && !sel) ? (colKey ? 'column' : 'sheet')
      : ((T.aiBarScope === 'column' && !colKey) ? 'sheet' : T.aiBarScope);
    T.aiBarScope = curScope;

    const targetDesc = curScope === 'cell' && sel
      ? `格：${sel.tower || `第${sel.row + 1}行`} · ${sel.column}`
      : (curScope === 'column' && colKey
          ? `列：「${colLbl}」（点表头可换列）`
          : (curScope === 'filtered' ? `筛选：「${fltLbl}」${T.tableSearch ? ` · 搜“${T.tableSearch}”` : ''}` : `整表：《${T.activeSheet}》`));

    const quickChips = [];
    if (curScope === 'column' && colKey) {
      quickChips.push(
        { label: `从本工程原图重提「${colLbl}」空值`, text: `将空值单元格从对应施工图 PDF 原页按标准口径重新提取并换算为目标单位，未核实项保持待复核` },
        { label: `将「${colLbl}」异常值标为待复核`, text: `检查本列超出常规工程区间或无原文锚点的单元格并标为待复核` },
        { label: `批量签认「${colLbl}」非冲突待核项`, text: `将本列已核对无误的非冲突待复核单元格批量确认` },
      );
    } else if (T.activeSheet === '杆塔明细表') {
      quickChips.push(
        { label: '按塔型+呼称高从一览图内插全重', text: '把杆塔明细表里缺杆塔全重的行，从本工程杆塔一览图按相同塔型与呼称高区间线性内插提取（严禁忽略呼高跨塔抄重，超呼高区间留空待复核）' },
        { label: '从《基础跟开表》提取基础正面根开', text: '把基础正面根开列从本工程基础跟开表第2列提取基础正面半根开×2，不等高腿标待复核' },
        { label: '从说明书提取交叉跨越待核候选', text: '把交叉跨越相关列按敏感因素专章正文规则提取候选值并标待复核' },
      );
    } else if (T.activeSheet === '基本信息') {
      quickChips.push(
        { label: '汽车运距 m→km 单位换算', text: '把汽车运距大于 100 的数值除以 1000 换算为公里' },
        { label: '按清册优先核对运距与多冰区', text: '从设备材料清册前言与总说明核对当前线路段运距及多冰区分段参数' },
      );
    } else if (T.activeSheet === '基础库') {
      quickChips.push(
        { label: '核对已手录型号与《基础明细表》覆盖情况', text: '对比当前《基础库》已手动录入的基础型号与《基础明细表》四腿引用型号，列出尚未补录的型号清单' },
        { label: '统一补充已录型号的混凝土标号默认值', text: '为《基础库》中已录入基础型号但混凝土标号为空的行补充项目对应混凝土标号并标待复核' },
      );
    } else {
      quickChips.push(
        { label: '从对应施工图分册重提缺失项', text: '从本工程对应施工图分册按保守规则重新提取缺失数值并标待复核' },
        { label: '批量签认当前筛选非冲突待核项', text: '将当前筛选出的非冲突待复核单元格批量确认无误' },
      );
    }

    const history = Array.isArray(T.aiDrawerHistory) ? T.aiDrawerHistory : [];
    const historyHtml = history.map(m => {
      if (m.role === 'user') {
        return `<div class="tizi-aid-msg user">
          <div class="tizi-aid-msg-meta">${escHtml(m.scopeLabel || m.sheet || '')}${m.time ? ` · ${escHtml(m.time)}` : ''}</div>
          <div class="tizi-aid-bubble">${escHtml(m.text)}</div>
        </div>`;
      }
      const cls = m.kind === 'error' ? ' err' : (m.kind === 'warn' ? ' warn' : (m.kind === 'done' ? ' good' : ''));
      return `<div class="tizi-aid-msg bot${cls}">
        <div class="tizi-aid-bubble">${escHtml(m.text)}</div>
      </div>`;
    }).join('');

    let proposalHtml = '';
    if (hasProp) {
      const selSet = T.proposalSelectedMap[prop.proposal_id] || (() => {
        const s = new Set();
        prop.items.forEach(it => {
          if (it.selected !== false && it.guardrail_ok !== false) s.add(String(it.item_id));
        });
        T.proposalSelectedMap[prop.proposal_id] = s;
        return s;
      })();
      const safeItems = prop.items.filter(it => it.guardrail_ok !== false);
      const selCnt = prop.items.filter(it => selSet.has(String(it.item_id))).length;
      const unsafeCheckedCnt = prop.items.filter(it => it.guardrail_ok === false && selSet.has(String(it.item_id))).length;
      const allSafeSelected = safeItems.length > 0 && safeItems.every(it => selSet.has(String(it.item_id)));
      const st = prop.stats || {};
      const sameSheet = prop.sheet === T.activeSheet;
      const chkHtml = (prop.chk_delta || []).slice(0, 3).map(d =>
        `<span class="tizi-prop-chk ${d.improved ? 'good' : (d.regressed ? 'bad' : '')}"><b>${escHtml(d.code)}</b> ${escHtml(d.before)}→${escHtml(d.after)}</span>`
      ).join('');
      const metaTags = [
        `拟改 ${prop.items.length} 格`,
        `安全项 ${safeItems.length}`,
        st.skipped_manual ? `跳过人工 ${st.skipped_manual}` : '',
        (st.rejected_guardrail || prop.items.length - safeItems.length) ? `护栏拦截 ${st.rejected_guardrail || (prop.items.length - safeItems.length)}` : '',
      ].filter(Boolean).join(' · ');

      proposalHtml = `
        <div class="tizi-aid-prop" id="tiziTablePropStrip">
          <div class="tizi-aid-prop-head">
            <span class="tizi-aid-prop-title">✦ 修改试算预览</span>
            <span class="tizi-aid-prop-meta">${escHtml(metaTags)}</span>
          </div>
          ${prop.rule_summary ? `<p class="tizi-aid-prop-rule">${escHtml(prop.rule_summary)}</p>` : ''}
          ${chkHtml ? `<div class="tizi-prop-chk-strip">${chkHtml}</div>` : ''}
          ${!sameSheet ? `<button type="button" class="tizi-aid-switch-btn" data-switch-prop-sheet="${escHtml(prop.sheet)}">切换到《${escHtml(prop.sheet)}》查看表内绿虚线预览 →</button>` : ''}
          <div class="tizi-aid-prop-bar">
            <button type="button" class="link-button" id="tiziTablePropToggleAll" style="font-size:11.5px">${allSafeSelected ? '取消全选' : '全选安全项'} (${selCnt}/${prop.items.length})</button>
            <label class="tizi-sc-hitl-chk" style="font-size:11px"><input type="checkbox" id="tiziTablePropPromote" ${T.proposalPromoteRule ? 'checked' : ''}> 沉淀为企业规则</label>
          </div>
          ${unsafeCheckedCnt > 0 ? `<div class="notice warning" style="font-size:11px;padding:4px 8px;margin:0">⚠ 当前包含 ${unsafeCheckedCnt} 项未通过自动护栏的条目，建议取消勾选后逐格对照原图核认。</div>` : ''}
          <div class="tizi-prop-list tizi-aid-prop-list">${prop.items.slice(0, 80).map(it => {
            const id = String(it.item_id);
            const checked = selSet.has(id);
            const oldTxt = it.old_value ?? '空';
            const newTxt = it.new_value ?? '空';
            const ev = it.evidence?.file ? `P${it.evidence.page || '?'} · ${it.evidence.quote || it.evidence.file}` : (it.formula_trace || it.note || '');
            return `<div class="tizi-prop-row clickable${it.guardrail_ok === false ? ' warn' : ''}">
              <label class="tizi-prop-chkbox"><input type="checkbox" data-tprop-item="${escHtml(id)}" ${checked ? 'checked' : ''} ${(T.proposalSubmitting || it.guardrail_ok === false) ? 'disabled title="未通过自动护栏拦截，禁止批量免审写入"' : ''}></label>
              <div class="tizi-prop-main" data-prop-jump-sheet="${escHtml(prop.sheet)}" data-prop-jump-row="${it.row_idx}" data-prop-jump-col="${escHtml(it.col_key)}" title="点击在左侧表格中定位该单元格">
                <div class="tizi-prop-top"><b>${escHtml(it.anchor || `第${Number(it.row_idx) + 1}行`)}</b><span class="tizi-prop-col">${escHtml(it.col_key)}</span><span class="tizi-prop-diff"><del>${escHtml(oldTxt)}</del> → <ins>${escHtml(newTxt)}</ins></span></div>
                ${ev ? `<div class="tizi-prop-ev" title="${escHtml(ev)}">${escHtml(ev)}</div>` : ''}
                ${it.guardrail_ok === false ? `<div class="tizi-prop-warn">⚠ ${escHtml(it.guardrail_reason || '未通过护栏，已禁用免审勾选')}</div>` : ''}
              </div>
            </div>`;
          }).join('')}</div>
          <div class="tizi-aid-prop-acts">
            <button type="button" class="button" id="tiziTablePropDiscard" ${T.proposalSubmitting ? 'disabled' : ''}>放弃</button>
            <button type="button" class="primary" id="tiziTablePropApply" ${(selCnt === 0 || T.proposalSubmitting) ? 'disabled' : ''}>${T.proposalSubmitting ? '写入中…' : `✓ 确认写入安全项 (${selCnt})`}</button>
          </div>
        </div>`;
    }

    const batchCardHtml = (!hasProp && latestActive) ? `
      <div class="tizi-aid-batch">
        <div><b>✓ 最近批修改已写入 ${latestActive.applied_count} 格</b><small title="${escHtml(latestActive.rule_summary || '')}">${escHtml(latestActive.rule_summary || 'AI 规则批改')}</small></div>
        <button type="button" class="button" data-table-revert-batch="${escHtml(latestActive.batch_id)}">↶ 整批撤销</button>
      </div>` : '';

    const emptyGuideHtml = (!historyHtml && !proposalHtml) ? `
      <div class="tizi-aid-empty">
        <p>用自然语言指定修改口径或图纸重提规则。AI 先试算并在左侧表格内以<b>绿色虚线</b>原地预览，经您勾选确认后原子写入，且随时支持整批撤销。</p>
        <div class="tizi-aid-presets-inline">
          <div class="tizi-aid-presets-title">⚡ 常用规则（点击填入）</div>
          ${quickChips.map(c => `<button type="button" class="tizi-aid-preset-btn" data-ai-chip="${escHtml(c.text)}"><span>${escHtml(c.label)}</span><i>›</i></button>`).join('')}
        </div>
      </div>` : '';

    const loadingHtml = T.aiBarLoading
      ? `<div class="tizi-aid-msg bot"><div class="tizi-aid-bubble loading">✦ 正在规划规则并试算预览…</div></div>`
      : '';

    const footPresetsHtml = ((historyHtml || proposalHtml) && T.aiPresetOpen)
      ? `<div class="tizi-aid-presets-pop">${quickChips.map(c => `<button type="button" class="tizi-aid-preset-btn" data-ai-chip="${escHtml(c.text)}"><span>⚡ ${escHtml(c.label)}</span><i>›</i></button>`).join('')}</div>`
      : '';

    return `
      <aside class="tizi-ai-drawer" id="tiziAiDrawer" style="--tizi-ai-w:${T.aiDrawerWidth || 348}px" aria-label="AI 按规则修改与重提抽屉">
        <div class="tizi-aid-edge-resizer" id="tiziAiEdgeResizer" role="separator" aria-orientation="vertical" title="左右拖动调整 AI 修改抽屉宽度，双击恢复默认"></div>
        <div class="tizi-aid-head">
          <div class="tizi-aid-title">
            <span class="tizi-aid-spark" aria-hidden="true">✦</span>
            <strong>AI 规则修改 / 重提</strong>
            <span class="tizi-aid-sheet-tag">${escHtml(T.activeSheet)}</span>
          </div>
          <div class="tizi-aid-head-acts">
            ${history.length ? `<button type="button" class="tizi-aid-icon-btn" id="tiziAiClearHistoryBtn" title="清空当前抽屉记录">清空</button>` : ''}
            <button type="button" class="tizi-aid-icon-btn close" id="tiziAiBarClose" title="收起抽屉 (Esc)" aria-label="收起抽屉">✕</button>
          </div>
        </div>

        <div class="tizi-aid-scope">
          <div class="tizi-aid-scope-seg" role="group" aria-label="AI 作用范围">
            <button type="button" data-ai-scope="cell" aria-pressed="${curScope === 'cell'}" ${sel ? '' : 'disabled'}>单元格</button>
            <button type="button" data-ai-scope="column" aria-pressed="${curScope === 'column'}" ${colKey ? '' : 'disabled'}>整列</button>
            <button type="button" data-ai-scope="filtered" aria-pressed="${curScope === 'filtered'}">筛选</button>
            <button type="button" data-ai-scope="sheet" aria-pressed="${curScope === 'sheet'}">整表</button>
          </div>
          <div class="tizi-aid-target" id="tiziAiTargetBanner" title="${escHtml(targetDesc)}">${escHtml(targetDesc)}</div>
        </div>

        <div class="tizi-aid-body" id="tiziAiDrawerBody">
          ${emptyGuideHtml}
          ${historyHtml}
          ${loadingHtml}
          ${proposalHtml}
          ${batchCardHtml}
        </div>

        <div class="tizi-aid-foot">
          ${footPresetsHtml}
          <div class="tizi-aid-composer">
            <textarea id="tiziAiBarInput" class="tizi-aid-textarea" rows="2" placeholder="输入修改或原图重提规则，如：从杆塔一览图按塔型+呼称高区间线性内插提取全重…" ${T.aiBarLoading ? 'disabled' : ''}>${escHtml(T.aiBarDraft)}</textarea>
            <div class="tizi-aid-composer-bar">
              ${(historyHtml || proposalHtml) ? `<button type="button" class="tizi-aid-preset-toggle${T.aiPresetOpen ? ' active' : ''}" id="tiziAiPresetBtn" title="展开常用规则">⚡ 常用规则</button>` : `<span class="tizi-aid-hint">Enter 试算 · Shift+Enter 换行</span>`}
              <button type="button" class="tizi-aid-send" id="tiziAiBarSubmit" ${T.aiBarLoading ? 'disabled' : ''}>${T.aiBarLoading ? '试算中…' : '✦ 生成预览'}</button>
            </div>
          </div>
        </div>
      </aside>`;
  }

  function resolveSheetMeta(sheetName) {
    if (T.tableData && T.tableData.sheet === sheetName && T.tableData.meta && typeof T.tableData.meta === 'object') {
      return T.tableData.meta;
    }
    return T.statusData?.sheet_meta?.[sheetName] || T.statusData?.meta?.[sheetName] || {};
  }

  function renderSheetTabBtn(s, isAux = false) {
    const pendCnt = Number(s.pending || 0);
    const confCnt = Number(s.conflict || 0);
    const rowCnt = Number(s.rows || 0);
    const isTemplateOnly = Boolean(s.template_only || s.manual_template_only || s.manual_only);
    const totalCore = rowCnt * Number(s.core_cols || 0);
    const blankCnt = totalCore > 0 ? Math.max(0, totalCore - Number(s.filled || 0)) : 0;
    const issueParts = [];
    if (confCnt > 0) issueParts.push(`冲突${confCnt}`);
    if (pendCnt > 0) issueParts.push(`AI待核${pendCnt}`);

    let dotCls;
    let cntTxt;
    if (isTemplateOnly && rowCnt === 0) {
      dotCls = 'template';
      cntTxt = '模板展示';
    } else if (isTemplateOnly && rowCnt > 0) {
      dotCls = confCnt > 0 ? 'bad' : (pendCnt > 0 ? 'warn' : 'ok');
      cntTxt = `${rowCnt} · 手填${issueParts.length ? ` · ${issueParts.join('/')}` : ''}`;
    } else {
      dotCls = confCnt > 0 ? 'bad' : (rowCnt > 0 ? (pendCnt > 0 ? 'warn' : 'ok') : 'muted');
      cntTxt = rowCnt > 0 ? `${rowCnt}${issueParts.length ? ` · ${issueParts.join('/')}` : ''}` : '待补源';
    }

    const tierNote = (isTemplateOnly && rowCnt === 0 ? '【已定核心表·模板展示】' : '【已定核心表·正式交付必审】');
    const statParts = [];
    if (confCnt > 0) statParts.push(`冲突 ${confCnt} 格`);
    if (pendCnt > 0) statParts.push(`AI待核 ${pendCnt} 格`);
    if (blankCnt > 0) statParts.push(`留空 ${blankCnt} 格`);
    const statTip = statParts.length ? `，含 ${statParts.join(' / ')}` : '';
    const tip = (isTemplateOnly && rowCnt === 0)
      ? `${tierNote}${s.name}按客户规范不自动提取，已按母版结构展示，双击任意空槽即可手动录入`
      : (s.missing_source || `${tierNote}${s.name}（${rowCnt}行，覆盖率${s.coverage}%${statTip}）`);
    return `<button type="button" class="tizi-sheet-tab${isAux ? ' is-aux' : ' is-core'}${isTemplateOnly && rowCnt === 0 ? ' is-template-only' : ''}${T.activeSheet === s.name ? ' active' : ''}" data-tizi-sheet="${escHtml(s.name)}" title="${escHtml(tip)}"><i class="tizi-sheet-dot ${dotCls}"></i><span>${escHtml(s.short_title || s.name)}</span><span class="tizi-sheet-cnt">${escHtml(cntTxt)}</span></button>`;
  }

  function sheetBarHTML() {
    const sheets = T.tableData?.sheets || T.statusData?.sheets || [];
    if (!sheets.length) return '';
    const order = ['基本信息', '杆塔明细表', '串型汇总表', '基础明细表', '基础库',
                   '勘测信息一览表', '结构设备材料表', '电气设备材料表', '光缆设备材料表'];
    const tabs = order.map(name => sheets.find(s => s.name === name)).filter(Boolean);
    return `<div class="tizi-sheet-dock">
      <button type="button" class="tizi-sheet-scroll-btn" id="tiziSheetScrollLeft" title="向左滚动工作表" aria-label="向左滚动工作表">‹</button>
      <div class="tizi-sheet-bar" role="tablist" aria-label="九张核心业务表">
        ${tabs.map(s => renderSheetTabBtn(s)).join('')}
      </div>
      <button type="button" class="tizi-sheet-scroll-btn" id="tiziSheetScrollRight" title="向右滚动工作表" aria-label="向右滚动工作表">›</button>
    </div>`;
  }

  const TERRAIN_MATRIX_COLS = ['丘陵（%）', '泥沼（%）', '一般山地（%）', '河网（%）', '高山大岭（%）', '峻岭（%）', '沙漠（%）'];
  const TERRAIN_MATRIX_SHORT = ['丘陵（%）', '泥沼（%）', '一般山地（%）', '河网（%）', '高山大岭（%）', '峻岭（%）', '沙漠（%）'];
  const TERRAIN_TYPES_ORDER = ['架线地形', '运输地形', '杆塔地形'];
  const BASIC_SLOT_LABELS = [
    '线路类型一', '线路类型二', '线路类型三', '线路类型四',
    '线路类型五', '线路类型六', '线路类型七', '线路类型八',
    '线路类型九', '线路类型十', '线路类型十一', '线路类型十二',
  ];
  const BASIC_TERRAIN_KEY_SET = new Set(['地形类型', ...TERRAIN_MATRIX_COLS, '平地（%）']);
  const BASIC_FALLBACK_PROJECT_KEYS = new Set([
    '单项工程名称', '电压等级', '设计阶段',
    '人力运距（km）', '汽车运距（km）',
    '省份和地区', '编制基准期', '市场价来源', '是否为大跨越',
    '穿越城区', '穿越城区 ', '所属项目变电站性质',
  ]);
  const BASIC_CORE_FALLBACK_COLS = [
    { key: '单项工程名称', label: '单项工程名称', col_idx: 1, group: '', is_default: false, scope: 'project', header_r1: '基本信息', header_r2: '单项工程名称', header_r3: '' },
    { key: '电压等级', label: '电压等级', col_idx: 2, group: '', is_default: false, scope: 'project', header_r1: '基本信息', header_r2: '电压等级', header_r3: '' },
    { key: '设计阶段', label: '设计阶段', col_idx: 3, group: '', is_default: false, scope: 'project', header_r1: '基本信息', header_r2: '设计阶段', header_r3: '' },
    { key: '线路段名称', label: '线路段名称', col_idx: 4, group: '线路类型', is_default: false, scope: 'segment', header_r1: '基本信息', header_r2: '线路类型', header_r3: '线路段名称' },
    { key: '回路类型', label: '回路类型', col_idx: 5, group: '线路类型', is_default: false, scope: 'segment', header_r1: '基本信息', header_r2: '线路类型', header_r3: '回路类型' },
    { key: '导线型号', label: '导线型号', col_idx: 6, group: '线路类型', is_default: false, scope: 'segment', header_r1: '基本信息', header_r2: '线路类型', header_r3: '导线型号' },
    { key: '地线1型号', label: '地线1型号', col_idx: 7, group: '线路类型', is_default: false, scope: 'segment', header_r1: '基本信息', header_r2: '线路类型', header_r3: '地线1型号' },
    { key: '地线2型号', label: '地线2型号', col_idx: 8, group: '线路类型', is_default: false, scope: 'segment', header_r1: '基本信息', header_r2: '线路类型', header_r3: '地线2型号' },
    { key: '线路亘长（km）', label: '线路亘长（km）', col_idx: 9, group: '线路类型', is_default: false, scope: 'segment', unit: 'km', header_r1: '基本信息', header_r2: '线路类型', header_r3: '线路亘长（km）' },
    { key: '人力运距（km）', label: '人力运距（km）', col_idx: 10, group: '运距信息', is_default: false, scope: 'project', unit: 'km', header_r1: '基本信息', header_r2: '运距信息', header_r3: '人力运距（km）' },
    { key: '汽车运距（km）', label: '汽车运距（km）', col_idx: 11, group: '运距信息', is_default: false, scope: 'project', unit: 'km', header_r1: '基本信息', header_r2: '运距信息', header_r3: '汽车运距（km）' },
    { key: '地形类型', label: '类型', col_idx: 12, group: '地形比例', is_default: false, scope: 'terrain', header_r1: '基本信息', header_r2: '地形比例', header_r3: '类型' },
    ...TERRAIN_MATRIX_COLS.map((k, idx) => ({ key: k, label: TERRAIN_MATRIX_SHORT[idx], col_idx: 13 + idx, group: '地形比例', is_default: false, scope: 'terrain', unit: '%', header_r1: '基本信息', header_r2: '地形比例', header_r3: TERRAIN_MATRIX_SHORT[idx] })),
    { key: '平地（%）', label: '平地*（%）', col_idx: null, group: '地形比例', is_default: false, scope: 'terrain', unit: '%', virtual: true, header_r1: '基本信息', header_r2: '地形比例', header_r3: '平地*（%）' },
  ];
  const BASIC_DEFAULT_FALLBACK_COLS = [
    { key: '省份和地区', label: '省份和地区', col_idx: 20, group: '', is_default: true, scope: 'project', header_r1: '默认值', header_r2: '省份和地区', header_r3: '' },
    { key: '导线分裂数', label: '导线分裂数', col_idx: 24, group: '线路类型', is_default: true, scope: 'segment', header_r1: '默认值', header_r2: '线路类型', header_r3: '导线分裂数' },
    { key: '架线方式', label: '架线方式', col_idx: 25, group: '线路类型', is_default: true, scope: 'segment', header_r1: '默认值', header_r2: '线路类型', header_r3: '架线方式' },
    { key: '冰区（mm）', label: '冰区（mm）', col_idx: 26, group: '线路类型', is_default: true, scope: 'segment', unit: 'mm', header_r1: '默认值', header_r2: '线路类型', header_r3: '冰区（mm）' },
    { key: '设计风速≥30m/s', label: '设计风速≥30m/s', col_idx: 27, group: '线路类型', is_default: true, scope: 'segment', unit: 'm/s', header_r1: '默认值', header_r2: '线路类型', header_r3: '设计风速≥30m/s' },
    { key: '平均海拔高程（m）', label: '平均海拔高程（m）', col_idx: 28, group: '线路类型', is_default: true, scope: 'segment', unit: 'm', header_r1: '默认值', header_r2: '线路类型', header_r3: '平均海拔高程（m）' },
  ];
  const BASIC_NUMERIC_UNITS = new Set(['km', '%', 'mm', 'm', 'm/s', '°', '万元', 'kg', 't', '公里', '处', '段', '芯', '年']);
  const BASIC_NUMERIC_NAME_RE = /[(（](?:km|%|mm|m|m\/s|°|万元|kg|t|公里|处|段)[)）]|(?:数量|比例|年数|利率|系数|分裂数|芯数|工作量|单重|长度|运距|截面|金额|费用|高程)/;
  const BASIC_GEN_TYPE_KEY = '发电机转供.类型';
  const BASIC_GEN_QTY_KEY = '发电机转供.数量';
  const BASIC_GEN_PRICE_KEY = '发电机转供.价格（万元）';
  const BASIC_GEN_Q11_TIP = '按《线路停电及转供电报告》核认台班数与含税单价';
  const BASIC_DEFAULT_ROW_MERGES = {
    '设计费.线路调整.名称': [[0, 2], [2, 2], [4, 3], [7, 5]],
    '发电机转供.类型': [[0, 6], [6, 6]],
  };

  function makeGenCellKey(pid, rowIdx, colKey, slotIdx) {
    return `gen::${String(pid || '')}::${Number(rowIdx)}::${String(colKey || '')}::${Number(slotIdx)}`;
  }

  function resolveRowMergeSlot(col, slotIdx, totalRows) {
    const merges = (Array.isArray(col?.row_merges) && col.row_merges.length)
      ? col.row_merges
      : (BASIC_DEFAULT_ROW_MERGES[col?.key] || null);
    if (!merges) return { skip: false, rowspan: 1, isMerged: false };
    for (let mIdx = 0; mIdx < merges.length; mIdx++) {
      const pair = merges[mIdx];
      if (!Array.isArray(pair) || pair.length < 2) continue;
      const start = Number(pair[0]);
      let span = Number(pair[1]);
      if (!Number.isFinite(start) || !Number.isFinite(span) || span <= 0) continue;
      if (mIdx === merges.length - 1 && start + span === 12 && totalRows > 12) {
        span = Math.max(span, totalRows - start);
      }
      if (slotIdx === start) {
        return { skip: false, rowspan: Math.max(1, Math.min(span, totalRows - start)), isMerged: true, start };
      }
      if (slotIdx > start && slotIdx < start + span) {
        return { skip: true, rowspan: 0, isMerged: true, start };
      }
    }
    return { skip: false, rowspan: 1, isMerged: false };
  }

  function inferBasicColScope(col) {
    const explicit = String(col?.scope || '').trim().toLowerCase();
    if (explicit === 'project' || explicit === 'segment' || explicit === 'terrain') return explicit;
    const k = String(col?.key || '');
    if (BASIC_TERRAIN_KEY_SET.has(k) || col?.group === '地形比例') return 'terrain';
    if (BASIC_FALLBACK_PROJECT_KEYS.has(k)) return 'project';
    return 'segment';
  }

  function isBasicColNumeric(col) {
    if (!col) return false;
    if (col.numeric === true) return true;
    const u = String(col.unit || '').trim();
    if (u && BASIC_NUMERIC_UNITS.has(u)) return true;
    return BASIC_NUMERIC_NAME_RE.test(String(col.label || col.key || ''));
  }

  function makeEmptySlotKey(pid, slotIdx, colKey) {
    return `slot::${String(pid || '')}::${Number(slotIdx)}::${String(colKey || '')}`;
  }

  function resolveBasicSlotDefault(col, slotIdx, forEmptySlot = false) {
    if (!col) return null;
    if (Array.isArray(col.slot_defaults)) {
      const direct = col.slot_defaults[slotIdx];
      if (direct !== null && direct !== undefined && direct !== '') return direct;
      if (Array.isArray(col.row_merges)) {
        for (const pair of col.row_merges) {
          if (Array.isArray(pair) && pair.length >= 2) {
            const start = Number(pair[0]);
            const span = Number(pair[1]);
            if (slotIdx >= start && slotIdx < start + span) {
              const mv = col.slot_defaults[start];
              if (mv !== null && mv !== undefined && mv !== '') return mv;
            }
          }
        }
      }
    }
    if (!forEmptySlot && col.default_value !== null && col.default_value !== undefined && col.default_value !== '') {
      return col.default_value;
    }
    return null;
  }

  function buildBasicVisualColumns(rawColumns) {
    const src = (Array.isArray(rawColumns) && rawColumns.length)
      ? rawColumns
      : [...BASIC_CORE_FALLBACK_COLS, ...BASIC_DEFAULT_FALLBACK_COLS];

    const terrainMetaByKey = new Map();
    for (const c of src) {
      if (c && c.key && inferBasicColScope(c) === 'terrain') {
        terrainMetaByKey.set(c.key, c);
      }
    }
    const terrainBlockCols = [
      {
        kind: 'terrain_type',
        key: '地形类型',
        label: terrainMetaByKey.get('地形类型')?.header_r3 || terrainMetaByKey.get('地形类型')?.label || '类型',
        group: '地形比例',
        header_r1: terrainMetaByKey.get('地形类型')?.header_r1 || '基本信息',
        header_r2: terrainMetaByKey.get('地形类型')?.header_r2 || '地形比例',
        header_r3: terrainMetaByKey.get('地形类型')?.header_r3 || terrainMetaByKey.get('地形类型')?.label || '类型',
        scope: 'terrain',
        is_default: false,
      },
      ...TERRAIN_MATRIX_COLS.map((ck, idx) => {
        const tm = terrainMetaByKey.get(ck);
        const r3Txt = tm?.header_r3 || tm?.label || TERRAIN_MATRIX_SHORT[idx];
        return {
          kind: 'terrain_val',
          key: ck,
          label: r3Txt,
          group: '地形比例',
          header_r1: tm?.header_r1 || '基本信息',
          header_r2: tm?.header_r2 || '地形比例',
          header_r3: r3Txt,
          scope: 'terrain',
          is_default: false,
          numeric: true,
        };
      }),
      {
        kind: 'terrain_flat',
        key: '平地（%）',
        label: terrainMetaByKey.get('平地（%）')?.header_r3 || terrainMetaByKey.get('平地（%）')?.label || '平地*（%）',
        group: '地形比例',
        header_r1: terrainMetaByKey.get('平地（%）')?.header_r1 || '基本信息',
        header_r2: terrainMetaByKey.get('平地（%）')?.header_r2 || '地形比例',
        header_r3: terrainMetaByKey.get('平地（%）')?.header_r3 || terrainMetaByKey.get('平地（%）')?.label || '平地*（%）',
        scope: 'terrain',
        is_default: false,
        virtual: true,
        numeric: true,
      },
      {
        kind: 'terrain_sum',
        key: '__terrain_sum__',
        label: '合计',
        group: '地形比例',
        header_r1: '基本信息',
        header_r2: '地形比例',
        header_r3: '合计',
        scope: 'terrain',
        is_default: false,
        virtual: true,
      },
    ];

    const visualCols = [];
    const renderTokens = [];
    const seenKeys = new Set();
    let terrainInserted = false;

    const pushTerrainBlock = () => {
      if (terrainInserted) return;
      terrainInserted = true;
      for (const tc of terrainBlockCols) visualCols.push(tc);
      renderTokens.push({ type: 'terrain_block', cols: terrainBlockCols });
    };

    for (const raw of src) {
      if (!raw || !raw.key) continue;
      const scope = inferBasicColScope(raw);
      if (scope === 'terrain') {
        pushTerrainBlock();
        continue;
      }
      if (seenKeys.has(raw.key)) continue;
      seenKeys.add(raw.key);
      const isDef = Boolean(raw.is_default || (raw.col_idx !== null && raw.col_idx !== undefined && Number(raw.col_idx) >= 20));
      const grp = String(raw.group || '').trim();
      const lbl = String(raw.label || raw.key).trim();
      const headerR1 = String(raw.header_r1 || (isDef ? '默认值' : '基本信息')).trim();
      const headerR2 = raw.header_r2 !== undefined ? String(raw.header_r2).trim() : (grp || lbl);
      const headerR3 = raw.header_r3 !== undefined ? String(raw.header_r3).trim() : (grp ? lbl : '');
      const norm = {
        kind: 'data',
        key: String(raw.key),
        label: headerR3 || headerR2 || lbl,
        group: grp,
        header_r1: headerR1,
        header_r2: headerR2,
        header_r3: headerR3,
        scope,
        is_default: isDef,
        unit: String(raw.unit || ''),
        virtual: Boolean(raw.virtual),
        col_idx: raw.col_idx ?? null,
        default_value: raw.default_value !== undefined ? raw.default_value : null,
        slot_defaults: Array.isArray(raw.slot_defaults) ? raw.slot_defaults : null,
        row_merges: Array.isArray(raw.row_merges) ? raw.row_merges : null,
        numeric: isBasicColNumeric(raw),
        _isDefStart: false,
      };
      if (isDef && !terrainInserted) {
        pushTerrainBlock();
      }
      visualCols.push(norm);
      renderTokens.push({ type: 'col', col: norm });
    }

    if (!terrainInserted) {
      pushTerrainBlock();
    }

    const firstDef = visualCols.find(c => c.is_default);
    if (firstDef) firstDef._isDefStart = true;

    return { visualCols, renderTokens };
  }

  function cssEscapeSafe(val) {
    const s = String(val ?? '');
    if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') return CSS.escape(s);
    return s.replace(/["\\]/g, '\\$&');
  }

  function makeCellKey(row, col, terrainType = '') {
    if (typeof T.makeCellKey === 'function') return T.makeCellKey(row, col, terrainType);
    const tt = String(terrainType || '').trim();
    return tt ? `${row}::${col}::${tt}` : `${row}::${col}`;
  }

  function fmtKm(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return '0';
    return String(Math.round(n * 1000) / 1000);
  }

  function fmtNumTrim(v, digits = 3) {
    const n = Number(v);
    if (!Number.isFinite(n)) return '0';
    const pow = Math.pow(10, digits);
    return String(Math.round(n * pow) / pow);
  }

  function renderCellBadgeHTML(st, val, note) {
    const isEmpty = val === null || val === undefined || val === '';
    if (st === 'ai_pending') {
      if (isEmpty) return `<span class="tizi-empty-pend ai" title="${escHtml(note || 'AI/OCR未能确信取值，保守留空待人工核对')}">✦ 待核留空</span>`;
      return `<span class="tizi-ai-badge" title="${escHtml(note || '模型或离线OCR识别候选，未经双源守恒印证，请对照原图确认')}">✦ AI待核</span>`;
    }
    if (st === 'pending' && isEmpty) {
      return `<span class="tizi-empty-pend" title="${escHtml(note || '缺主源或待专家拍板口径，保守留空待人工复核')}">待核留空</span>`;
    }
    if (st === 'conflict') {
      return `<span class="tizi-conflict-badge" title="${escHtml(note || '多源数据不一致，阻断导出，请裁决采纳')}">冲突</span>`;
    }
    return '';
  }

  function buildBasicProjectGroups(rows, td, meta) {
    const rawProjects = (Array.isArray(td?.projects) && td.projects.length)
      ? td.projects
      : ((Array.isArray(T.statusData?.projects) && T.statusData.projects.length)
          ? T.statusData.projects
          : (meta?.projects && typeof meta.projects === 'object' ? Object.values(meta.projects) : []));

    const projById = new Map();
    const projByRow = new Map();
    for (const p of rawProjects) {
      if (!p || typeof p !== 'object') continue;
      const pid = String(p.project_id || '').trim();
      if (pid) projById.set(pid, p);
      if (Array.isArray(p.row_indices)) {
        for (const ri of p.row_indices) projByRow.set(Number(ri), p);
      }
    }

    const groupsMap = new Map();
    const groupsOrder = [];
    const synthNameMap = new Map();
    let synthSeq = 0;

    for (const r of (rows || [])) {
      const matchedMeta = (r.project_id && projById.get(String(r.project_id)))
        || projByRow.get(Number(r.row))
        || null;
      let pid = String(r.project_id || matchedMeta?.project_id || '').trim();
      if (!pid && r.sub_project_idx !== undefined && r.sub_project_idx !== null && r.sub_project_idx !== '') {
        pid = `proj_${r.sub_project_idx}`;
      }
      if (!pid) {
        const nameKey = String(r.cells?.['单项工程名称']?.value || '').trim() || `__row_${r.row}`;
        if (!synthNameMap.has(nameKey)) {
          synthSeq += 1;
          synthNameMap.set(nameKey, `proj_${synthSeq}`);
        }
        pid = synthNameMap.get(nameKey);
      }
      if (!groupsMap.has(pid)) {
        const g = {
          pid,
          meta: matchedMeta || projById.get(pid) || {},
          segRows: [],
        };
        groupsMap.set(pid, g);
        groupsOrder.push(g);
      }
      groupsMap.get(pid).segRows.push(r);
    }

    let totalSegs = 0;
    let grandTotalLen = 0;
    const isSingleProjWorkbook = groupsOrder.length === 1;

    const groups = groupsOrder.map((g, idx) => {
      const anchorRow = g.segRows[0];
      const pm = g.meta || {};
      const projectName = String(
        anchorRow?.cells?.['单项工程名称']?.value
        || pm.project_name
        || `单项工程 #${idx + 1}`
      ).trim();

      let segLenSum = 0;
      let hasLen = false;
      for (const sr of g.segRows) {
        const lv = parseFloat(sr?.cells?.['线路亘长（km）']?.value);
        if (Number.isFinite(lv)) { segLenSum += lv; hasLen = true; }
      }
      const totalLengthKm = hasLen ? segLenSum : (Number.isFinite(Number(pm.total_length_km)) ? Number(pm.total_length_km) : 0);
      totalSegs += g.segRows.length;
      grandTotalLen += totalLengthKm;

      // 构造每单项工程 3 类地形矩阵（优先 pm.terrain_blocks，缺省优雅回退至 anchorRow.cells / legacy meta.terrain_blocks）
      const rawTB = (pm.terrain_blocks && typeof pm.terrain_blocks === 'object')
        ? pm.terrain_blocks
        : (isSingleProjWorkbook && meta?.terrain_blocks && typeof meta.terrain_blocks === 'object' ? meta.terrain_blocks : {});
      const terrainBlocks = {};
      for (const tType of TERRAIN_TYPES_ORDER) {
        const srcRow = (rawTB[tType] && typeof rawTB[tType] === 'object') ? rawTB[tType] : null;
        const rowCells = {};
        for (const ck of TERRAIN_MATRIX_COLS) {
          const anchorCell = anchorRow?.cells?.[ck] || {};
          const provExtra = pm.terrain_prov?.[tType]?.[ck] || {};
          let rawVal;
          let extraObj = null;
          if (srcRow && ck in srcRow) {
            const v = srcRow[ck];
            if (v && typeof v === 'object' && 'value' in v) {
              rawVal = v.value;
              extraObj = v;
            } else {
              rawVal = v;
            }
          } else if (tType === '架线地形' && anchorRow?.cells && ck in anchorRow.cells) {
            rawVal = anchorCell.value;
          } else {
            rawVal = null;
          }
          const baseProv = (tType === '架线地形' || Object.keys(provExtra).length === 0)
            ? {
                evidences: anchorCell.evidences,
                rel: anchorCell.rel,
                locate_rel: anchorCell.locate_rel,
                page: anchorCell.page,
                locate_page: anchorCell.locate_page,
                bbox: anchorCell.bbox,
                locate_bbox: anchorCell.locate_bbox,
                method: anchorCell.method,
                conf: anchorCell.conf,
                note: anchorCell.note,
                formula_trace: anchorCell.formula_trace,
                status: rawVal === null || rawVal === undefined || rawVal === '' ? 'empty' : (anchorCell.status || 'extract'),
                raw_status: anchorCell.raw_status,
                revised: tType === '架线地形' ? anchorCell.revised : false,
                old: tType === '架线地形' ? anchorCell.old : undefined,
              }
            : {};
          const merged = {
            ...baseProv,
            ...provExtra,
            ...(extraObj || {}),
            value: rawVal,
          };
          merged.status = T.normalizeCellStatus(merged);
          rowCells[ck] = merged;
        }
        terrainBlocks[tType] = rowCells;
      }

      const pmGen = (pm.generator_transfer && typeof pm.generator_transfer === 'object') ? pm.generator_transfer : null;
      const pmHasGenItems = Boolean(
        pmGen && (
          (Array.isArray(pmGen.vehicle_items) && pmGen.vehicle_items.length > 0)
          || (Array.isArray(pmGen.diesel_items) && pmGen.diesel_items.length > 0)
        )
      );
      const legacyGen = (isSingleProjWorkbook && meta?.generator_transfer && typeof meta.generator_transfer === 'object')
        ? meta.generator_transfer
        : null;
      const genTransfer = pmHasGenItems ? pmGen : (legacyGen || pmGen || null);

      return {
        pid: g.pid,
        index: idx + 1,
        projectName,
        anchorRow,
        segRows: g.segRows,
        meta: pm,
        totalLengthKm,
        terrainBlocks,
        generator_transfer: genTransfer,
      };
    });

    return {
      groups,
      projCount: groups.length,
      segCount: totalSegs,
      totalLengthKm: grandTotalLen,
    };
  }

  function basicInfoTableHTML(columns, rows, meta, td) {
    const activeFlt = T.tableFilter === 'ai_pending' ? 'pending' : (T.tableFilter || 'all');
    const summary = buildBasicProjectGroups(rows, td, meta);
    const groups = summary.groups;
    const propCellMap = getActiveProposalCellMap();

    // 《基本信息》始终 1:1 展示全部母版列（含全部 is_default === true 默认列，不受 T.showDefaults 隐藏限制）
    const { visualCols, renderTokens } = buildBasicVisualColumns(columns);
    const totalLeafCols = visualCols.length;
    const defaultColCount = visualCols.filter(c => c.is_default).length;
    summary.defaultColCount = defaultColCount;
    summary.totalVisualCols = totalLeafCols;

    // 刷新地形与发电机转供单元格索引缓存，保障点击任意格都能完整展示 Provenance 与同屏 PDF 红框
    T._terrainCellMap = new Map();
    T._genCellMap = new Map();

    const lockedCol = (isAiDrawerOpen() && T.aiBarScope === 'column') ? (T.aiBarTargetCol || T.selectedCell?.column || '') : '';
    const thCls = (colKey, extra = '') => `${extra}${colKey ? ' tizi-th-ai-pick' : ''}${colKey && lockedCol === colKey ? ' tizi-th-ai-locked' : ''}`.trim();
    const thAttr = (colKey, label) => colKey
      ? `data-col-key="${escHtml(colKey)}" title="点击锁定「${escHtml(label || colKey)}」列并在右侧 AI 抽屉修改或重提"`
      : '';

    // 1:1 严格还原 line_tizi_template.xlsx 三行合并表头（R1: 基本信息/默认值，R2: 分组/rowspan=2，R3: 叶子列）
    const r1Cells = [];
    let r1i = 0;
    while (r1i < visualCols.length) {
      const c = visualCols[r1i];
      const r1Text = c.header_r1 || (c.is_default ? '默认值' : '基本信息');
      const r1IsDef = Boolean(c.is_default);
      let r1Span = 1;
      while (
        r1i + r1Span < visualCols.length
        && (visualCols[r1i + r1Span].header_r1 || (visualCols[r1i + r1Span].is_default ? '默认值' : '基本信息')) === r1Text
        && Boolean(visualCols[r1i + r1Span].is_default) === r1IsDef
      ) {
        r1Span += 1;
      }
      if (r1i === 0) {
        // 首列 A1 固定在左上角 (0,0)，与 B1..U1 无缝融合为连续的「基本信息」横幅
        r1Cells.push(`<th class="tizi-bi-r1-corner tizi-bi-sticky-corner" data-r1-section="${escHtml(r1Text)}">${escHtml(r1Text)}</th>`);
        if (r1Span > 1) {
          r1Cells.push(`<th colspan="${r1Span - 1}" class="${r1IsDef ? 'tizi-bi-r1-default' : 'tizi-bi-r1-basic'}" data-r1-section="${escHtml(r1Text)}" aria-hidden="true"></th>`);
        }
      } else {
        const defStartCls = c._isDefStart ? ' tizi-bi-def-start' : '';
        const secCls = `${r1IsDef ? 'tizi-bi-r1-default' : 'tizi-bi-r1-basic'}${defStartCls}`;
        r1Cells.push(`<th colspan="${r1Span}" class="${secCls}" data-r1-section="${escHtml(r1Text)}"><span class="tizi-bi-r1-sticky-text">${escHtml(r1Text)}</span></th>`);
      }
      r1i += r1Span;
    }

    const r2Cells = [];
    const r3Cells = [];
    let ci = 0;
    while (ci < visualCols.length) {
      const c = visualCols[ci];
      const r1Text = c.header_r1 || (c.is_default ? '默认值' : '基本信息');
      const r2Text = c.header_r2 || c.group || c.label || c.key;
      const r3Text = c.header_r3 || '';
      if (!r3Text) {
        const isFirstCol = ci === 0 || c.key === '单项工程名称';
        const extra = [
          isFirstCol ? 'tizi-bi-sticky-head tizi-bi-sticky-proj' : '',
          c.is_default ? 'tizi-bi-r2-default tizi-bi-def-single' : 'tizi-bi-r2-basic',
          c._isDefStart ? 'tizi-bi-def-start' : '',
        ].filter(Boolean).join(' ');
        r2Cells.push(`<th rowspan="2" class="${thCls(c.key, extra)}" ${thAttr(c.key, r2Text)}>${escHtml(r2Text)}</th>`);
        ci += 1;
        continue;
      }
      let span = 1;
      while (
        ci + span < visualCols.length
        && (visualCols[ci + span].header_r1 || (visualCols[ci + span].is_default ? '默认值' : '基本信息')) === r1Text
        && (visualCols[ci + span].header_r2 || visualCols[ci + span].group || '') === r2Text
        && Boolean(visualCols[ci + span].header_r3)
        && Boolean(visualCols[ci + span].is_default) === Boolean(c.is_default)
      ) {
        span += 1;
      }
      let grpCls = c.is_default
        ? `tizi-bi-r2-default tizi-bi-grp-default${c._isDefStart ? ' tizi-bi-def-start' : ''}`
        : 'tizi-bi-r2-basic';
      if (!c.is_default) {
        if (r2Text === '线路类型') grpCls += ' tizi-bi-grp-seg';
        else if (r2Text === '运距信息') grpCls += ' tizi-bi-grp-haul';
        else if (r2Text === '地形比例') grpCls += ' tizi-bi-grp-terrain';
      }
      r2Cells.push(`<th colspan="${span}" class="${grpCls}">${escHtml(r2Text)}</th>`);
      for (let k = ci; k < ci + span; k++) {
        const sub = visualCols[k];
        const subText = sub.header_r3 || sub.label || sub.key;
        if (sub.kind === 'terrain_type') {
          r3Cells.push(`<th class="tizi-bi-r3-basic tizi-bi-th-ttype">${escHtml(subText)}</th>`);
        } else if (sub.kind === 'terrain_flat') {
          r3Cells.push(`<th class="tizi-bi-r3-basic tizi-bi-th-flat" title="母版隐含余数 = 100% - 7类地形之和（只读计算，不占母版额外列）">${escHtml(subText)}</th>`);
        } else if (sub.kind === 'terrain_sum') {
          r3Cells.push(`<th class="tizi-bi-r3-basic tizi-bi-th-sum" title="7类地形之和 ≤ 100% 校验">${escHtml(subText)}</th>`);
        } else if (sub.kind === 'terrain_val') {
          r3Cells.push(`<th class="${thCls(sub.key, 'tizi-bi-r3-basic tizi-bi-th-tcol')}" ${thAttr(sub.key, subText)}>${escHtml(subText)}</th>`);
        } else {
          const subExtra = [
            sub.is_default ? 'tizi-bi-r3-default tizi-bi-sub-default' : 'tizi-bi-r3-basic',
            sub._isDefStart ? 'tizi-bi-def-start' : '',
          ].filter(Boolean).join(' ');
          r3Cells.push(`<th class="${thCls(sub.key, subExtra)}" ${thAttr(sub.key, subText)}>${escHtml(subText)}</th>`);
        }
      }
      ci += span;
    }

    const theadHtml = `
      <thead>
        <tr class="tizi-bi-hdr-r1">${r1Cells.join('')}</tr>
        <tr class="tizi-bi-hdr-r2">${r2Cells.join('')}</tr>
        <tr class="tizi-bi-hdr-r3">${r3Cells.join('')}</tr>
      </thead>`;

    const renderEditableCell = (rowObj, colKey, opts = {}) => {
      const c = opts.cellObj || rowObj?.cells?.[colKey] || {};
      const st = T.normalizeCellStatus(c);
      const tType = opts.terrainType || '';
      const pid = opts.pid || '';
      const rowIdx = rowObj.row;
      const cKey = makeCellKey(rowIdx, colKey, tType);
      const isSel = Boolean(
        T.selectedCell
        && T.selectedCell.sheet === T.activeSheet
        && T.selectedCell.row === rowIdx
        && T.selectedCell.column === colKey
        && String(T.selectedCell.terrain_type || '') === tType
      );
      const isEdit = T.editingCellKey === cKey;
      const pItem = !tType ? propCellMap[`${rowIdx}::${colKey}`] : null;
      const showDiff = Boolean(pItem && pItem._checked && !isEdit);
      const isEmpty = c.value === null || c.value === undefined || c.value === '';
      const hasDefVal = opts.defaultValue !== null && opts.defaultValue !== undefined && opts.defaultValue !== '';
      const disp = isEmpty ? '—' : String(c.value);
      const badgeHtml = (!isEdit && !showDiff) ? renderCellBadgeHTML(st, c.value, c.note) : '';
      const numCls = (!isEdit && !showDiff && (opts.numeric || isNumericCellVal(c.value))) ? ' tizi-num' : '';
      const diffCls = showDiff ? (pItem.guardrail_ok === false ? ' tizi-cell-ai-warn' : ' tizi-cell-ai-diff') : '';
      const extraCls = opts.extraCls ? ` ${opts.extraCls}` : '';
      const cls = `tizi-st-${st}${extraCls}${numCls}${diffCls}${isSel ? ' tizi-selected' : ''}`;

      let valHtml;
      if (isEdit) {
        const editVal = isEmpty ? (hasDefVal ? String(opts.defaultValue) : '') : String(c.value);
        valHtml = `<input class="tizi-inline-edit" data-edit-row="${rowIdx}" data-edit-col="${escHtml(colKey)}"${tType ? ` data-edit-terrain-type="${escHtml(tType)}"` : ''}${pid ? ` data-edit-project-id="${escHtml(pid)}"` : ''} value="${escHtml(editVal)}">`;
      } else if (showDiff) {
        const nv = pItem.new_value === null || pItem.new_value === undefined || pItem.new_value === '' ? '空' : String(pItem.new_value);
        valHtml = `<span class="tizi-cell-diff"><span class="tizi-cell-diff-old">${escHtml(disp)}</span><span class="tizi-cell-diff-arr">→</span><strong class="tizi-cell-diff-new">${escHtml(nv)}</strong></span>`;
      } else if (isEmpty && badgeHtml) {
        valHtml = badgeHtml;
      } else if (isEmpty && hasDefVal) {
        valHtml = `<span class="tizi-bi-def-val">${escHtml(String(opts.defaultValue))}</span>`;
      } else {
        valHtml = badgeHtml ? `<span class="tizi-val-wrap"><span>${escHtml(disp)}</span>${badgeHtml}</span>` : `<span class="tizi-bi-val">${escHtml(disp)}</span>`;
      }

      const conflictBtns = (!isEdit && st === 'conflict' && Array.isArray(c.conflict_candidates) && c.conflict_candidates.length)
        ? `<div class="tizi-bi-adopt-list">${c.conflict_candidates
            .filter(cd => cd !== null && cd !== undefined)
            .map(cd => {
              const norm = normalizeConflictCandidate(cd);
              return `<button type="button" class="tizi-bi-adopt-btn" data-adopt-row="${rowIdx}" data-adopt-col="${escHtml(colKey)}" data-adopt-val="${escHtml(norm.value)}" data-adopt-project="${escHtml(pid)}" title="一键采纳该候选值">采纳：${escHtml(norm.label)}</button>`;
            }).join('')}</div>`
        : '';

      const tip = pItem
        ? `AI 预览变更：${disp} → ${pItem.new_value ?? '空'}${pItem.evidence?.page ? `（P${pItem.evidence.page} · ${pItem.evidence.quote || ''}）` : (pItem.note ? `（${pItem.note}）` : '')}`
        : (c.formula_trace || c.note || (isEmpty && hasDefVal ? `母版默认值：${opts.defaultValue}（双击可修改覆写）` : disp));
      const rsAttr = opts.rowspan && opts.rowspan > 1 ? ` rowspan="${opts.rowspan}"` : '';
      const ttAttr = tType ? ` data-terrain-type="${escHtml(tType)}"` : '';
      const pidAttr = pid ? ` data-project-id="${escHtml(pid)}"` : '';
      const extraBody = opts.extraBodyHtml || '';

      return `<td class="${cls}"${rsAttr} data-row="${rowIdx}" data-col="${escHtml(colKey)}"${ttAttr}${pidAttr} title="${escHtml(tip)}">${opts.prefixHtml || ''}${valHtml}${extraBody}${conflictBtns}</td>`;
    };

    const renderEmptySlotCell = (g, col, slotIdx, rowspan = 1) => {
      const slotLabel = BASIC_SLOT_LABELS[slotIdx] || `线路类型${slotIdx + 1}`;
      const slotEditKey = makeEmptySlotKey(g.pid, slotIdx, col.key);
      const isEditSlot = T.editingCellKey === slotEditKey;
      const isSegName = col.key === '线路段名称';
      const slotHint = isSegName ? null : resolveBasicSlotDefault(col, slotIdx, true);
      const hasSlotHint = slotHint !== null && slotHint !== undefined && slotHint !== '';
      const cls = [
        'tizi-bi-empty-slot',
        col.is_default ? 'tizi-td-default' : '',
        col._isDefStart ? 'tizi-bi-def-start' : '',
        rowspan > 1 ? 'tizi-bi-merged-label' : '',
        isSegName ? 'tizi-bi-seg-name tizi-bi-slot-name-cell' : '',
        col.numeric && !isEditSlot ? 'tizi-num' : '',
        isEditSlot ? 'tizi-selected' : '',
      ].filter(Boolean).join(' ');

      let contentHtml;
      if (isEditSlot) {
        const ph = isSegName ? slotLabel : (hasSlotHint ? String(slotHint) : `输入${col.label}`);
        contentHtml = `<input class="tizi-inline-edit tizi-empty-slot-edit" data-empty-slot-edit="1" data-slot-idx="${slotIdx}" data-project-id="${escHtml(g.pid)}" data-edit-col="${escHtml(col.key)}" value="" placeholder="${escHtml(ph)}">`;
      } else if (isSegName) {
        contentHtml = `<span class="tizi-bi-slot-label">${escHtml(slotLabel)}</span>`;
      } else if (hasSlotHint) {
        contentHtml = `<span class="tizi-bi-slot-hint">${escHtml(String(slotHint))}</span>`;
      } else {
        contentHtml = '<span class="tizi-bi-slot-dash">—</span>';
      }

      const tip = isSegName
        ? `母版预留槽位「${slotLabel}」（双击直接输入线路段名称以启用该槽位）`
        : `母版预留槽位「${slotLabel}」· ${col.label}（双击直接填写并自动创建该线路类型）`;
      const rsAttr = rowspan > 1 ? ` rowspan="${rowspan}"` : '';
      return `<td class="${cls}"${rsAttr} data-empty-slot="1" data-slot-idx="${slotIdx}" data-project-id="${escHtml(g.pid)}" data-col="${escHtml(col.key)}" title="${escHtml(tip)}">${contentHtml}</td>`;
    };

    const renderGeneratorSlotCell = (g, anchorRow, col, slotIdx) => {
      const firstRowIdx = anchorRow.row;
      const gt = (g.generator_transfer && typeof g.generator_transfer === 'object') ? g.generator_transfer : {};
      const isVehicle = slotIdx < 6;
      const localIdx = isVehicle ? slotIdx : (slotIdx - 6);
      const kindLabel = isVehicle ? '发电车（台班）' : '柴油发电机（台班）';
      const list = isVehicle
        ? (Array.isArray(gt.vehicle_items) ? gt.vehicle_items : [])
        : (Array.isArray(gt.diesel_items) ? gt.diesel_items : []);
      const item = (localIdx >= 0 && localIdx < list.length && list[localIdx] && typeof list[localIdx] === 'object')
        ? list[localIdx]
        : null;
      const isQty = col.key === BASIC_GEN_QTY_KEY;
      const fieldKey = isQty ? 'qty' : 'price_wan';
      const segRow = slotIdx < g.segRows.length ? g.segRows[slotIdx] : null;
      const segCell = segRow?.cells?.[col.key] || null;
      const segOutVal = (segRow?.out && segRow.out[col.key] !== undefined) ? segRow.out[col.key] : undefined;
      const segVal = (segCell && segCell.value !== undefined) ? segCell.value : segOutVal;
      const itemVal = (item && item[fieldKey] !== undefined) ? item[fieldKey] : undefined;

      let rawVal = null;
      if (itemVal !== undefined && itemVal !== null && itemVal !== '') {
        rawVal = itemVal;
      } else if (segVal !== undefined && segVal !== null && segVal !== '') {
        rawVal = segVal;
      }
      const hasVal = rawVal !== null && rawVal !== undefined && rawVal !== '';

      const pairedQty = (item && item.qty !== undefined && item.qty !== null && item.qty !== '')
        ? item.qty
        : (segRow?.cells?.[BASIC_GEN_QTY_KEY]?.value ?? segRow?.out?.[BASIC_GEN_QTY_KEY] ?? null);
      const missingPrice = !isQty && !hasVal && pairedQty !== null && pairedQty !== '' && Number(pairedQty) > 0;

      const provs = (gt.prov && typeof gt.prov === 'object') ? gt.prov : {};
      const provKey = isVehicle
        ? (isQty ? 'vehicle_qty' : 'vehicle_price')
        : (isQty ? 'diesel_qty' : 'diesel_price');
      const fieldProv = isQty ? item?.prov_qty : item?.prov_price;
      const pMeta = (fieldProv && typeof fieldProv === 'object')
        ? fieldProv
        : ((item?.prov && typeof item.prov === 'object')
            ? item.prov
            : ((provs[provKey] && typeof provs[provKey] === 'object') ? provs[provKey] : {}));
      const extraNote = String(item?.note || pMeta.note || provs.vehicle_qty?.note || provs.vehicle_price?.note || gt.note || '').trim();
      const lineTag = item?.line ? `（${item.line}）` : '';

      let tip;
      if (hasVal) {
        tip = `${kindLabel} #${localIdx + 1}${lineTag}：${rawVal}${col.unit || ''} · ${BASIC_GEN_Q11_TIP}${extraNote ? ` · ${extraNote}` : ''}（双击就地编辑）`;
      } else if (missingPrice) {
        tip = `${kindLabel} #${localIdx + 1}${lineTag} 缺含税单价待补录（严禁静默填0）· ${BASIC_GEN_Q11_TIP}（双击补录）`;
      } else {
        tip = `${kindLabel} #${localIdx + 1} · ${col.label}（双击直接录入，不新增线路类型）`;
      }

      const rawMethod = String(pMeta.method || '').trim();
      const rawFlag = String(pMeta.flag || '').trim();
      const rawProvStatus = String(pMeta.status || '').trim();
      let mappedStatus = '';
      if (rawFlag === 'pending' || rawProvStatus === 'pending') {
        mappedStatus = 'pending';
      } else if (rawProvStatus === 'conflict') {
        mappedStatus = 'conflict';
      } else if (rawMethod === 'manual' || rawMethod === 'ai_chat_rule') {
        mappedStatus = 'manual';
      } else if (rawMethod === 'drawing_select') {
        mappedStatus = 'drawing';
      } else if (rawProvStatus === 'confirmed') {
        mappedStatus = 'extract';
      } else if (rawProvStatus) {
        mappedStatus = rawProvStatus;
      } else if (segCell?.status) {
        mappedStatus = String(segCell.status).trim();
      }
      const isRevised = Boolean(
        (Array.isArray(pMeta.revisions) && pMeta.revisions.length > 0)
        || rawMethod === 'manual'
        || pMeta.revised
        || segCell?.revised
      );
      const hasMetaEv = Array.isArray(pMeta.evidences) && pMeta.evidences.length > 0;
      const hasSegEv = Array.isArray(segCell?.evidences) && segCell.evidences.length > 0;
      const fallbackEvidences = (!hasMetaEv && !hasSegEv && item?.ev)
        ? (Array.isArray(item.ev) ? item.ev : [item.ev])
        : null;

      const cellObj = {
        ...(segCell || {}),
        ...pMeta,
        value: rawVal,
        revised: isRevised,
        ...(fallbackEvidences ? { evidences: fallbackEvidences } : {}),
        ...(rawProvStatus ? { raw_status: rawProvStatus } : {}),
        status: mappedStatus,
        note: (hasVal || missingPrice)
          ? `${BASIC_GEN_Q11_TIP}${extraNote ? `；${extraNote}` : ''}`
          : (pMeta.note || segCell?.note || ''),
      };
      if (pMeta.machine_value !== undefined && cellObj.old === undefined) {
        cellObj.old = pMeta.machine_value;
      }
      if (missingPrice || mappedStatus === 'pending') {
        cellObj.status = 'pending';
      } else if (!hasVal) {
        cellObj.status = 'empty';
      } else {
        cellObj.status = T.normalizeCellStatus(cellObj);
      }
      const st = cellObj.status;

      const gKey = makeGenCellKey(g.pid, firstRowIdx, col.key, slotIdx);
      T._genCellMap.set(gKey, cellObj);

      const isSel = Boolean(
        T.selectedCell
        && T.selectedCell.sheet === T.activeSheet
        && T.selectedCell.row === firstRowIdx
        && T.selectedCell.column === col.key
        && String(T.selectedCell.project_id || '') === String(g.pid)
        && Number(T.selectedCell.gen_slot) === slotIdx
      );
      const isEdit = T.editingCellKey === gKey;
      const badgeHtml = (!isEdit && hasVal) ? renderCellBadgeHTML(st, rawVal, cellObj.note) : '';
      const numCls = (!isEdit && (col.numeric || isNumericCellVal(rawVal))) ? ' tizi-num' : '';
      const cls = [
        `tizi-st-${st}`,
        'tizi-td-default',
        'tizi-bi-gen-cell',
        missingPrice ? 'tizi-bi-gen-warn' : '',
        col._isDefStart ? 'tizi-bi-def-start' : '',
        numCls.trim(),
        isSel ? 'tizi-selected' : '',
      ].filter(Boolean).join(' ');

      let contentHtml;
      if (isEdit) {
        const editVal = hasVal ? String(rawVal) : '';
        contentHtml = `<input class="tizi-inline-edit tizi-gen-slot-edit" data-gen-edit="1" data-edit-row="${firstRowIdx}" data-edit-col="${escHtml(col.key)}" data-edit-project-id="${escHtml(g.pid)}" data-edit-gen-slot="${slotIdx}" value="${escHtml(editVal)}" placeholder="${escHtml(isQty ? '台班数' : '含税单价(万元)')}">`;
      } else if (missingPrice) {
        contentHtml = `<span class="tizi-empty-pend" title="${escHtml(tip)}">待核留空</span>`;
      } else if (!hasVal) {
        contentHtml = '<span class="tizi-bi-slot-dash">—</span>';
      } else {
        contentHtml = badgeHtml
          ? `<span class="tizi-val-wrap"><span>${escHtml(String(rawVal))}</span>${badgeHtml}</span>`
          : `<span class="tizi-bi-val">${escHtml(String(rawVal))}</span>`;
      }

      return `<td class="${cls}" data-gen-slot="${slotIdx}" data-project-id="${escHtml(g.pid)}" data-row="${firstRowIdx}" data-col="${escHtml(col.key)}" title="${escHtml(tip)}">${contentHtml}</td>`;
    };

    const renderTerrainRowCells = (g, anchorRow, tIdx, tSpan) => {
      const tType = TERRAIN_TYPES_ORDER[tIdx];
      const tRowMap = g.terrainBlocks[tType] || {};
      const out = [];
      const syncBtnHtml = tIdx === 0
        ? `<button type="button" class="tizi-bi-sync-btn" data-sync-terrain-project="${escHtml(g.pid)}" title="将本单项工程的架线地形比例一键同步至运输地形与杆塔地形">同步架线→运/杆</button>`
        : '';
      out.push(`<td rowspan="${tSpan}" class="tizi-bi-terrain-lbl"><span>${escHtml(tType)}</span>${syncBtnHtml}</td>`);

      let sum = 0;
      let hasAny = false;
      for (const ck of TERRAIN_MATRIX_COLS) {
        const tCell = tRowMap[ck] || { value: null, status: 'empty' };
        T._terrainCellMap.set(makeCellKey(anchorRow.row, ck, tType), tCell);
        const rawV = tCell.value;
        const num = (rawV !== null && rawV !== undefined && rawV !== '') ? Number(rawV) : NaN;
        if (Number.isFinite(num)) { sum += num; hasAny = true; }
        out.push(renderEditableCell(anchorRow, ck, {
          cellObj: tCell,
          terrainType: tType,
          pid: g.pid,
          rowspan: tSpan,
          numeric: true,
          extraCls: 'tizi-bi-tcell',
        }));
      }

      const sumRound = Math.round(sum * 10) / 10;
      const over100 = hasAny && sumRound > 100.05;
      const flatPct = (hasAny && !over100) ? Math.round(Math.max(0, 100 - sumRound) * 10) / 10 : null;
      const flatDisp = !hasAny ? '—' : (over100 ? '—' : String(flatPct));
      const flatTip = over100
        ? `母版隐含余数 = 100% - 7类地形之和（当前7类之和已达 ${sumRound}% 超过 100%，请修正）`
        : '母版隐含余数 = 100% - 7类地形之和';
      out.push(`<td rowspan="${tSpan}" class="tizi-bi-flat-cell tizi-num${over100 ? ' is-over' : ''}" title="${escHtml(flatTip)}">${escHtml(flatDisp)}</td>`);

      let sumPill;
      if (!hasAny) {
        sumPill = `<span class="tizi-bi-sum-pill muted" title="尚未填写该类地形比例">待填</span>`;
      } else if (over100) {
        sumPill = `<span class="tizi-bi-sum-pill over" title="7类地形之和为 ${sumRound}%，超过 100%，请核对修正">⚠ 超100%</span>`;
      } else {
        sumPill = `<span class="tizi-bi-sum-pill ok" title="7类地形之和 ${sumRound}% + 平地* ${flatPct}% = 100%">100% ✓</span>`;
      }
      out.push(`<td rowspan="${tSpan}" class="tizi-bi-sum-cell">${sumPill}</td>`);
      return out.join('');
    };

    if (!groups.length) {
      const hasFilter = (T.tableFilter && T.tableFilter !== 'all')
        || (T.activeProjectFilter && T.activeProjectFilter !== 'all')
        || Boolean(String(T.tableSearch || '').trim());
      const emptyMsg = hasFilter
        ? '当前筛选条件下《基本信息》无匹配记录。<button type="button" class="link-button" id="tiziBasicResetFilterBtn" style="margin-left:6px">重置筛选</button>'
        : '暂无《基本信息》提取结果。';
      const emptyTable = `<table class="tizi-table tizi-basic-table tizi-bi-table${activeFlt === 'blank' ? ' flt-blank' : ''}">${theadHtml}<tbody><tr><td colspan="${totalLeafCols}" class="empty">${emptyMsg}</td></tr></tbody></table>`;
      return { html: emptyTable, summary };
    }

    const bodiesHtml = groups.map((g, gIdx) => {
      const segRows = g.segRows;
      const anchorRow = g.anchorRow;
      // 1:1 严格遵循 line_tizi_template.xlsx R4:R15 每单项工程固定 12 行母版槽位（线路类型一~十二）
      const R = Math.max(12, segRows.length);
      const humanVal = parseFloat(anchorRow?.cells?.['人力运距（km）']?.value);
      const carCell = anchorRow?.cells?.['汽车运距（km）'] || {};
      const carStatus = T.normalizeCellStatus(carCell);
      const carVal = parseFloat(carCell.value);
      const carIsWarn = carStatus === 'conflict'
        || (Number.isFinite(carVal) && carVal > 0 && ((Number.isFinite(humanVal) && carVal < humanVal) || carVal < 0.2));
      const carWarnHtml = carIsWarn
        ? `<div class="tizi-haul-warn-pill" title="汽车运距小于人力运距或疑似 m→km 单位笔误，请核对候选值或双击修正">⚠ 疑似单位笔误，请核对候选</div>`
        : '';

      const projSubHtml = `<div class="tizi-bi-proj-foot">
        <span class="tizi-bi-proj-meta">${segRows.length}/12 段 · ${escHtml(fmtKm(g.totalLengthKm))} km</span>
        <button type="button" class="tizi-bi-add-seg-btn" data-add-seg-project="${escHtml(g.pid)}" ${segRows.length >= 12 ? 'disabled title="已达母版单工程 12 条线路类型上限"' : 'title="为本单项工程新增一条线路类型子段"'}>+ 加线路类型 (${segRows.length}/12)</button>
      </div>`;

      const trList = [];
      for (let i = 0; i < R; i++) {
        const parts = [];
        for (const tok of renderTokens) {
          if (tok.type === 'terrain_block') {
            // 3 类地形严格 4 + 4 + 4 划分 12 行（架线 0..3、运输 4..7、杆塔 8..R-1）
            if (i === 0) {
              parts.push(renderTerrainRowCells(g, anchorRow, 0, 4));
            } else if (i === 4) {
              parts.push(renderTerrainRowCells(g, anchorRow, 1, 4));
            } else if (i === 8) {
              parts.push(renderTerrainRowCells(g, anchorRow, 2, R - 8));
            }
            continue;
          }

          const col = tok.col;
          if (col.scope === 'project') {
            if (i !== 0) continue;
            if (col.key === '单项工程名称') {
              parts.push(renderEditableCell(anchorRow, col.key, {
                rowspan: R,
                pid: g.pid,
                extraCls: 'tizi-bi-sticky-col tizi-bi-sticky-proj tizi-bi-proj-cell',
                prefixHtml: `<span class="tizi-bi-proj-idx">#${g.index}</span>`,
                extraBodyHtml: projSubHtml,
              }));
            } else if (col.key === '汽车运距（km）') {
              parts.push(renderEditableCell(anchorRow, col.key, {
                rowspan: R,
                pid: g.pid,
                numeric: true,
                defaultValue: col.default_value,
                extraCls: `tizi-bi-haul-cell${carIsWarn ? ' is-haul-warn' : ''}`,
                extraBodyHtml: carWarnHtml,
              }));
            } else if (col.key === '人力运距（km）') {
              parts.push(renderEditableCell(anchorRow, col.key, {
                rowspan: R,
                pid: g.pid,
                numeric: true,
                defaultValue: col.default_value,
                extraCls: 'tizi-bi-haul-cell',
              }));
            } else {
              const pCls = [
                col.is_default ? 'tizi-td-default tizi-bi-proj-def-cell' : 'tizi-bi-proj-meta-cell',
                col._isDefStart ? 'tizi-bi-def-start' : '',
              ].filter(Boolean).join(' ');
              parts.push(renderEditableCell(anchorRow, col.key, {
                rowspan: R,
                pid: g.pid,
                numeric: col.numeric,
                defaultValue: col.default_value,
                extraCls: pCls,
              }));
            }
          } else {
            // scope === 'segment'
            if (col.key === BASIC_GEN_TYPE_KEY) {
              const mergeInfo = resolveRowMergeSlot(col, i, R);
              if (mergeInfo.skip) continue;
              const genTypeLabel = i < 6 ? '发电车（台班）' : '柴油发电机（台班）';
              const genTypeTip = i < 6
                ? '母版 CS4:CS9 发电车转供类别（台班）· 按《线路停电及转供电报告》核认'
                : '母版 CS10:CS15 柴油发电机转供类别（台班）· 按《线路停电及转供电报告》核认';
              parts.push(`<td rowspan="${mergeInfo.rowspan}" class="tizi-td-default tizi-bi-gen-type${col._isDefStart ? ' tizi-bi-def-start' : ''}" data-col="${escHtml(col.key)}" data-project-id="${escHtml(g.pid)}" title="${escHtml(genTypeTip)}">${escHtml(genTypeLabel)}</td>`);
              continue;
            }
            if (col.key === BASIC_GEN_QTY_KEY || col.key === BASIC_GEN_PRICE_KEY) {
              if (i < 12) {
                parts.push(renderGeneratorSlotCell(g, anchorRow, col, i));
              } else {
                parts.push(`<td class="tizi-td-default tizi-bi-empty-slot" data-col="${escHtml(col.key)}" data-project-id="${escHtml(g.pid)}"><span class="tizi-bi-slot-dash">—</span></td>`);
              }
              continue;
            }
            const mergeInfo = resolveRowMergeSlot(col, i, R);
            if (mergeInfo.skip) continue;
            if (i < segRows.length) {
              const sr = segRows[i];
              const sCls = [
                col.key === '线路段名称' ? 'tizi-bi-seg-name' : '',
                col.is_default ? 'tizi-td-default' : '',
                col._isDefStart ? 'tizi-bi-def-start' : '',
                mergeInfo.rowspan > 1 ? 'tizi-bi-merged-label' : '',
              ].filter(Boolean).join(' ');
              parts.push(renderEditableCell(sr, col.key, {
                pid: g.pid,
                rowspan: mergeInfo.rowspan,
                numeric: col.numeric,
                defaultValue: resolveBasicSlotDefault(col, i, false),
                extraCls: sCls,
              }));
            } else {
              parts.push(renderEmptySlotCell(g, col, i, mergeInfo.rowspan));
            }
          }
        }

        const trRowIdx = i < segRows.length ? segRows[i].row : anchorRow.row;
        const trClasses = [
          i === 0 ? 'tizi-bi-first-row' : '',
          i >= segRows.length ? 'tizi-bi-slot-row' : '',
          (i === 4 || i === 8) ? 'tizi-bi-tband-start' : '',
        ].filter(Boolean).join(' ');
        trList.push(`<tr data-tr-row="${trRowIdx}" data-slot-row="${i}"${trClasses ? ` class="${trClasses}"` : ''}>${parts.join('')}</tr>`);
      }

      return `<tbody class="tizi-bi-proj-block${gIdx % 2 === 1 ? ' is-alt' : ''}" data-project-id="${escHtml(g.pid)}">${trList.join('')}</tbody>`;
    }).join('');

    const tableMarkup = `<table class="tizi-table tizi-basic-table tizi-bi-table${activeFlt === 'blank' ? ' flt-blank' : ''}">${theadHtml}${bodiesHtml}</table>`;
    return { html: tableMarkup, summary };
  }

  T._buildBasicInfoTableHTML = basicInfoTableHTML;

  // =========================================================================
  // 《杆塔明细表》1:1 母版 58 物理列三行合并表头、三列冻结、按单项工程分组小计、
  // 表内 BC:BF 在线监测、同塔多跨越续行与母版下拉枚举编辑
  // =========================================================================
  const TOWER_ANGLE_COL = T.TOWER_ANGLE_COL || '线路转角度数（耐张），直线塔不填';
  const TOWER_MONITOR_COL_SET = new Set([
    '在线监测装置.装置类型',
    '在线监测装置.装置数量',
    '在线监测装置.安装组件类型',
    '在线监测装置.组件数量',
  ]);
  const TOWER_CROSSING_COL_KEYS = [
    '交叉跨越.障碍物种类',
    '交叉跨越.电压等级',
    '交叉跨越.回路类型',
    '交叉跨越.跨越方式',
    '交叉跨越.跨越数量',
  ];
  const TOWER_CROSSING_COL_SET = new Set(TOWER_CROSSING_COL_KEYS);
  const TOWER_CROSSING_SHORT_MAP = {
    '交叉跨越.障碍物种类': 'obstacle',
    '交叉跨越.电压等级': 'voltage',
    '交叉跨越.回路类型': 'circuit',
    '交叉跨越.跨越方式': 'method',
    '交叉跨越.跨越数量': 'count',
  };
  const TOWER_JUMP_SECTIONS = [
    { id: 'core', label: '核心 A:J', colKey: '线路段名称', scrollZero: true },
    { id: 'ground', label: '接地 K:N', colKey: '接地装置.型号' },
    { id: 'cross', label: '跨越 O:S', colKey: '交叉跨越.障碍物种类' },
    { id: 'def_common', label: '常用默认 T:Z', colKey: '杆塔类型' },
    { id: 'def_tower', label: '杆型/拉线 AA:AV', colKey: '特殊跨越.跨越架横担上部高度(m)' },
    { id: 'def_ground', label: '接地默认 AW:BB', colKey: '水平接地体.类型' },
    { id: 'def_monitor', label: '监测 BC:BF', colKey: '在线监测装置.装置类型' },
  ];
  const TOWER_NUMERIC_UNITS = new Set(['m', 't', 'kg', 'mm', 'mm2', '㎡', 'm³', '°', '处', '基', '根', '套', '段']);
  const TOWER_NUMERIC_NAME_RE = /[(（](?:m|t|kg|mm|mm2|㎡|m³|°|处|基)[)）]|(?:基数|全高|全重|螺栓|根开|长度|埋深|重量|数量|分段数|根数|高度|跨度|槽宽|开挖量|灌注)/;

  function makeMonitorCellKey(pid, rowIdx, colKey, slotIdx) {
    return `mon::${String(pid || '')}::${Number(rowIdx)}::${String(colKey || '')}::${Number(slotIdx)}`;
  }

  function makeCrossingCellKey(rowIdx, crossIdx, colKey) {
    return `cross::${Number(rowIdx)}::${Number(crossIdx)}::${String(colKey || '')}`;
  }

  function readCrossingField(item, colKey) {
    if (!item || typeof item !== 'object') return null;
    if (colKey in item && item[colKey] !== undefined) return item[colKey];
    const shortKey = TOWER_CROSSING_SHORT_MAP[colKey];
    if (shortKey && shortKey in item && item[shortKey] !== undefined) return item[shortKey];
    return null;
  }

  function isTowerColNumeric(col) {
    if (!col) return false;
    if (col.numeric === true) return true;
    const u = String(col.unit || '').trim();
    if (u && TOWER_NUMERIC_UNITS.has(u)) return true;
    if (Array.isArray(col.options) && col.options.length) return false;
    return TOWER_NUMERIC_NAME_RE.test(String(col.header_r3 || col.label || col.key || ''));
  }

  function buildTowerVisualColumns(rawColumns) {
    const src = Array.isArray(rawColumns) ? rawColumns : [];
    const visualCols = [];
    const seen = new Set();
    for (const raw of src) {
      if (!raw || !raw.key) continue;
      // 《杆塔明细表》已按单项工程分 <tbody> 展示，隐藏冗余的虚拟「单项工程名称」列
      if (isProjectLinkColumn(raw) || (raw.virtual === true && raw.col_idx === null)) continue;
      if (seen.has(raw.key)) continue;
      seen.add(raw.key);
      const isDef = Boolean(raw.is_default || (raw.col_idx !== null && raw.col_idx !== undefined && Number(raw.col_idx) >= 20));
      const grp = String(raw.group || '').trim();
      const lbl = String(raw.label || raw.key).trim();
      const headerR1 = String(raw.header_r1 || (isDef ? '默认值' : '杆塔明细表')).trim();
      const headerR2 = raw.header_r2 !== undefined && raw.header_r2 !== null && String(raw.header_r2).trim() !== ''
        ? String(raw.header_r2).trim()
        : (grp || lbl);
      const rawR3 = raw.header_r3 !== undefined && raw.header_r3 !== null ? String(raw.header_r3).trim() : (grp ? lbl : '');
      const isStandalone = !rawR3 || rawR3 === headerR2;
      const headerR3 = isStandalone ? '' : rawR3;
      const opts = Array.isArray(raw.options) && raw.options.length ? raw.options.map(v => String(v)) : null;
      visualCols.push({
        key: String(raw.key),
        label: headerR3 || headerR2 || lbl,
        col_idx: raw.col_idx ?? (visualCols.length + 1),
        group: grp,
        header_r1: headerR1,
        header_r2: headerR2,
        header_r3: headerR3,
        is_standalone: isStandalone,
        is_default: isDef,
        scope: String(raw.scope || (TOWER_MONITOR_COL_SET.has(raw.key) ? 'project_monitor' : 'tower')),
        unit: String(raw.unit || ''),
        default_value: raw.default_value !== undefined ? raw.default_value : null,
        options: opts,
        numeric: isTowerColNumeric({ ...raw, options: opts, header_r3: headerR3 }),
        _isDefStart: false,
        _freezeIdx: -1,
      });
    }
    const firstDef = visualCols.find(c => c.is_default);
    if (firstDef) firstDef._isDefStart = true;
    if (visualCols[0]) visualCols[0]._freezeIdx = 1; // A 线路段名称
    if (visualCols[1]) visualCols[1]._freezeIdx = 2; // B 杆塔号
    return visualCols;
  }

  function renderSelectControlHTML(options, curVal, attrsStr, allowBlank = true) {
    const curStr = (curVal === null || curVal === undefined) ? '' : String(curVal);
    const list = [];
    const seen = new Set();
    if (curStr && !options.includes(curStr)) {
      list.push(curStr);
      seen.add(curStr);
    }
    for (const o of options) {
      const s = String(o ?? '');
      if (!s || seen.has(s)) continue;
      seen.add(s);
      list.push(s);
    }
    const blankOpt = allowBlank ? `<option value=""${curStr === '' ? ' selected' : ''}>（留空）</option>` : '';
    const optsHtml = list.map(o => `<option value="${escHtml(o)}"${o === curStr ? ' selected' : ''}>${escHtml(o)}</option>`).join('');
    return `<select ${attrsStr}>${blankOpt}${optsHtml}</select>`;
  }

  function extractSegmentNamesFromProject(projObj) {
    const out = [];
    const seen = new Set();
    const pushSeg = raw => {
      let s = '';
      if (typeof raw === 'string') s = raw.trim();
      else if (raw && typeof raw === 'object') {
        s = String(raw.segment_name || raw.name || raw['线路段名称'] || raw.label || '').trim();
      }
      if (s && !seen.has(s)) { seen.add(s); out.push(s); }
    };
    if (Array.isArray(projObj?.segments)) projObj.segments.forEach(pushSeg);
    if (Array.isArray(projObj?.segment_names)) projObj.segment_names.forEach(pushSeg);
    return out;
  }

  function buildTowerProjectGroups(rows, td, meta) {
    const rawProjects = (Array.isArray(td?.projects) && td.projects.length)
      ? td.projects
      : ((typeof T.getProjectsList === 'function' ? T.getProjectsList() : []) || []);
    const projectStatsMap = (td?.project_stats && typeof td.project_stats === 'object') ? td.project_stats : {};
    const monitorsByProj = (meta?.online_monitors_by_project && typeof meta.online_monitors_by_project === 'object')
      ? meta.online_monitors_by_project
      : ((td?.online_monitors_by_project && typeof td.online_monitors_by_project === 'object') ? td.online_monitors_by_project : {});

    const projById = new Map();
    const projByName = new Map();
    const projOrderIdx = new Map();
    rawProjects.forEach((p, idx) => {
      if (!p || typeof p !== 'object') return;
      const pid = String(p.project_id || '').trim();
      const pname = String(p.project_name || '').trim();
      if (pid) { projById.set(pid, p); projOrderIdx.set(pid, idx); }
      if (pname) projByName.set(pname, p);
    });

    const groupsMap = new Map();
    const encounterOrder = [];
    let synthSeq = 0;
    const synthByName = new Map();

    for (const r of (rows || [])) {
      let pid = String(r.project_id || '').trim();
      const rowProjName = String(r.cells?.['单项工程名称']?.value || r.cells?.['所属单项工程']?.value || '').trim();
      if (!pid && rowProjName && projByName.has(rowProjName)) {
        pid = String(projByName.get(rowProjName).project_id || '').trim();
      }
      if (!pid && r.sub_project_idx !== undefined && r.sub_project_idx !== null && r.sub_project_idx !== '') {
        pid = `proj_${r.sub_project_idx}`;
      }
      if (!pid) {
        const nk = rowProjName || '__default__';
        if (!synthByName.has(nk)) {
          synthSeq += 1;
          synthByName.set(nk, nk === '__default__' ? 'proj_1' : `proj_s_${synthSeq}`);
        }
        pid = synthByName.get(nk);
      }
      if (!groupsMap.has(pid)) {
        groupsMap.set(pid, {
          pid,
          meta: projById.get(pid) || (rowProjName ? projByName.get(rowProjName) : null) || {},
          rows: [],
        });
        encounterOrder.push(pid);
      }
      groupsMap.get(pid).rows.push(r);
    }

    const sortedPids = [...encounterOrder].sort((a, b) => {
      const ia = projOrderIdx.has(a) ? projOrderIdx.get(a) : 999999;
      const ib = projOrderIdx.has(b) ? projOrderIdx.get(b) : 999999;
      if (ia !== ib) return ia - ib;
      return encounterOrder.indexOf(a) - encounterOrder.indexOf(b);
    });

    const isSingleProj = sortedPids.length === 1;
    let grandTowers = 0;
    let grandWeightT = 0;

    const groups = sortedPids.map((pid, idx) => {
      const g = groupsMap.get(pid);
      const pm = g.meta || {};
      const srvStats = (projectStatsMap[pid] && typeof projectStatsMap[pid] === 'object') ? projectStatsMap[pid] : null;

      // 计算前端兜底统计（当服务端 project_stats 缺席时）
      let calcTowers = 0;
      let calcWeight = 0;
      let calcBolt = 0;
      let calcGround = 0;
      let calcCross = 0;
      let calcPending = 0;
      let calcConflict = 0;
      const rowSegs = [];
      const rowSegSet = new Set();
      for (const r of g.rows) {
        const baseN = Number(r.cells?.['基数']?.value);
        calcTowers += Number.isFinite(baseN) ? baseN : 1;
        const w = Number(r.cells?.['杆塔.全重(t)']?.value);
        if (Number.isFinite(w)) calcWeight += w;
        const b = Number(r.cells?.['地脚螺栓（kg）']?.value);
        if (Number.isFinite(b)) calcBolt += b;
        const gw = Number(r.cells?.['接地装置.常规接地镀锌接地材料重量（t）']?.value);
        if (Number.isFinite(gw)) calcGround += gw;
        if (Array.isArray(r.crossing_items) && r.crossing_items.length) {
          for (const ci of r.crossing_items) {
            const cn = Number(readCrossingField(ci, '交叉跨越.跨越数量'));
            if (Number.isFinite(cn)) calcCross += cn;
          }
        } else {
          const cn = Number(r.cells?.['交叉跨越.跨越数量']?.value);
          if (Number.isFinite(cn)) calcCross += cn;
        }
        const sn = String(r.cells?.['线路段名称']?.value || '').trim();
        if (sn && !rowSegSet.has(sn)) { rowSegSet.add(sn); rowSegs.push(sn); }
        for (const cObj of Object.values(r.cells || {})) {
          const st = T.normalizeCellStatus(cObj);
          if (st === 'conflict') calcConflict += 1;
          else if (st === 'pending' || st === 'ai_pending') calcPending += 1;
        }
      }

      const projectName = String(
        srvStats?.project_name
        || pm.project_name
        || g.rows[0]?.cells?.['单项工程名称']?.value
        || `单项工程 #${idx + 1}`
      ).trim();
      const voltageKv = String(srvStats?.voltage_kv || pm.voltage_kv || '').trim();

      // 严格限定在当前单项工程内的线路段下拉候选
      const segCandidates = [];
      const segSeen = new Set();
      const addSeg = s => {
        const v = String(s || '').trim();
        if (v && !segSeen.has(v)) { segSeen.add(v); segCandidates.push(v); }
      };
      extractSegmentNamesFromProject(pm).forEach(addSeg);
      if (Array.isArray(srvStats?.segments)) srvStats.segments.forEach(addSeg);
      if (!segCandidates.length) rowSegs.forEach(addSeg);

      const stats = {
        project_id: pid,
        project_name: projectName,
        voltage_kv: voltageKv,
        tower_count: srvStats?.tower_count ?? calcTowers,
        total_weight_t: srvStats?.total_weight_t ?? calcWeight,
        angle_weight_t: srvStats?.angle_weight_t ?? null,
        pole_weight_t: srvStats?.pole_weight_t ?? null,
        bolt_kg: srvStats?.bolt_kg ?? calcBolt,
        ground_weight_t: srvStats?.ground_weight_t ?? calcGround,
        crossing_count: srvStats?.crossing_count ?? calcCross,
        pending_count: srvStats?.pending_count ?? calcPending,
        conflict_count: srvStats?.conflict_count ?? calcConflict,
        segments: segCandidates,
      };

      grandTowers += Number(stats.tower_count || 0);
      grandWeightT += Number(stats.total_weight_t || 0);

      let monData = monitorsByProj[pid];
      if (!monData && isSingleProj && meta?.online_monitors && typeof meta.online_monitors === 'object') {
        monData = meta.online_monitors;
      }
      if (!monData || typeof monData !== 'object') {
        monData = { devices: [], components: [], total_device_qty: 0, components_itemized: false };
      }

      return {
        pid,
        index: idx + 1,
        projectName,
        voltageKv,
        meta: pm,
        rows: g.rows,
        stats,
        segments: segCandidates,
        monitorData: monData,
      };
    });

    return {
      groups,
      projCount: groups.length,
      towerCount: grandTowers,
      totalWeightT: grandWeightT,
    };
  }

  function towerTableHTML(columns, rows, meta, td) {
    const activeFlt = T.tableFilter === 'ai_pending' ? 'pending' : (T.tableFilter || 'all');
    const propCellMap = getActiveProposalCellMap();
    const allVisualCols = buildTowerVisualColumns(columns);
    const colFilt = filterEmptyDefaultVisualCols(allVisualCols, rows, Boolean(T.collapseEmptyDefaultCols), propCellMap);
    const visualCols = colFilt.cols;
    const totalVisualCols = visualCols.length + 1; // # + 视觉列
    const defaultColCount = visualCols.filter(c => c.is_default).length;
    const summary = buildTowerProjectGroups(rows, td, meta);
    summary.defaultColCount = defaultColCount;
    summary.totalDefaultColCount = colFilt.totalDefaultCount;
    summary.emptyDefaultColCount = colFilt.emptyDefaultCount;
    summary.hiddenEmptyDefaultCols = colFilt.hiddenCount;
    summary.totalVisualCols = totalVisualCols;
    summary.physicalCols = allVisualCols.length;

    T._monitorCellMap = new Map();
    T._towerColMap = new Map();
    T._towerGroupSegments = new Map();
    for (const c of visualCols) T._towerColMap.set(c.key, c);
    for (const g of summary.groups) T._towerGroupSegments.set(g.pid, g.segments);

    const lockedCol = (isAiDrawerOpen() && T.aiBarScope === 'column') ? (T.aiBarTargetCol || T.selectedCell?.column || '') : '';
    const thCls = (colKey, extra = '') => `${extra}${colKey ? ' tizi-th-ai-pick' : ''}${colKey && lockedCol === colKey ? ' tizi-th-ai-locked' : ''}`.trim();
    const thAttr = (col) => `data-col-key="${escHtml(col.key)}" data-col-idx="${escHtml(col.col_idx ?? '')}" title="点击锁定「${escHtml(col.header_r3 || col.header_r2 || col.label || col.key)}」列并在右侧 AI 抽屉修改或重提"`;

    // ---- 1:1 三行合并表头 (R1: 杆塔明细表 / 默认值; R2: 分组或 rowspan=2; R3: 叶子列) ----
    const r1Cells = [];
    let r1i = 0;
    while (r1i < visualCols.length) {
      const c = visualCols[r1i];
      const r1Text = c.header_r1 || (c.is_default ? '默认值' : '杆塔明细表');
      const r1IsDef = Boolean(c.is_default);
      let r1Span = 1;
      while (
        r1i + r1Span < visualCols.length
        && (visualCols[r1i + r1Span].header_r1 || (visualCols[r1i + r1Span].is_default ? '默认值' : '杆塔明细表')) === r1Text
        && Boolean(visualCols[r1i + r1Span].is_default) === r1IsDef
      ) {
        r1Span += 1;
      }
      if (r1i === 0) {
        // 含前导 # 列在内共 1 + r1Span 列；前 3 列（# + A + B）作为左上角固定拐角无缝拼接
        const totalBand = 1 + r1Span;
        const cornerSpan = Math.min(3, totalBand);
        r1Cells.push(`<th colspan="${cornerSpan}" class="tizi-tw-r1-corner tizi-tw-sticky-corner" data-r1-section="${escHtml(r1Text)}">${escHtml(r1Text)}</th>`);
        if (totalBand > cornerSpan) {
          r1Cells.push(`<th colspan="${totalBand - cornerSpan}" class="${r1IsDef ? 'tizi-tw-r1-default' : 'tizi-tw-r1-core'}" data-r1-section="${escHtml(r1Text)}" aria-hidden="true"></th>`);
        }
      } else {
        const defStartCls = c._isDefStart ? ' tizi-tw-def-start' : '';
        const secCls = `${r1IsDef ? 'tizi-tw-r1-default' : 'tizi-tw-r1-core'}${defStartCls}`;
        r1Cells.push(`<th colspan="${r1Span}" class="${secCls}" data-r1-section="${escHtml(r1Text)}"><span class="tizi-bi-r1-sticky-text tizi-tw-r1-sticky-text">${escHtml(r1Text)}</span></th>`);
      }
      r1i += r1Span;
    }

    const r2Cells = [`<th rowspan="2" class="tizi-tw-r2-core tizi-tw-sticky-head tizi-tw-sticky-0">#</th>`];
    const r3Cells = [];
    let ci = 0;
    while (ci < visualCols.length) {
      const c = visualCols[ci];
      const r1Text = c.header_r1 || (c.is_default ? '默认值' : '杆塔明细表');
      const r2Text = c.header_r2 || c.label || c.key;
      if (c.is_standalone) {
        const freezeCls = c._freezeIdx === 1
          ? 'tizi-tw-sticky-head tizi-tw-sticky-1'
          : (c._freezeIdx === 2 ? 'tizi-tw-sticky-head tizi-tw-sticky-2' : '');
        const extra = [
          freezeCls,
          c.is_default ? 'tizi-tw-r2-default' : 'tizi-tw-r2-core',
          c._isDefStart ? 'tizi-tw-def-start' : '',
        ].filter(Boolean).join(' ');
        r2Cells.push(`<th rowspan="2" class="${thCls(c.key, extra)}" ${thAttr(c)}>${escHtml(r2Text)}</th>`);
        ci += 1;
        continue;
      }
      let span = 1;
      while (
        ci + span < visualCols.length
        && !visualCols[ci + span].is_standalone
        && (visualCols[ci + span].header_r1 || (visualCols[ci + span].is_default ? '默认值' : '杆塔明细表')) === r1Text
        && (visualCols[ci + span].header_r2 || '') === r2Text
        && Boolean(visualCols[ci + span].is_default) === Boolean(c.is_default)
      ) {
        span += 1;
      }
      const grpCls = [
        c.is_default ? 'tizi-tw-r2-default' : 'tizi-tw-r2-core',
        c._isDefStart ? 'tizi-tw-def-start' : '',
      ].filter(Boolean).join(' ');
      r2Cells.push(`<th colspan="${span}" class="${grpCls}" data-r2-group="${escHtml(r2Text)}">${escHtml(r2Text)}</th>`);
      for (let k = ci; k < ci + span; k++) {
        const sub = visualCols[k];
        const subText = sub.header_r3 || sub.label || sub.key;
        const subExtra = [
          sub.is_default ? 'tizi-tw-r3-default' : 'tizi-tw-r3-core',
          sub._isDefStart ? 'tizi-tw-def-start' : '',
        ].filter(Boolean).join(' ');
        r3Cells.push(`<th class="${thCls(sub.key, subExtra)}" ${thAttr(sub)}>${escHtml(subText)}</th>`);
      }
      ci += span;
    }

    const theadHtml = `
      <thead>
        <tr class="tizi-tw-hdr-r1">${r1Cells.join('')}</tr>
        <tr class="tizi-tw-hdr-r2">${r2Cells.join('')}</tr>
        <tr class="tizi-tw-hdr-r3">${r3Cells.join('')}</tr>
      </thead>`;

    if (!summary.groups.length) {
      const hasFilter = (T.tableFilter && T.tableFilter !== 'all')
        || (T.activeProjectFilter && T.activeProjectFilter !== 'all')
        || Boolean(String(T.tableSearch || '').trim());
      const emptyMsg = hasFilter
        ? '当前筛选条件下《杆塔明细表》无匹配记录。<button type="button" class="link-button" id="tiziBasicResetFilterBtn" style="margin-left:6px">重置筛选</button>'
        : (td.missing_source ? escHtml(td.missing_source) : '暂无《杆塔明细表》提取结果。');
      const emptyTable = `<table class="tizi-table tizi-tw-table${activeFlt === 'blank' ? ' flt-blank' : ''}">${theadHtml}<tbody id="tiziMainTbody"><tr><td colspan="${totalVisualCols}" class="empty">${emptyMsg}</td></tr></tbody></table>`;
      return { html: emptyTable, summary, deferredEntries: [], renderEntry: null };
    }

    // ---- 在线监测表内单元格渲染（BC:BF 按单项工程隔离展示在各工程前若干行） ----
    const renderMonitorCell = (g, r, col, slotIdx) => {
      const mon = g.monitorData || {};
      const devices = Array.isArray(mon.devices) ? mon.devices : [];
      const components = Array.isArray(mon.components) ? mon.components : [];
      const dev = slotIdx < devices.length ? devices[slotIdx] : null;
      const comp = slotIdx < components.length ? components[slotIdx] : null;

      let rawVal = null;
      let provObj = {};
      let isPendingCompQty = false;
      let fallbackDefault = null;

      if (col.key === '在线监测装置.装置类型') {
        rawVal = dev?.device_type ?? null;
        provObj = dev?.prov_type || dev?.prov || {};
      } else if (col.key === '在线监测装置.装置数量') {
        rawVal = dev?.qty ?? null;
        provObj = dev?.prov_qty || dev?.prov || {};
        if (slotIdx === 0 && devices.length === 0) fallbackDefault = 0;
      } else if (col.key === '在线监测装置.安装组件类型') {
        rawVal = comp?.component_type ?? null;
        provObj = comp?.prov || {};
      } else if (col.key === '在线监测装置.组件数量') {
        const q = comp?.qty;
        const isFormulaSum = typeof q === 'string' && q.trim().startsWith('=SUM');
        rawVal = isFormulaSum ? null : (q ?? null);
        provObj = comp?.prov || {};
        if (comp && (rawVal === null || rawVal === undefined || rawVal === '') && devices.length > 0) {
          isPendingCompQty = true;
        }
        if (slotIdx === 0 && devices.length === 0 && components.length === 0) fallbackDefault = 0;
      }

      const hasVal = rawVal !== null && rawVal !== undefined && rawVal !== '';
      const cellObj = {
        ...(provObj && typeof provObj === 'object' ? provObj : {}),
        value: rawVal,
        note: (provObj?.note)
          || (isPendingCompQty ? '清册未单列安装组件数量，保守留空待人工核认（Q12防翻倍保护，双击补录）'
            : `本单项工程在线监测第 ${slotIdx + 1} 槽位（双击就地编辑）`),
      };
      if (isPendingCompQty) cellObj.status = 'pending';
      else if (!hasVal) cellObj.status = 'empty';
      else cellObj.status = T.normalizeCellStatus(cellObj);
      const st = cellObj.status;

      const mKey = makeMonitorCellKey(g.pid, r.row, col.key, slotIdx);
      T._monitorCellMap.set(mKey, cellObj);

      const isSel = Boolean(
        T.selectedCell
        && T.selectedCell.sheet === T.activeSheet
        && T.selectedCell.row === r.row
        && T.selectedCell.column === col.key
        && String(T.selectedCell.project_id || '') === String(g.pid)
        && Number(T.selectedCell.monitor_slot) === slotIdx
      );
      const isEdit = T.editingCellKey === mKey;
      const numCls = (!isEdit && (col.numeric || isNumericCellVal(rawVal))) ? ' tizi-num' : '';
      const cls = [
        `tizi-st-${st}`,
        'tizi-td-default',
        'tizi-tw-mon-cell',
        isPendingCompQty ? 'tizi-tw-mon-warn' : '',
        numCls.trim(),
        isSel ? 'tizi-selected' : '',
      ].filter(Boolean).join(' ');

      let contentHtml;
      if (isEdit) {
        const attrs = `class="tizi-inline-edit${col.options ? ' tizi-inline-select' : ''} tizi-mon-slot-edit" data-mon-edit="1" data-edit-row="${r.row}" data-edit-col="${escHtml(col.key)}" data-edit-project-id="${escHtml(g.pid)}" data-edit-mon-slot="${slotIdx}"`;
        if (Array.isArray(col.options) && col.options.length) {
          contentHtml = renderSelectControlHTML(col.options, rawVal, attrs, true);
        } else {
          contentHtml = `<input ${attrs} value="${escHtml(hasVal ? String(rawVal) : '')}" placeholder="${escHtml(col.label)}">`;
        }
      } else if (isPendingCompQty) {
        contentHtml = `<span class="tizi-empty-pend" title="${escHtml(cellObj.note)}">待核留空</span>`;
      } else if (!hasVal) {
        contentHtml = fallbackDefault !== null
          ? `<span class="tizi-bi-def-val">${escHtml(String(fallbackDefault))}</span>`
          : '<span class="tizi-bi-slot-dash">—</span>';
      } else {
        const badgeHtml = renderCellBadgeHTML(st, rawVal, cellObj.note);
        contentHtml = badgeHtml
          ? `<span class="tizi-val-wrap"><span>${escHtml(String(rawVal))}</span>${badgeHtml}</span>`
          : escHtml(String(rawVal));
      }

      const tip = cellObj.formula_trace || cellObj.note || (hasVal ? String(rawVal) : `在线监测槽位 #${slotIdx + 1}（双击录入）`);
      return `<td class="${cls}" data-row="${r.row}" data-col="${escHtml(col.key)}" data-project-id="${escHtml(g.pid)}" data-monitor-slot="${slotIdx}" title="${escHtml(tip)}">${contentHtml}</td>`;
    };

    // ---- 同塔多跨越续行渲染 (crossing_items[1..N-1]) ----
    const renderCrossingSubRows = (g, r) => {
      const items = Array.isArray(r.crossing_items) ? r.crossing_items : [];
      if (items.length <= 1) return '';
      const towerNo = String(r.cells?.['杆塔号']?.value || r.row_id || '').trim();
      const outRows = [];
      for (let ci = 1; ci < items.length; ci++) {
        const item = items[ci] || {};
        const tds = [`<td class="tizi-tw-sticky-0 tizi-tw-cross-idx" title="同塔多跨越续行 #${ci + 1}">↳</td>`];
        for (const col of visualCols) {
          const defCls = `${col.is_default ? ' tizi-td-default' : ''}${col._isDefStart ? ' tizi-tw-def-start' : ''}`;
          if (col._freezeIdx === 1) {
            tds.push(`<td class="tizi-tw-sticky-1 tizi-tw-cross-lbl" title="同塔多跨越续行 #${ci + 1}（不重复计塔基数）">↳ 同塔跨越 #${ci + 1}</td>`);
          } else if (col._freezeIdx === 2) {
            tds.push(`<td class="tizi-tw-sticky-2 tizi-tw-cross-tower">${escHtml(towerNo)}</td>`);
          } else if (col.key === '基数') {
            tds.push(`<td class="tizi-tw-cross-zero tizi-num" title="续行基数计为 0，不重复累计塔基数">0</td>`);
          } else if (TOWER_CROSSING_COL_SET.has(col.key)) {
            const val = readCrossingField(item, col.key);
            const isEmpty = val === null || val === undefined || val === '';
            const cKey = makeCrossingCellKey(r.row, ci, col.key);
            const isEdit = T.editingCellKey === cKey;
            const isCountCol = col.key === '交叉跨越.跨越数量';
            const numCls = (!isEdit && (col.numeric || isNumericCellVal(val))) ? ' tizi-num' : '';
            let inner;
            if (isEdit) {
              const attrs = `class="tizi-inline-edit${col.options ? ' tizi-inline-select' : ''} tizi-cross-edit" data-cross-edit="1" data-cross-edit-row="${r.row}" data-cross-edit-idx="${ci}" data-cross-edit-col="${escHtml(col.key)}"`;
              if (Array.isArray(col.options) && col.options.length) {
                inner = renderSelectControlHTML(col.options, val, attrs, true);
              } else {
                inner = `<input ${attrs} value="${escHtml(isEmpty ? '' : String(val))}">`;
              }
            } else {
              const txt = isEmpty ? '<span class="tizi-bi-slot-dash">—</span>' : escHtml(String(val));
              const delBtn = isCountCol
                ? `<button type="button" class="tizi-tw-del-cross-btn" data-cross-del-row="${r.row}" data-cross-del-idx="${ci}" title="删除此条同塔跨越续行">×</button>`
                : '';
              inner = isCountCol ? `<span class="tizi-tw-cross-s-wrap"><span>${txt}</span>${delBtn}</span>` : txt;
            }
            const tip = `同塔跨越 #${ci + 1} · ${col.label}（双击就地编辑）`;
            tds.push(`<td class="tizi-tw-cross-cell${numCls}${isEdit ? ' tizi-selected' : ''}" data-cross-row="${r.row}" data-cross-idx="${ci}" data-cross-col="${escHtml(col.key)}" data-project-id="${escHtml(g.pid)}" title="${escHtml(tip)}">${inner}</td>`);
          } else {
            tds.push(`<td class="tizi-tw-cross-muted${defCls}">${col.is_default ? '' : '—'}</td>`);
          }
        }
        outRows.push(`<tr class="tizi-tw-cross-sub" data-tr-row="${r.row}" data-cross-parent="${r.row}" data-cross-idx="${ci}" data-project-id="${escHtml(g.pid)}">${tds.join('')}</tr>`);
      }
      return outRows.join('');
    };

    // ---- 单基杆塔主行 + 同塔续行渲染器 ----
    const renderTowerEntry = entry => {
      const { g, r, localIdx } = entry;
      const isStraight = T.isStraightTowerRow(r);
      const tds = [`<td class="tizi-tw-sticky-0">${r.line_no}</td>`];
      for (const col of visualCols) {
        const t = col.key;
        if (TOWER_MONITOR_COL_SET.has(t)) {
          tds.push(renderMonitorCell(g, r, col, localIdx));
          continue;
        }
        const c = r.cells?.[t] || {};
        const st = T.normalizeCellStatus(c);
        const key = makeCellKey(r.row, t);
        const isSel = Boolean(
          T.selectedCell
          && T.selectedCell.sheet === T.activeSheet
          && T.selectedCell.row === r.row
          && T.selectedCell.column === t
          && T.selectedCell.monitor_slot === undefined
        );
        const isEdit = T.editingCellKey === key;
        const pItem = propCellMap[key];
        const showDiff = Boolean(pItem && pItem._checked && !isEdit);
        const isEmpty = c.value === null || c.value === undefined || c.value === '';
        const isStraightExempt = (t === TOWER_ANGLE_COL && isEmpty && isStraight);
        const freezeCls = col._freezeIdx === 1 ? ' tizi-tw-sticky-1' : (col._freezeIdx === 2 ? ' tizi-tw-sticky-2' : '');
        const numCls = (!isEdit && !showDiff && !isStraightExempt && (col.numeric || isNumericCellVal(c.value))) ? ' tizi-num' : '';
        const diffCls = showDiff ? (pItem.guardrail_ok === false ? ' tizi-cell-ai-warn' : ' tizi-cell-ai-diff') : '';
        const defCls = `${col.is_default ? ' tizi-td-default' : ''}${col._isDefStart ? ' tizi-tw-def-start' : ''}`;
        const exemptCls = isStraightExempt ? ' tizi-tw-e-exempt' : '';
        const cls = `tizi-st-${st}${freezeCls}${defCls}${exemptCls}${numCls}${diffCls}${isSel ? ' tizi-selected' : ''}`;
        const disp = isEmpty ? '—' : String(c.value);
        const badgeHtml = (!isEdit && !showDiff && !isStraightExempt) ? renderCellBadgeHTML(st, c.value, c.note) : '';
        const isCrossCountCol = t === '交叉跨越.跨越数量';

        let content;
        if (isEdit) {
          const baseAttrs = `data-edit-row="${r.row}" data-edit-col="${escHtml(t)}" data-edit-project-id="${escHtml(g.pid)}"`;
          if (t === '线路段名称' && g.segments.length > 0) {
            content = renderSelectControlHTML(g.segments, c.value, `class="tizi-inline-edit tizi-inline-select" ${baseAttrs}`, false);
          } else if (Array.isArray(col.options) && col.options.length) {
            content = renderSelectControlHTML(col.options, c.value, `class="tizi-inline-edit tizi-inline-select" ${baseAttrs}`, true);
          } else {
            content = `<input class="tizi-inline-edit" ${baseAttrs} value="${escHtml(c.value ?? '')}">`;
          }
        } else if (showDiff) {
          const nv = pItem.new_value === null || pItem.new_value === undefined || pItem.new_value === '' ? '空' : String(pItem.new_value);
          content = `<span class="tizi-cell-diff"><span class="tizi-cell-diff-old">${escHtml(disp)}</span><span class="tizi-cell-diff-arr">→</span><strong class="tizi-cell-diff-new">${escHtml(nv)}</strong></span>`;
        } else if (isStraightExempt) {
          content = `<span class="tizi-tw-straight-hint">直线塔不填</span>`;
        } else if (isEmpty && badgeHtml) {
          content = badgeHtml;
        } else {
          content = badgeHtml ? `<span class="tizi-val-wrap"><span>${escHtml(disp)}</span>${badgeHtml}</span>` : escHtml(disp);
        }

        if (isCrossCountCol && !isEdit && !showDiff) {
          content = `<span class="tizi-tw-cross-s-wrap"><span>${content}</span><button type="button" class="tizi-tw-add-cross-btn" data-cross-add-row="${r.row}" title="为本基杆塔新增一条同塔交叉跨越续行">+ 跨越</button></span>`;
        }

        const tip = isStraightExempt
          ? '直线塔无需填写线路转角度数（已豁免留空校验）'
          : (pItem
              ? `AI 预览变更：${disp} → ${pItem.new_value ?? '空'}${pItem.evidence?.page ? `（P${pItem.evidence.page} · ${pItem.evidence.quote || ''}）` : (pItem.note ? `（${pItem.note}）` : '')}`
              : (c.formula_trace || c.note || disp));
        tds.push(`<td class="${cls}" data-row="${r.row}" data-col="${escHtml(t)}" data-project-id="${escHtml(g.pid)}" title="${escHtml(tip)}">${content}</td>`);
      }
      return `<tr class="tizi-tw-data-row" data-tr-row="${r.row}" data-project-id="${escHtml(g.pid)}">${tds.join('')}</tr>${renderCrossingSubRows(g, r)}`;
    };

    // ---- 按单项工程多 <tbody> 组装 + 首屏 60 行同步 + 其余行 RAF 分帧追加 ----
    const SYNC_ROW_CAP = 60;
    let renderedSyncCount = 0;
    const deferredEntries = [];
    const activeProjVal = String(T.activeProjectFilter || 'all');

    const bodiesHtml = summary.groups.map((g, gIdx) => {
      const isCollapsed = Boolean(T.towerCollapsedProjects?.[g.pid]);
      const st = g.stats;
      const isOnlyThis = activeProjVal === g.pid;
      const segCount = g.segments.length;
      const pendCnt = Number(st.pending_count || 0);
      const confCnt = Number(st.conflict_count || 0);
      const wtDisp = fmtNumTrim(st.total_weight_t || 0, 3);
      const wtTipParts = [];
      if (st.angle_weight_t != null) wtTipParts.push(`角钢塔 ${fmtNumTrim(st.angle_weight_t, 3)} t`);
      if (st.pole_weight_t != null) wtTipParts.push(`钢管杆 ${fmtNumTrim(st.pole_weight_t, 3)} t`);
      const wtTip = wtTipParts.length ? wtTipParts.join(' · ') : `全重小计 ${wtDisp} t`;

      const bannerRowHtml = `<tr class="tizi-tw-proj-hdr" data-proj-hdr="${escHtml(g.pid)}">
        <td colspan="${totalVisualCols}" class="tizi-tw-proj-hdr-cell">
          <div class="tizi-tw-sticky-banner">
            <button type="button" class="tizi-tw-collapse-btn" data-tw-toggle-proj="${escHtml(g.pid)}" aria-expanded="${!isCollapsed}" title="${isCollapsed ? '展开本单项工程杆塔明细' : '折叠本单项工程杆塔明细'}">${isCollapsed ? '▸' : '▾'}</button>
            <span class="tizi-bi-proj-idx">#${g.index}</span>
            <strong class="tizi-tw-proj-name" title="${escHtml(g.projectName)}">${escHtml(g.projectName)}</strong>
            ${g.voltageKv ? `<span class="tizi-tw-kv-badge">${escHtml(g.voltageKv)}</span>` : ''}
            <span class="tizi-tw-stat-pill">${segCount} 段</span>
            <span class="tizi-tw-stat-pill"><b>${escHtml(String(st.tower_count))}</b> 基</span>
            <span class="tizi-tw-stat-pill" title="${escHtml(wtTip)}">全重 <b>${escHtml(wtDisp)}</b> t</span>
            ${confCnt > 0 ? `<span class="tizi-tw-stat-pill bad">冲突 ${confCnt}</span>` : ''}
            ${pendCnt > 0 ? `<span class="tizi-tw-stat-pill warn">AI待核 ${pendCnt}</span>` : ''}
            <span class="tizi-tw-banner-acts">
              <button type="button" class="tizi-tw-proj-btn" data-tw-add-tower="${escHtml(g.pid)}" title="在本单项工程末尾新增一基杆塔（自动绑定所属单项工程与首条线路段）">+ 本工程增塔</button>
              <button type="button" class="tizi-tw-proj-btn${isOnlyThis ? ' active' : ''}" data-tw-only-proj="${escHtml(g.pid)}" title="${isOnlyThis ? '恢复查看全部单项工程' : '仅看此单项工程'}">${isOnlyThis ? '查看全部' : '仅看此工程'}</button>
            </span>
          </div>
        </td>
      </tr>`;

      let dataRowsHtml = '';
      if (!isCollapsed) {
        const syncChunk = [];
        for (let localIdx = 0; localIdx < g.rows.length; localIdx++) {
          const entry = { g, r: g.rows[localIdx], localIdx };
          if (renderedSyncCount < SYNC_ROW_CAP) {
            syncChunk.push(renderTowerEntry(entry));
            renderedSyncCount += 1;
          } else {
            deferredEntries.push(entry);
          }
        }
        const monDevLen = Array.isArray(g.monitorData?.devices) ? g.monitorData.devices.length : 0;
        const monCompLen = Array.isArray(g.monitorData?.components) ? g.monitorData.components.length : 0;
        const maxMonSlots = Math.max(monDevLen, monCompLen);
        if (g.rows.length > 0 && maxMonSlots > g.rows.length) {
          const anchorRow = g.rows[0];
          for (let slotIdx = g.rows.length; slotIdx < maxMonSlots; slotIdx++) {
            const extraTds = [`<td class="tizi-tw-sticky-0 tizi-tw-cross-idx" title="在线监测扩展槽位 #${slotIdx + 1}">📡</td>`];
            for (const col of visualCols) {
              const defCls = `${col.is_default ? ' tizi-td-default' : ''}${col._isDefStart ? ' tizi-tw-def-start' : ''}`;
              if (col._freezeIdx === 1) {
                extraTds.push(`<td class="tizi-tw-sticky-1 tizi-tw-cross-lbl">在线监测槽 #${slotIdx + 1}</td>`);
              } else if (col._freezeIdx === 2) {
                extraTds.push(`<td class="tizi-tw-sticky-2 tizi-tw-cross-tower">—</td>`);
              } else if (TOWER_MONITOR_COL_SET.has(col.key)) {
                extraTds.push(renderMonitorCell(g, anchorRow, col, slotIdx));
              } else {
                extraTds.push(`<td class="tizi-tw-cross-muted${defCls}"></td>`);
              }
            }
            syncChunk.push(`<tr class="tizi-tw-mon-extra" data-project-id="${escHtml(g.pid)}">${extraTds.join('')}</tr>`);
          }
        }
        dataRowsHtml = syncChunk.join('');
      }

      // 单项工程小计行：精准对齐 D 基数、G 全重(t)、H 地脚螺栓(kg)、N 镀锌重(t)、S 跨越数量(处)
      const monDevQty = Number(g.monitorData?.total_device_qty || 0)
        || (Array.isArray(g.monitorData?.devices) ? g.monitorData.devices.reduce((a, d) => a + (Number(d?.qty) || 0), 0) : 0);
      const subTds = [`<td class="tizi-tw-sticky-0 tizi-tw-sub-cell tizi-tw-sub-sym" title="单项工程小计">Σ</td>`];
      for (const col of visualCols) {
        const defCls = `${col.is_default ? ' tizi-td-default' : ''}${col._isDefStart ? ' tizi-tw-def-start' : ''}`;
        if (col._freezeIdx === 1) {
          subTds.push(`<td class="tizi-tw-sticky-1 tizi-tw-sub-cell tizi-tw-sub-lbl" title="小计 · ${escHtml(g.projectName)}">小计 · ${escHtml(g.projectName)}</td>`);
        } else if (col._freezeIdx === 2) {
          subTds.push(`<td class="tizi-tw-sticky-2 tizi-tw-sub-cell tizi-tw-sub-cnt">${escHtml(String(st.tower_count))} 基</td>`);
        } else if (col.key === '基数') {
          subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="基数">${escHtml(String(st.tower_count))}</td>`);
        } else if (col.key === '杆塔.全重(t)') {
          subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="杆塔.全重(t)" title="${escHtml(wtTip)}">${escHtml(wtDisp)}</td>`);
        } else if (col.key === '地脚螺栓（kg）') {
          subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="地脚螺栓（kg）">${escHtml(fmtNumTrim(st.bolt_kg || 0, 1))}</td>`);
        } else if (col.key === '接地装置.常规接地镀锌接地材料重量（t）') {
          subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="接地装置.常规接地镀锌接地材料重量（t）">${escHtml(fmtNumTrim(st.ground_weight_t || 0, 3))}</td>`);
        } else if (col.key === '交叉跨越.跨越数量') {
          subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="交叉跨越.跨越数量">${escHtml(String(st.crossing_count ?? 0))}</td>`);
        } else if (col.key === '在线监测装置.装置数量' && monDevQty > 0) {
          subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num${defCls}" data-sub-col="在线监测装置.装置数量">${escHtml(String(monDevQty))}</td>`);
        } else {
          subTds.push(`<td class="tizi-tw-sub-cell${defCls}"></td>`);
        }
      }
      const subtotalRowHtml = `<tr class="tizi-tw-proj-sub" data-proj-sub="${escHtml(g.pid)}">${subTds.join('')}</tr>`;

      return `<tbody class="tizi-tw-proj-block${gIdx % 2 === 1 ? ' is-alt' : ''}${isCollapsed ? ' is-collapsed' : ''}" data-project-id="${escHtml(g.pid)}">${bannerRowHtml}${dataRowsHtml}${subtotalRowHtml}</tbody>`;
    }).join('');

    const tableMarkup = `<table class="tizi-table tizi-tw-table${activeFlt === 'blank' ? ' flt-blank' : ''}">${theadHtml}${bodiesHtml}</table>`;
    return { html: tableMarkup, summary, deferredEntries, renderEntry: renderTowerEntry };
  }

  T._buildTowerTableHTML = towerTableHTML;

  function towerJumpBarHTML() {
    const activeSec = T._towerJumpSec || 'core';
    return `<div class="tizi-tw-jump-bar" role="navigation" aria-label="杆塔明细表列分组快速定位">
      <span class="tizi-tw-jump-lbl">列分组定位：</span>
      ${TOWER_JUMP_SECTIONS.map(sec => `<button type="button" class="tizi-tw-jump-pill${activeSec === sec.id ? ' active' : ''}" data-tw-jump-sec="${escHtml(sec.id)}" data-tw-jump-col="${escHtml(sec.colKey)}"${sec.scrollZero ? ' data-tw-jump-zero="1"' : ''}>${escHtml(sec.label)}</button>`).join('')}
    </div>`;
  }

  // =========================================================================
  // 《基础库》1:1 母版 47 物理列（A..AU）空表可编辑骨架 + 《基础明细表》1:1 母版
  // 145 物理列（A..EO）多 <tbody> 单项工程分组宽表
  // =========================================================================
  const FLIB_JUMP_SECTIONS = [
    { id: 'core', label: '核心 A:E', colIdx: 1, colKey: '基础型号', scrollZero: true },
    { id: 'types', label: '原状/重力/桩 F:O', colIdx: 6, colKey: '原状土.基础全高(m)' },
    { id: 'prefab', label: '装配/预制/锚杆 P:AI', colIdx: 16, colKey: '护板重量（kg）' },
    { id: 'beam_cap', label: '砼/联梁/承台 AJ:AU', colIdx: 36, colKey: '商品砼' },
  ];
  const FDN_JUMP_SECTIONS = [
    { id: 'model', label: '型号 A:G', colIdx: 1, colKey: '线路段名称', scrollZero: true },
    { id: 'exposure', label: '露头 H:K', colIdx: 8, colKey: '露头高度.A腿' },
    { id: 'extra_conc', label: '附加砼 L:O', colIdx: 12, colKey: '本体附加砼.A腿' },
    { id: 'wall', label: '护壁 P:AA', colIdx: 16, colKey: '有筋护壁砼.A腿' },
    { id: 'drain_slope', label: '排水/护坡/挡墙 AB:AJ', colIdx: 28, colKey: '排水沟.长度（m）' },
    { id: 'def_wall', label: '护壁/帽/沟默认 AK:AV', colIdx: 37, colKey: '护壁.标号' },
    { id: 'cushion_pile', label: '垫层/桩基 BU:CO', colIdx: 73, colKey: '基础垫层.A腿垫层.类型' },
    { id: 'protect_road', label: '防护/道路/索道 DN:EO', colIdx: 118, colKey: '基础防护.每基坑数' },
  ];
  const FDN_NUMERIC_UNITS = new Set(['m', 't', 'kg', 'mm', 'cm', 'm2', 'm²', '㎡', 'm³', 'm3', 'm³/m', 'm³/腿', '处', '基', '根', '个', '块', '组', '坑']);
  const FDN_NUMERIC_NAME_RE = /[(（](?:m|t|kg|mm|cm|m2|m²|㎡|m³|m3|m³\/m|m³\/腿|个|根|处|基)[)）]|(?:基数|砼量|混凝土|钢筋|全高|直径|高度|长度|底板长|底板宽|立柱宽|深度|埋深|坑深|桩长|全长|重量|体积|标高|用量|厚度|挖土方|回填土方|本体方量|增宽|露头|面积|数量|坑数|块数|根数|组数|棒长|跨度|处数)/;
  const FDN_REF_VIRTUAL_KEYS = new Set(['基础总砼量(参考m³)', '基础总钢筋(参考kg)']);

  function makeFlibEmptySlotKey(slotIdx, colKey) {
    return `flib-slot::${Number(slotIdx)}::${String(colKey || '')}`;
  }

  function resolveFoundationLibCount(td) {
    if (td && typeof td.foundation_lib_count === 'number') return td.foundation_lib_count;
    const sheets = td?.sheets || T.statusData?.sheets || [];
    const flib = sheets.find(s => s && s.name === '基础库');
    if (flib && typeof flib.rows === 'number') return flib.rows;
    return 0;
  }

  function isFoundationColNumeric(col) {
    if (!col) return false;
    if (col.numeric === true) return true;
    if (Array.isArray(col.options) && col.options.length) return false;
    const u = String(col.unit || '').trim();
    if (u && FDN_NUMERIC_UNITS.has(u)) return true;
    return FDN_NUMERIC_NAME_RE.test(String(col.header_r3 || col.header_r2 || col.label || col.key || ''));
  }

  function hasCellPdfEvidence(cell) {
    if (!cell || typeof cell !== 'object') return false;
    if (cell.locate_rel && String(cell.locate_rel).toLowerCase().endsWith('.pdf') && (cell.locate_page || cell.page)) return true;
    if (cell.rel && String(cell.rel).toLowerCase().endsWith('.pdf') && cell.page) return true;
    if (Array.isArray(cell.evidences)) {
      return cell.evidences.some(ev => ev?.file && String(ev.file).toLowerCase().endsWith('.pdf') && ev?.page);
    }
    return false;
  }

  function buildFoundationLibVisualColumns(rawColumns) {
    const src = Array.isArray(rawColumns) ? rawColumns : [];
    const visualCols = [];
    const seen = new Set();
    for (const raw of src) {
      if (!raw || !raw.key) continue;
      // 隐藏虚拟「所属单项工程」列，1:1 展示全部 47 物理列 A..AU
      if (isProjectLinkColumn(raw) || (raw.virtual === true && raw.col_idx === null)) continue;
      if (seen.has(raw.key)) continue;
      seen.add(raw.key);
      const colIdx = raw.col_idx ?? (visualCols.length + 1);
      const isDef = Boolean(raw.is_default || (colIdx !== null && colIdx !== undefined && Number(colIdx) >= 16));
      const grp = String(raw.group || '').trim();
      const lbl = String(raw.label || raw.key).trim();
      const headerR1 = String(raw.header_r1 || (isDef ? '默认值' : '基础库')).trim();
      const headerR2 = raw.header_r2 !== undefined && raw.header_r2 !== null && String(raw.header_r2).trim() !== ''
        ? String(raw.header_r2).trim()
        : (grp || lbl);
      const rawR3 = raw.header_r3 !== undefined && raw.header_r3 !== null ? String(raw.header_r3).trim() : (grp ? lbl : '');
      const isStandalone = !rawR3 || rawR3 === headerR2;
      const headerR3 = isStandalone ? '' : rawR3;
      const opts = Array.isArray(raw.options) && raw.options.length ? raw.options.map(v => String(v)) : null;
      visualCols.push({
        key: String(raw.key),
        label: headerR3 || headerR2 || lbl,
        col_idx: colIdx,
        group: grp,
        header_r1: headerR1,
        header_r2: headerR2,
        header_r3: headerR3,
        is_standalone: isStandalone,
        is_default: isDef,
        unit: String(raw.unit || ''),
        default_value: raw.default_value !== undefined ? raw.default_value : null,
        options: opts,
        numeric: isFoundationColNumeric({ ...raw, options: opts, header_r2: headerR2, header_r3: headerR3 }),
        _isDefStart: false,
        _freezeIdx: -1,
      });
    }
    const firstDef = visualCols.find(c => c.is_default);
    if (firstDef) firstDef._isDefStart = true;
    if (visualCols[0]) visualCols[0]._freezeIdx = 1; // A 基础型号
    return visualCols;
  }

  function foundationLibJumpBarHTML() {
    const activeSec = T._flibJumpSec || 'core';
    return `<div class="tizi-tw-jump-bar" role="navigation" aria-label="基础库列分组快速定位">
      <span class="tizi-tw-jump-lbl">列分组定位：</span>
      ${FLIB_JUMP_SECTIONS.map(sec => `<button type="button" class="tizi-tw-jump-pill${activeSec === sec.id ? ' active' : ''}" data-tw-jump-sec="${escHtml(sec.id)}" data-tw-jump-col="${escHtml(sec.colKey)}" data-tw-jump-idx="${sec.colIdx}"${sec.scrollZero ? ' data-tw-jump-zero="1"' : ''}>${escHtml(sec.label)}</button>`).join('')}
    </div>`;
  }

  function foundationLibTableHTML(columns, rows, meta, td) {
    const activeFlt = T.tableFilter === 'ai_pending' ? 'pending' : (T.tableFilter || 'all');
    const propCellMap = getActiveProposalCellMap();
    const allVisualCols = buildFoundationLibVisualColumns(columns);
    const colFilt = filterEmptyDefaultVisualCols(allVisualCols, rows, Boolean(T.collapseEmptyDefaultCols), propCellMap);
    const visualCols = colFilt.cols;
    const totalVisualCols = visualCols.length + 1; // # + 视觉列
    const defaultColCount = visualCols.filter(c => c.is_default).length;
    const populatedCount = Array.isArray(rows) ? rows.length : 0;
    const totalRenderedRows = Math.max(12, populatedCount);

    T._flibColMap = new Map();
    for (const c of visualCols) T._flibColMap.set(c.key, c);

    const lockedCol = (isAiDrawerOpen() && T.aiBarScope === 'column') ? (T.aiBarTargetCol || T.selectedCell?.column || '') : '';
    const thCls = (colKey, extra = '') => `${extra}${colKey ? ' tizi-th-ai-pick' : ''}${colKey && lockedCol === colKey ? ' tizi-th-ai-locked' : ''}`.trim();
    const thAttr = col => `data-col-key="${escHtml(col.key)}" data-col-idx="${escHtml(col.col_idx ?? '')}" title="点击锁定「${escHtml(col.header_r3 || col.header_r2 || col.label || col.key)}」列并在右侧 AI 抽屉修改"`;

    // ---- 1:1 三行合并表头 (R1: 基础库 / 默认值; R2: 分组或 rowspan=2; R3: 叶子列) ----
    const r1Cells = [];
    let r1i = 0;
    while (r1i < visualCols.length) {
      const c = visualCols[r1i];
      const r1Text = c.header_r1 || (c.is_default ? '默认值' : '基础库');
      const r1IsDef = Boolean(c.is_default);
      let r1Span = 1;
      while (
        r1i + r1Span < visualCols.length
        && (visualCols[r1i + r1Span].header_r1 || (visualCols[r1i + r1Span].is_default ? '默认值' : '基础库')) === r1Text
        && Boolean(visualCols[r1i + r1Span].is_default) === r1IsDef
      ) {
        r1Span += 1;
      }
      if (r1i === 0) {
        const totalBand = 1 + r1Span; // 含前导 # 列
        const cornerSpan = Math.min(2, totalBand); // # + A 基础型号
        r1Cells.push(`<th colspan="${cornerSpan}" class="tizi-flib-r1-corner tizi-flib-sticky-corner" data-r1-section="${escHtml(r1Text)}">${escHtml(r1Text)}</th>`);
        if (totalBand > cornerSpan) {
          r1Cells.push(`<th colspan="${totalBand - cornerSpan}" class="${r1IsDef ? 'tizi-flib-r1-default' : 'tizi-flib-r1-core'}" data-r1-section="${escHtml(r1Text)}" aria-hidden="true"></th>`);
        }
      } else {
        const defStartCls = c._isDefStart ? ' tizi-flib-def-start' : '';
        const secCls = `${r1IsDef ? 'tizi-flib-r1-default' : 'tizi-flib-r1-core'}${defStartCls}`;
        r1Cells.push(`<th colspan="${r1Span}" class="${secCls}" data-r1-section="${escHtml(r1Text)}"><span class="tizi-bi-r1-sticky-text tizi-flib-r1-sticky-text">${escHtml(r1Text)}</span></th>`);
      }
      r1i += r1Span;
    }

    const r2Cells = [`<th rowspan="2" class="tizi-flib-r2-core tizi-flib-sticky-head tizi-flib-sticky-0">#</th>`];
    const r3Cells = [];
    let ci = 0;
    while (ci < visualCols.length) {
      const c = visualCols[ci];
      const r1Text = c.header_r1 || (c.is_default ? '默认值' : '基础库');
      const r2Text = c.header_r2 || c.label || c.key;
      if (c.is_standalone) {
        const freezeCls = c._freezeIdx === 1 ? 'tizi-flib-sticky-head tizi-flib-sticky-1' : '';
        const extra = [
          freezeCls,
          c.is_default ? 'tizi-flib-r2-default' : 'tizi-flib-r2-core',
          c._isDefStart ? 'tizi-flib-def-start' : '',
        ].filter(Boolean).join(' ');
        r2Cells.push(`<th rowspan="2" class="${thCls(c.key, extra)}" ${thAttr(c)}>${escHtml(r2Text)}</th>`);
        ci += 1;
        continue;
      }
      let span = 1;
      while (
        ci + span < visualCols.length
        && !visualCols[ci + span].is_standalone
        && (visualCols[ci + span].header_r1 || (visualCols[ci + span].is_default ? '默认值' : '基础库')) === r1Text
        && (visualCols[ci + span].header_r2 || '') === r2Text
        && Boolean(visualCols[ci + span].is_default) === Boolean(c.is_default)
      ) {
        span += 1;
      }
      const grpCls = [
        c.is_default ? 'tizi-flib-r2-default' : 'tizi-flib-r2-core',
        c._isDefStart ? 'tizi-flib-def-start' : '',
      ].filter(Boolean).join(' ');
      r2Cells.push(`<th colspan="${span}" class="${grpCls}" data-r2-group="${escHtml(r2Text)}">${escHtml(r2Text)}</th>`);
      for (let k = ci; k < ci + span; k++) {
        const sub = visualCols[k];
        const subText = sub.header_r3 || sub.label || sub.key;
        const subExtra = [
          sub.is_default ? 'tizi-flib-r3-default' : 'tizi-flib-r3-core',
          sub._isDefStart ? 'tizi-flib-def-start' : '',
        ].filter(Boolean).join(' ');
        r3Cells.push(`<th class="${thCls(sub.key, subExtra)}" ${thAttr(sub)}>${escHtml(subText)}</th>`);
      }
      ci += span;
    }

    const theadHtml = `
      <thead>
        <tr class="tizi-flib-hdr-r1">${r1Cells.join('')}</tr>
        <tr class="tizi-flib-hdr-r2">${r2Cells.join('')}</tr>
        <tr class="tizi-flib-hdr-r3">${r3Cells.join('')}</tr>
      </thead>`;

    const trList = [];
    // 1) 已手动录入的真实数据行
    for (let i = 0; i < populatedCount; i++) {
      const r = rows[i];
      const tds = [`<td class="tizi-flib-sticky-0">${r.line_no ?? (i + 1)}</td>`];
      for (const col of visualCols) {
        const t = col.key;
        const c = r.cells?.[t] || {};
        const st = T.normalizeCellStatus(c);
        const key = makeCellKey(r.row, t);
        const isSel = Boolean(T.selectedCell && T.selectedCell.sheet === T.activeSheet && T.selectedCell.row === r.row && T.selectedCell.column === t);
        const isEdit = T.editingCellKey === key;
        const pItem = propCellMap[key];
        const showDiff = Boolean(pItem && pItem._checked && !isEdit);
        const isEmpty = c.value === null || c.value === undefined || c.value === '';
        const freezeCls = col._freezeIdx === 1 ? ' tizi-flib-sticky-1' : '';
        const defCls = `${col.is_default ? ' tizi-td-default' : ''}${col._isDefStart ? ' tizi-flib-def-start' : ''}`;
        const numCls = (!isEdit && !showDiff && (col.numeric || isNumericCellVal(c.value))) ? ' tizi-num' : '';
        const diffCls = showDiff ? (pItem.guardrail_ok === false ? ' tizi-cell-ai-warn' : ' tizi-cell-ai-diff') : '';
        const cls = `tizi-st-${st}${freezeCls}${defCls}${numCls}${diffCls}${isSel ? ' tizi-selected' : ''}`;
        const disp = isEmpty ? '—' : String(c.value);
        const badgeHtml = (!isEdit && !showDiff) ? renderCellBadgeHTML(st, c.value, c.note) : '';
        let content;
        if (isEdit) {
          const baseAttrs = `data-edit-row="${r.row}" data-edit-col="${escHtml(t)}"`;
          if (Array.isArray(col.options) && col.options.length) {
            content = renderSelectControlHTML(col.options, c.value, `class="tizi-inline-edit tizi-inline-select" ${baseAttrs}`, true);
          } else {
            content = `<input class="tizi-inline-edit" ${baseAttrs} value="${escHtml(c.value ?? '')}">`;
          }
        } else if (showDiff) {
          const nv = pItem.new_value === null || pItem.new_value === undefined || pItem.new_value === '' ? '空' : String(pItem.new_value);
          content = `<span class="tizi-cell-diff"><span class="tizi-cell-diff-old">${escHtml(disp)}</span><span class="tizi-cell-diff-arr">→</span><strong class="tizi-cell-diff-new">${escHtml(nv)}</strong></span>`;
        } else if (isEmpty && badgeHtml) {
          content = badgeHtml;
        } else {
          content = badgeHtml ? `<span class="tizi-val-wrap"><span>${escHtml(disp)}</span>${badgeHtml}</span>` : escHtml(disp);
        }
        const tip = pItem
          ? `AI 预览变更：${disp} → ${pItem.new_value ?? '空'}`
          : (c.formula_trace || c.note || disp);
        tds.push(`<td class="${cls}" data-row="${r.row}" data-col="${escHtml(t)}" title="${escHtml(tip)}">${content}</td>`);
      }
      trList.push(`<tr class="tizi-flib-data-row" data-tr-row="${r.row}">${tds.join('')}</tr>`);
    }

    // 2) 补齐至至少 12 行的可编辑空模板槽位（双击任意空槽就地录入并自动建行；单击选中可直接 Ctrl+V 粘贴）
    for (let slotIdx = populatedCount; slotIdx < totalRenderedRows; slotIdx++) {
      const tds = [`<td class="tizi-flib-sticky-0 tizi-flib-slot-num">${slotIdx + 1}</td>`];
      for (const col of visualCols) {
        const slotKey = makeFlibEmptySlotKey(slotIdx, col.key);
        const isEditSlot = T.editingCellKey === slotKey;
        const isSelSlot = Boolean(
          T.selectedCell
          && T.selectedCell.sheet === '基础库'
          && T.selectedCell.flib_empty_slot
          && Number(T.selectedCell.slot_idx) === slotIdx
          && T.selectedCell.column === col.key
        );
        const freezeCls = col._freezeIdx === 1 ? ' tizi-flib-sticky-1' : '';
        const defCls = `${col.is_default ? ' tizi-td-default' : ''}${col._isDefStart ? ' tizi-flib-def-start' : ''}`;
        const numCls = (!isEditSlot && col.numeric) ? ' tizi-num' : '';
        const cls = `tizi-flib-empty-slot${freezeCls}${defCls}${numCls}${(isEditSlot || isSelSlot) ? ' tizi-selected' : ''}`;
        let contentHtml;
        if (isEditSlot) {
          const prefill = (slotIdx === populatedCount && col.key === '基础型号' && T.flibPrefillModel)
            ? String(T.flibPrefillModel)
            : '';
          const attrs = `data-flib-empty-edit="1" data-slot-idx="${slotIdx}" data-edit-col="${escHtml(col.key)}"`;
          if (Array.isArray(col.options) && col.options.length) {
            contentHtml = renderSelectControlHTML(col.options, prefill, `class="tizi-inline-edit tizi-inline-select tizi-flib-empty-edit" ${attrs}`, true);
          } else {
            contentHtml = `<input class="tizi-inline-edit tizi-flib-empty-edit" ${attrs} value="${escHtml(prefill)}" placeholder="${escHtml(col.key === '基础型号' ? '输入基础型号，如 ZJ1' : `输入${col.label}`)}">`;
          }
        } else if (slotIdx === 0 && populatedCount === 0 && col.key === '基础型号') {
          contentHtml = '<span class="tizi-flib-slot-ph">双击录入型号</span>';
        } else {
          contentHtml = '<span class="tizi-bi-slot-dash">—</span>';
        }
        const tip = `《基础库》模板空槽第 ${slotIdx + 1} 行 · ${col.label}（双击手动录入，提交后自动联动校验与导出）`;
        tds.push(`<td class="${cls}" data-flib-empty-slot="1" data-slot-idx="${slotIdx}" data-col="${escHtml(col.key)}" title="${escHtml(tip)}">${contentHtml}</td>`);
      }
      trList.push(`<tr class="tizi-flib-slot-row" data-flib-slot-row="${slotIdx}">${tds.join('')}</tr>`);
    }

    const summary = {
      physicalCols: allVisualCols.length,
      totalVisualCols,
      defaultColCount,
      totalDefaultColCount: colFilt.totalDefaultCount,
      emptyDefaultColCount: colFilt.emptyDefaultCount,
      hiddenEmptyDefaultCols: colFilt.hiddenCount,
      populatedCount,
      totalRenderedRows,
    };
    const html = `<table class="tizi-table tizi-flib-table${activeFlt === 'blank' ? ' flt-blank' : ''}">${theadHtml}<tbody id="tiziMainTbody">${trList.join('')}</tbody></table>`;
    return { html, summary };
  }

  T._buildFoundationLibTableHTML = foundationLibTableHTML;

  function buildFoundationDetailVisualColumns(rawColumns, fdnLibCount = 0) {
    const src = Array.isArray(rawColumns) ? rawColumns : [];
    const visualCols = [];
    const seen = new Set();
    for (const raw of src) {
      if (!raw || !raw.key) continue;
      // 隐藏冗余的虚拟「单项工程名称」列（表格已按单项工程多 <tbody> 分组）
      if (isProjectLinkColumn(raw)) continue;
      // 渐进展示虚拟参考列：当基础库为 0 行时彻底隐藏 requires_foundation_lib 列；手录基础库后自动显现
      const reqLib = Boolean(raw.requires_foundation_lib || (raw.virtual === true && FDN_REF_VIRTUAL_KEYS.has(raw.key)));
      if (reqLib && fdnLibCount <= 0) continue;
      if (raw.virtual === true && raw.col_idx === null && !reqLib) continue;
      if (seen.has(raw.key)) continue;
      seen.add(raw.key);
      const colIdx = raw.col_idx ?? null;
      const isVirt = Boolean(raw.virtual === true || colIdx === null);
      const isDef = Boolean(raw.is_default || (colIdx !== null && Number(colIdx) >= 37));
      const grp = String(raw.group || '').trim();
      const lbl = String(raw.label || raw.key).trim();
      const headerR1 = String(raw.header_r1 || (isDef ? '默认值' : '基础明细表')).trim();
      const headerR2 = raw.header_r2 !== undefined && raw.header_r2 !== null && String(raw.header_r2).trim() !== ''
        ? String(raw.header_r2).trim()
        : (grp || lbl);
      const rawR3 = raw.header_r3 !== undefined && raw.header_r3 !== null ? String(raw.header_r3).trim() : (grp ? lbl : '');
      const isStandalone = !rawR3 || rawR3 === headerR2;
      const headerR3 = isStandalone ? '' : rawR3;
      const opts = Array.isArray(raw.options) && raw.options.length ? raw.options.map(v => String(v)) : null;
      visualCols.push({
        key: String(raw.key),
        label: headerR3 || headerR2 || lbl,
        col_idx: colIdx,
        virtual: isVirt,
        requires_foundation_lib: reqLib,
        group: grp,
        header_r1: headerR1,
        header_r2: headerR2,
        header_r3: headerR3,
        is_standalone: isStandalone,
        is_default: isDef,
        unit: String(raw.unit || ''),
        default_value: raw.default_value !== undefined ? raw.default_value : null,
        options: opts,
        numeric: isFoundationColNumeric({ ...raw, options: opts, header_r2: headerR2, header_r3: headerR3 }),
        _isDefStart: false,
        _freezeIdx: -1,
      });
    }
    const firstDef = visualCols.find(c => c.is_default);
    if (firstDef) firstDef._isDefStart = true;
    if (visualCols[0]) visualCols[0]._freezeIdx = 1; // A 线路段名称
    if (visualCols[1]) visualCols[1]._freezeIdx = 2; // B 杆塔号
    return visualCols;
  }

  function foundationDetailJumpBarHTML() {
    const activeSec = T._fdnJumpSec || 'model';
    return `<div class="tizi-tw-jump-bar" role="navigation" aria-label="基础明细表列分组快速定位">
      <span class="tizi-tw-jump-lbl">列分组定位：</span>
      ${FDN_JUMP_SECTIONS.map(sec => `<button type="button" class="tizi-tw-jump-pill${activeSec === sec.id ? ' active' : ''}" data-tw-jump-sec="${escHtml(sec.id)}" data-tw-jump-col="${escHtml(sec.colKey)}" data-tw-jump-idx="${sec.colIdx}"${sec.scrollZero ? ' data-tw-jump-zero="1"' : ''}>${escHtml(sec.label)}</button>`).join('')}
    </div>`;
  }

  function buildFoundationProjectGroups(rows, td, meta) {
    const rawProjects = (Array.isArray(td?.projects) && td.projects.length)
      ? td.projects
      : ((typeof T.getProjectsList === 'function' ? T.getProjectsList() : []) || []);
    const projectStatsMap = (td?.project_stats && typeof td.project_stats === 'object') ? td.project_stats : {};

    const projById = new Map();
    const projByName = new Map();
    const projOrderIdx = new Map();
    rawProjects.forEach((p, idx) => {
      if (!p || typeof p !== 'object') return;
      const pid = String(p.project_id || '').trim();
      const pname = String(p.project_name || '').trim();
      if (pid) { projById.set(pid, p); projOrderIdx.set(pid, idx); }
      if (pname) projByName.set(pname, p);
    });

    const groupsMap = new Map();
    const encounterOrder = [];
    let synthSeq = 0;
    const synthByName = new Map();

    for (const r of (rows || [])) {
      let pid = String(r.project_id || '').trim();
      const rowProjName = String(r.cells?.['单项工程名称']?.value || r.cells?.['所属单项工程']?.value || '').trim();
      if (!pid && rowProjName && projByName.has(rowProjName)) {
        pid = String(projByName.get(rowProjName).project_id || '').trim();
      }
      if (!pid && r.sub_project_idx !== undefined && r.sub_project_idx !== null && r.sub_project_idx !== '') {
        pid = `proj_${r.sub_project_idx}`;
      }
      if (!pid) {
        const nk = rowProjName || '__default__';
        if (!synthByName.has(nk)) {
          synthSeq += 1;
          synthByName.set(nk, nk === '__default__' ? 'proj_1' : `proj_s_${synthSeq}`);
        }
        pid = synthByName.get(nk);
      }
      if (!groupsMap.has(pid)) {
        groupsMap.set(pid, {
          pid,
          meta: projById.get(pid) || (rowProjName ? projByName.get(rowProjName) : null) || {},
          rows: [],
        });
        encounterOrder.push(pid);
      }
      groupsMap.get(pid).rows.push(r);
    }

    const sortedPids = [...encounterOrder].sort((a, b) => {
      const ia = projOrderIdx.has(a) ? projOrderIdx.get(a) : 999999;
      const ib = projOrderIdx.has(b) ? projOrderIdx.get(b) : 999999;
      if (ia !== ib) return ia - ib;
      return encounterOrder.indexOf(a) - encounterOrder.indexOf(b);
    });

    let grandTowers = 0;
    const LEG_SUFFIXES = ['A腿', 'B腿', 'C腿', 'D腿'];
    const numVal = v => {
      if (v === null || v === undefined || v === '') return 0;
      const n = Number(v);
      return Number.isFinite(n) ? n : 0;
    };

    const groups = sortedPids.map((pid, idx) => {
      const g = groupsMap.get(pid);
      const pm = g.meta || {};
      const srvStats = (projectStatsMap[pid] && typeof projectStatsMap[pid] === 'object') ? projectStatsMap[pid] : null;

      let calcTowers = 0;
      let calcExtraConc = 0;
      let calcWallConc = 0;
      let calcWallRebar = 0;
      let calcDrain = 0;
      let calcSlope = 0;
      let calcRetaining = 0;
      let calcPending = 0;
      let calcConflict = 0;
      let firstPdfRow = null;
      const rowSegs = [];
      const rowSegSet = new Set();

      for (const r of g.rows) {
        const baseN = Number(r.cells?.['基数']?.value);
        calcTowers += Number.isFinite(baseN) ? baseN : 1;
        for (const leg of LEG_SUFFIXES) {
          calcExtraConc += numVal(r.cells?.[`本体附加砼.${leg}`]?.value);
          calcWallConc += numVal(r.cells?.[`有筋护壁砼.${leg}`]?.value);
          calcWallRebar += numVal(r.cells?.[`有筋护壁钢筋.${leg}`]?.value);
        }
        calcDrain += numVal(r.cells?.['排水沟.长度（m）']?.value);
        calcSlope += numVal(r.cells?.['护坡.面积或方量']?.value);
        calcRetaining += numVal(r.cells?.['挡土墙.规格说明']?.value);

        const sn = String(r.cells?.['线路段名称']?.value || '').trim();
        if (sn && !rowSegSet.has(sn)) { rowSegSet.add(sn); rowSegs.push(sn); }
        if (firstPdfRow === null && hasCellPdfEvidence(r.cells?.['杆塔号'])) {
          firstPdfRow = r.row;
        }
        for (const cObj of Object.values(r.cells || {})) {
          const st = T.normalizeCellStatus(cObj);
          if (st === 'conflict') calcConflict += 1;
          else if (st === 'pending' || st === 'ai_pending') calcPending += 1;
        }
      }
      if (firstPdfRow === null && g.rows.length) firstPdfRow = g.rows[0].row;

      const projectName = String(
        srvStats?.project_name
        || pm.project_name
        || g.rows[0]?.cells?.['单项工程名称']?.value
        || `单项工程 #${idx + 1}`
      ).trim();
      const voltageKv = String(srvStats?.voltage_kv || pm.voltage_kv || '').trim();

      const segCandidates = [];
      const segSeen = new Set();
      const addSeg = s => {
        const v = String(s || '').trim();
        if (v && !segSeen.has(v)) { segSeen.add(v); segCandidates.push(v); }
      };
      extractSegmentNamesFromProject(pm).forEach(addSeg);
      if (Array.isArray(srvStats?.segments)) srvStats.segments.forEach(addSeg);
      if (!segCandidates.length) rowSegs.forEach(addSeg);

      const stats = {
        project_id: pid,
        project_name: projectName,
        voltage_kv: voltageKv,
        tower_count: srvStats?.tower_count ?? calcTowers,
        extra_conc_m3: srvStats?.extra_conc_m3 ?? calcExtraConc,
        wall_conc_m3: srvStats?.wall_conc_m3 ?? calcWallConc,
        wall_rebar_kg: srvStats?.wall_rebar_kg ?? calcWallRebar,
        drain_m: srvStats?.drain_m ?? calcDrain,
        slope_m: srvStats?.slope_m ?? calcSlope,
        retaining_m: srvStats?.retaining_m ?? calcRetaining,
        pending_count: srvStats?.pending_count ?? calcPending,
        conflict_count: srvStats?.conflict_count ?? calcConflict,
        segments: segCandidates,
      };
      grandTowers += Number(stats.tower_count || 0);

      return {
        pid,
        index: idx + 1,
        projectName,
        voltageKv,
        meta: pm,
        rows: g.rows,
        stats,
        segments: segCandidates,
        firstPdfRow,
      };
    });

    return {
      groups,
      projCount: groups.length,
      towerCount: grandTowers,
    };
  }

  function foundationDetailTableHTML(columns, rows, meta, td) {
    const activeFlt = T.tableFilter === 'ai_pending' ? 'pending' : (T.tableFilter || 'all');
    const propCellMap = getActiveProposalCellMap();
    const fdnLibCount = resolveFoundationLibCount(td);
    const allVisualCols = buildFoundationDetailVisualColumns(columns, fdnLibCount);
    const colFilt = filterEmptyDefaultVisualCols(allVisualCols, rows, Boolean(T.collapseEmptyDefaultCols), propCellMap);
    const visualCols = colFilt.cols;
    const physicalCols = allVisualCols.filter(c => !c.virtual).length;
    const totalVisualCols = visualCols.length + 1; // # + 视觉列
    const defaultColCount = visualCols.filter(c => c.is_default && !c.virtual).length;
    const summary = buildFoundationProjectGroups(rows, td, meta);
    summary.defaultColCount = defaultColCount;
    summary.totalDefaultColCount = colFilt.totalDefaultCount;
    summary.emptyDefaultColCount = colFilt.emptyDefaultCount;
    summary.hiddenEmptyDefaultCols = colFilt.hiddenCount;
    summary.totalVisualCols = totalVisualCols;
    summary.physicalCols = physicalCols;
    summary.fdnLibCount = fdnLibCount;

    T._fdnColMap = new Map();
    T._fdnGroupSegments = new Map();
    for (const c of visualCols) T._fdnColMap.set(c.key, c);
    for (const g of summary.groups) T._fdnGroupSegments.set(g.pid, g.segments);

    const lockedCol = (isAiDrawerOpen() && T.aiBarScope === 'column') ? (T.aiBarTargetCol || T.selectedCell?.column || '') : '';
    const thCls = (colKey, extra = '') => `${extra}${colKey ? ' tizi-th-ai-pick' : ''}${colKey && lockedCol === colKey ? ' tizi-th-ai-locked' : ''}`.trim();
    const thAttr = col => `data-col-key="${escHtml(col.key)}" data-col-idx="${escHtml(col.col_idx ?? '')}" title="点击锁定「${escHtml(col.header_r3 || col.header_r2 || col.label || col.key)}」列并在右侧 AI 抽屉修改或重提"`;

    // ---- 1:1 三行合并表头 (R1: 基础明细表 / 默认值; R2: 分组或 rowspan=2; R3: 叶子列) ----
    const r1Cells = [];
    let r1i = 0;
    while (r1i < visualCols.length) {
      const c = visualCols[r1i];
      const r1Text = c.header_r1 || (c.is_default ? '默认值' : '基础明细表');
      const r1IsDef = Boolean(c.is_default);
      let r1Span = 1;
      while (
        r1i + r1Span < visualCols.length
        && (visualCols[r1i + r1Span].header_r1 || (visualCols[r1i + r1Span].is_default ? '默认值' : '基础明细表')) === r1Text
        && Boolean(visualCols[r1i + r1Span].is_default) === r1IsDef
      ) {
        r1Span += 1;
      }
      if (r1i === 0) {
        const totalBand = 1 + r1Span;
        const cornerSpan = Math.min(3, totalBand);
        r1Cells.push(`<th colspan="${cornerSpan}" class="tizi-tw-r1-corner tizi-tw-sticky-corner" data-r1-section="${escHtml(r1Text)}">${escHtml(r1Text)}</th>`);
        if (totalBand > cornerSpan) {
          r1Cells.push(`<th colspan="${totalBand - cornerSpan}" class="${r1IsDef ? 'tizi-tw-r1-default' : 'tizi-tw-r1-core'}" data-r1-section="${escHtml(r1Text)}" aria-hidden="true"></th>`);
        }
      } else {
        const defStartCls = c._isDefStart ? ' tizi-tw-def-start' : '';
        const secCls = `${r1IsDef ? 'tizi-tw-r1-default' : 'tizi-tw-r1-core'}${defStartCls}`;
        r1Cells.push(`<th colspan="${r1Span}" class="${secCls}" data-r1-section="${escHtml(r1Text)}"><span class="tizi-bi-r1-sticky-text tizi-tw-r1-sticky-text">${escHtml(r1Text)}</span></th>`);
      }
      r1i += r1Span;
    }

    const r2Cells = [`<th rowspan="2" class="tizi-tw-r2-core tizi-tw-sticky-head tizi-tw-sticky-0">#</th>`];
    const r3Cells = [];
    let ci = 0;
    while (ci < visualCols.length) {
      const c = visualCols[ci];
      const r1Text = c.header_r1 || (c.is_default ? '默认值' : '基础明细表');
      const r2Text = c.header_r2 || c.label || c.key;
      if (c.is_standalone) {
        const freezeCls = c._freezeIdx === 1
          ? 'tizi-tw-sticky-head tizi-tw-sticky-1'
          : (c._freezeIdx === 2 ? 'tizi-tw-sticky-head tizi-tw-sticky-2' : '');
        const extra = [
          freezeCls,
          c.is_default ? 'tizi-tw-r2-default' : 'tizi-tw-r2-core',
          c.virtual ? 'tizi-th-virtual' : '',
          c._isDefStart ? 'tizi-tw-def-start' : '',
        ].filter(Boolean).join(' ');
        r2Cells.push(`<th rowspan="2" class="${thCls(c.key, extra)}" ${thAttr(c)}>${colHeadLabelHTML({ ...c, label: r2Text })}</th>`);
        ci += 1;
        continue;
      }
      let span = 1;
      while (
        ci + span < visualCols.length
        && !visualCols[ci + span].is_standalone
        && (visualCols[ci + span].header_r1 || (visualCols[ci + span].is_default ? '默认值' : '基础明细表')) === r1Text
        && (visualCols[ci + span].header_r2 || '') === r2Text
        && Boolean(visualCols[ci + span].is_default) === Boolean(c.is_default)
      ) {
        span += 1;
      }
      const grpCls = [
        c.is_default ? 'tizi-tw-r2-default' : 'tizi-tw-r2-core',
        c.virtual ? 'tizi-th-virtual' : '',
        c._isDefStart ? 'tizi-tw-def-start' : '',
      ].filter(Boolean).join(' ');
      r2Cells.push(`<th colspan="${span}" class="${grpCls}" data-r2-group="${escHtml(r2Text)}">${escHtml(r2Text)}</th>`);
      for (let k = ci; k < ci + span; k++) {
        const sub = visualCols[k];
        const subText = sub.header_r3 || sub.label || sub.key;
        const subExtra = [
          sub.is_default ? 'tizi-tw-r3-default' : 'tizi-tw-r3-core',
          sub.virtual ? 'tizi-th-virtual' : '',
          sub._isDefStart ? 'tizi-tw-def-start' : '',
        ].filter(Boolean).join(' ');
        r3Cells.push(`<th class="${thCls(sub.key, subExtra)}" ${thAttr(sub)}>${colHeadLabelHTML({ ...sub, label: subText })}</th>`);
      }
      ci += span;
    }

    const theadHtml = `
      <thead>
        <tr class="tizi-tw-hdr-r1">${r1Cells.join('')}</tr>
        <tr class="tizi-tw-hdr-r2">${r2Cells.join('')}</tr>
        <tr class="tizi-tw-hdr-r3">${r3Cells.join('')}</tr>
      </thead>`;

    if (!summary.groups.length) {
      const hasFilter = (T.tableFilter && T.tableFilter !== 'all')
        || (T.activeProjectFilter && T.activeProjectFilter !== 'all')
        || Boolean(String(T.tableSearch || '').trim());
      const emptyMsg = hasFilter
        ? '当前筛选条件下《基础明细表》无匹配记录。<button type="button" class="link-button" id="tiziBasicResetFilterBtn" style="margin-left:6px">重置筛选</button>'
        : (td.missing_source ? escHtml(td.missing_source) : '暂无《基础明细表》提取结果。');
      const emptyTable = `<table class="tizi-table tizi-tw-table tizi-fdn-table${activeFlt === 'blank' ? ' flt-blank' : ''}">${theadHtml}<tbody id="tiziMainTbody"><tr><td colspan="${totalVisualCols}" class="empty">${emptyMsg}</td></tr></tbody></table>`;
      return { html: emptyTable, summary, deferredEntries: [], renderEntry: null };
    }

    const renderFdnEntry = entry => {
      const { g, r } = entry;
      const tds = [`<td class="tizi-tw-sticky-0">${r.line_no}</td>`];
      for (const col of visualCols) {
        const t = col.key;
        const c = r.cells?.[t] || {};
        const st = T.normalizeCellStatus(c);
        const key = makeCellKey(r.row, t);
        const isSel = Boolean(
          T.selectedCell
          && T.selectedCell.sheet === T.activeSheet
          && T.selectedCell.row === r.row
          && T.selectedCell.column === t
        );
        const isEdit = !col.virtual && T.editingCellKey === key;
        const pItem = propCellMap[key];
        const showDiff = Boolean(pItem && pItem._checked && !isEdit);
        const isEmpty = c.value === null || c.value === undefined || c.value === '';
        const freezeCls = col._freezeIdx === 1 ? ' tizi-tw-sticky-1' : (col._freezeIdx === 2 ? ' tizi-tw-sticky-2' : '');
        const numCls = (!isEdit && !showDiff && (col.numeric || isNumericCellVal(c.value))) ? ' tizi-num' : '';
        const diffCls = showDiff ? (pItem.guardrail_ok === false ? ' tizi-cell-ai-warn' : ' tizi-cell-ai-diff') : '';
        const defCls = `${col.is_default ? ' tizi-td-default' : ''}${col._isDefStart ? ' tizi-tw-def-start' : ''}`;
        const virtCls = col.virtual ? ' tizi-td-virtual' : '';
        const cls = `tizi-st-${st}${freezeCls}${defCls}${virtCls}${numCls}${diffCls}${isSel ? ' tizi-selected' : ''}`;
        const disp = isEmpty ? '—' : String(c.value);
        const badgeHtml = (!isEdit && !showDiff) ? renderCellBadgeHTML(st, c.value, c.note) : '';

        let content;
        if (isEdit) {
          const baseAttrs = `data-edit-row="${r.row}" data-edit-col="${escHtml(t)}" data-edit-project-id="${escHtml(g.pid)}"`;
          if (t === '线路段名称' && g.segments.length > 0) {
            content = renderSelectControlHTML(g.segments, c.value, `class="tizi-inline-edit tizi-inline-select" ${baseAttrs}`, false);
          } else if (Array.isArray(col.options) && col.options.length) {
            content = renderSelectControlHTML(col.options, c.value, `class="tizi-inline-edit tizi-inline-select" ${baseAttrs}`, true);
          } else {
            content = `<input class="tizi-inline-edit" ${baseAttrs} value="${escHtml(c.value ?? '')}">`;
          }
        } else if (showDiff) {
          const nv = pItem.new_value === null || pItem.new_value === undefined || pItem.new_value === '' ? '空' : String(pItem.new_value);
          content = `<span class="tizi-cell-diff"><span class="tizi-cell-diff-old">${escHtml(disp)}</span><span class="tizi-cell-diff-arr">→</span><strong class="tizi-cell-diff-new">${escHtml(nv)}</strong></span>`;
        } else if (isEmpty && badgeHtml) {
          content = badgeHtml;
        } else {
          content = badgeHtml ? `<span class="tizi-val-wrap"><span>${escHtml(disp)}</span>${badgeHtml}</span>` : escHtml(disp);
        }

        if (col._freezeIdx === 2 && !isEdit && !showDiff) {
          content = `<span class="tizi-fdn-tower-wrap"><span>${content}</span><button type="button" class="tizi-fdn-pdf-btn" data-fdn-jump-pdf-row="${r.row}" title="一键定位《杆塔及基础配置明细表》该塔位所在页">📄</button></span>`;
        }

        const tip = col.virtual
          ? `${col.label}：${disp}（联动参考列，导出不占物理列）`
          : (pItem
              ? `AI 预览变更：${disp} → ${pItem.new_value ?? '空'}${pItem.evidence?.page ? `（P${pItem.evidence.page} · ${pItem.evidence.quote || ''}）` : (pItem.note ? `（${pItem.note}）` : '')}`
              : (c.formula_trace || c.note || disp));
        tds.push(`<td class="${cls}" data-row="${r.row}" data-col="${escHtml(t)}" data-project-id="${escHtml(g.pid)}"${col.virtual ? ' data-virtual-readonly="1"' : ''} title="${escHtml(tip)}">${content}</td>`);
      }
      return `<tr class="tizi-tw-data-row tizi-fdn-data-row" data-tr-row="${r.row}" data-project-id="${escHtml(g.pid)}">${tds.join('')}</tr>`;
    };

    // ---- 多 <tbody> 单项工程分组 + 首屏 60 行同步 + 其余行 RAF 分帧追加 ----
    const SYNC_ROW_CAP = 60;
    let renderedSyncCount = 0;
    const deferredEntries = [];
    const activeProjVal = String(T.activeProjectFilter || 'all');

    const bodiesHtml = summary.groups.map((g, gIdx) => {
      const isCollapsed = Boolean(T.fdnCollapsedProjects?.[g.pid]);
      const st = g.stats;
      const isOnlyThis = activeProjVal === g.pid;
      const segCount = g.segments.length;
      const pendCnt = Number(st.pending_count || 0);
      const confCnt = Number(st.conflict_count || 0);
      const extraConcDisp = fmtNumTrim(st.extra_conc_m3 || 0, 2);
      const wallConcDisp = fmtNumTrim(st.wall_conc_m3 || 0, 2);
      const wallRebarDisp = fmtNumTrim(st.wall_rebar_kg || 0, 1);
      const drainDisp = fmtNumTrim(st.drain_m || 0, 1);
      const slopeDisp = fmtNumTrim(st.slope_m || 0, 1);
      const retainingDisp = fmtNumTrim(st.retaining_m || 0, 1);

      const bannerRowHtml = `<tr class="tizi-tw-proj-hdr" data-proj-hdr="${escHtml(g.pid)}">
        <td colspan="${totalVisualCols}" class="tizi-tw-proj-hdr-cell">
          <div class="tizi-tw-sticky-banner">
            <button type="button" class="tizi-tw-collapse-btn" data-fdn-toggle-proj="${escHtml(g.pid)}" aria-expanded="${!isCollapsed}" title="${isCollapsed ? '展开本单项工程基础明细' : '折叠本单项工程基础明细'}">${isCollapsed ? '▸' : '▾'}</button>
            <span class="tizi-bi-proj-idx">#${g.index}</span>
            <strong class="tizi-tw-proj-name" title="${escHtml(g.projectName)}">${escHtml(g.projectName)}</strong>
            ${g.voltageKv ? `<span class="tizi-tw-kv-badge">${escHtml(g.voltageKv)}</span>` : ''}
            <span class="tizi-tw-stat-pill">${segCount} 段</span>
            <span class="tizi-tw-stat-pill"><b>${escHtml(String(st.tower_count))}</b> 基</span>
            ${Number(st.extra_conc_m3 || 0) > 0 ? `<span class="tizi-tw-stat-pill">附加砼 <b>${escHtml(extraConcDisp)}</b> m³</span>` : ''}
            ${Number(st.wall_conc_m3 || 0) > 0 ? `<span class="tizi-tw-stat-pill">护壁砼 <b>${escHtml(wallConcDisp)}</b> m³</span>` : ''}
            ${Number(st.retaining_m || 0) > 0 ? `<span class="tizi-tw-stat-pill">挡土墙 <b>${escHtml(retainingDisp)}</b> m</span>` : ''}
            ${confCnt > 0 ? `<span class="tizi-tw-stat-pill bad">冲突 ${confCnt}</span>` : ''}
            ${pendCnt > 0 ? `<span class="tizi-tw-stat-pill warn">AI待核 ${pendCnt}</span>` : ''}
            <span class="tizi-tw-banner-acts">
              <button type="button" class="tizi-tw-proj-btn" data-fdn-open-config="${escHtml(g.pid)}" data-fdn-config-row="${g.firstPdfRow ?? ''}" title="在右侧同屏打开本工程《杆塔及基础配置明细表》原页">📄 配置表</button>
              <button type="button" class="tizi-tw-proj-btn" data-fdn-add-row="${escHtml(g.pid)}" title="在本单项工程末尾新增一行基础明细（自动绑定所属工程与首条线路段）">+ 本工程增行</button>
              <button type="button" class="tizi-tw-proj-btn${isOnlyThis ? ' active' : ''}" data-tw-only-proj="${escHtml(g.pid)}" title="${isOnlyThis ? '恢复查看全部单项工程' : '仅看此单项工程'}">${isOnlyThis ? '查看全部' : '仅看此工程'}</button>
            </span>
          </div>
        </td>
      </tr>`;

      let dataRowsHtml = '';
      if (!isCollapsed) {
        const syncChunk = [];
        for (let localIdx = 0; localIdx < g.rows.length; localIdx++) {
          const entry = { g, r: g.rows[localIdx], localIdx };
          if (renderedSyncCount < SYNC_ROW_CAP) {
            syncChunk.push(renderFdnEntry(entry));
            renderedSyncCount += 1;
          } else {
            deferredEntries.push(entry);
          }
        }
        dataRowsHtml = syncChunk.join('');
      }

      // 单项工程小计行：精准对齐 C 基数、L..O 本体附加砼、P..S 护壁砼、T..W 护壁钢筋、AB 排水沟、AE 护坡、AH 挡土墙
      const subTds = [`<td class="tizi-tw-sticky-0 tizi-tw-sub-cell tizi-tw-sub-sym" title="单项工程小计">Σ</td>`];
      let vi = 0;
      while (vi < visualCols.length) {
        const col = visualCols[vi];
        const defCls = `${col.is_default ? ' tizi-td-default' : ''}${col._isDefStart ? ' tizi-tw-def-start' : ''}`;
        if (col._freezeIdx === 1) {
          subTds.push(`<td class="tizi-tw-sticky-1 tizi-tw-sub-cell tizi-tw-sub-lbl" title="小计 · ${escHtml(g.projectName)}">小计 · ${escHtml(g.projectName)}</td>`);
          vi += 1;
        } else if (col._freezeIdx === 2) {
          subTds.push(`<td class="tizi-tw-sticky-2 tizi-tw-sub-cell tizi-tw-sub-cnt">${escHtml(String(st.tower_count))} 基</td>`);
          vi += 1;
        } else if (col.col_idx === 3 || col.key === '基数') {
          subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="基数">${escHtml(String(st.tower_count))}</td>`);
          vi += 1;
        } else if (
          col.col_idx === 12
          && vi + 3 < visualCols.length
          && visualCols[vi + 1].col_idx === 13
          && visualCols[vi + 2].col_idx === 14
          && visualCols[vi + 3].col_idx === 15
        ) {
          subTds.push(`<td colspan="4" class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="本体附加砼" title="本工程四腿本体附加砼合计：${escHtml(extraConcDisp)} m³">${escHtml(extraConcDisp)} m³</td>`);
          vi += 4;
        } else if (
          col.col_idx === 16
          && vi + 3 < visualCols.length
          && visualCols[vi + 1].col_idx === 17
          && visualCols[vi + 2].col_idx === 18
          && visualCols[vi + 3].col_idx === 19
        ) {
          subTds.push(`<td colspan="4" class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="有筋护壁砼" title="本工程四腿有筋护壁砼合计：${escHtml(wallConcDisp)} m³">${escHtml(wallConcDisp)} m³</td>`);
          vi += 4;
        } else if (
          col.col_idx === 20
          && vi + 3 < visualCols.length
          && visualCols[vi + 1].col_idx === 21
          && visualCols[vi + 2].col_idx === 22
          && visualCols[vi + 3].col_idx === 23
        ) {
          subTds.push(`<td colspan="4" class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="有筋护壁钢筋" title="本工程四腿有筋护壁钢筋合计：${escHtml(wallRebarDisp)} kg">${escHtml(wallRebarDisp)} kg</td>`);
          vi += 4;
        } else if (col.col_idx === 28 || col.key === '排水沟.长度（m）') {
          subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="排水沟.长度（m）" title="排水沟总长：${escHtml(drainDisp)} m">${escHtml(drainDisp)}</td>`);
          vi += 1;
        } else if (col.col_idx === 31 || col.key === '护坡.面积或方量') {
          subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="护坡.面积或方量" title="护坡合计：${escHtml(slopeDisp)}">${escHtml(slopeDisp)}</td>`);
          vi += 1;
        } else if (col.col_idx === 34 || col.key === '挡土墙.规格说明') {
          subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="挡土墙.规格说明" title="挡土墙总长：${escHtml(retainingDisp)} m">${escHtml(retainingDisp)}</td>`);
          vi += 1;
        } else {
          subTds.push(`<td class="tizi-tw-sub-cell${defCls}"></td>`);
          vi += 1;
        }
      }
      const subtotalRowHtml = `<tr class="tizi-tw-proj-sub" data-proj-sub="${escHtml(g.pid)}">${subTds.join('')}</tr>`;

      return `<tbody class="tizi-tw-proj-block${gIdx % 2 === 1 ? ' is-alt' : ''}${isCollapsed ? ' is-collapsed' : ''}" data-project-id="${escHtml(g.pid)}">${bannerRowHtml}${dataRowsHtml}${subtotalRowHtml}</tbody>`;
    }).join('');

    const tableMarkup = `<table class="tizi-table tizi-tw-table tizi-fdn-table${activeFlt === 'blank' ? ' flt-blank' : ''}">${theadHtml}${bodiesHtml}</table>`;
    return { html: tableMarkup, summary, deferredEntries, renderEntry: renderFdnEntry };
  }

  T._buildFoundationDetailTableHTML = foundationDetailTableHTML;

  // =========================================================================
  // 实验辅助五表 1:1 统一母版渲染器（单函数数据驱动，零重复拷贝）
  // 串型汇总表(3x23, 2列冻结) / 勘测信息一览表(3x34, 2列冻结) /
  // 结构设备材料表(2x8, 3列冻结+类别分隔) / 电气/光缆设备材料表(2x10, 3列冻结)
  // =========================================================================
  const AUX_SHEET_CONFIG = {
    '串型汇总表': {
      cls: 'tizi-aux-string',
      headerRows: 3,
      defaultR1: '串型汇总表',
      defaultColStart: 13,
      freezeCount: 2,
      frozenWidth: 202,
      grouped: true,
      segmentSelectCol: '线路段名称',
      subtotalKind: 'string',
      jumpSections: [
        { id: 'string', label: '悬垂/耐张/跳线 A:I', colIdx: 1, colKey: '线路段名称', scrollZero: true },
        { id: 'damper', label: '防振锤 J:L', colIdx: 10, colKey: '防振锤.型号' },
        { id: 'defaults', label: '默认值 M:V', colIdx: 13, colKey: '悬垂线夹类型' },
      ],
    },
    '勘测信息一览表': {
      cls: 'tizi-aux-survey',
      headerRows: 3,
      defaultR1: '土质分层一览表',
      defaultColStart: 22,
      freezeCount: 2,
      frozenWidth: 134,
      grouped: true,
      segmentSelectCol: '',
      subtotalKind: 'survey',
      jumpSections: [
        { id: 'soil', label: '基础土质 A:D', colIdx: 1, colKey: '杆塔号', scrollZero: true },
        { id: 'crop', label: '青苗/林木 E:O', colIdx: 5, colKey: '青苗.种类' },
        { id: 'land', label: '土地/地点 P:U', colIdx: 16, colKey: '塔基位土地性质' },
        { id: 'defaults', label: '默认值 V:AG', colIdx: 22, colKey: '临时占地林地面积' },
      ],
    },
    '结构设备材料表': {
      cls: 'tizi-aux-struct',
      headerRows: 2,
      defaultR1: '结构材料表',
      defaultColStart: null,
      freezeCount: 3,
      frozenWidth: 342,
      grouped: false,
      categoryDividerCol: '材料名称',
      segmentSelectCol: '',
      subtotalKind: '',
      jumpSections: [],
    },
    '电气设备材料表': {
      cls: 'tizi-aux-elec',
      headerRows: 2,
      defaultR1: '电气材料表',
      defaultColStart: null,
      freezeCount: 3,
      frozenWidth: 394,
      grouped: true,
      segmentSelectCol: '线路段名称',
      subtotalKind: 'material',
      jumpSections: [],
    },
    '光缆设备材料表': {
      cls: 'tizi-aux-cable',
      headerRows: 2,
      defaultR1: '光缆材料表',
      defaultColStart: null,
      freezeCount: 3,
      frozenWidth: 394,
      grouped: true,
      segmentSelectCol: '线路段名称',
      subtotalKind: 'material',
      jumpSections: [],
    },
  };

  const AUX_NUMERIC_UNITS = new Set(['m', 't', 'kg', 'mm', '%', '亩', '元', '个', '组', '基', '串', '套', '千米', 'km', 'm³', 'm3']);
  const AUX_NUMERIC_NAME_RE = /[(（](?:m|t|kg|mm|%|亩|元|个|组|基|串)[)）]|(?:数量|串数|比例|分层深|面积|重量|用量|备用量|单重|单价|相数|探伤|距离|人运|汽运)/;

  const MAT_CATEGORY_SHEETS = new Set(['电气设备材料表', '光缆设备材料表']);
  const MAT_CATEGORY_ORDER = ['导地线', '绝缘子', '金具', '防振锤', '接地', '光缆', '其他'];
  const MAT_CATEGORY_ALIAS_MAP = {
    '导地线': '导地线', '导线': '导地线', '地线': '导地线', '导、地线': '导地线',
    '绝缘子': '绝缘子',
    '金具': '金具', '光缆金具': '金具', '光缆附件': '金具', '附件': '金具', '接头盒': '金具', '余缆架': '金具',
    '防振锤': '防振锤', '防振': '防振锤',
    '接地': '接地', '接地材料': '接地', '接地装置': '接地',
    '光缆': '光缆', '导引光缆': '光缆',
    '其他': '其他', '其它': '其他',
    wire: '导地线', conductor: '导地线', ground_wire: '导地线',
    insulator: '绝缘子',
    fitting: '金具', hardware: '金具', joint_box: '金具', rack: '金具',
    damper: '防振锤',
    grounding: '接地', ground: '接地',
    opgw: '光缆', adss: '光缆', lead_in: '光缆', optical: '光缆', cable: '光缆',
    monitor: '其他', other: '其他',
  };

  function normalizeMatCategoryLabel(rawCat, rowObj = null) {
    const raw = String(rawCat ?? '').trim();
    if (raw) {
      const mapped = MAT_CATEGORY_ALIAS_MAP[raw] || MAT_CATEGORY_ALIAS_MAP[raw.toLowerCase()];
      return mapped || raw;
    }
    const name = String(rowObj?.cells?.['材料名称']?.value || '').trim();
    const spec = String(rowObj?.cells?.['规格型号']?.value || '').trim();
    const s = `${name} ${spec}`;
    const su = s.toUpperCase();
    if (!s.trim()) return '其他';
    if (/防振锤|防振鞭/.test(s)) return '防振锤';
    if (/接头盒|接续盒|终端盒|分纤箱|配线架|余缆架|线夹|夹具|挂环|挂板|联板|球头|碗头|间隔棒|接续管|修补管|重锤|均压环|护线条|预绞丝|金具/.test(s) || su.includes('NY-') || su.includes('ODF')) {
      return '金具';
    }
    if (/OPGW|ADSS|光缆/i.test(s) || su.includes('GYTA')) return '光缆';
    if (/接地|圆钢|降阻/.test(s)) return '接地';
    if (/铝绞线|铝包钢|架空地线|导地线|架空绝缘导线/.test(s)) return '导地线';
    if (/绝缘子|(?:悬垂|耐张|跳线).*串/.test(s) || /^[12][XVNT]-/.test(spec.toUpperCase())) return '绝缘子';
    return '其他';
  }

  function resolveRowMatCategory(rowObj) {
    if (!rowObj || typeof rowObj !== 'object') return '其他';
    const rawLabel = rowObj.item_category_label
      ?? rowObj.meta?.item_category_label
      ?? rowObj.cells?.['材料名称']?.item_category_label
      ?? rowObj.cells?.['材料名称']?.meta?.item_category_label;
    if (rawLabel !== undefined && rawLabel !== null && String(rawLabel).trim() !== '') {
      return normalizeMatCategoryLabel(rawLabel, rowObj);
    }
    const raw = rowObj.item_category
      ?? rowObj.category
      ?? rowObj.meta?.item_category
      ?? rowObj.cells?.['材料名称']?.item_category
      ?? rowObj.cells?.['材料名称']?.meta?.item_category
      ?? rowObj.cells?.['规格型号']?.item_category
      ?? '';
    return normalizeMatCategoryLabel(raw, rowObj);
  }

  function resolveRowUnitWtCheck(rowObj) {
    if (!rowObj || typeof rowObj !== 'object') return null;
    const cand = rowObj.unit_wt_check
      || rowObj.meta?.unit_wt_check
      || rowObj.cells?.['单重（kg）']?.unit_wt_check
      || rowObj.cells?.['设计用量（不含损耗）']?.unit_wt_check
      || null;
    return (cand && typeof cand === 'object') ? cand : null;
  }

  function isRowUnitWtAnomaly(rowObj) {
    const wt = resolveRowUnitWtCheck(rowObj);
    return Boolean(wt && wt.ok === false);
  }

  function formatUnitWtCheckDetail(wtChk) {
    if (!wtChk || typeof wtChk !== 'object') return null;
    const isFail = wtChk.ok === false;
    const mode = String(wtChk.mode || '').trim();
    const unit = String(
      wtChk.unit
      || (mode.endsWith('_t') ? 't' : (mode.endsWith('_kg') ? 'kg' : ''))
    ).trim();
    const expRaw = wtChk.expected ?? wtChk.calc_wt ?? wtChk.calculated ?? wtChk.expected_wt;
    const actRaw = wtChk.actual ?? wtChk.nominal_wt ?? wtChk.declared ?? wtChk.total_wt;
    const expNum = (expRaw !== null && expRaw !== undefined && expRaw !== '' && Number.isFinite(Number(expRaw))) ? Number(expRaw) : null;
    const actNum = (actRaw !== null && actRaw !== undefined && actRaw !== '' && Number.isFinite(Number(actRaw))) ? Number(actRaw) : null;
    const diffNum = (wtChk.diff !== null && wtChk.diff !== undefined && wtChk.diff !== '' && Number.isFinite(Number(wtChk.diff)))
      ? Number(wtChk.diff)
      : ((expNum !== null && actNum !== null) ? Number((expNum - actNum).toFixed(4)) : null);
    const rateRaw = wtChk.diff_rate ?? wtChk.deviation_rate;
    const rateNum = (rateRaw !== null && rateRaw !== undefined && rateRaw !== '' && Number.isFinite(Number(rateRaw)))
      ? Number(rateRaw)
      : ((expNum !== null && actNum !== null && actNum !== 0) ? Math.abs(expNum - actNum) / Math.abs(actNum) : null);
    const unitSuffix = unit ? ` ${unit}` : '';
    const expDisp = expNum !== null ? `${fmtNumTrim(expNum, 4)}${unitSuffix}` : '—';
    const actDisp = actNum !== null ? `${fmtNumTrim(actNum, 4)}${unitSuffix}` : '—';
    const diffDisp = diffNum !== null ? `${diffNum > 0 ? '+' : ''}${fmtNumTrim(diffNum, 4)}${unitSuffix}` : '—';
    const rateDisp = rateNum !== null ? `${(rateNum * 100).toFixed(1)}%` : '';
    const trace = String(wtChk.trace || wtChk.reason || wtChk.note || wtChk.message || '').trim();
    const shortBadge = rateDisp ? `单重异常 ${rateDisp}` : '单重异常';
    const summaryParts = [];
    if (expNum !== null || actNum !== null) summaryParts.push(`实算 ${expDisp} vs 标称 ${actDisp}`);
    if (diffNum !== null) summaryParts.push(`差值 ${diffDisp}${rateDisp ? `（偏差 ${rateDisp}）` : ''}`);
    else if (rateDisp) summaryParts.push(`偏差 ${rateDisp}`);
    const hoverTip = [
      isFail ? '⚠ 单重自校异常' : '✓ 单重自校闭合',
      summaryParts.join('，'),
      trace,
    ].filter(Boolean).join('：');
    return {
      isFail,
      checked: wtChk.checked !== false,
      mode,
      unit,
      expDisp,
      actDisp,
      diffDisp,
      rateDisp,
      trace,
      shortBadge,
      hoverTip,
    };
  }

  function buildMatCategoryFilterBarHTML(allRows, matchedCount, activeCat, activeWtOnly, td = null) {
    const list = Array.isArray(allRows) ? allRows : [];
    const catCounts = new Map();
    const srvCatCounts = (td && typeof td.category_counts === 'object' && td.category_counts !== null && !Array.isArray(td.category_counts))
      ? td.category_counts
      : null;
    let totalCount = list.length;
    if (srvCatCounts && Object.keys(srvCatCounts).length > 0) {
      let sum = 0;
      for (const [rawK, rawV] of Object.entries(srvCatCounts)) {
        const cnt = Number(rawV) || 0;
        if (cnt <= 0) continue;
        const normK = normalizeMatCategoryLabel(rawK, null);
        catCounts.set(normK, (catCounts.get(normK) || 0) + cnt);
        sum += cnt;
      }
      if (sum > 0) totalCount = sum;
    } else {
      for (const r of list) {
        const cat = resolveRowMatCategory(r);
        catCounts.set(cat, (catCounts.get(cat) || 0) + 1);
      }
    }
    let wtAnomalyCnt = 0;
    const hasSrvWtCnt = Boolean(td && td.unit_wt_anomaly_count !== undefined && td.unit_wt_anomaly_count !== null && Number.isFinite(Number(td.unit_wt_anomaly_count)));
    if (hasSrvWtCnt) {
      wtAnomalyCnt = Math.max(0, Number(td.unit_wt_anomaly_count));
    } else {
      for (const r of list) {
        if (isRowUnitWtAnomaly(r)) wtAnomalyCnt += 1;
      }
    }
    const orderedCats = [];
    const seenCats = new Set();
    for (const c of MAT_CATEGORY_ORDER) {
      if ((catCounts.get(c) || 0) > 0 || activeCat === c) {
        orderedCats.push(c);
        seenCats.add(c);
      }
    }
    for (const c of catCounts.keys()) {
      if (!seenCats.has(c) && ((catCounts.get(c) || 0) > 0 || activeCat === c)) {
        orderedCats.push(c);
        seenCats.add(c);
      }
    }
    const pillsHtml = [
      `<button type="button" class="tizi-mat-cat-pill${activeCat === 'all' && !activeWtOnly ? ' active' : ''}" data-mat-cat="all" aria-pressed="${activeCat === 'all' && !activeWtOnly}">全部 <span class="tizi-mat-cat-cnt">${totalCount}</span></button>`,
      ...orderedCats.map(cat => {
        const cnt = catCounts.get(cat) || 0;
        const isAct = activeCat === cat;
        return `<button type="button" class="tizi-mat-cat-pill${isAct ? ' active' : ''}" data-mat-cat="${escHtml(cat)}" aria-pressed="${isAct}">${escHtml(cat)} <span class="tizi-mat-cat-cnt">${cnt}</span></button>`;
      }),
    ].join('');
    const wtBtnHtml = (wtAnomalyCnt > 0 || activeWtOnly)
      ? `<span class="tizi-mat-cat-sep" aria-hidden="true"></span><button type="button" class="tizi-mat-cat-pill is-wt-warn${activeWtOnly ? ' active' : ''}" id="tiziMatUnitWtAnomalyFilterBtn" data-mat-wt-only="1" aria-pressed="${activeWtOnly}" title="仅筛选单重自校异常（实算与清册标称总重偏差超容差）的材料行">⚠ 仅看单重异常 <span class="tizi-mat-cat-cnt">${wtAnomalyCnt}</span></button>`
      : '';
    const resetHtml = (activeCat !== 'all' || activeWtOnly)
      ? `<span class="tizi-mat-cat-hit">命中 <b>${matchedCount}</b>/${totalCount} 项</span><button type="button" class="link-button tizi-mat-cat-reset" id="tiziResetMatCatFilterBtn" title="清除大类与单重异常筛选">重置 ✕</button>`
      : '';
    return `<div class="tizi-mat-cat-bar" id="tiziMatCategoryFilterBar" role="group" aria-label="材料大类与单重异常快捷筛选">
      <span class="tizi-mat-cat-lbl">大类筛选：</span>
      <div class="tizi-mat-cat-pills">${pillsHtml}${wtBtnHtml}</div>
      ${resetHtml}
    </div>`;
  }

  function isAuxColNumeric(col) {
    if (!col) return false;
    if (col.numeric === true) return true;
    if (Array.isArray(col.options) && col.options.length) return false;
    const u = String(col.unit || '').trim();
    if (u && AUX_NUMERIC_UNITS.has(u)) return true;
    return AUX_NUMERIC_NAME_RE.test(String(col.header_r3 || col.header_r2 || col.label || col.key || ''));
  }

  function buildAuxVisualColumns(sheetName, rawColumns, cfg) {
    const src = Array.isArray(rawColumns) ? rawColumns : [];
    const visualCols = [];
    const seen = new Set();
    const defStart = cfg?.defaultColStart ?? null;
    const fallbackR1 = cfg?.defaultR1 || sheetName;
    const isTwoRow = Number(cfg?.headerRows || 3) === 2;

    for (const raw of src) {
      if (!raw || !raw.key) continue;
      // 隐藏虚拟「单项工程名称 / 所属单项工程」列（分组表已在工程横幅体现，结构表为全工程固定骨架）
      if (isProjectLinkColumn(raw) || (raw.virtual === true && raw.col_idx === null)) continue;
      if (seen.has(raw.key)) continue;
      seen.add(raw.key);
      const colIdx = raw.col_idx ?? (visualCols.length + 1);
      const isDef = Boolean(raw.is_default || (defStart !== null && colIdx !== null && Number(colIdx) >= defStart));
      const grp = String(raw.group || '').trim();
      const lbl = String(raw.label || raw.key).trim();
      const headerR1 = String(raw.header_r1 || (isDef ? '默认值' : fallbackR1)).trim();
      const headerR2 = raw.header_r2 !== undefined && raw.header_r2 !== null && String(raw.header_r2).trim() !== ''
        ? String(raw.header_r2).trim()
        : (isTwoRow ? lbl : (grp || lbl));
      const rawR3 = isTwoRow
        ? ''
        : (raw.header_r3 !== undefined && raw.header_r3 !== null ? String(raw.header_r3).trim() : (grp ? lbl : ''));
      const isStandalone = isTwoRow || !rawR3 || rawR3 === headerR2;
      const headerR3 = isStandalone ? '' : rawR3;
      const opts = Array.isArray(raw.options) && raw.options.length ? raw.options.map(v => String(v)) : null;
      visualCols.push({
        key: String(raw.key),
        label: headerR3 || headerR2 || lbl,
        col_idx: colIdx,
        group: grp,
        header_r1: headerR1,
        header_r2: headerR2,
        header_r3: headerR3,
        is_standalone: isStandalone,
        is_default: isDef,
        unit: String(raw.unit || ''),
        default_value: raw.default_value !== undefined ? raw.default_value : null,
        options: opts,
        numeric: isAuxColNumeric({ ...raw, options: opts, header_r2: headerR2, header_r3: headerR3 }),
        _isDefStart: false,
        _freezeIdx: -1,
        _isLastFreeze: false,
      });
    }

    const firstDef = visualCols.find(c => c.is_default);
    if (firstDef) firstDef._isDefStart = true;
    const dataFreezeCount = Math.max(0, Number(cfg?.freezeCount || 2) - 1);
    for (let fi = 0; fi < dataFreezeCount && fi < visualCols.length; fi++) {
      visualCols[fi]._freezeIdx = fi + 1;
      visualCols[fi]._isLastFreeze = (fi === dataFreezeCount - 1) || (fi === visualCols.length - 1);
    }
    return visualCols;
  }

  function auxJumpBarHTML(sheetName) {
    const cfg = AUX_SHEET_CONFIG[sheetName];
    if (!cfg || !Array.isArray(cfg.jumpSections) || !cfg.jumpSections.length) return '';
    T._auxJumpSec = T._auxJumpSec || {};
    const activeSec = T._auxJumpSec[sheetName] || cfg.jumpSections[0].id;
    return `<div class="tizi-tw-jump-bar" role="navigation" aria-label="${escHtml(sheetName)}列分组快速定位">
      <span class="tizi-tw-jump-lbl">列分组定位：</span>
      ${cfg.jumpSections.map(sec => `<button type="button" class="tizi-tw-jump-pill${activeSec === sec.id ? ' active' : ''}" data-tw-jump-sec="${escHtml(sec.id)}" data-tw-jump-col="${escHtml(sec.colKey)}" data-tw-jump-idx="${sec.colIdx}"${sec.scrollZero ? ' data-tw-jump-zero="1"' : ''}>${escHtml(sec.label)}</button>`).join('')}
    </div>`;
  }

  function buildAuxProjectGroups(sheetName, rows, td, cfg) {
    const rawProjects = (Array.isArray(td?.projects) && td.projects.length)
      ? td.projects
      : ((typeof T.getProjectsList === 'function' ? T.getProjectsList() : []) || []);
    const projectStatsMap = (td?.project_stats && typeof td.project_stats === 'object') ? td.project_stats : {};

    const projById = new Map();
    const projByName = new Map();
    const projOrderIdx = new Map();
    rawProjects.forEach((p, idx) => {
      if (!p || typeof p !== 'object') return;
      const pid = String(p.project_id || '').trim();
      const pname = String(p.project_name || '').trim();
      if (pid) { projById.set(pid, p); projOrderIdx.set(pid, idx); }
      if (pname) projByName.set(pname, p);
    });

    const groupsMap = new Map();
    const encounterOrder = [];
    let synthSeq = 0;
    const synthByName = new Map();

    for (const r of (rows || [])) {
      let pid = String(r.project_id || '').trim();
      const rowProjName = String(r.cells?.['单项工程名称']?.value || r.cells?.['所属单项工程']?.value || '').trim();
      if (!pid && rowProjName && projByName.has(rowProjName)) {
        pid = String(projByName.get(rowProjName).project_id || '').trim();
      }
      if (!pid && r.sub_project_idx !== undefined && r.sub_project_idx !== null && r.sub_project_idx !== '') {
        pid = `proj_${r.sub_project_idx}`;
      }
      if (!pid) {
        if (!rowProjName && projectStatsMap._unassigned) {
          pid = '_unassigned';
        } else {
          const nk = rowProjName || '__default__';
          if (!synthByName.has(nk)) {
            synthSeq += 1;
            synthByName.set(nk, nk === '__default__' ? 'proj_1' : `proj_s_${synthSeq}`);
          }
          pid = synthByName.get(nk);
        }
      }
      if (!groupsMap.has(pid)) {
        groupsMap.set(pid, {
          pid,
          meta: projById.get(pid) || (rowProjName ? projByName.get(rowProjName) : null) || {},
          rows: [],
        });
        encounterOrder.push(pid);
      }
      groupsMap.get(pid).rows.push(r);
    }

    const sortedPids = [...encounterOrder].sort((a, b) => {
      if (a === '_unassigned' && b !== '_unassigned') return 1;
      if (b === '_unassigned' && a !== '_unassigned') return -1;
      const ia = projOrderIdx.has(a) ? projOrderIdx.get(a) : 999999;
      const ib = projOrderIdx.has(b) ? projOrderIdx.get(b) : 999999;
      if (ia !== ib) return ia - ib;
      return encounterOrder.indexOf(a) - encounterOrder.indexOf(b);
    });

    const numVal = v => {
      if (v === null || v === undefined || v === '') return 0;
      const n = Number(v);
      return Number.isFinite(n) ? n : 0;
    };

    const groups = sortedPids.map((pid, idx) => {
      const g = groupsMap.get(pid);
      const pm = g.meta || {};
      const srvStats = (projectStatsMap[pid] && typeof projectStatsMap[pid] === 'object') ? projectStatsMap[pid] : null;

      let calcSusp = 0;
      let calcTens = 0;
      let calcJump = 0;
      let calcDamper = 0;
      let calcDesignQty = 0;
      let calcPending = 0;
      let calcConflict = 0;
      const distinctTowers = new Set();
      const rowSegs = [];
      const rowSegSet = new Set();

      for (const r of g.rows) {
        if (cfg.subtotalKind === 'string') {
          calcSusp += numVal(r.cells?.['导线悬垂串.串数']?.value);
          calcTens += numVal(r.cells?.['导线耐张串.数量(组)']?.value);
          calcJump += numVal(r.cells?.['导线跳线串.串数']?.value);
          calcDamper += numVal(r.cells?.['防振锤.数量（个）']?.value);
        } else if (cfg.subtotalKind === 'material') {
          calcDesignQty += numVal(r.cells?.['设计用量（不含损耗）']?.value);
        } else if (cfg.subtotalKind === 'survey') {
          const tno = String(r.cells?.['杆塔号']?.value ?? '').trim();
          if (tno) distinctTowers.add(tno);
        }
        const sn = String(r.cells?.['线路段名称']?.value || '').trim();
        if (sn && !rowSegSet.has(sn)) { rowSegSet.add(sn); rowSegs.push(sn); }
        for (const cObj of Object.values(r.cells || {})) {
          const st = T.normalizeCellStatus(cObj);
          if (st === 'conflict') calcConflict += 1;
          else if (st === 'pending' || st === 'ai_pending') calcPending += 1;
        }
      }

      const projectName = String(
        srvStats?.project_name
        || pm.project_name
        || g.rows[0]?.cells?.['单项工程名称']?.value
        || (pid === '_unassigned' ? '未归属单项工程' : `单项工程 #${idx + 1}`)
      ).trim();
      const voltageKv = String(srvStats?.voltage_kv || pm.voltage_kv || '').trim();

      const segCandidates = [];
      const segSeen = new Set();
      const addSeg = s => {
        const v = String(s || '').trim();
        if (v && !segSeen.has(v)) { segSeen.add(v); segCandidates.push(v); }
      };
      extractSegmentNamesFromProject(pm).forEach(addSeg);
      if (Array.isArray(srvStats?.segments)) srvStats.segments.forEach(addSeg);
      if (!segCandidates.length) rowSegs.forEach(addSeg);

      const stats = {
        project_id: pid,
        project_name: projectName,
        voltage_kv: voltageKv,
        row_count: srvStats?.row_count ?? g.rows.length,
        tower_count: srvStats?.tower_count ?? (distinctTowers.size || g.rows.length),
        susp_cnt: srvStats?.susp_cnt ?? calcSusp,
        tens_cnt: srvStats?.tens_cnt ?? calcTens,
        jump_cnt: srvStats?.jump_cnt ?? calcJump,
        damper_cnt: srvStats?.damper_cnt ?? calcDamper,
        design_qty_sum: srvStats?.design_qty_sum ?? calcDesignQty,
        pending_count: srvStats?.pending_count ?? calcPending,
        conflict_count: srvStats?.conflict_count ?? calcConflict,
        segments: segCandidates,
      };

      return {
        pid,
        index: idx + 1,
        projectName,
        voltageKv,
        meta: pm,
        rows: g.rows,
        stats,
        segments: segCandidates,
      };
    });

    return {
      groups,
      projCount: groups.length,
    };
  }

  function auxTemplateTableHTML(sheetName, columns, rows, meta, td) {
    const cfg = AUX_SHEET_CONFIG[sheetName];
    if (!cfg) return null;
    const activeFlt = T.tableFilter === 'ai_pending' ? 'pending' : (T.tableFilter || 'all');
    const propCellMap = getActiveProposalCellMap();
    const headerRows = Number(td?.header_rows || cfg.headerRows || 3) === 2 ? 2 : 3;
    const effCfg = { ...cfg, headerRows };
    const allVisualCols = buildAuxVisualColumns(sheetName, columns, effCfg);
    const colFilt = filterEmptyDefaultVisualCols(allVisualCols, rows, Boolean(T.collapseEmptyDefaultCols), propCellMap);
    const visualCols = colFilt.cols;
    const totalVisualCols = visualCols.length + 1;
    const defaultColCount = visualCols.filter(c => c.is_default).length;
    const summary = effCfg.grouped
      ? buildAuxProjectGroups(sheetName, rows, td, effCfg)
      : { groups: [], projCount: 0 };
    summary.headerRows = headerRows;
    summary.physicalCols = allVisualCols.length;
    summary.totalVisualCols = totalVisualCols;
    summary.defaultColCount = defaultColCount;
    summary.totalDefaultColCount = colFilt.totalDefaultCount;
    summary.emptyDefaultColCount = colFilt.emptyDefaultCount;
    summary.hiddenEmptyDefaultCols = colFilt.hiddenCount;
    summary.freezeCount = effCfg.freezeCount;
    summary.frozenWidth = effCfg.frozenWidth;
    summary.grouped = Boolean(effCfg.grouped);

    T._auxColMap = new Map();
    T._auxGroupSegments = new Map();
    for (const c of visualCols) T._auxColMap.set(c.key, c);
    for (const g of summary.groups) T._auxGroupSegments.set(g.pid, g.segments);

    const lockedCol = (isAiDrawerOpen() && T.aiBarScope === 'column') ? (T.aiBarTargetCol || T.selectedCell?.column || '') : '';
    const thCls = (colKey, extra = '') => `${extra}${colKey ? ' tizi-th-ai-pick' : ''}${colKey && lockedCol === colKey ? ' tizi-th-ai-locked' : ''}`.trim();
    const thAttr = col => `data-col-key="${escHtml(col.key)}" data-col-idx="${escHtml(col.col_idx ?? '')}" title="点击锁定「${escHtml(col.header_r3 || col.header_r2 || col.label || col.key)}」列并在右侧 AI 抽屉修改或重提"`;
    const freezeClsFor = (col, isHead = false) => {
      if (col._freezeIdx === 1) {
        return `${isHead ? 'tizi-aux-sticky-head ' : ''}tizi-aux-sticky-1${col._isLastFreeze ? ' tizi-aux-sticky-last' : ''}`;
      }
      if (col._freezeIdx === 2) {
        return `${isHead ? 'tizi-aux-sticky-head ' : ''}tizi-aux-sticky-2${col._isLastFreeze ? ' tizi-aux-sticky-last' : ''}`;
      }
      return '';
    };

    // ---- 1:1 2行/3行合并表头 (R1: 分表绿底横幅 + 默认值蓝底横幅; R2: 分组或列标签; R3: 仅3行表渲染) ----
    const r1Cells = [];
    let r1i = 0;
    while (r1i < visualCols.length) {
      const c = visualCols[r1i];
      const r1Text = c.header_r1 || (c.is_default ? '默认值' : effCfg.defaultR1);
      const r1IsDef = Boolean(c.is_default);
      let r1Span = 1;
      while (
        r1i + r1Span < visualCols.length
        && (visualCols[r1i + r1Span].header_r1 || (visualCols[r1i + r1Span].is_default ? '默认值' : effCfg.defaultR1)) === r1Text
        && Boolean(visualCols[r1i + r1Span].is_default) === r1IsDef
      ) {
        r1Span += 1;
      }
      if (r1i === 0) {
        const totalBand = 1 + r1Span;
        const cornerSpan = Math.min(effCfg.freezeCount, totalBand);
        r1Cells.push(`<th colspan="${cornerSpan}" class="tizi-aux-r1-corner tizi-aux-sticky-corner" data-r1-section="${escHtml(r1Text)}">${escHtml(r1Text)}</th>`);
        if (totalBand > cornerSpan) {
          r1Cells.push(`<th colspan="${totalBand - cornerSpan}" class="${r1IsDef ? 'tizi-aux-r1-default' : 'tizi-aux-r1-core'}" data-r1-section="${escHtml(r1Text)}" aria-hidden="true"></th>`);
        }
      } else {
        const defStartCls = c._isDefStart ? ' tizi-aux-def-start' : '';
        const secCls = `${r1IsDef ? 'tizi-aux-r1-default' : 'tizi-aux-r1-core'}${defStartCls}`;
        r1Cells.push(`<th colspan="${r1Span}" class="${secCls}" data-r1-section="${escHtml(r1Text)}"><span class="tizi-bi-r1-sticky-text tizi-aux-r1-sticky-text">${escHtml(r1Text)}</span></th>`);
      }
      r1i += r1Span;
    }

    let theadHtml;
    if (headerRows === 2) {
      const r2Cells = [`<th class="tizi-aux-r2-core tizi-aux-sticky-head tizi-aux-sticky-0">#</th>`];
      for (const c of visualCols) {
        const r2Text = c.header_r2 || c.label || c.key;
        const extra = [
          freezeClsFor(c, true),
          c.is_default ? 'tizi-aux-r2-default' : 'tizi-aux-r2-core',
          c._isDefStart ? 'tizi-aux-def-start' : '',
        ].filter(Boolean).join(' ');
        r2Cells.push(`<th class="${thCls(c.key, extra)}" ${thAttr(c)}>${escHtml(r2Text)}</th>`);
      }
      theadHtml = `
        <thead>
          <tr class="tizi-aux-hdr-r1">${r1Cells.join('')}</tr>
          <tr class="tizi-aux-hdr-r2">${r2Cells.join('')}</tr>
        </thead>`;
    } else {
      const r2Cells = [`<th rowspan="2" class="tizi-aux-r2-core tizi-aux-sticky-head tizi-aux-sticky-0">#</th>`];
      const r3Cells = [];
      let ci = 0;
      while (ci < visualCols.length) {
        const c = visualCols[ci];
        const r1Text = c.header_r1 || (c.is_default ? '默认值' : effCfg.defaultR1);
        const r2Text = c.header_r2 || c.label || c.key;
        if (c.is_standalone) {
          const extra = [
            freezeClsFor(c, true),
            c.is_default ? 'tizi-aux-r2-default' : 'tizi-aux-r2-core',
            c._isDefStart ? 'tizi-aux-def-start' : '',
          ].filter(Boolean).join(' ');
          r2Cells.push(`<th rowspan="2" class="${thCls(c.key, extra)}" ${thAttr(c)}>${escHtml(r2Text)}</th>`);
          ci += 1;
          continue;
        }
        let span = 1;
        while (
          ci + span < visualCols.length
          && !visualCols[ci + span].is_standalone
          && (visualCols[ci + span].header_r1 || (visualCols[ci + span].is_default ? '默认值' : effCfg.defaultR1)) === r1Text
          && (visualCols[ci + span].header_r2 || '') === r2Text
          && Boolean(visualCols[ci + span].is_default) === Boolean(c.is_default)
        ) {
          span += 1;
        }
        const grpCls = [
          c.is_default ? 'tizi-aux-r2-default' : 'tizi-aux-r2-core',
          c._isDefStart ? 'tizi-aux-def-start' : '',
        ].filter(Boolean).join(' ');
        r2Cells.push(`<th colspan="${span}" class="${grpCls}" data-r2-group="${escHtml(r2Text)}">${escHtml(r2Text)}</th>`);
        for (let k = ci; k < ci + span; k++) {
          const sub = visualCols[k];
          const subText = sub.header_r3 || sub.label || sub.key;
          const subExtra = [
            freezeClsFor(sub, true),
            sub.is_default ? 'tizi-aux-r3-default' : 'tizi-aux-r3-core',
            sub._isDefStart ? 'tizi-aux-def-start' : '',
          ].filter(Boolean).join(' ');
          r3Cells.push(`<th class="${thCls(sub.key, subExtra)}" ${thAttr(sub)}>${escHtml(subText)}</th>`);
        }
        ci += span;
      }
      theadHtml = `
        <thead>
          <tr class="tizi-aux-hdr-r1">${r1Cells.join('')}</tr>
          <tr class="tizi-aux-hdr-r2">${r2Cells.join('')}</tr>
          <tr class="tizi-aux-hdr-r3">${r3Cells.join('')}</tr>
        </thead>`;
    }

    const tableClass = `tizi-table tizi-aux-table ${effCfg.cls} is-hdr-${headerRows}${activeFlt === 'blank' ? ' flt-blank' : ''}`;
    const isMatCategorySheet = MAT_CATEGORY_SHEETS.has(sheetName);
    const wtBadgeColKey = isMatCategorySheet
      ? (visualCols.some(c => c.key === '单重（kg）')
          ? '单重（kg）'
          : (visualCols.some(c => c.key === '设计用量（不含损耗）') ? '设计用量（不含损耗）' : (visualCols[0]?.key || '')))
      : '';

    const renderDataRow = (r, g = null, rowExtraCls = '', rowExtraAttrs = '') => {
      const pidAttr = g?.pid ? ` data-project-id="${escHtml(g.pid)}"` : '';
      const rowMatCat = isMatCategorySheet ? resolveRowMatCategory(r) : '';
      const rowWtChk = isMatCategorySheet ? resolveRowUnitWtCheck(r) : null;
      const rowWtFail = (rowWtChk && rowWtChk.ok === false) ? formatUnitWtCheckDetail(rowWtChk) : null;
      const effRowCls = [rowExtraCls, rowWtFail ? 'tizi-row-unit-wt-warn' : ''].filter(Boolean).join(' ');
      const effRowAttrs = `${rowExtraAttrs}${rowMatCat ? ` data-mat-cat="${escHtml(rowMatCat)}"` : ''}${rowWtFail ? ' data-unit-wt-warn="1"' : ''}`;
      const tds = [`<td class="tizi-aux-sticky-0">${escHtml(String(r.line_no ?? (Number(r.row) + 1)))}</td>`];
      for (const col of visualCols) {
        const t = col.key;
        const c = r.cells?.[t] || {};
        const st = T.normalizeCellStatus(c);
        const key = makeCellKey(r.row, t);
        const isSel = Boolean(
          T.selectedCell
          && T.selectedCell.sheet === sheetName
          && T.selectedCell.row === r.row
          && T.selectedCell.column === t
        );
        const isEdit = T.editingCellKey === key;
        const pItem = propCellMap[key];
        const showDiff = Boolean(pItem && pItem._checked && !isEdit);
        const isEmpty = c.value === null || c.value === undefined || c.value === '';
        const fCls = freezeClsFor(col, false);
        const freezePart = fCls ? ` ${fCls}` : '';
        const defCls = `${col.is_default ? ' tizi-td-default' : ''}${col._isDefStart ? ' tizi-aux-def-start' : ''}`;
        const numCls = (!isEdit && !showDiff && (col.numeric || isNumericCellVal(c.value))) ? ' tizi-num' : '';
        const diffCls = showDiff ? (pItem.guardrail_ok === false ? ' tizi-cell-ai-warn' : ' tizi-cell-ai-diff') : '';
        const wtCellCls = (rowWtFail && (t === wtBadgeColKey || t === '单重（kg）' || t === '设计用量（不含损耗）')) ? ' tizi-td-unit-wt-warn' : '';
        const cls = `tizi-st-${st}${freezePart}${defCls}${numCls}${diffCls}${wtCellCls}${isSel ? ' tizi-selected' : ''}`;
        const disp = isEmpty ? '—' : String(c.value);
        const badgeHtml = (!isEdit && !showDiff) ? renderCellBadgeHTML(st, c.value, c.note) : '';
        const unitWtWarnBadge = (rowWtFail && !isEdit && !showDiff && t === wtBadgeColKey)
          ? `<span class="tizi-unit-wt-warn-badge" data-unit-wt-warn-badge="1" title="${escHtml(rowWtFail.hoverTip)}">⚠ ${escHtml(rowWtFail.shortBadge)}</span>`
          : '';

        let structByProjTip = '';
        let structByProjMini = '';
        if (sheetName === '结构设备材料表' && t === '数量（不含损耗）' && !isEdit && !showDiff) {
          const bp = (r.by_project && typeof r.by_project === 'object') ? r.by_project : null;
          const bpEntries = bp ? Object.entries(bp).filter(([, v]) => v && typeof v === 'object') : [];
          const unass = Number(r.unassigned_qty || 0);
          if (bpEntries.length > 0 || unass > 0) {
            const pMap = new Map((typeof T.getProjectsList === 'function' ? T.getProjectsList() : []).map(p => [String(p.project_id || ''), String(p.project_name || p.project_id || '')]));
            const unitStr = String(r.cells?.['单位']?.value || '').trim();
            const parts = bpEntries.map(([pid, info]) => {
              const pname = pMap.get(String(pid)) || String(info.project_name || pid);
              const qStr = info.qty != null ? fmtNumTrim(info.qty, 3) : '—';
              return `${pname}: ${qStr}${unitStr ? ` ${unitStr}` : ''}`;
            });
            if (unass > 0) parts.push(`未拆分混编: ${fmtNumTrim(unass, 3)}${unitStr ? ` ${unitStr}` : ''}`);
            structByProjTip = `分工程构成：${parts.join(' + ')}`;
            structByProjMini = unass > 0
              ? `<span class="tizi-byproj-mini is-warn" title="${escHtml(structByProjTip)}">含未拆</span>`
              : `<span class="tizi-byproj-mini" title="${escHtml(structByProjTip)}">分${bpEntries.length}工程</span>`;
          }
        }

        let content;
        if (isEdit) {
          const baseAttrs = `data-edit-row="${r.row}" data-edit-col="${escHtml(t)}"${g?.pid && g.pid !== '_unassigned' ? ` data-edit-project-id="${escHtml(g.pid)}"` : ''}`;
          if (effCfg.segmentSelectCol && t === effCfg.segmentSelectCol && g && Array.isArray(g.segments) && g.segments.length > 0) {
            content = renderSelectControlHTML(g.segments, c.value, `class="tizi-inline-edit tizi-inline-select" ${baseAttrs}`, false);
          } else if (Array.isArray(col.options) && col.options.length) {
            content = renderSelectControlHTML(col.options, c.value, `class="tizi-inline-edit tizi-inline-select" ${baseAttrs}`, true);
          } else {
            content = `<input class="tizi-inline-edit" ${baseAttrs} value="${escHtml(c.value ?? '')}">`;
          }
        } else if (showDiff) {
          const nv = pItem.new_value === null || pItem.new_value === undefined || pItem.new_value === '' ? '空' : String(pItem.new_value);
          content = `<span class="tizi-cell-diff"><span class="tizi-cell-diff-old">${escHtml(disp)}</span><span class="tizi-cell-diff-arr">→</span><strong class="tizi-cell-diff-new">${escHtml(nv)}</strong></span>`;
        } else if (isEmpty && badgeHtml && !unitWtWarnBadge) {
          content = badgeHtml;
        } else {
          const extras = `${badgeHtml}${structByProjMini}${unitWtWarnBadge}`;
          content = extras
            ? `<span class="tizi-val-wrap"><span>${escHtml(disp)}</span>${extras}</span>`
            : escHtml(disp);
        }

        const baseTip = pItem
          ? `AI 预览变更：${disp} → ${pItem.new_value ?? '空'}${pItem.evidence?.page ? `（P${pItem.evidence.page} · ${pItem.evidence.quote || ''}）` : (pItem.note ? `（${pItem.note}）` : '')}`
          : (c.formula_trace || c.note || disp);
        const extraTipParts = [];
        if (structByProjTip) extraTipParts.push(structByProjTip);
        if (rowWtFail && (t === wtBadgeColKey || t === '单重（kg）' || t === '设计用量（不含损耗）')) {
          extraTipParts.push(rowWtFail.hoverTip);
        }
        const tip = extraTipParts.length ? `${baseTip}｜${extraTipParts.join('｜')}` : baseTip;
        tds.push(`<td class="${cls}" data-row="${r.row}" data-col="${escHtml(t)}"${pidAttr} title="${escHtml(tip)}">${content}</td>`);
      }
      return `<tr class="tizi-aux-data-row${effRowCls ? ` ${effRowCls}` : ''}" data-tr-row="${r.row}"${pidAttr}${effRowAttrs}>${tds.join('')}</tr>`;
    };

    // ---- 模式 A：固定全工程骨架（《结构设备材料表》26 行，按材料大类加视觉分隔线） ----
    if (!effCfg.grouped) {
      if (!rows.length) {
        const hasFilter = (T.tableFilter && T.tableFilter !== 'all')
          || (T.activeProjectFilter && T.activeProjectFilter !== 'all')
          || Boolean(String(T.tableSearch || '').trim());
        const emptyMsg = hasFilter
          ? `当前筛选条件下《${escHtml(sheetName)}》无匹配记录。<button type="button" class="link-button" id="tiziBasicResetFilterBtn" style="margin-left:6px">重置筛选</button>`
          : (td.missing_source ? escHtml(td.missing_source) : `暂无《${escHtml(sheetName)}》提取结果。`);
        return {
          html: `<table class="${tableClass}">${theadHtml}<tbody id="tiziMainTbody"><tr><td colspan="${totalVisualCols}" class="empty">${emptyMsg}</td></tr></tbody></table>`,
          summary,
          deferredEntries: [],
          renderEntry: null,
        };
      }
      let prevCat = '';
      const categories = new Set();
      const trHtml = rows.map((r, i) => {
        const catCol = effCfg.categoryDividerCol || '';
        const rawCat = catCol ? String(r.cells?.[catCol]?.value ?? '').trim() : '';
        if (rawCat) categories.add(rawCat);
        const isCatStart = i > 0 && Boolean(rawCat) && rawCat !== prevCat;
        if (rawCat) prevCat = rawCat;
        return renderDataRow(
          r,
          null,
          isCatStart ? 'tizi-aux-cat-start' : '',
          rawCat ? ` data-aux-cat="${escHtml(rawCat)}"` : ''
        );
      }).join('');
      summary.categoryCount = categories.size;
      return {
        html: `<table class="${tableClass}">${theadHtml}<tbody id="tiziMainTbody">${trHtml}</tbody></table>`,
        summary,
        deferredEntries: [],
        renderEntry: null,
      };
    }

    // ---- 模式 B：按单项工程多 <tbody> 分组 + 吸顶工程横幅 + 服务端小计行 + 60行分帧渲染 ----
    if (!summary.groups.length) {
      const hasFilter = (T.tableFilter && T.tableFilter !== 'all')
        || (T.activeProjectFilter && T.activeProjectFilter !== 'all')
        || Boolean(String(T.tableSearch || '').trim())
        || (isMatCategorySheet && ((T.matCategoryFilter && T.matCategoryFilter !== 'all') || Boolean(T.matUnitWtAnomalyOnly)));
      const emptyMsg = hasFilter
        ? `当前筛选条件下《${escHtml(sheetName)}》无匹配记录。<button type="button" class="link-button" id="tiziBasicResetFilterBtn" style="margin-left:6px">重置筛选</button>`
        : (td.missing_source ? escHtml(td.missing_source) : `暂无《${escHtml(sheetName)}》提取结果。`);
      return {
        html: `<table class="${tableClass}">${theadHtml}<tbody id="tiziMainTbody"><tr><td colspan="${totalVisualCols}" class="empty">${emptyMsg}</td></tr></tbody></table>`,
        summary,
        deferredEntries: [],
        renderEntry: null,
      };
    }

    const renderAuxEntry = entry => renderDataRow(entry.r, entry.g, entry.rowExtraCls || '', entry.rowExtraAttrs || '');
    const SYNC_ROW_CAP = 60;
    let renderedSyncCount = 0;
    const deferredEntries = [];
    const activeProjVal = String(T.activeProjectFilter || 'all');

    const buildBannerStatPills = (g, st) => {
      const pills = [];
      if (effCfg.subtotalKind === 'string') {
        pills.push(`<span class="tizi-tw-stat-pill">${g.segments.length} 段</span>`);
        pills.push(`<span class="tizi-tw-stat-pill"><b>${escHtml(String(st.row_count))}</b> 条</span>`);
        pills.push(`<span class="tizi-tw-stat-pill">悬垂 <b>${escHtml(fmtNumTrim(st.susp_cnt, 0))}</b> 串</span>`);
        pills.push(`<span class="tizi-tw-stat-pill">耐张 <b>${escHtml(fmtNumTrim(st.tens_cnt, 0))}</b> 组</span>`);
        pills.push(`<span class="tizi-tw-stat-pill">跳线 <b>${escHtml(fmtNumTrim(st.jump_cnt, 0))}</b> 串</span>`);
        pills.push(`<span class="tizi-tw-stat-pill">防振锤 <b>${escHtml(fmtNumTrim(st.damper_cnt, 0))}</b> 个</span>`);
      } else if (effCfg.subtotalKind === 'survey') {
        pills.push(`<span class="tizi-tw-stat-pill"><b>${escHtml(String(st.tower_count))}</b> 基</span>`);
        if (Number(st.row_count) !== Number(st.tower_count)) {
          pills.push(`<span class="tizi-tw-stat-pill">${escHtml(String(st.row_count))} 行</span>`);
        }
      } else if (effCfg.subtotalKind === 'material') {
        pills.push(`<span class="tizi-tw-stat-pill">${g.segments.length} 段</span>`);
        pills.push(`<span class="tizi-tw-stat-pill"><b>${escHtml(String(st.row_count))}</b> 项</span>`);
        pills.push(`<span class="tizi-tw-stat-pill">设计用量小计 <b>${escHtml(fmtNumTrim(st.design_qty_sum, 3))}</b></span>`);
      }
      return pills.join('');
    };

    const buildSubtotalRowHTML = (g, st) => {
      const subTds = [`<td class="tizi-aux-sticky-0 tizi-tw-sub-cell tizi-tw-sub-sym" title="单项工程小计">Σ</td>`];
      let vi = 0;
      while (vi < visualCols.length) {
        const col = visualCols[vi];
        const fCls = freezeClsFor(col, false);
        const freezePart = fCls ? ` ${fCls}` : '';
        const defCls = `${col.is_default ? ' tizi-td-default' : ''}${col._isDefStart ? ' tizi-aux-def-start' : ''}`;

        if (effCfg.subtotalKind === 'string') {
          if (col._freezeIdx === 1) {
            subTds.push(`<td class="${freezePart.trim()} tizi-tw-sub-cell tizi-tw-sub-lbl" title="小计 · ${escHtml(g.projectName)}">小计 · ${escHtml(g.projectName)}</td>`);
          } else if (col.col_idx === 4 || col.key === '导线悬垂串.串数') {
            subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="导线悬垂串.串数">${escHtml(fmtNumTrim(st.susp_cnt, 0))}</td>`);
          } else if (col.col_idx === 6 || col.key === '导线耐张串.数量(组)') {
            subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="导线耐张串.数量(组)">${escHtml(fmtNumTrim(st.tens_cnt, 0))}</td>`);
          } else if (col.col_idx === 9 || col.key === '导线跳线串.串数') {
            subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="导线跳线串.串数">${escHtml(fmtNumTrim(st.jump_cnt, 0))}</td>`);
          } else if (col.col_idx === 12 || col.key === '防振锤.数量（个）') {
            subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="防振锤.数量（个）">${escHtml(fmtNumTrim(st.damper_cnt, 0))}</td>`);
          } else {
            subTds.push(`<td class="tizi-tw-sub-cell${defCls}"></td>`);
          }
          vi += 1;
        } else if (effCfg.subtotalKind === 'survey') {
          if (col._freezeIdx === 1) {
            subTds.push(`<td class="${freezePart.trim()} tizi-tw-sub-cell tizi-tw-sub-cnt" data-sub-col="塔位数" title="小计 · ${escHtml(g.projectName)}（${escHtml(String(st.tower_count))} 基）">${escHtml(String(st.tower_count))} 基</td>`);
            vi += 1;
          } else if (vi === 1 && visualCols.length >= 4) {
            subTds.push(`<td colspan="3" class="tizi-tw-sub-cell tizi-tw-sub-lbl" title="小计 · ${escHtml(g.projectName)}">小计 · ${escHtml(g.projectName)}（${escHtml(String(st.tower_count))} 基 / ${escHtml(String(st.row_count))} 行）</td>`);
            vi += 3;
          } else {
            subTds.push(`<td class="tizi-tw-sub-cell${defCls}"></td>`);
            vi += 1;
          }
        } else if (effCfg.subtotalKind === 'material') {
          if (col._freezeIdx === 1) {
            subTds.push(`<td class="${freezePart.trim()} tizi-tw-sub-cell tizi-tw-sub-lbl" title="小计 · ${escHtml(g.projectName)}">小计 · ${escHtml(g.projectName)}</td>`);
          } else if (col._freezeIdx === 2) {
            subTds.push(`<td class="${freezePart.trim()} tizi-tw-sub-cell tizi-tw-sub-cnt" data-sub-col="项数">${escHtml(String(st.row_count))} 项</td>`);
          } else if (col.col_idx === 5 || col.key === '设计用量（不含损耗）') {
            subTds.push(`<td class="tizi-tw-sub-cell tizi-tw-sub-num tizi-num" data-sub-col="设计用量（不含损耗）">${escHtml(fmtNumTrim(st.design_qty_sum, 3))}</td>`);
          } else {
            subTds.push(`<td class="tizi-tw-sub-cell${defCls}"></td>`);
          }
          vi += 1;
        } else {
          subTds.push(`<td class="tizi-tw-sub-cell${freezePart}${defCls}"></td>`);
          vi += 1;
        }
      }
      return `<tr class="tizi-tw-proj-sub" data-proj-sub="${escHtml(g.pid)}">${subTds.join('')}</tr>`;
    };

    const bodiesHtml = summary.groups.map((g, gIdx) => {
      const collapseKey = `${sheetName}::${g.pid}`;
      const isCollapsed = Boolean(T.auxCollapsedProjects?.[collapseKey]);
      const st = g.stats;
      const isOnlyThis = activeProjVal === g.pid;
      const pendCnt = Number(st.pending_count || 0);
      const confCnt = Number(st.conflict_count || 0);

      const bannerRowHtml = `<tr class="tizi-tw-proj-hdr" data-proj-hdr="${escHtml(g.pid)}">
        <td colspan="${totalVisualCols}" class="tizi-tw-proj-hdr-cell">
          <div class="tizi-tw-sticky-banner">
            <button type="button" class="tizi-tw-collapse-btn" data-aux-toggle-proj="${escHtml(g.pid)}" aria-expanded="${!isCollapsed}" title="${isCollapsed ? '展开本单项工程明细' : '折叠本单项工程明细'}">${isCollapsed ? '▸' : '▾'}</button>
            <span class="tizi-bi-proj-idx">#${g.index}</span>
            <strong class="tizi-tw-proj-name" title="${escHtml(g.projectName)}">${escHtml(g.projectName)}</strong>
            ${g.voltageKv ? `<span class="tizi-tw-kv-badge">${escHtml(g.voltageKv)}</span>` : ''}
            ${buildBannerStatPills(g, st)}
            ${confCnt > 0 ? `<span class="tizi-tw-stat-pill bad">冲突 ${confCnt}</span>` : ''}
            ${pendCnt > 0 ? `<span class="tizi-tw-stat-pill warn">AI待核 ${pendCnt}</span>` : ''}
            <span class="tizi-tw-banner-acts">
              <button type="button" class="tizi-tw-proj-btn" data-aux-add-row="${escHtml(g.pid)}" title="在本单项工程末尾新增一行（自动绑定所属单项工程${effCfg.segmentSelectCol ? '与首条线路段' : ''}）">+ 本工程增行</button>
              ${g.pid !== '_unassigned' ? `<button type="button" class="tizi-tw-proj-btn${isOnlyThis ? ' active' : ''}" data-tw-only-proj="${escHtml(g.pid)}" title="${isOnlyThis ? '恢复查看全部单项工程' : '仅看此单项工程'}">${isOnlyThis ? '查看全部' : '仅看此工程'}</button>` : ''}
            </span>
          </div>
        </td>
      </tr>`;

      let dataRowsHtml = '';
      if (!isCollapsed) {
        const syncChunk = [];
        const isSurveyGrouping = effCfg.subtotalKind === 'survey';
        let prevSurveyTower = '';
        let surveyBlockIdx = -1;
        for (let localIdx = 0; localIdx < g.rows.length; localIdx++) {
          const rObj = g.rows[localIdx];
          let rowExtraCls = '';
          let rowExtraAttrs = '';
          if (isSurveyGrouping) {
            const rawTower = String(
              rObj.tower_id
              || rObj.cells?.['杆塔号']?.value
              || (String(rObj.row_id || '').includes('#') ? String(rObj.row_id).split('#')[0] : '')
              || ''
            ).trim();
            const effTower = rawTower || prevSurveyTower || `T${localIdx + 1}`;
            const explicitLayer1 = rObj.layer_idx !== undefined && rObj.layer_idx !== null && Number(rObj.layer_idx) === 1;
            const isTowerStart = localIdx === 0 || (Boolean(rawTower) && rawTower !== prevSurveyTower) || (explicitLayer1 && !rawTower);
            if (isTowerStart) {
              surveyBlockIdx += 1;
              prevSurveyTower = effTower;
            }
            const clsParts = [];
            if (isTowerStart) clsParts.push('tizi-survey-tower-start');
            else clsParts.push('tizi-survey-tower-cont');
            if (surveyBlockIdx % 2 === 1) clsParts.push('tizi-survey-blk-alt');
            rowExtraCls = clsParts.join(' ');
            rowExtraAttrs = ` data-survey-tower="${escHtml(effTower)}" data-survey-blk="${surveyBlockIdx}"`;
          }
          const entry = { g, r: rObj, localIdx, rowExtraCls, rowExtraAttrs };
          if (renderedSyncCount < SYNC_ROW_CAP) {
            syncChunk.push(renderAuxEntry(entry));
            renderedSyncCount += 1;
          } else {
            deferredEntries.push(entry);
          }
        }
        dataRowsHtml = syncChunk.join('');
      }

      const subtotalRowHtml = buildSubtotalRowHTML(g, st);
      return `<tbody class="tizi-tw-proj-block tizi-aux-proj-block${gIdx % 2 === 1 ? ' is-alt' : ''}${isCollapsed ? ' is-collapsed' : ''}" data-project-id="${escHtml(g.pid)}">${bannerRowHtml}${dataRowsHtml}${subtotalRowHtml}</tbody>`;
    }).join('');

    return {
      html: `<table class="${tableClass}">${theadHtml}${bodiesHtml}</table>`,
      summary,
      deferredEntries,
      renderEntry: renderAuxEntry,
    };
  }

  T._buildAuxTemplateTableHTML = auxTemplateTableHTML;

  function isNumericCellVal(v) {
    if (v === null || v === undefined || v === '') return false;
    return /^-?\d+(?:\.\d+)?$/.test(String(v).trim());
  }

  const BATCH_CONFIRM_SHEETS = new Set([
    '基本信息', '杆塔明细表', '基础库', '基础明细表',
    '串型汇总表', '勘测信息一览表', '结构设备材料表', '电气设备材料表', '光缆设备材料表',
  ]);
  const CELL_STATUS_CLASSES = [
    'tizi-st-extract', 'tizi-st-rule', 'tizi-st-ai_pending',
    'tizi-st-pending', 'tizi-st-conflict', 'tizi-st-manual',
    'tizi-st-drawing', 'tizi-st-empty',
  ];

  function shortBatchColLabel(colKey, colMeta) {
    const k = String(colKey || '').trim();
    if (k.length <= 16) return k;
    const lbl = String(colMeta?.label || '').trim();
    if (lbl && lbl.length <= 16) return lbl;
    return k.slice(0, 15) + '…';
  }

  function getBatchConfirmColInfo() {
    const sheet = T.activeSheet;
    if (!BATCH_CONFIRM_SHEETS.has(sheet)) {
      return { visible: false, colKey: '', shortLabel: '', pendingCount: 0, conflictCount: 0 };
    }
    const sel = (T.selectedCell && T.selectedCell.sheet === sheet) ? T.selectedCell : null;
    if (!sel || !sel.column || sel.flib_empty_slot || sel.terrain_type || sel.gen_slot != null || sel.monitor_slot != null) {
      return { visible: false, colKey: '', shortLabel: '', pendingCount: 0, conflictCount: 0 };
    }
    const colKey = String(sel.column);
    const cols = T.tableData?.columns || [];
    const colMeta = cols.find(c => c && c.key === colKey) || null;
    if (isVirtualColumn(colMeta) || isProjectLinkColumn(colMeta) || colMeta?.readonly === true) {
      return { visible: false, colKey: '', shortLabel: '', pendingCount: 0, conflictCount: 0 };
    }
    const rows = T.tableData?.rows || [];
    const dedupeByProj = sheet === '基本信息' && inferBasicColScope(colMeta || { key: colKey }) === 'project';
    const seenProjPending = new Set();
    const seenProjConflict = new Set();
    let pendingCount = 0;
    let conflictCount = 0;
    for (const r of rows) {
      const c = r?.cells?.[colKey];
      if (!c) continue;
      const st = T.normalizeCellStatus(c);
      const pid = String(r.project_id || r.cells?.['单项工程名称']?.value || r.row);
      if (st === 'conflict') {
        if (!dedupeByProj || !seenProjConflict.has(pid)) {
          seenProjConflict.add(pid);
          conflictCount += 1;
        }
        continue;
      }
      if ((st === 'pending' || st === 'ai_pending') && !c.require_explicit_choice && c.guardrail_ok !== false) {
        if (!dedupeByProj || !seenProjPending.has(pid)) {
          seenProjPending.add(pid);
          pendingCount += 1;
        }
      }
    }
    return {
      visible: pendingCount > 0,
      colKey,
      shortLabel: shortBatchColLabel(colKey, colMeta),
      pendingCount,
      conflictCount,
    };
  }

  function syncBatchConfirmColBtn(paneEl) {
    const btn = paneEl?.querySelector('#tiziBatchConfirmColBtn');
    if (!btn) return;
    const info = getBatchConfirmColInfo();
    if (info.visible) {
      btn.hidden = false;
      btn.disabled = Boolean(T.batchConfirmingCol);
      btn.dataset.colKey = info.colKey;
      btn.dataset.colLabel = info.shortLabel;
      btn.innerHTML = `<span class="tizi-bcol-lbl">✓ 签认本列「${escHtml(info.shortLabel)}」</span><span class="tizi-bcol-cnt">${info.pendingCount}</span>`;
      btn.title = `一键签认本列「${info.colKey}」的 ${info.pendingCount} 处非冲突待核项${info.conflictCount > 0 ? `（自动跳过 ${info.conflictCount} 处冲突项）` : ''}`;
    } else {
      btn.hidden = true;
      btn.disabled = true;
      btn.dataset.colKey = '';
      btn.dataset.colLabel = '';
    }
  }

  T.handleTablePaste = function (e) {
    if (!e || e._tiziPasteHandled || T.editingCellKey || T.batchPasting) return false;
    const targetTag = (e.target?.tagName || '').toLowerCase();
    const activeTag = (document.activeElement?.tagName || '').toLowerCase();
    if (
      targetTag === 'input' || targetTag === 'textarea' || targetTag === 'select' || e.target?.isContentEditable
      || activeTag === 'input' || activeTag === 'textarea' || activeTag === 'select' || document.activeElement?.isContentEditable
    ) {
      return false;
    }
    const sel = (T.selectedCell && T.selectedCell.sheet === T.activeSheet) ? T.selectedCell : null;
    if (!sel || !sel.column) return false;
    const cols = T.tableData?.columns || [];
    const colMeta = cols.find(c => c && c.key === sel.column) || null;
    if (isVirtualColumn(colMeta) || isProjectLinkColumn(colMeta)) return false;

    const raw = e.clipboardData?.getData?.('text/plain')
      ?? (typeof window !== 'undefined' ? window.clipboardData?.getData?.('Text') : '')
      ?? '';
    const matrix = typeof T.parseClipboardTsv === 'function' ? T.parseClipboardTsv(raw) : [];
    const rowCount = matrix.length;
    const colCount = matrix.reduce((m, r) => Math.max(m, Array.isArray(r) ? r.length : 0), 0);
    if (rowCount === 0 || colCount === 0) return false;

    const isFlibEmptySlot = Boolean(sel.flib_empty_slot && sel.sheet === '基础库');
    if (!(rowCount > 1 || colCount > 1 || isFlibEmptySlot)) return false;

    e._tiziPasteHandled = true;
    if (typeof e.preventDefault === 'function') e.preventDefault();
    const startRow = Number.isFinite(Number(sel.row)) ? Number(sel.row) : 0;
    const projId = sel.project_id
      || (T.activeProjectFilter && T.activeProjectFilter !== 'all' ? T.activeProjectFilter : null);
    if (typeof T.batchPasteClipboard === 'function') {
      T.batchPasteClipboard(startRow, sel.column, matrix, { sheet: sel.sheet, project_id: projId });
    }
    return true;
  };

  T.patchTableCellDOM = function (row, column, cellObj) {
    if (!T.paneEl || T.activeTab !== 'table') return false;
    const colEsc = cssEscapeSafe(column);
    const td = T.paneEl.querySelector(
      `.tizi-table td[data-row="${row}"][data-col="${colEsc}"]:not([data-terrain-type]):not([data-gen-slot]):not([data-monitor-slot])`
    );
    if (!td) return false;
    const c = (cellObj && typeof cellObj === 'object') ? cellObj : {};
    const st = T.normalizeCellStatus(c);
    const isEmpty = c.value === null || c.value === undefined || c.value === '';
    const rowObj = (T._rowMap && T._rowMap.get(row)) || (T.tableData?.rows || []).find(r => r.row === row) || null;
    const colMeta = (T.activeSheet === '基础库' && T._flibColMap?.get(column))
      || (AUX_SHEET_CONFIG[T.activeSheet] && T._auxColMap?.get(column))
      || (T.tableData?.columns || []).find(x => x && x.key === column)
      || null;
    const isStraightExempt = Boolean(
      T.activeSheet === '杆塔明细表'
      && column === T.TOWER_ANGLE_COL
      && isEmpty
      && rowObj
      && T.isStraightTowerRow(rowObj)
    );
    const isNum = !isStraightExempt && (
      colMeta?.numeric === true
      || (T.activeSheet === '杆塔明细表' && isTowerColNumeric(colMeta))
      || ((T.activeSheet === '基础库' || T.activeSheet === '基础明细表') && isFoundationColNumeric(colMeta))
      || (Boolean(AUX_SHEET_CONFIG[T.activeSheet]) && isAuxColNumeric(colMeta))
      || isNumericCellVal(c.value)
    );

    CELL_STATUS_CLASSES.forEach(cls => td.classList.remove(cls));
    td.classList.remove('tizi-cell-ai-diff', 'tizi-cell-ai-warn');
    td.classList.add(`tizi-st-${st}`);
    td.classList.toggle('tizi-tw-e-exempt', isStraightExempt);
    td.classList.toggle('tizi-num', isNum);

    const disp = isEmpty ? '—' : String(c.value);
    const badgeHtml = !isStraightExempt ? renderCellBadgeHTML(st, c.value, c.note) : '';
    const matWtChk = (MAT_CATEGORY_SHEETS.has(T.activeSheet) && rowObj) ? resolveRowUnitWtCheck(rowObj) : null;
    const matWtFail = (matWtChk && matWtChk.ok === false) ? formatUnitWtCheckDetail(matWtChk) : null;
    const matWtBadge = (matWtFail && column === '单重（kg）')
      ? `<span class="tizi-unit-wt-warn-badge" data-unit-wt-warn-badge="1" title="${escHtml(matWtFail.hoverTip)}">⚠ ${escHtml(matWtFail.shortBadge)}</span>`
      : '';
    let content;
    if (isStraightExempt) {
      content = '<span class="tizi-tw-straight-hint">直线塔不填</span>';
    } else if (isEmpty && badgeHtml && !matWtBadge) {
      content = badgeHtml;
    } else {
      const extras = `${badgeHtml}${matWtBadge}`;
      content = extras ? `<span class="tizi-val-wrap"><span>${escHtml(disp)}</span>${extras}</span>` : escHtml(disp);
    }

    if (T.activeSheet === '杆塔明细表' && column === '交叉跨越.跨越数量') {
      content = `<span class="tizi-tw-cross-s-wrap"><span>${content}</span><button type="button" class="tizi-tw-add-cross-btn" data-cross-add-row="${row}" title="为本基杆塔新增一条同塔交叉跨越续行">+ 跨越</button></span>`;
    } else if (T.activeSheet === '基础明细表' && column === '杆塔号') {
      content = `<span class="tizi-fdn-tower-wrap"><span>${content}</span><button type="button" class="tizi-fdn-pdf-btn" data-fdn-jump-pdf-row="${row}" title="一键定位《杆塔及基础配置明细表》该塔位所在页">📄</button></span>`;
    }

    td.innerHTML = content;
    const baseTitle = isStraightExempt
      ? '直线塔无需填写线路转角度数（已豁免留空校验）'
      : String(c.formula_trace || c.note || disp);
    td.title = (matWtFail && (column === '单重（kg）' || column === '设计用量（不含损耗）'))
      ? `${baseTitle}｜${matWtFail.hoverTip}`
      : baseTitle;
    return true;
  };

  function buildTableKpiStripHTML(curSheetMeta, rows, kpiColCount, isCustomCoreSheet, isTemplateOnlyEmpty) {
    const tz = T.tiziSummary(), sm = tz.summary || {};
    const wbChecks = T.statusData?.workbook_checks?.length ? T.statusData.workbook_checks : (T.statusData?.checks || []);
    const chkSum = typeof T.summarizeChecks === 'function'
      ? T.summarizeChecks(wbChecks)
      : { pass: wbChecks.filter(c => c.ok).length, action: wbChecks.filter(c => !c.ok).length, info: 0, total: wbChecks.length };
    const confCnt = Number(curSheetMeta.conflict || 0);
    const pendCnt = Number(curSheetMeta.pending || 0);
    const totalCoreCells = Number(curSheetMeta.rows || 0) * Number(curSheetMeta.core_cols || 0);
    const blankCnt = totalCoreCells > 0 ? Math.max(0, totalCoreCells - Number(curSheetMeta.filled || 0)) : 0;
    const drawerOpen = isAiDrawerOpen();
    const latestActive = (Array.isArray(T.statusData?.ai_batches) ? T.statusData.ai_batches : []).find(b => !b.reverted && b.batch_id !== T.dismissedBatchId);
    const kpiBatchHtml = (!drawerOpen && latestActive)
      ? `<span class="tizi-kpi-batch" title="${escHtml(latestActive.rule_summary || '')}">✓ AI已改 ${latestActive.applied_count} 格 <button type="button" data-table-revert-batch="${escHtml(latestActive.batch_id)}">↶ 撤销</button><button type="button" class="close" id="tiziDismissBatchBtn" aria-label="隐藏">✕</button></span>`
      : '';
    return `<div class="tizi-kpi-strip" data-kpi-cols="${kpiColCount}" data-kpi-has-defaults="${isCustomCoreSheet ? '1' : '0'}">
      <span class="tizi-kpi-item">${escHtml(T.activeSheet)} <b>${curSheetMeta.rows ?? rows.length}</b> 行 · ${kpiColCount} 列${(isCustomCoreSheet || T.showDefaults) ? '（含全部默认列）' : ''}</span>
      <i class="tizi-kpi-sep"></i>
      ${isTemplateOnlyEmpty
        ? `<span class="tizi-kpi-item">状态 <b class="good">模板展示</b></span>`
        : `<span class="tizi-kpi-item">填充率 <b class="good">${curSheetMeta.coverage ?? sm.coverage}%</b></span>`}
      <i class="tizi-kpi-sep"></i>
      ${confCnt > 0 ? `<button type="button" class="tizi-kpi-link" id="tiziFilterConflictMetric" title="点击筛选本表冲突单元格">冲突 <b class="bad">${confCnt}</b></button><i class="tizi-kpi-sep"></i>` : ''}
      <button type="button" class="tizi-kpi-link" id="tiziFilterPendingMetric" title="点击筛选本表 AI待核 单元格">AI待核 <b class="${pendCnt ? 'warn' : 'good'}">${pendCnt}</b></button>
      ${blankCnt > 0 ? `<i class="tizi-kpi-sep"></i><button type="button" class="tizi-kpi-link" id="tiziFilterBlankMetric" title="点击筛选本表留空单元格">留空 <b style="color:#6c7670">${blankCnt}</b></button>` : ''}
      <i class="tizi-kpi-sep"></i>
      <button type="button" class="tizi-kpi-link" id="tiziGoDeliveryMetric" title="查看全工程双源交叉校验明细（通过 / 超差待处理 / 已核放行或无基准）">全工程校验 <b class="good">${chkSum.pass}通过</b>${chkSum.action > 0 ? ` · <b class="bad">${chkSum.action}超差</b>` : ''}${chkSum.info > 0 ? ` <small style="color:#7a827d">(${chkSum.info}已核/无基准)</small>` : ''}</button>
      <i class="tizi-kpi-sep"></i>
      <button type="button" class="tizi-kpi-link" id="tiziOpenOnboardKpiBtn" title="打开三步冷启动向导（配置工程分卷、定额省份、分册角色与院标模板）">🧭 冷启动向导</button>
      ${kpiBatchHtml}
      <span class="tizi-kpi-spacer"></span>
      <span class="tizi-kpi-item" style="color:#88928c;font-size:11px;white-space:nowrap">单击定位 · 双击改 · Space确认 · Esc标待核 · Alt+↓/↑跨表巡检</span>
    </div>`;
  }

  T.refreshTableChrome = function () {
    const paneEl = T.paneEl;
    if (!paneEl || T.activeTab !== 'table') return;
    const tz = T.tiziSummary(), sm = tz.summary || {};
    if (T.tableData && Array.isArray(T.statusData?.sheets)) {
      T.tableData.sheets = T.statusData.sheets;
    }
    const sheets = T.statusData?.sheets || T.tableData?.sheets || [];
    const curSheetMeta = sheets.find(s => s.name === T.activeSheet) || { rows: sm.rows, pending: sm.pending, conflict: 0, coverage: sm.coverage, core_cols: sm.targets };
    const rows = T.tableData?.rows || [];
    const isCustomCoreSheet = T.isAlwaysDefaultsSheet(T.activeSheet)
      && (!AUX_SHEET_CONFIG[T.activeSheet] || (T.tableData?.columns || []).some(c => c && c.is_default));
    const isTemplateOnlyEmpty = Boolean((T.activeSheet === '基础库' || T.tableData?.template_only || curSheetMeta.template_only || curSheetMeta.manual_template_only) && rows.length === 0);

    const kpiEl = paneEl.querySelector('.tizi-kpi-strip');
    if (kpiEl) {
      const colCnt = Number(kpiEl.dataset.kpiCols) || (T.tableData?.columns?.length || 0);
      kpiEl.outerHTML = buildTableKpiStripHTML(curSheetMeta, rows, colCnt, isCustomCoreSheet, isTemplateOnlyEmpty);
      paneEl.querySelector('#tiziFilterConflictMetric')?.addEventListener('click', () => T.setSheetCellFilter('conflict'));
      paneEl.querySelector('#tiziFilterPendingMetric')?.addEventListener('click', () => T.setSheetCellFilter('pending'));
      paneEl.querySelector('#tiziFilterBlankMetric')?.addEventListener('click', () => T.setSheetCellFilter('blank'));
      paneEl.querySelector('#tiziGoDeliveryMetric')?.addEventListener('click', () => T.switchTiziTab('delivery', true));
      paneEl.querySelector('#tiziOpenOnboardKpiBtn')?.addEventListener('click', () => {
        if (typeof T.openOnboardingWizard === 'function') T.openOnboardingWizard(1);
      });
      paneEl.querySelector('#tiziDismissBatchBtn')?.addEventListener('click', () => {
        const latest = (T.statusData?.ai_batches || []).find(b => !b.reverted);
        if (latest) T.dismissedBatchId = latest.batch_id;
        T.renderPane();
      });
      paneEl.querySelectorAll('.tizi-kpi-strip [data-table-revert-batch]').forEach(btn => {
        btn.onclick = async () => {
          try {
            const res = await T.tiziPost('proposal/revert', { batch_id: btn.dataset.tableRevertBatch || '', notify_chat: true });
            T.aiDrawerHistory = (T.aiDrawerHistory || []).slice(-18).concat([{
              role: 'assistant',
              kind: 'info',
              text: `↶ 已整批撤销 ${res.reverted} 个单元格并重算校验。`,
            }]);
            toast(`已整批撤销 ${res.reverted} 个单元格并重算校验`);
            if (typeof refresh === 'function') await refresh(true);
            await T.loadStatus(true);
          } catch (e) { toast(e.message); }
        };
      });
    }

    const confCnt = Number(curSheetMeta.conflict || 0);
    const pendCnt = Number(curSheetMeta.pending || 0);
    const totalCoreCells = Number(curSheetMeta.rows || 0) * Number(curSheetMeta.core_cols || 0);
    const blankCnt = totalCoreCells > 0 ? Math.max(0, totalCoreCells - Number(curSheetMeta.filled || 0)) : 0;
    const fltConfBtn = paneEl.querySelector('[data-tizi-flt="conflict"]');
    if (fltConfBtn) fltConfBtn.textContent = confCnt ? `冲突 (${confCnt})` : '冲突';
    const fltPendBtn = paneEl.querySelector('[data-tizi-flt="pending"]');
    if (fltPendBtn) fltPendBtn.textContent = pendCnt ? `AI待核 (${pendCnt})` : 'AI待核';
    const fltBlankBtn = paneEl.querySelector('[data-tizi-flt="blank"]');
    if (fltBlankBtn) fltBlankBtn.textContent = blankCnt ? `留空 (${blankCnt})` : '留空';

    const dockEl = paneEl.querySelector('.tizi-sheet-dock');
    if (dockEl) {
      const prevBar = dockEl.querySelector('.tizi-sheet-bar');
      const prevScrollLeft = prevBar ? prevBar.scrollLeft : 0;
      dockEl.outerHTML = sheetBarHTML();
      const newDock = paneEl.querySelector('.tizi-sheet-dock');
      if (newDock) {
        const nextBar = newDock.querySelector('.tizi-sheet-bar');
        if (nextBar) nextBar.scrollLeft = prevScrollLeft;
        newDock.querySelectorAll('[data-tizi-sheet]').forEach(b => {
          b.onclick = () => T.switchSheet(b.dataset.tiziSheet);
        });
        newDock.querySelector('#tiziSheetScrollLeft')?.addEventListener('click', () => {
          nextBar?.scrollBy({ left: -240, behavior: 'smooth' });
        });
        newDock.querySelector('#tiziSheetScrollRight')?.addEventListener('click', () => {
          nextBar?.scrollBy({ left: 240, behavior: 'smooth' });
        });

      }
    }

    const approveBtn = paneEl.querySelector('#tiziApproveExportBtn');
    if (approveBtn) {
      const hitl = T.statusData?.hitl_review || {};
      const p0Global = Number(hitl.p0_count || 0);
      const needsResign = T.needsResignExport();
      approveBtn.classList.toggle('tizi-resign-pulse', needsResign);
      const lblEl = approveBtn.querySelector('.tizi-btn-label');
      if (lblEl) {
        lblEl.textContent = T.approvingExport ? '签批中…' : (p0Global > 0 ? `待裁冲突 (${p0Global})` : (needsResign ? '复核签批并导出' : '正式版交付'));
      }
    }

    syncBatchConfirmColBtn(paneEl);
  };

  function resolveSelectedRowObj(sel) {
    if (!sel || sel.row == null) return null;
    return (T._rowMap && T._rowMap.get(sel.row))
      || (T.tableData?.rows || []).find(r => r && r.row === sel.row)
      || null;
  }

  function buildStringsDualSourceHTML(sel, rowObj, sheetMeta) {
    if (T.activeSheet !== '串型汇总表' || !sel || !sel.cell) return '';
    const cell = sel.cell || {};
    const ds = cell.dual_source || cell.prov?.dual_source || rowObj?.dual_source || null;
    const recSum = (sheetMeta && typeof sheetMeta.reconcile_summary === 'object') ? sheetMeta.reconcile_summary : null;
    const primarySrc = String(
      (ds && typeof ds === 'object' ? ds.primary_source : '')
      || sheetMeta?.primary_source
      || ''
    ).trim();
    const noteTxt = String(cell.note || '').trim();
    const hasDualNote = /电气|清册|双源|回退|核对|翻倍|套\/付|单联/.test(noteTxt);
    if (!ds && !hasDualNote && !primarySrc && !recSum) return '';

    const srcLabel = s => {
      const k = String(s || '').trim().toLowerCase();
      if (k === 'elec_tower' || k === 'electrical_tower') return '电气杆塔明细表（主源）';
      if (k === 'materials' || k === 'material_list') return '线路设备材料清册';
      return s || '—';
    };

    if (typeof ds === 'string') {
      return `<div class="tizi-prov-extra tizi-dual-src-card" id="tiziDualSourceCard">
        <div class="tizi-prov-extra-head">
          <span class="tizi-prov-extra-tag">⇄ 双源核对 · 串型汇总表</span>
          ${primarySrc ? `<span class="tizi-prov-extra-sub">当前主源：${escHtml(srcLabel(primarySrc))}</span>` : ''}
        </div>
        <div class="tizi-dual-src-note">${escHtml(ds)}</div>
      </div>`;
    }

    const dsObj = (ds && typeof ds === 'object') ? ds : {};
    const elecVal = dsObj.elec_tower_qty ?? dsObj.elec_qty ?? dsObj.tower_qty ?? dsObj.elec_tower ?? dsObj.primary_qty;
    const matVal = dsObj.material_qty ?? dsObj.materials_qty ?? dsObj.mat_qty ?? dsObj.materials ?? dsObj.secondary_qty;
    const diffVal = dsObj.diff;
    const dsStatusRaw = String(dsObj.status || dsObj.result || '').trim().toLowerCase();
    const cellSt = T.normalizeCellStatus(cell);
    const hasDoublingRisk = Boolean(dsObj.doubling_risk);
    const isMatched = dsObj.matched === true;
    const isUnmatched = dsObj.matched === false;
    let badgeCls = 'basic';
    let badgeTxt = '双源对比';
    if (hasDoublingRisk) {
      badgeCls = 'bad';
      badgeTxt = '2倍翻倍风险 · 需裁决';
    } else if (cellSt === 'conflict' || isUnmatched || dsStatusRaw === 'conflict' || dsStatusRaw === 'mismatch' || (diffVal != null && Number(diffVal) !== 0)) {
      badgeCls = 'bad';
      badgeTxt = '存在差异 · 需裁决';
    } else if (isMatched || dsStatusRaw === 'matched' || dsStatusRaw === 'ok' || dsStatusRaw === 'aligned' || (elecVal != null && matVal != null && Number(elecVal) === Number(matVal))) {
      badgeCls = 'good';
      badgeTxt = '双源闭合一致';
    } else if (dsStatusRaw === 'fallback' || primarySrc === 'materials') {
      badgeCls = 'warn';
      badgeTxt = '单源回退材料清册';
    }
    const matUnit = String(dsObj.material_unit || dsObj.unit || '').trim();
    const matSpare = dsObj.material_spare;
    const towerCnt = dsObj.elec_tower_towers;
    const elecDisp = elecVal !== undefined && elecVal !== null && elecVal !== '' ? String(elecVal) : '—';
    const matDisp = matVal !== undefined && matVal !== null && matVal !== ''
      ? `${String(matVal)}${matUnit ? ` ${matUnit}` : ''}`
      : '—';
    const elecNoteParts = [];
    if (towerCnt != null && towerCnt !== '') elecNoteParts.push(`覆盖 ${String(towerCnt)} 基塔`);
    if (dsObj.elec_note || dsObj.elec_detail) elecNoteParts.push(String(dsObj.elec_note || dsObj.elec_detail).trim());
    const elecNote = elecNoteParts.join(' · ');
    const matNoteParts = [];
    if (matSpare != null && matSpare !== '' && Number(matSpare) > 0) {
      matNoteParts.push(`另含备用 ${String(matSpare)}${matUnit ? ` ${matUnit}` : ''}`);
    }
    if (dsObj.mat_note || dsObj.materials_detail) matNoteParts.push(String(dsObj.mat_note || dsObj.materials_detail).trim());
    const matNote = matNoteParts.join(' · ');
    const dsNote = String(dsObj.summary || dsObj.note || dsObj.warning || dsObj.message || (hasDualNote ? noteTxt : '')).trim();
    const covVal = sheetMeta?.elec_tower_coverage;
    const covHint = (covVal != null && Number.isFinite(Number(covVal)))
      ? `电气塔位表覆盖率 ${Math.round(Number(covVal) * 100)}%`
      : '';

    return `<div class="tizi-prov-extra tizi-dual-src-card" id="tiziDualSourceCard">
      <div class="tizi-prov-extra-head">
        <span class="tizi-prov-extra-tag">⇄ 双源核对 · 电气塔位表 vs 材料清册</span>
        <span class="badge ${badgeCls}">${escHtml(badgeTxt)}</span>
        ${primarySrc ? `<span class="tizi-prov-extra-sub">主源：${escHtml(srcLabel(primarySrc))}</span>` : ''}
        ${covHint ? `<span class="tizi-prov-extra-sub">${escHtml(covHint)}</span>` : ''}
      </div>
      ${(elecVal != null || matVal != null) ? `<div class="tizi-dual-src-cols">
        <div class="tizi-dual-src-box">
          <small>电气杆塔明细表（逐塔汇总）</small>
          <b>${escHtml(elecDisp)}</b>${elecNote ? `<span>${escHtml(elecNote)}</span>` : ''}
        </div>
        <div class="tizi-dual-src-vs" aria-hidden="true">vs</div>
        <div class="tizi-dual-src-box">
          <small>线路设备材料清册（设计用量）</small>
          <b>${escHtml(matDisp)}</b>${matNote ? `<span>${escHtml(matNote)}</span>` : ''}
        </div>
        ${diffVal != null ? `<div class="tizi-dual-src-box is-diff"><small>双源差值</small><b>${Number(diffVal) > 0 ? '+' : ''}${escHtml(String(diffVal))}</b></div>` : ''}
      </div>` : ''}
      ${dsNote ? `<div class="tizi-dual-src-note">${escHtml(dsNote)}</div>` : ''}
    </div>`;
  }

  function buildStructByProjectHTML(sel, rowObj) {
    if (T.activeSheet !== '结构设备材料表' || !rowObj) return '';
    const bp = (rowObj.by_project && typeof rowObj.by_project === 'object')
      ? rowObj.by_project
      : (sel?.cell?.by_project && typeof sel.cell.by_project === 'object' ? sel.cell.by_project : null);
    const bpEntries = bp ? Object.entries(bp).filter(([, v]) => v && typeof v === 'object') : [];
    const unass = Number(rowObj.unassigned_qty || 0);
    if (!bpEntries.length && unass <= 0) return '';

    const pMap = new Map((typeof T.getProjectsList === 'function' ? T.getProjectsList() : []).map(p => [String(p.project_id || ''), String(p.project_name || p.project_id || '')]));
    const matName = String(rowObj.cells?.['材料名称']?.value || '').trim();
    const matSpec = String(rowObj.cells?.['规格']?.value || '').trim();
    const unit = String(rowObj.cells?.['单位']?.value || '').trim();
    const totalVal = rowObj.cells?.['数量（不含损耗）']?.value;
    const pills = bpEntries.map(([pid, info]) => {
      const pname = pMap.get(String(pid)) || String(info.project_name || pid);
      const qStr = info.qty != null ? fmtNumTrim(info.qty, 3) : '—';
      const sup = info.supplier ? ` · ${info.supplier}` : '';
      const trace = String(info.trace || '').trim();
      return `<span class="tizi-byproj-pill" title="${escHtml(trace || `${pname}: ${qStr}${unit ? ` ${unit}` : ''}${sup}`)}"><b>${escHtml(pname)}</b><span>${escHtml(qStr)}${unit ? ` ${escHtml(unit)}` : ''}${sup ? escHtml(sup) : ''}</span></span>`;
    });
    if (unass > 0) {
      pills.push(`<span class="tizi-byproj-pill is-unassigned" title="材料清册中未明确归属单一单项工程的混编量；分卷导出时各子卷将安全留空并在「校验与导出」提供分摊权重建议"><b>⚠ 未拆分混编</b><span>${escHtml(fmtNumTrim(unass, 3))}${unit ? ` ${escHtml(unit)}` : ''}</span></span>`);
    }
    return `<div class="tizi-prov-extra tizi-byproj-bar" id="tiziStructByProjectBar">
      <div class="tizi-prov-extra-head">
        <span class="tizi-prov-extra-tag">⊞ 分工程拆分构成</span>
        <span class="tizi-prov-extra-sub">${escHtml([matName, matSpec].filter(Boolean).join(' · '))}${totalVal != null && totalVal !== '' ? ` · 全工程合计 ${escHtml(String(totalVal))}${unit ? ` ${escHtml(unit)}` : ''}` : ''}</span>
      </div>
      <div class="tizi-byproj-pills">${pills.join('')}</div>
    </div>`;
  }

  function buildMaterialUnitWtCardHTML(sel, rowObj) {
    if (!MAT_CATEGORY_SHEETS.has(T.activeSheet) || !rowObj) return '';
    const wtChk = resolveRowUnitWtCheck(rowObj);
    if (!wtChk || (wtChk.ok !== false && wtChk.checked !== true)) return '';
    const info = formatUnitWtCheckDetail(wtChk);
    if (!info) return '';
    const cat = resolveRowMatCategory(rowObj);
    const matName = String(rowObj.cells?.['材料名称']?.value || '').trim();
    const matSpec = String(rowObj.cells?.['规格型号']?.value || '').trim();
    const matDesc = [matName, matSpec].filter(Boolean).join(' · ');
    return `<div class="tizi-prov-extra tizi-unit-wt-card${info.isFail ? ' is-warn' : ' is-ok'}" id="tiziUnitWtCheckCard">
      <div class="tizi-prov-extra-head">
        <span class="tizi-prov-extra-tag">⚖ 单重自校核验</span>
        <span class="badge ${info.isFail ? 'bad' : 'good'}">${info.isFail ? '单重偏差超容差' : '单重自校闭合'}</span>
        <span class="tizi-prov-extra-sub">大类：${escHtml(cat)}${matDesc ? ` · ${escHtml(matDesc)}` : ''}</span>
        ${info.isFail ? '<button type="button" class="link-button tizi-unit-wt-jump-flt" data-filter-unit-wt-anomaly="1" title="在表格中仅筛选单重自校异常的材料行">仅看单重异常行 →</button>' : ''}
      </div>
      <div class="tizi-dual-src-cols">
        <div class="tizi-dual-src-box">
          <small>实算总重（设计用量 × 单重）</small>
          <b>${escHtml(info.expDisp)}</b>
        </div>
        <div class="tizi-dual-src-vs" aria-hidden="true">vs</div>
        <div class="tizi-dual-src-box">
          <small>清册标称总重</small>
          <b>${escHtml(info.actDisp)}</b>
        </div>
        <div class="tizi-dual-src-box is-diff">
          <small>差值 / 偏差率</small>
          <b>${escHtml(info.diffDisp)}${info.rateDisp ? ` (${escHtml(info.rateDisp)})` : ''}</b>
        </div>
      </div>
      ${info.trace ? `<div class="tizi-dual-src-note">${escHtml(info.trace)}</div>` : ''}
    </div>`;
  }

  function buildSheetProvenanceExtrasHTML() {
    const sel = (T.selectedCell && T.selectedCell.sheet === T.activeSheet && !T.selectedCell.flib_empty_slot)
      ? T.selectedCell
      : null;
    if (!sel) return '';
    const rowObj = resolveSelectedRowObj(sel);
    const sheetMeta = resolveSheetMeta(T.activeSheet);
    if (T.activeSheet === '串型汇总表') {
      return buildStringsDualSourceHTML(sel, rowObj, sheetMeta);
    }
    if (T.activeSheet === '结构设备材料表') {
      return buildStructByProjectHTML(sel, rowObj);
    }
    if (MAT_CATEGORY_SHEETS.has(T.activeSheet)) {
      return buildMaterialUnitWtCardHTML(sel, rowObj);
    }
    return '';
  }

  function buildEvidenceHostHTML() {
    const extrasHtml = buildSheetProvenanceExtrasHTML();
    const baseHtml = typeof T.evidenceHTML === 'function' ? T.evidenceHTML() : '';
    return extrasHtml ? `${extrasHtml}${baseHtml}` : baseHtml;
  }

  function resolveUnassignedStructSuggestions() {
    const candidates = [
      T.statusData?.unassigned_struct_suggestions,
      T.statusData?.split_meta?.unassigned_struct_suggestions,
      T.statusData?.sheet_meta?.['结构设备材料表']?.unassigned_struct_suggestions,
      T.statusData?.meta?.['结构设备材料表']?.unassigned_struct_suggestions,
      T.lastSplitExportSuggestions,
    ];
    for (const list of candidates) {
      if (Array.isArray(list) && list.length) return list;
    }
    return [];
  }

  T._buildSheetProvenanceExtrasHTML = buildSheetProvenanceExtrasHTML;

  function tableHTML() {
    const tz = T.tiziSummary(), sm = tz.summary || {};
    if (!T.hasRows()) {
      return `<div class="card empty"><div class="empty-icon">◫</div><h3>尚无提资明细数据</h3><p>请先在中间对话栏选择工作空间并发送「开始提资」。</p><button type="button" class="primary" id="tiziGoDiscover">查看资料与探查 →</button></div>`;
    }
    const sheets = T.tableData?.sheets || T.statusData?.sheets || [];
    const curSheetMeta = sheets.find(s => s.name === T.activeSheet) || { rows: sm.rows, pending: sm.pending, conflict: 0, coverage: sm.coverage, core_cols: sm.targets };
    const td = T.tableData || { columns: [], targets: [], rows: [], total: curSheetMeta.rows, filtered_total: 0, unmapped: T.statusData?.unmapped || [] };
    const columns = td.columns && td.columns.length ? td.columns : (td.targets || []).map(k => ({ key: k, label: k, group: '', is_default: false }));
    const rows = td.rows || [];
    const isBasicSheet = T.activeSheet === '基本信息' || td.view_mode === 'basic_table' || td.view_mode === 'form';
    const isTowerSheet = T.activeSheet === '杆塔明细表';
    const isFoundationLibSheet = T.activeSheet === '基础库';
    const isFoundationDetailSheet = T.activeSheet === '基础明细表';
    const isCustomCoreSheet = isBasicSheet || isTowerSheet || isFoundationLibSheet || isFoundationDetailSheet;
    const isAuxTemplateSheet = Boolean(AUX_SHEET_CONFIG[T.activeSheet]);
    const isCustomSheet = isCustomCoreSheet || isAuxTemplateSheet;
    const isTemplateOnlyEmpty = Boolean((isFoundationLibSheet || td.template_only || curSheetMeta.template_only || curSheetMeta.manual_template_only) && rows.length === 0);
    const effLimit = typeof T.getTableLimit === 'function' ? T.getTableLimit(T.activeSheet) : (T.TABLE_LIMIT || 100);
    const pages = Math.max(1, Math.ceil((td.filtered_total || 0) / effLimit));
    const wbChecks = T.statusData?.workbook_checks?.length ? T.statusData.workbook_checks : (T.statusData?.checks || []);
    const chkSum = typeof T.summarizeChecks === 'function'
      ? T.summarizeChecks(wbChecks)
      : { pass: wbChecks.filter(c => c.ok).length, action: wbChecks.filter(c => !c.ok).length, info: 0, total: wbChecks.length };
    const confCnt = Number(curSheetMeta.conflict || 0);
    const pendCnt = Number(curSheetMeta.pending || 0);
    const totalCoreCells = Number(curSheetMeta.rows || 0) * Number(curSheetMeta.core_cols || 0);
    const blankCnt = totalCoreCells > 0 ? Math.max(0, totalCoreCells - Number(curSheetMeta.filled || 0)) : 0;
    const activeFlt = T.tableFilter === 'ai_pending' ? 'pending' : (T.tableFilter || 'all');
    const fltLabelMap = { all: '全部', conflict: '冲突', pending: 'AI待核', ai_pending: 'AI待核', blank: '留空', revised: '已修订', drawing: '框选' };
    const activeFltLabel = fltLabelMap[activeFlt] || activeFlt;

    const propCellMap = getActiveProposalCellMap();
    const headHtml = isCustomSheet ? '' : buildTableHead(columns);

    // 建立 O(1) 行索引缓存，避免大表点击/双击遍历查找
    const rowMap = new Map();
    for (const r of rows) rowMap.set(r.row, r);
    T._rowMap = rowMap;

    const renderGridRowHTML = r => {
      const tds = columns.map((col, j) => {
        const t = col.key;
        const c = r.cells[t] || {};
        const st = T.normalizeCellStatus(c);
        const key = makeCellKey(r.row, t);
        const isSel = T.selectedCell && T.selectedCell.sheet === T.activeSheet && T.selectedCell.row === r.row && T.selectedCell.column === t;
        const isEdit = T.editingCellKey === key;
        const pItem = propCellMap[key];
        const showDiff = Boolean(pItem && pItem._checked && !isEdit);
        const isEmpty = c.value === null || c.value === undefined || c.value === '';
        const isProjCol = isProjectLinkColumn(col);
        const numCls = (j > 0 && !isProjCol && !isEdit && !showDiff && isNumericCellVal(c.value)) ? ' tizi-num' : '';
        const diffCls = showDiff ? (pItem.guardrail_ok === false ? ' tizi-cell-ai-warn' : ' tizi-cell-ai-diff') : '';
        const virtCls = isVirtualColumn(col) ? ' tizi-td-virtual' : '';
        const projCls = isProjCol ? ' tizi-td-proj-link' : '';
        const cls = `tizi-st-${st}${j === 0 ? ' tizi-sticky-1' : ''}${col.is_default ? ' tizi-td-default' : ''}${virtCls}${projCls}${numCls}${diffCls}${isSel ? ' tizi-selected' : ''}`;
        const disp = isEmpty ? '—' : String(c.value);
        const badgeHtml = (!isEdit && !showDiff) ? renderCellBadgeHTML(st, c.value, c.note) : '';
        let content;
        if (isEdit && !isProjCol) {
          content = `<input class="tizi-inline-edit" data-edit-row="${r.row}" data-edit-col="${escHtml(t)}" value="${escHtml(c.value ?? '')}">`;
        } else if (showDiff) {
          const nv = pItem.new_value === null || pItem.new_value === undefined || pItem.new_value === '' ? '空' : String(pItem.new_value);
          content = `<span class="tizi-cell-diff"><span class="tizi-cell-diff-old">${escHtml(disp)}</span><span class="tizi-cell-diff-arr">→</span><strong class="tizi-cell-diff-new">${escHtml(nv)}</strong></span>`;
        } else if (isProjCol) {
          content = isEmpty
            ? '<span class="muted">—</span>'
            : `<span class="tizi-proj-link-badge">${escHtml(disp)}</span>${badgeHtml}`;
        } else if (isEmpty && badgeHtml) {
          content = badgeHtml;
        } else {
          content = badgeHtml ? `<span class="tizi-val-wrap"><span>${escHtml(disp)}</span>${badgeHtml}</span>` : escHtml(disp);
        }
        const tip = isProjCol
          ? (isEmpty ? '尚未关联到单项工程' : `所属单项工程：${disp}（关联派生只读列，如需改名请在《基本信息》修改）`)
          : (pItem
              ? `AI 预览变更：${disp} → ${pItem.new_value ?? '空'}${pItem.evidence?.page ? `（P${pItem.evidence.page} · ${pItem.evidence.quote || ''}）` : (pItem.note ? `（${pItem.note}）` : '')}`
              : (c.formula_trace || c.note || disp));
        return `<td class="${cls}" data-row="${r.row}" data-col="${escHtml(t)}"${isProjCol ? ' data-virtual-readonly="1"' : ''} title="${escHtml(tip)}">${content}</td>`;
      }).join('');
      return `<tr data-tr-row="${r.row}"><td class="tizi-sticky-0">${r.line_no}</td>${tds}</tr>`;
    };

    const flibSeedBtnZero = `<button type="button" class="tizi-flib-seed-btn" id="tiziSeedFlibBtn"${T.seedingFlib ? ' disabled' : ''} title="从《基础明细表》四腿引用型号一键带入去重骨架（完整保留含括号桩长变体，如 WK1490(8.5)，不覆盖已有型号）">${T.seedingFlib ? '带入中…' : '⚡ 一键带入已引用型号'}</button>`;
    const flibSeedBtnCompact = `<button type="button" class="tizi-flib-seed-btn" id="tiziSeedFlibBtn"${T.seedingFlib ? ' disabled' : ''} title="从《基础明细表》四腿补齐尚未入库的基础型号（完整保留含括号桩长变体，不覆盖已有数据）">${T.seedingFlib ? '带入中…' : '⚡ 一键带入已引用型号'}</button>`;
    const flibParseDetailsBtn = `<button type="button" class="tizi-flib-parse-btn" id="tiziParseFlibDetailsBtn"${T.parsingFlibDetails ? ' disabled' : ''} title="按需解析工作区《第二卷 基础施工图 PDF》（提取基础类型、砼/钢筋量、其他钢材归并及 mm→m 尺寸）；无详图时保持模板免提零阻断">${T.parsingFlibDetails ? '<span class="tizi-mini-spinner" aria-hidden="true"></span>解析施工图中…' : '🔍 解析基础施工图'}</button>`;
    const flibHandoffTipHtml = `<details class="tizi-flib-handoff-tip">
      <summary>造价软件对接 3 要点</summary>
      <ol class="tizi-flib-handoff-list">
        <li><b>先建主键骨架：</b>无施工图走免提时，导入造价软件前仍须先点击「⚡ 一键带入已引用型号」（含括号桩长变体，如 <code>WK1490(8.5)</code>），避免软件报“基础型号未定义”致工程量归零。</li>
        <li><b>估/初设最小补录集：</b>缺全套详图时优先补齐 <code>A~E</code>（型号/类型/砼量/HRB400/HPB300）及三选一主尺寸即可正常出量与对账。</li>
        <li><b>灌注桩工艺核对：</b>钻孔灌注桩重点核对 <code>R/S</code>（加灌长度 0.5m / 凿桩头 1 个）防漏计破桩头费，人工挖孔桩确认 <code>S=0</code> 防多计。</li>
      </ol>
    </details>`;
    const flibInfoStripHtml = isFoundationLibSheet
      ? (rows.length === 0
          ? `<div class="tizi-flib-info-strip" role="status"><span class="tizi-flib-info-icon" aria-hidden="true">ℹ</span><span class="tizi-flib-info-text">基础库当前为模板展示态（47 列母版结构），可双击空槽手录、从 Excel 粘贴、带入明细表引用型号（保留括号桩长变体），或按需解析基础施工图。</span><span class="tizi-flib-paste-hint">支持 Ctrl+C / Ctrl+V 批量粘贴</span><div class="tizi-flib-strip-actions">${flibSeedBtnZero}${flibParseDetailsBtn}</div>${flibHandoffTipHtml}</div>`
          : `<div class="tizi-flib-info-strip compact" role="status"><span class="tizi-flib-info-icon" aria-hidden="true">ℹ</span><span class="tizi-flib-paste-hint">支持从 Excel 直接 Ctrl+C / Ctrl+V 批量粘贴 · 保留含括号桩长变体</span><div class="tizi-flib-strip-actions">${flibSeedBtnCompact}${flibParseDetailsBtn}</div></div>`)
      : '';
    const missingHtml = (td.missing_source && !isFoundationLibSheet && !td.template_only)
      ? `<div class="notice warning tizi-unmapped-bar"><span>《${escHtml(T.activeSheet)}》当前状态：<b>${escHtml(td.missing_source)}</b></span></div>`
      : '';
    const sheetMeta = resolveSheetMeta(T.activeSheet);
    const isMatCatSheet = MAT_CATEGORY_SHEETS.has(T.activeSheet);
    const activeMatCat = isMatCatSheet ? (String(T.matCategoryFilter || 'all').trim() || 'all') : 'all';
    const activeWtOnly = isMatCatSheet ? Boolean(T.matUnitWtAnomalyOnly) : false;
    const matFilteredRows = (isMatCatSheet && (activeMatCat !== 'all' || activeWtOnly))
      ? rows.filter(r => {
          if (activeMatCat !== 'all' && resolveRowMatCategory(r) !== activeMatCat) return false;
          if (activeWtOnly && !isRowUnitWtAnomaly(r)) return false;
          return true;
        })
      : rows;
    const matCategoryBarHtml = isMatCatSheet
      ? buildMatCategoryFilterBarHTML(rows, matFilteredRows.length, activeMatCat, activeWtOnly, td)
      : '';
    const basicRendered = isBasicSheet ? basicInfoTableHTML(columns, rows, sheetMeta, td) : null;
    const towerRendered = isTowerSheet ? towerTableHTML(columns, rows, sheetMeta, td) : null;
    const flibRendered = isFoundationLibSheet ? foundationLibTableHTML(columns, rows, sheetMeta, td) : null;
    const fdnRendered = isFoundationDetailSheet ? foundationDetailTableHTML(columns, rows, sheetMeta, td) : null;
    const auxRendered = isAuxTemplateSheet ? auxTemplateTableHTML(T.activeSheet, columns, isMatCatSheet ? matFilteredRows : rows, sheetMeta, td) : null;

    // 214+ 行大表分帧渐进渲染：首屏同步输出前 60 行（<16ms），剩余行在下一 RAF 批量追加，零掉帧卡顿
    const SYNC_ROW_CAP = 60;
    const immediateRows = (!isCustomSheet && rows.length > SYNC_ROW_CAP) ? rows.slice(0, SYNC_ROW_CAP) : rows;
    const deferredRows = (!isCustomSheet && rows.length > SYNC_ROW_CAP) ? rows.slice(SYNC_ROW_CAP) : [];
    const bodyRows = isCustomSheet ? '' : immediateRows.map(renderGridRowHTML).join('');
    if (isTowerSheet) {
      T._deferredTableRender = (towerRendered && towerRendered.deferredEntries.length)
        ? { kind: 'tower', entries: towerRendered.deferredEntries, renderEntry: towerRendered.renderEntry, cursor: 0 }
        : null;
    } else if (isFoundationDetailSheet) {
      T._deferredTableRender = (fdnRendered && fdnRendered.deferredEntries.length)
        ? { kind: 'fdn_detail', entries: fdnRendered.deferredEntries, renderEntry: fdnRendered.renderEntry, cursor: 0 }
        : null;
    } else if (isAuxTemplateSheet) {
      T._deferredTableRender = (auxRendered && auxRendered.deferredEntries.length)
        ? { kind: 'aux_grouped', entries: auxRendered.deferredEntries, renderEntry: auxRendered.renderEntry, cursor: 0 }
        : null;
    } else {
      T._deferredTableRender = deferredRows.length
        ? { kind: 'generic', rows: deferredRows, renderRow: renderGridRowHTML, cursor: 0 }
        : null;
    }
    const hitl = T.statusData?.hitl_review || {};
    const p0Global = Number(hitl.p0_count || 0);
    const needsResign = T.needsResignExport();
    const canEditRows = T.activeSheet !== '结构设备材料表';
    const hasSelRow = Boolean(T.selectedCell && T.selectedCell.sheet === T.activeSheet && !T.selectedCell.flib_empty_slot);
    const batchColInfo = getBatchConfirmColInfo();
    const batchConfirmColBtnHtml = BATCH_CONFIRM_SHEETS.has(T.activeSheet)
      ? `<button type="button" class="tizi-toggle-btn tizi-batch-confirm-btn" id="tiziBatchConfirmColBtn" data-col-key="${escHtml(batchColInfo.colKey || '')}" data-col-label="${escHtml(batchColInfo.shortLabel || '')}"${batchColInfo.visible ? '' : ' hidden'}${(!batchColInfo.visible || T.batchConfirmingCol) ? ' disabled' : ''} title="${escHtml(batchColInfo.visible ? `一键签认本列「${batchColInfo.colKey}」的 ${batchColInfo.pendingCount} 处非冲突待核项${batchColInfo.conflictCount > 0 ? `（自动跳过 ${batchColInfo.conflictCount} 处冲突项）` : ''}` : '选中含非冲突待核项的可编辑列后可一键签认本列')}">${batchColInfo.visible ? `<span class="tizi-bcol-lbl">✓ 签认本列「${escHtml(batchColInfo.shortLabel)}」</span><span class="tizi-bcol-cnt">${batchColInfo.pendingCount}</span>` : '✓ 签认本列'}</button>`
      : '';

    const allProjects = (typeof T.getProjectsList === 'function' ? T.getProjectsList() : [])
      .filter(p => p && p.project_id);
    const projDropdownList = allProjects.length
      ? allProjects
      : ((basicRendered?.summary?.groups || towerRendered?.summary?.groups || fdnRendered?.summary?.groups || auxRendered?.summary?.groups || []).filter(g => g.pid !== '_unassigned').map(g => ({ project_id: g.pid, project_name: g.projectName })));
    const activeProjVal = String(T.activeProjectFilter || 'all');
    const showProjFilter = projDropdownList.length > 1 || activeProjVal !== 'all';
    const projFilterHtml = showProjFilter
      ? `<label class="tizi-proj-filter-wrap" title="按单项工程筛选当前工作表（默认合并查看全部单项工程）">
          <span class="tizi-proj-filter-lbl">单项工程：</span>
          <select id="tiziProjectFilterSel" class="tizi-proj-filter-sel" aria-label="按单项工程筛选">
            <option value="all" ${activeProjVal === 'all' ? 'selected' : ''}>全部 (${projDropdownList.length})</option>
            ${projDropdownList.map(p => `<option value="${escHtml(p.project_id)}" ${activeProjVal === String(p.project_id) ? 'selected' : ''}>${escHtml(p.project_name || p.project_id)}</option>`).join('')}
          </select>
          ${activeProjVal !== 'all' ? '<button type="button" id="tiziResetProjectFilterBtn" class="tizi-proj-filter-clear" title="恢复查看全部单项工程">✕</button>' : ''}
        </label>`
      : '';

    const aiDrawerHtml = tableAiDrawerHTML(columns);
    const drawerOpen = Boolean(aiDrawerHtml);
    const pendingProp = T.statusData?.pending_proposal;
    const hasPendingProp = Boolean(pendingProp && pendingProp.status === 'pending' && Array.isArray(pendingProp.items) && pendingProp.items.length);
    const latestActive = (Array.isArray(T.statusData?.ai_batches) ? T.statusData.ai_batches : []).find(b => !b.reverted && b.batch_id !== T.dismissedBatchId);
    const kpiBatchHtml = (!drawerOpen && latestActive)
      ? `<span class="tizi-kpi-batch" title="${escHtml(latestActive.rule_summary || '')}">✓ AI已改 ${latestActive.applied_count} 格 <button type="button" data-table-revert-batch="${escHtml(latestActive.batch_id)}">↶ 撤销</button><button type="button" class="close" id="tiziDismissBatchBtn" aria-label="隐藏">✕</button></span>`
      : '';

    const footerHtml = isBasicSheet
      ? `<div class="table-footer tizi-bi-footer">
          <span>共 <b>${basicRendered.summary.projCount}</b> 个单项工程 · <b>${basicRendered.summary.segCount}</b> 条线路类型（每工程 12 行母版槽位） · 总亘长 <b>${escHtml(fmtKm(basicRendered.summary.totalLengthKm))}</b> km · 已展开 <b>${basicRendered.summary.defaultColCount || 0}</b> 个默认列${activeProjVal !== 'all' ? ' · 当前已按单项工程筛选' : ''}</span>
          <span class="tizi-bi-footer-hint">单击看原图证据 · 双击任意格或预留空槽就地编辑 · 改工程名自动联动全表</span>
        </div>`
      : (isFoundationLibSheet
          ? `<div class="table-footer tizi-bi-footer">
              <span>当前已入库 <b>${flibRendered.summary.populatedCount}</b> 个基础型号 · 母版 <b>${flibRendered.summary.physicalCols || 47}</b> 列（至少展示 ${flibRendered.summary.totalRenderedRows} 行可编辑槽位） · 已展开 <b>${flibRendered.summary.defaultColCount || 32}</b> 个默认列</span>
              <span class="tizi-bi-footer-hint">双击任意空槽就地录入 · 支持按列批量签认与施工图按需解析 · 录入后自动激活《基础明细表》参考量与占地联动</span>
            </div>`
          : (isAuxTemplateSheet && !auxRendered.summary.grouped
              ? `<div class="table-footer tizi-bi-footer">
                  <span>固定全工程骨架 · 共 <b>${rows.length}</b> 行 · 母版 <b>${auxRendered.summary.physicalCols}</b> 列${auxRendered.summary.categoryCount ? ` · <b>${auxRendered.summary.categoryCount}</b> 个材料大类` : ''}</span>
                  <span class="tizi-bi-footer-hint">院标固定 26 行格式，支持双击编辑、下拉选供货方与 Excel 批量粘贴</span>
                </div>`
              : `<div class="table-footer">
                  <span>${isTowerSheet
                    ? `共 <b>${towerRendered.summary.projCount}</b> 个单项工程 · 显示 ${rows.length} / ${td.filtered_total} 行（总 ${td.total} 行） · 第 ${T.tablePage + 1}/${pages} 页 · 已展开 <b>${towerRendered.summary.defaultColCount}</b> 个默认列`
                    : (isFoundationDetailSheet
                        ? `共 <b>${fdnRendered.summary.projCount}</b> 个单项工程 · 显示 ${rows.length} / ${td.filtered_total} 行（总 ${td.total} 行） · 第 ${T.tablePage + 1}/${pages} 页 · 已展开 <b>${fdnRendered.summary.defaultColCount}</b> 个默认列${fdnRendered.summary.fdnLibCount === 0 ? ' · 参考量列按规范隐藏（手录基础库后自动显示）' : ''}`
                        : (isAuxTemplateSheet
                            ? `共 <b>${auxRendered.summary.projCount}</b> 个单项工程 · 显示 ${isMatCatSheet ? matFilteredRows.length : rows.length} / ${td.filtered_total} 行（总 ${td.total} 行）${isMatCatSheet && (activeMatCat !== 'all' || activeWtOnly) ? ` · 已筛「${escHtml(activeMatCat === 'all' ? '单重异常' : `${activeMatCat}${activeWtOnly ? '+单重异常' : ''}`)}」` : ''} · 第 ${T.tablePage + 1}/${pages} 页${auxRendered.summary.defaultColCount > 0 ? ` · 已展开 <b>${auxRendered.summary.defaultColCount}</b> 个默认列` : ''}`
                            : `显示 ${rows.length} / ${td.filtered_total} 行（总 ${td.total} 行） · 第 ${T.tablePage + 1}/${pages} 页`))}</span>
                  <div style="display:inline-flex;align-items:center;gap:6px">
                    <select id="tiziPageSizeSel" aria-label="每页显示行数" title="切换每页行数（250行模式支持214+基全览流畅滚动）" style="font-size:11.5px;padding:2px 6px;border-radius:5px;border:1px solid #d5dcd7;background:#fff">
                      <option value="100" ${effLimit === 100 ? 'selected' : ''}>100 行/页</option>
                      <option value="250" ${effLimit === 250 ? 'selected' : ''}>250 行/页</option>
                      <option value="500" ${effLimit === 500 ? 'selected' : ''}>500 行/页</option>
                    </select>
                    <button type="button" id="tiziPrevPage" ${T.tablePage <= 0 ? 'disabled' : ''}>← 上页</button>
                    <button type="button" id="tiziNextPage" ${T.tablePage >= pages - 1 ? 'disabled' : ''}>下页 →</button>
                  </div>
                </div>`));

    const kpiColCount = isTowerSheet
      ? (towerRendered?.summary?.physicalCols || 58)
      : (isFoundationLibSheet
          ? (flibRendered?.summary?.physicalCols || 47)
          : (isFoundationDetailSheet
              ? (fdnRendered?.summary?.physicalCols || 145)
              : (isAuxTemplateSheet ? (auxRendered?.summary?.physicalCols || columns.length) : columns.length)));
    const jumpBarHtml = isTowerSheet
      ? towerJumpBarHTML()
      : (isFoundationLibSheet
          ? foundationLibJumpBarHTML()
          : (isFoundationDetailSheet
              ? foundationDetailJumpBarHTML()
              : (isAuxTemplateSheet ? auxJumpBarHTML(T.activeSheet) : '')));
    const scrollCls = isBasicSheet
      ? ' tizi-bi-scroll'
      : (isFoundationLibSheet
          ? ' tizi-flib-scroll'
          : ((isTowerSheet || isFoundationDetailSheet)
              ? ' tizi-tw-scroll'
              : (isAuxTemplateSheet ? ' tizi-aux-scroll' : '')));
    const scrollFrozenAttr = isAuxTemplateSheet ? ` data-frozen-width="${auxRendered?.summary?.frozenWidth || 202}"` : '';

    const activeWideSummary = isFoundationDetailSheet
      ? fdnRendered?.summary
      : (isTowerSheet
          ? towerRendered?.summary
          : (isFoundationLibSheet
              ? flibRendered?.summary
              : (isAuxTemplateSheet ? auxRendered?.summary : null)));
    const wideTotalDefCols = Number(activeWideSummary?.totalDefaultColCount || activeWideSummary?.defaultColCount || 0);
    const wideEmptyDefCols = Number(activeWideSummary?.emptyDefaultColCount || 0);
    const wideHiddenDefCols = Number(activeWideSummary?.hiddenEmptyDefaultCols || 0);
    const collapseEmptyDefBtnHtml = wideTotalDefCols > 0
      ? `<button type="button" class="tizi-toggle-btn tizi-collapse-empty-def-btn${T.collapseEmptyDefaultCols ? ' active' : ''}" id="tiziCollapseEmptyDefaultColsBtn" aria-pressed="${Boolean(T.collapseEmptyDefaultCols)}" title="折叠当前所有行均为空的母版默认参数列（有值、待核或选中列自动保留），减少宽表 DOM 体积与横向滚动">${T.collapseEmptyDefaultCols ? `⊞ 展开空默认列${wideHiddenDefCols > 0 ? ` (已折 ${wideHiddenDefCols})` : ''}` : `⊟ 折叠全空默认列${wideEmptyDefCols > 0 ? ` (${wideEmptyDefCols})` : ''}`}</button>`
      : '';

    const kpiHasDefaults = isCustomCoreSheet || (isAuxTemplateSheet && (auxRendered?.summary?.totalDefaultColCount || auxRendered?.summary?.defaultColCount || 0) > 0);
    const kpiStripHtml = buildTableKpiStripHTML(curSheetMeta, rows, kpiColCount, kpiHasDefaults, isTemplateOnlyEmpty);

    return `<div class="tizi-wb-shell">
      ${kpiStripHtml}

      <div class="tizi-split${T.splitPdfMode ? ' split-on' : ''}${drawerOpen ? ' ai-drawer-open' : ''}">
        <div class="tizi-split-left">
          <div class="card table-card tizi-table-card${T.tableExpanded ? ' match-expanded' : ''}">
            <div class="tizi-toolbar">
              <h3>${escHtml(T.activeSheet)}<span class="tizi-sheet-tier-pill core">核心业务表</span></h3>
              ${projFilterHtml}
              <div class="tizi-seg" role="group" aria-label="单元格状态筛选">
                ${[
                  ['all', '全部'],
                  ['conflict', confCnt ? `冲突 (${confCnt})` : '冲突'],
                  ['pending', pendCnt ? `AI待核 (${pendCnt})` : 'AI待核'],
                  ['blank', blankCnt ? `留空 (${blankCnt})` : '留空'],
                  ['revised', '已修订'],
                  ['drawing', '框选'],
                ].map(([k, l]) =>
                  `<button type="button" aria-pressed="${activeFlt === k}" data-tizi-flt="${k}">${l}</button>`
                ).join('')}
              </div>
              ${activeFlt !== 'all' ? `<span id="tiziActiveFilterBadge" style="display:inline-flex;align-items:center;gap:6px;padding:3px 9px;border-radius:999px;font-size:11.5px;background:#eef6f2;border:1px solid #c3dfd1;color:#175943;white-space:nowrap"><span>已筛「<b>${escHtml(activeFltLabel)}</b>」· 命中 <b>${td.filtered_total ?? rows.length}</b>/${td.total ?? curSheetMeta.rows ?? 0} 行</span><button type="button" id="tiziResetCellFilterBtn" style="border:0;background:transparent;color:#175943;font-size:11.5px;font-weight:600;cursor:pointer;padding:0 2px;text-decoration:underline" title="一键重置筛选为全部">重置全部 ✕</button></span>` : ''}
              <input id="tiziTableSearch" class="tizi-search" value="${escHtml(T.tableSearch)}" placeholder="${isBasicSheet ? '搜单项工程 / 线路段 / 导线型号…' : '搜塔号 / 型号 / 材料…'}">
              <div class="tizi-toolbar-actions">
                ${canEditRows ? `<button type="button" class="tizi-toggle-btn" id="tiziAddRowBtn" title="${isBasicSheet ? '在末尾新增一个独立的单项工程区块' : '在当前表末尾新增空白行'}">${tiziBtnContent('plus', isBasicSheet ? '新增单项工程' : '增行')}</button>` : ''}
                ${canEditRows && hasSelRow ? `<button type="button" class="tizi-toggle-btn" id="tiziDelRowBtn" title="删除当前选中的第 ${(T.selectedCell?.row ?? 0) + 1} 行">− 删行</button>` : ''}
                ${isBasicSheet
                  ? `<span class="tizi-bi-defaults-pill" title="《基本信息》始终按 1:1 院标母版完整展示全部默认参数列（横向滚动可查看并双击修改）">✓ 默认列常显 (${basicRendered?.summary?.defaultColCount || 0})</span>`
                  : (isTowerSheet
                      ? `<span class="tizi-bi-defaults-pill" title="《杆塔明细表》按 1:1 院标母版展示默认参数列（横向滚动或点列分组胶囊直达）">✓ 默认列 (${towerRendered?.summary?.defaultColCount ?? 39}/${towerRendered?.summary?.totalDefaultColCount || 39})</span>`
                      : (isFoundationLibSheet
                          ? `<span class="tizi-bi-defaults-pill" title="《基础库》按 1:1 院标母版展示全部 47 列（含 32 个默认参数列）">✓ 默认列 (${flibRendered?.summary?.defaultColCount ?? 32}/${flibRendered?.summary?.totalDefaultColCount || 32})</span>`
                          : (isFoundationDetailSheet
                              ? `<span class="tizi-bi-defaults-pill" title="《基础明细表》按 1:1 院标母版展示全部 145 列（含 109 个默认参数列）">✓ 默认列 (${fdnRendered?.summary?.defaultColCount ?? 109}/${fdnRendered?.summary?.totalDefaultColCount || 109})</span>`
                              : (isAuxTemplateSheet
                                  ? ((auxRendered?.summary?.totalDefaultColCount || auxRendered?.summary?.defaultColCount || 0) > 0
                                      ? `<span class="tizi-bi-defaults-pill" title="《${escHtml(T.activeSheet)}》按 1:1 院标母版展示默认参数列（横向滚动或点列分组胶囊直达）">✓ 默认列 (${auxRendered?.summary?.defaultColCount ?? 0}/${auxRendered?.summary?.totalDefaultColCount || auxRendered?.summary?.defaultColCount || 0})</span>`
                                      : '')
                                  : (td.has_defaults ? `<button type="button" class="tizi-toggle-btn" id="tiziToggleDefaultsBtn" aria-pressed="${T.showDefaults}" title="展开或隐藏母版默认参数列">${tiziBtnContent('columns', T.showDefaults ? '隐默认列' : '默认列')}</button>` : '')))))}
                ${collapseEmptyDefBtnHtml}
                <button type="button" class="tizi-toggle-btn" id="tiziSplitBtn" aria-pressed="${T.splitPdfMode}" title="同屏交互式缩放、翻页与连续框选原图">${tiziBtnContent('layout-dual', '同屏原图')}</button>
                <button type="button" class="tizi-toggle-btn" id="tiziFocusWideBtn" aria-pressed="${T.focusWideMode}" title="收起左侧对话栏，让宽表与原图独享全屏宽">${tiziBtnContent('fullscreen', '专注双栏')}</button>
                <button type="button" class="tizi-toggle-btn" id="tiziNextPendingBtn" title="跨分页/跨表定位下一处 AI待核 或冲突格（Alt+↓ / Alt+↑）">${tiziBtnContent('zap', '下一待核')}</button>
                ${batchConfirmColBtnHtml}
                ${T.activeSheet === '勘测信息一览表' ? `<button type="button" class="tizi-toggle-btn tizi-survey-act-btn" id="tiziSurveyRecalcLandBtn"${T.recalcSurveyLandBusy ? ' disabled' : ''} title="按云南 2021 试行规定（表7.1 永久占地公式 ÷ 666.67 + 表2.1 临时占地封顶指标），联动《杆塔明细表》根开与《基础库》主柱宽实时重算占地面积（不覆盖人工修订）">${T.recalcSurveyLandBusy ? '<span class="tizi-mini-spinner" aria-hidden="true"></span>重算中…' : '📐 重算永久/临时占地'}</button><button type="button" class="tizi-toggle-btn tizi-survey-forest-btn" id="tiziSurveySyncForestVBtn"${T.syncSurveyForestVBusy ? ' disabled' : ''} title="显式可选操作：按云南 2021 森林植被恢复费口径，将同塔挂果/非挂果林木临时占地（J/N列）同步至 V 列「临时占地林地面积」（默认留空，点击确认后执行，不覆盖已手工填写值）">${T.syncSurveyForestVBusy ? '<span class="tizi-mini-spinner" aria-hidden="true"></span>同步中…' : '🌲 同步林木临时占地至V列'}</button>` : ''}
                <button type="button" class="tizi-toggle-btn tizi-ai-bar-toggle${hasPendingProp && !drawerOpen ? ' has-pending' : ''}" id="tiziAiRuleBtn" aria-pressed="${drawerOpen}" title="滑出右侧 AI 修改抽屉（Ctrl+K，点任意表头可快速锁列）">${hasPendingProp && !drawerOpen ? `✦ AI · 拟改 ${pendingProp.items.length} 格` : '✦ AI修改'}</button>
                ${['结构设备材料表', '电气设备材料表', '光缆设备材料表'].includes(T.activeSheet) ? `<button type="button" class="tizi-toggle-btn" id="tiziPriceMatchBtn" title="只读查询平台物资价格库并填入参考单价（标待核）">${tiziBtnContent('price-tag', '匹配价格库')}</button>` : ''}
                <div class="tizi-legend-wrap">
                  <button type="button" class="tizi-toggle-btn" tabindex="0" title="6 态诚实单元格颜色图例与快捷键">${tiziBtnContent('help', '图例')}</button>
                  <div class="tizi-legend-pop" role="tooltip">
                    <div><i style="background:#f1f9f4;border-color:#bfe0cc"></i><span><b>原文直取</b>（T2 PDF 矢量坐标确定性直提）</span></div>
                    <div><i style="background:#eff5fc;border-color:#bfd6f2"></i><span><b>规则推导</b>（本工程表内插 / 多源守恒推导）</span></div>
                    <div><i style="background:#f7edff;border-color:#8a42c8"></i><span><b>✦ AI待核</b>（视觉/大模型/离线OCR候选，必审）</span></div>
                    <div><i style="background:#fef6e4;border-color:#d48c1c"></i><span><b>留空 / 待人工复核</b>（缺主源留空、越界或待拍板口径）</span></div>
                    <div><i style="background:#fdecea;border-color:#d94136"></i><span><b>冲突</b>（多源数值不一致，阻断导出，需人工裁决）</span></div>
                    <div><i style="background:#eef4ff;border-color:#2e6be6"></i><span><b>人工修订 / 签认</b>（已锁定，支持单格或整批撤销）</span></div>
                    <div><i style="background:#e7f7f4;border-color:#148a7a"></i><span><b>图纸框选</b>（人工拉框绑定 PDF 原页坐标）</span></div>
                  </div>
                </div>
                <button type="button" class="tizi-toggle-btn" id="tiziSaveDraftBtn" title="随时保存并下载带底色批注的工作草稿（不受门禁阻断）">${tiziBtnContent('documents', '存草稿')}</button>
                <button type="button" class="primary${needsResign ? ' tizi-resign-pulse' : ''}" id="tiziApproveExportBtn" ${T.approvingExport ? 'disabled' : ''} title="${needsResign ? '当前版本尚未签批或手改后需重新签批，点击一键签批并生成最新正式版' : '查看或下载已签批的最新正式提资单'}">${tiziBtnContent(needsResign ? 'shield' : 'download', T.approvingExport ? '签批中…' : (p0Global > 0 ? `待裁冲突 (${p0Global})` : (needsResign ? '复核签批并导出' : '正式版交付')))}</button>
              </div>
              ${matCategoryBarHtml}
            </div>
            ${jumpBarHtml}

            ${flibInfoStripHtml}
            ${missingHtml}
            <div class="tizi-table-scroll${scrollCls}"${scrollFrozenAttr} tabindex="-1">
              ${isBasicSheet
                ? basicRendered.html
                : (isTowerSheet
                    ? towerRendered.html
                    : (isFoundationLibSheet
                        ? flibRendered.html
                        : (isFoundationDetailSheet
                            ? fdnRendered.html
                            : (isAuxTemplateSheet
                                ? auxRendered.html
                                : `<table class="tizi-table${activeFlt === 'blank' ? ' flt-blank' : ''}"><thead>${headHtml}</thead><tbody id="tiziMainTbody">${bodyRows || `<tr><td colspan="${columns.length + 1}" class="empty">${td.missing_source ? escHtml(td.missing_source) : '当前筛选条件下无记录'}</td></tr>`}</tbody></table>`))))}
            </div>
            ${footerHtml}
          </div>
          ${T.splitPdfMode ? '' : `<div id="tiziEvidenceHost">${buildEvidenceHostHTML()}</div>`}
        </div>
        ${T.splitPdfMode ? `<div class="tizi-split-resizer" id="tiziSplitResizer" title="左右拖动调整对照区宽度"></div><div class="tizi-split-right" id="tiziSplitPdfHost" style="--tizi-pdf-w:${T.splitPdfRatio}%">${typeof T.splitPdfHTML === 'function' ? T.splitPdfHTML() : ''}${buildSheetProvenanceExtrasHTML()}</div>` : ''}
        ${drawerOpen && !T.splitPdfMode ? '<div class="tizi-split-resizer tizi-ai-resizer" id="tiziAiResizer" role="separator" aria-orientation="vertical" title="左右拖动调整 AI 修改抽屉宽度，双击恢复默认"></div>' : ''}
        ${aiDrawerHtml}
      </div>
      ${sheetBarHTML()}
    </div>`;
  }

  function deliveryHTML() {
    const wbChecks = T.statusData?.workbook_checks || [];
    const checks = wbChecks.length ? wbChecks : (T.statusData?.checks || []);
    const gantries = T.statusData?.excluded_gantries || [];
    const ex = T.statusData?.exceptions || { pending: [], checks: [], unextractable: [] };
    const revs = T.statusData?.revisions || [];
    const exportsList = T.statusData?.exports || [];

    if (!T.hasRows()) {
      return `<div class="card empty"><div class="empty-icon">▤</div><h3>尚无校验与交付结果</h3><p>请先在中间对话栏选择工作空间并完成解析。</p><button type="button" class="primary" id="tiziGoDiscover">查看资料与探查 →</button></div>`;
    }

    const chkSum = typeof T.summarizeChecks === 'function'
      ? T.summarizeChecks(checks)
      : { pass: checks.filter(c => c.ok).length, action: checks.filter(c => !c.ok).length, info: 0, total: checks.length };

    const checkRows = checks.map(c => {
      const state = typeof T.classifyCheckState === 'function'
        ? T.classifyCheckState(c)
        : (c.ok ? 'pass' : ((c.kind === 'acknowledged_incomplete' || c.kind === 'missing_baseline' || c.required_for_export === false) ? 'info' : 'action'));
      const codeNorm = String(c.code || 'CHK').trim().toUpperCase();
      const gateTag = (state === 'action' && c.required_for_export)
        ? '<span class="badge bad" style="margin-left:4px">阻断导出</span>'
        : '';
      let badgeHtml;
      if (state === 'pass') {
        badgeHtml = '<span class="badge good">通过</span>';
      } else if (state === 'info') {
        const kLow = String(c.kind || '').trim().toLowerCase();
        if (kLow === 'skipped_manual_lib') {
          badgeHtml = '<span class="badge tizi-badge-skipped-lib" title="按客户规范《基础库》不自动提取，本项校验自动免检；手动录入基础型号后将自动恢复校验">按规范免提</span>';
        } else if (kLow === 'missing_baseline') {
          badgeHtml = '<span class="badge" style="background:#f1f3f2;color:#626d67;border:1px solid #d9dfdc" title="本工程未提供独立清册/说明基准，已禁用跨工程硬编码值">无基准</span>';
        } else {
          const covTxt = c.coverage != null ? `（覆盖 ${Math.round(c.coverage * 100)}%）` : '';
          badgeHtml = `<span class="badge basic" title="缺图留空或差异已由人工确认放行，不阻断正式导出">已核放行${covTxt}</span>`;
        }
      } else {
        if (c.kind === 'incomplete') {
          const covTxt = c.coverage != null ? ` · 覆盖 ${Math.round(c.coverage * 100)}%` : ' · 缺图待确认';
          badgeHtml = `<span class="badge warn" title="因部分塔基或缺详图未确认留空导致统计覆盖不全，请核对或签认">${escHtml(`超差待处理${covTxt}`)}</span>${gateTag}`;
        } else {
          badgeHtml = `<span class="badge bad">超差待处理</span>${gateTag}`;
        }
      }
      const srcHint = c.baseline_source || (c.expect == null ? '本工程未提供独立清册/说明基准（已禁用跨工程默认基准）' : '取自本工程《设备材料清册》/《总说明》实提基准');
      return `<tr data-chk-code="${escHtml(codeNorm)}" data-chk-state="${state}">
      <td><span class="tag">${escHtml(c.code || 'CHK')}</span> <b>${escHtml(c.name)}</b>${c.note ? `<small style="display:block;color:#7a827d;font-size:11px">${escHtml(c.note)}</small>` : ''}</td>
      <td>${escHtml(c.actual ?? '—')} ${escHtml(c.unit || '')}</td>
      <td title="${escHtml(srcHint)}">${escHtml(c.expect ?? '—')} ${c.expect == null ? '' : escHtml(c.unit || '')}<small style="display:block;color:#828c86;font-size:10.5px">${c.expect == null ? '无跨工程硬编码' : '本工程独立源'}</small></td>
      <td>${c.diff > 0 ? '+' : ''}${escHtml(c.diff ?? '—')} ${c.diff == null ? '' : escHtml(c.unit || '')}</td>
      <td>${c.rate == null ? '—' : `${(c.rate * 100).toFixed(2)}%`}（容差 ${c.tolerance_unit === 'km' ? `${escHtml(c.tolerance)} km` : `${((c.tolerance ?? 0) * 100).toFixed(1)}%`}）</td>
      <td>${badgeHtml}</td>
    </tr>`;
    }).join('');

    const gantryBanner = gantries.length
      ? `<div class="notice info" style="margin-bottom:10px;font-size:12px">已自动剥离 <b>${gantries.length}</b> 基变电站门型构架（${escHtml(gantries.map(g => `${g.tower_id}/${g.tower_type}`).join('、'))}），不混入线路杆塔基数。</div>`
      : '';

    const exportCards = exportsList.length
      ? `<div class="excel-cards">${exportsList.map(f => `
          <a class="excel-card" href="/api/tizi/download?file=${encodeURIComponent(f.name)}" data-tizi-dl download="${escHtml(f.display_name || f.name)}" style="text-decoration:none;color:inherit">
            <span class="excel-symbol">${f.name.endsWith('.xlsx') ? 'XLSX' : (f.name.endsWith('.csv') ? 'CSV' : 'MD')}</span>
            <span><strong>${escHtml(f.display_name || f.name)}</strong><small>${escHtml(f.desc)} · ${(f.size / 1024).toFixed(1)} KB</small></span>
            <span class="button">↓ 下载</span>
          </a>`).join('')}</div>`
      : '<p class="hint">尚未生成当前版本的交付包。请在对话中审批放行，或先生成工作草稿。</p>';

    const pendRows = (ex.pending || []).slice(0, 80).map(p => `
      <div class="tizi-ex-row">
        <div><b>${p.sheet ? `《${escHtml(p.sheet)}》` : ''}第 ${p.row + 1} 行 · ${escHtml(p.tower)} · ${escHtml(p.column)}</b><small>${escHtml(p.note)}</small></div>
        <button type="button" class="button" data-jump-sheet="${escHtml(p.sheet || '杆塔明细表')}" data-jump-row="${p.row}" data-jump-col="${escHtml(p.column)}">去复核 →</button>
      </div>`).join('');

    const unextRows = (ex.unextractable || []).slice(0, 40).map(u => `
      <div class="tizi-ex-row">
        <div><b>${escHtml(u.name)}</b><small>${escHtml(u.kind)} · ${u.pages || '?'} 页 · ${escHtml(u.reason)}</small></div>
        ${u.rel ? `<button type="button" class="button" data-open-pdf="${escHtml(u.rel)}">查看图纸</button>` : ''}
      </div>`).join('');

    const revRows = revs.map(r => {
      const undoHtml = r.kind === '批撤销'
        ? '<span class="muted">—</span>'
        : (r.batch_id
            ? `<button type="button" class="link-button" data-table-revert-batch="${escHtml(r.batch_id)}">整批撤销</button>`
            : `<button type="button" class="link-button" data-rev-undo-sheet="${escHtml(r.sheet || '杆塔明细表')}" data-rev-undo-row="${r.row}" data-rev-undo-col="${escHtml(r.column)}">撤销</button>`);
      return `<tr>
      <td>${r.line_no || '—'}</td><td>${r.sheet ? `《${escHtml(r.sheet)}》 ` : ''}${escHtml(r.tower)}</td><td>${escHtml(r.column)}</td>
      <td>${escHtml(r.old ?? '空')}</td><td><b>${escHtml(r.value ?? '空')}</b></td>
      <td><span class="badge basic">${escHtml(r.kind)}</span></td><td>${escHtml(r.time)}</td>
      <td>${undoHtml}</td>
    </tr>`;
    }).join('');

    const hitl = T.statusData?.hitl_review || {};
    const hitlGate = hitl.export_gate || null;
    const gateAllowed = hitlGate ? Boolean(hitlGate.allowed) : (Number(hitl.p0_count || 0) === 0 && Number(hitl.p1_count || 0) === 0);
    const p0Cnt = Number(hitl.p0_count || 0), p1Cnt = Number(hitl.p1_count || 0);
    const needsResign = T.needsResignExport();
    const signoffNote = String(
      T.statusData?.signoff_note
      || T.statusData?.tizi?.signoff_note
      || hitl.signoff_note
      || ''
    ).trim();
    const signoffNoteHtml = signoffNote
      ? `<div class="notice info" id="tiziDeliverySignoffNote" style="margin:6px 0 8px;font-size:12px;display:flex;align-items:flex-start;gap:8px"><span class="badge basic" style="flex-shrink:0">签发说明</span><span style="word-break:break-word;line-height:1.5">${escHtml(signoffNote)}</span></div>`
      : '';
    const hitlNoticeHtml = (T.tiziSummary().status === 'paused_hitl' || p0Cnt > 0 || p1Cnt > 0 || !gateAllowed || needsResign)
      ? `<div class="notice ${p0Cnt > 0 ? 'warning' : 'info'}" style="font-size:12px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <span>${p0Cnt > 0
            ? `当前仍有 ${p0Cnt} 处数值冲突阻断正式导出，请先在明细表中裁决冲突项。`
            : (needsResign
                ? `当前工作簿含未签批变更或待核项（AI待核 ${p1Cnt} 项${!gateAllowed && hitlGate?.message ? ` · ${escHtml(hitlGate.message)}` : ''}），点击右侧「复核签批并生成最新正式版」即可一键放行更新，无需再回对话重新发起。`
                : '工作簿已通过门禁，可随时重新签批刷新正式提资包。')}</span>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <button type="button" class="primary" id="tiziNoticeApproveBtn" ${T.approvingExport ? 'disabled' : ''} style="font-size:11.5px;padding:4px 11px">${T.approvingExport ? '签批生成中…' : (p0Cnt > 0 ? `去定位冲突 (${p0Cnt}) →` : '✓ 复核签批并生成最新正式版')}</button>
            <button type="button" class="button" id="tiziBackToChatFromDeliveryBtn" style="font-size:11.5px;padding:3px 9px">← 查看对话审核卡</button>
          </div>
        </div>`
      : '';

    const unassignedSuggestions = resolveUnassignedStructSuggestions();
    const basisCnMap = {
      tower_weight: '按杆塔总重权重',
      foundation_concrete: '按基础砼量权重',
      equal: '按工程等权均分',
    };
    const unassignedStructHtml = unassignedSuggestions.length
      ? `<div class="card table-card tizi-unassigned-struct-card" id="tiziUnassignedStructCard">
          <div class="card-head">
            <h3>⚠ 未拆分结构材料清单与参考分摊建议（防分卷漏算）</h3>
            <div class="tizi-unassigned-head-acts">
              <span class="badge warn">${unassignedSuggestions.length} 项待分摊</span>
              <button type="button" class="primary tizi-apply-split-btn" id="tiziApplyUnassignedStructSplitBtn"${T.applyingUnassignedStructSplit ? ' disabled' : ''} title="按各单项工程推荐权重将未拆分混编结构材料一键拆分落位至各工程，并标为黄格 pending 待造价员核对签认">${T.applyingUnassignedStructSplit ? '<span class="tizi-mini-spinner" aria-hidden="true"></span>拆分落位中…' : '⚡ 按建议权重一键拆分至各单项工程'}</button>
            </div>
          </div>
          <p class="hint" style="margin:0 0 8px;padding:0 2px">多单项工程分卷导出时，清册中混编且无法直接归属单一工程的结构材料在各子卷已安全留空（防止翻倍）。请结合下方按工程权重计算的建议分摊参考值逐卷核填，避免多卷汇总漏算。</p>
          <div class="table-scroll">
            <table>
              <thead><tr><th>行号 / 材料与规格</th><th>全工程总量</th><th>未拆分混编量</th><th>参考权重依据</th><th>各单项工程参考分摊建议</th><th></th></tr></thead>
              <tbody>${unassignedSuggestions.map(item => {
                const rowId = String(item.row_id || (item.template_row ? `R${String(item.template_row).padStart(2, '0')}` : '—'));
                const unit = String(item.unit || '').trim();
                const basisLbl = basisCnMap[String(item.basis || '').trim()] || String(item.basis || '参考权重');
                const suggList = Array.isArray(item.suggestions) ? item.suggestions : [];
                const suggPills = suggList.map(sg => {
                  const pname = String(sg.project_name || sg.project_id || '单项工程');
                  const ratioPct = sg.weight_ratio != null && Number.isFinite(Number(sg.weight_ratio))
                    ? ` (${(Number(sg.weight_ratio) * 100).toFixed(1)}%)`
                    : '';
                  const sq = sg.suggested_qty != null ? fmtNumTrim(sg.suggested_qty, 3) : '—';
                  return `<span class="tizi-byproj-pill"><b>${escHtml(pname)}</b><span>${escHtml(sq)}${unit ? ` ${escHtml(unit)}` : ''}${escHtml(ratioPct)}</span></span>`;
                }).join('');
                const jumpRowIdx = Number.isFinite(Number(item.template_row)) && Number(item.template_row) >= 3
                  ? Number(item.template_row) - 3
                  : 0;
                return `<tr>
                  <td><span class="tag">${escHtml(rowId)}</span> <b>${escHtml(item.name || '')}</b>${item.spec ? `<small style="display:block;color:#7a827d;font-size:11px">${escHtml(item.spec)}</small>` : ''}</td>
                  <td>${escHtml(item.total_qty != null ? fmtNumTrim(item.total_qty, 3) : '—')}${unit ? ` ${escHtml(unit)}` : ''}</td>
                  <td><b style="color:#a85d0b">${escHtml(item.unassigned_qty != null ? fmtNumTrim(item.unassigned_qty, 3) : '—')}${unit ? ` ${escHtml(unit)}` : ''}</b></td>
                  <td><span class="badge basic">${escHtml(basisLbl)}</span></td>
                  <td><div class="tizi-byproj-pills">${suggPills || '<span class="muted">暂无权重分摊明细</span>'}</div></td>
                  <td><button type="button" class="button" data-jump-sheet="结构设备材料表" data-jump-row="${jumpRowIdx}" data-jump-col="数量（不含损耗）">去核对 →</button></td>
                </tr>`;
              }).join('')}</tbody>
            </table>
          </div>
        </div>`
      : '';

    return `<div class="tizi-delivery-grid">
      ${hitlNoticeHtml}
      <div class="card">
        <div class="card-head">
          <h3>正式提资单签批与分级交付（母版零污染保护已启用）</h3>
          <div class="match-switch">
            <button type="button" class="primary" id="tiziDeliveryApproveBtn" ${T.approvingExport ? 'disabled' : ''}>${T.approvingExport ? '正在签批导出…' : (needsResign ? '✓ 复核签批并生成最新正式版' : '↻ 重新签批刷新正式包')}</button>
            <a class="button" id="tiziDlStandardBtn" href="/api/tizi/export?mode=standard" data-tizi-dl download="提资单_标准导入版.xlsx" style="text-decoration:none">↓ 标准导入版</a>
            <a class="button" id="tiziDlAuditBtn" href="/api/tizi/export?mode=audit" data-tizi-dl download="提资单_复核溯源版.xlsx" style="text-decoration:none">↓ 复核溯源版</a>
            <button type="button" class="button tizi-word-audit-btn" id="tiziExportWordAuditBtn" ${T.exportingAuditDocx ? 'disabled' : ''}>${T.exportingAuditDocx ? '生成 Word 审计报告中…' : '📄 导出 Word 审计报告'}</button>
            <button type="button" class="button" id="tiziExportBtn">生成工作草稿</button>
            <button type="button" class="button" id="tiziOpenOnboardDeliveryBtn">🧭 院标模板/向导</button>
            <button type="button" class="button" id="tiziRelationsBtn">提资关系与 AI 查找</button>
          </div>
        </div>
        <div class="tizi-export-opts">
          <label class="tizi-sc-hitl-chk"><input type="checkbox" id="tiziOptSplitProject" ${T.exportSplitByProject ? 'checked' : ''}> <b>按独立单项工程“一线一表”分卷导出</b>（严禁跨卷克隆材料表或串入发电车）</label>
        </div>
        <p class="hint" style="margin:6px 0 8px">导出防火墙已保护《基础明细表》AK/AL 护壁列、《基本信息》CA4:CX15 固定费率表，并禁止将母版第 4 行示例公式克隆至缺图留空基础。首次放行后若手工微调任意单元格，直接点击「复核签批并生成最新正式版」即可无缝重签导出。</p>
        ${signoffNoteHtml}
        ${exportCards}
      </div>
      ${unassignedStructHtml}

      <div class="card table-card">
        <div class="card-head">
          <h3>全工程双源交叉校验（独立基准透明溯源）</h3>
          <span style="display:inline-flex;gap:6px;align-items:center;flex-wrap:wrap">
            <span class="badge good">通过 ${chkSum.pass}</span>
            ${chkSum.action > 0 ? `<span class="badge bad">超差待处理 ${chkSum.action}</span>` : ''}
            ${chkSum.info > 0 ? `<span class="badge basic">已核放行/无基准 ${chkSum.info}</span>` : ''}
          </span>
        </div>
        ${gantryBanner}
        <div class="table-scroll"><table><thead><tr><th>校验项</th><th>提取实得</th><th>独立基准及来源</th><th>差值</th><th>偏差率 / 容差</th><th>结论</th></tr></thead><tbody>${checkRows || '<tr><td colspan="6" class="empty">暂无校验项</td></tr>'}</tbody></table></div>
      </div>

      ${typeof T.buildDiagnosisCardHtml === 'function' ? T.buildDiagnosisCardHtml('full') : ''}

      <div class="card">
        <div class="card-head"><h3>冲突与 AI待核队列</h3><span>待处理 ${(ex.pending || []).length} 格 · 不可自动提取 ${(ex.unextractable || []).length} 份</span></div>
        <div class="tizi-ex-list">${pendRows || '<p class="hint">当前没有冲突或 AI待核单元格。</p>'}</div>
        ${unextRows ? `<details style="margin-top:10px"><summary>查看不可自动提取图纸（${(ex.unextractable || []).length} 份）</summary><div class="tizi-ex-list">${unextRows}</div></details>` : ''}
      </div>

      <div class="card table-card">
        <div class="card-head"><h3>人工修订清单</h3><span>共 ${revs.length} 条</span></div>
        <div class="table-scroll"><table><thead><tr><th>行号</th><th>塔号</th><th>字段</th><th>机器原值</th><th>现值</th><th>类型</th><th>时间</th><th></th></tr></thead><tbody>${revRows || '<tr><td colspan="8" class="empty">尚无人工修订记录</td></tr>'}</tbody></table></div>
      </div>
    </div>`;
  }

  T.saveGenSlotEdit = async function (rowIdx, column, value, projectId, slotIdx, action = 'edit') {
    T.editingCellKey = '';
    const r = Number(rowIdx);
    const s = Number(slotIdx);
    const pid = String(projectId || '').trim();
    try {
      const body = {
        sheet: '基本信息',
        row: r,
        column,
        value,
        action,
        project_id: pid,
        slot_idx: s,
      };
      const res = await T.tiziPost('cell', body);
      if (res && res.cell) {
        const mergedCell = { ...res.cell.prov, value: res.cell.value, status: res.cell.status, revised: res.cell.revised, old: res.cell.old };
        mergedCell.status = T.normalizeCellStatus(mergedCell);
        const slotTag = s < 6 ? `发电车#${s + 1}` : `柴油发电机#${s - 5}`;
        T.selectedCell = {
          sheet: '基本信息',
          row: r,
          column,
          tower: res.cell.tower ? `${res.cell.tower} · ${slotTag}` : slotTag,
          cell: mergedCell,
          project_id: pid,
          gen_slot: s,
          slot_idx: s,
        };
      }
      if (typeof toast === 'function') {
        const msg = action === 'confirm'
          ? '已确认无误（标绿）'
          : (res?.changed === false ? '值未变化' : '已保存发电机转供修订（关联项与校验已重算）');
        toast(msg);
      }
      if (typeof T.loadStatus === 'function') await T.loadStatus(true);
      return res;
    } catch (e) {
      if (typeof toast === 'function') toast(e.message || '保存发电机转供失败');
      T.renderPane();
      return null;
    }
  };

  T.updateSelectionUI = function () {
    if (!T.paneEl || T.activeTab !== 'table') return;
    if (T._selectedDomEl && T._selectedDomEl.classList) {
      T._selectedDomEl.classList.remove('tizi-selected');
      T._selectedDomEl = null;
    } else {
      T.paneEl.querySelectorAll('.tizi-table td.tizi-selected, .tizi-form-field.tizi-selected').forEach(el => {
        el.classList.remove('tizi-selected');
      });
    }
    if (T.selectedCell && T.selectedCell.sheet === T.activeSheet) {
      const colEsc = cssEscapeSafe(T.selectedCell.column);
      const tt = String(T.selectedCell.terrain_type || '').trim();
      const hasGenSlot = T.selectedCell.gen_slot !== undefined && T.selectedCell.gen_slot !== null && T.selectedCell.gen_slot !== '';
      const genSlotNum = hasGenSlot ? Number(T.selectedCell.gen_slot) : null;
      const hasMonSlot = T.selectedCell.monitor_slot !== undefined && T.selectedCell.monitor_slot !== null && T.selectedCell.monitor_slot !== '';
      const monSlotNum = hasMonSlot ? Number(T.selectedCell.monitor_slot) : null;
      const pidEsc = T.selectedCell.project_id ? cssEscapeSafe(T.selectedCell.project_id) : '';
      let sel = null;
      if (T.selectedCell.flib_empty_slot && Number.isFinite(Number(T.selectedCell.slot_idx))) {
        sel = T.paneEl.querySelector(`.tizi-table td[data-flib-empty-slot="1"][data-slot-idx="${Number(T.selectedCell.slot_idx)}"][data-col="${colEsc}"]`);
      } else if (hasMonSlot && Number.isFinite(monSlotNum)) {
        sel = (pidEsc
          ? T.paneEl.querySelector(`.tizi-table td[data-row="${T.selectedCell.row}"][data-col="${colEsc}"][data-project-id="${pidEsc}"][data-monitor-slot="${monSlotNum}"]`)
          : null)
          || T.paneEl.querySelector(`.tizi-table td[data-row="${T.selectedCell.row}"][data-col="${colEsc}"][data-monitor-slot="${monSlotNum}"]`);
      } else if (hasGenSlot && Number.isFinite(genSlotNum)) {
        sel = (pidEsc
          ? T.paneEl.querySelector(`.tizi-table td[data-row="${T.selectedCell.row}"][data-col="${colEsc}"][data-project-id="${pidEsc}"][data-gen-slot="${genSlotNum}"]`)
          : null)
          || T.paneEl.querySelector(`.tizi-table td[data-row="${T.selectedCell.row}"][data-col="${colEsc}"][data-gen-slot="${genSlotNum}"]`);
      } else if (tt) {
        sel = T.paneEl.querySelector(`.tizi-table td[data-row="${T.selectedCell.row}"][data-col="${colEsc}"][data-terrain-type="${cssEscapeSafe(tt)}"]`);
      } else {
        sel = T.paneEl.querySelector(
          `.tizi-table td[data-row="${T.selectedCell.row}"][data-col="${colEsc}"]:not([data-terrain-type]):not([data-gen-slot]):not([data-monitor-slot]), .tizi-table td[data-row="${T.selectedCell.row}"][data-col="${colEsc}"], .tizi-form-field[data-row="${T.selectedCell.row}"][data-col="${colEsc}"]`
        );
      }
      if (sel) {
        sel.classList.add('tizi-selected');
        T._selectedDomEl = sel;
      }
      const cellScopeBtn = T.paneEl.querySelector('#tiziAiDrawer [data-ai-scope="cell"]');
      if (cellScopeBtn) cellScopeBtn.disabled = false;
      const targetBanner = T.paneEl.querySelector('#tiziAiTargetBanner');
      if (targetBanner && T.aiBarScope === 'cell') {
        const prefix = tt
          ? `${tt}/`
          : (hasMonSlot ? `在线监测#${monSlotNum + 1}/`
              : (hasGenSlot ? (genSlotNum < 6 ? `发电车#${genSlotNum + 1}/` : `柴油发电机#${genSlotNum - 5}/`) : ''));
        const txt = `格：${T.selectedCell.tower || `第${T.selectedCell.row + 1}行`} · ${prefix}${T.selectedCell.column}`;
        targetBanner.textContent = txt;
        targetBanner.title = txt;
      }
    }
    if (T.splitPdfMode) {
      const host = T.paneEl.querySelector('#tiziSplitPdfHost');
      if (host) {
        host.innerHTML = (typeof T.splitPdfHTML === 'function' ? T.splitPdfHTML() : '') + buildSheetProvenanceExtrasHTML();
        if (typeof T.bindEvidenceEvents === 'function') T.bindEvidenceEvents(host);
        host.querySelectorAll('[data-filter-unit-wt-anomaly]').forEach(btn => {
          btn.onclick = () => {
            if (typeof T.toggleMatUnitWtAnomalyFilter === 'function') T.toggleMatUnitWtAnomalyFilter(true);
          };
        });
      }
    } else {
      const host = T.paneEl.querySelector('#tiziEvidenceHost');
      if (host) {
        host.innerHTML = buildEvidenceHostHTML();
        if (typeof T.bindEvidenceEvents === 'function') T.bindEvidenceEvents(host);
        host.querySelectorAll('[data-filter-unit-wt-anomaly]').forEach(btn => {
          btn.onclick = () => {
            if (typeof T.toggleMatUnitWtAnomalyFilter === 'function') T.toggleMatUnitWtAnomalyFilter(true);
          };
        });
      }
    }
    syncBatchConfirmColBtn(T.paneEl);
  };

  function renderMappingDialog() {
    if (!T.mapData) return;
    const d = $('tiziMappingDialog');
    d.querySelector('#tiziMapCfgTag').textContent = T.mapData.cfg_mode === 'auto' ? '自动探查结果' : '手工模板配置';
    const staleEl = d.querySelector('#tiziMapStale');
    if (T.mapData.stale?.length) {
      staleEl.hidden = false;
      staleEl.textContent = '以下人工配对在本次探查中找不到对应源列：' + T.mapData.stale.map(s => `${s.target}（原列：${s.label}）`).join('、');
    } else staleEl.hidden = true;

    const q = T.mapSearch.trim().toLowerCase();
    const fields = (T.mapData.fields || []).filter(f => {
      if (q && !`${f.target} ${f.from_label}`.toLowerCase().includes(q)) return false;
      if (T.mapFilter === 'needs') return f.state === 'auto' || f.state === 'unmapped';
      if (T.mapFilter === 'unmapped') return f.state === 'unmapped';
      if (T.mapFilter === 'manual') return f.state === 'manual';
      if (T.mapFilter === 'excluded') return f.state === 'excluded';
      return true;
    });
    d.querySelector('#tiziMapFieldCount').textContent = `${fields.length} 项`;
    d.querySelector('#tiziMapFields').innerHTML = fields.map(f => {
      const [lbl, cls] = MAP_STATE_CN[f.state] || [f.state, ''];
      return `<button type="button" class="tizi-map-item${T.mapSelected === f.target ? ' selected' : ''}" data-mtgt="${escHtml(f.target)}">
        <span><b>${escHtml(f.target)}</b><small>${f.from_label ? '← ' + escHtml(f.from_label) : (f.method || '未配源列')} · ${f.filled}/${f.total}</small></span>
        <span class="badge ${cls}">${lbl}</span>
      </button>`;
    }).join('') || '<div class="empty">无匹配字段</div>';
    d.querySelectorAll('[data-mtgt]').forEach(b => { b.onclick = () => { T.mapSelected = b.dataset.mtgt; renderMappingDialog(); }; });

    const cur = (T.mapData.fields || []).find(f => f.target === T.mapSelected);
    const cols = (T.mapData.columns || []).filter(c => !q || `${c.label} ${c.key}`.toLowerCase().includes(q));
    d.querySelector('#tiziMapColCount').textContent = `${cols.length} 列`;
    d.querySelector('#tiziMapCols').innerHTML = cols.map(c => `
      <button type="button" class="tizi-map-item${cur?.from === c.key ? ' selected' : ''}" data-mcol="${escHtml(c.key)}" ${cur && cur.editable ? '' : 'disabled'}>
        <span><b>${escHtml(c.label)}</b> <small>${escHtml(c.key)} · 样例：${escHtml((c.samples || []).join(' / ') || '空')}</small></span>
        <span class="tag">${c.used_by?.length ? '用于 ' + escHtml(c.used_by.join(',')) : '未使用'}</span>
      </button>`).join('');
    d.querySelectorAll('[data-mcol]').forEach(b => {
      b.onclick = () => { if (cur?.editable) doMappingAction({ action: 'set', target: cur.target, key: b.dataset.mcol }); };
    });

    const detail = d.querySelector('#tiziMapDetail');
    if (!cur) { detail.textContent = '左侧选一个字段，查看来源、样例值与可选操作。'; return; }
    const [lbl, cls] = MAP_STATE_CN[cur.state] || [cur.state, ''];
    const suggHtml = (cur.suggestions || []).length
      ? `<div>候选建议：${cur.suggestions.map(s => `<button type="button" class="tizi-sugg-chip${s.score < 0.9 ? ' fuzzy' : ''}" data-msug="${escHtml(s.key)}">${escHtml(s.label)} (${Math.round(s.score * 100)}%)</button>`).join('')}</div>`
      : '';
    const btns = !cur.editable
      ? '<span class="muted">派生或规则补全字段不可直接改源列（会被规则覆盖）。</span>'
      : [
          cur.state === 'auto' ? '<button type="button" class="primary" data-mact="confirm">确认这个配对</button>' : '',
          cur.state === 'manual' || cur.state === 'confirmed' ? '<button type="button" class="button" data-mact="unset">回到机器结论</button>' : '',
          cur.state !== 'excluded' ? '<button type="button" class="button" data-mact="exclude">标为本工程无此数据</button>' : '<button type="button" class="button" data-mact="include">取消排除</button>',
        ].join(' ');
    detail.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
      <div><b>${escHtml(cur.target)}</b> <span class="badge ${cls}">${lbl}</span> · 样例：${escHtml((cur.samples || []).join('、') || '空')}</div>
      <div class="match-switch">${btns}</div>
    </div>${suggHtml}`;
    detail.querySelectorAll('[data-mact]').forEach(b => { b.onclick = () => doMappingAction({ action: b.dataset.mact, target: cur.target }); });
    detail.querySelectorAll('[data-msug]').forEach(b => { b.onclick = () => doMappingAction({ action: 'set', target: cur.target, key: b.dataset.msug }); });
  }

  async function doMappingAction(body) {
    try {
      const res = await T.tiziPost('mapping', body);
      T.mapData = res.mapping;
      toast(res.message || '配对已更新');
      renderMappingDialog();
      await T.loadStatus(true);
    } catch (e) { toast(e.message); }
  }

  async function openMappingDialog() {
    try {
      T.mapData = await T.tiziGet('mapping');
      T.mapFilter = 'all'; T.mapSearch = '';
      if (!T.mapSelected && T.mapData.fields?.length) T.mapSelected = T.mapData.fields[0].target;
      const d = $('tiziMappingDialog');
      d.querySelector('#tiziMapSearch').value = '';
      d.querySelectorAll('[data-mf]').forEach(x => x.setAttribute('aria-pressed', String(x.dataset.mf === 'all')));
      renderMappingDialog();
      d.showModal();
    } catch (e) { toast(e.message); }
  }

  T.ensureDialogs = function () {
    if (!$('tiziMappingDialog')) {
      const d = document.createElement('dialog');
      d.id = 'tiziMappingDialog';
      d.className = 'tizi-dialog tizi-mapping-dialog';
      d.innerHTML = `
        <div class="dialog-head">
          <h2>字段配对 · 确认与纠正 <span class="tag" id="tiziMapCfgTag">自动探查</span></h2>
          <button type="button" aria-label="关闭" onclick="document.getElementById('tiziMappingDialog').close()">×</button>
        </div>
        <div id="tiziMapStale" class="error" hidden></div>
        <div class="tizi-map-bar">
          <input id="tiziMapSearch" placeholder="搜索字段名 / 源表列名…">
          <div class="match-switch" id="tiziMapFilters">
            <button type="button" class="button" data-mf="all" aria-pressed="true">全部</button>
            <button type="button" class="button" data-mf="needs" aria-pressed="false">待确认</button>
            <button type="button" class="button" data-mf="unmapped" aria-pressed="false">未配对</button>
            <button type="button" class="button" data-mf="manual" aria-pressed="false">已改配</button>
            <button type="button" class="button" data-mf="excluded" aria-pressed="false">已排除</button>
          </div>
          <span style="flex:1"></span>
          <button type="button" class="button" id="tiziMapConfirmAll">确认全部自动配对</button>
          <button type="button" class="button" id="tiziMapReset">恢复自动配对</button>
        </div>
        <div class="tizi-map-cols">
          <div class="tizi-map-col"><div class="tizi-map-col-head"><span>提资单模板字段</span><span id="tiziMapFieldCount"></span></div><div class="tizi-map-list" id="tiziMapFields"></div></div>
          <div class="tizi-map-col"><div class="tizi-map-col-head"><span>源表列（点选即改配）</span><span id="tiziMapColCount"></span></div><div class="tizi-map-list" id="tiziMapCols"></div></div>
        </div>
        <div class="tizi-map-detail" id="tiziMapDetail">左侧选一个字段，查看来源、样例值与可选操作。</div>
      `;
      document.body.append(d);
      d.querySelector('#tiziMapSearch').oninput = e => { T.mapSearch = e.target.value; renderMappingDialog(); };
      d.querySelectorAll('[data-mf]').forEach(b => {
        b.onclick = () => {
          T.mapFilter = b.dataset.mf;
          d.querySelectorAll('[data-mf]').forEach(x => x.setAttribute('aria-pressed', String(x === b)));
          renderMappingDialog();
        };
      });
      d.querySelector('#tiziMapConfirmAll').onclick = () => doMappingAction({ action: 'confirm_all' });
      d.querySelector('#tiziMapReset').onclick = () => { if (confirm('清除全部人工配对判断并恢复机器自动配对？')) doMappingAction({ action: 'reset' }); };
    }

    if (!$('tiziDrawingDialog')) {
      const d = document.createElement('dialog');
      d.id = 'tiziDrawingDialog';
      d.className = 'tizi-dialog tizi-drawing-dialog';
      d.innerHTML = `
        <div class="dialog-head">
          <h2>图纸查看与框选取值 <span class="tag" id="tiziDrawTargetTag">未选中目标格</span></h2>
          <button type="button" aria-label="关闭" onclick="document.getElementById('tiziDrawingDialog').close()">×</button>
        </div>
        <div class="tizi-draw-bar">
          <select id="tiziDrawSelect" aria-label="选择施工图 PDF"></select>
          <input id="tiziDrawFileSearch" placeholder="过滤文件名…">
          <button type="button" class="button" id="tiziDrawPrev">上一页</button>
          <span id="tiziDrawPageLabel" style="font-size:12px;color:#555">—</span>
          <button type="button" class="button" id="tiziDrawNext">下一页</button>
          <button type="button" class="button" id="tiziDrawOut">−</button>
          <span id="tiziDrawZoomLbl" style="font-size:12px;min-width:42px;text-align:center">100%</span>
          <button type="button" class="button" id="tiziDrawIn">＋</button>
          <button type="button" class="button" id="tiziDrawFit">适宽</button>
          <button type="button" class="button" id="tiziDraw100">1:1</button>
          <span class="tag" id="tiziDrawCapTag"></span>
        </div>
        <div class="tizi-draw-stage" id="tiziDrawStage">
          <div class="tizi-draw-paper" id="tiziDrawPaper">
            <img id="tiziDrawImg" alt="图纸原页">
            <div class="tizi-draw-hl" id="tiziDrawHl" hidden></div>
            <div class="tizi-draw-sel" id="tiziDrawSel" hidden></div>
          </div>
        </div>
        <div class="tizi-draw-form">
          <span>框内文字层：<b class="tizi-draw-text" id="tiziDrawText">在图上按住左键拖框选择数值</b></span>
          <label style="margin:0;display:flex;align-items:center;gap:6px">写入值 <input id="tiziDrawValue" placeholder="照图输入或由文字层自动带出"></label>
          <span class="muted" id="tiziDrawBbox" style="font-size:11px"></span>
          <span style="flex:1"></span>
          <button type="button" class="button" id="tiziDrawOcrBtn" disabled title="对无文字层的框选区域调用本机离线 OCR 识字（候选值仍需人工确认）">本机离线 OCR</button>
          <button type="button" class="primary" id="tiziDrawApply" disabled>写入这一格</button>
        </div>
      `;
      document.body.append(d);
      if (typeof T.bindDrawingDialogEvents === 'function') T.bindDrawingDialogEvents(d);
    }
  };

  function bindPaneEvents() {
    const paneEl = T.paneEl;
    if (!paneEl) return;
    paintTiziToolbarIcons(paneEl);
    bindLegendPopover(paneEl);
    paneEl.querySelector('#tiziBackToChatFromDeliveryBtn')?.addEventListener('click', () => {
      if (typeof togglePanel === 'function') togglePanel(false);
      T.streamHostEl?.scrollIntoView({ behavior: 'smooth', block: 'end' });
    });
    paneEl.querySelectorAll('[data-tizi-step]').forEach(b => {
      b.onclick = () => T.runTizi([b.dataset.tiziStep]);
    });

    paneEl.querySelector('#tiziGoDiscover')?.addEventListener('click', () => T.switchTiziTab('discover', true));
    paneEl.querySelector('#tiziPickFolderDiscoverBtn')?.addEventListener('click', () => { if (typeof openFolder === 'function') openFolder(); });
    paneEl.querySelector('#tiziEmptyPickFolderBtn')?.addEventListener('click', () => { if (typeof openFolder === 'function') openFolder(); });
    paneEl.querySelector('#tiziStartExtractDiscoverBtn')?.addEventListener('click', () => {
      if (typeof T.sendText === 'function') T.sendText('开始提资');
      else T.runTizi('extract');
    });
    paneEl.querySelector('#tiziEmptyStartBtn')?.addEventListener('click', () => {
      if (typeof T.sendText === 'function') T.sendText('开始提资');
      else T.runTizi('extract');
    });
    ['#tiziOpenOnboardDiscoverBtn', '#tiziAutoOnboardBtn', '#tiziEmptyOnboardBtn', '#tiziOpenOnboardKpiBtn', '#tiziOpenOnboardDeliveryBtn'].forEach(sel => {
      paneEl.querySelector(sel)?.addEventListener('click', () => {
        if (typeof T.openOnboardingWizard === 'function') T.openOnboardingWizard(sel === '#tiziOpenOnboardDeliveryBtn' ? 3 : 1);
      });
    });
    paneEl.querySelector('#tiziDismissOnboardBannerBtn')?.addEventListener('click', () => {
      T.onboardingBannerDismissed = true;
      T.renderPane();
    });
    paneEl.querySelector('#tiziFilterConflictMetric')?.addEventListener('click', () => T.setSheetCellFilter('conflict'));
    paneEl.querySelector('#tiziFilterPendingMetric')?.addEventListener('click', () => T.setSheetCellFilter('pending'));
    paneEl.querySelector('#tiziFilterBlankMetric')?.addEventListener('click', () => T.setSheetCellFilter('blank'));
    paneEl.querySelector('#tiziResetCellFilterBtn')?.addEventListener('click', () => {
      T.matCategoryFilter = 'all';
      T.matUnitWtAnomalyOnly = false;
      T.setSheetCellFilter('all');
    });
    paneEl.querySelector('#tiziBasicResetFilterBtn')?.addEventListener('click', () => {
      T.tableSearch = '';
      T.activeProjectFilter = 'all';
      T.matCategoryFilter = 'all';
      T.matUnitWtAnomalyOnly = false;
      T.setSheetCellFilter('all');
    });
    paneEl.querySelectorAll('#tiziMatCategoryFilterBar [data-mat-cat]').forEach(btn => {
      btn.onclick = () => {
        const cat = btn.dataset.matCat || 'all';
        if (typeof T.setMatCategoryFilter === 'function') {
          T.setMatCategoryFilter(cat);
        } else {
          T.matCategoryFilter = cat;
          if (cat === 'all') T.matUnitWtAnomalyOnly = false;
          T.renderPane();
        }
      };
    });
    paneEl.querySelector('#tiziMatUnitWtAnomalyFilterBtn')?.addEventListener('click', () => {
      if (typeof T.toggleMatUnitWtAnomalyFilter === 'function') {
        T.toggleMatUnitWtAnomalyFilter();
      } else {
        T.matUnitWtAnomalyOnly = !T.matUnitWtAnomalyOnly;
        T.renderPane();
      }
    });
    paneEl.querySelector('#tiziResetMatCatFilterBtn')?.addEventListener('click', () => {
      T.matCategoryFilter = 'all';
      T.matUnitWtAnomalyOnly = false;
      T.renderPane();
    });
    paneEl.querySelectorAll('[data-filter-unit-wt-anomaly]').forEach(btn => {
      btn.onclick = () => {
        if (typeof T.toggleMatUnitWtAnomalyFilter === 'function') {
          T.toggleMatUnitWtAnomalyFilter(true);
        } else {
          T.matUnitWtAnomalyOnly = true;
          T.renderPane();
        }
      };
    });
    paneEl.querySelector('#tiziApplyUnassignedStructSplitBtn')?.addEventListener('click', () => {
      if (typeof T.applyUnassignedStructSplit === 'function') {
        T.applyUnassignedStructSplit({ count: resolveUnassignedStructSuggestions().length });
      }
    });
    paneEl.querySelector('#tiziProjectFilterSel')?.addEventListener('change', e => {
      T.setProjectFilter(e.target.value || 'all');
    });
    paneEl.querySelector('#tiziResetProjectFilterBtn')?.addEventListener('click', () => {
      T.setProjectFilter('all');
    });
    paneEl.querySelector('#tiziGoDeliveryMetric')?.addEventListener('click', () => T.switchTiziTab('delivery', true));
    paneEl.querySelector('#tiziToggleDefaultsBtn')?.addEventListener('click', () => { T.showDefaults = !T.showDefaults; T.loadTable(); });
    paneEl.querySelector('#tiziCollapseEmptyDefaultColsBtn')?.addEventListener('click', () => {
      T.collapseEmptyDefaultCols = !T.collapseEmptyDefaultCols;
      T.renderPane();
    });
    paneEl.querySelector('#tiziAddRowBtn')?.addEventListener('click', () => {
      if (T.activeSheet === '基本信息') {
        T.modifySheetRow('insert_row', null, { mode: 'project' });
      } else {
        T.modifySheetRow('insert_row');
      }
    });
    paneEl.querySelector('#tiziDelRowBtn')?.addEventListener('click', () => T.modifySheetRow('delete_row', T.selectedCell?.row ?? null));
    paneEl.querySelector('#tiziSplitBtn')?.addEventListener('click', () => { T.splitPdfMode = !T.splitPdfMode; T.renderPane(); });
    paneEl.querySelector('#tiziFocusWideBtn')?.addEventListener('click', () => {
      if (typeof togglePanelFullscreen === 'function') togglePanelFullscreen();
    });
    paneEl.querySelector('#tiziNextPendingBtn')?.addEventListener('click', () => T.jumpNextPending(1));
    paneEl.querySelector('#tiziSeedFlibBtn')?.addEventListener('click', () => {
      if (typeof T.seedFoundationLibModels === 'function') T.seedFoundationLibModels();
    });
    paneEl.querySelector('#tiziParseFlibDetailsBtn')?.addEventListener('click', () => {
      if (typeof T.parseFoundationLibDetails === 'function') T.parseFoundationLibDetails();
    });
    paneEl.querySelector('#tiziSurveyRecalcLandBtn')?.addEventListener('click', () => {
      if (typeof T.recalcSurveyLandArea === 'function') T.recalcSurveyLandArea();
    });
    paneEl.querySelector('#tiziSurveySyncForestVBtn')?.addEventListener('click', () => {
      if (typeof T.syncSurveyForestToV === 'function') T.syncSurveyForestToV();
    });
    paneEl.querySelector('#tiziBatchConfirmColBtn')?.addEventListener('click', e => {
      const btn = e.currentTarget;
      if (btn.disabled) return;
      const ck = btn.dataset.colKey || T.selectedCell?.column || '';
      const cl = btn.dataset.colLabel || ck;
      if (ck && typeof T.batchConfirmColumn === 'function') T.batchConfirmColumn(ck, cl);
    });
    paneEl.querySelector('#tiziAiRuleBtn')?.addEventListener('click', () => {
      if (isAiDrawerOpen()) {
        T.aiBarOpen = false;
        T.aiPresetOpen = false;
        const prop = T.statusData?.pending_proposal;
        if (prop && prop.status === 'pending') T.aiDrawerDismissedPropId = prop.proposal_id;
        T.renderPane();
      } else {
        T.openTableAiBar({ focus: true });
      }
    });

    // 点击表头一键锁定目标列并滑出左侧 AI 规则修改抽屉
    paneEl.querySelectorAll('.tizi-table th[data-col-key]').forEach(th => {
      th.onclick = () => {
        const ck = th.dataset.colKey || '';
        if (!ck) return;
        T.openTableAiBar({ sheet: T.activeSheet, scope: 'column', col: ck, focus: true });
      };
    });

    // 左侧滑出 AI 修改抽屉事件绑定
    const aiDrawer = paneEl.querySelector('#tiziAiDrawer');
    if (aiDrawer) {
      aiDrawer.querySelector('#tiziAiBarClose')?.addEventListener('click', () => {
        T.aiBarOpen = false;
        T.aiPresetOpen = false;
        const prop = T.statusData?.pending_proposal;
        if (prop && prop.status === 'pending') T.aiDrawerDismissedPropId = prop.proposal_id;
        T.renderPane();
      });
      aiDrawer.querySelector('#tiziAiClearHistoryBtn')?.addEventListener('click', () => {
        T.aiDrawerHistory = [];
        T.aiBarMsg = '';
        T.renderPane();
      });
      aiDrawer.querySelectorAll('[data-ai-scope]').forEach(btn => {
        btn.onclick = () => {
          if (btn.disabled) return;
          T.aiBarScope = btn.dataset.aiScope || 'sheet';
          T.renderPane();
          T.paneEl?.querySelector('#tiziAiBarInput')?.focus();
        };
      });
      aiDrawer.querySelector('#tiziAiPresetBtn')?.addEventListener('click', () => {
        T.aiPresetOpen = !T.aiPresetOpen;
        T.renderPane();
      });
      const aiInp = aiDrawer.querySelector('#tiziAiBarInput');
      if (aiInp) {
        const autoResize = () => {
          aiInp.style.height = 'auto';
          aiInp.style.height = `${Math.min(116, Math.max(46, aiInp.scrollHeight))}px`;
        };
        autoResize();
        aiInp.oninput = () => {
          T.aiBarDraft = aiInp.value;
          autoResize();
          if (T.aiPresetOpen && aiInp.value.trim()) {
            T.aiPresetOpen = false;
            aiDrawer.querySelector('.tizi-aid-presets-pop')?.remove();
            aiDrawer.querySelector('#tiziAiPresetBtn')?.classList.remove('active');
          }
        };
        aiInp.onkeydown = e => {
          if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); T.aiPresetOpen = false; T.submitTableAiBar(aiInp.value); }
          else if (e.key === 'Escape') {
            e.preventDefault();
            T.aiBarOpen = false;
            T.aiPresetOpen = false;
            const prop = T.statusData?.pending_proposal;
            if (prop && prop.status === 'pending') T.aiDrawerDismissedPropId = prop.proposal_id;
            T.renderPane();
          }
        };
      }
      aiDrawer.querySelector('#tiziAiBarSubmit')?.addEventListener('click', () => {
        T.aiPresetOpen = false;
        T.submitTableAiBar(aiInp?.value);
      });
      aiDrawer.querySelectorAll('[data-ai-chip]').forEach(btn => {
        btn.onclick = () => {
          T.aiBarDraft = btn.dataset.aiChip || '';
          T.aiPresetOpen = false;
          T.renderPane();
          const nextInp = T.paneEl?.querySelector('#tiziAiBarInput');
          if (nextInp) { nextInp.focus(); nextInp.setSelectionRange(nextInp.value.length, nextInp.value.length); }
        };
      });
    }
    paneEl.querySelector('#tiziDismissBatchBtn')?.addEventListener('click', () => {
      const latest = (T.statusData?.ai_batches || []).find(b => !b.reverted);
      if (latest) T.dismissedBatchId = latest.batch_id;
      T.renderPane();
    });

    // 抽屉内提案确认卡 & 逐项 Diff 跳转定位绑定
    const propStrip = paneEl.querySelector('#tiziTablePropStrip');
    const pendingProp = T.statusData?.pending_proposal;
    if (propStrip && pendingProp && pendingProp.status === 'pending') {
      const selSet = T.proposalSelectedMap[pendingProp.proposal_id] || new Set();
      propStrip.querySelector('[data-switch-prop-sheet]')?.addEventListener('click', e => {
        T.switchSheet(e.currentTarget.dataset.switchPropSheet);
      });
      propStrip.querySelector('#tiziTablePropToggleAll')?.addEventListener('click', () => {
        const safeItems = pendingProp.items.filter(it => it.guardrail_ok !== false);
        const allSafeSelected = safeItems.length > 0 && safeItems.every(it => selSet.has(String(it.item_id)));
        selSet.clear();
        if (!allSafeSelected) safeItems.forEach(it => selSet.add(String(it.item_id)));
        T.renderPane();
        if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
      });
      propStrip.querySelector('#tiziTablePropPromote')?.addEventListener('change', e => {
        T.proposalPromoteRule = Boolean(e.target.checked);
      });
      propStrip.querySelectorAll('[data-tprop-item]').forEach(chk => {
        chk.onchange = () => {
          const id = String(chk.dataset.tpropItem);
          if (chk.checked) selSet.add(id); else selSet.delete(id);
          T.renderPane();
          if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
        };
      });
      propStrip.querySelectorAll('[data-prop-jump-row]').forEach(rowEl => {
        rowEl.onclick = () => {
          const s = rowEl.dataset.propJumpSheet || T.activeSheet;
          const r = Number(rowEl.dataset.propJumpRow);
          const c = rowEl.dataset.propJumpCol || '';
          T.jumpToSheetCell(s, r, c, false);
        };
      });
      propStrip.querySelector('#tiziTablePropDiscard')?.addEventListener('click', async () => {
        try {
          await T.tiziPost('proposal/discard', { proposal_id: pendingProp.proposal_id });
          delete T.proposalSelectedMap[pendingProp.proposal_id];
          T.aiDrawerDismissedPropId = '';
          T.aiDrawerHistory = (T.aiDrawerHistory || []).slice(-18).concat([{ role: 'assistant', kind: 'info', text: '已放弃该次修改试算提案。' }]);
          toast('已放弃该修改提案');
          await T.loadStatus(false);
        } catch (e) { toast(e.message); }
      });
      propStrip.querySelector('#tiziTablePropApply')?.addEventListener('click', async () => {
        const chosenIds = Array.from(selSet);
        if (!chosenIds.length || T.proposalSubmitting) return;
        T.proposalSubmitting = true;
        T.renderPane();
        try {
          const res = await T.tiziPost('proposal/apply', {
            proposal_id: pendingProp.proposal_id,
            item_ids: chosenIds,
            promote_rule: T.proposalPromoteRule,
            notify_chat: true,
          });
          delete T.proposalSelectedMap[pendingProp.proposal_id];
          T.aiDrawerDismissedPropId = '';
          T.dismissedBatchId = '';
          T.aiDrawerHistory = (T.aiDrawerHistory || []).slice(-18).concat([{
            role: 'assistant',
            kind: 'done',
            text: `✓ 已原子写入 ${res.applied} 个单元格${res.promoted ? '，规则已沉淀至企业库' : ''}。`,
          }]);
          toast(`已写入 ${res.applied} 个单元格${res.promoted ? '，规则已沉淀至企业库' : ''}`);
          if (typeof refresh === 'function') await refresh(true);
          await T.loadStatus(true);
        } catch (e) {
          toast(e.message);
        } finally {
          T.proposalSubmitting = false;
          T.renderPane();
        }
      });
    }
    paneEl.querySelectorAll('[data-table-revert-batch]').forEach(btn => {
      btn.onclick = async () => {
        try {
          const res = await T.tiziPost('proposal/revert', { batch_id: btn.dataset.tableRevertBatch || '', notify_chat: true });
          T.aiDrawerHistory = (T.aiDrawerHistory || []).slice(-18).concat([{
            role: 'assistant',
            kind: 'info',
            text: `↶ 已整批撤销 ${res.reverted} 个单元格并重算校验。`,
          }]);
          toast(`已整批撤销 ${res.reverted} 个单元格并重算校验`);
          if (typeof refresh === 'function') await refresh(true);
          await T.loadStatus(true);
        } catch (e) { toast(e.message); }
      };
    });
    paneEl.querySelector('#tiziOpenMappingBtn')?.addEventListener('click', openMappingDialog);
    paneEl.querySelector('#tiziPriceMatchBtn')?.addEventListener('click', async () => {
      try {
        const res = await T.tiziPost('price-match', { sheet: T.activeSheet });
        toast(`价格库只读匹配完成：命中 ${res.matched}/${res.total_rows} 条（参考价标黄待确认，库内共 ${res.price_pool_size} 条）`);
        await T.loadStatus(true);
      } catch (e) { toast(e.message); }
    });
    paneEl.querySelector('#tiziSaveDraftBtn')?.addEventListener('click', () => T.runExport(true));
    paneEl.querySelector('#tiziApproveExportBtn')?.addEventListener('click', async () => {
      if (T.needsResignExport()) {
        await T.approveAndExportFormal({ openDelivery: true });
      } else {
        T.switchTiziTab('delivery', true);
      }
    });
    paneEl.querySelector('#tiziDeliveryApproveBtn')?.addEventListener('click', () => T.approveAndExportFormal({ openDelivery: false }));
    paneEl.querySelector('#tiziNoticeApproveBtn')?.addEventListener('click', () => T.approveAndExportFormal({ openDelivery: false }));
    paneEl.querySelector('#tiziDlStandardBtn')?.addEventListener('click', async ev => {
      if (T.needsResignExport()) {
        ev.preventDefault();
        ev.stopPropagation();
        await T.approveAndExportFormal({ downloadMode: 'standard' });
      }
    }, true);
    paneEl.querySelector('#tiziDlAuditBtn')?.addEventListener('click', async ev => {
      if (T.needsResignExport()) {
        ev.preventDefault();
        ev.stopPropagation();
        await T.approveAndExportFormal({ downloadMode: 'audit' });
      }
    }, true);
    paneEl.querySelector('#tiziExportWordAuditBtn')?.addEventListener('click', () => T.exportAuditDocx());
    paneEl.querySelector('#tiziExportBtn')?.addEventListener('click', () => T.runExport(false));
    paneEl.querySelector('#tiziRelationsBtn')?.addEventListener('click', T.openRelationDialog);
    paneEl.querySelector('#tiziRelationsDiscoverBtn')?.addEventListener('click', T.openRelationDialog);

    paneEl.querySelector('#tiziOptSplitProject')?.addEventListener('change', e => {
      T.exportSplitByProject = Boolean(e.target.checked);
    });


    // 专项区块折叠记忆
    paneEl.querySelectorAll('details.tizi-meta-panel[data-meta-sec]').forEach(det => {
      det.addEventListener('toggle', () => {
        const k = det.dataset.metaSec;
        if (k) T.metaSectionOpen[k] = det.open;
      });
    });

    // 《杆塔明细表》《基础库》《基础明细表》及辅助宽表列分组快速水平定位胶囊
    paneEl.querySelectorAll('[data-tw-jump-col], [data-tw-jump-idx]').forEach(btn => {
      btn.onclick = () => {
        const scrollEl = paneEl.querySelector('.tizi-tw-scroll, .tizi-flib-scroll, .tizi-aux-scroll');
        if (!scrollEl) return;
        const secId = btn.dataset.twJumpSec || '';
        if (T.activeSheet === '基础库') T._flibJumpSec = secId;
        else if (T.activeSheet === '基础明细表') T._fdnJumpSec = secId;
        else if (AUX_SHEET_CONFIG[T.activeSheet]) {
          T._auxJumpSec = T._auxJumpSec || {};
          T._auxJumpSec[T.activeSheet] = secId;
        } else T._towerJumpSec = secId;
        paneEl.querySelectorAll('.tizi-tw-jump-pill').forEach(p => p.classList.toggle('active', p === btn));
        if (btn.dataset.twJumpZero === '1') {
          scrollEl.scrollTo({ left: 0, behavior: 'smooth' });
          return;
        }
        const colIdx = btn.dataset.twJumpIdx || '';
        const colKey = btn.dataset.twJumpCol || '';
        let th = colIdx ? scrollEl.querySelector(`thead th[data-col-idx="${cssEscapeSafe(colIdx)}"]`) : null;
        if (!th && colKey) th = scrollEl.querySelector(`thead th[data-col-key="${cssEscapeSafe(colKey)}"]`);
        if (th) {
          const dataFrozenW = Number(scrollEl.dataset.frozenWidth || 0);
          const frozenWidth = dataFrozenW > 0 ? dataFrozenW : (scrollEl.classList.contains('tizi-flib-scroll') ? 202 : 276);
          const targetLeft = Math.max(0, (th.offsetLeft || 0) - frozenWidth - 4);
          scrollEl.scrollTo({ left: targetLeft, behavior: 'smooth' });
        }
      };
    });

    paneEl.querySelectorAll('[data-tizi-sheet]').forEach(b => {
      b.onclick = () => T.switchSheet(b.dataset.tiziSheet);
    });
    const sheetBar = paneEl.querySelector('.tizi-sheet-bar');
    paneEl.querySelector('#tiziSheetScrollLeft')?.addEventListener('click', () => {
      sheetBar?.scrollBy({ left: -240, behavior: 'smooth' });
    });
    paneEl.querySelector('#tiziSheetScrollRight')?.addEventListener('click', () => {
      sheetBar?.scrollBy({ left: 240, behavior: 'smooth' });
    });

    const bindAiDrawerResizer = handleEl => {
      if (!handleEl) return;
      handleEl.ondblclick = () => {
        const drawerEl = paneEl.querySelector('#tiziAiDrawer');
        T.aiDrawerWidth = 348;
        if (drawerEl) drawerEl.style.setProperty('--tizi-ai-w', '348px');
        try { localStorage.removeItem('tizi_ai_drawer_w'); } catch {}
      };
      handleEl.onpointerdown = e => {
        const splitBox = paneEl.querySelector('.tizi-split');
        const drawerEl = paneEl.querySelector('#tiziAiDrawer');
        if (!splitBox || !drawerEl) return;
        e.preventDefault();
        handleEl.classList.add('dragging');
        handleEl.setPointerCapture(e.pointerId);
        const onMove = mv => {
          const rect = splitBox.getBoundingClientRect();
          if (rect.width <= 0) return;
          const minW = 280;
          const maxW = Math.max(360, Math.min(680, Math.round(rect.width - 260)));
          const nextW = Math.max(minW, Math.min(maxW, Math.round(rect.right - mv.clientX)));
          T.aiDrawerWidth = nextW;
          drawerEl.style.setProperty('--tizi-ai-w', `${nextW}px`);
        };
        const onUp = () => {
          handleEl.classList.remove('dragging');
          handleEl.removeEventListener('pointermove', onMove);
          handleEl.removeEventListener('pointerup', onUp);
          handleEl.removeEventListener('pointercancel', onUp);
          try { localStorage.setItem('tizi_ai_drawer_w', String(T.aiDrawerWidth || 348)); } catch {}
        };
        handleEl.addEventListener('pointermove', onMove);
        handleEl.addEventListener('pointerup', onUp);
        handleEl.addEventListener('pointercancel', onUp);
      };
    };
    bindAiDrawerResizer(paneEl.querySelector('#tiziAiResizer'));
    bindAiDrawerResizer(paneEl.querySelector('#tiziAiEdgeResizer'));

    const resizer = paneEl.querySelector('#tiziSplitResizer');
    if (resizer) {
      resizer.onpointerdown = e => {
        const splitBox = paneEl.querySelector('.tizi-split');
        const rightHost = paneEl.querySelector('#tiziSplitPdfHost');
        if (!splitBox || !rightHost) return;
        e.preventDefault();
        resizer.classList.add('dragging');
        resizer.setPointerCapture(e.pointerId);
        const onMove = mv => {
          const rect = splitBox.getBoundingClientRect();
          if (rect.width <= 0) return;
          const rightPx = rect.right - mv.clientX;
          T.splitPdfRatio = Math.max(25, Math.min(65, Math.round((rightPx / rect.width) * 100)));
          rightHost.style.setProperty('--tizi-pdf-w', `${T.splitPdfRatio}%`);
        };
        const onUp = () => {
          resizer.classList.remove('dragging');
          resizer.removeEventListener('pointermove', onMove);
          resizer.removeEventListener('pointerup', onUp);
          resizer.removeEventListener('pointercancel', onUp);
        };
        resizer.addEventListener('pointermove', onMove);
        resizer.addEventListener('pointerup', onUp);
        resizer.addEventListener('pointercancel', onUp);
      };
    }

    paneEl.querySelectorAll('[data-tizi-flt]').forEach(b => {
      b.onclick = () => T.setSheetCellFilter(b.dataset.tiziFlt || 'all');
    });
    const searchInput = paneEl.querySelector('#tiziTableSearch');
    if (searchInput) {
      let searchTimer = null;
      searchInput.oninput = () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => {
          T.tableSearch = searchInput.value;
          T.tablePage = 0;
          T.loadTable();
        }, 180);
      };
      searchInput.onkeydown = e => {
        if (e.key === 'Enter') {
          clearTimeout(searchTimer);
          T.tableSearch = searchInput.value;
          T.tablePage = 0;
          T.loadTable();
        }
      };
    }
    paneEl.querySelector('#tiziPageSizeSel')?.addEventListener('change', e => {
      const nextLim = Number(e.target.value) || 100;
      const curLim = typeof T.getTableLimit === 'function' ? T.getTableLimit(T.activeSheet) : T.TABLE_LIMIT;
      if (nextLim !== curLim) {
        if (T.activeSheet === '杆塔明细表' || T.activeSheet === '基础明细表' || T.activeSheet === '勘测信息一览表') T.TOWER_TABLE_LIMIT = nextLim;
        else if (T.activeSheet === '电气设备材料表' || T.activeSheet === '光缆设备材料表') T.MATERIAL_TABLE_LIMIT = nextLim;
        else T.OTHER_TABLE_LIMIT = nextLim;
        T.TABLE_LIMIT = nextLim;
        T.tablePage = 0;
        T.loadTable();
      }
    });
    paneEl.querySelector('#tiziPrevPage')?.addEventListener('click', () => { T.tablePage = Math.max(0, T.tablePage - 1); T.loadTable(); });
    paneEl.querySelector('#tiziNextPage')?.addEventListener('click', () => { T.tablePage += 1; T.loadTable(); });

    // O(1) 事件委托替代全表 3500+ 单元格逐个绑定，显著消除大表渲染与点击抖动
    const tableScrollEl = paneEl.querySelector('.tizi-table-scroll');
    if (tableScrollEl) {
      const resolveRowObj = r => (T._rowMap && T._rowMap.get(r)) || (T.tableData?.rows || []).find(x => x.row === r);
      const getTowerAnchor = (rowObj, terrainType = '') => {
        const base = rowObj?.cells?.['杆塔号']?.value
          || rowObj?.cells?.['基础型号']?.value
          || rowObj?.cells?.['单项工程名称']?.value
          || rowObj?.cells?.['线路段名称']?.value
          || rowObj?.row_id
          || '';
        return terrainType ? `${base} · ${terrainType}` : base;
      };
      const resolveCellObj = (rowObj, r, col, terrainType, projectId = '', genSlot = null, monSlot = null) => {
        if (monSlot !== null && Number.isFinite(monSlot) && T._monitorCellMap) {
          const mk = makeMonitorCellKey(projectId, r, col, monSlot);
          if (T._monitorCellMap.has(mk)) return T._monitorCellMap.get(mk);
        }
        if (genSlot !== null && Number.isFinite(genSlot) && T._genCellMap) {
          const gk = makeGenCellKey(projectId, r, col, genSlot);
          if (T._genCellMap.has(gk)) return T._genCellMap.get(gk);
        }
        if (terrainType && T._terrainCellMap && T._terrainCellMap.has(makeCellKey(r, col, terrainType))) {
          return T._terrainCellMap.get(makeCellKey(r, col, terrainType));
        }
        return rowObj?.cells?.[col];
      };
      tableScrollEl.addEventListener('click', e => {
        const toggleProjBtn = e.target.closest?.('[data-tw-toggle-proj]');
        if (toggleProjBtn) {
          e.stopPropagation();
          const pid = toggleProjBtn.dataset.twToggleProj || '';
          if (pid) {
            T.towerCollapsedProjects = T.towerCollapsedProjects || {};
            if (T.towerCollapsedProjects[pid]) delete T.towerCollapsedProjects[pid];
            else T.towerCollapsedProjects[pid] = true;
            T.renderPane();
          }
          return;
        }
        const toggleFdnProjBtn = e.target.closest?.('[data-fdn-toggle-proj]');
        if (toggleFdnProjBtn) {
          e.stopPropagation();
          const pid = toggleFdnProjBtn.dataset.fdnToggleProj || '';
          if (pid) {
            T.fdnCollapsedProjects = T.fdnCollapsedProjects || {};
            if (T.fdnCollapsedProjects[pid]) delete T.fdnCollapsedProjects[pid];
            else T.fdnCollapsedProjects[pid] = true;
            T.renderPane();
          }
          return;
        }
        const fdnAddRowBtn = e.target.closest?.('[data-fdn-add-row]');
        if (fdnAddRowBtn) {
          e.stopPropagation();
          const pid = fdnAddRowBtn.dataset.fdnAddRow || '';
          if (pid) T.modifySheetRow('insert_row', null, { project_id: pid });
          return;
        }
        const toggleAuxProjBtn = e.target.closest?.('[data-aux-toggle-proj]');
        if (toggleAuxProjBtn) {
          e.stopPropagation();
          const pid = toggleAuxProjBtn.dataset.auxToggleProj || '';
          if (pid) {
            const k = `${T.activeSheet}::${pid}`;
            T.auxCollapsedProjects = T.auxCollapsedProjects || {};
            if (T.auxCollapsedProjects[k]) delete T.auxCollapsedProjects[k];
            else T.auxCollapsedProjects[k] = true;
            T.renderPane();
          }
          return;
        }
        const auxAddRowBtn = e.target.closest?.('[data-aux-add-row]');
        if (auxAddRowBtn) {
          e.stopPropagation();
          const pid = auxAddRowBtn.dataset.auxAddRow || '';
          T.modifySheetRow('insert_row', null, (pid && pid !== '_unassigned') ? { project_id: pid } : null);
          return;
        }
        const openConfigBtn = e.target.closest?.('[data-fdn-open-config]');
        if (openConfigBtn) {
          e.stopPropagation();
          const pid = openConfigBtn.dataset.fdnOpenConfig || '';
          const cfgRowRaw = openConfigBtn.dataset.fdnConfigRow;
          let targetRow = (cfgRowRaw !== undefined && cfgRowRaw !== '') ? resolveRowObj(Number(cfgRowRaw)) : null;
          if (!targetRow && pid) {
            targetRow = (T.tableData?.rows || []).find(r => String(r.project_id || '') === pid) || null;
          }
          if (targetRow) {
            T.selectedCell = {
              sheet: T.activeSheet,
              row: targetRow.row,
              column: '杆塔号',
              tower: getTowerAnchor(targetRow),
              cell: targetRow.cells?.['杆塔号'] || {},
              ...(pid ? { project_id: pid } : {}),
            };
            T.activeEvIndex = 0;
            T._lastSplitSelSig = '';
            T.splitPdfMode = true;
            T.renderPane();
          } else {
            T.splitPdfMode = true;
            T.renderPane();
          }
          return;
        }
        const fdnJumpPdfBtn = e.target.closest?.('[data-fdn-jump-pdf-row]');
        if (fdnJumpPdfBtn) {
          e.stopPropagation();
          const rIdx = Number(fdnJumpPdfBtn.dataset.fdnJumpPdfRow);
          const rowObj = resolveRowObj(rIdx);
          if (rowObj) {
            T.selectedCell = {
              sheet: T.activeSheet,
              row: rowObj.row,
              column: '杆塔号',
              tower: getTowerAnchor(rowObj),
              cell: rowObj.cells?.['杆塔号'] || {},
              ...(rowObj.project_id ? { project_id: String(rowObj.project_id) } : {}),
            };
            T.activeEvIndex = 0;
            T._lastSplitSelSig = '';
            T.splitPdfMode = true;
            T.renderPane();
          }
          return;
        }
        const addTowerBtn = e.target.closest?.('[data-tw-add-tower]');
        if (addTowerBtn) {
          e.stopPropagation();
          const pid = addTowerBtn.dataset.twAddTower || '';
          if (pid) T.modifySheetRow('insert_row', null, { project_id: pid });
          return;
        }
        const onlyProjBtn = e.target.closest?.('[data-tw-only-proj]');
        if (onlyProjBtn) {
          e.stopPropagation();
          const pid = onlyProjBtn.dataset.twOnlyProj || '';
          if (pid) {
            T.setProjectFilter(String(T.activeProjectFilter || 'all') === pid ? 'all' : pid);
          }
          return;
        }
        const addCrossBtn = e.target.closest?.('[data-cross-add-row]');
        if (addCrossBtn) {
          e.stopPropagation();
          T.modifyCrossing(Number(addCrossBtn.dataset.crossAddRow), 'add');
          return;
        }
        const delCrossBtn = e.target.closest?.('[data-cross-del-row]');
        if (delCrossBtn) {
          e.stopPropagation();
          T.modifyCrossing(Number(delCrossBtn.dataset.crossDelRow), 'delete', Number(delCrossBtn.dataset.crossDelIdx));
          return;
        }
        const addSegBtn = e.target.closest?.('[data-add-seg-project]');
        if (addSegBtn) {
          e.stopPropagation();
          if (!addSegBtn.disabled) {
            T.modifySheetRow('insert_row', null, { mode: 'segment', project_id: addSegBtn.dataset.addSegProject || '' });
          }
          return;
        }
        const syncTerrainBtn = e.target.closest?.('[data-sync-terrain-project]');
        if (syncTerrainBtn) {
          e.stopPropagation();
          T.syncTerrainFromStringing(syncTerrainBtn.dataset.syncTerrainProject || '');
          return;
        }
        const adoptBtn = e.target.closest?.('[data-adopt-row]');
        if (adoptBtn) {
          e.stopPropagation();
          const adoptPid = adoptBtn.dataset.adoptProject || '';
          T.saveCellEdit(
            Number(adoptBtn.dataset.adoptRow),
            adoptBtn.dataset.adoptCol,
            adoptBtn.dataset.adoptVal,
            null,
            'confirm',
            adoptPid ? { project_id: adoptPid } : null
          );
          return;
        }
        const crossTd = e.target.closest?.('.tizi-table td[data-cross-row]');
        if (crossTd && !T.editingCellKey) {
          const r = Number(crossTd.dataset.crossRow);
          const ci = Number(crossTd.dataset.crossIdx);
          const col = crossTd.dataset.crossCol || '';
          const projectId = crossTd.dataset.projectId || '';
          const rowObj = resolveRowObj(r);
          T.selectedCell = {
            sheet: T.activeSheet,
            row: r,
            column: col,
            tower: getTowerAnchor(rowObj, `同塔跨越#${ci + 1}`),
            cell: rowObj?.cells?.[col],
            ...(projectId ? { project_id: projectId } : {}),
          };
          T.activeEvIndex = 0;
          T.updateSelectionUI();
          return;
        }
        const flibEmptySlotTd = e.target.closest?.('.tizi-table td[data-flib-empty-slot="1"]');
        if (flibEmptySlotTd && !T.editingCellKey) {
          const slotIdx = Number(flibEmptySlotTd.dataset.slotIdx);
          const col = flibEmptySlotTd.dataset.col || '';
          if (!Number.isNaN(slotIdx) && col) {
            T.selectedCell = {
              sheet: '基础库',
              row: slotIdx,
              column: col,
              tower: `空槽#${slotIdx + 1}`,
              cell: {},
              flib_empty_slot: true,
              slot_idx: slotIdx,
            };
            T.activeEvIndex = 0;
            T.updateSelectionUI();
            try { tableScrollEl.focus({ preventScroll: true }); } catch {}
          }
          return;
        }
        const td = e.target.closest?.('.tizi-table td[data-row], .tizi-form-field[data-row]');
        if (!td || T.editingCellKey) return;
        const r = Number(td.dataset.row), col = td.dataset.col;
        const terrainType = td.dataset.terrainType || '';
        const projectId = td.dataset.projectId || '';
        const genSlotRaw = td.dataset.genSlot;
        const hasGenSlot = genSlotRaw !== undefined && genSlotRaw !== '';
        const genSlot = hasGenSlot ? Number(genSlotRaw) : null;
        const monSlotRaw = td.dataset.monitorSlot;
        const hasMonSlot = monSlotRaw !== undefined && monSlotRaw !== '';
        const monSlot = hasMonSlot ? Number(monSlotRaw) : null;
        const rowObj = resolveRowObj(r);
        const anchorSuffix = terrainType
          || (hasMonSlot ? `在线监测#${monSlot + 1}` : (hasGenSlot ? (genSlot < 6 ? `发电车#${genSlot + 1}` : `柴油发电机#${genSlot - 5}`) : ''));
        T.selectedCell = {
          sheet: T.activeSheet,
          row: r,
          column: col,
          tower: getTowerAnchor(rowObj, anchorSuffix),
          cell: resolveCellObj(rowObj, r, col, terrainType, projectId, genSlot, monSlot),
          ...(terrainType ? { terrain_type: terrainType } : {}),
          ...(projectId ? { project_id: projectId } : {}),
          ...(hasGenSlot ? { gen_slot: genSlot, slot_idx: genSlot } : {}),
          ...(hasMonSlot ? { monitor_slot: monSlot, slot_idx: monSlot } : {}),
        };
        T.activeEvIndex = 0;
        T.updateSelectionUI();
        try { tableScrollEl.focus({ preventScroll: true }); } catch {}
      });
      tableScrollEl.addEventListener('paste', e => {
        if (typeof T.handleTablePaste === 'function') T.handleTablePaste(e);
      });
      tableScrollEl.addEventListener('dblclick', e => {
        if (T.isRunning()) return;
        if (e.target.closest?.('button')) return;
        const crossTd = e.target.closest?.('.tizi-table td[data-cross-row]');
        if (crossTd) {
          const r = Number(crossTd.dataset.crossRow);
          const ci = Number(crossTd.dataset.crossIdx);
          const col = crossTd.dataset.crossCol || '';
          if (Number.isNaN(r) || Number.isNaN(ci) || !col) return;
          T.editingCellKey = makeCrossingCellKey(r, ci, col);
          T.renderPane();
          const crossInp = paneEl.querySelector('.tizi-cross-edit');
          if (crossInp) { crossInp.focus(); if (typeof crossInp.select === 'function') crossInp.select(); }
          return;
        }
        const monSlotTd = e.target.closest?.('.tizi-table td[data-monitor-slot]');
        if (monSlotTd) {
          const r = Number(monSlotTd.dataset.row);
          const col = monSlotTd.dataset.col || '';
          const projectId = monSlotTd.dataset.projectId || '';
          const monSlot = Number(monSlotTd.dataset.monitorSlot);
          if (!col || Number.isNaN(r) || Number.isNaN(monSlot)) return;
          const rowObj = resolveRowObj(r);
          T.selectedCell = {
            sheet: T.activeSheet,
            row: r,
            column: col,
            tower: getTowerAnchor(rowObj, `在线监测#${monSlot + 1}`),
            cell: resolveCellObj(rowObj, r, col, '', projectId, null, monSlot),
            project_id: projectId,
            monitor_slot: monSlot,
            slot_idx: monSlot,
          };
          T.activeEvIndex = 0;
          T.editingCellKey = makeMonitorCellKey(projectId, r, col, monSlot);
          T.renderPane();
          const monInp = paneEl.querySelector('.tizi-mon-slot-edit');
          if (monInp) { monInp.focus(); if (typeof monInp.select === 'function') monInp.select(); }
          return;
        }
        const genSlotTd = e.target.closest?.('.tizi-table td[data-gen-slot]');
        if (genSlotTd) {
          const r = Number(genSlotTd.dataset.row);
          const col = genSlotTd.dataset.col || '';
          const projectId = genSlotTd.dataset.projectId || '';
          const genSlot = Number(genSlotTd.dataset.genSlot);
          if (!col || Number.isNaN(r) || Number.isNaN(genSlot)) return;
          const rowObj = resolveRowObj(r);
          const anchorSuffix = genSlot < 6 ? `发电车#${genSlot + 1}` : `柴油发电机#${genSlot - 5}`;
          T.selectedCell = {
            sheet: T.activeSheet,
            row: r,
            column: col,
            tower: getTowerAnchor(rowObj, anchorSuffix),
            cell: resolveCellObj(rowObj, r, col, '', projectId, genSlot, null),
            project_id: projectId,
            gen_slot: genSlot,
            slot_idx: genSlot,
          };
          T.activeEvIndex = 0;
          T.editingCellKey = makeGenCellKey(projectId, r, col, genSlot);
          T.renderPane();
          const genInp = paneEl.querySelector('.tizi-gen-slot-edit');
          if (genInp) { genInp.focus(); if (typeof genInp.select === 'function') genInp.select(); }
          return;
        }
        const emptySlotTd = e.target.closest?.('.tizi-table td[data-empty-slot="1"]');
        if (emptySlotTd) {
          const slotIdx = Number(emptySlotTd.dataset.slotIdx);
          const projectId = emptySlotTd.dataset.projectId || '';
          const col = emptySlotTd.dataset.col || '';
          if (!projectId || !col || Number.isNaN(slotIdx)) return;
          T.editingCellKey = makeEmptySlotKey(projectId, slotIdx, col);
          T.renderPane();
          const slotInp = paneEl.querySelector('.tizi-empty-slot-edit');
          if (slotInp) { slotInp.focus(); if (typeof slotInp.select === 'function') slotInp.select(); }
          return;
        }
        const flibEmptySlotTd = e.target.closest?.('.tizi-table td[data-flib-empty-slot="1"]');
        if (flibEmptySlotTd) {
          const slotIdx = Number(flibEmptySlotTd.dataset.slotIdx);
          const col = flibEmptySlotTd.dataset.col || '';
          if (!col || Number.isNaN(slotIdx)) return;
          T.editingCellKey = makeFlibEmptySlotKey(slotIdx, col);
          T.renderPane();
          const flibInp = paneEl.querySelector('.tizi-flib-empty-edit');
          if (flibInp) { flibInp.focus(); if (typeof flibInp.select === 'function') flibInp.select(); }
          return;
        }
        const td = e.target.closest?.('.tizi-table td[data-row], .tizi-form-field[data-row]');
        if (!td) return;
        if (td.dataset.virtualReadonly === '1') {
          if (typeof toast === 'function') toast('该列为关联派生/参考只读列，不可直接编辑');
          return;
        }
        const r = Number(td.dataset.row), col = td.dataset.col;
        const terrainType = td.dataset.terrainType || '';
        const projectId = td.dataset.projectId || '';
        const rowObj = resolveRowObj(r);
        T.selectedCell = {
          sheet: T.activeSheet,
          row: r,
          column: col,
          tower: getTowerAnchor(rowObj, terrainType),
          cell: resolveCellObj(rowObj, r, col, terrainType, projectId, null, null),
          ...(terrainType ? { terrain_type: terrainType } : {}),
          ...(projectId ? { project_id: projectId } : {}),
        };
        T.activeEvIndex = 0;
        T.editingCellKey = makeCellKey(r, col, terrainType);
        T.renderPane();
        const inp = paneEl.querySelector('.tizi-inline-edit:not(.tizi-empty-slot-edit):not(.tizi-flib-empty-edit):not(.tizi-gen-slot-edit):not(.tizi-mon-slot-edit):not(.tizi-cross-edit)');
        if (inp) { inp.focus(); if (typeof inp.select === 'function') inp.select(); }
      });
    }

    const monEditInput = paneEl.querySelector('.tizi-mon-slot-edit');
    if (monEditInput) {
      let handled = false;
      const isSelect = String(monEditInput.tagName || '').toLowerCase() === 'select';
      const initialVal = String(monEditInput.value ?? '');
      const rowIdx = Number(monEditInput.dataset.editRow);
      const col = monEditInput.dataset.editCol || '';
      const projectId = monEditInput.dataset.editProjectId || '';
      const slotIdx = Number(monEditInput.dataset.editMonSlot);
      const commitMonSlot = () => {
        if (handled) return;
        handled = true;
        T.saveMonitorSlotEdit(rowIdx, col, monEditInput.value, projectId, slotIdx, 'edit');
      };
      monEditInput.onclick = e => e.stopPropagation();
      if (isSelect) {
        monEditInput.onchange = () => commitMonSlot();
      }
      monEditInput.onkeydown = e => {
        if (e.key === 'Enter') {
          e.preventDefault();
          commitMonSlot();
        } else if (e.key === 'Escape') {
          e.preventDefault();
          handled = true;
          T.editingCellKey = '';
          T.renderPane();
        }
      };
      monEditInput.onblur = () => {
        if (handled) return;
        if (!isSelect && String(monEditInput.value ?? '') !== initialVal) {
          commitMonSlot();
        } else {
          handled = true;
          T.editingCellKey = '';
          T.renderPane();
        }
      };
    }

    const crossEditInput = paneEl.querySelector('.tizi-cross-edit');
    if (crossEditInput) {
      let handled = false;
      const isSelect = String(crossEditInput.tagName || '').toLowerCase() === 'select';
      const initialVal = String(crossEditInput.value ?? '');
      const rowIdx = Number(crossEditInput.dataset.crossEditRow);
      const crossIdx = Number(crossEditInput.dataset.crossEditIdx);
      const col = crossEditInput.dataset.crossEditCol || '';
      const commitCross = () => {
        if (handled) return;
        handled = true;
        T.modifyCrossing(rowIdx, 'edit', crossIdx, { [col]: crossEditInput.value });
      };
      crossEditInput.onclick = e => e.stopPropagation();
      if (isSelect) {
        crossEditInput.onchange = () => commitCross();
      }
      crossEditInput.onkeydown = e => {
        if (e.key === 'Enter') {
          e.preventDefault();
          commitCross();
        } else if (e.key === 'Escape') {
          e.preventDefault();
          handled = true;
          T.editingCellKey = '';
          T.renderPane();
        }
      };
      crossEditInput.onblur = () => {
        if (handled) return;
        if (!isSelect && String(crossEditInput.value ?? '') !== initialVal) {
          commitCross();
        } else {
          handled = true;
          T.editingCellKey = '';
          T.renderPane();
        }
      };
    }

    const genEditInput = paneEl.querySelector('.tizi-gen-slot-edit');
    if (genEditInput) {
      let handled = false;
      const initialVal = String(genEditInput.value ?? '');
      const rowIdx = Number(genEditInput.dataset.editRow);
      const col = genEditInput.dataset.editCol || '';
      const projectId = genEditInput.dataset.editProjectId || '';
      const slotIdx = Number(genEditInput.dataset.editGenSlot);
      const commitGenSlot = () => {
        if (handled) return;
        handled = true;
        T.saveGenSlotEdit(rowIdx, col, genEditInput.value, projectId, slotIdx, 'edit');
      };
      genEditInput.onclick = e => e.stopPropagation();
      genEditInput.onkeydown = e => {
        if (e.key === 'Enter') {
          e.preventDefault();
          commitGenSlot();
        } else if (e.key === 'Escape') {
          e.preventDefault();
          handled = true;
          T.editingCellKey = '';
          T.renderPane();
        }
      };
      genEditInput.onblur = () => {
        if (handled) return;
        if (String(genEditInput.value ?? '') !== initialVal) {
          commitGenSlot();
        } else {
          handled = true;
          T.editingCellKey = '';
          T.renderPane();
        }
      };
    }

    const slotEditInput = paneEl.querySelector('.tizi-empty-slot-edit');
    if (slotEditInput) {
      let handled = false;
      const slotIdx = Number(slotEditInput.dataset.slotIdx);
      const projectId = slotEditInput.dataset.projectId || '';
      const col = slotEditInput.dataset.editCol || '';
      const commitSlot = () => {
        if (handled) return;
        handled = true;
        const val = String(slotEditInput.value ?? '').trim();
        if (!val) {
          T.editingCellKey = '';
          T.renderPane();
          return;
        }
        if (typeof T.materializeBasicSlot === 'function') {
          T.materializeBasicSlot(projectId, slotIdx, col, val);
        } else {
          T.editingCellKey = '';
          T.renderPane();
        }
      };
      slotEditInput.onclick = e => e.stopPropagation();
      slotEditInput.onkeydown = e => {
        if (e.key === 'Enter') {
          e.preventDefault();
          commitSlot();
        } else if (e.key === 'Escape') {
          e.preventDefault();
          handled = true;
          T.editingCellKey = '';
          T.renderPane();
        }
      };
      slotEditInput.onblur = () => {
        commitSlot();
      };
    }

    const flibSlotInput = paneEl.querySelector('.tizi-flib-empty-edit');
    if (flibSlotInput) {
      let handled = false;
      const isSelect = String(flibSlotInput.tagName || '').toLowerCase() === 'select';
      const slotIdx = Number(flibSlotInput.dataset.slotIdx);
      const col = flibSlotInput.dataset.editCol || '';
      const commitFlibSlot = () => {
        if (handled) return;
        handled = true;
        const val = String(flibSlotInput.value ?? '').trim();
        if (!val) {
          T.editingCellKey = '';
          T.flibPrefillModel = '';
          T.renderPane();
          return;
        }
        if (typeof T.materializeFoundationLibSlot === 'function') {
          T.materializeFoundationLibSlot(slotIdx, col, val);
        } else {
          T.editingCellKey = '';
          T.flibPrefillModel = '';
          T.renderPane();
        }
      };
      flibSlotInput.onclick = e => e.stopPropagation();
      if (isSelect) {
        flibSlotInput.onchange = () => commitFlibSlot();
      }
      flibSlotInput.onkeydown = e => {
        if (e.key === 'Enter') {
          e.preventDefault();
          commitFlibSlot();
        } else if (e.key === 'Escape') {
          e.preventDefault();
          handled = true;
          T.editingCellKey = '';
          T.flibPrefillModel = '';
          T.renderPane();
        }
      };
      flibSlotInput.onblur = () => {
        if (!handled) {
          if (!isSelect && String(flibSlotInput.value ?? '').trim()) {
            commitFlibSlot();
          } else {
            handled = true;
            T.editingCellKey = '';
            T.flibPrefillModel = '';
            T.renderPane();
          }
        }
      };
    }

    const editInput = paneEl.querySelector('.tizi-inline-edit:not(.tizi-empty-slot-edit):not(.tizi-flib-empty-edit):not(.tizi-gen-slot-edit):not(.tizi-mon-slot-edit):not(.tizi-cross-edit)');
    if (editInput) {
      let handled = false;
      const isSelect = String(editInput.tagName || '').toLowerCase() === 'select';
      const initialVal = String(editInput.value ?? '');
      const r = Number(editInput.dataset.editRow), col = editInput.dataset.editCol;
      const terrainType = editInput.dataset.editTerrainType || '';
      const projectId = editInput.dataset.editProjectId || '';
      const commitNormal = () => {
        if (handled) return;
        handled = true;
        T.saveCellEdit(r, col, editInput.value, null, 'edit', {
          ...(terrainType ? { terrain_type: terrainType } : {}),
          ...(projectId ? { project_id: projectId } : {}),
        });
      };
      editInput.onclick = e => e.stopPropagation();
      if (isSelect) {
        editInput.onchange = () => commitNormal();
      }
      editInput.onkeydown = e => {
        if (e.key === 'Enter') {
          e.preventDefault();
          commitNormal();
        } else if (e.key === 'Escape') {
          e.preventDefault();
          handled = true;
          T.editingCellKey = '';
          T.renderPane();
        }
      };
      editInput.onblur = () => {
        if (handled) return;
        if (!isSelect && String(editInput.value ?? '') !== initialVal) {
          commitNormal();
        } else {
          handled = true;
          T.editingCellKey = '';
          T.renderPane();
        }
      };
    }

    if (typeof T.bindEvidenceEvents === 'function') T.bindEvidenceEvents(paneEl);
    if (typeof T.bindLlmCardEvents === 'function') T.bindLlmCardEvents(paneEl);

    paneEl.querySelectorAll('[data-jump-row]').forEach(b => {
      b.onclick = () => {
        const sheet = b.dataset.jumpSheet || '杆塔明细表';
        const r = Number(b.dataset.jumpRow), col = b.dataset.jumpCol;
        T.jumpToSheetCell(sheet, r, col, false);
      };
    });
    paneEl.querySelectorAll('[data-open-pdf]').forEach(b => {
      b.onclick = () => T.openDrawingDialog(false, b.dataset.openPdf);
    });
    paneEl.querySelectorAll('[data-rev-undo-row]').forEach(b => {
      b.onclick = () => T.revertEdits(Number(b.dataset.revUndoRow), b.dataset.revUndoCol, b.dataset.revUndoSheet || null);
    });
  }

  function injectTowerChunkSlice(paneEl, slice, renderEntry) {
    if (!paneEl || !slice.length) return;
    const byPid = new Map();
    for (const entry of slice) {
      const pid = entry.g.pid;
      if (!byPid.has(pid)) byPid.set(pid, []);
      byPid.get(pid).push(renderEntry(entry));
    }
    for (const [pid, htmlParts] of byPid.entries()) {
      const tbody = paneEl.querySelector(`tbody.tizi-tw-proj-block[data-project-id="${cssEscapeSafe(pid)}"]`);
      if (!tbody) continue;
      const subTr = tbody.querySelector('tr.tizi-tw-proj-sub');
      const chunkHtml = htmlParts.join('');
      if (subTr) subTr.insertAdjacentHTML('beforebegin', chunkHtml);
      else tbody.insertAdjacentHTML('beforeend', chunkHtml);
    }
  }

  T.flushDeferredTableChunks = function () {
    const def = T._deferredTableRender;
    const paneEl = T.paneEl;
    if (!def || !paneEl) return;
    T._tableChunkToken = (T._tableChunkToken || 0) + 1;
    if (def.kind === 'tower' || def.kind === 'fdn_detail' || def.kind === 'aux_grouped') {
      const rem = def.entries.slice(def.cursor || 0);
      def.cursor = def.entries.length;
      injectTowerChunkSlice(paneEl, rem, def.renderEntry);
    } else if (def.rows) {
      const tbody = paneEl.querySelector('#tiziMainTbody');
      const rem = def.rows.slice(def.cursor || 0);
      def.cursor = def.rows.length;
      if (tbody && rem.length) tbody.insertAdjacentHTML('beforeend', rem.map(def.renderRow).join(''));
    }
    T._deferredTableRender = null;
  };

  T.renderPane = function () {
    const paneEl = T.paneEl;
    if (!paneEl || view !== 'drawing') return;
    if (T.editingCellKey && document.activeElement?.classList?.contains('tizi-inline-edit')) return;
    const prevScroll = paneEl.querySelector('.tizi-table-scroll');
    const savedTop = prevScroll ? prevScroll.scrollTop : 0;
    const savedLeft = prevScroll ? prevScroll.scrollLeft : 0;
    const prevDrawerBody = paneEl.querySelector('#tiziAiDrawerBody');
    const savedDrawerTop = prevDrawerBody ? prevDrawerBody.scrollTop : 0;
    const savedPaneTop = paneEl.scrollTop;

    T._tableChunkToken = (T._tableChunkToken || 0) + 1;
    const myToken = T._tableChunkToken;
    T._deferredTableRender = null;
    T._selectedDomEl = null;

    if (T.activeTab === 'discover') paneEl.innerHTML = discoverHTML();
    else if (T.activeTab === 'table') {
      const notice = T.isRunning() ? '<div class="tizi-sc-preview">过程预览 · 尚未完成校验 · 只读</div>' : '';
      paneEl.innerHTML = notice + tableHTML();
    }
    else paneEl.innerHTML = deliveryHTML();

    // 若当前处于行内编辑且被编辑行落在延迟分片中，立即可见并绑定事件
    if (T.activeTab === 'table' && T.editingCellKey && T._deferredTableRender && !paneEl.querySelector('.tizi-inline-edit')) {
      T.flushDeferredTableChunks();
    }

    bindPaneEvents();

    // 大表分帧渐进追加剩余行（每帧 60 行，自动取消过期渲染令牌）
    if (T.activeTab === 'table' && T._deferredTableRender && typeof requestAnimationFrame === 'function') {
      const def = T._deferredTableRender;
      const CHUNK = 60;
      if (def.kind === 'tower' || def.kind === 'fdn_detail' || def.kind === 'aux_grouped') {
        const pump = () => {
          if (T._tableChunkToken !== myToken || T._deferredTableRender !== def || !paneEl.isConnected) return;
          const start = def.cursor || 0;
          const slice = def.entries.slice(start, start + CHUNK);
          if (!slice.length) { T._deferredTableRender = null; return; }
          injectTowerChunkSlice(paneEl, slice, def.renderEntry);
          def.cursor = start + slice.length;
          if (def.cursor < def.entries.length) requestAnimationFrame(pump);
          else T._deferredTableRender = null;
        };
        requestAnimationFrame(pump);
      } else {
        const tbody = paneEl.querySelector('#tiziMainTbody');
        const pump = () => {
          if (T._tableChunkToken !== myToken || T._deferredTableRender !== def || !tbody || !tbody.isConnected) return;
          const start = def.cursor || 0;
          const slice = def.rows.slice(start, start + CHUNK);
          if (!slice.length) { T._deferredTableRender = null; return; }
          tbody.insertAdjacentHTML('beforeend', slice.map(def.renderRow).join(''));
          def.cursor = start + slice.length;
          if (def.cursor < def.rows.length) requestAnimationFrame(pump);
          else T._deferredTableRender = null;
        };
        requestAnimationFrame(pump);
      }
    }

    const nextScroll = paneEl.querySelector('.tizi-table-scroll');
    if (nextScroll && T.activeTab === 'table') {
      nextScroll.scrollTop = savedTop;
      nextScroll.scrollLeft = savedLeft;
    }
    const nextDrawerBody = paneEl.querySelector('#tiziAiDrawerBody');
    if (nextDrawerBody && T.activeTab === 'table') {
      nextDrawerBody.scrollTop = savedDrawerTop;
    }
    paneEl.scrollTop = savedPaneTop;
  };
  T._buildTableHTML = tableHTML;
  T._buildDeliveryHTML = deliveryHTML;
  T._sheetBarHTML = sheetBarHTML;
})();
