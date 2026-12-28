/*
 * Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
 * SPDX-License-Identifier: LicenseRef-MITNC-1.1
 * Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
 * Original repository: https://github.com/cwanglab/cli-council
 */

/* Move the existing controls, rather than duplicating their state or event handlers. */
(() => {
  'use strict';
  const byId=id=>document.getElementById(id);
  const source=byId('studio-legacy');
  const interactive='input,textarea,select,button,[id],a[href],details,summary,[contenteditable],[onclick],[onchange],[onkeydown]';
  const move=(node,to)=>{if(node)byId(to).appendChild(node)};
  const moveId=(id,to)=>move(byId(id),to);
  const bar=source.querySelector('.bar');
  const sections=[...source.querySelectorAll(':scope > section')];
  if(!bar||sections.length!==4){
    byId('studio-extra-slot').append(source);
    byId('studio-extra-slot').prepend(document.createTextNode('界面结构发生变化，请使用原界面继续。'));
    return;
  }
  byId('appearance-trigger').before(byId('language-switch'));
  bar.querySelector('.studio-link').remove();
  moveId('st','studio-process-status');
  ['go','dryb','stopb','askb'].forEach(id=>{byId(id).classList.add('button');moveId(id,'studio-run-actions')});
  byId('go').classList.add('primary');
  ['resumeb','freshb'].forEach(id=>moveId(id,'studio-resume-actions'));
  moveId('tpl','studio-template-slot');
  moveId('ws','studio-workspace-slot');
  moveId('wspick','studio-workspace-slot');
  moveId('task','studio-task-slot');
  move(byId('ok').closest('.chk'),'studio-consent-slot');
  moveId('err','studio-notices');moveId('errx','studio-notices');moveId('manual','studio-notices');moveId('manualx','studio-notices');moveId('counts','studio-progress-slot');moveId('progbar','studio-progress-slot');
  moveId('unsent','studio-progress-slot');
  const edit=sections[0].querySelector('.edit');
  move(edit.querySelector(':scope > .row'),'studio-settings-slot');
  moveId('mdefs','studio-settings-slot');
  move(edit.querySelector('.coord'),'studio-coordinator-slot');
  const principles=byId('e_prin');move(principles.previousElementSibling,'studio-script-slot');move(principles,'studio-script-slot');
  moveId('rolecards','studio-roles-slot');
  const flow=byId('flowcards');
  const explanation=flow.previousElementSibling;
  if(!explanation.querySelector(interactive))explanation.textContent='发言剧本：每条是一次出场，同一角色可反复出现。填入终端不回车；单步执行会回车。手动操作记录在账本，但不计为自动 turn，也不产正式报告；运行中仍由后端拒绝注入。';
  move(explanation,'studio-script-slot');
  const addFlow=flow.nextElementSibling;move(flow,'studio-script-slot');move(addFlow,'studio-script-slot');
  const save=edit.querySelector('.savebar');
  for(const fn of ['addRole()','updateModels()']){
    const button=save.querySelector(`[onclick="${fn}"]`);move(button,'studio-role-actions');
  }
  move(save,'studio-template-save-slot');
  const raw=byId('rawtoml').closest('details');raw.classList.add('studio-source');move(raw,'studio-script-slot');
  move(sections[1],'studio-artifacts-slot');
  move(sections[2],'studio-feedback-slot');
  moveId('terms','studio-terminal-slot');
  moveId('termhint','studio-terminal-slot');
  const logs=source.querySelector('details.logs');logs.open=true;
  moveId('notes','studio-notes-slot');
  move(logs,'studio-history-slot');
  document.querySelector('.studio-app .statusbar').prepend(source.querySelector('.council-credit'));
  // Remaining nodes contain original headings / explanatory text, not controls.
  // Leave unexpected controls visible instead of silently dropping future additions.
  if(source.querySelector(interactive))move(source,'studio-extra-slot');
  else source.remove();
  byId('tpl').setAttribute('aria-label','当前模板');byId('ws').setAttribute('aria-label','工作区');byId('task').setAttribute('aria-label','本次任务');
  byId('e_prin').setAttribute('aria-label','全体统一原则');byId('rawtoml').setAttribute('aria-label','完整 TOML 源码');
})();
