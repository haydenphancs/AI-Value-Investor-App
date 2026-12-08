"""Live earnings results — the report-day state behind the Tracking card's LIVE label, its
results sheet and the live push (owner request 2026-10-29, on INTC's report day).

WHAT IT ANSWERS. For one (symbol, report date): is the report upcoming, live, reported or
awaiting, and where do EPS and revenue stand against consensus SO FAR — each metric on its
own, because whichever lands first is shown first ("if revenue comes out, show it right away").

TWO SOURCES, ONE RECORD PER (symbol, report date).
  * FMP `/stable/earnings-calendar`. The consensus, and eventually the actuals. Its EPS
    actual is the adjusted figure, the consensus's own basis (`earnings_service.py` header).
    FMP fills the actuals some time after a release, from minutes to hours (in a dry run on
    2026-11-12 it filled three releases 1–18 min after their 8-K was read, and one not within
    the next 2 h 20 min), and an after-close report can wait until the next morning
    (`earnings_window_service._HOT_REFRESH_SECONDS`), so on its own it is near-live at best.
  * The company's own 8-K Item 2.02 press release (`earnings_filing_service`): minutes after
    the release, every figure a verbatim quote. PRELIMINARY until FMP has the same metric.
  A record is STICKY: a figure, once verified, never goes back to "not out yet" (only an FMP
  zero does, GUARDS below), a restart included unless the table cannot give the filing back (A
  RESTART below), and FMP's figure replaces the filing's the moment FMP has one that passes the
  guards, unless the filing outranks it (`_filing_outranks_fmp`).
  Between two FMP answers the NEWEST wins. The Tracking memo can be hours behind this
  module's own fetch, so a memo row older than the record's last own fetch is skipped whole at
  all three folds (the tick, the card, the sheet): no reader can put an older answer back over
  a record. A report own fetches ended has none to protect, so its row comes back for a while
  (A REPORT FMP MOVES). A memo refreshed after the fetch folds as usual: a report FMP has
  confirmed is no longer fetched, so the memo is how a later FMP correction reaches it.
  The daily pass reads FMP for itself and folds what it read as an own fetch, before it tells
  anyone (`earnings_sender._fold_into_live_records`). It is the other way a correction reaches a
  report no fetch asks about, and without it a record could be older than the row it overrules
  at a held push's wake.

DUPLICATE ROWS. FMP can list one report twice, a stale pending row beside the reported one,
in either order. One response therefore decides per report, never per row, and a repeat of it
decides the same again (every tick and feed build folds the same rows). Each metric's actual
comes from one row with that row's own estimate, a pending twin supplies neither, and the
record takes one landing decision. An estimate moves only with its own actual, or while that
metric has no FMP actual, so a surprise is never worked out against another row's consensus.
The card and the sheet read the same pick (`one_row_per_report`), and the daily push pass reads a
report from the row its EPS comes from here (`eps_row_per_report`), and one listed more than once,
or whose EPS is 0, from the record itself, with the row its fold took the EPS from
(`observe_rows`).
  A row left out still counts as evidence: the consensus every row states is read before
anything folds (`_note_consensus`) and kept GUARD-ONLY. The sanity guards, the zero rules and
"is a revenue still due" read it; a surprise, the card and the sheet never do, with one exception:
a filing figure has no row of its own, so with no FMP figure for the metric it reads the stated
consensus it sits on, or the largest held when it sits on none (`_record_for_filing`).

THE MEMO. The live days (`live_days`): every calendar day from the previous trading day
through today, one single-day calendar call each — a multi-day request is cut at 4,000 rows
with the NEWEST dates kept (`fetch_calendar_days`). Calendar days, because a report can carry
a weekend or holiday date. This one window holds the push sender's memory and every reader but
the sheet, and `landed_snapshots` hands over nothing outside it: a report the sender has
forgotten must never reach it again, or it reads as new on every round.
  * A record outlives the live days by one trading day (`sheet_days`), for the sheet and the
    wake of a held push alone. A result held for a user's morning can wake the day after its
    report left the live days, a late Friday fill of Thursday's report at Saturday 07:00, and
    the push it wakes opens that report by date. No card and no landing reads such a day, no
    cadence fetches it, and each refresh prunes to `sheet_days` first. A restart inside the night
    leaves it unread, so a sheet asking for it puts one look on the loop's next round
    (`sheet_asked`), and so does a filing the table gives back for it (A RESTART): only someone
    looking, or a report the restart took back, pays for that call.
  * Today's rows ride on the Tracking memo (`tracking_service._cached_earnings_calendar`,
    30 min, the owner's 2026-10-22 cadence), and every reader folds them in. The tick pays the
    memo a round only for its own needs (`tick_refreshes_memo`, the owner's rule of 2026-11-11):
    on a trading day once from 06:00 ET (who reports today) and once from 15:30 ET (a report
    added or moved since, before the close window, and tomorrow's rows to hold for the night);
    and at any hour when no row of today is held (a restart, or a closed day no round reached),
    when a held row is too old to open its record (below), and when its own fetches have ended a
    watched report the held rows still list (A REPORT FMP MOVES). Each round pays for today and
    tomorrow alone (`near_only`) while another day the memo holds lists anyone, and otherwise
    for every due day: the whole window after a restart and, with nobody looking, about once a
    fortnight, when the days it last read whole have rolled past. Read alone, a blank today and
    tomorrow (a weekend, a holiday) would be the empty window the memo never stores, paid for
    again every 2 min. At any other hour it folds the rows already held and makes no call. A
    feed build still refreshes the memo at any hour, the later days included, as before this
    feature. The rows first folded at midnight are what make an overnight fill a landing at the
    first read of the morning: after 22:00 nothing live is fetched, so the previous trading
    day's read at 06:00 finds a record seen pending, and the night hold keeps its push for
    07:00. This module fetches today ITSELF only at the report-day pace (below).
  * A memo row held `EARNINGS_LIVE_HELD_ROWS_MAX_AGE_SECONDS` (12 h) or longer opens no record,
    at any of the three folds. FMP may have moved the report since, and an open record is a
    report day (LIVE, FMP's fetch, an SEC slot, then a card) until a later answer ends it.
    After a closed day the rows held at midnight can be days old (Monday's: no round reads them
    over the weekend). So when a held row that old would open a record (`old_rows_would_open`)
    the tick asks FMP first, one round. Rows a failed round leaves that old open nothing until a
    round succeeds, and still fold into a record that exists. A move inside the 12 h, or after
    the record opened, is left to this module's own fetch (A REPORT FMP MOVES).
  * The days before today are held only here (after-close actuals land overnight, and the
    card must still be there the next morning).
  * THE REPORT-DAY PACE (`_fmp_cadence`, the owner's design of 2026-11-11: "around the time of
    market open and close, it is 3 minutes"). A day is asked about only while a WATCHED report
    on it still wants FMP (`needs_fmp`): it lacks results, or a figure on show is still the
    filing's. So a filing ends the SEC watch (`pending_symbols`) but not this: FMP is what
    confirms it, and on the next morning this fetch is the only way FMP's answer arrives. Inside
    `fmp_window_open` (06:00–22:00 ET on the day, a closed day included, and the same hours on
    the next trading day) it is asked every 3 min (`EARNINGS_LIVE_WINDOW_TTL_SECONDS`) inside a
    release window one of those reports counts, and every 15 min
    (`EARNINGS_LIVE_OUTSIDE_WINDOW_TTL_SECONDS`) otherwise. The windows are the SEC watch's own
    (06:00–09:35 and 15:55–18:30 ET, `release_window_at`). On its own day a report counts its
    company's (`EarningsFilingWatcher.release_windows`: both while nothing is known), and on the
    next trading day the morning one alone, whatever its own: its release is behind it, and the
    morning is when FMP fills overnight results. Nothing outside those hours, and nothing on a
    day with no watched report still waiting. Any other day before today, a report dated on a
    closed day or every day while today is a closed one, is asked once, then, while a watched
    report on it still wants FMP, every 30 min, or every 2 h while today is a closed day
    (`EARNINGS_LIVE_CLOSED_DAY_TTL_SECONDS`), at any hour. 3 min and not faster: the filing path
    supplies the speed, FMP is the confirmation.
  * A first look listing nothing on a trading day is no look. A whole market with no report on
    a trading day is the blip `earnings_window_service._hot_round` refuses too, and with no
    record to keep the day asked it would never be read again: no figure, no card, no push. So
    it is asked again every tick. After `EARNINGS_LIVE_BLANK_LOAD_WAIT_SECONDS` (10 min) it
    counts as read, because a sheet is waiting on it and a day FMP really leaves empty must end,
    and is then asked at the slow cadence above until it lists something or leaves the window.
    A closed day's blank is an answer the first time.
  * Cost with nobody opening the app, both loops walked minute by minute (pinned in the
    tests), SEC at the watch's own cadence (every minute in the company's own windows, both
    while nothing is known of them, every 15 min outside, until a release is read; a report FMP
    completes first is then read late, every 5 min in its windows and 15 outside, for its
    outlook and link, LATE READS in `earnings_filing_service`, and one no read reached on its day
    the next morning, CATCH-UP READS there, neither of which these walks include):
      - a day of after-close reports, today's and the previous trading day's, FMP filling each
        at 08:00 the next morning, each company's window known: 151 FMP calls (106 for today,
        41 for the previous day, 4 for the memo) and 53 SEC reads;
      - a mixed day, a morning reporter beside those: 199 FMP calls and 86 SEC reads;
      - either of those two with nothing known of any company's window, both counting (what
        `EarningsFilingWatcher.release_windows` answers then): 208 FMP calls, today's
        after-close company asked every 3 min across the morning window too, and SEC every
        minute in both windows too: 253 and 286 SEC reads;
      - the worst day, today's and the previous day's watched reports waiting all day, nothing
        known of their windows and no release on SEC: 288 FMP calls (163, 121, 4) and 409 SEC
        reads;
      - a trading day with no watched report: 5 FMP calls (the memo's two rounds and a first
        look at the previous trading day) and no SEC read;
      - a weekend: 1 FMP call a day, a first look at the day before (the memo holds both
        days' rows), and no SEC read, EDGAR accepting nothing then.
    The memo is also read whole, 13 calls more, after a restart and about once a fortnight
    (THE MEMO above). A filing that completes a report costs what a pending row costs until FMP
    confirms it. A Friday report FMP never fills makes it 12 calls on Saturday and 13 on Sunday
    (every 2 h), and adds 121 on Monday. A watched report dated on a closed day adds up to 163
    on that day. A first fold on rows too old to open a record adds one round, 2 calls:
    midnight on a Monday with a watched report. Feed builds pay for the memo's other rounds
    when someone looks, up to its own ~150 a day. A blank first look adds up to 11 calls, then
    the slow cadence for as long as FMP leaves that day blank.
  * Fetched by the live loop ONLY (`run_earnings_live_loop`, 60 s); the daily pass's answer
    folds in too, at no extra call. Feed builds and the sheet endpoint fold the Tracking memo and
    read; they never fetch, so the live state adds no latency to the feed.
  * One more read, whatever a day's cadence: a held push that asks again about a report with
    no answer yet has its day read in the two ticks before its next look (`read_before_look`),
    timed from the instant the dispatcher holds the row to, unless a read already falls there or
    that report has answered by then, whatever else on its day still waits. A closed day reads a
    day before it only every 2 h, so without it every look of a held row could read one answer
    while FMP had recovered in between. One read per look, a failed one aside, on any day a
    record is still held for, and shared: the rows of one hand-out look at one instant, and a
    read answers every look whose window opens before the tick after it.

A REPORT FMP MOVES. Each day is judged on its own rows, so a report moved off its date would stay
there: LIVE from 03:00 ET that day, with FMP's fetch and an SEC slot until 22:00, then a card the
next morning saying results are not in for a report that has not happened. So own fetches end the
reports they stop listing (`_end_unlisted`): a record goes once they have left its symbol out for
`EARNINGS_LIVE_UNLISTED_END_SECONDS` (10 min), unless it holds a raw figure from either source.
  * Never on one answer. A short answer looks exactly like a move, and it hits every report
    with no figure on the day at once, while the record is what carries `seen_pending` and keeps
    the day asked (`_fmp_wanted`). A day before today has no memo row to reopen it, so a report
    ended by mistake is never read again: no figure, no card, no push. 10 min, not a count of
    fetches: three fetches 3 min apart fit inside a 7-min gap. At the slower cadences it comes
    to two. A longer gap still ends it, because a move has to end. A report that then comes back
    filled is first seen reported, with no landing, and a day before today is asked again only
    for another report. Today's comes back with the next answer folded here that lists it: a
    memo round (the tick's 15:30 one, or a reader's) or the daily pass's read.
  * A raw figure, never "has results": a figure held as "checking" shows nothing and is still
    a result, and a company that has reported has reported, whatever the calendar says next.
  * Only an answer that can show a report is gone. One listing nothing on the day is the
    transient blip `earnings_window_service._hot_round` refuses too, and one at FMP's row cap
    may simply have been cut. Neither starts the 10 min or breaks them: only a fetch that lists
    the report does that.
  * Only an own fetch, never a fold: a fold can be narrowed to one reader's tickers, and the
    memo can be hours old. That age is why today's report does not end at once: the memo's row
    opens the record again until a memo round leaves it out, and the card, drawn from that same
    row, keeps its status until then. So once its own fetches have ended a watched report the
    held rows still list (`ended_since`), the tick asks the memo for a round, on any day, and
    the memo pays for it once those rows are due: it settles within about 45 min, and within
    about 15 when the rows are older than the memo's 30 min. Each report's latest end counts, so
    a second one moved later that day owes its own round. A report nobody watches owes none:
    only a sheet opened on it folds its row back, and that sheet's read of the memo pays for
    the round. A day before today has no memo row, so the 10 min settle it.
  * A sheet pinned to the old date follows the report (`tracking_service.get_earnings_live`). The
    new date can sit on a memo day held for hours, so a sheet about to answer `none` asks for
    the days after today first, at most 14 calls per answer it rests on. Only a reader does: the
    tick's round reads today and tomorrow alone, bar its rare reads of the whole window, so a new
    date's card further out can take the memo's 6 h to appear.
  * Not before 06:00 ET. The label starts at 03:00 and the own fetches at 06:00, so nothing can
    end a record in between: a report FMP moves overnight reads LIVE on its old date, at a 30 s
    poll, from 03:00 until the first own fetches after 06:00 have left it out for the 10 min
    (about 06:15). The feed's card follows the memo's row from the memo's next round; a sheet
    pinned to the old date, and a card already drawn LIVE that the iOS round keeps asking about
    by that date, keep it until then. A known limit of the 03:00 start (2026-11-14), which kept
    the reads' hours and so their FMP calls as they were.
  A stale row FMP leaves beside the new date is NOT seen while nothing is in: its status, its SEC
  slot and its card compare no dates, because a company reporting EARLIER leaves the later date
  pending, so the row dated today can be the real one. Nor is a lone leftover row dated today
  after the company reported. A leftover beside a report already in is told apart: ONE REPORT,
  TWO DATES.

ONE REPORT, TWO DATES. FMP's leftover row one trading day after a report is a record of its own,
with a date and a dedup key of its own, and the owner's rule is one push per report. Until the
earlier report holds a figure the leftover reads as a report of its own: when that report had none
at midnight, its figures come with the 06:00 read of the previous trading day (no memo holds a day
before today), so from 03:00 until then (about 06:02) the leftover dated today reads LIVE beside
the earlier report's `awaiting` card (the 03:00 start's limit, A REPORT FMP MOVES).
  * The push is the ledger's call, in the dispatcher, for each user
    (`earnings_live_sender`, ONE REPORT, TWO DATES). A landing here decides nothing about it.
  * An 8-K accepted the evening before never reaches the later row (`find_results_filings`).
  * A record with no figures of its own beside a report already in on any day back to the
    trading day before reads as the nearest such report, under its own date
    (`_Record.report_before`, `snapshot_of`), so the card and the sheet never say LIVE or "not in
    yet" about results they hold, at any hour and after the report's own record has left the
    live days. Every calendar day, because a report can carry a closed day's date and
    `previous_trading_day` steps over it. Its own first figure ends that. A pending row the day
    before stops nothing, so a stale earlier row never costs the true report its card. Only the
    reading changes: the record stays on the SEC watch and keeps asking FMP, so a true report on
    that date still lands.
  A restart rebuilds the report before as it rebuilds any record: on a live day by its first
  look again, and on the sheet's day before the live days from the table, with one look of its
  own (A RESTART), so the row reads as that report again. With the table down or not there yet,
  a filing's figures went with the process, and until FMP fills, the row reads as its own. A
  report FMP alone filled leaves nothing in the table, so once its day has left the live days,
  a restart leaves its leftover reading as its own.

TWO LOOPS UNDER ONE TASK (`run_earnings_live_loop`), each on its own 60 s clock, so neither
source can hold the other up.
  * The FMP tick (`earnings_live_tick`) folds the memo, fetches what is due and hands the
    watched landings to the push sender.
  * The filing tick (`earnings_filing_tick`) reads the filings. A round is serial, with a Gemini
    call per filing, so a burst or a stalled model can run it for minutes (a call may take
    `GEMINI_REQUEST_TIMEOUT_SECONDS`). Each figure goes into its record the moment it
    verifies, stamped with that moment, so the card and the sheet show it mid-round, and its
    push goes out on the next FMP tick, at most a minute later. The tick reads the records the
    FMP tick folded, so a stuck FMP tick leaves it working from the ones already held.
  Ticks START a minute apart however long they ran, and an FMP fetch stamps itself when it
  returns, so every FMP cadence comes due a few seconds early (`_DUE_SLACK_SECONDS`): an exact
  compare falls a moment short on the tick it was meant for, and "every 3 min" becomes every 4.
  A long round has no minute of rest after it either, so `EarningsFilingWatcher.run_once` holds
  every filing waiting on a retry for a minute after a round that spent an attempt. A filing's
  own rest counts from the end of its own failed read, so another filing's failures never restart
  it.

A RESTART. The records are this process's own, but what only a filing says must outlive it: FMP
may still have no figures, and it never has the outlook or the link. So each filing goes to
`earnings_filing_cache` (migration 209: figures from SEC filings only, never FMP data) the moment
it is on its record (`keep_filing`), best effort, and the first thing either tick does in a new
process is take back what the table holds for every day a record stays readable (`sheet_days`,
`restore_filings`): the live days, and the trading day before them, which a held push can still
open (THE MEMO). Never an older day: the sheet refuses its date, and each refresh prunes it.
  * Once per process, and before anything decides, so the filing tick cannot read a filing the
    table gives back, and whichever tick comes second joins the same read.
  * A restored figure is never a landing, and FMP's fill on it after a restart is none either
    (`restore_filing`), except an EPS the restored release did not carry: the first EPS the
    report shows still lands (EPS LANDS ON ITS OWN), and the ledger's key keeps anyone the
    earlier process told from hearing twice. The daily pass is the net for `earnings_result`, as
    for any report first seen reported. `earnings_live` has no such net, so a filing read in the
    minute before a deploy, its push not yet sent, goes without one.
  * A restored filing is not read again, by SEC or by Gemini, even while its report stays
    incomplete and pending (`EarningsFilingWatcher.restore`).
  * A record given back on a day past the live days also puts that day on the loop's next
    round, as a sheet asking for it does (`sheet_asked`). The table holds no consensus and no
    FMP figure, and no cadence reads that day: without the look, the sheet would show the filing
    alone with no verdict, and a held result push waking on it, which may state only FMP's own
    EPS, would go out in its own words, never checked against FMP's answer, or, held already for
    that answer, wait for one nothing reads (`earnings_live_sender.copy_at_wake`). One FMP call
    per such day, once per process, and none for a day the table gives nothing back for. Until
    the look answers, a sheet open on that record asks again every 30 s (THE SHEET'S POLL).
  * Until FMP's first answer reaches a record the table gave back, on any day, a held result
    push waking on it in the words it landed with goes out in them, as with no record at all:
    what the record holds is the company's release, which that push may not state and which says
    nothing against it. One a wake already held for that answer waits for it, as it would with no
    restart (A HELD ROW'S TEXT in `earnings_live_sender`).
  * A row is trusted only by the verifier that kept it (`FILING_VERIFIER_VERSION`), or the deploy
    that fixes a misread would restore it, with nothing on the row to tell it from a good one.
    One of another version is no row, so that one deploy costs what a restart cost before the
    table: a report of today still pending, or complete with no filing held (read late), has its
    filing read once more while the SEC watch is open (06:00–22:00 ET), and after 22:00 ET it
    waits for FMP like any other: no figure until FMP fills, and no outlook or link before the
    next morning's catch-up read (CATCH-UP READS in `earnings_filing_service`).
  * A failed read, or a table not there yet, is a WARNING and a retry every
    `_FAILURE_RETRY_SECONDS`, and until then a restart is what it was before this table: a report
    of today still pending, or complete with no filing held (read late), has its filing read again
    while the SEC watch is open (06:00–22:00 ET), and after 22:00 ET it waits for FMP like any
    other, then for the next morning's catch-up read. Code can deploy before the owner
    applies the migration. `EARNINGS_LIVE_FILINGS_ENABLED` off restores nothing, so that switch
    still takes the figures away.
  * In the first seconds after boot, before the first tick, a card reads what it always did.

EPS LANDS ON ITS OWN (2026-11-20). A landing is a figure this process saw arrive on a record it
had seen without one (`seen_pending`), so a report first seen reported is never re-announced. EPS
keeps the same rule for itself (`eps_seen_pending`, `_landed_in_process`): a record seen with no
EPS at all lands when its first EPS shows, even if a revenue came first. A company that announces
its quarter's sales ahead of its results has that revenue on FMP's row before its release: Buckle
(BKE) did on 2026-11-20, its record was born at midnight already holding it, and its EPS at 06:51
ET landed silently, with no push and no log line, until this rule. A held EPS ("checking") is a
figure, so it never marks the EPS seen pending, and everything that closes the first landing for
a figure out at first sight closes this one too: a release accepted before first sight
(`absorb_filing`, which closes the EPS landing even when that release printed no EPS: nobody was
told of it at its time) and a restored release that carries an EPS (`restore_filing`). One push
per report still holds: the sender sends each kind once per key, and the ledger's key stops a
second.
  * A watched report's first figure or first EPS logs one INFO line, `EARNINGS_LIVE_LANDING`, with
    what each metric shows and FMP's raw answer: `landed` on the one line per landing (the push's),
    `first_seen_with_figure` for a figure in at first sight, `eps_after_landing` for an EPS after
    a landing, `eps_no_landing` for an EPS on a report that never landed in this process, and
    `via=daily_pass` for figures the 16:00 ET pass brought (`_log_landing`). On a watched report
    with a figure shown, FMP changing a figure it had already given, or its consensus beside one,
    logs a WARNING, `EARNINGS_LIVE_CHANGED`, old -> new, and FMP's first figure of a metric no
    LANDING line carries (a later revenue, or an EPS whose landing came from the company's release
    or was closed) an INFO line, `EARNINGS_LIVE_FMP_FIRST`, ending "(after the landing)", or "(no
    landing)" when the report never landed in this process (`_log_changed_figures`). Watched only
    (`note_watched`): the fold runs for the whole market. On
    2026-11-20 FRO's first answer went to a phone and FMP restated it within two hours, and no line
    held a figure to check it by.

STATUSES (no time of day exists on `/stable` rows, so the window is the report day, ET):
  * `upcoming` — a later date, or today before 03:00 ET with nothing in yet.
  * `live`     — today from 03:00 ET to midnight ET (and earlier once a figure is in), results
                 not complete: LIVE says the results come out today (owner, 2026-11-14: "make the
                 'live' all day long, the day that company report earning", then "3 AM New
                 York": 03:00 ET is midnight on the US West Coast, so "reports today" holds
                 across the mainland US). The reads keep
                 their own hours: from 06:00 to 22:00 ET SEC is checked every minute in the
                 release windows, and FMP every 3 min in the windows its company uses and every
                 15 min otherwise; on a weekend, when EDGAR accepts nothing, FMP alone. Before
                 06:00 and from 22:00 ET the loop reads nothing, but a polled card or sheet
                 still reads the shared Tracking memo (THE SHEET'S POLL).
  * `reported` — complete (EPS, plus revenue when a revenue estimate exists, shown or
                 guard-only), or the report day ended with at least one figure in.
  * `awaiting` — the report day ended with nothing in. "Results not in yet" — never "late", a
                 status `earnings_window_service` deliberately does not have (FMP lag and
                 reschedule duplicates make it misleading). An awaiting card stays up until
                 12:00 ET on the first trading day after its report, and drops once.
  THE LIVE LABEL is not a status (`live_label`, owner 2026-11-20: "LIVE all day until midnight"):
  a report wears it on its own day, from the moment its status turns `live` (03:00 ET, or earlier
  once a figure is in) to midnight ET, its results in or not, so a report in at 06:48 shows LIVE
  beside its figures all day. The card's badge and the sheet's read it (`earnings_live_label`,
  `live_label` on the wire); every poll, every "waiting" and every "checking" reads the status,
  so a report whose results are all in is `reported` and nothing polls it as if they were still
  to come. Only the label's end needs an ask: a sheet left open asks once just after midnight ET
  (THE SHEET'S POLL), and the iOS round asks from 00:01 ET about a card still wearing it
  (`TrackingViewModel.labelEndReports`), holding a card whose answer is still labelled to that
  answer's own poll. FMP's leftover row (ONE REPORT, TWO DATES) wears none: that company reported
  the day before. Not while it reads as the report before (`snapshot_of`: `report_before`), and
  not once it holds figures of its own either: a leftover first seen already filled, both rows in
  one answer, never noted the report before, so `EarningsLiveService.snapshot` looks at the trading
  day before itself (`_reported_shortly_before`), and its poll then ends with no midnight ask. Nor
  is it `live` while its own figures fill (some in, the rest to come or held): the badge reads the
  status too, so the card reads `reported`, with no "is reporting" and no Tracking-round ask (the
  seventh 2026-11-26 review). Its figures stay its own, and so does its 30 s poll while they fill,
  so an open sheet still takes the rest, and a true report a restart reads as a leftover (the
  residual below) still updates. A leftover with no figure of its own reads as the report before
  from its own next fold, and until then as its own, LIVE (minutes: an after-close company's day
  is asked every 15 min in the morning), never `reported` with nothing in it; a read never notes
  the report before itself (that read a true report as a stale row, its poll ended). A fold still
  does, for a TRUE report with no figure yet beside a stale earlier row FMP filled first (the
  fold's reading, older than this branch): it reads as that row, but a row of today reading so
  keeps asking every 30 s while its day is read, so its own figures reach an open sheet; and once
  a report has shown figures of its own it never reads through a row that does not stand
  (`_record_shown`), a guard holding its figures included (the tenth 2026-11-26 review).
  Which row is the report follows the push where this process saw the landings
  (`_the_report_before`): an earlier row it saw land outside its own result window (a stale Friday
  row FMP filled on Monday morning, beside Monday's true report) is the one the push skipped, so
  the later row keeps its label, and its release is still read late (LATE READS in
  `earnings_filing_service`). Not after a restart, nor when FMP fills the stale earlier row inside
  its own window after the true report was told, or in the same answer (residuals: no label, no
  late read, and `reported` while its figures fill, its sheet still polling; the same landings come
  from a real leftover FMP filled before its report, which must never read LIVE).
  A symbol draws ONE card from the days before today (`newest_report`): the newest reported
  report, else the newest one still up. A company does not report twice in a few days, so a
  pending row beside a reported one is a leftover and never hides the figures. The sheet
  opened with no date takes the same pick, and still answers a report whose card has dropped.

THE SHEET'S POLL (`sheet_poll_seconds`, `poll_seconds` on the wire). 30 s while `live` (03:00 ET, or
earlier once a figure is in, to midnight on the report day). Before 06:00 and from 22:00 ET the loop
reads nothing, but each poll (and the iOS Tracking round over LIVE cards, outside price hours)
reads the shared Tracking memo: while someone is looking it pays a round every 30 min (today and
tomorrow, 2 FMP calls; the later days every 6 h) and folds any late FMP fill, so an evening fill can
still show before midnight, and a sheet left open at 05:59 shows the 06:00 read. Such a fold says
when the memo read FMP (`_note_memo_read`), so the sheet's "updated" never stops at the loop's
last read while the memo still reads. The sheet's ask also builds the report's history extras
(`history_extras`, 4 FMP calls on report day): once per report for 6 h after a clean build, every
5 min while the build is degraded or failing (`_EXTRAS_FAILURE_TTL_SECONDS`). The Tracking round
asks with `history=false` and never builds them, since the card draws none (owner's question,
2026-11-14: the API calls stay as they were). From 03:01 ET the round also asks about a report-day
card an open tab still draws `upcoming` (no feed build runs before 04:00), until an answer settles
it (a `keep` is asked again the next round), so the card turns LIVE about a minute after 03:00.
120 s while `reported` with a preliminary figure on
show, inside `fmp_window_open`: FMP's fill is what replaces that figure, and the loop is still
asking FMP then. Once more, just after midnight ET, for a report in on its own day: that answer
takes its LIVE label off (`label_end_seconds`, THE LIVE LABEL), one ask per sheet left open. None
otherwise, past those hours too: the record moves too rarely to poll, and the
next open reads it. The two rules ship as one, or the sheet would poll a record nothing updates.
Where they say None, a record that still wants FMP (`needs_fmp`) asks again in 30 s while the loop
has yet to load its day, or the day of the report it reads as (`awaits_first_load`,
`EarningsLiveService.snapshot`): that load is on the loop's next round and brings FMP's answer, and
a record the table gave back holds no consensus and no FMP figure until it comes (A RESTART).
  One more 30 s, with no record at all: an answer this read could not tell (`recheck`). `none`
says a day was read and lists no report, and iOS prints that and stops asking, so a day nobody
has read reads as a report not in yet instead: `upcoming`, or `awaiting` before today, with no
figures and no extras. From today on that is a day the memo does not hold, or a today it holds
blank on a trading day, which its next round settles within 30 min. Before today it is a day the
loop has yet to load (`awaits_first_load`), for about a minute after a deploy, or 10 min if that
load comes back blank, when the feed draws no card from those days either; a day past the live
days waits the same way from the moment a sheet asks for it. A sheet pinned to such a day stays
on it even with a later row listed: that row may be the next report's, and the figures may be
one load away. Each poll costs a memo read: a failed round makes the memo wait 2 min before the
next. With EARNINGS_LIVE_ENABLED off no loop runs and none of this applies: the
sheet reads the memo's row alone, and never polls.

GUARDS, each a defect found elsewhere in this repo:
  * a dropped-digit EPS (`_earnings_common.eps_digit_shift_suspect`) is held as "checking",
    never shown as a -90% miss;
  * a revenue more than 2x off a material consensus does not show unless the other source
    agrees within 2% (FMP's dropped-digit revenue, `earnings_service._reconcile_revenue`). Each
    source is judged in turn, FMP first, so a figure the band refuses never hides a sound one,
    and revenue is held as "checking" only when a figure exists and none passes;
  * the filing goes first when a stated consensus bears it out and none bears out FMP's figure,
    at any gap short of agreement, and when FMP's revenue is more than 5x off it, unless a
    consensus stands behind FMP's figure and none behind the filing's (`_filing_outranks_fmp`,
    the same ratio as `_reconcile_revenue`). A dropped digit always lands nearer a tiny
    consensus, so only a consensus inside the band counts. Under 5x with no consensus to judge
    them FMP keeps its place: nothing there can say which figure is the bad one;
  * a figure with a second source beside it and outside 0.5-2x of the estimate on show carries
    no surprise, at any size of estimate: two sources prove the actual, not the consensus it fell
    outside, which may be what dropped a digit ("+918%"). A lone figure keeps its percentage:
    pre-revenue names land far from a tiny consensus all the time;
  * a tiny revenue estimate on show that a material consensus has overtaken judges nothing and
    is not printed: the material one guards the figure, and it shows with no surprise. A twin's
    larger consensus overtakes nothing beside a figure inside its own estimate's band. Two figures
    inside each other's band are one consensus either side of the floor, which judges as it would
    alone, and stays printed, until a figure is more than 5x off the larger: that figure is held
    (`_estimate_overtaken`);
  * a filing figure with no FMP figure beside it reads whichever stated consensus it sits on
    when the estimate on show does not bear it out, and the largest held when it sits on none,
    the one a hold of it prints too, so the same evidence decides alike whichever twin FMP
    touched last (`_record_for_filing`). Only a figure inside both twins' bands is left to the
    row touched last: two consensus figures that close are one consensus and a stale row;
  * a GAAP-only EPS is shown labelled GAAP with no beat/miss — the consensus is adjusted (the
    owner's 2026-09-27 caution, `news_insight_service._earnings_line`);
  * a figure is only as exact as its print: "$17.1 billion" is anything from $17.05B to $17.15B
    and "$0.41" anything from $0.405 to $0.415 (FMP's consensus carries four decimals), so
    against a consensus inside that band it shows with no surprise, never a 0.0. A filing's
    revenue waits for FMP's exact figure. An EPS has none to wait for: FMP carries the same
    print, so its figure to the cent gets the same band (`eps_print_covers`), and neither result
    push states a verdict on it. Only a figure equal to the consensus is in line;
  * no surprise percentage against an estimate under $0.01 (`earnings_sender.MIN_ABS_ESTIMATE`);
  * a zero revenue from FMP is stored only against a consensus under $100M, with no figure
    held, the filing's included (a pre-revenue name can report nothing): beside a material
    consensus, or none, it is an unfilled field, never a -100% miss and never a landing. It
    shows only while that holds: a consensus that turns material, or a positive filing figure,
    takes it off, so a shown zero stays on the SEC watch until its filing has been read
    (`pending_symbols`), and a report left with nothing on show leaves `landed_snapshots`. One
    held from before the release leaves the record at the next fold once the release's revenue
    is there, as if it had come after it, so the consensus it held can move
    (`_release_takes_zero_revenue_off`);
  * a row with an EPS of exactly 0 beside a zero or negative revenue is unfilled as a whole,
    unless that revenue stands and no EPS is held, the filing's included. Such a row stored
    earlier as a real report gives way as a whole to the same later evidence, to any EPS the
    filing prints (`_fmp_zeros_unfilled`), or to a real figure from FMP for either field. The next
    fold then drops both zeros (`_zeros_gave_way`), so neither comes back with a later fill, the
    estimates they stood on can move, and the record ends as if the row had never come, in either
    order, but for what the row showed: FMP sends this report's fields as zeros while it has not
    filled them. A row of zeros the fold refuses at once (beside a material consensus or none, or
    beside a figure held, the filing's included) shows the same. So from then on a zero FMP sends
    with nothing real beside it on its own row (an EPS of 0 with no positive revenue, a revenue
    of 0 with no EPS other than 0) is that field unfilled, in the answer that refused the zeros
    or took them off and every later one (`_Record.unfilled_zeros_seen`, `_lone_zero`), wherever
    the company's release falls. One it sent that way before is that field too: still held, it
    leaves the record in that answer (`_drop_lone_zeros`), whatever has come to sit beside it
    since, unless a real row gave that same zero or it is one of a pair of zeros, which stands or
    gives way whole. A pair two answers complete, a zero each, gives way in the fold that
    completes it if it already reads as unfilled, so a repeat of that answer decides what its
    first fold did. A pair, from two rows or two answers, whose revenue of 0 only the release's
    revenue kept off the record folds as FMP's answers alone would have folded it
    (`EarningsLiveService._without_release`), on the revenue consensus that zero would have held;
    FMP's unfilled shape is refused there too, and beside it an answer's zeros sent alone pair
    nothing. Unfilled even so, the pair gives way in its fold as above, and otherwise it leaves at
    once as the small name's report the next fold would have taken off had the release come
    later, with nothing of its answer taken until the next. So the record reads the same after it
    wherever the release fell. Answers that send a report's fields as zeros a row or an answer at
    a time can still, in a few shapes this rule narrows, end on another figure, consensus or
    verdict depending on where the release falls. A restart forgets what the record learnt, as it
    forgets the zeros. Beside a real revenue, or with no revenue on the row and no row of zeros
    from FMP before it, stored or refused, 0 is a real breakeven, the latter until FMP's zeros
    show its field unfilled. The daily push pass reads the same rule through the record itself,
    which holds what the rule weighs a zero against, and through the row it reads
    (`eps_row_per_report`) only with no record to follow.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from functools import partial
from typing import (
    Any,
    Awaitable,
    Callable,
    Collection,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from app.config import settings
from app.services._earnings_common import (
    eps_band_covers,
    eps_digit_shift_suspect,
    eps_print_covers,
)
from app.services.earnings_filing_service import (
    _DUE_SLACK_SECONDS,
    _RELEASE_WINDOWS,
    FILING_VERIFIER_VERSION,
    GUIDE_METRIC_EPS_ADJUSTED,
    GUIDE_METRIC_EPS_GAAP,
    GUIDE_METRIC_REVENUE,
    GUIDE_METRICS,
    GUIDE_PERIOD_FULL_YEAR,
    GUIDE_PERIOD_NEXT_QUARTER,
    GUIDE_PERIODS,
    OUTLOOK_LOWERED,
    OUTLOOK_MAINTAINED,
    OUTLOOK_RAISED,
    FilingFigures,
    GuideRow,
    fiscal_quarter_of,
    guide_in_band,
    outlook_change,
    prior_row_for,
)
from app.services.earnings_window_service import (
    _TRUNCATION_ROWS,
    _row_date,
    _row_symbol,
    fetch_calendar_days,
)
from app.services.updates_materiality import finite
from app.utils.market_hours import ET, is_trading_day, previous_trading_day

logger = logging.getLogger(__name__)

# ── Constants ───────────────────────────────────────────────────────

#: The report-day pace (`_fmp_cadence`, the owner's design of 2026-11-11: "around the time of
#: market open and close, it is 3 minutes"): every 3 min inside a release window one of the day's
#: still-waiting watched reports counts, every 15 min otherwise, inside `fmp_window_open`.
EARNINGS_LIVE_WINDOW_TTL_SECONDS = 180
EARNINGS_LIVE_OUTSIDE_WINDOW_TTL_SECONDS = 900
#: Any other day before today while today is a trading day: a report dated on a closed day, and a
#: day FMP has only answered blank (`due_days`).
EARNINGS_LIVE_COLD_TTL_SECONDS = 1800
#: The days before today while TODAY is a closed day. A late fill is still worth picking up,
#: but a row FMP never fills must not run the market-wide fetch through a weekend.
EARNINGS_LIVE_CLOSED_DAY_TTL_SECONDS = 7200
#: The release windows by the names `EarningsFilingWatcher.release_windows` answers in, on the SEC
#: watch's own ET bounds (`earnings_filing_service._RELEASE_WINDOWS`, the morning one first), so
#: the two sources keep one clock.
RELEASE_WINDOW_MORNING = "morning"
RELEASE_WINDOW_CLOSE = "close"
_RELEASE_WINDOW_BOUNDS: Dict[str, Tuple[Tuple[int, int], Tuple[int, int]]] = dict(
    zip((RELEASE_WINDOW_MORNING, RELEASE_WINDOW_CLOSE), _RELEASE_WINDOWS))
#: What a company nothing is known about counts: both windows.
_BOTH_WINDOWS = frozenset(_RELEASE_WINDOW_BOUNDS)
#: How often the sheet asks again: while live, while FMP can still confirm what a reported report
#: shows (`sheet_poll_seconds`), while a load the loop has yet to make can (`EarningsLiveService.
#: snapshot`), and on an answer a read could not tell (`live_payload`).
EARNINGS_LIVE_POLL_SECONDS = 30
EARNINGS_LIVE_PRELIMINARY_POLL_SECONDS = 120
#: A memo row held this long opens no record (THE MEMO in the module docstring). Longer than the
#: 8.5 h the 15:30 round's rows of tomorrow are held when the midnight fold opens that day's
#: records, and shorter than the day a closed day adds.
EARNINGS_LIVE_HELD_ROWS_MAX_AGE_SECONDS = 12 * 3600
#: How long own fetches must leave a report out before it ends (A REPORT FMP MOVES in the module
#: docstring). A time, not a count of fetches: a 7-min gap can hold three fetches 3 min apart.
EARNINGS_LIVE_UNLISTED_END_SECONDS = 600
#: How long a first look listing nothing on a trading day stays no answer (THE MEMO in the module
#: docstring). The same 10 min, for the same blip, and it has an end because a sheet waits on it.
EARNINGS_LIVE_BLANK_LOAD_WAIT_SECONDS = 600
#: The hours a report day is read at the report-day pace, in ET: [start, end) — FMP's fast fetch
#: (`fmp_window_open`), the SEC round and the morning memo round. The LIVE label has its own
#: hours (`EARNINGS_LIVE_LABEL_START_HOUR_ET`, `live_status`).
EARNINGS_LIVE_START_HOUR_ET = 6
EARNINGS_LIVE_END_HOUR_ET = 22
#: The ET hour the LIVE label starts on the report day; it ends at midnight ET. 03:00 ET is
#: midnight on the US West Coast, so the card's "reports today" is true across the mainland US
#: (owner, 2026-11-14: "3 AM New York", after "make the 'live' all day long"). A figure in before
#: it makes the card LIVE at once.
EARNINGS_LIVE_LABEL_START_HOUR_ET = 3
#: An `awaiting` card stays up until this ET hour on the first trading day after its report.
EARNINGS_LIVE_PREV_DAY_UNTIL_HOUR_ET = 12
#: When the tick owes the Tracking memo a round on a trading day, as ET (hour, minute)
#: (`tick_refreshes_memo`): who reports today, then, before the close window, a report added or
#: moved since and tomorrow's rows to hold for the night.
_MEMO_ROUNDS_ET: Tuple[Tuple[int, int], ...] = ((EARNINGS_LIVE_START_HOUR_ET, 0), (15, 30))

#: Below this |estimate| no surprise percentage is honest (`earnings_sender.MIN_ABS_ESTIMATE`:
#: a $0.001 estimate against a $0.40 actual is a 39,900% "surprise").
MIN_ABS_EPS_ESTIMATE = 0.01
#: A revenue estimate this large is material enough for the plausibility guard. Smaller
#: (pre-revenue) companies routinely land far from a tiny consensus, and holding their
#: figure would hide a real result.
_REVENUE_GUARD_MIN_ESTIMATE = 100e6
_REVENUE_PLAUSIBLE = (0.5, 2.0)
_SOURCES_AGREE = 0.02
#: A revenue outside this of another figure for it is a digit or unit glitch, not a difference
#: of basis: the ratio `earnings_service._reconcile_revenue` applies, a copy because that module
#: loads the FMP client and the database (pinned equal by a test of the same name as the ratio's:
#: `test_the_far_apart_ratio_is_the_financials_tabs_own`).
_FEED_FILED_RATIO = (0.2, 5.0)
#: A filing accepted longer than this before its record was first seen was already out at
#: first sight, like an FMP row first seen reported. Long enough to cover a deploy gap, so a
#: release first read just after a deploy keeps the landing it can still announce. One an earlier
#: process read comes back with no landing at all (`restore_filing`).
_FILING_LANDING_GRACE = timedelta(minutes=15)

_FETCH_DEADLINE_SECONDS = 20.0
_FAILURE_RETRY_SECONDS = 120.0
#: Migration 209. Each call is bounded as well as on a thread, because a tick waits for it and the
#: tick is what sends the pushes: a stalled Supabase must cost a retry, never the minute.
_FILING_CACHE_TABLE = "earnings_filing_cache"
_FILING_CACHE_COLUMNS = ("symbol", "report_date", "accession", "verifier_version", "accepted_at",
                         "url", "revenue", "eps_adjusted", "eps_gaap", "fiscal_period", "guidance",
                         "revenue_rounding", "eps_rounding", "computed_at")
_FILING_CACHE_NUMBERS = ("revenue", "eps_adjusted", "eps_gaap", "revenue_rounding", "eps_rounding")
#: Migration 217: the outlook as numbers, the previous release's, and which release that was. The
#: read selects "*", so a table without them (217 not applied yet) reads as before; a write the
#: table refuses for one of them (PGRST204) is sent once more without them (`_store_filing`).
_FILING_CACHE_GUIDE_COLUMNS = ("guidance_rows", "prior_guidance_rows", "prior_accession")
_FILING_CACHE_DEADLINE_SECONDS = 5.0
#: History extras (last 4 quarters, the same quarter last year) per (symbol, report date).
_EXTRAS_TTL_SECONDS = 6 * 3600
_EXTRAS_FAILURE_TTL_SECONDS = 300
#: After a TIMEOUT (the build is still running, shielded) the next request may try again soon.
_EXTRAS_SLOW_RETRY_SECONDS = 20
_EXTRAS_DEADLINE_SECONDS = 12.0
_EXTRAS_MAX = 256
#: A fiscal quarter that ended this close to the report date is the one being reported.
_CURRENT_QUARTER_MAX_DAYS = 100
_YEAR_AGO_TOLERANCE_DAYS = 25

STATUS_UPCOMING = "upcoming"
STATUS_LIVE = "live"
STATUS_REPORTED = "reported"
STATUS_AWAITING = "awaiting"
#: The sheet asked about a ticker with no report in the window (a reschedule moved it out).
STATUS_NONE = "none"

SOURCE_FMP = "fmp"
SOURCE_FILING = "filing"
BASIS_ADJUSTED = "adjusted"
BASIS_GAAP = "gaap"


# ── Data ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class LiveMetric:
    """One metric of one report, as shown. `actual` is None while pending OR held."""

    # The consensus to print: None when there is none, or when the code has ruled it out of date
    # (`_estimate_out_of_date`). A filing figure prints the one it reads (`_record_for_filing`).
    estimate: Optional[float]
    actual: Optional[float] = None
    surprise_pct: Optional[float] = None
    source: Optional[str] = None
    basis: Optional[str] = None
    # Held by a sanity guard: a figure exists but is not shown until it is confirmed.
    checking: bool = False
    # No figure yet, and a consensus, shown or guard-only, says one is coming.
    due: bool = False


@dataclass
class _Record:
    symbol: str
    day: date
    company_name: Optional[str] = None
    eps_estimate: Optional[float] = None
    revenue_estimate: Optional[float] = None
    # GUARD-ONLY (`_note_consensus`): what the latest response stated, from ANY of its rows.
    eps_guard_estimate: Optional[float] = None
    revenue_guard_estimate: Optional[float] = None
    # The smallest revenue figure it stated, for a filing figure only (`_record_for_filing`).
    revenue_smallest_estimate: Optional[float] = None
    fmp_eps: Optional[float] = None
    fmp_revenue: Optional[float] = None
    filing: Optional[FilingFigures] = None
    checked_at: Optional[datetime] = None
    # Monotonic time of the last own fetch that held this report, the daily pass's answer
    # included. Per record, not per day: a ticker that fetch left out keeps folding the memo.
    # None until a fetch has held it.
    fmp_fetched_mono: Optional[float] = None
    # Monotonic time of the first own fetch that left this report out, of those since one last
    # listed it. Answers that cannot show a report gone do not count (`_end_unlisted`).
    unlisted_since: Optional[float] = None
    # When this process first held the record: read against a filing's acceptance time.
    first_seen_at: Optional[datetime] = None
    # Observed WITHOUT results in this process — what makes a later landing a landing.
    seen_pending: bool = False
    landed_at: Optional[datetime] = None
    landed_from_pending: bool = False
    # The same for EPS on its own (EPS LANDS ON ITS OWN in the module docstring): observed in
    # this process with no EPS at all, none on show and none held, so the first EPS to show is a
    # landing even when another figure came before it.
    eps_seen_pending: bool = False
    eps_landed_at: Optional[datetime] = None
    eps_landed_from_pending: bool = False
    # The same symbol's nearest record back to the trading day before, once it has results: what
    # this record reads as while it has none (ONE REPORT, TWO DATES). Held here because that
    # record leaves the live days before this one.
    report_before: Optional["_Record"] = None
    # The fold runs on every tick and feed build: a refusal is logged once per record.
    revenue_refusal_logged: bool = False
    eps_refusal_logged: bool = False
    # FMP sent this report a row of zeros that turned out to be its unfilled shape: the fold
    # refused it as such (`_storable_figures`), or a stored one gave way (`_zeros_gave_way`). A
    # zero FMP sends from then on with nothing real beside it is the field it never filled
    # (`_lone_zero`), and so is one it sent that way before, still held (`_drop_lone_zeros`).
    # Sticky.
    unfilled_zeros_seen: bool = False
    # Is FMP's figure held for each field a zero only ever sent with nothing real beside it on its
    # row (`_lone_zero`, `_alone_after`)? Set with the figure and read when `unfilled_zeros_seen`
    # turns on (`_drop_lone_zeros`): only a row could make that zero real, never a figure that came
    # to sit beside it in the record since.
    fmp_eps_alone: bool = False
    fmp_revenue_alone: bool = False
    # Did FMP send a revenue of 0 that only the company's release keeps off the record? Refused
    # beside the release's revenue (`_storable_revenue`), or taken off by it once it came
    # (`_release_takes_zero_revenue_off`), with nothing else of FMP's to keep it out. Read while
    # `unfilled_zeros_seen` is off, as FMP's own revenue would stand without the release
    # (`EarningsLiveService._without_release`), so a zero FMP sends for the other field completes
    # the same pair of zeros wherever the release fell.
    fmp_revenue_kept_off: bool = False
    # The revenue consensus FMP's answers alone would hold beside that zero, which the copy reads
    # with it. An estimate moves only with its own figure (`_settled`), so the zero would have
    # kept the one its row brought, while the record's moved on with each answer once the release
    # kept the zero off: a pair the zero completes is judged on this one, as FMP's answers alone
    # would judge it. None while the flag above is off.
    fmp_revenue_kept_off_estimate: Optional[float] = None
    # What the guards last did to this revenue, None after a clean answer: each change is logged
    # once (`_log_guarded_revenue`).
    revenue_guard_note: Optional[str] = None


@dataclass(frozen=True)
class LiveSnapshot:
    symbol: str
    day: date
    status: str
    company_name: Optional[str]
    eps: LiveMetric
    revenue: LiveMetric
    preliminary: bool
    checked_at: Optional[datetime]
    filing: Optional[FilingFigures]
    # How often the sheet should ask again (`sheet_poll_seconds`, and while a load is due
    # `EarningsLiveService.snapshot`); None when it should not.
    poll_seconds: Optional[int] = None
    # The date of the report these figures are, when it is not `day` (ONE REPORT, TWO DATES).
    reads_as: Optional[date] = None
    # The record it reads from held a figure at some point in this process (`_Record.landed_at`:
    # a landing, a first sight already reported, after a restart too, or a restored filing,
    # which always shows one), even if every one has since been taken off (an FMP zero, GUARDS).
    # A held push's wake reads it: a record with no figure that never held one says nothing
    # against the row's text, one that did has dropped the figure the row states
    # (`earnings_live_sender.copy_at_wake`).
    landed: bool = False
    # The LIVE label (`live_label`): the report's own day, LIVE or in, to midnight ET. Not the
    # status: a report whose results are all in reads `reported` and keeps the label.
    live_label: bool = False


@dataclass(frozen=True)
class QuarterOutcome:
    quarter: str
    result: str                       # beat | missed | matched | no_estimate
    surprise_pct: Optional[float]


@dataclass(frozen=True)
class HistoryExtras:
    last_quarters: Tuple[QuarterOutcome, ...]      # oldest first, at most 4
    year_ago_quarter: Optional[str]
    year_ago_revenue: Optional[float]
    year_ago_eps: Optional[float]
    year_ago_eps_comparable: bool


@dataclass(frozen=True)
class HeldFiling:
    """One `earnings_filing_cache` row read back. `computed_at` is when its figures reached
    their record, None when the row's time cannot be read."""

    symbol: str
    day: date
    figures: FilingFigures
    computed_at: Optional[datetime]


