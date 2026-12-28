/**
 * Offline TDD frontend verification for Cli-Council WebUI & Studio P0/P1 defects:
 * C05, C06, C07, C09, C10, C11, 2026-12-24, 2026-12-26, 2026-12-27.
 *
 * Extracts the REAL inline JS from council/webui.py and council/studio_assets/studio.js
 * and runs against vendored xterm.min.js in Node VM. No real CLI, tmux, or server.
 */
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const ROOT = path.resolve(__dirname, '..');
const webPy = fs.readFileSync(path.join(ROOT, 'council/webui.py'), 'utf8');
const i18nJs = fs.readFileSync(path.join(ROOT, 'council/studio_assets/i18n.js'), 'utf8');
const studioJs = fs.readFileSync(path.join(ROOT, 'council/studio_assets/studio.js'), 'utf8');
const Xterm = require(path.join(ROOT, 'council/vendor/xterm/xterm.min.js')).Terminal;

function extractPageScript() {
  const m = webPy.match(/PAGE = r"""([\s\S]*?)"""/);
  assert(m, 'Could not locate PAGE in council/webui.py');
  const page = m[1].replace('%CLIS%', JSON.stringify(['claude', 'codex', 'agy', 'kimi', 'muse', 'other', 'echo']));
  const s = page.indexOf('<script>');
  const e = page.lastIndexOf('</script>');
  assert(s >= 0 && e > s, 'Could not extract inline script from PAGE');
  return page.slice(s + '<script>'.length, e);
}

const PAGE_SCRIPT = extractPageScript();

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

