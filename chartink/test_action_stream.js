const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const source=fs.readFileSync(__dirname+'/dashboard_v4.js','utf8');
const render=source.slice(source.indexOf("  $('footer-ticker').innerHTML="),source.indexOf("  $('radar-count').textContent="));
function html(call,healthy=true){
 const element={innerHTML:''};const context={calls:[call],report:{session_date:'2026-10-15'},serverPositions:[],declared:[],healthy,$:()=>element,esc:v=>String(v).replaceAll('<','&lt;'),pct:v=>v+'%',active:c=>healthy&&!c.quote_stale&&!c.return_frozen};
 vm.runInNewContext(render,context);return element.innerHTML;
}
const base={symbol:'TEST',side:'long',session_date:'2026-10-15'};
assert.match(html({...base,lifecycle_status:'ENTRY READY'}),/NEW ACTION/);
assert.doesNotMatch(html({...base,lifecycle_status:'ENTRY READY'},false),/NEW ACTION/);
assert.match(html({...base,lifecycle_status:'EXITED',return_frozen:true},false),/Recorded · stale snapshot/);
assert.match(html({...base,lifecycle_status:'T1 HIT'}),/TARGET HIT/);
assert.doesNotMatch(html({...base,lifecycle_status:'ACTIVE',profit_protection_reached:true}),/TARGET HIT/);
assert.match(html({...base,lifecycle_status:'ACTIVE',profit_protection_reached:true}),/Not a booked profit/);
assert.doesNotMatch(html({...base,lifecycle_status:'WATCH'}),/Close Position|Book 50%|NEW ACTION/);
console.log('7 action-stream rendering checks passed');
