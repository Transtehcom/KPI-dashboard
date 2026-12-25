// A proxy can normalize Host to :443 on the old :8443 URL. Keep the CSRF guard strict.
const assert=require("node:assert/strict"),test=require("node:test");
const vm=require("node:vm"),fs=require("node:fs");
const code=fs.readFileSync("web/assets/sellbird-letters.js","utf8");
const normal="https://kpi.transtehcom.ru", old=normal+":8443";
async function probe(origin,status,message) {
  const calls=[],moves=[];
  const ctx=vm.createContext({
    location:{origin,pathname:"/sellbird/test/",hash:"#private",replace:url=>moves.push(url)},
    document:{getElementById:()=>null},window:{},leaveWorkspace:url=>moves.push(url),
    authFetch:async(path,opts)=>{calls.push([path,opts.method,opts.body]);return Response.json({error:message},{status});}
  });
  vm.runInContext(code,ctx);
  await new Promise(resolve=>setImmediate(resolve));
  return {calls,moves};
}
test("a port mismatch switches to the public entry without forwarding the private path",async()=>{
  const {calls,moves}=await probe(old,403,"Недопустимый источник запроса");
  assert.deepEqual(calls,[["/api/kpi-letters/library","POST","{}"]]);
  assert.deepEqual(moves,[normal+"/sellbird/"]);
});
test("no navigation on normal hosts, working alternate port or denied account",async()=>{
  for(const origin of [normal,"http://127.0.0.1:8081","https://example.test:8443"]) {
    assert.deepEqual(await probe(origin,403,"Недопустимый источник запроса"),{calls:[],moves:[]});
  }
  for(const status of [200,401,403,502]) assert.deepEqual((await probe(old,status,"Нет доступа")).moves,[]);
});
