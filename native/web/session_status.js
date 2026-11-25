/* Session/feed status, independent of whether alerts exist yet.
   States: CAPTURE ERROR · DATA STALE · SESSION CLOSED · PRE-OPEN · MARKET OPEN · WAITING FOR FIRST ALERT · LIVE.
   No NSE holiday calendar is wired in: on a holiday during market hours this reports DATA STALE, never LIVE. */
(function(root){
function ist(ms){const d=new Date(ms+5.5*3600e3);return {dow:d.getUTCDay(),min:d.getUTCHours()*60+d.getUTCMinutes(),day:d.toISOString().slice(0,10)};}
const NATIVE={'AUTH REQUIRED':['bad','Upstox login required: open /auth/login on this machine (token stays local).'],'FEED ERROR':['bad','Upstox feed error; see /api/status.'],'CONNECTING':['warn','Connecting to Upstox Market Data Feed V3.'],'STARTING':['warn','Starting / loading history.'],'DATA STALE':['bad','No fresh Upstox quote within the stale limit.'],'SESSION CLOSED':['idle','Outside NSE hours.'],'PRE-OPEN':['idle','Pre-open; continuous trading starts 09:15 IST.'],'WAITING FOR FIRST BUCKET':['warn','Streaming; the first completed 5m bucket ends 09:20 IST.'],'WARMING UP':['warn','Restart warm-up: backfilling today\'s candles. Trades through the existing stop still exit; trail, exit-family and time exits resume at the first live boundary. No new entries yet.'],'LIVE':['good','Verified Upstox stream with current quotes.'],'FIXTURE':['warn','FIXTURE test data. Not market data; never LIVE.'],'REPLAY':['warn','Historical replay; never LIVE.']};
function sessionState(report,status,nowMs){
  if(status&&status.feed_state&&NATIVE[status.feed_state]){const [tone,detail]=NATIVE[status.feed_state];return {state:status.feed_state,tone,live:status.feed_state==='LIVE'||status.feed_state==='FIXTURE',detail:(status.last_error?status.last_error+' · ':'')+detail};}
  const t=ist(nowMs),weekday=t.dow>=1&&t.dow<=5;
  const captured=report&&Date.parse(report.captured_at_utc);const age=captured?(nowMs-captured)/1000:null;
  const fresh=age!==null&&age>=0&&age<=180;
  if(status&&status.last_error)return {state:'CAPTURE ERROR',tone:'bad',live:false,detail:status.last_error};
  if(!weekday||t.min<9*60||t.min>15*60+30)return {state:'SESSION CLOSED',tone:'idle',live:false,detail:'Outside NSE hours (09:15–15:30 IST, Mon–Fri). Holidays are not detected.'};
  if(t.min<9*60+15)return {state:'PRE-OPEN',tone:'idle',live:false,detail:'Pre-open; continuous trading starts 09:15 IST.'};
  if(!report||!captured)return {state:'MARKET OPEN',tone:'warn',live:false,detail:'Market hours; waiting for the first capture.'};
  if(!fresh)return {state:'DATA STALE',tone:'bad',live:false,detail:'Last capture '+Math.round(age)+' s ago (limit 180 s). Check Chrome tabs and the collector.'};
  if(report.session_valid===true)return {state:'LIVE',tone:'good',live:true,detail:'Fresh capture with a current Chartink bucket.'};
  if(t.min<9*60+25)return {state:'WAITING FOR FIRST ALERT',tone:'warn',live:false,detail:'Capture is fresh; the first completed alert bucket is 09:20 IST.'};
  return {state:'DATA STALE',tone:'bad',live:false,detail:'Capture is fresh but the Chartink bucket time is not current.'};
}
root.SessionStatus={sessionState};if(typeof module!=='undefined')module.exports={sessionState};
})(typeof window!=='undefined'?window:globalThis);
