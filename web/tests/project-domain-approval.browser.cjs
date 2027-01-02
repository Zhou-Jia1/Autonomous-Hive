// Browser contract for project recording. All network responses are local fixtures.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { build } = require("esbuild");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");

test("录入一次、服务端草稿复核、范围拒绝后回退及版本冲突", async t => {
  const script = await build({
    stdin: { contents: `
      import React, {useState} from "react";
      import {createRoot} from "react-dom/client";
      import {ProjectForm,projectDomainDeniedMessage} from "./src/security/forms";
      import {emptyCatalog} from "./src/security/model";
      function Fixture(){
        const [error,setError] = useState("");
        return <ProjectForm catalog={{...emptyCatalog,grants:[{id:"grant",tools:["security.check.execute"],domains:["permitted.example.test"]}]}}
          owner="tenant:actor" busy={false} error={error} failure={e=>setError(e.message)} close={()=>{}}
          save={async data=>{window.attempt=data;setError(projectDomainDeniedMessage)}}/>;
      }
      createRoot(document.getElementById("root")).render(<Fixture/>);
    `, loader:"tsx",resolveDir:path.resolve(__dirname,"..") },
    bundle:true, write:false, jsx:"automatic", define:{"process.env.NODE_ENV":'"production"'}
  });
  const browser = await chromium.launch({headless:true});
  t.after(()=>browser.close());
  const origin = "http://127.0.0.1:61234";
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  let draft=null, conflict=false;
  const calls=[], unexpected=[], errors=[];
  page.on("pageerror",err=>errors.push(err.message));
  await page.route("**/*", route=>{
    const req=route.request(), url=new URL(req.url()), key=url.pathname, method=req.method();
    if(url.origin!==origin){unexpected.push(url.origin);return route.abort();}
    if(key==="/")return route.fulfill({contentType:"text/html",body:'<div id="root"></div><script src="/app.js"></script>'});
    if(key==="/app.js")return route.fulfill({contentType:"text/javascript",body:script.outputFiles[0].text});
    if(!["/api/platform/v1/security/project-drafts","/api/platform/v1/security/project-drafts/d1"].includes(key)){
      unexpected.push(key);return route.fulfill({status:404,json:{}});
    }
    calls.push(method);
    if(method==="GET")return route.fulfill({json:{items:draft?[draft]:[]}});
    const body=req.postDataJSON();assert(req.headers()["idempotency-key"]);
    assert.deepEqual(Object.keys(body).sort(),(method==="PATCH"?["name","description","environment","targets","version"]:["name","description","environment","targets"]).sort());
    if(method==="PATCH"){assert.equal(body.version,draft.version);if(conflict)return route.fulfill({status:409,json:{detail:"版本冲突"}});}
    else assert.equal(method,"POST");
    draft={...body,id:"d1",version:(draft?.version||0)+1,name:body.name||"design.example.test",status:"draft",
      input_review:{mode:"offline",status:"completed",network_requests:0,targets:[{host:"design.example.test",notes:["本机测试服务端的说明"]}]}};
    return route.fulfill({json:draft});
  });
  await page.goto(origin);
  const target=page.getByLabel("目标 URL 1",{exact:true}), goal=page.getByLabel("测试目标与交付要求"), mode=page.getByLabel("保存方式");
  await target.fill("design.example.test/app");await goal.fill("核对录入配置");
  await mode.selectOption("project");assert.equal(await target.inputValue(),"design.example.test/app");
  assert.equal(await page.getByRole("combobox",{name:/从已有授权域名选入/}).count(),0);
  assert.equal(await page.getByText("当前授权域名",{exact:true}).isVisible(),false);
  await page.getByRole("button",{name:"保存项目",exact:true}).click();
  await page.getByRole("alert").filter({hasText:"目标域名超出当前授权"}).waitFor();
  const attempt=await page.evaluate(()=>window.attempt);assert.equal(attempt.targets[0].path_prefix,"/app");assert.equal(attempt.description,"核对录入配置");
  await mode.selectOption("draft");await page.getByRole("button",{name:"保存并检查配置"}).click();
  await page.getByText("本机测试服务端的说明",{exact:true}).waitFor();
  assert.equal(draft.targets[0].url,"https://design.example.test/app");assert.equal(await page.getByText("当前修改尚未保存",{exact:false}).count(),0);
  await page.reload();await page.getByRole("button",{name:"打开已保存草稿"}).click();
  await page.getByRole("button",{name:"design.example.test",exact:true}).click();await page.getByText("本机测试服务端的说明",{exact:true}).waitFor();
  assert.equal(await goal.inputValue(),"核对录入配置");
  await goal.fill("修改检查说明");await page.getByText(/当前修改尚未保存/).waitFor();
  conflict=true;await page.getByRole("button",{name:"保存并检查配置"}).click();await page.getByRole("alert").filter({hasText:"其他页面更新"}).waitFor();
  assert.equal(await goal.inputValue(),"修改检查说明");assert.equal(draft.version,1);
  conflict=false;await page.getByRole("button",{name:"保存并检查配置"}).click();await page.getByRole("alert").waitFor({state:"hidden"});
  await page.waitForFunction(()=>!document.querySelector("button.sc-primary:disabled"));
  assert.equal(draft.version,2);assert.equal(draft.description,"修改检查说明");
  assert.deepEqual(calls,["POST","GET","PATCH","PATCH"]);assert.deepEqual(unexpected,[]);assert.deepEqual(errors,[]);
});
