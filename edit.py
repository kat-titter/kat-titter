#!/usr/bin/env python3
"""Bullet-by-bullet editor for the resume, CV and variants: `python3 edit.py` then open http://localhost:8790.

Click any bullet, skills row, project line or description to edit it in the print layout, with each page's height and
every wrapped one-line bullet flagged live (the same budget as measure_fit.py). Save writes the edit back into the HTML
source (only the changed lists are rewritten, so a git diff shows just your words), then renders the PDF with headless
Chrome and copies it to ~/Documents/resume/ when macOS lets this process
replace the file there (the app's preview pane does not; a Terminal run may). The file as it was goes to
.edit-backups/ first.
"""
import hashlib, html, json, re, shutil, subprocess, sys, threading, time
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from measure_fit import CH, print_layout

ROOT = Path(__file__).resolve().parent  # absolute, so the PDF route works from any working directory
PORT = 8790  # one past the 878x studio ports, out of their way
HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}  # any other Host or Origin is refused (DNS rebinding)
STEP_S = 120  # each of Chrome, measure_fit and check_refs; a hung step must not hold the save lock forever
SAVING = threading.Lock()  # one save at a time, so the version check and the write cannot interleave
OUT = Path.home() / "Documents/resume"
# What is editable: (tag, parent tag, parent class) for list items, (tag, own class) for single blocks.
LISTS = {("li", "ul", "b"), ("p", "div", "skills")}  # items here can also be added, deleted and moved
ITEMS = {("li", "ol", "cites")}  # numbered by check_refs.py, so text edits only
SINGLES = {("span", "title"), ("p", "desc")}
VOID = {"br", "img", "meta", "link", "input", "hr", "source", "wbr", "col", "area", "base", "embed", "param", "track"}


def pdf_name(f):
    """resume.html -> Katherine_Titterton_Resume.pdf; resume_bluedot.html -> the existing ..._BlueDot.pdf if there is one."""
    stem = Path(f).stem
    if stem == "cv":
        return "Katherine_Titterton_CV.pdf"
    parts = stem.split("_")[1:]
    want = "_".join(["Katherine_Titterton_Resume"] + [p.capitalize() for p in parts]) + ".pdf"
    for p in ROOT.glob("Katherine_Titterton_Resume*.pdf"):  # keep an existing file's casing (BlueDot)
        if p.name.lower() == want.lower():
            return p.name
    return want


