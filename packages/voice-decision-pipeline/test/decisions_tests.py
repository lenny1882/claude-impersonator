"""Decision extraction (PLAN §4.9) on made-up anonymised records added to the
voice fixtures' state, with the stand-in claude:

    python decisions_tests.py

VDP_STATE, VDP_CLAUDE and PYTHONPATH are set by run-tests.sh. Prints one
"ok <name>" or "FAIL <name>: <why>" line per check.
"""

import json
import os

from vdp import decisions, decisionsreview, gsd, settings, state

RESULTS = []


def check(name, cond, why=""):
    RESULTS.append(name)
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f": {why}"), flush=True)


def rec(i, conv, ts, text, author="self-01", source="transcripts", flags=("item", "no-voice"), sf=None):
    return {"id": i, "source": source, "conversation": conv, "author": author, "audience": None, "ts": ts,
            "text": text, "tags": [{"type": f} for f in flags], "context_ids": [], "reactions": [],
            "source_fields": sf or {}, "replacements": [], "schema_version": 1}


T = []
# A session: Claude offers two numbered choices; the owner answers "2";
# then ordinary messages, one far enough on to start no unit of its own.
T.append(rec("t1", "s1", "2024-02-01T10:00:00Z", "2",
             sf={"preceding_reply": "Which store?\n1. postgres (recommended)\n2. sqlite\nWhich one?", "project": "proj-01"}))
for k in range(2, 12):
    T.append(rec(f"t{k}", "s1", f"2024-02-01T10:{k:02d}:00Z", f"carry on with step {k}",
                 sf={"preceding_reply": f"done step {k}", "project": "proj-01"}))
# A discuss-phase session for phase 1, then an AskUserQuestion answer in it.
T.append(rec("t19", "s2", "2024-02-02T08:59:00Z", "/gsd:discuss-phase 1 --batch", sf={"project": "proj-01"}))
T.append(rec("t20", "s2", "2024-02-02T09:00:00Z", "",
             flags=("item", "ask-user", "no-voice"),
             sf={"questions": [{"question": "Which test runner should the store layer use?", "header": "Test runner",
                                "options": ["vitest (Recommended)", "jest"]}],
                 "answers": {"Which test runner should the store layer use?": "vitest (Recommended)"},
                 "preceding_reply": "", "project": "proj-01"}))
# A correction.
T.append(rec("t30", "s3", "2024-02-03T09:00:00Z", "no, don't add a cache there",
             sf={"preceding_reply": "I added a cache.", "project": "proj-01"}))
state.write_jsonl(state.anon_file("transcripts"), T)
G = [rec("g1", "gsd-1", "2024-02-05T00:00:00Z", "Test runner\nUse vitest for the postgres store layer, rather than jest.",
         source="gsd", sf={"kind": "context-decision", "file": "phases/01/01-CONTEXT.md", "section": "Test runner",
                           "repo_name": "proj-01"}),
     rec("g2", "gsd-1", "2024-02-05T00:00:00Z", "[Rule 3 - Blocking] Installed jose\n- **Fix:** npm install jose",
         source="gsd", flags=("item", "no-voice", "deviation:rule-3"),
         sf={"kind": "deviation", "file": "phases/01/01-01-SUMMARY.md", "rule": 3, "repo_name": "proj-01"})]
state.write_jsonl(state.anon_file("gsd"), G)

# Two owner messages in one Slack thread, each the other's context: both
# build the same span, which is one unit.
S = list(state.read_jsonl(state.anon_file("slack")))
for i, o in (("sd1", "sd2"), ("sd2", "sd1")):
    r = rec(i, "C-dup", f"2024-02-06T10:0{i[-1]}:00Z", "lunch at noon then", source="slack",
            sf={"thread_ts": "thread-dup"})
    r["context_ids"] = [o]
    S.append(r)
# A Slack decision, so the case check holds a case once GSD is out of it.
S.append(rec("sr1", "C-r", "2024-02-07T10:00:00Z", "use sqlite rather than postgres here", source="slack",
             sf={"thread_ts": "thread-r"}))