# ── Pure helpers ────────────────────────────────────────────────────


def et_now(now: datetime) -> datetime:
    """``now`` in ET. A naive value is read as UTC (the same rule as `et_date`)."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(ET)


def live_days(today: date) -> List[date]:
    """The window of the live state: every calendar day from the previous trading day through
    ``today``, oldest first (THE MEMO in the module docstring). Never just those two days:
    `previous_trading_day` steps over a weekend or holiday, and a report dated on one would drop
    out the day after, while the sheet still accepts its date. `sheet_days` is this and one
    trading day more."""
    first = previous_trading_day(today)
    return [first + timedelta(days=i) for i in range((today - first).days + 1)]


def sheet_days(today: date) -> List[date]:
    """`live_days` and one trading day before them, oldest first: the days a record stays
    readable and the sheet takes a date. A result held for a user's morning can wake the day
    after its report left the live days, and the push it wakes opens that report (THE MEMO in
    the module docstring)."""
    first = previous_trading_day(previous_trading_day(today))
    return [first + timedelta(days=i) for i in range((today - first).days + 1)]


def _look_read_lead_seconds() -> float:
    """How long before a held push's next look its report's day is read (`read_before_look`):
    two of the loop's ticks and a fetch's deadline, so a tick falls in it at any interval the
    setting allows, and the look reads FMP's answer of that moment."""
    return 2.0 * settings.EARNINGS_LIVE_INTERVAL_SECONDS + _FETCH_DEADLINE_SECONDS


