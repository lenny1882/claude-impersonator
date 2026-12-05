"""Decision extraction (PLAN §4.9): from the anonymised copies, the units the
extraction passes read, and the prompt they read them with.

A unit is one stretch of a conversation read as a whole, so a decision that
spreads over several messages (a question, a discussion, a choice) is one
case:
  transcripts  a candidate message of the owner's and the next
               decisions.after messages of the same session (with the Claude
               reply before each); candidates inside that stretch are read in
               the same unit
  slack        a thread, or an unthreaded message with its context window
  bitbucket    a PR's description and comments
  gsd          one record: a STATE.md decision, a CONTEXT.md decision with
               its discuss session where one is found, or a SUMMARY.md
               deviation entry
A unit starts only from the owner's own message; everyone else's is context.

Candidates: every GSD record and AskUserQuestion answer; an owner's reply to
a Claude reply offering two or more numbered choices and ending in a
question; and any owner's message, with the Claude reply or the message it
answers, matching the filter's wording (decisions.filter). The rest of the
owner's messages are the pool the catch-rate sample is drawn from.

Nothing here is sent: the extraction passes refuse to run until the owner
has approved this prompt, the kinds' definitions and the case fields on the
review page (prompt_version, approved()).
"""

import difflib
import hashlib
import json
import os
import random
import re
import threading
from collections import Counter, defaultdict

from . import state

KINDS = {
    "libraries-tooling": ("libraries and tooling: which package, framework, service SDK or tool to use, add, "
                          "keep, upgrade, replace or drop, including build and development tools"),
    "code-structure": ("code structure: where code lives, naming, patterns, how modules and files split, and "
                       "the interfaces between modules inside one service"),
    "test-approach": ("test approach: what to test, at what level (unit, integration, end-to-end), with which "
                      "tools, and with what test data"),
    "other": ("anything else: scope, priorities, user-facing behaviour, process, infrastructure and CI, API "
              "shape across services, dates, a client's wishes"),
}

FILTER = [r"\brather\b", r"\binstead\b", r"\bshould (we|i|it|this)\b", r"\bshall we\b", r"\bor should\b",
          r"\bwhich (one|option|approach|way)\b", r"\bprefer", r"\bgo with\b", r"\blet'?s (use|go|do|keep|drop)\b",
          r"\bdecid", r"\bdecision\b", r"\boption [0-9a-c]\b", r"\bvs\.?\b", r"\bversus\b", r"\bswitch(ing)? to\b",
          r"\bdrop\b", r"\bdon'?t use\b", r"\bstick with\b", r"\btrade-?off", r"\bwe (need|want|must)\b",
          r"\bhas to\b", r"\bhave to\b", r"\bnot (yet|now)\b", r"\bpush back\b", r"\bwhy not\b"]
# An owner's message correcting what Claude did.
CORRECTION = r"^\s*(no\b|nope\b|don'?t\b|stop\b|wrong\b|actually\b|that'?s not\b|not that\b|why did you\b|undo\b|revert\b)"
AFTER = 6
CHARS = 1500
UNIT_CHARS = 16000
SAMPLE_STEP = 0.10
BATCH = 4

ENDINGS = ("option", "combined", "added_option", "own_answer", "none")
ORIGINS = ("own_pick", "accepted_recommendation", "changed_recommendation", "dictated", "delegated", "executor")
DECIDED_BY = ("owner", "client", "manager", "colleague", "executor")
OUTCOMES = ("kept", "reversed", "unknown")

SYSTEM = """You read stretches of one person's work conversations and find the decisions in them.
The person is self-01; other names are pseudonyms (colleague-07, client-03, product-04); [code]
stands for code left out, [url] and [email] for removed details. A stretch is a Claude Code
session, a Slack thread, a Bitbucket pull request or a GSD planning record.

A decision is a choice between ways of doing something that self-01 made, accepted, asked for,
turned down, delegated, or passed on from someone else. Questions that were dropped unanswered
count too, with no choice. Plain instructions with no alternative in sight ("run the tests")
are not decisions. One stretch can hold several decisions, or none.

For each decision give:
- question: what was being decided, in a short neutral sentence
- options_offered: the options as first put, word for word where they were listed
- options_added: options that came up later in the discussion
- recommended_first, recommended_last: the option Claude recommended at first and at the end,
  or "" for none. In a Claude Code question an option labelled "(Recommended)" is the
  recommendation; in Claude's prose, judge from what it says, and give "" where it recommended
  nothing
- ending: option (one offered option), combined (several), added_option (one that came up
  later), own_answer (self-01's own answer, not among the options), none (no choice was made)
- choice: what was chosen, in a short sentence, or "" for none
- origin: own_pick (self-01 picked it), accepted_recommendation (self-01 took Claude's final
  recommendation), changed_recommendation (self-01's pushback changed Claude's recommendation),
  dictated (self-01 said what they wanted outright), delegated ("you decide"), executor (a GSD
  executor decided alone)
- decided_by: owner, client, manager, colleague or executor: whose call it was; a client's or
  manager's call self-01 only passed on is theirs
- from: the pseudonym of who decided when it wasn't self-01, else ""
- reason: why, as stated; if never stated, your best inference with reason_inferred true
- kind: {kinds}
- outcome: kept, reversed (undone later in the stretch) or unknown; outcome_ref quotes the
  words that undid it, else ""
- quote: the words that show the choice, quoted from the stretch

Give every stretch by its number, with an empty list where it holds no decision."""

