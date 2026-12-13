// Skill Studio catalog and detail share a selection, including links from the drawing workspace.
const studioCategories={pipeline:'流程技能',rule:'规则技能',custom:'自定义技能',tizi_ext:'提资扩展'};
const studioCompact=matchMedia('(max-width: 760px)');
let studioCategory='pipeline',studioPane=null,studioSession=0,studioSelection=0;
let studioCatalogStatus={},studioCustomItems=[];

function studioCatalogItems(category){
 if(category==='tizi_ext')return tiziExtNavItems();
 if(category==='custom')return studioCustomItems.map(s=>({...s,meta:`${s.id} · v${s.version}`,badge:s.enabled?'已启用':'未启用'}));
 return platformItems[category].map(s=>({...s,
  meta:category==='pipeline'?`${s.id} · ${s.lines} 行`:s.id,
  badge:category==='pipeline'?[s.modified?'已修改':'',s.template_updated?'内置有更新':''].filter(Boolean).join(' · '):(s.versions.length?`${s.versions.length} 次修改`:''),
 }));
}

function renderStudioCatalog(){
 const catalog=$('studioCatalog'),focused=catalog.contains(document.activeElement)?document.activeElement.dataset.skillId:null;
 const selected=studioPane==='platform'?platformSkill?.id:studioPane==='custom'&&studioSkill?.version?studioSkill.id:tiziExtSection;
 const query=$('studioSearch').value.trim().toLowerCase();
 const items=studioCatalogItems(studioCategory).filter(s=>!query||[s.name,s.id,s.stage,s.meta,s.description].some(x=>x?.toLowerCase().includes(query)));
 for(const button of $('studioCategories').querySelectorAll('button')){
  const category=button.dataset.category;
  button.setAttribute('aria-pressed',String(category===studioCategory));
  button.querySelector('.studio-count').textContent=studioCatalogStatus[category]==='ready'||category==='tizi_ext'?studioCatalogItems(category).length:'';
 }
 $('studioCatalogTitle').textContent=studioCategories[studioCategory]+'目录';
 const row=s=>`<button type="button" class="skill-list-item" data-skill-id="${esc(s.id)}" ${s.id===selected?'aria-current="true"':''}>
  <span class="studio-item-text"><strong>${esc(s.name)}</strong><small>${esc(s.meta)}</small></span>
  ${s.badge?`<span class="studio-item-badge">${esc(s.badge)}</span>`:''}</button>`;
 const status=studioCategory==='tizi_ext'?'ready':studioCatalogStatus[studioCategory];
 if(items.length){
  catalog.innerHTML=studioCategory==='pipeline'?[...new Set(items.map(s=>s.stage))].map(stage=>
   `<h4 class="studio-stage">${esc(stage)}</h4>${items.filter(s=>s.stage===stage).map(row).join('')}`).join(''):items.map(row).join('');
 }else if(status==='error'){
  catalog.innerHTML='<p class="studio-list-message">目录加载失败<button type="button" class="button" data-retry-catalog>重新加载</button></p>';
 }else{
  const message=status!=='ready'?'正在加载…':query?'没有匹配的技能':studioCategory==='custom'?'暂无自定义技能':'暂无可用技能';
  catalog.innerHTML=`<p class="studio-list-message" role="status">${message}</p>`;
 }
 if(focused)[...catalog.querySelectorAll('[data-skill-id]')].find(b=>b.dataset.skillId===focused)?.focus({preventScroll:true});
}

function renderStudioBlank(){
 const status=studioCatalogStatus[studioCategory],custom=studioCategory==='custom',failed=status==='error';
 const ready=status==='ready',empty=ready&&!studioCatalogItems(studioCategory).length;
 $('studioBlankTitle').textContent=failed?'技能目录加载失败':empty&&custom?'还没有自定义技能':empty?'暂无可用技能':ready?'选择一项查看详情':'正在加载技能目录';
 $('studioBlankHint').textContent=failed?'可以重新加载当前目录，或切换到其他分类。':empty&&custom?'新建一个技能，或导入已有的 .skill.json 技能包。':'';
 $('studioBlankActions').hidden=!(failed||empty&&custom);
 $('studioBlankRetry').hidden=!failed;
 $('studioBlankNew').hidden=$('studioBlankImport').hidden=!(empty&&custom);
}

function showStudioPane(which){
 studioPane=which;
 studioSelection++;
 $('platformPane').hidden=which!=='platform';
 $('customPane').hidden=which!=='custom';
 $('tiziExtPane').hidden=which!=='tizi_ext';
 $('studioBlank').hidden=Boolean(which);
 if(!which)renderStudioBlank();
 renderStudioCatalog();
}

function setStudioCategory(category){
 if(studioCategory!==category){
  studioCategory=category;
  $('studioSearch').value='';
  $('studioCatalog').scrollTop=0;
 }
}

function revealStudioDetail(moveFocus=false){
 $('skillStudio').classList.add('studio-show-detail');
 $('studioDetail').scrollTop=0;
 if(moveFocus&&studioCompact.matches)$('studioDetail').focus({preventScroll:true});
}