class FakeElement {
  constructor(id = '', tag = 'div') {
    this.id = id;
    this.tagName = tag.toUpperCase();
    this.value = '';
    this.checked = false;
    this.disabled = false;
    this.hidden = false;
    this.style = { display: '' };
    this.dataset = {};
    this.className = '';
    this._text = '';
    this._html = '';
    this.options = [];
    this.children = [];
    this.listeners = {};
    this.attributes = {};
    this.scrollTop = 0;
    this.scrollHeight = 100;
    this.clientHeight = 100;
    this.clientWidth = 800;
    this.classList = {
      _set: new Set(),
      toggle(k, force) {
        if (force === undefined) { if (this._set.has(k)) this._set.delete(k); else this._set.add(k); }
        else if (force) this._set.add(k); else this._set.delete(k);
      },
      add(k) { this._set.add(k); },
      remove(k) { this._set.delete(k); },
      contains(k) { return this._set.has(k); },
    };
  }
  get textContent() { return this._text; }
  set textContent(v) { this._text = String(v ?? ''); this._html = this._text; }
  get innerText() { return this._text; }
  set innerText(v) { this._text = String(v ?? ''); }
  get innerHTML() { return this._html; }
  set innerHTML(v) { this._html = String(v ?? ''); this._text = this._html; }
  add(opt) { this.options.push(opt); }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  dispatchEvent(ev) {
    for (const fn of (this.listeners[ev.type] || [])) fn(ev);
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  removeAttribute(k) { delete this.attributes[k]; }
  closest() { return null; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  focus() {}
  scrollIntoView() {}
  appendChild(c) { this.children.push(c); return c; }
  append(...cs) { this.children.push(...cs); }
  replaceChildren(...c) { this.children = c; }
  insertBefore(c) { this.children.unshift(c); return c; }
  remove() {}
  getBoundingClientRect() { return { width: 662, height: 14, top: 0, left: 0, bottom: 14, right: 662 }; }
}

function createHarness(opts = {}) {
  const nodes = {};
  const $ = id => (nodes[id] ||= new FakeElement(id));
  const ids = [
    'st', 'tpl', 'task', 'ws', 'wspick', 'ok', 'go', 'dryb', 'stopb', 'askb', 'resumeb', 'freshb',
    'err', 'errx', 'counts', 'progbar', 'unsent', 'unsentText', 'manual', 'manualx',
    'e_mode', 'e_rounds', 'e_maxt', 'e_gap', 'e_tt', 'e_orl', 'e_stripmcp', 'e_prin',
    'md_refresh', 'md_msg', 'md_rows', 'md_log',
    'c_on', 'c_cli', 'c_draftname', 'c_modelwrap', 'c_effortwrap', 'c_model', 'c_effort', 'c_auto', 'c_cmd', 'c_apply', 'c_prompt',
    'rolecards', 'flowcards', 'saveas', 'rawtoml',
    'files', 'fileviewbar', 'fileviewname', 'fileview',
    'fbtext', 'fbsend', 'fbnote', 'fbcount', 'fbopen', 'fblist',
    'terms', 'termhint', 'weblog', 'journal', 'notes',
  ];
  for (const id of ids) $(id);
  $('terms').parentElement = new FakeElement('terms-parent');

  const storage = opts.storage || new Map();
  const languageButtons = ['en','zh'].map(lang => {
    const button = new FakeElement(lang, 'input');
    button.dataset.lang = lang;
    return button;
  });
  const label = {nodeType: 3, nodeValue: '保存到当前模板'};
  const fetchCalls = [];
  const esInstances = [];
  let clip = '';
  let confirmReply = opts.confirmReply ?? true;
  const confirmCalls = [];

  const fetchImpl = opts.fetch || (async (url, init) => {
    fetchCalls.push({ url, method: init?.method || 'GET', body: init?.body ? JSON.parse(init.body) : null });
    return { status: 200, ok: true, json: async () => ({ ok: true, templates: ['A.toml', 'B.toml'], workspace: '/ws' }) };
  });

  class MockEventSource {
    constructor(url) {
      this.url = url;
      this.readyState = 1;
      this.closed = false;
      this._listeners = {};
      esInstances.push(this);
    }
    addEventListener(name, fn) { (this._listeners[name] ||= []).push(fn); }
    emit(name, ev = {}) {
      if (name === 'message' && this.onmessage) this.onmessage(ev);
      for (const fn of (this._listeners[name] || [])) fn(ev);
    }
    close() { this.closed = true; this.readyState = 2; }
  }
  MockEventSource.CLOSED = 2;

  const termInstances = [];
  class MockTerminal extends Xterm {
    constructor(cfg) {
      super(cfg);
      this.disposed = false;
      this._onDataFns = [];
      termInstances.push(this);
    }
    open() {}
    onData(fn) { this._onDataFns.push(fn); }
    emitData(d) { for (const fn of this._onDataFns) fn(d); }
    attachCustomKeyEventHandler() {}
    scrollToBottom() { this.scrolledToBottom = true; }
    dispose() { this.disposed = true; super.dispose(); }
  }

  const ctx = {
    $: id => $(id),
    nodes,
    document: {
      getElementById: id => nodes[id] || null,
      createElement: tag => new FakeElement('', tag),
      createTextNode: t => ({ nodeType: 3, textContent: String(t) }),
      createRange: () => ({ selectNodeContents() {} }),
      querySelector: () => null,
      querySelectorAll: selector => selector === '[data-lang]' ? languageButtons : [],
      documentElement: {},
      head: { appendChild() {} },
      body: { childNodes: [label], appendChild() {} },
      hidden: false,
      addEventListener() {},
      fonts: { ready: Promise.resolve() },
    },
    window: {
      getSelection: () => ({ isCollapsed: true, rangeCount: 0, removeAllRanges() {}, addRange() {} }),
      scrollTo() {},
    },
    location: { search: opts.noxterm ? '?noxterm=1' : '', href: 'http://127.0.0.1:7787/' + (opts.query || ''), reload() { ctx._reloaded = true; } },
    history: {replaceState(_state, _title, href) { ctx.location.href = href; }},
    localStorage: {
      getItem: k => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    navigator: {
      clipboard: { writeText: async t => { clip = t; } },
    },
    Option: class { constructor(text, value) { this.text = text; this.textContent = text; this.value = value; } },
    MutationObserver: class { observe() {} disconnect() {} },
    ResizeObserver: class { observe() {} disconnect() {} unobserve() {} },
    EventSource: MockEventSource,
    Terminal: MockTerminal,
    fetch: fetchImpl,
    atob: s => Buffer.from(s, 'base64').toString('binary'),
    confirm: msg => { confirmCalls.push(msg); return typeof confirmReply === 'function' ? confirmReply(msg) : confirmReply; },
    prompt: () => null,
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 1,
    requestAnimationFrame: fn => fn(),
    Date,
    Math,
    JSON,
    URL,
    Promise,
    Uint8Array,
    WeakMap,
    Map,
    Set,
    Array,
    Object,
    String,
    Number,
    Boolean,
    RegExp,
    Error,
    encodeURIComponent,
    console,
    _reloaded: false,
  };
  ctx.globalThis = ctx;

  // Strip initial auto-boot calls at the very end of PAGE_SCRIPT so tests drive functions deterministically
  const bootIdx = PAGE_SCRIPT.lastIndexOf('\nloadFeedback();');
  assert(bootIdx > 0, 'Could not find boot section');
  const scriptNoBoot = PAGE_SCRIPT.slice(0, bootIdx);
  vm.createContext(ctx);
  vm.runInContext(i18nJs, ctx);
  vm.runInContext(scriptNoBoot, ctx);

  const evalIn = code => vm.runInContext(code, ctx);
  return {
    ctx, nodes, $, fetchCalls, esInstances, termInstances, confirmCalls, evalIn, languageButtons, label,
    getClip: () => clip,
    setConfirm: v => { confirmReply = v; },
  };
}

const results = [];
async function runTest(name, fn) {
  try {
    await fn();
    results.push({ name, ok: true });
    console.log('PASS:', name);
  } catch (err) {
    results.push({ name, ok: false, error: err.message });
    console.error('FAIL:', name, '->', err.message);
  }
}

(async () => {
  await runTest('Form save preserves judge_screens=false and uses the engine timeout when cleared', async () => {
    const posts = [];
    const h = createHarness({ noxterm: true, fetch: async (url, init) => {
      const template = { name: 'A.toml', revision: 'r1', task: 'demo',
        council: { judge_screens: false, turn_timeout: 900, gap_seconds: 0 },
        coordinator: { enabled: false, cli: 'echo' }, roles: [{ name: 'review', cli: 'echo' }] };
      let data = {};
      if (init?.method === 'POST') {
        assert.equal(url, '/api/template');
        posts.push(JSON.parse(init.body).data.council);
        data = { ok: true, revision: 'r2' };
      } else if (url.startsWith('/api/template?')) data = template;
      else if (url.startsWith('/api/template_raw?')) data = { revision: posts.length ? 'r2' : 'r1', text: 'task = "demo"' };
      else if (url.startsWith('/api/roles?')) data = [];
      return { status: 200, ok: true, json: async () => data };
    }});
    h.$('tpl').value = 'A.toml';
    assert(await h.ctx.loadTpl());
    assert.equal(+h.$('e_tt').value, 900);
    assert(await h.ctx.saveTpl());
    h.$('e_tt').value = '';
    assert(await h.ctx.saveTpl());
    assert.deepEqual(posts.map(c => c.judge_screens), [false, false]);
    assert.deepEqual(posts.map(c => c.turn_timeout), [900, 3600]);
    assert.deepEqual(posts.map(c => c.gap_seconds), [0, 0]);
    assert.match(webPy, /id="e_tt"[^>]*placeholder="3600"/);
  });

  // 1. C05: Out-of-order template load A -> B returning B then A must NOT corrupt B with A's raw text
  await runTest('C05: reverse-order template switch A->B never saves A text under B name', async () => {
    const defA = deferred(), defRawA = deferred();
    const defB = deferred(), defRawB = deferred();
    const posts = [];
    const h = createHarness({
      noxterm: true,
      fetch: async (url, init) => {
        if (init?.method === 'POST') {
          const body = JSON.parse(init.body);
          posts.push({ url, body });
          return { status: 200, ok: true, json: async () => ({ ok: true, name: body.name, revision: 'rev-saved' }) };
        }
        if (url.startsWith('/api/template?name=A.toml')) return { status: 200, ok: true, json: () => defA.promise };
        if (url.startsWith('/api/template_raw?name=A.toml')) return { status: 200, ok: true, json: () => defRawA.promise };
        if (url.startsWith('/api/template?name=B.toml')) return { status: 200, ok: true, json: () => defB.promise };
        if (url.startsWith('/api/template_raw?name=B.toml')) return { status: 200, ok: true, json: () => defRawB.promise };
        if (url.startsWith('/api/roles?')) return { status: 200, ok: true, json: async () => [{ name: 'author', cli: 'echo', session: 'cc_author', command: 'echo', alive: true }] };
        return { status: 200, ok: true, json: async () => ({}) };
      },
    });
    const makeTpl = (id) => ({
      name: `${id}.toml`, revision: `rev-${id}`, mtime: 100,
      task: `Task ${id}`, principles: `P ${id}`,
      council: { workspace: `/ws-${id}`, max_rounds: 2, until_converge: false, max_turns_per_run: 40, gap_seconds: 25, turn_timeout: 300, on_rate_limit: 'ask', strip_mcp: true },
      coordinator: { enabled: false, cli: 'claude', prompt: '', command: '', model: '', effort: '', autonomy: 'full' },
      roles: [{ name: 'author', cli: 'echo', prompt: `Role ${id}`, command: '', model: '', effort: '', autonomy: 'full', visibility: 'full' }],
      flow: [],
    });

    h.$('tpl').value = 'A.toml';
    const pA = h.ctx.loadTpl();
    h.$('tpl').value = 'B.toml';
    const pB = h.ctx.loadTpl();

    // B finishes first
    defB.resolve(makeTpl('B'));
    defRawB.resolve({ name: 'B.toml', revision: 'rev-B', text: '# B content\ntask = "Task B"\n' });
    await pB;

    // Stale A finishes second
    defA.resolve(makeTpl('A'));
    defRawA.resolve({ name: 'A.toml', revision: 'rev-A', text: '# A content\ntask = "Task A"\n' });
    await pA;

    assert.equal(h.$('rawtoml').value, '# B content\ntask = "Task B"\n', 'Stale A response overwrote rawtoml of B!');
    await h.ctx.saveRaw();
    const rawPost = posts.find(p => p.url === '/api/template_raw');
    assert(rawPost, 'saveRaw should POST /api/template_raw');
    assert.equal(rawPost.body.name, 'B.toml');
    assert.equal(rawPost.body.text, '# B content\ntask = "Task B"\n');
    assert.equal(rawPost.body.expected_revision, 'rev-B', 'saveRaw must send expected_revision');
  });

  await runTest('Template load rejects mixed revisions and errors without sticking or replacing a newer load', async () => {
    let mode='mismatch';
    const deferredRaw=deferred();
    const h=createHarness({noxterm:true,fetch:async url=>{
      if(mode==='network')throw new Error('offline');
      if(url.startsWith('/api/template_raw?')){
        if(mode==='slow')return {status:200,json:()=>deferredRaw.promise};
        return {status:200,json:async()=>mode==='error'?{error:'broken source'}:
          {name:'A.toml',revision:mode==='mismatch'?'old':'new',text:'new contents'}};
      }
      return {status:200,json:async()=>({name:'A.toml',revision:'new',roles:[],flow:[],council:{}})};
    }});
    h.$('tpl').value='A.toml';
    h.$('rawtoml').value='kept';
    h.evalIn("T={name:'prior'}; renderEditor=()=>{}; snapT=()=>''; loadRoles=async()=>{throw new Error('roles unavailable')}");
    for(mode of ['mismatch','error','network']){
      assert.equal(await h.ctx.loadTpl(),false);
      assert.equal(h.evalIn('TPL_LOADING'),false);
      assert.equal(h.evalIn('T.name'),'prior');
      assert.equal(h.$('rawtoml').value,'kept');
      assert.match(h.$('err').textContent,/revisions differ|broken source|offline/);
      h.evalIn("UI.setLanguage('zh')");
      assert.equal(await h.ctx.loadTpl(),false);
      assert.match(h.$('err').textContent,/版本不一致|broken source|offline/);
      h.evalIn("UI.setLanguage('en')");
    }
    mode='roles';
    assert.equal(await h.ctx.loadTpl(),false);
    assert.equal(h.evalIn('TPL_LOADING'),false);
    assert.equal(h.evalIn('LOADED.revision'),h.evalIn('RAW_STATE.revision'));
    h.evalIn('loadRoles=async()=>{}');
    mode='slow';
    const prior=h.ctx.loadTpl();
    const next=deferred();
    h.evalIn('loadRoles=()=>pendingRoles');
    h.ctx.pendingRoles=next.promise;
    mode='normal';
    const active=h.ctx.loadTpl();
    deferredRaw.reject(new Error('old load'));
    assert.equal(await prior,false);
    assert.equal(h.evalIn('TPL_LOADING'),true);
    next.resolve();
    assert(await active);
    assert.equal(h.evalIn('TPL_LOADING'),false);
  });

  await runTest('Rename blocks either dirty editor and keeps changes typed after submission', async () => {
    const rename=deferred();
    const h=createHarness({noxterm:true,fetch:async()=>({status:200,json:()=>rename.promise})});
    h.$('tpl').add(new h.ctx.Option('A.toml','A.toml'));
    h.$('tpl').value='A.toml';h.$('saveas').value='B';
    h.evalIn("T={}; LOADED.name=RAW_STATE.name='A.toml'; LOADED.snap='clean'; RAW_STATE.baselineText='clean'; snapT=()=>$('task').value");
    for(const field of ['task','rawtoml']){
      h.$('task').value=h.$('rawtoml').value='clean';h.$(field).value='editing';
      await h.ctx.renameTpl();
      assert.equal(h.fetchCalls.length,0);
      assert.equal(h.$(field).value,'editing');
    }
    h.$('rawtoml').value='clean';
    const pending=h.ctx.renameTpl();
    h.$('rawtoml').value='while renaming';
    rename.resolve({ok:true,revision:'r2'});
    await pending;
    assert.equal(h.evalIn('LOADED.name'),'B.toml');
    assert.equal(h.evalIn('RAW_STATE.name'),'B.toml');
    assert.equal(h.$('rawtoml').value,'while renaming');
    assert(h.evalIn('isRawDirty()'));
  });

  await runTest('Raw save tracks the acknowledged bytes when more text arrives in flight', async () => {
    const response=deferred();
    const h=createHarness({noxterm:true,fetch:async()=>({status:200,json:()=>response.promise})});
    h.evalIn("RAW_STATE={name:'A.toml',revision:'rev1',baselineText:'old',editVer:0}; loadTpl=async opts=>{if(!opts.keepRawDraft)throw Error('draft lost')}");
    h.$('tpl').value='A.toml';h.$('rawtoml').value='saved';
    const save=h.ctx.saveRaw();
    h.$('rawtoml').value='old';
    response.resolve({ok:true,revision:'rev2'});
    assert(await save);
    assert.equal(h.evalIn('RAW_STATE.baselineText'),'saved');
    assert.equal(h.evalIn('RAW_STATE.revision'),'rev2');
    assert(h.evalIn('isRawDirty()'));
    h.$('rawtoml').value='saved';
    assert(!h.evalIn('isRawDirty()'));
  });

  // 2. C05: viewFile out-of-order A -> B returning B then A
  await runTest('C05: viewFile discards stale response on A->B race', async () => {
    const defA = deferred(), defB = deferred();
    const h = createHarness({
      noxterm: true,
      fetch: async (url) => {
        if (url.includes('name=A.md')) return { status: 200, ok: true, json: () => defA.promise };
        if (url.includes('name=B.md')) return { status: 200, ok: true, json: () => defB.promise };
        return { status: 200, ok: true, json: async () => ({}) };
      },
    });
    const pA = h.ctx.viewFile('A.md');
    const pB = h.ctx.viewFile('B.md');
    defB.resolve({ ok: true, name: 'B.md', size: 1, binary: false, truncated: false, text: 'B-body' });
    await pB;
    defA.resolve({ ok: true, name: 'A.md', size: 1, binary: false, truncated: false, text: 'A-body' });
    await pA;
    assert.equal(h.$('fileview').textContent, 'B-body', 'Stale file A overwrote file B');
  });

  // 3. C06: addRole / rmRole / mv preserve BOTH unsaved form fields AND raw TOML edits (no implicit loadRaw)
  await runTest('C06: add/move/remove role preserves form edits and raw TOML draft', async () => {
    let rawFetches = 0;
    const h = createHarness({
      noxterm: true,
      fetch: async (url) => {
        if (url.startsWith('/api/template_raw')) {
          rawFetches++;
          return { status: 200, ok: true, json: async () => ({ name: 'A.toml', revision: 'rev-1', text: '# original raw\n' }) };
        }
        if (url.startsWith('/api/template?')) {
          return {
            status: 200, ok: true, json: async () => ({
              name: 'A.toml', revision: 'rev-1', mtime: 100, task: 't', principles: '原原则',
              council: { workspace: '/ws', max_rounds: 2, until_converge: false, max_turns_per_run: 40, gap_seconds: 25, turn_timeout: 300, on_rate_limit: 'ask', strip_mcp: true },
              coordinator: { enabled: true, cli: 'claude', prompt: '原提示', command: '', model: '', effort: '', autonomy: 'full' },
              roles: [
                { name: 'author', cli: 'claude', prompt: 'p1', command: '', model: '', effort: '', autonomy: 'full', visibility: 'full' },
                { name: 'reviewer', cli: 'codex', prompt: 'p2', command: '', model: '', effort: '', autonomy: 'full', visibility: 'full' },
              ],
              flow: [{ role: 'author', prompt: 'orig step', parallel: false }],
            }),
          };
        }
        if (url.startsWith('/api/roles?')) return { status: 200, ok: true, json: async () => [] };
        return { status: 200, ok: true, json: async () => ({}) };
      },
    });
    h.$('tpl').value = 'A.toml';
    await h.ctx.loadTpl();
    const fetchesAfterLoad = rawFetches;

    // Simulate user editing form AND raw TOML
    h.$('e_rounds').value = '7';
    h.$('e_prin').value = '修订原则';
    h.$('c_prompt').value = '修订提示';
    h.$('rawtoml').value = '# my unsaved raw comment\ntask = "edited"\n';

    h.ctx.addRole();
    assert.equal(String(h.$('e_rounds').value), '7', 'addRole reset max_rounds!');
    assert.equal(h.$('e_prin').value, '修订原则', 'addRole reset principles!');
    assert.equal(h.$('c_prompt').value, '修订提示', 'addRole reset coordinator prompt!');
    assert.equal(h.$('rawtoml').value, '# my unsaved raw comment\ntask = "edited"\n', 'addRole overwrote rawtoml!');
    assert.equal(rawFetches, fetchesAfterLoad, 'renderEditor must NOT implicitly fetch loadRaw!');

    h.ctx.mv(0, 1);
    assert.equal(String(h.$('e_rounds').value), '7', 'mv reset max_rounds!');
    assert.equal(h.$('rawtoml').value, '# my unsaved raw comment\ntask = "edited"\n', 'mv overwrote rawtoml!');

    // Remove unreferenced role (index 2 = role3)
    h.ctx.rmRole(2);
    assert.equal(String(h.$('e_rounds').value), '7', 'rmRole reset max_rounds!');
    assert.equal(h.$('rawtoml').value, '# my unsaved raw comment\ntask = "edited"\n', 'rmRole overwrote rawtoml!');
  });

  // 4. C07: IME composition guard in rescue input and mirror termKey
  await runTest('C07: IME composing Enter sends 0 /api/keys in rescue & mirror, confirmed Enter sends 1', async () => {
    const keyPosts = [];
    const h = createHarness({
      noxterm: true,
      fetch: async (url, init) => {
        if (url === '/api/keys') keyPosts.push(JSON.parse(init.body));
        return { status: 200, ok: true, json: async () => ({ ok: true }) };
      },
    });
    h.$('k_demo').value = 'pin';

    // Mirror termKey with isComposing=true -> MUST NOT preventDefault or send
    let prevented = false;
    await h.ctx.termKey({ key: 'Enter', isComposing: true, keyCode: 229, metaKey: false, ctrlKey: false, preventDefault() { prevented = true; } }, 'cc_demo', 'demo');
    assert.equal(prevented, false, 'Mirror termKey must not preventDefault during IME composition');
    assert.equal(keyPosts.length, 0, 'Mirror termKey sent /api/keys during IME composition!');

    // Mirror termKey with confirmed Enter -> sends 1
    await h.ctx.termKey({ key: 'Enter', isComposing: false, keyCode: 13, metaKey: false, ctrlKey: false, preventDefault() { prevented = true; } }, 'cc_demo', 'demo');
    assert.equal(prevented, true);
    assert.equal(keyPosts.length, 1);
    assert.equal(keyPosts[0].key, 'Enter');

    // Rescue input handler check via panel HTML
    const html = h.ctx.panel({ name: 'demo', cli: 'echo', session: 'cc_demo', command: 'echo', default: '' });
    assert.match(html, /rescueKey\(/, 'Rescue input must route through IME-aware rescueKey() handler');
    keyPosts.length = 0;
    await h.ctx.rescueKey({ key: 'Enter', isComposing: true, keyCode: 229, target: h.$('k_demo'), preventDefault() {} }, 'demo', 'cc_demo');
    assert.equal(keyPosts.length, 0, 'Rescue input sent /api/keys during IME composition!');
    await h.ctx.rescueKey({ key: 'Enter', isComposing: false, keyCode: 13, target: h.$('k_demo'), preventDefault() {} }, 'demo', 'cc_demo');
    assert.equal(keyPosts.length, 1);
    assert.equal(keyPosts[0].text, 'pin');
    assert.equal(keyPosts[0].enter, true);
  });

  // 5. C09: Rescue input edit-version guard
  await runTest('C09: slow sendText does not clear newly typed rescue text', async () => {
    const req1 = deferred();
    const h = createHarness({
      noxterm: true,
      fetch: async (url) => {
        if (url === '/api/keys') return { status: 200, ok: true, json: () => req1.promise };
        return { status: 200, ok: true, json: async () => ({ ok: true }) };
      },
    });
    const el = h.$('k_demo');
    el.value = '第一条';
    const p1 = h.ctx.sendText('demo', 'cc_demo');
    // User types a second message while first request is still in flight
    el.value = '第二条';
    req1.resolve({ ok: true });
    await p1;
    assert.equal(el.value, '第二条', 'Earlier sendText completion wiped newly typed draft!');
  });

  // 6. C10: Preserve unchanged terminal panes on template save
  await runTest('C10: saveTpl preserves unchanged terminal pane, xterm, EventSource, and rescue draft', async () => {
    let role = { name: 'author', cli: 'echo', session: 'cc_author', command: 'echo', alive: true, default: '' };
    const h = createHarness({
      fetch: async (url, init) => {
        if (url.startsWith('/api/roles?')) return { status: 200, ok: true, json: async () => [role] };
        if (url.startsWith('/api/template?')) {
          return {
            status: 200, ok: true, json: async () => ({
              name: 'A.toml', revision: 'rev-1', mtime: 100, task: 't', principles: '',
              council: { workspace: '/ws', max_rounds: 2, until_converge: false, max_turns_per_run: 40, gap_seconds: 25, turn_timeout: 300, on_rate_limit: 'ask', strip_mcp: true },
              coordinator: { enabled: false, cli: 'claude', prompt: '', command: '', model: '', effort: '', autonomy: 'full' },
              roles: [{ name: 'author', cli: 'echo', prompt: 'p1', command: '', model: '', effort: '', autonomy: 'full', visibility: 'full' }],
              flow: [],
            }),
          };
        }
        if (url.startsWith('/api/template_raw')) return { status: 200, ok: true, json: async () => ({ name: 'A.toml', revision: 'rev-1', text: 'task = "t"\n' }) };
        if (url === '/api/template' && init?.method === 'POST') return { status: 200, ok: true, json: async () => ({ ok: true, name: 'A.toml', workspace: '/ws', revision: 'rev-2' }) };
        return { status: 200, ok: true, json: async () => ({ ok: true }) };
      },
    });
    h.evalIn('XTERM_READY = true');
    h.$('tpl').value = 'A.toml';
    h.$('ws').value = '/ws';
    // Simulate DOM creation when innerHTML is assigned on #terms
    let panelWrites = 0;
    Object.defineProperty(h.$('terms'), 'innerHTML', {
      get() { return this._html; },
      set(v) {
        panelWrites++;
        this._html = v;
        if (v.includes('id="k_author"')) {
          h.nodes.k_author = new FakeElement('k_author', 'input');
          h.nodes.t_author = new FakeElement('t_author', 'pre');
          h.nodes.x_author = new FakeElement('x_author', 'div');
          h.nodes.p_author = new FakeElement('p_author', 'span');
          h.nodes.d_author = new FakeElement('d_author', 'span');
        }
      },
    });

    await h.ctx.loadTpl();
    assert.equal(panelWrites, 1);
    const origInput = h.$('k_author');
    origInput.value = 'unsent rescue draft';
    const origTerm = h.termInstances[0];
    const origEs = h.esInstances[0];
    assert(origTerm && origEs, 'Initial xterm and EventSource should be created');
    origEs.emit('message', { data: Buffer.from('hello').toString('base64') });

    // Save template with same workspace & role session
    await h.ctx.saveTpl();
    assert.equal(panelWrites, 1, 'saveTpl unnecessarily replaced #terms DOM!');
    assert.equal(h.$('k_author'), origInput, 'Rescue input node was replaced!');
    assert.equal(h.$('k_author').value, 'unsent rescue draft', 'Rescue draft was lost!');
    assert.equal(origTerm.disposed, false, 'Unchanged xterm was disposed!');
    assert.equal(origEs.closed, false, 'Unchanged EventSource was closed!');
  });

  await runTest('Live bilingual switch preserves drafts, dirty state, xterm and SSE', async () => {
    const storage = new Map(), h = createHarness({storage});
    assert.equal(h.label.nodeValue, 'Save template');
    assert.equal(h.ctx.document.documentElement.lang, 'en');
    h.evalIn("T = {flow:[]}; XTERM_READY=true; RAW_STATE.name='preview.toml'");
    const role = {name:'author', session:'cc_author', cli:'echo', alive:true};
    for (const id of ['k_author','p_author','d_author','x_author','t_author']) h.$(id);
    h.ctx._tmpRole = role;
    h.evalIn('roles = [_tmpRole]');
    h.ctx.upgradeTerm(role);
    const terminal = h.termInstances[0], stream = h.esInstances[0];
    assert(terminal && stream);
    stream.emit('message', {data: Buffer.from('active').toString('base64')});
    const drafts = ['task','e_prin','rawtoml','k_author','dc_fb','c_prompt'].map(id=>h.$(id));
    for (const el of drafts) el.value = '保存到当前模板';
    for (const lang of ['zh','en','zh']) {
      h.languageButtons.find(b=>b.dataset.lang===lang).dispatchEvent({type:'click'});
      assert.equal(h.label.nodeValue, lang==='zh'?'保存到当前模板':'Save template');
      assert.equal(h.ctx.document.documentElement.lang, lang==='zh'?'zh-CN':'en');
      assert.equal(storage.get('cli-council-lang'), lang);
      assert(drafts.every(el => el===h.$(el.id) && el.value==='保存到当前模板'));
      assert.equal(h.evalIn('isRawDirty() && hasAnyUnsaved()'),true);
      assert.equal(h.esInstances.length,1);
      assert.equal(h.termInstances.length,1);
      assert.equal(terminal.disposed,false);
      assert.equal(stream.closed,false);
      assert.equal(h.ctx._reloaded,false);
      assert.equal(h.fetchCalls.length,0);
    }
    assert.equal(createHarness({storage}).label.nodeValue, '保存到当前模板');
    assert.equal(createHarness({storage,query:'?lang=invalid'}).label.nodeValue, '保存到当前模板');
    const query = createHarness({storage,query:'?theme=sage&lang=en#roles'});
    assert.equal(query.label.nodeValue,'Save template');
    query.languageButtons[1].dispatchEvent({type:'click'});
    assert.match(query.ctx.location.href,/\?theme=sage&lang=zh#roles$/);
    storage.set('cli-council-lang','en');
    assert.equal(createHarness({storage,query:'?lang=zh'}).label.nodeValue,'保存到当前模板');
  });

  await runTest('Catalog, notices, progress, prompts and confirmations translate in both directions', async () => {
    const h=createHarness();
    const cases=[
      ['best — Claude Code 自选最强(现为 Opus) ★最强', '★★ Best'],
      ['Falcon(知识截至 2025) · 未验证能否使用', 'availability unverified'],
      ['CLI 默认: local', 'CLI default: local'],
      ['muse 未安装 + muse --help(实时)', 'Muse unavailable'],
      ['Claude Code claude 本体注册表(每个系列取最新一版);尚未验证可用性,请点「刷新各家模型列表」', 'Refresh the catalog'],
      ['✓ claude: claude update(检查并安装新版本) — 版本未变,仍是 1.0(3s)', 'Version unchanged at 1.0'],
      ['coordinator 起草中… 生成后会自动载入 草稿 供你审改', 'preparing draft'],
      ['起草失败:', 'Draft failed:'],
      ['已提交:continue — 引擎几秒内继续', 'Submitted continue'],
      ['模型名(留空=CLI 默认)', 'Model name'],
      ['author:会话内换模型没成:offline\n\n现在重启它的终端?(该角色已有的对话上下文会丢失;council 运行中不可用)', 'Restart the terminal now?'],
      ['别的工作区在跑 3 个', '3 running elsewhere'],
      ['⏸ 暂停 · 等你决定 · 别的工作区在跑 2 个', 'Paused · Needs Decision · 2 running elsewhere'],
      ['author、reviewer', 'author, reviewer'],
      ['(屏幕上:Ready?)、', 'on screen: Ready?'],
      ['■ 已停止(进程已退出,没有记录停止原因)', 'Process exited without a recorded reason'],
      ['1 条网页手动干预、git 有 council 没见过的新提交、2 个终端有 council 没收到报告的活动', 'Git has new commits'],
      ['⏸ 暂停 · 等你决定', 'Paused · Needs Decision'],
      ['正在执行 · 剧本第 2/4 条 · 已 0分47秒', 'running · step 2/4 · 0m47s'],
      ['你按了「✋ 插话」:下一步派发前等你的反馈', 'Interjection requested'],
      ['已到 turn 硬顶 10(已用 9,下一步要 2 个)', 'Turn limit 10 reached'],
      ['author(codex)额度将尽:周额度已用 95%,重置 12-31 10:00;余额 2', 'weekly quota used 95%'],
    ];
    const ui=h.evalIn('UI');
    for (const [zh,en] of cases) {
      const text=ui.t(zh);
      assert(text.includes(en), text+' missing '+en);
      assert.doesNotMatch(text,/[\u4e00-\u9fff]/);
    }
    ui.setLanguage('zh');
    for (const [zh] of cases) assert.equal(ui.t(zh),zh);
  });

  // 7. C11: Studio sidebar waiting_all badges & redraw on partial clear
  await runTest('C11: Studio sidebar marks all waiting_all roles and redraws when one clears', async () => {
    const nodes = {};
    const $s = id => (nodes[id] ||= new FakeElement(id));
    ['studio-path', 'studio-project', 'studio-template', 'studio-project-hint', 'studio-session-count',
     'studio-current-role', 'studio-current-status', 'studio-run-id', 'studio-selected-session',
     'studio-attach-current', 'studio-all', 'studio-focus', 'studio-flow', 'studio-breadcrumb',
     'studio-title', 'studio-description', 'studio-template-save-slot',
     'terms', 'progbar', 'ws', 'tpl'].forEach($s);
    $s('ws').value = '/ws';
    $s('tpl').value = 'pair.toml';
    const navLabel = new FakeElement('studio-flow-label');
    nodes['studio-flow-label'] = navLabel;

    let prog = { role: 'reviewer', waiting: 'reviewer', waiting_all: ['author', 'reviewer'], run_id: 'r1' };
    let roles = [
      { name: 'author', cli: 'codex', session: 'cc_author' },
      { name: 'reviewer', cli: 'claude', session: 'cc_reviewer' },
    ];
    let observerCb;
    const ctx = {
      document: {
        getElementById: id => nodes[id] || null,
        querySelectorAll: () => [],
        querySelector: () => null,
        createElement: tag => new FakeElement('', tag),
        addEventListener() {},
      },
      window: { scrollTo() {} },
      location: { href: 'http://127.0.0.1:7788/studio', hash: '#workbench' },
      history: { replaceState() {} },
      URL,
      ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
      MutationObserver: class { constructor(cb) { observerCb = cb; } observe() {} },
      requestAnimationFrame: fn => fn(),
      addEventListener() {},
      selInside: () => false,
      KMAP: {},
      XTERMS: {},
      get roles() { return roles; },
      get PROG() { return prog; },
      get PROG_AT() { return Date.now(); },
    };
    vm.createContext(ctx);
    vm.runInContext(i18nJs, ctx);
    vm.runInContext(studioJs, ctx);

    const labelsOf = () => nodes['studio-flow'].children.map(btn => {
      const div = btn.children[1];
      return [div.children[0].textContent, div.children[1].textContent];
    });
    assert.deepEqual(Object.fromEntries(labelsOf()), {author:'Needs attention', reviewer:'Needs attention'});
    vm.runInContext("UI.setLanguage('zh')", ctx);
    const first = Object.fromEntries(labelsOf());
    assert.equal(first.author, '需要人工处理', 'Sidebar missed parallel waiting role author!');
    assert.equal(first.reviewer, '需要人工处理', 'Sidebar missed waiting role reviewer!');

    // Now author clears while reviewer remains latest waiting
    prog = { role: 'reviewer', waiting: 'reviewer', waiting_all: ['reviewer'], run_id: 'r1' };
    // Trigger refresh via MutationObserver
    observerCb([]);
    const second = Object.fromEntries(labelsOf());
    assert.equal(second.author, 'codex', 'Sidebar did not redraw when author cleared waiting_all!');
    assert.equal(second.reviewer, '需要人工处理');
    vm.runInContext("UI.setLanguage('en')", ctx);
    assert.deepEqual(Object.fromEntries(labelsOf()), {author:'codex', reviewer:'Needs attention'});
  });

  // 8. 2026-12-24 frontend: pause panel binds run_id + pause_id + request_id and preserves draft on 409
  await runTest('2026-12-24: decide() binds run_id/pause_id/request_id and preserves draft on 409', async () => {
    const posts = [];
    let statusToReturn = 409;
    const h = createHarness({
      noxterm: true,
      fetch: async (url, init) => {
        if (url === '/api/decide') {
          const body = JSON.parse(init.body);
          posts.push(body);
          if (statusToReturn === 409) return { status: 409, ok: false, json: async () => ({ error: '该提问已过期，已保留草稿', code: 'stale_pause' }) };
          return { status: 200, ok: true, json: async () => ({ ok: true, run_id: body.run_id }) };
        }
        return { status: 200, ok: true, json: async () => ({ templates: [], workspace: '/ws', progress: {} }) };
      },
    });
    h.evalIn('T = { flow: [] }');
    h.$('tpl').add(new h.ctx.Option('A.toml', 'A.toml'));
    h.$('tpl').value = 'A.toml';
    h.$('ws').value = '/ws';
    h.ctx.paintProgress({
      run_id: 'runB', state: 'paused',
      pause: { pause_id: 'p-q2', t: 30, why: 'feedback', reason: 'Q2', question: 'Pick?', options: ['feedback', 'continue', 'stop'] },
    }, true, null, []);

    h.$('dc_fb').value = 'my careful feedback draft';
    await h.ctx.decide('feedback', h.$('dc_fb').value);
    assert.equal(posts.length, 1);
    assert.equal(posts[0].run_id, 'runB', 'decide() must send run_id');
    assert.equal(posts[0].pause_id, 'p-q2', 'decide() must send pause_id');
    assert(posts[0].request_id, 'decide() must send request_id');
    assert.equal(h.$('dc_fb').value, 'my careful feedback draft', 'Draft must be preserved on 409');
    assert.equal(h.$('unsentText').textContent, 'my careful feedback draft', 'Draft survives the next progress refresh');

    // Retry same pause+choice+value reuses request_id
    statusToReturn = 200;
    await h.ctx.decide('feedback', h.$('dc_fb').value);
    assert.equal(posts.length, 2);
    assert.equal(posts[1].request_id, posts[0].request_id, 'Retry of same pause decision must reuse request_id');
    assert.equal(h.$('unsent').hidden, true);
  });

  await runTest('A damaged modern pause disarms the stale question and keeps unsent feedback', async () => {
    const h=createHarness({noxterm:true});
    h.evalIn("T={flow:[]}");
    const p={run_id:'run',state:'paused',pause:{pause_id:'pid',why:'feedback',question:'test'}};
    h.ctx.paintProgress(p,true,null,[]);
    h.$('dc_fb').value='keep unsent text';
    h.ctx.paintProgress({...p,pause_error:'unreadable'},true,null,[]);
    assert.equal(h.evalIn('ACTIVE_PAUSE'),null);
    assert.equal(h.$('unsentText').textContent,'keep unsent text');
    assert.match(h.$('progbar').textContent,/unreadable/);
    assert.equal(await h.ctx.decide('feedback','draft'),false);
    assert.equal(h.fetchCalls.length,0);
  });

  await runTest('Modern pause uses the bound template revision and shows only dispatch review choices', async () => {
    const h = createHarness({noxterm: true});
    h.evalIn("T = { flow: [] }; LOADED.revision = 'unrelated-editor'; tickState = async()=>{}");
    h.ctx.paintProgress({run_id: 'run', state: 'paused',
      pause: {pause_id:'p', why:'turn_ceiling', ceiling:10, turns_done:10, need:3, template_revision:'bound'}},
      true, null, []);
    assert.match(h.$('progbar').innerHTML, /min="13"/);
    await h.ctx.decide('raise','15');
    assert.equal(h.fetchCalls.find(c=>c.url==='/api/decide').body.template_revision,'bound');
    const review = h.ctx.pausePanel({why:'dispatch_review'});
    assert.match(review, /decide\('continue'/);
    assert.match(review, /decide\('stop'/);
    assert.doesNotMatch(review, /decide\('(switch|raise|wait)'/);
  });

  // 9. 2026-12-26 frontend: terminal end-of-stream final screen & copy preservation
  await runTest('2026-12-26: exit retains FINAL-42 snapshot for copy and guards against stale exit callback', async () => {
    for (const mode of ['exit then absent', 'prior mirror', 'attach exit, still alive', 'old event after replacement']) {
      let alive = mode === 'attach exit, still alive';
      const h = createHarness({
        fetch: async (url) => {
          if (url.startsWith('/api/term?')) {
            return { status: 200, ok: true, json: async () => (alive ? { alive: true, text: 'NEWER-SNAPSHOT' } : { alive: false, text: '' }) };
          }
          return { status: 200, ok: true, json: async () => ({ ok: true }) };
        },
      });
      h.evalIn('XTERM_READY = true');
      const role = { name: 'demo', session: 'cc_demo', cli: 'echo', command: 'echo' };
      h.ctx._tmpRole = role;
      h.evalIn('roles = [_tmpRole]');
      h.$('x_demo').style.display = 'none';
      h.$('t_demo').innerText = mode === 'prior mirror' ? 'OLDER-SCREEN' : '(未启动)';
      h.$('d_demo'); h.$('p_demo');

      h.ctx.upgradeTerm(role);
      const es1 = h.esInstances.at(-1);
      const t1 = h.termInstances.at(-1);
      es1.emit('meta', { data: JSON.stringify({ cols: 48, rows: 6 }) });
      es1.emit('message', { data: Buffer.from('old line\r\nFINAL-42 末行').toString('base64') });
      await new Promise(done => t1.write('', done));

      await h.ctx.copyTerm('demo');
      assert(h.getClip().includes('FINAL-42'), `${mode}: copy before exit should contain FINAL-42`);

      if (mode === 'old event after replacement') {
        h.ctx.teardownTerm('cc_demo');
        h.ctx.upgradeTerm(role);
        const es2 = h.esInstances.at(-1);
        const t2 = h.termInstances.at(-1);
        es2.emit('meta', { data: JSON.stringify({ cols: 48, rows: 6 }) });
        es2.emit('message', { data: Buffer.from('NEW-SESSION').toString('base64') });
        await new Promise(done => t2.write('', done));
        // Stale exit callback from es1 MUST NOT destroy t2!
        es1.emit('exit', {});
        await h.ctx.copyTerm('demo');
        assert(h.getClip().includes('NEW-SESSION'), 'Stale exit callback destroyed replacement pane!');
        assert.equal(t2.disposed, false, 'Replacement xterm was disposed by stale exit!');
      } else {
        es1.emit('exit', {});
        await new Promise(r => setImmediate(r));
        await h.ctx.tickTerms();
        await h.ctx.copyTerm('demo');
        if (mode === 'attach exit, still alive') {
          assert(h.getClip().includes('NEWER-SNAPSHOT'), `${mode}: live mirror should take over when session still alive`);
        } else {
          assert(h.getClip().includes('FINAL-42'), `${mode}: copy after exit lost FINAL-42 (got: ${h.getClip()})`);
          assert.equal(h.ctx.liveCount(), 0, `${mode}: active stream slot was not released on exit`);
        }
      }
    }
  });

  // 10. 2026-12-27 frontend: per-pane serialized input queue pauses Enter when B fails
  await runTest('2026-12-27: xtermInput serializes A->B->Enter and halts Enter on 409', async () => {
    const defA = deferred(), defB = deferred();
    const sent = [];
    const h = createHarness({
      fetch: async (url, init) => {
        if (url === '/api/keys') {
          const body = JSON.parse(init.body);
          sent.push(body);
          if (body.text === 'A') return { status: 200, ok: true, json: () => defA.promise };
          if (body.text === 'B') return { status: 409, ok: false, json: () => defB.promise };
          return { status: 200, ok: true, json: async () => ({ ok: true }) };
        }
        return { status: 200, ok: true, json: async () => ({ ok: true }) };
      },
    });
    h.ctx.xtermInput('cc_q', 'q', 'A');
    h.ctx.xtermInput('cc_q', 'q', 'B');
    h.ctx.xtermInput('cc_q', 'q', '\r');

    // Only A should be in flight right now — B and Enter MUST wait!
    assert.equal(sent.length, 1, `Expected 1 in-flight request, got ${sent.length} (requests raced!)`);
    assert.equal(sent[0].text, 'A');
    assert.equal(sent[0].input_seq, 1);

    // Resolve A -> B starts, Enter still waits
    defA.resolve({ ok: true });
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    assert.equal(sent.length, 2, 'B should start after A succeeds');
    assert.equal(sent[1].text, 'B');
    assert.equal(sent[1].input_seq, 2);

    // Reject B with 409 -> Enter MUST NOT be sent!
    defB.resolve({ error: 'refused shell' });
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    assert.equal(sent.length, 2, 'Enter MUST NOT be sent after B was refused with 409!');
  });

  await runTest('Pane sequence follows acknowledgements across run locks, mirror, resets and resync', async () => {
    const sent = [], server = new Map();
    let locked = false;
    const h = createHarness({noxterm:true, fetch:async (url, init) => {
      assert.equal(url, '/api/keys');
      const body = JSON.parse(init.body);
      const {pane_instance: inst, input_seq: seq} = body;
      sent.push([inst, seq]);
      const last = server.get(inst) || 0;
      const error = code => ({status:409, ok:false, json:async()=>({error:code, code, applied_seq:last})});
      if(locked) return error('run_locked');
      if(seq!==last+1) return error(seq<=last?'duplicate_seq':'out_of_order');
      server.set(inst,seq);
      return {status:200,ok:true,json:async()=>({ok:true,applied_seq:seq})};
    }});
    const send = instId => h.ctx.enqueuePaneInput('cc_q', 'q', {session:'cc_q', text:'x', enter:false}, {instId});
    assert((await send(5)).ok);
    locked=true;
    assert.equal((await send(5))._status,409);
    locked=false;
    assert((await send(5)).ok);
    assert((await send(0)).ok);
    assert((await send(5)).ok);
    assert((await send(0)).ok);
    assert.deepEqual(sent,[['5',1],['5',2],['5',2],['0',1],['5',3],['0',2]]);
    server.set('5',9);
    assert.equal((await send(5)).code,'duplicate_seq');
    assert((await send(5)).ok);
    assert.equal(sent.at(-1)[1],10);
    server.delete('5');
    assert.equal((await send(5)).code,'out_of_order');
    assert((await send(5)).ok);
    assert.deepEqual(sent.at(-1),['5',1]);
    h.ctx.clearPaneQueue('cc_q',5);
    assert((await send(5)).ok);
    const epoch = sent.at(-1)[0];
    assert.notEqual(epoch,'5');
    assert((await send(5)).ok);
    assert.deepEqual(sent.slice(-2),[[epoch,1],[epoch,2]]);
  });

  await runTest('An old input failure cannot pause the replacement terminal or strand its pending Enter', async () => {
    const wait = deferred(), sent=[];
    const h = createHarness({fetch:async (url,init)=>{
      const body=JSON.parse(init.body); sent.push(body);
      if(sent.length===1)return {status:409,ok:false,json:()=>wait.promise};
      return {status:200,ok:true,json:async()=>({ok:true})};
    }});
    const send = key => h.ctx.enqueuePaneInput('cc_q','q',{session:'cc_q',key},{instId:7});
    const old=send('Up'), dropped=send('Enter');
    h.ctx.clearPaneQueue('cc_q',7);
    const fresh=send('Down');
    wait.resolve({error:'old terminal'});
    assert.equal((await old).ok,false);
    assert.equal((await dropped).paused,true);
    assert((await fresh).ok);
    assert.deepEqual(sent.map(x=>[x.key,x.input_seq]),[['Up',1],['Down',1]]);
    assert.notEqual(sent[0].pane_instance,sent[1].pane_instance);
  });

  // 11. C05 + C06: Both-dirty conflict cancel/confirm, rmRole referenced warning, save blocked while loading
  await runTest('C05/C06: both-dirty conflict choice, rmRole flow ref warning, and save blocked while loading', async () => {
    const posts = [];
    const defLoad = deferred();
    const h = createHarness({
      noxterm: true,
      fetch: async (url, init) => {
        if (init?.method === 'POST') {
          posts.push({ url, body: JSON.parse(init.body) });
          return { status: 200, ok: true, json: async () => ({ ok: true, name: 'A.toml', workspace: '/ws', revision: 'rev-2', mtime: 200 }) };
        }
        if (url.startsWith('/api/template?name=slow.toml')) return { status: 200, ok: true, json: () => defLoad.promise };
        if (url.startsWith('/api/template_raw?name=slow.toml')) return { status: 200, ok: true, json: () => defLoad.promise };
        if (url.startsWith('/api/template?')) {
          return {
            status: 200, ok: true, json: async () => ({
              name: 'A.toml', revision: 'rev-1', mtime: 100, task: 't', principles: 'P',
              council: { workspace: '/ws', max_rounds: 2, until_converge: false, max_turns_per_run: 40, gap_seconds: 25, turn_timeout: 300, on_rate_limit: 'ask', strip_mcp: true },
              coordinator: { enabled: false, cli: 'claude', prompt: '', command: '', model: '', effort: '', autonomy: 'full' },
              roles: [
                { name: 'author', cli: 'echo', prompt: 'p1', command: '', model: '', effort: '', autonomy: 'full', visibility: 'full' },
                { name: 'reviewer', cli: 'echo', prompt: 'p2', command: '', model: '', effort: '', autonomy: 'full', visibility: 'full' },
              ],
              flow: [{ role: 'author', prompt: 'step 1', parallel: false }],
            }),
          };
        }
        if (url.startsWith('/api/template_raw?')) return { status: 200, ok: true, json: async () => ({ name: 'A.toml', revision: 'rev-1', mtime: 100, text: '# orig\n' }) };
        if (url.startsWith('/api/roles?')) return { status: 200, ok: true, json: async () => [] };
        return { status: 200, ok: true, json: async () => ({}) };
      },
    });
    h.$('tpl').value = 'A.toml';
    await h.ctx.loadTpl();

    // Edit BOTH form and raw
    h.$('e_rounds').value = '9';
    h.$('rawtoml').value = '# custom raw comment\n';

    // Cancel conflict -> zero POSTs, both drafts preserved
    h.setConfirm(false);
    await h.ctx.saveTpl();
    assert.equal(posts.length, 0, 'Canceling both-dirty conflict must NOT POST');
    assert.equal(h.$('rawtoml').value, '# custom raw comment\n');

    // Confirm saving form -> POSTs form, preserves raw draft untouched!
    h.setConfirm(true);
    await h.ctx.saveTpl();
    assert.equal(posts.length, 1);
    assert.equal(h.$('rawtoml').value, '# custom raw comment\n', 'Raw draft must survive form save');

    // rmRole on 'author' (referenced by flow step #1) warns user; canceling keeps role
    h.confirmCalls.length = 0;
    h.setConfirm(false);
    h.ctx.rmRole(0);
    assert(h.confirmCalls.some(m => m.includes('author') && m.includes('1')), 'Deleting referenced role must warn with step number');
    assert.equal(h.evalIn('T.roles.length'), 2);

    // Save blocked while slow load is in flight
    h.$('tpl').value = 'slow.toml';
    const slowP = h.ctx.loadTpl();
    const beforePosts = posts.length;
    await h.ctx.saveTpl();
    await h.ctx.saveRaw();
    assert.equal(posts.length, beforePosts, 'Save must be blocked while template is loading');
    defLoad.resolve({ error: 'canceled' });
    await slowP;
  });

  // 12. 2026-12-27: Coalescing short plain-text runs & pane independence
  await runTest('2026-12-27: coalesces queued text runs, splits on control keys, and keeps panes independent', async () => {
    const defA1 = deferred(), defB1 = deferred();
    const sent = [];
    const h = createHarness({
      fetch: async (url, init) => {
        if (url === '/api/keys') {
          const body = JSON.parse(init.body);
          sent.push(body);
          if (body.session === 'cc_paneA' && body.input_seq === 1) return { status: 200, ok: true, json: () => defA1.promise };
          if (body.session === 'cc_paneB' && body.input_seq === 1) return { status: 200, ok: true, json: () => defB1.promise };
          return { status: 200, ok: true, json: async () => ({ ok: true }) };
        }
        return { status: 200, ok: true, json: async () => ({ ok: true }) };
      },
    });
    // Pane A sends 'x' (in-flight), then 'y', 'z', '\r' queued behind it -> 'y'+'z' coalesce into 'yz', '\r' stays separate!
    h.ctx.xtermInput('cc_paneA', 'a', 'x');
    h.ctx.xtermInput('cc_paneA', 'a', 'y');
    h.ctx.xtermInput('cc_paneA', 'a', 'z');
    h.ctx.xtermInput('cc_paneA', 'a', '\r');

    // While pane A is blocked on 'x', pane B sends 'q' immediately without waiting for pane A!
    h.ctx.xtermInput('cc_paneB', 'b', 'q');
    assert.equal(sent.filter(x => x.session === 'cc_paneB').length, 1, 'Slow pane A must NOT block pane B');
    defB1.resolve({ ok: true });

    defA1.resolve({ ok: true });
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    const paneASent = sent.filter(x => x.session === 'cc_paneA');
    assert.deepEqual(paneASent.map(x => x.key || x.text), ['x', 'yz', 'Enter']);
    assert.deepEqual(paneASent.map(x => x.input_seq), [1, 2, 3]);
  });

  const failed = results.filter(r => !r.ok);
  console.log(`\nSummary: ${results.length - failed.length}/${results.length} passed`);
  if (failed.length) process.exitCode = 1;
})();
