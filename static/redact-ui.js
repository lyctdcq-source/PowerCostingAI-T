// 本地脱敏工具 V2：同树上下双目录（源目录勾选树 + 脱敏成果同结构目录树）、齿轮设置弹窗、问答式二次脱敏、双击文件名居中弹窗预览
(function(){
 let rdState=null,rdPage=1,rdMode='split',rdSide=900,rdZoom=1,rdShowBoxes=true,rdDrawMode=false,rdSelectedId='',rdPageFilter='page',rdCatFilter='all',rdDrawerView='clusters',rdBusy=false,rdRenderVer=0;
 let rdModalOpen=false,rdDrawerOpen=false,rdSettingsOpen=false;
 let rdCollapsedSrc=new Set(),rdCollapsedDst=new Set();
 let rdTreeTask='';
 let rdPollTimers={before:null,after:null,llm:null,job:null},rdBeforeUrl='',rdAfterUrl='',rdSyncingScroll=false;

 const RD_ICON_FOLDER='<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M3 7V5h6l2 2h10v13H3z"/><path d="M12 11v6M9 14h6"/></svg>';
 const RD_DST_EMPTY=(title,desc)=>`<div class="rd-tree-empty"><div class="rd-empty-icon done"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M12 3l7 3v6c0 5-3.5 8-7 9-3.5-1-7-4-7-9V6l7-3z"/><path d="M9 12l2 2 4-4"/></svg></div><strong>${title}</strong><span>${desc}</span></div>`;
 function ensureMounted(){
  const root=$('redactView');
  if(!root||root.dataset.mounted)return;
  root.dataset.mounted='1';
  root.innerHTML=`<div class="rd">
   <header class="rd-header">
    <div class="rd-brand">
     <div class="rd-brand-icon">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3l7 3v6c0 5-3.5 8-7 9-3.5-1-7-4-7-9V6l7-3z"/><path d="M9 12l2 2 4-4"/></svg>
     </div>
     <h2>本地脱敏工具</h2>
     <span class="rd-pill">本机离线</span>
    </div>
    <div class="rd-task-controls">
     <select id="rdTaskSelect" aria-label="切换脱敏任务"></select>
     <button type="button" class="rd-btn" id="rdNewTask">＋ 新建任务</button>
    </div>
   </header>
   <div class="rd-workbar">
    <div class="rd-work-title"><strong>任务文件</strong><span id="rdTaskCount"></span></div>
    <div class="rd-actions">
     <button type="button" class="rd-btn" id="rdPickFolderBtn">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 7V5h6l2 2h10v13H3z"/></svg>
      选择文件夹…
     </button>
     <button type="button" class="rd-btn" id="rdPickFileBtn">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></svg>
      选择单文件…
     </button>
     <button type="button" class="rd-btn primary" id="rdRunBatchBtn">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polygon points="5 3 19 12 5 21 5 3"/></svg>
      <span id="rdRunBatchLabel">开始脱敏 (0)</span>
     </button>
     <span class="rd-sep" aria-hidden="true"></span>
     <button type="button" class="rd-btn" id="rdVerifyBtn" title="重新读取当前成果目录中的全部 PDF / Excel / Word 文档">脱敏后校验</button>
     <label title="逐页渲染并在本机识别图面文字及印章，大批量文件耗时较长"><input type="checkbox" id="rdVerifyOcr">含图面 OCR</label>
     <button type="button" class="rd-btn danger" id="rdStopBatchBtn" hidden>暂停脱敏</button>
     <button type="button" class="rd-icon-btn" id="rdSettingsBtn" title="脱敏设置">
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.08a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51h.08a1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.08a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
     </button>
    </div>
   </div>
   <dialog id="rdTaskDialog" class="rd-task-dialog" aria-labelledby="rdTaskHeading">
    <form id="rdTaskForm">
     <h3 id="rdTaskHeading">新建脱敏任务</h3>
     <label for="rdTaskName">任务名称</label>
     <input id="rdTaskName" maxlength="80" required placeholder="例如：施工图交付前脱敏" autocomplete="off">
     <div><button type="button" class="rd-btn" id="rdCancelTask">取消</button>
     <button type="submit" class="rd-btn primary">创建任务</button></div>
    </form>
   </dialog>

   <div id="rdProgress" class="rd-progress" hidden>
    <div class="rd-progress-top"><span id="rdProgPhase">正在处理…</span><span id="rdProgPct">0%</span></div>
    <div class="rd-progress-track"><div id="rdProgBar" class="rd-progress-bar" style="width:0%"></div></div>
   </div>

   <details class="rd-verification" id="rdVerifyReport" hidden>
    <summary id="rdVerifySummary"></summary>
    <p>检查成果相对路径、文档隐藏属性、可提取正文及表格注释（支持 PDF、Excel .xlsx/.xls、Word .docx）。图面 OCR 可补查 PDF 扫描文字和印章。</p>
    <ul id="rdVerifyRows"></ul>
   </details>
   <div class="rd-main">
    <!-- 左栏：同树上下双目录（上方源目录树 + 下方脱敏成果目录树） -->
    <section class="rd-tree-col">
     <div class="rd-tree-toolbar">
      <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
       <label class="rd-check-all">
        <input type="checkbox" id="rdCheckAll">
        <span id="rdCheckSummary">全选待脱敏文件 (0/0)</span>
       </label>
       <span class="rd-tree-hint">双击文件预览</span>
      </div>
      <div style="display:flex;align-items:center;gap:6px">
       <button type="button" class="rd-mini-btn" id="rdExpandAllBtn">全部展开</button>
       <button type="button" class="rd-mini-btn" id="rdCollapseAllBtn">全部折叠</button>
      </div>
     </div>

     <div class="rd-trees-stack">
      <!-- 上半区：源文件夹目录树 -->
      <div class="rd-tree-section src">
       <div class="rd-section-head">
        <div class="rd-sec-left">
         <span class="rd-sec-tag">源目录</span>
         <span class="rd-sec-path" id="rdSrcPathLabel">尚未选择文件夹或文件</span>
        </div>
        <button type="button" class="rd-link-btn" id="rdOpenSrcDirBtn" hidden>打开源目录</button>
       </div>
       <div class="rd-tree-scroll" id="rdSrcTree"></div>
      </div>

      <!-- 下半区：脱敏成果目录树（保持完全一致的文件夹与子文件夹层级） -->
      <div class="rd-tree-section dst">
       <div class="rd-section-head">
        <div class="rd-sec-left">
         <span class="rd-sec-tag done">脱敏成果目录</span>
         <span class="rd-sec-path" id="rdDstPathLabel">点击“开始脱敏”后自动生成同目录结构文件树</span>
        </div>
        <button type="button" class="rd-link-btn" id="rdOpenDstDirBtn" hidden>打开文件夹</button>
       </div>
       <div class="rd-tree-scroll" id="rdDstTree"></div>
      </div>
     </div>
    </section>

    <!-- 右栏：平台同款小模型二次脱敏问答对话框 -->
    <section class="rd-chat-col">
     <div class="rd-chat-head">
      <div class="rd-chat-head-left">
       <span class="rd-chat-title">二次脱敏问答助手</span>
       <span class="rd-llm-tag" id="rdLlmBadge">内置小模型检测中…</span>
      </div>
      <span class="rd-cur-file" id="rdCurFileHint">未选择文件</span>
     </div>

     <div class="rd-chat-stream" id="rdChatStream"></div>

     <div class="rd-composer-wrap">
      <div class="rd-quick-row">
       <button type="button" class="rd-quick-pill" data-q="把公章和签名全部去掉">去公章签名</button>
       <button type="button" class="rd-quick-pill" data-q="公司名称也要去掉">去公司名称</button>
       <button type="button" class="rd-quick-pill" data-q="keyword">按指定词删除</button>
       <button type="button" class="rd-quick-pill" data-q="把右下角往左扩大10%">图签左扩10%</button>
       <button type="button" class="rd-quick-pill" data-q="撤销上一步">撤销上一步</button>
      </div>
      <form id="rdChatForm" class="rd-composer">
       <textarea id="rdChatInput" rows="2" placeholder="输入二次脱敏指令，例如：把“某某区”删掉，或把第3页底部的公章去掉…"></textarea>
       <div class="rd-composer-foot">
        <select id="rdChatScope" class="rd-scope-select" aria-label="指令作用范围">
         <option value="current" id="rdOptCurrent">📄 当前选中文件</option>
         <option value="checked" id="rdOptChecked">📚 全部已勾选文件 (批量二次脱敏)</option>
        </select>
        <div class="rd-send-right">
         <span class="rd-status-dot" id="rdLlmDot"><i></i><span id="rdLlmDotText">本机离线</span></span>
         <button type="submit" class="rd-send-btn" id="rdChatSendBtn" title="发送指令 (Enter)">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M12 19V5M5 12l7-7 7 7"/></svg>
         </button>
        </div>
       </div>
      </form>
     </div>
    </section>
   </div>

   <!-- 双击文件名弹出的居中大尺寸 PDF 预览弹窗 -->
   <div id="rdPreviewModal" class="rd-backdrop" hidden>
    <div class="rd-preview-modal">
     <div class="rd-pm-head">
      <div class="rd-pm-title-wrap">
       <span class="rd-sec-tag done" id="rdModalBadge">PDF 预览</span>
       <span class="rd-pm-title" id="rdModalTitle">未选择文件</span>
       <span class="rd-pm-folder" id="rdModalFolder"></span>
      </div>
      <div class="rd-pm-tools">
       <div class="rd-seg">
        <button type="button" class="active" data-rd-mode="split">并排对比</button>
        <button type="button" data-rd-mode="before">脱敏前原件</button>
        <button type="button" data-rd-mode="after">脱敏后成果</button>
       </div>
       <button type="button" class="rd-btn" id="rdPrevPage">‹</button>
       <span id="rdPageInfo" style="font-size:12px;font-variant-numeric:tabular-nums">第 1 / 1 页</span>
       <button type="button" class="rd-btn" id="rdNextPage">›</button>
       <button type="button" class="rd-btn" id="rdZoomOut" title="缩小">−</button>
       <span id="rdZoomInfo" style="min-width:44px;text-align:center;font-size:12px;font-variant-numeric:tabular-nums">100%</span>
       <button type="button" class="rd-btn" id="rdZoomIn" title="放大">＋</button>
       <button type="button" class="rd-btn" id="rdZoomFit">适应</button>
       <button type="button" class="rd-btn" id="rdResToggle">清晰度：标准</button>
       <label style="display:inline-flex;align-items:center;gap:4px;font-size:12px;cursor:pointer"><input type="checkbox" id="rdShowBoxes" checked style="width:auto">识别框</label>
       <button type="button" class="rd-btn" id="rdDrawBtn" title="在脱敏前原图上拖动鼠标框选补删">框选补删</button>
       <button type="button" class="rd-btn" id="rdDrawerToggleBtn">敏感项 <span id="rdItemBadge">(0)</span></button>
       <button type="button" class="rd-btn primary" id="rdRunSingleBtn">脱敏本件</button>
       <button type="button" class="rd-icon-btn" id="rdCloseModalBtn" title="关闭预览 (Esc)">✕</button>
      </div>
     </div>
     <div class="rd-pm-body">
      <div id="rdPanes" class="rd-panes">
       <div class="rd-pane" id="rdBeforePane">
        <div class="rd-pane-title"><span>脱敏前（原文件 · 只读）</span><small id="rdBeforeStatus">未载入</small></div>
        <div class="rd-stage" id="rdBeforeStage"><div class="rd-empty">正在载入预览…</div></div>
       </div>
       <div class="rd-pane" id="rdAfterPane">
        <div class="rd-pane-title">
         <span style="color:#186a3b">脱敏后（成果 PDF）</span>
         <div class="rd-pane-actions">
          <button type="button" class="rd-mini-btn rd-btn-del" id="rdDelPageBtn" title="仅从脱敏后成果 PDF 中删除或恢复本页（原件只读不受影响）">删本页</button>
          <button type="button" class="rd-mini-btn" id="rdManagePagesBtn" title="批量管理脱敏后成果 PDF 的删除页码（原件只读）">删页管理</button>
          <small id="rdAfterStatus">尚未执行脱敏</small>
         </div>
        </div>
        <div class="rd-stage" id="rdAfterStage"><div class="rd-empty">尚未生成脱敏件，可点右上角“脱敏本件”或主界面“开始脱敏”</div></div>
       </div>
      </div>
      <aside id="rdDrawer" class="rd-drawer" hidden>
       <div class="rd-drawer-head">
        <span>本件敏感项核对</span>
        <div style="display:flex;align-items:center;gap:6px">
         <select id="rdPageScope" style="padding:2px 4px;font-size:11px;border:1px solid #d5dbd8;border-radius:5px"><option value="page">当前页</option><option value="all">全部页</option></select>
         <button type="button" class="rd-link-btn" id="rdScanSingleBtn">重新扫描</button>
        </div>
       </div>
       <div class="rd-drawer-tabs">
        <button type="button" class="rd-drawer-tab on" id="rdTabClusters">词簇聚合（一键开关）</button>
        <button type="button" class="rd-drawer-tab" id="rdTabItems">逐条明细</button>
       </div>
       <div id="rdFilters" class="rd-filters"></div>
       <div id="rdItems" class="rd-items"></div>
      </aside>
     </div>
    </div>
   </div>

   <!-- 右上角齿轮按钮打开的脱敏设置居中弹窗 -->
   <div id="rdSettingsModal" class="rd-backdrop" hidden>
    <div class="rd-settings-modal">
     <div class="rd-settings-head">
      <h3>⚙ 脱敏设置</h3>
      <button type="button" class="rd-link-btn" id="rdCloseSettingsBtn" style="font-size:15px;color:#6c7671">✕</button>
     </div>
     <div class="rd-field">
      <label>源文件夹路径 <small>（支持多层嵌套子文件夹）</small></label>
      <div class="rd-field-row">
       <input type="text" id="rdSetInDir" placeholder="例如：D:\\工程收口版资料">
       <button type="button" class="rd-btn" id="rdSetPickInBtn">浏览…</button>
      </div>
     </div>
     <div class="rd-field">
      <label>脱敏成果根文件夹 <small>（自动保持所有文件夹与子文件夹原名不变）</small></label>
      <div class="rd-field-row">
       <input type="text" id="rdSetOutDir" placeholder="默认：<源文件夹>_已脱敏">
       <button type="button" class="rd-btn" id="rdSetPickOutBtn">浏览…</button>
      </div>
     </div>
     <div class="rd-field">
      <label>全局补充脱敏词 <small>（多个词用逗号分隔，同时脱敏正文与文件名）</small></label>
      <input type="text" id="rdSetKeywords" placeholder="例如：某某站, 某某县">
     </div>
     <label class="rd-check-line">
      <input type="checkbox" id="rdSetDesenName" checked>
      <span>自动对 <b>文件名</b> 进行脱敏（支持 PDF / Excel / Word，文件夹名称保持不变）</span>
     </label>
     <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
      <label class="rd-check-line">
       <input type="checkbox" id="rdSetLlmEnabled" checked>
       <span id="rdSetLlmLabel">启用内置离线小模型（Qwen3.5-2B）</span>
      </label>
      <button type="button" class="rd-mini-btn" id="rdSetLlmMemBtn">释放内存</button>
     </div>
     <div class="rd-settings-foot">
      <button type="button" class="rd-btn" id="rdCancelSettingsBtn">取消</button>
      <button type="button" class="rd-btn primary" id="rdSaveSettingsBtn">保存设置</button>
     </div>
    </div>
   </div>

   <!-- PDF 删页管理子弹窗 -->
   <div id="rdPagesModal" class="rd-backdrop" hidden>
    <div class="rd-settings-modal rd-pages-modal">
     <div class="rd-settings-head">
      <h3>🗑 脱敏后 PDF 删页管理（原件只读）</h3>
      <button type="button" class="rd-link-btn" id="rdClosePagesBtn" style="font-size:15px;color:#6c7671">✕</button>
     </div>
     <div class="rd-field">
      <label>批量输入要从脱敏件移除的页码 <small>（例如：1, 2-4, 837；仅作用于右侧脱敏后 PDF，原文件永不修改）</small></label>
      <div class="rd-field-row">
       <input type="text" id="rdPagesSpecInput" placeholder="例如：1, 2-4">
       <button type="button" class="rd-btn rd-btn-del" id="rdPagesAddBtn">加入删除</button>
       <button type="button" class="rd-btn" id="rdPagesRestoreBtn">恢复这些页</button>
      </div>
     </div>
     <div class="rd-field">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px">
       <label id="rdPagesSummaryLabel">已标记删除：0 页</label>
       <div style="display:flex;gap:8px">
        <button type="button" class="rd-link-btn" id="rdPagesToggleCurBtn">删除当前页</button>
        <button type="button" class="rd-link-btn" id="rdPagesClearBtn">恢复全部页</button>
       </div>
      </div>
      <div id="rdDeletedPagesChips" class="rd-del-chips"></div>
     </div>
     <div class="rd-settings-foot">
      <button type="button" class="rd-btn" id="rdCancelPagesBtn">关闭</button>
      <button type="button" class="rd-btn primary" id="rdApplyPagesBtn">立即生成脱敏 PDF（应用删页）</button>
     </div>
    </div>
   </div>
  </div>`;

  // 顶栏按钮绑定
  $('rdNewTask').onclick=()=>{
   $('rdTaskName').value='';
   $('rdTaskDialog').showModal();
   $('rdTaskName').focus();
  };
  $('rdCancelTask').onclick=()=>$('rdTaskDialog').close();
  $('rdTaskForm').onsubmit=async e=>{
   e.preventDefault();
   const name=$('rdTaskName').value.trim();
   if(!name)return $('rdTaskName').focus();
   if(await changeTask('new',{name}))$('rdTaskDialog').close();
  };
  $('rdTaskSelect').onchange=e=>changeTask('open',{id:e.target.value});
  $('rdPickFolderBtn').onclick=pickFolderAction;
  $('rdPickFileBtn').onclick=pickSingleFileAction;
  $('rdRunBatchBtn').onclick=()=>startBatchRun(false);
  $('rdVerifyBtn').onclick=async()=>{
   if(!rdState?.batch)return toast('请先载入对应的源目录或单文件');
   setBusy(true);
   try{
    const res=await api('redact/batch/verify',{include_ocr:$('rdVerifyOcr').checked});
    rdState=res.state;
    $('rdVerifyReport').open=true;
    renderAll(false);
    if(!rdState.job?.running)setBusy(false);
   }catch(e){setBusy(false);toast(e.message);}
  };
  $('rdStopBatchBtn').onclick=async()=>{
   try{await api('redact/batch/stop',{});toast('正在暂停，当前文件完成后停止…');}catch(e){toast(e.message);}
  };
  $('rdSettingsBtn').onclick=()=>openSettingsModal();

  // 目录树工具条绑定
  $('rdCheckAll').onchange=e=>toggleAllChecks(e.target.checked);
  $('rdExpandAllBtn').onclick=()=>{rdCollapsedSrc.clear();rdCollapsedDst.clear();renderTrees();};
  $('rdCollapseAllBtn').onclick=()=>collapseAllSubfolders();
  $('rdOpenSrcDirBtn').onclick=()=>openSystemFolder('input');
  $('rdOpenDstDirBtn').onclick=()=>openSystemFolder('output');

  // 问答框绑定
  root.querySelectorAll('.rd-quick-pill').forEach(b=>b.onclick=()=>{
   const q=b.dataset.q,inp=$('rdChatInput');
   if(q==='keyword'){
    inp.value='把全文的“”删掉';
    inp.focus();
    inp.setSelectionRange(5,5);
   }else{
    inp.value=q;
    inp.focus();
   }
  });
  $('rdChatInput').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();$('rdChatForm').requestSubmit();}};
  $('rdChatForm').onsubmit=submitChatInstruction;

  // 居中预览弹窗绑定
  $('rdPreviewModal').onclick=e=>{if(e.target===$('rdPreviewModal'))closePreviewModal();};
  $('rdCloseModalBtn').onclick=closePreviewModal;
  $('rdPrevPage').onclick=()=>{if(rdPage>1){rdPage--;updatePageDeleteUi();loadPreviews();renderItems();}};
  $('rdNextPage').onclick=()=>{if(rdState&&rdPage<(rdState.page_count||1)){rdPage++;updatePageDeleteUi();loadPreviews();renderItems();}};
  $('rdDelPageBtn').onclick=()=>toggleDeletePage(rdPage);
  $('rdManagePagesBtn').onclick=openPagesModal;
  $('rdPagesModal').onclick=e=>{if(e.target===$('rdPagesModal'))closePagesModal();};
  $('rdClosePagesBtn').onclick=closePagesModal;
  $('rdCancelPagesBtn').onclick=closePagesModal;
  $('rdPagesAddBtn').onclick=()=>applyPagesSpec('add');
  $('rdPagesRestoreBtn').onclick=()=>applyPagesSpec('remove');
  $('rdPagesToggleCurBtn').onclick=()=>toggleDeletePage(rdPage);
  $('rdPagesClearBtn').onclick=async()=>{
   try{
    const res=await api('redact/items',{op:'clear_deleted_pages'});
    rdState=res.state;rdRenderVer++;renderAll(rdModalOpen);renderPagesModal();toast('已恢复全部页面');
   }catch(e){toast(e.message);}
  };
  $('rdApplyPagesBtn').onclick=()=>{closePagesModal();runCurrentSingleFile();};
  $('rdZoomOut').onclick=()=>setZoom(rdZoom/1.25);
  $('rdZoomIn').onclick=()=>setZoom(rdZoom*1.25);
  $('rdZoomFit').onclick=()=>setZoom(1);
  $('rdResToggle').onclick=()=>{rdSide=rdSide===900?2200:900;$('rdResToggle').textContent='清晰度：'+(rdSide===900?'标准':'高清');loadPreviews();};
  $('rdShowBoxes').onchange=e=>{rdShowBoxes=e.target.checked;renderOverlays();};
  $('rdDrawBtn').onclick=()=>{
   rdDrawMode=!rdDrawMode;
   $('rdDrawBtn').classList.toggle('active',rdDrawMode);
   $('rdDrawBtn').textContent=rdDrawMode?'拖动原图框选中…':'框选补删';
   if(rdDrawMode&&rdMode==='after')setCompareMode('split');
   renderOverlays();
  };
  $('rdDrawerToggleBtn').onclick=()=>{
   rdDrawerOpen=!rdDrawerOpen;
   $('rdDrawer').hidden=!rdDrawerOpen;
   $('rdDrawerToggleBtn').classList.toggle('active',rdDrawerOpen);
   requestAnimationFrame(applyZoom);
  };
  $('rdPageScope').onchange=e=>{rdPageFilter=e.target.value;renderItems();};
  $('rdTabClusters').onclick=()=>{rdDrawerView='clusters';$('rdTabClusters').classList.add('on');$('rdTabItems').classList.remove('on');$('rdPageScope').hidden=true;renderItems();};
  $('rdTabItems').onclick=()=>{rdDrawerView='items';$('rdTabItems').classList.add('on');$('rdTabClusters').classList.remove('on');$('rdPageScope').hidden=false;renderItems();};
  $('rdPageScope').hidden=true;
  $('rdScanSingleBtn').onclick=scanCurrentFile;
  $('rdRunSingleBtn').onclick=runCurrentSingleFile;
  root.querySelectorAll('[data-rd-mode]').forEach(b=>b.onclick=()=>setCompareMode(b.dataset.rdMode));
  bindStageZoomAndSync($('rdBeforeStage'),$('rdAfterStage'));
  bindStageZoomAndSync($('rdAfterStage'),$('rdBeforeStage'));

  // 脱敏设置弹窗绑定
  $('rdSettingsModal').onclick=e=>{if(e.target===$('rdSettingsModal'))closeSettingsModal();};
  $('rdCloseSettingsBtn').onclick=closeSettingsModal;
  $('rdCancelSettingsBtn').onclick=closeSettingsModal;
  $('rdSetInDir').onchange=()=>{
   const v=$('rdSetInDir').value.trim().replace(/[\\/]+$/,'');
   if(v&&!$('rdSetOutDir').value.trim())$('rdSetOutDir').value=v+'_已脱敏';
  };
  $('rdSetPickInBtn').onclick=async()=>{
   try{
    const res=await api('redact/pick_folder',{});
    if(res?.path){
     $('rdSetInDir').value=res.path;
     $('rdSetOutDir').value=res.path.replace(/[\\/]+$/,'')+'_已脱敏';
    }
   }catch(e){toast(e.message);}
  };
  $('rdSetPickOutBtn').onclick=async()=>{
   try{
    const res=await api('redact/pick_folder',{});
    if(res?.path)$('rdSetOutDir').value=res.path;
   }catch(e){toast(e.message);}
  };
  $('rdSetLlmMemBtn').onclick=toggleEmbeddedLlm;
  $('rdSaveSettingsBtn').onclick=saveSettingsAction;

  document.addEventListener('keydown',e=>{
   if(view!=='redact')return;
   if(e.key==='Escape'){
    if($('rdPagesModal')&&!$('rdPagesModal').hidden)closePagesModal();
    else if(rdModalOpen)closePreviewModal();
    else if(rdSettingsOpen)closeSettingsModal();
   }
  });
 }

 async function changeTask(op,body){
  if(rdBusy)return false;
  setBusy(true);
  try{
   const res=await api('redact/task/'+op,body);
   rdState=res.state;
   rdPage=1;rdSelectedId='';rdRenderVer++;
   $('rdChatInput').value='';
   $('rdChatScope').value='current';
   $('rdVerifyReport').open=false;
   renderAll(false);
   return true;
  }catch(e){
   $('rdTaskSelect').value=rdState?.task_id||'';
   toast(e.message);
   return false;
  }finally{setBusy(false);}
 }

 async function pickFolderAction(){
  try{
   const res=await api('redact/pick_folder',{});
   if(res?.path)await planFolder(res.path);
  }catch(e){
   openSettingsModal();
   toast(e.message);
  }
 }

 async function pickSingleFileAction(){
  try{
   const res=await api('redact/pick',{});
   if(res?.path){
    setBusy(true);
    const r=await api('redact/plan_file',{path:res.path});
    rdState=r.state;
    rdCollapsedSrc.clear();rdCollapsedDst.clear();
    renderAll(false);
    toast(`已载入文件：${rdState.name}（双击文件名可弹窗预览）`);
   }
  }catch(e){toast(e.message);}
  finally{setBusy(false);}
 }

 async function planFolder(input_dir){
  if(!input_dir)return;
  setBusy(true);
  try{
   const res=await api('redact/batch/plan',{input_dir});
   rdState=res.state;
   rdCollapsedSrc.clear();rdCollapsedDst.clear();
   renderAll(false);
   toast(`已读取目录树：共 ${rdState.batch?.total||0} 份待脱敏文档（PDF / Excel / Word）`);
  }catch(e){toast(e.message);}
  finally{setBusy(false);}
 }

 async function openSystemFolder(which){
  try{await api('redact/open_folder',{which});}
  catch(e){toast(e.message);}
 }

 function checkedIndices(){
  return ((rdState?.batch?.files)||[]).filter(f=>f.checked!==false).map(f=>f.index);
 }

 async function syncChecksToServer(){
  const batch=rdState?.batch;
  if(!batch?.files)return;
  try{await api('redact/batch/check',{task_id:rdState.task_id,indices:checkedIndices()});}catch(e){toast(e.message);}
 }

 function toggleAllChecks(val){
  const files=rdState?.batch?.files;
  if(!files?.length)return;
  files.forEach(f=>{f.checked=val;});
  renderTrees();
  syncChecksToServer();
 }

 function collapseAllSubfolders(){
  const batch=rdState?.batch;
  if(!batch)return;
  for(const sub of (batch.subdirs||[])){
   const norm=sub.replace(/\\/g,'/');
   rdCollapsedSrc.add(norm);
   rdCollapsedDst.add(norm);
  }
  for(const f of (batch.files||[])){
   if(f.rel_dir){
    const parts=f.rel_dir.replace(/\\/g,'/').split('/');
    let acc='';
    for(const p of parts){acc=acc?acc+'/'+p:p;rdCollapsedSrc.add(acc);rdCollapsedDst.add(acc);}
   }
  }
  renderTrees();
 }

 async function startBatchRun(only_pending){
  const batch=rdState?.batch;
  if(!batch?.files?.length)return toast('请先点击“选择文件夹…”或“选择单文件…”');
  const sel=checkedIndices();
  if(!sel.length)return toast('请先在源目录树中勾选需要脱敏的文件夹或文件');
  setBusy(true);
  try{
   const res=await api('redact/batch/run',{selected_indices:sel,only_pending:Boolean(only_pending)});
   rdState=res.state;
   renderAll(false);
   scheduleJobPoll();
  }catch(e){setBusy(false);toast(e.message);}
 }

 // 构建嵌套文件夹树数据结构
 function buildNestedTree(batch,onlyDone){
  const root={
   key:'__root__',
   name:onlyDone?(batch.out_root_name||'脱敏成果'):(batch.root_name||'源目录'),
   folders:new Map(),
   files:[],
   isRoot:true
  };
  const ensureFolder=relPath=>{
   if(!relPath)return root;
   const parts=relPath.replace(/\\/g,'/').split('/').filter(Boolean);
   let cur=root,acc='';
   for(const p of parts){
    acc=acc?acc+'/'+p:p;
    if(!cur.folders.has(p))cur.folders.set(p,{key:acc,name:p,folders:new Map(),files:[],isRoot:false});
    cur=cur.folders.get(p);
   }
   return cur;
  };
  if(!onlyDone){
   for(const sub of (batch.subdirs||[]))ensureFolder(sub);
  }
  for(const f of (batch.files||[])){
   if(onlyDone&&f.status!=='done'&&f.status!=='running')continue;
   const folderNode=ensureFolder(f.rel_dir||'');
   folderNode.files.push(f);
  }
  return root;
 }

 function collectSubtreeFiles(node,out=[]){
  for(const f of node.files)out.push(f);
  for(const child of node.folders.values())collectSubtreeFiles(child,out);
  return out;
 }

 function renderTrees(){
  const batch=rdState?.batch;
  const srcEl=$('rdSrcTree'),dstEl=$('rdDstTree');
  if(!srcEl||!dstEl)return;

  if(!batch||!batch.files?.length){
   $('rdSrcPathLabel').textContent='尚未选择文件夹或文件';
   $('rdDstPathLabel').textContent='尚未生成成果';
   $('rdOpenSrcDirBtn').hidden=true;
   $('rdOpenDstDirBtn').hidden=true;
   $('rdCheckAll').checked=false;
   $('rdCheckAll').indeterminate=false;
   $('rdCheckSummary').textContent='全选文件';
   $('rdRunBatchLabel').textContent='开始脱敏';
   srcEl.innerHTML=`<div class="rd-tree-empty"><div class="rd-empty-icon">${RD_ICON_FOLDER}</div><strong>添加待脱敏文件</strong><span>支持整个工程文件夹或单文件（PDF、Excel .xlsx/.xls、Word .docx），100% 本机离线处理。</span>
    <div class="rd-empty-actions"><button type="button" class="rd-btn primary" data-rd-pick="folder">选择文件夹</button><button type="button" class="rd-btn" data-rd-pick="file">选择单文件</button></div></div>`;
   srcEl.querySelector('[data-rd-pick="folder"]').onclick=()=>$('rdPickFolderBtn').click();
   srcEl.querySelector('[data-rd-pick="file"]').onclick=()=>$('rdPickFileBtn').click();
   dstEl.innerHTML=RD_DST_EMPTY('脱敏成果将在这里显示','按源目录的文件夹层级生成，双击文件可对照预览。');
   return;
  }

  $('rdSrcPathLabel').textContent=batch.input_dir||'';
  $('rdSrcPathLabel').title=batch.input_dir||'';
  $('rdDstPathLabel').textContent=batch.output_dir||'';
  $('rdDstPathLabel').title=batch.output_dir||'';
  $('rdOpenSrcDirBtn').hidden=false;
  $('rdOpenDstDirBtn').hidden=false;

  const all=batch.files;
  const checkedCnt=all.filter(f=>f.checked!==false).length;
  const rootCb=$('rdCheckAll');
  rootCb.checked=checkedCnt===all.length&&all.length>0;
  rootCb.indeterminate=checkedCnt>0&&checkedCnt<all.length;
  $('rdCheckSummary').textContent=`全选待脱敏文件 (${checkedCnt}/${all.length})`;
  $('rdRunBatchLabel').textContent=`开始脱敏 (${checkedCnt})`;

  // 1. 渲染上半区：源目录树
  const srcTree=buildNestedTree(batch,false);
  srcEl.replaceChildren(renderFolderNode(srcTree,false));

  // 2. 渲染下半区：脱敏成果目录树
  const dstTree=buildNestedTree(batch,true);
  const dstFiles=collectSubtreeFiles(dstTree);
  if(!dstFiles.length){
   dstEl.innerHTML=RD_DST_EMPTY('尚未生成成果','勾选上方文件后点击“开始脱敏”，成果会出现在这里。');
  }else{
   dstEl.replaceChildren(renderFolderNode(dstTree,true));
  }
 }

 function renderFolderNode(node,isDst){
  const wrap=document.createElement('div');
  const subFiles=collectSubtreeFiles(node);
  const collapsedSet=isDst?rdCollapsedDst:rdCollapsedSrc;
  const isCollapsed=collapsedSet.has(node.key);
  const hasChildren=node.folders.size>0||node.files.length>0;

  const row=document.createElement('div');
  row.className='rd-t-row';

  const caret=document.createElement('span');
  caret.className='rd-t-caret';
  caret.textContent=hasChildren?(isCollapsed?'▸':'▾'):'·';
  caret.onclick=e=>{
   e.stopPropagation();
   if(!hasChildren)return;
   if(collapsedSet.has(node.key))collapsedSet.delete(node.key);else collapsedSet.add(node.key);
   renderTrees();
  };
  row.append(caret);

  if(!isDst){
   const cb=document.createElement('input');
   cb.type='checkbox';cb.className='rd-t-cb';
   const cCnt=subFiles.filter(f=>f.checked!==false).length;
   cb.disabled=subFiles.length===0;
   cb.checked=subFiles.length>0&&cCnt===subFiles.length;
   cb.indeterminate=cCnt>0&&cCnt<subFiles.length;
   cb.onclick=e=>{
    e.stopPropagation();
    subFiles.forEach(f=>{f.checked=cb.checked;});
    renderTrees();
    syncChecksToServer();
   };
   row.append(cb);
  }

  const icon=document.createElement('span');
  icon.className='rd-t-icon';
  icon.textContent='📁';
  const name=document.createElement('span');
  name.className='rd-t-name '+(node.isRoot?'rd-t-root-name':'rd-t-folder-name');
  name.textContent=node.name;
  name.title=node.name;
  const cnt=document.createElement('span');
  cnt.className='rd-t-count'+(isDst?' done':'');
  cnt.textContent=isDst?`${subFiles.filter(f=>f.status==='done').length} 已脱敏`:String(subFiles.length);

  row.onclick=()=>{
   if(!hasChildren)return;
   if(collapsedSet.has(node.key))collapsedSet.delete(node.key);else collapsedSet.add(node.key);
   renderTrees();
  };
  row.append(icon,name,cnt);
  wrap.append(row);

  if(!isCollapsed&&hasChildren){
   const kids=document.createElement('div');
   kids.className='rd-t-children';
   const sortedFolders=[...node.folders.values()].sort((a,b)=>a.name.localeCompare(b.name,'zh-CN'));
   for(const ch of sortedFolders)kids.append(renderFolderNode(ch,isDst));
   for(const f of node.files)kids.append(renderFileRow(f,isDst));
   wrap.append(kids);
  }
  return wrap;
 }

 function renderFileRow(f,isDst){
  const isSel=Number(rdState?.selected_index||0)===f.index;
  const row=document.createElement('div');
  row.className='rd-t-row'+(isSel?(isDst?' selected-dst':' selected'):'');
  row.title=isDst?`双击弹窗对比预览\n脱敏文件名：${f.dst_name}\n原文件名：${f.src_name}`:`单击选中，双击弹窗预览\n原文件名：${f.src_name}\n脱敏后文件名：${f.dst_name}`;

  const spacer=document.createElement('span');
  spacer.className='rd-t-caret';
  spacer.textContent='';
  row.append(spacer);

  if(!isDst){
   const cb=document.createElement('input');
   cb.type='checkbox';cb.className='rd-t-cb';
   cb.checked=f.checked!==false;
   cb.onclick=e=>{
    e.stopPropagation();
    f.checked=cb.checked;
    renderTrees();
    syncChecksToServer();
   };
   row.append(cb);
  }else{
   const st=document.createElement('span');
   st.className='rd-t-status '+(f.status==='running'?'running':'done');
   st.textContent=f.status==='running'?'处理中':'✓';
   row.append(st);
  }

  const icon=document.createElement('span');
  icon.className='rd-t-icon';
  const ext=(f.src_name||'').toLowerCase();
  icon.textContent=ext.endsWith('.xlsx')||ext.endsWith('.xls')?'📊':(ext.endsWith('.docx')?'📝':'📄');
  const name=document.createElement('span');
  name.className='rd-t-name';
  name.textContent=isDst?f.dst_name:f.src_name;
  row.append(icon,name);

  if(!isDst&&f.status==='running'){
   const tag=document.createElement('span');tag.className='rd-t-status running';tag.textContent='处理中';row.append(tag);
  }else if(!isDst&&f.status==='error'){
   const tag=document.createElement('span');tag.className='rd-t-status error';tag.textContent='失败';tag.title=f.error||'';row.append(tag);
  }else if(!isDst&&f.status==='done'){
   const tag=document.createElement('span');tag.className='rd-t-status done';tag.textContent='✓';tag.title='已生成脱敏文件';row.append(tag);
  }

  const pBtn=document.createElement('button');
  pBtn.type='button';pBtn.className='rd-t-hover-btn';
  pBtn.textContent=isDst?'对比预览':'预览';
  pBtn.onclick=e=>{
   e.stopPropagation();
   openPreviewModalForEntry(f.index,isDst||f.status==='done'?'split':'before');
  };
  row.append(pBtn);

  row.onclick=()=>selectEntry(f.index,false);
  row.ondblclick=e=>{
   e.preventDefault();
   openPreviewModalForEntry(f.index,isDst||f.status==='done'?'split':'before');
  };
  return row;
 }

 async function selectEntry(index,reloadModal){
  if(!index)return;
  if(rdState)rdState.selected_index=index;
  renderTrees();
  updateChatScopeLabels();
  if(rdState?.job?.running)return;
  try{
   const res=await api('redact/batch/open',{index,scan:false});
   rdState=res.state;rdPage=1;rdSelectedId='';rdRenderVer++;
   renderAll(reloadModal&&rdModalOpen);
  }catch(e){toast(e.message);}
 }

 async function openPreviewModalForEntry(index,defaultMode){
  rdModalOpen=true;
  $('rdPreviewModal').hidden=false;
  setCompareMode(defaultMode||'split');
  const curEntry=((rdState?.batch?.files)||[]).find(x=>x.index===index);
  if(curEntry){
   $('rdModalTitle').textContent=curEntry.status==='done'?curEntry.dst_name:curEntry.src_name;
   $('rdModalFolder').textContent=curEntry.rel_dir?`所在文件夹：${curEntry.rel_dir}`:`所在文件夹：${rdState?.batch?.root_name||'根目录'}`;
   $('rdModalBadge').textContent=curEntry.status==='done'?'已脱敏 · 对比预览':'原件预览';
  }
  await selectEntry(index,true);
  loadPreviews();
 }

 function closePreviewModal(){
  rdModalOpen=false;
  rdDrawMode=false;
  if($('rdDrawBtn')){$('rdDrawBtn').classList.remove('active');$('rdDrawBtn').textContent='框选补删';}
  $('rdPreviewModal').hidden=true;
  clearTimers();
 }

 function setCompareMode(mode){
  rdMode=mode;
  const root=$('redactView');
  if(root)root.querySelectorAll('[data-rd-mode]').forEach(b=>b.classList.toggle('active',b.dataset.rdMode===mode));
  const panes=$('rdPanes'),b=$('rdBeforePane'),a=$('rdAfterPane');
  if(!panes)return;
  b.hidden=rdMode==='after';
  a.hidden=rdMode==='before';
  panes.classList.toggle('single',rdMode!=='split');
  requestAnimationFrame(applyZoom);
 }

 async function scanCurrentFile(){
  if(!rdState?.file)return toast('请先选择文件');
  setBusy(true);
  try{
   const idx=rdState.selected_index;
   const res=idx?await api('redact/batch/open',{index:idx,scan:true}):await api('redact/scan',{path:rdState.file});
   rdState=res.state;
   if(rdState.job?.running){renderProgress();scheduleJobPoll();}
   else{setBusy(false);rdRenderVer++;renderAll(rdModalOpen);}
  }catch(e){setBusy(false);toast(e.message);}
 }

 async function runCurrentSingleFile(){
  if(!rdState?.file)return toast('请先选择文件');
  setBusy(true);
  try{
   const res=await api('redact/run',{});
   rdState=res.state;
   if(rdState.job?.running){renderProgress();scheduleJobPoll();}
   else{setBusy(false);rdRenderVer++;setCompareMode('split');renderAll(rdModalOpen);}
  }catch(e){setBusy(false);toast(e.message);}
 }

 // 问答式二次脱敏发送
 async function submitChatInstruction(e){
  e.preventDefault();
  const inp=$('rdChatInput');
  const text=inp.value.trim();
  if(!text)return;
  const scope=$('rdChatScope').value;
  if(scope==='checked'){
   if(!checkedIndices().length)return toast('请先在源目录树中勾选需要批量二次脱敏的文件');
  }else if(!rdState?.file){
   return toast('请先在左侧选择文件夹或 PDF 文件');
  }
  setBusy(true);
  try{
   const res=await api('redact/nl',{
    text,
    scope,
    page:rdPage,
    selected_indices:checkedIndices(),
    auto_run:true
   });
   inp.value='';
   rdState=res.state;
   renderAll(false);
   if(rdState.job?.running)scheduleJobPoll();
   else{setBusy(false);rdRenderVer++;renderAll(rdModalOpen);}
  }catch(err){setBusy(false);toast(err.message);}
 }

 function updateChatScopeLabels(){
  const batch=rdState?.batch;
  const cur=((batch?.files)||[]).find(x=>x.index===Number(rdState?.selected_index||0));
  const curName=cur?(cur.status==='done'?cur.dst_name:cur.src_name):(rdState?.name||'未选择文件');
  if($('rdCurFileHint')){$('rdCurFileHint').textContent=`当前：${curName}`;$('rdCurFileHint').title=curName;}
  if($('rdOptCurrent'))$('rdOptCurrent').textContent=`📄 当前选中：${curName}`;
  const cCnt=checkedIndices().length;
  if($('rdOptChecked'))$('rdOptChecked').textContent=`📚 全部已勾选文件 (${cCnt} 份)`;
 }

 function renderChatStream(){
  const box=$('rdChatStream');if(!box)return;
  const hist=rdState?.history||[];
  const runningNl=rdState?.job?.running&&rdState.job.kind==='nl';
  let html='<div class="rd-chat-welcome">选择文件后，可指定需要补删的文字、公章或图签区域。</div>';

  for(const h of hist){
   const byLabel=h.by==='local_rules'?'本机规则':(String(h.by||'').replace(/^embedded:/,'')||'Qwen3.5-2B');
   const durTxt=h.duration?`用时 ${h.duration} 秒`:h.time||'刚刚';
   const fIdx=Number(h.file_index||0);
   const fName=h.file_name||'脱敏文件';
   html+=`<div class="rd-turn">
    <div class="rd-msg-user-row"><div class="rd-msg-user">${esc(h.text)}</div></div>
    <div class="rd-msg-bot">
     <div class="rd-msg-meta"><span>${esc(durTxt)}</span><span>›</span><span class="rd-msg-meta-tag">${esc(byLabel)} · 本机离线</span></div>
     <div class="rd-msg-text">${esc(h.reply)}</div>
     ${fIdx?`<div class="rd-msg-action"><button type="button" class="rd-preview-chip" data-open-idx="${fIdx}">🔍 弹窗查看《${esc(fName)}》脱敏对比</button></div>`:''}
    </div>
   </div>`;
  }

  if(runningNl){
   html+=`<div class="rd-msg-bot"><div class="rd-msg-meta"><span>处理中…</span><span>›</span><span class="rd-msg-meta-tag">${esc(rdState.job.phase||'正在执行二次脱敏…')}</span></div></div>`;
  }
  box.innerHTML=html;
  box.querySelectorAll('[data-open-idx]').forEach(btn=>btn.onclick=()=>openPreviewModalForEntry(Number(btn.dataset.openIdx),'split'));
  box.scrollTop=box.scrollHeight;
 }

 // 设置弹窗逻辑
 function openSettingsModal(){
  rdSettingsOpen=true;
  const batch=rdState?.batch||{},cfg=rdState?.settings||{},llm=rdState?.llm||{};
  $('rdSetInDir').value=batch.mode==='folder'?(batch.input_dir||''):'';
  $('rdSetOutDir').value=batch.output_dir||cfg.output_dir||'';
  $('rdSetKeywords').value=cfg.extra_keywords||((batch.extra_keywords||[]).join(', '));
  $('rdSetDesenName').checked=cfg.desensitize_filenames!==false;
  $('rdSetLlmEnabled').checked=llm.enabled!==false;
  $('rdSetLlmLabel').textContent=llm.installed?`启用内置离线小模型（${llm.model} · ${llm.state==='ready'?'已就绪':llm.state==='starting'?'启动中':'未启动'}）`:'未检测到内置小模型（自动使用本机规则）';
  $('rdSetLlmMemBtn').hidden=!llm.installed;
  $('rdSetLlmMemBtn').textContent=(llm.state==='ready'||llm.state==='starting')?'释放内存':'启动模型';
  $('rdSettingsModal').hidden=false;
 }

 function closeSettingsModal(){
  rdSettingsOpen=false;
  $('rdSettingsModal').hidden=true;
 }

 function updatePageDeleteUi(){
  const isPdf=(rdState?.format||'pdf')==='pdf';
  const delPages=(rdState?.deleted_pages||[]).map(Number);
  const isDel=delPages.includes(rdPage);
  const delBtn=$('rdDelPageBtn'),mgrBtn=$('rdManagePagesBtn');
  if(delBtn){
   delBtn.hidden=!isPdf;
   delBtn.classList.toggle('active',isDel);
   delBtn.textContent=isDel?'恢复本页':'删本页';
   delBtn.title=isDel?`第 ${rdPage} 页已从脱敏件标记删除，点击恢复`:`仅从脱敏后成果 PDF 中删除第 ${rdPage} 页（原件只读）`;
  }
  if(mgrBtn){
   mgrBtn.hidden=!isPdf;
   mgrBtn.classList.toggle('active',delPages.length>0);
   mgrBtn.textContent=delPages.length?`删页 (${delPages.length})`:'删页管理';
  }
 }

 async function toggleDeletePage(pno){
  if(!rdState?.file)return toast('请先选择 PDF 文件');
  try{
   const res=await api('redact/items',{op:'toggle_delete_page',page:pno});
   rdState=res.state;
   rdRenderVer++;
   const nowDel=(rdState.deleted_pages||[]).map(Number).includes(pno);
   renderAll(rdModalOpen);
   if($('rdPagesModal')&&!$('rdPagesModal').hidden)renderPagesModal();
   toast(nowDel?`已标记删除第 ${pno} 页（点击“脱敏本件”或“应用删页”生效）`:`已恢复第 ${pno} 页`);
  }catch(e){toast(e.message);}
 }

 function openPagesModal(){
  if((rdState?.format||'pdf')!=='pdf')return toast('仅 PDF 文件支持删页编辑');
  $('rdPagesSpecInput').value='';
  renderPagesModal();
  $('rdPagesModal').hidden=false;
  $('rdPagesSpecInput').focus();
 }

 function closePagesModal(){
  if($('rdPagesModal'))$('rdPagesModal').hidden=true;
 }

 function renderPagesModal(){
  const delPages=(rdState?.deleted_pages||[]).map(Number).sort((a,b)=>a-b);
  const pc=Number(rdState?.page_count||0);
  const lbl=$('rdPagesSummaryLabel');
  if(lbl)lbl.textContent=`已标记删除：${delPages.length} 页（删除后剩余 ${Math.max(0,pc-delPages.length)} / ${pc} 页）`;
  const curBtn=$('rdPagesToggleCurBtn');
  if(curBtn)curBtn.textContent=delPages.includes(rdPage)?`恢复当前页（第 ${rdPage} 页）`:`删除当前页（第 ${rdPage} 页）`;
  const box=$('rdDeletedPagesChips');
  if(!box)return;
  if(!delPages.length){
   box.innerHTML='<span class="rd-del-empty">尚未标记任何待删除页面，可直接输入页码范围（如 1, 2-4）或在预览顶栏点击“删除本页”。</span>';
   return;
  }
  box.innerHTML=delPages.map(p=>`<span class="rd-del-chip"><button type="button" class="rd-del-chip-go" data-go-page="${p}" title="跳转查看原件第 ${p} 页">第 ${p} 页</button><button type="button" class="rd-del-chip-x" data-rm-page="${p}" title="恢复第 ${p} 页">×</button></span>`).join('');
  box.querySelectorAll('[data-go-page]').forEach(b=>b.onclick=()=>{
   rdPage=Number(b.dataset.goPage);
   closePagesModal();
   updatePageDeleteUi();
   loadPreviews();
   renderItems();
  });
  box.querySelectorAll('[data-rm-page]').forEach(b=>b.onclick=()=>toggleDeletePage(Number(b.dataset.rmPage)));
 }

 async function applyPagesSpec(mode){
  const spec=$('rdPagesSpecInput').value.trim();
  if(!spec)return toast('请先输入页码或范围，例如：1, 2-4');
  try{
   const res=await api('redact/items',{op:'set_deleted_pages',spec,mode});
   rdState=res.state;
   rdRenderVer++;
   $('rdPagesSpecInput').value='';
   renderAll(rdModalOpen);
   renderPagesModal();
   toast(mode==='add'?'已加入待删除页面（点击“立即生成脱敏 PDF”生效）':'已恢复指定页面');
  }catch(e){toast(e.message);}
 }

 async function saveSettingsAction(){
  setBusy(true);
  try{
   const res=await api('redact/settings',{
    input_dir:$('rdSetInDir').value.trim(),
    output_dir:$('rdSetOutDir').value.trim(),
    extra_keywords:$('rdSetKeywords').value.trim(),
    desensitize_filenames:$('rdSetDesenName').checked,
    llm_enabled:$('rdSetLlmEnabled').checked
   });
   rdState=res.state;
   closeSettingsModal();
   renderAll(false);
   toast('脱敏设置已保存并更新目录树');
  }catch(e){toast(e.message);}
  finally{setBusy(false);}
 }

 async function toggleEmbeddedLlm(){
  const st=rdState?.llm?.state;
  const op=(st==='ready'||st==='starting')?'redact/llm/stop':'redact/llm/start';
  try{
   const res=await api(op,{});
   rdState=res.state;
   renderAll(false);
   if(rdSettingsOpen)openSettingsModal();
   toast(op.endsWith('stop')?'已停止内置小模型并释放内存':'正在后台启动内置小模型…');
  }catch(err){toast(err.message);}
 }

 function setBusy(on){
  rdBusy=on;
  ['rdTaskSelect','rdNewTask','rdPickFolderBtn','rdPickFileBtn','rdRunBatchBtn','rdVerifyBtn','rdVerifyOcr','rdChatSendBtn','rdRunSingleBtn','rdSaveSettingsBtn'].forEach(id=>{
   const el=$(id);if(el)el.disabled=on;
  });
  const stopBtn=$('rdStopBatchBtn');
  if(stopBtn){
   stopBtn.hidden=!(on&&['batch','nl','verify'].includes(rdState?.job?.kind));
   stopBtn.textContent=rdState?.job?.kind==='verify'?'停止校验':'暂停脱敏';
  }
 }

 function scheduleJobPoll(){
  if(rdPollTimers.job)return;
  rdPollTimers.job=setTimeout(async()=>{
   rdPollTimers.job=null;
   try{
    if(rdState?.job?.kind==='verify'){
     const progress=await fetch('/api/redact/job',{cache:'no-store'});
     if(!progress.ok)throw Error('无法读取校验进度');
     const job=await progress.json();
     if(job.running && job.kind==='verify'){
      rdState.job=job;
      renderProgress();
      scheduleJobPoll();
      return;
     }
    }
    const r=await fetch('/api/redact/state',{cache:'no-store'});
    if(!r.ok)throw Error('无法读取任务状态');
    const prevRunning=Boolean(rdState?.job?.running);
    const prevKind=rdState?.job?.kind||'';
    rdState=await r.json();
    if(rdState.job?.running){
     renderProgress();
     if(prevKind!=='verify')renderTrees();
     if(prevKind==='nl')renderChatStream();
     scheduleJobPoll();
    }else{
     setBusy(false);
     rdRenderVer++;
     if(rdState.job?.error){
      toast('处理失败：'+rdState.job.error);
     }else if(prevRunning){
      if(prevKind==='batch'){
       toast(`脱敏完成：已在成果目录生成 ${rdState.batch?.done||0} 份脱敏文档（双击文件名可弹窗对比预览）`);
      }else if(prevKind==='run'){
       setCompareMode('split');
       toast('本文件脱敏完成，已刷新对比预览');
      }
     }
     renderAll(rdModalOpen);
    }
   }catch{
    if(rdState?.job?.running)scheduleJobPoll();
    else setBusy(false);
   }
  },rdState?.job?.kind==='verify'?1200:420);
 }

 function renderProgress(){
  const wrap=$('rdProgress');if(!wrap)return;
  const job=rdState?.job;
  if(!job||!job.running){wrap.hidden=true;return;}
  wrap.hidden=false;
  const pct=Math.max(2,Math.min(100,Number(job.percent||0)));
  $('rdProgPhase').textContent=job.phase||'正在处理…';
  $('rdProgPct').textContent=pct+'%';
  $('rdProgBar').style.width=pct+'%';
 }

 async function fetchState(){
  try{
   const r=await fetch('/api/redact/state',{cache:'no-store'});
   if(r.ok){
    rdState=await r.json();
    rdPage=Math.max(1,Math.min(rdState.page_count||1,rdPage));
    renderAll(rdModalOpen);
   }
  }catch{}
 }

 function renderAll(reloadModalImages=false){
  if(!rdState)return;
  const tasks=rdState.tasks||[], select=$('rdTaskSelect');
  select.replaceChildren(...(tasks.length?tasks.map(t=>new Option(t.name,t.id)):[new Option('暂无脱敏任务','')]));
  select.value=rdState.task_id||'';
  $('rdTaskCount').textContent=rdState.batch?`已生成 ${rdState.batch.done} / ${rdState.batch.total} 份`:'';
  const treeKey=[rdState.task_id,rdState.batch?.input_dir,rdState.batch?.single_file].join('|');
  if(treeKey!==rdTreeTask){
   rdTreeTask=treeKey;
   const dirs=(rdState.batch?.subdirs||[]).map(s=>s.replaceAll('\\','/'));
   rdCollapsedSrc=new Set(dirs);rdCollapsedDst=new Set(dirs);
  }
  const report=rdState.batch?.verification, panel=$('rdVerifyReport');
  panel.hidden=!report || (rdState.job?.running && rdState.job.kind==='verify');
  if(!panel.hidden){
   const scope=report.include_ocr?`含图面 OCR，未识别文字 ${report.ocr_unread} 页`:'未运行图面 OCR';
   $('rdVerifySummary').textContent=`上次校验（${report.finished}） · 已查 ${report.checked}/${report.total} 份 · 疑似残留 ${report.flagged} 份 · 少文字 ${report.sparse} 页 · 读取失败 ${report.errors} 份 · ${scope}`;
   $('rdVerifyRows').replaceChildren(...report.details.map(row=>{
    const li=document.createElement('li');
    const notes=[...(row.findings||[])];
    if(row.sparse_pages?.length)notes.push('少文字页：'+row.sparse_pages.join('、'));
    if(row.ocr_unread_pages?.length)notes.push('OCR 未识别文字：'+row.ocr_unread_pages.join('、'));
    if(row.error)notes.push('读取失败：'+row.error);
    li.textContent=row.path+' — '+notes.join('；');
    return li;
   }));
  }
  const llm=rdState.llm||{};
  const badge=$('rdLlmBadge'),dot=$('rdLlmDot'),dotTxt=$('rdLlmDotText');
  if(badge){
   if(!llm.installed){
    badge.className='rd-llm-tag';badge.textContent='本机规则 · 离线';
    if(dot)dot.className='rd-status-dot';if(dotTxt)dotTxt.textContent='本机规则';
   }else if(llm.state==='ready'){
    badge.className='rd-llm-tag ready';badge.textContent=`${llm.model} · 本机离线`;
    if(dot)dot.className='rd-status-dot';if(dotTxt)dotTxt.textContent='就绪';
   }else if(llm.state==='starting'){
    badge.className='rd-llm-tag ready';badge.textContent=`${llm.model} 启动中…`;
    if(dot)dot.className='rd-status-dot';if(dotTxt)dotTxt.textContent='启动中';
    scheduleLlmPoll();
   }else{
    badge.className='rd-llm-tag';badge.textContent=llm.enabled===false?'小模型已释放（本机规则）':`${llm.model} 待命`;
    if(dot)dot.className='rd-status-dot off';if(dotTxt)dotTxt.textContent='本机规则';
   }
  }

  renderProgress();
  renderTrees();
  updateChatScopeLabels();
  renderChatStream();

  // 更新预览弹窗状态（区分 PDF 页与 Excel 工作表）
  const isPdf=(rdState.format||'pdf')==='pdf';
  const unitWord=rdState.format==='excel'?'表':'页';
  if($('rdPageInfo'))$('rdPageInfo').textContent=rdState.page_count?`第 ${rdPage} / ${rdState.page_count} ${unitWord}`:`第 0 / 0 ${unitWord}`;
  if($('rdPrevPage'))$('rdPrevPage').disabled=rdPage<=1;
  if($('rdNextPage'))$('rdNextPage').disabled=!rdState.page_count||rdPage>=rdState.page_count;
  if($('rdItemBadge'))$('rdItemBadge').textContent=`(${(rdState.items||[]).filter(i=>i.enabled).length})`;
  ['rdZoomOut','rdZoomInfo','rdZoomIn','rdZoomFit','rdResToggle','rdDrawBtn'].forEach(id=>{const el=$(id);if(el)el.hidden=!isPdf;});
  if($('rdShowBoxes')?.parentElement)$('rdShowBoxes').parentElement.hidden=!isPdf;
  updatePageDeleteUi();

  const curEntry=((rdState?.batch?.files)||[]).find(x=>x.index===Number(rdState.selected_index||0));
  if(curEntry&&$('rdModalTitle')){
   $('rdModalTitle').textContent=curEntry.status==='done'?curEntry.dst_name:curEntry.src_name;
   $('rdModalFolder').textContent=curEntry.rel_dir?`所在文件夹：${curEntry.rel_dir}`:`所在文件夹：${rdState?.batch?.root_name||'根目录'}`;
   $('rdModalBadge').textContent=curEntry.status==='done'?'已脱敏 · 对比预览':'原件预览';
  }

  renderFilters();
  renderItems();

  if(rdState.job?.running){
   setBusy(true);
   scheduleJobPoll();
  }
  if(rdModalOpen){
   if(reloadModalImages&&!rdState.job?.running)loadPreviews();
   else renderOverlays();
  }
 }

 function renderFilters(){
  const box=$('rdFilters');if(!box)return;
  const items=rdState?.items||[];
  const counts={};
  for(const it of items)counts[it.category]=(counts[it.category]||0)+1;
  const chips=[`<button type="button" class="rd-chip ${rdCatFilter==='all'?'on':''}" data-cat="all">全部 (${items.length})</button>`];
  for(const c of Object.keys(counts)){
   const name=(rdState.categories&&rdState.categories[c])||c;
   chips.push(`<button type="button" class="rd-chip ${rdCatFilter===c?'on':''}" data-cat="${esc(c)}">${esc(name)} (${counts[c]})</button>`);
  }
  box.innerHTML=chips.join('');
  box.querySelectorAll('.rd-chip').forEach(b=>b.onclick=()=>{rdCatFilter=b.dataset.cat;renderFilters();renderItems();});
 }

 function renderItems(){
  const box=$('rdItems');if(!box)return;
  if(!rdState?.has_scan&&!(rdState?.items||[]).length){
   box.innerHTML=`<div class="rd-empty" style="padding:20px">尚未扫描本文件敏感项明细。<br><button type="button" class="rd-btn" id="rdQuickScanInDrawer" style="margin-top:8px">扫描本件敏感项</button></div>`;
   const qb=$('rdQuickScanInDrawer');if(qb)qb.onclick=scanCurrentFile;
   return;
  }
  box.replaceChildren();
  if(rdDrawerView==='clusters'){
   const clusters=(rdState?.clusters||[]).filter(c=>rdCatFilter==='all'||c.category===rdCatFilter);
   if(!clusters.length){box.innerHTML='<div class="rd-empty" style="padding:18px">当前筛选下没有敏感词簇。</div>';return;}
   for(const cl of clusters){
    const row=document.createElement('div');
    row.className='rd-item';
    const cb=document.createElement('input');cb.type='checkbox';
    cb.checked=cl.enabled_count>0;
    cb.indeterminate=cl.enabled_count>0&&cl.enabled_count<cl.count;
    cb.onclick=async e=>{
     e.stopPropagation();
     try{
      const res=await api('redact/items',{op:'toggle_cluster',key:cl.key,enabled:cb.checked});
      rdState=res.state;renderAll(rdState.format!=='pdf'&&rdModalOpen);
     }catch(err){toast(err.message);}
    };
    const main=document.createElement('div');main.className='rd-item-main';
    main.innerHTML=`<div class="rd-item-top"><span class="rd-item-tag">${esc(cl.category_name)}</span><span class="rd-item-title">${esc(cl.text)}</span><span class="rd-cluster-badge">×${cl.count}</span></div><div class="rd-item-detail">共涉及 ${cl.page_span} 页/表（点击跳至第 ${cl.first_page} 页）</div>`;
    row.onclick=()=>{
     if(cl.first_page&&cl.first_page!==rdPage){rdPage=cl.first_page;loadPreviews();}
    };
    row.append(cb,main);
    box.append(row);
   }
   return;
  }
  const all=rdState?.items||[];
  const list=all.filter(it=>(rdPageFilter==='all'||it.page===rdPage)&&(rdCatFilter==='all'||it.category===rdCatFilter));
  if(!list.length){box.innerHTML='<div class="rd-empty" style="padding:18px">当前筛选下没有敏感项。</div>';return;}
  for(const it of list){
   const row=document.createElement('div');
   row.className='rd-item'+(it.id===rdSelectedId?' selected':'');
   const cb=document.createElement('input');cb.type='checkbox';cb.checked=Boolean(it.enabled);
   cb.onclick=async e=>{
    e.stopPropagation();
    try{const res=await api('redact/items',{op:'toggle',id:it.id,enabled:cb.checked});rdState=res.state;renderAll(rdState.format!=='pdf'&&rdModalOpen);}
    catch(err){toast(err.message);}
   };
   const main=document.createElement('div');main.className='rd-item-main';
   main.innerHTML=`<div class="rd-item-top"><span class="rd-item-tag p">P${it.page}</span><span class="rd-item-tag">${esc(it.category_name||it.category)}</span><span class="rd-item-title">${esc(it.label)}</span></div><div class="rd-item-detail" title="${esc(it.detail||'')}">${esc(it.detail||'')}</div>`;
   row.onclick=()=>{
    const pageChanged=it.page!==rdPage;
    rdSelectedId=it.id;rdPage=it.page;
    if(pageChanged)loadPreviews();else renderOverlays();
    renderItems();
   };
   row.append(cb,main);
   if(it.source==='manual'||it.source==='nl'){
    const del=document.createElement('button');del.type='button';del.className='rd-item-del';del.textContent='×';del.title='删除此项';
    del.onclick=async e=>{
     e.stopPropagation();
     try{const res=await api('redact/items',{op:'delete',id:it.id});rdState=res.state;renderAll(rdState.format!=='pdf'&&rdModalOpen);}
     catch(err){toast(err.message);}
    };
    row.append(del);
   }
   box.append(row);
  }
 }

 function clearTimers(){
  for(const k of ['before','after']){if(rdPollTimers[k]){clearTimeout(rdPollTimers[k]);rdPollTimers[k]=null;}}
 }

 function loadPreviews(){
  clearTimers();
  if(!rdModalOpen||!rdState?.file)return;
  loadOnePreview('before');
  if(rdState.output)loadOnePreview('after');
  else{
   $('rdAfterStatus').textContent='尚未执行脱敏';
   $('rdAfterStage').innerHTML='<div class="rd-empty">尚未生成脱敏件，点击弹窗右上角 <b>“脱敏本件”</b> 或主界面 <b>“开始脱敏”</b> 后在此对比查看</div>';
  }
 }

 function highlightOfficeText(rawStr,activeTargets){
  let html=esc(rawStr||'');
  if(!rawStr||!activeTargets.length)return html;
  for(const tg of activeTargets){
   const eTg=esc(tg);
   if(eTg&&html.includes(eTg)){
    html=html.split(eTg).join(`<mark class="rd-hl-del">${eTg}</mark>`);
   }
  }
  return html;
 }

 function renderOfficeStage(stage,status,data,which){
  const isBefore=which==='before';
  const activeTargets=isBefore?[...new Set((rdState?.items||[])
   .filter(it=>it.enabled&&(it.page===rdPage||it.category==='metadata')&&it.snippet)
   .map(it=>String(it.snippet).trim())
   .filter(s=>s.length>=2))].sort((a,b)=>b.length-a.length):[];

  const propsEntries=Object.entries(data.properties||{});
  let metaHtml='';
  if(propsEntries.length){
   const kvHtml=propsEntries.map(([k,v])=>`<span><b>${esc(k)}</b>: ${isBefore?`<mark class="rd-hl-del">${esc(v)}</mark>`:esc(v)}</span>`).join(' · ');
   metaHtml=`<div class="rd-office-meta ${isBefore?'leak':''}"><strong>文档隐藏属性：</strong>${kvHtml}</div>`;
  }else if(!isBefore){
   metaHtml=`<div class="rd-office-meta clean">✓ 文档隐藏属性（作者/最后修改人/单位等）已彻底清零</div>`;
  }

  if(data.format==='excel'){
   status.textContent=`工作表 ${data.page}/${data.page_count}：${data.sheet_name}（共 ${data.total_rows} 行）`;
   const trs=(data.rows||[]).map(r=>{
    const tds=(r.cells||[]).map(c=>{
     const isFormula=String(c||'').startsWith('=');
     return `<td title="${isFormula?'公式完整保留':''}">${isFormula?esc(c):highlightOfficeText(c,activeTargets)}</td>`;
    }).join('');
    return `<tr><th>${r.row}</th>${tds}</tr>`;
   }).join('');
   stage.innerHTML=`<div class="rd-office-box">${metaHtml}<div class="rd-office-table-wrap"><table class="rd-office-table"><tbody>${trs||'<tr><td>空白工作表</td></tr>'}</tbody></table></div></div>`;
   return;
  }

  status.textContent=`第 ${data.page}/${data.page_count} 页 · Word 结构视图`;
  const zoneNames={header:'页眉',footer:'页脚',textbox:'文本框',table:'表格',body:'正文'};
  const blks=(data.blocks||[]).map(b=>{
   const zn=zoneNames[b.zone]||'正文';
   return `<div class="rd-docx-block ${esc(b.zone||'body')}"><span class="rd-docx-zone">${esc(zn)}</span>${highlightOfficeText(b.text,activeTargets)}</div>`;
  }).join('');
  stage.innerHTML=`<div class="rd-office-box">${metaHtml}${blks||'<div class="rd-empty">本页无文本段落</div>'}</div>`;
 }

 async function loadOnePreview(which){
  const stage=$(which==='before'?'rdBeforeStage':'rdAfterStage');
  const status=$(which==='before'?'rdBeforeStatus':'rdAfterStatus');
  const ver=rdRenderVer,page=rdPage,side=rdSide;
  status.textContent='载入中…';
  try{
   const url=`/api/redact/page?which=${which}&page=${page}&side=${side}&v=${ver}`;
   const resp=await fetch(url,{cache:'no-store'});
   if(!rdModalOpen||ver!==rdRenderVer||page!==rdPage)return;
   if(resp.status===202){
    const d=await resp.json();
    status.textContent=`正在本机渲染（${d.seconds||0}s）…`;
    stage.innerHTML=`<div class="rd-empty">正在本机渲染第 ${page} 页（${side===900?'标准':'高清'}）…</div>`;
    rdPollTimers[which]=setTimeout(()=>loadOnePreview(which),800);
    return;
   }
   if(!resp.ok){
    const d=await resp.json().catch(()=>({error:'渲染失败'}));
    status.textContent='载入失败';
    stage.innerHTML=`<div class="rd-empty">${esc(d.error||'载入失败')}</div>`;
    return;
   }
   const ctype=(resp.headers.get('content-type')||'').toLowerCase();
   if(ctype.includes('application/json')){
    const data=await resp.json();
    if(data.deleted_page){
     status.textContent=data.applied?`第 ${page} 页已从成果 PDF 删除`:`第 ${page} 页已标记待删（点击“脱敏本件”生效）`;
     stage.innerHTML=`<div class="rd-del-placeholder">
      <div class="rd-del-ph-icon">🗑</div>
      <div class="rd-del-ph-title">${data.applied?`第 ${page} 页已从脱敏后 PDF 中移除`:`第 ${page} 页已标记为待删除`}</div>
      <div class="rd-del-ph-sub">${data.applied?'该页不会出现在脱敏成果文件中，其余页面已自动前移对齐预览。':'点击“立即应用删页”或右上角“脱敏本件”后，该页将从成果 PDF 中物理删除。'}</div>
      <div class="rd-del-ph-actions">
       ${data.applied?'':`<button type="button" class="rd-btn primary" id="rdPhApplyBtn">立即应用删页</button>`}
       <button type="button" class="rd-btn" id="rdPhRestoreBtn">恢复第 ${page} 页</button>
      </div>
     </div>`;
     const ab=$('rdPhApplyBtn');if(ab)ab.onclick=runCurrentSingleFile;
     const rb=$('rdPhRestoreBtn');if(rb)rb.onclick=()=>toggleDeletePage(page);
     return;
    }
    renderOfficeStage(stage,status,data,which);
    return;
   }
   const blob=await resp.blob();
   const objUrl=URL.createObjectURL(blob);
   if(which==='before'){if(rdBeforeUrl)URL.revokeObjectURL(rdBeforeUrl);rdBeforeUrl=objUrl;}
   else{if(rdAfterUrl)URL.revokeObjectURL(rdAfterUrl);rdAfterUrl=objUrl;}
   status.textContent=`第 ${page} 页 · ${side===900?'标准':'高清'}`;
   if(which==='before'){
    stage.innerHTML=`<div class="rd-canvas-box" id="rdBeforeBox"><img src="${objUrl}" alt="脱敏前原件"><div class="rd-overlays" id="rdOverlays"></div></div>`;
    applyZoom();
    attachDrawHandler();
    attachPanHandler($('rdBeforeStage'),$('rdBeforeBox'));
    renderOverlays();
   }else{
    stage.innerHTML=`<div class="rd-canvas-box" id="rdAfterBox"><img src="${objUrl}" alt="脱敏后成果"></div>`;
    applyZoom();
    attachPanHandler($('rdAfterStage'),$('rdAfterBox'));
   }
  }catch(e){
   status.textContent='加载失败';
   stage.innerHTML=`<div class="rd-empty">${esc(e.message)}</div>`;
  }
 }

 function setZoom(next,anchorStage,clientX,clientY){
  const prev=rdZoom;
  rdZoom=Math.max(0.5,Math.min(5,Math.round(next*100)/100));
  if($('rdZoomInfo'))$('rdZoomInfo').textContent=Math.round(rdZoom*100)+'%';
  let rx=0.5,ry=0.5;
  if(anchorStage&&clientX!=null){
   const rect=anchorStage.getBoundingClientRect();
   rx=(anchorStage.scrollLeft+clientX-rect.left)/Math.max(1,anchorStage.scrollWidth);
   ry=(anchorStage.scrollTop+clientY-rect.top)/Math.max(1,anchorStage.scrollHeight);
  }
  applyZoom();
  if(anchorStage&&clientX!=null){
   const rect=anchorStage.getBoundingClientRect();
   anchorStage.scrollLeft=Math.max(0,rx*anchorStage.scrollWidth-(clientX-rect.left));
   anchorStage.scrollTop=Math.max(0,ry*anchorStage.scrollHeight-(clientY-rect.top));
  }
  if(rdZoom>=1.6&&prev<1.6&&rdSide===900&&rdState?.file){
   rdSide=2200;$('rdResToggle').textContent='清晰度：高清';loadPreviews();
  }
 }

 function applyZoom(){
  if(!rdModalOpen)return;
  if($('rdZoomInfo'))$('rdZoomInfo').textContent=Math.round(rdZoom*100)+'%';
  for(const [stageId,boxId] of [['rdBeforeStage','rdBeforeBox'],['rdAfterStage','rdAfterBox']]){
   const stage=$(stageId),box=$(boxId);if(!stage||!box)continue;
   const baseW=Math.max(260,stage.clientWidth-28);
   box.style.width=Math.round(baseW*rdZoom)+'px';
   box.classList.toggle('pannable',rdZoom>1&&!(boxId==='rdBeforeBox'&&rdDrawMode));
  }
 }
 window.addEventListener('resize',()=>{if(view==='redact'&&rdModalOpen)applyZoom();});

 function bindStageZoomAndSync(stage,other){
  if(!stage)return;
  stage.addEventListener('wheel',e=>{
   if(!rdModalOpen||!rdState?.file)return;
   e.preventDefault();
   const factor=e.deltaY<0?1.18:1/1.18;
   setZoom(rdZoom*factor,stage,e.clientX,e.clientY);
  },{passive:false});
  stage.addEventListener('scroll',()=>{
   if(rdSyncingScroll||!other||other.closest('.rd-pane')?.hidden)return;
   rdSyncingScroll=true;
   other.scrollLeft=stage.scrollLeft;
   other.scrollTop=stage.scrollTop;
   requestAnimationFrame(()=>{rdSyncingScroll=false;});
  });
 }

 function attachPanHandler(stage,box){
  if(!stage||!box)return;
  let pan=null;
  box.addEventListener('mousedown',e=>{
   if(e.button!==0||(box.id==='rdBeforeBox'&&rdDrawMode)||rdZoom<=1)return;
   pan={x:e.clientX,y:e.clientY,sl:stage.scrollLeft,st:stage.scrollTop};
   box.classList.add('panning');
  });
  window.addEventListener('mousemove',e=>{
   if(!pan)return;
   stage.scrollLeft=pan.sl-(e.clientX-pan.x);
   stage.scrollTop=pan.st-(e.clientY-pan.y);
  });
  window.addEventListener('mouseup',()=>{
   if(!pan)return;
   pan=null;box.classList.remove('panning');
  });
 }

 function renderOverlays(){
  const box=$('rdBeforeBox'),ov=$('rdOverlays');
  if(!box||!ov)return;
  box.classList.toggle('drawing',rdDrawMode);
  box.classList.toggle('pannable',rdZoom>1&&!rdDrawMode);
  ov.replaceChildren();
  if(!rdShowBoxes||!rdState)return;
  const pageItems=(rdState.items||[]).filter(it=>it.page===rdPage&&it.kind!=='annot'&&it.kind!=='office');
  for(const it of pageItems){
   if(Array.isArray(it.sub_boxes)&&it.sub_boxes.length){
    it.sub_boxes.forEach((sb,sIdx)=>{
     const [u0,v0,u1,v1]=sb;
     const el=document.createElement('div');
     el.className='rd-box wm'+(it.enabled?'':' disabled')+(it.id===rdSelectedId?' active':'');
     el.style.left=(u0*100)+'%';el.style.top=(v0*100)+'%';
     el.style.width=Math.max(0.5,(u1-u0)*100)+'%';el.style.height=Math.max(0.5,(v1-v0)*100)+'%';
     if(sIdx===0)el.innerHTML=`<span>${esc(it.label)}</span>`;
     el.onclick=e=>{e.stopPropagation();if(rdDrawMode)return;rdSelectedId=it.id;renderItems();renderOverlays();};
     ov.append(el);
    });
    continue;
   }
   const [u0,v0,u1,v1]=it.box||[0,0,0,0];
   const el=document.createElement('div');
   el.className='rd-box'+(it.enabled?'':' disabled')+(it.id===rdSelectedId?' active':'');
   el.style.left=(u0*100)+'%';el.style.top=(v0*100)+'%';
   el.style.width=Math.max(0.5,(u1-u0)*100)+'%';el.style.height=Math.max(0.5,(v1-v0)*100)+'%';
   el.innerHTML=`<span>${esc(it.label)}</span>`;
   el.onclick=e=>{e.stopPropagation();if(rdDrawMode)return;rdSelectedId=it.id;renderItems();renderOverlays();};
   ov.append(el);
  }
 }

 function attachDrawHandler(){
  const box=$('rdBeforeBox');if(!box)return;
  let start=null,dragEl=null;
  box.onmousedown=e=>{
   if(!rdDrawMode||e.button!==0)return;
   const rect=box.getBoundingClientRect();
   start={x:(e.clientX-rect.left)/rect.width,y:(e.clientY-rect.top)/rect.height,rect};
   dragEl=document.createElement('div');dragEl.className='rd-drag';box.append(dragEl);
  };
  box.onmousemove=e=>{
   if(!start||!dragEl)return;
   const x=Math.max(0,Math.min(1,(e.clientX-start.rect.left)/start.rect.width));
   const y=Math.max(0,Math.min(1,(e.clientY-start.rect.top)/start.rect.height));
   dragEl.style.left=(Math.min(start.x,x)*100)+'%';dragEl.style.top=(Math.min(start.y,y)*100)+'%';
   dragEl.style.width=(Math.abs(x-start.x)*100)+'%';dragEl.style.height=(Math.abs(y-start.y)*100)+'%';
  };
  const finish=async e=>{
   if(!start||!dragEl)return;
   const x=Math.max(0,Math.min(1,(e.clientX-start.rect.left)/start.rect.width));
   const y=Math.max(0,Math.min(1,(e.clientY-start.rect.top)/start.rect.height));
   const u0=Math.min(start.x,x),v0=Math.min(start.y,y),u1=Math.max(start.x,x),v1=Math.max(start.y,y);
   dragEl.remove();dragEl=null;start=null;
   if(u1-u0<0.008||v1-v0<0.008)return;
   try{
    const res=await api('redact/items',{op:'add_box',page:rdPage,box:[u0,v0,u1,v1]});
    rdState=res.state;renderAll(false);toast('已添加手动框选区域，点击“脱敏本件”立即生效');
   }catch(err){toast(err.message);}
  };
  box.onmouseup=finish;
  box.onmouseleave=e=>{if(start)finish(e);};
 }

 function scheduleLlmPoll(){
  if(rdPollTimers.llm)return;
  rdPollTimers.llm=setTimeout(async()=>{
   rdPollTimers.llm=null;
   if(view!=='redact')return;
   try{
    const r=await fetch('/api/redact/state',{cache:'no-store'});
    if(r.ok){
     const s=await r.json();
     if(rdState)rdState.llm=s.llm;else rdState=s;
     renderAll(false);
    }
   }catch{}
  },1200);
 }

 // 接入平台视图切换
 const prevSwitchView=switchView;
 switchView=function(v){
  prevSwitchView(v);
  if(v==='redact'){
   $('viewTitle').textContent='本地脱敏工具';
   $('canvasTitle').textContent='本地全格式脱敏工作台';
   ensureMounted();
   togglePanel(true);
   fetchState();
  }
 };
 const prevRenderCanvas=renderCanvas;
 renderCanvas=function(){
  const on=view==='redact';
  document.body.classList.toggle('redact-view',on);
  const el=$('redactView');if(el)el.hidden=!on;
  if(on){
   ['quantityView','drawingView','databaseView','knowledgeView','earthworkView'].forEach(id=>{const n=$(id);if(n)n.hidden=true;});
   ensureMounted();
   return;
  }
  prevRenderCanvas();
 };
})();
