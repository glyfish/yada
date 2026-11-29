"""The MCP App that picks a saved report and plots it.

The MCP-native form of the browser's report picker (`html/js/forms.js`), and the
counterpart to `series_picker_app.py`: that one *writes* a report, this one *chooses*
one and *edits* it. The difference in what they do with the choice is the whole
design, because the Goose host constrains it in two ways that were read out of the
shipped bundle (`/Applications/Goose.app/Contents/Resources/app.asar`, build dated
Sep 23) rather than from docs:

* **A page cannot dismiss itself.** `ui/notifications/request-teardown` exists only as
  an orphaned schema literal in the SDK chunk, with zero occurrences in Goose's own
  chunk, and `ui/resource-teardown` is reachable only through the SDK renderer's
  `useImperativeHandle` -- Goose renders a component that takes no ref. Unmounting is
  React cleanup keyed on the transcript row. So "select, then the view closes" is not
  available at all, and this page no longer approximates it by leaving an overlay: it
  renders inline and stays put while the chart arrives underneath it.

* **A page cannot mount another page.** Mounting is decided from
  `_meta.goose.mcpApp`, which goosed synthesizes Rust-side; the server's own result
  `_meta` never reaches the decider, and a proxied `tools/call` runs no mount logic at
  all -- its result comes straight back to the calling frame. So this page cannot
  proxy `plot_report` and have the chart appear: it would get base64 PNG bytes back
  and have to draw them itself, which is a second renderer, and this repo has already
  paid for a second renderer once (see `TimeSeriesReportPlotAgent.report_plot`'s
  docstring on the five tools that drifted).

So the hand-off goes through `ui/message`, whose handler passes the first text block
to `append` -- which is `handleSubmit`, the composer's own submit path. The model then
calls `plot_report` and the chart mounts the ordinary way. That is not an imitation of
the existing plot path, it IS the existing plot path, which is the point: no second
renderer, no divergence to keep in sync.

The cost is one model turn carrying one `report_id`. That is acceptable here and was
not acceptable for `series_picker_app.py`, and the asymmetry is worth stating: N
cache_ids retyped by a model can be silently dropped or reordered, and a report short
a series still looks like a valid report. One report_id either resolves or fails
loudly in `plot_report`. So the picker writes its own report but delegates its own
plot.

Frames stack rather than replace -- each App-bound result is a new transcript row with
a new React key, and the earlier page keeps its DOM, its JS state and a working proxy.
So this page deliberately stays usable after plotting: pick another report and another
chart appears below it. The table is not torn down and the selection is not cleared.

**The edit form, and why it writes itself.** Selecting a row fills a six-field form
below the table -- title, description, both dates, tags, note -- and Save posts one
proxied `tools/call update_report`. The two hand-off routes are therefore both in use
here, each for the thing it is good at, and the split is the same one
`series_picker_app.py` argues: a plot has to come back as a chart, which only the
model's own `plot_report` can mount, so that leg goes through `ui/message`; a write has
to land exactly as typed, so that leg never passes through a model turn. A router model
retyping a date or a tag list produces a report that is wrong and still looks valid.

Three consequences of writing it here rather than in the chat:

* No second tool call feeds the form. The row this view's own tool returned already
  carries every field the form edits, and the page keeps the whole row, so selecting a
  report is pure DOM work -- no round trip, nothing to fail, no stale read.
* The chat does not learn about the write. A proxied call reaches `request_log.py` like
  any other and writes nothing to the message store, so the transcript shows nothing
  and the model's picture of the report is whatever it last saw. The page says so in
  its own words, because a user with no model of proxies has no way to guess it.
* Save is gated on a comparison against the row as STORED, not on whether a field was
  touched. The form and the store disagree in shape -- tags are a list there and a
  comma string here, `time_range_to` is null there and blank here -- so one
  normalisation (`normal()`) runs on both sides. Mirroring `user_metadata_block`'s
  stripping, casefolding and first-seen dedupe is what keeps stored `["us","housing"]`
  loaded into a field reading `us, housing` CLEAN; getting it wrong lights Save up on
  every selection, which trains the user to ignore it.

Unsaved edits survive a change of selection, in a per-report drafts map, and the row is
marked in the table. The alternative was a confirm dialog on every row click, which is
a second modal inside a page that cannot open one, to protect against a loss the page
can simply not incur.

**Display mode: inline, and the page never asks for anything else.** Both pickers
first self-promoted to `fullscreen`, on the reasoning that a form wants a modal and
`modal` is not one of the three modes. Three findings out of the bundle say inline is
the right default instead:

* `fullscreen` in this host is literally an overlay: the same container div gains
  `fixed inset-0 z-[1000]` while an invisible spacer holds its place in the transcript.
  So it covers the transcript these pages are trying to add to, which contradicts the
  premise that results stack underneath the picker.
* The mode is `useState` local to ONE transcript row, and the transcript render site
  passes neither `displayMode` nor `onDisplayModeChange`. Nothing outside the component
  stores it, so any remount of that row silently returns to `inline`. Inline is the only
  mode that is stable by construction.
* On the first real use the view was reported as dismissed on Create. Most of that was
  this page hiding its own form on success -- a behaviour since removed -- which reads
  exactly like the host tearing the frame down. The page's proxied `tools/call` is
  provably not a host-side cause of anything: that leg is a pass-through that writes
  nothing to the message store and touches no display-mode state, and the session
  database holds no row at all for the write. Inline, the frame demonstrably survives
  the write; whether the overlay additionally closed on its own was never settled, and
  not entering it makes the question moot.

What is NOT a reason, and was wrongly given as one before: losing page state. A mode
change does not remount the iframe -- the effect that creates it is keyed
`[t.permissions, t.url.href]` and the URL carries no nonce -- so switching modes is safe.
It is the ROW unmounting, not the mode change, that reloads a page from scratch.
`availableDisplayModes` still declares `fullscreen`, which is what makes the host draw
its own expand control; what changed is that the page no longer decides.
"""

