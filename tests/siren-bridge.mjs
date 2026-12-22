import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const html=readFileSync(new URL('../grafana/siren-discovery.html',import.meta.url),'utf8');
const account={id:1,orgId:7,email:'test@example.org'};
let queries;
const ctx=vm.createContext({URL,URLSearchParams,AbortSignal,window:{},document:{getElementById:()=>({})},
  fetch:async(path,opts)=>{
    let data=account;
    if(path.includes('label/__name__'))data={data:['pg_up','bad()']};
    if(path.includes('dashboards/uid/'))data={dashboard:{
      templating:{list:[{name:'job',current:{value:'service'}}]},
      panels:[{id:1,datasource:{type:'prometheus',uid:'ds-prometheus'},
        targets:[...Array.from({length:13},()=>({expr:'up{job="$job"}'})),{expr:'up{job="$unknown"}'}]}]}};
    if(path.endsWith('/ds/query')){
      queries=JSON.parse(opts.body).queries;
      data={results:Object.fromEntries(queries.map(x=>[x.refId,{frames:[]}]))};
    }
    return {ok:true,json:async()=>data};
  }});
vm.runInContext(html.split('<script>')[1].split('</script>')[0],ctx);
const req={email:account.email,org:7,hours:6,uid:'a'};
const first=await ctx.live(req);
assert.equal(queries.length,12);
assert.equal(queries[0].expr,'up{job="service"}');
assert.equal(first.skipped[0].reason,'variable');
assert.equal(first.empty.length,12);
await ctx.live({...req,offset:first.nextOffset});
assert.equal(queries.length,1);
const discovery={...req,discovery:'ds-prometheus',metric:'pg_up'};
await ctx.live(discovery);
assert.equal(queries[0].expr,'count(pg_up)');
for(const extra of [{org:2},{email:'other'},{discovery:'unknown'},{metric:'bad()'},{aggregate:'foo'}])
  await assert.rejects(ctx.live({...discovery,...extra}));