def eps_surprise_pct(actual: Optional[float], estimate: Optional[float]) -> Optional[float]:
    """(a - e) / |e| as a percent (2 dp), or None when there is no honest one."""
    if actual is None or estimate is None or abs(estimate) < MIN_ABS_EPS_ESTIMATE:
        return None
    return round((actual - estimate) / abs(estimate) * 100.0, 2)


def revenue_surprise_pct(actual: Optional[float], estimate: Optional[float]) -> Optional[float]:
    if actual is None or estimate is None or estimate <= 0:
        return None
    return round((actual - estimate) / estimate * 100.0, 2)


def eps_metric(rec: _Record) -> LiveMetric:
    """FMP first (adjusted, the consensus's basis), then the filing's adjusted EPS, then the
    filing's GAAP EPS labelled GAAP and never coloured. With no shown estimate the guard reads
    the guard-only one; the surprise and the metric's `estimate` never do. A figure whose print
    covers the estimate carries no verdict, as in `revenue_metric`: a filing's by its own
    rounding, FMP's by `eps_print_covers`, because it carries the same print. FMP's 0 from a row
    of zeros that turned out unfilled reads as if it never came (`_fmp_zeros_unfilled`), so the
    filing's figure shows and the result push waits."""
    est = rec.eps_estimate
    guard_est = est if est is not None else rec.eps_guard_estimate
    filing = rec.filing
    gaap = filing.eps_gaap if filing is not None else None
    candidates: List[Tuple[float, str, str]] = []
    if rec.fmp_eps is not None and not _fmp_zeros_unfilled(rec):
        candidates.append((rec.fmp_eps, SOURCE_FMP, BASIS_ADJUSTED))
    if filing is not None and filing.eps_adjusted is not None:
        candidates.append((filing.eps_adjusted, SOURCE_FILING, BASIS_ADJUSTED))
    held = False
    for value, source, basis in candidates:
        if eps_digit_shift_suspect(value, guard_est, gaap):
            held = True
            continue
        if source == SOURCE_FILING:
            covered = eps_band_covers(value, est, filing.eps_rounding)
        else:
            covered = eps_print_covers(value, est)
        surprise = None if covered else eps_surprise_pct(value, est)
        return LiveMetric(est, value, surprise, source, basis)
    if held:
        return LiveMetric(est, checking=True)
    if gaap is not None:
        return LiveMetric(est, gaap, None, SOURCE_FILING, BASIS_GAAP)
    return LiveMetric(est)


def _near(value: float, estimate: float) -> bool:
    """Is `value` inside the 0.5-2x band of `estimate`, whatever its size?"""
    lo, hi = _REVENUE_PLAUSIBLE
    return estimate > 0 and lo <= value / estimate <= hi


def _revenue_in_band(value: float, estimate: Optional[float]) -> bool:
    """Is `value` plausible against `estimate`? With no material consensus nothing can say it
    is not: pre-revenue names land far from a tiny one all the time."""
    return estimate is None or estimate < _REVENUE_GUARD_MIN_ESTIMATE or _near(value, estimate)


def _sources_agree(value: float, other: Optional[float]) -> bool:
    """Is `other`, the other source's figure, within `_SOURCES_AGREE` of `value`?"""
    return other is not None and abs(other - value) <= _SOURCES_AGREE * value


def _revenue_passes(value: float, estimate: Optional[float], other: Optional[float]) -> bool:
    """May this source's `value` show, with `other` the other source's figure? In the band, or
    within `_SOURCES_AGREE` of the other source. A zero is neither, and two zeros agree on
    nothing: it stands only against a consensus under the guard's floor, with no positive
    figure beside it (GUARDS in the module docstring)."""
    if value <= 0:
        return (value == 0 and estimate is not None
                and estimate < _REVENUE_GUARD_MIN_ESTIMATE and not other)
    return _revenue_in_band(value, estimate) or _sources_agree(value, other)


def _estimate_overtaken(rec: _Record, value: float) -> bool:
    """Has a material consensus overtaken the tiny estimate on show, for this figure? An estimate
    moves only with its own figure, so that consensus sits in the guard-only field: after a zero
    was stored against the tiny one, or beside a figure from a row that states a tiny one.

    Two things keep the estimate. A figure inside the estimate's band is borne out by it, so the
    larger figure is a stale twin, and it must not hold a real small-company result. The two
    consensus figures inside each other's band are one consensus either side of the floor, which
    judges as it would alone, until the figure is `_far_apart` from the larger: a digit off a
    consensus that size is the slip the guard exists for, whichever row FMP put it on."""
    est, stated = rec.revenue_estimate, rec.revenue_guard_estimate
    if est is None or stated is None or not est < _REVENUE_GUARD_MIN_ESTIMATE <= stated:
        return False
    if _near(value, est):
        return False
    return not _near(stated, est) or _far_apart(value, stated)


def _estimate_out_of_date(rec: _Record, value: float) -> bool:
    """Must the estimate on show not be printed beside this figure? It is overtaken, and by a
    different consensus: its other half either side of the floor judges the figure, but that says
    nothing against the estimate, so it stays."""
    return (_estimate_overtaken(rec, value)
            and not _near(rec.revenue_guard_estimate, rec.revenue_estimate))


def _record_for_filing(rec: _Record, value: float) -> _Record:
    """The record a filing figure reads against. With no FMP figure for the metric the estimate
    on show is only the row FMP touched last, and it may move (DUPLICATE ROWS in the module
    docstring). So when it does not bear this figure out and another stated consensus does, that
    one stands in for this figure alone, and which twin FMP touched last decides nothing. When no
    stated consensus bears it out, none is the one it sits on, so the largest the record holds
    stands in for the estimate on show, as the guard reads a response by its largest
    (`_note_consensus`), whichever row it came on. With no estimate on show no row chose one,
    and the figure keeps none. An FMP figure, a zero aside, keeps its own row's estimate, or its
    lack of one. A figure the estimate on show does bear out stays with it, even if a twin would
    too: only `lastUpdated` can choose between two consensus figures that close."""
    est = rec.revenue_estimate
    if rec.fmp_revenue or (est is not None and _near(value, est)):
        return rec
    for stated in (rec.revenue_smallest_estimate, rec.revenue_guard_estimate):
        if stated is not None and _near(value, stated):
            return replace(rec, revenue_estimate=stated)
    largest = rec.revenue_guard_estimate
    if est is None or largest is None or largest <= est:
        return rec
    return replace(rec, revenue_estimate=largest)


def _guard_estimate(rec: _Record, value: float) -> Optional[float]:
    """The consensus that judges this figure: the estimate on show, unless it is missing or
    overtaken, then the guard-only one. A zero reads the larger of the two, as the fold that
    stored it does, so one stored before the larger figure arrived does not stand on the smaller."""
    est, stated = rec.revenue_estimate, rec.revenue_guard_estimate
    if value <= 0 and est is not None and stated is not None:
        return max(est, stated)
    return stated if est is None or _estimate_overtaken(rec, value) else est


def _far_apart(value: Optional[float], other: Optional[float]) -> bool:
    """Are two positive revenues further apart than `_FEED_FILED_RATIO`?"""
    if value is None or other is None or value <= 0 or other <= 0:
        return False
    lo, hi = _FEED_FILED_RATIO
    return not lo <= value / other <= hi


def _filing_outranks_fmp(rec: _Record, fmp: Optional[float], filed: Optional[float]) -> bool:
    """Does the filing go first? Whenever a stated consensus bears it out and none bears out FMP's
    figure, at any gap short of agreement: a figure that far from the consensus must not replace
    one sitting on it, as in `_reconcile_revenue`. And with the two `_far_apart`, where the band
    may have nothing to say, unless a consensus stands behind FMP's figure alone: a dropped digit
    does not land on the consensus by chance, and a release read off a segment line can be this
    far off. Under 5x with nothing to judge them FMP keeps its place. This only orders the queue:
    a filing the guard refuses still leaves FMP's figure on show."""
    if fmp is None or filed is None or min(fmp, filed) <= 0 or _sources_agree(fmp, filed):
        return False
    stated = [c for c in (rec.revenue_estimate, rec.revenue_guard_estimate) if c is not None]
    filing_borne_out = any(_near(filed, c) for c in stated)
    fmp_borne_out = any(_near(fmp, c) for c in stated)
    if _far_apart(fmp, filed):
        return filing_borne_out or not fmp_borne_out
    return filing_borne_out and not fmp_borne_out


def _guards_take_the_verdict(rec: _Record, value: float, other: Optional[float]) -> bool:
    """Does this figure, with `other` the other source's, show with no surprise? Beside an
    overtaken estimate; past the band of the consensus that judged it, which only agreement lets
    through; or, at any size of estimate, outside the band of the estimate on show with a second
    positive figure beside it. Two sources prove the actual, never the consensus it fell outside,
    which may be what dropped a digit. A lone figure far from a tiny consensus keeps its
    percentage."""
    if _estimate_overtaken(rec, value) or not _revenue_in_band(value, _guard_estimate(rec, value)):
        return True
    est = rec.revenue_estimate
    return est is not None and other is not None and other > 0 and not _near(value, est)


def _fmp_zeros_unfilled(rec: _Record) -> bool:
    """Has a stored row of zeros turned out to be FMP's unfilled shape? `_storable_figures` keeps
    an EPS of 0 beside a revenue of 0 only as a pre-revenue name's real report, and later
    evidence undoes that: any figure the filing prints above zero, or a consensus turning
    material. Both metrics then read as if the row never came, what the fold does when that
    evidence came first, so one row is never unfilled for revenue and a real -100% for EPS. The
    next fold makes that true of the record (`_zeros_gave_way`)."""
    if rec.fmp_eps != 0 or rec.fmp_revenue != 0:
        return False
    filing = rec.filing
    if filing is not None and (filing.revenue or filing.eps_adjusted or filing.eps_gaap):
        return True
    return not _revenue_passes(0.0, _guard_estimate(rec, 0.0), None)


def revenue_metric(rec: _Record) -> LiveMetric:
    """FMP first, then the filing, each judged by `_revenue_passes` beside the other, so a figure
    the band refuses never hides a sound one, and the filing first when it outranks FMP's
    (`_filing_outranks_fmp`). Held only when a figure exists and none passes. Like `eps_metric`,
    the plausibility guard falls back to the guard-only estimate, and here it also reads that one
    in place of an overtaken estimate; the surprise and the metric's `estimate` never do, and an
    estimate out of date is not shown. The one exception is a filing figure with another stated
    consensus to read (`_record_for_filing`).

    A figure carries no verdict when `_guards_take_the_verdict` says so, or when it is a filing
    figure whose rounding covers the estimate, because the print cannot say which side of the
    consensus the true figure is on."""
    est = rec.revenue_estimate
    fmp = None if _fmp_zeros_unfilled(rec) else rec.fmp_revenue
    filed = rec.filing.revenue if rec.filing is not None else None
    candidates: List[Tuple[float, str, Optional[float]]] = []
    if fmp is not None:
        candidates.append((fmp, SOURCE_FMP, filed))
    if filed is not None:
        candidates.append((filed, SOURCE_FILING, fmp))
    if _filing_outranks_fmp(rec, fmp, filed):
        candidates.reverse()
    for value, source, other in candidates:
        judged = _record_for_filing(rec, value) if source == SOURCE_FILING else rec
        if not _revenue_passes(value, _guard_estimate(judged, value), other):
            continue
        read = judged.revenue_estimate
        rounding = rec.filing.revenue_rounding if source == SOURCE_FILING else None
        within_rounding = (read is not None and rounding is not None
                           and abs(value - read) <= rounding)
        if within_rounding or _guards_take_the_verdict(judged, value, other):
            shown = None if _estimate_out_of_date(judged, value) else read
            return LiveMetric(shown, value, None, source)
        return LiveMetric(read, value, revenue_surprise_pct(value, read), source)
    if candidates:
        # The consensus the figures were judged on: the filing's own reading with no positive
        # FMP figure beside it, so a hold prints the same estimate in either row order.
        held = _record_for_filing(rec, filed) if filed is not None else rec
        out_of_date = any(_estimate_out_of_date(held, value) for value, _, _ in candidates)
        return LiveMetric(None if out_of_date else held.revenue_estimate, checking=True)
    return LiveMetric(est, due=est is not None or rec.revenue_guard_estimate is not None)


def has_results(eps: LiveMetric, revenue: LiveMetric) -> bool:
    return eps.actual is not None or revenue.actual is not None


def is_complete(eps: LiveMetric, revenue: LiveMetric) -> bool:
    """EPS is in, and so is revenue unless none is coming: any consensus says one is, shown or
    guard-only, and a held figure is not in yet."""
    if eps.actual is None:
        return False
    if revenue.actual is not None:
        return True
    return revenue.estimate is None and not revenue.due and not revenue.checking


def _zero_awaits_filing(rec: _Record, revenue: LiveMetric) -> bool:
    """Is a zero revenue on show with the company's release still unread? Small companies can
    file after the wire release, and only the release can take a zero off, so it must not end
    the SEC watch. The report stays complete: the status is not this rule's to change."""
    return revenue.actual == 0 and rec.filing is None


def is_preliminary(eps: LiveMetric, revenue: LiveMetric) -> bool:
    """Is a figure on show the filing's, not yet replaced by FMP's?"""
    return SOURCE_FILING in (eps.source, revenue.source)


def needs_fmp(eps: LiveMetric, revenue: LiveMetric) -> bool:
    """Does the loop still want FMP's answer on this report? Until it is complete, and after
    that while a figure on show is the filing's: only FMP's own figure confirms it, colours a
    GAAP-only EPS and sends the live result push.

    Never "FMP's fields are empty". That would ask forever about a report with no revenue
    consensus, and never ask again about a held figure, whose field is full while its
    correction is what the loop is waiting for.
    """
    return not is_complete(eps, revenue) or is_preliminary(eps, revenue)


def asked_in_report_hours(day: date, today: date) -> bool:
    """PURE. Is `day` asked about at the report-day pace today, and in `fmp_window_open`'s hours
    only: today itself, and the previous trading day while today is a trading day? Any other day
    before today is asked at the slow pace, at any hour (`EarningsLiveService.due_days`)."""
    return day == today or (is_trading_day(today) and day == previous_trading_day(today))


def fmp_window_open(day: date, n: datetime) -> bool:
    """PURE. Are these the hours the loop asks FMP about `day`'s reports at the report-day pace
    (`EarningsLiveService._fmp_cadence`), if one of them still wants it, at `n` (ET)?
    06:00–22:00 ET on the day itself, a closed day included (a report can carry one's date), and
    the same hours on the next trading day, when an after-close report fills. A weekend is
    neither, and a closed day's report is never asked at this pace again after its own day."""
    if not EARNINGS_LIVE_START_HOUR_ET <= n.hour < EARNINGS_LIVE_END_HOUR_ET:
        return False
    return asked_in_report_hours(day, n.date())


def release_window_at(n: datetime) -> Optional[str]:
    """PURE. The release window `n` (ET) falls in, by name, or None outside both."""
    hm = (n.hour, n.minute)
    for name, (start, end) in _RELEASE_WINDOW_BOUNDS.items():
        if start <= hm < end:
            return name
    return None


def memo_round_since(n: datetime) -> Optional[datetime]:
    """PURE. The latest moment of `_MEMO_ROUNDS_ET` at or before `n` (ET) on its day, or None
    before the first one and on a closed day."""
    if not is_trading_day(n.date()):
        return None
    since = None
    for hour, minute in _MEMO_ROUNDS_ET:
        at = n.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at <= n:
            since = at
    return since


def tick_refreshes_memo(n: datetime, stored_ago: Optional[float]) -> bool:
    """PURE. Does the tick pay for a memo round at `n` (ET), with today's rows held for
    `stored_ago` seconds (None when none are held)? Always while none are held: a restart, or a
    day no round reached. Otherwise only on a trading day, once from 06:00 ET and once from 15:30
    ET: while the rows were stored before the latest of those moments. So no round after the
    15:30 one, and after 22:00 nothing live is fetched (THE MEMO in the module docstring). The
    tick has two more reasons of its own (`earnings_live_tick`)."""
    if stored_ago is None:
        return True
    since = memo_round_since(n)
    return since is not None and stored_ago > (n - since).total_seconds()


def live_status(day: date, today: date, now_et: datetime, eps: LiveMetric,
                revenue: LiveMetric) -> str:
    """PURE. The status of a report dated `day`, seen at `now_et` (see STATUSES in the module
    docstring). LIVE runs from `EARNINGS_LIVE_LABEL_START_HOUR_ET` (03:00 ET) to midnight ET on
    the report day, until the results are complete, and from earlier once a figure is in: the
    label tells users the results come out today (owner, 2026-11-14: "make the 'live' all day
    long, the day that company report earning", then "3 AM New York"). The loop's own reads keep
    their hours (`fmp_window_open`); before 06:00 and from 22:00 ET a polled card or sheet still
    reads the shared Tracking memo (THE SHEET'S POLL in the module docstring)."""
    if day > today:
        return STATUS_UPCOMING
    any_in = has_results(eps, revenue)
    if day == today:
        if is_complete(eps, revenue):
            return STATUS_REPORTED
        if now_et.hour < EARNINGS_LIVE_LABEL_START_HOUR_ET and not any_in:
            return STATUS_UPCOMING
        return STATUS_LIVE
    return STATUS_REPORTED if any_in else STATUS_AWAITING


def live_label(status: str, day: date, today: date) -> bool:
    """PURE. Does a report dated `day` wear the LIVE label (THE LIVE LABEL in the module
    docstring)? On its own day, from the status that starts LIVE to midnight ET, its results in or
    not (owner, 2026-11-20: "LIVE all day until midnight"). The status keeps meaning what it says:
    `live` is results still to come, and every poll and every "waiting" reads it, never this."""
    return day == today and status in (STATUS_LIVE, STATUS_REPORTED)


#: The ask that takes the LIVE label off a sheet left open lands this long after midnight ET, so
#: the server's day has rolled when it asks (`label_end_seconds`).
_LABEL_END_SLACK_SECONDS = 5


def label_end_seconds(n: datetime) -> int:
    """PURE. Seconds from `n` to just after the next midnight ET: when a sheet showing a report in
    on its own day asks once more, so its LIVE label ends with the day. Measured between UTC
    instants, never as a wall-clock difference, which is an hour off on a clock-change day."""
    local = et_now(n)
    nxt = local.date() + timedelta(days=1)
    midnight = datetime(nxt.year, nxt.month, nxt.day, tzinfo=ET)
    gap = (midnight.astimezone(timezone.utc) - local.astimezone(timezone.utc)).total_seconds()
    return max(1, int(gap) + 1) + _LABEL_END_SLACK_SECONDS


def sheet_poll_seconds(status: str, preliminary: bool, day: date, n: datetime,
                       *, labelled: Optional[bool] = None) -> Optional[int]:
    """PURE. How often the sheet should ask again, or None when one answer is the whole story
    (THE SHEET'S POLL in the module docstring). `labelled` is whether the report wears its LIVE
    label (THE LIVE LABEL), `live_label`'s rule when not given."""
    if status == STATUS_LIVE:
        return EARNINGS_LIVE_POLL_SECONDS
    if status == STATUS_REPORTED and preliminary and fmp_window_open(day, n):
        return EARNINGS_LIVE_PRELIMINARY_POLL_SECONDS
    if live_label(status, day, n.date()) if labelled is None else labelled:
        # Its results are in, and only its LIVE label is left to end, at midnight ET.
        return label_end_seconds(n)
    return None


def recent_card_visible(status: str, day: date, now_et: datetime) -> bool:
    """A card from before today, for a report dated `day`. Reported stays. Awaiting stays until
    12:00 ET on the first trading day after `day`, so it drops once: a Friday card is up all
    weekend, and a card from the day before a holiday all through it."""
    if status == STATUS_REPORTED:
        return True
    if status != STATUS_AWAITING:
        return False
    today = now_et.date()
    if previous_trading_day(today) > day:
        return False
    return not is_trading_day(today) or now_et.hour < EARNINGS_LIVE_PREV_DAY_UNTIL_HOUR_ET


def _within_result_window(day: date, landed: date) -> bool:
    """`earnings_sender.in_result_window`'s rule, inlined (that module imports this one): a report
    dated `day` that landed on `landed` (ET) was still the push's to tell, today or the calendar
    day after."""
    return landed in (day, day + timedelta(days=1))


def _the_report_before(earlier: _Record) -> bool:
    """Does `earlier`, a record with results dated before a later row of the same symbol, stand as
    the report that later row is FMP's leftover of (ONE REPORT, TWO DATES)? Not when this process
    saw it land outside its own result window: a stale row FMP filled late, beside the true report
    (a Friday row filled on Monday morning), which the push skipped for the later row
    (`earnings_live_sender`), so the later row is the report, its LIVE label and its late read
    included. The landing that counts is the one the push acted on, the first figure's or else the
    first EPS's. A record first seen already holding results stands: nothing says it landed late.
    Residuals, judged from this process's landings alone: the true report told first, then the
    stale earlier row filled inside its own window, or both filled in one answer, leaves the true
    report unlabelled, off the late list, and `reported` while its figures fill (its sheet still
    polls; `EarningsLiveService.snapshot`); so does a restart, which rebuilds the stale row holding
    its results. Telling those apart from a real leftover FMP filled before its report needs more
    than the landings: that order reads the same, and a leftover must never read LIVE the day after
    its report (owner, 2026-11-20)."""
    if not has_results(eps_metric(earlier), revenue_metric(earlier)):
        return False
    # The landing the push acted on: the first figure's, else the first EPS's (EPS LANDS ON ITS
    # OWN), when this process saw it.
    if earlier.landed_from_pending and earlier.landed_at is not None:
        landed = earlier.landed_at
    elif earlier.eps_landed_from_pending and earlier.eps_landed_at is not None:
        landed = earlier.eps_landed_at
    else:
        return True
    return _within_result_window(earlier.day, et_now(landed).date())


