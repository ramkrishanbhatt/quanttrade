/* Presentation gate only. Python remains the sole authority for persisted calls. */
(function(root){
  function evaluate(assessment){
    const a=assessment||{}, g=a.groups||{};
    const optional=a.optional_groups||['MOMENTUM','FLOW','PARTICIPATION'],need=a.native?(a.min_optional||2):2;
    const passed=optional.filter(k=>g[k]==='PASS').length;
    const mast=a.mast||'MAST NOT SHOWN';
    const rejected=a.classification==='REJECT'||g.STRUCTURE==='FAIL'||mast==='MAST CONFLICT'||a.mast_entry_gate==='FAIL';
    const technicalConfirmed=!rejected&&g.STRUCTURE==='PASS'&&passed>=need&&(!a.native||(a.required_groups||[]).every(k=>g[k]==='PASS'));
    const coverage=a.alert_coverage;
    const coverageKnown=coverage?.complete===true;
    return {technicalConfirmed,passed,mast,rejected,
      entryConfirmed:technicalConfirmed&&coverageKnown&&(a.native||a.entry_safety==='PASS'),
      status:rejected?'BLOCKED':!technicalConfirmed?'WATCHLIST':!coverageKnown?'WATCHLIST · ALERT COVERAGE UNKNOWN':'TECHNICALLY CONFIRMED · ENTRY SAFETY REQUIRED',
      warnings:coverage?.warnings||['Alert coverage not supplied; opposing-alert absence UNKNOWN'],
      flowText:Number.isFinite(a.order_share)?(a.order_share*100).toFixed(1)+'% directional resting-order share':'Resting-order share NOT AVAILABLE'};
  }
  root.AlertFirstView={evaluate};
  if(typeof module!=='undefined'&&module.exports)module.exports=root.AlertFirstView;
})(typeof globalThis!=='undefined'?globalThis:this);
