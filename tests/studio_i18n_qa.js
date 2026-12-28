/*
 * Copyright (c) 2026 cwanglab (https://cwanglab.github.io)
 * SPDX-License-Identifier: LicenseRef-MITNC-1.1
 * Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
 * Original repository: https://github.com/cwanglab/cli-council
 */

// Run only against tests.studio_preview via studio_headless_qa.cjs.
async (page, base) => {
  const result = {checks: [], errors: []};
  const check = (ok, message) => {
    if (!ok) throw Error(message);
    result.checks.push(message);
  };
  page.on('pageerror', error => result.errors.push(error.message));
  const post = async (route, data) => {
    const res = await page.request.post(base + '/__preview__/' + route, {data});
    if (!res.ok()) throw Error('Fixture setup failed: ' + route);
  };
  const reset = lang => post('reset', {lang});
  const state = async (progress, running=true) => {
    await post('state', {running, progress});
    await page.evaluate(() => tickState());
  };
  const views = {terminals:'workbench', playbook:'script', roles:'roles',
    artifacts:'artifacts', logs:'history', config:'settings', feedback:'feedback'};
  const sizes = [[320,568],[390,844],[480,640],[650,800],[768,1024],[844,390],
    [1024,600],[1440,900],[1920,1080],[2560,914],[3440,1440]];
  const toggle = lang => page.locator('[data-lang="' + lang + '"]').click();
  const credit = page.locator('footer .council-credit');
  const site = credit.locator('a');
  async function verifyCredit(label) {
    check(await credit.isVisible() &&
      await credit.innerText() === 'Cli-Council 0.17.4 · cwanglab · MITNC-1.1',
      label + ' shows the release, lab and license in the footer');
    check(await site.isVisible() && await site.evaluate(a =>
      a.textContent === 'cwanglab' && a.getAttribute('href') === 'https://cwanglab.github.io' &&
      a.target === '_blank' && a.relList.contains('noopener') && a.relList.contains('noreferrer') &&
      getComputedStyle(a).color === getComputedStyle(a.parentElement).color &&
      getComputedStyle(a).textDecorationLine === 'none'),
      label + ' keeps the muted lab link visible with safe new-tab attributes');
  }
  async function open(path, lang) {
    await page.goto(base + path);
    await page.waitForFunction(() => document.querySelector('#x_reviewer .xterm-rows')
      ?.textContent.includes('Permission required'));
    await page.waitForFunction(() => document.querySelector('#counts a'));
    check(await page.locator('html').getAttribute('lang') === (lang === 'en' ? 'en' : 'zh-CN'),
      path + ' applies the expected document language');
    check(await page.locator('[data-lang="' + lang + '"]').getAttribute('aria-pressed') === 'true',
      path + ' indicates the active language');
    check(await page.locator('#go').innerText() === (lang === 'en' ? '▶ Start (Auto)' : '▶ 启动(全自动)'),
      path + ' renders the correct primary action');
    await verifyCredit(path + ' ' + lang);
  }
  async function verify(label, lang) {
    const info = await page.evaluate(() => {
      const doc = document.documentElement;
      const boxes = ['#language-switch', '.topbar', '.main-nav'].map(sel=>document.querySelector(sel)).filter(Boolean);
      const clipped = boxes.filter(el=>el.scrollWidth>el.clientWidth+1 || el.scrollHeight>el.clientHeight+1);
      // Include native select choices, help text and the document title. The
      // language selector has two native input buttons with fixed endonyms.
      const strings = [document.title, document.body.innerText];
      for (const el of document.querySelectorAll('[placeholder],[aria-label],[title],option,optgroup')) {
        for (const name of ['title','aria-label','placeholder','label']) strings.push(el.getAttribute(name));
        if (el.tagName === 'OPTION') strings.push(el.textContent);
      }
      return {overflow:doc.scrollWidth-innerWidth, clipped:clipped.map(el=>el.className||el.id),
        stray:strings.join('\n').split('\n').filter(s=>/[\u4e00-\u9fff]/.test(s)).slice(0,4)};
    });
    check(info.overflow === 0 && !info.clipped.length, label + ' fits the viewport ' + JSON.stringify(info));
    if (lang === 'en') check(!info.stray.length, label + ' contains no CJK chrome ' + JSON.stringify(info.stray));
  }
  const pause = {why:'feedback', source:'role', pause_id:'feedback-1', role:'reviewer',
    reason:'reviewer 等你反馈:Ready for review?', question:'Ready for review?', report:'report-draft.md',
    excerpt:'First draft complete.', options:['feedback','continue','stop']};
  for (const path of ['/studio', '/']) {
    const studio = path === '/studio';
    for (const query of ['', '?lang=en', '?lang=zh']) {
      const lang = query === '?lang=zh' ? 'zh' : 'en';
      await reset(lang);
      if (query) await page.evaluate(l=>localStorage.setItem('cli-council-lang', l),lang==='en'?'zh':'en');
      await open(path + query, lang);
      if (studio) {
        await page.locator('#appearance-trigger').click();
        check(await page.locator('[data-theme-choice=graphite] b').innerText() ===
          (lang==='en'?'Graphite':'石墨黑'), 'Theme choices follow ' + lang);
        await verify('Appearance ' + query, lang);
        if (!query) {
          for (const theme of ['sage','sand','graphite','midnight','cloud']) {
            await page.locator('[data-theme-choice="' + theme + '"]').click();
            await verifyCredit('Studio ' + theme);
          }
        }
        await page.keyboard.press('Escape');
      }
      if (!query) {
        await site.hover();
        check(await site.evaluate(a => getComputedStyle(a).textDecorationLine === 'underline'),
          path + ' underlines the lab link on hover');
        await page.mouse.move(0, 0);
      }
      const pages = studio ? Object.keys(views) : ['classic'];
      for (const [width,height] of sizes) {
        await page.setViewportSize({width,height});
        await verifyCredit(path + query + ' at ' + width + 'px');
        for (const name of pages) {
          if (studio) {
            await page.evaluate(name=>{location.hash=name;}, name);
            await page.locator('#studio-page-' + views[name]).waitFor({state:'visible'});
          }
          await verify((query || 'default') + ' ' + name + ' ' + width + '×' + height, lang);
        }
      }
      await state({state:'running', step:2, role:'author', waiting:null, flow_index:1, elapsed:47});
      check((await page.locator('#progbar').innerText()).includes(lang==='en'?
        'Step 2 · author running · step 2/4 · 0m47s':'第 2 步 · author 正在执行 · 剧本第 2/4 条 · 已 0分47秒'),
        'Step, role and time are localized in ' + lang);
      await state({state:'running',running:[
        {role:'author',step:1,elapsed:47,flow_index:0},
        {role:'reviewer',step:2,elapsed:10,flow_index:1}
      ]});
      await verify(path + ' parallel dispatch ' + lang, lang);
      await state({state:'waiting_human',running:[],waiting:'reviewer',waiting_all:['author','reviewer']});
      await verify(path + ' parallel attention ' + lang, lang);
      await state({state:'paused',waiting:null,waiting_all:[],pause});
      await page.locator('#dc_fb').waitFor();
      for (const [width,height] of sizes) {
        await page.setViewportSize({width,height});
        await verify(path + (query || ' default') + ' decision ' + width + '×' + height, lang);
      }
      if (lang==='en') {
        for (const example of [
          {why:'turn_ceiling',reason:'已到 turn 硬顶 40(已用 40,下一步要 1 个)',ceiling:40},
          {why:'not_ready',reason:'author(codex)的画面 90 秒内没认出是空闲还是在忙——看一眼它的终端再选'},
          {why:'dispatch_review',reason:'author: 输入已改变，请核对并手动提交'},
          {why:'rate_limit',reason:'author(codex)撞限(第 1 次)',reset_at:1790000000,
            quota:{author:{cli:'codex',quota:{window_minutes:1440,used_percent:90,credits:3,resets_at:1790000000}}}}
        ]) {
          await state({state:'paused',pause:{...example,role:'author',pause_id:example.why}});
          await page.setViewportSize({width:320,height:568});
          await verify(path + ' ' + example.why, lang);
        }
        await state({state:'stopped',pause:null},false);
        await verify(path + ' resume checkpoint', lang);
      }
      await page.evaluate(()=>localStorage.removeItem('cli-council-lang'));
    }
    // Switch languages in the middle of a live, dirty session. Use the real
    // server's pause shape, the actual form and original EventSource objects.
    await reset('en');
    await page.setViewportSize({width:1440,height:990});
    await open(path + '?lang=en&theme=graphite', 'en');
    await state({state:'paused',pause});
    if (studio) {
      await page.locator('[data-studio-select=author]').first().click();
      await page.locator('.main-nav [data-studio-page=script]').click();
    }
    await page.locator('#fp0').fill('Draft · 保存到当前模板');
    await page.locator('#rawtoml').evaluate(el=>{el.value+='\n# unsaved';el.dispatchEvent(new Event('input'));});
    await page.locator('#dc_fb').fill('Feedback in progress');
    await page.evaluate(() => {
      window.beforeSwitch = {hash:location.hash, streams:Object.values(XTERMS).map(x=>[x,x.term,x.es]),
        drafts:['fp0','rawtoml','dc_fb','task','e_prin','k_author'].map(id=>[$(id),$(id).value]),
        selected:document.getElementById('studio-selected-session')?.textContent};
    });
    for (const lang of ['zh','en']) {
      await toggle(lang);
      await verifyCredit(path + ' switched to ' + lang);
      const after = await page.evaluate(() => {
        const old = window.beforeSwitch;
        return {lang:document.documentElement.lang, saved:localStorage.getItem('cli-council-lang'),
          query:new URL(location.href).searchParams.get('lang'), view:old.hash===location.hash,
          selected:old.selected===document.getElementById('studio-selected-session')?.textContent,
          drafts:old.drafts.every(([el,val])=>$(el.id)===el && el.value===val) && isFormDirty() && isRawDirty(),
          streams:old.streams.length===3 && old.streams.every(([x,term,es])=>x===XTERMS[x.session] &&
            term===x.term && es===x.es && es.readyState===EventSource.OPEN),
          question:document.getElementById('progbar').innerText};
      });
      check(after.lang===(lang==='zh'?'zh-CN':'en') && after.saved===lang && after.query===lang,
        path+' updates lang, preference and query together');
      check(after.selected && after.view && after.drafts && after.streams,
        path+' keeps selection, view, form, raw source, decision and live SSE objects');
      check(after.question.includes(lang==='en'?'Submit feedback & continue':'提交反馈并继续'),
        path+' translates a mounted decision without replacing its controls');
    }
    check(!(await (await page.request.get(base+'/__preview__/requests')).json()).length,
      path+' switching never posts to the server');
    await state({state:'paused',pause:{...pause,pause_id:'changed',question:'保存到当前模板',excerpt:'查看完整剧本 →'}});
    check((await page.locator('#progbar').innerText()).includes('保存到当前模板') &&
      (await page.locator('#progbar pre').innerText())==='查看完整剧本 →',
      path+' renders user questions and report excerpts verbatim even when they match chrome labels');
    await toggle('zh');
    await open(path, 'zh');
    await page.evaluate(()=>localStorage.removeItem('cli-council-lang'));
  }
  await reset('en');
  check(!result.errors.length,'No script errors: '+JSON.stringify(result.errors));
  return result;
}
