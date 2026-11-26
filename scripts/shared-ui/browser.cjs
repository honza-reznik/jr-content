// Only in Docker: timeout 580s node --max-old-space-size=2048 scripts/shared-ui/browser.cjs
const {chromium} = require('/opt/jrc-tools/node_modules/playwright');
const fs = require('node:fs');
const http = require('node:http');
const assert = require('node:assert/strict');
const port = Number(process.env.JRC_UI_PORT || '13922');
assert(Number.isInteger(port) && port > 0 && port < 65536);
const out = process.env.JRC_UI_SCREENSHOTS || 'ops/screenshoty/shared-ui';
fs.mkdirSync(out, {recursive:true});
const data = process.env.JRC_UI_FIXTURE ? JSON.parse(fs.readFileSync(process.env.JRC_UI_FIXTURE)) : null;
(async () => {
 const proxy = http.createServer((req,res) => {
   const upstream=http.request({hostname:'jrc-proxy',port:8080,path:req.url,method:req.method,headers:req.headers},response=>{res.writeHead(response.statusCode,response.headers);response.pipe(res);});
   upstream.setTimeout(15000,()=>upstream.destroy());upstream.on('error',()=>res.destroy());req.pipe(upstream);
 });
 await new Promise(resolve=>proxy.listen(port,'127.0.0.1',resolve));
 const browser=await chromium.launch({headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
 try {
  // Component behavior: real Chromium, native form validation and DOM events.
  const fixture=await browser.newPage({viewport:{width:390,height:844}});
  fixture.setDefaultTimeout(8000);
  const fixtureErrors=[];fixture.on('pageerror',error=>fixtureErrors.push(error.message));
  await fixture.clock.install();
  await fixture.setContent(`<style>:root{--primary:#6d28d9;--primary-text:#6d28d9;--primary-soft:#faf5ff;--primary-ring:#ddd6fe;--accent-text:white}</style><form id="test"><label for="sample">Channel</label><select id="sample" name="channel" required><option value="">Choose channel</option><option value="a">Alpha</option><option value="b" disabled>Blocked</option><optgroup label="Available"><option value="c">Charlie</option><option value="l">Long label repeated for checking mobile wrapping and a narrow screen with many many words</option></optgroup></select><button id="submit" name="action" value="save">Save</button><button type="reset">Reset</button></form><div id="info"></div><div id="error"></div><p id="persistent" role="status">Click in the text to edit</p><p id="field-error" role="alert">Required field</p>`);
  // Tailwind preflight sets margin:0 on dialog; load it before our CSS to catch centering regressions.
  await fixture.addStyleTag({content:'* {margin:0}'});
  await fixture.addStyleTag({path:'brightbean/apps/jrc_ui/static/jrc_ui/ui.css'});
  await fixture.addScriptTag({path:'brightbean/apps/jrc_ui/static/jrc_ui/ui.js'});
  await fixture.evaluate(()=>{window.changeCount=0;document.querySelector('#sample').addEventListener('change',()=>window.changeCount++);document.querySelector('#test').addEventListener('submit',event=>{event.preventDefault();window.submits=(window.submits||0)+1;window.submitAction=event.submitter?.value;});});
  const trigger=fixture.locator('.jrc-select-trigger').first();
  await trigger.click();
  await fixture.getByRole('option',{name:'Blocked',exact:true}).click({force:true});
  assert.equal(await fixture.locator('#sample').inputValue(),'');
  await fixture.locator('[role=listbox]').press('Home');
  await fixture.keyboard.press('ArrowDown');
  await fixture.keyboard.press('ArrowDown');
  await fixture.keyboard.press('Enter');
  assert.equal(await fixture.locator('#sample').inputValue(),'c');
  assert.equal(await fixture.evaluate(()=>window.changeCount),1);
  await trigger.click();await fixture.getByRole('option',{name:'Charlie',exact:true}).click();
  assert.equal(await fixture.evaluate(()=>window.changeCount),1,'unchanged choice must not fire change');
  assert.match(await trigger.getAttribute('aria-labelledby'),/jrc-label-\d+ jrc-select-\d+-value/);
  assert.match(await trigger.ariaSnapshot(),/Channel Charlie/);
  assert.equal(await fixture.evaluate(()=>new FormData(document.querySelector('form')).get('channel')),'c');
  await trigger.press('l');
  const list=fixture.locator('[role=listbox]');
  const bounds=await fixture.locator('.jrc-select-list').boundingBox();assert(bounds.x>=0&&bounds.x+bounds.width<=391&&bounds.y>=0&&bounds.y+bounds.height<=845);
  await fixture.screenshot({path:`${out}/component-mobile-long-option.png`});
  await list.press('Escape');assert.equal(await trigger.getAttribute('aria-expanded'),'false');
  await fixture.getByRole('button',{name:'Reset',exact:true}).click();
  await fixture.clock.runFor(5);
  assert.equal(await fixture.locator('#sample').inputValue(),'');
  await fixture.locator('#submit').click();
  assert.equal(await fixture.evaluate(()=>window.submits||0),0);
  await fixture.evaluate(()=>{document.querySelector('#test').requestSubmit();document.querySelector('#test').requestSubmit();});
  assert.equal(await fixture.locator('#jrc-notices .jrc-toast').count(),1,'one validation notice per select');
  await fixture.getByRole('button',{name:'Dismiss message'}).click();
  await fixture.evaluate(()=>{const select=document.querySelector('#sample');select.value='a';select.dispatchEvent(new Event('change',{bubbles:true}));select.disabled=true;});
  await trigger.waitFor();assert(await trigger.isDisabled());
  await fixture.evaluate(()=>document.querySelector('#sample').disabled=false);
  await fixture.evaluate(()=>document.querySelector('#sample').classList.add('hidden'));
  assert(await trigger.isHidden());
  await fixture.evaluate(()=>document.querySelector('#sample').classList.remove('hidden'));
  await trigger.waitFor();
  await fixture.evaluate(()=>{const select=document.createElement('select');select.id='dynamic';select.innerHTML='<option>Dynamic</option><option>Second</option>';document.body.append(select);});
  await fixture.locator('#dynamic + button').waitFor();
  await fixture.evaluate(()=>{
    const sidebar=document.createElement('aside');sidebar.id='jrc-navigation';sidebar.style.cssText='position:fixed;inset:0 auto 0 0;width:76px;background:grey;z-index:10';
    const modal=document.createElement('div');modal.id='overlay';modal.style.cssText='position:fixed;inset:0;z-index:50;background:#0008';
    document.body.append(sidebar,modal);
  });
  await fixture.setViewportSize({width:1440,height:900});
  assert.equal(await fixture.evaluate(()=>document.elementFromPoint(25,450).id),'overlay','modal must cover sidebar');
  await fixture.evaluate(()=>{document.querySelector('#overlay').remove();document.querySelector('#jrc-navigation').remove();});
  await fixture.setViewportSize({width:390,height:844});
  await fixture.evaluate(()=>{
    window.jrcUI.message(document.querySelector('#info'),'Saved','info');window.jrcUI.message(document.querySelector('#error'),'Failed','error');
    const server=document.createElement('p');server.id='server-notice';server.dataset.jrcNotice='info';server.textContent='Server notice';document.body.append(server);
  });
  await fixture.locator('#server-notice .jrc-notice-close').waitFor();
  await fixture.clock.fastForward(59000);assert(await fixture.locator('#info').isVisible());
  await fixture.clock.fastForward(2000);
  assert(await fixture.locator('#persistent').isVisible());assert(await fixture.locator('#field-error').isVisible());
  assert.equal(await fixture.locator('#persistent button, #field-error button').count(),0);
  await fixture.evaluate(()=>{document.querySelector('#persistent').textContent='Read only';});
  await fixture.clock.fastForward(61000);assert(await fixture.locator('#persistent').isVisible());
  assert.equal(await fixture.locator('#persistent button').count(),0);
  assert(await fixture.locator('#info').isHidden());assert(await fixture.locator('#server-notice').isHidden());assert(await fixture.locator('#error').isVisible());
  await fixture.evaluate(()=>window.jrcUI.message(document.querySelector('#info'),'Saved again'));assert(await fixture.locator('#info').isVisible());
  await fixture.locator('#error').getByRole('button',{name:'Dismiss message'}).click();assert(await fixture.locator('#error').isHidden());
  await fixture.evaluate(()=>{window.answer=null;window.jrcUI.confirm('Delete synthetic content?').then(value=>window.answer=value);});
  await fixture.getByRole('dialog').waitFor();
  const box = await fixture.getByRole('dialog').boundingBox();
  assert(Math.abs(box.x + box.width/2 - 195)<2 && Math.abs(box.y + box.height/2 - 422)<2,'dialog must be centered');
  await fixture.getByRole('dialog').press('Escape');
  await fixture.waitForFunction(()=>window.answer===false);
  await fixture.evaluate(()=>{window.answer=null;window.jrcUI.confirm('Delete synthetic content?').then(value=>window.answer=value);});
  await fixture.getByRole('dialog').waitFor();
  await fixture.getByRole('dialog').getByRole('button',{name:'Confirm',exact:true}).focus();
  await fixture.keyboard.press('Tab');assert.equal(await fixture.evaluate(()=>document.activeElement.textContent),'Cancel');
  await fixture.keyboard.press('Shift+Tab');assert.equal(await fixture.evaluate(()=>document.activeElement.textContent),'Confirm');
  await fixture.keyboard.press('Enter');await fixture.waitForFunction(()=>window.answer===true);
  await fixture.evaluate(()=>{window.answer=null;window.jrcUI.confirm('Cancel with Enter?').then(value=>window.answer=value);});
  await fixture.getByRole('dialog').getByRole('button',{name:'Cancel',exact:true}).focus();
  await fixture.keyboard.press('Enter');await fixture.waitForFunction(()=>window.answer===false);
  await fixture.evaluate(()=>{window.answer=null;window.jrcUI.confirm('Ignore repeated Enter?').then(value=>window.answer=value);});
  await fixture.getByRole('dialog').waitFor();
  await fixture.getByRole('dialog').dispatchEvent('keydown',{key:'Enter',repeat:true,bubbles:true});
  assert.equal(await fixture.evaluate(()=>window.answer),null);
  await fixture.getByRole('dialog').getByRole('button',{name:'Cancel',exact:true}).click();
  // Data-attribute forms preserve their actual submitter and submit only once.
  await fixture.evaluate(()=>document.querySelector('#test').dataset.jrcConfirm='Submit form?');
  await fixture.locator('#submit').click();await fixture.getByRole('dialog').getByRole('button',{name:'Cancel',exact:true}).click();
  assert.equal(await fixture.evaluate(()=>window.submits||0),0);
  await fixture.locator('#submit').click();await fixture.getByRole('dialog').getByRole('button',{name:'Confirm',exact:true}).click();
  await fixture.waitForFunction(()=>window.submits===1);assert.equal(await fixture.evaluate(()=>window.submitAction),'save');
  // HTMX's resumable request must bypass its native confirmation exactly once.
  await fixture.evaluate(()=>{window.htmxIssued=0;const event=new CustomEvent('htmx:confirm',{bubbles:true,cancelable:true,detail:{question:'Remove item?',issueRequest(skip){if(skip)window.htmxIssued++;}}});document.body.dispatchEvent(event);});
  await fixture.getByRole('dialog').getByRole('button',{name:'Confirm',exact:true}).click();
  await fixture.waitForFunction(()=>window.htmxIssued===1);
  await fixture.evaluate(()=>{const select=document.createElement('select');select.id='multiple';select.multiple=true;select.innerHTML='<option value="one">One</option><option value="two">Two</option>';document.body.append(select);});
  await fixture.locator('#multiple + button').click();
  await fixture.getByRole('option',{name:'One',exact:true}).click();await fixture.getByRole('option',{name:'Two',exact:true}).click();
  assert.deepEqual(await fixture.locator('#multiple').evaluate(el=>[...el.selectedOptions].map(o=>o.value)),['one','two']);
  await fixture.getByRole('option',{name:'One',exact:true}).click();
  assert.deepEqual(await fixture.locator('#multiple').evaluate(el=>[...el.selectedOptions].map(o=>o.value)),['two']);
  await fixture.getByRole('button',{name:'Clear — all',exact:true}).click();
  assert.deepEqual(await fixture.locator('#multiple').evaluate(el=>[...el.selectedOptions].map(o=>o.value)),[]);
  // Real Alpine x-model and change handlers, without database fixtures.
  await fixture.evaluate(()=>document.body.insertAdjacentHTML('beforeend', `<section id="calendar-filter" x-data="{channels: [], reloads: 0}"><select multiple class="cal-filter-select" x-model="channels" @change="reloads++" aria-label="Channels"><option value="one">One channel</option><option value="two">Two channels</option></select></section><div id="htmx-target"></div>`));
  await fixture.addScriptTag({path:'brightbean/static/js/alpine.min.js'});
  await fixture.locator('#calendar-filter .jrc-select-trigger').click();
  await fixture.getByRole('option',{name:'One channel',exact:true}).click();
  assert.deepEqual(await fixture.locator('#calendar-filter').evaluate(el=>({channels:Alpine.$data(el).channels,reloads:Alpine.$data(el).reloads})),{channels:['one'],reloads:1});
  assert(await fixture.locator('#calendar-filter .jrc-select').evaluate(el=>el.classList.contains('is-selected')));
  await fixture.locator('[role=listbox]').press('Tab');
  assert.equal(await fixture.evaluate(()=>document.activeElement.textContent),'Clear — all');
  await fixture.keyboard.press('Enter');
  assert.deepEqual(await fixture.locator('#calendar-filter').evaluate(el=>({channels:Alpine.$data(el).channels,reloads:Alpine.$data(el).reloads})),{channels:[],reloads:2});
  await fixture.addScriptTag({path:'brightbean/static/js/htmx.min.js'});
  await fixture.evaluate(()=>htmx.swap('#htmx-target','<select aria-label="Swapped"><option>HTMX option</option></select>',{swapStyle:'innerHTML'}));
  await fixture.locator('#htmx-target .jrc-select-trigger').click();
  await fixture.getByRole('option',{name:'HTMX option',exact:true}).waitFor();
  await fixture.locator('[role=listbox]').press('Escape');
  // A notice's dismiss button must not become part of native field validation text.
  await fixture.evaluate(()=>document.body.insertAdjacentHTML('beforeend','<form data-channel-icon-form><input type="file"><p data-icon-status></p><button type="submit">Upload icon</button></form>'));
  await fixture.addScriptTag({path:'brightbean/apps/jrc_channels/static/jrc_channels/icon-upload.js'});
  await fixture.locator('[data-channel-icon-form] input').setInputFiles({name:'invalid.png',mimeType:'image/png',buffer:Buffer.alloc(1024*1024+1)});
  assert.equal(await fixture.locator('[data-channel-icon-form] input').evaluate(el=>el.validationMessage),'Choose a PNG, JPG or WebP image up to 1 MB.');
  assert.equal(await fixture.locator('[data-icon-status] .jrc-notice-close').count(),1);
  assert.deepEqual(fixtureErrors,[]);await fixture.close();
  console.log('Component: keyboard, disabled/empty/grouped/dynamic options, native validation/reset, change, FormData, 60s/error notices, dialog focus/Esc/Enter, submitter and HTMX passed.');

  for(const viewport of data ? [{width:1440,height:900},{width:390,height:844}] : []) {
   const mobile=viewport.width===390;
   const context=await browser.newContext({viewport,isMobile:mobile,hasTouch:mobile});
   const page=await context.newPage();page.setDefaultTimeout(12000);
   const errors=[];page.on('pageerror',error=>{errors.push(error.message);console.error('PAGE ERROR',error.message);});
   page.on('dialog',dialog=>{errors.push('Unexpected native dialog: '+dialog.type());dialog.dismiss();});
   const goto=async path=>{const response=await page.goto('http://127.0.0.1:'+port+path);assert.equal(response.status(),200,path);};
   const shot=async name=>page.screenshot({path:`${out}/${mobile?'mobile':'desktop'}-${name}.png`,fullPage:true});
   const fit=async()=>assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'page overflow');
   await goto('/jrc/accounts/login/');await page.locator('[name=login]').fill(data.email);await page.locator('[name=password]').fill(data.password);
   await Promise.all([page.waitForURL(url=>!url.pathname.includes('/accounts/login')),page.getByRole('button',{name:'Log in',exact:true}).click()]);
   for(const [index,client] of data.clients.entries()) {
    const theme=index?'dark':'light';
    await goto(client.board);await page.locator('#filter-channel + .jrc-select-trigger').click();
    await page.getByRole('option',{name:'No channel',exact:true}).waitFor();await fit();await shot(`${theme}-board-select`);
    await page.locator('[role=listbox]').press('Escape');
    if(!mobile) {
      await page.evaluate(()=>Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:()=>Promise.reject(new Error('Clipboard unavailable'))}}));
      await page.locator('.board-card').first().click({button:'right'});
      await page.getByRole('menuitem',{name:'Copy link',exact:true}).click();
      await page.getByRole('dialog').waitFor();assert.match(await page.getByRole('dialog').textContent(),/Copy this content link:/);
      await shot(`${theme}-copy-link-fallback`);await page.getByRole('dialog').getByRole('button',{name:'OK',exact:true}).click();
    }
    await goto(client.detail);await fit();
    const newButton=page.locator('.sidebar-new-wrap .btn-brand').first();
    const colours=await newButton.evaluate(el=>({bg:getComputedStyle(el).backgroundColor,fg:getComputedStyle(el).color,border:getComputedStyle(el).borderTopWidth}));
    assert.equal(colours.bg,index?'rgb(109, 40, 217)':'rgb(255, 230, 0)');assert.equal(colours.fg,index?'rgb(255, 255, 255)':'rgb(0, 0, 0)');assert.equal(colours.border,'0px');
    await shot(`${theme}-detail`);
    await page.keyboard.press('Tab');await page.locator('.jrc-tab').first().focus();
    const focus=await page.locator('.jrc-tab').first().evaluate(el=>({outline:getComputedStyle(el).outlineColor,text:getComputedStyle(el).color,style:getComputedStyle(el).outlineStyle}));
    assert.equal(focus.style,'solid');assert.equal(focus.outline,focus.text,'focus uses readable accent');
    await shot(`${theme}-focus`);
    await page.locator('#content-delete button').click();await page.getByRole('dialog').waitFor();
    const dialogBox=await page.getByRole('dialog').boundingBox();
    assert(Math.abs(dialogBox.x+dialogBox.width/2-viewport.width/2)<2 && Math.abs(dialogBox.y+dialogBox.height/2-viewport.height/2)<2,'live dialog centering');
    await shot(`${theme}-confirm`);
    await page.getByRole('dialog').getByRole('button',{name:'Cancel',exact:true}).click();
    if(!mobile) {
      const deleteURL=await page.locator('#content-delete').getAttribute('action');
      await page.route(url=>url.pathname===new URL(deleteURL,page.url()).pathname,route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'Synthetic connection failure'})}));
      await page.locator('#content-delete button').click();
      await page.getByRole('dialog').getByRole('button',{name:'Confirm',exact:true}).click();
      const failure=page.locator('[data-delete-error]');await failure.getByRole('button',{name:'Dismiss message'}).waitFor();
      assert.equal(await failure.getAttribute('role'),'alert');await shot(`${theme}-delete-error`);
      await failure.getByRole('button',{name:'Dismiss message'}).click();assert(await failure.isHidden());
      await page.unrouteAll();
    }
    // Real AJAX tab inserts the visibility select after page load.
    await page.locator('[data-tab-link="concept"]').click();
    await page.locator('[data-content-panel] select[name=visibility] + .jrc-select-trigger').first().waitFor();
    await page.locator('[data-content-panel] select[name=visibility] + .jrc-select-trigger').first().click();
    await page.getByRole('option',{name:'Team and client',exact:true}).click();
    assert.equal(await page.locator('[data-content-panel] select[name=visibility]').first().inputValue(),'external');
    assert.equal(await page.locator('#script-message .jrc-notice-close, #script-lock .jrc-notice-close, [data-save-status] .jrc-notice-close').count(),0,'persistent editor statuses have no dismiss control');
    await shot(`${theme}-dynamic-tab`);
    await goto(client.detail+'?tab=video');
    const upload=page.getByRole('button',{name:'Upload version',exact:true});await upload.waitFor();
    assert.equal(await upload.evaluate(el=>getComputedStyle(el).backgroundColor),index?'rgb(109, 40, 217)':'rgb(255, 230, 0)');
    await shot(`${theme}-video-upload`);
    await goto('/jrc/board/new/');await fit();
    const create=page.getByRole('button',{name:'Create content',exact:true});
    assert.equal(await create.evaluate(el=>getComputedStyle(el).backgroundColor),index?'rgb(109, 40, 217)':'rgb(255, 230, 0)');
    await page.locator('#new-content-stage + .jrc-select-trigger').click();await shot(`${theme}-create-stage`);
    await page.locator('[role=listbox]').press('Escape');
    await goto(client.calendar);await fit();
    assert.match(await page.title(),/^Calendar/);
    const filter=page.locator('select[x-model="calendarFilters.channels"]');
    const filterTrigger=filter.locator('..').getByRole('button').first();
    await filterTrigger.click();
    assert(await page.locator('[role=option] .jrc-select-icon').count()>0,'channel platform icon');
    const channelId=await filter.locator('option').first().getAttribute('value');
    const reload=page.waitForResponse(response=>new URL(response.url()).searchParams.getAll('channel').includes(channelId));
    await page.getByRole('option').first().click();await reload;
    assert.deepEqual(await filter.evaluate(el=>[...el.selectedOptions].map(o=>o.value)),[channelId]);
    assert(await filter.locator('..').evaluate(el=>el.classList.contains('is-selected')));
    await shot(`${theme}-calendar-filter`);
    const clearReload=page.waitForResponse(response=>response.url().includes('/calendar/') && !new URL(response.url()).searchParams.has('channel'));
    await page.getByRole('button',{name:'Clear — all',exact:true}).click();await clearReload;
    assert.deepEqual(await filter.evaluate(el=>[...el.selectedOptions].map(o=>o.value)),[]);
    await shot(`${theme}-calendar`);
    await goto(client.profile);await fit();await shot(`${theme}-settings`);
    if(!mobile) {
      await goto(client.profile.replace('/profile/','/settings/'));
      await page.getByRole('button',{name:'Archive Workspace',exact:true}).click();
      const overlay=page.locator('[x-show="showArchiveModal"]').first();await overlay.waitFor();
      await page.waitForFunction(()=>[...document.querySelectorAll('[x-show="showArchiveModal"]')].every(el=>getComputedStyle(el).opacity==='1'));
      assert(await overlay.evaluate(el=>el.contains(document.elementFromPoint(25,innerHeight/2))),'live overlay must cover sidebar');
      await shot(`${theme}-modal-over-sidebar`);await page.keyboard.press('Escape');
    }
   }
   await goto(data.clients[1].detail);
   if(mobile) {
    await page.getByRole('button',{name:'Open navigation',exact:true}).click();
    const labels=await page.locator('#jrc-navigation nav > a .sidebar-nav-label').allTextContents();assert.deepEqual(labels.slice(0,2),['Content board','Calendar']);
    await shot('navigation');
   } else {
    await page.getByTitle('Collapse sidebar').click();
    await page.locator('.sidebar-collapsed').waitFor();
    assert(await page.locator('.jrc-about-label').isHidden());
    await page.locator('.sidebar-org-collapsed button').last().click();
    const menu=page.locator('.jrc-profile-menu');await menu.waitFor();const rect=await menu.boundingBox();assert(rect.width>=240&&rect.x>=60,'collapsed profile size/position');
    assert(await menu.evaluate(el=>{const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.right-8,r.top+r.height/2));}),'profile menu is covered');
    await shot('collapsed-profile');
   }
   assert.deepEqual(errors,[]);await context.close();
   console.log(`${mobile?'Mobile 390x844':'Desktop 1440x900'}: light/dark board, detail, asynchronous tab, confirmation, calendar, settings and navigation passed.`);
  }
 } finally {await browser.close();await new Promise(resolve=>proxy.close(resolve));}
})().catch(error=>{console.error(error);process.exit(1);});
