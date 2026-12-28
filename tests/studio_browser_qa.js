// Playwright callback. Use a separate tests.studio_preview port from the user's preview.
// Artifacts are saved under the caller's output/playwright directory.
async (page, base='http://127.0.0.1:8781', lang='en') => {
  const zh=lang==='zh';
  const result={checks:[],errors:[]};
  const check=(ok,message)=>{if(!ok)throw Error(message);result.checks.push(message)};
  const post=(path,data={})=>page.request.post(base+path,{data});
  const calls=async()=>await(await page.request.get(base+'/__preview__/requests')).json();
  const last=async path=>(await calls()).filter(c=>c.path===path).at(-1);
  // A click completing does not imply that its fetch has reached the server.
  // Register the exact response wait first so every engine observes the same
  // completed POST before inspecting fixture records or triggering another action.
  const afterPost=async(path,action)=>{
    const [response]=await Promise.all([
      page.waitForResponse(r=>r.request().method()==='POST'&&r.url()===base+path),
      action(),
    ]);
    await response.finished();
    return response;
  };
  const clickPost=(path,selector)=>afterPost(path,()=>page.locator(selector).click());
  page.on('pageerror',e=>result.errors.push(e.message));
  await post('/__preview__/reset',{lang});
  await page.setViewportSize({width:1440,height:1120});
  // 本套件断言轮询镜像(pre)路径;xterm 实时路径由 studio_xterm_qa 覆盖(0.13.0)。
  await page.goto(base+'/studio?theme=sage&noxterm=1&lang='+lang);
  await page.locator('#t_reviewer').waitFor();
  await page.waitForFunction(()=>document.getElementById('t_reviewer').textContent.includes('Permission required'));
  check(await page.title()===(zh?'[模拟预览] Cli-Council — 工作台':'[Preview] Cli-Council — Studio'),'Product name is Cli-Council');
  check(await page.locator('#terms .panel').count()===3,'All three original terminals are present');
  check(await page.locator('#studio-extra-slot').innerText()==='','No original controls were left unplaced');
  check(await page.evaluate(()=>document.documentElement.scrollWidth===innerWidth),'Desktop page fits');
  check((await calls()).length===0,'Initial render issues no POST');
  await page.locator('.main-nav [data-studio-page="script"]').click();
  await page.locator('#fp0').fill('UNSAVED prompt retained across navigation and color changes');
  await page.locator('#appearance-trigger').click();
  await page.locator('[data-theme-choice="graphite"]').click();
  await page.keyboard.press('Escape');
  await page.locator('.main-nav [data-studio-page="roles"]').click();
  await page.locator('.main-nav [data-studio-page="script"]').click();
  check((await page.locator('#fp0').inputValue()).startsWith('UNSAVED'),'Navigation and theme preserve unsaved prompt');
  check((await calls()).length===0,'Navigation and theme issue no POST');
  await clickPost('/api/inject','#flowcards button[onclick="inject(0,false)"]');
  check((await last('/api/inject')).status===409,'Running task still rejects manual prompt injection');
  await page.waitForFunction(text=>document.getElementById('err').textContent.includes(text),zh?'运行中':'run is active');
  check(true,'Backend errors remain visible');
  await clickPost('/api/stop','#stopb');
  await page.waitForFunction(()=>!document.getElementById('go').disabled);
  check((await last('/api/stop')).body.workspace==='/demo/cli-council/workspace','Stop uses current workspace');
  await clickPost('/api/inject','#flowcards button[onclick="inject(0,false)"]');
  check((await last('/api/inject')).body.submit===false,'Fill does not submit');
  check((await last('/api/inject')).body.text.startsWith('UNSAVED'),'Fill uses current unsaved prompt');
  await clickPost('/api/inject','#flowcards button[onclick="inject(0,true)"]');
  check((await last('/api/inject')).body.submit===true,'Single step explicitly submits');
  await page.locator('button[onclick="addFlow()"] ').click();
  check(await page.locator('#flowcards .rc').count()===5,'Add repeated appearance');
  await page.locator('#fc4 button[onclick="fmv(4,-1)"]').click();
  await page.locator('#fc3 button[onclick*="T.flow.splice"]').click();
  check(await page.locator('#flowcards .rc').count()===4,'Reorder and remove appearance');
  await clickPost('/api/template','button[onclick="saveTpl()"]');
  await page.waitForFunction(text=>document.getElementById('err').textContent.includes(text),zh?'已保存 ✓':'Saved ✓');
  const saved=await last('/api/template');
  check(saved.body.data.flow.length===4&&saved.body.data.flow[0].prompt.startsWith('UNSAVED'),'Original template save carries edited flow');
  check(saved.body.data.council.ready_timeout===90&&saved.body.data.council.jitter_seconds===10,'Hidden known template fields retained');
  await page.locator('.studio-source summary').click();
  const raw=await page.locator('#rawtoml').inputValue();
  await page.locator('#rawtoml').fill('extra_fixture_field = "preserve in source"\n'+raw);
  await page.locator('.main-nav [data-studio-page="workbench"]').click();
  await page.locator('.main-nav [data-studio-page="script"]').click();
  check((await page.locator('#rawtoml').inputValue()).startsWith('extra_fixture_field'),'Raw source survives navigation');
  await clickPost('/api/template_raw','button[onclick="saveRaw()"]');
  check((await last('/api/template_raw')).body.text.startsWith('extra_fixture_field'),'Full TOML source submitted intact');
  await page.locator('#saveas').fill('gui-review');
  await clickPost('/api/template','button[onclick="saveAs()"]');
  await page.waitForFunction(()=>document.getElementById('tpl').value==='gui-review.toml');
  await page.locator('#saveas').fill('gui-reviewed');
  await clickPost('/api/template_rename','button[onclick="renameTpl()"]');
  await page.waitForFunction(()=>document.getElementById('tpl').value==='gui-reviewed.toml');
  check((await last('/api/template_rename')).body.new==='gui-reviewed.toml','Save-as and rename remain available');
  await page.locator('.main-nav [data-studio-page="roles"]').click();
  await page.locator('#rolecards .rc').first().locator('textarea').fill('Edited role responsibility');
  await page.locator('#c_prompt').fill('Edited coordinator briefing');
  await clickPost('/api/template','button[onclick="saveTpl()"]');
  check((await last('/api/template')).body.data.roles[0].prompt==='Edited role responsibility','Role prompt saved through original editor');
  check((await last('/api/template')).body.data.coordinator.prompt==='Edited coordinator briefing','Coordinator configuration retained');
  await page.locator('.main-nav [data-studio-page="workbench"]').click();
  await page.locator('[data-studio-select="author"]').first().click();
  await page.locator('#studio-focus').click();
  check(await page.locator('#terms .panel:visible').count()===1,'Focus shows one existing pane');
  await page.locator('#studio-all').click();
  check(await page.locator('#terms .panel:visible').count()===3,'All panes can be restored');
  const originalNode=await page.locator('#t_author').evaluate(e=>{window.__originalPane=e;return e.id});
  await afterPost('/api/keys',()=>page.locator('#t_author').press('ArrowDown'));
  check((await last('/api/keys')).body.key==='Down'&&(await last('/api/keys')).body.session==='ccpreview_author','Keyboard uses original session and key contract');
  await clickPost('/api/open','#studio-attach-current');
  check((await last('/api/open')).body.session==='ccpreview_author','System terminal opens selected original session');
  await page.locator('.main-nav [data-studio-page="history"]').click();
  await page.locator('.main-nav [data-studio-page="workbench"]').click();
  check(await page.locator('#'+originalNode).evaluate(e=>e===window.__originalPane),'Navigation preserves the actual terminal DOM node');
  await page.locator('#t_author').evaluate(el=>{
    const range=document.createRange();range.selectNodeContents(el);
    const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
  });
  await page.waitForFunction(text=>document.getElementById('p_author').textContent.includes(text),zh?'选区':'Text selected');
  check(await page.evaluate(()=>!getSelection().isCollapsed),'Terminal polling preserves text selection');
  await page.evaluate(()=>getSelection().removeAllRanges());
  await page.locator('#studio-page-workbench button[onclick="copyTerm(\'author\')"]').click();
  await page.waitForFunction(zh=>(zh?/复制|全选/:/Copied|All selected/).test(document.getElementById('p_author').textContent),zh);
  check(true,'Original copy and clipboard fallback remain usable');
  await page.evaluate(()=>getSelection().removeAllRanges());
  await page.locator('#task').fill('Fixture run');
  await page.locator('#ok').uncheck();
  await clickPost('/api/run','#go');
  check((await last('/api/run')).body.confirm===false&&(await last('/api/run')).status===400,'Real-CLI confirmation is not bypassed');
  await page.locator('#ok').check();
  await clickPost('/api/run','#go');
  check((await last('/api/run')).body.confirm===true,'Start retains explicit confirmation payload');
  await clickPost('/api/stop','#stopb');
  await page.locator('#resumeb').waitFor({state:'visible'});
  await clickPost('/api/resume','#resumeb');
  check((await last('/api/resume')).body.template==='gui-reviewed.toml','Resume uses original template and workspace');
  await clickPost('/api/stop','#stopb');
  await page.locator('.main-nav [data-studio-page="artifacts"]').click();
  await clickPost('/api/openws','button[onclick="openWS(\'run\')"]');
  check((await last('/api/openws')).body.path.includes('.council/runs'),'Actual run directory entry remains connected');
  // 0.12.0 in-browser artifact viewer (review item #2): click-to-open, toggle-to-collapse
  await page.locator('#files a').first().waitFor();
  check(await page.locator('#files a').count()===2,'Only files (not directories) are clickable');
  await page.locator('#files a',{hasText:'report-draft.md'}).click();
  await page.waitForFunction(text=>document.getElementById('fileview').textContent.includes(text),zh?'报告初稿':'Report draft');
  check(await page.locator('#fileviewbar').isVisible(),'Artifact content opens in page');
  check((await page.locator('#fileview').innerText()).includes(zh?'fixture 正文':'fixture text'),'Viewer shows the actual file body');
  await page.locator('#files a',{hasText:'report-draft.md'}).click();
  check(await page.locator('#fileviewbar').isHidden(),'Clicking the same file collapses the viewer');
  await page.locator('.main-nav [data-studio-page="feedback"]').click();
  await page.locator('#fbtext').fill('GUI integration fixture feedback');
  await clickPost('/api/feedback','#fbsend');
  check((await last('/api/feedback')).body.text==='GUI integration fixture feedback','Feedback remains connected');
  // Independent screenshots of default fixture state, without affecting a real run.
  await post('/__preview__/reset',{lang});
  await page.goto(base+'/studio?theme=sage&noxterm=1&lang='+lang);
  await page.waitForFunction(()=>document.getElementById('t_reviewer')?.textContent.includes('Permission required'));
  await page.screenshot({path:'output/playwright/'+lang+'-cli-council-studio-workbench.png',fullPage:true});
  await page.locator('.main-nav [data-studio-page="script"]').click();
  await page.screenshot({path:'output/playwright/'+lang+'-cli-council-studio-script.png',fullPage:true});
  await page.setViewportSize({width:390,height:844});
  for(const name of ['script','roles','artifacts','history','settings','feedback','workbench']){
    await page.locator('.main-nav [data-studio-page="'+name+'"]').click();
    check(await page.evaluate(()=>document.documentElement.scrollWidth===innerWidth),'Mobile '+name+' fits');
  }
  await page.screenshot({path:'output/playwright/'+lang+'-cli-council-studio-mobile.png',fullPage:true});
  await page.locator('#appearance-trigger').click();
  await page.locator('[data-theme-choice="graphite"]').click();
  await page.keyboard.press('Escape');
  await page.setViewportSize({width:1440,height:1120});
  await page.screenshot({path:'output/playwright/'+lang+'-cli-council-studio-graphite.png',fullPage:true});
  check(result.errors.length===0,'No browser script errors');
  return result;
}
