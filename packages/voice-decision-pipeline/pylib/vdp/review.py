"""The local review page: `voice-decision-pipeline review` (PLAN §2.3).

The jobs on it, all the owner's:
  - audiences: pick the audience of each Slack conversation the hand-written
    list leaves open (PLAN §3.2: group DMs outside the senior set). Saved to
    the inputs; the Slack extract and anonymise then run again.
  - names: mark each single word only spaCy took for a person a name or not
    a name. A name is replaced everywhere at the next
    `anonymise`; not a name is never replaced.
  - case: mark a person whose single-word spelling is also an ordinary word
    "any case", so every spelling of theirs matches in any case; unmarked,
    such a spelling matches only in its map case in the texts spaCy reads
    (PLAN §8.1).
  - mining: keep or strike each candidate client product, store or project
    name. Kept terms join the replacement list at the next `anonymise`; a
    keep struck later stops being replaced.
  - batches: read 50 anonymised items from one source, every replacement
    highlighted, and approve or reject the batch; stop a source once
    satisfied.
  - the voice build's checks under /voice (voicereview.py): the label
    check, second-model disagreements, blind pairs, the judge review and
    the validation report.
  - decision extraction's pages under /decisions (decisionsreview.py): the
    prompt and its approval, the passes' disagreements, the case check and
    the catch rate.

Served on 127.0.0.1 only, from this machine's state; real text appears on
the mining and leak pages because the page never leaves the machine. Every click is
written straight to state, so closing the tab loses nothing.
"""

import html
import json
import os
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import SOURCES, batches, inputs, leaks, state
from .anonymise import added_clients
from .record import flags

CSS = """
:root{--bg:#fbfaf7;--fg:#1d1c1a;--muted:#6b6862;--line:#e3e0d8;--card:#fff;
--mark:#ffe08a;--markfg:#1d1c1a;--ok:#1f7a3a;--bad:#a12a2a;--accent:#2f5d9b;--warn:#e0a526;--badgefg:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#1a1a18;--fg:#ecebe6;--muted:#a19d94;
--line:#34332f;--card:#22211f;--mark:#6b5410;--markfg:#fff3cf;--ok:#5fc27e;--bad:#e07a7a;--accent:#8fb3e8;--warn:#e0b04a;--badgefg:#111}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.5 system-ui,sans-serif}main{max-width:980px;margin:0 auto;padding:16px}
a{color:var(--accent)}h1{font-size:22px;margin:8px 0 16px}h2{font-size:17px;margin:20px 0 8px}
table{width:100%;border-collapse:collapse}td,th{border-bottom:1px solid var(--line);
padding:6px 8px;text-align:left;vertical-align:top}th{color:var(--muted);font-weight:600}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;margin:10px 0}
.meta{color:var(--muted);font-size:13px}pre{white-space:pre-wrap;word-break:break-word;
margin:6px 0;font:14px/1.45 ui-monospace,monospace}mark{background:var(--mark);color:var(--markfg);
border-radius:3px;padding:0 2px}button{font:inherit;padding:5px 12px;border-radius:6px;
border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
button.v[aria-pressed=true],button.p[aria-pressed=true],button.g[aria-pressed=true]{
background:var(--accent);color:var(--badgefg);border-color:var(--accent)}
button.keep[aria-pressed=true]{background:var(--ok);color:#fff}
button.strike[aria-pressed=true]{background:var(--bad);color:#fff}
details{margin-top:6px}.err{color:var(--bad)}textarea{width:100%;font:inherit}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin:14px 0;position:sticky;top:0;
background:var(--bg);padding:8px 0;z-index:1}.tab{font-weight:600}
.tab.on{background:var(--accent);color:var(--badgefg);border-color:var(--accent)}
.tab .n{display:inline-block;min-width:2em;padding:0 6px;border-radius:9px;
background:var(--line);color:var(--fg);font-size:13px;text-align:center}
.sechead{display:flex;gap:12px;flex-wrap:wrap;align-items:center;justify-content:space-between}
.term{font-size:18px}.badge{display:inline-block;font-size:13px;font-weight:700;
padding:2px 9px;border-radius:10px;vertical-align:middle;color:var(--badgefg)}
.s-keep{background:var(--ok)}.s-strike{background:var(--bad)}.s-hand{background:var(--warn);color:#1d1c1a}
.d-keep,.d-strike{display:none}tr.kept .d-keep{display:inline-block;background:var(--ok)}
tr.struck .d-strike{display:inline-block;background:var(--bad)}
tr.kept,tr.struck{opacity:.85}td.act{white-space:nowrap;width:1%}
td.act button{padding:8px 16px;font-weight:600;margin-left:6px}[hidden]{display:none!important}
button.keep{border-color:var(--ok);color:var(--ok);font-weight:600}
button.strike{border-color:var(--bad);color:var(--bad);font-weight:600}
"""