function showStudioList(){
 $('skillStudio').classList.remove('studio-show-detail');
 const current=$('studioCatalog').querySelector('[aria-current="true"]');
 (current||$('studioSearch')).focus();
}

function clearStudioSelection(){
 $('studioDetail').scrollTop=0;
 platformSkill=studioSkill=tiziExtSection=null;
 platformDirty=studioDirty=false;
 $('skillJobStatus').textContent='';
 showStudioPane(null);
}

function selectStudioDefault(){
 if(studioBusy||studioPane||studioCatalogStatus[studioCategory]!=='ready')return;
 const first=studioCatalogItems(studioCategory)[0];
 if(!first)return;
 if(studioCategory==='custom')selectCustomSkill(first.id,false);
 else showPlatformSkill(studioCategory,first.id);
}

async function loadStudioCategory(category){
 const session=studioSession;
 if(category===studioCategory&&studioCatalogStatus[category]==='error')$('skillJobStatus').textContent='';
 studioCatalogStatus[category]='loading';
 if(category===studioCategory&&!studioPane)renderStudioBlank();
 renderStudioCatalog();
 try{
  if(category==='custom')await listCustomSkills(session);
  else await listPlatformSkills(category,session);
  if(session!==studioSession)return;
 }catch(e){
  if(session!==studioSession)return;
  studioCatalogStatus[category]='error';
  if(category===studioCategory)studioToast(e.message);
 }
 renderStudioCatalog();
 if(category===studioCategory&&!studioPane){renderStudioBlank();selectStudioDefault();}
}

function switchStudioCategory(category){
 if(studioBusy||category===studioCategory)return;
 if((studioDirty||platformDirty)&&!confirm('放弃当前未保存的修改？'))return;
 setStudioCategory(category);
 $('skillStudio').classList.remove('studio-show-detail');
 clearStudioSelection();
 if(category==='tizi_ext')selectTiziExtSection('engines',false);
 else selectStudioDefault();
}

async function openSkillStudio(initialPane=null,initialSection='engines'){
 const dialog=$('skillStudio');
 if(dialog.open){
  if(initialPane==='tizi_ext')selectTiziExtSection(initialSection);
  return;
 }
 studioSession++;
 studioCatalogStatus={};
 studioCustomItems=[];
 platformItems={pipeline:[],rule:[]};
 setStudioCategory(initialPane==='tizi_ext'?'tizi_ext':'pipeline');
 $('studioSearch').value='';
 $('studioCatalog').scrollTop=0;
 dialog.classList.remove('studio-show-detail');
 clearStudioSelection();
 dialog.showModal();
 if(initialPane==='tizi_ext')selectTiziExtSection(initialSection);
 const tasks=['pipeline','rule','custom'].map(loadStudioCategory);
 await Promise.all([...tasks,loadTiziExtState()]);
}

function closeSkillStudio(){
 if(studioBusy)return studioToast('操作进行中，请等待结果');
 if((studioDirty||platformDirty)&&!confirm('关闭并放弃未保存的修改？'))return;
 studioSession++;
 $('skillStudio').close();
 clearStudioSelection();
}

function studioToast(message){
 if($('skillStudio').open)$('skillJobStatus').textContent=message;
 else toast(message);
}

$('studioCategories').addEventListener('click',e=>{
 const button=e.target.closest('[data-category]');
 if(button)switchStudioCategory(button.dataset.category);
});
$('studioCatalog').addEventListener('click',e=>{
 const button=e.target.closest('button');
 if(!button)return;
 if(button.hasAttribute('data-retry-catalog')){loadStudioCategory(studioCategory);return;}
 const id=button.dataset.skillId;
 if(studioCategory==='custom')selectCustomSkill(id);
 else if(studioCategory==='tizi_ext')selectTiziExtSection(id);
 else selectPlatformSkill(studioCategory,id);
});
$('studioSearch').addEventListener('input',renderStudioCatalog);
$('studioBack').addEventListener('click',showStudioList);
$('studioBlankRetry').addEventListener('click',()=>loadStudioCategory(studioCategory));
$('skillStudio').addEventListener('cancel',e=>{e.preventDefault();closeSkillStudio();});

