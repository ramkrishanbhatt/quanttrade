"""COVER-ALERT-VETO-V1 (P2): an additive new-short admission check for a separately versioned PAPER candidate.

Spec rev3 (quanttrade_next/docs/research/2026-11-18/claude_eod_followup/SPEC_COVER_ALERT_VETO_V1_REV3_2026-11-19.md),
corrected for Astra's 45b9843 review (R1/R2/R3). Active only when a config carries alert_first.cover_alert_veto with
enabled=true; frozen v20 and every config without the key never reach this module. run() appends at most one reason to
v20's blocker list and never removes or reorders one (admit_variant = admit_v20 AND cover_check). Read-only.

SOURCE AS-OF CONTRACT (variant only; frozen v20 keeps its own `observed`-based ingestion and gates):
- decision_cutoff_utc is taken once per run(), after run()'s existing INSERT has opened the connection's write
  transaction (visibility WRITE_TRANSACTION; no other writer can commit until the engine commits). Otherwise UNKNOWN.
- The variant's source view = every chartink_alerts snapshot of the session that is visible in that transaction and
  started at or before the cutoff, parsed directly from its stored payload by this module's own as-of adapter
  (captured_streams.alerts is not called or changed). Rows after the dashboard `observed` stamp are included; the
  legacy ingestion tables (cut at `observed`) are not used.
- Parsing is syntactic first (family, symbols, counts, trigger text), timing second. Unlike frozen ingestion, a row
  triggered after its snapshot's read START is valid when it is not after that snapshot's COMPLETION (read start is
  provenance, not the end of the observation). A recognised row whose trigger is unparseable, dated after the
  session, after its snapshot's completion or after the cutoff is never dropped silently: it is kept as a source
  problem (snapshot id, family, raw trigger, reason). If it lists the candidate (cover, bullish or bearish primary
  family), or is an incomplete cover list that could hide it, absence cannot be proved -> UNKNOWN
  (SOURCE_ROW_TIME_INVALID). Rows dated before the session are not today's evidence and are skipped, as before.
- A row is KNOWN iff its first listing snapshot (lowest id) completed (P1 read_completed_utc, microsecond, aware,
  >= its start) at or before the cutoff. Missing completion -> UNKNOWN; completion after the cutoff -> not known and
  UNKNOWN. A visible snapshot that started after the cutoff is clock-inconsistent -> UNKNOWN (INVALID_TIME).
- Session coverage and source freshness are evaluated AT THE CUTOFF with the existing history_coverage meaning
  (dated, gap-free, latest read START no more than ALERT_MAX_AGE_SECONDS=180 s before the cutoff), and the latest read
  must also have completed by the cutoff. "Verified" means verified against that source view subject to that freshness
  limit; it is not proof that no cover occurred between the newest read's start and the cutoff (recorded as lags).
- Evidence links every cover/re-entry event to its first listing snapshot id. Per-run clock fields
  (`decision_cutoff_utc`, `run_clock`: evaluation time, cover age, newest source read and its lags, view size) are the
  only fields storage_policy.json treats as volatile; the first row of each decision run keeps them in full.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

IDENTITY = 'COVER-ALERT-VETO-V1'
COVER = 'SHORT EXIT (COVER EXIT)'
FRESH = 'COVER_EXIT_ALERT_FRESH'
UNKNOWN = 'COVER_ALERT_COVERAGE_UNKNOWN'
REENTRY = 'COVER_REENTRY_NOT_CONFIRMED'
VERIFIED = 'NEWER_EXCLUDED_VERIFIED'
POSSIBLE = 'NEWER_POSSIBLE_UNKNOWN'
IST = ZoneInfo('Asia/Kolkata')
_PARSED = {}          # (db file, snapshot id, captured_at, families) -> parsed rows; file DBs only, immutable by id
_PARSED_MAX = 20000


def CLOCK():
    """Aware UTC now, microsecond precision (patched in tests)."""
    return datetime.now(timezone.utc)


def aware(value):
    """Timezone-aware datetime or None (naive, empty or unparsable values are never guessed)."""
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else None
    try:
        t = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo is not None else None


def iso(t):
    return t.astimezone(timezone.utc).isoformat(timespec='microseconds') if t is not None else None


def policy(config):
    """The variant block when this config enables it; None otherwise (v20 and every other config)."""
    p = (config.get('alert_first') or {}).get('cover_alert_veto')
    return p if isinstance(p, dict) and p.get('enabled') is True else None


def known_families(config):
    """Same family set captured_streams.alerts recognises for this config."""
    known = set()
    for side in ('long', 'short'):
        gate = config[side]['confluence']
        known.update(gate['all'] + gate['any'] + gate['boosters'] + config[side]['exit_families'])
    if config.get('alert_first'):
        for key in ('bullish_primary', 'bearish_primary', 'supporting_only'):
            known.update(config['alert_first'].get(key, []))
    return tuple(sorted(known, key=len, reverse=True))


def parse_rows(tables, session, families):
    """Syntactic parse of one snapshot's alert rows (family matching, symbol regex and COUNT as captured_streams.alerts):
    [(family, triggered UTC iso | None, declared, enumerated, symbols tuple, raw trigger, problem | None)].
    No read-start filter; timing is checked by establish() against completion and the cutoff."""
    from research_policy import number
    out = []
    for table in tables or []:
        headers = [str(h).strip().upper() for h in table.get('headers', [])]
        if not all(h in headers for h in ('ALERT NAME', 'TRIGGERED AT', 'STOCKS')):
            continue
        for cells in table.get('rows', []):
            if len(cells) < len(headers):
                continue
            r = dict(zip(headers, cells))
            family = next((f for f in families if f in r['ALERT NAME']), None)
            if not family:
                continue
            symbols = tuple(s.strip() for s in str(r['STOCKS']).split(',') if re.fullmatch(r'[A-Z0-9&-]+', s.strip()))
            raw, trig, problem = r['TRIGGERED AT'], None, None
            try:
                t = datetime.strptime(raw, '%a, %b %d, %Y %I:%M %p').replace(tzinfo=IST)
            except (TypeError, ValueError):
                problem = 'UNPARSEABLE_TRIGGER'
            else:
                if t.date().isoformat() < session:
                    continue                              # an earlier session's row: not today's evidence
                if t.date().isoformat() > session:
                    problem = 'TRIGGER_DATE_AFTER_SESSION'
                trig = t.astimezone(timezone.utc).isoformat()
            out.append((family, trig, number(r.get('COUNT')), len(symbols), symbols, str(raw)[:80], problem))
    return out


class Listing:
    __slots__ = ('sid', 'start', 'completed', 'declared', 'enumerated', 'symbols')

    def __init__(self, sid, start, completed, declared, enumerated, symbols):
        self.sid, self.start, self.completed = sid, start, completed
        self.declared, self.enumerated, self.symbols = declared, enumerated, frozenset(symbols)


class Context:
    """Per-run fixed state: cutoff, visibility proof and the variant's as-of source view."""

    def __init__(self, cutoff, visibility, observed, session=None, snapshots=(), listings=None, problems=(), error=None,
                 bad_rows=()):
        self.cutoff, self.visibility, self.observed, self.session, self.error = cutoff, visibility, observed, session, error
        self.bad_rows = list(bad_rows)       # recognised rows with a timing/parse problem, kept for the cover check
        self.snapshots = list(snapshots)     # [dict(id, captured, start, completed, meta)] in id order, start <= cutoff
        self.listings = listings or {}       # (family, triggered) -> [Listing] in id order
        self.problems = set(problems)
        self.session_instrumented = bool(self.snapshots) and all(s['completed'] is not None for s in self.snapshots)

    def latest_read(self):
        return self.snapshots[-1] if self.snapshots else None

    def symbol_events(self, symbol):
        """Every (family, trigger) whose FIRST listing of this symbol is in the view, linked to that snapshot."""
        out = []
        for (family, trig), listings in self.listings.items():
            first = next((x for x in listings if symbol in x.symbols), None)
            if first is not None:
                out.append(dict(family=family, observed_at=trig, first_captured=first.start, snapshot_id=first.sid,
                                available=first.completed))
        return out