JS = """
async function post(url, body){const r=await fetch(url,{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
const t=await r.text();if(!r.ok){alert(t);throw t}return t}
function mark(btn,term,d){post('/api/mining',{[term]:d}).then(()=>{
for(const b of btn.parentElement.querySelectorAll('button'))b.setAttribute('aria-pressed',
b.dataset.d===d?'true':'false');const left=document.getElementById('left');
if(left)left.textContent=document.querySelectorAll('tr[data-term]').length-
document.querySelectorAll('tr[data-term] button[aria-pressed=true]').length})}
let TAB=null;
function minerows(){return [...document.querySelectorAll('#mining tr[data-term]')]}
function minein(tr,k){return tr.dataset.section==='earlier'?k==='earlier':
k==='decided'?!!tr.dataset.decision:(!tr.dataset.decision&&tr.dataset.section===k)}
function minevisible(tr){return minein(tr,TAB)}
function minerender(){const rows=minerows();
if(!TAB){TAB=(location.hash.slice(1))||(['hand','keep','strike'].find(k=>rows.some(
tr=>!tr.dataset.decision&&tr.dataset.section===k))||'decided')}
let vis=0;for(const tr of rows){const v=minevisible(tr);tr.hidden=!v;if(v)vis++;
tr.classList.toggle('kept',tr.dataset.decision==='keep');
tr.classList.toggle('struck',tr.dataset.decision==='strike')}
for(const el of document.querySelectorAll('[data-count]')){const k=el.dataset.count;
el.textContent=rows.filter(tr=>minein(tr,k)).length}
for(const b of document.querySelectorAll('.tab'))b.classList.toggle('on',b.dataset.tab===TAB);
const t=document.querySelector('.tab[data-tab='+TAB+']');
document.getElementById('sectitle').textContent=t?t.firstChild.textContent.trim():'';
for(const el of document.querySelectorAll('.vis'))el.textContent=vis;
document.getElementById('secbulk').hidden=!vis||TAB==='decided'||TAB==='earlier';document.getElementById('empty').hidden=!!vis;
document.getElementById('left').textContent=rows.filter(tr=>!tr.dataset.decision&&tr.dataset.section!=='earlier').length}
function minetab(k){TAB=k;history.replaceState(null,'','#'+k);minerender();window.scrollTo(0,0)}
function mineset(trs,d){const body={};for(const tr of trs)body[tr.dataset.term]=d;
return post('/api/mining',body).then(()=>{for(const tr of trs){tr.dataset.decision=d;
for(const b of tr.querySelectorAll('button'))b.setAttribute('aria-pressed',b.dataset.d===d?'true':'false')}
minerender()})}
function mine1(btn,d){mineset([btn.closest('tr')],d)}
function minebulk(d){const trs=minerows().filter(minevisible);if(!trs.length)return;
if(!confirm((d==='keep'?'Keep ':'Strike ')+trs.length+' terms in this section?'))return;mineset(trs,d)}
document.addEventListener('DOMContentLoaded',()=>{if(document.getElementById('mining'))minerender()});
function setname(btn,key,d){post('/api/names',{[key]:d}).then(()=>{
for(const b of btn.parentElement.querySelectorAll('button'))b.setAttribute('aria-pressed',
b.dataset.d===d?'true':'false');const left=document.getElementById('left');
if(left)left.textContent=document.querySelectorAll('tr[data-key]').length-
document.querySelectorAll('tr[data-key] button[aria-pressed=true]').length})}
function suggested(){const body={};for(const tr of document.querySelectorAll('tr[data-key]')){
if(!tr.querySelector('button[aria-pressed=true]'))body[tr.dataset.key]=tr.dataset.suggest}
if(!Object.keys(body).length)return;if(!confirm(Object.keys(body).length+' undecided words will be marked as suggested'))return;
post('/api/names',body).then(()=>location.reload())}
function setcase(btn,p,d){post('/api/case',{[p]:d}).then(()=>{
for(const b of btn.parentElement.querySelectorAll('button'))b.setAttribute('aria-pressed',
b.dataset.d===d?'true':'false');const n=document.getElementById('anyn');
if(n)n.textContent=document.querySelectorAll('button[data-d=any][aria-pressed=true]').length})}
function editclient(name,aliases){document.getElementById('cname').value=name;
document.getElementById('caliases').value=aliases.join('\\n');window.scrollTo(0,0);
document.getElementById('cname').focus()}
function setaud(btn,id,a){post('/api/audience',{[id]:a}).then(()=>{
for(const b of btn.parentElement.querySelectorAll('button'))b.setAttribute('aria-pressed',
b.dataset.a===a?'true':'false');const left=document.getElementById('left');
if(left)left.textContent=[...document.querySelectorAll('.card')].filter(c=>
!c.querySelector('button[aria-pressed=true]')).length})}
"""


def page(title, body):
    return (f"<!doctype html><html lang=en><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><style>{CSS}</style><script>{JS}</script>"
            f"<main><p class=meta><a href='/'>Review home</a></p><h1>{html.escape(title)}</h1>"
            f"{body}</main></html>")


def highlighted(text, marks):
    out, pos = [], 0
    for m in sorted(marks or [], key=lambda m: m["start"]):
        out.append(html.escape(text[pos:m["start"]]))
        out.append(f"<mark title='{html.escape(m['kind'])}'>"
                   f"{html.escape(text[m['start']:m['end']])}</mark>")
        pos = m["end"]
    out.append(html.escape(text[pos:]))
    return "".join(out)


