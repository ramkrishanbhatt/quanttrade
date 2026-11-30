// HOSTED-SAME-ORIGIN-V1: on the hosted server (https://<host>, no port) the chart and liquidity panel must call the
// page's own origin, not http://127.0.0.1:8788 (the viewer's own computer). Local Mac behaviour is unchanged.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const W=f=>path.join(__dirname,'..','web',f);let n=0;const ok=(a,b,m)=>{assert.deepStrictEqual(a,b,m);n++;};
const C=require(W('card_chart.js'));
const AB=s=>{const m=s.match(/function appBase\(loc\)\{.*?\}\n/);assert.ok(m,'appBase present');return m[0];};
const cc=AB(fs.readFileSync(W('card_chart.js'),'utf8'));
const pages=['rule_lab.html','mast_weekly.html'].map(p=>[p,AB(fs.readFileSync(W(p),'utf8'))]);
for(const [p,t] of pages)ok(t.trim(),cc.trim(),p+': appBase text identical to card_chart.js');
const L={appBase:new Function(cc+';return appBase;')()};
const LOCAL='http://127.0.0.1:8788';
const cases=[
 [{protocol:'https:',hostname:'example.com',port:''},'','hosted https: same origin'],
 [{protocol:'http:',hostname:'203.0.113.10',port:''},'','hosted plain http by IP: same origin'],
 [{protocol:'http:',hostname:'127.0.0.1',port:'8788'},'','local native app: same origin (unchanged)'],
 [{protocol:'http:',hostname:'localhost',port:'8788'},'','local native app via localhost (unchanged)'],
 [{protocol:'http:',hostname:'127.0.0.1',port:'8787'},LOCAL,'another local app port: still the native app (unchanged)'],
 [{protocol:'file:',hostname:'',port:''},LOCAL,'opened from disk: native app (unchanged)'],
 [undefined,LOCAL,'no location: native app'],
];
for(const [loc,want,m] of cases){ok(C.appBase(loc),want,'card chart: '+m);ok(L.appBase(loc),want,'page helper: '+m);}
for(const f of ['card_chart.js','rule_lab.html','mast_weekly.html','dashboard_v4.js']){
 const s=fs.readFileSync(W(f),'utf8');
 ok(/location\.port\s*===\s*'8788'\s*\?\s*''\s*:\s*'http:\/\/127\.0\.0\.1:8788'/.test(s),false,f+': no port-only base choice left');
}
for(const f of ['rule_lab.html','mast_weekly.html'])ok(/LiqCap\.configure\(\{base:appBase\(location\)\}\)/.test(fs.readFileSync(W(f),'utf8')),true,f+' uses appBase');
ok(/root\.CARD_CHART_BASE\?\?appBase\(location\)/.test(fs.readFileSync(W('card_chart.js'),'utf8')),true,'card chart uses appBase, override kept');
console.log('hosted same origin: '+n+' checks passed');
