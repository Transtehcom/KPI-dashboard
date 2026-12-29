// Optional end-to-end UI test. All requests are intercepted in an empty browser context.
const assert = require("node:assert/strict");
const {test} = require("node:test");
const {execFileSync} = require("node:child_process");
const fs = require("node:fs");

const options={skip:!process.env.TTK_TEST_BROWSER, timeout:45000};
test("one save registers the selected letters and preserves file scope",options,t=>scenario(t,false));
test("mailbox setup, selection and separate confirmation send only the reviewed subset",options,t=>scenario(t,true));
async function scenario(t,delivery) {
  const {chromium}=require("playwright");
  const html=execFileSync("python",["-B","-c",[
    "from app import sellbird_panel as p,sellbird_clients as c",
    "import sys",
    "data=b'<html lang=\"en\"><head><meta charset=\"utf-8\"></head><body><div class=\"active\" id=\"prospects\"><div class=\"section-head\"></div></div><div id=\"outbox-banner\"></div></body></html>'",
    "page=p.mounted_content('/',data,'/sellbird/test',drafts_only=True,registration=True,delivery="+(delivery?"True":"False")+")",
    "sys.stdout.buffer.write(c.mount_directory('/',page))"
  ].join("\n")],{encoding:"utf8"});
  const browser=await chromium.launch({executablePath:process.env.TTK_TEST_BROWSER,headless:true,
    args:["--disable-background-networking","--disable-sync","--no-first-run"]});
  t.after(()=>browser.close());
  const page=await browser.newPage({serviceWorkers:"block",locale:"ru-RU",viewport:{width:1366,height:850}});
  page.setDefaultTimeout(5000);
  const errors=[],created=[],single=[],unhandled=[];
  const confirmed=[],reviewed=[];
  const sender="test@transtehcom.ru";
  let box={address:sender,connected:false,revision:null,signature:""};
  page.on("pageerror",e=>errors.push(e.message));
  const people=Array.from({length:20},(_,i)=>({id:String(i+1),company:"Завод "+(i+1),
    contacts:[{companyId:String(i+1),email:"factory"+i+"@example.test"}]}));
  await page.route("**/*",route=>{
    const req=route.request(), url=new URL(req.url()), path=url.pathname;
    const json=data=>route.fulfill({json:data});
    if(url.origin!=="http://127.0.0.1:19000") {unhandled.push(url.origin);return route.abort();}
    if(path==="/sellbird/test/") return route.fulfill({contentType:"text/html; charset=utf-8",
      body:html.replace("</head>",'<script src="/auth.js"></script><script>function goTab(){}</script></head>')});
    if(path==="/auth.js") return route.fulfill({contentType:"text/javascript; charset=utf-8",
      body:fs.readFileSync("app/sellbird_auth.js","utf8")+"\n"+fs.readFileSync("app/sellbird_directory.js","utf8")});
    if(/^\/assets\/sellbird-letters\.(js|css)$/.test(path)) return route.fulfill({path:"web"+path});
    if(path.endsWith("/personal/account"))return json({name:"Сотрудник"});
    if(path.endsWith("/personal/codex"))return json({ready:false});
    if(path.endsWith("/directory/page"))return json({ready:true,updated:1,total:1,items:[{id:"19",name:"Тестовый контакт",
      emails:["buyer@example.test"],companies:[{id:"11",name:"Завод А"},{id:"12",name:"Завод Б"}]}]});
    const data=req.postDataJSON();
    switch(path.split("/").pop()){
      case "library":return json({crm:true,registration:true,delivery,manager:true,personalDirectory:true,
        documents:{"494":"Свободное письмо"},free:["494"],variables:[],templates:[],batchLimit:100});
      case "directory":return json({items:[],total:0});
      case "crm-companies":return json({items:people,total:20});
      case "preview":return json({rows:data.rows.map((r,index)=>({...r,index,subject:data.spec.subject,body:data.spec.body}))});
      case "create":created.push(data);return json({rows:data.rows.map((r,i)=>({state:"created",id:"a"+i}))});
      case "registrations":return json({items:people.map((r,i)=>({id:"a"+i,created:1234567890,company:r.company,
        letterId:String(500+i),number:String(2001+i),date:"2026-12-29",files:i?1:2,status:"ready",
        delivery:confirmed.length&&[0,2].includes(i)?{state:"sent",sender,accepted:"2026-12-29T12:15:00+05:00"}:null}))});
      case "mailbox":return json(box);
      case "mail-connect":
        if(data.address!==sender || data.password!=="test-password")return route.fulfill({status:403,json:{error:"Неверные данные"}});
        box={address:sender,connected:true,revision:"revision",signature:data.signature};
        return json(box);
      case "mail-review":
        reviewed.push(data.ids);
        return json({ticket:"review"+reviewed.length,sender,items:data.ids.map((id,i)=>({
          id,company:"Завод "+id,letterId:"51"+i,number:String(2001+i),address:id+"@example.test",
          subject:"Проверка "+id,body:"Текст\n\n"+box.signature,files:i+1}))});
      case "mail-confirm":confirmed.push(data);return json({selected:2});
      case "draft":single.push(data);return json({success:true,state:"created",id:"s1"});
      default:unhandled.push(path);return route.abort();
    }
  });
  const file=name=>({name,mimeType:"application/pdf",buffer:Buffer.from("%PDF-"+name)});
  await page.goto("http://127.0.0.1:19000/sellbird/test/");
  await page.click('[data-sbl-open="compose"]');
  await page.fill("#sbl-subject","Предложение");
  await page.fill("#sbl-body","Наш текст");
  await page.click('[data-source="crm-companies"]');
  await page.click("#sbl-all");
  await page.click("#sbl-action");
  await page.waitForSelector("#sbl-shared-files:visible");
  await page.setInputFiles("#sbl-shared-files",file("Общий.pdf"));
  assert.match(await page.textContent("#sbl-shared-info"),/Общий.pdf/);
  await page.locator("#sbl-preview-list input[type=file]").first().setInputFiles(file("Только первый.pdf"));
  assert.match(await page.textContent("#sbl-action"),/оформить в Б24 · 20/);
  await page.click("#sbl-action");
  await page.waitForSelector("#sbl-registrations a");
  assert.equal(created.length,1);
  assert.equal(created[0].rows.length,20);
  assert.equal(created[0].register,true);
  assert.deepEqual(created[0].links,people.map((_,i)=>i?[0]:[0,1]));
  assert.deepEqual(created[0].files.map(f=>f.name),["Общий.pdf","Только первый.pdf"]);
  assert.equal(Buffer.from(created[0].files[1].data,"base64").toString(),"%PDF-Только первый.pdf");
  assert.equal(await page.locator("#sbl-registrations a").count(),20);
  assert.equal(await page.locator("#sbl-registrations a").first().getAttribute("href"),
    "https://crm.transtehcom.ru/crm/type/1050/details/500/");
  assert.match(await page.textContent("#sbl-progress"),/20 из 20/);
  if(delivery) {
    await page.click('[data-tab="mailbox"]');
    await page.waitForSelector("#sbl-mail-password:visible");
    assert.equal(await page.inputValue("#sbl-mail-address"),sender);
    assert.equal(await page.isEditable("#sbl-mail-address"),false);
    await page.fill("#sbl-mail-password","test-password");
    await page.fill("#sbl-mail-signature","Сотрудник");
    await page.click("#sbl-mail-save");
    await page.waitForSelector("#sbl-mail-remove:visible");
    assert.equal(await page.inputValue("#sbl-mail-password"),"");
    assert.deepEqual(confirmed,[]);
    await page.click('[data-tab="registrations"]');
    await page.waitForSelector('#sbl-registrations [data-deliver]');
    assert.equal(await page.locator("[data-deliver]:checked").count(),0);
    await page.check('[data-deliver="a0"]');
    await page.check('[data-deliver="a2"]');
    await page.click("#sbl-action");
    await page.waitForSelector("#sbl-mail-review-list .sbl-tile");
    assert.match(await page.textContent("#sbl-mail-review-list"),/a2@example\.test/);
    assert.match(await page.textContent("#sbl-mail-review-list"),/Сотрудник/);
    assert.equal(await page.isDisabled("#sbl-action"),true);
    assert.deepEqual(confirmed,[]);
    await page.click("#sbl-mail-back");
    await page.waitForSelector('[data-deliver="a2"]:checked');
    await page.click("#sbl-action");
    await page.check("#sbl-mail-agree");
    assert.deepEqual(confirmed,[]);
    await page.click("#sbl-action");
    await page.waitForSelector('#sbl-registrations [data-state="sent"]');
    assert.deepEqual(reviewed,[["a0","a2"],["a0","a2"]]);
    assert.deepEqual(confirmed,[{ticket:"review2",confirmed:true}]);
    assert.equal(await page.locator("#sbl-registrations [data-deliver]").count(),18);
    assert.equal(await page.locator("#sbl-registrations [data-deliver]:checked").count(),0);
    assert.doesNotMatch(await page.locator("body").innerText(),/Отправка отключена|Только черновики/);
  } else {
    assert.equal(await page.locator('[data-tab="mailbox"]:visible').count(),0);
  }
  await page.click("#sbl-close");
  await page.evaluate(()=>directoryView("prospects"));
  await page.click("#prospects summary");
  await page.click("#prospects .sb-mail button");
  await page.selectOption("#personal-choice","12");
  assert.equal(await page.inputValue("#personal-company"),"Завод Б");
  await page.fill("#personal-draft [name=subject]","Заявка");
  await page.fill("#personal-draft [name=body]","Письмо");
  await page.setInputFiles("#personal-files",file("Приложение.pdf"));
  await page.click("#personal-draft [type=submit]");
  await page.getByText("Письмо сохранено.",{exact:false}).waitFor();
  assert.equal(single.length,1);
  assert.deepEqual({...single[0],files:single[0].files.map(f=>f.name)},
      {register:true,companyId:"12",contactId:"19",company:"Завод Б",to:"buyer@example.test",
       subject:"Заявка",body:"Письмо",files:["Приложение.pdf"]});
  assert.equal(await page.inputValue("#personal-files"),"");
  assert.equal(await page.locator("#personal-dispatch").count(),0);
  assert.deepEqual(errors,[]);
  assert.deepEqual(unhandled,[]);
}