class Spans(HTMLParser):
    """Find the source offsets of every editable element and of each list that holds them."""

    def __init__(self, src):
        super().__init__(convert_charrefs=False)
        self.src, self.stack, self.units, self.lists = src, [], [], {}
        self.line_at = [0] + [m.end() for m in re.finditer("\n", src)]

    def off(self):
        line, col = self.getpos()
        return self.line_at[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        cls = (dict(attrs).get("class") or "").split()
        start = self.off()
        node = {"tag": tag, "cls": cls, "start": start, "inner": start + len(self.get_starttag_text()), "kind": None}
        parent = self.stack[-1] if self.stack else None
        for t, pt, pc in LISTS | ITEMS:
            if tag == t and parent and parent["tag"] == pt and pc in parent["cls"]:
                node["kind"] = "list" if (t, pt, pc) in LISTS else "item"
                node["list"] = parent["start"]
                if node["kind"] == "list":
                    self.lists.setdefault(parent["start"], {"start": parent["inner"], "items": []})
        if any(tag == t and c in cls for t, c in SINGLES):
            node["kind"] = "single"
        self.stack.append(node)

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        while self.stack:
            node = self.stack.pop()
            if node["tag"] == tag:
                break
        else:
            return
        end = self.off()
        node["end_inner"], node["end"] = end, end + len(f"</{tag}>")
        if node.get("list") in self.lists and node["kind"] == "list":
            self.lists[node["list"]]["items"].append(node)
        if node["kind"]:
            self.units.append(node)
        if node["start"] in self.lists:  # the list itself closed
            self.lists[node["start"]]["end"] = end


def parse(src):
    p = Spans(src)
    p.feed(src)
    p.close()
    units = sorted(p.units, key=lambda u: u["start"])
    # A bullet holding a sub-list is not itself editable (its sub-bullets are), and its list keeps its order: text edits only.
    outer = [u for u in units if any(u["start"] < v["start"] and v["end"] <= u["end"] for v in units)]
    for u in outer:
        p.lists.pop(u.get("list"), None)
    for u in units:
        if u["kind"] == "list" and u["list"] not in p.lists:
            u["kind"] = "item"
    return [u for u in units if u not in outer], p.lists


def version(src):
    """A token for the exact text a page was built from: a save is refused unless the file still holds that text."""
    return hashlib.sha256(src.encode()).hexdigest()[:16]


def served(f):
    """The file in print layout with data-ek on each editable element and the editor attached; nothing here is saved."""
    src = (ROOT / f).read_text(encoding="utf-8")
    units, _ = parse(src)
    out = src
    for k, u in sorted(enumerate(units), key=lambda x: -x[1]["start"]):
        at = u["inner"] - 1  # just before '>' of the start tag
        extra = f' data-ek="{k}" data-kind="{u["kind"]}"' + (f' data-list="{u["list"]}"' if u["kind"] == "list" else "")
        out = out[:at] + extra + out[at:]
    out = print_layout(out)
    boot = f"<script>window.EDIT={json.dumps({'file': f, 'mtime': version(src), 'files': files(), 'pdf': pdf_name(f)})}</script>"
    return out.replace("</body>", boot + EDITOR + "</body>")


def files():
    return ["resume.html", "cv.html"] + sorted(p.name for p in ROOT.glob("resume_*.html"))


def clean(inner):
    """contenteditable leftovers out: a trailing <br>, &nbsp; between words, the editor's own attributes."""
    inner = re.sub(r"(&nbsp;|\u00a0)(?= |$)|(?<= )(&nbsp;|\u00a0)", " ", inner)  # typed double or trailing spaces
    inner = re.sub(r"(<br\s*/?>|\s|&nbsp;)+$", "", inner)
    own = r' (contenteditable|data-ek|data-kind|data-list|spellcheck)="[^"]*"'
    return re.sub(r"<[^>]*>", lambda m: re.sub(own, "", m.group(0)), inner).strip()  # inside tags only: text may say spellcheck="false"


def blank(inner):
    """True when nothing readable is left: no text, only tags such as an empty <i></i> or a <br>."""
    return not html.unescape(re.sub(r"<[^>]*>", "", clean(inner))).strip()


def keep(src, u, inner):
    """The new text, or the source's own bytes when only the browser's whitespace differs."""
    old = src[u["inner"]:u["end_inner"]]
    return old if clean(old) == clean(inner) else clean(inner)


def save(f, mtime, edits, lists):
    """edits: {ek: inner html}; lists: {list id: [ek or null, inner html, class]} for lists whose items changed.

    An emptied bullet is deleted; an emptied line of any other kind is refused rather than written blank.
    """
    with SAVING:
        return _save(f, mtime, edits, lists)


def _save(f, mtime, edits, lists):
    path = ROOT / f
    src = path.read_text(encoding="utf-8")
    if version(src) != mtime:
        return {"ok": False, "msg": f"{f} changed on disk since you opened it: reload to get the new text first."}
    units, spans = parse(src)
    patches = []  # (start, end, text), applied from the end
    in_lists = {int(k) for k in lists}
    for k, inner in edits.items():
        u = units[int(k)]
        if u["kind"] == "list" and u["list"] in in_lists:
            continue  # rebuilt with its list below
        if blank(inner):
            if u["kind"] != "list":
                return {"ok": False, "msg": "a project line, description or citation cannot be empty: type its text or undo"}
            start = len(src[:u["start"]].rstrip(" \t"))  # the bullet and the indent before it
            patches.append((start - (src[start - 1:start] == "\n"), u["end"], ""))
            continue
        patches.append((u["inner"], u["end_inner"], keep(src, u, inner)))
    for lid, items in lists.items():
        sp = spans[int(lid)]
        old = sp["items"]
        body = src[sp["start"]:sp["end"]]
        between = [src[a["end"]:b["start"]] for a, b in zip([{"end": sp["start"]}] + old, old + [{"start": sp["end"]}])]
        if any(x.strip() for x in between):  # rebuilding would drop it
            return {"ok": False, "msg": "this list holds a comment or other markup between bullets: move bullets in the HTML itself"}
        lead = re.match(r"\s*", body).group(0)
        tail = re.search(r"\s*$", body).group(0)
        sep = src[old[0]["end"]:old[1]["start"]] if len(old) > 1 else lead or "\n"
        tag = old[0]["tag"]
        parts = []
        for ek, inner, cls in items:
            if blank(inner):
                continue  # emptied = deleted
            if ek is not None:
                u = units[int(ek)]
                start_tag = src[u["start"]:u["inner"]]
            else:
                start_tag = f'<{tag} class="{cls}">' if cls else f"<{tag}>"
            parts.append(f"{start_tag}{keep(src, units[int(ek)], inner) if ek is not None else clean(inner)}</{tag}>")
        patches.append((sp["start"], sp["end"], lead + sep.join(parts) + tail if parts else lead.rstrip(" ") + tail))
    for a, b, text in sorted(patches, reverse=True):
        src = src[:a] + text + src[b:]
    backup = ROOT / ".edit-backups"  # git-ignored; inside the repo because a preview-launched server cannot write ~/Documents
    backup.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, backup / f"{path.stem}.{time.strftime('%Y%m%d-%H%M%S')}.{time.time_ns() % 10**9:09d}.html")
    if version(path.read_text(encoding="utf-8")) != mtime:  # changed while this save was being built
        return {"ok": False, "msg": f"{f} changed on disk during the save: nothing written; reload and redo the edit."}
    path.write_text(src, encoding="utf-8")
    try:  # the HTML is saved: a PDF problem is reported, never turned into a failed save
        out = render(f)
    except Exception as e:
        out = {"pdf_msg": f"PDF step failed ({type(e).__name__}: {e})"}
    return {"ok": True, "mtime": version(src), **out}


