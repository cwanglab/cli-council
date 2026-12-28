/* Run with Node and Playwright installed. The fixture server must use a separate
 * port from the user's preview. This runner never opens or resizes their browser.
 * PLAYWRIGHT_MODULE can point at an existing installation; no global install needed.
 */
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { parseArgs } = require('node:util');
const { values } = parseArgs({options:{
  base:{type:'string',default:'http://127.0.0.1:8781'},
  browser:{type:'string',default:'chromium'},
  out:{type:'string',default:'output/studio-qa'},
}});
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const output = path.resolve(values.out);
fs.mkdirSync(path.join(output,'output/playwright'),{recursive:true});
process.chdir(output);
(async()=>{
  const browser = await playwright[values.browser].launch({headless:true,
    ...(values.browser==='chromium'?{channel:'chrome'}:{})});
  const results = {browser:values.browser,version:browser.version(),base:values.base,suites:{}};
  try {
    for (const [name,lang] of [['studio_browser_qa','zh'],['studio_browser_qa','en'],
                               ['studio_xterm_qa'],['studio_scroll_qa'],['studio_i18n_qa']]) {
      const suite = lang ? name+'_'+lang : name;
      const context = await browser.newContext();
      try {
        const probe = await context.request.get(values.base+'/__preview__/requests');
        if(probe.status()!==200 || !Array.isArray(await probe.json()))
          throw Error('Refusing browser QA: target is not the in-memory preview fixture');
        const page = await context.newPage();
        const callback = vm.runInThisContext('('+fs.readFileSync(path.join(__dirname,name+'.js'),'utf8')+')');
        try { results.suites[suite] = await callback(page, values.base, lang); }
        catch(error){
          results.failurePage=await page.evaluate(()=>({width:innerWidth,height:innerHeight,scroll:scrollY,
            terms:[...document.querySelectorAll('pre.term')].map(e=>({id:e.id,top:e.scrollTop,
              height:e.clientHeight,total:e.scrollHeight,rect:e.getBoundingClientRect().toJSON()}))}));
          await page.screenshot({path:path.join(output,'failure.png'),fullPage:true});
          throw error;
        }
        console.log(`${values.browser} ${suite}: ${results.suites[suite].checks.length} checks passed`);
      } finally { await context.close(); }
    }
  } catch(error) {
    results.error = error.stack;
    process.exitCode = 1;
    console.error(error);
  } finally {
    fs.writeFileSync(path.join(output,'results.json'),JSON.stringify(results,null,2)+'\n');
    await browser.close();
  }
})();
