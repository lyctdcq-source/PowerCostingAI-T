// 物资价格数据库里的“定额基准库”：定额入库技能解析出的草稿（预览、与现用数据的差异、需核对条目）和已入库的版本。
// 典型材料价格与损耗率供价格评审的规则复核使用；同版本同类别以最后启用的为准，停用后回到内置数据。
function quotaDraftHTML(d){
 const head=d.kind==='materials'?'<tr><th>编码</th><th>名称规格</th><th>单位</th><th>基准价</th><th>类别</th></tr>':'<tr><th>定额册</th><th>材料类别</th><th>匹配关键词</th><th>损耗率</th></tr>';
 const rows=d.preview.map(r=>d.kind==='materials'?`<tr><td>${esc(r[0]||'—')}</td><td>${esc(r[1])}</td><td>${esc(r[2])}</td><td>${esc(r[3])}</td><td>${esc(r[4]||'')}</td></tr>`
  :`<tr><td>${esc(r[0])}</td><td>${esc(r[1])}</td><td>${esc(r[2])}</td><td>${r[3][0]===r[3][1]?esc(r[3][0])+'%':esc(r[3][0])+'%～'+esc(r[3][1])+'%'}</td></tr>`).join('');
 const diff=d.diff||{};
 return `<div class="quota-draft"><p><b>待入库草稿</b>：${esc(d.file)} · ${esc(d.edition)} 版${esc(d.kind_name)} ${d.count} 条 · 与现用数据（${diff.current??0} 条）相比新增 ${diff.added??0}、变化 ${diff.changed??0}、本表没有 ${diff.missing??0}</p>
 ${d.warning_total?`<ul class="edit-notes">${d.warnings.map(w=>`<li>${esc(w)}</li>`).join('')}${d.warning_total>d.warnings.length?`<li>另有 ${d.warning_total-d.warnings.length} 处</li>`:''}</ul>`:''}
 <div class="table-scroll"><table>${head}${rows}</table></div><small class="muted">预览前 ${d.preview.length} 条</small>
 <div class="action-bar"><button class="button" onclick="quotaAct('discard')">放弃草稿</button><button class="primary" onclick="quotaAct('publish')">确认入库</button></div></div>`;
}
function quotaHTML(){
 const list=state?.quota||[],draft=state?.quota_draft;
 return `<div class="card" id="quotaSection" style="margin-top:20px"><h3>定额基准库 <small>典型材料价格、损耗率 · 价格评审规则复核使用</small></h3>
 <p class="hint">内置 2025 版典型材料价格与第三、四、五册损耗率表。导入的表按定额版本保存，启用后替换同版本同类别的数据；在对话里说“定额入库”即可导入 Excel / CSV 表格。</p>
 ${draft?quotaDraftHTML(draft):''}
 <table><tr><th>版本</th><th>类别</th><th>出处</th><th>条数</th><th>入库时间</th><th></th></tr>${list.slice().reverse().map(v=>`<tr><td>${esc(v.edition)} 版 · v${v.id}</td><td>${esc(v.kind_name)}</td><td>${esc(v.source)}<br><span class="muted">${esc(v.file)}</span></td><td>${v.count}</td><td>${esc(v.time)}</td><td>${v.active?`<button class="button" onclick="quotaAct('deactivate',${v.id})">停用</button>`:'<span class="muted">未启用</span>'}</td></tr>`).join('')||'<tr><td colspan="6" class="muted">尚未导入，规则复核使用内置数据</td></tr>'}</table></div>`;
}
async function quotaAct(op,id){
 if(op==='publish'&&!confirm('确认把这份定额表入库？价格评审的规则复核从下次执行起使用它，可随时停用。'))return;
 if(await action('quota/'+op,id?{id}:{}))renderCanvas();
}
const quotaRenderDatabase=renderDatabase;
renderDatabase=function(){quotaRenderDatabase();$('databaseView').insertAdjacentHTML('beforeend',quotaHTML());};
