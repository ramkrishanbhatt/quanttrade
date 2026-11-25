// REPORT-LABELS-V1: the account tile fallback (no fresh valuation report) showed cumulative booked net as an
// unlabelled "Realised P&L". It must say cumulative and show today's booked net beside it. Values are unchanged.
'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const mod=[path.join(__dirname,'arm_tiles.js'),path.join(__dirname,'../web/arm_tiles.js')].find(fs.existsSync);
const A=require(mod);
const strip=h=>h.replace(/<[^>]+>/g,' ').replace(/&amp;/g,'&').replace(/&nbsp;/g,' ').replace(/\s+/g,' ').trim();
let n=0;const ok=(c,m)=>{assert.ok(c,m);n++;};
const acct={arm:'intraday_long',method:'score',config_hash:'abcdef12',open:1,closed:2,pending_entry:0,open_notional:5000,
  booked_net:-120.5,booked_net_today:30.25,net_estimate:-90,unrealised_net_estimate:30.5,entries_today:2};
// fallback path (no report r, positions exist)
let t=strip(A.accountBlock(acct,null));
ok(/Realised P&L/.test(t),'tile title kept');
ok(/cumulative/i.test(t),'fallback realised says cumulative');
ok(/today net\s*[+]?₹30(\.25)?/.test(t),'fallback shows today booked net (after est. costs): '+t);
// today unknown -> UNKNOWN, never the cumulative value
const b=Object.assign({},acct);delete b.booked_net_today;
t=strip(A.accountBlock(b,null));ok(/today net UNKNOWN/.test(t),'missing today is UNKNOWN');
// report path: realised tile says cumulative too
const r={closed:2,closed_gross:-100,closed_net:-120.5,realised_gross_pct:-1,realised_net_pct:-1.2,open_gross:40,open_net:30.5,
  unrealised_gross_pct:0.8,unrealised_net_pct:0.6,combined_gross:-60,combined_net:-90,combined_gross_pct:-0.4,combined_net_pct:-0.6,unpriced:[],priced_subset:{positions:1,of:1,net:30.5,net_pct:0.6}};
t=strip(A.accountBlock(acct,r));
ok(/Realised P&L · gross/.test(t),'report title kept');
ok(/closed · frozen at exit · cumulative · today net [+]?₹30/.test(t),'report realised says cumulative + today: '+t);
console.log('report labels: '+n+' assertions pass');