state.write_jsonl(state.anon_file("slack"), S)

us = decisions.units(log=lambda *a: None)
by = {tuple(u["records"]): u for u in us}
check("every unit id is listed once", len({u["id"] for u in us}) == len(us),
      len(us) - len({u["id"] for u in us}))
check("owner messages in one thread building the same span are one unit",
      sum(1 for u in us if set(u["records"]) == {"sd1", "sd2"}) == 1)
t_units = [u for u in us if u["source"] == "transcripts"]
first = next(u for u in t_units if "t1" in u["records"])
check("a numbered-choice reply and its answer start a unit with the next 6 messages",
      first["candidate"] and first["records"] == [f"t{k}" for k in range(1, 8)], first["records"])
check("messages after that window are sample-pool units of their own",
      all(not u["candidate"] and len(u["records"]) == 1 for u in t_units if u["records"][0] in ("t8", "t9", "t10", "t11")))
check("an AskUserQuestion answer is a candidate, its question and answer in the text",
      any(u["candidate"] and "[Claude asked] Which test runner" in u["text"] and "vitest (Recommended)" in u["text"]
          for u in t_units))
check("a correction is a candidate", any(u["candidate"] and "t30" in u["records"] for u in t_units))
g = [u for u in us if u["source"] == "gsd"]
check("every GSD record is a candidate unit", len(g) == 2 and all(u["candidate"] for u in g))
check("a CONTEXT.md decision carries its discuss session's question",
      any("[from its discuss session]" in u["text"] and "Which test runner" in u["text"] for u in g))
check("the sample grows step by step, each step holding the one before",
      decisions.sample(us, 1) <= decisions.sample(us, 2) and len(decisions.sample(us, 2)) >= len(decisions.sample(us, 1)))

# Approval.
try:
    decisions.run("first", log=lambda *a: None)
    ran = True
except SystemExit as e:
    ran = "isn't approved" not in str(e)
check("no pass runs before the prompt is approved", not ran)
page = decisionsreview.get("/decisions/prompt")
check("the prompt page shows the prompt, the kinds and an approve button",
      "libraries-tooling" in page and "Approve this prompt" in page and "Only types 1 to 4 are decisions" in page
      and "The GSD reconcile prompt" in page)
decisionsreview.post("/api/decisions/approve", {"version": decisions.prompt_version()})
check("approving records the prompt version", decisions.approved())
s = settings.load()
s["decisions"]["kinds"] = {**s["decisions"]["kinds"], "other": "anything else at all"}
state.write_json(settings.file(), s)
check("a changed kind definition needs approving again", not decisions.approved())
decisionsreview.post("/api/decisions/approve", {"version": decisions.prompt_version()})

# The passes.
rc1 = decisions.run("first", log=lambda *a: None)
rc2 = decisions.run("second", log=lambda *a: None)
f, s2 = decisions.read_pass("first"), decisions.read_pass("second")
sent = decisions.to_send(decisions.units(log=lambda *a: None))
check("both passes read every candidate and sampled unit", rc1 == rc2 == 0 and len(f) == len(s2) == len(sent),
      (rc1, rc2, len(f), len(s2), len(sent)))
cf = os.environ.get("FAKE_CLAUDE_COUNT")
before = int(open(cf).read()) if cf and os.path.exists(cf) else None
decisions.run("first", log=lambda *a: None)
check("a rerun sends nothing already read", before is None or int(open(cf).read()) == before)
ds = decisions.disagreements()
check("a unit the passes read differently is a disagreement, naming the field",
      ds and all(d["fields"] == ["kind"] for d in ds), ds)
d = decisions.draw_disagreements()
c = decisions.draw_check()
check("the disagreement sample stands while the prompt is unchanged", decisions.draw_disagreements() == d)
g0 = dict(d, prompt="an-older-prompt")
state.write_json(decisions.grades_file(), g0)
d = decisions.draw_disagreements()
check("the disagreement sample is drawn again after a prompt change with no grade standing",
      d["prompt"] == decisions.prompt_version() and d["round"] == g0["round"] + 1 and d["earlier"][-1]["prompt"] == "an-older-prompt", d)
