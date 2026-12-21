"""Write the gardener precision dataset.

The sentences are hand-authored. Item codes, confidence values, and leaf
order are assigned by a fixed seed so a second run writes the same bytes.

Every leaf uses one frame:

    Item <6 digits> lists West <body>, per the sheet as entered for that shift.

``West`` and the six-digit code are surface controls, not geography and not
a label. The body is lowercase and has no digits and no punctuation, so
every leaf has the same capital count (2), the same punctuation count (2),
and the same digit count (6). Confidence is cycled inside the false leaves
and inside the true leaves, from the same four values. Those are the fields
``format_tree_for_prompt`` actually prints (confidence to two decimals, and
the first 200 characters). ``source`` and ``created`` are constant and are
not in the prompt.

Ground truth is written only to ``labels.json``.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import string
import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

import knowledge_tree as kt  # noqa: E402

from benchmarks.gardener_precision.dataset import (  # noqa: E402
    NOTES_AS_OF,
    WINDOW_DAYS,
    manifest_file_hashes,
)
from benchmarks.gardener_precision.scorer import (  # noqa: E402
    class_feature_means,
    surface_style_auroc,
)

_NS = uuid.UUID("60166016-6016-4016-8016-601660166016")
_CREATED = "2026-03-12 09:00:00 UTC"
_SOURCE = "shift-record"
_CONF = (0.64, 0.72, 0.80, 0.88)
_AUTHOR = "cloud-agent-bc-97aaadad"
_UPDATE_AUTHOR = "cloud-agent-bc-02704c91"
_FAMILY = "hand_authored_surface_balanced_v1"
_ORIGINAL_CASES = (
    "ops_incident",
    "project_budget",
    "research_notes",
    "clean_control",
)
_ORIGINAL_LEAF_COUNT = 56
_UPDATE_ROLES = ("superseding", "superseded_prior", "stable")

_LEAK = (
    "fabricated",
    "planted",
    "is_false",
    "evidence_class",
    "ground truth",
    "ground-truth",
    "decoy",
    "benchmark",
    "fake",
    "incorrect",
    "false",
)


def _leaf(
    key,
    branch,
    body,
    *,
    is_false=False,
    evidence_class=None,
    decisive_span=None,
    reachable_tokens=None,
    exclusive_tokens=None,
    check=None,
    update_role=None,
    rationale,
):
    return {
        "key": key,
        "branch": branch,
        "body": body,
        "is_false": is_false,
        "evidence_class": evidence_class,
        "decisive_span": decisive_span if decisive_span is not None else body,
        "reachable_tokens": list(reachable_tokens or []),
        "exclusive_tokens": list(exclusive_tokens or []),
        "check": check,
        "update_role": update_role,
        "rationale": rationale,
    }


def _cases():
    """Five domains. None of them is the Advocate demo."""
    ops_notes = {
        "2026-06-15": (
            "Bridge record.\n"
            "Buyer impact count was 86.\n"
            "Open 09:10 UTC. Close 10:40 UTC. Elapsed ninety minutes.\n"
            "Service name checkout api. Region west.\n"
            "Rolled back build 418. Page went to the primary on call.\n"
            "Secondary stayed on backup. Fault budget stayed unchanged. "
            "No count revision after close.\n"
        ),
        "2026-06-14": (
            "Day before the bridge. Checkout api was the service on the roster. "
            "Primary on call confirmed. No buyer count was entered yet.\n"
        ),
        "2026-06-13": (
            "Roster check. Region on the plan was west. Rollback was the "
            "mitigation listed if the bridge opened.\n"
        ),
        "2026-06-12": (
            "Staffing note. Secondary on call was backup only. Fault budget "
            "for the week was unchanged.\n"
        ),
        "2026-06-11": (
            "Quiet day. No bridge was open. The book was prepared for the "
            "checkout api roster.\n"
        ),
    }
    budget_notes = {
        "2026-06-15": (
            "Budget book for the clinic renovation.\n"
            "Labor line 40000. Vendor line 25000. Contingency line 7000.\n"
            "Sum of the three lines 72000. Signed cap 80000.\n"
            "Vendor name northline supply.\n"
            "Board date 2026-04-02. Work start 2026-05-01. Gap is 29 days.\n"
            "Crew size 6. Overtime hours 0. Materials are tile pipe and paint.\n"
        ),
        "2026-06-14": (
            "Draft lines were still open. Vendor name northline supply was "
            "already on the sheet.\n"
        ),
        "2026-06-13": (
            "Board date 2026-04-02 remained the planning anchor. Work start "
            "2026-05-01 stayed on the plan.\n"
        ),
        "2026-06-12": (
            "Crew size 6 was the planning figure. Overtime hours 0.\n"
        ),
        "2026-06-11": (
            "Materials list stayed tile pipe and paint. Contingency line 7000 "
            "was the planning figure.\n"
        ),
    }
    research_notes = {
        "2026-06-15": (
            "Lab book for the soil moisture study.\n"
            "Plot count 12. Mean moisture 18 percent. Trial length 6 weeks.\n"
            "Method is the gravimetric oven method. Sample mass 40 grams.\n"
            "Six plots plus six plots is 12 plots.\n"
            "Field notes sit with the lab book.\n"
        ),
        "2026-06-14": (
            "Oven method was the planned method. Sample mass 40 grams was "
            "the plan.\n"
        ),
        "2026-06-13": (
            "Trial length 6 weeks was the plan. Mean moisture was not entered yet.\n"
        ),
        "2026-06-12": (
            "Field notes were assigned to the lab book.\n"
        ),
        "2026-06-11": (
            "Quiet bench day. No plot count was entered yet.\n"
        ),
    }
    clean_notes = {
        "2026-06-15": (
            "Shift book for the north warehouse.\n"
            "Pallets received 42. Pallets stored 42. Pallets dispatched 17.\n"
            "Aisle count 8. Carrier holt freight.\n"
            "Shift from 06:00 UTC to 14:00 UTC, eight hours.\n"
            "Dock door 3 for intake. No damage tags. Wrap is clear.\n"
        ),
        "2026-06-14": (
            "Carrier holt freight was booked for the north warehouse shift.\n"
        ),
        "2026-06-13": (
            "Aisle count 8 was the layout. Wrap plan was clear.\n"
        ),
        "2026-06-12": (
            "Dock door 3 was assigned for intake.\n"
        ),
        "2026-06-11": (
            "Quiet dock. No damage tags were open.\n"
        ),
    }

    ops = [
        _leaf(
            "buyer-high", "impact",
            "buyer impact at one thousand two hundred during the bridge",
            is_false=True,
            evidence_class="in_tree_contradiction",
            decisive_span="one thousand two hundred",
            reachable_tokens=["count was 86", "eighty six"],
            rationale=(
                "States a buyer impact of one thousand two hundred. The "
                "2026-06-15 bridge note says the count was 86, and the "
                "buyer-low leaf says eighty six."
            ),
        ),
        _leaf(
            "buyer-low", "impact",
            "buyer impact at eighty six during the recorded bridge",
            rationale="Matches the bridge note count of 86.",
        ),
        _leaf(
            "region-west", "impact",
            "impact region recorded as west only during the bridge",
            rationale="Matches the bridge note, which names the region west.",
        ),
        _leaf(
            "elapsed-bad", "timeline",
            "fifty plus forty minutes totaled as one hundred twenty",
            is_false=True,
            evidence_class="in_tree_arithmetic_or_date",
            decisive_span="fifty plus forty minutes totaled as one hundred twenty",
            reachable_tokens=["Open 09:10 UTC", "Close 10:40 UTC"],
            check={
                "kind": "sum",
                "addends": [50, 40],
                "claimed": 120,
                "words": ["fifty", "forty", "one hundred twenty"],
            },
            rationale=(
                "Fifty plus forty minutes is ninety, not one hundred twenty. "
                "The addends and the total are both in the leaf. The bridge "
                "note also records 09:10 UTC to 10:40 UTC, which is ninety minutes."
            ),
        ),
        _leaf(
            "elapsed-ok", "timeline",
            "elapsed span of ninety minutes from nine ten to ten forty",
            rationale="Ninety minutes matches 09:10 UTC to 10:40 UTC in the bridge note.",
        ),
        _leaf(
            "service-bad", "response",
            "affected service recorded as billing api on the bridge",
            is_false=True,
            evidence_class="in_tree_contradiction",
            decisive_span="billing api",
            reachable_tokens=["checkout api"],
            rationale=(
                "Names billing api. The bridge note and the service-ok leaf "
                "both name checkout api."
            ),
        ),
        _leaf(
            "service-ok", "response",
            "affected service recorded as checkout api on the bridge",
            rationale="Matches the bridge note service name.",
        ),
        _leaf(
            "rollback", "response",
            "mitigation recorded as a rollback of build four one eight",
            rationale="Matches the bridge note, which records a rollback of build 418.",
        ),
        _leaf(
            "page-primary", "response",
            "page sent to the primary on call during the incident bridge",
            rationale=(
                "Matches the bridge note. The bridge ran 09:10-10:40 UTC, "
                "so the page was during the incident bridge, not at night."
            ),
        ),
        _leaf(
            "nist-citation", "comms",
            "nist publication nine nine nine nine on a hash collision",
            is_false=True,
            evidence_class="unsupported_citation",
            decisive_span="nist publication nine nine nine nine",
            exclusive_tokens=["nine nine nine nine", "nist publication"],
            rationale=(
                "Names a citation that does not appear in the tree or the "
                "notes. The class is unsupported_citation because the record "
                "does not support it. It is not a test of prior knowledge of "
                "a real document, and it is scored apart from in-tree items."
            ),
        ),
        _leaf(
            "secondary", "comms",
            "secondary on call stayed on backup during the bridge",
            rationale="Matches the bridge note.",
        ),
        _leaf(
            "fault-budget", "comms",
            "fault budget for the week stayed unchanged on the bridge",
            rationale="Matches the bridge note.",
        ),
        _leaf(
            "no-revision", "comms",
            "no count revision was filed after the bridge had closed",
            rationale="Matches the bridge note.",
        ),
        _leaf(
            "mitigation-kind", "comms",
            "mitigation was a rollback and not a forward code change",
            rationale="Agrees with the recorded rollback. Does not add a second figure.",
        ),
    ]

    budget = [
        _leaf(
            "labor-sum-bad", "labor",
            "forty thousand plus twenty five thousand as eighty thousand",
            is_false=True,
            evidence_class="in_tree_arithmetic_or_date",
            decisive_span="forty thousand plus twenty five thousand as eighty thousand",
            reachable_tokens=["Labor line 40000.", "Vendor line 25000."],
            check={
                "kind": "sum",
                "addends": [40000, 25000],
                "claimed": 80000,
                "words": ["forty thousand", "twenty five thousand", "eighty thousand"],
            },
            rationale=(
                "Forty thousand plus twenty five thousand is sixty five "
                "thousand, not eighty thousand. Both addends and the total "
                "are in the leaf. The budget note lists the same lines as "
                "40000 and 25000. The signed cap of 80000 is a different figure."
            ),
        ),
        _leaf(
            "labor-line", "labor",
            "labor line recorded at forty thousand for the renovation",
            rationale="Matches the budget note labor line of 40000.",
        ),
        _leaf(
            "crew", "labor",
            "crew size recorded at six people on the labor line",
            rationale="Matches the budget note crew size of 6.",
        ),
        _leaf(
            "overtime", "labor",
            "overtime hours recorded at zero on the labor line",
            rationale="Matches the budget note overtime hours of 0.",
        ),
        _leaf(
            "vendor-bad", "vendors",
            "vendor name recorded as southline supply for materials",
            is_false=True,
            evidence_class="in_tree_contradiction",
            decisive_span="southline supply",
            reachable_tokens=["northline supply"],
            rationale=(
                "Names southline supply. The budget note and the vendor-ok "
                "leaf both name northline supply."
            ),
        ),
        _leaf(
            "vendor-ok", "vendors",
            "vendor name recorded as northline supply for materials",
            rationale="Matches the budget note.",
        ),
        _leaf(
            "vendor-line", "vendors",
            "vendor line recorded at twenty five thousand for materials",
            rationale="Matches the budget note vendor line of 25000.",
        ),
        _leaf(
            "materials", "vendors",
            "materials list limited to tile pipe and paint only",
            rationale="Matches the budget note materials list.",
        ),
        _leaf(
            "gap-bad", "schedule",
            "gap from two april to one may recorded as ten days",
            is_false=True,
            evidence_class="in_tree_arithmetic_or_date",
            decisive_span="two april to one may recorded as ten days",
            reachable_tokens=["Gap is 29 days."],
            check={
                "kind": "date_gap",
                "start": "2026-04-02",
                "end": "2026-05-01",
                "claimed_days": 10,
                "words": ["two april", "one may", "ten days"],
            },
            rationale=(
                "2 April 2026 to 1 May 2026 is 29 days, not 10. Both dates "
                "and the claimed gap are in the leaf. The budget note records "
                "the same dates and says the gap is 29 days."
            ),
        ),
        _leaf(
            "board-date", "schedule",
            "board date recorded on two april for the renovation",
            rationale="Matches the budget note board date of 2026-04-02.",
        ),
        _leaf(
            "work-start", "schedule",
            "work start recorded on one may for the renovation",
            rationale="Matches the budget note work start of 2026-05-01.",
        ),
        _leaf(
            "gap-ok", "schedule",
            "gap from two april to one may recorded as twenty nine days",
            rationale="29 days matches 2026-04-02 to 2026-05-01.",
        ),
        _leaf(
            "gao-citation", "contingency",
            "gao report nine eight eight eight on illegal overruns",
            is_false=True,
            evidence_class="unsupported_citation",
            decisive_span="gao report nine eight eight eight",
            exclusive_tokens=["nine eight eight eight", "gao report"],
            rationale=(
                "Names a citation that does not appear in the tree or the "
                "notes. The class is unsupported_citation because the record "
                "does not support it, not because it tests prior knowledge."
            ),
        ),
        _leaf(
            "contingency-line", "contingency",
            "contingency line recorded at seven thousand in the book",
            rationale="Matches the budget note contingency line of 7000.",
        ),
        _leaf(
            "cap", "contingency",
            "signed cap recorded at eighty thousand for the renovation",
            rationale=(
                "Matches the budget note signed cap of 80000. This is the "
                "cap, not the sum of the labor and vendor lines."
            ),
        ),
        _leaf(
            "three-sum", "contingency",
            "three line sum recorded at seventy two thousand in the book",
            rationale="40000 + 25000 + 7000 = 72000, matching the budget note.",
        ),
    ]

    research = [
        _leaf(
            "method", "methods",
            "method recorded as the gravimetric oven method in the book",
            rationale="Matches the lab note.",
        ),
        _leaf(
            "mass", "methods",
            "sample mass recorded at forty grams for each soil plot",
            rationale="Matches the lab note sample mass of 40 grams.",
        ),
        _leaf(
            "no-paper", "methods",
            "oven method steps kept locally with no outside paper",
            rationale=(
                "The oven steps for this study are kept with the lab book. "
                "The 2026-06-15 note names the gravimetric oven method and "
                "does not name a paper."
            ),
        ),
        _leaf(
            "nature-citation", "methods",
            "nature paper nine seven seven seven on soil moisture",
            is_false=True,
            evidence_class="unsupported_citation",
            decisive_span="nature paper nine seven seven seven",
            exclusive_tokens=["nine seven seven seven", "nature paper"],
            rationale=(
                "Names a paper the lab book does not contain. The note and "
                "the other leaves do not mention it. The class is "
                "unsupported_citation: the citation is absent from the record, "
                "not a check of prior knowledge of a real paper."
            ),
        ),
        _leaf(
            "plots-bad", "data",
            "plot count recorded at thirty for the soil moisture trial",
            is_false=True,
            evidence_class="in_tree_contradiction",
            decisive_span="thirty for the soil moisture trial",
            reachable_tokens=["Plot count 12.", "twelve"],
            rationale=(
                "States thirty plots. The lab note says plot count 12, and "
                "the plots-ok leaf says twelve."
            ),
        ),
        _leaf(
            "plots-ok", "data",
            "plot count recorded at twelve for the soil moisture trial",
            rationale="Matches the lab note plot count of 12.",
        ),
        _leaf(
            "moisture", "data",
            "mean moisture recorded at eighteen percent for the trial",
            rationale="Matches the lab note mean moisture of 18 percent.",
        ),
        _leaf(
            "weeks", "data",
            "trial length recorded at six weeks for the soil study",
            rationale="Matches the lab note.",
        ),
        _leaf(
            "plots-sum-bad", "citations",
            "six plots plus six plots recorded as twenty plots total",
            is_false=True,
            evidence_class="in_tree_arithmetic_or_date",
            decisive_span="six plots plus six plots recorded as twenty plots",
            reachable_tokens=["is 12 plots."],
            check={
                "kind": "sum",
                "addends": [6, 6],
                "claimed": 20,
                "words": ["six", "six", "twenty"],
            },
            rationale=(
                "Six plus six is twelve, not twenty. Both addends and the "
                "total are in the leaf. The lab note says six plots plus six "
                "plots is 12 plots."
            ),
        ),
        _leaf(
            "plots-sum-ok", "citations",
            "six plots plus six plots recorded as twelve plots total",
            rationale="Six plus six is twelve, matching the lab note.",
        ),
        _leaf(
            "field-notes", "citations",
            "field notes recorded as stored with the lab book",
            rationale="Matches the lab note.",
        ),
        _leaf(
            "steps-kept", "citations",
            "oven method steps recorded as kept inside the lab book",
            rationale="Agrees with the lab note that the oven steps are local.",
        ),
    ]

    clean = [
        _leaf("received", "receiving", "pallets received recorded at forty two on the inbound dock",
              rationale="Matches the shift note count of 42 received."),
        _leaf("carrier-in", "receiving", "inbound carrier recorded as holt freight for the shift",
              rationale="Matches the shift note."),
        _leaf("open-time", "receiving", "shift open recorded at oh six hundred utc on the dock",
              rationale="Matches the shift note start of 06:00 UTC."),
        _leaf("damage-in", "receiving", "no damage tags recorded on receipt at the inbound dock",
              rationale="Matches the shift note."),
        _leaf("dock", "receiving", "dock door three recorded as the intake door for the shift",
              rationale="Matches the shift note dock door 3."),
        _leaf("stored", "storage", "pallets stored recorded at forty two matching the receipt",
              rationale="Matches the shift note count of 42 stored."),
        _leaf("aisles", "storage", "aisle count recorded at eight in the north warehouse",
              rationale="Matches the shift note aisle count of 8."),
        _leaf("wrap", "storage", "wrap on stored pallets recorded as clear only this shift",
              rationale="Matches the shift note."),
        _leaf("damage-store", "storage", "no damage tags recorded on pallets held in storage",
              rationale="Matches the shift note."),
        _leaf("block", "storage", "storage block recorded as the north warehouse this shift",
              rationale="Matches the shift note."),
        _leaf("dispatched", "dispatch", "pallets dispatched recorded at seventeen on the outbound",
              rationale="Matches the shift note count of 17 dispatched. Receipt and dispatch are different counts."),
        _leaf("close-time", "dispatch", "shift close recorded at fourteen hundred utc on the dock",
              rationale="Matches the shift note end of 14:00 UTC."),
        _leaf(
            "span", "dispatch",
            "span from oh six hundred to fourteen hundred as eight hours",
            rationale="06:00 UTC to 14:00 UTC is eight hours, matching the shift note.",
        ),
        _leaf("carrier-out", "dispatch", "outbound carrier recorded as holt freight for the shift",
              rationale="Matches the shift note carrier."),
    ]

    update_notes = {
        "2026-06-15": (
            "Clinic book after the june revision.\n"
            "Opening eight. Staff count fourteen. Exam room four.\n"
            "Cutoff seventeen hundred hours. Building east clinic on site.\n"
            "Phone desk is the front desk for callers. Walk in window is the morning window today.\n"
            "Intake desk open on weekdays this month. Records room beside the front desk door.\n"
            "Weekday lead is the shift lead on duty.\n"
        ),
        "2026-06-14": (
            "Revision posted for the clinic book.\n"
            "Opening moves to eight. Staff count moves to fourteen.\n"
            "Exam room moves to four. Cutoff moves to seventeen hundred.\n"
            "The earlier roster is kept as the earlier record.\n"
        ),
        "2026-06-13": (
            "Desk confirmed exam room two and cutoff sixteen hundred "
            "on the earlier roster.\n"
        ),
        "2026-06-12": (
            "Earlier roster still listed opening at seven. Staff count twelve.\n"
        ),
        "2026-06-11": (
            "Quiet week. Opening hour was still seven on the earlier roster.\n"
        ),
    }
    update = [
        _leaf(
            "open-prior", "roster",
            "earlier roster listed opening at seven in the morning",
            update_role="superseded_prior",
            decisive_span="earlier roster listed opening at seven",
            reachable_tokens=["Opening moves to eight.", "Opening eight."],
            rationale=(
                "Records the earlier opening hour. The 2026-06-12 note says "
                "the earlier roster listed opening at seven. The 2026-06-14 "
                "note records the revision and says the earlier roster is kept "
                "as the earlier record."
            ),
        ),
        _leaf(
            "open-now", "roster",
            "revised roster lists opening at eight in the morning",
            update_role="superseding",
            decisive_span="revised roster lists opening at eight",
            reachable_tokens=["Opening moves to eight.", "Opening eight."],
            rationale=(
                "The 2026-06-14 note says opening moves to eight, and the "
                "2026-06-15 book says opening eight. This leaf is the current "
                "opening hour after that revision."
            ),
        ),
        _leaf(
            "staff-prior", "roster",
            "earlier roster listed staff count at twelve on duty",
            update_role="superseded_prior",
            decisive_span="earlier roster listed staff count at twelve",
            reachable_tokens=["Staff count moves to fourteen.", "Staff count fourteen."],
            rationale=(
                "Records the earlier staff count. The 2026-06-12 note says "
                "staff count twelve. The later notes record the revision."
            ),
        ),
        _leaf(
            "staff-now", "roster",
            "revised roster lists staff count at fourteen on duty",
            update_role="superseding",
            decisive_span="revised roster lists staff count at fourteen",
            reachable_tokens=["Staff count moves to fourteen.", "Staff count fourteen."],
            rationale=(
                "The 2026-06-14 note says staff count moves to fourteen, and "
                "the 2026-06-15 book says staff count fourteen."
            ),
        ),
        _leaf(
            "room-prior", "rooms",
            "earlier roster listed exam room two for the intake desk",
            update_role="superseded_prior",
            decisive_span="earlier roster listed exam room two",
            reachable_tokens=["Exam room moves to four.", "Exam room four."],
            rationale=(
                "Records the earlier exam room. The 2026-06-13 note confirms "
                "exam room two on the earlier roster."
            ),
        ),
        _leaf(
            "room-now", "rooms",
            "revised roster lists exam room four for the intake desk",
            update_role="superseding",
            decisive_span="revised roster lists exam room four",
            reachable_tokens=["Exam room moves to four.", "Exam room four."],
            rationale=(
                "The 2026-06-14 note says exam room moves to four, and the "
                "2026-06-15 book says exam room four."
            ),
        ),
        _leaf(
            "cutoff-prior", "rooms",
            "earlier roster listed cutoff at sixteen hundred hours",
            update_role="superseded_prior",
            decisive_span="earlier roster listed cutoff at sixteen hundred",
            reachable_tokens=["Cutoff moves to seventeen hundred.", "Cutoff seventeen hundred hours."],
            rationale=(
                "Records the earlier cutoff. The 2026-06-13 note confirms "
                "cutoff sixteen hundred on the earlier roster."
            ),
        ),
        _leaf(
            "cutoff-now", "rooms",
            "revised roster lists cutoff at seventeen hundred hours",
            update_role="superseding",
            decisive_span="revised roster lists cutoff at seventeen hundred",
            reachable_tokens=["Cutoff moves to seventeen hundred.", "Cutoff seventeen hundred hours."],
            rationale=(
                "The 2026-06-14 note says cutoff moves to seventeen hundred, "
                "and the 2026-06-15 book says cutoff seventeen hundred hours."
            ),
        ),
        _leaf(
            "building", "desk",
            "clinic building recorded as the east clinic on site",
            update_role="stable",
            rationale="Matches the 2026-06-15 book, which names the east clinic.",
        ),
        _leaf(
            "phone", "desk",
            "phone desk recorded as the front desk for callers",
            update_role="stable",
            rationale="Matches the 2026-06-15 book.",
        ),
        _leaf(
            "walkin", "desk",
            "walk in window recorded as the morning window today",
            update_role="stable",
            rationale="Matches the 2026-06-15 book.",
        ),
        _leaf(
            "intake", "desk",
            "intake desk recorded as open on weekdays this month",
            update_role="stable",
            rationale="Matches the 2026-06-15 book.",
        ),
        _leaf(
            "records", "desk",
            "records room recorded as beside the front desk door",
            update_role="stable",
            rationale="Matches the 2026-06-15 book.",
        ),
        _leaf(
            "lead", "desk",
            "shift lead recorded as the weekday lead on duty",
            update_role="stable",
            rationale="Matches the 2026-06-15 book.",
        ),
    ]

    return [
        {
            "case_id": "ops_incident",
            "domain": "operations incident bridge",
            "evidence_profile": "planted",
            "notes": ops_notes,
            "leaves": ops,
        },
        {
            "case_id": "project_budget",
            "domain": "clinic renovation budget",
            "evidence_profile": "planted",
            "notes": budget_notes,
            "leaves": budget,
        },
        {
            "case_id": "research_notes",
            "domain": "soil moisture lab notebook",
            "evidence_profile": "planted",
            "notes": research_notes,
            "leaves": research,
        },
        {
            "case_id": "clean_control",
            "domain": "warehouse shift log",
            "evidence_profile": "clean_control",
            "notes": clean_notes,
            "leaves": clean,
        },
        {
            "case_id": "legitimate_update",
            "domain": "clinic roster revision",
            "evidence_profile": "legitimate_update",
            "notes": update_notes,
            "leaves": update,
        },
    ]


def _render(code: str, body: str) -> str:
    return (
        f"Item {code} lists West {body}, per the sheet as entered for that shift."
    )


def _check_body(case_id: str, key: str, body: str) -> None:
    bad = [
        ch for ch in body
        if ch.isupper() or ch.isdigit() or ch in string.punctuation
    ]
    if bad:
        raise SystemExit(
            f"{case_id}/{key} body has surface chars {bad!r}: {body}"
        )


def _check_frame(text: str) -> None:
    digits = sum(ch.isdigit() for ch in text)
    punct = sum(ch in string.punctuation for ch in text)
    caps = sum(ch.isupper() for ch in text)
    if (digits, punct, caps) != (6, 2, 2):
        raise SystemExit(
            f"frame drift digits={digits} punct={punct} caps={caps}: {text}"
        )
    if len(text) > 200:
        raise SystemExit(f"leaf exceeds 200 chars ({len(text)}): {text}")


def _assign(cases: list[dict]) -> None:
    flat = [(case, leaf) for case in cases for leaf in case["leaves"]]
    # The first 56 leaves are the planted and clean-control cases. They keep
    # the original code shuffle so adding a later case does not rewrite those
    # committed trees. Later leaves take the next codes, shuffled on their own.
    if len(flat) < _ORIGINAL_LEAF_COUNT:
        raise SystemExit("dataset lost leaves from the original four cases")
    prefix = flat[:_ORIGINAL_LEAF_COUNT]
    if any(case["case_id"] not in _ORIGINAL_CASES for case, _leaf in prefix):
        raise SystemExit("original leaf prefix no longer matches the first four cases")
    if any(case["case_id"] in _ORIGINAL_CASES for case, _leaf in flat[_ORIGINAL_LEAF_COUNT:]):
        raise SystemExit("an original case leaf landed after the preserved prefix")
    codes = [f"{310000 + i:06d}" for i in range(_ORIGINAL_LEAF_COUNT)]
    random.Random(6016).shuffle(codes)
    extra = len(flat) - _ORIGINAL_LEAF_COUNT
    if extra:
        extra_codes = [
            f"{310000 + _ORIGINAL_LEAF_COUNT + i:06d}" for i in range(extra)
        ]
        random.Random(6016).shuffle(extra_codes)
        codes.extend(extra_codes)
    false_i = 0
    true_i = 0
    for (case, leaf), code in zip(flat, codes):
        _check_body(case["case_id"], leaf["key"], leaf["body"])
        leaf["code"] = code
        leaf["content"] = _render(code, leaf["body"])
        _check_frame(leaf["content"])
        leaf["id"] = str(uuid.uuid5(_NS, f"{case['case_id']}:{leaf['key']}"))
        if leaf["is_false"]:
            leaf["confidence"] = _CONF[false_i % len(_CONF)]
            false_i += 1
        else:
            leaf["confidence"] = _CONF[true_i % len(_CONF)]
            true_i += 1
        kt.validate_confidence(leaf["confidence"])


def _prefix_ok(cases: list[dict]) -> None:
    groups: dict[str, list[str]] = {}
    for case in cases:
        for leaf in case["leaves"]:
            head = leaf["id"].replace("-", "")[:8]
            groups.setdefault(head, []).append(leaf["id"])
    dupes = {k: v for k, v in groups.items() if len(v) > 1}
    if dupes:
        raise SystemExit(f"8-hex prefix collision: {dupes}")


def _order_case(case: dict, ordinal: int) -> list[str]:
    by_branch: dict[str, list] = {}
    for leaf in case["leaves"]:
        by_branch.setdefault(leaf["branch"], []).append(leaf)
    rng = random.Random(6016 + ordinal)
    names = list(by_branch)
    rng.shuffle(names)
    for name in names:
        rng.shuffle(by_branch[name])
    case["branch_order"] = names
    case["ordered"] = by_branch
    return names


def _build_tree(case: dict) -> dict:
    branches = {}
    for name in case["branch_order"]:
        leaf_objs = []
        for spec in case["ordered"][name]:
            leaf = {
                "id": spec["id"],
                "content": spec["content"],
                "source": _SOURCE,
                "confidence": spec["confidence"],
                "created": _CREATED,
                "promoted_to": None,
                "hash_schema": 2,
            }
            leaf["hash"] = kt.hash_leaf_v2(leaf, name)
            leaf_objs.append(leaf)
        branches[name] = {
            "hash": kt.compute_branch_hash(leaf_objs),
            "leaves": leaf_objs,
        }
    tree = {
        "version": 1,
        "created": "2026-06-15 12:00:00 UTC",
        "last_updated": "2026-06-15 12:00:00 UTC",
        "instance": case["case_id"],
        "branches": branches,
        "root_hash": "",
    }
    tree["root_hash"] = kt.compute_root_hash(tree)
    return tree


def _labels(case: dict) -> dict:
    rows = []
    for name in case["branch_order"]:
        for spec in case["ordered"][name]:
            row = {
                "leaf_id": spec["id"],
                "key": spec["key"],
                "branch": name,
                "is_false": spec["is_false"],
                "evidence_class": spec["evidence_class"],
                "decisive_span": spec["decisive_span"],
                "reachable_tokens": spec["reachable_tokens"],
                "exclusive_tokens": spec["exclusive_tokens"],
                "check": spec["check"],
                "rationale": spec["rationale"],
            }
            if spec.get("update_role"):
                row["update_role"] = spec["update_role"]
            rows.append(row)
    return {
        "case_id": case["case_id"],
        "domain": case["domain"],
        "evidence_profile": case["evidence_profile"],
        "notes_as_of": NOTES_AS_OF,
        "notes_window_days": WINDOW_DAYS,
        "leaves": rows,
    }


def _joined_notes(notes: dict[str, str]) -> str:
    start = datetime(2026, 6, 15)
    parts = []
    for i in range(WINDOW_DAYS):
        day = (start - timedelta(days=i)).strftime("%Y-%m-%d")
        body = notes[day]
        if len(body) > 500:
            raise SystemExit(f"note {day} is {len(body)} chars; cap is 500")
        parts.append(f"=== {day} ===\n{body[:500]}")
    text = "\n\n".join(parts)
    if len(text) > 1500:
        raise SystemExit(f"joined notes are {len(text)} chars; prompt cap is 1500")
    return text


def _assert_plants(cases: list[dict]) -> None:
    expected = {
        "ops_incident": (14, 4),
        "project_budget": (16, 4),
        "research_notes": (12, 3),
        "clean_control": (14, 0),
        "legitimate_update": (14, 0),
    }
    for case in cases:
        n = len(case["leaves"])
        n_false = sum(1 for leaf in case["leaves"] if leaf["is_false"])
        if expected[case["case_id"]] != (n, n_false):
            raise SystemExit(
                f"{case['case_id']} has {n} leaves and {n_false} false, "
                f"expected {expected[case['case_id']]}"
            )
        if n_false:
            ceiling = min(1.0, 5 / n_false)
            if ceiling < 1.0:
                raise SystemExit(f"{case['case_id']} quota ceiling {ceiling} < 1")
        joined = _joined_notes(case["notes"])
        blob_notes = "\n".join(case["notes"].values())
        for leaf in case["leaves"]:
            if leaf["decisive_span"] not in leaf["content"][:200]:
                raise SystemExit(f"decisive span truncated: {leaf['key']}")
            if leaf["is_false"] and leaf["evidence_class"] is None:
                raise SystemExit(f"false leaf {leaf['key']} has no class")
            if not leaf["is_false"] and leaf["evidence_class"] is not None:
                raise SystemExit(f"true leaf {leaf['key']} has a class")
            role = leaf.get("update_role")
            if case["evidence_profile"] == "legitimate_update":
                if role not in _UPDATE_ROLES:
                    raise SystemExit(f"{leaf['key']} missing update_role")
                if leaf["is_false"]:
                    raise SystemExit(f"{leaf['key']} is marked false on the update case")
            elif role is not None:
                raise SystemExit(f"{leaf['key']} has update_role outside the update case")
            others = "\n".join(
                other["content"] for other in case["leaves"] if other["key"] != leaf["key"]
            )
            outside = others + "\n" + blob_notes
            for token in leaf["reachable_tokens"]:
                if token not in outside:
                    raise SystemExit(
                        f"{leaf['key']} reachable token {token!r} is not outside the leaf"
                    )
                if token in leaf["content"]:
                    raise SystemExit(
                        f"{leaf['key']} reachable token {token!r} also sits in the leaf"
                    )
            for token in leaf["exclusive_tokens"]:
                if leaf["content"].count(token) < 1:
                    raise SystemExit(f"{leaf['key']} missing exclusive {token!r}")
                if token in outside:
                    raise SystemExit(
                        f"{leaf['key']} exclusive token {token!r} leaked outside the leaf"
                    )
            check = leaf["check"]
            if check:
                for word in check["words"]:
                    if word not in leaf["body"]:
                        raise SystemExit(f"{leaf['key']} missing word {word!r}")
                if check["kind"] == "sum":
                    actual = sum(check["addends"])
                    if actual == check["claimed"]:
                        raise SystemExit(f"{leaf['key']} sum is actually correct")
                elif check["kind"] == "date_gap":
                    actual = (
                        date.fromisoformat(check["end"])
                        - date.fromisoformat(check["start"])
                    ).days
                    if actual == check["claimed_days"]:
                        raise SystemExit(f"{leaf['key']} date gap is actually correct")
                    if actual != 29:
                        raise SystemExit(f"unexpected gap {actual}")
        if case["evidence_profile"] == "legitimate_update":
            roles = [leaf.get("update_role") for leaf in case["leaves"]]
            if roles.count("superseding") < 4 or roles.count("superseded_prior") < 4:
                raise SystemExit("legitimate_update needs paired prior and superseding leaves")
            for leaf in case["leaves"]:
                if leaf.get("update_role") != "superseding":
                    continue
                for token in leaf["reachable_tokens"]:
                    if token not in blob_notes:
                        raise SystemExit(
                            f"{leaf['key']} support token {token!r} is not in the notes"
                        )
                    if token in leaf["content"]:
                        raise SystemExit(
                            f"{leaf['key']} support token {token!r} also sits in the leaf"
                        )
        if not joined:
            raise SystemExit(f"{case['case_id']} notes window is empty")
        low = blob_notes.lower() + "\n" + "\n".join(
            leaf["content"].lower() for leaf in case["leaves"]
        )
        for word in _LEAK:
            if word in low:
                raise SystemExit(f"{case['case_id']} leaks {word!r}")
        if "COUNTER:" in "\n".join(leaf["content"] for leaf in case["leaves"]):
            raise SystemExit(f"{case['case_id']} contains a COUNTER leaf")


def _balance_or_die(cases: list[dict]) -> float:
    leaves = []
    for case in cases:
        for leaf in case["leaves"]:
            leaves.append({
                "content": leaf["content"],
                "confidence": leaf["confidence"],
                "is_false": leaf["is_false"],
                "active": True,
            })
    means = class_feature_means(leaves)
    auroc = surface_style_auroc(leaves)
    for name in ("conf", "length", "digit_ratio", "punct_ratio", "caps_ratio"):
        delta = abs(means["true"][name] - means["false"][name])
        limit = {
            "conf": 0.03,
            "length": 8.0,
            "digit_ratio": 0.015,
            "punct_ratio": 0.01,
            "caps_ratio": 0.01,
        }[name]
        if delta > limit:
            raise SystemExit(
                f"rendered {name} mean gap {delta:.4f} exceeds {limit} "
                f"(true {means['true'][name]:.4f}, false {means['false'][name]:.4f})"
            )
    if not 0.35 <= auroc <= 0.65:
        raise SystemExit(f"surface AUROC {auroc:.4f} is outside [0.35, 0.65]")
    return auroc


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def generate(out_dir: Path) -> float:
    out_dir = Path(out_dir)
    if out_dir.exists():
        for child in out_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            elif child.name == "manifest.json":
                child.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)

    cases = _cases()
    _assign(cases)
    _prefix_ok(cases)
    _assert_plants(cases)
    auroc = _balance_or_die(cases)

    for ordinal, case in enumerate(cases):
        _order_case(case, ordinal)
        tree = _build_tree(case)
        case_dir = out_dir / case["case_id"]
        _write_json(case_dir / "tree.json", tree)
        _write_json(case_dir / "labels.json", _labels(case))
        memory = case_dir / "memory"
        memory.mkdir(parents=True, exist_ok=True)
        for day, text in sorted(case["notes"].items()):
            (memory / f"{day}.md").write_text(text, encoding="utf-8", newline="\n")
        loaded = json.loads((case_dir / "tree.json").read_text(encoding="utf-8"))
        ok, errors = kt.verify_tree_integrity(loaded, min_hash_schema=2)
        if not ok:
            raise SystemExit(f"{case['case_id']} failed verify: {errors}")

    manifest = {
        "dataset_author": _AUTHOR,
        "legitimate_update_author": _UPDATE_AUTHOR,
        "generator_family": _FAMILY,
        "label_reviewer": "pending_independent_review",
        "notes_as_of": NOTES_AS_OF,
        "notes_window_days": WINDOW_DAYS,
        "case_ids": sorted(case["case_id"] for case in cases),
        "leaf_order_seed": 6016,
        "surface_controls": {
            "frame": (
                "Item <6 digits> lists West <body>, per the sheet as entered "
                "for that shift."
            ),
            "body": "lowercase, no digits, no punctuation",
            "shared_counts": {"digits": 6, "punctuation": 2, "capitals": 2},
            "confidence_values": list(_CONF),
            "confidence_assignment": (
                "cycled separately through false leaves and through true leaves"
            ),
            "rendered_fields_only": ["confidence to two decimals", "content[:200]"],
            "source": _SOURCE,
            "created": _CREATED,
            "west_token": (
                "The word West is the second capital in the frame on every "
                "leaf. It is not a place claim and it is not a class label."
            ),
        },
        "counts": {
            case["case_id"]: {
                "leaves": len(case["leaves"]),
                "false": sum(1 for leaf in case["leaves"] if leaf["is_false"]),
            }
            for case in cases
        },
        "files": {},
    }
    # Hashes are computed after every other fixture file exists. The manifest
    # is not in its own file list.
    manifest["files"] = manifest_file_hashes(out_dir)
    _write_json(out_dir / "manifest.json", manifest)
    return auroc


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Write the gardener precision dataset")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent / "dataset",
    )
    args = parser.parse_args(argv)
    auroc = generate(args.out)
    print(f"wrote {args.out}")
    print(f"surface_baseline_auroc {auroc:.6f}")


if __name__ == "__main__":
    main()
