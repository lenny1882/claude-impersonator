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
  gsd          one record: a STATE.md or CONTEXT.md decision, with the
               exchanges of its phase's discuss session where the
               transcripts hold it, or a SUMMARY.md deviation entry; its
               cases' owner comes from the record by rule (gsd_attribution),
               and no GSD unit is in the disagreement sample or the case
               check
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
    "other": ("other technical choices: how the app or service behaves for its users, API shape across services, "
              "data and storage, infrastructure, CI and deployment, how a build is made, versioned and released, "
              "security and performance"),
    "workflow": ("workflow: how Claude and agents work on the code: what is recorded and where, what is reviewed or "
                 "checked before work counts, what is asked or left to them, and how a piece of work is planned "
                 "and run"),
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

SYSTEM = """You read stretches of one person's work conversations and find that person's technical decisions
in them. The person is self-01; other names are pseudonyms (colleague-07, client-03, product-04);
[code] stands for code left out, [url] and [email] for removed details. A stretch is a Claude Code
session, a Slack thread, a Bitbucket pull request or a GSD planning record.

Only self-01's technical and workflow decisions count: how code is written, structured, tested,
built, tooled and released, how the software behaves, and how Claude and agents work on the code
(what is recorded, reviewed, checked or asked). Client arrangements, scheduling, who does what,
hiring, money and business choices are not decisions, however clearly made: "book the demo for
Tuesday" is not one. Handing a build to someone is an arrangement; how a build is made,
versioned, signed or shipped is technical.

Read each of self-01's messages as one or more of these types. Only types 1 to 4 are decisions.
1. Decision: self-01 says which way something is done where another way is in sight: the code as
   written, an approach someone put, what Claude did or proposed. A review comment that gives the
   fix ("This check is the wrong way round", "This needs the env prefix"), a coding preference ("keep to
   the file's quote style"), how the app should behave ("The banner should
   only show for signed-in users"), a judgement that settles a choice ("A lock
   is too much overhead here"), and "Yes, cache it" are decisions.
2. Approval: self-01's yes to something that sets out how a thing is done: a fix, a design, a plan,
   Claude's recommended option, a colleague's proposal, a pull request. "y", "Do all three", "Plan
   looks good", "Yes please", "Fine, as long as the tests pass". A pick from
   Claude's offered next steps is an approval only when the item picked proposes a change of how
   something is done ("Drop the cache layer and read straight from the API").
3. Rejection: self-01 turns a proposal down or pushes back on it, including setting a pull request
   to "Request changes". "Not keen on a second endpoint for this".
4. Delegation: self-01 hands the choice to someone else. "Your call."
5. Acknowledgement of what someone else already decided or is already doing: "Sure thing.",
   "Fair enough.", "Thanks". Their decision, with no part from self-01: left out.
6. Proposal: a way forward self-01 puts without settling it, often as a question ("Shall we move
   the cache to Redis?", "Worth splitting this service?"). It is self-01's decision only where
   self-01's own later message settles it; settled by someone else it is theirs, and counts only where self-01 then acts on it.
7. Query: asking for a fact, a check, a risk or whether something can be done ("is there a chance
   the old value is still cached?", "Just checking the spacing on that row"). Not a decision, even where it hints at what self-01 would prefer.
8. Thinking aloud: options or doubts weighed with no choice reached ("Not sure yet, needs more
   thought", "I'd be wary of promising that works").
9. Instruction with no other way in sight: an errand, a request, a fallback ("please can you remove
   the debug banner", "Can everyone test this today", "If that fails, follow the build doc"). An instruction is type 1 only where the stretch shows another way it could
   have gone.
10. Standing rule about how Claude works or talks ("always run the linter first", "write
    commit messages in the imperative"): not a decision. A standing rule about the code is type 1.
11. Go-ahead: a yes to the next routine action with no other way put ("go ahead", "ship it", "yes,
    run them"), or a pick of which offered task comes first.
12. Finding: a bug report, test result or diagnosis that names no fix ("Merge conflict", "This logic
    looks wrong", "it ignores the flag").
13. Complaint about Claude's conduct that names no way the work should go.
14. Offer or own plan with no choice of how ("I can take that one").
15. Explanation, answer, status, a command self-01 ran, or a pull request title or change list.
16. Social or personal chat.
A question dropped unanswered is no decision.

A decision covers the whole exchange, from the question to where it is settled or dropped, across
as many messages as that takes; give it once. One stretch can hold several decisions, or none.
Someone else's decision counts only where self-01's message acts on it or passes it on; one
self-01 takes no part in, or only acknowledges, is left out.

For each decision give:
- question: what was being decided, in a short neutral sentence
- options_offered: the options written in the stretch before the choice, word for word where they
  were listed; [] where none were written. Never make up options nobody put
- options_added: options written in the stretch after the first ones, else []
- recommended_first, recommended_last: the option Claude recommended at first and at the end,
  or "" for none. In a Claude Code question an option labelled "(Recommended)" is the
  recommendation; in Claude's prose, judge from what it says, and give "" where it recommended
  nothing. A colleague's proposal is not a recommendation: give ""
- ending: option (one of options_offered), combined (several of them), added_option (one of
  options_added), own_answer (anything else, including every choice where no options were
  written), none (no choice was made)
- choice: what was chosen, in a short sentence, or "" for none; for a rejection, what was turned
  down and what was asked for instead, if anything
- origin: own_pick (self-01 picked one of the written options, with no recommendation from
  Claude or against it), accepted_recommendation (an approval: self-01 took Claude's final
  recommendation or approved a colleague's proposal), changed_recommendation (self-01's pushback
  changed Claude's recommendation), dictated (a decision or rejection self-01 stated with no
  options written, including a review comment), delegated (a delegation), executor (a GSD
  executor decided alone)
- decided_by: owner, client, manager, colleague or executor: whose call it was; a client's or
  manager's call self-01 only passed on is theirs, and one self-01 agreed with in their own words
  stays theirs, with that agreement said in reason
- from: the pseudonym of who decided, or whose proposal self-01 approved, when it wasn't self-01,
  else ""
- reason: why, as stated; if never stated, your best inference with reason_inferred true
- kind: {kinds}
- outcome: kept (later in the stretch shows it was carried out or still stood: done, merged,
  confirmed, built on), reversed (undone later in the stretch), unknown (nothing later in the
  stretch shows either, including when the stretch ends at the decision); outcome_ref quotes the
  words that show it kept or undone, else ""
- quote: the words that make or pass on the choice, copied exactly from self-01's message (from
  the GSD record for a GSD stretch, from self-01's answer for a Claude Code question)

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
    wording, the fields, the models of both passes and the GSD reconcile
    prompt."""
    from . import settings
    c = c or cfg()
    m = settings.get("models")
    body = json.dumps({"system": system_prompt(c), "unit": c["unit"], "end": c["end"], "schema": schema(c),
                       "models": [m["extract_first"], m["extract_second"]],
                       "reconcile": [c["reconcile"], RECONCILE_SCHEMA]}, sort_keys=True)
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
            return uid
        by_id[uid] = {"id": uid, "source": source, "project": project, "records": [r["id"] for r in recs],
                      "owner": [r["id"] for r in recs if _owner(r)], "text": _clip(text, c["unit_chars"]),
                      "candidate": cand}
        out.append(by_id[uid])
        return uid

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
    # GSD: one record a unit. A CONTEXT.md or STATE.md decision whose
    # phase's discuss session is in the transcripts carries that session's
    # exchanges (the owner's answers with what Claude asked); reconcile()
    # ties each of its cases to the exchange that settled it, if any.
    sessions = discuss_sessions(data["transcripts"], c)
    for r in data["gsd"]:
        sf = r.get("source_fields") or {}
        head = f"[{sf.get('kind')} in {sf.get('file')}]"
        text = head + "\n" + (r.get("text") or "")
        ex = []
        if sf.get("kind") in ("context-decision", "state-decision"):
            s = session_for(r, sessions)
            if s:
                ex = s["exchanges"]
                if ex:
                    text += "\n\n[from its discuss session]\n" + "\n\n".join(ex)
        uid = add("gsd", [r], text, True, sf.get("repo_name") or "")
        by_id[uid].update({"gsd_kind": sf.get("kind"), "rule": sf.get("rule"),
                                     "section": sf.get("section") or "", "record": r.get("text") or "",
                                     "discuss": ex})
    log(f"  ok    units: {sum(u['candidate'] for u in out)} candidate, "
        f"{sum(not u['candidate'] for u in out)} others in the sample pool")
    return out