def _record_shown(rec: _Record) -> _Record:
    """The record a report reads from: its own, or with no figures of its own, the report it
    noted (ONE REPORT, TWO DATES in the module docstring). Never a noted record that does not
    stand as the report before (`_the_report_before`) once this record has shown figures of its
    own (`landed_at`): this record is then the report, and a guard holding its figures (a dropped
    digit) must not let a stale earlier row speak for it, in its sheet or in its push's inbox
    rows and wakes (the tenth 2026-11-26 review). Residual (the eleventh check): a REAL leftover
    beside a true report FMP filled two or more days late (so that report does not stand) reads as
    itself while a guard holds its own figures, `live` and "being confirmed", and its held push
    waits for them (ending unsent past the flush's bound): its landings read exactly as the stale
    row's case this rule is for, and the other choice sends a stale consensus there."""
    before = rec.report_before
    if (before is None or has_results(eps_metric(rec), revenue_metric(rec))
            or not has_results(eps_metric(before), revenue_metric(before))):
        return rec
    if rec.landed_at is not None and not _the_report_before(before):
        return rec
    return before


def snapshot_of(rec: _Record, today: date, now_et: datetime) -> LiveSnapshot:
    """One report as the readers see it, under its own date. Its status and its poll follow the
    record it reads from, whose day is the one those rules are about."""
    shown = _record_shown(rec)
    eps = eps_metric(shown)
    revenue = revenue_metric(shown)
    preliminary = is_preliminary(eps, revenue)
    status = live_status(shown.day, today, now_et, eps, revenue)
    # A row that read as the report before is FMP's leftover even once it fills: that company
    # reported the day before, so its card is no report-day card (THE LIVE LABEL). Unless that
    # report landed late, outside its own window: then this row is the report (`_the_report_before`).
    label = live_label(status, shown.day, today) and (
        rec.report_before is None or not _the_report_before(rec.report_before))
    return LiveSnapshot(
        symbol=rec.symbol, day=rec.day, status=status,
        company_name=rec.company_name or shown.company_name, eps=eps, revenue=revenue,
        preliminary=preliminary, checked_at=shown.checked_at, filing=shown.filing,
        poll_seconds=sheet_poll_seconds(status, preliminary, shown.day, now_et, labelled=label),
        reads_as=shown.day if shown is not rec else None,
        landed=shown.landed_at is not None,
        live_label=label,
    )


def newest_report(snaps: Iterable[LiveSnapshot]) -> Optional[LiveSnapshot]:
    """PURE. Which of one symbol's reports from before today it shows, given in any order: the
    newest reported one, else the newest (see STATUSES in the module docstring). A row reading as
    a report is dated by that report and gives way to it, so the card keeps the true date."""
    return max(snaps, key=lambda s: (s.status == STATUS_REPORTED, s.reads_as or s.day,
                                     s.reads_as is None), default=None)


def iso_utc(when: Optional[datetime]) -> Optional[str]:
    """`when` as the wire's ISO-8601 instant, in whole seconds: the loop's clock carries six
    fractional digits, and iOS's `EarningsLiveDates.parse` reads none or exactly three."""
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def card_fields(snap: Optional[LiveSnapshot], report_day: date) -> Dict[str, Any]:
    """`AlertResponse` keyword fields for one earnings card. A future card carries only its
    status and date; a card with no record yet reads as upcoming (or live on its day)."""
    fields: Dict[str, Any] = {"report_date": report_day.isoformat()}
    if snap is None:
        fields["earnings_status"] = STATUS_UPCOMING
        return fields
    fields.update(
        earnings_status=snap.status,
        eps_actual=snap.eps.actual,
        revenue_actual=snap.revenue.actual,
        eps_surprise_pct=snap.eps.surprise_pct,
        revenue_surprise_pct=snap.revenue.surprise_pct,
        eps_basis=snap.eps.basis,
        results_preliminary=snap.preliminary if has_results(snap.eps, snap.revenue) else None,
        results_checked_at=iso_utc(snap.checked_at),
        eps_checking=snap.eps.checking,
        revenue_checking=snap.revenue.checking,
        earnings_live_label=snap.live_label,
    )
    return fields


def _parse_day(value: Any) -> Optional[date]:
    raw = str(value or "")[:10]
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _stored_time(value: Any) -> Optional[datetime]:
    """A timestamptz as PostgREST writes it, aware, or None when it cannot be read. No offset
    reads as UTC, the rule of `et_now`: a naive time beside an aware one raises at the next
    compare, and a fold compares `checked_at` on every fetch."""
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when.replace(tzinfo=timezone.utc) if when.tzinfo is None else when


def _stored_text(value: Any) -> Optional[str]:
    return value if isinstance(value, str) and value.strip() else None


def _kept_by_this_verifier(row: Mapping[str, Any]) -> bool:
    """Does this row carry today's `FILING_VERIFIER_VERSION`? A bool is refused by name, because
    `True == 1`, and a NULL or a missing column is another verifier like any other."""
    version = row.get("verifier_version")
    return version == FILING_VERIFIER_VERSION and not isinstance(version, bool)


def filing_cache_row(symbol: str, day: date, figures: FilingFigures,
                     computed_at: datetime) -> Dict[str, Any]:
    """PURE. One `earnings_filing_cache` row: every field of the figures, as verified, because
    a restored record must read as the one that wrote it (`held_filing_from`), and which verifier
    kept them. The figures only ever come from this process's verifier or from a row of the same
    version, so the stamp is true of them whichever it was."""
    return {
        "symbol": symbol.upper(),
        "report_date": day.isoformat(),
        "accession": figures.accession,
        "verifier_version": FILING_VERIFIER_VERSION,
        "accepted_at": iso_utc(figures.accepted_at),
        "url": figures.url,
        "revenue": figures.revenue,
        "eps_adjusted": figures.eps_adjusted,
        "eps_gaap": figures.eps_gaap,
        "fiscal_period": figures.fiscal_period,
        "guidance": figures.guidance,
        "revenue_rounding": figures.revenue_rounding,
        "eps_rounding": figures.eps_rounding,
        "computed_at": iso_utc(computed_at),
        # Migration 217, ALWAYS sent, NULL when empty: the upsert merges (PostgREST's
        # merge-duplicates updates only the columns a body names), so a key left out would keep
        # an older write's rows under this verifier's version, served after the next restart. A
        # table without the columns refuses them (PGRST204) and `_store_filing` sends the rest.
        "guidance_rows": _guide_rows_json(figures.guidance_rows or None),
        "prior_guidance_rows": _guide_rows_json(figures.prior_guidance_rows or None),
        "prior_accession": figures.prior_accession,
    }


def _guide_rows_json(rows: Optional[Sequence[GuideRow]]) -> Optional[List[Dict[str, Any]]]:
    if rows is None:
        return None
    return [{"metric": r.metric, "period": r.period, "low": r.low, "high": r.high,
             "banded": r.banded} for r in rows]


def guide_rows_from(value: Any, *, symbol: Any = "?", day: Any = "?",
                    column: str = "guidance_rows") -> Optional[Tuple[GuideRow, ...]]:
    """PURE but for its WARNINGs. A stored jsonb list back as rows, LOSSY: an entry that is not a
    whole row (an unknown metric or period, a number that is not finite, low above high, a
    `banded` that is not a bool) is dropped with a WARNING and costs only itself. None for a NULL
    or a missing column (a row from before migration 217), and for a value that is no list."""
    if value is None:
        return None
    if not isinstance(value, list):
        logger.warning("[earnings-live] %s %s: %s is a %s, not a list — dropped", symbol, day,
                       column, type(value).__name__)
        return None
    rows: List[GuideRow] = []
    for at, entry in enumerate(value):
        row = None
        if isinstance(entry, Mapping):
            raw_low, raw_high = entry.get("low"), entry.get("high")
            low, high = finite(raw_low), finite(raw_high)
            banded = entry.get("banded", True)
            # Only a JSON number: the writer writes nothing else, so "12" is no figure of ours.
            numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool)
                          for v in (raw_low, raw_high))
            if (entry.get("metric") in GUIDE_METRICS and entry.get("period") in GUIDE_PERIODS
                    and numbers and low is not None and high is not None and low <= high
                    and isinstance(banded, bool)):
                row = GuideRow(entry["metric"], entry["period"], low, high, banded)
        if row is None:
            logger.warning("[earnings-live] %s %s: %s entry %d malformed — dropped", symbol, day,
                           column, at)
            continue
        rows.append(row)
    return tuple(rows)


def held_filing_from(row: Any) -> Optional[HeldFiling]:
    """PURE. An `earnings_filing_cache` row back as what it was written from, or None when it
    cannot be trusted. All or nothing for what decides a figure: half a row could show one
    without the rounding that keeps it honest, and a row with no figure, no outlook and no link is
    no filing. A row with the link alone is one: a late read of a release that printed no outlook
    keeps just that (LATE READS in `earnings_filing_service`), and dropped here, the sheet would
    lose "View the filing" at the next restart, with nothing left to read it again after 22:00 ET.
    A time or a label that cannot be read costs only itself. A row another verifier kept is no
    row, whichever way the version moved (`FILING_VERIFIER_VERSION`)."""
    if not isinstance(row, Mapping) or not _kept_by_this_verifier(row):
        return None
    symbol, accession = _stored_text(row.get("symbol")), _stored_text(row.get("accession"))
    day = _parse_day(row.get("report_date"))
    if symbol is None or accession is None or day is None:
        return None
    numbers: Dict[str, Optional[float]] = {}
    for name in _FILING_CACHE_NUMBERS:
        numbers[name] = finite(row.get(name))
        if numbers[name] is None and row.get(name) is not None:
            return None
    rows = guide_rows_from(row.get("guidance_rows"), symbol=symbol, day=day)
    prior_rows = guide_rows_from(row.get("prior_guidance_rows"), symbol=symbol, day=day,
                                 column="prior_guidance_rows")
    figures = FilingFigures(
        accession=accession.strip(), accepted_at=_stored_time(row.get("accepted_at")),
        url=_stored_text(row.get("url")), fiscal_period=_stored_text(row.get("fiscal_period")),
        guidance=_stored_text(row.get("guidance")), **numbers,
        guidance_rows=rows or None,
        # A prior read that settled is kept as read, its rows lost to malformation or none.
        prior_guidance_rows=(prior_rows if prior_rows is not None
                             else (() if _stored_text(row.get("prior_accession")) else None)),
        prior_accession=_stored_text(row.get("prior_accession")),
    )
    if (not figures.has_figures and figures.guidance is None and figures.url is None
            and not figures.guidance_rows):
        return None
    return HeldFiling(symbol.strip().upper(), day, figures, _stored_time(row.get("computed_at")))


def _quarter_result(actual: Optional[float], estimate: Optional[float],
                    has_estimate: Optional[bool]) -> Optional[str]:
    if actual is None:
        return None
    if has_estimate is False or estimate is None:
        return "no_estimate"
    if actual > estimate:
        return "beat"
    if actual < estimate:
        return "missed"
    return "matched"


def history_extras_from(response: Any, report_day: date) -> HistoryExtras:
    """PURE. Last 4 reported quarters and the same quarter a year earlier, from the Financials
    tab's own `EarningsResponse` (so the sheet and the tab can never disagree about a quarter).

    The quarter being reported is the latest whose fiscal end is within
    `_CURRENT_QUARTER_MAX_DAYS` of the report date (10-Q / 10-K deadlines are 40–90 days);
    it is excluded whether or not FMP has filled it yet.

    Residual (2026-11-19 merge review): a release that comes more than about a quarter after
    its period end (a late or NT 10-K filer) is paired with the wrong year-ago quarter, and the
    quarter it reports can show among the past ones: by then the next quarter has ended and is
    taken as current. The tab's own `report_date` cannot name the reported quarter here: for
    such a release it dates no quarter (92-98 days late, before the 10-K's income row) or the
    next one (111+ days, with it), and nothing else in the response tells a late filer from
    FMP's own gap on the quarter before. Rare, and only the year-ago line and the past strip.
    """
    eps_q = list(getattr(response, "eps_quarters", None) or [])
    rev_q = list(getattr(response, "revenue_quarters", None) or [])

    def _dated(rows: Iterable[Any]) -> List[Tuple[date, Any]]:
        out = []
        for q in rows:
            d = _parse_day(getattr(q, "fiscal_date", None))
            if d is not None and d <= report_day:
                out.append((d, q))
        out.sort(key=lambda t: t[0])
        return out

    eps_dated = _dated(eps_q)
    current_end: Optional[date] = None
    if eps_dated and (report_day - eps_dated[-1][0]).days <= _CURRENT_QUARTER_MAX_DAYS:
        current_end = eps_dated[-1][0]
    previous = [(d, q) for d, q in eps_dated if current_end is None or d < current_end]
    outcomes: List[QuarterOutcome] = []
    for d, q in previous:
        actual = finite(getattr(q, "actual_value", None))
        result = _quarter_result(actual, finite(getattr(q, "estimate_value", None)),
                                 getattr(q, "has_estimate", None))
        if result is None:
            continue
        pct = finite(getattr(q, "surprise_percent", None)) if result != "no_estimate" else None
        outcomes.append(QuarterOutcome(str(getattr(q, "quarter", "") or d.isoformat()), result, pct))
    last4 = tuple(outcomes[-4:])

    target = (current_end or (report_day - timedelta(days=35))) - timedelta(days=365)

    def _closest(rows: List[Tuple[date, Any]]) -> Optional[Any]:
        best = None
        for d, q in rows:
            gap = abs((d - target).days)
            if gap <= _YEAR_AGO_TOLERANCE_DAYS and (best is None or gap < best[0]):
                best = (gap, q)
        return best[1] if best else None

    ya_eps_row = _closest(previous)
    ya_rev_row = _closest([(d, q) for d, q in _dated(rev_q) if current_end is None or d < current_end])
    ya_eps = finite(getattr(ya_eps_row, "actual_value", None)) if ya_eps_row is not None else None
    ya_rev = finite(getattr(ya_rev_row, "actual_value", None)) if ya_rev_row is not None else None
    label_row = ya_eps_row if ya_eps_row is not None else ya_rev_row
    ya_label = None
    if label_row is not None:
        ya_label = str(getattr(label_row, "quarter", "") or "") or None
    return HistoryExtras(
        last_quarters=last4,
        year_ago_quarter=ya_label,
        year_ago_revenue=ya_rev if ya_rev is not None and ya_rev > 0 else None,
        year_ago_eps=ya_eps,
        # `has_estimate` False on the year-ago row means its EPS fell to GAAP; comparing that
        # to an adjusted actual is the GAAP-vs-non-GAAP fake swing the owner ruled out.
        year_ago_eps_comparable=bool(ya_eps_row is not None
                                     and getattr(ya_eps_row, "has_estimate", True) is not False),
    )


def yoy_growth_pct(actual: Optional[float], year_ago: Optional[float]) -> Optional[float]:
    """Percent change vs the year-ago figure, only when both are positive (a sign change or a
    loss base has no meaningful percentage)."""
    if actual is None or year_ago is None or actual <= 0 or year_ago <= 0:
        return None
    return round((actual - year_ago) / year_ago * 100.0, 2)


def _usable_actuals(row: Dict[str, Any]) -> int:
    """How many results a calendar row carries: a finite EPS (0.0 is a real breakeven) and a
    positive revenue. Not `row_reported`: a zero or negative revenue must not rank a row as
    the reported one, nor an EPS of 0.0 beside it, the unfilled shape. Whether those are
    results is `_storable_figures`'s call; a row with a real figure outranks them either
    way, so the pick needs no consensus."""
    eps = finite(row.get("epsActual"))
    revenue = finite(row.get("revenueActual"))
    if revenue is not None and revenue <= 0:
        return int(eps is not None and eps != 0)
    return int(eps is not None) + int(revenue is not None)


def _row_rank(row: Dict[str, Any], today: date) -> Tuple[int, str]:
    """How strongly a row speaks for its report: results first, then FMP's own `lastUpdated`.
    Actuals on a row dated after today are garbage (`earnings_window_service._absorb`), so
    they rank as nothing, and a re-touched pending twin never beats a reported row."""
    day = _row_date(row)
    usable = _usable_actuals(row) if day is not None and day <= today else 0
    return usable, str(row.get("lastUpdated") or "")


def _ranked_rows(group: List[Dict[str, Any]], today: date) -> List[Dict[str, Any]]:
    """One report's rows, weakest first. The best row is last, and a tie goes to the first
    listed, the same pick as `one_row_per_report`."""
    return sorted(reversed(group), key=lambda row: _row_rank(row, today))


def _rows_to_fold(ranked: List[Dict[str, Any]], today: date) -> List[Dict[str, Any]]:
    """The ranked rows that speak for the report. When any row carries results the others are
    dropped; all of those are kept, because two reported rows can split EPS and revenue."""
    reported = [row for row in ranked if _row_rank(row, today)[0] > 0]
    return reported or ranked


def one_row_per_report(
    rows: Iterable[Any], today: date, *, symbols: Optional[Collection[str]] = None,
) -> Dict[Tuple[str, Optional[date]], Dict[str, Any]]:
    """PURE. The one row that speaks for each (symbol, date), first-seen order kept, so a
    timestamp date merges with its plain twin and a reschedule's two dates stay two reports.

    For the readers that show ONE row: the card and the sheet. Non-dict and symbol-less rows
    are skipped, and ``symbols`` narrows the answer to those tickers. A tie keeps the first
    listed row.
    """
    wanted = {s.upper() for s in symbols} if symbols is not None else None
    best: Dict[Tuple[str, Optional[date]], Dict[str, Any]] = {}
    for row in rows:
        symbol = _row_symbol(row)
        if not symbol or (wanted is not None and symbol not in wanted):
            continue
        key = (symbol, _row_date(row))
        held = best.get(key)
        if held is None or _row_rank(row, today) > _row_rank(held, today):
            best[key] = row
    return best


def eps_row_per_report(
    rows: Iterable[Any], today: date,
) -> Dict[Tuple[str, date], Optional[Dict[str, Any]]]:
    """PURE. For each (symbol, date) the rows name, first-seen order kept, the row whose EPS a
    record holding nothing keeps when these rows fold into it, or None when it keeps none.

    The fold's own pick (`_fold_report`): of the rows `_rows_to_fold` keeps, the strongest by
    `_row_rank` whose EPS `_storable_figures` stores, with the consensus every row states read
    first (`_note_consensus`), and none whose EPS is a zero with nothing real beside it when one
    of those rows is FMP's unfilled row of zeros, refused (`_Record.unfilled_zeros_seen`). Not
    `one_row_per_report`'s row, which can be a twin carrying only the revenue. For the daily push
    pass (`earnings_sender.select_results`): a report FMP lists twice is read from the row the
    sheet reads, and a row the fold refuses, FMP's unfilled row of zeros, never goes out as a
    -100% miss at 16:00 ET either. What rows alone cannot show, a record holding a figure or a
    consensus from an earlier answer, the pass reads from the record itself for a report listed
    more than once or whose EPS is 0, telling it only with an EPS the fold took from its answer
    (`observe_rows`). Non-dict, symbol-less and undated rows are skipped.
    """
    groups: Dict[Tuple[str, date], List[Dict[str, Any]]] = {}
    for row in rows:
        symbol, day = _row_symbol(row), _row_date(row)
        if symbol and day is not None:
            groups.setdefault((symbol, day), []).append(row)
    picked: Dict[Tuple[str, date], Optional[Dict[str, Any]]] = {}
    for (symbol, day), group in groups.items():
        ranked = _ranked_rows(group, today)
        stated = _Record(symbol=symbol, day=day)
        _note_consensus(stated, ranked)
        taken = []
        for row in _rows_to_fold(ranked, today):
            eps, revenue = finite(row.get("epsActual")), finite(row.get("revenueActual"))
            stored, _ = _storable_figures(eps, revenue, None, None, stated.revenue_guard_estimate)
            taken.append((row, revenue, stored, _unfilled_shape(eps, revenue) and stored is None))
        unfilled_seen = any(refused for *_, refused in taken)
        picked[(symbol, day)] = next(
            (row for row, revenue, stored, _ in reversed(taken)
             if stored is not None
             and not (unfilled_seen and _lone_zero(stored, revenue, beside_is_revenue=True))),
            None,
        )
    return picked


def _eps_estimate(row: Dict[str, Any]) -> Optional[float]:
    return finite(row.get("epsEstimated"))


def _revenue_estimate(row: Dict[str, Any]) -> Optional[float]:
    """A row's revenue consensus. Zero or negative is no consensus at all."""
    value = finite(row.get("revenueEstimated"))
    return value if value is not None and value > 0 else None


def _note_consensus(rec: _Record, ranked: List[Dict[str, Any]]) -> None:
    """Keep what one response says the consensus is, from ALL its rows and before anything
    folds, so a row left out of the fold still counts and every fold of the response judges
    alike. EPS takes the best row's. Revenue takes the largest: any material consensus in the
    response means a real business, whichever row FMP touched last, and a zero beside it is
    unfilled. It takes the smallest too, for a filing figure sitting on that one
    (`_record_for_filing`). A response stating none keeps the last one."""
    eps = [value for value in map(_eps_estimate, ranked) if value is not None]
    revenue = [value for value in map(_revenue_estimate, ranked) if value is not None]
    if eps:
        rec.eps_guard_estimate = eps[-1]
    if revenue:
        rec.revenue_guard_estimate = max(revenue)
        rec.revenue_smallest_estimate = min(revenue)


def _storable_revenue(actual: Optional[float], held: Optional[float],
                      consensus: Optional[float]) -> Optional[float]:
    """The FMP revenue a row may store, or None. A negative one is junk. A zero is a result
    only with no positive figure held (records are sticky) and a consensus under the
    plausibility guard's floor; beside a material consensus, or with none to judge it by, it
    is an unfilled field, and storing it would read as a -100% miss and a landing."""
    if actual is None or actual > 0:
        return actual
    if actual == 0 and not held and consensus is not None \
            and consensus < _REVENUE_GUARD_MIN_ESTIMATE:
        return 0.0
    return None


def _unfilled_shape(eps: Optional[float], revenue: Optional[float]) -> bool:
    """Is this FMP's unfilled shape for a row: an EPS of exactly 0 beside a zero or negative
    revenue?"""
    return eps == 0 and revenue is not None and revenue <= 0


def _storable_figures(eps: Optional[float], revenue: Optional[float],
                      held_eps: Optional[float], held_revenue: Optional[float],
                      consensus: Optional[float]) -> Tuple[Optional[float], Optional[float]]:
    """What one FMP row may store, as (EPS, revenue), each None when refused. An EPS of 0.0 is
    a real breakeven, except beside a zero or negative revenue: that row is FMP's unfilled
    shape (`_unfilled_shape`), unless the revenue stands by itself and no EPS is held, so it
    stores nothing. Storing it would read as a -100% miss and a landing, or take a real EPS
    back."""
    stored = _storable_revenue(revenue, held_revenue, consensus)
    if _unfilled_shape(eps, revenue) and (stored is None or held_eps):
        return None, None
    return eps, stored


def _held_figures(rec: _Record) -> Tuple[Optional[float], Optional[float]]:
    """The (EPS, revenue) a row of zeros must not take back or stand beside: FMP's, else the
    company's own print."""
    filing = rec.filing
    if filing is None:
        return rec.fmp_eps, rec.fmp_revenue
    return (rec.fmp_eps or filing.eps_adjusted or filing.eps_gaap,
            rec.fmp_revenue or filing.revenue)


def _zeros_gave_way(rec: _Record, *picks: Optional[Tuple[Dict[str, Any], float]]) -> bool:
    """Is the stored row of zeros over, with this response's `picks` about to fold? It is once
    `_fmp_zeros_unfilled` says so, or once FMP has a real figure for either field: a row half of
    which was never real was never a report. Left in the record the other zero would read as a
    real -100% beside that figure, because nothing could tell it from a real one any more."""
    filled = any(pick is not None and pick[1] != 0 for pick in picks)
    return rec.fmp_eps == 0 and rec.fmp_revenue == 0 and (filled or _fmp_zeros_unfilled(rec))


def _zeros_complete_unfilled(rec: _Record, rows: List[Dict[str, Any]],
                             eps_pick: Optional[Tuple[Dict[str, Any], float]],
                             revenue_pick: Optional[Tuple[Dict[str, Any], float]]) -> bool:
    """Would this response settle the record into a row of zeros that already reads as unfilled?
    Two answers can make one, a zero each: a zero revenue held from a tiny consensus, then an
    EPS of 0 with no revenue beside a consensus since turned material. That pair gives way in the
    fold that makes it, as it would on the next one, so a repeat of the response decides what
    its first fold did (DUPLICATE ROWS in the module docstring)."""
    eps, eps_estimate = _settled(rec.fmp_eps, rec.eps_estimate, eps_pick, rows, _eps_estimate)
    revenue, revenue_estimate = _settled(rec.fmp_revenue, rec.revenue_estimate, revenue_pick,
                                         rows, _revenue_estimate)
    return eps == 0 and revenue == 0 and _fmp_zeros_unfilled(replace(
        rec, fmp_eps=eps, eps_estimate=eps_estimate, fmp_revenue=revenue,
        revenue_estimate=revenue_estimate))


