import test from 'node:test';
import assert from 'node:assert/strict';
import {signals} from '../site/signals.mjs';

test('baseline and optional signals never echo names, paths or credentials',()=>{
  const plan=signals({kind:'StatefulSet',spec:{volumeClaimTemplates:[{}],template:{metadata:{annotations:{'prometheus.io/scrape':'false'}},spec:{containers:[{env:[{name:'OTEL_EXPORTER_OTLP_ENDPOINT',value:'sensitive'}]}]}}}});
  assert(plan.platform.some(s=>s.includes('Volume')));
  assert(plan.checks.some(s=>s.includes('disabled')));
  assert(plan.checks.some(s=>s.includes('OTLP')));
  assert(!JSON.stringify(plan).includes('sensitive'));
});
test('declaration distinguishes serving and consuming protocols',()=>{
  const plan=signals({interfaces:[{method:'POST',path:'/metrics'}],requires:[{protocol:'s3'}]});
  assert.equal(plan.instrumentation.length,2);
  assert.equal(plan.platform.length,0);
  assert.throws(()=>signals({kind:'Secret',data:{}}));
  assert.throws(()=>signals({kind:'Deployment',spec:{}}));
});
test('batch and rpc are independent',()=>{
  const plan=signals({kind:'List',items:[{kind:'CronJob',spec:{jobTemplate:{spec:{template:{spec:{containers:[{}]}}}}}},{kind:'Service',spec:{ports:[{appProtocol:'grpc'}]}}]});
  assert(plan.platform.some(s=>s.startsWith('Schedule')));
  assert(plan.instrumentation.some(s=>s.startsWith('RPC')));
});
