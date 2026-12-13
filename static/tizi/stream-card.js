// 中栏统一交付卡引擎（SSE 实时流 + 5 态生命周期 + 顶部折叠过程胶囊 + 4 业务 KPI）
(function () {
  const T = window.__TIZI__;
  if (!T) return;
  const { escHtml, STREAM_SHEETS_ORDER } = T;
  const CORE_SHEETS = Array.isArray(T.CORE_SHEETS) && T.CORE_SHEETS.length
    ? T.CORE_SHEETS
    : ['基本信息', '杆塔明细表', '基础库', '基础明细表'];

  function openRightReview(opts = {}) {
    if (typeof T._openRightReviewSafe === 'function') {
      return T._openRightReviewSafe(opts);
    }
    if (typeof T.openRightReviewFilter === 'function') {
      return T.openRightReviewFilter(opts);
    }
    if (view !== 'drawing' && typeof switchView === 'function') switchView('drawing');
    if (typeof togglePanel === 'function') togglePanel(true);
    if (opts.mode === 'check') {
      if (typeof T.switchTiziTab === 'function') T.switchTiziTab('delivery', true);
      return;
    }
    if (typeof T.jumpToSheetCell === 'function') {
      T.jumpToSheetCell(opts.sheet || '杆塔明细表', null, '', Boolean(opts.openPdf));
    }
  }

  function stopStreamClock() {
    if (T.streamClockTimer) {
      clearInterval(T.streamClockTimer);
      T.streamClockTimer = null;
    }
  }

  T.closeTiziStream = function () {
    if (T.streamES) {
      try { T.streamES.close(); } catch {}
      T.streamES = null;
    }
    stopStreamClock();
  };

  function formatElapsed(ms) {
    const s = Math.max(0, Number(ms || 0)) / 1000;
    if (s < 60) return `${s.toFixed(1)}s`;
    const m = Math.floor(s / 60);
    return `${String(m).padStart(2, '0')}:${(s % 60).toFixed(1).padStart(4, '0')}`;
  }

  function resolveFrozenElapsedMs() {
    const stepsSumMs = (T.streamState.steps || []).reduce(
      (acc, st) => acc + Math.max(0, Number(st.durationMs || 0)),
      0,
    );
    const rawMs = Math.max(0, Number(T.streamState.elapsedMs || 0));
    return rawMs || stepsSumMs;
  }

  function startStreamClock() {
    if (T.streamClockTimer) return;
    T.streamClockTimer = setInterval(() => {
      if (T.streamState.status !== 'running') {
        stopStreamClock();
        return;
      }
      const signal = T.streamHostEl?.querySelector('.tizi-sc-response');
      if (signal) signal.textContent = responseText();
      const el = T.streamHostEl?.querySelector('.tizi-sc-timer');
      if (el) {
        const ms = T.streamState.startedAtMs
          ? (Date.now() - T.streamState.startedAtMs)
          : T.streamState.elapsedMs;
        el.textContent = formatElapsed(Math.max(ms, T.streamState.elapsedMs));
      }
    }, 100);
  }

  const STAGE_ALIAS = {
    n1_ingest: 'discover',
    n2_route_schema: 'carrier',
    n3_extract_det: 'parse',
    n3v_extract_vis: 'visual',
    n4_validate: 'validate',
    n5_plan_revisit: 'revisit',
    n6_visual_revisit: 'revisit',
    n7_hitl_gate: 'hitl_gate',
    n8_post_hitl: 'recompute',
    n9_export: 'export',
  };

  const STAGE_TITLES = {
    discover: '目录探查与分册去重',
    carrier: '图纸版式与载体识别',
    parse: '主表坐标解析',
    workbook_basic: '《基本信息》与线路段主数据',
    workbook_tower_mat: '杆塔明细与设备材料清册',
    workbook_str_fdn: '串型汇总、勘测土质与基础库联动',
    validate: '全工程双源总量对账',
    hitl_gate: '造价复核与偏差核验',
    visual: '扫描件识别',
    revisit: '定向回看',
    recompute: '复核后重算',
    export: '输出准备与导出',
  };

  function ensureStreamStep(stageId, title = '') {
    const normId = STAGE_ALIAS[stageId] || stageId || 'parse';
    const displayTitle = title || STAGE_TITLES[normId] || normId;
    let st = T.streamState.steps.find(x => x.id === normId);
    if (!st) {
      st = {
        id: normId, title: displayTitle,
        status: 'pending', summary: '', durationMs: 0,
        ticker: '', findings: [], checks: [], activities: [],
      };
      T.streamState.steps.push(st);
    } else {
      if (!Array.isArray(st.activities)) st.activities = [];
      if (title) st.title = title;
      else if (STAGE_TITLES[normId] && st.title === normId) st.title = STAGE_TITLES[normId];
    }
    return st;
  }

  function applyStreamEvent(ev, isReplay = false) {
    if (!ev || typeof ev !== 'object') return;
    const seq = Number(ev.seq || 0);
    if (ev.run_id && T.streamState.runId && ev.run_id !== T.streamState.runId && ev.kind !== 'run_start') return;
    if (seq && seq <= T.streamState.lastSeq && (!ev.run_id || ev.run_id === T.streamState.runId)) return;
    if (seq) T.streamState.lastSeq = seq;
    if (!isReplay) {
      T.streamState.lastResponseAt = Date.now();
      T.streamState.disconnected = false;
    }
    if (ev.run_id && !T.streamState.runId) T.streamState.runId = ev.run_id;
    if (typeof ev.elapsed_ms === 'number' && ev.elapsed_ms >= T.streamState.elapsedMs) {
      T.streamState.elapsedMs = ev.elapsed_ms;
    }
    const kind = ev.kind;
    const stage = STAGE_ALIAS[ev.node] || STAGE_ALIAS[ev.stage] || ev.stage;
    if (kind === 'run_start') {
      T.resultsDocked = false;
      const userScrolledAway = T.streamState.userScrolledAway;
      T.streamState = T.freshStreamState();
      T.streamState.userScrolledAway = userScrolledAway;
      T.streamState.lastResponseAt = Date.now();
      T.streamState.runId = ev.run_id || `run-${Date.now()}`;
      T.streamState.status = 'running';
      T.streamState.startedAtMs = isReplay ? 0 : Date.now();
      T.streamState.lastSeq = seq;
      T.streamState.isFull = ev.is_full !== false;
      T.streamState.traceCollapsed = false;
      T.streamState.userToggledTrace = false;
      T.streamState.steps = (ev.steps_plan || []).map(p => ({
        id: p.id, title: p.title, status: 'pending',
        summary: '', durationMs: 0, ticker: '', findings: [], checks: [], activities: [],
      }));
      if (!isReplay) startStreamClock();
    } else if (kind === 'activity') {
      const normStage = stage || 'discover';
      const meta = [
        ev.skill_version || ev.version ? `版本 ${ev.skill_version || ev.version}` : '',
        ev.configured_engine && `配置 ${ev.configured_engine}`, ev.actual_engine && `实际 ${ev.actual_engine}`,
        ev.fallback_engine && `回退 ${ev.fallback_engine}`,
        ev.adopted === true ? '已采用' : (ev.adopted === false ? '未采用' : ''),
        ev.scope, ev.outcome,
      ].filter(Boolean).join(' · ');
      const item = {
        seq,
        category: String(ev.category || 'engine').toLowerCase(),
        stage: normStage,
        title: String(ev.title || ''),
        target: String(ev.target || ''),
        server: String(ev.server || ''),
        status: String(ev.status || 'done').toLowerCase(),
        duration_ms: Number(ev.duration_ms || 0),
        summary: String(ev.summary || ''),
        args: ev.args && typeof ev.args === 'object'
          ? Object.fromEntries(Object.entries(ev.args).filter(([key]) => /^(sheet|page|pages|rows|count|unit|engine|limit|code|round)$/.test(key))) : null,
        result: [ev.result, meta].filter(Boolean).join(' · '),
        source: String(ev.source || ''),
        ts: String(ev.ts || ''),
      };
      if (!Array.isArray(T.streamState.activities)) T.streamState.activities = [];
      T.streamState.activities.push(item);
      const st = ensureStreamStep(normStage);
      if (!Array.isArray(st.activities)) st.activities = [];
      st.activities.push(item);
    } else if (kind === 'stage_start' || kind === 'node_start') {
      T.streamState.status = 'running';
      const st = ensureStreamStep(stage, ev.title);
      if (Number(ev.round || 1) > (st.round || 1)) {
        st.history = [...(st.history || []), { round: st.round || 1, summary: st.summary, checks: st.checks }];
        st.summary = '';
        st.checks = [];
      }
      st.round = Number(ev.round || 1);
      st.status = 'running';
      st.ticker = `正在执行：${st.title}…`;
      if (stage === 'recompute') {
        const gate = ensureStreamStep('hitl_gate');
        gate.status = 'done';
        gate.summary = '已提交审核';
      }
    } else if (kind === 'hitl_interrupt') {
      T.streamState.interrupt = ev;
      const st = ensureStreamStep('hitl_gate');
      st.status = 'paused';
      st.summary = ev.message || '等待人工审核';
    } else if (kind === 'vlm_patch_applied') {
      const st = ensureStreamStep('revisit');
      st.findings.push({ sheet: ev.sheet, row: ev.row_idx, col: ev.col_key, level: 'warn',
        text: `${ev.entity_id || ev.sheet} · 回看写入 ${Number(ev.applied || 0)} 格，待确认`,
        crop: ev.crop_uri, evidence: ev.evidence_uri });
    } else if (kind === 'ticker') {
      const st = ensureStreamStep(ev.stage || 'parse');
      if (st.status === 'pending') st.status = 'running';
      const count = ev.completed ?? ev.processed;
      const total = Number(ev.total);
      const amount = count == null ? '' : `已处理 ${count}${total > 0 ? '/' + total : ''} ${ev.unit || ''}`;
      st.ticker = [ev.text || ev.file || st.title, amount].filter(Boolean).join(' · ');
      if (ev.file) {
        st.files ||= {};
        if (ev.done || (total > 0 && count >= total)) delete st.files[ev.file];
        else st.files[ev.file] = st.ticker;
      }
    } else if (kind === 'finding') {
      const st = ensureStreamStep(ev.stage || 'workbook_tower_mat');
      st.findings.push({
        level: ev.level || 'info',
        text: String(ev.text || ''),
        sheet: ev.sheet || '',
        row: ev.row,
        col: ev.col || '',
      });
    } else if (kind === 'sheet_ready') {
      const sname = ev.sheet;
      if (sname) {
        T.streamState.sheets[sname] = {
          name: sname,
          short_title: ev.short_title || sname,
          rows: Number(ev.rows || 0),
          pending: Number(ev.pending || 0),
          conflict: Number(ev.conflict || 0),
          coverage: Number(ev.coverage || 0),
          missing_source: ev.missing_source || '',
          template_only: Boolean(ev.template_only || ev.manual_template_only),
          manual_only: Boolean(ev.manual_only || ev.manual_template_only),
          ready: Boolean(ev.ready || Number(ev.rows || 0) > 0 || ev.template_only || ev.manual_template_only),
        };
        if (!isReplay && T.statusData) {
          const list = Array.isArray(T.statusData.sheets) ? T.statusData.sheets : [];
          const idx = list.findIndex(x => x.name === sname);
          const merged = { ...(idx >= 0 ? list[idx] : {}), ...T.streamState.sheets[sname] };
          if (idx >= 0) list[idx] = merged; else list.push(merged);
          T.statusData.sheets = list;
          if (T.statusData.tizi) {
            T.statusData.tizi.workbook_summary = {
              ...(T.statusData.tizi.workbook_summary || {}),
              towers: sname === '杆塔明细表' ? merged.rows : (T.statusData.tizi.workbook_summary?.towers || 0),
              sheets_ready: list.filter(x => Number(x.rows || 0) > 0 || x.template_only || x.manual_template_only || x.ready).length,
            };
          }
          T.renderTabs();
        }
      }
    } else if (kind === 'check_result') {
      const st = ensureStreamStep(ev.stage || 'validate', '全工程双源总量对账');
      if (st.status === 'pending') st.status = 'running';
      const idx = st.checks.findIndex(x => x.code === ev.code);
      const item = {
        code: ev.code || 'CHK', name: ev.name || '',
        actual: ev.actual, expect: ev.expect, unit: ev.unit || '',
        rate: ev.rate, ok: Boolean(ev.ok), threshold: ev.threshold ?? ev.tolerance, diff: ev.diff,
        kind: ev.check_kind || ev.kind_label || 'normal', coverage: ev.coverage,
        required_for_export: ev.required_for_export,
        note: ev.note || '',
      };
      if (idx >= 0) st.checks[idx] = item; else st.checks.push(item);
    } else if (kind === 'stage_done' || kind === 'node_done') {
      const st = ensureStreamStep(stage);
      st.round = Number(ev.round || 1);
      st.status = 'done';
      st.summary = String(ev.summary || '完成');
      st.durationMs = Number(ev.duration_ms || 0);
      if (ev.metrics?.pages) T.streamState.totalPages = Number(ev.metrics.pages);
    } else if (kind === 'run_done') {
      const paused = ev.harness_status === 'paused_hitl' || Boolean(ev.interrupt);
      T.streamState.interrupt = ev.interrupt || T.streamState.interrupt;
      T.streamState.status = paused ? 'paused_hitl' : 'ready';
      T.streamState.workbookSummary = ev.workbook_summary || T.streamState.workbookSummary;
      if (typeof ev.elapsed_ms === 'number' && ev.elapsed_ms > 0) {
        T.streamState.elapsedMs = ev.elapsed_ms;
      }
      if (Array.isArray(ev.sheets)) {
        ev.sheets.forEach(s => {
          T.streamState.sheets[s.name] = {
            name: s.name, short_title: s.short_title || s.name,
            rows: Number(s.rows || 0), pending: Number(s.pending || 0),
            conflict: Number(s.conflict || 0), coverage: Number(s.coverage || 0),
            missing_source: s.missing_source || '',
            template_only: Boolean(s.template_only || s.manual_template_only),
            manual_only: Boolean(s.manual_only || s.manual_template_only),
            ready: Boolean(s.ready || Number(s.rows || 0) > 0 || s.template_only || s.manual_template_only),
          };
        });
      }
      T.streamState.steps.forEach(st => { if (st.status === 'running') st.status = 'pending'; });
      T.streamState.traceCollapsed = !paused;
      T.streamState.userToggledTrace = false;
      if (!isReplay) T.closeTiziStream();
    } else if (kind === 'run_error') {
      T.streamState.status = 'error';
      T.streamState.error = String(ev.error || '解析异常');
      const cur = T.streamState.steps.find(st => st.status === 'running');
      if (cur) cur.status = 'err';
      T.streamState.traceCollapsed = false;
      if (!isReplay) T.closeTiziStream();
    }
  }

  T.hydrateStreamFromTrace = function (trace) {
    if (!trace?.run_id) {
      if (!trace?.running) {
        T.closeTiziStream();
        T.streamState = T.freshStreamState();
      }
      return;
    }
    const old = T.streamState;
    const changed = trace.run_id !== old.runId;
    if (!changed && Number(trace.last_seq) < old.lastSeq) return;
    const summary = trace.stage_progress?.run_id === trace.run_id ? trace.stage_progress : {};
    const rebuild = changed || old.gap || !old.lastSeq;
    if (rebuild) {
      if (changed) T.closeTiziStream();
      T.streamState = T.freshStreamState();
      T.streamState.runId = trace.run_id;
      for (const step of trace.steps_plan || []) ensureStreamStep(step.id, step.title);
    }
    // 摘要按业务键压缩，不能把已裁掉的 ticker 当作新的断线缺口。
    for (const ev of [...(summary.events || []), ...(trace.events || [])].sort((a, b) => a.seq - b.seq)) {
      if (ev.run_id && ev.run_id !== trace.run_id) continue;
      applyStreamEvent(ev, true);
    }
    const state = T.streamState;
    if (!changed && rebuild) {
      state.userScrolledAway = old.userScrolledAway;
      state.userToggledStages = old.userToggledStages;
      if (old.userToggledTrace) {
        state.userToggledTrace = true;
        state.traceCollapsed = old.traceCollapsed;
      }
    }
    state.progress = summary;
    state.lastSeq = Math.max(state.lastSeq, Number(summary.covered_seq || trace.last_seq || 0));
    state.gap = false;
    state.disconnected = false;
    const terminal = ['paused_hitl', 'error', 'ready'].includes(trace.status);
    if (trace.running && !trace.frozen && !terminal) {
      state.status = 'running';
      if (!state.startedAtMs) state.startedAtMs = Date.now() - Number(trace.elapsed_ms || 0);
      if (!state.userToggledTrace) state.traceCollapsed = false;
      startStreamClock();
      if (!T.streamES) T.connectTiziStream(state.lastSeq);
    } else {
      T.closeTiziStream();
      if (terminal) state.status = trace.status;
      else if (state.status === 'running') state.status = 'ready';
      state.elapsedMs = Number(trace.elapsed_ms ?? state.elapsedMs);
      if (!state.userToggledTrace) state.traceCollapsed = state.status === 'ready';
    }
    T.renderStreamCard(false);
  };

  function scheduleStreamRender() {
    if (T.streamRafId) return;
    T.streamRafId = requestAnimationFrame(() => {
      T.streamRafId = 0;
      T.renderStreamCard(true);
    });
  }

  T.connectTiziStream = function (sinceSeq = 0) {
    T.closeTiziStream();
    if (typeof EventSource === 'undefined') {
      T.schedulePoll();
      return;
    }
    const rawUrl = `/api/tizi/stream?since=${Math.max(0, Number(sinceSeq) || 0)}`;
    const url = typeof T.withSidUrl === 'function' ? T.withSidUrl(rawUrl) : rawUrl;
    const es = new EventSource(url);
    T.streamES = es;
    startStreamClock();

    const sid = T.sessionId;
    const current = () => es === T.streamES && sid === T.sessionId;
    const onEv = e => {
      if (!current()) return;
      try {
        const ev = JSON.parse(e.data);
        const state = T.streamState;
        const same = !ev.run_id || !state.runId || state.runId === ev.run_id;
        if (!same && ev.kind !== 'run_start') return;
        if (same && ev.seq <= state.lastSeq) return;
        if (ev.kind !== 'run_start' && ev.seq > state.lastSeq + 1 && !state.gap) {
          state.gap = true;
          T.loadStatus(false);
        }
        applyStreamEvent(ev, false);
        scheduleStreamRender();
        if (ev.kind === 'run_done' || ev.kind === 'run_error') {
          T.wasRunning = false;
          T.closeTiziStream();
          T.loadStatus(true).then(() => {
            if (typeof refresh === 'function') refresh(true);
          });
        }
      } catch (error) {
        console.warn('[tizi] 事件解析失败，尝试恢复快照', error);
        T.schedulePoll();
      }
    };
    ['activity', 'node_start', 'node_done', 'vlm_patch_applied', 'hitl_interrupt', 'run_start', 'stage_start', 'ticker', 'finding', 'sheet_ready', 'check_result', 'stage_done', 'run_done', 'run_error']
      .forEach(k => es.addEventListener(k, onEv));
    es.addEventListener('stream_end', () => {
      if (!current()) return;
      T.closeTiziStream();
      if (T.wasRunning) {
        T.wasRunning = false;
        T.loadStatus(true);
      }
    });
    es.onerror = () => {
      if (!current()) return;
      T.closeTiziStream();
      T.streamState.disconnected = true;
      scheduleStreamRender();
      if (T.streamState.status === 'running' || T.isRunning()) {
        T.schedulePoll();
      }
    };
  };

  function ensureStreamHost() {
    if (!T.streamHostEl) {
      T.streamHostEl = document.createElement('div');
      T.streamHostEl.id = 'tiziStreamHost';
      T.streamHostEl.className = 'tizi-stream-host';
      T.streamHostEl.hidden = true;
    }
    const chat = $('chat');
    if (chat && !chat.dataset.tiziScrollBound) {
      chat.dataset.tiziScrollBound = '1';
      chat.addEventListener('scroll', () => {
        const nearBottom = (chat.scrollHeight - chat.scrollTop - chat.clientHeight) < 48;
        T.streamState.userScrolledAway = !nearBottom;
        const btn = T.streamHostEl?.querySelector('#tiziScJumpBottom');
        if (btn) btn.hidden = nearBottom || T.streamState.status !== 'running';
      }, { passive: true });
    }
    return T.streamHostEl;
  }

  function shouldShowStreamCard() {
    if (view !== 'drawing') return false;
    const tz = T.tiziSummary();
    return Boolean(
      T.streamState.runId
      || tz.status === 'paused_hitl'
      || T.hasRows()
      || (T.statusData?.exports || []).length
      || T.statusData?.semantic_map
      || T.statusData?.diagnosis
      || T.statusData?.pending_proposal
      || (T.statusData?.ai_batches || []).some(b => !b.reverted)
      || T.hitlSubmitting
    );
  }

  T.attachStreamHost = function () {
    const host = ensureStreamHost();
    const chat = $('chat');
    const show = shouldShowStreamCard();
    host.hidden = !show;
    if (chat && show && (host.parentElement !== chat || chat.lastElementChild !== host)) {
      chat.append(host);
    }
  };

  function responseText() {
    const state = T.streamState;
    if (state.disconnected) return '连接中断，正在恢复状态';
    if (state.gap) return '正在补齐阶段结果';
    const age = Math.floor((Date.now() - (state.lastResponseAt || state.startedAtMs || Date.now())) / 1000);
    return `${age > 30 ? '等待引擎返回 · ' : ''}最近响应 ${Math.max(0, age)} 秒前`;
  }

  function extractProjectScale(sheetMap, checksAll) {
    const wb = T.workbookSummary();
    const sm = T.statusData?.semantic_map || {};
    const segOverview = Array.isArray(sm.segments_overview) ? sm.segments_overview : [];
    const basicRows = Number(sheetMap['基本信息']?.rows || 0);
    const segments = segOverview.length || basicRows || 0;
    const towers = Number(wb.towers || sheetMap['杆塔明细表']?.rows || 0);

    let lengthKm = null;
    const chk02 = (checksAll || []).find(c => String(c.code || '').toUpperCase() === 'CHK-02' && c.actual != null);
    if (chk02 && Number.isFinite(Number(chk02.actual)) && Number(chk02.actual) > 0) {
      lengthKm = Number(chk02.actual);
    } else if (segOverview.length) {
      let sum = 0;
      let hit = false;
      for (const s of segOverview) {
        const v = Number(s?.length_km);
        if (Number.isFinite(v) && v > 0) { sum += v; hit = true; }
      }
      if (hit) lengthKm = sum;
    }

    const pdfCnt = Number(
      T.statusData?.discover?.scanned
      || (T.statusData?.src_info || []).length
      || (sm.doc_roles || []).length
      || 0,
    );
    const totalPages = Number(
      T.streamState.totalPages
      || (T.statusData?.src_info || []).reduce((acc, x) => acc + Number(x?.pages || 0), 0)
      || (T.statusData?.discover?.files || []).reduce((acc, x) => acc + Number(x?.pages || 0), 0)
      || 0,
    );
    return { segments, towers, lengthKm, pdfCnt, totalPages };
  }

  function buildExecutiveSummary(scale, stateInfo) {
    const { segments, towers, lengthKm } = scale;
    const { isActionNeeded, isExported, isNeedsResign, p0Cnt, p1Cnt, checkInfo, exportsList } = stateInfo;
    const subParts = [];
    if (towers > 0) subParts.push(`${towers} 基`);
    if (lengthKm != null && lengthKm > 0) subParts.push(`${Number(lengthKm.toFixed(3))} km`);
    let prefix = '';
    if (segments > 0 && subParts.length) prefix = `${segments} 个单项工程（${subParts.join('、')}）`;
    else if (segments > 0) prefix = `${segments} 个单项工程`;
    else if (subParts.length) prefix = `本工程（${subParts.join('、')}）`;
    else prefix = '本工程';

    if (isExported) {
      return `${prefix}正式提资单已签发生成（共 ${exportsList.length} 个文件），可直接下载导入或继续在右侧复核明细。`;
    }
    if (isActionNeeded) {
      const issues = [];
      if (p0Cnt > 0) issues.push(`${p0Cnt} 处数值冲突`);
      if (checkInfo.red.length > 0) issues.push(`${checkInfo.red.length} 项数据缺漏`);
      if (checkInfo.amber.length > 0) issues.push(`${checkInfo.amber.length} 项总量口径偏差`);
      if (p1Cnt > 0) issues.push(`${p1Cnt} 处 AI 待核格`);
      const issueText = issues.length ? issues.join('、') : '待复核项';
      return `${prefix}核心交付表已就绪；当前有 ${issueText}，需确认后签发正式提资单。`;
    }
    if (isNeedsResign) {
      return `${prefix}数据已修订，请核对变化并重新签发。`;
    }
    return `${prefix}提取阶段已结束，${checkInfo.all.length ? '请检查核验结果和导出范围。' : '尚未核验。'}`;
  }

  function buildKpiStripHtml(scale, sheetMap, checkInfo, p0Cnt, p1Cnt) {
    // 1) 工程规模
    const scaleMainParts = [];
    if (scale.towers > 0) scaleMainParts.push(`${scale.towers} 基`);
    if (scale.lengthKm != null && scale.lengthKm > 0) scaleMainParts.push(`${Number(scale.lengthKm.toFixed(1))} km`);
    const scaleMain = scaleMainParts.length
      ? scaleMainParts.join(' · ')
      : (scale.segments > 0 ? `${scale.segments} 个单项` : '已解析');
    const gantriesCnt = (T.statusData?.excluded_gantries || []).length;
    const scaleSub = scale.segments > 0
      ? `${scale.segments} 个单项工程`
      : (gantriesCnt > 0 ? `已剔除 ${gantriesCnt} 基构架` : '施工图主数据');

    // 2) 核心交付表（消除 4 核心表 vs 9 表的口径误解；template_only 核心表结构就绪不误判缺失）
    const isSheetStructReady = s => Boolean(s && (Number(s.rows || 0) > 0 || s.template_only || s.manual_template_only || s.ready));
    const coreReady = CORE_SHEETS.filter(n => isSheetStructReady(sheetMap[n])).length;
    const allReady = STREAM_SHEETS_ORDER.filter(s => isSheetStructReady(sheetMap[s.name])).length;
    const allTotal = STREAM_SHEETS_ORDER.length;
    const templateOnlyCoreEmpty = CORE_SHEETS.filter(n => {
      const s = sheetMap[n];
      return Boolean(s && (s.template_only || s.manual_template_only) && Number(s.rows || 0) === 0);
    });
    const autoCoreExtracted = Math.max(0, coreReady - templateOnlyCoreEmpty.length);
    const coreSubText = templateOnlyCoreEmpty.length > 0
      ? (templateOnlyCoreEmpty.length === 1 && templateOnlyCoreEmpty[0] === '基础库'
          ? `${autoCoreExtracted} 表自动提取 · 基础库按模板展示`
          : `${autoCoreExtracted} 表自动提取 · ${templateOnlyCoreEmpty.join('/')}按模板展示`)
      : `共解析 ${allReady}/${allTotal} 表`;
    const sheetTone = coreReady === CORE_SHEETS.length ? 'good' : (coreReady > 0 ? 'warn' : '');

    // 3) 对账健康度（严格三态展示，杜绝误导性 6/12）
    const passedCnt = checkInfo.passed.length;
    const actionChkCnt = checkInfo.actionable.length;
    const mutedCnt = checkInfo.muted.length;
    const hasSkippedLib = (checkInfo.muted || []).some(c => String(c?.kind || '').trim().toLowerCase() === 'skipped_manual_lib');
    let healthMain = '暂无对账';
    let healthTone = '';
    let healthSub = '等待校验';
    if (checkInfo.all.length > 0) {
      if (actionChkCnt > 0) {
        healthMain = `${passedCnt} 通过 · ${actionChkCnt} 偏差`;
        healthTone = checkInfo.red.length > 0 ? 'bad' : 'warn';
      } else {
        healthMain = `${passedCnt} 项通过`;
        healthTone = 'good';
      }
      healthSub = mutedCnt > 0
        ? (hasSkippedLib ? `${mutedCnt} 免提/无基准` : `${mutedCnt} 无基准/已核`)
        : (actionChkCnt > 0 ? `共 ${passedCnt + actionChkCnt} 项核验` : '已记录核验结果');
    }

    // 4) 待处理（仅统计真正可操作项：阻断/偏差校验 + 数值冲突 + AI待核，绝不含图纸留空）
    const actionableTotal = actionChkCnt + p0Cnt + p1Cnt;
    const todoTone = actionableTotal === 0 ? 'good' : ((p0Cnt > 0 || checkInfo.red.length > 0) ? 'bad' : 'warn');
    const todoParts = [];
    if (p0Cnt > 0) todoParts.push(`${p0Cnt} 冲突`);
    if (actionChkCnt > 0) todoParts.push(`${actionChkCnt} 偏差`);
    if (p1Cnt > 0) todoParts.push(`${p1Cnt} 待核`);
    const todoSub = todoParts.length ? todoParts.join(' · ') : '当前未列出待处理项';
    const todoFilterMode = p0Cnt > 0 ? 'conflict' : (p1Cnt > 0 ? 'pending' : 'check');

    return `<div class="tizi-v2-kpis" role="region" aria-label="提资关键指标">
      <button type="button" class="tizi-v2-kpi" data-v2-kpi-sheet="杆塔明细表" title="在右侧查看杆塔明细表">
        <span class="tizi-v2-kpi-lbl">工程规模</span>
        <strong class="tizi-v2-kpi-val">${escHtml(scaleMain)}</strong>
        <small class="tizi-v2-kpi-sub">${escHtml(scaleSub)}</small>
      </button>
      <button type="button" class="tizi-v2-kpi" data-v2-kpi-sheet="基本信息" title="在右侧查看核心交付表">
        <span class="tizi-v2-kpi-lbl">核心交付表</span>
        <strong class="tizi-v2-kpi-val ${sheetTone}">${coreReady}/${CORE_SHEETS.length} 核心表</strong>
        <small class="tizi-v2-kpi-sub">${escHtml(coreSubText)}</small>
      </button>
      <button type="button" class="tizi-v2-kpi" data-v2-open-filter="check" title="在右侧查看全工程对账明细">
        <span class="tizi-v2-kpi-lbl">对账健康度</span>
        <strong class="tizi-v2-kpi-val ${healthTone}">${escHtml(healthMain)}</strong>
        <small class="tizi-v2-kpi-sub">${escHtml(healthSub)}</small>
      </button>
      <button type="button" class="tizi-v2-kpi" data-v2-open-filter="${todoFilterMode}" ${todoFilterMode !== 'check' ? 'data-v2-open-pdf="1"' : ''} title="定位待处理项">
        <span class="tizi-v2-kpi-lbl">待处理</span>
        <strong class="tizi-v2-kpi-val ${todoTone}">${actionableTotal} 项</strong>
        <small class="tizi-v2-kpi-sub">${escHtml(todoSub)}</small>
      </button>
    </div>`;
  }

  // 清单只抽取可公开的业务字段。严禁把原始状态、模型入参或图纸路径整体序列化。
  function safeText(value) {
    return String(value ?? '').replace(/(?:[a-z]:[\\/]|\\\\|(?:^|[^\w.])\/(?!\/))[^\s，；。]+/gi, '[路径]')
      .replace(/(?:bearer|api[_-]?key|token|password|secret|prompt)\s*[:= ]\s*.*/gi, '[已隐藏]').slice(0, 500);
  }

  function describeCheck(c) {
    const unit = c.unit || '';
    const actual = c.actual == null ? '未提取' : c.actual + unit;
    const expect = c.expect == null ? '无基准' : c.expect + unit;
    const values = [`实得 ${actual}`, `对照 ${expect}`];
    if (c.actual != null && c.expect != null && Number.isFinite(c.actual - c.expect)) {
      const delta = Math.abs(c.actual - c.expect);
      values.push(`绝对差 ${+delta.toFixed(5)}${unit}`);
      if (Number(c.expect) !== 0) values.push(`相对差 ${(delta / Math.abs(c.expect) * 100).toFixed(2)}%`);
    }
    const limit = c.threshold ?? c.tolerance ?? c.tol;
    if (limit != null) values.push(`阈值 ${limit}`);
    return [...values, c.scope, c.note].filter(Boolean).join(' · ');
  }

  function groupedActivities(items) {
    const groups = [];
    for (const item of items) {
      const key = [item.stage, item.category, item.target, item.title, item.status].join('|');
      if (groups.at(-1)?.key === key) groups.at(-1).items.push(item);
      else groups.push({ key, items: [item] });
    }
    return groups.map(({ items }) => {
      const html = T.renderWorkBuddyTraceItems(items);
      if (items.length === 1) return html;
      const sources = [...new Set(items.map(x => x.source).filter(Boolean))];
      return `<details><summary>${escHtml(items[0].title || items[0].target)} × ${items.length}${sources.length ? ' · ' + sources.length + ' 个来源' : ''}</summary>${html}</details>`;
    }).join('');
  }

  function sourceList(data) {
    const byFile = new Map((data.src_info || []).map(f => [f.path_rel || f.name, f]));
    const records = (data.discover?.files || []).map(f => {
      const src = byFile.get(f.rel || f.name);
      if (src) byFile.delete(f.rel || f.name);
      return { ...f, ...src };
    });
    return [...records, ...byFile.values()].map(f => ({
      name: String(f.name || f.path_rel || f.rel || '').split(/[\\/]/).pop(),
      role: f.reason || f.error || f.role || f.kind || '',
      carrier: f.carrier || '', pages: f.pages, status: f.skipped || f.error ? '排除' : f.pipeline || '',
    }));
  }

  function stageReport(sheetMap, checks, hitl) {
    const data = T.statusData || {};
    const state = T.streamState;
    const progress = state.progress || {};
    const issues = [...(hitl.items || [])].sort((a, b) => a.priority.localeCompare(b.priority));
    const changes = (data.revisions || []).map(r => ({
      sheet: r.sheet, row: r.row, column: r.column, entity: r.tower,
      old: r.old, value: r.value, time: r.time,
    }));
    const report = {
      notice: '过程记录，禁止作为正式导入文件', run_id: state.runId, generated_at: new Date().toISOString(),
      data_version: progress.data_version || `${state.runId}@${state.lastSeq}`,
      status: state.status, covered_seq: state.lastSeq,
      sources: sourceList(data),
      stages: state.steps.map(s => ({ id: s.id, title: s.title, round: s.round, status: s.status, summary: s.summary,
        history: (s.history || []).map(h => ({ round: h.round, summary: h.summary })) })),
      sheets: Object.values(sheetMap).map(s => ({
        name: s.name, rows: s.rows, pending: s.pending, conflict: s.conflict,
        template_only: s.template_only || s.manual_template_only, missing_source: s.missing_source,
      })),
      checks: checks.all.map(c => ({ code: c.code, name: c.name, actual: c.actual, expect: c.expect,
        unit: c.unit, kind: c.kind, ok: c.ok, note: c.note })),
      issues: issues.map(i => ({
        priority: i.priority, sheet: i.sheet, entity: i.entity_id, row: i.row_idx, column: i.col_key,
        value: i.current_value, reason: i.reason, page: i.evidence_page,
        candidates: (i.conflict_candidates || []).map(c => ({ label: c.label || c.source || c.engine, value: c.value })),
      })),
      revisits: (progress.events || []).filter(e => e.kind === 'vlm_patch_applied')
        .map(e => ({ round: e.round, sheet: e.sheet, entity: e.entity_id, row: e.row_idx, applied: e.applied, changes: e.changes })),
      changes,
    };
    return JSON.parse(JSON.stringify(report, (key, v) => typeof v === 'string' ? safeText(v) : v));
  }

  function stageResultsHtml(report, running, hitl) {
    const btn = (sheet, row, col, title) => `<button type="button" class="tizi-v2-foot-link"
      data-sc-finding-sheet="${escHtml(sheet)}" data-sc-finding-row="${escHtml(row ?? '')}"
      data-sc-finding-col="${escHtml(col || '')}">${escHtml(title)}</button>`;
    const sheets = report.sheets.map(s => {
      const rows = Number(s.rows || 0);
      const count = rows ? `${rows} 行 · ${s.pending ?? '—'} 格待核 · ${s.conflict ?? '—'} 格冲突`
        : s.template_only ? '仅有模板' : s.missing_source ? '缺少来源' : running && !T.streamState.sheets[s.name] ? '尚未处理' : '0 行';
      const label = rows || s.template_only ? btn(s.name, null, '', s.name) : escHtml(s.name);
      return `<div class="tizi-sc-result-row">${label}<span>${escHtml(count)} ${escHtml(s.missing_source || '')}</span></div>`;
    }).join('');
    const items = report.issues.map(i => {
      const candidates = i.candidates.map(c => `${c.label || '候选'} ${c.value ?? '留空'}`).join(' / ');
      const location = i.page ? `第 ${i.page} 页` : '页码或精确框未提供';
      const target = i.row == null ? '' : btn(i.sheet, i.row, i.column, '查看单元格与原图');
      return `<li>${escHtml([i.priority, i.sheet, i.entity, i.column, i.reason, candidates, location].filter(Boolean).join(' · '))} ${target}</li>`;
    }).join('');
    const changes = report.changes.map(c => `<li>${btn(c.sheet, c.row, c.column, [c.sheet, c.entity, c.column].filter(Boolean).join(' · '))}
      ${escHtml(c.old ?? '留空')} → ${escHtml(c.value ?? '留空')}</li>`).join('');
    const sources = report.sources.map(f => `<li>${escHtml([f.name, f.role, f.carrier, f.pages != null ? f.pages + ' 页' : '', f.status].filter(Boolean).join(' · '))}</li>`).join('');
    const prev = Object.entries(T.streamState.progress?.history || {}).map(([id, h]) =>
      `<li>${escHtml(STAGE_TITLES[id] || id)} · ${h.stale ? '待重新核验' : '沿用上轮'} · ${escHtml(h.summary)}</li>`).join('');
    const checks = report.checks.map(c => `<li>${escHtml(c.code)} ${escHtml(c.name)} · ${escHtml(describeCheck(c))}</li>`).join('');
    const section = (label, html) => html ? `<details><summary>${label}</summary><ul>${html}</ul></details>` : '';
    return `<section class="tizi-sc-results">
      ${running ? '<div class="tizi-sc-preview">过程预览 · 尚未完成校验 · 只读</div>' : ''}
      ${sheets ? `<div class="tizi-sc-sheet-results">${sheets}</div>` : ''}
      <details data-sc-results>
        <summary>查看阶段结果 · ${report.checks.length ? report.checks.length + ' 项检查记录' : '尚未核验'}</summary>
        ${section('查看差异与证据（' + report.issues.length + '）', items)}
        ${section('选源清单（' + report.sources.length + '）', sources)}
        ${section('核验明细', checks)}
        ${section('最近修订前后值', changes)}
        ${section('上轮阶段', prev)}
        <div class="tizi-sc-result-row"><small>${escHtml(report.notice)} · 版本 ${escHtml(report.data_version.slice(0, 16))}</small>
          <button type="button" id="tiziScDownloadReport" class="tizi-v2-foot-link">导出过程清单 ↓</button></div>
      </details>
      ${running ? '<small>继续提取中，暂不需要处理。可点击表名查看已写入的行。</small>' : ''}
    </section>`;
  }

  function buildStepsTimelineHtml() {
    return T.streamState.steps.map(st => {
      const stepCls = st.status || 'wait';
      const manual = T.streamState.userToggledStages[st.id];
      const expanded = manual !== undefined ? Boolean(manual) : (st.status === 'running' || st.status === 'err');
      const stepActs = Array.isArray(st.activities) ? st.activities : [];
      const hasBody = Boolean(st.ticker || st.findings.length || st.checks.length || st.history?.length || st.summary);
      const stepPillsHtml = (stepActs.length && typeof T.renderWorkBuddyCountPills === 'function')
        ? `<span class="tizi-wb-step-pills">${T.renderWorkBuddyCountPills(stepActs, true)}</span>`
        : '';
      const historyHtml = (st.history || []).map(h => `<div>第 ${h.round} 轮 · ${escHtml(h.summary)}</div>`).join('');
      const filesHtml = Object.values(st.files || {}).map(text => `<div>${escHtml(text)}</div>`).join('');
      const findingsHtml = st.findings.map((f, idx) => {
        const ico = f.level === 'conflict' ? '🔴' : f.level === 'warn' ? '⚠' : f.level === 'good' ? '✓' : 'ℹ';
        const clickable = Boolean(f.sheet);
        const crop = /^04_ocr_crops\/[a-z0-9_./-]+\.png$/i.test(f.crop || '')
          ? `<a target="_blank" rel="noopener" href="${escHtml(T.withSidUrl('/api/tizi/artifact?uri=' + encodeURIComponent(f.crop)))}">查看裁片</a>` : '';
        return `<div class="tizi-sc-finding ${escHtml(f.level)}${clickable ? ' clickable' : ''}" ${clickable ? `data-sc-finding-sheet="${escHtml(f.sheet)}" data-sc-finding-row="${f.row ?? ''}" data-sc-finding-col="${escHtml(f.col || '')}" title="点击打开右侧对应工作表"` : ''} data-fidx="${idx}"><span>${ico}</span><span>${escHtml(f.text)}</span>${crop}</div>`;
      }).join('');
      const checksHtml = st.checks.length
        ? `<div class="tizi-sc-checks">${st.checks.map(c => {
            const kind = String(c.kind || 'normal').toLowerCase();
            const isSkippedLib = kind === 'skipped_manual_lib';
            const isMuted = isSkippedLib || (!c.ok && (kind === 'acknowledged_incomplete' || kind === 'missing_baseline' || c.required_for_export === false));
            const cls = isSkippedLib ? 'muted' : (c.ok ? 'ok' : (isMuted ? 'muted' : (kind === 'incomplete' ? 'warn' : 'bad')));
            const stTxt = isSkippedLib
              ? '按规范免提'
              : (c.ok
                ? '通过'
                : (kind === 'acknowledged_incomplete' || (!c.ok && c.required_for_export === false && kind !== 'missing_baseline')
                  ? '已核放行'
                  : (kind === 'missing_baseline'
                    ? '无独立基准'
                    : (kind === 'incomplete'
                      ? (c.coverage != null ? `覆盖${Math.round(c.coverage * 100)}%` : '待补全')
                      : '超差'))));
            return `<div class="tizi-sc-chk ${cls}" title="${escHtml(c.note || c.name)}"><b>${isSkippedLib ? 'ℹ' : (c.ok ? '✓' : (isMuted ? 'ℹ' : '!'))} ${escHtml(c.code)}</b><span>${escHtml(c.name)} · ${escHtml(describeCheck(c))}</span><em>${escHtml(stTxt)}</em></div>`;
          }).join('')}</div>`
        : '';
      const bodyHtml = expanded && hasBody
        ? `<div class="tizi-sc-step-body">${st.status === 'running' && st.ticker ? `<div class="tizi-sc-ticker">${escHtml(st.ticker)}</div>` : ''}${historyHtml}${filesHtml}${st.summary ? '<div>' + escHtml(st.summary) + '</div>' : ''}${findingsHtml}${checksHtml}</div>`
        : '';
      return `<div class="tizi-sc-step ${stepCls}">
        <span class="tizi-sc-step-icon" aria-hidden="true"></span>
        <button type="button" class="tizi-sc-step-row" data-sc-stage="${escHtml(st.id)}" aria-expanded="${expanded}">
          <span class="tizi-sc-step-name">${escHtml(st.title)}</span>
          ${st.summary ? `<span class="tizi-sc-step-sum">${escHtml(st.summary)}</span>` : ''}
          ${stepPillsHtml}
          ${st.durationMs ? `<span class="tizi-sc-step-dur">${formatElapsed(st.durationMs)}</span>` : ''}
        </button>
        ${bodyHtml}
      </div>`;
    }).join('');
  }

  T.renderStreamCard = function (autoScroll = false) {
    const host = ensureStreamHost();
    T.attachStreamHost();
    if (!shouldShowStreamCard()) {
      host.hidden = true;
      return;
    }
    const chat = $('chat');
    const wasNearBottom = chat ? (chat.scrollHeight - chat.scrollTop - chat.clientHeight) < 56 : true;

    const tz = T.tiziSummary();
    const st = T.streamState;
    const livePause = st.status === 'paused_hitl' && tz.status !== 'paused_hitl';
    const hitl = (livePause && st.interrupt) || T.statusData?.hitl_review || st.interrupt || {};
    const fullQ = T.fullReviewQueue;
    const p0Cnt = Number(hitl.p0_count ?? fullQ?.p0_count ?? 0);
    const p1Cnt = Number(hitl.p1_count ?? fullQ?.p1_count ?? 0);
    const exportsList = (T.statusData?.exports || []).filter(f => /^tizi_(?:standard(?:_.*)?|audit)\.xlsx$/.test(f.name));
    const hitlGate = hitl.export_gate || fullQ?.export_gate || null;

    const checkInfo = typeof T.classifyWorkbookChecks === 'function'
      ? T.classifyWorkbookChecks()
      : { all: [], passed: [], red: [], amber: [], actionable: [], muted: [] };

    const gateBlocked = Boolean(hitlGate && hitlGate.allowed === false);
    const hasFormal = T.hasFormalExports();

    // 5 态生命周期判定
    const busy = T.hitlSubmitting || T.approvingExport;
    const status = st.status === 'idle' ? tz.status : st.status;
    const isRun = busy || status === 'running';
    const isPaused = !isRun && status === 'paused_hitl';
    const isErr = !isRun && status === 'error';
    const isExported = !isRun && !isErr && !isPaused && hasFormal && hitlGate?.allowed === true && p0Cnt === 0 && p1Cnt === 0;
    const isActionNeeded = !isRun && !isErr && !isExported && (isPaused || p0Cnt > 0 || p1Cnt > 0 || checkInfo.actionable.length > 0 || gateBlocked);
    const hasUserEdits = Boolean((T.statusData?.revisions || []).length || (T.statusData?.ai_batches || []).some(b => !b.reverted));
    const isNeedsResign = !isRun && !isErr && !isExported && T.hasRows() && T.needsResignExport() && hasUserEdits;

    if (!isRun) stopStreamClock();

    const sheetMap = { ...T.streamState.sheets };
    if (Array.isArray(T.statusData?.sheets)) {
      T.statusData.sheets.forEach(s => {
        if (s?.name && (!sheetMap[s.name] || !isRun)) sheetMap[s.name] = s;
      });
    }
    const hasAnySheet = Object.values(sheetMap).some(s => Number(s.rows) > 0 || s.template_only) || T.hasRows();
    const report = stageReport(sheetMap, checkInfo, hitl);
    const resultsHtml = stageResultsHtml(report, isRun, hitl);
    const auditHtml = isPaused ? `<div class="tizi-sc-audit">
      <strong>等待审核 · 正式版暂不可导出</strong>
      <span>P0 阻断 ${p0Cnt} 项 · P1 待确认 ${p1Cnt} 项 · P2 留空提示 ${Number(hitl.p2_count || 0)} 项</span>
      <button type="button" class="tizi-v2-btn ghost" id="tiziScOpenDeliveryBtn">进入审核台</button>
    </div>` : '';
    const scale = extractProjectScale(sheetMap, checkInfo.all);
    const hasSteps = T.streamState.steps.length > 0;
    const stepsHtml = hasSteps ? buildStepsTimelineHtml() : '';

    let cardInnerHtml = '';
    let cardStateCls = 'ready';

    const allActs = Array.isArray(T.streamState.activities) ? T.streamState.activities : [];
    const activityDrawerHtml = (allActs.length && typeof T.renderWorkBuddyTraceItems === 'function')
      ? `<details class="tizi-v2-drawer-sec tizi-wb-drawer-sec">
          <summary class="tizi-v2-drawer-sec-head">
            <span class="tizi-wb-sec-title">
              <b>技能、MCP 与解析引擎调用轨迹（${allActs.length} 项）</b>
              ${typeof T.renderWorkBuddyCountPills === 'function' ? T.renderWorkBuddyCountPills(allActs, true) : ''}
            </span>
            <button type="button" class="tizi-v2-foot-link" data-tizi-open-ext="mcp">管理技能与 MCP →</button>
          </summary>
          ${groupedActivities(allActs)}
        </details>`
      : '<small>本轮暂无技能、工具或引擎调用记录。</small>';

    if (isRun) {
      cardStateCls = 'running';
      const runningStep = T.streamState.steps.filter(s => s.status === 'running').at(-1);
      const files = Object.keys(runningStep?.files || {}).length;
      const liveText = busy ? '正在复核并重新计算，等待导出门禁结果' :
        runningStep?.ticker || '正在编排施工图提取步骤…';
      const dispMs = T.streamState.startedAtMs
        ? Math.max(Date.now() - T.streamState.startedAtMs, T.streamState.elapsedMs)
        : T.streamState.elapsedMs;

      cardInnerHtml = `
        <div class="tizi-v2-run-head">
          <div class="tizi-v2-run-title">
            <span class="tizi-sc-dot live" aria-hidden="true"></span>
            <b>${escHtml(busy ? '重算中' : runningStep?.title || '正在提取施工图')}${files > 1 ? ' · ' + files + ' 份文件并行' : ''}</b>
            ${allActs.length && typeof T.renderWorkBuddyCountPills === 'function' ? `<span class="tizi-wb-cap-pills">${T.renderWorkBuddyCountPills(allActs, true)}</span>` : ''}
          </div>
          <div class="tizi-sc-meta">
            <span class="tizi-sc-timer">${formatElapsed(dispMs)}</span>
            ${busy ? '' : `<span class="tizi-sc-response">${responseText()}</span>`}
          </div>
        </div>
        <div class="tizi-agent-live">${escHtml(liveText)}</div>
        ${resultsHtml}
        ${hasSteps ? `<div class="tizi-sc-steps">${stepsHtml}</div>` : ''}
        ${activityDrawerHtml ? `<div class="tizi-v2-process-drawer is-live">${activityDrawerHtml}</div>` : ''}
      `;
    } else {
      cardStateCls = isErr ? 'error' : (isExported ? 'exported' : (isActionNeeded ? 'action-needed' : 'ready'));
      const frozenMs = resolveFrozenElapsedMs();
      const elapsedTxt = frozenMs > 0 ? formatElapsed(frozenMs) : '';
      const scopeParts = [];
      if (scale.pdfCnt > 0) scopeParts.push(`${scale.pdfCnt} 份`);
      if (scale.totalPages > 0) scopeParts.push(`${scale.totalPages} 页`);
      const scopeTxt = scopeParts.length ? scopeParts.join(' / ') : (hasSteps ? `${T.streamState.steps.length} 步` : '全部');
      const semanticDrawerHtml = (!isErr && typeof T.buildSemanticMapDrawerHtml === 'function')
        ? T.buildSemanticMapDrawerHtml()
        : '';
      const hasDrawerContent = hasSteps || Boolean(activityDrawerHtml) || Boolean(semanticDrawerHtml);
      const collapsed = Boolean(T.streamState.traceCollapsed);
      const capsulePillsHtml = (allActs.length && typeof T.renderWorkBuddyCountPills === 'function')
        ? `<span class="tizi-wb-cap-pills">${T.renderWorkBuddyCountPills(allActs, true)}</span>`
        : '';

      const capsuleHtml = hasDrawerContent ? `
        <button type="button" class="tizi-v2-capsule" id="tiziScFoldBtn" aria-expanded="${!collapsed}">
          <span class="tizi-v2-capsule-left">
            <span class="tizi-v2-capsule-arrow" aria-hidden="true">${collapsed ? '▸' : '▾'}</span>
            <span>${isErr ? '施工图提取中断' : `已完成 ${escHtml(scopeTxt)} 施工图提取`}${elapsedTxt ? ` · 用时 <b>${escHtml(elapsedTxt)}</b>` : ''}</span>
            ${capsulePillsHtml}
          </span>
          <span class="tizi-v2-capsule-toggle">${collapsed ? '查看过程、技能与分册 ▾' : '收起过程与分册 ▴'}</span>
        </button>
        ${!collapsed ? `<div class="tizi-v2-process-drawer">
          ${hasSteps ? `<div class="tizi-sc-steps">${stepsHtml}</div>` : ''}
          ${activityDrawerHtml}
          ${semanticDrawerHtml}
        </div>` : ''}` : '';

      if (isErr) {
        cardInnerHtml = `
          ${capsuleHtml}
          <div class="tizi-v2-err-box">
            <span class="tizi-sc-dot err" aria-hidden="true">!</span>
            <div>
              <b>施工图提取未完成 · 最近完成 ${escHtml(st.steps.filter(s => s.status === 'done').at(-1)?.title || '无已完成阶段')}</b>
              <button type="button" id="tiziScRetry" class="tizi-v2-foot-link">检查资料并重跑</button>
              <p>${escHtml(T.streamState.error || tz.error || '解析过程发生异常，右侧若已有部分明细表仍可核对。')}</p>
            </div>
          </div>${resultsHtml}`;
      } else {
        const statePill = isExported
          ? '<span class="tizi-v2-state-pill ok">✓ 已生成正式版</span>'
          : isActionNeeded
            ? (p0Cnt > 0 || checkInfo.red.length > 0
              ? '<span class="tizi-v2-state-pill bad">待处理风险</span>'
              : '<span class="tizi-v2-state-pill warn">待确认偏差</span>')
            : (isNeedsResign
              ? '<span class="tizi-v2-state-pill warn">已修订待重签</span>'
              : '<span class="tizi-v2-state-pill">提取结束</span>');

        const execSummary = isPaused ? '提取已结束，请先核对阻断项和待确认格。' : buildExecutiveSummary(scale, {
          isActionNeeded,
          isExported,
          isNeedsResign,
          p0Cnt,
          p1Cnt,
          checkInfo,
          exportsList,
        });
        const kpiStripHtml = hasAnySheet
          ? buildKpiStripHtml(scale, sheetMap, checkInfo, p0Cnt, p1Cnt)
          : '';
        const resignBannerHtml = isNeedsResign
          ? `<div class="tizi-v2-resign-banner">✎ 工作簿内容已修订，旧版正式提资单已自动失效，请重新签发以包含最新修改。</div>`
          : '';
        const proposalInlineHtml = typeof T.buildProposalInlineHtml === 'function'
          ? T.buildProposalInlineHtml()
          : '';

        let bodyActionHtml = '';
        if (isExported) {
          const deliveryHtml = typeof T.buildDeliveryInlineHtml === 'function'
            ? T.buildDeliveryInlineHtml(exportsList)
            : '';
          const mutedHtml = typeof T.buildMutedFootnoteHtml === 'function'
            ? T.buildMutedFootnoteHtml(checkInfo)
            : '';
          bodyActionHtml = `${deliveryHtml}${mutedHtml}`;
        } else if (hasAnySheet && typeof T.buildUnifiedCenterActionHtml === 'function') {
          bodyActionHtml = T.buildUnifiedCenterActionHtml({ checkInfo, isNeedsResign });
        }

        cardInnerHtml = `
          ${auditHtml}
          ${st.exportError ? '<div class="tizi-v2-err-box">文件生成失败 · ' + escHtml(st.exportError) + '</div>' : ''}
          ${capsuleHtml}
          <div class="tizi-v2-summary-row">
            <p class="tizi-v2-summary">${escHtml(execSummary)}</p>
            ${statePill}
          </div>
          ${kpiStripHtml}
          ${resultsHtml}
          ${resignBannerHtml}
          ${proposalInlineHtml}
          ${bodyActionHtml}
        `;
      }
    }

    host.hidden = false;
    const openDetails = [...host.querySelectorAll('details')].map(el => el.open);
    host.innerHTML = `
      <div class="tizi-sc-card tizi-v2-card ${cardStateCls}">
        ${cardInnerHtml}
      </div>
      <button type="button" class="tizi-sc-jump-bottom" id="tiziScJumpBottom" ${!(isRun && T.streamState.userScrolledAway) ? 'hidden' : ''}>↓ 查看最新解析进度</button>
    `;

    host.querySelectorAll('details').forEach((el, i) => { if (openDetails[i]) el.open = true; });
    host.querySelector('#tiziScRetry')?.addEventListener('click', () => T.switchTiziTab('discover', true));
    host.querySelector('#tiziScDownloadReport')?.addEventListener('click', () => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }));
      const a = document.createElement('a');
      a.href = url;
      a.download = `提资过程记录-${report.run_id}.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
    // 绑定事件
    host.querySelector('#tiziScFoldBtn')?.addEventListener('click', () => {
      T.streamState.traceCollapsed = !T.streamState.traceCollapsed;
      T.streamState.userToggledTrace = true;
      T.renderStreamCard(false);
    });
    host.querySelectorAll('[data-sc-stage]').forEach(btn => {
      btn.onclick = () => {
        const sid = btn.dataset.scStage;
        const st = T.streamState.steps.find(x => x.id === sid);
        const cur = T.streamState.userToggledStages[sid] !== undefined
          ? T.streamState.userToggledStages[sid]
          : (st?.status === 'running' || st?.status === 'err');
        T.streamState.userToggledStages[sid] = !cur;
        T.renderStreamCard(false);
      };
    });
    host.querySelectorAll('[data-sc-finding-sheet]').forEach(el => {
      el.onclick = e => e.target.closest('a') ? undefined : T.jumpToSheetCell(
        el.dataset.scFindingSheet,
        el.dataset.scFindingRow !== '' ? Number(el.dataset.scFindingRow) : null,
        el.dataset.scFindingCol || '',
        el.dataset.scFindingRow !== '',
      );
    });
    host.querySelectorAll('[data-v2-kpi-sheet]').forEach(btn => {
      btn.onclick = () => openRightReview({ mode: 'sheet', sheet: btn.dataset.v2KpiSheet || '杆塔明细表' });
    });
    host.querySelector('#tiziScOpenDeliveryBtn')?.addEventListener('click', () => {
      openRightReview({ mode: 'check' });
    });
    host.querySelector('#tiziScJumpBottom')?.addEventListener('click', () => {
      if (chat) chat.scrollTo({ top: chat.scrollHeight, behavior: 'smooth' });
      T.streamState.userScrolledAway = false;
    });

    if (typeof T.bindHitlInlineEvents === 'function') T.bindHitlInlineEvents(host);
    if (typeof T.bindLlmCardEvents === 'function') T.bindLlmCardEvents(host);
    if (typeof T.bindProposalEvents === 'function') T.bindProposalEvents(host);

    if (hasAnySheet && !T.resultsDocked && view === 'drawing') {
      T.resultsDocked = true;
      if (typeof togglePanel === 'function' && !document.body.classList.contains('panel-open')) togglePanel(true);
      if (!T.tabChosenByUser && T.activeTab !== 'table' && typeof T.switchTiziTab === 'function') {
        T.switchTiziTab('table', false);
      }
    }

    if (autoScroll && chat && wasNearBottom && !T.streamState.userScrolledAway && !T.splitPdfMode && !host.querySelector('details[open]')) {
      chat.scrollTop = chat.scrollHeight;
      requestAnimationFrame(() => {
        if (!T.streamState.userScrolledAway && !T.splitPdfMode) chat.scrollTop = chat.scrollHeight;
        if (typeof updateJumpButton === 'function') updateJumpButton();
      });
    } else if (typeof updateJumpButton === 'function') {
      updateJumpButton();
    }
  };
})();