def render(f):
    """Render the PDF next to the HTML (as build.sh does), copy it to ~/Documents/resume, and report pages and fit.

    Chrome writes to a temp file first, and only a whole PDF (header, pages, end marker) replaces the old one, so a failed render never leaves a
    blank PDF behind. The fit and reference checks are reported on their own: one failing hides nothing else.
    """
    pdf = ROOT / pdf_name(f)
    fresh = ROOT / f".{pdf.name}.new"
    fresh.unlink(missing_ok=True)
    try:
        r = subprocess.run([CH, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={fresh}",
                            (ROOT / f).as_uri()], capture_output=True, timeout=STEP_S)
    except subprocess.TimeoutExpired:
        fresh.unlink(missing_ok=True)
        return {"pdf_msg": f"Chrome timed out after {STEP_S} s; the old PDF is kept"}
    data = fresh.read_bytes() if fresh.exists() else b""
    pages = len(re.findall(rb"/Type\s*/Page[^s]", data))
    if r.returncode or not data.startswith(b"%PDF") or b"%%EOF" not in data[-1024:] or not pages:
        fresh.unlink(missing_ok=True)
        return {"pdf_msg": f"Chrome wrote no PDF (exit {r.returncode}); the old PDF is kept"}
    fresh.replace(pdf)
    try:  # bytes only: copying macOS metadata onto an existing file in ~/Documents can be refused
        OUT.mkdir(parents=True, exist_ok=True)
        tmp = OUT / f".{pdf.name}.new"  # a new file then a rename: macOS may refuse an overwrite in place
        shutil.copyfile(pdf, tmp)
        tmp.replace(OUT / pdf.name)
        copied = str(OUT / pdf.name)
    except OSError as e:
        try:
            (OUT / f".{pdf.name}.new").unlink(missing_ok=True)
        except OSError:
            pass
        copied = f"not copied to {OUT} ({e.strerror})"
    out = {"pdf": pdf.name, "pages": pages, "fit": "", "copied": copied}
    if f.startswith("resume"):
        r = check([str(ROOT / "measure_fit.py"), f])
        out["fit"] = r.stdout.strip().split(": ", 1)[-1] if r.returncode in (0, 1) and r.stdout.strip() else \
            f"fit check FAILED to run ({r.stderr.strip()[-120:] or f'exit {r.returncode}'})"
    r = check([str(ROOT / "check_refs.py")])
    out["refs_ok"], out["refs"] = r.returncode == 0, (r.stdout + r.stderr).strip()[-300:]
    return out