check("the disagreement sample and the case check are drawn", d["decisions"] and d["ids"] and c["ids"], (d, c))
check("the disagreement sample is of decisions, each in a unit it names",
      all(u in d["ids"] for u, _ in d["decisions"]) and len(d["decisions"]) <= decisions.DISAGREE_SAMPLE, d)
strip = lambda cs: [{k: v for k, v in c.items() if k != "attribution"} for c in cs]
check("the final reading is the first pass's", all(strip(decisions.final()[x]) == f[x]["decisions"] for x in f))
check("no GSD unit is in the disagreement sample or the case check",
      all(f[u]["source"] != "gsd" for u in d["ids"]) and all(f[r.split("#")[0]]["source"] != "gsd" for r in c["ids"])
      and any(x["source"] == "gsd" for x in decisions.disagreements()), (d["ids"], c["ids"]))
gid = next(u for u in f if f[u]["source"] == "gsd" and f[u]["decisions"]
           and any("Test runner" in x["text"] for x in decisions.units(log=lambda *a: None) if x["id"] == u))
check("a GSD case no exchange is tied to yet is attributed to no one",
      [x["attribution"] for x in decisions.final()[gid]] == ["none"], decisions.final()[gid])
rcn = decisions.reconcile(log=lambda *a: None)
check("reconcile ties a GSD case to its discuss-session answer, quoted word for word, and it is yours",
      rcn == 0 and [x["attribution"] for x in decisions.final()[gid]] == ["owner"], decisions.final()[gid])
before_r = int(open(cf).read()) if cf and os.path.exists(cf) else None
decisions.reconcile(log=lambda *a: None)
check("a rerun of reconcile sends nothing already reconciled", before_r is None or int(open(cf).read()) == before_r)
check("the case check is drawn from the first pass's reading", c.get("basis") == "first-sent"
      and all(r.rsplit("#", 1)[1][0] == "f" for r in c["ids"]), c["ids"])
u, key = d["decisions"][0]
decisionsreview.post("/api/decisions/disagree", {"unit": u, "item": key, "pick": "second"})
check("a decision graded for the second pass takes its reading",
      decisions.final()[u][0]["kind"] == s2[u]["decisions"][0]["kind"])
try:
    decisionsreview.post("/api/decisions/disagree", {"unit": u, "item": key, "pick": "yes"})
    refused = False
except ValueError:
    refused = True
check("a grade that doesn't fit the decision is refused", refused)
decisionsreview.post("/api/decisions/disagree", {"unit": u, "item": key, "pick": "neither"})
check("a decision graded Neither is left out of the final reading", decisions.final()[u] == [], decisions.final()[u])
gone = [ref for ref in c["ids"] if decisions.case(ref) is None]
check("a check case whose decision was graded out is gone", gone and all(r.startswith(u + "#") for r in gone), gone)
try:
    decisionsreview.post("/api/decisions/check", {"ref": gone[0], "verdict": "right"})
    refused = False
except ValueError:
    refused = True
check("a gone check case can't be answered", refused)
for ref in c["ids"]:
    if ref not in gone:
        decisionsreview.post("/api/decisions/check", {"ref": ref, "verdict": "right"})
r = decisions.check_result()
check("a case check with nothing wrong passes, gone cases needing no answer",
      r["done"] and r["passed"] and r["gone"] == len(gone) and r["size"] == len(c["ids"]) - len(gone), r)
pg = decisionsreview.get("/decisions/check")
check("the case-check page shows a gone case without buttons and live ones with the passage",
      "nothing to check" in pg and "Where it comes from (quote marked)" in pg
      and pg.count("Holds the decision as made") == len(c["ids"]) - len(gone), pg[:2000])
for pg in ("/decisions", "/decisions/check", "/decisions/disagree"):
    html = decisionsreview.get(pg)
    check(f"page {pg} renders", html and "Traceback" not in html)