HTML = r"""<!doctype html>
<html><head><meta charset="utf-8"><style>
 *{box-sizing:border-box}
 :root{--fg:#1a1a1a;--muted:#666;--line:rgba(0,0,0,.08);--rule:rgba(0,0,0,.22);
        --sel:rgba(0,110,220,.10);--bg:transparent;--field:rgba(0,0,0,.03);
        --accent:#0a66c2;--bad:#b3261e;--good:#17683a}
 html{background:var(--bg)}
 /* No min-height. The frame's height is whatever this page last reported, so
    `min-height:100%` pins the body to that height and scrollHeight can never fall
    below it: the card would stay tall after the picker hides itself, and the table
    rule below would ratchet upward instead of settling. */
 html,body{height:auto;margin:0}
 body{font:13px/1.5 -apple-system,system-ui,sans-serif;color:var(--fg);padding:10px}
 .wrap{display:flex;flex-direction:column;gap:8px}
 h1{font-size:14px;margin:0;font-weight:600}
 .sub{color:var(--muted);font-size:12px}
 input{font:inherit;color:inherit;background:var(--field);
   border:1px solid var(--line);border-radius:5px;padding:5px 7px;width:100%}
 input:focus{outline:1px solid var(--accent);border-color:var(--accent)}
 /* A pixel cap, not `vh`. Inline, the frame's height comes from what this page
    reports, measured from content that includes this table -- so a `vh` cap makes the
    table a fraction of a height the table itself determines. That loop converges, but
    only after a dozen resize round-trips, and it settles wherever the host happened
    to open. */
 .tablewrap{max-height:300px;overflow:auto;border:1px solid var(--line);border-radius:6px}
 table{border-collapse:collapse;width:100%;font-size:12px}
 thead th{position:sticky;top:0;background:#fafafa;text-align:left;font-weight:600;
   padding:5px 7px;border-bottom:1px solid var(--rule);white-space:nowrap}
 td{padding:4px 7px;border-bottom:1px solid var(--line);white-space:nowrap}
 /* Title and the member list are the two unbounded columns, so they take the slack. */
 td.title{white-space:normal;min-width:12em}
 td.members{white-space:normal;min-width:14em}
 tr.row{cursor:pointer}
 tr.row:hover{background:rgba(0,0,0,.03)}
 tr.sel{background:var(--sel)}
 tr.plotted td.title::after{content:' (plotted)';color:var(--muted);font-weight:400}
 tr.drafted td.title::after{content:' (unsaved edits)';color:var(--muted);font-weight:400}
 /* A cell has one ::after, so the combined rule has to exist: a report that was
    plotted and then edited matches both selectors, and without this the marker that
    lost the cascade would simply not be drawn. */
 tr.plotted.drafted td.title::after{content:' (plotted · unsaved edits)'}
 td.num{text-align:right;font-variant-numeric:tabular-nums}
 code{font:11px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace}
 /* Lifted from series_picker_app.py together with the markup it styles. Two forms
    over the same six fields are one idiom, not two. */
 .grid{display:grid;grid-template-columns:1fr 1fr;gap:8px}
 .field label{display:block;font-size:11px;color:var(--muted);margin-bottom:2px}
 .bar{display:flex;gap:8px;align-items:center;justify-content:space-between}
 .btns{display:flex;gap:8px}
 /* Owned by refresh(), which is why it is not #status: say() writes Save's outcome
    there, and a hint that recomputes on every keystroke would wipe "Saved" the moment
    the user typed the next character. */
 .need{font-size:12px;color:var(--muted);text-align:right}
 button{font:inherit;padding:6px 12px;border-radius:6px;border:1px solid var(--line);
   background:var(--field);color:inherit;cursor:pointer}
 button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
 button[disabled]{opacity:.45;cursor:default}
 .status{font-size:12px;color:var(--muted);min-height:1.4em}
 .status.bad{color:var(--bad)}
 .status.good{color:var(--good)}
 .meta{color:var(--muted);font-size:11px;border-top:1px solid var(--line);padding-top:6px}
 .empty{color:var(--muted);text-align:center;padding:14px}
 .hide{display:none}
 @media (prefers-color-scheme: dark){
  :root:not([data-theme="light"]){--fg:#e8e8e8;--muted:#9a9a9a;
    --line:rgba(255,255,255,.12);--rule:rgba(255,255,255,.26);
    --field:rgba(255,255,255,.06);--sel:rgba(80,160,255,.16);--accent:#4c9aff;
    --bad:#ff8a80;--good:#6ee7a0}
  :root:not([data-theme="light"]) thead th{background:#1e1e1e}
  :root:not([data-theme="light"]) tr.row:hover{background:rgba(255,255,255,.05)}
 }
 :root[data-theme="dark"]{--fg:#e8e8e8;--muted:#9a9a9a;--line:rgba(255,255,255,.12);
   --rule:rgba(255,255,255,.26);--field:rgba(255,255,255,.06);
   --sel:rgba(80,160,255,.16);--accent:#4c9aff;--bad:#ff8a80;--good:#6ee7a0}
 :root[data-theme="dark"] thead th{background:#1e1e1e}
</style></head>
<body><div class="wrap">
  <div>
    <h1 id="head">Manage Time Series Reports</h1>
    <div class="sub" id="sub">Waiting for your reports&hellip;</div>
  </div>

  <div id="picker">
    <input id="filter" type="text"
           placeholder="Filter by title, description, tag, note or series id&hellip;"
           autocomplete="off" autocapitalize="off" spellcheck="false">
    <div class="tablewrap">
      <table>
        <thead><tr>
          <th>Title</th><th>Series</th><th class="num">#</th><th>From</th><th>To</th>
        </tr></thead>
        <tbody id="rows"></tbody>
      </table>
      <div id="empty" class="empty">No reports yet.</div>
    </div>

    <div id="form" class="hide" style="margin-top:8px">
      <div class="sub" id="editing"></div>
      <div class="grid" style="margin-top:4px">
        <div class="field"><label for="title">Report title</label>
          <input id="title" type="text" placeholder="e.g. Commodity Prices"></div>
        <div class="field"><label for="desc">Description</label>
          <input id="desc" type="text" placeholder="optional"></div>
        <div class="field"><label for="from">From (YYYY-MM-DD)</label>
          <input id="from" type="text" placeholder="e.g. 2015-01-01"></div>
        <div class="field">
          <label for="to">To (YYYY-MM-DD) &middot; blank = track the latest data</label>
          <!-- The placeholder is the word the To column renders for a null range, so
               an empty field and the table row read the same. -->
          <input id="to" type="text" placeholder="latest"></div>
        <div class="field"><label for="tags">Tags (comma separated)</label>
          <input id="tags" type="text" placeholder="e.g. energy, inflation"></div>
        <div class="field"><label for="note">Note</label>
          <input id="note" type="text" placeholder="optional remark"></div>
      </div>
    </div>

    <div class="bar" style="margin-top:8px">
      <div class="status" id="status"></div>
      <div class="need" id="need"></div>
      <div class="btns">
        <button id="save" disabled>Save</button>
        <button id="plot" class="primary" disabled>Plot</button>
      </div>
    </div>
  </div>

  <div class="meta" id="meta"></div>
</div>
<script>
(function(){
var theme = 'light', lastH = 0, hostCaps = '?';
var mode = 'inline';       // tracked off host-context-changed; see the listener
var all = [];              // every report the tool returned
var sel = null;            // the one chosen report; survives filtering and plotting
var plotted = {};          // report_id -> true, so the table shows what was already drawn
var envelope = null;
var base = null;           // normal() of the selected row AS STORED: the dirty baseline
var drafts = {};           // report_id -> typed field values, so switching rows loses none
var touched = false;       // has the user typed in the form since this row was selected

var $ = function(id){ return document.getElementById(id); };

function notify(method, params){
  parent.postMessage({jsonrpc:'2.0', method:method, params:params || {}}, '*');
}
function rpc(method, params, ms){
  return new Promise(function(res, rej){
    var id = 'yada-' + Math.floor(performance.now()*1000) + '-' + Math.floor(Math.random()*1e6);
    function onMsg(e){
      var d = e.data; if(!d || d.id !== id) return;
      window.removeEventListener('message', onMsg);
      d.error ? rej(new Error(d.error.message || JSON.stringify(d.error))) : res(d.result);
    }
    window.addEventListener('message', onMsg);
    parent.postMessage({jsonrpc:'2.0', id:id, method:method, params:params}, '*');
    setTimeout(function(){ window.removeEventListener('message', onMsg);
                           rej(new Error('no reply from host')); }, ms || 20000);
  });
}

// Inline height is the one dimension an app controls; without this the card is clipped
// at the host's 200px default. Guarded, or resizing the frame re-fires forever.
function reportSize(){
  // Measure the BODY's border box, not `documentElement.scrollHeight`. The latter is
  // floored by the VIEWPORT -- which is the height this page itself last asked for --
  // so it can only ever grow. That is why the card kept its full height and showed a
  // screenful of blank space once the table was hidden: the shrink was never reported.
  // The body is `height:auto` with `box-sizing:border-box`, so its own box is the
  // content height and is free to fall.
  var b = document.body;
  var h = Math.ceil(b.getBoundingClientRect().height || b.scrollHeight);
  if (Math.abs(h - lastH) < 2) return;
  lastH = h; notify('ui/notifications/size-changed', {height: h});
}

function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];
  });
}
function say(msg, kind){
  var el = $('status');
  el.className = 'status' + (kind ? ' ' + kind : '');
  el.textContent = msg || '';
  reportSize();
}

// ---- reading the payload -------------------------------------------------------
// Goose RENAMES this field on the notification leg: `ui/notifications/tool-result`
// rebuilds the result through a whitelist that replaces `structuredContent` with
// `rawOutput` (the proxy leg leaves it alone, so `callTool` below keeps the standard
// name). Both are read here, then the JSON-in-a-text block as a last resort -- that
// one is the leg proven in production. Anything else leaves `all` empty, not a throw.
function rowsFrom(result){
  if (!result) return null;
  var sc = result.structuredContent || result.rawOutput;
  if (sc && Array.isArray(sc.reports)) return sc;
  var blocks = result.content || [];
  for (var i = 0; i < blocks.length; i++){
    var b = blocks[i];
    if (b && b.type === 'text' && b.text){
      try { var o = JSON.parse(b.text); if (o && Array.isArray(o.reports)) return o; }
      catch (_){ }
    }
  }
  return null;
}

function render(result){
  var env = rowsFrom(result);
  if (!env){
    say('The host sent a result this page could not read.', 'bad');
    return;
  }
  envelope = env;
  all = env.reports || [];
  if (env.status && env.status !== 'ok'){
    say(env.detail || ('the tool reported ' + env.status), 'bad');
  }
  $('sub').textContent = all.length === 1 ? '1 saved report'
                                          : all.length + ' saved reports';
  applyFilter();
}

function members(r){
  var s = r.series || [];
  return s.join(', ');
}

// Filtering reads the member ids too, so "DCOILWTICO" finds a report whose TITLE does
// not say it. That is client-side only: no tool can filter reports by content today.
function matches(r, q){
  if (!q) return true;
  // Tags and the note are in here because they are the only text about a report that
  // its title does not have to contain -- a report tagged "energy" whose title says
  // "Crude Oil Prices" was findable by neither the tag nor the word until now. They are
  // also the fields this view can EDIT, so leaving them unsearchable meant the one
  // surface that writes them could not find what it wrote.
  var hay = [r.report_title, r.report_description, members(r),
             (r.tags || []).join(' '), r.note || ''].join(' ').toLowerCase();
  return hay.indexOf(q) !== -1;
}

function applyFilter(){
  var q = $('filter').value.trim().toLowerCase();
  var shown = all.filter(function(r){ return matches(r, q); });
  var tb = $('rows');
  tb.textContent = '';
  shown.forEach(function(r){
    var tr = document.createElement('tr');
    tr.className = 'row'
      + (sel && sel.report_id === r.report_id ? ' sel' : '')
      + (plotted[r.report_id] ? ' plotted' : '')
      // The SELECTED row is never in `drafts` -- its edits are on screen in the form
      // below, which is marker enough. The map holds the rows whose edits are not
      // visible anywhere else, and that is exactly what has to be marked.
      + (drafts[r.report_id] ? ' drafted' : '');
    tr.innerHTML =
        '<td class="title">' + esc(r.report_title || '(untitled)')
      + (r.report_description
           ? '<div class="sub">' + esc(r.report_description) + '</div>' : '')
      + '</td>'
      + '<td class="members"><code>' + esc(members(r)) + '</code></td>'
      + '<td class="num">' + esc(r.series_count) + '</td>'
      + '<td>' + esc(r.time_range_from) + '</td>'
      + '<td>' + esc(r.time_range_to || 'latest') + '</td>';
    tr.addEventListener('click', function(){ choose(r); });
    tb.appendChild(tr);
  });
  $('empty').className = shown.length ? 'empty hide' : 'empty';
  if (!shown.length && all.length){
    $('empty').textContent = 'No report matches "' + q + '".';
  } else if (!all.length){
    $('empty').textContent = 'No saved reports. Create one first.';
  }
  reportSize();
}

function choose(r){
  // Re-clicking the row already selected is a no-op on purpose: reloading the form
  // would throw away whatever is half-typed in it, and a click on the row you are
  // editing is the easiest click to make by accident.
  if (sel && sel.report_id === r.report_id) return;
  stash();
  sel = r;
  base = normal(r);
  touched = false;
  // No second tool call to populate this. The row the view's own tool returned carries
  // the title, the description, both dates, the tags and the note, and this page keeps
  // every row -- so filling the form is DOM work with no round trip to fail.
  loadForm(r, drafts[r.report_id]);
  // Out of the map as soon as it is back on screen, which keeps the invariant the
  // table's marker depends on: `drafts` holds exactly the reports whose edits are
  // nowhere visible. stash() puts it back if the user leaves again.
  delete drafts[r.report_id];
  $('form').classList.remove('hide');
  showEditing(r);
  $('plot').disabled = false;
  say('');
  applyFilter();
  refresh();
}

// ---- the edit form -------------------------------------------------------------
// The six fields, in the order the grid draws them, each with the row field it edits
// and the update_report argument that carries it. One list, because reading the form,
// loading a row into it, stashing a draft and assembling the write all walk it -- four
// places that would otherwise each hold their own idea of which six fields exist.
var FIELDS = [
  {id:'title', key:'report_title',       arg:'report_title'},
  {id:'desc',  key:'report_description', arg:'report_description'},
  {id:'from',  key:'time_range_from',    arg:'date_from'},
  {id:'to',    key:'time_range_to',      arg:'date_to'},
  {id:'tags',  key:'tags',               arg:'tags'},
  {id:'note',  key:'note',               arg:'note'}
];

// The row's own fields, and nothing else. The tool's reply also carries status,
// changed and clipped; those have no business in `all`, because the next baseline is
// built from whatever object lands there.
var ROW_KEYS = ['report_id', 'report_title', 'report_description', 'series',
                'series_count', 'time_range_from', 'time_range_to', 'tags', 'note'];

function trim(v){ return String(v == null ? '' : v).trim(); }

// Mirrors `user_metadata_block`: stripped, casefolded, deduped FIRST-SEEN, empties
// dropped. It has to mirror it, because the store normalizes on write -- otherwise
// typing "Energy, energy" would be saved, echoed back as the single tag "energy", and
// the form would read dirty against the store's own answer with nothing left to save.
// Takes either shape: a stored row carries a list, the field carries "us, housing".
function tagList(v){
  var raw = Array.isArray(v) ? v : String(v == null ? '' : v).split(',');
  var out = [];
  for (var i = 0; i < raw.length; i++){
    // toLowerCase, not Python's casefold: they part company only on characters like
    // ß, which the store would fold one step further. The cost of that is a tag that
    // reads as a pending change until it is saved once; nothing is lost.
    var t = trim(raw[i]).toLowerCase();
    if (t && out.indexOf(t) < 0) out.push(t);
  }
  return out;
}

// The one normalisation, run on BOTH sides of every comparison -- the row as stored and
// the form as typed. That is what makes stored ["us","housing"] loaded into a field
// reading "us, housing" compare CLEAN. Dates lose their whitespace and null becomes the
// empty string, because `time_range_to` is null in the store and blank in the field and
// those are the same report.
function normal(r){
  return {
    report_title: trim(r.report_title),
    report_description: trim(r.report_description),
    time_range_from: trim(r.time_range_from),
    time_range_to: trim(r.time_range_to),
    tags: tagList(r.tags),
    note: trim(r.note)
  };
}

// The form read back in the row's own vocabulary, so normal() can take it. `tags` is
// still the raw comma string here; tagList accepts that.
function formRow(){
  var out = {};
  FIELDS.forEach(function(f){ out[f.key] = $(f.id).value; });
  return out;
}

// Keyed by element id, not by row field: a draft is what was TYPED, down to the
// spacing and the casing, and it is put back into the same inputs it came out of.
function formValues(){
  var out = {};
  FIELDS.forEach(function(f){ out[f.id] = $(f.id).value; });
  return out;
}

// Which report the form is editing, named above it. The table's own highlight is one
// row in a scrollable box that the form can be scrolled away from, and the six fields
// carry no report id -- so without this the user can be typing into the wrong report
// with nothing on screen to contradict them.
function showEditing(r){
  $('editing').textContent = 'Editing “' + (r.report_title || r.report_id) + '”';
}

function loadForm(r, draft){
  FIELDS.forEach(function(f){
    var v = draft ? draft[f.id]
          : (f.key === 'tags' ? (r[f.key] || []).join(', ') : r[f.key]);
    $(f.id).value = v == null ? '' : v;
  });
}

// What ACTUALLY moved, measured against the row as stored rather than against which
// fields were touched. The tags compare is ORDERED on purpose: the store keeps the
// list in the order it was given, so a set compare would call a visible reorder clean
// and leave it unsaved with Save greyed out.
function diff(now){
  return FIELDS.filter(function(f){
    var a = now[f.key], b = base[f.key];
    if (f.key !== 'tags') return a !== b;
    return a.length !== b.length || a.some(function(t, i){ return t !== b[i]; });
  });
}

// The regex alone accepts 2026-02-31. Round-tripping through Date catches it: the UTC
// parse rolls that over to 2026-03-03, which no longer matches what was typed.
function badDate(v){
  if (!/^\d{4}-\d{2}-\d{2}$/.test(v)) return true;
  var d = new Date(v + 'T00:00:00Z');
  return isNaN(d.getTime()) || d.toISOString().slice(0, 10) !== v;
}

// Why Save is refused, or '' when it is not. These are the store's own rules, checked
// here so the refusal arrives before the write instead of as an error after it:
// report_title and time_range_from are NOT NULL columns, so neither can be cleared,
// and update_report refuses a nameless or start-less report rather than writing one.
function refuse(now){
  if (!now.report_title) return 'A report must keep a title';
  if (!now.time_range_from) return 'A report must keep a start date';
  if (badDate(now.time_range_from)) return 'From must be a date like 2015-01-01';
  if (now.time_range_to && badDate(now.time_range_to)){
    return 'To must be a date like 2015-01-01, or blank for the latest data';
  }
  // ISO dates compare lexicographically, so this is a date comparison. An inverted
  // range stores cleanly and then clips every series to nothing, so the next chart is
  // empty and nothing anywhere says why.
  if (now.time_range_to && now.time_range_to < now.time_range_from){
    return 'To is before From';
  }
  return '';
}

// The gate, and the only writer of #need -- see the .need comment in the CSS for why
// that ownership matters. Save's own outcome goes to #status through say().
function refresh(){
  if (!sel){
    $('save').disabled = true;
    $('need').textContent = '';
    return;
  }
  var now = normal(formRow()), moved = diff(now), bad = refuse(now);
  $('save').disabled = !!bad || moved.length === 0;
  // Silent on a freshly selected row: nothing is wrong there and nothing has been
  // asked for. Once the user has typed, a Save that stays grey is news and needs its
  // reason on screen -- including the case where the edits add back up to what is
  // already stored, which is otherwise indistinguishable from a broken button.
  $('need').textContent = bad ? bad
                        : (moved.length === 0 && touched) ? 'Nothing changed'
                        : '';
  reportSize();
}

// Switching rows is a non-event: what was typed is kept per report, so nothing asks
// the user about it and nothing is lost. Called BEFORE `sel` moves, because `diff`
// reads the baseline belonging to the row being left.
function stash(){
  if (!sel) return;
  if (diff(normal(formRow())).length) drafts[sel.report_id] = formValues();
  else delete drafts[sel.report_id];
}

function rowOf(res, was){
  var out = {};
  ROW_KEYS.forEach(function(k){
    out[k] = (res && res[k] !== undefined) ? res[k] : (was ? was[k] : undefined);
  });
  return out;
}

function fail(err){
  var m = (err && err.message) || String(err);
  // The one inferred leg: if ui/message is not how a page asks the host to send a
  // turn, say so rather than leaving a dead button. Also catches the standalone
  // window, whose render site passes no `append` handler at all.
  if (/not found|unsupported|unknown method|not available/i.test(m)){
    m = 'The host refused ui/message (' + m + '), so nothing was plotted.';
  }
  say(m, 'bad');
  $('plot').disabled = false;
}

$('filter').addEventListener('input', applyFilter);

// Not applyFilter: none of these filter anything, and redrawing the table on every
// keystroke would drop focus out of the field being typed into.
FIELDS.forEach(function(f){
  $(f.id).addEventListener('input', function(){ touched = true; refresh(); });
});

// ---- writing back (ported from series_picker_app.py, which proves this leg) -----
// The host forwards this to the same MCP server, so `res` is a CallToolResult. The
// proxy leg leaves `structuredContent` under its standard name -- it is only the
// notification leg that renames it to `rawOutput` -- so this reads the standard one
// and falls back to the JSON text block.
function callTool(name, args){
  return rpc('tools/call', {name: name, arguments: args}, 120000).then(function(res){
    var sc = (res && res.structuredContent) || null;
    if (!sc){
      var blocks = (res && res.content) || [];
      for (var i = 0; i < blocks.length; i++){
        if (blocks[i] && blocks[i].type === 'text'){
          try { sc = JSON.parse(blocks[i].text); break; } catch (_){ }
        }
      }
    }
    if (res && res.isError){
      throw new Error((sc && sc.detail) || (name + ' failed'));
    }
    // yada's tools report refusals in the body with status:"error", not as isError.
    // Without this branch a refused write reads as a success, and the baseline would
    // move to a row that was never stored -- leaving Save grey over unsaved edits.
    if (sc && sc.status && sc.status !== 'ok'){
      throw new Error(sc.detail || (name + ': ' + sc.status));
    }
    return sc || {};
  });
}

// The plot leg has its own `fail` above; this one is about `tools/call`, whose App-side
// method name is inference rather than observation (see series_picker_app.py's
// docstring). So a host with no handler for it says so instead of leaving a dead Save
// button. Nothing was written in that case.
function saveFailed(err){
  var m = String((err && err.message) || err);
  if (/method not found|unknown method|unhandled/i.test(m)){
    say('The host refused tools/call, so nothing was written. This App cannot save on '
        + 'this client.', 'bad');
  } else {
    say(m, 'bad');
  }
  // Through the gate, not straight to enabled: the edits are still in the form, so it
  // re-enables itself, and a retry of something now invalid stays refused.
  refresh();
}

// The chat is not told. A proxied call writes nothing to the message store, so the
// transcript shows nothing and the model's picture of the report is whatever it last
// saw. Said in those terms rather than in terms of proxies, which the user has no
// model of.
var CHAT_BLIND = 'The chat does not know about this yet — say what you changed, or '
               + 'ask to plot it, if the conversation needs it.';

$('save').addEventListener('click', function(){
  if (!sel || $('save').disabled) return;
  var now = normal(formRow()), moved = diff(now), was = sel;
  if (!moved.length) return;
  var args = {report_id_or_title: was.report_id};
  moved.forEach(function(f){
    // The normalised value IS the wire value: '' and [] are how update_report is told
    // to CLEAR a field, and a field that did not move is simply absent, which is how
    // it is told to leave one alone. So an emptied `to` sends '' and the report goes
    // back to tracking the latest data; sending null there would mean "do not touch
    // it", which is the opposite, and is where this differs from create_report.
    args[f.arg] = now[f.key];
  });
  $('save').disabled = true;
  say('Saving “' + (was.report_title || was.report_id) + '”…');

  callTool('update_report', args).then(function(res){
    // The ECHOED row becomes the new baseline, not what was typed: tags come back
    // lowercased and deduped and the title comes back trimmed, so comparing the next
    // edit against the typed values would call a saved report dirty.
    var row = rowOf(res, was);
    for (var i = 0; i < all.length; i++){
      if (all[i].report_id === row.report_id){ all[i] = row; break; }
    }
    delete drafts[row.report_id];
    // Guarded: the user may have clicked another row while this was in flight, and
    // that row's form and baseline are not this one's.
    if (sel && sel.report_id === row.report_id){
      sel = row;
      base = normal(row);
      touched = false;
      loadForm(row, null);
      showEditing(row);
    }
    applyFilter();
    refresh();

    var changed = (res.changed || []).join(', ');
    var clipped = res.clipped || [];
    // Named, because the selection may have moved on: the user can click another row
    // while this is in flight, and then this line is about a report they are no longer
    // looking at.
    var name = row.report_title || row.report_id;
    if (clipped.length){
      // The one outcome the user cannot see for themselves. A report's range clips
      // every series when it is plotted, so narrowing it drops data silently -- and if
      // every series falls outside, plot_report fails a turn after this said "saved".
      say('Saved “' + name + '”, but ' + clipped.join(', ')
          + (clipped.length === 1 ? ' is' : ' are')
          + ' now wholly outside the date range and will be missing from the chart. '
          + 'Widen the range to get ' + (clipped.length === 1 ? 'it' : 'them')
          + ' back. ' + CHAT_BLIND, 'bad');
    } else if (!changed){
      // The store compares against the stored row too, and it is the authority on
      // what moved. Saying "saved" over a no-op write would be a claim this page
      // cannot support.
      say('Nothing needed changing — “' + name + '” already reads that way.', 'good');
    } else {
      say('Saved “' + name + '” · ' + changed + '. ' + CHAT_BLIND, 'good');
    }
  }).catch(saveFailed);
});

$('plot').addEventListener('click', function(){
  if (!sel) return;
  var r = sel, id = r.report_id, title = r.report_title || id;
  // The chart is drawn from what is STORED, by a tool that never sees this form. With
  // the form sitting directly above the button, unsaved edits read as part of what was
  // just asked for, and nothing else on screen would say otherwise.
  var pending = diff(normal(formRow())).length > 0;
  $('plot').disabled = true;
  say('Plotting ' + title + '…');

  // Drop out of the overlay first, if the user put us there with the host's own expand
  // control -- otherwise they would be left staring at the picker with the chart behind
  // it. `mode` is tracked off `host-context-changed`, which is the only honest source;
  // the reply to this very request reports the mode from before the change. Not
  // awaited: postMessage delivers in order, so the host applies this before the message
  // below, and waiting would only buy a timeout.
  if (mode !== 'inline') rpc('ui/request-display-mode', {mode:'inline'}, 6000).catch(function(){});

  // Name the parameter, so the model passes the id and not the whole sentence.
  // plot_report resolves a UUID before a title, and an id that does not resolve
  // fails loudly -- which is why one id through a model turn is acceptable here.
  rpc('ui/message', {
    role: 'user',
    content: [{type: 'text', text: 'Plot the report with report_id ' + id}]
  }, 20000).then(function(){
    plotted[id] = true;
    $('plot').disabled = false;
    say('Plotting ' + title + ' — the chart appears below. '
        + 'Pick another report to plot it too.'
        + (pending ? ' Your unsaved edits are not in it: Save, then plot again.' : ''),
        'good');
    applyFilter();
  }).catch(fail);
});

// ---- host handshake (ported from plot_app.py, which proves this part) -----------
window.addEventListener('message', function(e){
  var d = e.data;
  if (!d || !d.method) return;
  if (d.method === 'ui/notifications/tool-result') render(d.params);
  if (d.method === 'ui/notifications/host-context-changed' && d.params){
    if (d.params.theme){
      theme = d.params.theme;
      document.documentElement.setAttribute('data-theme', theme);
    }
    // This notification is the ONLY way to learn the display mode. The reply to
    // `ui/request-display-mode` reports the mode from BEFORE the change, because the
    // bridge answers that request out of its stored host context while a separate raw
    // postMessage listener applies the change -- so the reply is useless and the host
    // tells you here instead. Matters because the host draws its own expand control:
    // the page can be in fullscreen without ever having asked.
    if (d.params.displayMode) mode = d.params.displayMode;
    reportSize();
  }
});

// protocolVersion sits at params level, not inside appCapabilities: getting that wrong
// fails with a zod error naming the path. Declaring availableDisplayModes is what makes
// the host draw its own chrome.
rpc('ui/initialize', {
  protocolVersion: '2026-01-26',
  appInfo: {name:'yada-report-manage', version:'1.0.0'},
  appCapabilities: {availableDisplayModes: ['inline','fullscreen']}
}, 8000).then(function(res){
  var ctx = (res && res.hostContext) || {};
  hostCaps = Object.keys((res && res.hostCapabilities) || {}).join(',') || 'none';
  theme = ctx.theme || 'light';
  document.documentElement.setAttribute('data-theme', theme);
  notify('ui/notifications/initialized', {});
  // Inline, deliberately -- and here it also removes a contradiction: this page's whole
  // premise is that the chart appears UNDERNEATH it and the picker stays usable, which
  // an overlay makes impossible. `availableDisplayModes` still declares fullscreen so
  // the host may offer its own expand control.
  $('meta').textContent = 'build __BUILD__ · ' + theme + ' · host: ' + hostCaps;
  reportSize();
}).catch(function(err){
  $('meta').textContent = 'handshake failed: ' + err.message;
  reportSize();
});

window.addEventListener('resize', reportSize);
if (window.ResizeObserver) new ResizeObserver(reportSize).observe(document.body);
reportSize();
})();
</script>
</body></html>
"""