def _release_revenue(rec: _Record) -> Optional[float]:
    """The company's release's revenue when it is above zero, else None: what refuses a revenue
    of 0 from FMP (`_storable_revenue`) and takes a held one off
    (`_release_takes_zero_revenue_off`)."""
    filing = rec.filing
    revenue = filing.revenue if filing is not None else None
    return revenue if revenue is not None and revenue > 0 else None


def _release_takes_zero_revenue_off(rec: _Record) -> bool:
    """Does the company's release's revenue take a revenue of 0 FMP gave off the record? Beside it
    a zero is never stored (`_storable_revenue`), so one stored before the release came leaves it
    too, and the revenue consensus can move again (`_settled`): held, it kept the estimate its
    row brought, and the record read as it would not had the release come first. A pair of zeros
    is not taken off here: beside the release it gives way whole (`_zeros_gave_way`)."""
    return rec.fmp_revenue == 0 and rec.fmp_eps != 0 and _release_revenue(rec) is not None


def _lone_zero(value: Optional[float], beside: Optional[float], *, beside_is_revenue: bool) -> bool:
    """Is `value` a zero its row gives nothing real beside? An EPS of 0 needs a positive revenue
    on its own row to be a breakeven, a revenue of 0 an EPS other than 0. It decides only for a
    report FMP has sent a row of zeros that turned out unfilled (`_Record.unfilled_zeros_seen`):
    FMP sends that report's fields as zeros while it has not filled them, so a zero it sends alone
    is that field unfilled, not a figure, from then on (`_picks`), and one it sent alone before
    leaves the record then (`_drop_lone_zeros`). The record notes it of every figure it takes."""
    if value != 0:
        return False
    if beside_is_revenue:
        return beside is None or beside <= 0
    return beside is None or beside == 0


def _alone_after(held: Optional[float], held_alone: bool,
                 pick: Optional[Tuple[Dict[str, Any], float]], *, beside_is_revenue: bool) -> bool:
    """Is the figure a field holds once `pick` folds a zero only ever sent alone on its row
    (`_Record.fmp_eps_alone`)? A picked figure brings its own row's answer, except that a zero
    sent alone over the same zero a real row gave stays real: taken off, the record would read as
    if that real row had never come either. With no pick the field keeps what it held."""
    if pick is None:
        return held_alone
    row, value = pick
    beside = finite(row.get("revenueActual" if beside_is_revenue else "epsActual"))
    alone = _lone_zero(value, beside, beside_is_revenue=beside_is_revenue)
    return alone and (held_alone or held != value)


def _drop_lone_zeros(rec: _Record, *, log: bool = True) -> None:
    """Take off each zero FMP only ever sent alone on its row (`_Record.fmp_eps_alone`,
    `fmp_revenue_alone`) the moment the record learns FMP sends this report's fields as zeros
    while it has not filled them (`_Record.unfilled_zeros_seen`). It is that field unfilled, as a
    zero sent alone from then on is, so the record reads as if it never came, wherever it fell in
    the order: held, it stayed on show as a -100% miss, and kept the other field's zero from
    completing the pair that takes it off (`_zeros_complete_unfilled`). A figure that came to sit
    beside it in the record since, a fill of the other field included, changes nothing: only a row
    could make that zero real. A zero that came beside a real figure on its own row is what it
    says, and stays, sent alone again or not (`_alone_after`). So does a pair of zeros, from one
    row or two answers: that is a row of zeros held as a small name's report, which stands or
    gives way whole (`_zeros_gave_way`), never half of it. Each zero taken off is logged: a figure
    leaving the record is never silent. Only the copy `EarningsLiveService._without_release`
    folds, which no reader sees, passes `log=False`."""
    pair = rec.fmp_eps == 0 and rec.fmp_revenue == 0
    eps_alone = rec.fmp_eps == 0 and rec.fmp_eps_alone and not pair
    revenue_alone = rec.fmp_revenue == 0 and rec.fmp_revenue_alone and not pair
    for metric, alone in (("EPS", eps_alone), ("revenue", revenue_alone)):
        if alone and log:
            logger.warning(
                "[earnings-live] %s %s: FMP %s 0 sent alone in an earlier answer taken off: its "
                "row of zeros shows the field unfilled (held EPS %s, revenue %s; filing %s)",
                rec.symbol, rec.day.isoformat(), metric, rec.fmp_eps, rec.fmp_revenue,
                rec.filing is not None,
            )
    if eps_alone:
        rec.fmp_eps = None
    if revenue_alone:
        rec.fmp_revenue = None


def _log_lone_zero(rec: _Record, metric: str, eps: Optional[float],
                   revenue: Optional[float]) -> None:
    logger.warning(
        "[earnings-live] %s %s: FMP %s 0 refused: its row of zeros was unfilled, so a zero FMP "
        "sends again with nothing real beside it is the field it never filled (row EPS %s, "
        "revenue %s)", rec.symbol, rec.day.isoformat(), metric, eps, revenue,
    )


def _log_unfilled_zeros_refused(rec: _Record, held: Tuple[Optional[float], Optional[float]]
                                ) -> None:
    """Once per record, when a refused row of zeros arms `_Record.unfilled_zeros_seen`. Each
    metric logs one refusal per record (`_picks`), and the row of zeros' own refusal is usually
    that one, so the zeros FMP sends later are refused in silence: this line is what explains
    them."""
    logger.warning(
        "[earnings-live] %s %s: FMP's row of zeros refused as unfilled (holding %s and %s, "
        "largest consensus %s), so a zero it sends from here with nothing real beside it reads "
        "as unfilled too", rec.symbol, rec.day.isoformat(), held[0], held[1],
        rec.revenue_guard_estimate,
    )


def _revenue_guard_outcome(rec: _Record, shown: LiveMetric) -> Optional[str]:
    """What the guards did to this revenue, in a log's words, or None when it shows as it came.
    Read from the same rules `revenue_metric` applied, with the same consensus."""
    fmp, value = rec.fmp_revenue, shown.actual
    if value is None:
        return "held" if shown.checking or fmp is not None else None
    filed = rec.filing.revenue if rec.filing is not None else None
    if shown.source == SOURCE_FILING and fmp is not None:
        return "the filing stands in"
    if shown.source == SOURCE_FMP and _far_apart(fmp, filed):
        return "the filing is set aside"
    if shown.source == SOURCE_FILING and shown.estimate not in (None, rec.revenue_estimate):
        if _near(value, shown.estimate):
            return "the filing reads the consensus it sits on"
        return "the filing reads the largest consensus held"
    other = filed if shown.source == SOURCE_FMP else None
    return "no verdict" if _guards_take_the_verdict(rec, value, other) else None


def _log_guarded_revenue(rec: _Record, shown: LiveMetric) -> None:
    """One WARNING each time the guards' answer on a record changes, a clean answer in between
    included, so a report's log reads as what happened to it. Here and not in `revenue_metric`,
    which is a read that runs on every tick and feed build."""
    outcome = _revenue_guard_outcome(rec, shown)
    if outcome == rec.revenue_guard_note:
        return
    rec.revenue_guard_note = outcome
    if outcome is None:
        return
    logger.warning(
        "[earnings-live] %s %s: revenue guard: %s (FMP %s, filing %s, consensus %s, stated %s to "
        "%s, showing %s against %s)", rec.symbol, rec.day.isoformat(), outcome, rec.fmp_revenue,
        rec.filing.revenue if rec.filing is not None else None, rec.revenue_estimate,
        rec.revenue_smallest_estimate, rec.revenue_guard_estimate, shown.actual, shown.estimate,
    )


def _landed_in_process(rec: _Record) -> bool:
    """Did this process see the record's results land: its first figure, or its first EPS (EPS
    LANDS ON ITS OWN in the module docstring), on a record seen without it?"""
    return ((rec.landed_at is not None and rec.landed_from_pending)
            or (rec.eps_landed_at is not None and rec.eps_landed_from_pending))


def _fmp_figures(rec: _Record) -> Tuple[Optional[float], Optional[float], Optional[float],
                                        Optional[float]]:
    """FMP's (EPS, EPS consensus, revenue, revenue consensus) as the record holds them."""
    return rec.fmp_eps, rec.eps_estimate, rec.fmp_revenue, rec.revenue_estimate


def _log_landing(rec: _Record, eps: LiveMetric, revenue: LiveMetric, *, via: str,
                 what: str) -> None:
    """One INFO line when a watched report's first figure, or its first EPS, shows
    (`_note_landing`): what each metric shows and what FMP's answer held, so a push can be
    checked against FMP from the log alone. On 2026-11-20 FRO's first answer went to a phone and
    FMP restated it within two hours, and nothing had logged a figure. `what` says which: `landed`
    (the one line per landing, the push's), `first_seen_with_figure` (in at first sight: no
    landing, nothing sent), `eps_after_landing` (an EPS after the report had landed in this
    process) or `eps_no_landing` (an EPS on a report that never landed in this process: first seen
    with a figure, a release out at first sight, a restored one: nothing sent). `via` names what
    brought the figures: `own_fetch`, `memo`, `daily_pass` (the 16:00 ET pass's fold) or `filing`."""
    fmp_eps, eps_est, fmp_revenue, revenue_est = _fmp_figures(rec)
    logger.info(
        "EARNINGS_LIVE_LANDING sym=%s day=%s %s via=%s eps=%s eps_est=%s eps_src=%s eps_basis=%s%s "
        "rev=%s rev_est=%s rev_src=%s%s fmp_eps=%s/%s fmp_rev=%s/%s filing=%s",
        rec.symbol, rec.day.isoformat(), what, via,
        eps.actual, eps.estimate, eps.source, eps.basis, " eps_checking" if eps.checking else "",
        revenue.actual, revenue.estimate, revenue.source,
        " rev_checking" if revenue.checking else "", fmp_eps, eps_est, fmp_revenue, revenue_est,
        "yes" if rec.filing is not None else "no",
    )


def _log_changed_figures(rec: _Record, before: Tuple[Optional[float], ...], via: str,
                         eps_landed_before: bool) -> None:
    """FMP's figures on a watched report with a figure shown (`_fold_report`), per metric:
      * a WARNING, `EARNINGS_LIVE_CHANGED`, when FMP changes a figure it had already given, or its
        consensus beside one: a restatement, which the record follows silently and a push's
        inbox row does not (`earnings_live_sender`, A RESULT FMP CHANGES);
      * an INFO line, `EARNINGS_LIVE_FMP_FIRST`, for FMP's first figure of a metric no
        `EARNINGS_LIVE_LANDING` line carries: any revenue after the landing (a landing is the
        report's first figure or its first EPS, never a later revenue), and an EPS whose landing
        had come before this fold (`eps_landed_before`: the release's own EPS, or a landing closed
        with none, by a release out at first sight or a restored one). It ends "(after the
        landing)" when the report landed in this process, "(no landing)" when it never did (first
        seen with a figure, or a release out at first sight): nothing was sent.
    Nothing else: a consensus moving before its figure is ordinary, an EPS that lands after the
    report's first figure is the `EARNINGS_LIVE_LANDING` line's, and a figure the record's own
    rules take off (an unfilled zero) is the zero rules' own WARNING."""
    after = _fmp_figures(rec)
    if after == before:
        return
    moved: List[str] = []
    first: List[str] = []
    for name, i, logged_by_landing in (("eps", 0, not eps_landed_before), ("rev", 2, False)):
        old, new = before[i], after[i]
        old_est, new_est = before[i + 1], after[i + 1]
        if old is not None and new is not None:
            if old != new:
                moved.append(f"{name}={old}->{new}")
            if old_est is not None and new_est is not None and old_est != new_est:
                moved.append(f"{name}_est={old_est}->{new_est}")
        elif old is None and new is not None and not logged_by_landing:
            first.append(f"{name}={new}/{new_est}")
    if moved:
        logger.warning("EARNINGS_LIVE_CHANGED sym=%s day=%s via=%s %s (now eps=%s/%s rev=%s/%s)",
                       rec.symbol, rec.day.isoformat(), via, " ".join(moved), *after)
    if first:
        logger.info("EARNINGS_LIVE_FMP_FIRST sym=%s day=%s via=%s %s (%s)",
                    rec.symbol, rec.day.isoformat(), via, " ".join(first),
                    "after the landing" if _landed_in_process(rec) else "no landing")


def _older_than_own_fetch(rec: _Record, stored_at: Optional[float]) -> bool:
    """Is a memo row stored at ``stored_at`` older than the record's last own fetch? A row of
    unknown age counts as older: it must never beat an answer of known age."""
    last = rec.fmp_fetched_mono
    return last is not None and (stored_at is None or stored_at < last)


def _too_old_to_open(stored_at: Optional[float]) -> bool:
    """Has a memo row stored at ``stored_at`` been held too long to open a record (THE MEMO in
    the module docstring)? A row of unknown age is not in the memo, so this has no say on it."""
    return (stored_at is not None
            and time.monotonic() - stored_at >= EARNINGS_LIVE_HELD_ROWS_MAX_AGE_SECONDS)


def _note_memo_read(rec: _Record, now: datetime, stored_at: Optional[float]) -> None:
    """Move `checked_at` on to the moment the Tracking memo read the rows just folded from FMP:
    the memo's own stamp `stored_at` (monotonic) as a wall time, never `now`, since the rows can
    be 30 min old and "updated just now" over them would be false. LIVE runs to midnight ET while
    the loop's own reads stop at 22:00, so after that the memo is the one reader left, and a
    `checked_at` left at the last own read would put "updated 2 h ago" over a fill it just
    brought (2026-11-14 review). Rows of unknown age never move it, and it never moves back."""
    if stored_at is None:
        return
    read_at = now - timedelta(seconds=max(0.0, time.monotonic() - stored_at))
    if rec.checked_at is None or read_at > rec.checked_at:
        rec.checked_at = read_at


def _settled(actual: Optional[float], estimate: Optional[float],
             pick: Optional[Tuple[Dict[str, Any], float]], rows: List[Dict[str, Any]],
             estimate_of: Callable[[Dict[str, Any]], Optional[float]],
             ) -> Tuple[Optional[float], Optional[float]]:
    """One metric's (actual, estimate) after one response. A picked figure brings its own
    row's estimate and no other row's, so a row's place in the fold cannot cross a consensus.
    With no figure in the response and none held, the best row's estimate moves."""
    if pick is not None:
        row, value = pick
        own = estimate_of(row)
        return value, own if own is not None else estimate
    if actual is None:
        for row in reversed(rows):
            own = estimate_of(row)
            if own is not None:
                return None, own
    return actual, estimate


# ── The filing cache (migration 209) ────────────────────────────────


async def _read_held_filings(days: Sequence[date]) -> List[HeldFiling]:
    """What `earnings_filing_cache` holds for `days`. A failed read RAISES, for the caller to
    retry. A row that cannot be trusted is left out with a WARNING, and costs only itself; one
    another verifier kept is left out too, at INFO, as every deploy that moves the version
    expects."""
    wanted = [day.isoformat() for day in days]

    def _read() -> List[Any]:
        from app.database import get_supabase

        # "*", not the column list: a table without migration 217's columns answers with the
        # others, where naming them would fail the whole read (42703) and restore nothing.
        res = (get_supabase().table(_FILING_CACHE_TABLE)
               .select("*")
               .in_("report_date", wanted)
               .execute())
        return res.data or []

    rows = await asyncio.wait_for(asyncio.to_thread(_read),
                                  timeout=_FILING_CACHE_DEADLINE_SECONDS)
    held: List[HeldFiling] = []
    for row in rows:
        filing = held_filing_from(row)
        if filing is not None:
            held.append(filing)
            continue
        named = row if isinstance(row, Mapping) else {}
        if named and not _kept_by_this_verifier(named):
            logger.info("[earnings-live] %s %s: a filing cache row of another verifier (version "
                        "%r, this build's is %d) left out", named.get("symbol"),
                        named.get("report_date"), named.get("verifier_version"),
                        FILING_VERIFIER_VERSION)
            continue
        logger.warning("[earnings-live] %s %s: a filing cache row could not be read, left out",
                       named.get("symbol"), named.get("report_date"))
    return held


def _names_a_guide_column(e: BaseException) -> bool:
    """Is `e` the table refusing migration 217's columns (217 not applied yet)? PostgREST answers a
    body naming a column it does not know with PGRST204, its message naming the column. Anything
    else (a timeout, a 5xx, a dropped connection) says nothing about the columns."""
    code = getattr(e, "code", None)
    text = f"{code} {e}"
    return "PGRST204" in text or any(name in text for name in _FILING_CACHE_GUIDE_COLUMNS)


async def _store_filing(row: Dict[str, Any]) -> None:
    """Upsert one `earnings_filing_cache` row. Best effort: the figure is already on its record,
    and a failed write costs only what a restart would have had before this table. Only a table
    without migration 217's columns gets the row without them; any other failure is tried once
    more with the WHOLE row, never stripped of its outlook (a restart would then serve the
    outlook sentence alone, for good)."""

    def _write(body: Dict[str, Any]) -> None:
        from app.database import get_supabase

        (get_supabase().table(_FILING_CACHE_TABLE)
         .upsert(body, on_conflict="symbol,report_date")
         .execute())

    async def _attempt(body: Dict[str, Any]) -> Optional[Exception]:
        try:
            await asyncio.wait_for(asyncio.to_thread(_write, body),
                                   timeout=_FILING_CACHE_DEADLINE_SECONDS)
            return None
        except Exception as e:
            return e

    error = await _attempt(row)
    if error is None:
        return
    carries_217 = any(name in row for name in _FILING_CACHE_GUIDE_COLUMNS)
    if carries_217 and _names_a_guide_column(error):
        logger.warning("[earnings-live] %s %s: the table has no outlook columns (%s: %s) — is "
                       "migration 217 applied? Kept without them; a restart shows the outlook "
                       "sentence alone", row["symbol"], row["report_date"],
                       type(error).__name__, error)
        bare = {k: v for k, v in row.items() if k in _FILING_CACHE_COLUMNS}
        error = await _attempt(bare)
        if error is None:
            return
    else:
        logger.warning("[earnings-live] %s %s: filing write failed (%s: %s), trying once more",
                       row["symbol"], row["report_date"], type(error).__name__, error)
        error = await _attempt(row)
        if error is None:
            return
    logger.error("[earnings-live] %s %s: filing not kept (%s: %s), a restart will not find it",
                 row["symbol"], row["report_date"], type(error).__name__, error)


# ── The service ─────────────────────────────────────────────────────