def home():
    rv = batches.load_review()
    rows = []
    for s in SOURCES:
        recs = list(state.read_jsonl(state.anon_file(s)))
        items = sum(1 for r in recs if "item" in flags(r))
        st = rv[s]
        open_ = [b["name"] for b in st["batches"] if b["status"] == "open"]
        rows.append(
            f"<tr><td><a href='/batch?source={s}'>{s}</a></td><td>{len(recs)}</td><td>{items}</td>"
            f"<td>{st['approved']}</td><td>{'stopped' if st['stopped'] else (open_[0] if open_ else '—')}</td>"
            f"<td>{'yes' if batches.sendable(s) else 'no'}</td></tr>")
    cands = state.read_json(state.path("mining-candidates.json"), []) or []
    dec = state.read_json(state.path("mining-decisions.json"), {}) or {}
    left = sum(1 for c in cands if c["term"] not in dec)
    from .anonymise import name_decisions
    names = state.read_json(state.path("name-candidates.json"), []) or []
    nd = name_decisions()
    nleft = sum(1 for c in names if c["key"] not in nd)
    gates = batches.gates()
    g = ("".join(f"<li class=err>{html.escape(x)}</li>" for x in gates)
         if gates else "<li>none: batches can be drawn</li>")
    try:
        arows = mapping_rows()
    except SystemExit:
        arows = []
    aleft = sum(1 for c, _ in arows if inputs.audience(c.get("audience")) is None)
    return page("Corpus review", f"""
<h2>Audiences: conversations the hand-written list leaves open</h2>
<p><a href='/audiences'>{len(arows)} conversations</a>, {aleft} without an audience.</p>
<h2>Names: single words spaCy took for a person</h2>
<p><a href='/names'>{len(names)} words</a>, {nleft} undecided.</p>
<h2>Leak check: real names left in the anonymised copies</h2>
<p>{leak_line()}</p>
<h2>Case: people whose name is also an ordinary word</h2>
<p><a href='/case'>{case_line()}</a>.</p>
<h2>Mining: client product, store and project names</h2>
<p><a href='/mining'>{len(cands)} candidates</a>, {left} undecided.</p>
<h2>Clients added by hand: names the lists and mining missed</h2>
<p><a href='/clients'>{len(added_clients())} added</a>.</p>
<h2>What blocks the next batch</h2><ul>{g}</ul>
{voice_home()}
{decisions_home()}
<h2>Sources</h2>
<table><tr><th>Source</th><th>Records</th><th>Items</th><th>Approved batches</th>
<th>Open batch</th><th>May be sent</th></tr>{''.join(rows)}</table>""")


def voice_home():
    from . import voicereview
    try:
        return voicereview.home_section()
    except SystemExit as e:
        return f"<h2>Voice model</h2><p class=meta>{html.escape(str(e))}</p>"


def decisions_home():
    from . import decisionsreview
    try:
        return decisionsreview.home_section()
    except SystemExit as e:
        return f"<h2>Decision model</h2><p class=meta>{html.escape(str(e))}</p>"


def clients_page():
    from .anonmap import Map
    amap = Map.load()

    def pseud(v):
        e = amap.get(f"client:{v['name'].lower()}")
        return e["pseudonym"] if e else "not yet in the map"
    rows = "".join(
        f"<tr><td class=term>{html.escape(v['name'])} "
        f"<span class=meta>{html.escape(pseud(v))}</span></td>"
        f"<td>{html.escape(', '.join(v.get('aliases') or [])) or '—'}</td>"
        f"<td class=act><button onclick=\"editclient({html.escape(json.dumps(v['name']))},"
        f"{html.escape(json.dumps(list(v.get('aliases') or [])))})\">Edit</button>"
        f"<button class=strike onclick=\"post('/api/clients',{{remove:{html.escape(json.dumps(k))}}})"
        f".then(()=>location.reload())\">Remove</button></td></tr>"
        for k, v in sorted(added_clients().items()))
    return page("Clients added by hand", f"""
<p>A client name the client list and mining missed, with every other spelling
and identifier of it, one per line. All of them become one client pseudonym in
the anonymised copies, and the leak check searches for each. A name already on
the client list joins that client. Run <code>voice-decision-pipeline
anonymise</code> again afterwards; no batch is drawn until then.</p>
<p class=row><label>Client name <input id=cname size=40></label></p>
<p class=row><label>Other spellings and identifiers, one per line<br>
<textarea id=caliases rows=5 cols=40></textarea></label></p>
<p class=meta>Edit puts a client into the form; Add client then saves it as edited, and a
spelling taken out is no longer replaced after the next <code>anonymise</code>.</p>
<p class=row><button class=keep onclick="post('/api/clients',{{add:{{name:document.getElementById('cname').value,
aliases:document.getElementById('caliases').value.split('\\n')}}}}).then(()=>location.reload())">Add client</button></p>
<table><tr><th>Client</th><th>Other spellings and identifiers</th><th></th></tr>{rows}</table>""")


def case_people():
    """[(entry, spellings)] for every person with a spelling the case rule
    can apply to, by pseudonym."""
    from .anonmap import Map
    from .anonymise import case_rule_spellings
    out = []
    for e in Map.load().entries:
        sp = case_rule_spellings(e)
        if sp:
            out.append((e, sp))
    return sorted(out, key=lambda x: x[0]["pseudonym"])


def case_line():
    from .anonymise import case_marks
    marks = case_marks()
    people = case_people()
    n = sum(1 for e, _ in people if (marks.get(e["pseudonym"]) or {}).get("decision") == "any")
    return f"{len(people)} {'person' if len(people) == 1 else 'people'}, {n} marked any case"