// User skill studio: edits remain local drafts until explicitly saved.
let studioSkill=null,studioDirty=false,studioBusy=false;
const skillTemplate={id:'my_skill',name:'我的技能',description:'处理输入数据并返回结果',instructions:'',code:'def run(data):\n    return {"count": len(data.get("items", []))}\n',tests:[{input:{items:[1,2]},expected:{count:2}}]};
async function skillApi(op,data={}){return (await api('custom-skills/'+op,data)).result;}
function skillDraft(){return {id:$('skillId').value.trim(),name:$('skillName').value.trim(),description:$('skillDescription').value,instructions:$('skillInstructions').value,code:$('skillCode').value,tests:JSON.parse($('skillTests').value||'[]')};}
function setSkillEditor(item){
 const changed=studioPane!=='custom'||studioSkill?.id!==item.id;
 setStudioCategory('custom');
 platformSkill=tiziExtSection=null;
 platformDirty=studioDirty=false;
 studioSkill=item;
 showStudioPane('custom');
 for(const [id,key] of [['skillId','id'],['skillName','name'],['skillDescription','description'],['skillInstructions','instructions'],['skillCode','code']])$(id).value=item[key]||'';
 $('skillId').readOnly=Boolean(item.version);
 $('skillTests').value=JSON.stringify(item.tests||[],null,2);
 $('customTitle').textContent=item.version?item.name:'新建自定义技能';
 $('skillMeta').textContent=item.version?`v${item.version} · ${item.enabled?'已启用':'未启用'} · ${item.tested?'测试通过':'待测试'}`:'未保存的草稿';
 $('skillOutput').textContent=item.tested?'技能测试已通过，可输入 JSON 试运行。':'保存后运行样例测试，通过后即可启用。';
 $('skillToggle').textContent=item.enabled?'停用':'启用';
 $('skillHistory').innerHTML='<option value="">选择历史版本…</option>'+(item.history||[]).slice().reverse().map(h=>`<option value="${h.version}">v${h.version} · ${esc(h.updated)}</option>`).join('');
 if(changed){
  for(const id of ['customDraftBox','customTests','customVersions'])$(id).open=false;
  $('customRun').open=true;
 }
}
async function listCustomSkills(session=studioSession){
 const items=await skillApi('list');
 if(session!==studioSession)return;
 studioCustomItems=items;
 studioCatalogStatus.custom='ready';
 renderStudioCatalog();
}
async function selectCustomSkill(id,explicit=true){
 if(studioBusy)return;
 if(studioSkill?.version&&studioSkill.id===id){if(explicit)revealStudioDetail(true);return;}
 if((studioDirty||platformDirty)&&!confirm('放弃当前未保存的修改？'))return;
 const selection=++studioSelection;
 try{
  const item=await skillApi('get',{id});
  if(selection!==studioSelection||studioBusy)return;
  setSkillEditor(item);
  if(explicit)revealStudioDetail(true);
 }catch(e){if(selection===studioSelection)studioToast(e.message);}
}
function newCustomSkill(){
 if(studioBusy)return;
 if((studioDirty||platformDirty)&&!confirm('放弃当前未保存的修改？'))return;
 $('skillJobStatus').textContent='';
 setSkillEditor({...skillTemplate});
 revealStudioDetail(true);
 $('skillName').focus({preventScroll:true});
}
async function skillJob(fn){
 if(studioBusy)return;
 const dialog=$('skillStudio'),status=$('skillJobStatus');
 const controls=[...dialog.querySelectorAll('button:enabled,input:enabled,textarea:enabled,select:enabled')];
 const focused=document.activeElement;
 studioBusy=true;
 controls.forEach(e=>e.disabled=true);
 dialog.classList.add('busy');
 status.textContent='正在处理…';
 try{
  await fn();
  if(status.textContent==='正在处理…')status.textContent='操作完成';
 }catch(e){studioToast(e.message);}
 finally{
  studioBusy=false;
  controls.forEach(e=>e.disabled=false);
  dialog.classList.remove('busy');
  if(dialog.contains(focused)&&document.activeElement===document.body)focused.focus({preventScroll:true});
 }
}
function requireSaved(){if(!studioSkill?.version||studioDirty)throw Error('请先保存当前草稿');return studioSkill.id;}
async function saveCustomSkill(){return skillJob(async()=>{const item=await skillApi('save',{skill:skillDraft(),base_version:studioSkill?.version||null});setSkillEditor(item);await listCustomSkills();studioToast('技能已保存为新版本，需重新测试后启用');});}
async function testCustomSkill(){return skillJob(async()=>{const id=requireSaved();const results=await skillApi('test',{id});const item=await skillApi('get',{id});setSkillEditor(item);$('skillOutput').textContent=JSON.stringify(results,null,2);$('customRun').open=true;await listCustomSkills();});}
async function toggleCustomSkill(){return skillJob(async()=>{setSkillEditor(await skillApi('toggle',{id:requireSaved(),enabled:!studioSkill.enabled}));await listCustomSkills();});}
async function generateCustomSkill(){return skillJob(async()=>{const instruction=$('skillInstructions').value.trim();if(!instruction)throw Error('请填写技能开发要求');const old=studioSkill;const draft=skillDraft();const result=await skillApi('generate',{instruction,draft});if(old?.version){result.id=old.id;result.version=old.version;result.history=old.history;}setSkillEditor(result);studioDirty=true;$('skillMeta').textContent='AI草稿待检查、保存和测试';$('skillOutput').textContent='已生成技能代码和测试样例。请检查后保存，不会自动启用。';$('customTests').open=true;studioToast('已生成代码与测试样例，请检查后保存');});}
function downloadSkill(name,data){const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),10000);}
async function exportCustomSkill(){return skillJob(async()=>{const id=requireSaved();downloadSkill(id+'.skill.json',await skillApi('export',{id}));});}
function importCustomSkill(){if(studioBusy)return;$('skillImport').value='';$('skillImport').click();}
$('skillImport').addEventListener('change',async e=>{const file=e.target.files[0];if(!file)return;if(file.size>200000)return studioToast('技能包上限200KB');if((studioDirty||platformDirty)&&!confirm('放弃当前未保存的草稿并导入？'))return;await skillJob(async()=>{setSkillEditor(await skillApi('import',{package:JSON.parse(await file.text())}));revealStudioDetail(true);await listCustomSkills();$('skillOutput').textContent='技能已导入，默认停用。请检查代码并运行测试后启用。';});});
async function rollbackCustomSkill(){return skillJob(async()=>{const id=requireSaved(),version=Number($('skillHistory').value);if(!version)throw Error('请选择历史版本');setSkillEditor(await skillApi('rollback',{id,version}));await listCustomSkills();});}
async function runCustomSkill(){return skillJob(async()=>{$('skillOutput').textContent=JSON.stringify(await skillApi('run',{id:requireSaved(),input:JSON.parse($('skillInput').value||'{}')}),null,2);});}
function useSkillInChat(){try{const id=requireSaved();if(!studioSkill.enabled)throw Error('请先测试并启用技能');const input=JSON.parse($('skillInput').value||'{}');closeSkillStudio();$('chatInput').value='/技能 '+id+' '+JSON.stringify(input);$('chatInput').focus();}catch(e){studioToast(e.message)}}
$('skillEditor').addEventListener('input',()=>{studioDirty=true;$('skillMeta').textContent='草稿有未保存修改';});
async function startVoiceInput(){
 const input=$('chatInput');input.focus();
 if(!window.pywebview?.api?.voice_input){toast('请在Windows桌面客户端使用语音输入，也可在输入框按 Win+H。');return;}
 $('voiceInput').disabled=true;
 try{const r=await window.pywebview.api.voice_input();if(r.error)throw Error(r.error);toast('请在Windows听写面板开始或停止录音。文字会进入输入框，检查后再发送。');}catch(e){toast(e.message||'无法打开系统听写，请按 Win+H 并检查麦克风设置。');}finally{$('voiceInput').disabled=false;}
}

