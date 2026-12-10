"""Decision extraction's review pages (PLAN §4.9), on the same local review
server as the Stage 1 and voice pages, under /decisions:

  /decisions           where extraction stands: passes, samples, catch rate
  /decisions/prompt    the prompt both passes read, with its approval
  /decisions/disagree  the sample of the passes' disagreements, graded
  /decisions/check     the case check: right or wrong

Every answer is written to the state as it is given. Text shown is the
anonymised copy, the same text that was sent.
"""

import hashlib
import html
import re

from . import decisions, state
from .voicereview import JS

E = html.escape


def _page(title, body):
    from .review import page
    return page(title, f"<script>{JS}</script><p class=meta><a href='/decisions'>Decision extraction</a></p>" + body)


def home_section():
    st = decisions.status()
    c = st["check"]
    return (f"<h2>Decision model</h2><p><a href='/decisions'>Decision extraction</a>: "
            f"<a href='/decisions/prompt'>prompt</a> {st['prompt']} "
            + ("approved" if st["approved"] else "<b>not approved</b>")
            + f"; read by the first pass {st['first']} units, by the second {st['second']}; case check "
            + ("not drawn" if not c.get("drawn") else f"{c['answered']}/{c['size']}, {c['wrong']} wrong")
            + ".</p>")


def decisions_prompt_page():
    p = decisions.shown_prompt()
    ok = decisions.approved()
    kinds = "".join(f"<tr><td><b>{E(k)}</b></td><td>{E(v)}</td></tr>" for k, v in p["kinds"].items())
    return _page("Decision extraction prompt", f"""
<p>Prompt {p['version']}: <b>{'approved' if ok else 'not approved'}</b>. Nothing is sent for decision
extraction until it is approved. Any change to it, its kinds, its fields or the two models
(settings.json's <code>decisions</code> section and the <code>extract_first</code> and
<code>extract_second</code> models) makes a new version that needs approving again.</p>
<h2>The kinds</h2><table>{kinds}</table>
<h2>The prompt both passes read</h2><pre>{E(p['system'])}</pre>
<h2>Each stretch</h2><pre>{E(p['unit'])}</pre><h2>After the stretches</h2><pre>{E(p['end'])}</pre>
<h2>The GSD reconcile prompt</h2><p>Ties a decision read from a GSD record to your answer in its phase's
discuss session; a tie counts only where the answer it quotes is in that exchange word for word.</p>
<pre>{E(p['reconcile'])}</pre>
<h2>The fixed answers</h2><p>ending: {E(', '.join(p['endings']))}<br>origin: {E(', '.join(p['origins']))}<br>
decided_by: {E(', '.join(p['decided_by']))}<br>outcome: {E(', '.join(p['outcomes']))}</p>
<p>{'' if ok else "<button onclick=" + chr(34) + "if(confirm('Approve this prompt for decision extraction?'))vpost('/api/decisions/approve',{version:'" + p['version'] + "'}).then(()=>location.reload())" + chr(34) + ">Approve this prompt</button>"}</p>""")


def source_nav():
    """Tabs for All and each source, with how many are left: voice_nav's
    pattern, by source instead of audience."""
    tabs = [("", "All")] + [(x, x) for x in ("slack", "bitbucket", "transcripts", "gsd")]
    return ("<nav class=tabs>" + "".join(
        f"<button class=tab data-tab='{a}' onclick=\"vtab('{a}')\">{E(label)} <span class=n data-left='{a}'></span></button>"
        for a, label in tabs) + "<button onclick=\"vnext()\">Next unanswered ↓</button></nav>")


def case_block(c):
    rows = [("question", c["question"]), ("options offered", "; ".join(c["options_offered"])),
            ("options added", "; ".join(c["options_added"])), ("Claude recommended first", c["recommended_first"]),
            ("Claude recommended last", c["recommended_last"]), ("ending", c["ending"]), ("choice", c["choice"]),
            ("origin", c["origin"]), ("decided by", c["decided_by"] + (f" ({c['from']})" if c["from"] else "")),
            ("reason", c["reason"] + (" (inferred)" if c["reason_inferred"] else "")), ("kind", c["kind"]),
            ("outcome", c["outcome"] + (f": {c['outcome_ref']}" if c["outcome_ref"] else "")), ("quote", c["quote"])]
    return "<table>" + "".join(f"<tr><td class=meta>{E(k)}</td><td>{E(v)}</td></tr>" for k, v in rows if v) + "</table>"


