/*
 * Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
 * SPDX-License-Identifier: LicenseRef-MITNC-1.1
 * Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
 * Original repository: https://github.com/cwanglab/cli-council
 */

/* Independent appearance controls. They never recreate terminals or reset drafts. */
(() => {
  'use strict';
  const palettes = [
    {id:'cloud',name:'云白蓝',tag:'原版方向 · 清晰轻盈',colors:['#f5f6f8','#ffffff','#fbfbfc','#dce1e9','#3b5ccc','#171d28']},
    {id:'sage',name:'雾松绿',tag:'柔和自然 · 阅读与研究',colors:['#f2f4ef','#fcfdf9','#f7f9f3','#d5dfd3','#2e6b54','#18221e']},
    {id:'sand',name:'暖砂',tag:'暖纸与铜色 · 文档工作室',colors:['#f7f1e8','#fffcf7','#faf5ed','#e1d4c4','#9a512e','#24201e']},
    {id:'graphite',name:'石墨黑',tag:'中性深色 · 终端优先',colors:['#16191e','#20242b','#1b1f25','#3c434f','#b9c7df','#111419']},
    {id:'midnight',name:'午夜蓝',tag:'深蓝底色 · 层次更鲜明',colors:['#101827','#19243a','#141e31','#354966','#a4b9ff','#0d1421']}
  ];
  const key='council-studio-theme-v1';
  const valid=id=>palettes.some(p=>p.id===id);
  const url=new URL(location.href);
  let initial=url.searchParams.get('theme');
  if(!valid(initial)) {try {initial=localStorage.getItem(key)} catch {initial='cloud'}}
  if(!valid(initial))initial='cloud';
  document.documentElement.dataset.theme=initial;
  document.addEventListener('DOMContentLoaded',()=>{
    const dialog=document.getElementById('appearance-modal');
    const status=document.getElementById('appearance-status');
    const options=document.getElementById('theme-options');
    if(!dialog||!options)return;
    const miniature=p=>`<span class="palette-mini" aria-hidden="true" style="${['bg','paper','side','line','accent','terminal'].map((k,i)=>`--preview-${k}:${p.colors[i]}`).join(';')}"><span class="palette-mini-side"><i></i><i></i><i></i><i></i></span><span class="palette-mini-main"><span class="palette-mini-title"><i></i><em></em></span><span class="palette-mini-terminal"><i></i><i></i><i></i></span><span class="palette-mini-inspector"></span></span></span>`;
    options.innerHTML=palettes.map(p=>`<button type="button" class="theme-option" data-theme-choice="${p.id}" aria-pressed="false" aria-label="${p.name}配色">${miniature(p)}<b>${p.name}</b><small>${p.tag}</small></button>`).join('');
    function reflect(id){
      const p=palettes.find(p=>p.id===id);
      document.getElementById('appearance-current').textContent=p.name;
      options.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.themeChoice===id)));
      document.getElementById('appearance-trigger').setAttribute('aria-label',`切换配色，当前${p.name}`);
    }
    function select(id){
      if(!valid(id))return;
      document.documentElement.dataset.theme=id;
      reflect(id);
      try {
        localStorage.setItem(key,id);
        status.textContent='配色偏好已保存在这个浏览器；模板修改仍需点击保存模板或保存源码。';
      } catch {status.textContent='当前环境不允许保存偏好；本页已应用，重新打开可用地址中的 theme 参数恢复。'}
      const next=new URL(location.href);next.searchParams.set('theme',id);
      try {history.replaceState(null,'',next.href)} catch {}
    }
    reflect(initial);
    document.getElementById('appearance-trigger').addEventListener('click',()=>dialog.showModal());
    options.addEventListener('click',e=>{
      const button=e.target.closest('[data-theme-choice]');
      if(button)select(button.dataset.themeChoice);
    });
    dialog.querySelectorAll('[data-appearance-close]').forEach(b=>b.addEventListener('click',()=>dialog.close()));
    dialog.addEventListener('click',e=>{
      if(e.target!==dialog)return;
      const r=dialog.getBoundingClientRect();
      if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close();
    });
  });
})();