def _completed(start, raw):
    try:
        meta = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return None
    if not isinstance(meta, dict) or meta.get('read_completed_precision') != 'microsecond':
        return None
    done = aware(meta.get('read_completed_utc'))
    return done if done is not None and start is not None and done >= start else None


def _rows(db, path, sid, captured, session, families):
    import snapshot_store
    key = (path, sid, captured, session, families) if path else None
    if key is not None and key in _PARSED:
        return _PARSED[key]
    rows = parse_rows(snapshot_store.payload(db, sid)['tables'], session, families)
    if key is not None:
        if len(_PARSED) >= _PARSED_MAX:
            _PARSED.clear()
        _PARSED[key] = rows
    return rows


def establish(db, observed, config):
    """Fix visibility, then the cutoff, then build the as-of source view inside the same transaction. Never raises.

    WRITE_TRANSACTION is claimed only for run()'s integration, which executes its INSERT before calling this; for any
    other caller db.in_transaction alone would not prove a write lock."""
    visibility = 'UNKNOWN'
    try:
        if db.in_transaction:
            db.execute('SELECT MAX(id) FROM browser_snapshots').fetchone()   # a real table read inside the transaction
            visibility = 'WRITE_TRANSACTION'
    except Exception:
        visibility = 'UNKNOWN'
    cutoff = aware(CLOCK())
    try:
        obs = aware(observed)
        session = obs.astimezone(IST).date().isoformat()
        if cutoff is None:
            return Context(None, visibility, observed, session, problems={'INVALID_TIME'})
        families = known_families(config)
        day_start = datetime.fromisoformat(session).replace(tzinfo=IST).astimezone(timezone.utc).isoformat(timespec='seconds')
        columns = {r[1] for r in db.execute('PRAGMA table_info(browser_snapshots)')}
        path = next((r[2] for r in db.execute('PRAGMA database_list') if r[1] == 'main'), '') or ''
        ids = []
        # browser_snapshots has no time index: walk back by id and stop at the session start (as captured_streams does).
        for sid, source, captured in db.execute('SELECT id,source,captured_at_utc FROM browser_snapshots ORDER BY id DESC'):
            if captured < day_start:
                break
            if source == 'chartink_alerts':
                ids.append((sid, captured))
        problems, snaps, listings, bad = set(), [], {}, []
        for sid, captured in reversed(ids):
            start = aware(captured)
            if start is None or start > cutoff:
                problems.add('INVALID_TIME')             # visible but started after the cutoff, or unparsable start
                continue
            raw = db.execute('SELECT capture_metadata_json FROM browser_snapshots WHERE id=?', (sid,)).fetchone()[0] \
                if 'capture_metadata_json' in columns else None
            done = _completed(start, raw)
            if done is not None and done > cutoff:
                problems.add('SNAPSHOT_COMPLETES_AFTER_CUTOFF')
            snaps.append(dict(id=sid, captured=captured, start=start, completed=done, meta=raw))
            try:
                rows = _rows(db, path, sid, captured, session, families)
            except Exception:
                problems.add('SOURCE_PAYLOAD_ERROR')
                continue
            for family, trig, declared, enumerated, symbols, raw_trigger, problem in rows:
                t = aware(trig) if problem is None else None
                if problem is None and done is not None and t > done:
                    problem = 'TRIGGER_AFTER_COMPLETION'  # the read cannot list a signal that had not happened yet
                elif problem is None and t > cutoff:
                    problem = 'TRIGGER_AFTER_CUTOFF'
                if problem:
                    bad.append(dict(snapshot_id=sid, family=family, raw_trigger=raw_trigger, problem=problem,
                                    symbols=frozenset(symbols), declared=declared, enumerated=enumerated))
                    continue
                listings.setdefault((family, trig), []).append(Listing(sid, captured, done, declared, enumerated, symbols))
        return Context(cutoff, visibility, observed, session, snaps, listings, problems, bad_rows=bad)
    except Exception as e:  # the check then reports UNKNOWN
        return Context(cutoff, visibility, observed, error=repr(e)[:300])