def check(args):
    """Run one of the repo's check scripts; a timeout comes back as a failed run, not an exception."""
    try:
        return subprocess.run([sys.executable] + args, capture_output=True, text=True, cwd=ROOT, timeout=STEP_S)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, -1, "", f"timed out after {STEP_S} s")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="text/html; charset=utf-8"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def foreign(self):
        """True for a request from any page but the editor's own (a rebound DNS name, another site's fetch)."""
        origin = self.headers.get("Origin")
        return self.headers.get("Host") not in HOSTS or (origin is not None and origin.split("//")[-1] not in HOSTS)

    def do_GET(self):
        if self.foreign():
            return self.send(403, "forbidden", "text/plain")
        p = self.path.split("?")[0].lstrip("/")
        if p in ("", "edit"):
            p = "resume.html"
        if p in files():
            return self.send(200, served(p))
        f = (ROOT / p).resolve()
        if f.is_file() and ROOT in f.parents and f.suffix in {".pdf", ".svg", ".png"}:
            ctype = {".pdf": "application/pdf", ".svg": "image/svg+xml", ".png": "image/png"}[f.suffix]
            return self.send(200, f.read_bytes(), ctype)
        self.send(404, "not found", "text/plain")

    def do_POST(self):
        if self.foreign():
            return self.send(403, json.dumps({"ok": False, "msg": "forbidden"}), "application/json")
        if self.path != "/save":
            return self.send(404, "not found", "text/plain")
        try:
            d = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
            if d.get("file") not in files():
                return self.send(400, json.dumps({"ok": False, "msg": "unknown file"}), "application/json")
            r = save(d["file"], d["mtime"], d.get("edits", {}), d.get("lists", {}))
        except Exception as e:  # report, keep the server up
            r = {"ok": False, "msg": f"{type(e).__name__}: {e}"}
        self.send(200, json.dumps(r), "application/json")


