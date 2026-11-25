// Gems — Core Experimental tab renderer. Keyed by lifecycle_id: cards are created once and updated in place, so a
// refresh never rebuilds the list (no flicker) and the selected card survives re-ranking.
(function () {
  "use strict";
  var SECTIONS = ["long", "short", "active", "protection", "history", "unknown"];
  var cards = {};          // lifecycle_id -> element
  var selected = null;
  try { selected = sessionStorage.getItem("gems.sel"); } catch (e) { /* storage unavailable */ }

  var GEM = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3h12l4 6-10 12L2 9z" fill="#b8deff" fill-opacity=".25" ' +
            'stroke="#b8deff" stroke-width="1.6" stroke-linejoin="round"/><path d="M2 9h20M9 3l3 18 3-18" ' +
            'stroke="#b8deff" stroke-width="1" fill="none" opacity=".7"/></svg>';
  var LABEL = {diamond: "FRESH", green: "ACTIVE", amber: null, red: null, grey: "UNKNOWN"};

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
    return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]; }); }
  function age(s) { if (s == null) return "—"; s = Math.max(0, Math.round(s));
    return s < 60 ? s + "s" : Math.floor(s / 60) + "m " + String(s % 60).padStart(2, "0") + "s"; }
  function num(x, d) { return x == null ? "—" : Number(x).toFixed(d == null ? 2 : d); }
  function time(iso) { return iso ? iso.slice(11, 19) : "—"; }
  function money(x) { return x == null ? "—" : (x >= 0 ? "+" : "−") + "₹" + Math.abs(x).toFixed(2); }

  function body(r) {
    var label = LABEL[r.tone] || r.state.replace("_", " ");
    var h = '<div class="top">' +
      (r.rank ? '<span class="rank" title="rank within fresh ' + esc(r.side) + '">#' + r.rank + "</span>" : "") +
      (r.tone === "diamond" ? '<span class="gem">' + GEM + "</span>" : "") +
      '<span class="sym">' + esc(r.symbol) + "</span>" +
      '<span class="side">' + esc((r.side || "?").toUpperCase()) + "</span>" +
      '<span class="state"><span class="badge b-' + r.tone + '">' + esc(label) + "</span></span></div>" +
      '<div class="statetext">' + esc(r.state_text) + "</div><dl class=\"meta\">";
    function row(k, v) { h += "<dt>" + k + "</dt><dd>" + v + "</dd>"; }
    row("Horizon", esc(r.horizon || "—"));
    row("Strategy", esc((r.strategy || "—") + (r.version ? " · " + r.version : "")));
    if (r.score !== undefined) {
      row("Score", num(r.score, 0) + ' <span style="color:var(--muted)">(' + esc(r.score_label) + ")</span>");
      row("Setup age", age(r.setup_age_s) + " · first " + time(r.first_qualified_at));
      row("Alerts", (r.alert_count || 0) + " · last " + time(r.last_alert_at) +
          (r.alert_count > 1 ? ' <span style="color:var(--muted)">(age kept from first)</span>' : ""));
      if (r.blockers && r.blockers.length) row("Blocked by", esc(r.blockers.join(", ")));
    }
    if (r.entry_price != null) {
      row("Entry", "₹" + num(r.entry_price) + " × " + r.quantity + " · " + time(r.entry_time));
      if (r.stop != null) row("Stop", "₹" + num(r.stop));
    }
    if (r.exit_price != null) row("Exit", "₹" + num(r.exit_price) + " · " + time(r.exit_time));
    row("LTP", (r.ltp != null ? "₹" + num(r.ltp) : "—") + " · quote age " + age(r.quote_age_s));
    if (r.pl_kind) {
      var cls = r.pl == null ? "na" : r.pl >= 0 ? "pos" : "neg";
      row(esc(r.pl_kind === "UNREALISED" ? "Unrealised" : "Booked (frozen)"), '<span class="pl ' + cls + '">' + money(r.pl) + "</span>");
    }
    if (r.post_exit_move_pct != null) row("After exit", num(r.post_exit_move_pct) + "% <span style=\"color:var(--muted)\">(not P/L)</span>");
    if (r.reentry_of) row("Re-entry of", esc(r.reentry_of));
    row("Lifecycle", esc(r.lifecycle_id));
    h += "</dl>";
    if (r.groups && r.groups.length) {
      h += '<div class="groups" aria-label="evidence groups">';
      r.groups.forEach(function (g) {
        h += '<span class="chip' + (g.credits ? "" : " zero") + '" title="' + esc(g.families.join(" + ")) + '">' +
             esc(g.label) + (g.families.length > 1 ? " <small>(" + g.families.length + " scanners, 1 credit)</small>" : "") + "</span>";
      });
      h += '<span class="chip"><small>distinct credits</small> ' + r.distinct_credits + "</span></div>";
    }
    (r.warnings || []).forEach(function (w) { h += '<div class="warn">⚠ ' + esc(w) + "</div>"; });
    return h;
  }

  function render(v) {
    document.getElementById("clock").textContent = "demo clock " + time(v.as_of) + " IST · refreshed every 2 s";
    document.getElementById("order-note").textContent = "Order: " + v.order + ". Freshness limit " +
      Math.round(v.params.freshness_s / 60) + " min, quote max age " + v.params.quote_max_age_s + " s — " + v.params.note + ".";
    var lists = {long: v.fresh.long, short: v.fresh.short, active: v.active, protection: v.protection,
                 history: v.history, unknown: v.unknown};
    var seen = {};
    SECTIONS.forEach(function (s) {
      var box = document.getElementById("s-" + s), rows = lists[s] || [];
      document.getElementById("n-" + s).textContent = rows.length;
      rows.forEach(function (r, i) {
        var id = r.lifecycle_id; seen[id] = true;
        var el = cards[id];
        if (!el) {
          el = document.createElement("article");
          el.addEventListener("click", function () {
            selected = selected === id ? null : id;
            try { sessionStorage.setItem("gems.sel", selected || ""); } catch (e) { /* ignore */ }
            Object.keys(cards).forEach(function (k) { cards[k].classList.toggle("sel", k === selected); });
          });
          cards[id] = el;
        }
        var cls = "card " + r.tone + (id === selected ? " sel" : "");
        if (el.className !== cls) el.className = cls;
        var html = body(r);
        if (el._h !== html) { el.innerHTML = html; el._h = html; }
        if (box.children[i] !== el) box.insertBefore(el, box.children[i] || null);   // move only if out of place
      });
      var empty = box.querySelector(".empty");
      if (!rows.length && !empty) { var e = document.createElement("div"); e.className = "empty"; e.textContent = "None right now."; box.appendChild(e); }
      if (rows.length && empty) empty.remove();
    });
    Object.keys(cards).forEach(function (id) { if (!seen[id]) { cards[id].remove(); delete cards[id]; } });
  }

  function tick() {
    fetch("/api/gems", {cache: "no-store"}).then(function (r) { return r.json(); }).then(render)
      .catch(function () { document.getElementById("clock").textContent = "preview server not reachable"; });
  }
  tick();
  setInterval(tick, 2000);
})();
