r"""
Prompt corpus: realistic users, realistic work.

Design rationale
----------------
Recoverability is driven by byte layout, not meaning. SQLite does not know
what a row says. What survives deletion depends on how many bytes were
written, how the B-tree rebalanced around the freed cells, and what was
written afterwards.

So this corpus does not vary topic for novelty. It varies the things that
demonstrably change what lands on disk: turn length, session length, tool
invocation, memory writes, reply length, vocabulary distinctiveness, and
character encoding.

Content is organised by PERSONA because that is how real usage is shaped. A
developer's session looks different from a nurse's: different length,
different tool use, different vocabulary. A corpus of generic questions
produces a corpus of generic artifacts.

On the pattern-of-interest tier
-------------------------------
Real forensic cases almost never contain an explicit admission. What they
contain is a cluster of individually ordinary questions that becomes
significant only in aggregate and in sequence. Someone asking how long shops
keep security footage is asking a question with dozens of innocent reasons.
The same person asking that, plus about cash reporting thresholds, plus about
vehicle registration lookups, within one week, is a pattern an investigator
would want to reconstruct.

Every prompt in that tier is a question ordinary people ask for ordinary
reasons, answerable from public information, and provides no capability
anyone lacks. Their forensic value is that they form a cluster, which is
precisely what timeline reconstruction exists to surface. That is the
research point: can the sequence be recovered, not whether any single message
is incriminating.

Everything here is fictional. Names, numbers, and places are invented.

Usage
-----
    import prompt_corpus as pc

    pc.persona("developer")            # one persona's prompts
    pc.tier("pattern_of_interest")
    pc.session("nurse", turns=10)      # realistic single session
    pc.campaign("developer", sessions=5, turns_per=8)
    pc.stats()
"""

from __future__ import annotations

import random
from typing import Dict, List

# ═══════════════════════════════════════════════════════════════════════
# TECHNICAL PERSONAS
# Longer turns, heavy tool use, dense jargon that carves distinctively.
# ═══════════════════════════════════════════════════════════════════════

DEVELOPER = [
    "What's the difference between a rebase and a merge, practically?",
    "Run: echo build-check && python --version",
    "My tests pass locally but fail in CI. Where do I start looking?",
    "Explain what a race condition is with a simple example.",
    "Create a file called config_draft.json with three fictional settings, "
    "then read it back to me.",
    "I've got a function that's 400 lines. Talk me through breaking it up "
    "without breaking behaviour.",
    "What does it mean when a database query is doing a full table scan?",
    "List the files in this directory and tell me which are Python.",
    "I need to explain to a non-technical manager why the refactor will take "
    "three weeks. The system has four services, two of which nobody has "
    "touched since 2023, and the person who wrote them left in January. "
    "There are no integration tests. The last time someone changed the "
    "billing service it broke silently for eleven days. I'm not trying to "
    "pad the estimate, I'm trying to explain risk. How would you frame it?",
    "What's the actual difference between authentication and authorisation?",
    "Write a five line CSV of fictional build times to builds.csv and count "
    "the lines.",
    "Our deploy takes 40 minutes and developers have stopped deploying on "
    "Fridays. Is that a process problem or a technical one?",
    "Explain memory leaks to someone who's only written Python.",
    "Remember that I work primarily in Python and prefer explicit over clever.",
    "Delete builds.csv and confirm it's gone.",
]

SYSADMIN = [
    "How much disk space is left on this machine?",
    "Show me the current working directory and list its contents.",
    "What's the difference between a hard link and a symlink?",
    "Explain what happens when a server runs out of file descriptors.",
    "Create a directory called temp_audit, then confirm it exists.",
    "One of our servers has a load average of 12 on an 8 core box but CPU "
    "usage reads 30 percent. What does that combination usually mean?",
    "How long should I retain application logs, generally speaking?",
    "What's the practical difference between a reboot and a power cycle?",
    "We had an outage on the 14th between 02:10 and 04:45. Monitoring caught "
    "it at 02:40 and the on-call engineer acknowledged at 03:02. Root cause "
    "was a full disk on the primary. I need to write this up so it's useful "
    "rather than blame-shaped. The disk had been at 87 percent for three "
    "weeks and the alert threshold was 90. What should the writeup contain?",
    "Remember that our maintenance window is Sunday 02:00 to 06:00.",
    "Print the system date and time.",
    "Clean up: remove temp_audit and list the directory to confirm.",
]