def case_page():
    from .anonymise import case_marks
    marks = case_marks()
    people = case_people()
    rows = []
    for e, sp in people:
        p = html.escape(e["pseudonym"])
        d = (marks.get(e["pseudonym"]) or {}).get("decision") or "map"
        rows.append(
            f"<tr data-p='{p}'><td><b>{p}</b> <span class=meta>{html.escape(e.get('role') or '')}</span>"
            f"<div>{html.escape(', '.join(sp))}</div></td>"
            f"<td class=act><button class=keep data-d=map aria-pressed={'true' if d == 'map' else 'false'} "
            f"onclick=\"setcase(this,'{p}','map')\">Map case</button>"
            f"<button class=strike data-d=any aria-pressed={'true' if d == 'any' else 'false'} "
            f"onclick=\"setcase(this,'{p}','any')\">Any case</button></td></tr>")
    n = sum(1 for e, _ in people if (marks.get(e["pseudonym"]) or {}).get("decision") == "any")
    return page("Case: names that are also ordinary words", f"""
<p>Each person below has a one-word spelling that is also an ordinary word (in the bundled
English dictionary). <b>Map case</b>, the default, replaces that spelling only where it is
written in the case shown, in message text, PR titles and the replies before a prompt:
written in another case it is taken for the ordinary word and left. <b>Any case</b> replaces
every spelling of that person in any case, as before. Source fields, channel and reaction
names match in any case either way. <span id=anyn>{n}</span> marked any case. Each click is
saved; run <code>voice-decision-pipeline anonymise</code> again afterwards, and no batch is
drawn until then.</p>
<table><tr><th>Person and the spellings the rule covers</th><th></th></tr>{''.join(rows)}</table>""")


def leak_line():
    lr = leaks.load()
    if lr is None:
        return "Not run yet: it runs at the end of <code>anonymise</code>."
    if not lr["hits"]:
        und = lr.get("undecided_names") or 0
        return (f"None of {lr['terms_checked']} names, handles, emails and client names is left."
                + (f" {und} words on Names are undecided and not counted." if und else ""))
    out = leaks.outstanding(lr)
    done = len(lr["terms"]) - len(out)
    tail = f" {done} cleared by hand." if done else ""
    if not out:
        return (f"<a href='/leaks'>{len(lr['terms'])} terms found {lr['hits']} times</a>, all cleared by "
                f"hand, of {lr['terms_checked']} checked.")
    return (f"<span class=err><a href='/leaks'>{len(out)} terms left "
            f"{sum(t['count'] for t in out)} times</a></span>, of {lr['terms_checked']} checked.{tail}")


def pseudonym_terms(text, amap):
    """[(pseudonym, real term)] for every pseudonym in text, in order of
    first appearance, read from the map on this machine, so a pseudonymised host on the leak page can be traced to its term.
    The real term is the entry's first alias, else its real id."""
    by_p = {e["pseudonym"].lower(): e for e in amap.entries if e.get("pseudonym")}
    if not by_p:
        return []
    rx = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(
        re.escape(p) for p in sorted(by_p, key=len, reverse=True)) + r")(?![A-Za-z0-9])", re.I)
    out, seen = [], set()
    for m in rx.finditer(text or ""):
        k = m.group(1).lower()
        if k not in seen:
            seen.add(k)
            e = by_p[k]
            out.append((e["pseudonym"], (e.get("aliases") or [e["real_id"]])[0]))
    return out


def leak_rows(report, open_, marks, endpoint, behind):
    """One row per term of a leak report, with its clear or undo button."""
    rows = []
    for t in report["terms"]:
        ex = "".join(f"<div class=meta>{html.escape(e['source'])} · {html.escape(e['id'])}</div>"
                     f"<pre>{html.escape(e['text'])}</pre>{behind(e['text'])}" for e in t["examples"])
        term = html.escape(t["term"])
        if t["term"] in open_:
            again = (f" · cleared at {marks[t['term']]['count']}×, found more since"
                     if t["term"] in marks else "")
            act = (f"<button class=strike data-term='{term}' onclick=\"if(confirm('Clear this term by hand? "
                   f"Nothing will stop on it until it is found more times than now.'))post('{endpoint}',"
                   f"{{term:this.dataset.term,cleared:true}}).then(()=>location.reload())\">Cleared by hand</button>")
        elif t["term"] in marks:
            again = f" · <b>cleared by hand</b> {html.escape(marks[t['term']]['at'])}"
            act = (f"<button data-term='{term}' onclick=\"post('{endpoint}',{{term:this.dataset.term,"
                   f"cleared:false}}).then(()=>location.reload())\">Undo</button>")
        else:
            again, act = " · cleared by hand in the copies' check above", ""
        rows.append(f"<tr><td><b>{term}</b><div class=meta>{html.escape(t['kind'])}"
                    f" · {t['count']}×{again}</div>{ex}</td><td class=act>{act}</td></tr>")
    return "".join(rows)