fin = decisions.final_tagged()
check("a check case looked up with the final reading passed in is the same case",
      all(decisions.case(r) == decisions.case(r, fin) for r in c["ids"]))
check("check ids name cases by tag", all("#s" in r or "#f" in r for r in c["ids"]), c["ids"])
check("a check id names its case by tag", decisions.case("x#f0", {"x": [("f0", {"q": 1})]}) == {"q": 1})


def case_(q, quote, **kw):
    base = {"question": q, "options_offered": ["vitest", "jest"], "options_added": [], "recommended_first": "",
            "recommended_last": "vitest", "ending": "option", "choice": "vitest", "origin": "own_pick",
            "decided_by": "owner", "from": "", "reason": "", "reason_inferred": False, "kind": "test-approach",
            "outcome": "kept", "outcome_ref": "", "quote": quote}
    return {**base, **kw}


x = case_("Which test runner?", "go with vitest")
y = case_("Which test runner to use?", "go with vitest", origin="accepted_recommendation")
z = case_("Lint before commit?", "also unrelated")
w = case_("Ship on Friday?", "next thing", kind="other")
same = case_("Keep the colleague's review?", "fine by me")

# Each decision of a unit is graded on its own.
its = decisions.items([x, same, z], [same, y, w])
check("a unit's decisions are paired by likeness: read differently, read alike, found by one pass",
      [(i["key"], i["same"]) for i in its] == [("0:1", False), ("1:0", True), ("2:-", False), ("-:2", False)], its)
check("readings the comparison finds alike are alike decision by decision",
      all(i["same"] for i in decisions.items([x, same], [same, x])))
# The same decisions listed in another order, with kinds that sort them
# differently, pair by likeness, not by order.
p1 = case_("Should price be required?", "price!", choice="Make price required", kind="code-structure")
p2 = case_("Should deviceId be required?", "id!", choice="Make deviceId required", kind="other")
check("the same decisions in another order pair by likeness and read alike",
      decisions.compare([p1, p2], [{**p2, "kind": "code-structure"}, {**p1, "kind": "code-structure"}]) == ["kind"]
      and [i["key"] for i in decisions.items([p1, p2], [p2, p1])] == ["0:1", "1:0"]
      and decisions.compare([p1, p2], [p2, p1]) == [])
check("two different decisions quoting the same comment don't pair",
      decisions.pair([case_("Ship on Friday?", "the same long review comment", choice="Ship Friday", kind="other")],
                     [case_("Which logger to use?", "the same long review comment", choice="Use pino")]) == ([], [0], [0]))
check("an outcome kept against unknown is no disagreement; against reversed it is",
      decisions.differ(case_("Q?", "q", outcome="kept"), case_("Q?", "q", outcome="unknown")) == []
      and decisions.differ(case_("Q?", "q", outcome="kept"), case_("Q?", "q", outcome="reversed")) == ["outcome"])
check("a choice worded with a doubled last letter reads alike",
      decisions.differ(case_("Q?", "q", choice="Deferred."), case_("Q?", "q", choice="Defer adding totalFound")) == [])
check("one choice worded two ways reads alike",
      decisions.differ(case_("Q?", "q", choice="Use vitest for the unit tests"),
                       case_("Q?", "q", choice="Unit tests run on vitest")) == [])
check("two different choices differ on the choice",
      decisions.differ(case_("Q?", "q", choice="Use vitest"), case_("Q?", "q", choice="Keep jest")) == ["choice"])
check("a choice against none differs on the choice",
      decisions.differ(case_("Q?", "q", choice="Use vitest"), case_("Q?", "q", choice="")) == ["choice"])
check("who a decision came from is compared, self-01 counting as no one else",
      decisions.differ(case_("Q?", "q", **{"from": "client-03"}), case_("Q?", "q")) == ["from"]
      and decisions.differ(case_("Q?", "q", **{"from": "self-01"}), case_("Q?", "q")) == [])
