// 图纸识别与提资工作台 · 模块入口、状态总线与平台钩子（PowerCostingAI）
// 默认仅展开中间对话栏（togglePanel(false)），由对话驱动工作空间绑定、流式解析、内联审核与双轨输出；
// 右侧结果画布作为纯 Inspector 按需滑出。
(function () {
  const STEP_META = [
    { id: 'discover', name: '目录探查' },
    { id: 'carrier', name: '载体判定' },
    { id: 'parse', name: '表格解析' },
    { id: 'mapping', name: '字段映射' },
    { id: 'rules', name: '规则补全' },
    { id: 'validate', name: '双源校验' },
  ];
  const METHOD_CN = {
    extract: '图纸直取', derive: '规则推导', lookup: '查表',
    interval: '区间插值', constant: '统一赋值', manual: '人工修订', drawing_select: '图纸框选',
    multi_join_lookup: '多源关联查表', cross_doc_extract: '跨册提取',
    std_lib_lookup: '标准基础库', price_ref: '价格库参考（待核）', rollup: '分项汇总',
    vlm_visual_read: '视觉高清重读（AI待核）', vlm_learned: '跨院视觉学习（AI待核）',
    llm_semantic: '大模型语义提取（AI待核）', llm_classify: '大模型语义归类（AI待核）', llm_page_extract: '大模型异形页提取（AI待核）',
    ocr_local: '本机离线OCR（待核）', ocr_extract: '图像OCR识别（待核）',
    template_slot: '母版原位槽位',
    ai_chat_rule: 'AI对话规则修改', ai_chat_extract: 'AI按规则重提取',
  };
  const CORE_SHEETS = ['基本信息', '杆塔明细表', '基础库', '基础明细表'];
  const AUX_SHEETS = ['串型汇总表', '勘测信息一览表', '结构设备材料表', '电气设备材料表', '光缆设备材料表'];
  const AI_PENDING_RAW_SET = new Set(['ai_pending', 'vlm_pending', 'llm_pending', 'ocr_pending', 'vlm_verified', 'llm_verified']);
  const AI_METHODS_SET = new Set(['vlm_visual_read', 'vlm_learned', 'llm_semantic', 'llm_classify', 'llm_page_extract', 'ocr_local', 'ocr_extract']);
  const KIND_CN = { table: '表格', drawing: '图纸（矢量）', doc: '文档', scan: '扫描件', other: '其它' };
  const MAP_STATE_CN = {
    auto: ['自动·待确认', 'warn'],
    unmapped: ['未配对', 'bad'],
    manual: ['人工改配', 'good'],
    confirmed: ['已确认', 'good'],
    derived: ['派生（只读）', 'basic'],
    rule: ['规则（只读）', 'basic'],
    excluded: ['已排除', ''],
  };
  const STREAM_SHEETS_ORDER = [
    { name: '基本信息', short: '基本信息', stage: 'workbook_basic', tier: 'core' },
    { name: '杆塔明细表', short: '杆塔明细', stage: 'workbook_tower_mat', tier: 'core' },
    { name: '基础库', short: '基础库', stage: 'workbook_str_fdn', tier: 'core' },
    { name: '基础明细表', short: '基础明细', stage: 'workbook_str_fdn', tier: 'core' },
    { name: '串型汇总表', short: '串型汇总', stage: 'workbook_str_fdn', tier: 'aux' },
    { name: '勘测信息一览表', short: '勘测一览', stage: 'workbook_str_fdn', tier: 'aux' },
    { name: '结构设备材料表', short: '结构材料', stage: 'workbook_tower_mat', tier: 'aux' },
    { name: '电气设备材料表', short: '电气材料', stage: 'workbook_tower_mat', tier: 'aux' },
    { name: '光缆设备材料表', short: '光缆材料', stage: 'workbook_tower_mat', tier: 'aux' },
  ];

  function freshStreamState() {
    return {
      runId: '',
      status: 'idle',            // idle | running | paused_hitl | ready | error
      lastResponseAt: 0,
      disconnected: false,
      interrupt: null,
      progress: {},
      error: '',
      startedAtMs: 0,
      elapsedMs: 0,
      lastSeq: 0,
      isFull: true,
      totalPages: 0,
      steps: [],
      activities: [],
      sheets: {},
      workbookSummary: null,
      traceCollapsed: false,
      userToggledStages: {},
      userScrolledAway: false,
    };
  }

  const escHtml = v => typeof esc === 'function'
    ? esc(v)
    : String(v ?? '').replace(/[&<>"']/g, m => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));

  function normalizeCellStatus(cell) {
    if (!cell || typeof cell !== 'object') return 'empty';
    const st = String(cell.status || '').trim();
    const rawSt = String(cell.raw_status || cell.prov_status || '').trim();
    if (st === 'conflict' || rawSt === 'conflict') return 'conflict';
    if (st === 'manual' || st === 'drawing') return st;
    if (st === 'ai_pending' || (!cell.revised && AI_PENDING_RAW_SET.has(rawSt))) return 'ai_pending';
    if (!cell.revised && (st === 'extract' || st === 'rule') && AI_METHODS_SET.has(cell.method) && rawSt !== 'confirmed') {
      return 'ai_pending';
    }
    if (st === 'pending' || rawSt === 'pending' || cell.flag === 'pending') return 'pending';
    if (cell.value === null || cell.value === undefined || cell.value === '') return 'empty';
    return st || 'extract';
  }

  function isPendingLike(st) {
    return st === 'pending' || st === 'ai_pending' || st === 'conflict';
  }

  function isBlankValue(v) {
    return v === null || v === undefined || v === '';
  }

  const TOWER_ANGLE_COL = '线路转角度数（耐张），直线塔不填';

  function isAlwaysDefaultsSheet(sheetName) {
    return CORE_SHEETS.includes(sheetName) || AUX_SHEETS.includes(sheetName);
  }

  function isStraightTowerRow(rowObj) {
    if (!rowObj || typeof rowObj !== 'object') return false;
    if (rowObj.is_straight_tower === true || rowObj.tower_kind === 'straight') return true;
    if (rowObj.is_straight_tower === false) return false;
    const eCell = rowObj.cells?.[TOWER_ANGLE_COL];
    if (eCell && !isBlankValue(eCell.value)) return false;
    const eNote = String(eCell?.note || '');
    if (eNote.includes('直线塔')) return true;
    const model = String(rowObj.cells?.['杆塔型号']?.value || '').trim().toUpperCase();
    if (!model) return false;
    if (/直线|悬垂/.test(model) && !/转角|耐张|终端/.test(model)) return true;
    if (/(?:^|[-_/\s])(?:[SDGF]?J|NJ?|ZJ|转角|耐张|终端)/.test(model)) return false;
    return /(?:^|[-_/\s])S?Z(?!J)[A-Z]?\d*/.test(model);
  }

  function isVirtualColMeta(c) {
    if (!c) return false;
    return Boolean(c.virtual === true || c.col_idx === null || String(c.label || c.key || '').includes('参考'));
  }

  function cellMatchesSheetFilter(cell, flt, colMeta, rowObj = null) {
    if (!cell || typeof cell !== 'object') return false;
    if (!flt || flt === 'all') return true;
    const st = normalizeCellStatus(cell);
    if (flt === 'conflict') return st === 'conflict';
    if (flt === 'ai_pending') return st === 'ai_pending';
    if (flt === 'pending') return st === 'pending' || st === 'ai_pending';
    if (flt === 'blank') {
      if (isVirtualColMeta(colMeta)) return false;
      if (colMeta?.key === TOWER_ANGLE_COL && rowObj && isStraightTowerRow(rowObj)) return false;
      return st === 'empty' || isBlankValue(cell.value);
    }
    if (flt === 'revised') return Boolean(cell.revised);
    if (flt === 'drawing') return st === 'drawing' || cell.method === 'drawing_select';
    return true;
  }

  /**
   * 3 态对账归类（与中栏/右栏口径一致）：
   * - 'pass'   : 通过 (ok === true，且非按规范免提)
   * - 'info'   : 按规范免提 / 已核放行 / 无基准 (skipped_manual_lib / acknowledged_incomplete / missing_baseline / 非阻断已核)
   * - 'action' : 超差待处理 (未通过且非已核放行/无基准/免提)
   */
  function classifyCheckState(c) {
    if (!c || typeof c !== 'object') return 'info';
    const kind = String(c.kind || '').trim().toLowerCase();
    if (kind === 'skipped_manual_lib') return 'info';
    if (c.ok) return 'pass';
    if (kind === 'acknowledged_incomplete' || kind === 'missing_baseline' || c.required_for_export === false) {
      return 'info';
    }
    return 'action';
  }

  function summarizeChecks(checks) {
    const list = Array.isArray(checks) ? checks : [];
    let pass = 0, action = 0, info = 0;
    for (const c of list) {
      const st = classifyCheckState(c);
      if (st === 'pass') pass += 1;
      else if (st === 'action') action += 1;
      else info += 1;
    }
    return { pass, action, info, total: list.length };
  }

  function ensureLinkFlashStyle() {
    if (typeof document === 'undefined' || document.getElementById('tiziLinkFlashStyle')) return;
    const st = document.createElement('style');
    st.id = 'tiziLinkFlashStyle';
    st.textContent = [
      '@keyframes tiziLinkFlash{0%{background-color:#fff2bd;box-shadow:inset 0 0 0 2px #d48c1c}65%{background-color:#fff8dc;box-shadow:inset 0 0 0 2px #e5ad42}100%{background-color:transparent;box-shadow:none}}',
      '.tizi-link-flash{animation:tiziLinkFlash 2.2s ease-out !important}',
      '.tizi-table.flt-blank td.tizi-st-empty{background:#fffaf0;box-shadow:inset 0 0 0 1px #e8cc8c;color:#8c5a0a !important}',
    ].join('\n');
    document.head.appendChild(st);
  }

  function flashDomElement(el) {
    if (!el || !el.classList) return;
    ensureLinkFlashStyle();
    el.classList.remove('tizi-link-flash');
    void el.offsetWidth;
    el.classList.add('tizi-link-flash');
    clearTimeout(el._tiziFlashTimer);
    el._tiziFlashTimer = setTimeout(() => {
      el.classList.remove('tizi-link-flash');
    }, 2300);
  }

  // ---------- WorkBuddy 风格可折叠技能 / MCP / 引擎执行轨迹渲染器 ----------
  const WB_CAT_META = {
    skill:     { tag: 'SKILL',  label: '技能', cls: 'is-skill' },
    mcp:       { tag: 'MCP',    label: 'MCP',  cls: 'is-mcp' },
    engine:    { tag: 'ENGINE', label: '引擎', cls: 'is-engine' },
    guardrail: { tag: 'GUARD',  label: '护栏', cls: 'is-guard' },
  };

  function wbCatMeta(cat) {
    return WB_CAT_META[String(cat || '').toLowerCase()] || WB_CAT_META.engine;
  }

  function wbStatusBadge(status) {
    const s = String(status || 'done').toLowerCase();
    if (s === 'running') return '<span class="tizi-wb-st is-running">执行中…</span>';
    if (s === 'degraded') return '<span class="tizi-wb-st is-degraded">⚡ 降级</span>';
    if (s === 'blocked') return '<span class="tizi-wb-st is-blocked">⊘ 拦截</span>';
    if (['miss', 'no_hit', 'unmatched', 'skipped', 'not_called', 'reference', 'candidate', 'loaded'].includes(s)) {
      const label = { miss: '未命中', no_hit: '未命中', unmatched: '未命中', skipped: '已跳过', not_called: '未调用', reference: '仅供参考', candidate: '已产生候选', loaded: '已加载' };
      return `<span class="tizi-wb-st">${label[s]}</span>`;
    }
    if (s === 'error' || s === 'failed') return '<span class="tizi-wb-st is-error">✕ 异常</span>';
    return '<span class="tizi-wb-st is-done">✓</span>';
  }

  function summarizeWorkBuddyCounts(items) {
    const counts = { engine: 0, skill: 0, mcp: 0, guardrail: 0 };
    (Array.isArray(items) ? items : []).forEach(it => {
      const k = String(it?.category || 'engine').toLowerCase();
      if (counts[k] !== undefined) counts[k] += 1;
    });
    return counts;
  }

  function renderWorkBuddyCountPills(items, compact = false) {
    const c = summarizeWorkBuddyCounts(items);
    const parts = [];
    if (c.engine > 0) parts.push(`<span class="tizi-wb-pill is-engine${compact ? ' compact' : ''}">引擎 ${c.engine}</span>`);
    if (c.skill > 0) parts.push(`<span class="tizi-wb-pill is-skill${compact ? ' compact' : ''}">技能 ${c.skill}</span>`);
    if (c.mcp > 0) parts.push(`<span class="tizi-wb-pill is-mcp${compact ? ' compact' : ''}">MCP ${c.mcp}</span>`);
    if (c.guardrail > 0) parts.push(`<span class="tizi-wb-pill is-guard${compact ? ' compact' : ''}">护栏 ${c.guardrail}</span>`);
    return parts.join('');
  }

  function renderWorkBuddyTraceItems(items) {
    const list = Array.isArray(items) ? items : [];
    if (!list.length) return '';
    return `<div class="tizi-wb-list">${list.map(it => {
      const m = wbCatMeta(it.category);
      const dur = Number(it.duration_ms || 0);
      const durTxt = dur > 0 ? (dur >= 1000 ? `${(dur / 1000).toFixed(2)}s` : `${dur}ms`) : '';
      const targetTxt = String(it.target || '').trim();
      const summaryTxt = String(it.summary || '').trim();
      const serverTxt = String(it.server || '').trim();
      const resultTxt = String(it.result || '').trim();
      const sourceTxt = String(it.source || '').trim();
      const argsObj = it.args;
      let argsTxt = '';
      if (argsObj && typeof argsObj === 'object' && Object.keys(argsObj).length) {
        try { argsTxt = JSON.stringify(argsObj, null, 0); } catch {}
      } else if (typeof argsObj === 'string' && argsObj.trim()) {
        argsTxt = argsObj.trim();
      }
      const extTab = m.cls === 'is-skill' ? 'skills' : (m.cls === 'is-mcp' ? 'mcp' : 'engines');
      const hasDetail = Boolean(serverTxt || argsTxt || resultTxt || sourceTxt);
      if (!hasDetail) {
        return `<div class="tizi-wb-row tizi-wb-row-static">
          <div class="tizi-wb-row-head">
            <span class="tizi-wb-badge ${m.cls}">${m.tag}</span>
            <span class="tizi-wb-title">${escHtml(it.title || targetTxt || m.label)}</span>
            ${targetTxt ? `<code class="tizi-wb-code">${escHtml(targetTxt)}</code>` : ''}
            <span class="tizi-wb-spacer"></span>
            ${durTxt ? `<span class="tizi-wb-dur">${escHtml(durTxt)}</span>` : ''}
            ${wbStatusBadge(it.status)}
          </div>
          ${summaryTxt ? `<div class="tizi-wb-row-sum">${escHtml(summaryTxt)}</div>` : ''}
        </div>`;
      }
      return `<details class="tizi-wb-row">
        <summary class="tizi-wb-row-trigger">
          <div class="tizi-wb-row-head">
            <span class="tizi-wb-caret" aria-hidden="true">▸</span>
            <span class="tizi-wb-badge ${m.cls}">${m.tag}</span>
            <span class="tizi-wb-title">${escHtml(it.title || targetTxt || m.label)}</span>
            ${targetTxt ? `<code class="tizi-wb-code">${escHtml(targetTxt)}</code>` : ''}
            <span class="tizi-wb-spacer"></span>
            ${durTxt ? `<span class="tizi-wb-dur">${escHtml(durTxt)}</span>` : ''}
            ${wbStatusBadge(it.status)}
          </div>
          ${summaryTxt ? `<div class="tizi-wb-row-sum">${escHtml(summaryTxt)}</div>` : ''}
        </summary>
        <div class="tizi-wb-detail">
          ${serverTxt ? `<div class="tizi-wb-kv"><span>执行组件</span><code>${escHtml(serverTxt)}</code></div>` : ''}
          ${argsTxt ? `<div class="tizi-wb-kv"><span>调用参数</span><code class="tizi-wb-mono">${escHtml(argsTxt)}</code></div>` : ''}
          ${resultTxt ? `<div class="tizi-wb-kv"><span>输出结论</span><div>${escHtml(resultTxt)}</div></div>` : ''}
          ${sourceTxt ? `<div class="tizi-wb-kv"><span>权威出处</span><code class="tizi-wb-src">${escHtml(sourceTxt)}</code></div>` : ''}
          <div class="tizi-wb-detail-foot">
            <button type="button" class="tizi-wb-link" data-tizi-open-ext="${extTab}">在「技能开发与管理」中查看配置 →</button>
          </div>
        </div>
      </details>`;
    }).join('')}</div>`;
  }

  function renderWorkBuddyChatTrace(items) {
    const list = Array.isArray(items) ? items.filter(Boolean) : [];
    if (!list.length) return '';
    const totalMs = list.reduce((acc, it) => acc + Math.max(0, Number(it.duration_ms || 0)), 0);
    const durTxt = totalMs > 0 ? (totalMs >= 1000 ? `${(totalMs / 1000).toFixed(2)}s` : `${totalMs}ms`) : '';
    const previewChips = list.slice(0, 3).map(it => {
      const m = wbCatMeta(it.category);
      const shortTarget = String(it.target || it.title || '').slice(0, 26);
      return `<span class="tizi-wb-chip ${m.cls}"><b>${m.tag}</b> ${escHtml(shortTarget)}</span>`;
    }).join('');
    const moreChip = list.length > 3 ? `<span class="tizi-wb-chip is-more">+${list.length - 3}</span>` : '';
    return `<details class="tizi-wb-chat-box">
      <summary class="tizi-wb-chat-head">
        <span class="tizi-wb-caret" aria-hidden="true">▸</span>
        <span class="tizi-wb-chat-label">执行轨迹</span>
        <span class="tizi-wb-chat-chips">${previewChips}${moreChip}</span>
        <span class="tizi-wb-spacer"></span>
        ${durTxt ? `<span class="tizi-wb-dur">${escHtml(durTxt)}</span>` : ''}
        <span class="tizi-wb-chat-toggle">展开详情</span>
      </summary>
      <div class="tizi-wb-chat-body">${renderWorkBuddyTraceItems(list)}</div>
    </details>`;
  }

  const T = window.__TIZI__ = {
    STEP_META,
    METHOD_CN,
    KIND_CN,
    MAP_STATE_CN,
    summarizeWorkBuddyCounts,
    renderWorkBuddyCountPills,
    renderWorkBuddyTraceItems,
    renderWorkBuddyChatTrace,
    CORE_SHEETS,
    AUX_SHEETS,
    STREAM_SHEETS_ORDER,
    TABLE_LIMIT: 250,
    TOWER_TABLE_LIMIT: 250,
    MATERIAL_TABLE_LIMIT: 500,
    OTHER_TABLE_LIMIT: 100,
    TOWER_ANGLE_COL,
    isAlwaysDefaultsSheet,
    isStraightTowerRow,
    towerCollapsedProjects: {},
    fdnCollapsedProjects: {},
    auxCollapsedProjects: {},
    flibPrefillModel: '',
    escHtml,
    freshStreamState,
    normalizeCellStatus,
    isPendingLike,
    cellMatchesSheetFilter,
    classifyCheckState,
    summarizeChecks,

    wbEl: null,
    paneEl: null,
    tabBarEl: null,
    streamHostEl: null,

    activeTab: 'discover',        // discover | table | delivery
    activeSheet: '杆塔明细表',
    showDefaults: false,
    collapseEmptyDefaultCols: false,
    splitPdfMode: false,
    splitFocusCrop: true,
    focusWideMode: false,
    splitPdfRatio: 44,
    activeEvIndex: 0,
    tabChosenByUser: false,
    statusData: null,
    tableData: null,
    tableFilter: 'all',
    activeProjectFilter: 'all',
    matCategoryFilter: 'all',
    matUnitWtAnomalyOnly: false,
    tableSearch: '',
    tablePage: 0,
    tableExpanded: false,
    selectedCell: null,
    editingCellKey: '',
    lastSessionId: '',
    _sessionId: '',
    initialViewSynced: false,
    pollTimer: null,
    wasRunning: false,
    folderInputDraft: '',

    streamState: freshStreamState(),
    streamES: null,
    streamClockTimer: null,
    streamRafId: 0,
    hitlSubmitting: false,
    hitlPromoteMem: false,
    hitlFilter: 'all',           // all | P0 | P1 | P2
    hitlPage: 0,
    HITL_PAGE_SIZE: 15,
    fullReviewQueue: null,
    exportSplitByProject: true,  // Q01: 默认按独立单项工程“一线一表”分卷导出
    exportIncludeAuxSheets: true, // 审核与导出使用同一九表范围
    approvingExport: false,
    seedingFlib: false,
    parsingFlibDetails: false,
    recalcSurveyLandBusy: false,
    syncSurveyForestVBusy: false,
    applyingUnassignedStructSplit: false,
    lastSplitExportSuggestions: [],
    batchConfirmingCol: false,
    batchPasting: false,
    metaSectionOpen: { terrain: false, generator: false, monitor: false },
    proposalSubmitting: false,
    proposalPromoteRule: false,
    proposalSelectedMap: {},
    aiBarOpen: false,
    aiBarScope: 'cell',          // cell | column | filtered | sheet
    aiBarTargetCol: '',
    aiBarDraft: '',
    aiBarLoading: false,
    aiBarMsg: '',
    aiBarDiffExpanded: false,
    aiPresetOpen: false,
    aiDrawerHistory: [],         // 抽屉内多轮对话与操作回执记录
    aiDrawerDismissedPropId: '', // 用户手动收起某提案时不强制重弹
    aiDrawerWidth: (() => {
      try {
        const v = Number(localStorage.getItem('tizi_ai_drawer_w'));
        return (Number.isFinite(v) && v >= 280 && v <= 680) ? v : 348;
      } catch { return 348; }
    })(),
    dismissedBatchId: '',

    mapData: null,
    mapFilter: 'all',
    mapSearch: '',
    mapSelected: '',

    drawFiles: [],
    drawRel: '',
    drawPage: 0,
    drawProbe: null,
    drawZoom: 1,
    drawNaturalW: 0,
    drawNaturalH: 0,
    drawPdfSize: [842, 595],
    drawTarget: null,
    drawHighlight: null,
    drawSelBbox: null,
    drawRegion: null,
    drawImgLoading: false,
    dialogPinMode: true,

    // 同屏右侧交互式原图阅读器与连续拉框状态
    splitFileRel: '',
    splitPage: 0,
    splitTotalPages: 1,
    splitPdfSize: [842, 595],
    splitZoom: 1,
    splitNaturalW: 0,
    splitNaturalH: 0,
    splitBoxMode: false,
    splitPinNext: true,
    splitSelBbox: null,
    splitRegion: null,
    splitPickDraft: '',
    splitImgLoading: false,

    // 引擎状态、MCP 扩展服务与 Word 审计报告增量状态
    enginesStatus: null,
    mcpServersData: null,
    skillsCatalogData: null,
    mcpDrawerOpen: false,
    mcpBusy: false,
    exportingAuditDocx: false,
  };

  // 同步 sheetCellFilter 与 tableFilter，确保新老调用方读写真实一致
  Object.defineProperty(T, 'sheetCellFilter', {
    enumerable: true,
    configurable: true,
    get() {
      if (T.tableFilter === 'ai_pending') return 'pending';
      return T.tableFilter || 'all';
    },
    set(val) {
      const norm = String(val || 'all').trim();
      T.tableFilter = norm || 'all';
    },
  });

  // 当前会话 ID（兼容显式赋值 T.sessionId 与全局 state.session_id）
  Object.defineProperty(T, 'sessionId', {
    enumerable: true,
    configurable: true,
    get() {
      if (T._sessionId) return String(T._sessionId);
      if (typeof state !== 'undefined' && state?.session_id) return String(state.session_id);
      return String(T.lastSessionId || '');
    },
    set(val) {
      T._sessionId = (val === null || val === undefined) ? '' : String(val);
    },
  });

  T.withSidUrl = function (rawUrl) {
    const sid = T.sessionId || ((typeof state !== 'undefined' && state?.session_id) ? String(state.session_id) : '');
    if (!sid || /[?&]sid=/.test(rawUrl)) return rawUrl;
    return rawUrl + (rawUrl.includes('?') ? '&' : '?') + 'sid=' + encodeURIComponent(sid);
  };

  T.tiziGet = async function (path) {
    const r = await fetch(T.withSidUrl('/api/tizi/' + path));
    if (r.status === 401) { location.href = '/login'; throw Error('请先登录'); }
    const d = await r.json();
    if (!r.ok) throw Error(d.error || '请求失败');
    return d;
  };

  T.tiziPost = async function (path, body = {}) {
    if (T.isRunning() && !['drawing/ocr', 'chat', 'relations/preview'].includes(path)) {
      throw Error('提资运行中，过程预览只读，请在提取结束后操作。');
    }
    const r = await fetch(T.withSidUrl('/api/tizi/' + path), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Agent-Demo': '1' },
      body: JSON.stringify(body),
    });
    if (r.status === 401) { location.href = '/login'; throw Error('请先登录'); }
    const d = await r.json();
    if (!r.ok) throw Error(d.error || '操作失败');
    return d;
  };

  T.tiziSummary = function () {
    return T.statusData?.tizi || state?.tizi || { status: 'idle', folder: '', summary: {}, workbook_summary: {} };
  };

  T.workbookSummary = function () {
    const tz = T.tiziSummary();
    const wb = tz.workbook_summary || {};
    const sm = tz.summary || {};
    return {
      towers: wb.towers != null ? wb.towers : (sm.rows || 0),
      sheets_ready: wb.sheets_ready != null ? wb.sheets_ready : (sm.rows ? 1 : 0),
      pending: wb.pending != null ? wb.pending : (sm.pending || 0),
      checks_ok: wb.checks_ok != null ? wb.checks_ok : (sm.checks_ok || 0),
      checks_total: wb.checks_total != null ? wb.checks_total : (sm.checks_total || 0),
      exports: wb.exports != null ? wb.exports : (sm.exports || 0),
    };
  };

  T.isRunning = () => T.streamState.status === 'running' || T.tiziSummary().status === 'running';
  T.hasRows = () => {
    const wb = T.workbookSummary();
    if (Number(wb.towers || 0) > 0 || Number(wb.sheets_ready || 0) > 0) return true;
    if (Array.isArray(T.statusData?.sheets) && T.statusData.sheets.some(s => Number(s?.rows || 0) > 0)) return true;
    return Number(T.tiziSummary().summary?.rows || 0) > 0;
  };
  // 后端仅返回当前工作簿哈希匹配且实际存在的发布文件。旧版 result.xlsx 不是正式包。
  T.hasFormalExports = () => {
    const data = T.statusData;
    const gate = data?.hitl_review?.export_gate;
    return data?.tizi?.status === 'ready' && gate?.allowed === true
      && ['tizi_standard.xlsx', 'tizi_audit.xlsx'].every(name => (data.exports || []).some(f => f.name === name));
  };
  T.needsResignExport = () => T.hasRows() && !T.isRunning() && !T.hasFormalExports();

  T.ensureWorkbench = function () {
    if (T.wbEl) return T.wbEl;
    const oldView = $('drawingView');
    if (!oldView || !oldView.parentElement) return null;
    T.wbEl = document.createElement('div');
    T.wbEl.id = 'drawingWorkbench';
    T.wbEl.className = 'tizi-wb';
    T.wbEl.hidden = true;

    T.tabBarEl = document.createElement('div');
    T.tabBarEl.className = 'tabs tizi-tabs';
    T.tabBarEl.setAttribute('role', 'tablist');

    T.paneEl = document.createElement('div');
    T.paneEl.id = 'tiziPane';
    T.paneEl.className = 'tizi-pane';

    oldView.parentElement.insertBefore(T.wbEl, oldView);
    T.wbEl.append(T.tabBarEl, T.paneEl, oldView);
    if (typeof T.ensureDialogs === 'function') T.ensureDialogs();
    return T.wbEl;
  };

  T.renderTabs = function () {
    if (!T.tabBarEl) return;
    const tz = T.tiziSummary(), wb = T.workbookSummary();
    const wbChecks = T.statusData?.workbook_checks?.length ? T.statusData.workbook_checks : (T.statusData?.checks || []);
    const chkSum = wbChecks.length
      ? summarizeChecks(wbChecks)
      : { pass: wb.checks_ok || 0, action: Math.max(0, (wb.checks_total || 0) - (wb.checks_ok || 0)), info: 0, total: wb.checks_total || 0 };
    const sheets = T.statusData?.sheets || [];
    const totalConflict = sheets.reduce((n, s) => n + Number(s?.conflict || 0), 0);
    const totalPending = sheets.reduce((n, s) => n + Number(s?.pending || 0), 0);
    const sheetsReadyFromList = sheets.filter(s => Number(s?.rows || 0) > 0 || Boolean(s?.template_only || s?.manual_template_only || s?.ready)).length;
    const effSheetsReady = sheets.length ? Math.max(Number(wb.sheets_ready || 0), sheetsReadyFromList) : Number(wb.sheets_ready || 0);
    const smRoles = Number(T.statusData?.semantic_map?.doc_roles?.length || 0);
    const tableBadge = totalConflict > 0
      ? `${wb.towers ? `${wb.towers}基 · ` : ''}冲突 ${totalConflict}`
      : (totalPending > 0
          ? `${wb.towers ? `${wb.towers}基 · ` : ''}AI待核 ${totalPending}`
          : (wb.towers ? `${wb.towers} 基 · ${effSheetsReady}表` : ''));
    const deliveryBadge = chkSum.action > 0
      ? `${chkSum.action} 项超差待处理`
      : (wb.exports
          ? `${wb.exports} 文件`
          : (chkSum.total > 0 ? `${chkSum.pass} 通过${chkSum.info ? ` · ${chkSum.info} 无基准/已核` : ''}` : ''));
    const tabs = [
      { id: 'discover', label: '资料与探查', badge: tz.folder && !wb.towers ? '已选目录' : (smRoles ? `分册识别 · ${smRoles}册` : '') },
      { id: 'table', label: '提资明细表', badge: tableBadge, warn: totalConflict > 0 || totalPending > 0 },
      { id: 'delivery', label: '校验与导出', badge: deliveryBadge, warn: chkSum.action > 0 },
    ];
    const engBadge = (() => {
      const st = T.enginesStatus;
      const active = String(st?.active_engine || '').trim();
      const mapLbl = {
        rapid_onnx: ['ONNX离线就绪', 'ok'],
        rapid_onnx_wired: ['ONNX有线表就绪', 'ok'],
        rapid_onnx_slanet: ['ONNX离线就绪', 'ok'],
        rapid_onnx_slaneXt: ['SLANeXt高精', 'ok'],
        pp_structure_v3: ['PP-V3高精', 'ok'],
        pymupdf_vector: ['矢量极速', 'ok'],
        pdf_vector_grid: ['矢量极速', 'ok'],
        pdf_plumber: ['矢量极速', 'ok'],
        cad_dxf: ['CAD矢量直提', 'ok'],
        winrt_ocr: ['降级WinRT', 'warn'],
        winrt_only: ['降级WinRT', 'warn'],
      };
      const [lbl, cls] = mapLbl[active] || (st ? [active || '引擎就绪', 'ok'] : ['引擎与MCP', '']);
      const srvCnt = Array.isArray(T.mcpServersData?.servers) ? T.mcpServersData.servers.filter(s => s?.enabled).length : null;
      const suffix = srvCnt !== null ? ` · MCP ${srvCnt}` : '';
      return `<button type="button" class="tizi-engine-badge ${cls}" id="tiziEngineStatusBadge" title="前往「技能开发与管理」查看解析引擎、MCP 扩展服务与领域技能包"><span class="tizi-eng-dot" aria-hidden="true"></span>${escHtml(lbl + suffix)}</button>`;
    })();
    T.tabBarEl.innerHTML = tabs.map(t =>
      `<button type="button" role="tab" aria-selected="${T.activeTab === t.id}" class="${T.activeTab === t.id ? 'selected' : ''}" data-tizi-tab="${t.id}">${t.label}${t.badge ? `<span class="tizi-tab-pill ${t.warn ? 'warn' : ''}">${escHtml(t.badge)}</span>` : ''}</button>`
    ).join('') + engBadge;
    T.tabBarEl.querySelectorAll('[data-tizi-tab]').forEach(btn => {
      btn.onclick = () => T.switchTiziTab(btn.dataset.tiziTab, true);
    });
    const engBtn = T.tabBarEl.querySelector('#tiziEngineStatusBadge');
    if (engBtn) {
      engBtn.onclick = () => T.openEngineMcpDrawer();
    }
    if (!T._enginesAutoLoaded) {
      T._enginesAutoLoaded = true;
      T.loadEnginesAndMcpStatus(false);
    }
  };

  T.switchTiziTab = async function (tab, userTriggered = false) {
    if (userTriggered) T.tabChosenByUser = true;
    T.activeTab = tab === 'vision' ? 'discover' : tab;
    T.applyVisibility();
    T.renderTabs();
    if (T.activeTab === 'table' && T.hasRows() && !T.tableData) {
      await T.loadTable();
    }
    T.renderPane();
  };

  T.applyVisibility = function () {
    T.ensureWorkbench();
    if (!T.wbEl) return;
    const onDrawing = view === 'drawing';
    document.body.classList.toggle('tizi-view', onDrawing);
    document.body.classList.toggle('tizi-focus-wide', onDrawing && T.activeTab === 'table' && T.focusWideMode);
    T.wbEl.hidden = !onDrawing;
    if (typeof T.attachStreamHost === 'function') T.attachStreamHost();
    if (!onDrawing) return;
    T.paneEl.hidden = false;
    if ($('drawingView')) $('drawingView').hidden = true;
    if ($('runStatus')) {
      const tz = T.tiziSummary();
      const map = { idle: '等待施工图', running: '提资解析中…', paused_hitl: '待人工审核', ready: '已就绪', error: '执行异常' };
      $('runStatus').textContent = map[tz.status] || '图纸提资';
    }
  };

  let statusRequest = 0;
  let lastAppliedRequest = 0;
  T.loadStatus = async function (alsoTable = false, opts = null) {
    const request = ++statusRequest;
    const sid = T.sessionId;
    const startedRun = T.streamState.runId;
    try {
      const data = await T.tiziGet('status');
      const trace = data.stream_trace;
      if (sid !== T.sessionId || request < lastAppliedRequest) return;
      if (trace?.run_id !== T.streamState.runId && startedRun !== T.streamState.runId) return;
      if (trace?.run_id === T.streamState.runId && trace.last_seq < T.streamState.lastSeq && !T.streamState.gap) {
        T.schedulePoll();
        return;
      }
      lastAppliedRequest = request;
      T.statusData = data;
      T.fullReviewQueue = null;
      try {
        T.hydrateStreamFromTrace?.(trace);
      } catch (error) {
        console.warn('[tizi] 阶段摘要无法展示，保留表格和审核入口', error);
      }
      const runningNow = data.tizi?.status === 'running';
      const hasAnyData = T.hasRows();
      if (!T.tabChosenByUser && !runningNow) {
        T.activeTab = hasAnyData ? 'table' : 'discover';
      }
      if (T.wasRunning && !runningNow) {
        T.wasRunning = false;
        if ((data.tizi?.status === 'ready' || data.tizi?.status === 'paused_hitl') && hasAnyData) {
          T.activeTab = 'table';
          T.tabChosenByUser = true;
          await T.loadTable();
          if (typeof refresh === 'function') refresh(true);
        }
      } else if (runningNow) {
        T.wasRunning = true;
      }
      if (alsoTable && hasAnyData) {
        await T.loadTable();
      }
      if (sid !== T.sessionId || request < lastAppliedRequest) return;
      const hitl = data.hitl_review || {};
      const needFullQueue = (Number(hitl.p0_count || 0) + Number(hitl.p1_count || 0)) > (Array.isArray(hitl.items) ? hitl.items.length : 0);
      if (needFullQueue && typeof T.loadFullReviewQueue === 'function') {
        T.loadFullReviewQueue(false);
      } else if (!needFullQueue) {
        T.fullReviewQueue = null;
      }
      T.schedulePoll();
      T.renderTabs();
      T.applyVisibility();
      if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
      if (typeof syncWorkspaceLabel === 'function') syncWorkspaceLabel();
      if (view === 'drawing') {
        if (opts && opts.skipPaneRender && T.activeTab === 'table' && typeof T.refreshTableChrome === 'function') {
          T.refreshTableChrome();
        } else {
          T.renderPane();
        }
      }
      renderTaskSteps();
    } catch (e) {
      if (sid !== T.sessionId || request < lastAppliedRequest) return;
      console.error('[tizi] loadStatus failed:', e);
      if (T.isRunning()) {
        T.streamState.disconnected = true;
        T.schedulePoll();
        T.renderStreamCard?.(false);
        return;
      }
      if (typeof toast === 'function') {
        toast(`加载提资状态失败：${e?.message || e || '请稍后重试'}`);
      }
    }
  };

  T.makeCellKey = function (row, col, terrainType = '') {
    const tt = String(terrainType || '').trim();
    return tt ? `${row}::${col}::${tt}` : `${row}::${col}`;
  };

  T.getProjectsList = function () {
    const list = T.tableData?.projects || T.statusData?.projects;
    if (Array.isArray(list) && list.length) return list;
    const metaProjs = T.statusData?.sheet_meta?.['基本信息']?.projects
      || T.statusData?.meta?.['基本信息']?.projects
      || (T.tableData?.sheet === '基本信息' ? T.tableData?.meta?.projects : null);
    if (metaProjs && typeof metaProjs === 'object') {
      return Object.values(metaProjs).filter(p => p && typeof p === 'object');
    }
    return [];
  };

  T.setProjectFilter = async function (projectId = 'all') {
    const next = String(projectId || 'all').trim() || 'all';
    if (next === T.activeProjectFilter) return;
    T.activeProjectFilter = next;
    T.tablePage = 0;
    T.selectedCell = null;
    T.editingCellKey = '';
    T.activeEvIndex = 0;
    await T.loadTable();
  };

  T.getTableLimit = function (sheetName = T.activeSheet) {
    if (sheetName === '基本信息') return 500;
    if (sheetName === '电气设备材料表' || sheetName === '光缆设备材料表') return Number(T.MATERIAL_TABLE_LIMIT || 500);
    if (sheetName === '杆塔明细表' || sheetName === '基础明细表' || sheetName === '勘测信息一览表') return Number(T.TOWER_TABLE_LIMIT || 250);
    return Number(T.OTHER_TABLE_LIMIT || 100);
  };

  T.ensureProjectExpanded = function (projectId) {
    const pid = String(projectId || '').trim();
    if (!pid) return false;
    let changed = false;
    if (T.towerCollapsedProjects && T.towerCollapsedProjects[pid]) {
      delete T.towerCollapsedProjects[pid];
      changed = true;
    }
    if (T.fdnCollapsedProjects && T.fdnCollapsedProjects[pid]) {
      delete T.fdnCollapsedProjects[pid];
      changed = true;
    }
    if (T.auxCollapsedProjects) {
      for (const k of Object.keys(T.auxCollapsedProjects)) {
        if (k === pid || k.endsWith(`::${pid}`)) {
          delete T.auxCollapsedProjects[k];
          changed = true;
        }
      }
    }
    return changed;
  };

  T.loadTable = async function () {
    try {
      const activeFlt = T.tableFilter || 'all';
      const activeProj = String(T.activeProjectFilter || 'all').trim() || 'all';
      const isBasic = T.activeSheet === '基本信息';
      const alwaysDefaults = isAlwaysDefaultsSheet(T.activeSheet);
      const effLimit = T.getTableLimit(T.activeSheet);
      T.TABLE_LIMIT = isBasic ? T.TABLE_LIMIT : effLimit;
      const reqLimit = isBasic ? 500 : effLimit;
      const reqOffset = isBasic ? 0 : (T.tablePage * effLimit);

      const normalizeRows = rows => (rows || []).map(r => {
        const cells = {};
        for (const [k, c] of Object.entries(r.cells || {})) {
          cells[k] = { ...c, status: normalizeCellStatus(c) };
        }
        return { ...r, cells };
      });
      const getCols = tdObj => (tdObj?.columns && tdObj.columns.length)
        ? tdObj.columns
        : (tdObj?.targets || []).map(k => ({ key: k, label: k, virtual: false }));

      const applyClientProjectFilter = tdObj => {
        if (!tdObj || activeProj === 'all') return tdObj;
        // 若后端已回显按 project_id 过滤标记，信任后端精确匹配（如基础库共用型号、全工程汇总等）
        if (tdObj.project_id === activeProj || tdObj.active_project_filter === activeProj) {
          return tdObj;
        }
        const projs = Array.isArray(tdObj.projects) && tdObj.projects.length
          ? tdObj.projects
          : T.getProjectsList();
        const projObj = projs.find(p => String(p.project_id) === activeProj);
        const projName = String(projObj?.project_name || '').trim();
        const matched = (tdObj.rows || []).filter(r => {
          if (r.project_id && String(r.project_id) === activeProj) return true;
          const pCell = String(r.cells?.['单项工程名称']?.value || r.cells?.['所属单项工程']?.value || '').trim();
          if (projName && pCell && (pCell === projName || pCell.includes(projName))) return true;
          return false;
        });
        return { ...tdObj, rows: matched, filtered_total: matched.length };
      };

      const buildTableParams = (extra = {}) => {
        const p = new URLSearchParams({
          sheet: T.activeSheet,
          show_defaults: (alwaysDefaults || T.showDefaults) ? '1' : '0',
          offset: String(extra.offset ?? reqOffset),
          limit: String(extra.limit ?? reqLimit),
          filter: String(extra.filter ?? activeFlt),
          q: T.tableSearch,
        });
        if (activeProj !== 'all') p.set('project_id', activeProj);
        if (T.activeSheet === '电气设备材料表' || T.activeSheet === '光缆设备材料表') {
          if (T.matCategoryFilter && T.matCategoryFilter !== 'all') p.set('category', T.matCategoryFilter);
          if (T.matUnitWtAnomalyOnly) p.set('unit_wt_anomaly', '1');
        }
        return p;
      };

      const clientFilterRows = async (serverFilter, filterMode) => {
        const fbParams = buildTableParams({ offset: 0, limit: 500, filter: serverFilter });
        const allTd = applyClientProjectFilter(await T.tiziGet('table?' + fbParams.toString()));
        const cols = getCols(allTd);
        const norm = normalizeRows(allTd.rows);
        const matched = norm.filter(r => cols.some(col => cellMatchesSheetFilter(r.cells?.[col.key], filterMode, col, r)));
        if (isBasic) {
          return {
            ...allTd,
            offset: 0,
            limit: 500,
            filtered_total: matched.length,
            rows: matched,
          };
        }
        const maxPage = Math.max(0, Math.ceil(matched.length / effLimit) - 1);
        if (T.tablePage > maxPage) T.tablePage = maxPage;
        return {
          ...allTd,
          offset: T.tablePage * effLimit,
          limit: effLimit,
          filtered_total: matched.length,
          rows: matched.slice(T.tablePage * effLimit, (T.tablePage + 1) * effLimit),
        };
      };

      let td;
      if (activeFlt === 'blank') {
        td = await clientFilterRows('all', 'blank');
      } else {
        const params = buildTableParams();
        td = applyClientProjectFilter(await T.tiziGet('table?' + params.toString()));
        td.rows = normalizeRows(td.rows);
        const cols = getCols(td);
        // 精确筛选兜底：确保 'pending' 不混入纯冲突行，'ai_pending' 严格仅含 AI 待核行
        if (activeFlt === 'pending' && td.rows.some(r => !cols.some(col => cellMatchesSheetFilter(r.cells?.[col.key], 'pending', col, r)))) {
          td = await clientFilterRows('pending', 'pending');
        } else if (activeFlt === 'ai_pending' && (!td.rows.length || td.rows.some(r => !cols.some(col => cellMatchesSheetFilter(r.cells?.[col.key], 'ai_pending', col, r))))) {
          td = await clientFilterRows('all', 'ai_pending');
        }
      }
      // 若当前选中的单项工程已不在最新 projects 中，自动回退为全部
      if (activeProj !== 'all' && Array.isArray(td.projects) && td.projects.length && !td.projects.some(p => String(p.project_id) === activeProj)) {
        T.activeProjectFilter = 'all';
        return T.loadTable();
      }
      T.tableData = td;
      if (T.selectedCell && T.selectedCell.sheet === T.activeSheet) {
        const hitRow = (T.tableData.rows || []).find(r => r.row === T.selectedCell.row);
        if (T.selectedCell.terrain_type && T.activeSheet === '基本信息') {
          const projs = T.getProjectsList();
          const pObj = projs.find(p => String(p.project_id) === String(T.selectedCell.project_id || hitRow?.project_id || ''))
            || projs.find(p => Array.isArray(p.row_indices) && p.row_indices.includes(T.selectedCell.row));
          const tBlock = pObj?.terrain_blocks?.[T.selectedCell.terrain_type];
          const rawVal = tBlock && (T.selectedCell.column in tBlock) ? tBlock[T.selectedCell.column] : undefined;
          const baseCell = hitRow?.cells?.[T.selectedCell.column] || T.selectedCell.cell || {};
          if (rawVal !== undefined) {
            const merged = (rawVal && typeof rawVal === 'object' && 'value' in rawVal)
              ? { ...baseCell, ...rawVal }
              : { ...baseCell, value: rawVal };
            merged.status = normalizeCellStatus(merged);
            T.selectedCell.cell = merged;
          } else if (hitRow && hitRow.cells?.[T.selectedCell.column]) {
            T.selectedCell.cell = hitRow.cells[T.selectedCell.column];
          }
        } else if (hitRow && hitRow.cells[T.selectedCell.column]) {
          T.selectedCell.cell = hitRow.cells[T.selectedCell.column];
        }
      }
      if (view === 'drawing' && T.activeTab === 'table') T.renderPane();
    } catch (e) {
      toast(e.message);
    }
  };

  T.setSheetCellFilter = async function (filterKey = 'all') {
    T.sheetCellFilter = filterKey || 'all';
    T.tablePage = 0;
    await T.loadTable();
  };

  T.setMatCategoryFilter = function (category = 'all') {
    const next = String(category || 'all').trim() || 'all';
    T.matCategoryFilter = next;
    if (next === 'all') T.matUnitWtAnomalyOnly = false;
    const isMultiPage = Boolean(T.tableData && Number(T.tableData.total || 0) > T.getTableLimit(T.activeSheet));
    if (isMultiPage && typeof T.loadTable === 'function') {
      T.tablePage = 0;
      T.loadTable();
      return;
    }
    if (typeof T.renderPane === 'function') T.renderPane();
  };

  T.toggleMatUnitWtAnomalyFilter = function (forceVal = null) {
    T.matUnitWtAnomalyOnly = typeof forceVal === 'boolean' ? forceVal : !T.matUnitWtAnomalyOnly;
    const isMultiPage = Boolean(T.tableData && Number(T.tableData.total || 0) > T.getTableLimit(T.activeSheet));
    if (isMultiPage && typeof T.loadTable === 'function') {
      T.tablePage = 0;
      T.loadTable();
      return;
    }
    if (typeof T.renderPane === 'function') T.renderPane();
  };

  T.switchSheet = async function (sheetName) {
    if (!sheetName || sheetName === T.activeSheet) return;
    T.activeSheet = sheetName;
    if (sheetName !== '基本信息') T.TABLE_LIMIT = T.getTableLimit(sheetName);
    T.tableFilter = 'all';
    T.matCategoryFilter = 'all';
    T.matUnitWtAnomalyOnly = false;
    T.tableSearch = '';
    T.tablePage = 0;
    T.selectedCell = null;
    T.editingCellKey = '';
    T.activeEvIndex = 0;
    T.aiBarTargetCol = '';
    T.aiBarMsg = '';
    await T.loadTable();
  };

  T.schedulePoll = function () {
    clearTimeout(T.pollTimer);
    if (T.isRunning() || T.streamState.status === 'running') {
      const gap = T.streamES && T.streamES.readyState === 1 ? 2500 : 450;
      T.pollTimer = setTimeout(() => T.loadStatus(false), gap);
    }
  };

  T.openTiziFolder = async function (folderPath) {
    const p = String(folderPath || '').trim();
    if (!p) return toast('请先输入施工图目录路径。');
    try {
      const response = await T.tiziPost('chat', { text: `打开图纸目录 "${p}"` });
      if (response.intent !== 'bind_folder') {
        if (typeof refresh === 'function') await refresh(true);
        return false;
      }
      T.folderInputDraft = p;
      T.onboardingBannerDismissed = false;
      T.tableData = null;
      T.selectedCell = null;
      T.tablePage = 0;
      toast('已绑定施工图目录，推荐先通过「新工程冷启动向导」核对工程拆分与省份。');
      if (typeof refresh === 'function') await refresh(true);
      if (typeof togglePanel === 'function') togglePanel(true);
      T.activeTab = 'discover';
      await T.loadStatus(false);
      return true;
    } catch (e) {
      toast(e.message);
      return false;
    }
  };

  T.sendText = async function (t, refs = []) {
    const txt = String(t || '').trim();
    if (!txt) return;
    if (typeof sendText === 'function') {
      return sendText(txt, refs);
    }
    const res = await T.tiziPost('chat', { text: txt });
    if (res?.stream && typeof T.connectTiziStream === 'function') {
      T.connectTiziStream(0);
    }
    await T.loadStatus(true);
    return res;
  };

  T.runTizi = async function (steps = 'extract', confirmFlag = false) {
    const tz = T.tiziSummary();
    if (!tz.folder) {
      toast('请先在中间栏下方选择或绑定施工图目录。');
      return;
    }
    if (!Array.isArray(steps) && (steps === 'extract' || steps === 'all')) {
      return T.sendText('开始提资');
    }
    try {
      const res = await T.tiziPost('run', { steps, confirm: confirmFlag, notify_chat: steps === 'extract' || steps === 'all' });
      if (res.intent === 'relation_j4') {
        await T.openRelationDialog(res.relation_result);
        return;
      }
      if (res.need_confirm) {
        if (confirm(res.message || '重新解析会清空当前人工修订，确认继续？')) {
          return T.runTizi(steps, true);
        }
        return;
      }
      T.wasRunning = true;
      T.streamState = freshStreamState();
      T.streamState.runId = res.run_id || `run-${Date.now()}`;
      T.streamState.status = 'running';
      T.streamState.startedAtMs = Date.now();
      T.streamState.isFull = steps === 'extract' || steps === 'all';
      T.streamState.userScrolledAway = false;
      if (typeof T.renderStreamCard === 'function') T.renderStreamCard(true);
      if (typeof T.connectTiziStream === 'function') T.connectTiziStream(0);
      toast('已开始提资解析，中间栏实时流式反馈中…');
      T.schedulePoll();
    } catch (e) {
      toast(e.message);
    }
  };

  function collectPagePendingItems(rows, cols) {
    const items = [];
    for (const r of (rows || [])) {
      for (const col of (cols || [])) {
        const st = normalizeCellStatus(r.cells?.[col]);
        if (isPendingLike(st)) {
          items.push({ row: r.row, column: col, rowObj: r, status: st });
        }
      }
    }
    return items;
  }

  function rowAnchorText(rowObj) {
    return rowObj?.cells?.['杆塔号']?.value
      || rowObj?.cells?.['基础型号']?.value
      || rowObj?.cells?.['线路段名称']?.value
      || rowObj?.cells?.['名称及规格']?.value
      || rowObj?.cells?.['材料名称']?.value
      || rowObj?.row_id
      || '';
  }

  const WIDE_LOCAL_PATCH_SHEETS = new Set([
    '杆塔明细表', '基础明细表', '基础库',
    '串型汇总表', '勘测信息一览表', '结构设备材料表', '电气设备材料表', '光缆设备材料表',
  ]);
  const GROUPED_AUX_SHEETS = new Set(['串型汇总表', '勘测信息一览表', '电气设备材料表', '光缆设备材料表']);
  const CASCADE_EDIT_COLS = new Set([
    '单项工程名称', '所属单项工程', '线路段名称', '杆塔号', '杆塔型号',
    '基础型号', '基础型号.A腿', '基础型号.B腿', '基础型号.C腿', '基础型号.D腿',
    '基数', '杆塔.全重(t)', '基础正面根开（m）', '地脚螺栓（kg）', '接地装置.常规接地镀锌接地材料重量（t）', '交叉跨越.跨越数量',
    '基础.砼量(m³)', '基础钢筋量（kg）.HRB400', '基础钢筋量（kg）.HPB300',
    '原状土.基础直径(m)', '重力式.底板宽(m)', '重力式.立柱宽(m)', '灌注桩.桩直径(m)',
    '本体附加砼.A腿', '本体附加砼.B腿', '本体附加砼.C腿', '本体附加砼.D腿',
    '有筋护壁砼.A腿', '有筋护壁砼.B腿', '有筋护壁砼.C腿', '有筋护壁砼.D腿',
    '有筋护壁钢筋.A腿', '有筋护壁钢筋.B腿', '有筋护壁钢筋.C腿', '有筋护壁钢筋.D腿',
    '排水沟.长度（m）', '护坡.面积或方量', '挡土墙.规格说明',
    '导线悬垂串.串数', '导线耐张串.数量(组)', '导线跳线串.串数', '防振锤.数量（个）',
    '数量（不含损耗）', '设计用量（不含损耗）', '试验或备用量', '材料名称',
    '合同单价含税（元）', '单重（kg）',
    '地线1型号', '地线2型号', '基础类型', '杆塔类型',
    '青苗.种类', '青苗.占地类型',
    '挂果类林木.种类', '挂果类林木.占地类型',
    '非挂果类林木.种类', '非挂果类林木.占地类型',
  ]);

  T.parseClipboardTsv = function (rawText) {
    if (rawText === null || rawText === undefined) return [];
    const str = String(rawText);
    if (!str) return [];
    const trimmed = str.replace(/\r?\n$/, '');
    if (!trimmed) return [];
    return trimmed.split(/\r?\n/).map(line => line.split('\t'));
  };

  T.seedFoundationLibModels = async function () {
    if (T.seedingFlib) return null;
    T.seedingFlib = true;
    const btn = T.paneEl?.querySelector('#tiziSeedFlibBtn');
    if (btn) { btn.disabled = true; btn.textContent = '带入中…'; }
    try {
      const res = await T.tiziPost('foundation-lib/seed-models', {});
      const added = Number(res?.added || 0);
      const total = Number(res?.total || 0);
      if (added > 0) {
        toast(`已从基础明细表带入 ${added} 个型号，共 ${total} 个`);
      } else if (total > 0) {
        toast(`已从基础明细表带入 0 个型号，共 ${total} 个（引用型号均已在库）`);
      } else {
        toast('《基础明细表》暂无可带入的基础型号');
      }
      await T.loadStatus(true);
      return res;
    } catch (e) {
      toast(e.message || '一键带入已引用型号失败');
      return null;
    } finally {
      T.seedingFlib = false;
      if (btn && btn.isConnected) {
        btn.disabled = false;
        btn.textContent = '⚡ 一键带入已引用型号';
      }
    }
  };

  T.parseFoundationLibDetails = async function (opts = null) {
    if (T.parsingFlibDetails) return null;
    T.parsingFlibDetails = true;
    const btn = T.paneEl?.querySelector('#tiziParseFlibDetailsBtn');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span class="tizi-mini-spinner" aria-hidden="true"></span>解析施工图中…';
    }
    try {
      const payload = {};
      if (Array.isArray(opts?.models) && opts.models.length) payload.models = opts.models;
      const pid = opts?.project_id !== undefined
        ? opts.project_id
        : (T.activeProjectFilter && T.activeProjectFilter !== 'all' ? T.activeProjectFilter : '');
      if (pid) payload.project_id = pid;
      const res = await T.tiziPost('foundation-lib/parse-details', payload);
      const added = Number(res?.added_rows ?? res?.added ?? 0);
      const updated = Number(res?.updated_rows ?? res?.updated ?? 0);
      const total = Number(res?.total_rows ?? res?.total ?? 0);
      const srvMsg = String(res?.message || '').trim();
      if (added > 0 || updated > 0) {
        const parts = [];
        if (added > 0) parts.push(`新增 ${added} 个型号`);
        if (updated > 0) parts.push(`更新 ${updated} 个型号`);
        toast(`基础施工图解析完成：${parts.join('，')}，共 ${total} 个型号`);
      } else if (srvMsg) {
        toast(srvMsg);
      } else if (total > 0) {
        toast(`未发现新增基础施工图参数，当前《基础库》已有 ${total} 个型号`);
      } else {
        toast('未检测到可解析的基础施工图 PDF，可点击「一键带入已引用型号」或直接从 Excel 粘贴');
      }
      await T.loadStatus(true);
      return res;
    } catch (e) {
      toast(e.message || '解析基础施工图失败');
      return null;
    } finally {
      T.parsingFlibDetails = false;
      if (btn && btn.isConnected) {
        btn.disabled = false;
        btn.textContent = '🔍 解析基础施工图';
      }
    }
  };

  T.recalcSurveyLandArea = async function (opts = null) {
    if (T.recalcSurveyLandBusy) return null;
    T.recalcSurveyLandBusy = true;
    const btn = T.paneEl?.querySelector('#tiziSurveyRecalcLandBtn');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span class="tizi-mini-spinner" aria-hidden="true"></span>重算中…';
    }
    try {
      const payload = {};
      const pid = opts?.project_id !== undefined
        ? opts.project_id
        : (T.activeProjectFilter && T.activeProjectFilter !== 'all' ? T.activeProjectFilter : '');
      if (pid) payload.project_id = pid;
      const res = await T.tiziPost('survey/recalc-land', payload);
      const updated = Number(res?.updated_rows ?? res?.updated ?? 0);
      const elapsed = res?.elapsed_ms;
      const msPart = (elapsed !== undefined && elapsed !== null && Number.isFinite(Number(elapsed)))
        ? `（耗时 ${Number(elapsed).toFixed(1)} ms）`
        : '';
      const srvMsg = String(res?.message || '').trim();
      if (updated > 0) {
        toast(`已重算永久/临时占地：更新 ${updated} 行${msPart}`);
      } else if (srvMsg) {
        toast(`${srvMsg}${msPart}`);
      } else {
        toast(`永久/临时占地重算完成：更新 ${updated} 行${msPart}`);
      }
      await T.loadStatus(true);
      return res;
    } catch (e) {
      toast(e.message || '重算永久/临时占地失败');
      return null;
    } finally {
      T.recalcSurveyLandBusy = false;
      if (btn && btn.isConnected) {
        btn.disabled = false;
        btn.textContent = '📐 重算永久/临时占地';
      }
    }
  };

  T.syncSurveyForestToV = async function (opts = null) {
    if (T.syncSurveyForestVBusy) return null;
    if (!opts?.skipConfirm && typeof confirm === 'function') {
      const ok = confirm(
        '【云南省 2021 版征地清理费试行规定 · 森林植被恢复费提示】\n'
        + 'V 列「临时占地林地面积」默认留空交由造价软件按内置口径读取。\n'
        + '确认将各塔挂果/非挂果林木临时占地（J/N 列合计）同步写入 V 列？（不覆盖已手工填写的 V 列）'
      );
      if (!ok) return null;
    }
    T.syncSurveyForestVBusy = true;
    const btn = T.paneEl?.querySelector('#tiziSurveySyncForestVBtn');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span class="tizi-mini-spinner" aria-hidden="true"></span>同步中…';
    }
    try {
      const payload = { overwrite: Boolean(opts?.overwrite) };
      const pid = opts?.project_id !== undefined
        ? opts.project_id
        : (T.activeProjectFilter && T.activeProjectFilter !== 'all' ? T.activeProjectFilter : '');
      if (pid) payload.project_id = pid;
      const res = await T.tiziPost('survey/sync-forest-v', payload);
      const updated = Number(res?.updated_rows ?? res?.updated ?? 0);
      const srvMsg = String(res?.message || '').trim();
      if (updated > 0) {
        toast(`已将林木临时占地同步至 V 列：更新 ${updated} 行`);
      } else if (srvMsg) {
        toast(srvMsg);
      } else {
        toast('当前无待同步的林木临时占地行（V 列已填写或无林木临时占地）');
      }
      await T.loadStatus(true);
      return res;
    } catch (e) {
      toast(e.message || '同步林木临时占地至 V 列失败');
      return null;
    } finally {
      T.syncSurveyForestVBusy = false;
      if (btn && btn.isConnected) {
        btn.disabled = false;
        btn.textContent = '🌲 同步林木临时占地至V列';
      }
    }
  };

  T.applyUnassignedStructSplit = async function (opts = null) {
    if (T.applyingUnassignedStructSplit) return null;
    const suggCount = Number(opts?.count || 0);
    if (!opts?.skipConfirm && typeof confirm === 'function') {
      const cntPart = suggCount > 0 ? `（共 ${suggCount} 项未拆分混编结构材料）` : '';
      const ok = confirm(
        `【未拆分混编结构材料 · 按建议权重一键拆分落位】\n`
        + `确认按推荐权重将未拆分混编量拆分落位至各单项工程${cntPart}？\n`
        + `拆分后的各工程数量与对应单元格将标为黄格 pending，待造价员核对签认（严守人工修订写保护）。`
      );
      if (!ok) return null;
    }
    T.applyingUnassignedStructSplit = true;
    const btn = T.paneEl?.querySelector('#tiziApplyUnassignedStructSplitBtn');
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = '<span class="tizi-mini-spinner" aria-hidden="true"></span>拆分落位中…';
    }
    try {
      const payload = { session_id: T.sessionId };
      if (Array.isArray(opts?.template_rows) && opts.template_rows.length) {
        payload.template_rows = opts.template_rows;
      }
      const res = await T.tiziPost('struct-material/apply-split', payload);
      if (Array.isArray(res?.unassigned_struct_suggestions)) {
        T.lastSplitExportSuggestions = res.unassigned_struct_suggestions;
      } else {
        T.lastSplitExportSuggestions = [];
      }
      const updated = Number(res?.updated_rows ?? res?.updated ?? 0);
      const srvMsg = String(res?.message || '').trim();
      if (updated > 0) {
        toast(srvMsg || `已按建议权重拆分落位 ${updated} 项结构材料至各单项工程（标黄格 pending 待核对签认）`);
      } else if (srvMsg) {
        toast(srvMsg);
      } else {
        toast('未检测到可拆分的未分配结构材料行（或已受人工修订保护）');
      }
      await T.loadStatus(true);
      return res;
    } catch (e) {
      toast(e.message || '按建议权重拆分未分配结构材料失败');
      return null;
    } finally {
      T.applyingUnassignedStructSplit = false;
      if (btn && btn.isConnected) {
        btn.disabled = false;
        btn.textContent = '⚡ 按建议权重一键拆分至各单项工程';
      }
    }
  };

  T.batchPasteClipboard = async function (startRow, startCol, matrix, opts = null) {
    if (T.batchPasting) return null;
    const sheet = String(opts?.sheet || T.activeSheet || '').trim();
    const col = String(startCol || '').trim();
    if (!sheet || !col || !Array.isArray(matrix) || !matrix.length) return null;
    const rowCount = matrix.length;
    const colCount = matrix.reduce((m, r) => Math.max(m, Array.isArray(r) ? r.length : 0), 0);
    if (colCount <= 0) return null;
    const projId = opts?.project_id !== undefined
      ? opts.project_id
      : (T.activeProjectFilter && T.activeProjectFilter !== 'all' ? T.activeProjectFilter : null);
    T.batchPasting = true;
    try {
      const payload = {
        sheet,
        start_row: Number.isFinite(Number(startRow)) ? Number(startRow) : 0,
        start_col: col,
        matrix,
        project_id: projId || null,
      };
      const res = await T.tiziPost('batch-paste', payload);
      const updated = Number(res?.updated ?? 0);
      toast(`已批量粘贴 ${rowCount} 行 × ${colCount} 列（更新 ${updated} 格）`);
      await T.loadStatus(true);
      return res;
    } catch (e) {
      toast(e.message || '批量粘贴失败');
      return null;
    } finally {
      T.batchPasting = false;
    }
  };

  T.batchConfirmColumn = async function (colKey, colLabel = '') {
    if (T.batchConfirmingCol) return null;
    const sheet = String(T.activeSheet || '').trim();
    const col = String(colKey || T.selectedCell?.column || '').trim();
    if (!sheet || !col) return null;
    const label = String(colLabel || col).trim();
    const projId = (T.activeProjectFilter && T.activeProjectFilter !== 'all') ? T.activeProjectFilter : null;
    T.batchConfirmingCol = true;
    const btn = T.paneEl?.querySelector('#tiziBatchConfirmColBtn');
    if (btn) btn.disabled = true;
    try {
      const res = await T.tiziPost('batch-confirm-col', {
        sheet,
        column: col,
        project_id: projId,
      });
      const confirmed = Number(res?.confirmed || 0);
      const skippedConf = Number(res?.skipped_conflict || 0);
      if (confirmed > 0) {
        const skipSuffix = skippedConf > 0 ? `（已跳过 ${skippedConf} 处冲突项）` : '';
        toast(`已批量签认《${label}》${confirmed} 处待核项${skipSuffix}`);
      } else if (skippedConf > 0) {
        toast(`《${label}》无可批量签认项（已跳过 ${skippedConf} 处冲突项，请逐格裁决）`);
      } else {
        toast(`《${label}》当前无非冲突待核项`);
      }
      await T.loadStatus(true);
      return res;
    } catch (e) {
      toast(e.message || '批量签认本列失败');
      return null;
    } finally {
      T.batchConfirmingCol = false;
      if (btn && btn.isConnected) btn.disabled = false;
    }
  };

  T.saveCellEdit = async function (row, column, value, flag = null, action = 'edit', extra = null) {
    T.editingCellKey = '';
    const sameSel = Boolean(T.selectedCell && T.selectedCell.sheet === T.activeSheet && T.selectedCell.row === row && T.selectedCell.column === column);
    const terrainType = String(extra?.terrain_type ?? (sameSel ? T.selectedCell.terrain_type : '') ?? '').trim();
    const projectId = String(extra?.project_id ?? (sameSel ? T.selectedCell.project_id : '') ?? '').trim();
    const rawSlotIdx = extra?.slot_idx !== undefined ? extra.slot_idx : (sameSel && T.selectedCell.slot_idx !== undefined ? T.selectedCell.slot_idx : undefined);
    const hasSlotIdx = rawSlotIdx !== undefined && rawSlotIdx !== null && rawSlotIdx !== '' && Number.isFinite(Number(rawSlotIdx));
    const slotIdxNum = hasSlotIdx ? Number(rawSlotIdx) : undefined;

    const isWideSheet = WIDE_LOCAL_PATCH_SHEETS.has(T.activeSheet);
    const isSpecialSlot = Boolean(terrainType || hasSlotIdx);
    const isCascadeEdit = (action === 'edit' && !flag) && CASCADE_EDIT_COLS.has(column);
    const rowObj = (T._rowMap && T._rowMap.get(row)) || (T.tableData?.rows || []).find(r => r.row === row) || null;
    const prevCell = (rowObj && rowObj.cells && rowObj.cells[column]) ? { ...rowObj.cells[column] } : null;
    const canLocalPatch = Boolean(isWideSheet && !isSpecialSlot && rowObj && typeof T.patchTableCellDOM === 'function');

    // 0ms 瞬时本地乐观更新：宽表行内保存 / Space 确认 / Esc 待核即时刷新目标 <td>，消除全表重绘闪烁与滚动跳动
    let optimisticPatched = false;
    if (canLocalPatch) {
      let optCell = null;
      if (action === 'confirm') {
        const nextSt = prevCell?.revised ? 'manual' : 'extract';
        optCell = { ...(prevCell || {}), status: nextSt, raw_status: 'confirmed', flag: null, revised: true };
      } else if (flag === 'pending') {
        optCell = { ...(prevCell || {}), status: 'pending', raw_status: 'pending', flag: 'pending' };
      } else {
        const nextVal = value === '' ? null : value;
        optCell = { ...(prevCell || {}), value: nextVal, status: isBlankValue(nextVal) ? 'empty' : 'manual', revised: true };
      }
      optCell.status = normalizeCellStatus(optCell);
      optimisticPatched = Boolean(T.patchTableCellDOM(row, column, optCell));
    }

    // 若在待复核/冲突筛选视图下按 Space 确认，预先记录下一个待审候选，防止当前行移出筛选后焦点丢失
    let nextPendingHint = null;
    if (action === 'confirm' && ['pending', 'ai_pending', 'conflict'].includes(T.tableFilter)) {
      const curCols = (T.tableData?.columns || []).map(c => c.key);
      const curItems = collectPagePendingItems(T.tableData?.rows || [], curCols);
      const idx = curItems.findIndex(x => x.row === row && x.column === column);
      if (idx >= 0 && curItems.length > 1) {
        const cand = curItems[(idx + 1) % curItems.length];
        if (!(cand.row === row && cand.column === column)) {
          nextPendingHint = { row: cand.row, column: cand.column };
        }
      }
    }
    try {
      const body = { sheet: T.activeSheet, row, column, value, flag, action };
      if (terrainType) body.terrain_type = terrainType;
      if (projectId) body.project_id = projectId;
      if (hasSlotIdx) body.slot_idx = slotIdxNum;
      const res = await T.tiziPost('cell', body);
      let mergedCell = null;
      if (res.cell) {
        mergedCell = { ...res.cell.prov, value: res.cell.value, status: res.cell.status, revised: res.cell.revised, old: res.cell.old };
        mergedCell.status = normalizeCellStatus(mergedCell);
        if (rowObj) {
          rowObj.cells = rowObj.cells || {};
          rowObj.cells[column] = mergedCell;
        }
        T.selectedCell = {
          sheet: T.activeSheet, row, column, tower: res.cell.tower,
          cell: mergedCell,
          ...(terrainType ? { terrain_type: terrainType } : {}),
          ...(projectId ? { project_id: projectId } : {}),
          ...(hasSlotIdx ? { slot_idx: slotIdxNum, ...(sameSel && T.selectedCell.monitor_slot !== undefined ? { monitor_slot: slotIdxNum } : {}), ...(sameSel && T.selectedCell.gen_slot !== undefined ? { gen_slot: slotIdxNum } : {}) } : {}),
        };
      }
      // 若后端直接返回同行的级联派生单元格（如结构材料表 E列含税单价 → F列不含税单价），兼容字典与数组两种返回形态
      if (res.derived_cells && typeof res.derived_cells === 'object' && rowObj) {
        rowObj.cells = rowObj.cells || {};
        const derivedEntries = Array.isArray(res.derived_cells)
          ? res.derived_cells
              .filter(it => it && typeof it === 'object' && (it.row === undefined || Number(it.row) === row) && (it.column || it.col))
              .map(it => [String(it.column || it.col), it])
          : Object.entries(res.derived_cells);
        for (const [dCol, dVal] of derivedEntries) {
          if (!dCol || !dVal || typeof dVal !== 'object') continue;
          const dMerged = dVal.prov
            ? { ...dVal.prov, value: dVal.value, status: dVal.status, revised: dVal.revised, old: dVal.old }
            : { ...dVal };
          dMerged.status = normalizeCellStatus(dMerged);
          rowObj.cells[dCol] = dMerged;
        }
      }
      const msg = action === 'confirm' ? '已确认无误（标绿）'
        : (flag === 'pending' ? '已标为待复核（原值与坐标保留）' : (res.changed ? '已保存人工修订（关联项与校验已重算）' : '值未变化'));
      toast(msg);

      // 判定是否需要回退全表重载：级联列变更、后端返回级联/增行标记、或当前筛选视图下该行已不再匹配筛选
      const hasDerived = Boolean(
        (Array.isArray(res.updated_cells) && res.updated_cells.length > 0)
        || (res.derived_cells && Object.keys(res.derived_cells).length > 0)
      );
      const isStructTaxPriceEdit = T.activeSheet === '结构设备材料表' && column === '合同单价含税（元）' && action === 'edit';
      let needFullReload = !canLocalPatch || isCascadeEdit || isStructTaxPriceEdit || hasDerived || Boolean(res.cascade || res.cascaded || res.rows_changed || res.row_added);
      if (!needFullReload && T.tableFilter && T.tableFilter !== 'all' && rowObj) {
        const cols = (T.tableData?.columns && T.tableData.columns.length)
          ? T.tableData.columns
          : (T.tableData?.targets || []).map(k => ({ key: k, label: k }));
        const stillMatches = cols.some(colMeta => cellMatchesSheetFilter(rowObj.cells?.[colMeta.key], T.tableFilter, colMeta, rowObj));
        if (!stillMatches) needFullReload = true;
      }

      if (!needFullReload && mergedCell) {
        const domPatched = Boolean(T.patchTableCellDOM(row, column, mergedCell));
        if (domPatched) {
          if (typeof T.updateSelectionUI === 'function') T.updateSelectionUI();
          T.loadStatus(false, { skipPaneRender: true });
          return res;
        }
      }

      await T.loadStatus(true);
      if (nextPendingHint && T.tableData?.rows) {
        const stillVisible = T.tableData.rows.some(r => r.row === row);
        if (!stillVisible) {
          const hit = T.tableData.rows.find(r => r.row === nextPendingHint.row) || T.tableData.rows[0];
          if (hit) {
            const col = hit.cells?.[nextPendingHint.column] ? nextPendingHint.column
              : (Object.keys(hit.cells || {}).find(k => isPendingLike(normalizeCellStatus(hit.cells[k]))) || column);
            T.selectedCell = { sheet: T.activeSheet, row: hit.row, column: col, tower: rowAnchorText(hit), cell: hit.cells?.[col] };
            T.activeEvIndex = 0;
            T.renderPane();
          }
        }
      }
      return res;
    } catch (e) {
      if (optimisticPatched && prevCell && rowObj) {
        rowObj.cells[column] = prevCell;
        T.patchTableCellDOM(row, column, prevCell);
      } else {
        T.renderPane();
      }
      toast(e.message);
      return null;
    }
  };

  T.saveMonitorSlotEdit = async function (rowIdx, column, value, projectId, slotIdx = 0, action = 'edit') {
    T.editingCellKey = '';
    const r = Number(rowIdx);
    const s = Number.isFinite(Number(slotIdx)) ? Number(slotIdx) : 0;
    const pid = String(projectId || '').trim();
    try {
      const res = await T.tiziPost('cell', {
        sheet: '杆塔明细表',
        row: Number.isFinite(r) ? r : 0,
        column,
        value,
        action,
        project_id: pid,
        slot_idx: s,
      });
      if (res && res.cell) {
        const mergedCell = { ...res.cell.prov, value: res.cell.value, status: res.cell.status, revised: res.cell.revised, old: res.cell.old };
        mergedCell.status = normalizeCellStatus(mergedCell);
        T.selectedCell = {
          sheet: '杆塔明细表',
          row: Number.isFinite(r) ? r : 0,
          column,
          tower: res.cell.tower ? `${res.cell.tower} · 在线监测#${s + 1}` : `在线监测#${s + 1}`,
          cell: mergedCell,
          project_id: pid,
          monitor_slot: s,
          slot_idx: s,
        };
      }
      toast(action === 'confirm' ? '已确认在线监测项（标绿）' : (res?.changed === false ? '值未变化' : '已保存单项工程在线监测修订'));
      await T.loadStatus(true);
      return res;
    } catch (e) {
      toast(e.message || '保存在线监测失败');
      T.renderPane();
      return null;
    }
  };

  T.modifyCrossing = async function (rowIdx, op, crossingIdx = null, data = null) {
    T.editingCellKey = '';
    const r = Number(rowIdx);
    if (!Number.isFinite(r)) return null;
    try {
      const body = { row: r, op };
      if (crossingIdx !== null && crossingIdx !== undefined && Number.isFinite(Number(crossingIdx))) {
        body.crossing_idx = Number(crossingIdx);
      }
      if (data && typeof data === 'object') body.data = data;
      const res = await T.tiziPost('crossing', body);
      const msg = op === 'add'
        ? '已为本基杆塔新增一条同塔跨越续行'
        : (op === 'delete' ? '已删除同塔跨越续行并重算小计' : '已保存同塔跨越修订并重算小计');
      toast(msg);
      await T.loadStatus(true);
      return res;
    } catch (e) {
      toast(e.message || '更新同塔交叉跨越失败');
      T.renderPane();
      return null;
    }
  };

  T.syncTerrainFromStringing = async function (projectId) {
    const pid = String(projectId || '').trim();
    if (!pid) return;
    try {
      await T.tiziPost('meta', {
        sheet: '基本信息',
        project_id: pid,
        sync_terrain_from_stringing: true,
      });
      toast('已将该单项工程的架线地形比例同步至运输地形与杆塔地形');
      await T.loadStatus(true);
    } catch (e) {
      toast(e.message || '同步三类地形失败');
    }
  };

  T.saveSheetMeta = async function (sheet, metaKey, metaValue, action = 'edit', projectId = '') {
    const targetSheet = sheet || T.activeSheet;
    const pid = String(projectId || '').trim();
    try {
      let res;
      try {
        const payload = { sheet: targetSheet, meta_key: metaKey, meta_value: metaValue, action };
        if (pid) payload.project_id = pid;
        if (metaKey === 'terrain_blocks' || metaKey === 'generator_transfer') {
          payload[metaKey] = metaValue;
        }
        res = await T.tiziPost('meta', payload);
      } catch (err) {
        // 兼容回退至 cell 扩展动作
        res = await T.tiziPost('cell', {
          sheet: targetSheet, row: 0, column: `__meta__:${metaKey}`,
          meta_key: metaKey, meta_value: metaValue, action,
          ...(pid ? { project_id: pid } : {}),
        });
      }
      if (T.tableData && T.tableData.sheet === targetSheet && !pid) {
        T.tableData.meta = { ...(T.tableData.meta || {}), [metaKey]: metaValue };
      }
      toast(action === 'confirm' ? '已确认该专项区块数据' : '已保存专项区块修订并重算校验');
      await T.loadStatus(true);
      return res;
    } catch (e) {
      toast(e.message || '保存专项区块失败');
      return null;
    }
  };

  T.modifySheetRow = async function (action, rowIdx = null, opts = null) {
    if (T.activeSheet === '结构设备材料表') {
      return toast('《结构设备材料表》为院标固定 26 行格式，不可增删行');
    }
    if (action === 'delete_row') {
      if (rowIdx == null) return toast('请先单击选中要删除的数据行');
      if (!confirm(`确定删除《${T.activeSheet}》第 ${rowIdx + 1} 行？`)) return;
    }
    const mode = opts?.mode || (T.activeSheet === '基本信息' && action === 'insert_row' ? 'project' : '');
    const projectId = String(opts?.project_id || '').trim();
    try {
      const payload = { sheet: T.activeSheet, action, row: rowIdx };
      if (mode) payload.mode = mode;
      if (projectId) payload.project_id = projectId;
      try {
        await T.tiziPost('row', payload);
      } catch {
        await T.tiziPost('cell', { sheet: T.activeSheet, row: rowIdx ?? -1, column: '__row__', action, ...(mode ? { mode } : {}), ...(projectId ? { project_id: projectId } : {}) });
      }
      if (action === 'delete_row') T.selectedCell = null;
      const okMsg = action === 'delete_row'
        ? '已删除选中行并重算校验'
        : (mode === 'segment' ? '已为该单项工程新增一条线路类型' : (mode === 'project' ? '已新增独立单项工程' : '已在末尾新增空白待填行'));
      toast(okMsg);
      await T.loadStatus(true);
    } catch (e) {
      toast(e.message || '当前工作表暂不支持此行操作');
    }
  };

  const BASIC_SLOT_LABELS_IDX = [
    '线路类型一', '线路类型二', '线路类型三', '线路类型四',
    '线路类型五', '线路类型六', '线路类型七', '线路类型八',
    '线路类型九', '线路类型十', '线路类型十一', '线路类型十二',
  ];

  T.materializeBasicSlot = async function (projectId, slotIdx, colKey, value) {
    T.editingCellKey = '';
    const pid = String(projectId || '').trim();
    const col = String(colKey || '').trim();
    const rawVal = String(value ?? '').trim();
    if (!pid || !col || !rawVal) {
      T.renderPane();
      return null;
    }
    const idx = Number(slotIdx);
    const slotLabel = (Number.isInteger(idx) && idx >= 0 && idx < BASIC_SLOT_LABELS_IDX.length)
      ? BASIC_SLOT_LABELS_IDX[idx]
      : `线路类型${Number.isFinite(idx) ? idx + 1 : ''}`;
    const rowPayload = {};
    if (col !== '线路段名称') {
      rowPayload['线路段名称'] = slotLabel;
    }
    rowPayload[col] = rawVal;
    try {
      const res = await T.tiziPost('row', {
        sheet: '基本信息',
        action: 'insert_row',
        mode: 'segment',
        project_id: pid,
        slot_idx: Number.isFinite(idx) ? idx : undefined,
        slot_label: slotLabel,
        row: rowPayload,
        initial_out: rowPayload,
      });
      toast(`已新增「${rowPayload['线路段名称'] || rawVal}」并写入「${col}」`);
      await T.loadStatus(true);
      const newRowIdx = res?.row_idx ?? res?.row;
      if (newRowIdx !== undefined && newRowIdx !== null && T.tableData?.rows) {
        const hit = T.tableData.rows.find(r => r.row === Number(newRowIdx));
        if (hit) {
          T.selectedCell = {
            sheet: '基本信息',
            row: hit.row,
            column: col,
            tower: hit.cells?.['单项工程名称']?.value || hit.cells?.['线路段名称']?.value || hit.row_id || '',
            cell: hit.cells?.[col],
            project_id: pid,
          };
          T.activeEvIndex = 0;
          T.renderPane();
        }
      }
      return res;
    } catch (e) {
      toast(e.message || '写入母版空槽位失败');
      T.renderPane();
      return null;
    }
  };

  T.materializeFoundationLibSlot = async function (slotIdx, colKey, value) {
    T.editingCellKey = '';
    T.flibPrefillModel = '';
    const col = String(colKey || '').trim();
    const rawVal = String(value ?? '').trim();
    if (!col || !rawVal) {
      T.renderPane();
      return null;
    }
    const rowPayload = { [col]: rawVal };
    try {
      const res = await T.tiziPost('row', {
        sheet: '基础库',
        action: 'insert_row',
        row: rowPayload,
      });
      toast(`已在《基础库》录入「${col} = ${rawVal}」（联动校验与导出已自动更新）`);
      await T.loadStatus(true);
      const newRowIdx = res?.row_idx ?? res?.row;
      if (newRowIdx !== undefined && newRowIdx !== null && T.tableData?.rows) {
        const hit = T.tableData.rows.find(r => r.row === Number(newRowIdx)) || T.tableData.rows[T.tableData.rows.length - 1];
        if (hit) {
          T.selectedCell = {
            sheet: '基础库',
            row: hit.row,
            column: col,
            tower: hit.cells?.['基础型号']?.value || hit.row_id || '',
            cell: hit.cells?.[col],
          };
          T.activeEvIndex = 0;
          T.renderPane();
        }
      }
      return res;
    } catch (e) {
      toast(e.message || '写入《基础库》模板空槽失败');
      T.renderPane();
      return null;
    }
  };

  T.revertEdits = async function (row = null, column = null, sheet = null) {
    const targetSheet = sheet || T.activeSheet;
    if (row === null && !confirm(`确定撤销《${targetSheet}》全部人工修订并恢复机器原值？`)) return;
    try {
      const body = row === null ? { sheet: targetSheet } : { sheet: targetSheet, row, column };
      const res = await T.tiziPost('cell/revert', body);
      toast(`已撤销 ${res.reverted} 处人工修订`);
      await T.loadStatus(true);
      if (T.selectedCell && T.selectedCell.sheet === T.activeSheet) {
        try {
          const c = await T.tiziGet(`cell?sheet=${encodeURIComponent(T.activeSheet)}&row=${T.selectedCell.row}&column=${encodeURIComponent(T.selectedCell.column)}`);
          T.selectedCell.cell = { ...c.prov, value: c.value, status: c.status, revised: c.revised, old: c.old };
        } catch {}
      }
      T.renderPane();
    } catch (e) {
      toast(e.message);
    }
  };

  T.jumpNextPending = async function (dir = 1) {
    const step = dir < 0 ? -1 : 1;
    const rows = T.tableData?.rows || [];
    const cols = (T.tableData?.columns || []).map(c => c.key);
    const pageItems = collectPagePendingItems(rows, cols);
    const curSel = (T.selectedCell && T.selectedCell.sheet === T.activeSheet) ? T.selectedCell : null;

    if (pageItems.length) {
      let curIdx = curSel ? pageItems.findIndex(x => x.row === curSel.row && x.column === curSel.column) : -1;
      const nextIdx = curIdx >= 0 ? curIdx + step : (step > 0 ? 0 : pageItems.length - 1);
      if (nextIdx >= 0 && nextIdx < pageItems.length) {
        const target = pageItems[nextIdx];
        const targetPid = String(target.rowObj?.project_id || '').trim();
        const expanded = ((T.activeSheet === '杆塔明细表' || T.activeSheet === '基础明细表' || GROUPED_AUX_SHEETS.has(T.activeSheet)) && targetPid) ? T.ensureProjectExpanded(targetPid) : false;
        T.selectedCell = {
          sheet: T.activeSheet,
          row: target.row,
          column: target.column,
          tower: rowAnchorText(target.rowObj),
          cell: target.rowObj.cells[target.column],
          ...(targetPid ? { project_id: targetPid } : {}),
        };
        T.activeEvIndex = 0;
        if (expanded) T.renderPane();
        else T.updateSelectionUI();
        if (typeof T.flushDeferredTableChunks === 'function') T.flushDeferredTableChunks();
        const tdEl = T.paneEl?.querySelector(
          `.tizi-table td[data-row="${target.row}"][data-col="${CSS.escape(target.column)}"], .tizi-form-field[data-row="${target.row}"][data-col="${CSS.escape(target.column)}"]`
        );
        tdEl?.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' });
        return;
      }
    }

    // 当前页已到尽头或当前页无待审项：跨分页扫描整张表
    try {
      const scanParams = new URLSearchParams({
        sheet: T.activeSheet,
        show_defaults: (isAlwaysDefaultsSheet(T.activeSheet) || T.showDefaults) ? '1' : '0',
        offset: '0',
        limit: '500',
        filter: 'pending',
        q: T.tableSearch || '',
      });
      if (T.activeProjectFilter && T.activeProjectFilter !== 'all') {
        scanParams.set('project_id', T.activeProjectFilter);
      }
      const scanTd = await T.tiziGet('table?' + scanParams.toString());
      const scanCols = (scanTd.columns || []).map(c => c.key);
      const allPendingRows = (scanTd.rows || []).map(r => {
        const cells = {};
        for (const [k, c] of Object.entries(r.cells || {})) cells[k] = { ...c, status: normalizeCellStatus(c) };
        return { ...r, cells };
      });
      const sheetItems = collectPagePendingItems(allPendingRows, scanCols);
      if (sheetItems.length) {
        let pick = sheetItems[step > 0 ? 0 : sheetItems.length - 1];
        if (curSel) {
          if (step > 0) {
            pick = sheetItems.find(x => x.row > curSel.row || (x.row === curSel.row && scanCols.indexOf(x.column) > scanCols.indexOf(curSel.column))) || sheetItems[0];
          } else {
            const rev = [...sheetItems].reverse();
            pick = rev.find(x => x.row < curSel.row || (x.row === curSel.row && scanCols.indexOf(x.column) < scanCols.indexOf(curSel.column))) || rev[0];
          }
        }
        await T.jumpToSheetCell(T.activeSheet, pick.row, pick.column, T.splitPdfMode);
        toast(`已跨页定位：《${T.activeSheet}》第 ${pick.row + 1} 行 · ${pick.column}`);
        return;
      }
    } catch {}

    // 当前整表已无待审项：按【核心四表 → 实验辅助五表】顺序跨表巡检下一张含待审/冲突的表
    const orderedNames = [...CORE_SHEETS, ...AUX_SHEETS];
    const sheetsMeta = T.statusData?.sheets || T.tableData?.sheets || [];
    const curSheetIdx = Math.max(0, orderedNames.indexOf(T.activeSheet));
    for (let offset = 1; offset <= orderedNames.length; offset++) {
      const idx = (curSheetIdx + offset * (step > 0 ? 1 : -1) + orderedNames.length * 2) % orderedNames.length;
      const candName = orderedNames[idx];
      if (candName === T.activeSheet) continue;
      const sm = sheetsMeta.find(s => s.name === candName);
      if (sm && (Number(sm.pending || 0) + Number(sm.conflict || 0) + Number(sm.ai_pending || 0)) > 0) {
        await T.switchSheet(candName);
        toast(`《${T.activeSheet}》有待复核项，已自动跨表跳转`);
        await T.jumpNextPending(step);
        return;
      }
    }
    toast('全工作簿所有待复核与冲突单元格均已核清！');
  };

  // ---- 导出/下载进度条（右下角悬浮） ----
  T.exportProgress = (function () {
    let box = null, timer = null, t0 = 0, hideT = null;
    function ensure() {
      if (box) return box;
      box = document.createElement('div');
      box.style.cssText = 'position:fixed;right:20px;bottom:20px;z-index:9999;min-width:280px;max-width:380px;padding:12px 14px;background:#fff;border:1px solid #dce3dd;border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.14);font-size:13px;display:none';
      box.innerHTML = '<div class="tzp-title" style="font-weight:600;margin-bottom:6px"></div>'
        + '<div style="height:6px;background:#e3efe8;border-radius:3px;overflow:hidden"><div class="tzp-bar" style="height:100%;width:0;background:#24745b;transition:width .2s"></div></div>'
        + '<div class="tzp-msg" style="margin-top:6px;color:#6f8678;font-size:12px"></div>';
      document.body.appendChild(box);
      return box;
    }
    function set(title, msg, pct, color) {
      const b = ensure();
      clearTimeout(hideT);
      b.style.display = 'block';
      b.querySelector('.tzp-title').textContent = title;
      b.querySelector('.tzp-msg').textContent = msg || '';
      const bar = b.querySelector('.tzp-bar');
      bar.style.background = color || '#24745b';
      if (pct == null) {            // 不确定进度：往复动画
        bar.style.width = '40%';
        bar.style.animation = 'tziIndet 1.1s ease-in-out infinite alternate';
      } else {
        bar.style.animation = 'none';
        bar.style.width = Math.max(0, Math.min(100, pct)) + '%';
      }
    }
    if (!document.getElementById('tziIndetStyle')) {
      const st = document.createElement('style');
      st.id = 'tziIndetStyle';
      st.textContent = '@keyframes tziIndet{from{margin-left:0}to{margin-left:60%}}';
      document.head.appendChild(st);
    }
    return {
      // 阶段进度：steps 为阶段文案数组，按已用时间推进（后端为同步生成，无逐步回调）
      start(title, steps) {
        t0 = Date.now();
        clearInterval(timer);
        const tick = () => {
          const sec = Math.floor((Date.now() - t0) / 1000);
          const idx = Math.min(steps.length - 1, Math.floor(sec / 2));
          set(title, `${steps[idx]}（已用 ${sec}s）`, null);
        };
        tick();
        timer = setInterval(tick, 500);
      },
      update(title, msg, pct) { clearInterval(timer); set(title, msg, pct); },
      done(title, msg) {
        clearInterval(timer);
        set(title, msg, 100, '#24745b');
        hideT = setTimeout(() => { if (box) box.style.display = 'none'; }, 3000);
      },
      fail(title, msg) {
        clearInterval(timer);
        set(title, msg, 100, '#bc625c');
        hideT = setTimeout(() => { if (box) box.style.display = 'none'; }, 6000);
      },
    };
  })();

  // 下载：带进度，文件名取服务端 Content-Disposition（中文名称_日期）
  T.downloadWithProgress = async function (url, fallbackName) {
    const P = T.exportProgress;
    const title = '下载：' + (fallbackName || '文件');
    P.start(title, ['正在生成并准备文件…', '文件较大，仍在生成…']);
    try {
      const resp = await fetch(T.withSidUrl(url));
      if (!resp.ok) {
        let m = `HTTP ${resp.status}`;
        try { m = (await resp.json()).error || m; } catch (_) {}
        throw new Error(m);
      }
      let name = fallbackName || 'download';
      const cd = resp.headers.get('Content-Disposition') || '';
      const m1 = /filename\*=UTF-8''([^;]+)/i.exec(cd);
      if (m1) { try { name = decodeURIComponent(m1[1]); } catch (_) {} }
      const total = Number(resp.headers.get('Content-Length') || 0);
      const reader = resp.body.getReader();
      const chunks = [];
      let got = 0;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        got += value.length;
        if (total) P.update('下载：' + name, `已下载 ${(got / 1024).toFixed(0)} / ${(total / 1024).toFixed(0)} KB`, got / total * 100);
        else P.update('下载：' + name, `已下载 ${(got / 1024).toFixed(0)} KB`, null);
      }
      const blob = new Blob(chunks, { type: resp.headers.get('Content-Type') || 'application/octet-stream' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = name;
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
      P.done('下载完成', name);
    } catch (e) {
      P.fail('下载失败', e.message || String(e));
    }
  };
  if (!window.__tiziDlBound) {
    window.__tiziDlBound = true;
    document.addEventListener('click', (ev) => {
      const a = ev.target.closest && ev.target.closest('a[data-tizi-dl]');
      if (!a) return;
      ev.preventDefault();
      T.downloadWithProgress(a.getAttribute('href'), a.getAttribute('download') || '');
    });
  }

  T.runExport = async function (downloadAfter = false) {
    const P = T.exportProgress;
    const btn = T.paneEl?.querySelector('#tiziExportBtn, #tiziSaveDraftBtn');
    if (btn) { btn.disabled = true; btn.dataset.txt = btn.textContent; btn.textContent = '保存中…'; }
    P.start('导出工作草稿', [
      '正在保存工作草稿与复核记录…',
    ]);
    try {
      const res = await T.tiziPost('export', {
        mode: 'draft',
        split_by_project: T.exportSplitByProject,
        include_aux_sheets: T.exportIncludeAuxSheets,
      });
      const splitSuggs = res?.unassigned_struct_suggestions || res?.split_meta?.unassigned_struct_suggestions;
      if (Array.isArray(splitSuggs)) T.lastSplitExportSuggestions = splitSuggs;
      const suggHint = Array.isArray(splitSuggs) && splitSuggs.length ? `；含 ${splitSuggs.length} 项未拆分结构材料分摊建议` : '';
      const warn = (res.warnings || []).length ? `（提示：${res.warnings.join('；')}）` : '';
      P.done('草稿已生成', `共 ${(res.exports || []).length} 个文件${suggHint}${warn}`);
      await T.loadStatus(false);
      if (typeof refresh === 'function') refresh(true);
      if (downloadAfter) {
        await T.downloadWithProgress('/api/tizi/download?file=tizi_draft.xlsx', '提资单_工作草稿.xlsx');
      }
    } catch (e) {
      P.fail('草稿导出失败', e.message || String(e));
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = btn.dataset.txt || '生成工作草稿'; }
    }
  };

  T.approveAndExportFormal = async function (opts = {}) {
    if (T.approvingExport || T.hitlSubmitting) return false;
    const P = T.exportProgress;
    T.approvingExport = true;
    T.renderPane();
    try {
      // 拉取实时全量复核队列，避免 40 条截断漏签 P1 导致死循环
      let rq = null;
      try {
        rq = await T.tiziGet('review-queue');
        if (rq?.review_queue) T.fullReviewQueue = rq.review_queue;
      } catch {}
      const gate = rq?.export_gate || T.statusData?.hitl_review?.export_gate || {};
      const allItems = rq?.review_queue?.items || T.statusData?.hitl_review?.items || [];
      const p0Items = allItems.filter(x => x.priority === 'P0');
      const p1Items = allItems.filter(x => x.priority === 'P1' && x.row_idx != null);

      if (p0Items.length > 0) {
        toast(`仍有 ${p0Items.length} 处 P0 多源冲突待人工裁决，已为您定位首处冲突格`);
        const firstP0 = p0Items[0];
        if (firstP0?.sheet) {
          await T.jumpToSheetCell(firstP0.sheet, firstP0.row_idx ?? 0, firstP0.col_key || '', true);
        }
        return false;
      }

      if (p1Items.length > 0 && !opts.silentConfirmP1) {
        const auxNote = '九张核心业务表';
        const splitNote = T.exportSplitByProject ? '按独立单项工程分卷' : '合卷输出';
        if (!confirm(`即将批量签认当前 ${p1Items.length} 项待核条目并生成正式提资包（${auxNote} · ${splitNote}）。确认签批并导出？`)) {
          return false;
        }
      }

      P.start('复核签批并生成正式提资包', [
        '正在写入人工复核签认记录并执行导出防火墙校验…',
        '正在生成院标标准导入版、复核溯源版及单项工程分卷…',
      ]);

      const decisions = p1Items.map(x => ({
        sheet: x.sheet,
        row_idx: x.row_idx,
        col_key: x.col_key,
        action: 'confirm',
      }));

      const tz = T.tiziSummary();
      const signoffNote = String(opts.signoff_note ?? opts.signoffNote ?? '').trim();
      let exportedOk = false;
      if (tz.status === 'paused_hitl' || decisions.length > 0 || signoffNote) {
        const resumeBody = {
          decisions,
          approve_export: true,
          promote_memory: T.hitlPromoteMem,
          allow_draft_skip: false,
          split_by_project: T.exportSplitByProject,
          include_aux_sheets: T.exportIncludeAuxSheets,
          notify_chat: true,
        };
        if (signoffNote) resumeBody.signoff_note = signoffNote;
        const res = await T.tiziPost('resume', resumeBody);
        const resSuggs = res?.unassigned_struct_suggestions || res?.split_meta?.unassigned_struct_suggestions;
        if (Array.isArray(resSuggs)) T.lastSplitExportSuggestions = resSuggs;
        if (res?.graph?.status === 'paused_hitl') {
          const latestRq = await T.tiziGet('review-queue').catch(() => null);
          const msg = latestRq?.export_gate?.message || gate?.message || '仍有阻断门禁项待处理，请查看「校验与导出」明细';
          P.fail('门禁拦截未放行', msg);
          T.switchTiziTab('delivery', true);
          return false;
        }
        if (Array.isArray(res?.exports) && res.exports.some(f => f.name === 'tizi_standard.xlsx')) {
          exportedOk = true;
        }
      }

      if (!exportedOk) {
        const expRes = await T.tiziPost('export', {
          mode: 'formal',
          approve: true,
          split_by_project: T.exportSplitByProject,
          include_aux_sheets: T.exportIncludeAuxSheets,
          notify_chat: true,
        });
        const expSuggs = expRes?.unassigned_struct_suggestions || expRes?.split_meta?.unassigned_struct_suggestions;
        if (Array.isArray(expSuggs)) T.lastSplitExportSuggestions = expSuggs;
        exportedOk = Array.isArray(expRes?.exports) && expRes.exports.length > 0;
      }

      await T.loadStatus(true);
      if (typeof refresh === 'function') await refresh(true);
      if (!exportedOk || !T.hasFormalExports()) throw Error('当前数据版本未生成完整正式提资包，请检查审核门禁和文件生成结果。');
      P.done('正式提资包已签批生成', '标准导入版与复核溯源版已更新至最新修订版本');

      if (opts.downloadMode === 'standard') {
        await T.downloadWithProgress('/api/tizi/export?mode=standard', '提资单_标准导入版.xlsx');
      } else if (opts.downloadMode === 'audit') {
        await T.downloadWithProgress('/api/tizi/export?mode=audit', '提资单_复核溯源版.xlsx');
      } else if (opts.openDelivery) {
        T.switchTiziTab('delivery', true);
      }
      return true;
    } catch (e) {
      P.fail('签批导出未通过', e.message || String(e));
      return false;
    } finally {
      T.approvingExport = false;
      T.renderPane();
      if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
    }
  };

  function sheetHasFilterMatch(sheetMeta, mode) {
    if (!sheetMeta || Number(sheetMeta.rows || 0) <= 0) return false;
    if (mode === 'conflict') return Number(sheetMeta.conflict || 0) > 0;
    if (mode === 'pending' || mode === 'ai_pending') {
      return (Number(sheetMeta.pending || 0) + Number(sheetMeta.ai_pending || 0)) > 0;
    }
    if (mode === 'blank') {
      const totalCore = Number(sheetMeta.rows || 0) * Number(sheetMeta.core_cols || 0);
      if (totalCore > 0 && Number(sheetMeta.filled || 0) < totalCore) return true;
      return sheetMeta.coverage != null && Number(sheetMeta.coverage) < 100;
    }
    return true;
  }

  function pickSheetForFilterMode(mode, preferredSheet) {
    const sheets = T.statusData?.sheets || T.tableData?.sheets || [];
    const pref = String(preferredSheet || '').trim();
    if (pref) {
      const prefMeta = sheets.find(s => s.name === pref);
      if (sheetHasFilterMatch(prefMeta, mode)) return pref;
    }
    // 优先在核心四表中寻找含匹配项的首张工作表，其次实验辅助五表
    const ordered = [
      ...CORE_SHEETS.map(n => sheets.find(s => s.name === n)).filter(Boolean),
      ...sheets.filter(s => !CORE_SHEETS.includes(s.name)),
    ];
    const hit = ordered.find(s => sheetHasFilterMatch(s, mode));
    if (hit) return hit.name;
    return pref || '杆塔明细表';
  }

  function cellHasPdfEvidence(cell) {
    if (!cell || typeof cell !== 'object') return false;
    if (cell.locate_rel && String(cell.locate_rel).toLowerCase().endsWith('.pdf')) return true;
    if (cell.rel && String(cell.rel).toLowerCase().endsWith('.pdf') && cell.page) return true;
    if (Array.isArray(cell.evidences)) {
      return cell.evidences.some(e => e?.file && String(e.file).toLowerCase().endsWith('.pdf') && e?.page);
    }
    return false;
  }

  function findFirstMatchingCell(rows, columns, filterMode, preferPdf = false) {
    const cols = (Array.isArray(columns) && columns.length) ? columns : [];
    let firstAny = null;
    for (const r of (rows || [])) {
      for (const col of cols) {
        const c = r.cells?.[col.key];
        if (!cellMatchesSheetFilter(c, filterMode, col, r)) continue;
        const candidate = { rowObj: r, colKey: col.key, cell: c };
        if (!firstAny) firstAny = candidate;
        if (!preferPdf || cellHasPdfEvidence(c)) return candidate;
      }
    }
    return firstAny;
  }

  /**
   * 中栏决策卡 → 右侧精确定位与状态筛选联动入口
   * @param {{ mode: 'conflict'|'pending'|'blank'|'check'|'sheet', sheet?: string, checkCode?: string, openPdf?: boolean, resetFilter?: boolean }} opts
   */
  T.openRightReviewFilter = async function (opts = {}) {
    const cfg = (opts && typeof opts === 'object') ? opts : {};
    const rawMode = String(cfg.mode || 'sheet').trim().toLowerCase();
    const mode = rawMode === 'ai_pending' ? 'pending' : rawMode;

    T.tabChosenByUser = true;
    if (typeof view !== 'undefined' && view !== 'drawing' && typeof switchView === 'function') {
      switchView('drawing');
    }
    if (typeof togglePanel === 'function') togglePanel(true);
    if (!T.statusData) {
      await T.loadStatus(false);
    }

    if (mode === 'check') {
      await T.switchTiziTab('delivery', true);
      const checkCode = String(cfg.checkCode || '').trim().toUpperCase();
      if (checkCode) {
        requestAnimationFrame(() => {
          const pane = T.paneEl;
          if (!pane) return;
          const escCode = typeof CSS !== 'undefined' && CSS.escape ? CSS.escape(checkCode) : checkCode.replace(/"/g, '\\"');
          const chkRow = pane.querySelector(`tr[data-chk-code="${escCode}"]`);
          const diagItem = Array.from(pane.querySelectorAll('.tizi-diag-item')).find(el => {
            const codeEl = el.querySelector('.tizi-diag-code');
            return codeEl && codeEl.textContent.trim().toUpperCase() === checkCode;
          }) || null;
          const primaryTarget = chkRow || diagItem;
          if (primaryTarget) {
            primaryTarget.scrollIntoView({ behavior: 'smooth', block: 'center' });
          }
          if (chkRow) flashDomElement(chkRow);
          if (diagItem) flashDomElement(diagItem);
        });
      }
      return true;
    }

    if (mode === 'conflict' || mode === 'pending' || mode === 'blank') {
      const targetSheet = pickSheetForFilterMode(mode, cfg.sheet);
      T.activeTab = 'table';
      T.tabChosenByUser = true;
      T.activeSheet = targetSheet;
      T.sheetCellFilter = mode;
      T.matCategoryFilter = 'all';
      T.matUnitWtAnomalyOnly = false;
      T.tableSearch = '';
      T.tablePage = 0;
      T.selectedCell = null;
      T.editingCellKey = '';
      T.activeEvIndex = 0;
      if (cfg.openPdf === true) T.splitPdfMode = true;
      T.applyVisibility();
      T.renderTabs();
      await T.loadTable();

      const rows = T.tableData?.rows || [];
      const cols = T.tableData?.columns || (T.tableData?.targets || []).map(k => ({ key: k, label: k }));
      const match = findFirstMatchingCell(rows, cols, mode, cfg.openPdf === true);
      if (match) {
        const matchPid = String(match.rowObj?.project_id || '').trim();
        if ((T.activeSheet === '杆塔明细表' || T.activeSheet === '基础明细表' || GROUPED_AUX_SHEETS.has(T.activeSheet)) && matchPid) T.ensureProjectExpanded(matchPid);
        T.selectedCell = {
          sheet: T.activeSheet,
          row: match.rowObj.row,
          column: match.colKey,
          tower: rowAnchorText(match.rowObj),
          cell: match.cell,
          ...(matchPid ? { project_id: matchPid } : {}),
        };
        T.activeEvIndex = 0;
        T.renderPane();
        if (typeof T.flushDeferredTableChunks === 'function') T.flushDeferredTableChunks();
        requestAnimationFrame(() => {
          const escCol = typeof CSS !== 'undefined' && CSS.escape ? CSS.escape(match.colKey) : match.colKey.replace(/"/g, '\\"');
          const el = T.paneEl?.querySelector(
            `.tizi-table td[data-row="${match.rowObj.row}"][data-col="${escCol}"], .tizi-form-field[data-row="${match.rowObj.row}"][data-col="${escCol}"]`
          );
          if (el) {
            el.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' });
            flashDomElement(el);
          }
        });
      } else {
        const modeLbl = { conflict: '冲突', pending: 'AI待核', blank: '留空' }[mode] || mode;
        if (typeof toast === 'function') toast(`当前《${T.activeSheet}》无匹配「${modeLbl}」的单元格`);
      }
      return true;
    }

    // mode === 'sheet'（默认）
    const targetSheet = String(cfg.sheet || T.activeSheet || '杆塔明细表').trim();
    const shouldReset = cfg.resetFilter !== false;
    T.activeTab = 'table';
    T.tabChosenByUser = true;
    if (cfg.openPdf === true) T.splitPdfMode = true;
    if (shouldReset) {
      T.sheetCellFilter = 'all';
      T.matCategoryFilter = 'all';
      T.matUnitWtAnomalyOnly = false;
      T.tableSearch = '';
      T.tablePage = 0;
    }
    if (targetSheet && targetSheet !== T.activeSheet) {
      T.activeSheet = targetSheet;
      T.matCategoryFilter = 'all';
      T.matUnitWtAnomalyOnly = false;
      T.tablePage = 0;
      T.selectedCell = null;
      T.editingCellKey = '';
      T.activeEvIndex = 0;
    }
    T.applyVisibility();
    T.renderTabs();
    await T.loadTable();
    if (cfg.openPdf === true && !T.selectedCell && (T.tableData?.rows || []).length) {
      const r0 = T.tableData.rows[0];
      const cols = T.tableData.columns || [];
      const c0 = cols[1]?.key || cols[0]?.key || '';
      if (c0 && r0.cells?.[c0]) {
        T.selectedCell = { sheet: T.activeSheet, row: r0.row, column: c0, tower: rowAnchorText(r0), cell: r0.cells[c0] };
        T.activeEvIndex = 0;
        T.renderPane();
      }
    }
    return true;
  };

  T.jumpToSheetCell = async function (sheetName, rowIdx = null, colKey = '', openSplit = false) {
    if (view !== 'drawing') switchView('drawing');
    if (typeof togglePanel === 'function') togglePanel(true);
    T.activeTab = 'table';
    T.tabChosenByUser = true;
    if (openSplit) T.splitPdfMode = true;
    T.applyVisibility();
    T.renderTabs();
    if (sheetName && sheetName !== T.activeSheet) {
      T.activeSheet = sheetName;
      if (sheetName !== '基本信息') T.TABLE_LIMIT = T.getTableLimit(sheetName);
      T.tableFilter = 'all';
      T.matCategoryFilter = 'all';
      T.matUnitWtAnomalyOnly = false;
      T.tableSearch = '';
      T.tablePage = 0;
      T.selectedCell = null;
      T.editingCellKey = '';
      T.activeEvIndex = 0;
    }
    const effLimit = T.getTableLimit(T.activeSheet);
    if (rowIdx !== null && rowIdx !== undefined && rowIdx !== '') {
      const rNum = Number(rowIdx);
      if (!Number.isNaN(rNum)) {
        T.tablePage = (T.activeSheet === '杆塔明细表' || T.activeSheet === '基础明细表' || T.activeSheet === '勘测信息一览表') ? 0 : Math.floor(rNum / effLimit);
      }
    }
    await T.loadTable();
    let rows = T.tableData?.rows || [];
    let targetRow = null;
    if (rowIdx !== null && rowIdx !== undefined && rowIdx !== '') {
      targetRow = rows.find(x => x.row === Number(rowIdx));
      if (!targetRow && (T.activeSheet === '杆塔明细表' || T.activeSheet === '基础明细表' || T.activeSheet === '勘测信息一览表') && (T.tableData?.filtered_total || 0) > rows.length) {
        const rNum = Number(rowIdx);
        if (!Number.isNaN(rNum)) {
          T.tablePage = Math.floor(rNum / effLimit);
          await T.loadTable();
          rows = T.tableData?.rows || [];
          targetRow = rows.find(x => x.row === rNum) || null;
        }
      }
    }
    if (!targetRow && rows.length && openSplit) {
      targetRow = rows[0];
    }
    if (targetRow) {
      const targetPid = String(targetRow.project_id || '').trim();
      if ((T.activeSheet === '杆塔明细表' || T.activeSheet === '基础明细表' || GROUPED_AUX_SHEETS.has(T.activeSheet)) && targetPid) T.ensureProjectExpanded(targetPid);
      const col = colKey || (T.tableData?.columns?.[1]?.key || T.tableData?.columns?.[0]?.key || '');
      if (col && targetRow.cells?.[col]) {
        const anchor = targetRow.cells?.['杆塔号']?.value || targetRow.cells?.['基础型号']?.value || targetRow.cells?.['线路段名称']?.value || targetRow.row_id || '';
        T.selectedCell = {
          sheet: T.activeSheet,
          row: targetRow.row,
          column: col,
          tower: anchor,
          cell: targetRow.cells[col],
          ...(targetPid ? { project_id: targetPid } : {}),
        };
        T.activeEvIndex = 0;
        T.renderPane();
        if (typeof T.flushDeferredTableChunks === 'function') T.flushDeferredTableChunks();
        const el = T.paneEl?.querySelector(
          `.tizi-table td[data-row="${targetRow.row}"][data-col="${CSS.escape(col)}"], .tizi-form-field[data-row="${targetRow.row}"][data-col="${CSS.escape(col)}"]`
        );
        el?.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' });
      }
    }
  };

  T.openTableAiBar = async function (opts = {}) {
    const targetSheet = opts.sheet || T.activeSheet || '杆塔明细表';
    if (view !== 'drawing') switchView('drawing');
    if (typeof togglePanel === 'function') togglePanel(true);
    T.activeTab = 'table';
    T.tabChosenByUser = true;
    T.aiBarOpen = true;
    T.aiDrawerDismissedPropId = '';
    T.aiBarMsg = '';
    if (opts.col) T.aiBarTargetCol = opts.col;
    else if (T.selectedCell && T.selectedCell.sheet === targetSheet && T.selectedCell.column) {
      T.aiBarTargetCol = T.selectedCell.column;
    }
    if (opts.scope) {
      T.aiBarScope = opts.scope;
    } else if (opts.col) {
      T.aiBarScope = 'column';
    } else if (T.selectedCell && T.selectedCell.sheet === targetSheet) {
      T.aiBarScope = 'cell';
    } else {
      T.aiBarScope = 'sheet';
    }
    if (opts.prefill !== undefined) T.aiBarDraft = String(opts.prefill);
    T.applyVisibility();
    T.renderTabs();
    if (targetSheet && targetSheet !== T.activeSheet) {
      T.activeSheet = targetSheet;
      T.tableFilter = 'all';
      T.matCategoryFilter = 'all';
      T.matUnitWtAnomalyOnly = false;
      T.tableSearch = '';
      T.tablePage = 0;
      T.selectedCell = null;
      T.editingCellKey = '';
      T.activeEvIndex = 0;
      await T.loadTable();
    } else if (!T.tableData && T.hasRows()) {
      await T.loadTable();
    } else {
      T.renderPane();
    }
    if (opts.focus !== false) {
      requestAnimationFrame(() => {
        const inp = T.paneEl?.querySelector('#tiziAiBarInput');
        if (inp) {
          inp.focus();
          try { inp.setSelectionRange(inp.value.length, inp.value.length); } catch {}
        }
      });
    }
  };

  T.submitTableAiBar = async function (customText) {
    if (T.aiBarLoading) return;
    const raw = String(customText !== undefined ? customText : T.aiBarDraft).trim();
    if (!raw) return toast('请先输入修改或图纸提取规则');
    const sheet = T.activeSheet || '杆塔明细表';
    const sel = (T.selectedCell && T.selectedCell.sheet === sheet) ? T.selectedCell : null;
    const col = T.aiBarTargetCol || sel?.column || '';
    let finalText = raw;
    if (!raw.startsWith('@') && !raw.includes(sheet)) {
      if (T.aiBarScope === 'cell' && sel) {
        finalText = `@${sheet} 第${sel.row + 1}行（${sel.tower || ''}）的「${sel.column}」单元格：${raw}`;
      } else if (T.aiBarScope === 'column' && col) {
        finalText = `@${sheet} 的「${col}」列：${raw}`;
      } else if (T.aiBarScope === 'filtered') {
        const fltTxt = { all: '全部', conflict: '冲突', pending: 'AI待核', ai_pending: 'AI待核', blank: '留空', revised: '已修订', drawing: '框选' }[T.tableFilter] || '当前筛选';
        const qTxt = T.tableSearch ? `（搜索「${T.tableSearch}」）` : '';
        finalText = `@${sheet} 当前筛选「${fltTxt}」${qTxt}命中的行${col ? `「${col}」列` : ''}：${raw}`;
      } else {
        finalText = `@${sheet}：${raw}`;
      }
    }

    T.aiBarLoading = true;
    T.aiBarMsg = '';
    T.aiDrawerDismissedPropId = '';
    const scopeSummary = (T.aiBarScope === 'cell' && sel)
      ? `${sel.tower || `第${sel.row + 1}行`} · ${sel.column}`
      : (T.aiBarScope === 'column' && col ? `列「${col}」` : (T.aiBarScope === 'filtered' ? '当前筛选' : '整表'));
    T.aiDrawerHistory = (T.aiDrawerHistory || []).slice(-18).concat([{
      role: 'user',
      sheet,
      scopeLabel: scopeSummary,
      text: raw,
      time: new Date().toTimeString().slice(0, 5),
    }]);
    T.renderPane();
    try {
      const ui_context = {
        active_sheet: sheet,
        table_filter: T.tableFilter || 'all',
        table_search: T.tableSearch || '',
        ai_scope: T.aiBarScope || 'cell',
        locked_column: col || '',
        selected_cell: sel ? {
          sheet: sel.sheet,
          row: sel.row,
          column: sel.column,
          anchor: sel.tower || '',
          value: sel.cell?.value ?? null,
        } : null,
      };
      const res = await T.tiziPost('chat', { text: finalText, ui_context });
      if (res.intent === 'table_edit_clarify') {
        T.aiBarMsg = res.clarify_question || '请补充更具体的修改或提取规则。';
        T.aiDrawerHistory.push({ role: 'assistant', kind: 'warn', sheet, text: T.aiBarMsg });
      } else if (res.intent === 'table_edit_error') {
        T.aiBarMsg = res.message || '未能生成修改提案，请调整描述重试。';
        T.aiDrawerHistory.push({ role: 'assistant', kind: 'error', sheet, text: T.aiBarMsg });
      } else if (res.intent === 'table_edit_proposal') {
        const cnt = Number(res.proposal?.stats?.proposed_changes || 0);
        if (cnt === 0) {
          T.aiBarMsg = `按规则试算未产生需要变更的单元格${res.proposal?.extra_note ? `（${res.proposal.extra_note}）` : ''}。`;
          T.aiDrawerHistory.push({ role: 'assistant', kind: 'info', sheet, text: T.aiBarMsg });
        } else {
          T.aiBarDraft = '';
          T.aiBarMsg = '';
          toast(`已生成 ${cnt} 格修改预览，表格内已标出变更项，请确认写入`);
        }
      } else {
        T.aiBarDraft = '';
        if (res.reply || res.message) {
          T.aiDrawerHistory.push({ role: 'assistant', kind: 'info', sheet, text: String(res.reply || res.message) });
        }
      }
      if (typeof refresh === 'function') await refresh(true);
      await T.loadStatus(true);
    } catch (e) {
      T.aiBarMsg = e.message || String(e);
      T.aiDrawerHistory.push({ role: 'assistant', kind: 'error', sheet, text: T.aiBarMsg });
      toast(T.aiBarMsg);
    } finally {
      T.aiBarLoading = false;
      if (view === 'drawing' && T.activeTab === 'table') {
        T.renderPane();
        requestAnimationFrame(() => {
          const body = T.paneEl?.querySelector('#tiziAiDrawerBody');
          if (body) body.scrollTop = body.scrollHeight;
        });
      }
    }
  };

  T.promptAiEdit = function (prefillText = '', opts = {}) {
    return T.openTableAiBar({ ...opts, prefill: prefillText, focus: true });
  };

  // ---------- 解析引擎状态徽标与 Word 审计报告导出（完整管理面板已统一迁入「技能开发与管理」）
  T.syncExternalExtState = function (engines, mcp, skills) {
    if (engines) T.enginesStatus = engines;
    if (mcp) T.mcpServersData = mcp;
    if (skills) T.skillsCatalogData = skills;
    if (T.tabBarEl) T.renderTabs();
  };

  T.loadEnginesAndMcpStatus = async function () {
    try {
      const [engRes, mcpRes, skRes] = await Promise.allSettled([
        T.tiziGet('engines/status'),
        T.tiziGet('mcp/servers'),
        T.tiziGet('skills/catalog'),
      ]);
      if (engRes.status === 'fulfilled' && engRes.value) T.enginesStatus = engRes.value;
      if (mcpRes.status === 'fulfilled' && mcpRes.value) T.mcpServersData = mcpRes.value;
      if (skRes.status === 'fulfilled' && skRes.value) T.skillsCatalogData = skRes.value;
      T.renderTabs();
    } catch {
      // 忽略首次静默探测异常，不干扰主工作台
    }
  };

  T.exportAuditDocx = async function (opts = {}) {
    if (T.exportingAuditDocx) return null;
    const P = T.exportProgress;
    T.exportingAuditDocx = true;
    T.renderPane();
    P.start('生成 Word 提资审计报告', ['正在聚合 9 表汇总、CHK-01~17 校验与修订台账…']);
    try {
      const payload = {
        sid: T.sessionId,
        include_revisions: opts.include_revisions !== false,
      };
      if (opts.signoff_note) payload.signoff_note = String(opts.signoff_note);
      const res = await T.tiziPost('report/docx', payload);
      if (!res?.ok) throw new Error(res?.error || 'Word 审计报告生成失败');
      const sm = res.summary || {};
      const detail = `耗时 ${res.elapsed_ms || 0}ms · 校验通过 ${sm.chk_pass ?? 0}/${sm.chk_total ?? 0} · 待核 ${sm.unconfirmed_count ?? 0} 格`;
      P.done('Word 审计报告已生成', detail);
      if (res.download_url) {
        const dlName = `${res.project_name || '输变电工程'}_提资编制说明与校验审计报告.docx`;
        await T.downloadWithProgress(res.download_url, dlName);
      }
      return res;
    } catch (e) {
      P.fail('Word 审计报告生成失败', e.message || String(e));
      return null;
    } finally {
      T.exportingAuditDocx = false;
      T.renderPane();
    }
  };

  // 兼容别名：点击提资顶部徽标直接跳转统一「技能开发与管理 → 解析引擎与 MCP」
  T.openEngineMcpDrawer = function (section = 'engines') {
    if (typeof openSkillStudio === 'function') {
      openSkillStudio('tizi_ext', section || 'engines');
      return;
    }
    toast('请在左侧菜单打开「技能开发与管理」查看解析引擎与 MCP 服务');
  };

  T.closeEngineMcpDrawer = function () {
    if (typeof closeSkillStudio === 'function' && document.getElementById('skillStudio')?.open) {
      closeSkillStudio();
    }
  };

  // ---------- 接入 PowerCostingAI 装饰器链
  renderDrawing = function () {
    T.ensureWorkbench();
    T.applyVisibility();
    T.renderTabs();
    T.renderPane();
  };

  const prevSwitchView = switchView;
  switchView = function (v) {
    prevSwitchView(v);
    if (v === 'drawing') {
      if (typeof togglePanel === 'function') togglePanel(false);
      $('viewTitle').textContent = '图纸识别与提资';
      $('canvasTitle').textContent = '图纸提资结果';
      if (typeof TASK_TYPES !== 'undefined' && TASK_TYPES.drawing) {
        TASK_TYPES.drawing.placeholder = '例如「选择施工图目录」「开始提资」「导出草稿」';
      }
      if (taskType !== 'drawing') { taskType = 'drawing'; pendingStep = ''; renderTaskUI(); }
      if ($('chatInput')) $('chatInput').placeholder = '例如「选择施工图目录」「开始提资」「导出草稿」';
      T.ensureWorkbench();
      T.applyVisibility();
      T.loadStatus(true).then(() => {
        if (typeof syncWorkspaceLabel === 'function') syncWorkspaceLabel();
        if (view === 'drawing' && (T.tiziSummary().folder || T.hasRows()) && typeof togglePanel === 'function') {
          togglePanel(true);
        }
      });
    } else {
      document.body.classList.remove('tizi-view', 'tizi-focus-wide');
      if (T.wbEl) T.wbEl.hidden = true;
      if ($('chatInput')) $('chatInput').placeholder = '向造价助手发送消息，输入任务或修改要求…';
      if (typeof T.attachStreamHost === 'function') T.attachStreamHost();
      if (taskType === 'drawing') { taskType = 'review'; renderTaskUI(); }
      if (typeof syncWorkspaceLabel === 'function') syncWorkspaceLabel();
    }
  };

  if (typeof selectEngineeringFolder === 'function') {
    const prevSelectFolder = selectEngineeringFolder;
    selectEngineeringFolder = async function (path) {
      if (view === 'drawing') {
        const startAfter = T.folderContinuation;
        T.folderContinuation = false;
        closeFolderChoices(true);
        if (!await T.openTiziFolder(path)) return;
        selectedFolder = path;
        recentFolders = [path, ...recentFolders.filter(p => folderKey(p) !== folderKey(path))].slice(0, 20);
        removedFolders = removedFolders.filter(p => p !== folderKey(path));
        saveFolderRecords();
        $('selectedFolderLabel').textContent = folderName(path);
        $('folderTrigger').title = path;
        $('cleanSelectedFolder').textContent = '开始智能体提资 →';
        $('cleanSelectedFolder').hidden = false;
        if (startAfter && view === 'drawing') await sendText('开始提资');
        return;
      }
      return prevSelectFolder(path);
    };
  }

  function chooseFolderFromChat(startAfter) {
    if ($('folderTrigger')?.getAttribute('aria-expanded') !== 'true') openFolder();
    T.folderContinuation = startAfter === true;
  }

  if (typeof closeFolderChoices === 'function') {
    const prevCloseFolderChoices = closeFolderChoices;
    closeFolderChoices = function (focus) {
      T.folderContinuation = false;
      return prevCloseFolderChoices(focus);
    };
  }

  if (typeof answerHTML === 'function') {
    const prevAnswerHTML = answerHTML;
    answerHTML = function (message) {
      const actions = (Array.isArray(message.tizi_actions) ? message.tizi_actions : []).map(action => {
        if (action.kind === 'choose_folder') {
          return `<button class="button" type="button" data-tizi-choose-folder="${action.start_after_folder === true ? 'start' : 'choose'}">选择施工图目录</button>`;
        }
        if (action.kind === 'open_model_settings') {
          return '<button class="button primary" type="button" data-tizi-open-model>配置对话模型</button>';
        }
        if (action.kind === 'relations') return '<button class="button" type="button" data-tizi-chat-relations>查看提资关系</button>';
        if (action.kind === 'download' && /^[\w\u4e00-\u9fa5._()\-]+\.(xlsx|csv|md)$/i.test(String(action.file || ''))) {
          return `<a class="button" href="/api/tizi/download?file=${encodeURIComponent(action.file)}" data-tizi-dl>${escHtml(action.label || action.file)}</a>`;
        }
        if (action.kind === 'relation_download' && /^[a-f0-9]{32}$/.test(action.run_id || '')) {
          return `<a class="button" href="/api/tizi/relations/download?run_id=${action.run_id}" data-tizi-dl>${escHtml(action.label)}</a>`;
        }
        return '';
      }).filter(Boolean);
      const traceHtml = Array.isArray(message.tizi_trace) && message.tizi_trace.length
        ? renderWorkBuddyChatTrace(message.tizi_trace)
        : '';
      return traceHtml + prevAnswerHTML(message) + (actions.length ? `<div class="tizi-chat-actions">${actions.join('')}</div>` : '');
    };
    document.addEventListener('click', event => {
      const openExt = event.target.closest?.('[data-tizi-open-ext]');
      if (openExt && typeof openSkillStudio === 'function') {
        openSkillStudio('tizi_ext', openExt.dataset.tiziOpenExt || 'mcp');
        return;
      }
      const choose = event.target.closest?.('[data-tizi-choose-folder]');
      if (choose && view === 'drawing') chooseFolderFromChat(choose.dataset.tiziChooseFolder === 'start');
      if (event.target.closest?.('[data-tizi-open-model]') && view === 'drawing' && typeof openModelDialog === 'function') {
        openModelDialog((typeof activeModel === 'function' && activeModel()?.id) || 'deepseek');
      }
      if (event.target.closest?.('[data-tizi-chat-relations]') && view === 'drawing') T.openRelationDialog();
    });
  }

  if (typeof cleanSelectedFolder === 'function') {
    const prevCleanSelected = cleanSelectedFolder;
    cleanSelectedFolder = async function () {
      if (view === 'drawing') {
        if (!selectedFolder) return openFolder();
        await sendText('开始提资');
        return;
      }
      return prevCleanSelected();
    };
  }

  if (typeof openFolder === 'function') {
    const prevOpenFolder = openFolder;
    openFolder = function () {
      const keepDrawing = (view === 'drawing');
      prevOpenFolder();
      if (keepDrawing && typeof showConversation === 'function') {
        const panel = $('folderPopover');
        document.body.classList.add('tizi-view');
        if (T.wbEl) T.wbEl.hidden = false;
        if (panel && !panel.hidden) $('folderTrigger').setAttribute('aria-expanded', 'true');
      }
    };
  }

  if (typeof syncWorkspaceLabel === 'function') {
    const prevSyncLabel = syncWorkspaceLabel;
    syncWorkspaceLabel = function () {
      if (view === 'drawing') {
        const path = T.tiziSummary().folder || currentWorkspace() || selectedFolder;
        if (path) {
          selectedFolder = path;
          $('selectedFolderLabel').textContent = folderName(path);
          $('folderTrigger').title = path;
          $('cleanSelectedFolder').textContent = '开始智能体提资 →';
          $('cleanSelectedFolder').hidden = false;
        } else {
          $('selectedFolderLabel').textContent = '选择工作空间';
          $('cleanSelectedFolder').hidden = true;
        }
        return;
      }
      if ($('cleanSelectedFolder')) $('cleanSelectedFolder').textContent = '开始清洗 →';
      return prevSyncLabel();
    };
  }

  if (typeof sendText === 'function') {
    const prevSendText = sendText;
    sendText = async function (t, refs = []) {
      if (view === 'drawing') {
        const txt = String(t || '').trim();
        if (!txt) return;
        if (T.chatPending) {
          if (!$('chatInput').value) $('chatInput').value = txt;
          return;
        }
        T.chatPending = true;
        $('sendButton').disabled = true;
        const pending = document.createElement('span');
        pending.className = 'tizi-chat-pending';
        pending.setAttribute('role', 'status');
        pending.textContent = '正在处理提资指令…';
        $('chatForm').append(pending);
        try {
          const ui_context = {
            active_sheet: T.activeSheet || '',
            table_filter: T.tableFilter || 'all',
            table_search: T.tableSearch || '',
            selected_cell: T.selectedCell ? {
              sheet: T.selectedCell.sheet,
              row: T.selectedCell.row,
              column: T.selectedCell.column,
              anchor: T.selectedCell.tower || '',
              value: T.selectedCell.cell?.value ?? null,
            } : null,
          };
          const res = await T.tiziPost('chat', { text: txt, ui_context });
          if (res.intent === 'relation_j4') await T.openRelationDialog(res.relation_result);
          if (res.stream && typeof T.connectTiziStream === 'function') {
            T.connectTiziStream(0);
          }
          if (typeof refresh === 'function') await refresh(true);
          await T.loadStatus(true);
          if (view === 'drawing' && res.intent === 'choose_folder') chooseFolderFromChat(res.start_after_folder);
          if (view === 'drawing' && res.intent === 'need_model' && typeof openModelDialog === 'function') {
            openModelDialog((typeof activeModel === 'function' && activeModel()?.id) || 'deepseek');
          }
          if (view === 'drawing' && res.intent === 'relations') await T.openRelationDialog();
          const chatEl = $('chat');
          if (chatEl) chatEl.scrollTop = chatEl.scrollHeight;
        } catch (err) {
          toast(err.message);
        } finally {
          pending.remove();
          $('sendButton').disabled = false;
          T.chatPending = false;
        }
        return;
      }
      return prevSendText(t, refs);
    };
  }

  if (typeof renderConversation === 'function') {
    const prevRenderConversation = renderConversation;
    renderConversation = function () {
      prevRenderConversation();
      if (typeof T.attachStreamHost === 'function') T.attachStreamHost();
    };
  }

  const prevRenderCanvas = renderCanvas;
  renderCanvas = function () {
    T.ensureWorkbench();
    if (view === 'drawing') {
      ['quantityView', 'databaseView', 'knowledgeView', 'earthworkView'].forEach(id => { if ($(id)) $(id).hidden = true; });
      T.applyVisibility();
      T.renderTabs();
      T.renderPane();
      return;
    }
    document.body.classList.remove('tizi-view', 'tizi-focus-wide');
    if (T.wbEl) T.wbEl.hidden = true;
    prevRenderCanvas();
  };

  const prevTaskSteps = renderTaskSteps;
  renderTaskSteps = function () {
    if (taskType !== 'drawing') return prevTaskSteps();
    const box = $('taskSteps'); if (!box) return;
    box.hidden = false; box.replaceChildren();
    const wb = T.workbookSummary();
    const hasData = T.hasRows();
    const tzFolder = T.tiziSummary().folder || selectedFolder;
    const steps = [
      {
        name: '扫描与解析',
        status: hasData ? 'done' : 'ready',
        title: tzFolder ? (hasData ? '查看已绑定目录与载体判定结果' : '点击启动本机确定性+智能提资解析') : '点击选择施工图目录',
        run: () => {
          if (view !== 'drawing') switchView('drawing');
          if (!tzFolder) { openFolder(); return; }
          if (typeof togglePanel === 'function') togglePanel(true);
          T.switchTiziTab('discover', true);
          if (!hasData && !T.isRunning()) T.sendText('开始提资');
        },
      },
      {
        name: '复核与校对',
        status: !hasData ? 'blocked' : (wb.pending === 0 ? 'done' : 'ready'),
        title: '在右侧提资明细表核查待复核格与同屏对照原图',
        run: () => { if (!hasData) return toast('请先选择施工图目录并启动提资解析。'); if (view !== 'drawing') switchView('drawing'); if (typeof togglePanel === 'function') togglePanel(true); T.switchTiziTab('table', true); },
      },
      {
        name: '签批与导出',
        status: !hasData ? 'blocked' : (T.hasFormalExports() ? 'done' : 'ready'),
        title: '复核签批并导出九张核心业务表及分卷提资单',
        run: () => { if (!hasData) return toast('请先选择施工图目录并启动提资解析。'); if (view !== 'drawing') switchView('drawing'); if (typeof togglePanel === 'function') togglePanel(true); T.switchTiziTab('delivery', true); },
      },
    ];
    steps.forEach((step, i) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `task-step ${step.status}${T.isRunning() && i === 0 ? ' running' : ''}`;
      btn.title = step.title;
      btn.innerHTML = `<em>${step.status === 'done' ? '✓' : i + 1}</em>${step.name}`;
      btn.onclick = step.run;
      if (i) box.append(Object.assign(document.createElement('span'), { className: 'task-step-line' }));
      box.append(btn);
    });
  };

  const prevNewTask = newTask;
  newTask = async function () {
    if (T.isRunning()) return toast('杆塔提资正在解析中，请完成后再新建任务。');
    await prevNewTask();
    document.body.classList.remove('tizi-view', 'tizi-focus-wide');
    if (T.wbEl) T.wbEl.hidden = true;
    if (typeof T.closeTiziStream === 'function') T.closeTiziStream();
    T.streamState = freshStreamState();
    if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
    T.statusData = null; T.tableData = null; T.selectedCell = null; T.lastSplitExportSuggestions = []; T.tabChosenByUser = false; T.activeTab = 'discover'; T.focusWideMode = false; T.tableFilter = 'all'; T.activeProjectFilter = 'all'; T.matCategoryFilter = 'all'; T.matUnitWtAnomalyOnly = false; T.tableSearch = ''; T.tablePage = 0;
  };

  const prevRender = render;
  render = function () {
    prevRender();
    if (!T.initialViewSynced && state) {
      T.initialViewSynced = true;
      if (state.session_kind === 'drawing' || (!state.dataset && state.tizi?.folder)) {
        if (view !== 'drawing') switchView('drawing');
      }
    }
    if (typeof T.attachStreamHost === 'function') T.attachStreamHost();
    const sid = state?.session_id || '';
    if (sid && sid !== T.lastSessionId) {
      T.lastSessionId = sid;
      if (typeof T.closeTiziStream === 'function') T.closeTiziStream();
      T.streamState = freshStreamState();
      T.fullReviewQueue = null;
      T.statusData = null;
      if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
       T.tableData = null; T.selectedCell = null; T.lastSplitExportSuggestions = []; T.tabChosenByUser = false; T.tableFilter = 'all'; T.activeProjectFilter = 'all'; T.matCategoryFilter = 'all'; T.matUnitWtAnomalyOnly = false; T.tableSearch = ''; T.tablePage = 0; T.aiDrawerHistory = []; T.aiDrawerDismissedPropId = '';
      if (view === 'drawing') T.loadStatus(true);
    }
    if (state?.tizi?.status === 'running' && !T.pollTimer) {
      T.schedulePoll();
    }
  };

  document.addEventListener('keydown', e => {
    if (view !== 'drawing' || T.activeTab !== 'table' || T.editingCellKey) return;
    if ((e.ctrlKey || e.metaKey) && String(e.key || '').toLowerCase() === 'k') {
      if (document.querySelector('dialog[open]')) return;
      e.preventDefault();
      if (T.aiBarOpen && document.activeElement?.id === 'tiziAiBarInput') {
        T.aiBarOpen = false;
        T.renderPane();
      } else {
        T.openTableAiBar({ focus: true });
      }
      return;
    }
    const tag = (document.activeElement?.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    if (document.querySelector('dialog[open]')) return;
    if (e.altKey && e.key === 'ArrowDown') {
      e.preventDefault();
      T.jumpNextPending(1);
    } else if (e.altKey && e.key === 'ArrowUp') {
      e.preventDefault();
      T.jumpNextPending(-1);
    } else if (e.key === ' ' && T.selectedCell && T.selectedCell.sheet === T.activeSheet && !T.selectedCell.flib_empty_slot) {
      e.preventDefault();
      T.saveCellEdit(T.selectedCell.row, T.selectedCell.column, null, null, 'confirm');
    } else if (e.key === 'Escape') {
      if (T.aiBarOpen) {
        e.preventDefault();
        T.aiBarOpen = false;
        T.aiPresetOpen = false;
        T.renderPane();
      } else if (T.selectedCell && T.selectedCell.sheet === T.activeSheet && !T.selectedCell.flib_empty_slot) {
        e.preventDefault();
        T.saveCellEdit(T.selectedCell.row, T.selectedCell.column, null, 'pending');
      }
    }
  });

  document.addEventListener('paste', e => {
    if (e._tiziPasteHandled || view !== 'drawing' || T.activeTab !== 'table' || T.editingCellKey) return;
    if (document.querySelector('dialog[open]')) return;
    const ae = document.activeElement;
    const tag = (ae?.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select' || ae?.isContentEditable) return;
    if (typeof T.handleTablePaste === 'function') {
      T.handleTablePaste(e);
    }
  });
})();
