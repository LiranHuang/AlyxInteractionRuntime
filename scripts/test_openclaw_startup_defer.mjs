import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const source=fs.readFileSync(new URL('../artifacts/openclaw_latency_20261003/candidate/openclaw-database-preflight-agent-scheduler-DTKyg25c.mjs',import.meta.url),'utf8');
const start=source.indexOf('async function preflightAgentDatabasesBounded(');
const end=source.indexOf('\n//#endregion',start);
assert.ok(start>0 && end>start);
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};};
const flush=async()=>{for(let i=0;i<25;i++)await Promise.resolve();};
async function scenario({fail=false,cancel=false,fast=false}={}){
 const timers=new Set(), checks=[deferred(),deferred()], controller=new AbortController();
 let closed=0, tracked, admitted=false, deferredTargets=[];
 const context=vm.createContext({AbortController,AbortSignal,Promise,Error,Set,Map,Array,Math,
  createDeferredCore:deferred, availableParallelism:()=>2,
  createAgentSchemaInspectionWorker:()=>({processCount:0,inspectionCount:0,snapshotCount:0}),
  _usingCtx:()=>({a:r=>r,d:async()=>{closed++;}}),
  resolveSqliteInspectionSignal:s=>s, isSqliteInspectionDeadlineOwnedByCaller:()=>false,
  readSqliteInspectionBudget:()=>({timeoutMs:7270000,size:'5.8GB'}),
  withSqliteReadOnlyWorkerScope:run=>run(),
  setTimeout:(fn,ms)=>{const timer={fn,ms,unref(){}};timers.add(timer);return timer;},
  clearTimeout:timer=>timers.delete(timer)
 });
 vm.runInContext(source.slice(start,end)+'\nglobalThis.run=preflightAgentDatabasesBounded;',context);
 const result={incompatible:[],indeterminate:[]};
 const startup={signal:controller.signal,path:t=>`/synthetic/agent-${t}.sqlite`,track:p=>{tracked=p;p.catch(()=>{});},defer:(targets)=>{deferredTargets=targets;return targets.map(({target})=>({agentId:`agent-${target}`,reason:'pending inspection'}));}};
 const task=context.run([0,1],async(target,inspection)=>{await checks[target].promise;inspection.agentRefusals=fail&&target===0?[{agentId:'agent-0',reason:'integrity failed'}]:[];},result,undefined,startup).then(value=>{admitted=true;return value;});
 task.catch(()=>{});
 await flush();
 assert.equal(admitted,false);
 assert.equal(timers.size,2);
 for(const timer of timers)assert.equal(timer.ms,10000,'only foreground startup budget is bounded');
 if(fast){checks.forEach(c=>c.resolve());await task;assert.equal(deferredTargets.length,0);}
 else if(cancel){controller.abort(new Error('test cancellation'));checks.forEach(c=>c.reject(controller.signal.reason));await assert.rejects(task,/cancellation/);}
 else{
  for(const timer of [...timers])timer.fn();
  await task;
  assert.equal(deferredTargets.length,2);
  assert.equal(result.agentRefusals.length,2,'pending inspections remain refused');
  let finished=false;tracked.then(()=>{finished=true;});await flush();assert.equal(finished,false,'foreground timeout does not cancel full inspection');
  checks.forEach(c=>c.resolve());await tracked;
  const finishedResult=await deferredTargets[0].result;
  assert.equal(finishedResult.agentRefusals.length,fail?1:0,'failure remains attached to deferred completion');
 }
 await tracked.catch(()=>{});assert.equal(closed,2,'inspection owners are disposed');
}
await scenario();await scenario({fail:true});await scenario({cancel:true});await scenario({fast:true});
console.log('PASS startup foreground defer: pending, healthy, refusal, cancellation, fast completion');
