// Card chart pure helpers: levels never invent MAST stops, markers snap to bar times, RSI/MACD/VWAP shapes,
// Traditional pivots from the previous period, MAST transitions follow mast_core.fresh_signal.
const assert=require('assert');const C=require('../web/card_chart.js');let n=0;const ok=(...a)=>{assert.deepStrictEqual(...a);n++;};
ok(C.levels({entry_ltp:100,initial_stop:95,trailing_stop:97,target1:110,rules_version:'native_v1'}).map(x=>x.title),['Entry','Initial SL','Trail SL','T1']);
ok(C.levels({entry_ltp:100,initial_stop:95,target1:110,position_details:{multi_day:true,entry_price:101}}).map(x=>[x.title,x.price]),[['Entry',101]],'MAST shows no borrowed stop/target');
ok(C.levels(null),[]);
const bars=[0,1,2].map(i=>({t:1793700000+i*900,o:1,h:1,l:1,c:1,v:1}));
ok(C.markers({side:'long',entry_time:new Date((1793700000+1000-19800)*1000).toISOString()},bars)[0].time,1793700900,'entry snaps to the bar containing it');
const up=Array.from({length:30},(_,i)=>100+i);ok(C.rsi(up,14)[29],100);
ok(C.vwap([{t:0,h:2,l:0,c:1,v:1},{t:60,h:4,l:2,c:3,v:1},{t:86400,h:10,l:10,c:10,v:5}]),[1,2,10],'VWAP resets each day');
ok(C.sma([null,null,1,2,3],2),[null,null,null,1.5,2.5],'SMA of a series with a warm-up gap (RSI smoothing)');
// Traditional pivots, values worked by hand from TradingView's documented formulas (support/solutions/43000521824),
// not from this implementation. Symmetric: H=110 L=90 C=100. Asymmetric: H=120 L=95 C=118 (P=111).
const p=C.pivotLevels(110,90,100);ok([p.P,p.R1,p.S1,p.R2,p.S2,p.R3,p.S3,p.R4,p.S4,p.R5,p.S5],[100,110,90,120,80,130,70,140,60,150,50]);
const q=C.pivotLevels(120,95,118);ok([q.P,q.R1,q.S1,q.R2,q.S2,q.R3,q.S3,q.R4,q.S4,q.R5,q.S5],[111,127,102,136,86,152,77,168,68,184,59]);
ok(C.PIVOT_PERIOD['1w'],'month','TradingView Auto: 1D and above use monthly pivots');ok(C.PIVOT_PERIOD['1h'],'week');ok(C.PIVOT_PERIOD['15m'],'day');
// Lengths must be whole numbers; settings schema rejects fractional, zero, inverted bands and fast >= slow.
ok(C.sma([1,2,3,4],1.5),[null,null,null,null]);ok(C.ema([1,2,3],0),[null,null,null]);
ok([C.validParams('sma',[10]),C.validParams('sma',[1.5]),C.validParams('sma',[0]),C.validParams('st',[10,2.5]),C.validParams('rsi',[14,14,40,60]),C.validParams('macd',[26,12,9]),C.validParams('piv',[15,6])],
 [true,false,false,true,false,false,false]);
// Card side is always shown: short entries are red down-arrows with the entry price, levels say "Short entry".
const sm=C.markers({side:'short',entry_ltp:250,entry_time:new Date((1793700000-19800)*1000).toISOString()},bars)[0];
ok([sm.shape,sm.position,sm.text],['arrowDown','aboveBar','Card SHORT @250']);
ok(C.levels({side:'short',entry_ltp:250,initial_stop:255}).map(x=>x.title),['Short entry','Initial SL']);
ok(C.markers({side:'short',position_details:{entry_price:99,entry_quote_time:new Date((1793700900-19800)*1000).toISOString()}},bars)[0].time,1793700900,'MAST position entry_quote_time is used');
// Two days of 15m bars: day-2 bars use day-1's daily H/L/C, day 1 has no previous day so no pivots.
const D=86400,day=k=>k*D+9*3600+15*60;
const intr=[day(20000),day(20000)+900,day(20001),day(20001)+900].map(t=>({t,o:1,h:1,l:1,c:1}));
const daily=[{t:20000*D,h:110,l:90,c:100},{t:20001*D,h:200,l:100,c:150}];
const per=C.pivotPeriods(intr,daily,'day',15);ok(per.length,1);ok([per[0].start,per[0].end,per[0].levels.P],[day(20001),day(20001)+900,100]);
ok(C.PIVOT_PERIOD['1d'],'month');ok(C.periodKey(20007*D,'week'),20003,'Friday 20007 belongs to the week of Monday 20003');ok(C.periodKey(20009*D,'week'),20003);
// MAST transitions: known NEUTRAL -> BULL is a long; UNKNOWN -> BULL is not; long result = next open to open after exit.
const st=['UNKNOWN','BULL','NEUTRAL','BULL','BULL','BEAR','BEAR'];
const mb=[10,11,12,13,14,15,16].map((o,i)=>({t:i,o,h:o,l:o,c:o}));
const sg=C.mastSignals(mb,st);ok(sg.map(s=>[s.i,s.side]),[[3,'long'],[5,'short']]);
ok(Math.round(sg[0].pct*100)/100,Math.round(100*(16/14-1)*100)/100,'entry open bar 4, exit open bar 6');
ok(C.mastStates([5,5,5],[4,6,5],[3,7,4]),['BULL','BEAR','NEUTRAL']);
console.log('card chart: '+n+' checks passed');
