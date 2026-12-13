// Original 24px line icons. Never interpret user-supplied chat text as UI icons.
const iconPaths={"microphone":"M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0z M5 10v2a7 7 0 0 0 14 0v-2 M12 19v3 M8 22h8","brand": "M5 5h14v14H5z M13 3 8 13h5l-2 8 6-11h-5z", "folder": "M3 7V5h6l2 2h10v13H3z", "shield": "M12 3l7 3v6c0 5-3.5 8-7 9-3.5-1-7-4-7-9V6l7-3z M9 12l2 2 4-4", "plus": "M12 5v14 M5 12h14", "chat": "M4 4h16v12H9l-5 4z M8 8h8 M8 12h5", "panel": "M3 4h18v16H3z M9 4v16", "layout-sidebar":"M4.5 5.5h15v13H4.5z M8.5 5.5v13", "layout-sidebar-wide":"M4.5 5.5h15v13H4.5z", "layout-panel-right":"M4.5 5.5h15v13H4.5z M11.5 5.5v13", "layout-dual":"M4.5 5.5h15v13H4.5z M12 5.5v13", "layout-main":"M4.5 5.5h15v13H4.5z", "fullscreen":"M8.5 4.5H5a1.5 1.5 0 0 0-1.5 1.5V9 M15.5 4.5H19a1.5 1.5 0 0 1 1.5 1.5V9 M8.5 19.5H5a1.5 1.5 0 0 1-1.5-1.5V15 M15.5 19.5H19a1.5 1.5 0 0 0 1.5-1.5V15", "fullscreen-exit":"M10 10H6.5v3.5 M14 10h3.5v3.5 M10 14H6.5v-3.5 M14 14h3.5v-3.5", "drawing": "M4 3h12l4 4v14H4z M16 3v5h4 M7 17l3-7 3 7 M8 15h4 M15 12h2 M15 16h2", "database": "M4 6c0-4 16-4 16 0s-16 4-16 0 M4 6v12c0 4 16 4 16 0V6 M4 12c0 4 16 4 16 0", "knowledge": "M3 4h7l2 2 2-2h7v15h-7l-2 2-2-2H3z M12 6v15", "documents": "M7 3h10l4 4v13H7z M17 3v5h4 M3 7v16h14 M10 12h8 M10 16h6", "settings": "M9 4 10 2h4l1 2 3 2 3 1v4l-2 1v3l1 2-3 3-2-1h-3l-1 2H7l-1-3-2-2-2-1V9l2-1 2-3z M9 12a3 3 0 1 0 6 0a3 3 0 1 0-6 0", "send": "M12 20V4 M5 11l7-7 7 7", "close": "M6 6l12 12 M6 18 18 6", "arrow": "M4 12h16 M14 6l6 6-6 6", "external": "M13 3h8v8 M21 3 10 14 M10 5H3v16h16v-7", "download": "M12 3v12 M7 10l5 5 5-5 M4 17v4h16v-4", "skill": "M8 5 2 12l6 7 M16 5l6 7-6 7 M14 3l-4 18", "user": "M8 7a4 4 0 1 0 8 0a4 4 0 1 0-8 0 M4 22v-3a8 8 0 0 1 16 0v3", "check": "M4 12l5 5L20 6", "chevron": "M9 5l7 7-7 7", "back": "M15 5l-7 7 7 7", "search": "M16 16l5 5 M3 10a7 7 0 1 0 14 0a7 7 0 1 0-14 0", "pause": "M8 4v16 M16 4v16", "history": "M3 11a9 9 0 1 1 2 7 M3 4v7h7 M12 7v6l4 2", "terrain": "M2 19l6-10 4 6 3-4 7 8z M2 22h20 M15 5h4 M17 3v4", "help": "M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0 M9 8c0-4 7-4 6 0 0 2-3 2-3 5 M12 17h.01","columns":"M5 4v16 M10 4v16 M15 4v16 M20 4v16","zap":"M13 2.5 5.5 14.5h6.75l-1.25 7 8-11.5h-6.75","link-pair":"M8.5 8.5a3 3 0 0 1 4.24 0l1.76 1.76 M15.5 15.5a3 3 0 0 1-4.24 0l-1.76-1.76 M9.5 14.5a3 3 0 0 0 4.24 0 M14.5 9.5a3 3 0 0 0-4.24 0","price-tag":"M12 3.5 4.5 11.5 12 19.5 19.5 11.5 12 3.5z M9.75 11.25h.01"};
const iconGlyphs={"\u25c7": "brand", "\u25b1": "folder", "\uff0b": "plus", "\u2197": "external", "\u25eb": "panel", "\u25e7": "layout-sidebar", "\u25e6": "layout-panel-right", "\u25a7": "drawing", "\u25a4": "database", "\u2318": "knowledge", "\u2699": "settings", "\u2191": "send", "\u00d7": "close", "\u2192": "arrow", "\u2193": "download", "\u2727": "skill", "\u25cb": "user", "\u2713": "check", "\u203a": "chevron", "\u2039": "back"};
function setShellIcon(btn,name){if(!btn)return;btn.replaceChildren((window.wbShellIcon||appIcon)(name));}
function syncPanelChrome(){
  const open=document.body.classList.contains('panel-open');
  const fs=document.body.classList.contains('panel-fullscreen');
  const panelLabel=open?'收起结果面板':'打开结果面板';
  document.querySelectorAll('.panel-toggle').forEach(b=>{b.setAttribute('aria-expanded',String(open));b.title=panelLabel;b.setAttribute('aria-label',panelLabel);setShellIcon(b,open?'wb-panel-right-collapse':'wb-panel-right-open');});
  document.querySelectorAll('.panel-collapse-btn').forEach(b=>{b.title='收起结果面板';b.setAttribute('aria-label','收起结果面板');setShellIcon(b,'wb-panel-right-collapse');});
  const fb=document.getElementById('panelFullscreenBtn');
  if(fb){fb.setAttribute('aria-pressed',String(fs));const fsLabel=fs?'退出全屏':'全屏';fb.title=fs?`${fsLabel}，恢复左侧对话`:`结果面板${fsLabel}，隐藏左侧对话`;fb.setAttribute('aria-label',fsLabel);setShellIcon(fb,fs?'wb-collapse-all':'wb-expand-all');}
}
function syncSidebarChrome(){
  document.querySelectorAll('.sidebar-collapse').forEach(b=>{
    b.title='收起侧栏';
    b.setAttribute('aria-label','收起侧栏');
    setShellIcon(b,'wb-sidebar-collapse');
  });
  document.querySelectorAll('.header-left .toolbar-icon').forEach(b=>{
    b.title='展开侧栏';
    b.setAttribute('aria-label','展开侧栏');
    setShellIcon(b,'wb-sidebar-expand');
  });
}
window.syncPanelChrome=syncPanelChrome;window.syncSidebarChrome=syncSidebarChrome;
function appIcon(name){const s=document.createElementNS('http://www.w3.org/2000/svg','svg');s.setAttribute('viewBox','0 0 24 24');s.setAttribute('class','app-icon');s.setAttribute('aria-hidden','true');s.setAttribute('focusable','false');const path=document.createElementNS(s.namespaceURI,'path');path.setAttribute('d',iconPaths[name]||iconPaths.brand);s.append(path);return s;}
function decorateIcons(root){
 if(root.nodeType===1&&root.matches('svg,svg *,script,style,textarea,input,pre,code,.content,.kb-content'))return;
 if(root.nodeType===3){if(root.parentElement?.closest('svg,script,style,textarea,input,pre,code,.content,.kb-content'))return;const text=root.textContent;if(root.parentElement?.tagName==='BUTTON'&&iconGlyphs[text.trim()]&&!root.parentElement.hasAttribute('aria-label'))root.parentElement.setAttribute('aria-label',({'×':'关闭','›':'下一页','‹':'上一页','＋':'添加','↑':'发送'})[text.trim()]||'操作');if(![...text].some(c=>iconGlyphs[c]))return;const f=document.createDocumentFragment();let buffer='';for(const c of text){if(iconGlyphs[c]){if(buffer){f.append(buffer);buffer='';}f.append(appIcon(iconGlyphs[c]));}else buffer+=c;}if(buffer)f.append(buffer);root.replaceWith(f);return;}
 for(const child of [...root.childNodes])decorateIcons(child);
}
document.querySelectorAll('[data-icon]').forEach(el=>el.replaceChildren(appIcon(el.dataset.icon)));
decorateIcons(document.body);
syncSidebarChrome();syncPanelChrome();
new MutationObserver(records=>{for(const r of records)for(const n of r.addedNodes)decorateIcons(n);}).observe(document.body,{childList:true,subtree:true});