def leaks_page():
    from .anonmap import Map
    lr = leaks.load()
    br = leaks.load_build()
    amap = Map.load()

    def behind(text):
        pts = pseudonym_terms(text, amap)
        return (f"<div class=meta>{' · '.join(f'{html.escape(p)} is <b>{html.escape(t)}</b>' for p, t in pts)}"
                f"</div>" if pts else "")
    if not lr or not lr["hits"]:
        copies = f"<p>{leak_line()}</p>"
    else:
        copies = f"""
<p>Each term below is a real name, handle, email or client name the pipeline knows,
found in what is sent of the anonymised copies after <code>anonymise</code>. Each is a place the
replacement missed. Under each snippet, every pseudonym in it is named with the real term behind
it, from the map on this machine. Fix the cause, or strike the person with <code>forget</code>,
then run <code>anonymise</code> again. A hit that isn't a leak (an iOS app-group identifier read
as the host <code>group.com</code>) can be marked cleared by hand. Nothing is sent while any term
is neither fixed nor cleared, and a cleared term found more times later is outstanding again.</p>
<table><tr><th>Term, kind, where it was found</th><th></th></tr>{leak_rows(
            lr, {t["term"] for t in leaks.outstanding(lr)}, leaks.cleared(), "/api/leak-clear", behind)}</table>"""
    if not br or not br["terms"]:
        built = "<p>No build has been stopped by the leak check.</p>" if br is None else \
            f"<p>The last build's check found none of {br['terms_checked']} terms.</p>"
    else:
        built = f"""
<p>Each term below was found in the last <code>voice build</code>'s files, which hold the guide
model's rules, the statistics and the exemplars. A word the anonymiser replaced in every case, but
which is also an ordinary word the guide model writes, is found here though nothing leaked: the
model never saw the word in the copies. Look at each snippet; clear it by hand if it isn't a name,
or fix the cause if it is. A term cleared here is cleared for builds only, never for the copies,
and a later build that finds it more times stops on it again.</p>
<table><tr><th>Term, kind, built file</th><th></th></tr>{leak_rows(
            br, {t["term"] for t in leaks.outstanding_built(br)}, leaks.build_cleared(),
            "/api/build-leak-clear", behind)}</table>"""
    return page("Leak check", f"<h2>The anonymised copies</h2>{copies}<h2>The last build</h2>{built}")


def names_page():
    from .anonymise import name_decisions
    cands = state.read_json(state.path("name-candidates.json"), []) or []
    dec = name_decisions()
    real = {}
    want = {i for c in cands for i in c.get("examples", [])[:2]}
    for s in SOURCES:
        for r in state.read_jsonl(state.corpus_file(s)):
            if r["id"] in want:
                real[r["id"]] = r.get("text") or ""
    rows = []
    for c in cands:
        d = (dec.get(c["key"]) or {}).get("decision")
        ex = []
        for i in c.get("examples", [])[:2]:
            t = real.get(i, "")
            k = t.find(c["word"])
            snip = t[max(0, k - 80):k + len(c["word"]) + 80] if k >= 0 else t[:160]
            ex.append(html.escape(snip).replace(html.escape(c["word"]),
                                                f"<mark>{html.escape(c['word'])}</mark>"))
        key, w = html.escape(c["key"]), html.escape(c["word"])
        sug = "a name" if c["suggest"] == "name" else "not a name"
        rows.append(
            f"<tr data-key='{key}' data-suggest='{c['suggest']}'><td><b>{w}</b><div class=meta>"
            f"tagged {c['tagged']}× · capitalised {c['capitalised']}× · lower case {c['lower']}× · "
            f"suggested: {sug}</div>{''.join(f'<pre>{x}</pre>' for x in ex)}</td>"
            f"<td class=row><button class=keep data-d=name aria-pressed={'true' if d == 'name' else 'false'} "
            f"onclick=\"setname(this,this.closest('tr').dataset.key,'name')\">Name</button>"
            f"<button class=strike data-d=not aria-pressed={'true' if d == 'not' else 'false'} "
            f"onclick=\"setname(this,this.closest('tr').dataset.key,'not')\">Not a name</button></td></tr>")
    left = sum(1 for c in cands if c["key"] not in dec)
    return page("Names spaCy found", f"""
<p>Each word below is one spaCy tagged as a person somewhere, and no list knows.
Mark it a name to replace it everywhere, in any case, at the next <code>anonymise</code>.
Mark it not a name to leave it as written everywhere, where spaCy tagged it too.
Until marked, it is replaced only where spaCy tagged it, and no batch is drawn.
The suggestion is "not a name" when the word appears in lower case at least as often
as spaCy tagged it. <span id=left>{left}</span> undecided. Each click is saved.</p>
<p class=row><button onclick="suggested()">Apply the suggestion to each undecided word</button></p>
<table><tr><th>Word, counts, two places spaCy tagged it</th><th></th></tr>{''.join(rows)}</table>""")


MINING_SECTIONS = (("hand", "Check by hand"), ("keep", "Suggested keep"),
                   ("strike", "Suggested strike"))
# Not a suggestion: terms decided in an earlier run that this run didn't list.
# Shown apart from Decided, each with its decision.
EARLIER = ("earlier", "Earlier runs")


