// xterm live-terminal path (0.13.0): vendored assets, SSE upgrade, guarded input mapping.
// The legacy polling-mirror path is covered by studio_browser_qa / studio_scroll_qa (noxterm=1).
// Fixture only; no real CLI or tmux is started.
async (page, base='http://127.0.0.1:8781') => {
  const result={checks:[],errors:[]};
  const check=(ok,message)=>{if(!ok)throw Error(message);result.checks.push(message)};
  const post=(path,data={})=>page.request.post(base+path,{data});
  const calls=async()=>await(await page.request.get(base+'/__preview__/requests')).json();
  const last=async path=>(await calls()).filter(c=>c.path===path).at(-1);
  const afterPost=async(path,action)=>{
    const [response]=await Promise.all([
      page.waitForResponse(r=>r.request().method()==='POST'&&r.url()===base+path),
      action(),
    ]);
    await response.finished();
    return response;
  };
  page.on('pageerror',e=>result.errors.push(e.message));
  const vendor=await page.request.get(base+'/vendor/xterm.js');
  check(vendor.status()===200&&(vendor.headers()['content-type']||'').includes('javascript'),
    'Vendored xterm.js is served by the whitelist route');
  await post('/__preview__/reset');
  await page.setViewportSize({width:1440,height:1120});
  await page.goto(base+'/studio?theme=sage');
  await page.waitForFunction(()=>document.querySelectorAll('#terms .xterm').length===3,null,{timeout:15000});
  check(true,'All three terminals upgraded to the xterm live stream');
  check(await page.locator('#x_reviewer').isVisible()&&!(await page.locator('#t_reviewer').isVisible()),
    'xterm host replaces the polling mirror once live');
  await page.waitForFunction(
    ()=>document.querySelector('#x_reviewer .xterm-rows')?.textContent.includes('Permission required'));
  check(true,'Live stream content reached the xterm buffer');
  // 0.13.1/0.13.2: 宿主必须装下全部行(末行可见)且整屏不横向裁切;测量是异步的,必须等待。
  await page.waitForFunction(()=>{
    const host=document.getElementById('x_reviewer');
    const rowsEl=host.querySelector('.xterm-rows');
    if(!rowsEl)return false;
    const rw=rowsEl.getBoundingClientRect().width;   // transform 缩放后的可视宽度
    if(rw>host.clientWidth+2)return false;                              // 右不裁
    const rows=rowsEl.querySelectorAll(':scope > div');
    const last=rows[rows.length-1];
    if(!last)return false;
    const lr=last.getBoundingClientRect(),hr=host.getBoundingClientRect();
    return lr.bottom<=hr.bottom+2;                                      // 底不裁
  });
  check(true,'xterm host fits the whole pane: bottom row visible, no horizontal clipping');
  const tBefore=await page.evaluate(()=>document.querySelector('#x_reviewer .xterm').style.transform);
  await page.setViewportSize({width:900,height:1000});
  await page.waitForFunction(t=>document.querySelector('#x_reviewer .xterm').style.transform!==t,tBefore);
  check(true,'xterm scale follows the container width');
  await page.setViewportSize({width:1440,height:1120});
  await page.waitForFunction(t=>document.querySelector('#x_reviewer .xterm').style.transform===t,tBefore);
  check(true,'xterm scale restores when the container widens');
  await page.locator('#x_reviewer .xterm').click();
  await afterPost('/api/keys',()=>page.keyboard.press('y'));
  check((await last('/api/keys')).body.text==='y'&&(await last('/api/keys')).body.enter===false,
    'xterm printable input flows through the guarded /api/keys');
  await afterPost('/api/keys',()=>page.keyboard.press('Enter'));
  check((await last('/api/keys')).body.key==='Enter','xterm Enter maps to the original key contract');
  await afterPost('/api/keys',()=>page.keyboard.press('ArrowDown'));
  check((await last('/api/keys')).body.key==='Down','xterm arrows map to the original key contract');
  await afterPost('/api/keys',()=>page.keyboard.press('Control+c'));
  check((await last('/api/keys')).body.key==='C-c','xterm Ctrl+C maps to the original key contract');
  await page.locator('#x_reviewer .xterm').evaluate(e=>{window.__xt=e;return true});
  await page.locator('.main-nav [data-studio-page="history"]').click();
  await page.locator('.main-nav [data-studio-page="workbench"]').click();
  check(await page.locator('#x_reviewer .xterm').evaluate(e=>e===window.__xt),
    'Page navigation preserves the live xterm instance');
  // 0.14.0: 同页切换角色不得把页面弹回顶部(用户实测痛点);先把视口调矮制造滚动空间
  await page.setViewportSize({width:1440,height:700});
  await page.evaluate(()=>window.scrollTo(0,400));
  await page.locator('#studio-flow [data-studio-select]').nth(1).click();
  await page.waitForTimeout(300);
  check(await page.evaluate(()=>window.scrollY)>200,
    'Switching roles on the same page keeps the scroll position');
  await page.setViewportSize({width:1440,height:1120});
  // 0.14.0: 视图控制条——布局切换与手动缩放
  check(await page.locator('#viewbar').isVisible(),'View controls (layout/zoom) are present');
  const scaleOf=()=>page.evaluate(()=>{const m=document.querySelector('#x_reviewer .xterm').style.transform;
    const v=parseFloat(m.replace('scale','').replace('matrix','').replace(/[()]/g,'').split(',')[0]);return isNaN(v)?1:v;});
  const s0=await scaleOf();
  await page.locator('#vl_1col').click();
  await page.waitForFunction(s=>{const m=document.querySelector('#x_reviewer .xterm').style.transform;
    const v=parseFloat(m.replace('scale','').replace('matrix','').replace(/[()]/g,'').split(',')[0]);return (isNaN(v)?1:v)>s+0.05;},s0);
  check(true,'Single-column layout widens the terminal (scale up)');
  const cols1=await page.evaluate(()=>getComputedStyle(document.getElementById('terms')).gridTemplateColumns);
  check(!cols1.trim().includes(' '),'Single-column layout collapses the grid to one track');
  await page.locator('#vl_auto').click();
  await page.waitForFunction(s=>{const m=document.querySelector('#x_reviewer .xterm').style.transform;
    const v=parseFloat(m.replace('scale','').replace('matrix','').replace(/[()]/g,'').split(',')[0]);return (isNaN(v)?1:v)<=s+0.05;},s0);
  check(true,'Auto layout restores the responsive grid');
  await page.locator('#vz_in').click();
  await page.waitForFunction(s=>{const m=document.querySelector('#x_reviewer .xterm').style.transform;
    const v=parseFloat(m.replace('scale','').replace('matrix','').replace(/[()]/g,'').split(',')[0]);return (isNaN(v)?1:v)>s+0.02;},s0);
  check(await page.locator('#vzoom').textContent()==='110%','Manual zoom scales the terminal to 110%');
  await page.reload({waitUntil:'domcontentloaded'});
  await page.waitForFunction(()=>document.querySelectorAll('#terms .xterm').length===3,null,{timeout:15000});
  check(await page.locator('#vzoom').textContent()==='110%','Zoom preference persists across reload');
  await page.locator('#vz_reset').click();
  check(await page.locator('#vzoom').textContent()==='100%','Reset restores default zoom');
  // 「要你处理」里点角色名:切到终端页,焦点进它的实时终端,能直接作答。2026-09-30 Mac 实测:
  // focusRole 去 focus 没有 tabindex 的 #x_reviewer 容器,焦点根本没进终端(留在链接上 / body 上)。
  await page.locator('.main-nav [data-studio-page="script"]').click();
  await page.locator('#counts a',{hasText:'reviewer'}).click();
  await page.waitForTimeout(800);
  check(await page.evaluate(()=>document.querySelector('.main-nav [aria-current="page"]')?.dataset.studioPage==='workbench'
    &&!!document.activeElement?.closest('#x_reviewer')),'Needs-you link opens the terminal page and focuses the live terminal');
  check(result.errors.length===0,'No browser script errors');
  return result;
}