_RECONCILE_STOP = {"which", "what", "should", "how", "use", "whether", "when", "where", "we", "our", "you"}


def _rwords(t):
    """Content words for matching a GSD decision to an exchange: the choice
    comparison's words, question words left out."""
    return _choice_words(t) - _RECONCILE_STOP


def _share(words, text):
    """The share of words found in text (0 for no words)."""
    return len(words & _rwords(text)) / len(words) if words else 0.0


# --- GSD attribution (PLAN §4.9) --------------------------------------------------------------
# A GSD record is the owner's only where it cites the owner's own answer, or
# where its phase's discuss session holds the owner's answer to it. A Rule
# 1-3 deviation is the executor's; anything else in a GSD record is no
# one's to attribute ("none"): the planner, the executor or an inference
# may have written it.
DISCUSS = re.compile(r"discuss-phase\s+(\d+(?:\.\d+)?)", re.I)
# Wording a record uses for the owner's own answer; app behaviour such as
# "the user selected a store" is not it.
CITES = re.compile(
    r"\b(?:user|owner|self-01)[- ](?:decision|choice|answer|override|approved|confirmed|locked)\b"
    r"|\b(?:the )?(?:user|owner|self-01) (?:explicitly )?(?:chose|decided|answered|overrode|agreed)\b"
    r"|\b(?:per|at|by) (?:the )?(?:user|owner|self-01)(?:'s)? (?:request|answer|decision|choice|direction"
    r"|instruction)\b", re.I)