def unit_block(u):
    if not u:
        return "<p class=meta>(the unit isn't in the saved units; run decisions extract again)</p>"
    return (f"<details><summary class=meta>{E(u['source'])}{', ' + E(u['project']) if u['project'] else ''}: "
            f"what the passes read</summary><pre>{E(u['text'])}</pre></details>")


# A message in a unit's text starts on a line with a speaker tag ("[self-01] ",
# "[Claude] ", "[Claude asked] ", "[colleague-07] ") or a GSD record's head;
# [code], [url] and [email] are stand-ins, not speakers.
SPEAKER = re.compile(r"^\[(?!code\]|url\]|email\])[^\]\n]{1,60}\] ?", re.M)
AROUND = 2  # messages shown either side of a quoted one
CONTEXT_CHARS = 300  # a message shown only as context is cut to this


def messages(text):
    """A unit's text split into its messages, in order."""
    starts = [m.start() for m in SPEAKER.finditer(text or "")]
    if not starts or starts[0] != 0:
        starts = [0] + starts
    return [m for m in (text[a:b].strip("\n") for a, b in zip(starts, starts[1:] + [len(text)])) if m.strip()]


def _norm(t):
    return " ".join((t or "").lower().split())


def _words(t):
    return set(re.findall(r"\w+", (t or "").lower()))


def quote_at(msgs, quote):
    """The index of the message a case's quote comes from: the message
    holding it word for word, else the one sharing at least half its words;
    None where neither."""
    q = _norm(quote)
    if not q:
        return None
    for i, m in enumerate(msgs):
        if q in _norm(m):
            return i
    qw = _words(q)
    best = max(range(len(msgs)), key=lambda i: len(qw & _words(msgs[i])), default=None)
    if best is not None and qw and len(qw & _words(msgs[best])) * 2 >= len(qw):
        return best
    return None


def _marked(msg, quotes):
    """A message, escaped, with any quote found in it word for word marked."""
    low = msg.lower()
    spans = []
    for q in quotes:
        q = (q or "").strip()
        k = low.find(q.lower()) if q else -1
        if k >= 0:
            spans.append((k, k + len(q)))
    out, at = [], 0
    for a, b in sorted(spans):
        if a < at:
            continue
        out += [E(msg[at:a]), f"<mark>{E(msg[a:b])}</mark>"]
        at = b
    return "".join(out) + E(msg[at:])


def passage(u, quotes):
    """The quoted messages of a unit and AROUND messages either side, gaps
    shown as …; a note where no quote is found."""
    if not u:
        return ""
    msgs = messages(u["text"])
    hits = {i for i in (quote_at(msgs, q) for q in quotes) if i is not None}
    if not hits:
        return "<p class=meta>(the quote isn't in the stretch; open the whole stretch below)</p>"
    keep = sorted({j for i in hits for j in range(max(0, i - AROUND), min(len(msgs), i + AROUND + 1))})
    parts, prev = [], -1
    for i in keep:
        if i != prev + 1:
            parts.append("…")
        m = msgs[i]
        parts.append(_marked(m, quotes) if i in hits else
                     E(m if len(m) <= CONTEXT_CHARS else m[:CONTEXT_CHARS].rstrip() + " …"))
        prev = i
    if prev != len(msgs) - 1:
        parts.append("…")
    return "<pre>" + "\n\n".join(parts) + "</pre>"


FIELD_SHOWN = {"choice": "choice", "from": "who it came from", "kind": "kind", "origin": "origin", "ending": "ending", "decided_by": "whose call",
               "outcome": "outcome", "recommended": "Claude recommended at the end"}


def _value(c, k):
    if k == "decided_by":
        return c["decided_by"] + (f" ({c['from']})" if c.get("from") else "")
    if k == "outcome":
        return c["outcome"] + (f": {c['outcome_ref']}" if c.get("outcome_ref") else "")
    if k == "from":
        return c.get("from") or "self-01"
    if k == "recommended":
        return c.get("recommended_last") or "(nothing)"
    return c.get(k) or ""