class EarningsLiveService:
    """Per-process live state (the deploy runs ONE uvicorn worker, so it is coherent). What a
    filing said also sits in `earnings_filing_cache` (A RESTART in the module docstring)."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Forget everything (tests)."""
        self._records: Dict[Tuple[str, date], _Record] = {}
        # Own single-day fetches: day -> monotonic time fetched.
        self._fetched: Dict[date, float] = {}
        # Days before today FMP has only answered blank: day -> monotonic time of the first.
        self._blank_since: Dict[date, float] = {}
        # Reports own fetches ended: day -> {symbol: monotonic time of its latest end}
        # (`ended_since`).
        self._ended_at: Dict[date, Dict[str, float]] = {}
        # (symbol, day) of the reports an own fetch ended after their record had held a figure,
        # one since taken off (`ended_after_a_figure`).
        self._ended_after_a_figure: Set[Tuple[str, date]] = set()
        # (symbol, day) whose release windows could not be read, logged once each.
        self._windows_unreadable: Set[Tuple[str, date]] = set()
        # Days past the live days a sheet opened, or the restore gave a record back on, with no
        # read here (`sheet_asked`).
        self._sheet_asked: Set[date] = set()
        # (symbol, report date) -> the instants held pushes about that report look at it again,
        # the ones the dispatcher holds them to (`read_before_look`).
        self._looks: Dict[Tuple[str, date], Set[datetime]] = {}
        self._failed_until: float = 0.0
        self._extras: Dict[Tuple[str, date], Tuple[float, Optional[HistoryExtras]]] = {}
        # Keyed by (round kind, ET date) — the same shape as every other `_inflight` map, so
        # tests/test_inflight_cancellation_safety.py recognises the join below.
        self._inflight: Dict[Tuple[str, date], asyncio.Future] = {}
        self.fetches = 0
        # Has this process taken back `earnings_filing_cache`, and when may a failed read try
        # again (`restore_filings`)?
        self._filings_restored = False
        self._restore_retry_at: float = 0.0
        # Everyone's watched tickers as the FMP tick last read them (`note_watched`): only these
        # are logged with their figures, at a landing and when FMP changes them after one. The
        # fold runs for the whole market, and a line per landed report would bury the ones that
        # reach a phone.
        self._watched: FrozenSet[str] = frozenset()

    def note_watched(self, symbols: Iterable[str]) -> None:
        """The watched tickers, for the figure logs (`_log_landing`, `_log_changed_figures`)."""
        self._watched = frozenset(s.upper() for s in symbols)

    # ── folding rows ───────────────────────────────────────────────

    def observe_rows(self, day: date, rows: Iterable[Any], now: datetime,
                     *, symbols: Optional[Collection[str]] = None,
                     fetched: bool = False,
                     stored_at: Optional[float] = None,
                     via: Optional[str] = None) -> Dict[str, Optional[Dict[str, Any]]]:
        """Fold FMP calendar rows dated `day` into their records. Sticky (module docstring).

        Each symbol's rows decide TOGETHER (`_rows_to_fold`, DUPLICATE ROWS in the module
        docstring), with one `_note_landing` per symbol: a pending row beside a reported one
        in the same response is "reported", not a landing, as in
        `earnings_window_service._absorb`, whichever FMP listed first. Their consensus is read
        first, so a repeat of the response decides what this fold decides.

        ``symbols`` narrows the fold to those tickers (a feed build passes its user's), so a
        reader never pays for the whole market's rows.

        ``fetched`` is True only for an answer just read from FMP, the one moment the sources
        were actually checked: this module's OWN fetch, or the daily pass's
        (`earnings_sender._fold_into_live_records`). Rows folded in from the Tracking memo (they
        can be hours old) move `checked_at` only to the moment the memo read them
        (`_note_memo_read`), never to now, or the sheet would say "updated just now" over an old
        answer.

        ``via`` names the answer in the figure logs (`_log_landing`): `own_fetch` or `memo` by
        ``fetched`` when not given; the daily pass says `daily_pass`.

        ``stored_at`` is when the memo stored these rows, on the clock of `_fetched`
        (`tracking_service.earnings_day_stored_at`); an own fetch ignores it. The newest FMP
        answer wins (module docstring): memo rows older than their record's last own fetch are
        skipped before anything folds, and so are rows of unknown age. Memo rows too old to open
        a record (`_too_old_to_open`) open none, with one WARNING per fold, and still fold into
        a record that exists.

        Returns, by symbol, each report these rows folded into with the row its record took
        its EPS from, None when it took none (`_fold_report`). A report the rows did not reach,
        skipped above, is left out. The daily pass reads it to tell an EPS its own answer gave a
        record from one the record held before, which reads the same, a zero above all
        (`earnings_sender._live_record_reader`).
        """
        wanted = {s.upper() for s in symbols} if symbols is not None else None
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            symbol = _row_symbol(row)
            if not symbol or (wanted is not None and symbol not in wanted):
                continue
            if _row_date(row) == day:
                groups.setdefault(symbol, []).append(row)
        today = et_now(now).date()
        too_old = not fetched and _too_old_to_open(stored_at)
        unopened: List[str] = []
        took: Dict[str, Optional[Dict[str, Any]]] = {}
        for symbol, group in groups.items():
            rec = self._records.get((symbol, day))
            if rec is None:
                if too_old:
                    unopened.append(symbol)
                    continue
                rec = _Record(symbol=symbol, day=day, first_seen_at=now)
                self._records[(symbol, day)] = rec
            elif not fetched and _older_than_own_fetch(rec, stored_at):
                continue
            ranked = _ranked_rows(group, today)
            _note_consensus(rec, ranked)
            via_this = via or ("own_fetch" if fetched else "memo")
            # FMP's figures before this answer, for the change log, which is written after the
            # landing is noted, so it says whether this very fold landed the report.
            before = _fmp_figures(rec)
            logged = rec.landed_at is not None and rec.symbol in self._watched
            eps_landed_before = rec.eps_landed_at is not None
            took[symbol] = self._fold_report(rec, _rows_to_fold(ranked, today), now,
                                             fetched=fetched, via=via_this)
            self._note_landing(rec, now, via=via_this)
            if logged:
                _log_changed_figures(rec, before, via_this, eps_landed_before)
            if not fetched:
                _note_memo_read(rec, now, stored_at)
        if unopened:
            logger.warning(
                "[earnings-live] %s: memo rows held %.0f h opened no record for %d report(s) "
                "(%s): FMP may have moved them, so the next stored round decides",
                day.isoformat(), (time.monotonic() - stored_at) / 3600, len(unopened),
                ", ".join(sorted(unopened)[:5]),
            )
        return took

    def old_rows_would_open(self, day: date, rows: Iterable[Any], stored_at: Optional[float],
                            symbols: Collection[str]) -> bool:
        """Are these held rows too old to open a record (`_too_old_to_open`), and does one of
        them name a watched report on `day` with no record yet? Only then is a round worth
        paying for: a record that exists takes old rows as it is, and on a closed day with
        nothing of its own this is what keeps the tick from paying at all."""
        if not _too_old_to_open(stored_at):
            return False
        wanted = {s.upper() for s in symbols}
        for row in rows:
            symbol = _row_symbol(row)
            if symbol in wanted and _row_date(row) == day and (symbol, day) not in self._records:
                return True
        return False

    def _fold_report(self, rec: _Record, rows: List[Dict[str, Any]], now: datetime,
                     *, fetched: bool, via: str) -> Optional[Dict[str, Any]]:
        """One response's rows for one report, weakest first, into its record: each metric's
        figure is the strongest row's that may be stored (`_settled` settles its estimate).
        The surprise behind a figure keeps the figure's consensus through a later pending row,
        and the landing is the caller's, once per report. A row of zeros that has given way
        (`_zeros_gave_way`) leaves the record first, with both its zeros, so from here on its
        estimates can move again. So does a pair this response would complete already unfilled
        (`_zeros_complete_unfilled`): its zero replaces the figure held before it, as the newest
        answer does, and the pair leaves whole. And a pair only the company's release kept apart,
        one FMP's answers alone would settle the record into (`_without_release`), leaves as it
        would had the release come after this response: at once, re-read like the pair above,
        when it reads unfilled even so, and otherwise as the stored small name's report the next
        fold would take off, with nothing of this response taken and the consensus its own rows
        brought kept. A row of zeros the fold refuses as FMP's unfilled shape
        (`_storable_figures`) says the same of the report without ever being stored. The
        record remembers each (`unfilled_zeros_seen`): a zero FMP sends with nothing real beside
        it on its row, in this response or a later one, is the field it never filled and is not
        taken (`_lone_zero`), and one an earlier response sent so, still held, leaves the record
        here unless it is one of a pair of zeros (`_drop_lone_zeros`). So a figure stored after
        the zeros left, or a real one held when FMP sent them, stays, wherever the company's
        release falls. A revenue of 0 held from before the release leaves once the release's
        revenue is there (`_release_takes_zero_revenue_off`), and the record notes that FMP sent
        it, and the consensus that zero would hold (`fmp_revenue_kept_off`,
        `fmp_revenue_kept_off_estimate`). Each figure taken notes whether its own row left it a
        zero alone (`_alone_after`), the one thing the record cannot read later. An own fetch also
        stamps the record, which is the line later memo rows must clear (`observe_rows`), and
        having listed the report it ends any gap `_end_unlisted` was counting. Returns the row the
        record took its EPS from, None when it took none. A record holds the EPS it took and may
        still not show it: FMP's unfilled zeros (`_fmp_zeros_unfilled`), or a dropped digit held
        as "checking" (`eps_metric`). FMP changing a watched report's figures or consensus after
        one showed is logged by the caller once the landing is noted (`observe_rows`,
        `_log_changed_figures`)."""
        held = _held_figures(rec)
        alone = self._without_release(rec, rows)
        eps_pick, revenue_pick, refused = self._picks(rec, rows)
        gave_way = (_zeros_gave_way(rec, eps_pick, revenue_pick)
                    or _zeros_complete_unfilled(rec, rows, eps_pick, revenue_pick))
        # A pair of zeros only the company's release keeps apart: FMP's answers alone would
        # settle the record into one. Had the release come after this response, the pair either
        # reads unfilled already and gives way in this fold, as `_zeros_complete_unfilled`'s
        # does, or is stored as a small name's report, which the release shows unfilled and the
        # next fold takes off whole (`_zeros_gave_way`) with nothing of this response kept.
        kept_apart = (not gave_way and alone is not None
                      and alone.fmp_eps == 0 and alone.fmp_revenue == 0)
        stored_then_off = kept_apart and not _fmp_zeros_unfilled(alone)
        if gave_way or kept_apart:
            # One line explains the zeros: a row of zeros this answer sent, refused beside the
            # release, is logged as refused below, whatever FMP alone would have made of it.
            if gave_way or not refused:
                logger.warning(
                    "[earnings-live] %s %s: revenue guard: FMP's row of zeros gave way%s (this "
                    "answer EPS %s, revenue %s; filing %s; consensus %s, largest stated %s)",
                    rec.symbol, rec.day.isoformat(),
                    ", its revenue of 0 kept off by the company's release" if kept_apart else "",
                    eps_pick and eps_pick[1], revenue_pick and revenue_pick[1],
                    rec.filing is not None, rec.revenue_estimate, rec.revenue_guard_estimate,
                )
            rec.fmp_eps = rec.fmp_revenue = None
        if (gave_way or kept_apart or refused) and not rec.unfilled_zeros_seen:
            if refused and not gave_way:
                _log_unfilled_zeros_refused(rec, held)
            rec.unfilled_zeros_seen = True
            # A zero an earlier answer sent alone is the same unfilled field, and so are this
            # response's own: it leaves, and the response is taken again without them, with the
            # memory on from the first row, so a repeat of it decides the same. Unless the pair
            # this response makes would have been stored: then the pair was all it gave, and its
            # rows count from the next fold on, as they would after a release that came later.
            _drop_lone_zeros(rec)
            if stored_then_off:
                eps_pick = revenue_pick = None
            else:
                eps_pick, revenue_pick, _ = self._picks(rec, rows)
        if _release_takes_zero_revenue_off(rec):
            logger.warning(
                "[earnings-live] %s %s: FMP revenue 0 taken off: the company's release reports "
                "%s, beside which FMP's zero is never kept (held EPS %s, consensus %s)",
                rec.symbol, rec.day.isoformat(), _release_revenue(rec), rec.fmp_eps,
                rec.revenue_estimate,
            )
            rec.fmp_revenue = None
            rec.fmp_revenue_alone = False
        rec.fmp_eps_alone = _alone_after(rec.fmp_eps, rec.fmp_eps_alone, eps_pick,
                                         beside_is_revenue=True)
        rec.fmp_revenue_alone = _alone_after(rec.fmp_revenue, rec.fmp_revenue_alone, revenue_pick,
                                             beside_is_revenue=False)
        if stored_then_off:
            # The consensus the stored pair's own rows brought it, which its leaving keeps.
            rec.eps_estimate, rec.revenue_estimate = alone.eps_estimate, alone.revenue_estimate
        else:
            rec.fmp_eps, rec.eps_estimate = _settled(
                rec.fmp_eps, rec.eps_estimate, eps_pick, rows, _eps_estimate)
            rec.fmp_revenue, rec.revenue_estimate = _settled(
                rec.fmp_revenue, rec.revenue_estimate, revenue_pick, rows, _revenue_estimate)
        rec.fmp_revenue_kept_off = (not rec.unfilled_zeros_seen and rec.fmp_revenue is None
                                    and alone is not None and alone.fmp_revenue == 0)
        rec.fmp_revenue_kept_off_estimate = (alone.revenue_estimate if rec.fmp_revenue_kept_off
                                             and alone is not None else None)
        if fetched:
            rec.fmp_fetched_mono = time.monotonic()
            rec.unlisted_since = None
            if rec.checked_at is None or now > rec.checked_at:
                rec.checked_at = now
        return eps_pick[0] if eps_pick is not None else None

    @classmethod
    def _without_release(cls, rec: _Record, rows: List[Dict[str, Any]]) -> Optional[_Record]:
        """The record as FMP's answers alone would leave it after this response, had the company's
        release never been held: a copy, folded the way `_fold_report` takes and settles figures,
        with nothing logged and `rec` untouched. None when the release cannot change what FMP
        keeps: it holds no revenue above zero, or the record already knows FMP sends this
        report's fields as zeros while it has not filled them (`unfilled_zeros_seen`). The release
        decides what FMP may keep in one place only, a revenue of 0 under a small consensus, which
        it refuses (`_storable_revenue`) or takes off (`_release_takes_zero_revenue_off`); the
        record notes that FMP sent one (`fmp_revenue_kept_off`), so the copy holds it, with the
        revenue consensus it would have held (`fmp_revenue_kept_off_estimate`) in place of the
        record's, which moved on without it.

        A row FMP alone refuses as its unfilled shape (`_storable_figures`) teaches the copy what
        it teaches the record: the copy turns `unfilled_zeros_seen` on, its zeros sent alone leave
        (`_drop_lone_zeros`) and the response is taken again, so zeros beside that row in the same
        answer pair nothing. The copy stops there, short of a pair giving way: a pair it settles
        into, unfilled or not, is `_fold_report`'s to read."""
        if rec.unfilled_zeros_seen or _release_revenue(rec) is None:
            return None
        kept_off = rec.fmp_revenue is None and rec.fmp_revenue_kept_off
        alone = replace(rec, filing=None, fmp_revenue=0.0 if kept_off else rec.fmp_revenue,
                        revenue_estimate=(rec.fmp_revenue_kept_off_estimate if kept_off
                                          else rec.revenue_estimate),
                        eps_refusal_logged=True, revenue_refusal_logged=True)
        eps_pick, revenue_pick, refused = cls._picks(alone, rows)
        if refused:
            alone.unfilled_zeros_seen = True
            _drop_lone_zeros(alone, log=False)
            eps_pick, revenue_pick, _ = cls._picks(alone, rows)
        alone.fmp_eps, alone.eps_estimate = _settled(
            alone.fmp_eps, alone.eps_estimate, eps_pick, rows, _eps_estimate)
        alone.fmp_revenue, alone.revenue_estimate = _settled(
            alone.fmp_revenue, alone.revenue_estimate, revenue_pick, rows, _revenue_estimate)
        return alone

    @staticmethod
    def _picks(rec: _Record, rows: List[Dict[str, Any]],
               ) -> Tuple[Optional[Tuple[Dict[str, Any], float]],
                          Optional[Tuple[Dict[str, Any], float]], bool]:
        """(EPS, revenue) this response's rows, weakest first, would give the record, each as
        (row, figure) or None: the strongest row's figure that may be stored. Then whether a row
        was refused as FMP's unfilled shape (`_storable_figures`), which `_fold_report` reads
        before any figure is taken. A refusal is logged once per record and metric."""
        eps_pick: Optional[Tuple[Dict[str, Any], float]] = None
        revenue_pick: Optional[Tuple[Dict[str, Any], float]] = None
        refused_unfilled = False
        held_eps, held_revenue = _held_figures(rec)
        for row in rows:
            reported_eps = finite(row.get("epsActual"))
            reported_revenue = finite(row.get("revenueActual"))
            eps, revenue = _storable_figures(reported_eps, reported_revenue, held_eps,
                                             held_revenue, rec.revenue_guard_estimate)
            if _unfilled_shape(reported_eps, reported_revenue) and eps is None:
                refused_unfilled = True
            if rec.unfilled_zeros_seen and _lone_zero(eps, reported_revenue,
                                                      beside_is_revenue=True):
                eps = None
                if not rec.eps_refusal_logged:
                    rec.eps_refusal_logged = True
                    _log_lone_zero(rec, "EPS", reported_eps, reported_revenue)
            if rec.unfilled_zeros_seen and _lone_zero(revenue, reported_eps,
                                                      beside_is_revenue=False):
                revenue = None
                if not rec.revenue_refusal_logged:
                    rec.revenue_refusal_logged = True
                    _log_lone_zero(rec, "revenue", reported_eps, reported_revenue)
            if revenue is not None:
                revenue_pick, held_revenue = (row, revenue), revenue
            elif reported_revenue is not None and not rec.revenue_refusal_logged:
                rec.revenue_refusal_logged = True
                logger.warning(
                    "[earnings-live] %s %s: FMP revenue %s refused (consensus %s, holding %s)",
                    rec.symbol, rec.day.isoformat(), reported_revenue,
                    rec.revenue_guard_estimate, held_revenue,
                )
            if eps is not None:
                eps_pick = (row, eps)
            elif reported_eps is not None and not rec.eps_refusal_logged:
                rec.eps_refusal_logged = True
                logger.warning(
                    "[earnings-live] %s %s: FMP EPS %s refused beside revenue %s (holding %s)",
                    rec.symbol, rec.day.isoformat(), reported_eps, reported_revenue, held_eps,
                )
            name = row.get("companyName")
            if isinstance(name, str) and name.strip():
                rec.company_name = name.strip()
        return eps_pick, revenue_pick, refused_unfilled

    def _note_landing(self, rec: _Record, now: datetime, *, via: str) -> None:
        """Note a record's first results, or that it has none yet. Results land from pending
        only on a record seen pending. A record with none also notes the report it reads as.
        EPS lands the same way on its own (EPS LANDS ON ITS OWN in the module docstring): a
        figure first seen without an EPS beside it leaves the EPS still to land. A held EPS
        ("checking") is a figure, not a blank, so it never marks the EPS seen pending.

        A watched report's landing is logged with what it holds, and so is a watched report first
        seen with a figure, which is no landing (`_log_landing`). `via` names what brought the
        figures: an own fetch, the memo, the company's release."""
        eps = eps_metric(rec)
        revenue = revenue_metric(rec)
        _log_guarded_revenue(rec, revenue)
        was_landed = _landed_in_process(rec)
        first_figure = eps_first = False
        if has_results(eps, revenue):
            if rec.landed_at is None:
                rec.landed_at = now
                rec.landed_from_pending = rec.seen_pending
                first_figure = True
        else:
            rec.seen_pending = True
            self._note_report_before(rec)
        if eps.actual is not None:
            if rec.eps_landed_at is None:
                rec.eps_landed_at = now
                rec.eps_landed_from_pending = rec.eps_seen_pending
                eps_first = True
        elif not eps.checking:
            rec.eps_seen_pending = True
        if (first_figure or eps_first) and rec.symbol in self._watched:
            if _landed_in_process(rec) and not was_landed:
                what = "landed"
            elif first_figure and not rec.landed_from_pending:
                what = "first_seen_with_figure"
            elif was_landed:
                what = "eps_after_landing"
            else:
                what = "eps_no_landing"
            _log_landing(rec, eps, revenue, via=via, what=what)

    def _note_report_before(self, rec: _Record) -> None:
        """Keep the same symbol's nearest record with results, on any calendar day back to the
        previous trading day (ONE REPORT, TWO DATES in the module docstring). A record gets here
        on every fold, so a report that lands after its leftover opened is still found, and the
        reference is what carries it past the day that record is pruned, so finding none changes
        nothing."""
        for back in range(1, (rec.day - previous_trading_day(rec.day)).days + 1):
            earlier = self._records.get((rec.symbol, rec.day - timedelta(days=back)))
            if earlier is None or not has_results(eps_metric(earlier), revenue_metric(earlier)):
                continue
            if earlier is not rec.report_before:
                rec.report_before = earlier
                logger.info("[earnings-live] %s %s: no figures of its own, reads as the %s report",
                            rec.symbol, rec.day.isoformat(), earlier.day.isoformat())
            return

    def absorb_filing(self, symbol: str, day: date, figures: FilingFigures,
                      now: datetime, *, born_pending: bool = True) -> None:
        """The company's own release for (symbol, day). The first verified one is kept.

        A release read late, after FMP completed the report (LATE READS in
        `earnings_filing_service`), lands on a record that already holds FMP's figures: it adds
        itself, its outlook and its link, and its landing is long taken. `born_pending` False says
        so for a record this call would have to create, so that one is never a landing either.

        A release accepted more than `_FILING_LANDING_GRACE` before the record was first seen
        was already out at first sight, whatever FMP's row still says. When it puts a figure on
        the record, `seen_pending` is cleared rather than the landing skipped, so `_note_landing`
        closes the landing for good: no later fold or FMP fill can reopen it, the end state of a
        row first seen reported. It closes the EPS landing for good too (`eps_landed_at`), after
        `_note_landing` so that its own EPS still logs its LANDING line: nobody was told of this
        release at its time, so FMP's EPS after it is no news. A release with no figure (an
        outlook alone, or the link a read that verified nothing keeps) changes neither flag, as
        `restore_filing` does not: FMP's first figure is still the first one seen, and lands (the
        2026-11-05 rule), and so does its first EPS, even one FMP holds as a slip while the
        release comes in (the fifth 2026-11-20 review: cleared here, that EPS never landed).
        """
        rec = self._records.get((symbol.upper(), day))
        if rec is None:
            rec = _Record(symbol=symbol.upper(), day=day, first_seen_at=now)
            self._records[(rec.symbol, day)] = rec
            # A record born from a filing the pending list asked for was certainly pending a
            # moment ago: that list holds only reports the loop saw without results. One the late
            # list asked for (`born_pending` False) was complete, so it is no landing.
            rec.seen_pending = born_pending
            rec.eps_seen_pending = born_pending
        if rec.filing is None:
            rec.filing = figures
        if rec.checked_at is None or now > rec.checked_at:
            rec.checked_at = now
        accepted, seen = figures.accepted_at, rec.first_seen_at
        out_at_first_sight = (accepted is not None and seen is not None
                              and et_now(seen) - et_now(accepted) > _FILING_LANDING_GRACE)
        if out_at_first_sight:
            if figures.has_figures:
                rec.seen_pending = False
                rec.eps_seen_pending = False
            logger.info(
                "[earnings-live] %s %s: filing accepted %s was already out at first sight (%s)",
                rec.symbol, day.isoformat(), iso_utc(accepted), iso_utc(seen),
            )
        self._note_landing(rec, now, via="filing")
        if out_at_first_sight and figures.has_figures and rec.eps_landed_at is None:
            # Closed here, not by the flag: a release with no EPS of its own leaves the EPS blank,
            # and `_note_landing` has just marked it pending again. A release with no figure at all
            # (an outlook, a link) closes neither landing: FMP's first figure is the first one seen.
            rec.eps_landed_at = now
            rec.eps_landed_from_pending = False

    def restore_filing(self, symbol: str, day: date, figures: FilingFigures, now: datetime,
                       *, checked_at: Optional[datetime] = None) -> None:
        """A filing an earlier process read for (symbol, day) comes back onto its record, a
        filing this process already holds staying (the first verified one is kept).

        A restored figure is never a landing, so the landing is closed here rather than left to
        `_note_landing`: a feed build may already have marked the record seen pending, and FMP's
        fill would then read as one. It is left open only for a row with no figure, an outlook
        alone: nothing was restored, and FMP's first figure really is the first. The EPS landing
        is closed the same way by a restored EPS, and only by one: a release whose EPS the
        verifier refused leaves FMP's EPS still to land, and the ledger's key keeps it from
        telling anyone twice. `checked_at` is when the figures reached their record, so the
        sheet's "updated" stays true.
        """
        key = (symbol.upper(), day)
        rec = self._records.get(key)
        if rec is None:
            rec = _Record(symbol=key[0], day=day, first_seen_at=now)
            self._records[key] = rec
        if rec.filing is None:
            rec.filing = figures
        if checked_at is not None and (rec.checked_at is None or checked_at > rec.checked_at):
            rec.checked_at = checked_at
        if figures.has_figures and rec.landed_at is None:
            rec.landed_at = now
            rec.landed_from_pending = False
        if (figures.eps_adjusted is not None or figures.eps_gaap is not None) \
                and rec.eps_landed_at is None:
            rec.eps_landed_at = now
            rec.eps_landed_from_pending = False

    async def restore_filings(self, now: datetime) -> None:
        """Take back what `earnings_filing_cache` holds for every day a record stays readable
        (`sheet_days`), once per process, in the first tick of either loop, before it decides
        anything (A RESTART in the module docstring). A record given back on a day past the live
        days puts that day on the loop's next round, as a sheet asking for it would. Never
        raises. A failed read tries again `_FAILURE_RETRY_SECONDS` later."""
        if self._filings_restored or not settings.EARNINGS_LIVE_FILINGS_ENABLED:
            return
        if time.monotonic() < self._restore_retry_at - _DUE_SLACK_SECONDS:
            return
        await self._run_once(("restore", et_now(now).date()),
                             lambda: self._restore_filings(now))

    async def _restore_filings(self, now: datetime) -> None:
        from app.services.earnings_filing_service import get_earnings_filing_watcher

        today = et_now(now).date()
        days = sheet_days(today)
        try:
            held = await _read_held_filings(days)
            watcher = get_earnings_filing_watcher()
            for filing in held:
                self.restore_filing(filing.symbol, filing.day, filing.figures, now,
                                    checked_at=filing.computed_at)
                watcher.restore(filing.symbol, filing.day, filing.figures)
                # The table holds no consensus and no FMP figure, and no cadence reads a day past
                # the live days: without one look, neither the sheet nor a held result push
                # waking on it would ever read FMP's answer. A live day is not taken: it has a
                # first look of its own.
                self.sheet_asked(filing.day, today)
        except Exception as e:
            self._restore_retry_at = time.monotonic() + _FAILURE_RETRY_SECONDS
            logger.warning(
                "[earnings-live] filing restore failed for %s to %s (%s: %s): the records go "
                "without what the table holds; next try in %.0fs", days[0].isoformat(),
                days[-1].isoformat(), type(e).__name__, e, _FAILURE_RETRY_SECONDS,
            )
            return
        self._filings_restored = True
        looks = sorted(d for d in {f.day for f in held}
                       if d in self._sheet_asked and d not in self._fetched)
        logger.info("[earnings-live] restored %d filing(s) for %s to %s (%s); FMP look due on: %s",
                    len(held), days[0].isoformat(), days[-1].isoformat(),
                    ", ".join(f"{f.symbol} {f.day.isoformat()}" for f in held[:20]),
                    ", ".join(d.isoformat() for d in looks) or "none")

    def attach_prior(self, symbol: str, day: date, figures: FilingFigures) -> Optional[datetime]:
        """The previous release's guide, read after this one (`EarningsFilingWatcher.
        _maybe_read_prior`), onto the record's filing of the SAME accession: only its two prior
        fields move, so a late read's dropped figures stay dropped. Answers the record's
        `checked_at` (the moment its figures came, which the table keeps as `computed_at`), or None
        when the record holds no such filing, which is then left alone."""
        rec = self._records.get((symbol.upper(), day))
        if rec is None or rec.filing is None or rec.filing.accession != figures.accession:
            return None
        rec.filing = replace(rec.filing, prior_guidance_rows=figures.prior_guidance_rows,
                             prior_accession=figures.prior_accession)
        return rec.checked_at or datetime.now(timezone.utc)

    async def keep_filing(self, symbol: str, day: date, at: datetime) -> None:
        """Write what the record holds for (symbol, day) to `earnings_filing_cache`: the record's
        filing, the first verified one, whatever the round just brought. Never raises."""
        rec = self._records.get((symbol.upper(), day))
        if rec is not None and rec.filing is not None:
            await _store_filing(filing_cache_row(rec.symbol, day, rec.filing, at))

    # ── reading ────────────────────────────────────────────────────

    def snapshot(self, symbol: str, day: date, now: datetime) -> Optional[LiveSnapshot]:
        """One report as every reader sees it, or None with no record. Where the record's own
        rules ask nothing, a report that still wants FMP's answer (`needs_fmp`) asks again in
        30 s while the loop has yet to load its day, or the day of the report it reads as
        (`awaits_first_load`): that load is on the loop's next round and brings the answer
        (THE SHEET'S POLL in the module docstring)."""
        rec = self._records.get((symbol.upper(), day))
        if rec is None:
            return None
        n = et_now(now)
        snap = snapshot_of(rec, n.date(), n)
        # Only a row showing figures of its own: one with none reads as the report before it from
        # its own next fold (`_note_landing`), and until then reads as its own, LIVE and asking
        # every 30 s. A read never notes that report itself: it would read a TRUE report, whose next
        # fold brings its own figures, as a stale earlier row with its poll ended, a sheet frozen
        # on the wrong figures (the ninth 2026-11-26 review).
        if (snap.status == STATUS_LIVE or snap.live_label) and snap.reads_as is None and (
                has_results(snap.eps, snap.revenue)) and (
                (rec.report_before is not None and _the_report_before(rec.report_before))
                or self._reported_shortly_before(rec.symbol, rec.day)):
            # FMP's leftover (ONE REPORT, TWO DATES): the report before it is in, so this row is no
            # report-day card (THE LIVE LABEL), whether it noted that report or was first seen
            # already filled (a restart, both rows in one answer). No LIVE label once it holds all
            # its figures, its poll then ending with no midnight ask. While they still fill (some
            # in, the rest to come or held), no `live` status either, which the badge, "is
            # reporting" and the Tracking round's asks read too; its poll stays, so an open sheet
            # still takes the rest as they come, and a true report a restart reads as a leftover
            # (`_the_report_before`'s residual) still updates. Its figures stay its own.
            if snap.status == STATUS_LIVE:
                snap = replace(snap, status=STATUS_REPORTED, live_label=False)
            else:
                snap = replace(snap, live_label=False, poll_seconds=sheet_poll_seconds(
                    snap.status, snap.preliminary, rec.day, n, labelled=False))
        if (snap.reads_as is not None and rec.day == n.date() and snap.poll_seconds is None
                and not has_results(eps_metric(rec), revenue_metric(rec))
                and fmp_window_open(rec.day, n)):
            # A row dated today with no figures of its own, reading as an earlier report, keeps
            # asking while the loop reads its day: when it is the true report beside a stale
            # earlier row FMP filled first, its own figures then reach an open sheet as they land
            # (one that stopped asking stayed on the stale row's figures until reopened, the tenth
            # 2026-11-26 review). A real leftover's open sheet costs memo reads. From 22:00 ET
            # nothing is read for it, so nothing asks.
            snap = replace(snap, poll_seconds=EARNINGS_LIVE_POLL_SECONDS)
        if snap.poll_seconds is None and needs_fmp(snap.eps, snap.revenue) and any(
                self.awaits_first_load(d, n.date())
                for d in (day, snap.reads_as) if d is not None):
            snap = replace(snap, poll_seconds=EARNINGS_LIVE_POLL_SECONDS)
        return snap

    def recent_snapshots(self, symbols: Collection[str], now: datetime) -> List[LiveSnapshot]:
        """The cards from before today worth showing (`recent_card_visible`), ONE per symbol
        (`newest_report`). iOS ids a card by ticker and date, so a Friday and a Saturday report
        would otherwise be two cards."""
        n = et_now(now)
        earlier = live_days(n.date())[:-1]
        out = []
        for symbol in sorted({s.upper() for s in symbols}):
            held = (self.snapshot(symbol, day, n) for day in earlier)
            card = newest_report(s for s in held if s is not None
                                 and recent_card_visible(s.status, s.day, n))
            if card is not None:
                out.append(card)
        return out

    def landed_snapshots(self, now: datetime) -> List[LiveSnapshot]:
        """Every record of the live days whose results were SEEN landing in this process, as of
        now, the whole market's: the tick narrows them to the watched list before the sender.
        The push sender keeps its own once-per-key bookkeeping, over the same days.

        A record already reported when first seen (a restart, a first fetch after the fact)
        is not a landing — the same rule as `earnings_window_service._absorb` — so a deploy
        never re-announces a morning's results in the afternoon. The same goes for a filing
        accepted more than `_FILING_LANDING_GRACE` before the record was first seen, even
        though FMP's row still reads pending (`absorb_filing`), and for a filing an earlier
        process read (`restore_filing`). A report whose only figure has since been taken off
        waits for one to show: a push must have something to report. A report first seen with
        a figure but no EPS lands when its EPS shows (EPS LANDS ON ITS OWN).
        """
        n = et_now(now)
        today = n.date()
        days = set(live_days(today))
        landed = (
            snapshot_of(rec, today, n)
            for rec in self._records.values()
            if rec.day in days and _landed_in_process(rec)
        )
        return [snap for snap in landed if has_results(snap.eps, snap.revenue)]

    def pending_symbols(self, day: date, symbols: Iterable[str]) -> List[str]:
        """The given symbols (order kept) with a record on `day` whose results are incomplete,
        or whose revenue is a zero its filing could still take off (`_zero_awaits_filing`). This
        is the SEC watch's first list: a filing ends that watch, and a report FMP completes first
        moves to the second (`late_filing_symbols`). FMP's fetch reads the wider `_fmp_wanted`."""
        out = []
        for symbol in symbols:
            rec = self._records.get((symbol.upper(), day))
            if rec is None:
                continue
            revenue = revenue_metric(rec)
            if not is_complete(eps_metric(rec), revenue) or _zero_awaits_filing(rec, revenue):
                out.append(symbol.upper())
        return out

    def late_filing_symbols(self, day: date, symbols: Iterable[str]) -> List[str]:
        """The SEC watch's second list (LATE READS in `earnings_filing_service`, owner 2026-11-20:
        "Yes, read it once"): the given symbols, order kept, whose record on `day` FMP completed
        with no release read yet. The release is still read once, for its outlook and its link,
        the only things FMP never has. A record whose zero revenue waits on its filing stays on the
        first list. A symbol whose report is in on any day back to the trading day before is left
        out: a complete row the day after one is FMP's leftover (ONE REPORT, TWO DATES), whose
        8-K was accepted the evening before and never matches this date. Not when that earlier row
        landed outside its own result window, though: then it is the stale one, and this row the
        report (`_the_report_before`), as the push has it. Nothing on a day EDGAR
        is shut while the market trades (Columbus Day, Veterans Day, the Friday before a Saturday
        holiday): EDGAR keeps the federal calendar, so every read would come back empty until
        22:00 ET, and the release it files the next business day is never read late. A record it
        names that no read reached on its day is read the next morning (`catch_up_filing_keys`)."""
        from app.services.trillion_club.rules import is_federal_business_day

        if not is_federal_business_day(day):
            return []
        out = []
        for symbol in symbols:
            key = symbol.upper()
            rec = self._records.get((key, day))
            if rec is None or rec.filing is not None:
                continue
            revenue = revenue_metric(rec)
            if not is_complete(eps_metric(rec), revenue) or _zero_awaits_filing(rec, revenue):
                continue
            if self._reported_shortly_before(key, day):
                continue
            out.append(key)
        return out

    def catch_up_filing_keys(self, today: date, symbols: Iterable[str]) -> List[Tuple[str, date]]:
        """The SEC watch's third list (CATCH-UP READS in `earnings_filing_service`, owner
        2026-12-07: "Next morning (Recommended)"): `(symbol, day)` for each earlier live day,
        oldest first, symbols in the given order, whose report FMP completed with no release read
        that day — `late_filing_symbols(day, …)`, so on a federal business day, complete, not a
        zero waiting on its filing, not FMP's leftover of a report before it. TOL, added to a
        watchlist at 22:29 ET on its report day, after EDGAR's day had closed, was never read.
        A row beside which a LATER row is the report (a stale Friday row FMP filled on Monday) is
        named too: the read keeps only what was accepted on `day` itself (`accepted_on_day`), so it
        finds that day's release or nothing, missed, never misread, at three submissions reads at
        most; leaving it out lost a true Friday report FMP filled only after the weekend (the
        2026-12-07 review). Nothing before this process has taken back what the table holds
        (`restore_filings`): a release already read must not be read again only because the table
        was not yet consulted."""
        if not self._filings_restored:
            return []
        wanted = list(dict.fromkeys(s.upper() for s in symbols))
        out: List[Tuple[str, date]] = []
        for day in live_days(today):
            if day >= today:
                continue
            out.extend((symbol, day) for symbol in self.late_filing_symbols(day, wanted))
        return out

    def _reported_shortly_before(self, symbol: str, day: date) -> bool:
        """Does `symbol` hold a report on any calendar day back to the trading day before `day`
        (`_note_report_before`'s walk) that stands as the report before (`_the_report_before`)?
        The LIVE label and the late list ask it, so the two agree about which of two dated rows is
        the report, and with the push in the orderings `_the_report_before` covers."""
        for back in range(1, (day - previous_trading_day(day)).days + 1):
            earlier = self._records.get((symbol, day - timedelta(days=back)))
            if earlier is not None and _the_report_before(earlier):
                return True
        return False

    def reads_late(self, symbol: str, day: date) -> bool:
        """Is `symbol`'s record on `day` one FMP has completed (no longer on `pending_symbols`),
        so a release read for it now is a late one, whichever list asked for it? The SEC round runs
        beside the FMP loop, so a report can be completed, and pushed, while its release is read
        (`earnings_filing_tick`)."""
        return ((symbol.upper(), day) in self._records
                and not self.pending_symbols(day, [symbol]))

    def fetched_at(self, day: date) -> Optional[float]:
        """When this module's own fetch last answered for `day`, on the monotonic clock the
        Tracking memo stamps its days with, or None when none has."""
        return self._fetched.get(day)

    def awaits_first_load(self, day: date, today: date) -> bool:
        """Is `day` a live day before `today`, or a day a sheet asked for (`sheet_asked`), this
        module has not read yet? Those are the days `due_days` takes on its first look, whatever
        is watched, so a reader told to wait for one is told the truth. A load ends the wait
        unless it lists nothing on a trading day, and that holds it for
        `EARNINGS_LIVE_BLANK_LOAD_WAIT_SECONDS` at most. No other day qualifies: today and later
        are the memo's to read, and an older day is never loaded, so a sheet waiting on one
        would poll for ever."""
        return ((day in live_days(today)[:-1] or day in self._sheet_asked)
                and day not in self._fetched)

    def sheet_asked(self, day: date, today: date) -> None:
        """A sheet opened `day`. Nothing loads a day past the live days by itself, so one this
        process never read (a restart inside the night a push was held through) goes on the
        loop's next round. A first look only, and one a day at most: a day rolling out of the
        live days keeps its `_fetched`, and `sheet_days` bounds the rest."""
        if (day in sheet_days(today) and day not in live_days(today)
                and day not in self._fetched):
            self._sheet_asked.add(day)

    def read_before_look(self, symbol: str, day: date, at: datetime) -> None:
        """A held push about the (symbol, day) report looks at it again at `at`, the instant the
        dispatcher holds its row to (`earnings_live_sender.copy_at_wake`). The loop reads that day
        on a tick in the `_look_read_lead_seconds` before the look, unless a read already falls
        there, so the look reads FMP's answer of that moment: the day's own cadence can be 2 h on
        a closed day, and a recovery inside the hold would otherwise reach the record after the
        last look. The hold's own instant, never this call's moment: the flush reads its clock
        once per hand-out, and a row reached late in a long one would book its read after its
        look. So the rows of one hand-out look at one instant and share one read (`_looks_due`).
        A look whose report no longer wants FMP by then costs nothing. Pure bookkeeping, so the
        flush may call it on the event loop."""
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        self._looks.setdefault((symbol.upper(), day), set()).add(at)

    def _looks_due(self, now: datetime) -> List[date]:
        """The days a held push's next look waits on whose read is due on the tick at `now`, oldest
        first: the look is inside `_look_read_lead_seconds` (its window), its own report still
        wants FMP (`needs_fmp`), whatever else on its day waits, and no read of its day answers it
        yet. A read answers every look whose window opens before the tick after it, so looks less
        than a tick apart share one. A look that has passed, one a read answers, and one whose
        report has answered or gone, are forgotten. The looks are instants on the dispatcher's
        clock, put on this module's monotonic one through this tick's own `now`."""
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        mono = time.monotonic()
        lead = _look_read_lead_seconds() + _DUE_SLACK_SECONDS
        tick = settings.EARNINGS_LIVE_INTERVAL_SECONDS
        due: Set[date] = set()
        for key in list(self._looks):
            looks = self._looks[key]
            last = self._fetched.get(key[1])
            for look in sorted(looks):
                ahead = (look - now).total_seconds()
                opens = mono + ahead - lead
                if ahead <= 0 or (last is not None and last >= opens - tick):
                    looks.discard(look)
                elif mono >= opens:
                    rec = self._records.get(key)
                    if rec is not None and needs_fmp(eps_metric(rec), revenue_metric(rec)):
                        due.add(key[1])
                        break
                    looks.discard(look)
            if not looks:
                del self._looks[key]
        return sorted(due)

    # ── refresh (the live loop only) ───────────────────────────────

    def _waiting(self, day: date, symbols: Collection[str]) -> Iterable[str]:
        """The watched reports on `day` that still want FMP's answer (`needs_fmp`), by symbol,
        in the order watched, one at a time."""
        for symbol in symbols:
            rec = self._records.get((symbol.upper(), day))
            if rec is not None and needs_fmp(eps_metric(rec), revenue_metric(rec)):
                yield rec.symbol

    def _fmp_wanted(self, day: date, symbols: Collection[str]) -> bool:
        """Does a watched report on `day` still want FMP's answer (`needs_fmp`)?"""
        return any(True for _ in self._waiting(day, symbols))

    def ended_since(self, day: date, stored_at: Optional[float],
                    symbols: Collection[str]) -> bool:
        """Have own fetches ended a watched report on `day` (one of `symbols`) since the memo
        stored its rows of that day at `stored_at` (A REPORT FMP MOVES in the module docstring)?
        Those rows still list it, and open its record again at every fold until a round no
        longer lists it. Only a watched one: the tick folds the watched alone and a feed build
        its user's watchlist, so another company's comes back only on a sheet someone opens,
        whose own read of the memo pays for the round. A company nobody watches costs nothing
        (the owner, 2026-11-11)."""
        ended = self._ended_at.get(day)
        if not ended or stored_at is None:
            return False
        return any(ended.get(symbol.upper(), stored_at) > stored_at for symbol in symbols)

    def ended_after_a_figure(self, symbol: str, day: date) -> bool:
        """Did an own fetch end this report's record (A REPORT FMP MOVES) after it had held a
        figure in this process? An end takes only a record holding no raw figure, so that figure
        was taken off first (an FMP zero, GUARDS). A held push's wake reads it where the record is
        gone, or came back with no figure of its own, so the zero the row states is not buzzed
        (`earnings_live_sender.copy_at_wake`). Kept for the `sheet_days`, like every record."""
        return (symbol.upper(), day) in self._ended_after_a_figure

    def _release_windows(self, symbol: str, day: date) -> frozenset:
        """The windows `symbol`'s company releases in (`EarningsFilingWatcher.release_windows`).
        Both when the answer names neither or cannot be read: a cadence must never go slower than
        what is known allows, and an error there must not stop FMP's reads. The cadence asks on
        every tick, so a failed read is logged once per report."""
        from app.services.earnings_filing_service import get_earnings_filing_watcher

        try:
            named = frozenset(get_earnings_filing_watcher().release_windows(symbol)) & _BOTH_WINDOWS
        except Exception as e:
            if (symbol, day) not in self._windows_unreadable:
                self._windows_unreadable.add((symbol, day))
                logger.warning("[earnings-live] %s %s: release windows unreadable (%s: %s), both "
                               "count", symbol, day.isoformat(), type(e).__name__, e,
                               exc_info=True)
            return _BOTH_WINDOWS
        return named or _BOTH_WINDOWS

    def _fmp_cadence(self, day: date, n: datetime, symbols: Collection[str]) -> Optional[int]:
        """How often the loop asks FMP about `day` at `n` (ET), in seconds, or None when the
        report-day pace asks nothing: outside `fmp_window_open`, or with no watched report on the
        day still wanting FMP. 3 min inside a release window one of those reports counts, 15 min
        otherwise (THE REPORT-DAY PACE in the module docstring). On its own day a report counts
        its company's windows, and on the next trading day the morning one alone, whatever its
        own: its release is behind it, and the morning is when FMP fills overnight results."""
        if not fmp_window_open(day, n) or not self._fmp_wanted(day, symbols):
            return None
        window = release_window_at(n)
        if day < n.date():
            counted = window == RELEASE_WINDOW_MORNING
        else:
            counted = window is not None and any(
                window in self._release_windows(symbol, day)
                for symbol in self._waiting(day, symbols))
        return (EARNINGS_LIVE_WINDOW_TTL_SECONDS if counted
                else EARNINGS_LIVE_OUTSIDE_WINDOW_TTL_SECONDS)

    def due_days(self, now: datetime, symbols: Collection[str]) -> List[date]:
        """The days this round must fetch, oldest first (see THE MEMO in the docstring)."""
        n = et_now(now)
        *earlier, today = live_days(n.date())
        mono = time.monotonic()
        cold_ttl = (EARNINGS_LIVE_COLD_TTL_SECONDS if is_trading_day(today)
                    else EARNINGS_LIVE_CLOSED_DAY_TTL_SECONDS) - _DUE_SLACK_SECONDS
        due = sorted(day for day in self._sheet_asked if day not in self._fetched)
        for day in earlier:
            last = self._fetched.get(day)
            if last is None:
                due.append(day)
                continue
            cadence = self._fmp_cadence(day, n, symbols)
            if cadence is not None:
                if mono - last >= cadence - _DUE_SLACK_SECONDS:
                    due.append(day)
            elif ((day in self._blank_since
                   or (not asked_in_report_hours(day, today) and self._fmp_wanted(day, symbols)))
                  and mono - last >= cold_ttl):
                # Off the report-day pace a late FMP fill is still worth picking up, slowly, and
                # once FMP has confirmed that day's watched reports nothing is left to ask. A day
                # FMP has only answered blank holds no record to want anything, and is asked too.
                # The previous trading day's reports are not: before 06:00 they wait for that
                # morning's read, and after 22:00 their day is over.
                due.append(day)
        cadence = self._fmp_cadence(today, n, symbols)
        if cadence is not None:
            last = self._fetched.get(today)
            if last is None or mono - last >= cadence - _DUE_SLACK_SECONDS:
                due.append(today)
        return due

    def _prune(self, now: datetime) -> None:
        """Forget every day outside `sheet_days`, the window a record stays readable in."""
        days = set(sheet_days(et_now(now).date()))
        for by_report in (self._records, self._looks):
            for key in [k for k in by_report if k[1] not in days]:
                by_report.pop(key, None)
        for held in (self._fetched, self._blank_since, self._ended_at):
            for day in [d for d in held if d not in days]:
                held.pop(day, None)
        self._ended_after_a_figure = {
            key for key in self._ended_after_a_figure if key[1] in days}
        self._sheet_asked &= days
        self._windows_unreadable = {key for key in self._windows_unreadable if key[1] in days}

    async def refresh(self, now: datetime, *, fmp: Any, symbols: Collection[str]) -> None:
        """Prune, then fetch the due days and fold them in, with any day a held push's next
        look waits on (`read_before_look`). The prune comes before every early return: the days
        roll with nothing due and during a failure wait too. Never raises (a failure keeps the
        records of the live days)."""
        self._prune(now)
        if time.monotonic() < self._failed_until - _DUE_SLACK_SECONDS:
            return
        days = self.due_days(now, symbols)
        looked = [day for day in self._looks_due(now) if day not in days]
        if looked:
            logger.info("[earnings-live] reading %s before a held push looks again",
                        ", ".join(day.isoformat() for day in looked))
            days = sorted(days + looked)
        if not days:
            return
        await self._run_once(("refresh", days[-1]), lambda: self._fetch(now, fmp, days))

    async def _fetch(self, now: datetime, fmp: Any, days: List[date]) -> None:
        getter = getattr(fmp, "get_earnings_calendar", None)
        if getter is None:
            return

        async def _one_day(*, from_date: str, to_date: str) -> Any:
            rows = await getter(from_date=from_date, to_date=to_date)
            if getattr(rows, "fetch_failed", False):
                # An `EmptyAfterFailure` is an outage, not a day nobody reports on.
                raise RuntimeError(f"earnings calendar for {from_date} came back empty after "
                                   f"a failed fetch")
            return rows

        try:
            fetched = await asyncio.wait_for(fetch_calendar_days(_one_day, days),
                                             timeout=_FETCH_DEADLINE_SECONDS)
        except Exception as e:
            self._failed_until = time.monotonic() + _FAILURE_RETRY_SECONDS
            logger.warning(
                "[earnings-live] calendar refresh of %s failed (%s: %s) — keeping the records; "
                "next try in %.0fs",
                ", ".join(d.isoformat() for d in days), type(e).__name__, e,
                _FAILURE_RETRY_SECONDS,
            )
            return
        mono = time.monotonic()
        self.fetches += len(days)
        today = et_now(now).date()
        for day, rows in fetched.items():
            if rows:
                self._blank_since.pop(day, None)
            elif self._blank_load_says_nothing(day, today, mono):
                continue
            self._fetched[day] = mono
            # Whole market on purpose: the next-morning card and the sheet read these records.
            self.observe_rows(day, rows, now, fetched=True)
            self._end_unlisted(day, rows)

    def _blank_load_says_nothing(self, day: date, today: date, mono: float) -> bool:
        """An own fetch listed nothing on `day`. Is that still no answer (THE MEMO in the module
        docstring)? Only for a first look at a trading day before today, for a while. A day
        already read has its cadence, and today's blank is no first look: the memo reads today."""
        if day >= today or day in self._fetched or not is_trading_day(day):
            return False
        waited = mono - self._blank_since.setdefault(day, mono)
        if waited >= EARNINGS_LIVE_BLANK_LOAD_WAIT_SECONDS - _DUE_SLACK_SECONDS:
            logger.warning(
                "[earnings-live] %s: FMP still lists nothing on this trading day after %.0f s, "
                "so it counts as read and the slow cadence asks from here", day.isoformat(), waited,
            )
            return False
        logger.warning(
            "[earnings-live] %s: FMP's first answer for this trading day came back blank, %.0f s "
            "so far: not a read, asking again next tick", day.isoformat(), waited,
        )
        return True

    def _end_unlisted(self, day: date, rows: List[Dict[str, Any]]) -> None:
        """Note the reports on `day` that an own fetch's `rows` leave out and that hold no raw
        figure from either source, and forget those left out since at least
        `EARNINGS_LIVE_UNLISTED_END_SECONDS` ago (A REPORT FMP MOVES in the module docstring).
        One fetch only starts that clock: the record it keeps is what keeps the day asked and
        remembers the report was seen pending. The fold before this one stopped the clock of
        every report these rows list. Each end is stamped under its day and symbol, the latest
        one kept, for the tick to ask the memo again when the report is watched
        (`ended_since`)."""
        listed = {symbol for symbol in map(_row_symbol, rows) if symbol}
        if not listed or len(rows) >= _TRUNCATION_ROWS:
            return
        mono = time.monotonic()
        hold = EARNINGS_LIVE_UNLISTED_END_SECONDS - _DUE_SLACK_SECONDS
        left_out: List[str] = []
        ended: List[str] = []
        for (symbol, rec_day), rec in self._records.items():
            if (rec_day != day or symbol in listed or rec.fmp_eps is not None
                    or rec.fmp_revenue is not None or rec.filing is not None):
                continue
            if rec.unlisted_since is None:
                rec.unlisted_since = mono
                left_out.append(symbol)
            elif mono - rec.unlisted_since >= hold:
                ended.append(symbol)
        for symbol in ended:
            if self._records.pop((symbol, day)).landed_at is not None:
                # It holds no raw figure, so the one it held was taken off: a held push's wake
                # must still know that once the record is gone (`ended_after_a_figure`).
                self._ended_after_a_figure.add((symbol, day))
            self._ended_at.setdefault(day, {})[symbol] = mono
        if left_out:
            logger.info(
                "[earnings-live] %s: FMP's answer left out %d report(s) with no figure, asking "
                "again before ending them (%s)", day.isoformat(), len(left_out),
                ", ".join(sorted(left_out)[:20]),
            )
        if ended:
            logger.info(
                "[earnings-live] %s: FMP's answers no longer list %d report(s) with no figure, "
                "ended (%s)", day.isoformat(), len(ended), ", ".join(sorted(ended)[:20]),
            )

    async def _run_once(self, key: Tuple[str, date],
                        factory: Callable[[], Awaitable[None]]) -> None:
        """Leader/joiner dedup — `earnings_window_service._run_once`'s shape."""
        inflight = self._inflight.get(key)
        if inflight is not None:
            try:
                await asyncio.shield(inflight)
            except asyncio.CancelledError:
                if inflight.cancelled():
                    return
                raise
            return
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._inflight[key] = fut
        try:
            await factory()
            if not fut.done():
                fut.set_result(None)
        except Exception as e:
            logger.warning("[earnings-live] round %s raised (%s: %s)", key[0],
                           type(e).__name__, e)
            if not fut.done():
                fut.set_result(None)
        except BaseException:
            # Cancellation must still resolve the future or every joiner hangs.
            if not fut.done():
                fut.cancel()
            raise
        finally:
            self._inflight.pop(key, None)

    # ── history extras (the sheet) ─────────────────────────────────

    async def history_extras(self, symbol: str, report_day: date,
                             *, loader: Optional[Callable[[str], Awaitable[Any]]] = None,
                             ) -> Optional[HistoryExtras]:
        """Last 4 quarters + the year-ago quarter, once per (symbol, report date) for 6 h.

        From `earnings_service.get_earnings` — the Financials tab's own quarters. On report
        day that build is NOT served from its Supabase tier (it is stale once today reaches
        the next earnings date), so it is computed here once, never per sheet poll. A failure
        or a degraded build is kept for 5 min only.
        """
        key = (symbol.upper(), report_day)
        held = self._extras.get(key)
        if held is not None and time.monotonic() < held[0]:
            return held[1]
        if loader is None:
            from app.services.earnings_service import get_earnings_service

            loader = get_earnings_service().get_earnings
        extras: Optional[HistoryExtras] = None
        ttl = _EXTRAS_FAILURE_TTL_SECONDS
        # SHIELDED: `get_earnings` is a shared in-flight build (the Financials tab joins the
        # same one). Timing out here must not cancel it for everyone else — it finishes in the
        # background and fills its own cache, which the next request (in 20 s) then reads.
        task = asyncio.ensure_future(loader(key[0]))
        on_late_end = partial(_consume_result, key)
        try:
            response = await asyncio.wait_for(asyncio.shield(task),
                                              timeout=_EXTRAS_DEADLINE_SECONDS)
            extras = history_extras_from(response, report_day)
            if not list(getattr(response, "degraded", None) or []):
                ttl = _EXTRAS_TTL_SECONDS
        except asyncio.CancelledError:
            # The sheet went away, not the build, and only `_consume_result` is left to read it.
            task.add_done_callback(on_late_end)
            raise
        except asyncio.TimeoutError:
            task.add_done_callback(on_late_end)
            ttl = _EXTRAS_SLOW_RETRY_SECONDS
            logger.warning("[earnings-live] history for %s %s still building after %.0fs — "
                           "served without it", key[0], report_day.isoformat(),
                           _EXTRAS_DEADLINE_SECONDS)
        except Exception as e:
            logger.warning("[earnings-live] history for %s %s unavailable (%s: %s) — served "
                           "without it", key[0], report_day.isoformat(), type(e).__name__, e)
        if len(self._extras) >= _EXTRAS_MAX:
            self._extras.clear()
        self._extras[key] = (time.monotonic() + ttl, extras)
        return extras