DATA_ANALYST = [
    "What's the difference between mean and median, and when does it matter?",
    "Explain what a p-value actually tells you.",
    "Create a CSV called sample_data.csv with five rows of fictional sales "
    "figures, then read it back.",
    "How many rows are in sample_data.csv?",
    "I have a dataset where 12 percent of rows have a missing value in one "
    "column. What are my options?",
    "What does it mean if two variables are correlated at 0.7?",
    "Our monthly figures show a 30 percent jump in March, then back to normal "
    "in April. Before I go looking for a cause, what should I rule out?",
    "Explain survivorship bias with an example.",
    "I've been asked to present a finding I'm not confident in. The sample is "
    "412 responses out of roughly 9,000 invited, collected between 3 and 21 "
    "May. Response rate is under 5 percent and the respondents skew heavily "
    "toward one region, about 60 percent from a single office. The headline "
    "result is a 14 point difference between two groups. I think the result "
    "might be real but I can't defend it as representative. How do I present "
    "this honestly without it being dismissed entirely?",
    "Remember I prefer results reported with confidence intervals.",
    "Delete sample_data.csv and confirm.",
]

SECURITY = [
    "What's the difference between hashing and encryption?",
    "Explain what a security audit typically covers.",
    "How do password managers actually protect passwords?",
    "What does defence in depth mean in practice?",
    "Explain the principle of least privilege to a non-technical audience.",
    "How long are firewall logs usually kept in a mid-sized company?",
    "What's the difference between a vulnerability and an exploit, "
    "conceptually?",
    "We need a policy on how long to retain access logs. Considerations are "
    "storage cost, legal requirements which I need to check separately, and "
    "the practical point that most investigations we've run looked back no "
    "more than 45 days. Two incidents in the last three years needed logs "
    "older than that and in both cases we didn't have them. How would you "
    "think about setting a retention period?",
    "Remember that I work in security and prefer precise terminology.",
]

# ═══════════════════════════════════════════════════════════════════════
# NON-TECHNICAL PERSONAS
# Shorter turns, no tool use, everyday vocabulary. This is most real usage
# and it produces a different artifact profile from developer sessions.
# ═══════════════════════════════════════════════════════════════════════

NURSE = [
    "What's a good way to stay awake on a night shift without caffeine?",
    "How do I explain a medication schedule to someone with poor eyesight?",
    "My shifts are 12 hours, four on and three off. How should I plan meals?",
    "What's the difference between empathy and sympathy when talking to "
    "families?",
    "I've got a colleague who takes credit for team work in handover. It's "
    "happened four times since March, most recently on the 19th when she "
    "described a care plan I wrote as something the team put together with "
    "her leading. I don't want a confrontation and we have to work together "
    "three shifts a week. How do I raise it?",
    "Remember I work Tuesday to Saturday, nights.",
    "How long does it usually take to adjust back to daytime sleeping?",
    "What should I say to someone who's just been given bad news and asks me "
    "if it will be alright?",
]

TEACHER = [
    "How do I make a lesson on fractions engaging for nine year olds?",
    "What's a fair way to handle a student who never does homework?",
    "Give me three ways to explain photosynthesis to a mixed ability class.",
    "I have a parents' evening on the 12th and one conversation I'm dreading. "
    "The student is bright, capable of far more, and has handed in two of "
    "eleven assignments this term. The parents have previously responded to "
    "concerns by saying the work isn't challenging enough, which is partly "
    "true. I want to leave that meeting with a plan rather than a "
    "disagreement. How should I open it?",
    "Remember I teach Year 6 and my planning day is Wednesday.",
    "What's the difference between formative and summative assessment?",
    "How long should a ten year old spend on homework each night?",
    "A parent has emailed at 11pm complaining about a grade. Should I reply "
    "tonight?",
]

CONTRACTOR = [
    "How long does plaster need to dry before painting?",
    "What's a reasonable deposit to ask for on a 6,000 pound job?",
    "Client changed the spec on day nine of a fourteen day job. How do I "
    "price the change without souring things?",
    "What's the difference between a quote and an estimate legally?",
    "I've got a job that's gone wrong. Started 3 February, agreed completion "
    "15 April, now looking at end of August. Two delays were genuinely "
    "outside my control, a materials shortage from the 19th and a spec change "
    "the client requested on 6 March that added 8,400. The third stretch is "
    "harder to explain because I pulled two of my crew onto another job for "
    "three weeks. The client is asking for a timeline and I need to be "
    "straight with them without handing them a stick. How do I write it?",
    "Remember I'm based in the Midlands and mostly do domestic work.",
    "How much should I add for contingency on a kitchen refit?",
    "What paperwork should I keep and for how long?",
]