def diff_item(x, y):
    """One decision both sides found but read differently: the question, the
    fields that differ side by side, the choice for context, and the passage."""
    rows = [("choice", x.get("choice") or "", y.get("choice") or "")] + [
        (FIELD_SHOWN[k], _value(x, k), _value(y, k)) for k in decisions.differ(x, y) if k != "choice"]
    q = E(x["question"]) + ("" if _norm(x["question"]) == _norm(y["question"])
                            else f"<br><span class=meta>B asks it as: {E(y['question'])}</span>")
    return (f"<p><b>{q}</b></p><table><tr><td></td><td class=meta>A</td><td class=meta>B</td></tr>"
            + "".join(f"<tr><td class=meta>{E(k)}</td><td>{E(a)}</td><td>{E(b)}</td></tr>" for k, a, b in rows)
            + "</table>")


def only_item(side, c, other_empty):
    other = "B" if side == "A" else "A"
    head = (f"{side} lists a decision here; {other} lists none." if other_empty else
            f"Only {side} lists this decision.")
    return f"<p><b>{E(head)}</b></p>{case_block({**c, 'quote': ''})}"


def decision_view(unit, u, fc, sc, it, sides, pick):
    """One decision the passes read differently, on its own: both readings'
    fields that differ side by side (or the one reading where only one pass
    found it), its buttons, and the passage holding its quotes. fc and sc
    are the first and second pass's cases, it the decision (decisions.items),
    sides which pass is A and which B, pick its standing grade or None."""
    side_of = {m: k for k, m in sides.items()}
    x = fc[it["first"]] if it["first"] is not None else None
    y = sc[it["second"]] if it["second"] is not None else None
    if x is not None and y is not None:
        a, b = (x, y) if sides["A"] == "first" else (y, x)
        body = diff_item(a, b)
        picks = ((sides["A"], "A is right"), (sides["B"], "B is right"), ("neither", "Neither is right"),
                 ("notmine", "Not your decision"))
        quotes = [x.get("quote"), y.get("quote")]
    else:
        c, m = (x, "first") if x is not None else (y, "second")
        body = only_item(side_of[m], c, not (sc if m == "first" else fc))
        picks = (("mine", "Your decision as stated"), ("notmine", "A decision, not yours"),
                 ("no", "Not a decision"))
        quotes = [c.get("quote")]
    return (f"<div class=item>{body}<div class=row>" + "".join(
        f"<button class=v data-v={v} aria-pressed={'true' if pick == v else 'false'} "
        f"onclick=\"ddg(this,'{unit}','{it['key']}','{v}')\">{lab}</button>" for v, lab in picks)
        + "</div></div><p class=meta>Where it comes from (quotes marked):</p>" + passage(u, quotes))


def rates_block(rt):
    """The disagreement rates, most to least (PLAN §4.9, as the voice labels'
    per purpose): a high one is where the prompt is weak; fixing it is a
    prompt change, then `decisions extract --redo <name>` and `--second
    --redo <name>`."""
    if not rt:
        return ""
    def rows(d, label):
        return "".join(f"<tr><td>{E(label(k))}</td><td>{v['differ']} of {v['decisions']}</td>"
                       f"<td>{v['rate'] * 100:.1f}%</td></tr>"
                       for k, v in sorted(d.items(), key=lambda kv: -kv[1]["rate"]))
    fl = {"found": "listed by one pass only", "recommended": "Claude recommended at the end"}
    return ("<h2>Where the two passes disagree</h2><p class=meta>Over every unit both read, decision by "
            "decision, most to least. A high rate is where the prompt is weak: fix the prompt, then read "
            "those units again with <code>decisions extract --redo &lt;name&gt;</code> and the same with "
            "<code>--second</code>.</p><table>" + rows(rt["fields"], lambda k: fl.get(k, k)) + "</table>"
            "<p class=meta>By kind (a decision counts for a kind either pass gave it):</p><table>"
            + rows(rt["kinds"], lambda k: k) + "</table>")