UNIT = """### Stretch {n} ({source}{project})
{text}
"""

END = "\nGive the decisions in each of the {n} stretches."


def cfg():
    from . import settings
    return settings.get("decisions")


def kinds_text(kinds):
    return "; ".join(f"{k} ({v})" for k, v in kinds.items())


def system_prompt(c=None):
    from . import settings
    c = c or cfg()
    return settings.fill(c["system"], kinds=kinds_text(c["kinds"]))


def schema(c=None):
    c = c or cfg()
    s = {"type": "string"}
    case = {"type": "object", "additionalProperties": False, "properties": {
        "question": s, "options_offered": {"type": "array", "items": s}, "options_added": {"type": "array", "items": s},
        "recommended_first": s, "recommended_last": s, "ending": {"type": "string", "enum": list(ENDINGS)},
        "choice": s, "origin": {"type": "string", "enum": list(ORIGINS)},
        "decided_by": {"type": "string", "enum": list(DECIDED_BY)}, "from": s, "reason": s,
        "reason_inferred": {"type": "boolean"}, "kind": {"type": "string", "enum": list(c["kinds"])},
        "outcome": {"type": "string", "enum": list(OUTCOMES)}, "outcome_ref": s, "quote": s}}
    case["required"] = list(case["properties"])
    return {"type": "object", "additionalProperties": False, "required": ["stretches"], "properties": {
        "stretches": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                 "required": ["n", "decisions"],
                                                 "properties": {"n": {"type": "integer"},
                                                                "decisions": {"type": "array", "items": case}}}}}}


def prompt_version(c=None):
    """What the owner approves: the system prompt, the kinds, the per-stretch
    wording, the fields and the models of both passes."""
    from . import settings
    c = c or cfg()
    m = settings.get("models")
    body = json.dumps({"system": system_prompt(c), "unit": c["unit"], "end": c["end"], "schema": schema(c),
                       "models": [m["extract_first"], m["extract_second"]]}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:12]


def approval_file():
    return state.path("decisions", "approved.json")


def approved():
    """Whether the owner approved the current prompt."""
    a = state.read_json(approval_file(), None) or {}
    return a.get("prompt_version") == prompt_version()


