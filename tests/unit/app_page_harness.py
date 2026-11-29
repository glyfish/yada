"""Run an App page's JavaScript against a stub DOM, and drive it like a user.

`test_app_pages_parse.py` proves a page PARSES. That is the floor, and it was built
after a stray quote shipped a page that parsed as markup and never evaluated a line.
It cannot see a page that parses and then does the wrong thing -- a Create button
enabled when it should not be, a listener wired to the wrong element, a handler that
throws on the first real payload and leaves the card frozen. Those failures are also
silent: the page mounts, the markup renders, and nothing anywhere reports an error.

So this is the next floor up: enough of a browser to get the page's IIFE to the end of
its top-level code, keep the listeners it registered, and let a test fire events at
them and read the DOM back.

What it is NOT: a browser. There is no layout, no CSS, no real event propagation, and
geometry is whatever the stub says. A test that depends on any of those is lying. What
it gives is the logic: which elements a handler reads, what it writes, and whether it
throws.

The engine is whatever the machine has -- `node`, else JavaScriptCore via macOS
`osascript`. With neither, the caller skips, because a machine that cannot run the
check must not be able to report a green page.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script>", re.S)


def engine():
    node = shutil.which("node")
    if node:
        return ("node", node)
    if sys.platform == "darwin":
        osa = shutil.which("osascript")
        if osa:
            return ("osascript", osa)
    return None


#: A DOM thin enough to read in one sitting and thick enough to run these pages.
#:
#: Elements are created on demand by id, so a test never transcribes the markup -- but
#: `seed` lists the ids the page's own HTML declares, so a typo in the page (`$('ttile')`)
#: shows up as an element nobody seeded rather than silently working.
SHIM = r"""
var __log = [], __posted = [], __errors = [];