// Platform skills: pipeline skills (the code the cleaning/matching/review steps actually run) and rule skills.
let platformSkill=null,platformDirty=false,platformItems={pipeline:[],rule:[]};
async function listPlatformSkills(kind,session=studioSession){
 const {result}=await api(kind==='pipeline'?'pipeline-skills/list':'rule-skills/list');
 if(session!==studioSession)return;
 platformItems[kind]=result;
 studioCatalogStatus[kind]='ready';
 renderStudioCatalog();
}
function selectPlatformSkill(kind,id){
 if(studioBusy)return;
 if(platformSkill?.kind===kind&&platformSkill.id===id){revealStudioDetail(true);return;}
 if((platformDirty||studioDirty)&&!confirm('放弃当前未保存的修改？'))return;
 $('skillJobStatus').textContent='';
 showPlatformSkill(kind,id);
 revealStudioDetail(true);
}
function showPlatformSkill(kind,id){
 const s=platformItems[kind].find(x=>x.id===id);if(!s)return;
 const changed=platformSkill?.kind!==kind||platformSkill.id!==id;
 platformSkill={kind,...s};platformDirty=false;studioDirty=false;studioSkill=tiziExtSection=null;
 setStudioCategory(kind);showStudioPane('platform');
 if(changed)for(const disclosure of ['platformDraftBox','platformVersions','platformNotes'])$(disclosure).open=false;
 $('platformInstruction').value='';
 $('platformFile').textContent=s.id+'.py';
 $('platformCode').scrollTop=$('platformCode').scrollLeft=0;
 const pipeline=kind==='pipeline';
 $('platformTitle').textContent=s.name;$('platformBadge').textContent=pipeline?'流程技能 / '+s.stage:'规则技能';
 let description=pipeline?(s.description||''):(s.effect||'');
 if(pipeline&&description.startsWith(s.name+'：'))description=description.slice(s.name.length+1);
 $('platformDescription').textContent=description.replace(/，$/,'…');
 $('platformInterface').textContent=`${s.id}.py · 接口函数：`+Object.entries(s.functions).map(([f,n])=>`${f}(${n}个参数)`).join('，')+(s.path?' · '+s.path:'');
 $('platformCode').value=s.code;$('platformDraftBox').hidden=!pipeline;$('platformReset').hidden=!pipeline;$('platformCheck').hidden=!pipeline;
 $('platformMeta').textContent=pipeline?(s.modified?'当前为已修改版本':'当前为内置版本'):'修改后自动执行契约测试';
 $('platformHistory').innerHTML='<option value="">选择历史修改…</option>'+s.versions.map(v=>`<option value="${v.id}">${esc(v.time)} · ${esc(v.summary)}</option>`).join('');
 $('platformDiff').textContent=s.last_diff||'尚无修改记录';$('platformOutput').textContent='';
 $('platformHint').textContent=pipeline?'流程技能可导入 re、math、json 等纯计算模块；文件、网络、模型调用只能通过 ctx 使用。保存前检查语法与接口，并用内置样例把清洗、匹配、评审、导出整条流程跑通；保存后受影响的结果自动失效，需重新执行。这是代码审查约束，不是操作系统级沙箱，请只保存经过审查的代码。':'规则技能是纯函数：不能导入模块、访问文件或网络；保存前执行契约测试。也可在对话中用自然语言要求修改。';
}
function platformResult(lines){$('platformOutput').textContent=lines.filter(Boolean).join('\n');}
async function reloadPlatform(kind,id){
 const current=platformSkill;
 await listPlatformSkills(kind);
 if(current===platformSkill&&(studioBusy||!platformDirty))showPlatformSkill(kind,id);
}
async function checkPlatformSkill(){return skillJob(async()=>{const s=platformSkill;if(!s)throw Error('请先选择技能');const r=await api('pipeline-skills/check',{id:s.id,code:$('platformCode').value});platformResult(['校验通过：',...r.result.map(x=>'· '+x)]);});}
async function savePlatformSkill(){return skillJob(async()=>{const s=platformSkill;if(!s)throw Error('请先选择技能');const code=$('platformCode').value;if(code.trim()===s.code.trim())throw Error('代码没有变化');
 const summary=prompt('本次修改说明（写入版本记录）',$('platformInstruction').value.trim()||'修改技能代码');if(summary===null)return;
 const r=s.kind==='pipeline'?await api('pipeline-skills/save',{id:s.id,code,summary,instruction:$('platformInstruction').value.trim()||summary}):await api('rule-skills/save',{id:s.id,code,summary});
 await reloadPlatform(s.kind,s.id);platformResult(['已保存新版本：'+r.result.time,...r.result.tests.map(x=>'· '+x),'相关结果已失效，请在工作区重新执行受影响的步骤。']);studioToast('技能已保存为新版本');});}
