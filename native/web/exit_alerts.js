/* EXIT_VOICE_ALERT_V1 (HOSTED-NATIVE-V1, 21 Nov 2026) — browser-side only; display/alert, never an order.
   Watches the Core Gems view (/api/gems) and, when a Core record CHANGES into a watched lifecycle state, plays a buzz
   and speaks it ("Core exit signal. TATAMOTORS long."). Every setting lives in this browser (localStorage), so each
   viewer chooses their own: on/off, buzz, voice, volume, repeat, and which states alert:
     EXIT_PENDING  exit signal sent, still exposed (default ON)
     EXITED        paper position closed (default ON)
     DEGRADED      price data stale / feed unhealthy while open (default ON)
     PROTECTION    profit protection / trailing stop engaged (default OFF)
     FRESH         a NEW fresh Core diamond appeared (default OFF)
   The first poll after enabling only records the current states (no alert storm on page load). Browsers need one
   click before they allow sound: the "Enable" button provides it. A phone screen that sleeps or a background tab may
   delay polls; keep the tab visible during the session. */
(function(root){
const KEY='qtn.exitAlerts.v1';
const DEFAULTS={enabled:false,buzz:true,voice:true,volume:0.8,repeat:2,poll_s:10,
  states:{EXIT_PENDING:true,EXITED:true,DEGRADED:true,PROTECTION:false,FRESH:false}};
const SPOKEN={EXIT_PENDING:'exit signal',EXITED:'position exited',DEGRADED:'data degraded, check price',
  PROTECTION:'profit protection engaged',FRESH:'new fresh diamond'};
const SECTIONS=['active','protection','history','unknown'];

function merge(s){const o=JSON.parse(JSON.stringify(DEFAULTS));if(s&&typeof s==='object'){for(const k of Object.keys(o))if(k!=='states'&&k in s&&typeof s[k]===typeof o[k])o[k]=s[k];
  if(s.states&&typeof s.states==='object')for(const k of Object.keys(o.states))if(typeof s.states[k]==='boolean')o.states[k]=s.states[k];}
  o.volume=Math.min(1,Math.max(0,+o.volume||0));o.repeat=Math.min(5,Math.max(1,Math.round(+o.repeat||1)));o.poll_s=Math.min(60,Math.max(5,Math.round(+o.poll_s||10)));return o;}
function load(store){try{return merge(JSON.parse((store||root.localStorage).getItem(KEY)||'null'));}catch(_){return merge(null);}}
function save(s,store){try{(store||root.localStorage).setItem(KEY,JSON.stringify(merge(s)));}catch(_){}}

// Pure: {id: state} for every Core record in the view (fresh rows as FRESH).
function snapshot(view){const out={};if(!view||view.connected===false)return out;
  for(const sec of SECTIONS)for(const r of view[sec]||[])if(r&&r.lifecycle_id)out[r.lifecycle_id]={state:r.state,symbol:r.symbol,side:r.side,reason:r.exit_pending_reason||r.exit_reason||''};
  for(const side of ['long','short'])for(const r of (view.fresh&&view.fresh[side])||[])if(r&&r.lifecycle_id&&!out[r.lifecycle_id])out[r.lifecycle_id]={state:'FRESH',symbol:r.symbol,side:r.side||side,reason:''};
  return out;}
// Pure: alerts for records whose state changed into a watched state since `prev` (null prev = baseline, no alerts).
function diff(prev,next,settings){const s=merge(settings),out=[];if(!prev)return out;
  for(const [id,r] of Object.entries(next)){const was=prev[id]&&prev[id].state;
    if(r.state===was||!s.states[r.state])continue;
    if(r.state==='FRESH'&&was)continue;                       // only brand-new fresh records
    if(r.state==='DEGRADED'&&!was)continue;                   // a degraded record must have been seen open first
    out.push({id,state:r.state,symbol:r.symbol,side:r.side,reason:r.reason,from:was||null});}
  const rank={EXIT_PENDING:0,EXITED:1,DEGRADED:2,PROTECTION:3,FRESH:4};
  return out.sort((a,b)=>rank[a.state]-rank[b.state]);}
function phrase(a){return 'Core '+(SPOKEN[a.state]||a.state)+'. '+String(a.symbol||'').replace(/[^A-Za-z0-9&-]/g,' ')+' '+(a.side||'')+'.';}

// -- browser runtime --------------------------------------------------------------------------------------------
let ctx=null,prev=null,timer=null,settings=null;
function audio(){if(!ctx){const A=root.AudioContext||root.webkitAudioContext;if(!A)return null;ctx=new A();}if(ctx.state==='suspended')ctx.resume();return ctx;}
function buzz(vol,times){const a=audio();if(!a)return;const t0=a.currentTime;
  for(let i=0;i<3*times;i++){const o=a.createOscillator(),g=a.createGain();o.type='square';o.frequency.value=i%2?660:880;
    g.gain.setValueAtTime(0.0001,t0+i*0.22);g.gain.exponentialRampToValueAtTime(Math.max(0.0002,vol*0.35),t0+i*0.22+0.02);
    g.gain.exponentialRampToValueAtTime(0.0001,t0+i*0.22+0.18);o.connect(g).connect(a.destination);o.start(t0+i*0.22);o.stop(t0+i*0.22+0.2);}}
function speak(text,vol){const S=root.speechSynthesis;if(!S)return;const u=new root.SpeechSynthesisUtterance(text);u.lang='en-IN';u.rate=1;u.volume=vol;S.speak(u);}
function toast(a){const d=root.document;if(!d)return;let box=d.getElementById('exit-alert-toasts');
  if(!box){box=d.createElement('div');box.id='exit-alert-toasts';box.setAttribute('aria-live','assertive');
    box.style.cssText='position:fixed;right:12px;bottom:12px;z-index:9999;display:flex;flex-direction:column;gap:6px;max-width:min(360px,calc(100vw - 24px))';d.body.appendChild(box);}
  const t=d.createElement('div');const tone=a.state==='FRESH'?'#00c8bc':a.state==='PROTECTION'?'#f5a524':'#ff5d5d';
  t.style.cssText='background:#111827;border:1px solid '+tone+';border-left:4px solid '+tone+';color:#e2e8f0;padding:9px 12px;border-radius:6px;font:12px system-ui;box-shadow:0 4px 18px #0008';
  t.textContent=phrase(a)+(a.reason?' ('+a.reason+')':'')+' · '+new Date().toLocaleTimeString('en-IN',{hour12:false});
  t.onclick=()=>t.remove();box.appendChild(t);setTimeout(()=>t.remove(),120000);}
function notify(list){const s=settings;for(const a of list){toast(a);}
  if(!list.length)return;
  if(s.buzz)buzz(s.volume,Math.min(s.repeat,3));
  if(s.voice)for(let i=0;i<s.repeat;i++)for(const a of list.slice(0,5))speak(phrase(a),s.volume);
  try{if(root.Notification&&root.Notification.permission==='granted'&&root.document.hidden)new root.Notification('QuantTrade Core alert',{body:list.map(phrase).join(' '),tag:'qtn-core-alert',renotify:true});}catch(_){}}
async function poll(){try{const r=await fetch('/api/gems',{cache:'no-store'});if(!r.ok)return;const next=snapshot(await r.json());
    const al=diff(prev,next,settings);prev=next;notify(al);}catch(_){}}
function start(){stop();settings=load();if(!settings.enabled)return;prev=null;poll();timer=setInterval(poll,settings.poll_s*1000);}
function stop(){if(timer)clearInterval(timer);timer=null;}

function panel(){const d=root.document;let p=d.getElementById('exit-alert-panel');if(p){p.remove();return;}
  const s=load();p=d.createElement('div');p.id='exit-alert-panel';
  p.style.cssText='position:fixed;top:84px;right:12px;z-index:9999;width:min(320px,calc(100vw - 24px));background:#111827;border:1px solid #2b3a55;border-radius:8px;padding:14px;color:#dfe6f3;font:12px system-ui;box-shadow:0 8px 28px #000a';
  const ck=(k,label,on)=>`<label style="display:flex;gap:8px;align-items:center;margin:5px 0"><input type="checkbox" data-k="${k}" ${on?'checked':''}> ${label}</label>`;
  p.innerHTML='<b style="font-size:13px">🔔 Core exit alerts (this browser only)</b>'+
    ck('enabled','Alerts on',s.enabled)+ck('buzz','Buzz sound',s.buzz)+ck('voice','Voice',s.voice)+
    '<div style="margin:8px 0 2px;color:#8593b0">Alert when a Core card turns:</div>'+
    ck('states.EXIT_PENDING','Exit signal (exit pending)',s.states.EXIT_PENDING)+ck('states.EXITED','Exited',s.states.EXITED)+
    ck('states.DEGRADED','Degraded (stale data)',s.states.DEGRADED)+ck('states.PROTECTION','Protection / trail engaged',s.states.PROTECTION)+
    ck('states.FRESH','New fresh diamond',s.states.FRESH)+
    `<label style="display:block;margin-top:8px">Volume <input type="range" min="0" max="1" step="0.1" value="${s.volume}" data-k="volume" style="width:100%"></label>`+
    `<label style="display:block;margin-top:4px">Repeat voice <select data-k="repeat">${[1,2,3].map(n=>`<option ${n===s.repeat?'selected':''}>${n}</option>`).join('')}</select></label>`+
    '<div style="display:flex;gap:8px;margin-top:12px"><button type="button" data-act="test">Test sound</button><button type="button" data-act="notif">Phone/desktop notifications</button><button type="button" data-act="close" style="margin-left:auto">Close</button></div>'+
    '<small style="display:block;margin-top:8px;color:#5d6b86">Keep this tab open and visible during market hours. Paper research signals only; your trading decisions are your own.</small>';
  p.addEventListener('change',e=>{const k=e.target.dataset.k;if(!k)return;const cur=load();const v=e.target.type==='checkbox'?e.target.checked:e.target.tagName==='SELECT'?+e.target.value:+e.target.value;
    if(k.startsWith('states.'))cur.states[k.slice(7)]=v;else cur[k]=v;save(cur);audio();start();label();});
  p.addEventListener('click',e=>{const a=e.target.dataset.act;if(!a)return;
    if(a==='close')p.remove();
    if(a==='test'){settings=load();audio();notify([{state:'EXIT_PENDING',symbol:'TEST',side:'long',reason:'test alert'}]);}
    if(a==='notif'&&root.Notification)root.Notification.requestPermission();});
  d.body.appendChild(p);}
function label(){const b=root.document&&root.document.getElementById('exit-alert-button');if(b){const on=load().enabled;b.textContent=on?'🔔 Alerts ON':'🔕 Alerts off';b.style.color=on?'#00c8bc':'';}}
function mount(){const d=root.document;const bar=d.querySelector('.top-actions');if(!bar||d.getElementById('exit-alert-button'))return;
  const b=d.createElement('button');b.id='exit-alert-button';b.type='button';b.title='Buzz + voice when a Core card turns exit / degraded (settings saved in this browser)';
  b.onclick=()=>{audio();panel();};bar.insertBefore(b,bar.querySelector('#source-time'));label();start();}

const api={KEY,DEFAULTS,merge,load,save,snapshot,diff,phrase,mount,start,stop};
root.ExitAlerts=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
if(root.document){if(root.document.readyState==='loading')root.document.addEventListener('DOMContentLoaded',mount);else mount();}
})(typeof window!=='undefined'?window:globalThis);