function __el(tag, id){
  var e = {
    tagName: (tag || 'div').toUpperCase(), id: id || '', value: '', checked: false,
    disabled: false, hidden: false, title: '',
    dataset: {}, style: {}, children: [], parent: null, __listeners: {},
    __seeded: false, className: '', __text: ''
  };
  // Accessors, not data properties. In the DOM, assigning textContent or innerHTML
  // REPLACES the element's contents; as plain fields they did not, so `tb.innerHTML=''`
  // followed by appendChild per row made every re-render ACCUMULATE: measured 2 rows,
  // then 4 after one selection, then 6. A test reading children[0] after a re-render was
  // reading a stale duplicate, and could pass while the page was broken -- which is the
  // one failure this harness exists to catch.
  function __replaceContents(v){ e.children.length = 0; e.__text = String(v == null ? '' : v); }
  Object.defineProperty(e, 'textContent', {
    get: function(){
      // The DOM returns descendant text. Direct assignment wins; otherwise concatenate,
      // so a box built with createElement still reads back.
      if (e.children.length) {
        return e.children.map(function(c){ return c.textContent; }).join('');
      }
      if (e.__text) return e.__text;
      // A row built as a MARKUP STRING has no children and no assigned text, and the
      // stub has no parser -- but a test still has to be able to say which row matched.
      // Tags are stripped rather than parsed, which is enough to read the row back and
      // honest about being an approximation: entities stay as written.
      return e.__html ? String(e.__html).replace(/<[^>]*>/g, ' ')
                                        .replace(/\s+/g, ' ').trim() : '';
    },
    set: __replaceContents, enumerable: true
  });
  Object.defineProperty(e, 'innerHTML', {
    // Not parsed into elements -- the stub has no parser. Stored verbatim so a page that
    // builds a row as a markup string can still be asserted on, and children cleared so
    // the replace semantics hold.
    get: function(){ return e.__html || ''; },
    set: function(v){ e.__html = String(v == null ? '' : v); __replaceContents(''); },
    enumerable: true
  });
  e.classList = {
    add: function(){ for (var i=0;i<arguments.length;i++){
        if (e.__classes.indexOf(arguments[i]) < 0) e.__classes.push(arguments[i]); } e.__sync(); },
    remove: function(){ for (var i=0;i<arguments.length;i++){
        var k = e.__classes.indexOf(arguments[i]); if (k >= 0) e.__classes.splice(k,1); } e.__sync(); },
    contains: function(c){ return e.__classes.indexOf(c) >= 0; },
    toggle: function(c, force){
      var on = (force === undefined) ? (e.__classes.indexOf(c) < 0) : !!force;
      on ? e.classList.add(c) : e.classList.remove(c); return on; }
  };
  e.__classes = [];
  e.__sync = function(){ e.className = e.__classes.join(' '); };
  e.addEventListener = function(type, fn){
    (e.__listeners[type] = e.__listeners[type] || []).push(fn);
  };
  e.removeEventListener = function(type, fn){
    var a = e.__listeners[type] || [];
    var i = a.indexOf(fn); if (i >= 0) a.splice(i, 1);
  };
  e.appendChild = function(c){ c.parent = e; e.children.push(c); return c; };
  e.append = function(){ for (var i=0;i<arguments.length;i++) e.appendChild(arguments[i]); };
  e.querySelector = function(){ return e.children[0] || __el('div',''); };
  e.querySelectorAll = function(){ return e.children.slice(); };
  e.focus = function(){ __log.push('focus:' + e.id); };
  e.getBoundingClientRect = function(){ return {height: e.__height || 0, width: 600,
                                                top: 0, left: 0}; };
  e.scrollHeight = 0;
  e.__fire = function(type, ev){
    // A disabled control receives no input events in a browser, so firing one here
    // would let a test drive a button no user could press -- a green test over a dead
    // control, which is the false pass this harness exists to prevent. Input events
    // only: a disabled element still takes programmatic events like `change` fired by
    // the page's own code, and notifications are not routed through here at all.
    if (e.disabled && (type === 'click' || type === 'mousedown' || type === 'mouseup'
                       || type === 'keydown' || type === 'keyup' || type === 'input')){
      return 0;
    }
    (e.__listeners[type] || []).forEach(function(fn){
      try { fn(ev || {target: e, type: type}); }
      catch (err){ __errors.push(e.id + '/' + type + ': ' + (err && err.message || err)); }
    });
    return (e.__listeners[type] || []).length;
  };
  return e;
}

var __byId = {};
function __get(id){
  if (!__byId[id]) __byId[id] = __el('div', id);
  return __byId[id];
}

var document = {
  __el: __el,
  getElementById: function(id){ return __get(id); },
  createElement: function(tag){ return __el(tag, ''); },
  documentElement: __el('html', ''),
  body: __el('body', ''),
  addEventListener: function(t, fn){ document.body.addEventListener(t, fn); },
  removeEventListener: function(t, fn){ document.body.removeEventListener(t, fn); }
};
document.documentElement.setAttribute = function(k, v){ __log.push('attr:' + k + '=' + v); };
// The body's measured height follows its RENDERED CONTENT, because the page reports
// `document.body.getBoundingClientRect().height` and a test must be able to see that
// number FALL. Pinned at a constant, every size-changed notification carried the same
// value and the one bug this page has shipped twice -- a frame that grows and never
// shrinks, leaving a screenful of blank space -- could not be tested at all.
//
// It is a PROXY, not layout: a nominal height per visible element, where visible means
// no `hide` class and no `display:none` on the element or any ancestor. It has no
// notion of wrapping, of CSS, or of a real box. So it supports "did the reported height
// fall when rows went away", and nothing finer than that.
var __NOMINAL_PX = 20;
function __selfHidden(e){
  return !!(e && ((e.classList && e.classList.contains('hide'))
                  || (e.style && e.style.display === 'none')));
}
function __subtree(e){
  if (__selfHidden(e)) return 0;
  var n = 1;
  for (var i = 0; i < e.children.length; i++) n += __subtree(e.children[i]);
  return n;
}
function __visibleUnits(){
  // Every id the markup declares, plus whatever has been appended to it at runtime.
  // An element counts only if neither it nor any ENCLOSING id'd element is hidden;
  // `__parents` comes from the markup's tag stack, because the stub parents nothing
  // itself. That is what lets hiding #form shorten the page by the six fields in it.
  var n = 0;
  Object.keys(__byId).forEach(function(id){
    var e = __byId[id];
    if (__selfHidden(e)) return;
    var ps = e.__parents || [];
    for (var i = 0; i < ps.length; i++){ if (__selfHidden(__get(ps[i]))) return; }
    n += __subtree(e);
  });
  return n;
}
Object.defineProperty(document.body, '__height', {
  get: function(){ return __visibleUnits() * __NOMINAL_PX; },
  configurable: true
});