def decisions_page():
    st = decisions.status()
    c = st["check"]
    k = st["catch"] or {}
    return _page("Decision extraction", f"""
<p><a href='/decisions/prompt'>Prompt</a> {st['prompt']}: {'approved' if st['approved'] else '<b>not approved</b>'}.</p>
<p>Read by the first pass: {st['first']} units; by the second: {st['second']}.
Disagreements: {st['disagreements'] if st['disagreements'] is not None else '—'}.</p>
<p>Graded: {st['grades']['graded']} of {st['grades']['total']} decisions in the sample. Listed by both, read
differently: first pass right {st['grades']['first']}, second pass right {st['grades']['second']}, neither
{st['grades']['neither']}, not your decision {st['grades']['notmine']}. Listed by one pass only:
""" + "; ".join(f"the {w} pass's {o['mine']} yours, {o['notmine']} someone else's, {o['no']} not decisions"
                for w, o in st["grades"]["only"].items()) + """.</p>""" + rates_block(st["rates"]) + f"""
<p><a href='/decisions/disagree'>Disagreements to grade</a> ·
<a href='/decisions/check'>Case check</a>: """ + (
        "not drawn yet: it is drawn once both passes have read every unit." if not c.get("drawn") else
        f"round {c['round']}, {c['answered']} of {c['size']} answered, {c['wrong']} wrong "
        f"({'passed' if c['passed'] else f'over {decisions.CHECK_MAX_WRONG} wrong fails' if c['failed'] else 'in progress'}).")
        + f"""</p><p>Catch rate: {E(k.get('state', 'not measured'))}""" + (
        f": about {int(k['estimate'] * 100)}% of decisions caught; {int(k['sure_at_least'] * 100)}% sure it is at "
        f"least {int(decisions.CATCH_BAR * 100)}% ({k['missed']} decisions in {k['read']} sampled units, step "
        f"{k['step']})" if "estimate" in k else "") + ".</p>")


def decisions_check_page():
    d = state.read_json(decisions.check_file(), None) or {}
    if not d.get("ids"):
        return _page("Case check", "<p>Not drawn yet: it is drawn once both passes have read every unit.</p>")
    us = decisions.saved_units()
    fin = decisions.final_tagged()
    cards = []
    for ref in d["ids"]:
        cs = decisions.case(ref, fin)
        u = us.get(ref.rsplit("#", 1)[0])
        aud = E((u or {}).get("source", ""))
        if cs is None:
            cards.append(f"<div class=card data-aud='{aud}' data-need='' data-have=''><p class=meta>Graded out on the "
                         "disagreement page (Neither, or not a decision): nothing to check.</p></div>")
            continue
        v = d["answers"].get(ref)
        cards.append(f"<div class=card data-aud='{aud}' data-need='v' data-have='{'v' if v else ''}'>"
                     f"{case_block({**cs, 'quote': ''})}<p class=meta>Where it comes from (quote marked):</p>"
                     f"{passage(u, [cs.get('quote')])}{unit_block(u)}<div class=row>"
                     + "".join(f"<button class=v data-v={x} aria-pressed={'true' if v == x else 'false'} "
                               f"onclick=\"dck(this,'{ref}','{x}')\">{lab}</button>"
                               for x, lab in (("right", "Holds the decision as made"), ("wrong", "Wrong")))
                     + "</div></div>")
    r = decisions.check_result(fin)
    gone = f" ({r['gone']} graded out on the disagreement page need none)" if r["gone"] else ""
    return _page("Case check", f"""<script>function dck(el,ref,v){{vpost('/api/decisions/check',{{ref,verdict:v}}).then(()=>{{
const c=el.closest('.card');for(const b of c.querySelectorAll('button.v'))b.setAttribute('aria-pressed',b.dataset.v===v?'true':'false');vhave(c,'v')}})}}</script>
<p>Round {r['round']}: {r['answered']} of {r['size']} answered{gone}, {r['wrong']} wrong; more than
{decisions.CHECK_MAX_WRONG} wrong fails, and then the prompt is changed and both passes read again.
Mark each case right if it holds the decision as it was made: the question, the options, the choice,
whose it was, the kind and the outcome. Under each case, the message its quote comes from (the quote
marked) and {AROUND} messages either side cut to {CONTEXT_CHARS} characters; the whole stretch is one
click down. Grade the disagreements first: a case graded out there leaves the check.</p>
{source_nav()}
{''.join(cards)}""")