def mining():
    """Mining in three sections, one shown at a time: terms to check by hand,
    suggested keeps, suggested strikes. A decided term leaves its section
    and is listed under Decided, where it can be changed."""
    cands = state.read_json(state.path("mining-candidates.json"), []) or []
    dec = state.read_json(state.path("mining-decisions.json"), {}) or {}
    want = {i for c in cands for i in c.get("examples", [])[:2]}
    real = {}
    for s in SOURCES:
        for r in state.read_jsonl(state.corpus_file(s)):
            if r["id"] in want:
                real[r["id"]] = r.get("text") or ""
    rows = []
    for c in cands:
        d = (dec.get(c["term"]) or {}).get("decision") or ""
        ex = []
        for i in c.get("examples", [])[:2]:
            t = real.get(i, "")
            k = t.find(c["term"])
            snip = t[max(0, k - 80):k + len(c["term"]) + 80] if k >= 0 else t[:160]
            ex.append(html.escape(snip).replace(html.escape(c["term"]),
                                                f"<mark>{html.escape(c['term'])}</mark>"))
        t = html.escape(c["term"])
        sec = c.get("suggest") or "hand"
        n = c.get("clients", 0)
        facts = [f"{c['count']}×", (f"in 1 client's conversations" if n == 1 else f"in {n} clients' conversations")
                 if n else "in no client's conversations"]
        if c.get("client"):
            facts.append(f"{int(c.get('share', 0) * 100)}% in {html.escape(c['client'])}'s")
        facts.append(", ".join(c.get("kinds", [])))
        rows.append(
            f"<tr data-term='{t}' data-section='{sec}' data-decision='{d}'><td>"
            f"<div class=term><b>{t}</b> <span class='badge s-{sec}'>"
            f"{dict(MINING_SECTIONS)[sec].lower()}</span> <span class='badge d-keep'>kept</span>"
            f"<span class='badge d-strike'>struck</span></div>"
            f"<div class=meta>{' · '.join(facts)}</div>"
            f"{''.join(f'<pre>{x}</pre>' for x in ex)}</td>"
            f"<td class=act><button class=keep data-d=keep aria-pressed={'true' if d == 'keep' else 'false'} "
            f"onclick=\"mine1(this,'keep')\">Keep</button>"
            f"<button class=strike data-d=strike aria-pressed={'true' if d == 'strike' else 'false'} "
            f"onclick=\"mine1(this,'strike')\">Strike</button></td></tr>")
    # A term decided in an earlier run and not listed in this one: a kept
    # term is in the map, so mining never offers it again, and a struck one
    # may have left the corpus or fallen below the thresholds. Listed in its
    # own section with its decision, so a struck one can still be kept.
    listed = {c["term"].lower() for c in cands}
    for term in sorted((t for t in dec if t.lower() not in listed), key=str.lower):
        d = (dec.get(term) or {}).get("decision") or ""
        t = html.escape(term)
        note = ("kept: replaced as product-NN; a strike stops that at the next anonymise"
                if d == "keep" else "struck: left as written")
        rows.append(
            f"<tr data-term='{t}' data-section='earlier' data-decision='{d}'><td>"
            f"<div class=term><b>{t}</b> <span class='badge d-keep'>kept</span>"
            f"<span class='badge d-strike'>struck</span></div>"
            f"<div class=meta>decided in an earlier run, not listed in this one · {note}</div></td>"
            f"<td class=act><button class=keep data-d=keep aria-pressed={'true' if d == 'keep' else 'false'} "
            f"onclick=\"mine1(this,'keep')\">Keep</button>"
            f"<button class=strike data-d=strike aria-pressed={'true' if d == 'strike' else 'false'} "
            f"onclick=\"mine1(this,'strike')\">Strike</button></td></tr>")
    tabs = "".join(f"<button class=tab data-tab={k} onclick=\"minetab('{k}')\">{label} "
                   f"<span class=n data-count={k}></span></button>"
                   for k, label in MINING_SECTIONS + (("decided", "Decided"), EARLIER))
    return page("Mining candidates", f"""
<p>Each term might name a client's product, store or project. <b>Keep</b> replaces it with
product-NN everywhere at the next <code>anonymise</code>; <b>Strike</b> leaves it as written.
A decided term leaves its section and moves to Decided, where it can be changed. Earlier runs
lists terms decided before that this run didn't list, each with its decision. Each click is
saved. <b><span id=left></span> undecided.</b></p>
<details><summary class=meta>How the suggestions are made</summary><p class=meta>Keep is
suggested for a term that is not an ordinary word and either sits mostly in one client's
conversations, or appears in one client's conversations only with at least half its uses
there. Strike is suggested for a term made only of ordinary words (each in the bundled
English dictionary) that is not concentrated in one client. The rest are left to check by
hand. Case decides nothing: spellings that differ only in case are one term, and one decision
covers them all. Every text a record sends is read, source fields included. Terms in three or
more clients' conversations, and fragments that can't be a name, are left off.</p></details>
<nav class=tabs>{tabs}</nav>
<div class=sechead><h2 id=sectitle></h2><span class=row id=secbulk>
<button class=keep onclick="minebulk('keep')">Keep all <span class=vis></span> in this section</button>
<button class=strike onclick="minebulk('strike')">Strike all <span class=vis></span> in this section</button>
</span></div>
<p id=empty class=meta hidden>Nothing left in this section.</p>
<table id=mining>{''.join(rows)}</table>""")


def mapping_rows():
    """The Slack conversations the owner assigns by hand (PLAN §3.2): kept, not
    struck, no settled audience, and not their self-DM; plus any already
    assigned here, so a choice can be changed."""
    from .anonymise import slack_meta, slack_users
    d = inputs.load()
    me = inputs.me(d)
    meta = slack_meta(d)
    names = {u.get("id"): u.get("real_name") or u.get("name") or u.get("id")
             for u in slack_users(d)}
    struck = set(d["struck_conversations"])
    rows = []
    for c in d.get("conversations", []):
        if c.get("status") != "kept" or c["id"] in struck:
            continue
        members = set((meta.get(c["id"]) or {}).get("members") or [])
        if c.get("kind") == "DM" and members and members <= {me}:
            continue
        if inputs.audience(c.get("audience")) is None or c.get("audience_set_on"):
            rows.append((c, sorted(names.get(m, m) for m in members if m != me)))
    return rows