var __winListeners = {};
var window = {
  addEventListener: function(type, fn){
    (__winListeners[type] = __winListeners[type] || []).push(fn);
  },
  removeEventListener: function(type, fn){
    var a = __winListeners[type] || []; var i = a.indexOf(fn); if (i >= 0) a.splice(i, 1);
  },
  matchMedia: function(){ return {matches: false}; },
  innerWidth: 1200, innerHeight: 800
};
function __fireWindow(type, data){
  var n = 0;
  (__winListeners[type] || []).forEach(function(fn){
    n++;
    try { fn({data: data, source: null, type: type}); }
    catch (err){ __errors.push('window/' + type + ': ' + (err && err.message || err)); }
  });
  return n;
}

var parent = {postMessage: function(msg){ __posted.push(msg); }};
var performance = {now: function(){ return 1234.5; }};
var navigator = {language: 'en-US', maxTouchPoints: 0, userAgent: 'harness'};
var __timers = [];
function setTimeout(fn, ms){ __timers.push({fn: fn, ms: ms}); return __timers.length; }
function clearTimeout(){ }
function requestAnimationFrame(fn){ __timers.push({fn: fn, ms: 0}); }
// Timers are QUEUED and not run, so an rpc timeout cannot fire spuriously mid-test.
// A test that wants the timeout branch calls this.
function __runTimers(){
  var due = __timers; __timers = [];
  due.forEach(function(t){
    try { t.fn(); } catch (err){ __errors.push('timer: ' + (err && err.message || err)); }
  });
  return due.length;
}