async function resetPlatformSkill(){return skillJob(async()=>{const s=platformSkill;if(!s||s.kind!=='pipeline')return;if(!s.modified)throw Error('当前已是内置版本');if(!confirm('恢复为平台内置版本？当前修改会保留在历史中，可再回退。'))return;
 const r=await api('pipeline-skills/reset',{id:s.id});await reloadPlatform('pipeline',s.id);platformResult(['已恢复内置版本：'+r.result.time,...r.result.tests.map(x=>'· '+x)]);});}
async function rollbackPlatformSkill(){return skillJob(async()=>{const s=platformSkill,version=$('platformHistory').value;if(!s)return;if(!version)throw Error('请选择历史修改');
 if(s.kind==='pipeline'){const r=await api('pipeline-skills/rollback',{version});await reloadPlatform('pipeline',s.id);platformResult(['已回退该次修改（生成新版本）：'+r.result.time,...r.result.tests.map(x=>'· '+x)]);}
 else{await api('skills/rollback',{id:version});studioToast('正在回退规则技能，完成后在对话中显示结果');setTimeout(()=>{if(platformSkill===s)reloadPlatform('rule',s.id).catch(()=>{});},1500);}});}
async function draftPlatformSkill(){return skillJob(async()=>{const s=platformSkill,instruction=$('platformInstruction').value.trim();if(!s||s.kind!=='pipeline')return;if(!instruction)throw Error('请先描述修改要求');
 const r=await api('pipeline-skills/generate',{id:s.id,instruction,code:$('platformCode').value});$('platformCode').value=r.result.code;platformDirty=true;$('platformMeta').textContent='AI修改草稿，未保存';
 platformResult(['修改草稿：'+r.result.summary,...r.result.checks.map(x=>'· '+x),'草稿只做了静态检查。请检查代码，点击“校验并保存版本”后才会用样例回放并生效。']);});}
for(const id of ['platformCode','platformInstruction'])$(id).addEventListener('input',()=>{platformDirty=true;$('platformMeta').textContent='有未保存的修改';});

// ---------- 解析引擎、MCP 扩展服务与电力造价领域技能包（SKILL.md）统一管理（迁入技能开发与管理）
let tiziExtSection=null,tiziExtBusy=false,tiziExtLoad=0,tiziExtSkillRequest=0;
const tiziExtErrors={};
const tiziExtState={engines:null,mcp:null,skills:null,oda:null,selectedSkillId:'',skillDetail:null,skillDetailLoading:false};

async function tiziExtGet(path){
 const r=await fetch('/api/tizi/'+path,{headers:{'X-Agent-Demo':'1'}});
 if(r.status===401){location.href='/login';throw Error('登录已失效，请重新登录');}
 const b=await r.json();
 if(!r.ok)throw Error(b.error||('请求失败：'+r.status));
 return b;
}
async function tiziExtPost(path,data={}){
 const r=await fetch('/api/tizi/'+path,{method:'POST',headers:{'Content-Type':'application/json','X-Agent-Demo':'1'},body:JSON.stringify(data)});
 if(r.status===401){location.href='/login';throw Error('登录已失效，请重新登录');}
 const b=await r.json();
 if(!r.ok)throw Error(b.error||('请求失败：'+r.status));
 return b;
}

async function loadTiziExtState(){
 const load=++tiziExtLoad;
 const endpoints={engines:'engines/status',mcp:'mcp/servers',skills:'skills/catalog'};
 await Promise.all(Object.entries(endpoints).map(async ([key,path])=>{
  try{
   const data=await tiziExtGet(path);
   if(load!==tiziExtLoad)return;
   tiziExtState[key]=data;
   delete tiziExtErrors[key];
  }catch(e){
   if(load!==tiziExtLoad)return;
   tiziExtErrors[key]=e.message;
  }
  if(studioCategory==='tizi_ext'&&$('skillStudio').open)renderStudioCatalog();
  if(tiziExtSection===(key==='skills'?'skill_md':key))renderTiziExtPane();
 }));
 if(load!==tiziExtLoad)return;
 window.__TIZI__?.syncExternalExtState?.(tiziExtState.engines,tiziExtState.mcp,tiziExtState.skills);
}