EXCHANGE_CHARS = 600


def _phase(p):
    """A phase number as GSD's commands write it: "01" and "1" are one phase."""
    return re.sub(r"^0+(?=\d)", "", p or "")


def _name_words(t):
    return {w for w in re.findall(r"[a-z]+", (t or "").lower()) if len(w) > 2} - {"product", "phase", "client"}


def phase_of(rec):
    """(phase, folder words) a GSD record belongs to: from a phase folder
    in its path, else, for a STATE.md decision, the first phase its text
    names; (None, set()) for neither."""
    sf = rec.get("source_fields") or {}
    m = re.search(r"phases/(\d+(?:\.\d+)?)(?:-([^/]*))?/", sf.get("file") or "")
    if m:
        return _phase(m.group(1)), _name_words(m.group(2))
    m = re.search(r"\bphase\s+(\d+(?:\.\d+)?)\b", rec.get("text") or "", re.I)
    return (_phase(m.group(1)), set()) if m else (None, set())


_NUMBERED_Q = re.compile(r"^\s*(\d+)\.\s+(.+)$", re.M)
_LETTERED = re.compile(r"^\s*\(([a-z])\)\s+(.+)$", re.M)
_CODES = re.compile(r"\b(\d+)\s*([a-z])\b")


def _numbered_questions(reply):
    """{number: (question, {letter: option})} from a reply listing numbered
    questions with lettered options, as GSD's batch discuss puts them."""
    out = {}
    ms = list(_NUMBERED_Q.finditer(reply or ""))
    for k, m in enumerate(ms):
        body = reply[m.end():ms[k + 1].start() if k + 1 < len(ms) else len(reply)]
        opts = {o.group(1): o.group(2).strip() for o in _LETTERED.finditer(body)}
        if opts:
            out[m.group(1)] = (m.group(2).strip(), opts)
    return out


def _exchanges(r):
    """The owner's answers in one message to questions Claude asked, each as
    "[Claude asked] question ... [self-01 answered] answer": an
    AskUserQuestion; numbered questions with lettered options answered by
    code ("1a, 2b"); or a reply whose last paragraph asks a question. []
    for a message answering none."""
    sf = r.get("source_fields") or {}
    if sf.get("questions"):
        return [_clip(_ask_text(sf), EXCHANGE_CHARS)]
    reply = (sf.get("preceding_reply") or "").strip()
    text = r.get("text") or ""
    qs = _numbered_questions(reply)
    out = []
    for n, letter in _CODES.findall(text):
        if n in qs and letter in qs[n][1]:
            q, opts = qs[n]
            listed = "; ".join(f"({k}) {v}" for k, v in opts.items())
            out.append(_clip(f"[Claude asked] {q} Options: {listed}", EXCHANGE_CHARS)
                       + f"\n[self-01 answered] ({letter}) {_clip(opts[letter], 200)}")
    if out:
        return out
    paras = [p for p in re.split(r"\n\s*\n", reply) if p.strip()]
    if not paras or "?" not in paras[-1]:
        return []
    return [_clip(f"[Claude asked] {paras[-1][-EXCHANGE_CHARS:]}", EXCHANGE_CHARS + 20)
            + f"\n[self-01 answered] {_clip(text, EXCHANGE_CHARS)}"]


