// Contributing scanner-group chips: meaningful 2-letter codes, colour per group, '+' credit marker, full name in tooltip; unknown
// groups fall back to the server label (never invented); BREAKOUT family reads BO (not BD, which reads as breakdown).
const assert=require('node:assert/strict'),fs=require('node:fs');
const G=require(__dirname+'/../web/gems_radar.js');
const row=gs=>({symbol:'X',side:'long',groups:gs});
const want={m1_momentum:'MO',m5_volume_breakout:'BV',daily_accumulation:'DT',m15_breakdown:'RB',m5_exhaustion:'XH',m15_reclaim:'RC',weekly_mast:'WK',flow_trend:'FL'};
for(const [k,code] of Object.entries(want)){
  const h=G.chips(row([{credit_group:k,label:'L '+k,families:['A','B'],credits:1}]));
  assert.ok(h.includes('>+'+code+'</span>'),k+' -> '+code);
  assert.ok(h.includes(G.GROUP_CODE[k][2]),k+' coloured');
  assert.ok(/one credit, not separate votes/.test(h),k+' two families = one credit wording');
}
assert.equal(new Set(Object.values(want)).size,Object.keys(want).length,'codes are unique');
const unk=G.chips(row([{credit_group:'new_group',label:'Z9 Something',families:['A'],credits:1}]));
assert.ok(unk.includes('>+Z9</span>')&&unk.includes('#94a3b8'),'unknown credited group falls back to server label, neutral colour');
// Zero-credit groups (server: unmapped scanner, credit_group null, credits 0) must never claim a pass or a credit.
for(const z of [{credit_group:null,label:'Unknown Scanner (not in config: no credit)',families:['Unknown Scanner'],credits:0},
                {credit_group:'m1_momentum',label:'G1 Momentum',families:['A'],credits:0}]){
  const h=G.chips(row([z]));
  assert.ok(/>\?[A-Z0-9]*<\/span>/.test(h),'zero-credit shows "?" marker: '+h);
  assert.ok(h.includes('Unmapped scanner — no credit'),'zero-credit tooltip says no credit');
  assert.ok(!/passed|one credit|✓|>\+/.test(h),'zero-credit never claims passed/credit: '+h);
  assert.ok(!h.includes('#3d8fff'),'zero-credit never takes the group colour');
}
// Credited groups: never "passed"/tick wording; must say scanner membership, not a technical check.
for(const k of Object.keys(want)){const h=G.chips(row([{credit_group:k,label:'L',families:['A'],credits:1}]));
  assert.ok(!/passed|✓/.test(h),k+' no pass claim');assert.ok(h.includes('Contributing scanner group — one credit')&&h.includes('not a technical check'),k+' wording');}
assert.ok(G.chips(row([{credit_group:'m1_momentum',label:'<b>',families:['<i>'],credits:1}])).indexOf('<i>')===-1,'tooltip escaped');
const head=G.header({connected:true,order:'o',params:{note:'n'}});
assert.ok(/chip-key/.test(head)&&/BO breakout/.test(head)&&/\+MO/.test(head)&&!/passed|✓/.test(head),'Core header carries the chip key');
const d=fs.readFileSync(__dirname+'/../web/dashboard_v4.js','utf8');
assert.ok(d.includes("/BREAKOUT/.test(f)?'BO'")&&!d.includes("/BREAKOUT/.test(f)?'BD'"),'BREAKOUT family acronym is BO');
// Main parity: the same chips for a Main call carrying `groups` (server adds them from Main's own ruleset).
const mainCall={symbol:'M',side:'long',families:['EARLY MOMENTUM DISCOVERY','BREAKOUT DETECTOR','VOLUME BLAST DETECTOR'],
  groups:[{credit_group:'m1_momentum',label:'G1 Momentum',families:['EARLY MOMENTUM DISCOVERY'],credits:1},
          {credit_group:'m5_volume_breakout',label:'G2 Breakout/Volume',families:['BREAKOUT DETECTOR','VOLUME BLAST DETECTOR'],credits:1}]};
const mh=G.groupChips(mainCall);
assert.ok(mh.includes('>+MO</span>')&&mh.includes('>+BV</span>')&&!/ENTRY BLOCKED|passed|✓/.test(mh),'Main call gets the same +MO/+BV chips, no admission chip');
assert.equal(G.groupChips({symbol:'N'}),'','a call without groups adds nothing (no invented chips)');
assert.equal(G.groupChips(null),'');
assert.ok(d.includes('GR.groupChips(c)')&&d.includes('GR.CHIP_KEY'),'Main radar renders group chips and the chip key');
// Cards (Core and Main share groupList): same codes, '+' credit / '?' no credit, never a tick, 'passed' or opaque G1.
const ce=G.cardEvidence({groups:[...mainCall.groups,{credit_group:null,label:'Odd (not in config: no credit)',families:['Odd'],credits:0}],distinct_credits:2});
assert.ok(ce.includes('>+MO</span>')&&ce.includes('>+BV</span>')&&ce.includes('>?</span>'),'card shows +MO/+BV and ? for no credit');
assert.ok(!/✓|passed|G1 Momentum|Core evidence groups/.test(ce),'card never claims a pass or shows opaque G1: '+ce.slice(0,200));
assert.ok(ce.includes('Contributing scanner groups')&&ce.includes('Unmapped scanner — no credit'),'card wording');
assert.ok(d.includes('function mainGroups(c)')&&d.includes('${mainGroups(c)}'),'Main card renders the same group list');
assert.ok(/<details class="chip-key"><summary>Chip key<\/summary>/.test(G.CHIP_KEY),'chip key is collapsible');
console.log('chip labels: OK');