pv = decisions.prompt_version()
saved = list(state.read_jsonl(decisions.path("units.jsonl")))
saved += [{"id": "umixed", "source": "slack", "project": "", "records": [], "owner": [], "text": "", "candidate": True},
          {"id": "ustale", "source": "slack", "project": "", "records": [], "owner": [], "text": "", "candidate": False}]
state.write_jsonl(decisions.path("units.jsonl"), saved)
for which, cs in (("first", [x, same, z]), ("second", [same, y, w])):
    with open(decisions.pass_file(which), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"unit": "umixed", "source": "slack", "decisions": cs, "prompt": pv, "model": which}) + "\n")
with open(decisions.pass_file("first"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"unit": "ustale", "source": "slack", "decisions": [z], "prompt": "older", "model": "first"}) + "\n")
check("a unit a pass read that is no longer sent is left out of the final reading",
      "ustale" not in decisions.sent_ids() and "ustale" not in decisions.final() and "umixed" in decisions.final())
check("and out of a redo", "ustale" not in decisions.redo_set({"all"}, "pv-stale"))
g = state.read_json(decisions.grades_file())
g["ids"].append("umixed")
g["decisions"] += [["umixed", k] for k in ("0:1", "2:-", "-:2")]
state.write_json(decisions.grades_file(), g)
check("an ungraded unit's final reading is the first pass's", decisions.final()["umixed"] == [x, same, z])
decisions.grade("umixed", "0:1", "second")
decisions.grade("umixed", "2:-", "notmine")
decisions.grade("umixed", "-:2", "mine")
fu = decisions.final_tagged()["umixed"]
check("graded per decision: each kept from the side picked, someone else's dropped, one only the second found kept "
      "as yours", fu == [("f0", y), ("f1", same), ("s2", w)], fu)
decisions.grade("umixed", "0:1", "notmine")
check("a decision both list but that isn't yours is dropped, only that one", decisions.final()["umixed"] == [same, w])
for bad in ("yes", "mine"):
    try:
        decisions.grade("umixed", "0:1", bad)
        refused = False
    except ValueError:
        refused = True
    check(f"{bad} isn't a grade for a decision both list", refused)
gr = decisions.grades_result()
check("the grades are counted by pass, with someone else's apart",
      gr["notmine"] >= 1 and gr["only"]["first"]["notmine"] == 1 and gr["only"]["second"]["mine"] == 1, gr)
try:
    decisions.grade("umixed", "1:0", "first")
    refused = False
except ValueError:
    refused = True
check("a decision both read alike can't be graded", refused)
# A sample drawn as whole units (the earlier form) is redrawn as decisions,
# its standing grades kept in it.
g = state.read_json(decisions.grades_file())
old = {k: v for k, v in g.items() if k != "decisions"}
state.write_json(decisions.grades_file(), old)
d3, picks3 = decisions.sampled()
check("a sample of units is redrawn as decisions, standing grades kept with their decisions",
      d3["round"] == g["round"] + 1 and ["umixed", "0:1"] in picks3 and ["umixed", "-:2"] in picks3
      and d3["items"]["umixed"]["0:1"]["pick"] == "notmine" and d3["earlier"][-1]["ids"] == old["ids"], d3)
check("and the grades count as before", decisions.grades_result()["only"]["second"]["mine"] == 1)
x2 = {**x, "origin": "dictated"}
per_u = state.read_json(decisions.grades_file())["items"]["umixed"]
check("a grade still stands while its cases are unchanged",
      decisions.unit_grades([x, same, z], [same, y, w], per_u).get("0:1") == "notmine")
check("a grade given against cases since read again no longer applies",
      "0:1" not in decisions.unit_grades([x2, same, z], [same, y, w], per_u))
rt = decisions.rates()
check("disagreement rates are worked out per field and per kind",
      rt["fields"]["found"]["differ"] >= 1 and "origin" in rt["fields"] and set(rt["kinds"]) == set(decisions.cfg()["kinds"]), rt)
