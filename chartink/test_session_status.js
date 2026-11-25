const assert=require('node:assert/strict');const {sessionState}=require('./session_status.js');
const at=(hhmm,day='2026-10-16')=>Date.parse(day+'T'+hhmm+':00+05:30');
const rep=(hhmm,valid,day)=>({captured_at_utc:new Date(at(hhmm,day)).toISOString(),session_valid:valid});
assert.equal(sessionState(rep('09:16',false),{},at('09:16')+20e3).state,'WAITING FOR FIRST ALERT');
assert.equal(sessionState(rep('09:21',true),{},at('09:21')+20e3).state,'LIVE');
assert.equal(sessionState(rep('09:10',false),{},at('09:10')).state,'PRE-OPEN');
assert.equal(sessionState(rep('11:00',true),{},at('11:10')).state,'DATA STALE');
assert.equal(sessionState(rep('11:00',false),{},at('11:01')).state,'DATA STALE');
assert.equal(sessionState(rep('15:29',true),{},at('15:35')).state,'SESSION CLOSED');
assert.equal(sessionState(rep('10:00',true,'2026-10-17'),{},at('10:00','2026-10-17')).state,'SESSION CLOSED'); // Saturday
assert.equal(sessionState(rep('10:00',true),{last_error:'boom'},at('10:00')).state,'CAPTURE ERROR');
assert.equal(sessionState(null,{},at('09:17')).state,'MARKET OPEN');
assert.equal(sessionState(rep('09:21',true),{},at('09:21')).live,true);
console.log('session status: 10 checks passed');