EDITOR = r"""
<style>
@media screen{
  body{background:#e4e4e4; padding-top:44px;}
  .webnav{display:none!important}
  .page{background:#fff; margin:14px auto 22px; box-shadow:0 1px 6px rgba(0,0,0,.15); position:relative}
  [data-ek]{cursor:text; border-radius:2px; outline:1px solid transparent; outline-offset:1px; transition:outline-color .1s}
  [data-ek]:hover{outline-color:#c8c8c8}
  [data-ek][contenteditable]{outline:1.5px solid #ec3c6e; background:#fff7f9}
  [data-ek].dirty{background:#fff3c4}
  [data-ek].wrap,.entry-head.wrap{box-shadow:-6px 0 0 -3px #ec3c6e}
  [data-kind=list]{position:relative}
  [data-kind=list]::after{content:"⠿"; position:absolute; left:-30px; top:0; width:16px; text-align:center; color:#bbb;
    cursor:grab; opacity:0; font-size:12px; user-select:none}
  [data-kind=list]:hover::after{opacity:1}
  [data-kind=list].dragging{opacity:.35}
  #ebar{position:fixed; top:0; left:0; right:0; height:40px; z-index:9; display:flex; align-items:center; gap:14px;
    padding:0 14px; background:#1a1a1a; color:#ddd; font:12px "IBM Plex Mono",Menlo,monospace}
  #ebar select,#ebar button{font:inherit; background:#2c2c2c; color:#eee; border:1px solid #555; border-radius:3px; padding:4px 9px}
  #ebar button{cursor:pointer} #ebar button.go{background:#ec3c6e; border-color:#ec3c6e; color:#fff}
  #ebar button:disabled{opacity:.45; cursor:default}
  #ebar .k{color:#888} #ebar .over{color:#ff8aa8} #ebar .okc{color:#9fd8a8}
  #emsg{margin-left:auto; white-space:nowrap; overflow:hidden; text-overflow:ellipsis}
  .pgauge{position:absolute; top:-15px; right:0; font:11px "IBM Plex Mono",Menlo,monospace; color:#666}
  .pgauge.over{color:#c2185b; font-weight:500}
}
</style>
<div id="ebar">
  <select id="efile"></select>
  <span id="estat" class="k">no edits</span>
  <span id="efit"></span>
  <button id="esave" class="go" disabled>Save HTML + PDF <span class="k" style="color:#fbd">⌘S</span></button>
  <a id="epdf" target="_blank" style="color:#ddd">PDF</a>
  <span id="emsg" class="k">click to edit · drag ⠿ or ⌥↑↓ to move · ⏎ new · empty + ⌫ deletes · esc done</span>
</div>
<script>
(()=>{
const E=window.EDIT, BUDGET=1052, ROW=20, $=s=>document.querySelector(s);
const sel=$('#efile'); E.files.forEach(f=>sel.add(new Option(f,f,false,f===E.file)));
$('#esave').onclick=()=>save();
sel.onchange=()=>{ if(!dirty()||confirm('Discard unsaved edits?')) location.href='/'+sel.value; else sel.value=E.file; };
$('#epdf').href='/'+E.pdf;
const orig=new Map(); document.querySelectorAll('[data-ek]').forEach(el=>orig.set(el.dataset.ek,el.innerHTML));
const listOrig={}; document.querySelectorAll('[data-kind=list]').forEach(el=>(listOrig[el.dataset.list]??=[]).push(el.dataset.ek));
const touchedLists=new Set();
const dirty=()=>document.querySelectorAll('.dirty').length+touchedLists.size;
function lines(el){ // count the rendered lines of an element's text
  const r=document.createRange(); r.selectNodeContents(el);
  return new Set([...r.getClientRects()].filter(x=>x.width>1).map(x=>Math.round(x.bottom))).size; }
function measure(){
  document.querySelectorAll('.page').forEach((p,i)=>{
    let g=p.querySelector(':scope>.pgauge'); if(!g){g=document.createElement('div');g.className='pgauge';p.prepend(g);}
    g.style.display='none'; const h=Math.round(p.getBoundingClientRect().height); g.style.display='';
    g.textContent=`page ${i+1} · ${h} / ${BUDGET}px`+(h>BUDGET?` · ${h-BUDGET}px over`:` · ${BUDGET-h}px free`);
    g.classList.toggle('over',h>BUDGET); });
  let wraps=0;
  document.querySelectorAll('.page.first [data-kind=list], .page.first .entry-head [data-ek]').forEach(el=>{
    const max=el.classList.contains('two')?2:1, w=el.tagName!=='SPAN'&&lines(el)>max; el.classList.toggle('wrap',w); wraps+=w; });
  document.querySelectorAll('.page.first .entry-head').forEach(h=>{ const w=h.getBoundingClientRect().height>ROW; h.classList.toggle('wrap',w); wraps+=w; });
  const over=[...document.querySelectorAll('.pgauge.over')].length;
  $('#efit').innerHTML=(over||wraps)?`<span class=over>${over?over+' page over':''}${over&&wraps?' · ':''}${wraps?wraps+' bullet'+(wraps>1?'s':'')+' wrapped':''}</span>`:document.querySelector('.page')?'<span class=okc>fits</span>':'<span class=k>no fixed pages</span>';
  const n=dirty(); $('#estat').textContent=n?`${n} unsaved`:'no edits'; $('#esave').disabled=!n;
}
function mark(el){ if(!el.dataset.ek.startsWith('n')) el.classList.toggle('dirty',el.innerHTML!==orig.get(el.dataset.ek)); measure(); }
let saving=false;  // no editing while a save is in flight: the reload after it would drop those keys
function edit(el){ if(saving||el.isContentEditable) return; el.contentEditable='true'; el.spellcheck=true; el.focus(); }
document.addEventListener('click',e=>{
  const el=e.target.closest('[data-ek]'); if(!el) return;
  if(e.target.closest('a')&&!el.isContentEditable) e.preventDefault();
  edit(el); });
document.addEventListener('focusout',e=>{ const el=e.target.closest?.('[data-ek]'); if(el){ el.removeAttribute('contenteditable'); mark(el);} });
document.addEventListener('input',e=>{ const el=e.target.closest('[data-ek]'); if(el) mark(el); });
document.addEventListener('paste',e=>{ if(!e.target.closest?.('[data-ek]')) return; e.preventDefault();
  document.execCommand('insertText',false,(e.clipboardData.getData('text/plain')||'').replace(/\s+/g,' ')); });
let nid=0;
document.addEventListener('keydown',e=>{
  if((e.metaKey||e.ctrlKey)&&e.key==='s'){ e.preventDefault(); save(); return; }
  const el=e.target.closest?.('[data-ek]'); if(!el||saving) return;
  if(e.key==='Escape'){ el.blur(); return; }
  if(e.key==='Enter'){ e.preventDefault();
    if(el.dataset.kind!=='list') { el.blur(); return; }
    const n=document.createElement(el.tagName); n.dataset.ek='n'+(nid++); n.dataset.kind='list'; n.dataset.list=el.dataset.list;
    if(el.className.replace(/\b(dirty|wrap)\b/g,'').trim()==='two') {} // a new bullet is one line unless you add the class
    el.after(n); touchedLists.add(el.dataset.list); edit(n); measure(); return; }
  if(el.dataset.kind==='list'&&e.altKey&&(e.key==='ArrowUp'||e.key==='ArrowDown')){ e.preventDefault();
    const sib=e.key==='ArrowUp'?el.previousElementSibling:el.nextElementSibling;
    if(sib&&sib.dataset.list===el.dataset.list){ e.key==='ArrowUp'?sib.before(el):sib.after(el); touchedLists.add(el.dataset.list); el.focus(); measure(); }
    return; }
  if(e.key==='Backspace'&&el.dataset.kind==='list'&&!el.textContent.trim()){ e.preventDefault();
    const prev=el.previousElementSibling; touchedLists.add(el.dataset.list); el.remove(); if(prev?.dataset.ek) edit(prev); measure(); }
});
// drag to reorder: grab a bullet by the ⠿ in its left margin (or anywhere on it while not editing)
let dragged=null;
const armDrag=el=>{ el.draggable=true; };
document.querySelectorAll('[data-kind=list]').forEach(armDrag);
new MutationObserver(ms=>ms.forEach(m=>m.addedNodes.forEach(n=>n.dataset?.kind==='list'&&armDrag(n)))).observe(document.body,{childList:true,subtree:true});
let dragFrom=null;  // where the bullet sat when the drag began, to put it back if the drag is cancelled
document.addEventListener('dragstart',e=>{ const el=e.target.closest?.('[data-kind=list]');
  if(!el||saving||el.isContentEditable){ if(el) e.preventDefault(); return; }
  dragged=el; dragFrom={box:el.parentElement, next:el.nextSibling}; el.classList.add('dragging');
  e.dataTransfer.effectAllowed='move'; e.dataTransfer.setData('text/plain',''); });
document.addEventListener('dragover',e=>{ if(!dragged||!dragged.parentElement.contains(e.target)) return;
  e.preventDefault(); e.dataTransfer.dropEffect='move';  // anywhere in its own list is a valid drop
  const el=e.target.closest?.('[data-kind=list]');
  if(!el||el===dragged||el.dataset.list!==dragged.dataset.list) return;
  const r=el.getBoundingClientRect(); (e.clientY<r.top+r.height/2)?el.before(dragged):el.after(dragged); });
document.addEventListener('drop',e=>{ if(dragged) e.preventDefault(); });
document.addEventListener('dragend',e=>{ if(!dragged) return; dragged.classList.remove('dragging');
  if(e.dataTransfer?.dropEffect!=='move') dragFrom.box.insertBefore(dragged,dragFrom.next);  // Esc or dropped outside: undo
  const ids=[...document.querySelectorAll(`[data-list="${dragged.dataset.list}"]`)].map(x=>x.dataset.ek).join();
  if(ids!==listOrig[dragged.dataset.list].join()) touchedLists.add(dragged.dataset.list); else touchedLists.delete(dragged.dataset.list);
  dragged=null; dragFrom=null; measure(); });
async function save(){
  if(!dirty()) return;
  document.activeElement?.blur?.();
  const edits={}; document.querySelectorAll('.dirty').forEach(el=>edits[el.dataset.ek]=el.innerHTML);
  const lists={}; touchedLists.forEach(id=>{ const items=[...document.querySelectorAll(`[data-list="${id}"]`)];
    lists[id]=items.map(el=>[el.dataset.ek.startsWith('n')?null:el.dataset.ek, el.innerHTML, el.dataset.ek.startsWith('n')?'':null]); });
  saving=true; $('#esave').disabled=true; $('#emsg').textContent='saving, rendering PDF…'; $('#emsg').className='k';
  let r; try{ r=await (await fetch('/save',{method:'POST',body:JSON.stringify({file:E.file,mtime:E.mtime,edits,lists})})).json(); }
  catch(err){ r={ok:false,msg:'the editor server did not answer: is edit.py still running?'}; }
  if(!r.ok){ saving=false; $('#emsg').textContent=r.msg; $('#emsg').className='over'; measure(); return; }
  const pdf=r.pdf?`${r.pdf} (${r.pages} pages)`:(r.pdf_msg||'no PDF');
  const copied=!r.copied?'':r.copied.startsWith('/')?' · copied to ~/Documents/resume':' · '+r.copied;
  const refs=r.refs_ok===false?' · REFERENCES BROKEN: '+r.refs:'';
  sessionStorage.setItem('emsg',`saved ${E.file} → ${pdf}${r.fit?' · '+r.fit:''}${refs}${copied}`);
  document.querySelectorAll('.dirty').forEach(el=>el.classList.remove('dirty')); touchedLists.clear();
  location.reload();  // at once: the page must show the saved file before anything else is typed
}
const last=sessionStorage.getItem('emsg'); if(last){ sessionStorage.removeItem('emsg'); $('#emsg').textContent=last; $('#emsg').className=/OVER|FAILED|no PDF|timed out|not copied|failed|BROKEN/.test(last)?'over':'okc'; }
window.addEventListener('beforeunload',e=>{ if(dirty()) e.preventDefault(); });
document.fonts.ready.then(measure); measure();
})();
</script>
"""

if __name__ == "__main__":
    print(f"resume editor on http://localhost:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