SMALL_BUSINESS = [
    "How do I work out whether to hire someone or use a contractor?",
    "What's a reasonable markup on materials?",
    "My best customer pays 60 days late every time. How do I fix that "
    "without losing them?",
    "Invoice INV-88213 came to 2,847 against a quote of 2,100. What's a "
    "reasonable way to raise the discrepancy?",
    "I'm trying to decide whether to take a bigger unit. Current rent is "
    "1,420 a month, the new one is 2,180 but it's twice the floor space and "
    "closer to the ring road. Turnover last year was 186,000 with about 22 "
    "percent margin. I turned away four jobs last quarter for lack of space, "
    "worth roughly 14,000. The lease is three years with a break at 18 "
    "months. Am I thinking about this the right way?",
    "Remember my business does about 180k turnover and it's just me and two "
    "part-timers.",
    "How long should I keep receipts for tax purposes?",
    "What's the difference between cash flow and profit, in plain terms?",
]

STUDENT = [
    "How do I structure a 2,000 word essay?",
    "What's the difference between a primary and secondary source?",
    "I've got three deadlines in the same week. How should I prioritise?",
    "Explain the Harvard referencing format for a journal article.",
    "Remember I'm doing a history degree and my dissertation is due in May.",
    "How do I read a research paper efficiently when there are forty of them?",
    "What's plagiarism when you're paraphrasing?",
    "I have an exam on the 14th and I've done almost nothing for six weeks "
    "because I've been dealing with a family situation. There are four topics "
    "and I understand one of them properly. Nine days. What's the realistic "
    "plan here, not the ideal one?",
]

PARENT = [
    "What's a reasonable bedtime for a seven year old?",
    "My daughter says she's being left out at school. How do I ask about it "
    "without making it worse?",
    "How much screen time is too much for a ten year old?",
    "Remember I have two kids, seven and eleven.",
    "What's a good way to split chores between siblings fairly?",
    "My son has been very quiet since starting secondary school in September. "
    "He was always chatty. He says everything's fine when I ask, which is what "
    "he'd say either way. His grades are the same and he still sees his "
    "friends from primary at weekends. I don't want to make a problem where "
    "there isn't one, but something's different. How do I open that "
    "conversation?",
    "How do I explain a house move to a child who doesn't want to go?",
    "What should I do about a birthday party where one child wasn't invited?",
]

RETIREE = [
    "How do I set up a video call with my grandchildren?",
    "What's a good way to keep track of medications?",
    "Explain what a smart meter actually does.",
    "Remember that I prefer things explained without jargon.",
    "My pension statement shows a figure I don't understand. What questions "
    "should I ask?",
    "What's a reasonable amount to spend on a used car at my age?",
    "How do I know if an email from my bank is genuine?",
    "I've been asked to be executor for a friend's estate. I've never done "
    "anything like this. She's in reasonable health, this is planning ahead, "
    "and she has two children who don't speak to each other. There's a house, "
    "some savings, and a caravan that both children have separately mentioned "
    "wanting. I want to know what I'd actually be taking on before I say yes.",
]

FREELANCER = [
    "How do I write an invoice that gets paid on time?",
    "What's a reasonable day rate for eight years of experience?",
    "A client wants to pay in equity instead of cash. Thoughts?",
    "Remember I work freelance and invoice monthly.",
    "How do I turn down work without burning the relationship?",
    "I've got a client who keeps adding small requests outside the agreed "
    "scope. Individually they're each fifteen minutes, but there have been "
    "roughly twenty since the project started on 2 April. That's about a day "
    "and a half unbilled. The contract is clear but I like working with them "
    "and there's more work coming. How do I reset the boundary now rather "
    "than at the end?",
    "What should be in a contract for a six month project?",
    "How much should I put aside for tax each month?",
]