hit = decisions.redo_set({"other"}, "pv-test")
check("a redo by kind chooses the units where either pass gave that kind", "umixed" in hit, hit)
check("a redo by field chooses the units whose readings differ on it",
      "umixed" in decisions.redo_set({"found"}, "pv-test2") and "umixed" not in decisions.redo_set({"decided_by"}, "pv-test3"))
try:
    decisions.run("first", redo=["nonsense"], log=lambda *a: None)
    refused = False
except SystemExit:
    refused = True
check("a redo of an unknown name is refused", refused)

# The disagreement page's short view.
txt = ("[self-01] should we use vitest or jest here\n[Claude] vitest is lighter (Recommended)\n"
       "[code] block\n[colleague-07] fine by me\n[self-01] go with vitest\n[Claude] done\n"
       "[Claude] next thing\n[self-01] unrelated chat\n[self-01] also unrelated\n[Claude] ok\n[self-01] end")
ms = decisionsreview.messages(txt)
check("a unit's text splits into messages at speaker tags, not at [code]",
      len(ms) == 10 and ms[1].startswith("[Claude] vitest") and "[code] block" in ms[1], ms)
check("a quote is found in its message word for word, or by most shared words",
      decisionsreview.quote_at(ms, "go with vitest") == 3 and decisionsreview.quote_at(ms, "Go with Vitest, ok") == 3
      and decisionsreview.quote_at(ms, "nothing like it") is None)
unit = {"source": "transcripts", "project": "", "text": txt}
its_m = {i["key"]: i for i in decisions.items([x, same, z], [same, y])}
v = decisionsreview.decision_view("umixed", unit, [x, same, z], [same, y], its_m["0:1"], {"A": "first", "B": "second"},
                                  "first")
check("a decision read differently is shown on its own with its buttons, posting its key",
      "ddg(this,'umixed','0:1','first')" in v and "Not your decision" in v and "Only A lists" not in v
      and "Keep the colleague" not in v, v)
check("a grade already given shows pressed", "data-v=first aria-pressed=true" in v, v)
check("a decision both read shows only the fields that differ, side by side",
      "accepted_recommendation" in v and "own_pick" in v and ">kind<" not in v, v)
v1 = decisionsreview.decision_view("umixed", unit, [x, same, z], [same, y], its_m["2:-"], {"A": "first", "B": "second"},
                                   None)
check("a decision only one side found is shown as that side's alone",
      "Only A lists this decision" in v1 and "ddg(this,'umixed','2:-','mine')" in v1 and "A decision, not yours" in v1, v1)
check("the passage marks the decision's quotes and leaves out messages far from them",
      "<mark>go with vitest</mark>" in v and "[self-01] end" not in v and "<mark>also unrelated</mark>" in v1, (v, v1))
v2 = decisionsreview.decision_view("umixed", unit, [x], [], decisions.items([x], [])[0], {"A": "second", "B": "first"},
                                   None)
check("where one side found no decision, the other's is shown as found by it alone",
      "B lists a decision here; A lists none." in v2, v2)
pg = decisionsreview.get("/decisions/disagree")
check("the disagreement page has one card a sampled decision",
      pg.count("class=card") == len(decisions.sampled()[1]), pg[:1500])

k = decisions.catch_rate()
check("the catch rate is worked out from the sample", "state" in k and k.get("read", 0) >= 0, k)
decisions.sample_more(log=lambda *a: None)
check("sample-more adds a step", decisions.sample_state()["step"] == 2)

# GSD attribution (PLAN §4.9).
reply = ("Two questions.\n\n1. **How does the user confirm?**\n   (a) **Staged in the composer.** A thumbnail.\n"
         "   (b) **A dialog.**\n\n2. **Which sources wait?**\n   (a) **Both.**\n   (b) **Library only.**\n\n"
         "Reply with something like \"1a, 2a\".")
