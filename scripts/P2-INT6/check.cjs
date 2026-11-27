// Pouze Docker jrc-p2int6: timeout 600s node --max-old-space-size=2048 scripts/P2-INT6/check.cjs
const {chromium} = require('/opt/jrc-tools/node_modules/playwright');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const net = require('node:net');
const fixture = JSON.parse(fs.readFileSync('brightbean/.cache/int6-fixture.json', 'utf8'));
const origin = 'http://127.0.0.1:13986';
const shots = 'ops/screenshoty/sprint-feedback/P2-INT6';
const video = '.cache/p2int6/test-video.mp4';
(async () => {
  // Přesměrování pouze uvnitř dev kontejneru: i HTTP redirecty zachovají veřejný původ.
  const sockets = new Set();
  const proxy = net.createServer(socket => {
    const upstream = net.connect(8080,'jrc-proxy');
    for(const connection of [socket,upstream]) {
      sockets.add(connection);
      connection.on('close',()=>sockets.delete(connection));
      connection.on('error',()=>{socket.destroy();upstream.destroy();});
    }
    socket.pipe(upstream).pipe(socket);
  });
  await new Promise(resolve=>proxy.listen(13986,'127.0.0.1',resolve));
  const browser = await chromium.launch({headless: true});
  try {
    const context = await browser.newContext({viewport: {width:1440,height:900}, locale:'en-US'});
    await context.addCookies([{...fixture.cookie, url:origin}]);
    for(let attempt=0;attempt<30;attempt++) {
      const response = await context.request.get(origin+fixture.detail+'?tab=caption');
      const ready = response.ok();
      await response.dispose();
      if(ready) break;
      if(attempt===29) throw new Error('Testovací aplikace není připravena');
      await new Promise(resolve=>setTimeout(resolve,500));
    }
    const page = await context.newPage();
    page.setDefaultTimeout(20000);
    const errors = [], writes = [];
    page.on('pageerror', e => {errors.push(String(e));console.error('Page error:',String(e));});
    page.on('console', message => {if(message.type()==='error') console.error('Console:',message.text());});
    page.on('requestfailed', request => {
      if(request.failure()?.errorText !== 'net::ERR_ABORTED') console.error('Request failed:',request.method(),new URL(request.url()).pathname,request.failure());
    });
    page.on('response', response => {if(response.status()>=400) console.error('HTTP:',response.status(),response.url());});
    page.on('request', r => { if(r.method() !== 'GET') writes.push(r.url()); });
    const go = async tab => {await page.goto(origin + fixture.detail + '?tab=' + tab); await page.locator('#content-tabpanel[data-tab="'+tab+'"]').waitFor();};
    await go('caption');
    const field = page.locator('[data-caption-field]');
    await page.waitForFunction(() => document.querySelector('[data-caption-field]')?.readOnly === false);
    assert.equal(await field.inputValue(), 'Current caption');
    const before = writes.length;
    await page.getByRole('button', {name:/^V1/}).click();
    await page.waitForFunction(() => document.querySelector('[data-caption-field]')?.value === 'Historical caption');
    await page.waitForTimeout(1800);
    assert.equal(writes.length, before, 'Prohlížení historie nesmí zapisovat');
    assert.equal(await field.getAttribute('readonly'), '');
    await page.screenshot({path:shots+'/caption-history-1440.png'});
    await page.getByRole('button',{name:'Back to latest',exact:true}).click();
    await page.waitForFunction(() => document.querySelector('[data-caption-field]')?.value === 'Current caption');
    await page.getByRole('button',{name:'Actions for V2',exact:true}).click();
    await page.getByRole('menuitem',{name:'Rename',exact:true}).waitFor({state:'visible'});
    await page.keyboard.press('Escape');
    assert.equal(writes.length, before);
    console.log('PASS: historie caption bez zápisu, aktuální text a menu zachovány');

    await page.evaluate(()=>window.jrcTabs.preload());
    await page.locator('[data-tab-link="content"]').click();
    await page.locator('#content-tabpanel[data-tab="content"]').waitFor();
    const existingVideos = await page.locator('[data-carousel] [data-open-video]').count();
    for(let i=existingVideos;i<2;i++) {
      const append = page.locator('[data-video-channel^="append:"]');
      if(await append.count()) {
        const key = await append.getAttribute('data-video-channel');
        const tab = page.locator('[data-video-tab="'+key+'"]');
        if(await tab.count()) await tab.click();
      }
      const card = page.locator('[data-video-channel]:not(.hidden)');
      await card.locator('[data-video-file]').setInputFiles(video);
      await page.waitForEvent('load', {timeout:60000});
      await page.waitForFunction(n => document.querySelectorAll('[data-carousel] ol > [data-item]').length === n, i+2);
      await page.waitForTimeout(1200);
    }
    console.log('PASS: dvě skutečná videa nahraná do FreeFrame');
    const items = page.locator('[data-carousel] ol > [data-item]');
    const videoItems = items.filter({has:page.locator('[data-open-video]')});
    const first = await videoItems.first().getAttribute('data-item');
    const second = await videoItems.nth(1).getAttribute('data-item');
    const identities = await page.locator('[data-video-channel^="item:"]').evaluateAll(nodes => Object.fromEntries(nodes.map(n => [n.dataset.videoChannel,n.dataset.uploadKey])));
    await Promise.all([page.waitForEvent('load'), videoItems.nth(1).locator('[data-item-up]').click()]);
    await page.waitForFunction(id => document.querySelector('[data-carousel] ol > [data-item]:nth-child(2)')?.dataset.item === id, second);
    await page.locator('[data-video-channel] [data-version]').first().waitFor({state:'attached'});
    assert.deepEqual(await page.locator('[data-video-channel^="item:"]').evaluateAll(nodes => Object.fromEntries(nodes.map(n => [n.dataset.videoChannel,n.dataset.uploadKey]))), identities);
    const secondData = await page.evaluate(key => JSON.parse(document.getElementById('jrc-video-data').textContent).find(c=>c.key===key),'item:'+second);
    await page.evaluate(({key,version}) => document.getElementById('jrc-video').dispatchEvent(new CustomEvent('jrc-video:show',{detail:{key,version}})),{key:fixture.output,version:secondData.versions[0].id});
    await page.locator('[data-video-channel="item:'+second+'"]:not(.hidden)').waitFor();
    await page.locator('[data-item="'+first+'"] [data-open-video]').click();
    const target = page.locator('[data-video-channel="item:'+first+'"]');
    await target.waitFor({state:'visible'});
    const player = await page.evaluate(key => JSON.parse(document.getElementById('jrc-video-data').textContent).find(c=>c.key===key),'item:'+first);
    await page.waitForFunction(({key,path}) => document.querySelector('[data-video-channel="'+key+'"] [data-video-sso] input[name=next]')?.value.startsWith(path),{key:'item:'+first,path:player.player_path});
    await page.evaluate(() => document.getElementById('jrc-video').dispatchEvent(new CustomEvent('jrc-video:refresh')));
    const counts = await page.locator('[data-video-channel^="item:"]').evaluateAll(nodes => Object.fromEntries(nodes.map(n=>[n.dataset.videoChannel,n.querySelectorAll('[data-version]').length])));
    const started = page.waitForRequest(r => r.url().endsWith('/start/') && r.method()==='POST');
    const completed = page.waitForResponse(r => r.url().endsWith('/complete/') && r.request().method()==='POST' && r.ok());
    const videoDrag = await page.evaluateHandle(bytes => {
      const data = new DataTransfer();
      data.items.add(new File([new Uint8Array(bytes)],'test-video.mp4',{type:'video/mp4'}));
      return data;
    },[...fs.readFileSync(video)]);
    await page.locator('[data-carousel] ol').first().dispatchEvent('dragenter',{dataTransfer:videoDrag});
    await page.locator('[data-video-drop-kind="video"]').dispatchEvent('drop',{dataTransfer:videoDrag});
    await videoDrag.dispose();
    const request = await started;
    assert.equal(JSON.parse(request.postData()).channel, 'item:'+first);
    await page.waitForFunction(({key,count}) => document.querySelector('[data-video-channel="'+key+'"]')?.querySelectorAll('[data-version]').length === count+1, {key:'item:'+first,count:counts['item:'+first]});
    assert.equal(await page.locator('[data-video-channel="item:'+second+'"] [data-version]').count(), counts['item:'+second]);
    await completed;
    await target.locator('[data-video-progress]').waitFor({state:'hidden'});
    await page.screenshot({path:shots+'/content-reordered-1440.png'});
    console.log('PASS: prohození videí, obnovení stavu a verze ke správné položce');

    // Files a text/plain rozlišují soubor a přesun položky carouselu.
    for(const selector of ['#content-tabpanel', '[data-carousel] ol', '.jrc-image-history textarea', '#jrc-video']) {
      const dt = await page.evaluateHandle(() => {const d=new DataTransfer();d.items.add(new File(['x'],'test.srt',{type:'text/plain'}));return d;});
      await page.locator(selector).first().dispatchEvent('dragenter',{dataTransfer:dt});
      await page.locator('[data-video-overlay]').waitFor({state:'visible'});
      await page.locator(selector).first().dispatchEvent('dragleave',{dataTransfer:dt});
      await dt.dispose();
    }
    const dt = await page.evaluateHandle(() => {const d=new DataTransfer();d.items.add(new File(['x'],'test.srt',{type:'text/plain'}));return d;});
    await page.locator('[data-carousel] ol').dispatchEvent('dragenter',{dataTransfer:dt});
    await page.screenshot({path:shots+'/content-drop-1440.png'});
    await page.locator('[data-video-drop-kind="video"]').dispatchEvent('drop',{dataTransfer:dt});
    await page.getByText(/This is an SRT file/).waitFor();
    await dt.dispose();
    const subtitles = await page.evaluateHandle(() => {
      const data = new DataTransfer();
      data.items.add(new File(['1\n00:00:00,000 --> 00:00:01,000\nGarden\n'],'captions.srt',{type:'text/plain'}));
      return data;
    });
    const subtitleVersion = await target.getAttribute('data-selected-version');
    assert(subtitleVersion,'SRT má cíl v otevřené verzi');
    const transcript = page.waitForResponse(r=>r.url().includes('/versions/'+subtitleVersion+'/transcript/') && r.request().method()==='POST' && r.ok());
    await page.locator('.jrc-image-history textarea').first().dispatchEvent('dragenter',{dataTransfer:subtitles});
    await page.locator('[data-video-drop-kind="srt"]').dispatchEvent('drop',{dataTransfer:subtitles});
    assert.equal((await (await transcript).json()).filename,'captions.srt');
    await subtitles.dispose();
    console.log('PASS: překryv nad carouselem, obrázkovými komentáři a přehrávačem; SRT ve Video odmítnuto');

    await page.locator('[data-tab-link="thumbnails"]').click();
    await page.locator('#content-tabpanel[data-tab="thumbnails"]').waitFor();
    const existingThumbnails = await page.locator('[data-thumbnail-version]').count();
    for(let i=existingThumbnails;i<2;i++) {
      await Promise.all([page.waitForEvent('load'),page.locator('[data-thumbnail-input]').setInputFiles('brightbean/.cache/int6-thumbnail.png')]);
      await page.waitForFunction(n=>document.querySelectorAll('[data-thumbnail-version]').length === n,i+1);
    }
    const latestThumbnail = await page.locator('[data-thumbnail-image]').first().getAttribute('src');
    await page.setViewportSize({width:390,height:844});
    await page.goto(origin+fixture.calendar+'?mode=calendar&view=month');
    const agenda = page.locator('.calendar-mobile-agenda');
    await agenda.waitFor({state:'visible'});
    await agenda.locator('[data-calendar-thumbnail]').waitFor({state:'visible'});
    assert.equal(await agenda.locator('[data-calendar-thumbnail]').getAttribute('src'),latestThumbnail);
    assert.match(await agenda.locator('[data-calendar-item-count]').innerText(),/3 items/);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
    await agenda.locator('[data-calendar-item-count]').scrollIntoViewIfNeeded();
    await page.screenshot({path:shots+'/calendar-390.png'});
    await go('content');
    await page.locator('[data-carousel] h3').first().scrollIntoViewIfNeeded();
    await page.screenshot({path:shots+'/content-390.png'});
    await go('caption');
    await page.waitForFunction(()=>document.querySelector('[data-caption-field]')?.readOnly===false);
    const mobileWrites = writes.length;
    await page.getByRole('button',{name:/^V1/}).click();
    await page.waitForFunction(()=>document.querySelector('[data-caption-field]')?.value==='Historical caption');
    await page.waitForTimeout(1200);
    assert.equal(writes.length,mobileWrites,'Mobilní historie nesmí zapisovat');
    await page.screenshot({path:shots+'/caption-history-390.png'});
    assert.deepEqual(errors,[]);
    console.log('PASS: mobilní kalendář — 3 položky, nejnovější thumbnail, bez přetékání; Content a historie caption 390×844');

    const emptyOutput = await context.newPage();
    let navigations = 0;
    await emptyOutput.route('http://int6.local/reuse',route=>{
      navigations++;
      return route.fulfill({contentType:'text/html',body:`<div id="jrc-video"><article data-video-channel="output"></article></div><script id="jrc-video-data" type="application/json">[{"key":"item:new","output_key":"output","versions":[{"id":"version"}]}]</script>`});
    });
    await emptyOutput.goto('http://int6.local/reuse');
    await emptyOutput.addScriptTag({content:fs.readFileSync('brightbean/apps/jrc_video/static/jrc_video/video-tab.js','utf8')});
    await Promise.all([emptyOutput.waitForEvent('load'),emptyOutput.evaluate(()=>document.getElementById('jrc-video').dispatchEvent(new CustomEvent('jrc-video:show',{detail:{key:'output',version:'version'}})))]);
    assert.equal(navigations,2,'Kopie do prázdného výstupu musí obnovit chybějící panel položky');
    assert.deepEqual(await emptyOutput.evaluate(()=>JSON.parse(sessionStorage.getItem('jrc-video-open:/reuse'))),{key:'item:new',version:'version'});
    await emptyOutput.close();
    await go('content');
    const destination = await page.evaluate(()=>JSON.parse(document.getElementById('jrc-video-data').textContent).filter(c=>c.versions.length).at(-1));
    await page.evaluate(destination=>sessionStorage.setItem('jrc-video-open:'+location.pathname,JSON.stringify({key:destination.key,version:destination.versions[0].id})),destination);
    await page.reload();
    await page.locator('[data-video-channel="'+destination.key+'"]:not(.hidden)').waitFor();
    await page.locator('[data-version="'+destination.versions[0].id+'"] > details[open]').waitFor({state:'attached'});
    assert.equal(await page.evaluate(()=>sessionStorage.getItem('jrc-video-open:'+location.pathname)),null);
    console.log('PASS: převzetí videa do prázdného výstupu obnoví panel po přidělení klíče položky');
  } catch(error) {
    const page = browser.contexts()[0]?.pages()[0];
    if(page) {
      await page.screenshot({path:shots+'/failure.png'}).catch(()=>{});
      console.error('Carousel:',await page.locator('[data-carousel-error]').allTextContents());
      console.error('Video:',await page.locator('[data-video-error]').allTextContents());
    }
    throw error;
  } finally {await browser.close(); for(const socket of sockets) socket.destroy();proxy.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
