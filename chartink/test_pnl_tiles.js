// Numeric regression tests for the broker-style P&L tiles (Astra review 2026-11-12, question 6).
// Same file in both apps; it finds pnl_tiles.js next to it or in ../web.
'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const mod=[path.join(__dirname,'pnl_tiles.js'),path.join(__dirname,'../web/pnl_tiles.js')].find(fs.existsSync);
const T=require(mod);
let n=0;const ok=(c,m)=>{assert.ok(c,m);n++;};
const strip=h=>h.replace(/<[^>]+>/g,' ').replace(/&amp;/g,'&').replace(/&nbsp;/g,' ').replace(/\s+/g,' ').trim();
const tiles=h=>{const out={};const re=/<div class="pnl-tile"[^>]*>([\s\S]*?)<\/div><div class="pnl-main"[^>]*>([\s\S]*?)<\/div><div class="pnl-sub"[^>]*>([\s\S]*?)<\/div><\/div>/g;
  let m;while((m=re.exec(h)))out[strip(m[1]).replace(/^.*?>/,'')||strip(m[1])]={label:strip(m[1]),main:strip(m[2]),sub:strip(m[3]),rawMain:m[2]};return out;};
const byLabel=h=>{const t=tiles(h),o={};for(const v of Object.values(t))o[v.label]=v;return o;};
const base={session:'2026-11-12',open:2,exited:3,pending:0,stale_valuations:0,missing_valuations:0,total_entry_value:100000,deployed_value:40000,latest_valuation_time:'2026-11-12T10:15:00+05:30'};

// 1. Intraday: known components, signs, and Total = Realised + Unrealised; shared % base visible.
{const s={...base,booked_pnl:-1200,open_pnl:500,overall_day_pct:-0.7,booked_contribution_pct:-1.2,open_contribution_pct:0.5};
 const t=byLabel(T.render(s,{staleBasis:'excluded'}));
 assert.equal(t['Total P&L'].main,'-₹700');assert.equal(t['Realised P&L'].main,'-₹1,200');assert.equal(t['Unrealised P&L'].main,'+₹500');n+=3;
 ok(/--down/.test(t['Total P&L'].rawMain)&&/--down/.test(t['Realised P&L'].rawMain)&&/--up/.test(t['Unrealised P&L'].rawMain),'sign colours');
 ok(t['Total P&L'].sub.startsWith('-0.70% of cumulative entry value'),'visible denominator');
 ok(t['Unrealised P&L'].sub.includes('+0.50% of cumulative entry value'),'unrealised % base');
 ok(t['Cumulative Entry Value'].main==='₹1,00,000'&&t['Open Entry Value'].main==='₹40,000','exposure tiles');
 ok(/PAPER SIMULATION · simulated quantities/.test(T.render(s,{qtyNote:'100 shares'}))&&/100 shares/.test(T.render(s,{qtyNote:'100 shares'})),'paper caption + qty note');}

// 2. Genuine zero stays neutral, not green or red, and not "unavailable".
{const s={...base,booked_pnl:0,open_pnl:0,overall_day_pct:0,booked_contribution_pct:0,open_contribution_pct:0};
 const t=byLabel(T.render(s,{staleBasis:'excluded'}));
 ok(t['Total P&L'].main==='₹0'&&/--text2/.test(t['Total P&L'].rawMain),'zero neutral');}

// 3. Missing / non-finite amounts -> unavailable, and the paired % is not shown.
for(const bad of [null,undefined,NaN,Infinity,'abc']){
 const s={...base,booked_pnl:bad,open_pnl:100,overall_day_pct:0.1,booked_contribution_pct:-0.4,open_contribution_pct:0.1};
 const t=byLabel(T.render(s,{staleBasis:'excluded'}));
 ok(t['Realised P&L'].main==='unavailable'&&!/-0\.40%/.test(t['Realised P&L'].sub),'realised unavailable for '+String(bad));
 ok(t['Total P&L'].main==='unavailable'&&!/\+0\.10%/.test(t['Total P&L'].sub),'total unavailable when a component is missing ('+String(bad)+')');}

// 4. Native basis: stale positions omitted -> fresh-valued subtotal qualification inside Unrealised and Total.
{const s={...base,open:4,stale_valuations:1,missing_valuations:1,booked_pnl:0,open_pnl:300,overall_day_pct:0.3,booked_contribution_pct:0,open_contribution_pct:0.3};
 const t=byLabel(T.render(s,{staleBasis:'excluded'}));
 ok(t['Unrealised P&L'].sub.includes('fresh-valued subtotal · 2/4 open valued'),'native partial qualification');
 ok(t['Total P&L'].sub.includes('fresh-valued subtotal · 2/4 open valued'),'total inherits qualification');
 ok(!t['Realised P&L'].sub.includes('fresh-valued'),'realised not qualified');}