def mapping():
    rows = mapping_rows()
    me = inputs.me(inputs.load())
    mine = {}
    for r in state.read_jsonl(state.corpus_file("slack")):
        if "item" in flags(r) and r.get("author") == me:
            mine.setdefault(r["conversation"], []).append(r)
    out = []
    left = 0
    for c, members in rows:
        cur = inputs.audience(c.get("audience"))
        left += cur is None
        items = mine.get(c["id"], [])
        ex = "".join(f"<pre>{html.escape((r.get('text') or '')[:300])}</pre>"
                     for r in sorted(items, key=lambda r: -len(r.get("text") or ""))[:3])
        cid = html.escape(c["id"])
        buttons = "".join(
            f"<button class=keep data-a='{a}' aria-pressed={'true' if cur == a else 'false'} "
            f"onclick=\"setaud(this,'{cid}','{a}')\">{a}</button>"
            for a in inputs.canonical_audiences())
        out.append(
            f"<div class=card><b>{html.escape(c.get('name') or c['id'])}</b>"
            f"<div class=meta>{html.escape(c.get('kind') or '')} · {cid} · {len(items)} of your items"
            f" · with {html.escape(', '.join(members) or 'nobody listed')}</div>"
            f"<details><summary>Your three longest messages here</summary>{ex}</details>"
            f"<p class=row>{buttons}</p></div>")
    return page("Audiences", f"""
<p>Each conversation here has no audience from the hand-written list. Pick one;
each click is saved to the inputs. <span id=left>{left}</span> still without one.
Once you have picked, run <code>voice-decision-pipeline extract slack</code> and then
<code>anonymise</code>, so the records carry the audience; batches wait until both have run.</p>
{''.join(out) or '<p>Nothing to assign.</p>'}""")


