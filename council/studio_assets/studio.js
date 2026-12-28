/*
 * Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
 * SPDX-License-Identifier: LicenseRef-MITNC-1.1
 * Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
 * Original repository: https://github.com/cwanglab/cli-council
 */

/* Presentation only. The original script owns all API calls and editing state. */
(() => {
  'use strict';
  const $s=id=>document.getElementById(id);
  const pages={
    workbench:['终端工作台','每一步，都看得见。','同一批 tmux 会话，同一套执行逻辑。'],
    script:['剧本编辑','把协作写成一份剧本。','完整出场顺序、prompt、统一原则与 TOML 源码。'],
    roles:['角色与模型','职责清楚，选择自由。','原有模型、权限、命令与导演设置，都在这里。'],
    artifacts:['产物与报告','让结论，回到交付本身。','打开真实工作区、运行目录与产出说明。'],
    history:['运行记录','每次交接，都有来处。','保留原始日志与 journal，不把摘要当作最终验收。'],
    settings:['运行配置','执行边界，由你决定。','轮数、硬顶、间隔、超时与 MCP 配置。'],
    feedback:['反馈记录','把这次的发现留下来。','使用原有反馈文件记录上下文与改进意见。']
  };
  let selected='',focused=false,lastRoleSignature='';
  const terminalScroll=new WeakMap();
  function rememberPositions(){
    document.querySelectorAll('pre.term').forEach(term=>{
      const state=terminalScroll.get(term);
      if(state&&term.clientHeight)state.top=term.scrollTop;
    });
  }
  function restorePositions(){
    document.querySelectorAll('pre.term').forEach(term=>{
      const state=terminalScroll.get(term);
      if(!state||!term.clientHeight||selInside(term))return;
      term.scrollTop=state.follow?term.scrollHeight:state.top;
      state.width=term.clientWidth;state.height=term.clientHeight;
    });
  }
  function keepLatest(term){
    const state=terminalScroll.get(term);
    if(state)state.follow=true;
    if(!selInside(term))term.scrollTop=term.scrollHeight;
  }
  const resizeObserver=new ResizeObserver(entries=>{
    for(const {target:term} of entries){
      const state=terminalScroll.get(term);
      if(!state||!term.clientHeight)continue;
      // Opening rescue controls or resizing the window can shorten this pane.
      // Preserve bottom-follow only if the user was already following output.
      if(state.follow&&!selInside(term))term.scrollTop=term.scrollHeight;
      state.width=term.clientWidth;state.height=term.clientHeight;
    }
  });
  function observeTerminal(term){
    if(terminalScroll.has(term))return;
    const state={follow:true,top:term.scrollTop,width:term.clientWidth,height:term.clientHeight};
    terminalScroll.set(term,state);
    term.addEventListener('scroll',()=>{
      // A resize can emit scroll events before ResizeObserver runs. Do not
      // mistake those geometry changes for the user scrolling up in history.
      if(term.clientHeight&&term.clientWidth===state.width&&term.clientHeight===state.height){
        state.follow=term.scrollHeight-term.clientHeight-term.scrollTop<=2;
        state.top=term.scrollTop;
      }
    },{passive:true});
    term.addEventListener('keydown',e=>{
      if(e.isComposing||e.keyCode===229||e.metaKey||selInside(term))return;
      if((!e.ctrlKey&&(e.key.length===1||e.key in KMAP))||(e.ctrlKey&&e.key.toLowerCase()==='c'))keepLatest(term);
    },{capture:true});
    resizeObserver.observe(term);
  }
  let currentPage='';
  function navigate(name){
    const aliases={terminals:'workbench',playbook:'script',logs:'history',config:'settings'};
    if(Object.hasOwn(aliases,name))name=aliases[name];
    if(!Object.hasOwn(pages,name))name='workbench';
    const pageChanged=name!==currentPage;currentPage=name;
    rememberPositions();
    document.querySelectorAll('.studio-page').forEach(p=>p.hidden=p.id!=='studio-page-'+name);
    document.querySelectorAll('.main-nav [data-studio-page]').forEach(b=>{
      b.classList.toggle('active',b.dataset.studioPage===name);
      b.setAttribute('aria-current',b.dataset.studioPage===name?'page':'false');
    });
    UI.text($s('studio-breadcrumb'),pages[name][0]);
    UI.text($s('studio-title'),pages[name][1]);
    UI.text($s('studio-description'),pages[name][2]);
    $s('studio-template-save-slot').hidden=!['script','roles','settings'].includes(name);
    const u=new URL(location.href);u.hash=name;history.replaceState(null,'',u.href);
    // 只在真正翻页时回顶;同页切换角色(点左侧派发列表/面板「专注」)必须保持滚动位置,
    // 否则用户滑到想看的终端后一点别处就被拉回顶部(0.14.0 用户实测抓到)。
    if(pageChanged)window.scrollTo({top:0,behavior:'instant'});
    // The inherited polling script also updates hidden panes (whose scroll
    // dimensions become zero). Restore the reader's position when shown again.
    restorePositions();
  }
  function refresh(){
    const currentRoles=typeof roles==='undefined'?[]:roles;
    const progress=typeof PROG==='undefined'?{}:PROG;
    const fresh=typeof PROG_AT==='undefined'||!PROG_AT||(Date.now()-PROG_AT<10000);
    const rawWait=fresh?(Array.isArray(progress.waiting_all)&&progress.waiting_all.length
      ?progress.waiting_all:(progress.waiting?[progress.waiting]:[])):[];
    const waitingAll=[...new Set(rawWait.filter(Boolean))];
    const waitingSet=new Set(waitingAll);
    if(!currentRoles.some(r=>r.name===selected)){
      selected=[waitingAll[0],progress.waiting,progress.role,currentRoles[0]?.name]
        .find(name=>currentRoles.some(r=>r.name===name))||'';
    }
    const selectedRole=currentRoles.find(r=>r.name===selected);
    const ws=$s('ws').value;
    $s('studio-path').textContent=ws||UI.t('本地工作区');
    $s('studio-path').title=ws;
    $s('studio-project').textContent=ws.split('/').filter(Boolean).pop()||UI.t('本地工作区');
    UI.text($s('studio-template'),$s('tpl').value||'正在读取模板');
    $s('studio-project-hint').textContent=$s('tpl').value;
    UI.text($s('studio-session-count'),currentRoles.length+' 个角色'+(waitingAll.length?` · ${waitingAll.length} 个待处理`:''));
    UI.text($s('studio-current-role'),waitingAll.length?waitingAll.join('、'):(progress.role||'当前没有派发'));
    const bar=$s('progbar');
    const decision=bar.querySelector(':scope > div');
    const summary=decision?[...bar.childNodes].filter(node=>node!==decision).map(node=>node.textContent).join(''):bar.textContent;
    $s('studio-current-status').textContent=summary||UI.t('未发现当前运行记录。');
    $s('studio-run-id').textContent=progress.run_id||'—';
    $s('studio-selected-session').textContent=selectedRole?.session||'—';
    $s('studio-attach-current').disabled=!selectedRole;
    $s('studio-all').classList.toggle('selected',!focused);
    $s('studio-focus').classList.toggle('selected',focused);
    rememberPositions();
    const terms=$s('terms');terms.classList.toggle('studio-focused',focused);
    currentRoles.forEach(r=>{
      const term=$s('t_'+r.name),card=term?.closest('.panel');
      if(!card)return;
      card.dataset.studioSelected=String(r.name===selected);
      card.dataset.studioRole=r.name;
      if(!card.querySelector('[data-studio-select]')){
        const b=document.createElement('button');b.type='button';b.dataset.studioSelect=r.name;
        b.className='studio-pane-focus';UI.text(b,'专注');UI.attr(b,'title','专注 '+r.name+' 的原有终端');
        card.querySelector('.phead').appendChild(b);
        const latest=document.createElement('button');latest.type='button';UI.text(latest,'到底部 ↓');
        latest.className='studio-pane-latest';UI.attr(latest,'title','显示最新输出和输入位置');
        latest.addEventListener('click',()=>{
          // 实时模式:滚 xterm;镜像/只读末屏快照:滚 pre(0.13.1 前此按钮对实时终端无效)
          const xt=(typeof XTERMS!=='undefined')&&XTERMS[r.session];
          if(xt&&xt.live){xt.term.scrollToBottom();return;}
          keepLatest(term);
        });card.querySelector('.phead').appendChild(latest);
        card.querySelector('.kin').addEventListener('click',e=>{if(e.target.closest('button'))keepLatest(term)});
        card.querySelector('.kin input').addEventListener('keydown',e=>{if(!e.isComposing&&e.keyCode!==229&&e.key==='Enter')keepLatest(term)});
      }
      observeTerminal(term);
      UI.attr(term,'aria-label',r.name+' 终端镜像');
    });
    restorePositions();
    const navLabel=$s('studio-flow')?.previousElementSibling;
    if(navLabel&&navLabel.classList&&navLabel.classList.contains('nav-label')){
      UI.text(navLabel,waitingAll.length?`当前派发 · 待处理 ${waitingAll.length}`:'当前派发');
    }
    const signature=JSON.stringify([currentRoles.map(r=>[r.name,r.cli,r.session]),progress.role,waitingAll,selected,UI.lang]);
    if(signature!==lastRoleSignature){
      lastRoleSignature=signature;
      const nav=$s('studio-flow');nav.replaceChildren();
      currentRoles.forEach((r,i)=>{
        const isWait=waitingSet.has(r.name);
        const b=document.createElement('button');b.type='button';
        b.className='flow-item'+(r.name===selected?' active':'')+(isWait?' waiting':'');
        b.dataset.studioSelect=r.name;
        const marker=document.createElement('span');marker.className='step-indicator';marker.textContent=isWait?'!':String(i+1).padStart(2,'0');
        const copy=document.createElement('div'),title=document.createElement('b'),detail=document.createElement('small');
        title.textContent=r.name;UI.text(detail,isWait?'需要人工处理':r.name===progress.role?'当前派发':r.cli);
        copy.append(title,detail);b.append(marker,copy);nav.appendChild(b);
      });
    }
  }
  document.addEventListener('click',e=>{
    const nav=e.target.closest('[data-studio-page]');if(nav){navigate(nav.dataset.studioPage);return}
    const pick=e.target.closest('[data-studio-select]');
    if(pick){selected=pick.dataset.studioSelect;focused=!!pick.closest('.panel');navigate('workbench');refresh();}
  });
  $s('studio-all').addEventListener('click',()=>{focused=false;refresh()});
  $s('studio-focus').addEventListener('click',()=>{focused=true;refresh()});
  $s('studio-attach-current').addEventListener('click',()=>{
    const r=roles.find(r=>r.name===selected);if(r)openTerm(r.session);
  });
  // Navigation never calls renderEditor / loadRoles and does not replace terminal nodes.
  addEventListener('hashchange',()=>navigate(location.hash.slice(1)));
  let scheduled=false;
  const schedule=()=>{if(scheduled)return;scheduled=true;requestAnimationFrame(()=>{scheduled=false;refresh()})};
  const observer=new MutationObserver(schedule);
  const paneObserver=new MutationObserver(records=>{
    for(const record of records)for(const node of record.removedNodes){
      if(node.nodeType===1)node.querySelectorAll('pre.term').forEach(term=>resizeObserver.unobserve(term));
    }
    schedule();
  });
  paneObserver.observe($s('terms'),{childList:true});
  observer.observe($s('progbar'),{childList:true,subtree:true});
  $s('tpl').addEventListener('change',schedule);$s('ws').addEventListener('change',schedule);
  UI.onChange(refresh);
  navigate(location.hash.slice(1));refresh();
})();
