// Spouštět pouze run-browser.sh: Docker, limit paměti a celkový limit <10 minut.
process.env.LANG = process.env.LC_ALL = 'C.UTF-8';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {createHash} = require('node:crypto');
const {chromium} = require('playwright');
assert.equal(process.env.JRC_PROJECT, 'jrc-p2b27');
const out = 'ops/test-output/P2-B27', shots = 'ops/screenshoty/kolo2/P2-B27';
const fixture = JSON.parse(fs.readFileSync(`${out}/sessions.json`));
const base = 'http://127.0.0.1:13927/jrc';
const detail = `${base}/workspace/${fixture.workspace}/content/${fixture.post}/`;
const file = path.resolve(`${out}/Žlutý klip.mp4`);
const srtFile = path.resolve(`${out}/Přepis.srt`);
const srt = '1\r\n00:00:00,000 --> 00:00:01,500\r\nPříliš žluťoučký kůň úpěl ďábelské ódy.\r\n';
const results = [], errors = [];
function card(page) { return page.locator('[data-video-channel]:visible').first(); }
async function login(browser, role, width=1440, tab='video') {
  const context = await browser.newContext({viewport:{width,height:width===1440?900:844},acceptDownloads:true,permissions:['clipboard-read','clipboard-write']});
  await context.route(/^https?:\/\/(?!127\.0\.0\.1:13927(?:\/|$))/, r => r.abort());
  await context.addCookies([{...fixture[role].cookie,url:base+'/'}]);
  const page = await context.newPage(); page.setDefaultTimeout(20000);
  page.on('pageerror', e => errors.push(e.message));
  const response=await page.goto(detail+'?tab='+tab);
  assert.equal(response.status(),200,role+' '+tab+' HTTP status');
  return {page,context};
}
async function shot(page,name) {
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name+': horizontal overflow');
  await page.screenshot({path:`${shots}/${name}.png`,fullPage:true});
}
// Native Chromium drag events include an actual locally generated file, not fake upload replies.
async function drag(page, source, target, screenshot, direct=false) {
  const client = await page.context().newCDPSession(page);
  const data = {items:[], files:[source], dragOperationsMask:1};
  const entry = direct ? target : page.locator('#jrc-video');
  await entry.scrollIntoViewIfNeeded();
  const box = await entry.boundingBox();
  await client.send('Input.dispatchDragEvent',{type:'dragEnter',x:box.x+20,y:Math.max(40,box.y+15),data});
  await target.waitFor({state:'visible'});
  await target.scrollIntoViewIfNeeded();
  const dest = await target.boundingBox();
  const x=dest.x+dest.width/2, y=dest.y+Math.min(dest.height/2,120);
  await client.send('Input.dispatchDragEvent',{type:'dragOver',x,y,data});
  if(screenshot) await shot(page,screenshot);
  await client.send('Input.dispatchDragEvent',{type:'drop',x,y,data});
  await client.detach();
}
async function ready(page,n) {
  await page.waitForFunction(n => document.querySelector('[data-video-channel]:not(.hidden)').querySelectorAll('[data-status=ready]').length===n,n,{timeout:120000});
}
(async()=> {
  if(!fs.existsSync(file)) execFileSync('ffmpeg',['-hide_banner','-loglevel','error','-y','-f','lavfi','-i','testsrc2=size=1920x1080:rate=25:duration=2','-c:v','libx264','-threads','2','-preset','ultrafast','-pix_fmt','yuv420p',file],{timeout:60000});
  fs.writeFileSync(srtFile,Buffer.concat([Buffer.from([255,254]),Buffer.from(srt,'utf16le')]));
  const browser = await chromium.launch({headless:true,args:['--disable-dev-shm-usage','--js-flags=--max-old-space-size=2048']});
  try {
    const {page,context}=await login(browser,'owner');
    if(process.argv[2]==='upload') {
      if(!await card(page).locator('[data-version]').count()) await shot(page,'desktop-empty');
      for(let n=1;n<=2;n++) {
        if(await card(page).locator('[data-version]').count()>=n) continue;
        await drag(page,file,page.locator('[data-video-drop-kind=video]'),`desktop-video-drop-${n}`);
        await ready(page,n);
        assert(!await card(page).locator('[data-video-drop]').isVisible());
      }
      await shot(page,'desktop-versions');
      results.push('Dvě skutečná nahrání MP4 přes nativní drag & drop, po prvním bez velké plochy.');
    } else if(process.argv[2]==='encoding') {
      await ready(page,2);
      const row=card(page).locator('[data-version]').nth(1);
      await row.locator('summary').click();
      const previous=await row.locator('[data-transcript-name]').innerText();
      const response=page.waitForResponse(r=>r.url().endsWith('/transcript/') && r.request().method()==='POST');
      await row.locator('[data-transcript-file]').setInputFiles({name:'Ambiguous.srt',mimeType:'text/plain',buffer:Buffer.from('1\n00:00:00,000 --> 00:00:01,500\nnaïve','latin1')});
      assert.equal((await response).status(),400);
      await row.locator('[data-transcript-error]').filter({hasText:'Save the file as UTF-8'}).waitFor();
      assert.equal(await row.locator('[data-transcript-name]').innerText(),previous);
      await row.locator('[data-transcript-error]').scrollIntoViewIfNeeded();
      await shot(page,'desktop-encoding-error');
      await row.locator('[data-transcript-preview]').click();
      await row.locator('[data-transcript-text]').filter({hasText:'Příliš žluťoučký kůň'}).waitFor();
      await context.close();
      results.push('Nejednoznačné Windows-1252: čitelná chyba s návodem uložit UTF-8; starší SRT název i obsah zůstal beze změny.');
    } else {
      await ready(page,2);
      let requests=0;
      page.on('request',r=>{if(r.method()==='POST' && /\/(start|transcript)\/$/.test(r.url())) requests++;});
      await drag(page,srtFile,page.locator('[data-video-drop-kind=video]'));
      await page.locator('[data-video-error]').first().filter({hasText:'This is an SRT file'}).waitFor();
      await drag(page,file,page.locator('[data-video-drop-kind=srt]'));
      await page.locator('[data-video-error]').first().filter({hasText:'This field accepts .srt'}).waitFor();
      assert.equal(requests,0,'wrong destination must not send a request');
      await shot(page,'desktop-wrong-type');
      const older=card(page).locator('[data-version]').nth(1);
      await older.locator('summary').click();
      const saved=page.waitForResponse(r=>r.url().endsWith('/transcript/') && r.request().method()==='POST');
      await drag(page,srtFile,page.locator('[data-video-drop-kind=srt]'),'desktop-srt-target-v1');
      const savedResponse=await saved;
      assert.equal(savedResponse.status(),200);
      assert(savedResponse.url().includes(await older.getAttribute('data-version')));
      await older.locator('[data-transcript-preview]').click();
      await older.locator('[data-transcript-text]').filter({hasText:'Příliš žluťoučký kůň'}).waitFor();
      await shot(page,'desktop-srt-preview');
      await older.locator('[data-transcript-close]').click();
      assert(!await older.locator('[data-transcript-text]').isVisible());
      await older.locator('[data-transcript-preview]').click();
      await older.locator('[data-transcript-text]').waitFor({state:'visible'});
      await page.keyboard.press('Escape');
      assert(!await older.locator('[data-transcript-text]').isVisible());
      // Direct drop into the actual SRT region, preserving that version as its target.
      const section=older.locator('[data-transcript]');
      await section.scrollIntoViewIfNeeded();
      const direct=page.waitForResponse(r=>r.url().endsWith('/transcript/') && r.request().method()==='POST');
      await drag(page,srtFile,section,null,true);
      assert.equal((await direct).status(),200);
      const newer=card(page).locator('[data-version]').first();
      await newer.locator('summary').click();
      const [chooser]=await Promise.all([page.waitForEvent('filechooser'),newer.getByRole('button',{name:'Choose file',exact:true}).click()]);
      const chosen=page.waitForResponse(r=>r.url().endsWith('/transcript/') && r.request().method()==='POST');
      await chooser.setFiles({name:'Chosen.srt',mimeType:'text/plain',buffer:Buffer.from(srt)});
      const chosenResponse=await chosen;
      assert.equal(chosenResponse.status(),200);
      assert(chosenResponse.url().includes(await newer.getAttribute('data-version')));
      const finalButton=newer.getByRole('button',{name:'Mark as final for publishing',exact:true});
      if(await finalButton.count()) await finalButton.click();
      await newer.getByText('Final for publishing',{exact:true}).first().waitFor();
      await context.close();
      for (const role of ['owner','manager','editor','client','viewer']) {
        for (const width of [1440,390]) {
          const state=await login(browser,role,width,'publish');
          const p=state.page;
          assert.equal(await p.locator('[data-publish-caption]').count(),2);
          assert.equal(await p.locator('[data-publish-content]').count(),2);
          assert.equal(await p.locator('[data-channel-thumbnail]').count(),2);
          assert.equal(await p.getByRole('link',{name:'Download final video',exact:true}).count(),['owner','manager','client'].includes(role)?1:0);
          await p.locator('[data-publish-preview] img').waitFor();
          await p.waitForFunction(()=>document.querySelector('[data-publish-preview] img')?.naturalWidth>0);
          await p.locator('[data-publish-content]').first().scrollIntoViewIfNeeded();
          assert.equal(await p.getByRole('link',{name:'Download thumbnail',exact:true}).count(),['owner','manager','client'].includes(role)?1:0);
          await shot(p,`${role}-${width}-publish`);
          if(role==='owner' && width===1440) {
            await p.getByRole('button',{name:'Copy caption',exact:true}).first().click();
            await p.locator('[data-copy-status]').first().filter({hasText:'Caption copied.'}).waitFor();
            assert((await p.evaluate(()=>navigator.clipboard.readText())).includes('Příliš žluťoučký kůň'));
            const [videoDownload]=await Promise.all([p.waitForEvent('download'),p.getByRole('link',{name:'Download final video',exact:true}).click()]);
            const sha=data=>createHash('sha256').update(data).digest('hex');
            assert.equal(sha(fs.readFileSync(await videoDownload.path())),sha(fs.readFileSync(file)));
            const [thumbnailDownload]=await Promise.all([p.waitForEvent('download'),p.getByRole('link',{name:'Download thumbnail',exact:true}).click()]);
            assert.equal(fs.readFileSync(await thumbnailDownload.path()).subarray(1,4).toString(),'PNG');
          }
          await p.locator('[data-publish-preview]').click();
          const dialog=p.locator('[data-publish-dialog]');
          await dialog.waitFor({state:'visible'});
          const iframe=await (await dialog.locator('iframe').elementHandle()).contentFrame();
          await iframe.waitForFunction(()=>document.querySelector('video')?.videoHeight>0,null,{timeout:90000});
          assert.equal(await iframe.locator('video').first().evaluate(v=>v.videoHeight),720);
          await iframe.waitForFunction(()=>document.querySelector('video')?.currentTime>.1,null,{timeout:20000});
          if(role==='owner') await shot(p,`${role}-${width}-player`);
          if(width===390) await dialog.locator('[data-publish-close]').click();
          else await p.keyboard.press('Escape');
          await dialog.waitFor({state:'hidden'});
          await p.waitForFunction(()=>document.querySelector('[data-publish-frame]').getAttribute('src')==='about:blank');
          assert.equal((await p.goto(detail+'?tab=video')).status(),200);
          if(['client','viewer'].includes(role)) {
            await card(p).dispatchEvent('dragenter',{dataTransfer:await p.evaluateHandle(()=>{const d=new DataTransfer();d.items.add(new File(['srt'],'x.srt'));return d;})});
            assert.equal(await p.locator('[data-video-overlay]').count(),0);
            assert.equal(await p.getByRole('button',{name:'Upload version',exact:true}).count(),0);
          } else assert(await p.getByRole('button',{name:'Choose file',exact:true}).first().isVisible());
          await card(p).locator('h3').scrollIntoViewIfNeeded();
          if(role==='owner' && width===390) await drag(p,srtFile,p.locator('[data-video-drop-kind=video]'),'mobile-two-fields');
          await shot(p,`${role}-${width}-video`);
          await state.context.close();
        }
      }
      results.push('Špatný typ v obou polích bez síťového zápisu; SRT do v1 a přímo do oblasti, UTF-16 s českou diakritikou, zavření tlačítkem a Esc.');
      results.push('Publish: všechny oddíly a role owner/manager/editor/client/viewer na 1440×900 a 390×844, finální video 720p a přehrání, zavření zastaví přehrávač.');
    }
    assert.deepEqual(errors,[],'browser errors');
    fs.writeFileSync(`${out}/browser-${process.argv[2]||'checks'}.json`,JSON.stringify({results,errors},null,2));
    console.log(results.join('\n'));
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
