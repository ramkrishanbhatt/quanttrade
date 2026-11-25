// Independent GPT UI regression (2026-10-22 review), promoted into run_tests.sh. Original: tools/research/test_freeze_ui_review.cjs
const assert=require('node:assert/strict'),test=require('node:test'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const root=path.resolve(__dirname,'..');
const src=fs.readFileSync(path.join(root,'web/dashboard_v4.js'),'utf8');
const start=src.indexOf('function renderPositions(){');
const body=src.slice(start,src.indexOf('\n}\n',start)+2);
function render(tab=null,previous=false){
 const els={};
 const base={session_date:'2026-10-22',side:'long',entry_price:100,quantity:10,ltp:102,paper_state:'OPEN',return_pct:2};
 const positions=[{...base,id:'main1',symbol:'MAINONLY',strategy:'native_v1',rules_version:'main'},
  {...base,id:'b1',symbol:'BONLY',strategy:'tr60_exit_v2_1',rules_version:'B-SHADOW',ruleset_hash:'b-new'},
  {...base,id:'b2',symbol:'BOOKED',strategy:'tr60_exit_v2_1',rules_version:'B-SHADOW',ruleset_hash:'b-new',return_frozen:true,paper_state:'EXITED',exit_price:105,booked_pct:5,return_pct:-7,post_exit_pct:-10},
  {...base,id:'c1',symbol:'CONLY',strategy:'tr60_exit_reentry_v2_1',rules_version:'C-SHADOW'}];
 const strategies=['native_v1','tr60_exit_v2_1','tr60_exit_reentry_v2_1'];
 const sums=strategies.map(strategy=>({strategy,config_hash:strategy==='tr60_exit_v2_1'?'b-new':strategy,session:'2026-10-22',rules_version:strategy,open:1,exited:strategy==='tr60_exit_v2_1'?1:0,pending:0}));
 if(previous)sums.push({...sums[1],config_hash:'b-old',monitor_only:true});
 const ctx={PnlTiles:require('../web/pnl_tiles.js'),$:id=>els[id]||(els[id]={innerHTML:'',textContent:''}),esc:v=>String(v??''),money:v=>v==null?'—':'₹'+v,pct:v=>v==null?'—':(v>=0?'+':'')+Number(v).toFixed(2)+'%',report:{session_date:'2026-10-22'},healthy:true,promoted:null,sort:'profit-desc',summaryTab:tab,mergedPositions:()=>[],simulationRecords:positions,simulationSummaries:sums,PaperLedger:require(path.join(root,'web/paper_ledger.js')),PositionModel:require(path.join(root,'web/dashboard_positions.js'))};
 vm.createContext(ctx);vm.runInContext(body+';renderPositions();',ctx);return els;
}
test('different strategies have distinct named tab keys',()=>{
 const html=render()['position-summary'].innerHTML;
 for(const id of ['native_v1','tr60_exit_v2_1','tr60_exit_reentry_v2_1'])assert.ok(html.includes(`data-summary-tab="${id}"`));
});
test('B is the default summary when loaded',()=>assert.ok(render()['position-summary'].innerHTML.includes('aria-selected="true" data-summary-tab="tr60_exit_v2_1"')));
test('B selected list excludes Main and C positions',()=>{
 const html=render('tr60_exit_v2_1').positions.innerHTML;
 assert.ok(html.includes('BONLY'));assert.ok(!html.includes('MAINONLY'),'Main positions must not leak into selected B ledger');assert.ok(!html.includes('CONLY'));
});
test('position header counts match selected B ledger',()=>assert.equal(render('tr60_exit_v2_1')['position-count'].textContent,'Positions · 1 open / 1 booked'));
test('previous-config and current-config tabs have distinct identities',()=>{
 const keys=[...render(null,true)['position-summary'].innerHTML.matchAll(/data-summary-tab="([^"]+)"/g)].map(m=>m[1]);
 assert.equal(new Set(keys).size,keys.length,'include config_hash in selection, not strategy alone');
});
test('closed card prefers immutable booked_pct over a conflicting live return field',()=>{
 const html=render('tr60_exit_v2_1').positions.innerHTML;
 const card=html.slice(html.indexOf('BOOKED'),html.indexOf('BOOKED')+2000);
 assert.ok(card.includes('+5.00%'),'frozen +5% must remain booked even when live return_pct is -7%');
});
