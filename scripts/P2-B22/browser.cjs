// Only in Docker: timeout 580s node --max-old-space-size=2048 scripts/P2-B22/browser.cjs
const {chromium} = require('/opt/jrc-tools/node_modules/playwright');
const fs = require('node:fs');
const http = require('node:http');
const assert = require('node:assert/strict');
const out = 'ops/screenshoty/kolo2/P2-B22';
fs.mkdirSync(out, {recursive:true});
const data = JSON.parse(fs.readFileSync('brightbean/output/p2b22-browser.env.local'));
(async () => {
 const proxy = http.createServer((req,res) => {
   const upstream=http.request({hostname:'jrc-proxy',port:8080,path:req.url,method:req.method,headers:req.headers},response=>{res.writeHead(response.statusCode,response.headers);response.pipe(res);});
   upstream.setTimeout(15000,()=>upstream.destroy());upstream.on('error',()=>res.destroy());req.pipe(upstream);
 });
 await new Promise(resolve=>proxy.listen(13922,'127.0.0.1',resolve));
 const browser=await chromium.launch({headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
 try {
  // Component behavior: real Chromium, native form validation and DOM events.
  const fixture=await browser.newPage({viewport:{width:390,height:844}});
  fixture.setDefaultTimeout(8000);
  const fixtureErrors=[];fixture.on('pageerror',error=>fixtureErrors.push(error.message));
  await fixture.clock.install();
  await fixture.setContent(`<style>:root{--primary:#6d28d9;--primary-text:#6d28d9;--primary-soft:#faf5ff;--primary-ring:#ddd6fe;--accent-text:white}</style><form id="test"><label for="sample">Channel</label><select id="sample" name="channel" required><option value="">Choose channel</option><option value="a">Alpha</option><option value="b" disabled>Blocked</option><optgroup label="Available"><option value="c">Charlie</option><option value="l">Long label repeated for checking mobile wrapping and a narrow screen with many many words</option></optgroup></select><button id="submit" name="action" value="save">Save</button><button type="reset">Reset</button></form><div id="info"></div><div id="error"></div>`);
  await fixture.addStyleTag({path:'brightbean/apps/jrc_ui/static/jrc_ui/ui.css'});
  await fixture.addScriptTag({path:'brightbean/apps/jrc_ui/static/jrc_ui/ui.js'});
  await fixture.evaluate(()=>{window.changeCount=0;document.querySelector('#sample').addEventListener('change',()=>window.changeCount++);document.querySelector('#test').addEventListener('submit',event=>{event.preventDefault();window.submits=(window.submits||0)+1;window.submitAction=event.submitter?.value;});});
  const trigger=fixture.locator('.jrc-select-trigger').first();
  await trigger.click();
  await fixture.getByRole('option',{name:'Blocked',exact:true}).click({force:true});
  assert.equal(await fixture.locator('#sample').inputValue(),'');
  await fixture.locator('[role=listbox]').press('Home');
  await fixture.locator('[role=listbox]').press('ArrowDown');
  await fixture.locator('[role=listbox]').press('ArrowDown');
  await fixture.locator('[role=listbox]').press('Enter');
  assert.equal(await fixture.locator('#sample').inputValue(),'c');
  assert.equal(await fixture.evaluate(()=>window.changeCount),1);
  assert.equal(await fixture.evaluate(()=>new FormData(document.querySelector('form')).get('channel')),'c');
  await trigger.press('l');
  const list=fixture.locator('[role=listbox]');
  const bounds=await list.boundingBox();assert(bounds.x>=0&&bounds.x+bounds.width<=391&&bounds.y>=0&&bounds.y+bounds.height<=845);
  await fixture.screenshot({path:`${out}/component-mobile-long-option.png`});
  await list.press('Escape');assert.equal(await trigger.getAttribute('aria-expanded'),'false');
  await fixture.getByRole('button',{name:'Reset',exact:true}).click();
  await fixture.clock.runFor(5);
  assert.equal(await fixture.locator('#sample').inputValue(),'');
  await fixture.locator('#submit').click();
  assert.equal(await fixture.evaluate(()=>window.submits||0),0);
  await fixture.getByRole('button',{name:'Dismiss message'}).click();
  await fixture.evaluate(()=>{const select=document.querySelector('#sample');select.value='a';select.dispatchEvent(new Event('change',{bubbles:true}));select.disabled=true;});
  await trigger.waitFor();assert(await trigger.isDisabled());
  await fixture.evaluate(()=>document.querySelector('#sample').disabled=false);
  await fixture.evaluate(()=>{const select=document.createElement('select');select.id='dynamic';select.innerHTML='<option>Dynamic</option><option>Second</option>';document.body.append(select);});
  await fixture.locator('#dynamic + button').waitFor();
  await fixture.evaluate(()=>{window.jrcUI.message(document.querySelector('#info'),'Saved','info');window.jrcUI.message(document.querySelector('#error'),'Failed','error');});
  await fixture.clock.fastForward(59000);assert(await fixture.locator('#info').isVisible());
  await fixture.clock.fastForward(2000);assert(await fixture.locator('#info').isHidden());assert(await fixture.locator('#error').isVisible());
  await fixture.evaluate(()=>window.jrcUI.message(document.querySelector('#info'),'Saved again'));assert(await fixture.locator('#info').isVisible());
  await fixture.locator('#error').getByRole('button',{name:'Dismiss message'}).click();assert(await fixture.locator('#error').isHidden());
  await fixture.evaluate(()=>{window.answer=null;window.jrcUI.confirm('Delete synthetic content?').then(value=>window.answer=value);});
  await fixture.getByRole('dialog').waitFor();await fixture.getByRole('dialog').press('Escape');
  await fixture.waitForFunction(()=>window.answer===false);
  await fixture.evaluate(()=>{window.answer=null;window.jrcUI.confirm('Delete synthetic content?').then(value=>window.answer=value);});
  await fixture.getByRole('dialog').waitFor();
  await fixture.getByRole('dialog').getByRole('button',{name:'Confirm',exact:true}).focus();
  await fixture.keyboard.press('Tab');assert.equal(await fixture.evaluate(()=>document.activeElement.textContent),'Cancel');
  await fixture.keyboard.press('Shift+Tab');assert.equal(await fixture.evaluate(()=>document.activeElement.textContent),'Confirm');
  await fixture.keyboard.press('Enter');await fixture.waitForFunction(()=>window.answer===true);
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
  await fixture.locator('[role=listbox]').press('Escape');
  assert.deepEqual(fixtureErrors,[]);await fixture.close();
  console.log('Component: keyboard, disabled/empty/grouped/dynamic options, native validation/reset, change, FormData, 60s/error notices, dialog focus/Esc/Enter, submitter and HTMX passed.');

  for(const viewport of [{width:1440,height:900},{width:390,height:844}]) {
   const mobile=viewport.width===390;
   const context=await browser.newContext({viewport,isMobile:mobile,hasTouch:mobile});
   const page=await context.newPage();page.setDefaultTimeout(12000);
   const errors=[];page.on('pageerror',error=>{errors.push(error.message);console.error('PAGE ERROR',error.message);});
   page.on('dialog',dialog=>{errors.push('Unexpected native dialog: '+dialog.type());dialog.dismiss();});
   const goto=async path=>{const response=await page.goto('http://127.0.0.1:13922'+path);assert.equal(response.status(),200,path);};
   const shot=async name=>page.screenshot({path:`${out}/${mobile?'mobile':'desktop'}-${name}.png`,fullPage:true});
   const fit=async()=>assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'page overflow');
   await goto('/jrc/accounts/login/');await page.locator('[name=login]').fill(data.email);await page.locator('[name=password]').fill(data.password);
   await Promise.all([page.waitForURL(url=>!url.pathname.includes('/accounts/login')),page.getByRole('button',{name:'Log in',exact:true}).click()]);
   for(const [index,client] of data.clients.entries()) {
    const theme=index?'dark':'light';
    await goto(client.board);await page.locator('#filter-channel + .jrc-select-trigger').click();
    await page.getByRole('option',{name:'No channel',exact:true}).waitFor();await fit();await shot(`${theme}-board-select`);
    await page.locator('[role=listbox]').press('Escape');
    await goto(client.detail);await fit();
    const newButton=page.locator('.sidebar-new-wrap .btn-brand').first();
    const colours=await newButton.evaluate(el=>({bg:getComputedStyle(el).backgroundColor,fg:getComputedStyle(el).color,border:getComputedStyle(el).borderTopWidth}));
    assert.equal(colours.bg,index?'rgb(109, 40, 217)':'rgb(255, 230, 0)');assert.equal(colours.fg,index?'rgb(255, 255, 255)':'rgb(0, 0, 0)');assert.equal(colours.border,'0px');
    await shot(`${theme}-detail`);
    await page.locator('#content-delete button').click();await page.getByRole('dialog').waitFor();await shot(`${theme}-confirm`);
    await page.getByRole('dialog').getByRole('button',{name:'Cancel',exact:true}).click();
    // Real AJAX tab inserts the visibility select after page load.
    await page.locator('[data-tab-link="concept"]').click();
    await page.locator('[data-content-panel] select[name=visibility] + .jrc-select-trigger').first().waitFor();
    await page.locator('[data-content-panel] select[name=visibility] + .jrc-select-trigger').first().click();
    await page.getByRole('option',{name:'Team and client',exact:true}).click();
    assert.equal(await page.locator('[data-content-panel] select[name=visibility]').first().inputValue(),'external');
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
    await goto(client.calendar);await fit();await shot(`${theme}-calendar`);
    await goto(client.profile);await fit();await shot(`${theme}-settings`);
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