def approve():
    import time
    state.write_json(approval_file(), {"prompt_version": prompt_version(),
                                       "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})


def require_approved():
    if not approved():
        raise SystemExit("voice-decision-pipeline: the extraction prompt isn't approved: read and approve it on "
                         "the review page's Decisions > Prompt (or 'decisions prompt' prints it)")


# --- units ---------------------------------------------------------------------------------

def _owner(r):
    return r.get("author") == "self-01" and any(t.get("type") == "item" for t in r.get("tags") or [])


def _flags(r):
    return {t["type"] for t in r.get("tags") or [] if "start" not in t}


def _clip(t, n):
    t = t or ""
    return t if len(t) <= n else t[:n] + " […]"


def _numbered_question(reply):
    lines = (reply or "").strip().splitlines()
    return (len([l for l in lines if re.match(r"\s*\d+[.)]\s", l)]) >= 2
            and bool(lines) and lines[-1].rstrip().endswith("?"))


def is_candidate(r, c=None, rx=None):
    c = c or cfg()
    rx = rx or re.compile("|".join(c["filter"]), re.I)
    f = _flags(r)
    sf = r.get("source_fields") or {}
    if r["source"] == "gsd" or "ask-user" in f:
        return True
    if r["source"] == "transcripts":
        if _numbered_question(sf.get("preceding_reply")):
            return True
        if re.search(c["correction"], r.get("text") or "", re.I):
            return True
    return bool(rx.search((r.get("text") or "") + "\n" + (sf.get("preceding_reply") or "")))


def _ask_text(sf):
    out = []
    for q in sf.get("questions") or []:
        opts = "; ".join(q.get("options") or [])
        ans = (sf.get("answers") or {}).get(q.get("question"))
        out.append(f"[Claude asked] {q.get('question')} Options: {opts}. [self-01 answered] {ans}")
    return "\n".join(out)


def _transcript_line(r, c):
    sf = r.get("source_fields") or {}
    out = []
    if sf.get("preceding_reply"):
        out.append("[Claude] " + _clip(sf["preceding_reply"], c["chars"]))
    if sf.get("questions"):
        out.append(_ask_text(sf))
    else:
        out.append("[self-01] " + _clip(r.get("text"), c["chars"]))
    return "\n".join(out)


def _ctx_line(r, c):
    return f"[{r.get('author') or 'unknown'}] " + _clip(r.get("text"), c["chars"])


def load_anon():
    from . import SOURCES
    return {s: list(state.read_jsonl(state.anon_file(s))) for s in SOURCES}


def units(log=print):
    """[unit] over the whole corpus: {id, source, project, records (ids),
    text, candidate}, each id once. Candidate units first come from
    candidates; every other owner message is a unit of its own, for the
    sample."""
    c = cfg()
    rx = re.compile("|".join(c["filter"]), re.I)
    data = load_anon()
    out = []
    by_id = {}

    def add(source, recs, text, cand, project=""):
        # A unit is its records: several owner messages in one Slack thread
        # or PR often build the same span, which is one unit, read once, and
        # a candidate if any of them made it one.
        uid = "u" + hashlib.sha1(("|".join(r["id"] for r in recs)).encode()).hexdigest()[:16]
        if uid in by_id:
            by_id[uid]["candidate"] = by_id[uid]["candidate"] or cand
            return
        by_id[uid] = {"id": uid, "source": source, "project": project, "records": [r["id"] for r in recs],
                      "owner": [r["id"] for r in recs if _owner(r)], "text": _clip(text, c["unit_chars"]),
                      "candidate": cand}
        out.append(by_id[uid])

    # Transcripts: per session, in time order.
    by = defaultdict(list)
    for r in data["transcripts"]:
        by[r.get("conversation")].append(r)
    for conv, rs in by.items():
        rs.sort(key=lambda r: (r.get("ts") or "", r["id"]))
        i = 0
        while i < len(rs):
            r = rs[i]
            proj = (r.get("source_fields") or {}).get("project") or ""
            if not (_owner(r) and is_candidate(r, c, rx)):
                if _owner(r):
                    add("transcripts", [r], _transcript_line(r, c), False, proj)
                i += 1
                continue
            # The candidate and the next `after` messages: candidates among
            # them are read in the same unit; the next unit starts after it.
            span = rs[i:i + 1 + c["after"]]
            add("transcripts", span, "\n\n".join(_transcript_line(x, c) for x in span), True, proj)
            i += len(span)
    # Slack and Bitbucket: an owner's message with its context; messages
    # sharing a thread or PR with a candidate join one unit.
    for s in ("slack", "bitbucket"):
        idx = {r["id"]: r for r in data[s]}
        groups = defaultdict(list)
        for r in data[s]:
            if not _owner(r):
                continue
            sf = r.get("source_fields") or {}
            key = (r.get("conversation"), sf.get("thread_ts") or sf.get("slack_ts")) if s == "slack" \
                else (r.get("conversation"), sf.get("pr"))
            groups[key].append(r)
        for key, rs in groups.items():
            cand = any(is_candidate(r, c, rx) for r in rs)
            if not cand:
                for r in rs:
                    ctx = sorted((idx[x] for x in r.get("context_ids") or [] if x in idx),
                                 key=lambda x: x.get("ts") or "")
                    span = sorted(ctx + [r], key=lambda x: (x.get("ts") or "", x["id"]))
                    add(s, span, "\n".join(_ctx_line(x, c) for x in span), False)
                continue
            seen, span = set(), []
            for r in rs:
                for x in [idx[y] for y in r.get("context_ids") or [] if y in idx] + [r]:
                    if x["id"] not in seen:
                        seen.add(x["id"])
                        span.append(x)
            if s == "bitbucket":
                conv = key[0]
                for x in data[s]:
                    if x.get("conversation") == conv and x["id"] not in seen:
                        seen.add(x["id"])
                        span.append(x)
            span.sort(key=lambda x: (x.get("ts") or "", x["id"]))
            add(s, span, "\n".join(_ctx_line(x, c) for x in span), True)
    # GSD: one record a unit; a CONTEXT.md decision carries its discuss
    # session's questions where one is found (origin()).
    asks = [r for r in data["transcripts"] if r.get("source_fields", {}).get("questions")]
    for r in data["gsd"]:
        sf = r.get("source_fields") or {}
        head = f"[{sf.get('kind')} in {sf.get('file')}]"
        text = head + "\n" + (r.get("text") or "")
        if sf.get("kind") == "context-decision":
            m = discuss_match(r, asks)
            if m:
                text += "\n\n[from its discuss session]\n" + _ask_text(m.get("source_fields") or {})
        add("gsd", [r], text, True, sf.get("repo_name") or "")
    log(f"  ok    units: {sum(u['candidate'] for u in out)} candidate, "
        f"{sum(not u['candidate'] for u in out)} others in the sample pool")
    return out


def _words(t):
    return set(re.findall(r"[a-z0-9]+", (t or "").lower())) - {"the", "a", "an", "to", "of", "and", "or", "in", "for"}


def discuss_match(rec, asks):
    """The AskUserQuestion answer, in the same project and before the
    CONTEXT.md was written, whose questions share the most words with the
    decision; None when none shares at least a third of the decision
    title's words."""
    sf = rec.get("source_fields") or {}
    proj = sf.get("project") or sf.get("repo_name")
    title = _words(sf.get("section") or rec.get("text", "").split("\n", 1)[0])
    if not title:
        return None
    best, score = None, 0.0
    for a in asks:
        asf = a.get("source_fields") or {}
        if proj and asf.get("project") and asf["project"] != proj:
            continue
        if (a.get("ts") or "") > (rec.get("ts") or "~"):
            continue
        qw = set()
        for q in asf.get("questions") or []:
            qw |= _words(q.get("question")) | _words(q.get("header"))
        sc = len(title & qw) / len(title)
        if sc > score:
            best, score = a, sc
    return best if score >= 1 / 3 else None


def sample(us, step=1, seed="decisions-sample"):
    """The catch-rate sample: step x decisions.sample_step of the non-candidate
    units, drawn by a fixed seed so each step adds to the one before."""
    c = cfg()
    pool = sorted(u["id"] for u in us if not u["candidate"])
    random.Random(seed).shuffle(pool)
    n = round(len(pool) * min(1.0, c["sample_step"] * step))
    return set(pool[:n])


def render(us, n0=1):
    from . import settings
    c = cfg()
    body = "".join(settings.fill(c["unit"], n=n0 + k, source=u["source"],
                                 project=f", {u['project']}" if u["project"] else "", text=u["text"])
                   for k, u in enumerate(us))
    return body + settings.fill(c["end"], n=len(us))


def shown_prompt():
    """The prompt as the owner approves it: the system prompt, one example
    stretch's wording, the closing line and the fields."""
    c = cfg()
    return {"version": prompt_version(c), "system": system_prompt(c), "unit": c["unit"], "end": c["end"],
            "kinds": c["kinds"], "endings": list(ENDINGS), "origins": list(ORIGINS),
            "decided_by": list(DECIDED_BY), "outcomes": list(OUTCOMES)}


# --- the passes ------------------------------------------------------------------------------

PASSES = {"first": "extract_first", "second": "extract_second"}
COMPARED = ("choice", "kind", "origin", "ending", "decided_by", "from", "outcome", "recommended")
CHECK_SIZE = 120
CHECK_MAX_WRONG = 6
DISAGREE_SAMPLE = 60  # decisions, not units
CATCH_BAR = 0.95
SURE = 0.95


def path(*p):
    return state.path("decisions", *p)


def pass_file(which):
    return path(f"{which}.jsonl")


def read_pass(which):
    """{unit id: row} of a pass, the newest row per unit winning, whatever
    prompt it was read under: a changed prompt reaches the units a redo sends
    again (redo_set), as the voice labels do."""
    out = {}
    for r in state.read_jsonl(pass_file(which)):
        out[r["unit"]] = r
    return out


def redo_set(redo, pv):
    """The unit ids a redo under prompt pv sends to both passes, worked out
    once and saved, so both send the same units even after the first has
    rewritten its readings. Each name in redo is a kind (units where either
    pass found a decision of that kind), a compared field or "found" (units
    whose two readings differ on it, by the per-decision pairing), or "all"."""
    key = f"{pv}:{','.join(sorted(redo))}"
    f = path(f"redo-{hashlib.sha1(key.encode()).hexdigest()[:12]}.json")
    saved = state.read_json(f, None)
    if saved and saved.get("key") == key:
        return set(saved["ids"])
    fp, sp = read_pass("first"), read_pass("second")
    hit = set()
    for u in (set(fp) | set(sp)) & sent_ids():
        fc, sc = (fp.get(u) or {}).get("decisions", []), (sp.get(u) or {}).get("decisions", [])
        if "all" in redo or {c["kind"] for c in fc + sc} & redo or set(item_fields(fc, sc)) & redo:
            hit.add(u)
    state.write_json(f, {"key": key, "prompt": pv, "redo": sorted(redo), "ids": sorted(hit)})
    return hit


def sample_state():
    return state.read_json(path("sample.json"), None) or {"step": 1}


def to_send(us):
    """The units the passes read: every candidate and the sample's units."""
    s = sample(us, sample_state()["step"])
    return [u for u in us if u["candidate"] or u["id"] in s]


def sent_ids():
    """The ids of the units the passes read now (to_send over the saved
    units). A pass file can also hold units read under an earlier sample
    step or unit split that are no longer sent; they count for nothing."""
    return {u["id"] for u in to_send(list(saved_units().values()))}


REDO_NAMES = ("all", "found") + COMPARED


def run(which, redo=(), log=print):
    """One pass over the units it hasn't read, or with redo over the units
    redo_set chooses that it hasn't read under the current prompt, in
    batches; a usage limit stops it cleanly (exit 6) after the last whole
    batch, and the same command resumes."""
    from . import model, voice
    if which not in PASSES:
        raise SystemExit(f"voice-decision-pipeline: unknown pass {which}")
    require_approved()
    voice.require_sendable()
    c = cfg()
    allu = units(log=log)
    state.write_jsonl(path("units.jsonl"), allu)
    us = to_send(allu)
    done = read_pass(which)
    pv = prompt_version()
    redo = set(redo)
    if redo:
        bad = sorted(redo - set(c["kinds"]) - set(REDO_NAMES))
        if bad:
            raise SystemExit(f"voice-decision-pipeline: unknown redo name {', '.join(bad)} "
                             f"(a kind, a field, found or all)")
        hit = redo_set(redo, pv)
        todo = [u for u in us if u["id"] in hit and (done.get(u["id"]) or {}).get("prompt") != pv]
        log(f"   redo {','.join(sorted(redo))}: {len(hit)} units chosen, {len(hit) - len(todo)} already read "
            "again in this pass")
    else:
        todo = [u for u in us if u["id"] not in done]
    system, sch, b = system_prompt(c), schema(c), c["batch"]
    log(f"== decisions {which}: {len(todo)} of {len(us)} units to send, {(len(todo) + b - 1) // b} calls, prompt {pv}")
    sent = 0
    for i in range(0, len(todo), b):
        chunk = todo[i:i + b]
        try:
            ans = model.call(PASSES[which], system, render(chunk), sch, log=log)
        except model.UsageLimit as e:
            log(f"  stop  usage limit after {sent} units: {e}; run the same command again to resume")
            return 6
        got = {x["n"]: x["decisions"] for x in ans["stretches"]}
        rows = [{"unit": u["id"], "source": u["source"], "decisions": got[n], "prompt": pv,
                 "model": model.name(PASSES[which])} for n, u in enumerate(chunk, 1) if n in got]
        with open(pass_file(which), "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n")
        sent += len(chunk)
        log(f"  batch {i // b + 1}: {len(rows)} read" + (f", {len(chunk) - len(rows)} left for the next run"
                                                       if len(rows) < len(chunk) else "") + f" ({sent}/{len(todo)})")
    log(f"  ok    decisions {which}: {len(read_pass(which))} units read")
    return 0


def short(case):
    """The short answers two passes are compared on (the choice by its
    words, so the two models' wordings of one choice read alike)."""
    return {"choice": _choice_words(case.get("choice")), "kind": case["kind"], "origin": case["origin"],
            "ending": case["ending"], "decided_by": case["decided_by"], "from": _norm(case.get("from")).replace("self-01", ""),
            "outcome": case["outcome"], "recommended": bool((case.get("recommended_last") or "").strip())}


# Two choices are the same choice unless they share almost no words: under
# CHOICE_ALIKE_AT word overlap (Dice, over content words with plain endings
# cut and a doubled last letter made single, so "deferred" and "defer" are
# one word): rewordings of one choice share more words than that.
CHOICE_ALIKE_AT = 0.1
_CHOICE_STOP = set("the a an to of and or in for on at by with as is it its be this that from into then than "
                   "not no do does did was were are has have had will would should can could just only all any "
                   "via".split())


def _choice_words(t):
    out = set()
    for w in re.findall(r"[a-z0-9]+", (t or "").lower()):
        if w in _CHOICE_STOP:
            continue
        for suf in ("ing", "ed", "es", "s"):
            if len(w) > 4 and w.endswith(suf):
                w = w[:-len(suf)]
                break
        if len(w) > 2 and w[-1] == w[-2]:
            w = w[:-1]
        out.add(w)
    return frozenset(out)


# An outcome read as kept by one pass and unknown by the other is not a
# disagreement: both say nothing in the stretch undid it.
_OUTCOME_ALIKE = {"kept", "unknown"}


def _dice(a, b):
    return 2 * len(a & b) / (len(a) + len(b)) if a and b else 0.0


def _alike(k, a, b):
    if k == "outcome":
        return a == b or {a, b} == _OUTCOME_ALIKE
    if k != "choice":
        return a == b
    if not a and not b:
        return True
    return _dice(a, b) >= CHOICE_ALIKE_AT


def differ(x, y):
    """[field] of COMPARED that two cases are read differently on."""
    a, b = short(x), short(y)
    return [k for k in COMPARED if not _alike(k, a[k], b[k])]


def compare(a, b):
    """Where two passes' readings of a unit differ: [field] (empty when they
    agree), "decision" where only one found any, "found" where one found a
    decision the other didn't. Cases are paired as items pairs them."""
    if bool(a) != bool(b):
        return ["decision"]
    return list(dict.fromkeys(item_fields(a, b)))


def disagreements():
    """[{unit, source, fields}] for every unit sent now that both passes read
    and disagree on."""
    f, s = read_pass("first"), read_pass("second")
    out = []
    for u in sorted(set(f) & set(s) & sent_ids()):
        d = compare(f[u]["decisions"], s[u]["decisions"])
        if d:
            out.append({"unit": u, "source": f[u]["source"], "fields": d})
    return out


def grades_file():
    return path("disagreement-grades.json")


def _open_items(u, f, s):
    """The decisions of one unit the two passes read differently."""
    fc, sc = (f.get(u) or {}).get("decisions", []), (s.get(u) or {}).get("decisions", [])
    return fc, sc, [it for it in items(fc, sc) if not it["same"]]


def _draw(rnd, keep, f, s):
    """keep, then decisions read differently up to DISAGREE_SAMPLE, spread
    over sources in turn, one a unit until every unit has given one."""
    held = {tuple(k) for k in keep}
    by = defaultdict(list)
    for d in disagreements():
        by[d["source"]].append(d["unit"])
    pools = {}
    for src, us in by.items():
        us.sort()
        rnd.shuffle(us)
        rows = []
        for u in us:
            its = [it["key"] for it in _open_items(u, f, s)[2] if (u, it["key"]) not in held]
            rnd.shuffle(its)
            rows.append([(u, k) for k in its])
        # One a unit first, then the units' next ones.
        pools[src] = [r[n] for n in range(max((len(r) for r in rows), default=0)) for r in rows if n < len(r)]
        pools[src].reverse()
    out = [list(k) for k in keep]
    seen_units = {k[0] for k in keep}
    while len(out) < DISAGREE_SAMPLE and any(pools.values()):
        for src in sorted(pools):
            if not pools[src] or len(out) >= DISAGREE_SAMPLE:
                continue
            # A unit already in the sample gives another only once no other unit can.
            pick = next((i for i in range(len(pools[src]) - 1, -1, -1) if pools[src][i][0] not in seen_units),
                        len(pools[src]) - 1)
            u, k = pools[src].pop(pick)
            out.append([u, k])
            seen_units.add(u)
    return out


def _standing(cur, f, s):
    """[[unit, key]] of the grades in cur still standing, sampled order kept."""
    per = (cur or {}).get("items", {})
    order = [tuple(x) for x in (cur or {}).get("decisions", [])] + [(u, None) for u in (cur or {}).get("ids", [])]
    out = []
    for u, only in order:
        if u not in per:
            continue
        fc, sc, its = _open_items(u, f, s)
        for it in its:
            g = _grade(per[u], it["key"])
            if (only in (None, it["key"]) and g.get("sig") == _sig(fc, sc, it)
                    and [u, it["key"]] not in out):
                out.append([u, it["key"]])
    return out


def draw_disagreements(new=False):
    """The owner's sample of disagreements: DISAGREE_SAMPLE decisions the two
    passes read differently, each graded on its own page card, spread over
    sources, drawn once a round, and again when the prompt has changed and
    no grade stands (a grade stands only with the cases it was given
    against). A sample drawn as whole units is redrawn as decisions, its
    standing grades kept in it. The round drawn before is kept under
    "earlier"."""
    cur = state.read_json(grades_file(), None)
    f, s = read_pass("first"), read_pass("second")
    # Standing grades stay in the sample unless a new one was asked for.
    keep = _standing(cur, f, s) if cur and not new else []
    if cur and not new and "decisions" in cur and (cur.get("prompt") == prompt_version() or keep):
        return cur
    new = new or bool(cur)
    rnd = random.Random(f"decisions-disagree-{(cur or {}).get('round', 0) + 1}")
    picks = _draw(rnd, keep, f, s)
    d = {"round": (cur or {}).get("round", 0) + 1, "prompt": prompt_version(), "decisions": picks,
         "ids": list(dict.fromkeys(u for u, _ in picks)),
         "items": {u: {k: g for k, g in gs.items() if [u, k] in picks}
                   for u, gs in (cur or {}).get("items", {}).items() if any(x[0] == u for x in picks)},
         "earlier": ((cur or {}).get("earlier", []) + [cur]) if cur else []}
    d["items"] = {u: g for u, g in d["items"].items() if g}
    state.write_json(grades_file(), d)
    return d


def sampled():
    """The disagreement sample as decisions: (grades file, [[unit, key]]),
    a sample drawn as whole units redrawn as decisions first."""
    d = state.read_json(grades_file(), None)
    if d and "decisions" not in d and d.get("ids"):
        d = draw_disagreements()
    return d or {}, [list(x) for x in (d or {}).get("decisions", [])]


PAIR_AT = 0.45  # how alike two cases' questions, or question and choice words, are to count as the same decision


def _norm(t):
    return " ".join((t or "").lower().split())


def _decision_words(c):
    return _choice_words(f"{c.get('question') or ''} {c.get('choice') or ''}")


def _sim(a, b):
    """How alike two cases are as decisions: their questions' wording, or the
    words of question and choice together. Not the quotes: in one thread or
    pull request, quotes from one comment pull unrelated decisions together."""
    r = difflib.SequenceMatcher(None, _norm(a.get("question")), _norm(b.get("question"))).ratio()
    return max(r, _dice(_decision_words(a), _decision_words(b)))


def pair(a, b):
    """Two readings' cases paired as the same decision, most alike first:
    ([(i, j)], [unpaired i], [unpaired j])."""
    cand = sorted(((_sim(x, y), i, j) for i, x in enumerate(a) for j, y in enumerate(b)),
                  key=lambda t: (-t[0], t[1], t[2]))
    ui, uj, pairs = set(), set(), []
    for s, i, j in cand:
        if s < PAIR_AT:
            break
        if i not in ui and j not in uj:
            ui.add(i)
            uj.add(j)
            pairs.append((i, j))
    return sorted(pairs), [i for i in range(len(a)) if i not in ui], [j for j in range(len(b)) if j not in uj]


def items(fc, sc):
    """The decisions in one unit's two readings (first pass's cases, second
    pass's), each graded on its own: [{key, first, second, same}], first and
    second the case's index in that reading or None where only the other
    found it; same where both read it alike. Pairs are found by how alike
    the decisions are (_sim), never by the order either pass listed them in."""
    pairs, of, os_ = pair(fc, sc)
    out = [{"key": f"{i}:{j}", "first": i, "second": j, "same": not differ(fc[i], sc[j])} for i, j in pairs]
    out += [{"key": f"{i}:-", "first": i, "second": None, "same": False} for i in of]
    out += [{"key": f"-:{j}", "first": None, "second": j, "same": False} for j in os_]
    return out


# What an item can be graded. A decision both found but read differently
# takes the side that holds it as made, or neither; one only one side found
# is the owner's decision as stated, or a decision but not the owner's, or not
# a decision. Either pass can find someone else's decision, so "notmine" is
# open to both kinds.
PAIR_PICKS = ("first", "second", "neither", "notmine")
ONE_PICKS = ("mine", "notmine", "no")
KEPT = ("first", "second", "mine")


def _grade(per_unit, key):
    """One stored grade as {pick, sig}; anything else (a grade stored
    without the cases it was given against) counts as not given."""
    g = (per_unit or {}).get(key)
    return g if isinstance(g, dict) else {}


def _sig(fc, sc, it):
    """What a grade was given against: the two cases it compared. A grade
    whose cases have since been read again no longer applies."""
    x = fc[it["first"]] if it["first"] is not None else None
    y = sc[it["second"]] if it["second"] is not None else None
    return hashlib.sha1(json.dumps([x, y], sort_keys=True).encode()).hexdigest()[:16]


def final_tagged():
    """{unit id: [(tag, case)]} over the units sent now (sent_ids): the
    first pass's reading (the default, as
    the voice labels take the first labeller's), with the owner's grades
    applied. Graded decision by decision: one read differently is taken from
    the side picked and dropped for neither or not the owner's; one only one
    pass found is kept only where graded the owner's, apart from one only the
    first pass found and not yet graded, which stays as the default. The tag
    names the case stably: f<i> for the first pass's case i or the second's
    paired with it, s<j> for one only the second pass found."""
    f, s = read_pass("first"), read_pass("second")
    per = (state.read_json(grades_file(), None) or {}).get("items", {})
    out = {}
    sent = sent_ids()
    for u, r in f.items():
        if u not in sent:
            continue
        fc = r["decisions"]
        sc = (s.get(u) or {}).get("decisions")
        if sc is None or u not in per:
            out[u] = [(f"f{i}", c) for i, c in enumerate(fc)]
            continue
        kept = []
        for it in sorted(items(fc, sc), key=lambda x: (x["first"] is None, x["first"] or 0, x["second"] or 0)):
            i, j = it["first"], it["second"]
            g = _grade(per[u], it["key"])
            p = g.get("pick") if g.get("sig") == _sig(fc, sc, it) else None
            if i is not None and j is not None:
                if it["same"] or p in (None, "first"):
                    kept.append((f"f{i}", fc[i]))
                elif p == "second":
                    kept.append((f"f{i}", sc[j]))
            elif i is not None:
                if p in (None, "mine"):
                    kept.append((f"f{i}", fc[i]))
            elif p == "mine":
                kept.append((f"s{j}", sc[j]))
        out[u] = kept
    return out


def final():
    """{unit id: [case]}: the final reading (final_tagged without the tags)."""
    return {u: [c for _, c in cs] for u, cs in final_tagged().items()}


def grade(unit, key, pick):
    """Record the owner's grade for one decision of the disagreement sample,
    with the two cases it was given against."""
    d, picks = sampled()
    if [unit, key] not in picks:
        raise ValueError("not in the disagreement sample")
    fc = (read_pass("first").get(unit) or {}).get("decisions", [])
    sc = (read_pass("second").get(unit) or {}).get("decisions", [])
    it = next((x for x in items(fc, sc) if x["key"] == key and not x["same"]), None)
    if not it:
        raise ValueError("no such decision in that unit; reload the page")
    if pick not in (PAIR_PICKS if it["first"] is not None and it["second"] is not None else ONE_PICKS):
        raise ValueError(f"{pick} isn't a grade for that decision")
    d.setdefault("items", {}).setdefault(unit, {})[key] = {"pick": pick, "sig": _sig(fc, sc, it)}
    state.write_json(grades_file(), d)


def unit_grades(fc, sc, per_unit):
    """{item key: pick} of one unit's grades still standing (given against
    the cases it holds now)."""
    out = {}
    for it in items(fc, sc):
        g = _grade(per_unit, it["key"])
        if g.get("sig") and g["sig"] == _sig(fc, sc, it):
            out[it["key"]] = g["pick"]
    return out


def grades_result():
    """How the graded decisions went, by pass: {total, graded, first, second,
    neither, notmine, only: {first: {mine, notmine, no}, second: {...}}}. A
    sampled decision whose unit has since been read alike counts for
    nothing."""
    d, picks = sampled()
    f, s = read_pass("first"), read_pass("second")
    per = d.get("items", {})
    out = {"total": 0, "graded": 0, "first": 0, "second": 0, "neither": 0, "notmine": 0,
           "only": {w: {p: 0 for p in ONE_PICKS} for w in ("first", "second")}}
    for u, key in picks:
        if u not in f or u not in s:
            continue
        fc, sc = f[u]["decisions"], s[u]["decisions"]
        it = next((x for x in items(fc, sc) if x["key"] == key and not x["same"]), None)
        if not it:
            continue
        out["total"] += 1
        g = _grade(per.get(u), key)
        if not g.get("sig") or g["sig"] != _sig(fc, sc, it):
            continue
        out["graded"] += 1
        if it["first"] is not None and it["second"] is not None:
            out[g["pick"]] += 1
        else:
            out["only"]["first" if it["first"] is not None else "second"][g["pick"]] += 1
    return out


def item_fields(fc, sc):
    """Where one unit's two readings differ, decision by decision: each
    compared field a paired decision is read differently on, and "found"
    for a decision only one pass found."""
    out = []
    for it in items(fc, sc):
        if it["first"] is None or it["second"] is None:
            out.append("found")
        elif not it["same"]:
            out += differ(fc[it["first"]], sc[it["second"]])
    return out


_RATES = {}
_RATES_LOCK = threading.Lock()


def rates():
    """How often the two passes disagree, over every unit both read, decision
    by decision (PLAN §4.9, as the voice labels measure it per purpose):
    {"fields": {name: {"decisions", "differ", "rate"}}, "kinds": {...}}, a
    field's rate over every decision either pass found, a kind's over the
    decisions either pass gave that kind."""
    # Worked out once per state of the two pass files: it pairs every unit's
    # decisions, which takes seconds, and the review pages ask on each load.
    with _RATES_LOCK:
        return _rates()


def _rates():
    stamp = tuple((os.path.getmtime(pass_file(w)), os.path.getsize(pass_file(w))) if os.path.exists(pass_file(w))
                  else None for w in PASSES)
    if _RATES.get("stamp") == stamp:
        return _RATES["value"]
    f, s = read_pass("first"), read_pass("second")
    total, fd = 0, Counter()
    kn, kd = Counter(), Counter()
    for u in set(f) & set(s) & sent_ids():
        fc, sc = f[u]["decisions"], s[u]["decisions"]
        for it in items(fc, sc):
            x = fc[it["first"]] if it["first"] is not None else None
            y = sc[it["second"]] if it["second"] is not None else None
            total += 1
            ks = {c["kind"] for c in (x, y) if c}
            for k in ks:
                kn[k] += 1
            if x is None or y is None:
                fd["found"] += 1
            elif not it["same"]:
                fd.update(differ(x, y))
            if x is None or y is None or not it["same"]:
                kd.update(ks)
    r = lambda d, n: round(d / n, 3) if n else 0.0
    _RATES.update(stamp=stamp, value={"fields": {k: {"decisions": total, "differ": fd[k], "rate": r(fd[k], total)} for k in ("found",) + COMPARED},
            "kinds": {k: {"decisions": kn[k], "differ": kd[k], "rate": r(kd[k], kn[k])} for k in cfg()["kinds"]}})
    return _RATES["value"]


def check_file():
    return path("case-check.json")


def draw_check(new=False):
    """The case check: CHECK_SIZE cases spread across source and kind, from
    the final reading. Drawn again when the prompt changed, or when the one
    standing was drawn from another default reading and holds no answers."""
    cur = state.read_json(check_file(), None)
    if cur and not new and cur.get("prompt") == prompt_version() and (
            cur.get("basis") == "first-sent" or cur.get("answers")):
        return cur
    fin = final_tagged()
    src = {u: r["source"] for u, r in read_pass("first").items()}
    cells = defaultdict(list)
    for u, cs in fin.items():
        for tag, cs_ in cs:
            cells[(src.get(u), cs_["kind"])].append(f"{u}#{tag}")
    rnd = random.Random(f"decisions-check-{(cur or {}).get('round', 0) + 1}")
    for v in cells.values():
        v.sort()
        rnd.shuffle(v)
    ids = []
    while len(ids) < CHECK_SIZE and any(cells.values()):
        for k in sorted(cells, key=str):
            if cells[k] and len(ids) < CHECK_SIZE:
                ids.append(cells[k].pop())
    d = {"round": (cur or {}).get("round", 0) + 1, "prompt": prompt_version(), "basis": "first-sent", "ids": ids,
         "answers": {}, "earlier": ((cur or {}).get("earlier", []) + [cur]) if cur else []}
    state.write_json(check_file(), d)
    return d


def check_result(fin=None):
    """Where the case check stands. A case graded out on the disagreement
    page is gone: it needs no answer, and one given before counts for
    nothing. fin is final_tagged(), passed in when the caller has it."""
    d = state.read_json(check_file(), None) or {}
    if not d.get("ids"):
        return {"drawn": False}
    fin = final_tagged() if fin is None else fin
    live = [r for r in d["ids"] if case(r, fin) is not None]
    a = {r: d["answers"][r] for r in live if r in d["answers"]}
    wrong = sum(1 for x in a.values() if x == "wrong")
    done = len(a) == len(live)
    return {"drawn": True, "round": d["round"], "size": len(live), "gone": len(d["ids"]) - len(live),
            "answered": len(a), "wrong": wrong, "done": done, "passed": done and wrong <= CHECK_MAX_WRONG,
            "failed": wrong > CHECK_MAX_WRONG}


def case(ref, fin=None):
    """The final case a check id (unit#tag) names, or None where grading
    dropped it; fin is final_tagged(), passed in when many are looked up at
    once."""
    u, t = ref.rsplit("#", 1)
    return dict((fin if fin is not None else final_tagged()).get(u) or []).get(t)


def _beta(rnd, a, b):
    x, y = rnd.gammavariate(a, 1), rnd.gammavariate(b, 1)
    return x / (x + y)


def catch_rate(us=None):
    """How much of the decisions the filter catches (PLAN §4.9): decisions in
    candidate units, against the share of sampled units holding one, scaled
    to the whole pool. Sure is the share of draws (the voice validation's
    calculation, flat priors) at or above CATCH_BAR."""
    from .validate import DRAWS
    us = us if us is not None else (list(saved_units().values()) or units(log=lambda *a: None))
    fin = final()
    step = sample_state()["step"]
    sam = sample(us, step)
    pool = sum(1 for u in us if not u["candidate"])
    cand = [u["id"] for u in us if u["candidate"] and u["id"] in fin]
    dc = sum(1 for u in cand if fin[u])
    read = [u for u in sam if u in fin]
    ms = sum(1 for u in read if fin[u])
    n = len(read)
    if not n or not cand:
        return {"step": step, "sampled": len(sam), "read": n, "state": "not measured"}
    rnd = random.Random(f"decisions-catch-{step}-{n}-{ms}")
    draws = []
    for _ in range(DRAWS):
        miss = _beta(rnd, 1 + ms, 1 + n - ms) * pool
        draws.append(dc / (dc + miss) if dc + miss else 1.0)
    sure_above = sum(1 for x in draws if x >= CATCH_BAR) / len(draws)
    est = dc / (dc + ms / n * pool) if dc + ms else 1.0
    stat = ("passed" if sure_above >= SURE else "failed" if 1 - sure_above >= SURE else
            "sample more" if step * cfg()["sample_step"] < 1 else "pool exhausted")
    return {"step": step, "sampled": len(sam), "read": n, "missed": ms, "candidates_with_decisions": dc,
            "pool": pool, "estimate": round(est, 3), "sure_at_least": round(sure_above, 3), "state": stat}


def sample_more(log=print):
    s = sample_state()
    s["step"] += 1
    state.write_json(path("sample.json"), s)
    log(f"  ok    catch-rate sample at step {s['step']}: run 'decisions extract' and 'decisions extract "
        "--second' to read the new units")


def saved_units():
    """{unit id: unit} as the last pass wrote them, for the review pages."""
    return {u["id"]: u for u in state.read_jsonl(path("units.jsonl"))}


def status():
    f, s = read_pass("first"), read_pass("second")
    return {"prompt": prompt_version(), "approved": approved(), "first": len(f), "second": len(s),
            "disagreements": len(disagreements()) if f and s else None, "grades": grades_result(),
            "rates": rates() if f and s else None,
            "check": check_result(),
            "catch": catch_rate() if s else None}