// 5. Native, all open positions stale -> Unrealised and Total unavailable (not ₹0).
{const s={...base,open:2,stale_valuations:2,booked_pnl:-50,open_pnl:0,overall_day_pct:-0.05,booked_contribution_pct:-0.05,open_contribution_pct:0};
 const t=byLabel(T.render(s,{staleBasis:'excluded'}));
 ok(t['Unrealised P&L'].main==='unavailable'&&t['Unrealised P&L'].sub.includes('no fresh quotes (2 open)'),'all stale -> unavailable');
 ok(t['Total P&L'].main==='unavailable','total unavailable when all open unvalued');
 ok(t['Realised P&L'].main==='-₹50','realised still known');}

// 6. Chartink basis: stale included at last-known mark; missing omitted.
{const s={...base,open:5,stale_valuations:2,missing_valuations:1,booked_pnl:10,open_pnl:90,overall_day_pct:0.1,booked_contribution_pct:0.01,open_contribution_pct:0.09};
 const t=byLabel(T.render(s,{staleBasis:'last-known'}));
 ok(t['Unrealised P&L'].sub.includes('last-known marks · 2 stale')&&t['Unrealised P&L'].sub.includes('1 missing (omitted)'),'chartink qualification');
 ok(t['Unrealised P&L'].main==='+₹90','chartink keeps last-known value');}

// 7. MAST: three different bases, labelled; %s explicitly not additive; ₹ add.
{const s={...base,multi_day:true,open:9,exited:1,booked_pnl:-10,open_pnl:90,open_pnl_valued:9,open_pnl_missing:0,
   overall_day_pct:8,open_return_pct:10,booked_return_pct:-10,total_entry_value:1000,deployed_value:900};
 const h=T.render(s,{staleBasis:'last-known'}),t=byLabel(h);
 ok(t['Total P&L'].main==='+₹80','MAST rupees add');
 ok(t['Unrealised P&L'].sub.includes('+10.00% of open entry value (since entry)'),'MAST open base');
 ok(t['Realised P&L'].sub.includes('-10.00% of closed entry value'),'MAST closed base');
 ok(t['Total P&L'].sub.includes('+8.00% of all verified entry value'),'MAST total base');
 ok(/do not add/.test(strip(h)),'non-additive note');
 ok(/different bases and must not be added/.test(T.method(s,{})),'MAST method text');
 ok(/share one base/.test(T.method({...s,multi_day:false},{staleBasis:'excluded'})),'intraday method text');}

// 8. MAST missing mark (Astra reproduction: verified OPEN, unrealised_pnl null) is never shown as ₹0 / 0%.
{const s={...base,multi_day:true,open:1,exited:0,booked_pnl:0,open_pnl:0,open_pnl_valued:0,open_pnl_missing:1,
   overall_day_pct:0,open_return_pct:0,booked_return_pct:null,total_entry_value:100,deployed_value:100};
 const t=byLabel(T.render(s,{staleBasis:'last-known'}));
 ok(t['Unrealised P&L'].main==='unavailable'&&t['Unrealised P&L'].sub.includes('no open marks (1 open)'),'MAST all missing -> unavailable');
 ok(t['Total P&L'].main==='unavailable','MAST total unavailable');}
{const s={...base,multi_day:true,open:3,exited:0,booked_pnl:0,open_pnl:40,open_pnl_valued:2,open_pnl_missing:1,
   overall_day_pct:4,open_return_pct:4,booked_return_pct:null,total_entry_value:1000,deployed_value:1000};
 const t=byLabel(T.render(s,{staleBasis:'last-known'}));
 ok(t['Unrealised P&L'].sub.includes('partial · 2/3 open valued')&&t['Unrealised P&L'].sub.includes('% unavailable (missing marks)')&&!t['Unrealised P&L'].sub.includes('+4.00%'),'MAST partial: % suppressed');}

// 9. Long/short symmetry: a short's P/L sign is taken as given (ledger already signs it).
{const s={...base,booked_pnl:200,open_pnl:-50,overall_day_pct:0.15,booked_contribution_pct:0.2,open_contribution_pct:-0.05};
 const t=byLabel(T.render(s,{staleBasis:'excluded'}));
 ok(t['Total P&L'].main==='+₹150'&&t['Unrealised P&L'].main==='-₹50','signed components add');}

// 11. (Astra round 2) Chartink all exposed missing -> rendered unavailable, not ₹0 / 0%; exposed = open + pending.
{const s={...base,open:1,pending:1,stale_valuations:0,missing_valuations:2,booked_pnl:0,open_pnl:0,overall_day_pct:0,booked_contribution_pct:0,open_contribution_pct:0};
 const t=byLabel(T.render(s,{staleBasis:'last-known'}));
 ok(t['Unrealised P&L'].main==='unavailable'&&t['Unrealised P&L'].sub.includes('no valid marks (2 exposed)'),'chartink all missing (open+pending) unavailable');
 ok(t['Total P&L'].main==='unavailable'&&!/0\.00%/.test(t['Total P&L'].sub),'chartink total not shown as 0%');}
{const s={...base,open:2,pending:1,stale_valuations:0,missing_valuations:2,booked_pnl:0,open_pnl:40,overall_day_pct:0.04,booked_contribution_pct:0,open_contribution_pct:0.04};
 ok(T.openQual(s,'last-known').all===false&&T.openQual(s,'last-known').partial===true,'chartink 1 of 3 exposed valued stays partial');}

