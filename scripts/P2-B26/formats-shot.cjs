// Chromium jen v jrc-p2b26-dev; snímek rozbalených formátů kanálu.
const fs = require('node:fs'); const http = require('node:http'); const {chromium} = require('playwright');
const seed = JSON.parse(fs.readFileSync('ops/test-output/P2-B26/seed.json','utf8').split('\n').find(l=>l.startsWith('{')));
const root='http://127.0.0.1:13926', base=root+'/jrc';
(async()=>{
  const server=http.createServer((req,res)=>{const u=http.request({hostname:'jrc-proxy',port:8080,path:req.url,method:req.method,headers:req.headers},r=>{res.writeHead(r.statusCode,r.headers);r.pipe(res);});u.on('error',()=>{res.writeHead(502);res.end();});req.pipe(u);});
  await new Promise(r=>server.listen(13926,'127.0.0.1',r));
  const b=await chromium.launch({headless:true});
  for (const [d,v] of [['desktop',{width:1440,height:900}],['mobile',{width:390,height:844}]]) {
    const c=await b.newContext({viewport:v}); await c.addCookies([{name:'sessionid',value:seed.session,url:base+'/'}]);
    const p=await c.newPage(); p.setDefaultTimeout(12000);
    await p.goto(`${base}/workspaces/${seed.workspace}/profile/`,{waitUntil:'networkidle'});
    await p.locator('[data-channel-formats] summary').click();
    const el=p.locator('[data-channel-formats]'); await el.scrollIntoViewIfNeeded();
    await el.screenshot({path:`ops/screenshoty/kolo2/P2-B26/${d}-formats-open.png`});
    await c.close();
  }
  await b.close(); server.close();
})().catch(e=>{console.error(e);process.exit(1);});