function tiziExtNavItems(){
 const engines=tiziExtState.engines?.engines||[];
 const ready=engines.filter(e=>e?.available).length;
 const fallback=engines.filter(e=>!e?.available&&e?.builtin_fallback_ready).length;
 const servers=tiziExtState.mcp?.servers||[];
 const enabled=servers.filter(s=>s?.enabled).length;
 const tools=servers.reduce((count,s)=>count+Number(s?.tool_count||0),0);
 const skills=tiziExtState.skills?.skills||[];
 const stateMeta=(key,description)=>tiziExtErrors[key]?'状态获取失败':tiziExtState[key]?description:'正在加载…';
 return [
  {id:'engines',name:'四层文档与图纸解析引擎',meta:stateMeta('engines',`${ready}/${engines.length} 就绪${fallback?` · ${fallback} 项内置回退`:''}`)},
  {id:'mcp',name:'MCP 扩展服务与熔断器',meta:stateMeta('mcp',`${enabled}/${servers.length} 启用 · ${tools} 个工具`)},
  {id:'skill_md',name:'电力造价领域技能包',meta:stateMeta('skills',`${skills.length} 套 SKILL.md`)},
 ];
}

function selectTiziExtSection(section='engines',explicit=true){
 if(studioBusy)return;
 if(tiziExtSection===section){if(explicit)revealStudioDetail(true);return;}
 if((studioDirty||platformDirty)&&!confirm('放弃当前未保存的修改？'))return;
 studioDirty=platformDirty=false;
 platformSkill=studioSkill=null;
 setStudioCategory('tizi_ext');
 tiziExtSection=tiziExtNavItems().some(s=>s.id===section)?section:'engines';
 $('skillJobStatus').textContent='';
 showStudioPane('tizi_ext');
 renderTiziExtPane();
 $('studioDetail').scrollTop=0;
 if(explicit)revealStudioDetail(true);
}

async function refreshTiziExtAll(){
 if(tiziExtBusy)return;
 tiziExtBusy=true;renderTiziExtPane();
 try{
  await loadTiziExtState();
  studioToast(Object.keys(tiziExtErrors).length?'部分扩展状态获取失败，请查看详情':'已刷新解析引擎、MCP 与领域技能状态');
 }
 catch(e){studioToast(e.message||'刷新失败');}
 finally{tiziExtBusy=false;renderTiziExtPane();}
}

async function detectLocalOdaInStudio(){
 if(tiziExtBusy)return;
 tiziExtBusy=true;renderTiziExtPane();
 try{
  const res=await tiziExtPost('cad/detect-oda',{});
  tiziExtState.oda=res;
  studioToast(res?.available?`已检测到本机 ODA：${res.exe_path}`:(res?.message||'本机未检测到 ODA File Converter'));
 }catch(e){studioToast(e.message||'ODA 探测失败');}
 finally{tiziExtBusy=false;renderTiziExtPane();}
}

async function checkStudioMcpHealth(serverId=''){
 if(tiziExtBusy)return;
 tiziExtBusy=true;renderTiziExtPane();
 try{
  const res=await tiziExtPost('mcp/health',serverId?{server_id:serverId}:{});
  studioToast(res?.ok?'MCP 服务健康探活完成':(res?.error||'健康探活异常'));
  await loadTiziExtState();
 }catch(e){studioToast(e.message||'MCP 健康探活失败');}
 finally{tiziExtBusy=false;renderTiziExtPane();}
}

async function toggleStudioMcpServer(serverId,enabled,approveManifest=false){
 if(!serverId||tiziExtBusy)return;
 tiziExtBusy=true;renderTiziExtPane();
 try{
  const res=await tiziExtPost('mcp/toggle',{server_id:serverId,enabled:Boolean(enabled),approve_manifest:Boolean(approveManifest)});
  studioToast(res?.ok?(res.message||`已${enabled?'启用':'停用'} MCP 服务「${serverId}」`):(res?.error||'切换状态失败'));
  await loadTiziExtState();
 }catch(e){studioToast(e.message||'仅管理员可启停 MCP 服务');}
 finally{tiziExtBusy=false;renderTiziExtPane();}
}

async function inspectSkillMdDetail(skillId){
 if(!skillId)return;
 const request=++tiziExtSkillRequest;
 if(tiziExtState.selectedSkillId===skillId){
  tiziExtState.selectedSkillId='';tiziExtState.skillDetail=null;tiziExtState.skillDetailLoading=false;
  renderTiziExtPane();return;
 }
 tiziExtState.selectedSkillId=skillId;tiziExtState.skillDetail=null;tiziExtState.skillDetailLoading=true;
 renderTiziExtPane();
 try{
  const res=await tiziExtGet('skills/catalog?skill_id='+encodeURIComponent(skillId));
  if(request!==tiziExtSkillRequest)return;
  tiziExtState.skillDetail=res?.detail||null;
  if(res?.detail_error)studioToast('读取技能详情失败：'+res.detail_error);
 }catch(e){if(request===tiziExtSkillRequest)studioToast(e.message||'读取技能正文失败');}
 finally{
  if(request===tiziExtSkillRequest){tiziExtState.skillDetailLoading=false;renderTiziExtPane();}
 }
}