// A Promise that settles SYNCHRONOUSLY. The engine's own promises queue microtasks that
// run only after the current script finishes -- and this program returns its result
// inside that script, so nothing a .then callback did was ever observable. That made the
// entire success path of any proxied write untestable: the reply arrives, the handler
// runs, and the harness reports the state from before it. Measured.
//
// The pages use only `new Promise`, `.then`, `.catch` and `Promise.resolve/reject` -- no
// async/await, no Promise.all -- so a minimal implementation covers them. Settling
// synchronously changes callback ORDERING relative to a browser; a test that depends on
// interleaving between two pending chains is therefore not trustworthy here.
function __SyncPromise(executor){
  var self = this;
  self.__state = 'pending'; self.__value = undefined; self.__cbs = [];
  function settle(state, value){
    if (self.__state !== 'pending') return;
    if (state === 'fulfilled' && value && typeof value.then === 'function'){
      value.then(function(v){ settle('fulfilled', v); },
                 function(e){ settle('rejected', e); });
      return;
    }
    self.__state = state; self.__value = value;
    var cbs = self.__cbs; self.__cbs = [];
    cbs.forEach(function(cb){ cb(); });
  }
  try { executor(function(v){ settle('fulfilled', v); },
                 function(e){ settle('rejected', e); }); }
  catch (err){ settle('rejected', err); }
}
__SyncPromise.prototype.then = function(onF, onR){
  var self = this;
  return new __SyncPromise(function(res, rej){
    function run(){
      try {
        if (self.__state === 'fulfilled'){
          res(onF ? onF(self.__value) : self.__value);
        } else if (onR){
          res(onR(self.__value));
        } else {
          rej(self.__value);
        }
      } catch (err){ rej(err); }
    }
    self.__state === 'pending' ? self.__cbs.push(run) : run();
  });
};
__SyncPromise.prototype.catch = function(onR){ return this.then(null, onR); };
__SyncPromise.resolve = function(v){ return new __SyncPromise(function(r){ r(v); }); };
__SyncPromise.reject = function(e){ return new __SyncPromise(function(_, r){ r(e); }); };
var Promise = __SyncPromise;
"""


#: `<tag ... id="x" ...>` -- enough to find the element and read its own attributes.
TAG_WITH_ID = re.compile(r"<(\w+)\b([^>]*\bid=\"([\w-]+)\"[^>]*)>", re.S)
ATTR = re.compile(r'(\w[\w-]*)\s*=\s*"([^"]*)"')


#: Elements that never contain anything, so they must not push onto the tag stack.
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr"}
ANY_TAG = re.compile(r"<(/?)(\w+)([^>]*)>", re.S)
ID_ATTR = re.compile(r'\bid="([\w-]+)"')


def _ancestry(html: str) -> dict[str, list[str]]:
    """For each id in the markup, the ids enclosing it, outermost first.

    The stub creates elements on demand and never parents them, so `document.body` has
    no children and nothing can tell that `#title` sits inside `#form`. That matters for
    one thing, and it is the thing worth testing: when `#form` is hidden the page is
    SHORTER, and a height proxy blind to the nesting reports no change. A tag stack over
    the markup recovers it for the ids, which is all the stub ever addresses.
    """
    out: dict[str, list[str]] = {}
    stack: list[str | None] = []
    for closing, tag, attrs in ANY_TAG.findall(html):
        ident = ID_ATTR.search(attrs)
        if closing:
            if stack:
                stack.pop()
            continue
        if ident:
            out[ident.group(1)] = [i for i in stack if i]
        if tag.lower() not in VOID and not attrs.rstrip().endswith("/"):
            stack.append(ident.group(1) if ident else None)
    return out


def seeds_from_markup(html: str) -> dict[str, dict]:
    """Every id the page's own HTML declares, with the initial state it declares.

    Without this the stub invents every element with `disabled:false`, and a button the
    markup ships DISABLED reads as enabled -- which is the one thing a test about a
    disabled button must not get wrong. Bare attributes (`disabled`, `checked`) carry no
    value in HTML, so they are matched separately from the quoted ones.
    """
    out: dict[str, dict] = {}
    for tag, attrs, ident in TAG_WITH_ID.findall(html):
        quoted = dict(ATTR.findall(attrs))
        out[ident] = {
            "tag": tag,
            "value": quoted.get("value", ""),
            "cls": quoted.get("class", ""),
            "disabled": re.search(r"\bdisabled\b(?!\s*=)", attrs) is not None,
            "checked": re.search(r"\bchecked\b(?!\s*=)", attrs) is not None,
        }
    for ident, parents in _ancestry(html).items():
        if ident in out:
            out[ident]["parents"] = parents
    return out


def _driver(page_script: str, seeds: dict[str, dict], steps: str) -> str:
    """The whole program: shim, the page's own script, then the test's steps."""
    lines = []
    for ident, spec in seeds.items():
        lines.append(
            f"(function(){{ var e = __get({json.dumps(ident)});"
            f" e.__seeded = true; e.tagName = {json.dumps(spec['tag'].upper())};"
            f" e.value = {json.dumps(spec['value'])};"
            f" e.disabled = {str(spec['disabled']).lower()};"
            f" e.checked = {str(spec['checked']).lower()};"
            + (f" e.classList.add.apply(null, {json.dumps(spec['cls'].split())});"
               if spec["cls"].strip() else "")
            + f" e.__parents = {json.dumps(spec.get('parents') or [])};"
            + " }());")
    seeds_js = "\n".join(lines)
    return (
        SHIM
        + "\n" + seeds_js
        + "\n/* ---- the page's own script ---- */\n"
        + "var __pageError = null;\n"
        + "try {\n" + page_script + "\n} catch (e) { __pageError = String(e && e.stack || e); }\n"
        + "\n/* ---- the test's steps ---- */\n"
        + "var __result = {};\n"
        + "try {\n" + steps + "\n} catch (e) { __result.stepError = String(e && e.stack || e); }\n"
        + "__result.pageError = __pageError;\n"
        + "__result.errors = __errors;\n"
        # Only if the steps did not claim the name. These are set AFTER the steps run, so
        # they used to silently overwrite a caller's own `__result.posted` -- a test that
        # collected the posted tool-call arguments read back a list of method names and
        # still passed its assertions by accident.
        + "if (__result.posted === undefined) __result.posted = "
          "__posted.map(function(m){ return m && m.method || '(reply)'; });\n"
        + "__result.postedMethods = __posted.map(function(m){ return m && m.method || '(reply)'; });\n"
        + "__result.unseeded = Object.keys(__byId).filter(function(k){ return !__byId[k].__seeded; });\n"
    )


def run(html: str, steps: str) -> dict:
    """Execute `html`'s script, run `steps`, and return the `__result` object.

    `steps` is JavaScript. It may touch anything the shim exposes: `__get(id)` for an
    element, `el.__fire(type, event)` to dispatch, `__fireWindow(type, data)` for a
    host message, `__posted` for what the page sent the host. Assign what the test
    needs to `__result`.

    The returned `unseeded` list is the typo detector: an id the SCRIPT touched that the
    page's own MARKUP does not declare. `$(\'ttile\')` lands there instead of silently
    working against an element the stub invented.
    """
    kind, exe = engine()
    blocks = SCRIPT.findall(html)
    if not blocks:
        raise AssertionError("no <script> body in the page")
    program = _driver("\n".join(blocks), seeds_from_markup(html), steps)

    if kind == "node":
        # The page is a classic script that declares `var document` etc. In node those
        # collide with the real globals, so the whole program runs inside a function.
        program = ("(function(){\n" + program
                   + "\nconsole.log(JSON.stringify(__result));\n})();\n")
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
            fh.write(program)
            path = fh.name
        try:
            done = subprocess.run([exe, path], capture_output=True, text=True, timeout=60)
            if done.returncode != 0:
                raise AssertionError(f"node failed: {done.stderr.strip()[:2000]}")
            return json.loads(done.stdout.strip().splitlines()[-1])
        finally:
            Path(path).unlink(missing_ok=True)

    # JavaScriptCore via JXA. The program is read from a file rather than passed with
    # -e, which has a length limit these pages exceed.
    program = ("(function(){\n" + program
               + "\nreturn JSON.stringify(__result);\n})();\n")
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as fh:
        fh.write(program)
        path = fh.name
    try:
        jxa = (
            "ObjC.import('Foundation');\n"
            f"var p = {json.dumps(path)};\n"
            "var s = ObjC.unwrap($.NSString."
            "stringWithContentsOfFileEncodingError(p, $.NSUTF8StringEncoding, null));\n"
            "var out;\n"
            "try { out = eval(s); } catch (e) { out = JSON.stringify("
            "{harnessError: String(e && e.message || e)}); }\n"
            "out\n"
        )
        done = subprocess.run([exe, "-l", "JavaScript", "-e", jxa],
                              capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            raise AssertionError(f"osascript failed: {done.stderr.strip()[:2000]}")
        return json.loads(done.stdout.strip())
    finally:
        Path(path).unlink(missing_ok=True)