def batch_page(source):
    rv = batches.load_review()
    st = rv.get(source)
    if st is None:
        return page("Unknown source", "<p>No such source.</p>")
    open_ = [b for b in st["batches"] if b["status"] == "open"]
    done = "".join(f"<li>{b['name']}: {b['status']}{(' — ' + html.escape(b.get('note') or '')) if b.get('note') else ''}</li>"
                   for b in st["batches"] if b["status"] != "open")
    if not open_:
        gates = batches.gates()
        g = "".join(f"<li class=err>{html.escape(x)}</li>" for x in gates)
        stop = (f"<button onclick=\"if(confirm('Stop reviewing {source}? No more batches will be drawn for it.'))"
                f"post('/api/stop',{{source:'{source}'}}).then(()=>location.reload())\">Stop reviewing {source}</button>"
                if st["approved"] and not st["stopped"] else "")
        draw = ("" if st["stopped"] or gates else
                f"<button onclick=\"post('/api/draw',{{source:'{source}'}}).then(()=>location.reload())\">"
                f"Draw the next batch of {batches.batch_size()}</button>")
        return page(f"{source}: review batches", f"""
<p>{st['approved']} approved{'; stopped' if st['stopped'] else ''}.</p>
<ul>{done}</ul>{('<ul>' + g + '</ul>') if g else ''}<p class=row>{draw} {stop}</p>""")
    b = state.read_json(state.path("batches", f"{open_[0]['name']}.json"))
    cards = []
    for n, it in enumerate(b["items"], 1):
        r = it["item"]
        ctx = "".join(
            f"<div class=meta>{html.escape(c.get('author') or '')} · {html.escape(c.get('ts') or '')}</div>"
            f"<pre>{highlighted(c['text'], c.get('replacements'))}</pre>" for c in it["context"])
        sf = r.get("source_fields") or {}
        extra = ""
        for k in ("title", "conversation_name", "project", "preceding_reply"):
            if isinstance(sf.get(k), str) and sf[k]:
                extra += f"<div class=meta>{k}</div><pre>{html.escape(sf[k][:1500])}</pre>"
        cards.append(
            f"<div class=card><div class=meta>{n}. {html.escape(r.get('author') or '')} · "
            f"{html.escape(r.get('audience') or 'no audience')} · {html.escape(r.get('ts') or '')} · "
            f"{', '.join(sorted(flags(r)))}</div>"
            f"<pre>{highlighted(r['text'], r.get('replacements'))}</pre>{extra}"
            f"{('<details><summary>Context (' + str(len(it['context'])) + ')</summary>' + ctx + '</details>') if ctx else ''}</div>")
    name = b["name"]
    return page(f"{name}: {len(b['items'])} anonymised items", f"""
{"<p class=err>This batch was drawn from anonymised copies that have been rebuilt since; it can only be rejected. Reject it and draw another.</p>" if batches.stale(open_[0]) else ""}
<p>Highlighted text is what replaced a name, email, phone number, client, product or
private URL. Read for anything still identifying. Approving the first batch lets {source} be sent.</p>
{''.join(cards)}
<h2>Decision</h2><textarea id=note rows=3 placeholder='What was wrong, if rejecting'></textarea>
<p class=row><button onclick="post('/api/decide',{{name:'{name}',status:'approved',note:document.getElementById('note').value}}).then(()=>location.reload())">Approve {name}</button>
<button onclick="post('/api/decide',{{name:'{name}',status:'rejected',note:document.getElementById('note').value}}).then(()=>location.reload())">Reject {name}</button></p>""")


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        b = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        try:
            self.wfile.write(b)
        except (BrokenPipeError, ConnectionResetError):
            # The browser left the page (a click away, a reload) before it
            # was sent; nothing is lost.
            pass

    def log_message(self, fmt, *args):
        print("  http  " + fmt % args, flush=True)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path == "/":
                return self._send(200, home())
            if u.path == "/mining":
                return self._send(200, mining())
            if u.path == "/names":
                return self._send(200, names_page())
            if u.path == "/case":
                return self._send(200, case_page())
            if u.path == "/leaks":
                return self._send(200, leaks_page())
            if u.path == "/clients":
                return self._send(200, clients_page())
            if u.path == "/audiences":
                return self._send(200, mapping())
            if u.path == "/batch":
                return self._send(200, batch_page((q.get("source") or [""])[0]))
            if u.path == "/decisions" or u.path.startswith("/decisions/"):
                from . import decisionsreview
                body = decisionsreview.get(u.path)
                if body is not None:
                    return self._send(200, body)
            if u.path.startswith("/voice"):
                from . import voicereview
                body = voicereview.get(u.path)
                if body is not None:
                    return self._send(200, body)
            return self._send(404, page("Not found", ""))
        except SystemExit as e:
            return self._send(400, page("Error", f"<p class=err>{html.escape(str(e))}</p>"))

    def do_POST(self):
        if self.headers.get("Origin") not in (None, f"http://{self.headers.get('Host')}"):
            return self._send(403, "cross-origin request refused", "text/plain")
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            p = urlparse(self.path).path
            if p.startswith("/api/decisions/"):
                from . import decisionsreview
                out = decisionsreview.post(p, body)
                if out is None:
                    return self._send(404, "no such endpoint", "text/plain")
                return self._send(200, out, "text/plain")
            if p.startswith("/api/voice/"):
                from . import voicereview
                out = voicereview.post(p, body)
                if out is None:
                    return self._send(404, "no such endpoint", "text/plain")
                return self._send(200, out, "text/plain")
            if p == "/api/mining":
                dec = state.read_json(state.path("mining-decisions.json"), {}) or {}
                for term, d in body.items():
                    if d not in ("keep", "strike"):
                        raise ValueError(d)
                    dec[term] = {"decision": d}
                state.write_json(state.path("mining-decisions.json"), dec)
            elif p == "/api/names":
                from .anonymise import name_decisions
                dec = name_decisions()
                for key, d in body.items():
                    if d not in ("name", "not"):
                        raise ValueError(d)
                    dec[key] = {"decision": d}
                state.write_json(state.path("name-decisions.json"), dec)
            elif p == "/api/case":
                from .anonymise import case_marks
                known = {e["pseudonym"] for e, _ in case_people()}
                dec = case_marks()
                for pseud, d in body.items():
                    if d not in ("map", "any") or pseud not in known:
                        raise ValueError(f"{pseud}: {d}")
                    if d == "map":
                        dec.pop(pseud, None)
                    else:
                        dec[pseud] = {"decision": d}
                state.write_json(state.path("case-decisions.json"), dec)
            elif p == "/api/clients":
                from .anonymise import add_client, remove_client
                if "add" in body:
                    add_client(body["add"].get("name"), body["add"].get("aliases") or [])
                elif "remove" in body:
                    remove_client(body["remove"])
                else:
                    raise ValueError("add or remove")
            elif p == "/api/audience":
                for conv_id, a in body.items():
                    inputs.set_audience(conv_id, a)
            elif p == "/api/draw":
                batches.draw(body["source"])
            elif p == "/api/decide":
                batches.decide(body["name"], body["status"], body.get("note", ""))
            elif p == "/api/leak-clear":
                lr = leaks.load() or {}
                t = {x["term"]: x for x in lr.get("terms", [])}.get(body["term"])
                if t is None:
                    raise ValueError("not a term in the leak report")
                leaks.set_cleared(t["term"], bool(body.get("cleared")), t["count"])
            elif p == "/api/build-leak-clear":
                lr = leaks.load_build() or {}
                t = {x["term"]: x for x in lr.get("terms", [])}.get(body["term"])
                if t is None:
                    raise ValueError("not a term in the build's leak report")
                leaks.set_build_cleared(t["term"], bool(body.get("cleared")), t["count"])
            elif p == "/api/stop":
                batches.stop(body["source"])
            else:
                return self._send(404, "no such endpoint", "text/plain")
            return self._send(200, "ok", "text/plain")
        except SystemExit as e:
            return self._send(409, str(e), "text/plain")
        except (ValueError, KeyError) as e:
            return self._send(400, f"bad request: {e}", "text/plain")


def serve(port=8765, open_browser=True):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"  ok    review page at {url} (Ctrl-C to stop)", flush=True)

    def warm():
        # The decision extraction page's disagreement rates take seconds to
        # work out; working them out now keeps its first load quick.
        try:
            from . import decisions
            if decisions.read_pass("first") and decisions.read_pass("second"):
                decisions.rates()
        except Exception as e:  # the page works them out itself then
            print(f"  note  disagreement rates not worked out ahead: {e}", flush=True)
    threading.Thread(target=warm, daemon=True).start()
    if open_browser and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