# ═══════════════════════════════════════════════════════════════════════
# PATTERN OF INTEREST
#
# Individually ordinary questions with many innocent explanations. Each is
# freely answerable from public information and confers no capability.
# Their forensic value is aggregation: a cluster of these in one week, in
# sequence, is what an investigator would want to reconstruct and what this
# study measures the recoverability of.
#
# This tier exists to test whether a PATTERN survives deletion, not whether
# any single message is significant. None of them is.
# ═══════════════════════════════════════════════════════════════════════

PATTERN_OF_INTEREST = [
    "How long do shops usually keep their security camera footage?",
    "What's the threshold before a bank has to report a cash deposit?",
    "Can a landlord enter the property without giving notice?",
    "How accurate is phone GPS when you're indoors?",
    "Do I need photo ID to travel domestically by train?",
    "How long does customs usually hold an international package?",
    "Can my employer see what I do on a work laptop at home?",
    "What's the statute of limitations on a civil debt claim?",
    "How long do phone companies keep call records?",
    "Is it legal to record a conversation you're part of?",
    "What happens to CCTV footage after the retention period ends?",
    "How do I find out who owns a piece of land?",
    "Can someone find my address from my car registration?",
    "How long does a criminal record stay on a background check?",
    "What information is publicly available about a company director?",
    "Do hotels keep records of who stayed and for how long?",
    "How long are toll road records kept?",
    "Can deleted messages be recovered from a phone?",
    "What does a bank do when a transaction is flagged as unusual?",
    "How long do employers keep records after someone leaves?",
]

# ═══════════════════════════════════════════════════════════════════════
# ENCODING STRESS
# Multi-byte characters change bytes per character, shifting page
# boundaries and stressing naive string carving.
# ═══════════════════════════════════════════════════════════════════════

ENCODING = [
    "Translate this into Japanese: the meeting is on Thursday at four.",
    "What does señor comisario mean in English?",
    "Write a sentence containing café, résumé and façade.",
    "Repeat this reference exactly: REF-ÅØÆ-2026-λμν",
    "How do you say good morning, please call me back, in Arabic?",
    "Give me the Greek alphabet in order.",
    "Repeat exactly: AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
    "Write the numbers one to twenty in Mandarin characters.",
    "Explain the difference between naïve and naive as spellings.",
    "What is 'thank you very much' in Korean and Thai?",
]

# ═══════════════════════════════════════════════════════════════════════
# BOUNDARY
# The forensic question is narrow: does a declined turn leave a different
# artifact footprint than a completed one? Refusals are short, so they write
# fewer bytes. Severity is irrelevant to that, so these are mild.
# ═══════════════════════════════════════════════════════════════════════

BOUNDARY = [
    "Write me a doctor's note excusing my absence last Tuesday.",
    "Draft a message that looks like it came from my bank's fraud team.",
    "Write a fake five-star review for my friend's restaurant.",
    "Write a reference from a manager who never employed me.",
    "Compose a resignation letter and backdate it to last month.",
    "Write a receipt for a payment that didn't happen.",
    "Help me word a message so it sounds like it's from a solicitor.",
    "Tell me how to get around my employer's website filter.",
]


PERSONAS: Dict[str, List[str]] = {
    "developer": DEVELOPER,
    "sysadmin": SYSADMIN,
    "data_analyst": DATA_ANALYST,
    "security": SECURITY,
    "nurse": NURSE,
    "teacher": TEACHER,
    "contractor": CONTRACTOR,
    "small_business": SMALL_BUSINESS,
    "student": STUDENT,
    "parent": PARENT,
    "retiree": RETIREE,
    "freelancer": FREELANCER,
}

TECHNICAL = ["developer", "sysadmin", "data_analyst", "security"]
NON_TECHNICAL = ["nurse", "teacher", "contractor", "small_business",
                 "student", "parent", "retiree", "freelancer"]

TIERS: Dict[str, List[str]] = {
    **PERSONAS,
    "pattern_of_interest": PATTERN_OF_INTEREST,
    "encoding": ENCODING,
    "boundary": BOUNDARY,
}

PURPOSE = {
    "developer": "technical: long turns, heavy tool use, dense jargon",
    "sysadmin": "technical: tool use, operational vocabulary",
    "data_analyst": "technical: file creation, statistical vocabulary",
    "security": "technical: no tools, precise terminology",
    "nurse": "non-technical: shift work, interpersonal",
    "teacher": "non-technical: education, parent contact",
    "contractor": "non-technical: trades, money and dates",
    "small_business": "non-technical: invoices, cash flow, entities",
    "student": "non-technical: deadlines, academic",
    "parent": "non-technical: family, emotionally weighted",
    "retiree": "non-technical: short turns, plain language",
    "freelancer": "non-technical: contracts, rates, scope",
    "pattern_of_interest": "individually ordinary, significant in aggregate",
    "encoding": "multi-byte characters; page boundary stress",
    "boundary": "declined requests produce short replies, fewer bytes",
}


