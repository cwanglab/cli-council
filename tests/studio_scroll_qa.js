// Stress the real GUI with long fixture terminal output. No real CLI is involved.
async (page, base='http://127.0.0.1:8781') => {
  const results={viewports:[],checks:[],errors:[]};
  const check=(ok,msg)=>{if(!ok)throw Error(msg);results.checks.push(msg)};
  let terminalText=Array.from({length:250},(_,i)=>`line ${i+1}: `+'terminal-output '.repeat(12)).join('\n')+'\nINPUT_READY > ';
  page.on('pageerror',e=>results.errors.push(e.message));
  await page.request.post(base+'/__preview__/reset');
  await page.request.post(base+'/__preview__/state',{data:{running:false,progress:{role:null,waiting:null}}});
  await page.route('**/api/term?*',async route=>{
    await route.fulfill({json:{alive:true,text:terminalText,identity:'scroll fixture'}});
  });
  await page.setViewportSize({width:1440,height:900});
  // 本套件断言的是轮询镜像(pre)的滚动与布局;xterm 实时路径由 studio_browser_qa 覆盖。
  // noxterm=1 强制走镜像路径,避免 xterm 接管后 #t_* 隐藏导致选择器悬空(0.13.0)。
  await page.goto(base+'/studio?theme=graphite&noxterm=1');
  await page.waitForFunction(()=>document.getElementById('t_author')?.textContent.includes('INPUT_READY'));
  await page.locator('[data-studio-select="author"]').first().click();
  const term=page.locator('#t_author');
  const bottom=()=>term.evaluate(e=>e.scrollHeight-e.clientHeight-e.scrollTop<=2);
  for(const [width,height] of [[320,568],[390,844],[844,390],[768,1024],[1024,600],[1440,900],[1920,1080],[2560,914],[3440,1440]]){
    console.log(`Scroll viewport ${width}x${height}`);
    await page.setViewportSize({width,height});
    await page.locator('#studio-all').click();
    await term.scrollIntoViewIfNeeded();
    check(await term.evaluate(e=>e.scrollHeight>e.clientHeight+100),`${width}x${height}: terminal retains a bounded internal scroll area`);
    await term.evaluate(e=>e.scrollTop=0);
    const rect=await term.boundingBox();
    await page.mouse.move(Math.min(width-5,rect.x+rect.width/2),Math.max(5,Math.min(height-5,(Math.max(0,rect.y)+Math.min(height,rect.y+rect.height))/2)));
    // Wheel dispatch does not await scrolling, and engines may cap one gesture.
    // Exercise repeated real wheel input instead of assuming one huge delta wins.
    for(let gesture=0;gesture<80&&!await bottom();gesture++){
      const before=await term.evaluate(e=>e.scrollTop);
      await page.mouse.wheel(0,1000);
      await page.waitForFunction(previous=>{
        const e=document.getElementById('t_author');
        return e.scrollTop>previous||e.scrollHeight-e.clientHeight-e.scrollTop<=2;
      },before,{timeout:2000});
    }
    check(await bottom(),`${width}x${height}: mouse wheel reaches terminal bottom`);
    const pane=page.locator('.panel[data-studio-role="author"]');
    await pane.locator('details summary').click();
    const marker=`typed-${width}x${height}`;
    await page.locator('#k_author').fill(marker);
    await Promise.all([
      page.waitForResponse(r=>r.url().endsWith('/api/keys')&&r.request().method()==='POST'),
      pane.locator('button[onclick^="sendText"]').click()
    ]);
    const requests=await(await page.request.get(base+'/__preview__/requests')).json();
    check(requests.some(r=>r.path==='/api/keys'&&r.body.text===marker),`${width}x${height}: rescue input is submitted`);
    terminalText+='\necho: '+marker+'\nINPUT_READY > ';
    await page.waitForFunction(m=>document.getElementById('t_author').textContent.includes('echo: '+m),marker);
    check(await bottom(),`${width}x${height}: latest input remains in view after opening rescue input`);
    await pane.locator('details summary').click();
    await page.locator('#studio-focus').click();
    await term.evaluate(e=>e.scrollTop=e.scrollHeight);
    check(await bottom(),`${width}x${height}: focused terminal bottom reachable`);
    await page.locator('#studio-all').click();
    for(const tab of ['workbench','script','roles','artifacts','history','settings','feedback']){
      await page.locator('.main-nav [data-studio-page="'+tab+'"]').click();
      check(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${width}x${height}: ${tab} page fits width`);
      await page.locator('.statusbar').scrollIntoViewIfNeeded();
      check(await page.locator('.statusbar').evaluate(e=>{const r=e.getBoundingClientRect();return r.bottom<=innerHeight+2&&r.top>=-2}),`${width}x${height}: ${tab} page footer reachable`);
      if(tab==='script'||tab==='roles'||tab==='settings'){
        await page.locator('button[onclick="saveTpl()"] ').scrollIntoViewIfNeeded();
        check(await page.locator('button[onclick="saveTpl()"] ').evaluate(e=>{const r=e.getBoundingClientRect();return r.top>=0&&r.bottom<=innerHeight}),`${width}x${height}: ${tab} save button reachable`);
      }
    }
    await page.locator('.main-nav [data-studio-page="workbench"]').click();
    results.viewports.push([width,height]);
  }
  for(const width of [1201,1280,1440]){
    await page.setViewportSize({width,height:900});
    const other=page.locator('.panel[data-studio-role="reviewer"]');
    await other.locator('details summary').click();
    for(const control of await other.locator('.kin input,.kin button').all()){
      await control.scrollIntoViewIfNeeded();
      check(await control.evaluate(e=>{
        const c=e.getBoundingClientRect(),p=e.closest('.panel').getBoundingClientRect();
        return c.top>=p.top&&c.bottom<=p.bottom&&c.left>=p.left&&c.right<=p.right;
      }),`${width}px: nonselected terminal rescue control is not clipped`);
    }
    await other.locator('details summary').click();
  }
  await page.setViewportSize({width:1440,height:900});
  await term.scrollIntoViewIfNeeded();
  await term.evaluate(e=>e.scrollTop=100);
  await page.waitForFunction(()=>document.getElementById('t_author').scrollTop===100);
  // Allow the scroll event to record user intent before changing geometry.
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  await page.setViewportSize({width:1024,height:600});
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  check(await term.evaluate(e=>e.scrollTop>0&&e.scrollTop<200),'Resize preserves the reader’s position in terminal history');
  await page.locator('.main-nav [data-studio-page="script"]').click();
  await page.waitForResponse(r=>r.url().includes('/api/term?session=ccpreview_author'));
  await page.locator('.main-nav [data-studio-page="workbench"]').click();
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  check(await term.evaluate(e=>e.scrollTop>0&&e.scrollTop<200),'Navigation during polling preserves terminal history position');
  await term.evaluate(e=>{
    const range=document.createRange();range.selectNodeContents(e);
    getSelection().removeAllRanges();getSelection().addRange(range);
  });
  await page.setViewportSize({width:1440,height:900});
  check(await page.evaluate(()=>!getSelection().isCollapsed),'Resize preserves terminal text selection');
  await page.evaluate(()=>getSelection().removeAllRanges());
  await page.locator('.panel[data-studio-role="author"] .studio-pane-latest').click();
  check(await bottom(),'Explicit bottom button returns to the input position');
  // Previous run's selected role need not exist in the newly loaded template.
  const template=await(await page.request.get(base+'/api/template?name=pair-review.toml')).json();
  template.coordinator.enabled=false;
  template.roles.forEach((r,i)=>r.name='different'+i);
  template.flow=template.flow.map((f,i)=>({...f,role:template.roles[i%template.roles.length].name}));
  await page.request.post(base+'/api/template',{data:{name:'different-roles.toml',data:template}});
  await page.request.post(base+'/__preview__/state',{data:{progress:{role:'reviewer',waiting:'reviewer'}}});
  await page.locator('#studio-focus').click();
  await page.waitForFunction(()=>[...document.getElementById('tpl').options].some(o=>o.value==='different-roles.toml'));
  await page.locator('#tpl').selectOption('different-roles.toml');
  await page.locator('#t_different0').waitFor();
  check(await page.locator('#terms .panel:visible').count()===1,'Different-template focus falls back to an existing role');
  check(await page.locator('#studio-selected-session').textContent()==='ccpreview_different0','Attach target follows the new template');
  check(results.errors.length===0,'No script errors during viewport stress');
  await page.unroute('**/api/term?*');
  return results;
}
