// WorkBuddy @genie/wb-components 官方布局图标（viewBox 0 0 16 16，与桌面端一致）
const WB_SIDEBAR_PATH={d:"M6.6651 0.0001L8.747 0.0001Q11.2135 0 12.063 0.1159Q13.4944 0.3113 14.2566 1.0735Q15.0188 1.8358 15.2142 3.2672Q15.3302 4.1166 15.3301 6.5832L15.3301 6.747Q15.3302 9.2135 15.2142 10.063Q15.0188 11.4944 14.2566 12.2566Q13.4944 13.0188 12.063 13.2142Q11.2135 13.3302 8.747 13.3301L6.5832 13.3301Q4.1167 13.3302 3.2672 13.2142Q1.8357 13.0188 1.0735 12.2566Q0.3113 11.4944 0.1159 10.063Q0 9.2135 0.0001 6.747L0.0001 6.5832Q0 4.1167 0.1159 3.2672Q0.3113 1.8358 1.0735 1.0735Q1.8358 0.3113 3.2672 0.1159Q4.1167 0 6.5832 0.0001L6.6651 0.0001ZM6.6651 1.3301L6.5831 1.3301Q4.207 1.33 3.4471 1.4337Q2.4595 1.5685 2.014 2.014Q1.5685 2.4594 1.4337 3.4471Q1.33 4.207 1.3301 6.5831L1.3301 6.747Q1.33 9.1232 1.4337 9.8831Q1.5685 10.8707 2.014 11.3162Q2.4594 11.7616 3.4471 11.8964Q4.207 12.0002 6.5831 12.0001L8.747 12.0001Q11.1232 12.0002 11.8831 11.8964Q12.8707 11.7616 13.3162 11.3162Q13.7616 10.8707 13.8964 9.8831Q14.0002 9.1232 14.0001 6.747L14.0001 6.5831Q14.0002 4.207 13.8964 3.4471Q13.7616 2.4594 13.3162 2.014Q12.8707 1.5685 11.8831 1.4337Q11.1232 1.33 8.747 1.3301L6.6651 1.3301ZM4.3301 2.6651L4.3301 10.6651L3.0001 10.6651L3.0001 2.6651L4.3301 2.6651Z",transform:"matrix(1 0 0 1 0.334923 1.33492)",fillRule:"evenodd"};
const WB_EXPAND_A=[
  {transform:"matrix(1 0 0 1 8.17 2.33)",d:"M4.835 5.5L4.835 2.9794L4.835 2.959Q4.835 2.0528 4.8055 1.635L1.3003 5.1403L0.3599 4.1998L3.8652 0.6945Q3.4475 0.665 2.541 0.665L2.5 0.665L0 0.665L0 -0.665L2.5 -0.665L2.541 -0.665Q3.7967 -0.665 4.2438 -0.604Q5.0703 -0.4912 5.5307 -0.0309Q5.9911 0.4293 6.104 1.2561Q6.165 1.7032 6.165 2.959L6.165 2.9795L6.165 5.5L4.835 5.5Z",fillRule:"evenodd"},
  {transform:"matrix(1 0 0 1 2.33 8.17)",d:"M0.665 0L0.665 2.5L0.665 2.541Q0.665 3.4472 0.6945 3.865L4.1997 0.3597L5.1401 1.3002L1.6348 4.8055Q2.0525 4.835 2.959 4.835L3 4.835L5.5 4.835L5.5 6.165L3 6.165L2.959 6.165Q1.7033 6.165 1.2562 6.104Q0.4297 5.9912 -0.0307 5.5309Q-0.4911 5.0707 -0.604 4.2439Q-0.665 3.7968 -0.665 2.541L-0.665 2.5L-0.665 0L0.665 0Z",fillRule:"evenodd"}
];
const WB_COLLAPSE_A=[
  {transform:"matrix(-1 0 0 -1 14 7.5)",d:"M4.835 5.5L4.835 2.9794L4.835 2.959Q4.835 2.0527 4.8055 1.6349L1.2202 5.2202L0.2798 4.2798L3.8651 0.6945Q3.4474 0.665 2.541 0.665L2.5 0.665L0 0.665L0 -0.665L2.5 -0.665L2.541 -0.665Q3.7967 -0.665 4.2438 -0.604Q5.0703 -0.4912 5.5307 -0.0309Q5.9911 0.4293 6.104 1.2561Q6.165 1.7032 6.165 2.959L6.165 2.9795L6.165 5.5L4.835 5.5Z",fillRule:"evenodd"},
  {transform:"matrix(-1 0 0 -1 7.5 14)",d:"M0.665 0L0.665 2.5L0.665 2.541Q0.665 3.4473 0.6945 3.8651L4.2798 0.2798L5.2202 1.2202L1.6349 4.8055Q2.0526 4.835 2.959 4.835L3 4.835L5.5 4.835L5.5 6.165L3 6.165L2.959 6.165Q1.7033 6.165 1.2562 6.104Q0.4297 5.9912 -0.0307 5.5309Q-0.4911 5.0707 -0.604 4.2439Q-0.665 3.7968 -0.665 2.541L-0.665 2.5L-0.665 0L0.665 0Z",fillRule:"evenodd"}
];
function wbShellIcon(name){
  const s=document.createElementNS('http://www.w3.org/2000/svg','svg');
  s.setAttribute('viewBox','0 0 16 16');
  s.setAttribute('class','app-icon wb-shell-icon');
  s.setAttribute('aria-hidden','true');
  s.setAttribute('focusable','false');
  const ns=s.namespaceURI;
  const addFillPath=(p,parent)=>{
    const n=document.createElementNS(ns,'path');
    n.setAttribute('fill','currentColor');
    n.setAttribute('d',p.d);
    if(p.transform)n.setAttribute('transform',p.transform);
    if(p.fillRule)n.setAttribute('fill-rule',p.fillRule);
    parent.appendChild(n);
  };
  if(name==='wb-sidebar-collapse'){
    addFillPath(WB_SIDEBAR_PATH,s);
    return s;
  }
  if(name==='wb-sidebar-expand'){
    const g=document.createElementNS(ns,'g');
    g.setAttribute('transform','matrix(-1 0 0 1 16 0)');
    addFillPath(WB_SIDEBAR_PATH,g);
    s.appendChild(g);
    return s;
  }
  if(name==='wb-panel-right-collapse'){
    const g=document.createElementNS(ns,'g');
    g.setAttribute('transform','matrix(-1 0 0 1 16 0)');
    addFillPath(WB_SIDEBAR_PATH,g);
    s.appendChild(g);
    return s;
  }
  if(name==='wb-panel-right-open'){
    const rect=document.createElementNS(ns,'rect');
    rect.setAttribute('x','2.25');rect.setAttribute('y','2.25');
    rect.setAttribute('width','11.5');rect.setAttribute('height','11.5');
    rect.setAttribute('rx','2');rect.setAttribute('fill','none');
    rect.setAttribute('stroke','currentColor');rect.setAttribute('stroke-width','1.5');
    const line=document.createElementNS(ns,'path');
    line.setAttribute('d','M10 2.5V13.5');line.setAttribute('fill','none');
    line.setAttribute('stroke','currentColor');line.setAttribute('stroke-width','1.5');
    const chev=document.createElementNS(ns,'path');
    chev.setAttribute('d','M6.67 10l-2-2 2-2');chev.setAttribute('fill','none');
    chev.setAttribute('stroke','currentColor');chev.setAttribute('stroke-width','1.5');
    chev.setAttribute('stroke-linecap','round');chev.setAttribute('stroke-linejoin','round');
    s.append(rect,line,chev);
    s.classList.add('wb-shell-icon-stroke');
    return s;
  }
  if(name==='wb-expand-all'){
    WB_EXPAND_A.forEach(p=>addFillPath(p,s));
    return s;
  }
  if(name==='wb-collapse-all'){
    WB_COLLAPSE_A.forEach(p=>addFillPath(p,s));
    return s;
  }
  return wbShellIcon('wb-sidebar-collapse');
}
window.wbShellIcon=wbShellIcon;