// 12. (Astra round 2) Chartink stale keeps the as-of time and the oldest stale mark; earlier-day marks keep their date.
{const s={...base,session:'2026-11-12',open:3,stale_valuations:2,latest_valuation_time:'2026-11-12T10:54:00+05:30',oldest_stale_valuation_time:'2026-11-12T10:21:00+05:30'};
 const q=T.openQual(s,'last-known').text;ok(/2 stale \(oldest 10:21 am\)/i.test(q)&&/as of 10:54/i.test(q),'stale oldest + as-of: '+q);}
{const s={...base,session:'2026-11-12',open:3,stale_valuations:1,latest_valuation_time:'2026-11-12T10:54:00+05:30',oldest_stale_valuation_time:'2026-11-11T15:29:00+05:30'};
 ok(/oldest 2026-11-11 03:29 pm/i.test(T.openQual(s,'last-known').text),'earlier-session mark keeps its date');}
{const s={...base,multi_day:true,session:'2026-11-12',open:5,stale_valuations:1,open_pnl_valued:5,open_pnl_missing:0,latest_valuation_time:'2026-11-12T10:54:00+05:30',oldest_stale_valuation_time:'2026-11-10T15:28:00+05:30'};
 ok(/oldest 2026-11-10 03:28 pm/i.test(T.openQual(s,'last-known').text),'MAST stale oldest with date');}

// 13. Native contract: `open` already INCLUDES exit-pending, so pending is not added again (no double count).
{const s={...base,open:2,pending:1,stale_valuations:0,missing_valuations:2};
 ok(T.openQual(s,'excluded').all===true&&/\(2 open\)/.test(T.openQual(s,'excluded').text),'native exposed = open (pending included once)');}

// 14. The quantity note describes the selected ledger: the intraday note never appears on the MAST card.
{const h=T.render({...base,multi_day:true,booked_pnl:0,open_pnl:0,open_pnl_valued:2,open_pnl_missing:0},{qtyNote:'100 shares per entry'});
 ok(!/100 shares per entry/.test(h)&&/MAST weekly ledger quantities/.test(h),'MAST caption uses its own ledger note');}

// 15. (Astra round 3) Closed position with missing booked P/L: never a flat ₹0 / 0% outcome.
{const s={...base,open:0,exited:1,booked_pnl:0,open_pnl:0,overall_day_pct:0,booked_contribution_pct:0,open_contribution_pct:0};
 const t=byLabel(T.render(s,{staleBasis:'last-known',closedMissing:1}));
 ok(t['Realised P&L'].main==='unavailable'&&t['Realised P&L'].sub.includes('no booked P/L (1 closed)'),'all closed missing -> realised unavailable');
 ok(t['Total P&L'].main==='unavailable'&&!/0\.00%/.test(t['Total P&L'].sub),'total unavailable, no 0%');}
{const s={...base,open:1,exited:3,booked_pnl:-120,open_pnl:50,overall_day_pct:-0.07,booked_contribution_pct:-0.12,open_contribution_pct:0.05};
 const t=byLabel(T.render(s,{staleBasis:'excluded',closedMissing:1}));
 ok(t['Realised P&L'].main==='-₹120'&&t['Realised P&L'].sub.includes('partial · 2/3 closed valued')&&t['Realised P&L'].sub.includes('% unavailable (missing booked P/L)')&&!/-0\.12%/.test(t['Realised P&L'].sub),'closed partial: subtotal, % suppressed');
 ok(t['Total P&L'].sub.includes('partial · 2/3 closed valued')&&!/-0\.07%/.test(t['Total P&L'].sub),'total inherits closed partial, % suppressed');}
{const s={...base,exited:2,booked_pnl:30,open_pnl:0,overall_day_pct:0.03,booked_contribution_pct:0.03,open_contribution_pct:0};
 const t=byLabel(T.render(s,{staleBasis:'excluded'}));
 ok(t['Realised P&L'].sub.includes('completeness not checked')&&t['Total P&L'].sub.includes('completeness not checked'),'unknown completeness is qualified');
 const t2=byLabel(T.render(s,{staleBasis:'excluded',closedMissing:0}));
 ok(t2['Realised P&L'].sub.includes('closed · frozen')&&t2['Realised P&L'].sub.includes('+0.03%'),'complete closed shows % normally');}
{const s={...base,multi_day:true,open:2,exited:2,booked_pnl:0,open_pnl:10,open_pnl_valued:2,open_pnl_missing:0,booked_pnl_missing:2,overall_day_pct:1,open_return_pct:1,booked_return_pct:0};
 const t=byLabel(T.render(s,{staleBasis:'last-known'}));
 ok(t['Realised P&L'].main==='unavailable'&&t['Total P&L'].main==='unavailable','MAST all closed missing -> unavailable');}

// 10. fin() rejects non-finite and booleans.
ok(T.fin(true)===null&&T.fin('')===null&&T.fin('12.5')===12.5&&T.fin(-0)===0,'fin');

console.log('pnl_tiles: '+n+' assertions OK');