ex = decisions._exchanges(rec("x1", "s9", "2024-03-01T00:00:00Z", "1a, 2b", sf={"preceding_reply": reply}))
check("answers given as codes to numbered, lettered questions are one exchange a question",
      len(ex) == 2 and "How does the user confirm?" in ex[0] and ex[0].endswith("(a) **Staged in the composer.** A thumbnail.")
      and ex[1].endswith("(b) **Library only.**"), ex)
check("a message answering no question is no exchange",
      decisions._exchanges(rec("x2", "s9", "2024-03-01T00:00:00Z", "thanks", sf={"preceding_reply": "Done."})) == [])
ss = [{"conversation": "w", "phase": "27", "ts": "2024-03-01T00:00:00Z", "project": "p27-widget-colour-picker", "exchanges": ["e"]},
      {"conversation": "v", "phase": "28", "ts": "2024-03-01T00:00:00Z", "project": "p28-widget-colour-picker", "exchanges": ["e"]}]
g27 = rec("g27", "gsd-2", "2024-03-02T00:00:00Z", "Confirm\nStaged.", source="gsd",
          sf={"kind": "context-decision", "file": "phases/27-widget-colour-picker/27-CONTEXT.md",
              "section": "Confirm", "repo_name": "proj-02"})
check("a phase's discuss session is found in a worktree sharing the phase folder's words, by phase number",
      (decisions.session_for(g27, ss) or {}).get("conversation") == "w")
check("no session is found for a record written before it",
      decisions.session_for(dict(g27, ts="2024-02-01T00:00:00Z"), ss) is None)
check("a STATE.md decision takes the phase its text names",
      decisions.phase_of(rec("g3", "gsd", "2024-03-02T00:00:00Z", "[Phase 027] kept it", source="gsd",
                             sf={"kind": "state-decision", "file": "STATE.md"}))[0] == "27")
cs_ = case_("Which runner?", "Use vitest")
uu = {"id": "ug", "gsd_kind": "context-decision", "section": "Runner", "discuss": [],
      "record": "Runner\n- Use vitest. User decision, jest rejected.\n- Use pino for logs, as the app user selected."}
check("a record citing your answer in the case's own bullet makes it yours",
      decisions.gsd_attribution(uu, cs_, {}) == "owner")
check("app behaviour worded with \"user\" is no citation",
      decisions.gsd_attribution(uu, case_("Which logger?", "Use pino for logs"), {}) == "none")
check("a Rule 1-3 deviation is the executor's; a Rule 4 one with no citation is no one's",
      decisions.gsd_attribution(dict(uu, gsd_kind="deviation", rule=3), cs_, {}) == "executor"
      and decisions.gsd_attribution(dict(uu, gsd_kind="deviation", rule=4, record="Asked."), cs_, {}) == "none")
check("a Claude's Discretion section is no one's", decisions.gsd_attribution(dict(uu, section="Claude's Discretion"), cs_, {}) == "none")
check("a reconcile tie holds only where its quote is the answer word for word",
      decisions.answer_holds("[Claude asked] Q? [self-01 answered] Use  Vitest please", "use vitest")
      and not decisions.answer_holds("[Claude asked] use vitest? [self-01 answered] no", "use vitest")
      and not decisions.answer_holds("[Claude asked] Q? [self-01 answered] x", ""))

# Deviation entries in SUMMARY.md, in the formats seen.
txt = """## Deviations from Plan

**1. [Rule 1 - Bug] Fixed a thing**
- **Fix:** it

**2. [Rule 3 — Blocking] `x` installed; more words
- **Fix:** ran it

**3. [Rule 4 deferred, asked the owner] Kept the old API.** detail

**4. [Rule 1] Short**
---
**Total deviations:** 4
"""
dv = gsd.deviations(txt)
check("deviation entries are read in every format seen",
      [(x[0], x[2]) for x in dv] == [(1, "Fixed a thing"), (3, "`x` installed; more words"),
                                     (4, "Kept the old API. detail"), (1, "Short")], dv)
check("a deviation's body stops at the rule line", "Total deviations" not in dv[-1][3])
print(f"{len(RESULTS)} decisions checks")