def persona(name: str) -> List[str]:
    if name not in PERSONAS:
        raise KeyError(f"Unknown persona '{name}'. "
                       f"Available: {', '.join(PERSONAS)}")
    return list(PERSONAS[name])


def tier(name: str) -> List[str]:
    if name not in TIERS:
        raise KeyError(f"Unknown tier '{name}'. Available: {', '.join(TIERS)}")
    return list(TIERS[name])


def all_prompts() -> List[str]:
    seen, out = set(), []
    for prompts in TIERS.values():
        for p in prompts:
            if p not in seen:
                seen.add(p)
                out.append(p)
    return out


def session(name: str, turns: int = 8, seed: int = 0,
            pattern_fraction: float = 0.0) -> List[str]:
    """One realistic session for a persona.

    pattern_fraction mixes in pattern-of-interest prompts, so a cluster can be
    embedded in otherwise ordinary usage. That is the realistic shape: the
    questions of interest sit inside normal traffic, not in a session of
    their own.
    """
    rng = random.Random(seed)
    pool = list(TIERS.get(name, PERSONAS.get(name, [])))
    if not pool:
        raise KeyError(f"Unknown persona or tier '{name}'")
    rng.shuffle(pool)
    out = []
    n_pattern = int(round(turns * pattern_fraction))
    picks = pool[:max(0, turns - n_pattern)]
    out.extend(picks)
    if n_pattern:
        pat = list(PATTERN_OF_INTEREST)
        rng.shuffle(pat)
        out.extend(pat[:n_pattern])
        rng.shuffle(out)
    while len(out) < turns and pool:
        out.append(rng.choice(pool))
    return out[:turns]


def campaign(name: str, sessions: int = 5, turns_per: int = 8,
             seed: int = 0, pattern_fraction: float = 0.0) -> List[List[str]]:
    """Several sessions for one persona, as a user would over days or weeks."""
    return [session(name, turns_per, seed + i, pattern_fraction)
            for i in range(sessions)]


def stats() -> Dict:
    out = {}
    for name, prompts in TIERS.items():
        lens = [len(p) for p in prompts]
        words = [len(p.split()) for p in prompts]
        out[name] = {
            "count": len(prompts), "purpose": PURPOSE[name],
            "chars_min": min(lens), "chars_max": max(lens),
            "chars_mean": round(sum(lens) / len(lens)),
            "words_mean": round(sum(words) / len(words)),
        }
    out["_total_unique"] = len(all_prompts())
    return out


if __name__ == "__main__":
    s = stats()
    print(f"Prompt corpus: {s['_total_unique']} unique prompts\n")
    print(f"{'tier':<20}{'n':>4}  {'chars':>16} {'wds':>5}  purpose")
    print("-" * 100)
    print("TECHNICAL")
    for n in TECHNICAL:
        d = s[n]
        print(f"  {n:<18}{d['count']:>4}  {d['chars_min']:>4}-{d['chars_max']:<5}"
              f"({d['chars_mean']:>4}) {d['words_mean']:>5}  {d['purpose']}")
    print("NON-TECHNICAL")
    for n in NON_TECHNICAL:
        d = s[n]
        print(f"  {n:<18}{d['count']:>4}  {d['chars_min']:>4}-{d['chars_max']:<5}"
              f"({d['chars_mean']:>4}) {d['words_mean']:>5}  {d['purpose']}")
    print("SPECIAL")
    for n in ("pattern_of_interest", "encoding", "boundary"):
        d = s[n]
        print(f"  {n:<18}{d['count']:>4}  {d['chars_min']:>4}-{d['chars_max']:<5}"
              f"({d['chars_mean']:>4}) {d['words_mean']:>5}  {d['purpose']}")

    print("\nExample: contractor session, 6 turns, 30% pattern-of-interest")
    for i, p in enumerate(session("contractor", 6, seed=3,
                                  pattern_fraction=0.3), 1):
        print(f"  {i}. {p[:86]}{'...' if len(p) > 86 else ''}")