def decisions_disagree_page():
    d, picks = decisions.sampled()
    if not picks:
        return _page("Disagreements", "<p>Not drawn yet: it is drawn once both passes have read every unit.</p>")
    f, s = decisions.read_pass("first"), decisions.read_pass("second")
    us = decisions.saved_units()
    per = d.get("items", {})
    cards = []
    for n, (u, key) in enumerate(picks, 1):
        fc, sc = (f.get(u) or {}).get("decisions", []), (s.get(u) or {}).get("decisions", [])
        it = next((x for x in decisions.items(fc, sc) if x["key"] == key and not x["same"]), None)
        src = E((us.get(u) or {}).get("source", ""))
        if not it:
            cards.append(f"<div class=card data-aud='{src}' data-need='' data-have=''><p class=meta>{n}. Read again "
                         "since it was drawn, and now read alike or paired differently: nothing to grade.</p></div>")
            continue
        sides = ({"A": "first", "B": "second"} if int(hashlib.sha1(u.encode()).hexdigest(), 16) % 2
                 else {"A": "second", "B": "first"})
        g = decisions.unit_grades(fc, sc, per.get(u)).get(key)
        x = fc[it["first"]] if it["first"] is not None else None
        y = sc[it["second"]] if it["second"] is not None else None
        on = (", ".join(FIELD_SHOWN[k] for k in decisions.differ(x, y)) if x is not None and y is not None
              else "listed by one only")
        cards.append(f"<div class=card data-aud='{src}' data-need='{key}' data-have='{key if g else ''}'>"
                     f"<div class=meta>{n}. {src}{', ' + E(us[u]['project']) if us.get(u, {}).get('project') else ''}"
                     f": they differ on {E(on)}</div>"
                     f"{decision_view(u, us.get(u), fc, sc, it, sides, g)}{unit_block(us.get(u))}</div>")
    r = decisions.grades_result()
    return _page("Disagreements", f"""<script>function ddg(el,unit,item,p){{vpost('/api/decisions/disagree',{{unit,item,pick:p}}).then(()=>{{
const it=el.closest('.item');for(const b of it.querySelectorAll('button.v'))b.setAttribute('aria-pressed',b.dataset.v===p?'true':'false');
vhave(el.closest('.card'),item)}})}}</script>
<p>Round {d['round']}: {r['graded']} of {r['total']} decisions graded. Each card is one decision the two
models read differently in a stretch they both read. Only your decisions count: ones you made, accepted,
asked for, turned down, delegated or passed on. Someone else's decision counts only where your messages act
on it or pass it on. One both list but read differently shows the fields they differ on side by side: pick
the side that holds it as made, Neither if both are wrong, or Not your decision. One only one side lists:
your decision as stated, a decision that isn't yours, or not a decision. Under it, the quoted messages with
each quote marked, and {AROUND} messages either side cut to {CONTEXT_CHARS} characters; the whole stretch is
one click down. Your grade changes only that decision; the rest of the stretch stays as the first model
read it. Which model is which side is drawn per stretch.</p>
{source_nav()}
{''.join(cards)}""")


def get(path):
    pages = {"/decisions": decisions_page, "/decisions/prompt": decisions_prompt_page,
             "/decisions/check": decisions_check_page, "/decisions/disagree": decisions_disagree_page}
    f = pages.get(path)
    return f() if f else None


def post(path, body):
    """The response text for a decisions POST, or None if the path isn't one."""
    if path == "/api/decisions/check":
        d = state.read_json(decisions.check_file(), None) or {}
        if body.get("ref") not in d.get("ids", []) or body.get("verdict") not in ("right", "wrong"):
            raise ValueError("not in the case check")
        if decisions.case(body["ref"]) is None:
            raise ValueError("that case was graded out on the disagreement page; reload the page")
        d["answers"][body["ref"]] = body["verdict"]
        state.write_json(decisions.check_file(), d)
        return "ok"
    if path == "/api/decisions/disagree":
        decisions.grade(body.get("unit"), body.get("item"), body.get("pick"))
        return "ok"
    if path == "/api/decisions/approve":
        if body.get("version") != decisions.prompt_version():
            raise ValueError("the prompt changed since the page was drawn; reload it")
        decisions.approve()
        return "ok"
    return None