function studioExtensionHead(title,status,description){
 return `<div class="studio-detail-head"><p class="studio-path">提资扩展</p>
  <div class="platform-head"><h3>${esc(title)}</h3>${status?`<span class="studio-state">${esc(status)}</span>`:''}</div>
  <p class="studio-description">${esc(description)}</p></div>`;
}
function renderStudioExtensionError(key){
 const error=tiziExtErrors[key];
 return error?`<p class="ext-banner ext-banner-warn">状态刷新失败：${esc(error)}${tiziExtState[key]?'。当前显示上次结果。':''}</p>`:'';
}

function renderTiziExtPane(){
 const pane=$('tiziExtPane');if(!pane||!tiziExtSection)return;
 if(tiziExtSection==='engines'){
  const st=tiziExtState.engines||{};
  const engines=Array.isArray(st.engines)?st.engines:[];
  const flags=st.feature_flags||{};
  const manifest=st.models_manifest||{};
  const oda=tiziExtState.oda;
  const rowsHtml=engines.length?engines.map(e=>{
   const tone=e.status_tone||(e.available?'good':'muted');
   const lbl=e.status_label||(e.available?'已就绪':'未安装/降级');
   const ver=e.version?` · ${e.version}`:'';
   const fb=e.fallback?` · 回退链: ${e.fallback}`:'';
   return `<div class="ext-item-card">
    <div class="ext-item-top">
     <div><strong>${esc(e.display_name||e.id||'engine')}</strong><small class="ext-sub">${esc(e.id||'')} · ${esc(e.tier||'')}${esc(ver)}${esc(fb)}</small></div>
     <span class="ext-pill ext-pill-${esc(tone)}">${esc(lbl)}</span>
    </div>
    ${e.reason?`<p class="ext-reason">${esc(e.reason)}</p>`:''}
    ${(!e.available&&e.install_hint)?`<p class="ext-install-hint">安装/启用说明：${esc(e.install_hint)}</p>`:''}
   </div>`;
  }).join(''):st.engines?'<p class="studio-note">暂无解析引擎记录。</p>':tiziExtErrors.engines?'':'<p class="studio-note">正在探测解析引擎状态…</p>';
  pane.innerHTML=`${studioExtensionHead('四层文档与图纸解析引擎',st.active_engine?'主路由 · '+st.active_engine:'','查看各层引擎的就绪状态、回退路径与安装说明。')}
   <div class="studio-actions studio-main-actions">
    <button type="button" class="primary" onclick="refreshTiziExtAll()" ${tiziExtBusy?'disabled':''}>刷新引擎状态</button>
    <button type="button" class="button" onclick="detectLocalOdaInStudio()" ${tiziExtBusy?'disabled':''}>探测本机 ODA（DWG 转码）</button>
   </div>
   ${renderStudioExtensionError('engines')}
   ${tiziExtState.engines?`<dl class="studio-ext-metrics">
    <div><dt>离线模型校验</dt><dd>${manifest.valid?'SHA-256 已通过':'使用内置引擎'}</dd></div>
    <div><dt>审图红章清理</dt><dd>${flags.clean_red_stamp===false?'关闭':'开启'}</dd></div>
    <div><dt>小字号互证阈值</dt><dd>&lt; ${esc(String(flags.small_font_reconcile_px||18))} px</dd></div>
   </dl>`:''}
   ${oda?`<div class="ext-banner ${oda.available?'ext-banner-good':'ext-banner-warn'}"><strong>本机 ODA File Converter 状态：</strong>${esc(oda.available?('已就绪：'+oda.exe_path):(oda.message||'未检测到'))}${!oda.available&&oda.guide_url?`（官网免费下载：<code>${esc(oda.guide_url)}</code>，严禁随软件捆绑再分发）`:''}</div>`:''}
   <div class="ext-list-grid">${rowsHtml}</div>`;
  return;
 }
 if(tiziExtSection==='mcp'){
  const data=tiziExtState.mcp||{};
  const servers=Array.isArray(data.servers)?data.servers:[];
  const offlineOnly=data.offline_only!==false;
  const rowsHtml=servers.length?servers.map(s=>{
   const sid=String(s.id||s.server_id||'');
   const enabled=Boolean(s.enabled);
   const cb=String(s.circuit_state||s.state||'CLOSED');
   const mStatus=String(s.manifest_status||'ok');
   const tone=enabled?(cb==='OPEN'?'danger':'good'):'muted';
   return `<div class="ext-item-card">
    <div class="ext-item-top">
     <div>
      <strong>${esc(s.display_name||sid)}</strong>
      <small class="ext-sub">ID: ${esc(sid)} · 传输: ${esc(s.transport||'stdio')} · 熔断器: ${esc(cb)} · 工具数: ${Number(s.tool_count||0)} · 指纹: ${esc(mStatus)}</small>
     </div>
     <div class="ext-row-acts">
      <span class="ext-pill ext-pill-${tone}">${enabled?'已启用':'已停用'}</span>
      <button type="button" class="button" onclick="checkStudioMcpHealth('${esc(sid)}')" ${tiziExtBusy?'disabled':''}>探活</button>
      <button type="button" class="${enabled?'button':'primary'}" onclick="toggleStudioMcpServer('${esc(sid)}',${enabled?'false':'true'},false)" ${tiziExtBusy?'disabled':''}>${enabled?'停用':'启用'}</button>
      ${(mStatus==='blocked_tamper'||mStatus==='tampered')?`<button type="button" class="button" onclick="toggleStudioMcpServer('${esc(sid)}',true,true)" ${tiziExtBusy?'disabled':''}>批准指纹</button>`:''}
     </div>
    </div>
    ${s.last_error?`<p class="ext-reason ext-err">最近异常：${esc(s.last_error)}</p>`:''}
   </div>`;
  }).join(''):tiziExtState.mcp?'<p class="studio-note">当前暂无已注册 MCP 服务。</p>':tiziExtErrors.mcp?'':'<p class="studio-note">正在加载 MCP 服务…</p>';
  pane.innerHTML=`${studioExtensionHead('MCP 扩展服务与熔断器',tiziExtState.mcp?(offlineOnly?'离线安全模式':'混合模式'):'','管理服务启停，查看健康状态、熔断器与工具清单指纹。')}
   ${renderStudioExtensionError('mcp')}
   ${data.disabled_by_flag?'<div class="ext-banner ext-banner-warn">当前已在 rules.aux_20261208.yaml 中通过特性开关关闭 MCP 桥接（disabled_by_flag=true）。</div>':''}
   <div class="studio-actions studio-main-actions">
    <button type="button" class="primary" onclick="checkStudioMcpHealth('')" ${tiziExtBusy?'disabled':''}>全部探活</button>
    <button type="button" class="button" onclick="refreshTiziExtAll()" ${tiziExtBusy?'disabled':''}>刷新列表</button>
   </div>
   <div class="ext-list-grid">${rowsHtml}</div>`;
  return;
 }
 if(tiziExtSection==='skill_md'){
  const data=tiziExtState.skills||{};
  const skills=Array.isArray(data.skills)?data.skills:[];
  const rowsHtml=skills.length?skills.map(sk=>{
   const id=String(sk.id||'');
   const active=tiziExtState.selectedSkillId===id;
   const tokens=sk.summary_tokens!=null?`${sk.summary_tokens} Tokens`:'≤100 Tokens';
   const refs=Array.isArray(sk.references)&&sk.references.length?sk.references.join('、'):'无附加参考';
   const mcpTools=Array.isArray(sk.required_mcp_tools)&&sk.required_mcp_tools.length?sk.required_mcp_tools.join(', '):'内置通用';
   const detailBox=active?(tiziExtState.skillDetailLoading?'<pre class="skill-output">正在按需加载 Stage 2 SKILL.md SOP 正文…</pre>':`<pre class="skill-output">${esc(tiziExtState.skillDetail?.body||tiziExtState.skillDetail?.content||'（暂无正文内容）')}</pre>`):'';
   return `<div class="ext-item-card">
    <div class="ext-item-top">
     <div>
      <strong>${esc(sk.name||id)}</strong>
      <small class="ext-sub">${esc(id)} · v${esc(sk.version||'1.0.0')} · Stage 1 摘要 ${esc(tokens)}</small>
     </div>
     <div class="ext-row-acts">
      <span class="ext-pill ext-pill-good">SKILL.md</span>
      <button type="button" class="button" onclick="inspectSkillMdDetail('${esc(id)}')" aria-expanded="${active}">${active?'收起 SOP':'查看 SOP 正文'}</button>
     </div>
    </div>
    <p class="ext-reason">${esc(sk.description||'')}</p>
    <p class="ext-install-hint">参考资料（Stage 3）：${esc(refs)} ｜ 推荐联动 MCP 工具：<code>${esc(mcpTools)}</code></p>
    ${detailBox}
   </div>`;
  }).join(''):tiziExtState.skills?'<p class="studio-note">暂无 SKILL.md 领域技能包。</p>':tiziExtErrors.skills?'':'<p class="studio-note">正在加载领域技能包…</p>';
  pane.innerHTML=`${studioExtensionHead('电力造价领域技能包',tiziExtState.skills?`${skills.length} 套 · SKILL.md`:'','查看技能摘要、操作规程（SOP）与关联的参考资料。')}
   ${renderStudioExtensionError('skills')}
   ${data.disabled_by_flag?'<div class="ext-banner ext-banner-warn">当前已在 rules.aux_20261208.yaml 中关闭 SKILL.md 加载开关（disabled_by_flag=true）。</div>':''}
   <div class="studio-actions studio-main-actions">
    <button type="button" class="button" onclick="refreshTiziExtAll()" ${tiziExtBusy?'disabled':''}>重新扫描技能目录</button>
   </div>
   <div class="ext-list-grid">${rowsHtml}</div>`;
 }
}