def discuss_sessions(transcripts, c=None):
    """[{conversation, phase, project, ts, exchanges}]: each transcript
    session in which the owner ran a discuss-phase command, with each owner
    answer to a question Claude asked, from the command on, as an exchange."""
    c = c or cfg()
    by = defaultdict(list)
    for r in transcripts:
        by[r.get("conversation")].append(r)
    out = []
    for conv, rs in by.items():
        rs.sort(key=lambda r: (r.get("ts") or "", r["id"]))
        starts = [(i, DISCUSS.search(r.get("text") or "")) for i, r in enumerate(rs) if _owner(r)]
        starts = [(i, m) for i, m in starts if m]
        for k, (i, m) in enumerate(starts):
            end = starts[k + 1][0] if k + 1 < len(starts) else len(rs)
            ex = [e for r in rs[i + 1:end] if _owner(r) for e in _exchanges(r)]
            out.append({"conversation": conv, "phase": _phase(m.group(1)), "ts": rs[i].get("ts") or "",
                        "project": (rs[i].get("source_fields") or {}).get("project") or "", "exchanges": ex})
    return out


def session_for(rec, sessions):
    """The discuss session of a GSD record's phase, run before the record
    was written: in the record's repo, or in a worktree whose name shares at
    least two words with the phase folder's name; the latest if several."""
    ph, folder = phase_of(rec)
    if ph is None:
        return None
    sf = rec.get("source_fields") or {}
    repo = sf.get("repo_name") or ""
    hits = [s for s in sessions if s["phase"] == ph and s["ts"] <= (rec.get("ts") or "~")
            and (s["project"] == repo or len(folder & _name_words(s["project"])) >= 2)]
    return max(hits, key=lambda s: s["ts"]) if hits else None


def _bullet(record, quote):
    """The bullet or paragraph of a GSD record holding a case's quote, or
    the one sharing most of its words."""
    parts = [p for p in re.split(r"\n(?=\s*[-*] |\s*\n)", record or "") if p.strip()] or [record or ""]
    q = _norm(quote)
    for p in parts:
        if q and q[:60] in _norm(p):
            return p
    qw = _rwords(quote)
    return max(parts, key=lambda p: _share(qw, p))


def gsd_attribution(unit, case, tied=None):
    """Whose a GSD case is: "owner" where the record cites the owner's
    answer in the case's own bullet, or reconcile() tied the case to the
    owner's answer in its phase's discuss session (tied: reconciled());
    "executor" for a Rule 1-3 deviation; "none" for everything else, a
    "Claude's Discretion" section included."""
    if unit.get("gsd_kind") == "deviation" and str(unit.get("rule")) in ("1", "2", "3"):
        return "executor"
    if "discretion" in (unit.get("section") or "").lower():
        return "none"
    if CITES.search(_bullet(unit.get("record"), case.get("quote"))):
        return "owner"
    if (tied if tied is not None else reconciled()).get((unit.get("id"), case_sig(case))):
        return "owner"
    return "none"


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
            "reconcile": c["reconcile"],
            "kinds": c["kinds"], "endings": list(ENDINGS), "origins": list(ORIGINS),
            "decided_by": list(DECIDED_BY), "outcomes": list(OUTCOMES)}


# --- GSD reconcile (PLAN §4.9) ---------------------------------------------------------------
RECONCILE = """You check where the decisions read from a GSD planning record came from. The person is
self-01; other names are pseudonyms. You are given the record, the decisions read from it, and
the exchanges of the discuss session for its phase: each is a question Claude asked and
self-01's answer.

For each decision, give the number of the exchange in which self-01's answer settled it, or 0
where no exchange did: the decision was never asked about, or Claude or the planner settled it,
or the answer was about something else. An answer settles a decision only when it picks or
states that decision's choice; an answer picking which areas to discuss settles none. Where you
give an exchange, give self-01's words from it that settle the decision, copied exactly from
after "[self-01 answered]". Where you give 0, give "" as the answer."""

RECONCILE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["decisions"], "properties": {
    "decisions": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["n", "exchange", "answer"],
        "properties": {"n": {"type": "integer"}, "exchange": {"type": "integer"}, "answer": {"type": "string"}}}}}}


