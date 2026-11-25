const assert=require('node:assert/strict'),{describe}=require('./card_visuals.js');
assert.equal(describe({lifecycle_status:'ENTRY READY',tier:'DIAMOND',side:'long'}).state,'ready');
assert.equal(describe({lifecycle_status:'ENTRY READY',tier:'DIAMOND',side:'short'}).gem,'Red Diamond');
assert.equal(describe({lifecycle_status:'WATCH',candidate_kind:'WATCHLIST',tier:'LONG WATCHLIST DIAMOND'}).gem,'Pearl');
assert.equal(describe({lifecycle_status:'ACTIVE'}).state,'active');
assert.equal(describe({lifecycle_status:'WATCH',return_frozen:true}).state,'exit');
assert.equal(describe({lifecycle_status:'ENTRY READY',quote_stale:true}).state,'watch');
console.log('6 lifecycle color and gem checks passed');
