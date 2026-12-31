// Run with Node.js and playwright-core. No cloud traffic or credentials.
const { chromium } = require('playwright-core');
const { pathToFileURL } = require('node:url');
const path = require('node:path');
const assert = require('node:assert/strict');

async function run() {
  const browser = await chromium.launch({channel:'msedge',headless:true});
  try {
    const page = await browser.newPage({viewport:{width:390,height:760},isMobile:true,hasTouch:true});
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    page.on('dialog', d => d.accept());
    page.setDefaultTimeout(3500);
    await page.addInitScript(() => {
      window.Phone = {
        state:()=>sessionStorage.getItem('state'),
        store:data=>{sessionStorage.setItem('state',data);return true},
        configured:k=>sessionStorage[k] === 'yes',
        editKey:k=>{sessionStorage[k]='yes';receive('keys','saved')},
        listen:on=>receive(on?'live':'stopped',''),
        ask:(model,body)=>window.requests.push(JSON.parse(body)),
        cancel:()=>{},
        exportMarkdown:text=>window.exported=text,
        importResume:()=>receive('resume','<script>bad()</script> 项目')
      };
      window.requests = [];
    });
    const click = id => page.click('#'+id);
    const nav = name => page.click('nav [data-page="'+name+'"]');
    const text = id => page.textContent('#'+id);
    const emit = (kind,str='') => page.evaluate(([k,s])=>window.receive(k,s),[kind,str]);
    await page.goto(pathToFileURL(path.resolve(__dirname,'../android/assets/index.html')).href);
    assert.equal(await text('active'),'默认档案');
    for (const width of [320,360,390,430,650]) {
      await page.setViewportSize({width,height:750});
      for(const name of ['prep','settings','history','live']) {
        await nav(name);
        assert.equal(await page.evaluate(()=>document.body.scrollWidth<=innerWidth),true);
      }
    }
    await click('hint');
    assert.ok(await page.isVisible('#tip'));
    await click('next');
    await click('use');
    const q = await page.inputValue('#question');
    assert.equal(q,await text('sample'));
    await click('submit');
    assert.ok(await page.isVisible('#settings'));
    await click('deep');
    await click('qwen');
    await nav('prep');
    await page.fill('#role','测试岗位');
    await click('file');
    await click('save');
    await nav('live');
    assert.equal(await page.inputValue('#question'),q);
    await click('submit');
    assert.match(await page.evaluate(()=>requests[0][1].content),/测试岗位/);
    assert.match(await page.evaluate(()=>requests[0][0].content),/直接照读/);
    assert.equal(await text('answerTitle'),'口述回答');
    await emit('token','答');
    await emit('token','案 <img src=x>');
    await emit('done');
    assert.equal(await text('response'),'额，答案 <img src=x>');
    await click('auto');
    await click('listen');
    await emit('partial','为什么');
    await emit('final','为什么选择这份工作？');
    await emit('final','请介绍自己。');
    await page.waitForFunction(()=>requests.length===2);
    assert.equal(await text('asked'),'为什么选择这份工作？\n请介绍自己。');
    await emit('token','额');
    await emit('token','，第二题');
    await emit('done');
    assert.equal(await text('response'),'额，第二题');
    await emit('final','如何处理？');
    await click('listen');
    await page.waitForTimeout(1500);
    assert.equal(await page.evaluate(()=>requests.length),2);
    await click('submit');
    await emit('error','断网');
    assert.equal(await page.inputValue('#question'),'如何处理？');
    await nav('history');
    await click('export');
    assert.match(await page.evaluate(()=>exported),/答案 <img src=x>/);
    assert.equal(await page.locator('details').count(),2);
    await click('review');
    await emit('token','复盘内容');
    assert.equal(await text('response'),'复盘内容');
    await click('stop');
    await nav('prep');
    await click('create');
    await page.fill('#role','第二份');
    await click('save');
    await page.reload();
    assert.equal(await text('active'),'第二份');
    await nav('history');
    assert.equal(await page.locator('details').count(),0);
    await nav('prep');
    await page.selectOption('#pick','0');
    await nav('history');
    assert.equal(await page.locator('details').count(),2);
    await click('erase');
    assert.equal(await page.locator('details').count(),0);
    assert.deepEqual(errors,[]);
    console.log('Mobile UI checks passed');
  } finally { await browser.close(); }
}
run().catch(error=>{console.error(error);process.exitCode=1});
