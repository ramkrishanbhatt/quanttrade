// EXIT_VOICE_ALERT_V1: alert only on a CHANGE into a watched state; settings are per-browser and validated.
const assert=require('node:assert/strict');
const EA=require('../web/exit_alerts.js');
let n=0;const eq=(a,b,m)=>{assert.deepEqual(a,b,m);n++;};
const view=(o)=>({connected:true,fresh:{long:o.fl||[],short:[]},active:o.a||[],protection:o.p||[],history:o.h||[],unknown:[]});
const rec=(id,state,extra)=>({lifecycle_id:id,symbol:'SYM'+id,side:'long',state,...(extra||{})});
const S=EA.merge(null);

const base=EA.snapshot(view({a:[rec('1','ACTIVE'),rec('2','ACTIVE')],fl:[rec('9','FRESH')]}));
eq(EA.diff(null,base,S),[],'first poll is a silent baseline');
eq(EA.diff(base,base,S),[],'no change, no alert');

const exitp=EA.snapshot(view({a:[rec('2','ACTIVE')],p:[rec('1','EXIT_PENDING',{exit_pending_reason:'STRUCTURE_FAILED'})],fl:[rec('9','FRESH')]}));
const a1=EA.diff(base,exitp,S);
eq(a1.map(x=>[x.id,x.state,x.from,x.reason]),[['1','EXIT_PENDING','ACTIVE','STRUCTURE_FAILED']],'exit signal alerts once');
eq(EA.diff(exitp,exitp,S),[],'still pending: no repeat');

const exited=EA.snapshot(view({a:[rec('2','DEGRADED')],h:[rec('1','EXITED',{exit_reason:'TRAIL'})]}));
eq(EA.diff(exitp,exited,S).map(x=>x.state),['EXITED','DEGRADED'],'exited and degraded both alert, exit first');

eq(EA.diff(base,EA.snapshot(view({a:[rec('1','PROTECTION'),rec('2','ACTIVE')]})),S),[],'protection off by default');
const on=EA.merge({states:{PROTECTION:true,FRESH:true}});
eq(EA.diff(base,EA.snapshot(view({a:[rec('1','PROTECTION'),rec('2','ACTIVE')],fl:[rec('9','FRESH'),rec('10','FRESH')]})),on).map(x=>[x.id,x.state]),
   [['1','PROTECTION'],['10','FRESH']],'opt-in states; only NEW fresh ids');
eq(EA.diff({},EA.snapshot(view({a:[rec('5','DEGRADED')]})),S),[],'degraded never seen open: no alert');

const off=EA.merge({states:{EXIT_PENDING:false}});
eq(EA.diff(base,exitp,off),[],'state switched off in this browser');
eq(EA.snapshot({connected:false}),{},'Core not connected: nothing watched');

eq(EA.merge({volume:7,repeat:99,poll_s:1,enabled:'yes',states:{EXITED:'x'}}).volume,1,'volume clamped');
eq(EA.merge({repeat:99}).repeat,5,'repeat clamped');
eq(EA.merge({poll_s:1}).poll_s,5,'poll clamped');
eq(EA.merge({enabled:'yes'}).enabled,false,'wrong type ignored');
eq(EA.merge({states:{EXITED:'x'}}).states.EXITED,true,'bad state flag ignored');
const store={v:null,getItem(){return this.v;},setItem(k,v){this.v=v;}};
EA.save({enabled:true,voice:false},store);eq(EA.load(store).enabled,true,'saved per browser');eq(EA.load(store).voice,false,'voice off saved');
store.v='{broken';eq(EA.load(store).enabled,false,'corrupt storage falls back to defaults');
eq(EA.phrase({state:'EXIT_PENDING',symbol:'M&M<script>',side:'long'}),'Core exit signal. M&M script  long.','spoken text sanitised');
console.log('test_exit_alerts: '+n+' assertions OK');
