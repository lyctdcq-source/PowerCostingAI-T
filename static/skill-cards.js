// 对话里的技能卡片：用户提到流程步骤（数量评审、资料清洗、三维建模…）时，服务端调用对应技能并回一张卡片。
// 卡片显示技能名、状态、成果摘要；缺资料或须同意时列出必须输入的内容和按钮。点技能名在右侧结果面板打开对应页签。
const SKILL_MODULES={review:'物资评审',earthwork:'土石方算量',price:'物资价格数据库',quota:'物资价格数据库'};
const SKILL_FORM_BUTTON={'earthwork.clean':'开始清洗','earthwork.model':'开始建模','price.import':'开始入库','quota.import':'解析定额表'};
const SKILL_STATUS={needs:'需要输入',running:'执行中',done:'已完成',failed:'未完成',paused:'已暂停',ready:'已就绪',stale:'已中断'};
const SKILL_ICON='<svg class="skill-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l2.2 5.6L20 9.5l-4.4 3.9L17 19l-5-3-5 3 1.4-5.6L4 9.5l5.8-.9z"/></svg>';
let skillSeen=null,skillSession=null;
function skillCards(){return (state?.messages||[]).filter(m=>m.skill).map(m=>m.skill);}
// 同一技能只有最新一张卡片上的按钮可用，旧卡片保留记录
function latestSkillCard(id){return skillCards().filter(s=>s.id===id).at(-1)?.card;}
function skillStatus(s){return s.status==='running'&&!state?.running?'stale':s.status;}
function skillActionHTML(s){
 const a=s.action||'',c=esc(s.card);
 if(a==='workspace')return `<button type="button" class="primary" data-skill-act="workspace" data-card="${c}">选择工作空间</button>`;
 if(a==='consent')return `<button type="button" class="primary" data-skill-act="consent" data-card="${c}">查看发送内容并开始</button>`;
 if(a==='pick_review_folder')return `<button type="button" class="primary" data-skill-act="pick_review_folder" data-card="${c}">选择含清册和估算的文件夹</button>`;
 if(a==='settings')return `<button type="button" class="primary" data-skill-act="settings" data-card="${c}">打开模型设置</button>`;
 if(a==='form')return `<button type="button" class="primary" data-skill-act="form" data-card="${c}">${SKILL_FORM_BUTTON[s.id]||'开始'}</button>`;
 if(a==='approve')return `<button type="button" class="primary" data-skill-act="approve" data-card="${c}">全部审核并发布</button>`;
 if(a==='quota_publish')return `<button type="button" class="primary" data-skill-act="quota_publish" data-card="${c}">确认入库</button><button type="button" class="button" data-skill-act="quota_discard" data-card="${c}">放弃</button>`;
 if(a==='structures')return `<button type="button" class="primary" data-skill-act="structures" data-card="${c}">进入建构筑物建模</button>`;
 if(a.startsWith('run:')){const next=skillCards().find(x=>x.id===a.slice(4))?.name||{'review.clean':'资料清洗','review.quantity':'数量评审','earthwork.clean':'资料清洗','earthwork.model':'三维建模','price.import':'信息价入库'}[a.slice(4)]||'前一步';
  return `<button type="button" class="primary" data-skill-act="${esc(a)}" data-card="${c}">先执行“${esc(next)}”</button>`;}
 return '';
}
// 表单字段：file 为路径输入框加“选择…”，text 为文本框，select 为下拉框
function skillFieldHTML(f){
 const type=f.type||'file',slot=esc(f.slot),value=esc(f.value||'');
 const input=type==='select'?`<select data-slot="${slot}">${f.options.map(o=>`<option value="${esc(o)}"${o===(f.value||'')?' selected':''}>${esc(o||'（未选）')}</option>`).join('')}</select>`
  :type==='text'?`<input data-slot="${slot}" value="${value}" spellcheck="false">`
  :`<input data-slot="${slot}" value="${value}" placeholder="${type==='folder'?'粘贴文件夹的完整路径':'粘贴文件的完整路径'}" spellcheck="false"><button type="button" class="button" data-skill-pick="${slot}">选择…</button>`;
 return `<label class="skill-slot"><span>${esc(f.label)}${f.required?'<b>*</b>':'<small>可选</small>'}${f.accept?`<small>${esc(f.accept.join(' / '))}</small>`:''}</span><span class="skill-slot-row">${input}</span>${f.hint?`<small class="skill-hint">${esc(f.hint)}</small>`:''}</label>`;
}
function skillFormHTML(s){return `<div class="skill-form">${s.form.map(skillFieldHTML).join('')}</div>`;}
function skillCardHTML(m){
 const s=m.skill,st=skillStatus(s),live=latestSkillCard(s.id)===s.card,ask=st==='needs'||st==='ready';
 const actions=live&&ask?skillActionHTML(s):'';
 return `<section class="skill-card ${esc(st)}" data-card="${esc(s.card)}" aria-label="技能：${esc(s.name)}">
 <div class="skill-head">${SKILL_ICON}<button type="button" class="skill-name" data-skill-open="${esc(s.card)}" title="在右侧结果面板查看">${esc(s.name)}</button><span class="skill-module">${SKILL_MODULES[s.module]||''} · 技能</span><span class="skill-state">${st==='running'?'<i class="skill-spin" aria-hidden="true"></i>':''}${SKILL_STATUS[st]||''}</span></div>
 <p class="skill-desc">${esc(ask?m.text:s.summary)}</p>
 ${st==='needs'&&s.missing?.length?`<ul class="skill-missing">${s.missing.map(x=>`<li>${esc(x)}</li>`).join('')}</ul>`:''}
 ${live&&st==='needs'&&s.form?.length?skillFormHTML(s):''}
 ${s.result?`<p class="skill-result"><b>成果</b>${esc(s.result)}</p>`:''}
 <div class="skill-actions">${actions}<button type="button" class="button skill-view" data-skill-open="${esc(s.card)}">在结果面板查看 →</button></div>
</section>`;
}
// 对话重绘时保留表单里已输入但未提交的路径
function skillFormDrafts(chat){const out={};chat.querySelectorAll('.skill-card [data-slot]').forEach(i=>{out[i.closest('.skill-card').dataset.card+'|'+i.dataset.slot]=i.value;});return out;}
function restoreSkillForms(chat,drafts){chat.querySelectorAll('.skill-card [data-slot]').forEach(i=>{const v=drafts[i.closest('.skill-card').dataset.card+'|'+i.dataset.slot];if(v!==undefined)i.value=v;});}
function skillByCard(card){return skillCards().find(s=>s.card===card);}
async function openSkillPanel(s){
 const p=s.panel||{};
 if(p.view==='earthwork'){if(view!=='earthwork')switchView('earthwork');togglePanel(true);await openEarthwork();Earthwork?.showTab(p.tab);return;}
 if(view!==p.view)switchView(p.view);togglePanel(true);
 if(p.view==='quantity')return setTab(p.tab);
 if(p.tab==='quota')setTimeout(()=>$('quotaSection')?.scrollIntoView({block:'start',behavior:'smooth'}),60);
}
function earthworkSnapshot(){try{return Earthwork?.snapshot?.()||null;}catch(e){return null;}}
async function runSkill(id,extra={}){
 const body={id,...extra};
 if(id.startsWith('earthwork.')){await openEarthwork();body.snapshot=earthworkSnapshot();}
 return action('skill/run',body);
}
async function skillAct(button){
 const s=skillByCard(button.dataset.card);if(!s)return;
 const act=button.dataset.skillAct;
 if(act==='workspace')return $('folderTrigger').click();
 if(act==='settings')return activeModel()?openModelDialog(activeModel().id):openSettings();
 if(act==='structures'){await openSkillPanel(s);return Earthwork?.confirmToStructures?.();}
 button.disabled=true;
 let ok;
 if(act==='consent'){if(!await confirmSendToModel(s.id==='review.price'?'price':'quantity')){button.disabled=false;return;}ok=await runSkill(s.id,{consent:true});}
 else if(act==='pick_review_folder'){
  let path='';
  try{
   const native=window.pywebview?.api?.choose_folder;
   const r=native?await window.pywebview.api.choose_folder():await api('browse');
   path=r?.path||'';
  }catch(e){path=(prompt('请输入包含设计清册和造价估算书的工程文件夹完整路径：')||'').trim();}
  if(!path){button.disabled=false;return;}
  ok=await runSkill(s.id,{inputs:{path}});
 }
 else if(act==='form'){
  const values={};button.closest('.skill-card').querySelectorAll('[data-slot]').forEach(i=>{if(i.value.trim())values[i.dataset.slot]=i.value.trim();});
  ok=await runSkill(s.id,{inputs:s.id.startsWith('earthwork.')?{sources:values}:{values}});
 }
 else if(act==='approve'){if(!confirm('确认已核对出处、期次与税口径，把全部信息价标为已审核并发布为新版本？')){button.disabled=false;return;}ok=await runSkill(s.id,{inputs:{approve:true}});}
 else if(act==='quota_publish')ok=await action('quota/publish');
 else if(act==='quota_discard')ok=await action('quota/discard');
 else if(act.startsWith('run:'))ok=await runSkill(act.slice(4));
 if(!ok)button.disabled=false;
}
async function skillPick(button){
 const input=button.closest('.skill-slot').querySelector('input'),s=skillByCard(button.closest('.skill-card').dataset.card),slot=button.dataset.skillPick;
 try{const r=s?.id?.startsWith('earthwork.')&&slot!=='structures'?await api('earthwork/clean/pick',{slot}):await api('skill/pick',{id:s?.id,slot});if(r.path)input.value=r.path;}catch(e){toast(e.message);input.focus();}
}
document.addEventListener('click',e=>{
 const open=e.target.closest?.('[data-skill-open]');
 if(open){const s=skillByCard(open.dataset.skillOpen);if(s)openSkillPanel(s);return;}
 const act=e.target.closest?.('[data-skill-act]');if(act)return skillAct(act);
 const pick=e.target.closest?.('[data-skill-pick]');if(pick)return skillPick(pick);
});
function pendingWorkspaceSkill(){
 const last=skillCards().at(-1);
 return last&&last.status==='needs'&&(last.action==='pick_review_folder'||last.action==='workspace')&&latestSkillCard(last.id)===last.card?last:null;
}
// 新出现的卡片：建构筑物建模在前端完成，卡片到达即进入；执行完成的技能在右侧面板打开成果
function afterSkillCards(){
 const cards=skillCards(),key=s=>s.card+':'+s.status;
 // 首次载入或切换会话时只记下已有卡片，不重放
 if(!skillSeen||skillSession!==state?.session_id){skillSeen=new Set(cards.map(key));skillSession=state?.session_id;return;}
 for(const s of cards){
  if(skillSeen.has(key(s)))continue;skillSeen.add(key(s));
  if(s.status==='ready'&&s.action==='structures'&&latestSkillCard(s.id)===s.card)openSkillPanel(s).then(()=>Earthwork?.confirmToStructures?.());
  else if(s.status==='done'&&s.module!=='review')openSkillPanel(s);
  else if(s.status==='ready'&&s.action==='quota_publish')openSkillPanel(s);
 }
}