def _consume_result(key: Tuple[str, date], task: "asyncio.Future") -> None:
    """Retrieve a history build's outcome once its caller has stopped waiting, so a failure is
    logged with its report instead of as "Task exception was never retrieved"."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("[earnings-live] background history build for %s %s failed (%s: %s)",
                       key[0], key[1].isoformat(), type(exc).__name__, exc)


_service: Optional[EarningsLiveService] = None


def get_earnings_live_service() -> EarningsLiveService:
    global _service
    if _service is None:
        _service = EarningsLiveService()
    return _service


# ── Payload for the sheet (`GET /tracking/earnings/{ticker}/live`) ──


def live_payload(
    symbol: str,
    report_day: date,
    snap: Optional[LiveSnapshot],
    *,
    company_name: Optional[str],
    eps_estimate: Optional[float],
    revenue_estimate: Optional[float],
    extras: Optional[HistoryExtras],
    today: date,
    found: bool = True,
    recheck: bool = False,
) -> Dict[str, Any]:
    """The `EarningsLiveResponse` fields. A report with no record yet (a future date, or the
    loop has not seen it) still carries its consensus and its status. `found` False answers
    `none`, unless `recheck` says this read could not tell: then it reads as a report not in
    yet and the sheet asks again (THE SHEET'S POLL in the module docstring). A record has its
    own status and poll, so `recheck` has no say over one. The year-ago block goes only with a
    figure to draw: its revenue, or its EPS where that is on today's basis (never a GAAP figure
    beside an adjusted one, the owner's rule in `history_extras_from`)."""
    if snap is None:
        eps = LiveMetric(eps_estimate)
        revenue = LiveMetric(revenue_estimate)
        status = STATUS_UPCOMING if report_day >= today else STATUS_AWAITING
        if found is False and not recheck:
            status = STATUS_NONE
        preliminary, checked_at, filing = False, None, None
        poll_seconds = EARNINGS_LIVE_POLL_SECONDS if recheck else None
        label = False
    else:
        eps, revenue, status = snap.eps, snap.revenue, snap.status
        preliminary, checked_at, filing = snap.preliminary, snap.checked_at, snap.filing
        poll_seconds = snap.poll_seconds
        company_name = snap.company_name or company_name
        label = snap.live_label

    def _metric(m: LiveMetric) -> Dict[str, Any]:
        return {
            "estimate": m.estimate, "actual": m.actual, "surprise_pct": m.surprise_pct,
            "source": m.source, "basis": m.basis, "checking": m.checking,
        }

    year_ago = None
    last_quarters: List[Dict[str, Any]] = []
    if extras is not None:
        last_quarters = [
            {"quarter": q.quarter, "result": q.result, "surprise_pct": q.surprise_pct}
            for q in extras.last_quarters
        ]
        comparable = extras.year_ago_eps_comparable and eps.basis in (None, BASIS_ADJUSTED)
        year_ago_eps = extras.year_ago_eps if comparable else None
        # The sheet draws this block's heading whenever it is sent and each line only with its
        # figure, so a block left with no figure, a label alone, is not sent.
        if extras.year_ago_revenue is not None or year_ago_eps is not None:
            year_ago = {
                "quarter": extras.year_ago_quarter,
                "revenue": extras.year_ago_revenue,
                "eps": year_ago_eps,
                "revenue_growth_pct": yoy_growth_pct(revenue.actual, extras.year_ago_revenue),
                "eps_growth_pct": yoy_growth_pct(eps.actual, year_ago_eps),
            }
    filing_payload = None
    guidance = None
    outlook = None
    no_outlook = False
    if filing is not None:
        filing_payload = {"url": filing.url, "accepted_at": iso_utc(filing.accepted_at)}
        guidance = filing.guidance
        # Off (`EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED=false`; on by default) = the sentence
        # alone, as before the table (plan C, migration 217).
        if settings.EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED:
            outlook = outlook_payload(symbol, report_day, filing, extras, eps=eps,
                                      revenue=revenue)
        # The release was read and the sheet has no outlook of it to show, no sentence and no row
        # (owner 2026-12-07: "A short note (Recommended)"): the sheet says so. Not while a held row
        # the table could not draw may still be drawn: an unbanded row waits for the record's
        # actual on its own basis (`outlook_payload`, `no_actual`), so only once the record's
        # figures are final (`_figures_final`) is a row still undrawn one that never will be (a
        # GAAP guide beside FMP's adjusted EPS, a guide the confirmed figure puts out of band).
        # The table switched off: any row held is an outlook, and the note never says otherwise.
        # Residuals: a row restored from a table without migration 217's columns (applied
        # 2026-12-03) has lost its rows, and reads as a release with none; so does a release whose
        # text was never read (SEC refused the exhibit, the verifier raised: `_link_only`), which
        # FilingFigures cannot tell from a read with nothing verified. "We could confirm" in the
        # note keeps both true.
        if settings.EARNINGS_LIVE_OUTLOOK_TABLE_ENABLED:
            waiting = bool(filing.guidance_rows) and not _figures_final(eps, revenue, preliminary)
            no_outlook = not guidance and outlook is None and not waiting
        else:
            no_outlook = not guidance and not filing.guidance_rows
    return {
        "ticker": symbol.upper(),
        "company_name": company_name,
        "report_date": report_day.isoformat(),
        "status": status,
        "checked_at": iso_utc(checked_at),
        "preliminary": bool(preliminary),
        "eps": _metric(eps),
        "revenue": _metric(revenue),
        "filing": filing_payload,
        "guidance": guidance,
        "outlook": outlook,
        "no_outlook": no_outlook,
        "year_ago": year_ago,
        "last_quarters": last_quarters,
        "poll_seconds": poll_seconds,
        "live_label": label,
    }


def _figures_final(eps: LiveMetric, revenue: LiveMetric, preliminary: bool) -> bool:
    """PURE. Are the figures a sheet shows the ones it will keep: FMP's (not the release's own,
    `preliminary`), and complete (`is_complete`, which counts a figure a guard holds as not in)?
    Then a guide row the Outlook table could not measure against them never will be
    (`live_payload`'s "no outlook" flag)."""
    return not preliminary and is_complete(eps, revenue)


# ── The Outlook table (plan C2/C3, owner 2026-12-03) ────────────────

#: Labels when the report's quarter cannot be named.
_OUTLOOK_FALLBACK_LABELS: Mapping[Tuple[str, str], str] = {
    ("revenue", GUIDE_PERIOD_NEXT_QUARTER): "Next quarter revenue",
    ("revenue", GUIDE_PERIOD_FULL_YEAR): "Full-year revenue",
    ("eps", GUIDE_PERIOD_NEXT_QUARTER): "Next quarter EPS",
    ("eps", GUIDE_PERIOD_FULL_YEAR): "Full-year EPS",
}
_QUARTER_LABEL_RE = re.compile(r"Q([1-4]) '(\d\d)")
#: (symbol, day, metric, period, reason) already warned about: the sheet asks every 30 s.
_OUTLOOK_DROPS_LOGGED: Set[Tuple[str, str, str, str, str]] = set()


def outlook_periods(year_ago_quarter: Optional[str],
                    fiscal_quarter: Optional[int]) -> Optional[Tuple[str, str]]:
    """PURE. ("Q4 '27", "FY '27") for the quarter after this report and the fiscal year its
    full-year guide is for, from the year-ago quarter's label the sheet already shows (the
    Financials tab's own, "Q3 '26": this report is "Q3 '27"). A fiscal Q4 report guides the NEXT
    year ("Q1 '28", "FY '28"). None when that label is not of that shape, or names another quarter
    than the release's own `fiscal_quarter`."""
    if not isinstance(year_ago_quarter, str):
        return None
    m = _QUARTER_LABEL_RE.fullmatch(year_ago_quarter.strip())
    if m is None:
        return None
    quarter, year = int(m.group(1)), (int(m.group(2)) + 1) % 100
    if fiscal_quarter is not None and fiscal_quarter != quarter:
        return None
    if quarter == 4:
        nxt = (year + 1) % 100
        return f"Q1 '{nxt:02d}", f"FY '{nxt:02d}"
    return f"Q{quarter + 1} '{year:02d}", f"FY '{year:02d}"


def _outlook_drop(symbol: str, day: date, row: GuideRow, reason: str) -> None:
    key = (symbol.upper(), day.isoformat(), row.metric, row.period, reason)
    if key in _OUTLOOK_DROPS_LOGGED:
        return
    if len(_OUTLOOK_DROPS_LOGGED) > 2048:
        _OUTLOOK_DROPS_LOGGED.clear()
    _OUTLOOK_DROPS_LOGGED.add(key)
    logger.warning("[earnings-live] %s %s: outlook row %s/%s dropped (%s)", symbol.upper(),
                   day.isoformat(), row.metric, row.period, reason)


def outlook_payload(
    symbol: str,
    day: date,
    filing: FilingFigures,
    extras: Optional[HistoryExtras],
    *,
    eps: Optional[LiveMetric] = None,
    revenue: Optional[LiveMetric] = None,
) -> Optional[List[Dict[str, Any]]]:
    """PURE but for its WARNINGs. The `EarningsLiveResponse.outlook` rows: next-quarter revenue,
    full-year revenue, next-quarter EPS, full-year EPS; EPS adjusted, GAAP only for a period with
    no adjusted guide. Every label is code's (`outlook_periods`), every tag `outlook_change`'s. A
    row the release's own actual could not measure (`GuideRow.banded` False) is measured here
    against the figure the record shows (`revenue`, and `eps` only on the row's own basis), and
    dropped without one. None, never [], with no row."""
    rows = {(r.metric, r.period): r for r in filing.guidance_rows or ()}
    if not rows:
        return None
    fiscal_quarter = fiscal_quarter_of(filing.fiscal_period)
    year_ago = extras.year_ago_quarter if extras is not None else None
    periods = outlook_periods(year_ago, fiscal_quarter)
    agree = periods is not None or year_ago is None or _QUARTER_LABEL_RE.fullmatch(
        year_ago.strip()) is None
    shown_eps = {BASIS_ADJUSTED: GUIDE_METRIC_EPS_ADJUSTED, BASIS_GAAP: GUIDE_METRIC_EPS_GAAP}
    out: List[Dict[str, Any]] = []
    for family in ("revenue", "eps"):
        for period in (GUIDE_PERIOD_NEXT_QUARTER, GUIDE_PERIOD_FULL_YEAR):
            if family == "revenue":
                row = rows.get((GUIDE_METRIC_REVENUE, period))
            else:
                row = (rows.get((GUIDE_METRIC_EPS_ADJUSTED, period))
                       or rows.get((GUIDE_METRIC_EPS_GAAP, period)))
            if row is None:
                continue
            if not row.banded:
                metric = revenue if family == "revenue" else eps
                actual = metric.actual if metric is not None else None
                if family == "eps" and (metric is None
                                        or shown_eps.get(metric.basis) != row.metric):
                    actual = None
                if actual is None:
                    _outlook_drop(symbol, day, row, "no_actual")
                    continue
                if not guide_in_band(row.metric, row.period, row.low, row.high, actual):
                    _outlook_drop(symbol, day, row, "out_of_band_record")
                    continue
            if periods is not None:
                when = periods[0] if period == GUIDE_PERIOD_NEXT_QUARTER else periods[1]
                label = f"{when} {'revenue' if family == 'revenue' else 'EPS'}"
            else:
                label = _OUTLOOK_FALLBACK_LABELS[(family, period)]
            if row.metric == GUIDE_METRIC_EPS_GAAP:
                label += " (GAAP)"
            # A release whose own quarter and the tab's disagree: no tag on a year's guide.
            change = outlook_change(row, filing.prior_guidance_rows,
                                    fiscal_quarter if agree else None)
            prior = (prior_row_for(row, filing.prior_guidance_rows)
                     if change in (OUTLOOK_RAISED, OUTLOOK_LOWERED, OUTLOOK_MAINTAINED) else None)
            out.append({
                "metric": row.metric, "period": row.period, "label": label,
                "low": row.low, "high": row.high, "change": change,
                "prior_low": prior.low if prior is not None else None,
                "prior_high": prior.high if prior is not None else None,
            })
    return out or None


# ── The loop ────────────────────────────────────────────────────────

#: Everyone's watched tickers, most-watched first, re-read every 10 min rather than every tick
#: (it is one Supabase RPC; a watchlist edit reaches the live loop within 10 min).
_WATCHED_TTL_SECONDS = 600
_watched_memo: Optional[Tuple[float, List[str]]] = None


async def _watched_ranked_cached() -> List[str]:
    """`earnings_sender._watched_tickers_ranked`, memoised. A failed read RAISES (the tick is
    skipped and retried, and the loop logs it) unless a previous answer is held, which then
    serves with a WARNING and stays expired, so the next tick asks again."""
    global _watched_memo
    held = _watched_memo
    if held is not None and time.monotonic() - held[0] < _WATCHED_TTL_SECONDS:
        return held[1]
    from app.services.notification_senders.earnings_sender import _watched_tickers_ranked

    try:
        ranked = await asyncio.to_thread(_watched_tickers_ranked)
    except Exception as e:
        if held is not None:
            logger.warning(
                "[earnings-live] watched-list read failed (%s: %s); serving the list from "
                "%.0f s ago", type(e).__name__, e, time.monotonic() - held[0],
            )
            return held[1]
        raise
    _watched_memo = (time.monotonic(), ranked)
    return ranked


#: The least a loop rests between two ticks, however long the last one ran.
_MIN_TICK_GAP_SECONDS = 1.0
#: How far the filing loop runs behind the FMP loop. Its first tick then finds the records the
#: first fold opened (a restart in a release window keeps its minute), and the watched list is
#: one read, not the same read twice at one moment.
_FILING_LOOP_DELAY_SECONDS = 10.0


async def _forever(
    tick: Callable[[datetime], Awaitable[Any]],
    interval: int,
    *,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> None:
    """Run `tick` every `interval` seconds, counted from each tick's start, so a round that read
    25 symbols in 30 s does not stretch "every minute" to 90 s. Never returns: a tick that
    fails is logged and the next one runs. Only the cancel of this task ends it."""
    while True:
        started = time.monotonic()
        try:
            if settings.EARNINGS_LIVE_ENABLED:
                await tick(datetime.now(timezone.utc))
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            # Not ours: a future the tick joined was cancelled by someone else. Re-raising would
            # end this loop for good with nothing logged, and the other would run on alone.
            logger.error("[earnings-live] %s: cancelled from outside the loop, kept as a "
                         "failed tick", tick.__name__, exc_info=True)
        except Exception as e:
            logger.error("[earnings-live] %s failed (%s: %s)", tick.__name__, type(e).__name__,
                         e, exc_info=True)
        await sleep(max(_MIN_TICK_GAP_SECONDS, interval - (time.monotonic() - started)))


async def run_earnings_live_loop(
    *, sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> None:
    """Background loop (main.py lifespan, with the other notification loops). Two forever-loops
    under the one spawned task, every 60 s each (TWO LOOPS in the module docstring): the FMP tick
    refreshes the live days for everyone's watched tickers and hands their new landings to the
    push sender, and the filing tick watches the ones reporting today. Neither dies on an error or
    holds up the other. Cancelling the spawned task cancels both, through `gather`, and it ends
    only once both have unwound."""
    await sleep(45)
    interval = settings.EARNINGS_LIVE_INTERVAL_SECONDS  # bounded at boot, on the setting itself

    async def _filing_loop() -> None:
        await sleep(_FILING_LOOP_DELAY_SECONDS)
        await _forever(earnings_filing_tick, interval, sleep=sleep)

    # Neither loop raises, so `return_exceptions` does one job: without it `gather` ends at the
    # first child cancelled, and `main.py` closes the shared HTTP clients under the other.
    await asyncio.gather(
        _forever(earnings_live_tick, interval, sleep=sleep),
        _filing_loop(),
        return_exceptions=True,
    )


def _outlook_and_link_only(figures: FilingFigures) -> FilingFigures:
    """PURE. `figures` less every figure of the report itself (a late or a catch-up read): its
    outlook, its guide rows and its link stay."""
    return replace(figures, revenue=None, eps_adjusted=None, eps_gaap=None,
                   revenue_rounding=None, eps_rounding=None)


async def earnings_filing_tick(
    now: datetime,
    *,
    watched: Optional[Sequence[str]] = None,
    sec: Any = None,
    gemini: Any = None,
) -> Dict[str, int]:
    """One SEC round over the watched reports still pending today, from the records the FMP tick
    folded, then over the ones FMP completed before their release was read (`late_filing_symbols`,
    read for the outlook and the link), and last over an earlier day's reports no read reached on
    their day (`catch_up_filing_keys`, CATCH-UP READS in `earnings_filing_service`). Each verified
    figure goes straight into its record, then into `earnings_filing_cache`, and nothing here sends
    a push: the next FMP tick does. Every dependency is injectable, the table through
    `get_supabase`, so the suite never reaches a network."""
    from app.services.earnings_filing_service import (
        get_earnings_filing_watcher,
        poll_interval_seconds,
    )

    started = time.monotonic()
    service = get_earnings_live_service()
    await service.restore_filings(now)
    if watched is None:
        watched = await _watched_ranked_cached()
    n = et_now(now)
    today = n.date()
    pending_today = service.pending_symbols(today, watched)
    late_today = (service.late_filing_symbols(today, watched)
                  if settings.EARNINGS_LIVE_LATE_READS_ENABLED else [])
    # CATCH-UP READS: only inside EDGAR's day (06:00-22:00 ET on a weekday), the same hours every
    # other read keeps; the round reads one at most, last, and only when it is calm.
    catch_up = (service.catch_up_filing_keys(today, watched)
                if (settings.EARNINGS_LIVE_LATE_READS_ENABLED
                    and settings.EARNINGS_LIVE_CATCH_UP_READS_ENABLED
                    and poll_interval_seconds(n) is not None) else [])
    stats = {"watched": len(watched), "pending": len(pending_today), "late": len(late_today),
             "filings": 0}
    watcher = get_earnings_filing_watcher()
    # A round for a prior read alone runs inside the watch's hours only (06:00-22:00 ET): after
    # them it would read SEC and the model for a tag. `_maybe_read_prior` checks the hours too.
    prior_only = not pending_today and not late_today and not catch_up
    if ((prior_only and (not watcher.has_prior_waiting(today)
                         or n.hour >= EARNINGS_LIVE_END_HOUR_ET))
            or n.hour < EARNINGS_LIVE_START_HOUR_ET):
        return stats
    late_set = set(late_today)

    async def _absorb(symbol: str, figures: FilingFigures) -> None:
        # The figure's own moment: `checked_at` and the landing must not say a long round's start.
        at = now + timedelta(seconds=time.monotonic() - started)
        # Judged now, from the record alone, not by the list the round began with: the FMP loop runs
        # beside this one, so a report it completed (and pushed) while this release was being read
        # is read late all the same, and one it put back on hold takes the release's figures.
        late = service.reads_late(symbol, today)
        if late:
            # Read for its outlook and its link alone: FMP's figures are confirmed and already
            # told, and a release figure beside them can only move a verdict a push stated (the
            # guards may rank it first) and hold the report "preliminary" for good.
            figures = _outlook_and_link_only(figures)
        service.absorb_filing(symbol, today, figures, at,
                              born_pending=not late and symbol not in late_set)
        await service.keep_filing(symbol, today, at)

    async def _prior(symbol: str, day: date, figures: FilingFigures) -> None:
        # The previous release's guide, for the Raised / Lowered tag: after this report's own
        # figures, which it never touches. Kept in the table so no restart reads it again.
        figures_at = service.attach_prior(symbol, day, figures)
        if figures_at is not None:
            await service.keep_filing(symbol, day, figures_at)

    async def _caught_up(symbol: str, day: date, figures: FilingFigures) -> None:
        # An earlier day's release, read for its outlook and its link ALONE, always: FMP completed
        # that report, and a release figure on it could only make a landing, and so a push, a day
        # late (owner 2026-12-07: no push).
        at = now + timedelta(seconds=time.monotonic() - started)
        service.absorb_filing(symbol, day, _outlook_and_link_only(figures), at,
                              born_pending=False)
        await service.keep_filing(symbol, day, at)

    watcher.prune(live_days(today))
    # The catch-up arguments only when there is one, so every round without is the call it was.
    extra: Dict[str, Any] = ({"catch_up": catch_up, "on_catch_up": _caught_up}
                             if catch_up else {})
    found = await watcher.run_once(now, pending_today, today, sec=sec, gemini=gemini,
                                   on_figures=_absorb, late=late_today, on_prior=_prior, **extra)
    stats["filings"] = len(found)
    return stats


async def earnings_live_tick(
    now: datetime,
    *,
    fmp: Any = None,
    watched: Optional[Sequence[str]] = None,
    dispatch: Optional[Callable[[List[LiveSnapshot], datetime], Awaitable[Any]]] = None,
) -> Dict[str, int]:
    """One FMP round: take back what the table holds once per process, fold the memo, fetch what
    is due, hand the watched landings to the push sender, the filing tick's among them. Every
    dependency is injectable, the table through `get_supabase`, so the suite never reaches a
    network."""
    from app.services import tracking_service as ts

    service = get_earnings_live_service()
    await service.restore_filings(now)
    if fmp is None:
        from app.integrations.fmp import get_fmp_client

        fmp = get_fmp_client()
    if watched is None:
        watched = await _watched_ranked_cached()
    service.note_watched(watched)
    stats = {"watched": len(watched), "fetched": 0, "landed": 0}
    service = get_earnings_live_service()
    before = service.fetches
    if not watched:
        # Nothing to fold and nobody to tell, but a sheet can be waiting on a first load whatever
        # is watched (`awaits_first_load`), and only this round ends that wait.
        await service.refresh(now, fmp=fmp, symbols=watched)
        stats["fetched"] = service.fetches - before
        return stats
    n = et_now(now)
    today = n.date()

    # Today's rows ride on the Tracking memo (30 min), the same shared object every feed build
    # reads. Reading it through its front door pays for a round when it is old, so the tick does
    # that only for its own reasons: `tick_refreshes_memo` (no rows held for today, or the 06:00
    # and 15:30 ET rounds of a trading day), a held row too old to open its record, and a watched
    # report own fetches have ended since the rows were stored. Its round pays for today and
    # tomorrow alone, unless no other held day lists anyone (`near_only`). Should that round
    # fail, the fold below refuses the same rows, so a moment of FMP trouble cannot turn them
    # into a report day.
    stored_at = ts.earnings_day_stored_at(fmp, today)
    calendar, _ = ts._held_earnings_window(fmp, [today])
    stored_ago = None if stored_at is None else time.monotonic() - stored_at
    if (tick_refreshes_memo(n, stored_ago)
            or service.old_rows_would_open(today, calendar, stored_at, watched)
            or service.ended_since(today, stored_at, watched)):
        try:
            calendar = await ts._cached_earnings_calendar(fmp, ts._et_today(), near_only=True)
        except Exception as e:
            calendar = []
            logger.warning("[earnings-live] tracking calendar unavailable for %s (%s: %s)",
                           today.isoformat(), type(e).__name__, e)
        stored_at = ts.earnings_day_stored_at(fmp, today)
    service.observe_rows(today, calendar, now, symbols=watched, stored_at=stored_at)

    await service.refresh(now, fmp=fmp, symbols=watched)
    stats["fetched"] = service.fetches - before

    # Watched reports only, and only here, the one place holding both lists: the sender's cap
    # and its watcher read per send must not go on the rest of the market. Never narrow the
    # fold instead, because cards and the sheet read its records.
    watched_set = {s.upper() for s in watched}
    landed = [s for s in service.landed_snapshots(now) if s.symbol in watched_set]
    stats["landed"] = len(landed)
    if dispatch is None:
        from app.services.notification_senders.earnings_live_sender import dispatch_landings

        dispatch = dispatch_landings
    try:
        await dispatch(landed, now)
    except Exception as e:
        logger.warning("[earnings-live] dispatch failed (%s: %s)", type(e).__name__, e,
                       exc_info=True)
    return stats
