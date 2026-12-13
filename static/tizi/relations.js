// 提资工作台中的人工关系维护与 AI 证据预览。
(function () {
  const T = window.__TIZI__;
  const esc = T.escHtml;
  const statuses = {
    candidate: '已找到可核验候选', conflict: '资料冲突', not_found: '未找到',
    evidence_unverified: '证据不足', primary_unverified: '主资料尚未确认缺项', review: '有未核项',
  };

  T.openRelationDialog = async function (result) {
    const existing = document.querySelector('#tiziRelationDialog');
    if (existing) {
      if (result?.run_id) existing.dispatchEvent(new CustomEvent('tizi-relation-result', { detail: result }));
      return;
    }
    const dialog = document.createElement('dialog');
    dialog.id = 'tiziRelationDialog';
    dialog.className = 'tizi-relation-dialog';
    dialog.setAttribute('aria-labelledby', 'tiziRelationTitle');
    dialog.innerHTML = `
      <header class="tizi-relation-header">
        <h2 id="tiziRelationTitle">提资关系与 AI 查找</h2>
        <button class="button" type="button" data-close>关闭</button>
      </header>
      <div class="tizi-relation-body"><p data-load-status role="status">正在加载固定母版与关系…</p></div>`;
    dialog.querySelector('[data-close]').onclick = () => dialog.close();
    dialog.addEventListener('close', () => dialog.remove(), { once: true });
    document.body.append(dialog);
    dialog.showModal();
    try {
      const config = await T.tiziGet('relations/config');
      if (!dialog.open) return;
      if (!config?.draft || !Array.isArray(config.draft.relations) || !config.fields) {
        throw new Error('提资关系配置不完整，请重新打开弹窗。');
      }
      if (!Array.isArray(config.builtin_mappings)) {
        try {
          const response = await fetch('/tizi/meeting-20261203.json', { cache: 'no-store' });
          if (response.ok) config.builtin_mappings = await response.json();
        } catch {
          // 独立静态清单暂不可用时，保留旧服务已有的关系维护和资料预览。
        }
      }
      if (!dialog.open) return;
      renderEditor(dialog, config, result?.run_id ? result : null);
    } catch (error) {
      const status = dialog.querySelector('[data-load-status], [data-status]');
      if (dialog.open && status) status.textContent = error.message;
    }
  };

  function renderEditor(dialog, config, initialResult) {
    const builtin = Array.isArray(config.builtin_mappings) ? config.builtin_mappings : null;
    const sheets = [...new Set((builtin || []).map(mapping => mapping.sheet))];
    const supportsScope = Object.hasOwn(config, 'j4_scope');
      dialog.querySelector('.tizi-relation-header h2').insertAdjacentHTML(
        'afterend', `<p>院标提资母版《${esc(config.template || '某线路工程提资单.xlsx')}》 · 内置《沟通记录20261203》已定四表取数规则</p>`,
      );
    dialog.querySelector('.tizi-relation-header').insertAdjacentHTML('afterend', `
      <nav class="tizi-relation-tabs" aria-label="提资关系功能">
        <button type="button" class="button" data-view="builtin" aria-pressed="false">内置对应关系</button>
        <button type="button" class="button" data-view="rules" aria-pressed="false">人工维护</button>
        <button type="button" class="button" data-view="sources" aria-pressed="false">线路与资料</button>
        <button type="button" class="button" data-view="result" aria-pressed="false" hidden>查找结果</button>
      </nav>`);
    dialog.querySelector('.tizi-relation-body').innerHTML = `
      <section data-panel="builtin" aria-label="沟通记录内置对应关系">
        ${builtin ? `<div class="tizi-relation-filters">
          <label>工作表 <select data-builtin-sheet><option value="">全部工作表</option>${sheets.map(sheet =>
            `<option value="${esc(sheet)}">${esc(sheet)}</option>`).join('')}</select></label>
          <label>查找字段或资料 <input data-builtin-query type="search" placeholder="如 人力运距、材料清册"></label>
          <p data-builtin-count aria-live="polite"></p>
        </div>
        <div class="tizi-relation-table-scroll"><table class="tizi-relation-table">
          <thead><tr><th scope="col">工作表与属性</th><th scope="col">资料来源</th><th scope="col">取数口径</th></tr></thead>
          <tbody data-builtin-rows></tbody>
        </table></div>` : `<p>当前运行的服务未返回内置关系清单。重启 PowerCostingAI 后可查看新版清单。</p>`}
      </section>
      <section data-panel="rules" aria-label="人工维护取数关系" hidden>
        <h3>取数关系</h3><p data-revision></p><div data-rules></div>
        <div class="tizi-relation-actions">
          <button class="button" type="button" data-add-rule>新增关系</button>
          <button class="button" type="button" data-save>保存草稿</button>
          <button class="button" type="button" data-publish>保存并发布关系</button>
        </div>
      </section>
      <section data-panel="sources" aria-label="选择线路和证据" hidden>
        <h3>线路与资料页段</h3>
        <div class="tizi-relation-scope">
          <label>线路名称 <input data-line maxlength="120"></label>
          <label>线路段名称（每行一个，最多 12 个） <textarea data-segments rows="2"></textarea></label>
        </div>
        <div data-sources></div>
        <button class="button" type="button" data-add-source>添加资料页段</button>
        <p>人力运距需在取值页核对线路标题，线路名称请按 PDF 原文填写。</p>
        <div class="tizi-relation-actions"${supportsScope ? '' : ' hidden'}>
          <button class="button" type="button" data-auto-scope>自动圈定资料并保存</button>
          <button class="button" type="button" data-scope>保存 J4 提资范围</button>
          <button class="button" type="button" data-clear-scope>关闭 J4 试点</button>
        </div>
        <p data-scope-status></p>
        <label>预览使用 <select data-origin><option value="draft">关系草稿</option></select></label>
        <button class="button" type="button" data-run>AI 查找并生成草稿</button>
      </section>
      <section data-panel="result" aria-label="查找结果" hidden><div data-result></div></section>`;
    dialog.querySelector('.tizi-relation-body').insertAdjacentHTML(
      'afterend', '<p class="tizi-relation-status" data-status role="status" aria-live="polite"></p>',
    );
    const find = sel => dialog.querySelector(sel);
    const rules = find('[data-rules]');
    const sources = find('[data-sources]');
    let state = config;
    let j4Scope = config.j4_scope;

    function showView(view) {
      for (const panel of dialog.querySelectorAll('[data-panel]')) panel.hidden = panel.dataset.panel !== view;
      for (const button of dialog.querySelectorAll('[data-view]')) {
        button.setAttribute('aria-pressed', String(button.dataset.view === view));
      }
      find('.tizi-relation-body').scrollTop = 0;
    }

    function showResult(result) {
      renderResult(find('[data-result]'), result, config.fields);
      find('[data-view=result]').hidden = false;
      showView('result');
    }

    if (builtin) {
      function updateBuiltin() {
        const sheet = find('[data-builtin-sheet]').value;
        const query = find('[data-builtin-query]').value.trim().toLowerCase();
        const rows = builtin.filter(mapping => {
          const text = [mapping.sheet, mapping.label, mapping.target, mapping.intent,
            ...mapping.sources.map(source => source.role)].join(' ').toLowerCase();
          return (!sheet || mapping.sheet === sheet) && (!query || text.includes(query));
        });
        find('[data-builtin-count]').textContent = `显示 ${rows.length} / ${builtin.length} 项`;
        find('[data-builtin-rows]').innerHTML = rows.map(mapping => `<tr>
          <th scope="row">${esc(mapping.label)}<small>${esc(mapping.sheet)}
            ${mapping.target ? ' · ' + esc(mapping.target) : ''}</small></th>
          <td>${esc(mapping.sources.map(source => source.role)
            .join(mapping.source_policy === 'fallback' ? ' → ' : '、') || '按记录留空')}</td>
          <td>${esc(mapping.intent)}${mapping.condition ? `<div>适用条件 ${esc(mapping.condition)}</div>` : ''}
            ${mapping.pending ? `<div class="tizi-relation-pending">待确认 ${esc(mapping.pending)}</div>` : ''}
            <small>沟通记录 ${esc(mapping.section)}</small></td>
        </tr>`).join('') || '<tr><td colspan="3">没有符合条件的对应关系。</td></tr>';
      }
      find('[data-builtin-sheet]').addEventListener('change', updateBuiltin);
      find('[data-builtin-query]').addEventListener('input', updateBuiltin);
      updateBuiltin();
    }
    for (const button of dialog.querySelectorAll('[data-view]')) {
      button.onclick = () => showView(button.dataset.view);
    }
    dialog.addEventListener('tizi-relation-result', event => showResult(event.detail));

    function updateRevision() {
      find('[data-revision]').textContent =
        `草稿修订 ${state.draft.revision} · ${state.release ? '已发布 ' + state.release.revision : '尚未发布'}`;
      const select = find('[data-origin]');
      const previous = select.value;
      select.replaceChildren(new Option('关系草稿', 'draft'),
        ...(state.releases || []).map(item => new Option('已发布关系 ' + item.revision, String(item.revision))));
      if (Array.from(select.options).some(option => option.value === previous)) select.value = previous;
      find('[data-scope-status]').textContent = j4Scope
        ? `⚠ 当前已开启 ${j4Scope.line} 的单字段试点范围（如日常需完整运行 9 张提资表主流程，请点击「关闭 J4 试点」）。`
        : supportsScope
          ? '提示：本页签用于单字段原文证据试查，仅输出独立预览草稿；完整 9 表提资请直接在主工作台点击「开始提资解析」。'
          : '当前服务支持关系对照与单字段原文查找预览。';
      find('[data-clear-scope]').disabled = !j4Scope;
    }

    function appendRule(rule = {}) {
      const row = document.createElement('fieldset');
      row.innerHTML = `
        <label>字段 <select data-attribute>${Object.entries(config.fields).map(([key, label]) =>
          `<option value="${esc(key)}"${rule.attribute === key ? ' selected' : ''}>${esc(label)}</option>`).join('')}</select></label>
        <label>资料角色 <input data-role maxlength="80" value="${esc(rule.role ?? '')}"></label>
        <label>优先级（数值越小越优先） <input data-priority type="number" min="1" max="999" value="${rule.priority ?? 10}"></label>
        <label>依据 <input data-basis maxlength="300" value="${esc(rule.basis ?? '')}"></label>
        <label class="tizi-relation-wide">要找什么、如何辨别、排除哪些相似值 <textarea data-intent rows="2" maxlength="1200">${esc(rule.intent ?? '')}</textarea></label>
        <label class="tizi-relation-wide">补充证据词，逗号分隔 <input data-labels value="${esc((rule.evidence_labels || []).join('，'))}"></label>
        <label><input type="checkbox" data-missing${j4Scope?.confirmed_missing?.some(([key, role]) =>
          key === rule.attribute && role === rule.role) ? ' checked' : ''}> 本线路已核实此来源缺此字段</label>
        <button class="button" type="button" data-remove>移除</button>`;
      row.querySelector('[data-remove]').onclick = () => row.remove();
      rules.append(row);
    }

    function appendSource(source = {}) {
      const row = document.createElement('fieldset');
      row.innerHTML = `
        <label class="tizi-relation-wide">PDF <select data-file><option value="">选择资料</option>${(config.files || []).map(file =>
          `<option value="${esc(file.rel)}">${esc(file.rel)}</option>`).join('')}</select></label>
        <label>资料角色（与取数关系一致） <input data-role maxlength="80"></label>
        <label>所属线路段（逐塔资料必填） <input data-segment maxlength="100"></label>
        <label>起始页 <input data-first type="number" min="1" value="1"></label>
        <label>结束页 <input data-last type="number" min="1" value="1"></label>
        <label><input type="checkbox" data-confirmed> 已确认页段归属</label>
        <button class="button" type="button" data-remove>移除</button>`;
      row.querySelector('[data-remove]').onclick = () => row.remove();
      row.querySelector('[data-file]').value = source.file || '';
      row.querySelector('[data-role]').value = source.role || '';
      row.querySelector('[data-segment]').value = source.segment || '';
      row.querySelector('[data-first]').value = source.first_page || 1;
      row.querySelector('[data-last]').value = source.last_page || 1;
      row.querySelector('[data-confirmed]').checked = source.confirmed_scope === true;
      sources.append(row);
    }

    function readRules() {
      return Array.from(rules.children, row => ({
        attribute: row.querySelector('[data-attribute]').value,
        role: row.querySelector('[data-role]').value.trim(),
        priority: Number(row.querySelector('[data-priority]').value),
        intent: row.querySelector('[data-intent]').value.trim(),
        basis: row.querySelector('[data-basis]').value.trim(),
        evidence_labels: row.querySelector('[data-labels]').value.split(/[，,]/).map(value => value.trim()).filter(Boolean),
      }));
    }

    function readScope(activeRules) {
      const currentRules = readRules();
      return {
        line: find('[data-line]').value,
        segments: find('[data-segments]').value.split('\n').map(value => value.trim()).filter(Boolean),
        sources: Array.from(sources.children, row => ({
          file: row.querySelector('[data-file]').value, role: row.querySelector('[data-role]').value.trim(),
          segment: row.querySelector('[data-segment]').value.trim(),
          first_page: Number(row.querySelector('[data-first]').value), last_page: Number(row.querySelector('[data-last]').value),
          confirmed_scope: row.querySelector('[data-confirmed]').checked,
        })),
        confirmed_missing: Array.from(rules.children).flatMap((row, index) => {
          const { attribute, role } = currentRules[index];
          return row.querySelector('[data-missing]').checked && activeRules.some(rule =>
            rule.attribute === attribute && rule.role === role) ? [[attribute, role]] : [];
        }),
      };
    }

    async function save() {
      state = await T.tiziPost('relations/draft', { revision: state.draft.revision, relations: readRules() });
      updateRevision();
    }

    function action(button, pending, work) {
      find(button).onclick = async () => {
        const controls = Array.from(dialog.querySelectorAll('input, textarea, select, button:not([data-close])'));
        const disabled = controls.map(control => control.disabled);
        controls.forEach(control => { control.disabled = true; });
        find('[data-status]').textContent = pending;
        try {
          find('[data-status]').textContent = await work();
        } catch (error) {
          find('[data-status]').textContent = error.message;
        } finally {
          controls.forEach((control, index) => { control.disabled = disabled[index]; });
          updateRevision();
        }
      };
    }

    find('[data-close]').onclick = () => dialog.close();
    find('[data-add-rule]').onclick = () => appendRule();
    find('[data-add-source]').onclick = () => appendSource();
    state.draft.relations.forEach(appendRule);
    if (j4Scope) {
      find('[data-line]').value = j4Scope.line;
      find('[data-segments]').value = j4Scope.segments.join('\n');
      j4Scope.sources.forEach(appendSource);
    } else {
      appendSource();
    }
    updateRevision();
    if (initialResult) showResult(initialResult);
    else showView(builtin ? 'builtin' : 'rules');
    action('[data-save]', '正在保存关系…', async () => {
      await save();
      return '关系草稿已保存。';
    });
    action('[data-publish]', '正在发布关系…', async () => {
      await save();
      state = await T.tiziPost('relations/publish', { revision: state.draft.revision });
      return '关系版本已发布，可选为以后预览的依据。';
    });
    action('[data-scope]', '正在核对并保存资料范围…', async () => {
      const response = await T.tiziPost('relations/scope', readScope(state.release?.relations || []));
      j4Scope = response.j4_scope;
      return 'J4 资料范围已保存。关闭窗口后发送「开始提资」。';
    });
    action('[data-auto-scope]', '正在按资料角色查找目录中的相关页…', async () => {
      const line = find('[data-line]').value;
      const segments = find('[data-segments]').value.split('\n').map(value => value.trim()).filter(Boolean);
      const response = await T.tiziPost('relations/scope', { line, segments, auto_sources: true });
      j4Scope = response.j4_scope;
      const notes = (j4Scope.auto_notes || []).join('；');
      return `已自动圈定 ${j4Scope.sources.length} 个页段，每次「开始提资」会重新圈定。${notes}`;
    });
    action('[data-clear-scope]', '正在关闭 J4 试点…', async () => {
      await T.tiziPost('relations/scope', { enabled: false });
      j4Scope = null;
      return 'J4 试点已关闭。';
    });
    action('[data-run]', '正在按关系查找原文证据…', async () => {
      find('[data-result]').replaceChildren();
      const origin = find('[data-origin]').value === 'draft' ? 'draft' : 'release';
      if (origin === 'draft') await save();
      const revision = origin === 'draft' ? state.draft.revision : Number(find('[data-origin]').value);
      const activeRules = origin === 'draft' ? state.draft.relations
        : revision === state.release.revision ? state.release.relations : [];
      const result = await T.tiziPost('relations/preview', {
        origin, revision, ...readScope(activeRules),
      });
      showResult(result);
      return '查找完成。请核对候选、原文以及未核项。';
    });
  }

  function renderResult(host, result, labels) {
    const id = encodeURIComponent(result.run_id);
    host.innerHTML = `
      <h3>${esc(result.line)} · 关系修订 ${result.relation_revision}</h3>
      <div class="tizi-relation-actions">
        <a class="button" href="/api/tizi/relations/download?run_id=${id}">下载固定母版工作草稿</a>
        <a class="button" href="/api/tizi/relations/trace?run_id=${id}" target="_blank" rel="noopener">查看溯源记录</a>
      </div>${Object.entries(result.fields).map(([name, field]) => `
      <details>
        <summary>${esc(labels[name])} · ${esc(statuses[field.status] || field.status)}
          ${field.selected ? ' · ' + esc(field.selected.value) + ' km' : ''}
          ${field.rows ? ' · ' + field.rows.length + ' 基' : ''}
        </summary>
        <ul>${field.candidates.map(hit => `<li>${esc(hit.role)} · ${esc(hit.evidence.file)} 第 ${hit.evidence.page} 页
          <a href="/api/tizi/relations/evidence?run_id=${id}&amp;evidence_id=${encodeURIComponent(hit.evidence.id)}" target="_blank" rel="noopener">查看原页</a>
          <blockquote>${esc(hit.quote)}${hit.unit_evidence ? ' · 表头 ' + esc(hit.unit_evidence.quote) : ''}</blockquote>
          ${hit.line_evidence ? `<div>线路证据 · ${esc(hit.line_evidence.quote)}
            <a href="/api/tizi/relations/evidence?run_id=${id}&amp;evidence_id=${encodeURIComponent(hit.line_evidence.evidence.id)}"
               target="_blank" rel="noopener">查看线路标题</a></div>` : ''}</li>`).join('')}</ul>
        ${field.errors.length ? `<p>证据异常 ${field.errors.length} 项，详情见溯源记录。</p>` : ''}
        ${field.unresolved?.length ? `<p>杆塔冲突或待核 ${field.unresolved.length} 项。</p>` : ''}
      </details>`).join('')}`;
  }

  // =========================================================================
  // Phase 3：三步可视化「新工程冷启动向导」与设计院版式模板资产化 UI
  // 对接 GET /api/tizi/onboarding 与 POST /api/tizi/onboarding/apply（支持本地安全兜底）
  // =========================================================================
  const PROVINCE_ENUM_OPTIONS = [
    { value: '', label: '暂留空（待人工核对，严禁静默硬填地区）' },
    { value: '云南 ', label: '云南（母版标准词条：云南 ）' },
    { value: '广东(广州) ', label: '广东(广州)' },
    { value: '广东(深圳) ', label: '广东(深圳)' },
    { value: '广东(粤港澳大湾区城市) ', label: '广东(粤港澳大湾区城市)' },
    { value: '广东(其他地区) ', label: '广东(其他地区)' },
    { value: '广西 ', label: '广西' },
    { value: '贵州 ', label: '贵州' },
    { value: '海南', label: '海南' },
  ];

  const ONBOARDING_DOC_ROLES = [
    { value: 'manual', label: '设计总说明 / 说明书' },
    { value: 'struct', label: '杆塔 / 结构明细表' },
    { value: 'materials', label: '设备材料清册' },
    { value: 'grounding', label: '防雷接地清册' },
    { value: 'rho', label: '土壤电阻率表' },
    { value: 'crossing', label: '交叉跨越 / 敏感因素专章' },
    { value: 'survey', label: '勘测 / 岩土工程资料' },
    { value: 'foundation_detail', label: '基础结构详图 / 基础表' },
    { value: 'tower_profile', label: '平断面图 / 杆塔一览图' },
    { value: 'other', label: '其它资料 / 暂不参与提取' },
  ];

  T.PROVINCE_ENUM_OPTIONS = PROVINCE_ENUM_OPTIONS;
  T.ONBOARDING_DOC_ROLES = ONBOARDING_DOC_ROLES;

  function matchProvinceEnum(raw) {
    const s = String(raw || '').trim();
    if (!s) return '';
    const exact = PROVINCE_ENUM_OPTIONS.find(o => o.value === raw);
    if (exact) return exact.value;
    const trimmed = PROVINCE_ENUM_OPTIONS.find(o => o.value.trim() === s);
    return trimmed ? trimmed.value : s;
  }

  function buildOnboardingFallbackPayload() {
    const tz = typeof T.tiziSummary === 'function' ? T.tiziSummary() : {};
    const folder = tz.folder || T.folderInputDraft || '';
    const folderBase = folder ? folder.replace(/[\\/]+$/, '').split(/[\\/]/).pop() : '未命名线路工程';
    const sm = T.statusData?.semantic_map || {};
    const discFiles = T.statusData?.discover?.files || [];
    const roleMap = {};
    (sm.doc_roles || []).forEach(r => {
      if (r?.rel) roleMap[String(r.rel).replace(/\\/g, '/')] = r;
    });

    const files = discFiles.map(f => {
      const rel = String(f.rel || f.name || '').replace(/\\/g, '/');
      const rInfo = roleMap[rel] || {};
      const ext = rel.toLowerCase().split('.').pop();
      const isNative = ['xlsx', 'xls', 'docx'].includes(ext);
      return {
        rel,
        name: f.name || rel.split('/').pop() || rel,
        pages: f.pages || 0,
        carrier: f.carrier || (isNative ? 'N0_NATIVE' : (f.kind === 'table' ? 'T2' : (f.kind === 'scan' ? 'scan' : 'T3'))),
        role: rInfo.role || f.role || 'other',
        auto_role: rInfo.role || f.role || 'other',
        confidence: rInfo.confidence ?? null,
        reason: rInfo.reason || (f.evidence || []).join('；') || '',
      };
    });
    (sm.doc_roles || []).forEach(r => {
      const rel = String(r.rel || '').replace(/\\/g, '/');
      if (rel && !files.some(x => x.rel === rel)) {
        files.push({
          rel,
          name: rel.split('/').pop() || rel,
          pages: r.pages || 0,
          carrier: r.carrier || 'T2',
          role: r.role || 'other',
          auto_role: r.role || 'other',
          confidence: r.confidence ?? null,
          reason: r.reason || '',
        });
      }
    });

    const segOverview = Array.isArray(sm.segments_overview) ? sm.segments_overview : [];
    const projects = segOverview.length
      ? segOverview.map((seg, idx) => ({
          id: `proj_${idx + 1}`,
          name: typeof seg === 'string' ? seg : (seg.name || seg.segment_name || `${folderBase} 分段 ${idx + 1}`),
          voltage: typeof seg === 'object' ? (seg.voltage || seg.voltage_kv || '') : '',
          segments: typeof seg === 'object' && Array.isArray(seg.segments) ? seg.segments : [String.fromCharCode(65 + idx)],
          towers: typeof seg === 'object' ? (seg.towers ?? null) : null,
          included: true,
        }))
      : [{ id: 'proj_1', name: folderBase, voltage: '', segments: ['A'], towers: null, included: true }];

    let localTemplates = [];
    try {
      const saved = JSON.parse(localStorage.getItem('tizi_institute_templates_local') || '[]');
      if (Array.isArray(saved)) localTemplates = saved;
    } catch {}

    return {
      folder,
      province: '',
      projects,
      files,
      role_overrides: {},
      templates: localTemplates,
      active_template_id: '',
      offline_fallback: true,
    };
  }

  T.normalizeOnboardingPayload = function (raw) {
    const fb = buildOnboardingFallbackPayload();
    if (!raw || typeof raw !== 'object') return fb;
    const rawProjs = Array.isArray(raw.projects) ? raw.projects
      : (Array.isArray(raw.single_projects) ? raw.single_projects
        : (Array.isArray(raw.sub_projects) ? raw.sub_projects : []));
    const projects = rawProjs.length
      ? rawProjs.map((p, i) => ({
          id: String(p.id || p.project_id || `proj_${i + 1}`),
          name: String(p.name || p.project_name || p.title || `单项工程 ${i + 1}`),
          voltage: String(p.voltage || p.voltage_kv || ''),
          segments: Array.isArray(p.segments) ? p.segments.map(String)
            : (typeof p.segments === 'string' ? p.segments.split(/[,，、\s]+/).filter(Boolean) : []),
          towers: p.towers ?? p.tower_count ?? null,
          included: p.included !== false,
        }))
      : fb.projects;

    const overrides = raw.doc_role_overrides || raw.role_overrides || {};
    const rawFiles = Array.isArray(raw.files) ? raw.files
      : (Array.isArray(raw.documents) ? raw.documents
        : (Array.isArray(raw.doc_roles) ? raw.doc_roles
          : (Array.isArray(raw.volumes) ? raw.volumes : [])));
    const rawRoleOpts = Array.isArray(raw.role_options) && raw.role_options.length
      ? raw.role_options.map(r => (typeof r === 'string' ? { value: r, label: r } : { value: String(r.value || r.id || r.role || ''), label: String(r.label || r.name || r.value || '') })).filter(r => r.value)
      : ONBOARDING_DOC_ROLES;
    const files = (rawFiles.length ? rawFiles : fb.files).map(f => {
      const rel = String(f.rel || f.path || f.name || '').replace(/\\/g, '/');
      const autoRole = String(f.auto_role || f.detected_role || f.role || 'other');
      const curRole = String(overrides[rel] || f.effective_role || f.role || autoRole || 'other');
      return {
        rel,
        name: f.name || rel.split('/').pop() || rel,
        pages: f.pages ?? 0,
        carrier: String(f.carrier || f.kind || ''),
        stage: String(f.stage || ''),
        role: curRole,
        auto_role: autoRole,
        overridden: Boolean(f.overridden || (overrides[rel] && overrides[rel] !== autoRole)),
        confidence: f.confidence ?? null,
        reason: String(f.reason || f.note || (f.stage ? `设计阶段：${f.stage}` : '')),
      };
    });

    const rawTpls = Array.isArray(raw.templates) ? raw.templates
      : (Array.isArray(raw.institute_templates) ? raw.institute_templates : fb.templates);
    const templates = rawTpls.map((t, i) => ({
      id: String(t.id || t.template_id || `tpl_${i + 1}`),
      name: String(t.name || t.template_name || `设计院模板 ${i + 1}`),
      institute: String(t.institute || t.design_institute || '通用院标'),
      province: matchProvinceEnum(t.province || t.quota_province || ''),
      role_rules_count: Number(t.role_rules_count ?? (Array.isArray(t.role_rules) ? t.role_rules.length : Object.keys(t.doc_role_rules || t.doc_role_overrides || t.role_overrides || {}).length)),
      header_mappings_count: Number(t.header_mappings_count ?? (Array.isArray(t.header_mappings) ? t.header_mappings.length : Object.keys(t.header_mappings || {}).length)),
      updated_at: String(t.updated_at || t.saved_at || ''),
      notes: String(t.notes || t.description || ''),
    }));

    return {
      folder: String(raw.folder || fb.folder || ''),
      province: matchProvinceEnum(raw.province ?? raw.selected_province ?? raw.quota_province ?? raw.default_province ?? ''),
      projects,
      files,
      role_options: rawRoleOpts,
      role_overrides: { ...overrides },
      templates,
      active_template_id: String(raw.active_template_id || raw.selected_template_id || ''),
      confirmed: Boolean(raw.confirmed),
      needs_onboarding: raw.needs_onboarding !== false,
      offline_fallback: Boolean(raw.offline_fallback),
    };
  };

  T.openOnboardingWizard = async function (initialStep = 1) {
    const existing = document.querySelector('#tiziOnboardingDialog');
    if (existing) existing.remove();
    const dialog = document.createElement('dialog');
    dialog.id = 'tiziOnboardingDialog';
    dialog.className = 'tizi-dialog tizi-onboard-dialog';
    dialog.setAttribute('aria-labelledby', 'tiziOnboardTitle');
    dialog.innerHTML = `
      <div class="tizi-onboard-head">
        <div>
          <h2 id="tiziOnboardTitle">新工程冷启动向导 <span class="tag">Phase 3 · 3分钟新院接入</span></h2>
          <p class="hint" style="margin:3px 0 0">按「工程拆分与省份 → 分册角色核绑 → 设计院版式模板」三步完成零 YAML 冷启动配置，所有保存均须人工确认、绝不静默污染。</p>
        </div>
        <button type="button" class="button" data-ob-close aria-label="关闭向导">✕ 关闭</button>
      </div>
      <div class="tizi-onboard-stepper" id="tiziOnboardStepper" role="tablist">
        <button type="button" data-ob-step="1" aria-selected="true"><em>1</em><span>独立单项工程与定额省份</span></button>
        <i class="tizi-ob-line"></i>
        <button type="button" data-ob-step="2" aria-selected="false"><em>2</em><span>分册扫描与角色改绑</span></button>
        <i class="tizi-ob-line"></i>
        <button type="button" data-ob-step="3" aria-selected="false"><em>3</em><span>设计院版式模板复用/沉淀</span></button>
      </div>
      <div class="tizi-onboard-body" id="tiziOnboardBody"><p class="hint" style="padding:20px">正在探查当前工程目录与已保存的设计院版式模板…</p></div>
      <div class="tizi-onboard-foot">
        <span class="tizi-onboard-status" id="tiziOnboardStatus" role="status"></span>
        <div class="tizi-onboard-acts">
          <button type="button" class="button" id="tiziObPrevBtn">← 上一步</button>
          <button type="button" class="button" id="tiziObNextBtn">下一步 →</button>
          <button type="button" class="button" id="tiziObSaveBtn">✓ 仅保存配置</button>
          <button type="button" class="primary" id="tiziObSaveRunBtn">▶ 保存并立即开始提资</button>
        </div>
      </div>`;
    dialog.querySelector('[data-ob-close]').onclick = () => dialog.close();
    dialog.addEventListener('close', () => dialog.remove(), { once: true });
    document.body.append(dialog);
    dialog.showModal();

    let rawData = null;
    try {
      rawData = await T.tiziGet('onboarding');
    } catch {
      rawData = null;
    }
    if (!dialog.open) return;

    const ob = T.normalizeOnboardingPayload(rawData);
    let curStep = Math.max(1, Math.min(3, Number(initialStep) || 1));
    let fileQuery = '';
    let fileFilter = 'all'; // all | overridden | native | other
    let saveAsNewTpl = false;
    let newTplName = ob.folder ? `${ob.folder.replace(/[\\/]+$/, '').split(/[\\/]/).pop()}-院标模板` : '新设计院标准模板';
    let newTplInstitute = '';
    let newTplNotes = '';
    let submitting = false;

    const bodyEl = dialog.querySelector('#tiziOnboardBody');
    const statusEl = dialog.querySelector('#tiziOnboardStatus');
    const prevBtn = dialog.querySelector('#tiziObPrevBtn');
    const nextBtn = dialog.querySelector('#tiziObNextBtn');
    const saveBtn = dialog.querySelector('#tiziObSaveBtn');
    const saveRunBtn = dialog.querySelector('#tiziObSaveRunBtn');

    function setStatus(msg, isErr = false) {
      if (!statusEl) return;
      statusEl.textContent = msg || '';
      statusEl.style.color = isErr ? '#a52822' : '#246b52';
    }

    function syncStepper() {
      dialog.querySelectorAll('[data-ob-step]').forEach(btn => {
        const s = Number(btn.dataset.obStep);
        btn.setAttribute('aria-selected', String(s === curStep));
        btn.classList.toggle('active', s === curStep);
        btn.classList.toggle('done', s < curStep);
      });
      prevBtn.hidden = curStep <= 1;
      nextBtn.hidden = curStep >= 3;
      saveBtn.disabled = submitting;
      saveRunBtn.disabled = submitting;
    }

    function renderStep1() {
      const provOpts = PROVINCE_ENUM_OPTIONS.map(o =>
        `<option value="${esc(o.value)}" ${ob.province === o.value ? 'selected' : ''}>${esc(o.label)}</option>`
      ).join('');
      const projRows = ob.projects.map((p, idx) => `
        <tr data-ob-proj-idx="${idx}">
          <td style="text-align:center"><input type="checkbox" data-ob-pf="included" ${p.included !== false ? 'checked' : ''} title="勾选则导出独立单项工程分卷"></td>
          <td><input type="text" class="tizi-meta-txt" data-ob-pf="name" value="${esc(p.name)}" placeholder="如 220kV庄乔～龙泉山线路工程"></td>
          <td><input type="text" class="tizi-meta-txt" style="min-width:74px" data-ob-pf="voltage" value="${esc(p.voltage)}" placeholder="220kV / 110kV"></td>
          <td><input type="text" class="tizi-meta-txt" style="min-width:90px" data-ob-pf="segments" value="${esc((p.segments || []).join(','))}" placeholder="A 或 B,C"></td>
          <td class="tizi-num">${p.towers != null ? `${p.towers} 基` : '待解析'}</td>
          <td><button type="button" class="link-button" data-ob-del-proj="${idx}" ${ob.projects.length <= 1 ? 'disabled' : ''}>删除</button></td>
        </tr>`).join('');

      bodyEl.innerHTML = `
        <div class="tizi-ob-card">
          <div class="tizi-ob-card-head">
            <h3>① 当前工作空间与定额省份（严禁跨工程硬编码污染）</h3>
            <span class="tag">${ob.offline_fallback ? '本地预检模式' : '已连接后端探查'}</span>
          </div>
          <div class="tizi-ob-grid-2">
            <div>
              <label class="tizi-ob-lbl">施工图目录</label>
              <div class="tizi-ob-folder-box">
                <code title="${esc(ob.folder)}">${esc(ob.folder || '尚未绑定目录')}</code>
                <button type="button" class="button" id="tiziObChangeFolderBtn">更换目录</button>
              </div>
            </div>
            <div>
              <label class="tizi-ob-lbl" for="tiziObProvinceSel">定额省份 / 地区（精确匹配母版隐藏字典）</label>
              <select id="tiziObProvinceSel" class="tizi-ob-select">${provOpts}</select>
            </div>
          </div>
        </div>
        <div class="tizi-ob-card">
          <div class="tizi-ob-card-head">
            <h3>② 独立单项工程拆分清单（“一线一表”分卷预览 · 共 ${ob.projects.filter(p => p.included !== false).length} 卷）</h3>
            <button type="button" class="button" id="tiziObAddProjBtn">+ 新增单项工程</button>
          </div>
          <p class="hint" style="margin:0 0 8px">按 Q01 口径，同一 π 接工程两侧回路可填 <code>B,C</code> 归入同一分卷；严禁跨卷克隆合册《结构设备材料表》或串入其他电压等级发电车。</p>
          <div class="table-scroll">
            <table class="tizi-meta-table">
              <thead><tr><th style="width:48px">分卷</th><th>独立单项工程名称</th><th style="width:105px">电压等级</th><th style="width:130px">回路/段代号</th><th style="width:80px">预估基数</th><th style="width:54px">操作</th></tr></thead>
              <tbody>${projRows}</tbody>
            </table>
          </div>
        </div>`;

      bodyEl.querySelector('#tiziObChangeFolderBtn')?.addEventListener('click', () => {
        dialog.close();
        if (typeof openFolder === 'function') openFolder();
      });
      bodyEl.querySelector('#tiziObProvinceSel')?.addEventListener('change', e => {
        ob.province = e.target.value;
      });
      bodyEl.querySelector('#tiziObAddProjBtn')?.addEventListener('click', () => {
        ob.projects.push({ id: `proj_${Date.now()}`, name: `单项工程 ${ob.projects.length + 1}`, voltage: '', segments: [], towers: null, included: true });
        renderStep();
      });
      bodyEl.querySelectorAll('tr[data-ob-proj-idx]').forEach(tr => {
        const idx = Number(tr.dataset.obProjIdx);
        tr.querySelectorAll('[data-ob-pf]').forEach(inp => {
          const sync = () => {
            const f = inp.dataset.obPf;
            if (f === 'included') ob.projects[idx].included = Boolean(inp.checked);
            else if (f === 'segments') ob.projects[idx].segments = inp.value.split(/[,，、\s]+/).map(s => s.trim()).filter(Boolean);
            else ob.projects[idx][f] = inp.value.trim();
          };
          inp.addEventListener('input', sync);
          inp.addEventListener('change', sync);
        });
      });
      bodyEl.querySelectorAll('[data-ob-del-proj]').forEach(btn => {
        btn.onclick = () => {
          if (ob.projects.length <= 1) return;
          ob.projects.splice(Number(btn.dataset.obDelProj), 1);
          renderStep();
        };
      });
    }

    function renderStep2() {
      const qLow = fileQuery.trim().toLowerCase();
      const nativeCnt = ob.files.filter(f => String(f.carrier).toUpperCase().includes('N0_NATIVE') || /\.(xlsx|xls|docx)$/i.test(f.rel)).length;
      const overrideCnt = Object.keys(ob.role_overrides || {}).length;
      const filtered = ob.files.filter(f => {
        if (qLow && !`${f.name} ${f.rel} ${f.role} ${f.reason}`.toLowerCase().includes(qLow)) return false;
        if (fileFilter === 'overridden') return Boolean(ob.role_overrides[f.rel]);
        if (fileFilter === 'native') return String(f.carrier).toUpperCase().includes('N0_NATIVE') || /\.(xlsx|xls|docx)$/i.test(f.rel);
        if (fileFilter === 'other') return f.role === 'other';
        return true;
      });

      const roleOptionsList = Array.isArray(ob.role_options) && ob.role_options.length ? ob.role_options : ONBOARDING_DOC_ROLES;
      const rowsHtml = filtered.slice(0, 160).map(f => {
        const isNative = String(f.carrier).toUpperCase().includes('N0_NATIVE') || /\.(xlsx|xls|docx)$/i.test(f.rel);
        const isChanged = Boolean(ob.role_overrides[f.rel] && ob.role_overrides[f.rel] !== f.auto_role);
        const carrierCls = isNative ? 'good' : (f.carrier === 'T2' ? 'basic' : 'warn');
        const carrierTxt = isNative ? 'N0 原生电子表' : (f.carrier || 'PDF');
        const hasCurInOpts = roleOptionsList.some(r => r.value === f.role);
        const fullOpts = hasCurInOpts ? roleOptionsList : [{ value: f.role, label: f.role }, ...roleOptionsList];
        const opts = fullOpts.map(r =>
          `<option value="${esc(r.value)}" ${f.role === r.value ? 'selected' : ''}>${esc(r.label)}</option>`
        ).join('');
        const isPdf = f.rel.toLowerCase().endsWith('.pdf');
        return `<tr class="${isChanged ? 'tizi-ob-row-edited' : ''}">
          <td title="${esc(f.rel)}"><b>${esc(f.name)}</b><small style="display:block;color:#78857f;font-size:10.5px">${esc(f.rel)}</small></td>
          <td><span class="badge ${carrierCls}">${esc(carrierTxt)}</span>${f.pages ? ` <small>${f.pages}p</small>` : ''}</td>
          <td>
            <select class="tizi-ob-role-sel" data-ob-role-rel="${esc(f.rel)}">${opts}</select>
            ${isChanged ? '<span class="badge basic" style="margin-left:4px">人工改绑</span>' : ''}
          </td>
          <td style="font-size:11.5px;color:#5c6a63">${esc(f.reason || (f.confidence != null ? `自动置信 ${Math.round(f.confidence * 100)}%` : '—'))}</td>
          <td>${isPdf ? `<button type="button" class="link-button" data-ob-preview-pdf="${esc(f.rel)}">看图</button>` : '<span class="muted">电子表</span>'}</td>
        </tr>`;
      }).join('');

      bodyEl.innerHTML = `
        <div class="tizi-ob-card">
          <div class="tizi-ob-card-head">
            <h3>分册与原生电子载体角色核对（共 ${ob.files.length} 份 · 原生表 ${nativeCnt} 份 · 已人工改绑 ${overrideCnt} 份）</h3>
            <div class="tizi-seg">
              <button type="button" data-ob-ff="all" aria-pressed="${fileFilter === 'all'}">全部 (${ob.files.length})</button>
              <button type="button" data-ob-ff="overridden" aria-pressed="${fileFilter === 'overridden'}">已改绑 (${overrideCnt})</button>
              ${nativeCnt ? `<button type="button" data-ob-ff="native" aria-pressed="${fileFilter === 'native'}">原生表 (${nativeCnt})</button>` : ''}
              <button type="button" data-ob-ff="other" aria-pressed="${fileFilter === 'other'}">待定/其它</button>
            </div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;margin-bottom:8px;flex-wrap:wrap">
            <input type="search" id="tiziObFileSearch" class="tizi-search" style="flex:1;min-width:220px" value="${esc(fileQuery)}" placeholder="搜索卷册文件名、路径或定性依据…">
            <button type="button" class="button" id="tiziObResetRolesBtn" ${overrideCnt ? '' : 'disabled'}>撤销全部改绑</button>
          </div>
          <div class="table-scroll" style="max-height:360px">
            <table class="tizi-meta-table">
              <thead><tr><th>卷册文件</th><th style="width:128px">载体/页数</th><th style="width:225px">业务角色（可下拉改绑）</th><th>自动定性依据</th><th style="width:58px">预览</th></tr></thead>
              <tbody>${rowsHtml || '<tr><td colspan="5" class="empty">当前目录下无匹配文件（如尚未扫描，可点右下角「保存并立即开始提资」自动探查）</td></tr>'}</tbody>
            </table>
          </div>
        </div>`;

      const sInp = bodyEl.querySelector('#tiziObFileSearch');
      if (sInp) {
        sInp.oninput = () => { fileQuery = sInp.value; renderStep2(); };
      }
      bodyEl.querySelectorAll('[data-ob-ff]').forEach(btn => {
        btn.onclick = () => { fileFilter = btn.dataset.obFf || 'all'; renderStep2(); };
      });
      bodyEl.querySelector('#tiziObResetRolesBtn')?.addEventListener('click', () => {
        ob.role_overrides = {};
        ob.files.forEach(f => { f.role = f.auto_role; });
        renderStep2();
      });
      bodyEl.querySelectorAll('[data-ob-role-rel]').forEach(sel => {
        sel.onchange = () => {
          const rel = sel.dataset.obRoleRel;
          const nextRole = sel.value;
          const f = ob.files.find(x => x.rel === rel);
          if (f) {
            f.role = nextRole;
            if (nextRole !== f.auto_role) ob.role_overrides[rel] = nextRole;
            else delete ob.role_overrides[rel];
          }
          renderStep2();
        };
      });
      bodyEl.querySelectorAll('[data-ob-preview-pdf]').forEach(btn => {
        btn.onclick = () => T.openDrawingDialog(false, btn.dataset.obPreviewPdf);
      });
    }

    function renderStep3() {
      const tplCards = ob.templates.length
        ? ob.templates.map(t => {
            const active = ob.active_template_id === t.id;
            return `<div class="tizi-ob-tpl-card${active ? ' active' : ''}" data-ob-tpl-id="${esc(t.id)}">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
                <div><b>${esc(t.name)}</b> <span class="tag">${esc(t.institute)}</span>${t.province ? ` <span class="badge basic">${esc(t.province.trim())}</span>` : ''}</div>
                <div style="display:inline-flex;gap:6px;align-items:center">
                  <button type="button" class="${active ? 'primary' : 'button'}" data-ob-pick-tpl="${esc(t.id)}">${active ? '✓ 已选用' : '应用此模板'}</button>
                  <button type="button" class="link-button" data-ob-del-tpl="${esc(t.id)}" title="从企业模板库删除该模板">删除</button>
                </div>
              </div>
              <small class="hint" style="display:block;margin-top:4px">角色规则 ${t.role_rules_count} 条 · 表头配对 ${t.header_mappings_count} 项${t.updated_at ? ` · 更新于 ${esc(t.updated_at)}` : ''}${t.notes ? ` · ${esc(t.notes)}` : ''}</small>
            </div>`;
          }).join('')
        : '<div class="notice info" style="font-size:12px">企业库中尚无已保存的设计院版式模板。您可在下方勾选「另存为新院版式模板」，将本次人工确认通过的分册与省份配置沉淀为可复用资产。</div>';

      bodyEl.innerHTML = `
        <div class="tizi-ob-card">
          <div class="tizi-ob-card-head">
            <h3>① 选用已有「设计院版式模板」（共 ${ob.templates.length} 套人工确认资产）</h3>
            ${ob.active_template_id ? '<button type="button" class="link-button" id="tiziObClearTplBtn">取消选用</button>' : ''}
          </div>
          <div class="tizi-ob-tpl-list">${tplCards}</div>
        </div>
        <div class="tizi-ob-card">
          <div class="tizi-ob-card-head">
            <h3>② 将当前人工确认配置另存为「设计院版式模板」</h3>
            <label class="tizi-sc-hitl-chk"><input type="checkbox" id="tiziObSaveNewTplChk" ${saveAsNewTpl ? 'checked' : ''}> <b>启用另存为具名模板</b></label>
          </div>
          <p class="hint" style="margin:0 0 8px">安全红线：仅持久化经您人工确认的分册角色绑定与表头映射规则，绝不自动写入任何单工程数值或未经审核的 VLM 推断。</p>
          <div class="tizi-ob-grid-2" style="${saveAsNewTpl ? '' : 'opacity:.55;pointer-events:none'}">
            <div>
              <label class="tizi-ob-lbl">模板名称</label>
              <input type="text" id="tiziObTplName" class="tizi-meta-txt" value="${esc(newTplName)}" placeholder="如 云南院-110~220kV施工图标准模板">
            </div>
            <div>
              <label class="tizi-ob-lbl">所属设计院 / 适用网省</label>
              <input type="text" id="tiziObTplInst" class="tizi-meta-txt" value="${esc(newTplInstitute)}" placeholder="如 云南电力设计院">
            </div>
            <div style="grid-column:1/-1">
              <label class="tizi-ob-lbl">模板备注说明（可选）</label>
              <input type="text" id="tiziObTplNotes" class="tizi-meta-txt" value="${esc(newTplNotes)}" placeholder="如 适用于清册含四单项工程、结构卷分册基础详图版式">
            </div>
          </div>
        </div>`;

      bodyEl.querySelectorAll('[data-ob-pick-tpl]').forEach(btn => {
        btn.onclick = () => {
          const tid = btn.dataset.obPickTpl;
          ob.active_template_id = ob.active_template_id === tid ? '' : tid;
          const hit = ob.templates.find(x => x.id === ob.active_template_id);
          if (hit && hit.province && !ob.province) ob.province = hit.province;
          renderStep3();
        };
      });
      bodyEl.querySelectorAll('[data-ob-del-tpl]').forEach(btn => {
        btn.onclick = async () => {
          const tid = btn.dataset.obDelTpl;
          if (!tid || !confirm('确定从企业模板库中删除该设计院版式模板？')) return;
          try {
            await T.tiziPost('onboarding/template/delete', { template_id: tid });
          } catch {}
          ob.templates = ob.templates.filter(x => x.id !== tid);
          if (ob.active_template_id === tid) ob.active_template_id = '';
          setStatus('已删除该设计院版式模板');
          renderStep3();
        };
      });
      bodyEl.querySelector('#tiziObClearTplBtn')?.addEventListener('click', () => {
        ob.active_template_id = '';
        renderStep3();
      });
      bodyEl.querySelector('#tiziObSaveNewTplChk')?.addEventListener('change', e => {
        saveAsNewTpl = Boolean(e.target.checked);
        renderStep3();
      });
      bodyEl.querySelector('#tiziObTplName')?.addEventListener('input', e => { newTplName = e.target.value; });
      bodyEl.querySelector('#tiziObTplInst')?.addEventListener('input', e => { newTplInstitute = e.target.value; });
      bodyEl.querySelector('#tiziObTplNotes')?.addEventListener('input', e => { newTplNotes = e.target.value; });
    }

    function renderStep() {
      syncStepper();
      if (curStep === 1) renderStep1();
      else if (curStep === 2) renderStep2();
      else renderStep3();
    }

    async function submitOnboarding(runAfter = false) {
      if (submitting) return;
      submitting = true;
      syncStepper();
      setStatus('正在持久化冷启动配置…');
      const payload = {
        province: ob.province,
        quota_province: ob.province,
        projects: ob.projects.filter(p => p.included !== false),
        doc_role_overrides: ob.role_overrides || {},
        role_overrides: ob.role_overrides || {},
        apply_template_id: ob.active_template_id || '',
        save_as_template: saveAsNewTpl && newTplName.trim()
          ? {
              enabled: true,
              name: newTplName.trim(),
              institute: newTplInstitute.trim() || '自定义设计院',
              province: ob.province,
              notes: newTplNotes.trim(),
              human_confirmed: true,
            }
          : null,
      };
      try {
        try {
          await T.tiziPost('onboarding/apply', payload);
          setStatus('✓ 冷启动配置与设计院模板已安全落盘');
        } catch (err) {
          // 后端接口尚未热重载时的本地兼容兜底，不丢弃用户配置
          if (saveAsNewTpl && newTplName.trim()) {
            const nextList = [
              {
                id: `tpl_${Date.now()}`,
                name: newTplName.trim(),
                institute: newTplInstitute.trim() || '自定义设计院',
                province: ob.province,
                role_rules_count: Object.keys(ob.role_overrides || {}).length,
                header_mappings_count: 0,
                updated_at: new Date().toISOString().slice(0, 10),
                notes: newTplNotes.trim(),
              },
              ...(ob.templates || []).filter(x => x.name !== newTplName.trim()),
            ].slice(0, 20);
            try { localStorage.setItem('tizi_institute_templates_local', JSON.stringify(nextList)); } catch {}
          }
          T.onboardingLocalConfig = payload;
          setStatus(`已暂存本地配置（后端暂未启用 onboarding 接口：${err.message}）`);
        }
        T.onboardingBannerDismissed = true;
        toast(runAfter ? '冷启动配置已保存，正在启动提资解析…' : '新工程冷启动配置已保存生效');
        dialog.close();
        await T.loadStatus(false);
        if (runAfter && typeof T.runTizi === 'function') {
          await T.runTizi('extract');
        }
      } catch (e) {
        setStatus(e.message || '保存失败', true);
      } finally {
        submitting = false;
        if (dialog.open) syncStepper();
      }
    }

    dialog.querySelectorAll('[data-ob-step]').forEach(btn => {
      btn.onclick = () => { curStep = Number(btn.dataset.obStep) || 1; renderStep(); };
    });
    prevBtn.onclick = () => { if (curStep > 1) { curStep -= 1; renderStep(); } };
    nextBtn.onclick = () => { if (curStep < 3) { curStep += 1; renderStep(); } };
    saveBtn.onclick = () => submitOnboarding(false);
    saveRunBtn.onclick = () => submitOnboarding(true);
    renderStep();
  };
})();
