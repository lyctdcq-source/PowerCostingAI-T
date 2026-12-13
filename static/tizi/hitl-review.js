// 中栏统一交付卡：风险归因联动、AI 提案预览、交付范围配置、带偏差签发抽屉 & 右栏完整视图
(function () {
  const T = window.__TIZI__;
  if (!T) return;
  const { escHtml } = T;

  // ---------- 跨栏跳转统一入口（优先调用 frontend-link 提供的 T.openRightReviewFilter）
  function openRightReview(opts = {}) {
    if (typeof T.openRightReviewFilter === 'function') {
      return T.openRightReviewFilter(opts);
    }
    if (view !== 'drawing' && typeof switchView === 'function') switchView('drawing');
    if (typeof togglePanel === 'function') togglePanel(true);
    if (opts.mode === 'check') {
      if (typeof T.switchTiziTab === 'function') T.switchTiziTab('delivery', true);
      return;
    }
    const targetSheet = opts.sheet || '杆塔明细表';
    if (typeof T.jumpToSheetCell === 'function') {
      const openPdf = Boolean(opts.openPdf);
      const row = (opts.mode === 'conflict' || opts.mode === 'pending' || opts.mode === 'blank') ? 0 : null;
      T.jumpToSheetCell(targetSheet, row, '', openPdf);
    }
  }
  T._openRightReviewSafe = openRightReview;

  const CHK_SHEET_MAP = {
    'CHK-01': '杆塔明细表',
    'CHK-02': '基本信息',
    'CHK-03': '杆塔明细表',
    'CHK-04': '杆塔明细表',
    'CHK-05': '结构设备材料表',
    'CHK-06': '结构设备材料表',
    'CHK-07': '基础明细表',
    'CHK-08': '基础库',
    'CHK-09': '杆塔明细表',
    'CHK-10': '勘测信息一览表',
    'CHK-11': '结构设备材料表',
    'CHK-12': '基本信息',
  };

  const WAIVER_QUICK_CHIPS = [
    '清册含螺栓/损耗，以明细表为准',
    '设计缺图已确认留空',
    '附件重量口径差异已核实',
  ];

  function fmtNum(v) {
    if (v === null || v === undefined || v === '') return '—';
    const n = Number(v);
    if (!Number.isFinite(n)) return String(v);
    if (Number.isInteger(n)) return String(n);
    return Number(n.toFixed(2)).toString();
  }

  function fmtCheckMetric(c) {
    const unit = c.unit ? ` ${c.unit}` : '';
    const actualTxt = `${fmtNum(c.actual)}${unit}`;
    const expectTxt = c.expect == null ? '无独立基准' : `${fmtNum(c.expect)}${unit}`;
    let deltaTxt = '';
    if (c.kind === 'incomplete' && c.coverage != null) {
      deltaTxt = `覆盖 ${Math.round(Number(c.coverage) * 100)}%`;
    } else if (c.rate != null && Number.isFinite(Number(c.rate)) && c.expect != null) {
      const pct = Number(c.rate) * 100;
      const sign = (c.diff != null && Number(c.diff) > 0) ? '+' : (c.diff != null && Number(c.diff) < 0 ? '-' : '');
      const absPct = Math.abs(pct).toFixed(1);
      deltaTxt = `${sign}${absPct}%`;
    } else if (c.diff != null && Number.isFinite(Number(c.diff)) && c.expect != null) {
      const d = Number(c.diff);
      deltaTxt = `${d > 0 ? '+' : ''}${fmtNum(d)}${unit}`;
    }
    return { actualTxt, expectTxt, deltaTxt };
  }

  // ---------- 校验项三态分类（单一真相：彻底杜绝假红警报与 6/12 误导分母）
  T.classifyWorkbookChecks = function () {
    const raw = (Array.isArray(T.statusData?.workbook_checks) && T.statusData.workbook_checks.length)
      ? T.statusData.workbook_checks
      : (Array.isArray(T.statusData?.checks) ? T.statusData.checks : []);

    const passed = [];
    const red = [];     // 红区：未确认的数据缺漏 / 腿数结构错误（不可折叠）
    const amber = [];   // 黄区：总量口径偏差 / 超容差
    const muted = [];   // 灰区：无基准 / 已确认留空 / 非阻断已核放行

    for (const c of raw) {
      if (!c || typeof c !== 'object') continue;
      const kind = String(c.kind || 'normal').trim().toLowerCase();
      const state = typeof T.classifyCheckState === 'function'
        ? T.classifyCheckState(c)
        : (kind === 'skipped_manual_lib' ? 'info' : (c.ok ? 'pass' : ((kind === 'acknowledged_incomplete' || kind === 'missing_baseline' || c.required_for_export === false) ? 'info' : 'action')));
      if (state === 'pass') {
        passed.push(c);
        continue;
      }
      if (state === 'info') {
        muted.push(c);
        continue;
      }
      const code = String(c.code || '').toUpperCase();
      if (kind === 'incomplete' || code === 'CHK-07' || c.severity === 'error') {
        red.push(c);
      } else {
        amber.push(c);
      }
    }

    return {
      all: raw,
      passed,
      red,
      amber,
      actionable: [...red, ...amber],
      muted,
    };
  };

  T.loadFullReviewQueue = async function (reRender = true) {
    try {
      const sid = T.sessionId;
      const snapshot = T.statusData;
      const rq = await T.tiziGet('review-queue');
      if (sid !== T.sessionId || snapshot !== T.statusData) return null;
      if (rq?.review_queue) {
        T.fullReviewQueue = {
          ...rq.review_queue,
          export_gate: rq.export_gate || T.statusData?.hitl_review?.export_gate || null,
        };
        if (reRender && typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
        if (reRender && view === 'drawing' && T.activeTab === 'delivery') T.renderPane();
      }
      return T.fullReviewQueue;
    } catch {
      return null;
    }
  };

  T.submitInlineHitlResume = async function (allowDraftSkip = false, signoffNote = '') {
    if (T.hitlSubmitting) return;
    const hitl = T.statusData?.hitl_review || {};
    const p0Cnt = Number(hitl.p0_count || 0);
    if (!allowDraftSkip && p0Cnt > 0) {
      toast(`仍有 ${p0Cnt} 处数值冲突待裁决，请先在右表确认后再签发`);
      openRightReview({ mode: 'conflict', openPdf: true });
      return;
    }
    const trimmedNote = String(signoffNote || '').trim();
    T.streamState.exportError = '';
    T.hitlSubmitting = true;
    if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
    try {
      let fullQueue = T.fullReviewQueue;
      if (!allowDraftSkip && (!fullQueue || (Number(hitl.p1_count || 0) > (fullQueue.items || []).filter(x => x.priority === 'P1').length))) {
        fullQueue = await T.loadFullReviewQueue(false);
      }
      const sourceItems = fullQueue?.items || hitl.items || [];
      // 仅批量确认 AI/视觉待核项，绝不跳过多源数值冲突
      const p1Items = allowDraftSkip
        ? []
        : sourceItems.filter(x => x.priority === 'P1' && x.row_idx != null);
      const decisions = p1Items.map(x => ({
        sheet: x.sheet,
        row_idx: x.row_idx,
        col_key: x.col_key,
        action: 'confirm',
      }));
      const payload = {
        decisions,
        approve_export: true,
        promote_memory: T.hitlPromoteMem,
        allow_draft_skip: allowDraftSkip,
        split_by_project: T.exportSplitByProject,
        include_aux_sheets: T.exportIncludeAuxSheets,
        notify_chat: true,
      };
      if (trimmedNote) payload.signoff_note = trimmedNote;

      const res = await T.tiziPost('resume', payload);
      const st = res?.graph?.status || '';
      await T.loadStatus(true);
      if (res?.draft && (T.statusData?.exports || []).some(f => f.name === 'tizi_draft.xlsx')) {
        toast('工作草稿已生成，可直接下载或继续核对');
      } else if (st === 'paused_hitl') {
        const review = await T.tiziGet('review-queue');
        if (review?.review_queue) T.fullReviewQueue = { ...review.review_queue, export_gate: review.export_gate };
        toast(review?.export_gate?.message || '仍有未处理的偏差项，请核对后再试');
      } else {
        if (!T.hasFormalExports()) throw Error('当前版本未生成完整正式提资包，请检查门禁及导出结果。');
        T.v2WaiverOpen = false;
        T.v2SignoffDraft = '';
        T.v2WaiverErr = '';
        toast(trimmedNote ? '已记录复核说明并签发正式提资单' : '正式提资单已签发生成');
      }
      if (typeof refresh === 'function') await refresh(true);
    } catch (e) {
      T.streamState.exportError = e.message || '签发操作失败';
      toast(T.streamState.exportError);
    } finally {
      T.hitlSubmitting = false;
      if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
    }
  };

  // ---------- 中栏统一风险清单 + 交付范围配置 + 动态底部操作栏 + 带偏差签发抽屉
  function buildDiagMap() {
    const map = {};
    const list = T.statusData?.diagnosis?.diagnoses;
    if (!Array.isArray(list)) return map;
    for (const d of list) {
      const code = String(d?.chk_code || '').trim().toUpperCase();
      if (code && !map[code]) map[code] = d;
    }
    return map;
  }

  function renderCheckRiskCard(c, tier, diagMap) {
    const code = String(c.code || 'CHK').trim().toUpperCase();
    const diag = diagMap[code] || null;
    const targetSheet = c.sheet || CHK_SHEET_MAP[code] || '';
    const { actualTxt, expectTxt, deltaTxt } = fmtCheckMetric(c);
    const tierCls = tier === 'red' ? 'tier-red' : 'tier-amber';
    const tagTxt = tier === 'red' ? '缺漏' : '偏差';

    const causeRaw = (diag?.root_cause || c.note || '').trim();
    const actionSuggestion = (diag?.suggested_action || '').trim();
    const aiPrompt = causeRaw
      ? `请排查并修正「${c.name || code}」问题（${causeRaw}）${actionSuggestion ? `，建议动作：${actionSuggestion}` : ''}`
      : `请检查《${targetSheet || '杆塔明细表'}》中与「${c.name || code}」相关的缺失或偏差数据并按图纸规则补提`;

    const metricStr = c.expect != null
      ? `实得 ${actualTxt} vs 基准 ${expectTxt}`
      : `实得 ${actualTxt}`;

    return `<div class="tizi-v2-risk-item ${tierCls}" data-v2-chk="${escHtml(code)}">
      <div class="tizi-v2-risk-head">
        <div class="tizi-v2-risk-title">
          <span class="tizi-v2-risk-tag ${tierCls}">${tagTxt}</span>
          <b>${escHtml(c.name || code)}</b>
          <span class="tizi-v2-chk-code">${escHtml(code)}</span>
        </div>
        <div class="tizi-v2-risk-metric">
          <span>${escHtml(metricStr)}</span>
          ${deltaTxt ? `<em class="tizi-v2-delta ${tierCls}">${escHtml(deltaTxt)}</em>` : ''}
        </div>
      </div>
      ${causeRaw ? `<p class="tizi-v2-risk-cause" title="${escHtml(causeRaw)}"><b>AI 归因：</b>${escHtml(causeRaw)}</p>` : ''}
      <div class="tizi-v2-risk-acts">
        <button type="button" class="tizi-v2-btn ghost" data-v2-ai-sheet="${escHtml(targetSheet || '杆塔明细表')}" data-v2-ai-prompt="${escHtml(aiPrompt)}">✦ AI 协助排查补提</button>
        <button type="button" class="tizi-v2-btn link" data-v2-check-sheet="${escHtml(targetSheet)}" data-v2-check-code="${escHtml(code)}">在右表核对 →</button>
      </div>
    </div>`;
  }

  T.buildMutedFootnoteHtml = function (clsInfo = null) {
    const info = clsInfo || T.classifyWorkbookChecks();
    const hitl = T.statusData?.hitl_review || {};
    const fullQ = T.fullReviewQueue;
    const p2Cnt = Number(hitl.p2_count ?? fullQ?.p2_count ?? 0);
    const mutedCnt = info.muted.length;
    if (mutedCnt === 0 && p2Cnt === 0) return '';

    const parts = [];
    if (mutedCnt > 0) {
      const skippedLibCnt = info.muted.filter(c => String(c?.kind || '').trim().toLowerCase() === 'skipped_manual_lib').length;
      if (skippedLibCnt > 0 && skippedLibCnt === mutedCnt) {
        parts.push(`其余 ${mutedCnt} 项对账按规范免提（基础库按模板维护）`);
      } else if (skippedLibCnt > 0) {
        parts.push(`其余 ${mutedCnt} 项对账按规范免提/无基准/已核放行`);
      } else {
        parts.push(`其余 ${mutedCnt} 项对账无基准/已核放行`);
      }
    }
    if (p2Cnt > 0) parts.push(`${p2Cnt} 处图纸留空项不影响导出`);

    const links = [];
    if (mutedCnt > 0 && p2Cnt > 0) {
      links.push(`<button type="button" class="tizi-v2-foot-link" data-v2-open-filter="check">查看对账</button>`);
      links.push(`<button type="button" class="tizi-v2-foot-link" data-v2-open-filter="blank">查看留空</button>`);
    } else if (mutedCnt > 0) {
      links.push(`<button type="button" class="tizi-v2-foot-link" data-v2-open-filter="check">查看明细</button>`);
    } else {
      links.push(`<button type="button" class="tizi-v2-foot-link" data-v2-open-filter="blank">查看明细</button>`);
    }

    return `<div class="tizi-v2-muted-foot">
      <span class="tizi-v2-muted-txt"><i aria-hidden="true">ℹ</i> ${escHtml(parts.join(' · '))}</span>
      <span class="tizi-v2-muted-links">${links.join('')}</span>
    </div>`;
  };

  function buildScopeBarHtml(disabled) {
    const sheetsLabel = '九张核心业务表';
    const splitLabel = T.exportSplitByProject ? '按单项工程分卷' : '合卷导出';
    const memLabel = T.hitlPromoteMem ? ' · 记住核对规则' : '';
    const popOpen = Boolean(T.v2ScopePopoverOpen);

    return `<div class="tizi-v2-scope-wrap">
      <div class="tizi-v2-scope-line">
        <span>交付范围：<b>${escHtml(sheetsLabel)}</b> · ${escHtml(splitLabel)}${escHtml(memLabel)}</span>
        <button type="button" class="tizi-v2-scope-edit" id="tiziV2ScopeToggleBtn" aria-expanded="${popOpen}" ${disabled ? 'disabled' : ''}>${popOpen ? '收起' : '修改'}</button>
      </div>
      ${popOpen ? `<div class="tizi-v2-scope-pop" id="tiziV2ScopePop">
        <label class="tizi-v2-chk-opt"><input type="checkbox" id="tiziScSplitProjChk" ${T.exportSplitByProject ? 'checked' : ''} ${disabled ? 'disabled' : ''}> <span>按单项工程分卷</span></label>
        <label class="tizi-v2-chk-opt"><input type="checkbox" id="tiziScPromoteChk" ${T.hitlPromoteMem ? 'checked' : ''} ${disabled ? 'disabled' : ''}> <span>记住本次核对规则</span></label>
      </div>` : ''}
    </div>`;
  }

  function buildWaiverDrawerHtml(actionableChecks, p1Cnt) {
    if (!T.v2WaiverOpen) return '';
    const draft = String(T.v2SignoffDraft || '');
    const canSubmit = draft.trim().length > 0 && !T.hitlSubmitting;
    const checksListHtml = actionableChecks.length
      ? `<ul class="tizi-v2-waiver-list">${actionableChecks.map(c => {
          const { actualTxt, expectTxt, deltaTxt } = fmtCheckMetric(c);
          return `<li><b>${escHtml(c.name || c.code)}</b>：实得 ${escHtml(actualTxt)}${c.expect != null ? ` vs 基准 ${escHtml(expectTxt)}` : ''}${deltaTxt ? `（${escHtml(deltaTxt)}）` : ''}</li>`;
        }).join('')}</ul>`
      : '';
    const chipsHtml = WAIVER_QUICK_CHIPS.map(txt =>
      `<button type="button" class="tizi-v2-waiver-chip" data-waiver-chip="${escHtml(txt)}">${escHtml(txt)}</button>`
    ).join('');

    return `<div class="tizi-v2-waiver-drawer" id="tiziV2WaiverDrawer" role="region" aria-label="带偏差签发说明">
      <div class="tizi-v2-waiver-head">
        <span>⚠ 带偏差签发正式版 · 请填写造价复核说明</span>
        <button type="button" class="tizi-v2-waiver-close" id="tiziV2WaiverCloseBtn" aria-label="关闭">✕</button>
      </div>
      ${checksListHtml}
      ${p1Cnt > 0 ? `<p class="tizi-v2-waiver-sub">同时将确认当前 ${p1Cnt} 处 AI 待核格并写入正式提资单。</p>` : ''}
      <div class="tizi-v2-waiver-chips">${chipsHtml}</div>
      <textarea id="tiziV2SignoffInput" class="tizi-v2-waiver-input" rows="2" placeholder="请说明确认放行偏差的造价依据（必填，将同步写入正式提资单复核说明）…">${escHtml(draft)}</textarea>
      <div class="tizi-v2-waiver-err" id="tiziV2WaiverErr" ${T.v2WaiverErr ? '' : 'hidden'}>${escHtml(T.v2WaiverErr || '')}</div>
      <div class="tizi-v2-waiver-foot">
        <button type="button" class="tizi-v2-btn ghost" id="tiziV2WaiverCancelBtn" ${T.hitlSubmitting ? 'disabled' : ''}>取消</button>
        <button type="button" class="tizi-v2-btn warn" id="tiziV2WaiverSubmitBtn" ${canSubmit ? '' : 'disabled'}>${T.hitlSubmitting ? '● 签发生成中…' : '✓ 确认带偏差签发正式版'}</button>
      </div>
    </div>`;
  }

  T.buildUnifiedCenterActionHtml = function (opts = {}) {
    const clsInfo = opts.checkInfo || T.classifyWorkbookChecks();
    const hitl = T.statusData?.hitl_review || {};
    const fullQ = T.fullReviewQueue;
    const hitlGate = fullQ?.export_gate || hitl.export_gate || null;
    const p0Cnt = Number(hitl.p0_count ?? fullQ?.p0_count ?? 0);
    const p1Cnt = Number(hitl.p1_count ?? fullQ?.p1_count ?? 0);
    const isNeedsResign = Boolean(opts.isNeedsResign);
    const tz = T.tiziSummary();
    const busy = Boolean(T.hitlSubmitting || T.approvingExport);

    const diagMap = buildDiagMap();
    const hasRedTier = clsInfo.red.length > 0 || p0Cnt > 0;
    const hasAmberTier = clsInfo.amber.length > 0;

    // 1) Tier 1 — 红区（数据缺漏 / 数值冲突，不可折叠）
    let redHtml = '';
    if (hasRedTier) {
      const redCards = clsInfo.red.map(c => renderCheckRiskCard(c, 'red', diagMap)).join('');
      const p0Bar = p0Cnt > 0 ? `<div class="tizi-v2-cell-bar is-conflict">
        <span><b>${p0Cnt} 处多源数值冲突</b>${p1Cnt > 0 ? `，另有 ${p1Cnt} 处 AI 待核格` : ''}，需先裁决后方可签发正式版</span>
        <button type="button" class="tizi-v2-btn danger-soft" data-v2-open-filter="conflict" data-v2-open-pdf="1">在右表筛选处理 →</button>
      </div>` : '';
      redHtml = `<section class="tizi-v2-tier tier-red" aria-label="数据缺漏与冲突">
        <div class="tizi-v2-tier-head"><span class="tizi-v2-dot red"></span><span>需先处理 · 数据缺漏与冲突</span></div>
        <div class="tizi-v2-risk-list">${redCards}${p0Bar}</div>
      </section>`;
    }

    // 2) Tier 2 — 黄区（总量口径偏差）
    let amberHtml = '';
    if (hasAmberTier) {
      const amberCards = clsInfo.amber.map(c => renderCheckRiskCard(c, 'amber', diagMap)).join('');
      amberHtml = `<section class="tizi-v2-tier tier-amber" aria-label="总量口径偏差">
        <div class="tizi-v2-tier-head"><span class="tizi-v2-dot amber"></span><span>总量口径偏差（${clsInfo.amber.length} 项）</span></div>
        <div class="tizi-v2-risk-list">${amberCards}</div>
      </section>`;
    }

    // 2b) 聚合待核格提醒条（仅当 p0=0 且 p1>0 时单独显示；绝不渲染 15 页单元格明细）
    const p1BarHtml = (p0Cnt === 0 && p1Cnt > 0) ? `<div class="tizi-v2-cell-bar is-pending">
      <span>另有 <b>${p1Cnt} 处</b> AI/视觉识别待核格，可抽检核对或直接批量确认</span>
      <button type="button" class="tizi-v2-btn ghost" data-v2-open-filter="pending" data-v2-open-pdf="1">在右表筛选处理 →</button>
    </div>` : '';

    // 后端门禁仍有补充阻断原因但前面均为空时的兜底提示
    const fallbackGateHtml = (!hasRedTier && !hasAmberTier && p1Cnt === 0 && hitlGate && hitlGate.allowed === false)
      ? `<div class="tizi-v2-cell-bar is-pending">
          <span>${escHtml(hitlGate.message || '存在待核验项，请查看右侧校验明细后再签发')}</span>
          <button type="button" class="tizi-v2-btn ghost" data-v2-open-filter="check">查看校验明细 →</button>
        </div>`
      : '';

    // 3) Tier 3 — 灰区脚注（单行弱提示）
    const mutedHtml = T.buildMutedFootnoteHtml(clsInfo);

    // 4) 若在待处理态已生成过草稿，提供便捷下载条
    const draftFile = (T.statusData?.exports || []).find(f => f?.name === 'tizi_draft.xlsx');
    const draftStripHtml = draftFile ? `<div class="tizi-v2-draft-strip">
      <span>📄 已生成工作草稿（${(Number(draftFile.size || 0) / 1024).toFixed(1)} KB）</span>
      <a class="tizi-v2-foot-link" href="/api/tizi/download?file=${encodeURIComponent(draftFile.name)}" data-tizi-dl download="${escHtml(draftFile.display_name || '提资单_工作草稿.xlsx')}">下载草稿 ↓</a>
    </div>` : '';

    // 5) 动态底部 CTA（防橡皮图章）
    const hasBlockingChecks = clsInfo.actionable.length > 0 || (hitlGate && hitlGate.allowed === false && p0Cnt === 0 && p1Cnt === 0);
    let ctaHtml = '';
    if (p0Cnt > 0) {
      ctaHtml = `
        <button type="button" class="tizi-v2-btn ghost" id="tiziV2DraftBtn" ${busy ? 'disabled' : ''}>先导草稿复核</button>
        <button type="button" class="tizi-v2-btn danger" id="tiziV2ResolveP0Btn" ${busy ? 'disabled' : ''}>去右表裁决 ${p0Cnt} 处冲突 →</button>
      `;
    } else if (hasBlockingChecks) {
      ctaHtml = `
        <button type="button" class="tizi-v2-btn warn-outline" id="tiziV2WaiverOpenBtn" ${busy ? 'disabled' : ''}>带偏差签发正式版</button>
        <button type="button" class="tizi-v2-btn primary" id="tiziV2DraftBtn" ${busy ? 'disabled' : ''}>${busy ? '● 处理中…' : '先导草稿复核'}</button>
      `;
    } else if (p1Cnt > 0) {
      ctaHtml = `
        <button type="button" class="tizi-v2-btn ghost" id="tiziV2DraftBtn" ${busy ? 'disabled' : ''}>先导草稿复核</button>
        <button type="button" class="tizi-v2-btn primary" id="tiziScApproveBtn" ${busy ? 'disabled' : ''}>${busy ? '● 签发生成中…' : `✓ 批量确认 ${p1Cnt} 项待核并导出`}</button>
      `;
    } else {
      const btnId = (tz.status === 'paused_hitl') ? 'tiziScApproveBtn' : 'tiziScResignApproveBtn';
      const btnLabel = busy
        ? '● 签发生成中…'
        : (isNeedsResign ? '✓ 重新签发正式提资单' : '✓ 签发并导出正式提资单');
      ctaHtml = `<button type="button" class="tizi-v2-btn primary full-ready" id="${btnId}" ${busy ? 'disabled' : ''}>${btnLabel}</button>`;
    }

    const waiverDrawerHtml = buildWaiverDrawerHtml(clsInfo.actionable, p1Cnt);

    return `
      ${redHtml}
      ${amberHtml}
      ${p1BarHtml}
      ${fallbackGateHtml}
      ${mutedHtml}
      ${draftStripHtml}
      ${waiverDrawerHtml}
      <div class="tizi-v2-footer">
        ${buildScopeBarHtml(busy)}
        <div class="tizi-v2-cta-row">${ctaHtml}</div>
      </div>`;
  };

  // 向后兼容旧名称调用
  T.buildHitlInlineHtml = T.buildUnifiedCenterActionHtml;

  function friendlyExportName(f) {
    if (f.display_name) return f.display_name;
    if (f.name === 'tizi_standard.xlsx') return '正式导入版.xlsx';
    if (f.name === 'tizi_audit.xlsx') return '复核溯源版.xlsx';
    if (f.name === 'tizi_draft.xlsx') return '工作草稿版.xlsx';
    return f.name || '提资单文件';
  }

  T.buildDeliveryInlineHtml = function (exportsList) {
    const signoffNote = String(T.statusData?.signoff_note || T.statusData?.tizi?.signoff_note || '').trim();
    const filesHtml = (exportsList || []).map(f => {
      const ext = f.name.endsWith('.xlsx') ? 'XLSX' : (f.name.endsWith('.csv') ? 'CSV' : 'MD');
      const dispName = friendlyExportName(f);
      return `<a class="tizi-sc-file" href="/api/tizi/download?file=${encodeURIComponent(f.name)}" data-tizi-dl download="${escHtml(dispName)}">
        <span class="tizi-sc-file-ext">${ext}</span>
        <span class="tizi-sc-file-info"><b>${escHtml(dispName)}</b><small>${escHtml(f.desc || '')}${f.desc ? ' · ' : ''}${(Number(f.size || 0) / 1024).toFixed(1)} KB</small></span>
        <span class="tizi-sc-file-dl" aria-hidden="true">↓</span>
      </a>`;
    }).join('');
    const noteHtml = signoffNote
      ? `<div class="tizi-v2-signoff-note"><b>签发说明：</b>${escHtml(signoffNote)}</div>`
      : '';
    return `
      <div class="tizi-sc-delivery" id="tiziScDeliveryBox">
        <div class="tizi-sc-delivery-head">
          <span>✓ 正式提资单已签发（${exportsList.length} 个文件）</span>
          <button type="button" class="tizi-v2-btn link" id="tiziScOpenDeliveryBtn">查看校验明细 →</button>
        </div>
        ${noteHtml}
        <div class="tizi-sc-files">${filesHtml}</div>
      </div>`;
  };

  T.bindHitlInlineEvents = function (host) {
    if (!host) return;
    host.querySelectorAll('[data-v2-ai-prompt]').forEach(btn => {
      btn.onclick = () => {
        if (typeof T.promptAiEdit === 'function') {
          T.promptAiEdit(btn.dataset.v2AiPrompt || '', {
            sheet: btn.dataset.v2AiSheet || '',
            scope: 'sheet',
          });
        }
      };
    });
    host.querySelectorAll('[data-v2-check-code]').forEach(btn => {
      btn.onclick = () => {
        const sheet = btn.dataset.v2CheckSheet || '';
        const checkCode = btn.dataset.v2CheckCode || '';
        if (sheet) {
          openRightReview({ mode: 'sheet', sheet, checkCode });
        } else {
          openRightReview({ mode: 'check', checkCode });
        }
      };
    });
    host.querySelectorAll('[data-v2-open-filter]').forEach(btn => {
      btn.onclick = () => {
        const mode = btn.dataset.v2OpenFilter || 'check';
        openRightReview({ mode, openPdf: btn.dataset.v2OpenPdf === '1' });
      };
    });
    host.querySelector('#tiziV2ScopeToggleBtn')?.addEventListener('click', () => {
      T.v2ScopePopoverOpen = !T.v2ScopePopoverOpen;
      if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
    });
    host.querySelector('#tiziScPromoteChk')?.addEventListener('change', e => {
      T.hitlPromoteMem = Boolean(e.target.checked);
      if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
    });
    host.querySelector('#tiziScSplitProjChk')?.addEventListener('change', e => {
      T.exportSplitByProject = Boolean(e.target.checked);
      if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
      if (view === 'drawing') T.renderPane();
    });


    // 动态 CTA 事件
    host.querySelector('#tiziV2ResolveP0Btn')?.addEventListener('click', () => {
      openRightReview({ mode: 'conflict', openPdf: true });
    });
    host.querySelector('#tiziV2DraftBtn')?.addEventListener('click', () => {
      if (typeof T.runExport === 'function') {
        T.runExport(true);
      } else {
        T.submitInlineHitlResume(true);
      }
    });
    host.querySelector('#tiziScApproveBtn')?.addEventListener('click', () => T.submitInlineHitlResume(false));
    host.querySelector('#tiziScResignApproveBtn')?.addEventListener('click', () => T.approveAndExportFormal({ openDelivery: false }));

    // 带偏差签发抽屉
    host.querySelector('#tiziV2WaiverOpenBtn')?.addEventListener('click', () => {
      T.v2WaiverOpen = !T.v2WaiverOpen;
      T.v2WaiverErr = '';
      if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
      if (T.v2WaiverOpen) {
        requestAnimationFrame(() => host.querySelector('#tiziV2SignoffInput')?.focus());
      }
    });
    const closeWaiver = () => {
      T.v2WaiverOpen = false;
      T.v2WaiverErr = '';
      if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
    };
    host.querySelector('#tiziV2WaiverCloseBtn')?.addEventListener('click', closeWaiver);
    host.querySelector('#tiziV2WaiverCancelBtn')?.addEventListener('click', closeWaiver);

    const signoffInput = host.querySelector('#tiziV2SignoffInput');
    const waiverSubmitBtn = host.querySelector('#tiziV2WaiverSubmitBtn');
    const waiverErrEl = host.querySelector('#tiziV2WaiverErr');
    const syncWaiverInput = () => {
      const val = String(signoffInput?.value || '');
      T.v2SignoffDraft = val;
      if (waiverSubmitBtn) waiverSubmitBtn.disabled = val.trim().length === 0 || T.hitlSubmitting;
      if (waiverErrEl && val.trim().length > 0) {
        T.v2WaiverErr = '';
        waiverErrEl.textContent = '';
        waiverErrEl.hidden = true;
      }
    };
    signoffInput?.addEventListener('input', syncWaiverInput);
    host.querySelectorAll('[data-waiver-chip]').forEach(chip => {
      chip.onclick = () => {
        const txt = chip.dataset.waiverChip || '';
        if (!signoffInput || !txt) return;
        const cur = signoffInput.value.trim();
        if (!cur) signoffInput.value = txt;
        else if (!cur.includes(txt)) signoffInput.value = `${cur}；${txt}`;
        syncWaiverInput();
        signoffInput.focus();
      };
    });
    waiverSubmitBtn?.addEventListener('click', () => {
      const note = String(signoffInput?.value ?? T.v2SignoffDraft ?? '').trim();
      if (!note) {
        T.v2WaiverErr = '请填写确认放行偏差的造价复核说明，不可留空。';
        if (waiverErrEl) {
          waiverErrEl.textContent = T.v2WaiverErr;
          waiverErrEl.hidden = false;
        }
        signoffInput?.focus();
        return;
      }
      T.submitInlineHitlResume(false, note);
    });

    // 保留提案行内定位按钮事件（AI 提案预览卡片使用）
    host.querySelectorAll('[data-sc-inspect-sheet]').forEach(btn => {
      btn.onclick = () => T.jumpToSheetCell(
        btn.dataset.scInspectSheet,
        Number(btn.dataset.scInspectRow),
        btn.dataset.scInspectCol,
        true,
      );
    });
  };

  // ---------- 图纸分册识别（中栏过程抽屉内嵌视图 + 右栏完整视图）& 右栏专家归因视图
  const DOC_ROLE_META = {
    manual: ['设计说明书', 'good'],
    struct: ['杆塔/结构明细', 'good'],
    materials: ['设备材料清册', 'good'],
    grounding: ['接地清册', 'basic'],
    rho: ['土壤电阻率', 'basic'],
    crossing: ['交叉跨越专章', 'basic'],
    survey: ['勘测/岩土资料', 'basic'],
    foundation_detail: ['基础施工图', 'warn'],
    tower_profile: ['平断面图', 'warn'],
    other: ['其它资料', ''],
  };

  const PRIO_META = {
    high: { label: '高优先级', cls: 'high', rank: 0 },
    medium: { label: '中优先级', cls: 'medium', rank: 1 },
    low: { label: '低优先级', cls: 'low', rank: 2 },
  };

  function normPrio(p) {
    const k = String(p || 'medium').trim().toLowerCase();
    return PRIO_META[k] || PRIO_META.medium;
  }

  function formatSegmentItem(seg) {
    if (typeof seg === 'string') return seg;
    if (!seg || typeof seg !== 'object') return '';
    const name = seg.name || seg.segment_name || seg.title || '';
    const kv = seg.voltage || seg.voltage_kv || '';
    const len = seg.length_km != null ? `${seg.length_km}km` : (seg.length || '');
    const towers = seg.towers != null ? `${seg.towers}基` : '';
    const extra = [kv, len, towers].filter(Boolean).join(' · ');
    return name ? (extra ? `${name}（${extra}）` : name) : (extra || JSON.stringify(seg));
  }

  function buildTierStatsHtml(tierStats) {
    if (!tierStats || typeof tierStats !== 'object') return '';
    const chips = [];
    if (tierStats.basic_info) {
      const bi = tierStats.basic_info;
      chips.push(`<span class="tizi-llm-stat"><b>基本信息</b> ${bi.segments} 段${bi.ungrounded === 0 ? ' · 100%锚定' : ` · 未锚定${bi.ungrounded}`}</span>`);
    }
    if (tierStats.materials && tierStats.materials.total > 0) {
      const m = tierStats.materials;
      chips.push(`<span class="tizi-llm-stat"><b>材料归类</b> ${m.classified}/${m.total}</span>`);
    }
    if (tierStats.survey_soil && tierStats.survey_soil.total > 0) {
      const s = tierStats.survey_soil;
      chips.push(`<span class="tizi-llm-stat"><b>土质归一</b> ${s.mapped}/${s.total}</span>`);
    }
    if (tierStats.crossings && tierStats.crossings.count > 0) {
      const c = tierStats.crossings;
      chips.push(`<span class="tizi-llm-stat"><b>交叉跨越</b> ${c.count} 处${c.grounded === c.count ? ' · 全锚定' : ''}</span>`);
    }
    return chips.length ? `<div class="tizi-llm-stats">${chips.join('')}</div>` : '';
  }

  // 专供中栏顶部折叠过程抽屉内嵌使用（不含开发术语 N1-L，不独立占屏）
  T.buildSemanticMapDrawerHtml = function () {
    const sm = T.statusData?.semantic_map;
    if (!sm || (!sm.project_summary && !(sm.doc_roles || []).length)) return '';
    const roles = Array.isArray(sm.doc_roles) ? sm.doc_roles : [];
    const segs = (Array.isArray(sm.segments_overview) ? sm.segments_overview : [])
      .map(formatSegmentItem)
      .filter(Boolean);
    const segHtml = segs.length
      ? `<div class="tizi-llm-chips">${segs.slice(0, 6).map(s => `<span class="tizi-llm-chip">${escHtml(s)}</span>`).join('')}</div>`
      : '';
    const rolePills = roles.slice(0, 10).map(r => {
      const [lbl, cls] = DOC_ROLE_META[r.role] || [r.role || '其它', ''];
      const fname = String(r.rel || '').split(/[\\/]/).pop() || r.rel || '';
      return `<span class="tizi-llm-role-pill" title="${escHtml(`${r.rel}：${r.reason || ''}`)}"><i class="badge ${cls}">${escHtml(lbl)}</i><span>${escHtml(fname)}</span></span>`;
    }).join('');
    return `
      <div class="tizi-v2-drawer-sec">
        <div class="tizi-v2-drawer-sec-head">
          <b>图纸分册识别（${roles.length} 份）</b>
          <button type="button" class="tizi-v2-foot-link" data-sc-open-tab="discover">查看完整分册 →</button>
        </div>
        ${sm.project_summary ? `<p class="tizi-v2-drawer-sum">${escHtml(sm.project_summary)}</p>` : ''}
        ${segHtml}
        ${rolePills ? `<div class="tizi-llm-role-pills">${rolePills}</div>` : ''}
      </div>`;
  };

  T.buildSemanticMapCardHtml = function (mode = 'full') {
    const sm = T.statusData?.semantic_map;
    if (!sm || (!sm.project_summary && !(sm.doc_roles || []).length)) return '';
    if (mode === 'inline') {
      return T.buildSemanticMapDrawerHtml();
    }
    const roles = Array.isArray(sm.doc_roles) ? sm.doc_roles : [];
    const segs = (Array.isArray(sm.segments_overview) ? sm.segments_overview : [])
      .map(formatSegmentItem)
      .filter(Boolean);
    const notes = (Array.isArray(sm.notes) ? sm.notes : []).filter(Boolean);
    const modelName = sm.usage?.model || '';
    const tierHtml = buildTierStatsHtml(sm.tier_stats);

    const roleRows = roles.map(r => {
      const [lbl, cls] = DOC_ROLE_META[r.role] || [r.role || '其它', ''];
      const confPct = r.confidence != null ? `${Math.round(Number(r.confidence) * 100)}%` : '—';
      const rel = String(r.rel || '');
      const isPdf = rel.toLowerCase().endsWith('.pdf');
      return `<tr>
        <td title="${escHtml(rel)}"><code>${escHtml(rel || '—')}</code></td>
        <td><span class="badge ${cls}">${escHtml(lbl)}</span></td>
        <td class="tizi-num">${confPct}</td>
        <td>${escHtml(r.reason || '—')}</td>
        <td>${isPdf ? `<button type="button" class="link-button" data-open-pdf="${escHtml(rel)}">查看图纸</button>` : '—'}</td>
      </tr>`;
    }).join('');

    return `
      <div class="card tizi-llm-card tizi-llm-map">
        <div class="card-head">
          <h3>图纸分册语义识别</h3>
          <span class="tag">${escHtml(modelName ? `智能理解 · ${modelName}` : '工程分册语义识别')}</span>
        </div>
        ${sm.project_summary ? `<p class="tizi-llm-summary">${escHtml(sm.project_summary)}</p>` : ''}
        ${segs.length ? `<div class="tizi-llm-chips">${segs.map(s => `<span class="tizi-llm-chip">${escHtml(s)}</span>`).join('')}</div>` : ''}
        ${tierHtml}
        ${roleRows ? `
          <div class="table-scroll" style="margin-top:10px">
            <table>
              <thead><tr><th>分册文件</th><th>业务角色</th><th>置信度</th><th>识别依据</th><th>操作</th></tr></thead>
              <tbody>${roleRows}</tbody>
            </table>
          </div>` : ''}
        ${notes.length ? `<ul class="tizi-llm-notes">${notes.map(n => `<li>${escHtml(n)}</li>`).join('')}</ul>` : ''}
      </div>`;
  };

  T.buildDiagnosisCardHtml = function (mode = 'full') {
    // 中栏不再渲染独立诊断卡片墙，已并入统一风险清单
    if (mode === 'inline') return '';
    const diag = T.statusData?.diagnosis;
    if (!diag || (!diag.overall_summary && !(diag.diagnoses || []).length && !diag.missing_checks?.length)) return '';
    const items = [...(Array.isArray(diag.diagnoses) ? diag.diagnoses : [])]
      .sort((a, b) => normPrio(a.priority).rank - normPrio(b.priority).rank);
    const highCnt = items.filter(d => normPrio(d.priority).cls === 'high').length;
    const medCnt = items.filter(d => normPrio(d.priority).cls === 'medium').length;
    const roundNo = Number(diag.round_index || 0) + 1;

    const renderItem = d => {
      const pm = normPrio(d.priority);
      const code = String(d.chk_code || 'CHK').toUpperCase();
      const targetSheet = CHK_SHEET_MAP[code] || '';
      const aiPrompt = `请结合 ${code} 诊断（${d.root_cause || ''}），按规则重新提取或补全缺失数据：${d.suggested_action || ''}`;
      const aiBtn = `<button type="button" class="button" style="font-size:11.5px;padding:3px 9px" data-diag-ai-sheet="${escHtml(targetSheet || '杆塔明细表')}" data-diag-ai-prompt="${escHtml(aiPrompt)}">✦ AI按建议补提</button>`;
      const jumpBtn = targetSheet
        ? `<button type="button" class="button" style="font-size:11.5px;padding:3px 9px" data-diag-sheet="${escHtml(targetSheet)}">核对《${escHtml(targetSheet)}》→</button>`
        : '';
      return `<div class="tizi-diag-item prio-${pm.cls}" data-diag-code="${escHtml(code)}">
        <div class="tizi-diag-head">
          <div class="tizi-diag-tags">
            <span class="tizi-diag-code">${escHtml(code)}</span>
            <span class="tizi-diag-cat">${escHtml(d.category || '对账差异')}</span>
            <span class="tizi-diag-prio prio-${pm.cls}">${pm.label}</span>
          </div>
          <div style="display:inline-flex;gap:5px;flex-wrap:wrap">${aiBtn}${jumpBtn}</div>
        </div>
        <p class="hint">${Array.isArray(d.evidence_ids) && d.evidence_ids.length
          ? '引用 ' + escHtml(d.evidence_ids.join('、')) + ' · 仅供复核'
          : '模型未提供可核验引用，请核对本轮实算结果'}</p>
        ${d.root_cause ? `<p class="tizi-diag-cause"><b>归因：</b>${escHtml(d.root_cause)}</p>` : ''}
        ${d.suggested_action ? `<p class="tizi-diag-action"><b>建议：</b>${escHtml(d.suggested_action)}</p>` : ''}
      </div>`;
    };

    return `
      <div class="card tizi-llm-card tizi-llm-diag">
        <div class="card-head">
          <h3>对账偏差智能归因分析</h3>
          <div class="tizi-diag-head-badges">
            <span class="tag">第 ${roundNo} 轮校核</span>
            ${highCnt > 0 ? `<span class="tizi-sc-pill p0">高优 ${highCnt}</span>` : ''}
            ${medCnt > 0 ? `<span class="tizi-sc-pill p1">中优 ${medCnt}</span>` : ''}
            ${items.length > 0 && highCnt === 0 && medCnt === 0 ? `<span class="tizi-sc-pill ok">${items.length} 条复核建议</span>` : ''}
          </div>
        </div>
        ${diag.missing_checks?.length ? '<p class="hint">以下检查缺少有效归因，请按实算结果复核 ' + escHtml(diag.missing_checks.join('、')) + '</p>' : ''}
        ${diag.overall_summary ? `<div class="tizi-llm-summary diag">${escHtml(diag.overall_summary)}</div>` : ''}
        ${items.length
          ? `<div class="tizi-diag-list">${items.map(renderItem).join('')}</div>`
          : '<p class="hint" style="margin:6px 0 0">本轮没有可展示的归因，校验状态请查看实算结果。</p>'}
      </div>`;
  };

  T.bindLlmCardEvents = function (root) {
    if (!root) return;
    root.querySelectorAll('[data-sc-open-tab]').forEach(btn => {
      btn.onclick = () => {
        const tab = btn.dataset.scOpenTab || 'discover';
        if (view !== 'drawing') switchView('drawing');
        if (typeof togglePanel === 'function') togglePanel(true);
        T.switchTiziTab(tab, true);
      };
    });
    root.querySelectorAll('[data-diag-sheet]').forEach(btn => {
      btn.onclick = () => {
        const sname = btn.dataset.diagSheet || '';
        if (sname) T.jumpToSheetCell(sname, null, '', false);
      };
    });
    root.querySelectorAll('[data-diag-ai-prompt]').forEach(btn => {
      btn.onclick = () => {
        if (typeof T.promptAiEdit === 'function') {
          T.promptAiEdit(btn.dataset.diagAiPrompt || '', {
            sheet: btn.dataset.diagAiSheet || '',
            scope: 'sheet',
          });
        }
      };
    });
  };

  // ---------- AI 对话修改 / 规则重提取 预览确认卡 & 批次一键撤销条
  const OP_LABEL_CN = {
    set_value: '条件赋值',
    transform_column: '规则换算',
    cross_sheet_lookup: '跨表补齐',
    reextract_pdf_text: '图纸规则重提',
  };

  function ensureProposalSelection(prop) {
    const pid = prop.proposal_id || 'cur';
    if (!T.proposalSelectedMap[pid]) {
      const s = new Set();
      (prop.items || []).forEach(it => {
        if (it.selected !== false && it.guardrail_ok !== false) s.add(String(it.item_id));
      });
      T.proposalSelectedMap[pid] = s;
    }
    return T.proposalSelectedMap[pid];
  }

  T.buildProposalInlineHtml = function () {
    const prop = T.statusData?.pending_proposal;
    const batches = Array.isArray(T.statusData?.ai_batches) ? T.statusData.ai_batches : [];
    const latestActive = batches.find(b => !b.reverted);

    let propHtml = '';
    if (prop && prop.status === 'pending' && Array.isArray(prop.items) && prop.items.length) {
      const selSet = ensureProposalSelection(prop);
      const st = prop.stats || {};
      const items = prop.items;
      const selCnt = items.filter(it => selSet.has(String(it.item_id))).length;
      const opLbl = OP_LABEL_CN[prop.op] || 'AI 规则修改';

      const chkDeltaHtml = (Array.isArray(prop.chk_delta) && prop.chk_delta.length)
        ? `<div class="tizi-prop-chk-strip">${prop.chk_delta.map(d =>
            `<span class="tizi-prop-chk ${d.improved ? 'good' : (d.regressed ? 'bad' : '')}"><b>${escHtml(d.code)}</b> ${escHtml(d.before)} → ${escHtml(d.after)}</span>`
          ).join('')}</div>`
        : '';

      const rowsHtml = items.slice(0, 60).map(it => {
        const id = String(it.item_id);
        const checked = selSet.has(id);
        const warnCls = it.guardrail_ok === false ? ' warn' : '';
        const oldTxt = it.old_value === null || it.old_value === undefined || it.old_value === '' ? '空' : String(it.old_value);
        const newTxt = it.new_value === null || it.new_value === undefined || it.new_value === '' ? '空' : String(it.new_value);
        const ev = it.evidence && it.evidence.file
          ? `P${it.evidence.page || '?'} · ${it.evidence.quote || it.evidence.file}`
          : (it.formula_trace || it.note || '');
        return `<div class="tizi-prop-row${warnCls}">
          <label class="tizi-prop-chkbox"><input type="checkbox" data-prop-item="${escHtml(id)}" ${checked ? 'checked' : ''} ${(T.proposalSubmitting || it.guardrail_ok === false) ? 'disabled title="未通过安全校核，禁止批量直接写入"' : ''}></label>
          <div class="tizi-prop-main">
            <div class="tizi-prop-top">
              <b>${escHtml(it.anchor || `第${Number(it.row_idx) + 1}行`)}</b>
              <span class="tizi-prop-col">${escHtml(it.col_key)}</span>
              <span class="tizi-prop-diff"><del>${escHtml(oldTxt)}</del> → <ins>${escHtml(newTxt)}</ins></span>
            </div>
            ${ev ? `<div class="tizi-prop-ev" title="${escHtml(ev)}">${escHtml(ev)}</div>` : ''}
            ${it.guardrail_ok === false ? `<div class="tizi-prop-warn">⚠ ${escHtml(it.guardrail_reason || '未通过安全校核，请人工核对')}</div>` : ''}
          </div>
          <button type="button" class="tizi-sc-act" style="padding:2px 7px;font-size:10.5px;flex-shrink:0" data-sc-inspect-sheet="${escHtml(it.sheet)}" data-sc-inspect-row="${it.row_idx}" data-sc-inspect-col="${escHtml(it.col_key)}">定位 →</button>
        </div>`;
      }).join('');

      propHtml = `
        <div class="tizi-sc-proposal" id="tiziScProposalBox" data-proposal-id="${escHtml(prop.proposal_id)}">
          <div class="tizi-sc-proposal-head">
            <span class="tizi-sc-proposal-title"><span class="tizi-llm-tag">AI 拟改</span> ${escHtml(opLbl)} · 《${escHtml(prop.sheet)}》</span>
            <span class="tizi-sc-hitl-badges">
              <span class="tizi-sc-pill ok">变更 ${items.length} 格</span>
              ${st.skipped_manual ? `<span class="tizi-sc-pill muted">保留人工 ${st.skipped_manual}</span>` : ''}
              ${st.rejected_guardrail ? `<span class="tizi-sc-pill p0">拦截 ${st.rejected_guardrail}</span>` : ''}
            </span>
          </div>
          <p class="tizi-sc-proposal-rule">${escHtml(prop.rule_summary || '')}</p>
          ${chkDeltaHtml}
          <div class="tizi-prop-toolbar">
            <span>已勾选 <b id="tiziPropSelCnt">${selCnt}</b> / ${items.length}${items.length > 60 ? '（预览前 60 条）' : ''}</span>
            <div style="display:inline-flex;gap:6px">
              <button type="button" class="link-button" id="tiziPropSelAll">全选安全项</button>
              <button type="button" class="link-button" id="tiziPropSelNone">全不选</button>
            </div>
          </div>
          <div class="tizi-prop-list">${rowsHtml}</div>
          <div class="tizi-sc-hitl-bar">
            <label class="tizi-sc-hitl-chk"><input type="checkbox" id="tiziPropPromoteChk" ${T.proposalPromoteRule ? 'checked' : ''} ${T.proposalSubmitting ? 'disabled' : ''}> 记住本次提取规则</label>
            <div class="tizi-sc-hitl-cta">
              <button type="button" class="tizi-sc-act" id="tiziPropDiscardBtn" ${T.proposalSubmitting ? 'disabled' : ''}>放弃</button>
              <button type="button" class="tizi-sc-act primary" id="tiziPropApplyBtn" ${(selCnt === 0 || T.proposalSubmitting) ? 'disabled' : ''}>${T.proposalSubmitting ? '● 正在写入并重算对账…' : `✓ 确认写入 (${selCnt} 格)`}</button>
            </div>
          </div>
        </div>`;
    }

    const batchBarHtml = latestActive ? `
      <div class="tizi-sc-batch-bar">
        <span>✓ 最近 AI 批修改（${latestActive.applied_count} 格 · ${escHtml((latestActive.rule_summary || '').slice(0, 44))}）</span>
        <button type="button" class="tizi-sc-act" style="padding:2px 9px;font-size:11px" data-revert-batch="${escHtml(latestActive.batch_id)}">↶ 整批撤销</button>
      </div>` : '';

    return propHtml + batchBarHtml;
  };

  T.bindProposalEvents = function (host) {
    if (!host) return;
    const box = host.querySelector('#tiziScProposalBox');
    const prop = T.statusData?.pending_proposal;
    if (box && prop) {
      const selSet = ensureProposalSelection(prop);
      const syncBtns = () => {
        const cnt = (prop.items || []).filter(it => selSet.has(String(it.item_id))).length;
        const cntEl = box.querySelector('#tiziPropSelCnt');
        if (cntEl) cntEl.textContent = String(cnt);
        const applyBtn = box.querySelector('#tiziPropApplyBtn');
        if (applyBtn) {
          applyBtn.disabled = cnt === 0 || T.proposalSubmitting;
          applyBtn.textContent = T.proposalSubmitting ? '● 正在写入并重算对账…' : `✓ 确认写入 (${cnt} 格)`;
        }
      };
      box.querySelectorAll('[data-prop-item]').forEach(chk => {
        chk.onchange = () => {
          const id = String(chk.dataset.propItem);
          if (chk.checked) selSet.add(id); else selSet.delete(id);
          syncBtns();
          if (view === 'drawing' && T.activeTab === 'table') T.renderPane();
        };
      });
      box.querySelector('#tiziPropSelAll')?.addEventListener('click', () => {
        selSet.clear();
        (prop.items || []).forEach(it => { if (it.guardrail_ok !== false) selSet.add(String(it.item_id)); });
        box.querySelectorAll('[data-prop-item]').forEach(c => { c.checked = selSet.has(String(c.dataset.propItem)); });
        syncBtns();
        if (view === 'drawing' && T.activeTab === 'table') T.renderPane();
      });
      box.querySelector('#tiziPropSelNone')?.addEventListener('click', () => {
        selSet.clear();
        box.querySelectorAll('[data-prop-item]').forEach(c => { c.checked = false; });
        syncBtns();
        if (view === 'drawing' && T.activeTab === 'table') T.renderPane();
      });
      box.querySelector('#tiziPropPromoteChk')?.addEventListener('change', e => {
        T.proposalPromoteRule = Boolean(e.target.checked);
      });
      box.querySelector('#tiziPropDiscardBtn')?.addEventListener('click', async () => {
        try {
          await T.tiziPost('proposal/discard', { proposal_id: prop.proposal_id });
          delete T.proposalSelectedMap[prop.proposal_id];
          toast('已放弃该修改提案');
          await T.loadStatus(false);
        } catch (e) { toast(e.message); }
      });
      box.querySelector('#tiziPropApplyBtn')?.addEventListener('click', async () => {
        const chosenIds = Array.from(selSet);
        if (!chosenIds.length || T.proposalSubmitting) return;
        T.proposalSubmitting = true;
        syncBtns();
        try {
          const res = await T.tiziPost('proposal/apply', {
            proposal_id: prop.proposal_id,
            item_ids: chosenIds,
            promote_rule: T.proposalPromoteRule,
            notify_chat: true,
          });
          delete T.proposalSelectedMap[prop.proposal_id];
          toast(`已写入 ${res.applied} 个单元格${res.promoted ? '，规则已保存' : ''}`);
          if (typeof refresh === 'function') await refresh(true);
          await T.loadStatus(true);
        } catch (e) {
          toast(e.message);
        } finally {
          T.proposalSubmitting = false;
          if (typeof T.renderStreamCard === 'function') T.renderStreamCard(false);
        }
      });
    }
    host.querySelectorAll('[data-revert-batch]').forEach(btn => {
      btn.onclick = async () => {
        try {
          const res = await T.tiziPost('proposal/revert', { batch_id: btn.dataset.revertBatch || '', notify_chat: true });
          toast(`已整批撤销 ${res.reverted} 个单元格并重算对账`);
          if (typeof refresh === 'function') await refresh(true);
          await T.loadStatus(true);
        } catch (e) { toast(e.message); }
      };
    });
  };
})();