def case_sig(case):
    """A case's identity for reconcile: its content, so a case read again
    is reconciled again."""
    return hashlib.sha1(json.dumps(case, sort_keys=True).encode()).hexdigest()[:16]


def reconcile_file():
    return path("reconcile.jsonl")


def reconciled():
    """{(unit id, case sig): True} for every GSD case reconcile tied to the
    owner's answer under the current prompt, the answer checked word for
    word against the exchange."""
    pv = prompt_version()
    out = {}
    for r in state.read_jsonl(reconcile_file()):
        if r.get("prompt") == pv:
            out[(r["unit"], r["case"])] = bool(r.get("ok"))
    return out


def _answered(exchange):
    return exchange.split("[self-01 answered]", 1)[1] if "[self-01 answered]" in exchange else ""


def answer_holds(exchange, answer):
    """Whether answer is the owner's words in exchange, word for word
    (spacing and case aside)."""
    a = _norm(answer)
    return bool(a) and a in _norm(_answered(exchange))


def reconcile_text(unit, cases):
    ds = "\n".join(f"{n}. {c.get('question')} Chosen: {c.get('choice')}" for n, c in enumerate(cases, 1))
    ex = "\n\n".join(f"[{n}] {e}" for n, e in enumerate(unit["discuss"], 1))
    return (f"## The record\n{unit.get('record')}\n\n## Decisions read from it\n{ds}\n\n"
            f"## Exchanges in its discuss session\n{ex}\n\nGive every decision by its number.")


def reconcile(log=print):
    """Tie each first-pass case of a GSD unit that carries a discuss session
    to the exchange whose answer settled it: one call a unit, for the cases
    not yet reconciled under the current prompt. A tie counts only where the
    answer it quotes is in that exchange word for word. A usage limit stops
    it cleanly (exit 6), and the same command resumes."""
    from . import model, voice
    require_approved()
    voice.require_sendable()
    c, pv = cfg(), prompt_version()
    us = [u for u in saved_units().values() if u["source"] == "gsd" and u.get("discuss")]
    f = read_pass("first")
    done = {(r["unit"], r["case"]) for r in state.read_jsonl(reconcile_file()) if r.get("prompt") == pv}
    todo = []
    for u in us:
        cs = (f.get(u["id"]) or {}).get("decisions") or []
        if cs and any((u["id"], case_sig(x)) not in done for x in cs):
            todo.append((u, cs))
    log(f"== decisions reconcile: {len(todo)} of {len(us)} GSD units with a discuss session to send, prompt {pv}")
    tied = 0
    for k, (u, cs) in enumerate(todo, 1):
        try:
            ans = model.call("extract_first", c["reconcile"], reconcile_text(u, cs), RECONCILE_SCHEMA, log=log)
        except model.UsageLimit as e:
            log(f"  stop  usage limit after {k - 1} units: {e}; run the same command again to resume")
            return 6
        got = {x["n"]: x for x in ans["decisions"]}
        rows = []
        for n, x in enumerate(cs, 1):
            g = got.get(n) or {"exchange": 0, "answer": ""}
            e = g["exchange"]
            ok = 1 <= e <= len(u["discuss"]) and answer_holds(u["discuss"][e - 1], g["answer"])
            tied += ok
            rows.append({"unit": u["id"], "case": case_sig(x), "exchange": e, "answer": g["answer"], "ok": ok,
                         "prompt": pv})
        with open(reconcile_file(), "a", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n")
        log(f"  unit {k}/{len(todo)}: {sum(r['ok'] for r in rows)} of {len(rows)} decisions tied to an answer")
    log(f"  ok    decisions reconcile: {tied} decisions tied in this run")
    return 0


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
        if d["source"] != "gsd":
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
        if u not in per or (f.get(u) or {}).get("source") == "gsd":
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
    paired with it, s<j> for one only the second pass found. A GSD case
    carries attribution (owner, executor or none) from gsd_attribution."""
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
    # A GSD case's owner comes from the record by rule, not from a pass.
    gu = {k: v for k, v in saved_units().items() if v.get("source") == "gsd"}
    tied = reconciled() if gu else {}
    for u in out:
        if u in gu:
            out[u] = [(t, dict(c, attribution=gsd_attribution(gu[u], c, tied))) for t, c in out[u]]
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
        if u not in f or u not in s or f[u].get("source") == "gsd":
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
        if src.get(u) == "gsd":
            continue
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
