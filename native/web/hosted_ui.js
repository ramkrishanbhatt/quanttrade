/* HOSTED-NATIVE-V1 UI shell (display only). Reads /api/ui-config once:
   - CORE_FOCUS_V1: opens the radar on "◆ Gems · Core" (Core diamonds first; Main and the other rulesets stay one
     click away as paper research). Never changes any selection, rank, quantity or rule.
   - PASSCODE_V1: shows the signed-in role, a Logout link, and (owner only) "Download learn history".
   - Always shows the label CORE — PAPER / UNDER EVALUATION. */
(function(root){
function focusCore(tries){const b=root.document.querySelector('[data-source="gems"]');
  if(b){if(!b.classList.contains('active'))b.click();return;}if(tries>0)setTimeout(()=>focusCore(tries-1),250);}
function pill(html,title){const s=root.document.createElement('span');s.className='nav-pill hosted-pill';s.style.cssText='font-size:10px;opacity:.9';s.title=title||'';s.innerHTML=html;return s;}
async function init(){let c;try{const r=await fetch('/api/ui-config',{cache:'no-store'});if(!r.ok)return;c=await r.json();}catch(_){return;}
  const bar=root.document.querySelector('.top-actions');if(!bar)return;const before=bar.querySelector('#source-time');
  bar.insertBefore(pill('◆ '+(c.label||'CORE — PAPER / UNDER EVALUATION'),'Paper research only. No orders are placed. Not investment advice.'),before);
  if(c.role==='owner'&&c.access!=='OFF')bar.insertBefore(pill('<a href="/api/learn/export.zip" style="color:inherit">⬇ Learn history</a>','Download every daily learn file (zip) for analysis on your Mac'),before);
  if(c.access!=='OFF')bar.insertBefore(pill((c.role==='internal'?'local access':(c.role||''))+' · <a href="/logout" style="color:inherit">Logout</a>'),before);
  if(c.core_focus)focusCore(40);}
const api={init,focusCore};root.HostedUI=api;if(typeof module!=='undefined'&&module.exports)module.exports=api;
if(root.document){if(root.document.readyState==='loading')root.document.addEventListener('DOMContentLoaded',init);else init();}
})(typeof window!=='undefined'?window:globalThis);