def post_cover_confluence(events, cover_trigger, cutoff, config):
    """Re-entry proof (separate boolean): confluences() on ONLY the as-of known events triggered strictly after the
    latest known cover (same minute excluded) and available by the cutoff. Confirmed iff its latest valid short bucket
    has no conflict of its own. Never replaces v20's bucket, assessment or blockers."""
    from alert_first_strategy import confluences
    picked = []
    for e in events or []:
        t, av = aware(e.get('observed_at')), e.get('available')
        if t is not None and av is not None and cover_trigger < t <= cutoff and av <= cutoff:
            picked.append(e)
    valid = confluences(picked, 'short', config, iso(cutoff))
    last = valid[-1] if valid else None
    return dict(confirmed=bool(last) and not last['conflict'], conflict=bool(last and last['conflict']),
                bucket=last['bucket'] if last else None,
                events=[dict(family=e['family'], triggered=e['observed_at'], snapshot_id=e.get('snapshot_id'),
                             first_captured=e.get('first_captured'), available_at=iso(e.get('available')))
                        for e in sorted(picked, key=lambda e: (e['observed_at'], e['family']))])


def cover_status(db, ctx, symbol, config, observed):
    """Evidence for one short candidate: positive presence and newer-cover exclusion tracked separately (rev3 §B),
    both on the as-of source view."""
    from alert_first_strategy import history_coverage, ALERT_MAX_AGE_SECONDS
    pol = policy(config) or {}
    reasons = set(ctx.problems)
    cutoff, obs = ctx.cutoff, aware(observed)
    ev = dict(identity=IDENTITY, status=pol.get('status'), freshness_seconds=pol.get('freshness_seconds'),
              source_as_of='DECISION_CUTOFF', decision_cutoff_utc=iso(cutoff), visibility=ctx.visibility,
              session_instrumented=ctx.session_instrumented)
    clock = dict(evaluated_at_utc=iso(aware(CLOCK())), age_s=None, source_read=None,
                 view=dict(snapshots=len(ctx.snapshots), last_snapshot_id=ctx.snapshots[-1]['id'] if ctx.snapshots else None))
    if ctx.error:
        reasons.add('SOURCE_VIEW_ERROR')
    if pol.get('identity') != IDENTITY or pol.get('unknown_policy') != 'BLOCK' or pol.get('reentry') != 'POST_COVER_CONFLUENCE':
        reasons.add('UNSUPPORTED_POLICY')
    try:
        window = timedelta(seconds=float(pol.get('freshness_seconds')))
    except (TypeError, ValueError):
        window = None
        reasons.add('UNSUPPORTED_POLICY')
    if cutoff is None or obs is None or cutoff < obs or cutoff.astimezone(IST).date().isoformat() != ctx.session:
        reasons.add('INVALID_TIME')
        ev.update(presence=dict(known=False, latest_known=None, cover_events=[]), newer_cover_exclusion=POSSIBLE,
                  unknown_reasons=sorted(reasons), post_cover_confluence=None, run_clock=clock, _fresh=False)
        return ev

    # Recognised rows with timing/parse problems: never proof of absence when they could concern this candidate.
    af = config.get('alert_first') or {}
    relevant = {COVER} | set(af.get('bullish_primary', [])) | set(af.get('bearish_primary', []))
    source_problems = []
    for b in ctx.bad_rows:
        listed = symbol in b['symbols']
        hiding = b['family'] == COVER and not listed and not (
            b['declared'] is not None and b['enumerated'] is not None and b['enumerated'] == b['declared'])
        if b['family'] in relevant and (listed or hiding):
            reasons.add('SOURCE_ROW_TIME_INVALID')
            source_problems.append(dict(snapshot_id=b['snapshot_id'], family=b['family'], raw_trigger=b['raw_trigger'],
                                        problem=b['problem'], lists_symbol=listed))
    ev['source_problems'] = source_problems

    events = ctx.symbol_events(symbol)
    # Positive presence: as-of cover events that explicitly list the symbol.
    cover_events = []
    for e in sorted((e for e in events if e['family'] == COVER), key=lambda e: e['observed_at']):
        av = e['available']
        state = 'AVAILABILITY_UNKNOWN' if av is None else 'NOT_AVAILABLE_BY_CUTOFF' if av > cutoff else 'KNOWN'
        cover_events.append(dict(triggered=e['observed_at'], snapshot_id=e['snapshot_id'], first_captured=e['first_captured'],
                                 available_at=iso(av), state=state, _t=aware(e['observed_at'])))
    known = [e for e in cover_events if e['state'] == 'KNOWN']
    latest = max(known, key=lambda e: e['_t']) if known else None
    lo = latest['_t'] if latest else None

    # Newer-cover exclusion over (latest_known.triggered, cutoff], or the whole session when nothing is known.
    if ctx.visibility != 'WRITE_TRANSACTION':
        reasons.add('VISIBILITY_NOT_ESTABLISHED')
    if not ctx.session_instrumented:
        reasons.add('SESSION_NOT_FULLY_INSTRUMENTED')
    read = ctx.latest_read()
    if read is None:
        reasons.add('SESSION_COVERAGE_INCOMPLETE')
    else:
        clock['source_read'] = dict(snapshot_id=read['id'], started=read['captured'], completed=iso(read['completed']),
                                    lag_start_s=(cutoff - read['start']).total_seconds(),
                                    lag_completion_s=(cutoff - read['completed']).total_seconds() if read['completed'] else None)
        if not history_coverage(db, iso(cutoff), latest_read=(read['captured'], read['meta']))['complete']:
            reasons.add('SESSION_COVERAGE_INCOMPLETE')   # existing meaning (dated, gap-free, <=180 s) at the cutoff
        if (cutoff - read['start']).total_seconds() > ALERT_MAX_AGE_SECONDS:
            reasons.add('SOURCE_READ_STALE_AT_CUTOFF')
        if read['completed'] is None or read['completed'] > cutoff:
            reasons.add('LATEST_READ_NOT_COMPLETED_BY_CUTOFF')
    for e in cover_events:
        if e['state'] != 'KNOWN' and (lo is None or e['_t'] > lo):
            reasons.add('COVER_ROW_NOT_AVAILABLE_BY_CUTOFF')
    for (family, trig), listings in ctx.listings.items():
        if family != COVER:
            continue
        t = aware(trig)
        if t is None or t > cutoff:
            reasons.add('INVALID_TIME')
            continue
        if (lo is not None and t <= lo) or any(symbol in x.symbols for x in listings):
            continue                                      # listed rows are presence evidence (handled above)
        usable = [x for x in listings if x.completed is not None and x.completed <= cutoff]
        if not usable:
            reasons.add('COVER_ROW_NOT_AVAILABLE_BY_CUTOFF')
        elif not any(x.declared is not None and x.enumerated is not None and x.enumerated == x.declared for x in usable):
            reasons.add('COVER_LIST_TRUNCATED_OR_UNCOUNTED')
    exclusion = POSSIBLE if reasons else VERIFIED

    fresh = latest is not None and window is not None and cutoff - lo <= window
    post = None
    if latest is not None and not fresh and window is not None and exclusion == VERIFIED:
        post = post_cover_confluence(events, lo, cutoff, config)
    for e in cover_events:
        e.pop('_t', None)
    clock['age_s'] = (cutoff - lo).total_seconds() if lo is not None else None
    ev.update(presence=dict(known=bool(known), latest_known=({k: latest[k] for k in ('triggered', 'snapshot_id', 'first_captured', 'available_at')}
                                                             if latest else None), cover_events=cover_events),
              newer_cover_exclusion=exclusion, unknown_reasons=sorted(reasons), post_cover_confluence=post,
              run_clock=clock, _fresh=fresh)
    return ev


def decide(ev):
    """Truth table (rev3 §E). A known fresh cover vetoes even when coverage is unknown elsewhere."""
    if ev.get('_fresh'):
        return FRESH
    if ev.get('newer_cover_exclusion') != VERIFIED:
        return UNKNOWN
    if ev['presence']['known']:
        return None if (ev.get('post_cover_confluence') or {}).get('confirmed') else REENTRY
    return None


def check(db, ctx, symbol, config, observed, v20_blockers, v20_sources):
    """(added_reason|None, evidence). Never raises: any internal error is COVER_ALERT_COVERAGE_UNKNOWN."""
    try:
        if ctx is None:
            raise RuntimeError('context not established')
        ev = cover_status(db, ctx, symbol, config, observed)
        reason = decide(ev)
        ev.pop('_fresh', None)
    except Exception as e:
        reason = UNKNOWN
        ev = dict(identity=IDENTITY, unknown_reasons=['CHECK_ERROR'], error=repr(e)[:300], visibility=getattr(ctx, 'visibility', 'UNKNOWN'),
                  decision_cutoff_utc=iso(getattr(ctx, 'cutoff', None)))
    ev.update(added_reason=reason, v20_blockers=list(v20_blockers), v20_sources=list(v20_sources))
    return reason, ev
