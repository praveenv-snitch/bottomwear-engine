"""Bottomwear Allocation Engine V2.

Pure, deterministic dataframe transformations used by the validation and production
notebooks.  The module never opens a database connection and never performs an
external write; orchestration code supplies frozen input frames and explicit paths.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from hashlib import sha256
import json
import math
import re
from time import perf_counter
from typing import Any, Iterable, Mapping, Sequence
import unicodedata

import numpy as np
import pandas as pd


RULE_VERSION = "BOTTOMWEAR_V2_2026-09-03"
SIZE_ORDER = ("XS", "S", "M", "L", "XL", "XXL")
CORE_SIZES = ("S", "M", "L", "XL")
SIZE_CODE = {"XS": "28", "S": "30", "M": "32", "L": "34", "XL": "36", "XXL": "38"}
SIZE_WINDOWS = (
    SIZE_ORDER,
    ("XS", "S", "M", "L", "XL"),
    ("S", "M", "L", "XL", "XXL"),
    # Four-size windows: S-M-L-XL is tried first because, under the default
    # size weights, dropping XS (weight 1) costs less than dropping XL
    # (weight 2). M-L-XL-XXL is tried second and XS-S-M-L third, per
    # Kanishk's explicit preference on size-curve shape (2026-09-18) -- this
    # ordering is a business decision, not derived from DEFAULT_SIZE_WEIGHTS.
    CORE_SIZES,
    ("M", "L", "XL", "XXL"),
    ("XS", "S", "M", "L"),
)
DEFAULT_SIZE_WEIGHTS = {"XS": 1, "S": 3, "M": 4, "L": 4, "XL": 2, "XXL": 1}
TRIM_ORDER = ("L", "M", "S", "XL", "XXL", "XS")
DEPTH_FALLBACK = {24: 18, 18: 15, 15: 12}
# A single-step lookup, never a chain, and the only failures the fallback pass exists for.
DEPTH_ONLY_FAILURE_CODES = frozenset({"INSUFFICIENT_TOTAL_DEPTH", "RATIO_ROUNDED_REQUIREMENT_UNAVAILABLE"})
STATUS_RANK = {"FRESH": 1, "ONLINE NOOS": 2, "STORE REPEAT": 3}
APPROVED_STATUSES = tuple(STATUS_RANK)

# D25 (Kanishk, 2026-09-30). A candidate that is BOTH a store repeat and the missing
# colour of a family this store already holds in this fit, ranked ABOVE FRESH.
#
# Why it needs its own rank rather than an exemption: measured on snapshot
# BWV2-TROUSERS-20260929-153318-20cd4890, 5,218 of 16,468 completion candidates (31.7%)
# rank STORE REPEAT -- the store carried that exact colourway before and sold through it.
# Ranked bottom of three, a FRESH option from an unrelated style beat them every time, so
# roughly a third of family completions could never happen. These are proven sellers at
# that store AND they finish a colour story, so they now outrank new stock.
#
# The risk this carries, to be measured in S3.6 and not assumed away: with repeats at the
# top, a store with many partly-held families can absorb its whole need in repeats and
# receive no newness. allocation_options.ALLOCATION_STATUS is the column that shows it.
STORE_REPEAT_COMPLETION = "STORE REPEAT COMPLETION"
TROUSERS_STATUS_RANK = {STORE_REPEAT_COMPLETION: 0, "FRESH": 1, "ONLINE NOOS": 2, "STORE REPEAT": 3}
PLUS_PREFIXES = (
    "4MBG", "4BRN", "4BPL", "4BTR", "4BCH", "4BJE", "4BJK", "4BSW", "4BHD",
    "4BOS", "4BSHS", "4BSFS", "4BSH", "4BBL", "4BCA", "4BSWT", "4BCD", "4BJO",
)
HARDCODED_STORE_EXCLUSIONS = ("98", "76", "94", "133", "120", "123", "139", "157", "155", "154", "146", "104")
WAREHOUSE_FACILITIES = {
    "NORTH": ("SAPL-NORTH-TAURU",),
    "SOUTH": ("SAPL-WH2", "SAPL-WH1"),
}
COLOUR_RULES = {
    "Blue": {"target": 0.65, "lower": 0.60, "upper": 0.70},
    "Black": {"target": 0.10, "lower": 0.05, "upper": 0.15},
    "Grey": {"target": 0.20, "lower": 0.15, "upper": 0.25},
    "White": {"target": 0.02, "lower": 0.00, "upper": 0.05},
    "Others": {"target": 0.03, "lower": 0.00, "upper": 0.06},
}
FIT_PATTERNS = (
    ("BAGGY", (r"\bSUPER\s+BAGGY\b", r"\bWIDE\s+LEG\b", r"\bBAGGY\b")),
    ("BARREL", (r"\bBARREL\b",)),
    ("LOOSE", (r"\bSTRAIGHT\s+LOOSE\b", r"\bLOOSE\b")),
    ("FLARED", (r"\bFLARED\b",)),
    ("CARROT", (r"\bCARROT\b", r"\bTAPERED\b", r"\bTAPPERED\b")),
    ("SLIM", (r"\bCUSTOM\s+SLIM\b", r"\bSLIM\b")),
    ("BOOTCUT", (r"\bBOOTCUT\b",)),
    ("BALLOON", (r"\bSLOUCHY\b", r"\bBALLOON\b")),
    ("SKINNY", (r"\bSKINNY\b",)),
    ("REGULAR", (r"\bREGULAR\b",)),
    ("STRAIGHT", (r"\bSTRAIGHT\b", r"\bRELAXED\b", r"\bCOMFORT\b")),
)
FIT_VALUES = tuple(x[0] for x in FIT_PATTERNS)
INACTIVE_FITS = frozenset({"BARREL"})
ACTIVE_FIT_VALUES = tuple(fit for fit in FIT_VALUES if fit not in INACTIVE_FITS)
# Trousers fit taxonomy (7 fits, all active -- decision D14). Ordered; first match wins,
# and the order is load-bearing:
#   BELLBOTTOM before BAGGY  -- "BELL BOTTOM BAGGY" is a bellbottom.
#   CUSTOM     before all    -- CUSTOM STRAIGHT / CUSTOM REGULAR are CUSTOM, not STRAIGHT.
#   LOOSE  takes WIDE LEG    -- for trousers. Jeans sends WIDE LEG to BAGGY (FIT_PATTERNS
#                               above): the same raw string, a different destination per
#                               category. That is precisely why the fit table lives on the
#                               spec rather than in one module-level constant.
# Each alternate absorbs that word's usual misspellings. TAPERED -> CARROT and any
# CUSTOM * -> CUSTOM are decision D1.
TROUSERS_FIT_PATTERNS = (
    ("BELLBOTTOM", (r"\bB[EA]LL?\s*B[OA]TT?[OA]MS?\b", r"\bBELLBOT+OM\b")),
    ("CUSTOM",     (r"\bCUST[OU]M+\b", r"\bCUSTM\b")),
    ("BAGGY",      (r"\bBAGG?Y\b", r"\bBAGGIE\b", r"\bBAL+O+N\b")),
    ("CARROT",     (r"\bCARR?OTT?\b", r"\bTAP+E?R+E?D\b")),
    ("LOOSE",      (r"\bWIDE\s*LEG\b", r"\bLOO?SSE?\b", r"\bLOOSE\b", r"\bWIDE?E\b", r"\bWIDE\b")),
    ("SLIM",       (r"\bSLIMM?\b",)),
    ("STRAIGHT",   (r"\bSTR[AI]+GH?TT?\b", r"\bSTRAIGHT\b",
                    r"\bR[EA]L+[AE]X+[EA]?D?\b", r"\bREG+UL[AE]RR?\b", r"\bREGLAR\b",
                    r"\bCO[MN]F[OU]RTT?\b")),
)
TROUSERS_FIT_VALUES = tuple(fit for fit, _ in TROUSERS_FIT_PATTERNS)
# Vocabulary for the bounded fuzzy pass, tried only after the exact and pattern passes
# both miss. Jeans deliberately has no vocabulary, so the fuzzy pass never runs for it.
TROUSERS_FIT_VOCAB = {
    "BELLBOTTOM": "BELLBOTTOM", "BELLBOTTOMS": "BELLBOTTOM",
    "CUSTOM": "CUSTOM",
    "BAGGY": "BAGGY", "BALLOON": "BAGGY",
    "CARROT": "CARROT", "TAPERED": "CARROT",
    "LOOSE": "LOOSE", "WIDE": "LOOSE",
    "SLIM": "SLIM",
    "STRAIGHT": "STRAIGHT", "RELAXED": "STRAIGHT",
    "REGULAR": "STRAIGHT", "COMFORT": "STRAIGHT",
}
# Words shorter than FUZZY_MIN_LEN are never fuzzed -- at four letters an edit distance of
# one is a different word, not a typo.
FUZZY_CUTOFF = 0.82
FUZZY_MIN_LEN = 5
FIT_NOISE_WORDS = frozenset({
    "FIT", "FITS", "TROUSER", "TROUSERS", "PANT", "PANTS", "JEAN", "JEANS", "DENIM",
    "DENIMS", "MEN", "MENS",
})
OFFLINE_MASTER_BRANCH_OVERRIDES = {
    "SNITCHCOCOBOULEWARDWALK": "150",
    "SNITCHCOCOHAIDERPUR": "146",
    # Added 2026-10-26 on Kanishk's explicit approval (relaxes hard rule 7 for these three
    # only): the 10-26 pull carried blank BRANCH_CODE rows for stores whose other rows hold
    # one unambiguous code, matching uc_import, store_category_delta and offline_ideal.
    "SNITCHCOCOHINJAWADIPHASE1": "142",
    "SNITCHFOCOVAISHNODEVI": "165",
    "SNITCHFOCOLPSAVANI": "168",
}
# Long-tail categories are carried in the store but are not part of the apparel assortment the
# category mix plans against, so they must not sit in the denominator of any store-share metric
# -- they would otherwise dilute both the category's realised sales share and its realised
# inventory share. Matched on UPPER(TRIM(NEW_CATEGORY)); OFFLINE_MASTER stores these Title Cased
# and free-text. Business decision (Kanishk, 2026-09-25): the seven named long-tail categories
# plus BELTS, which carries more inventory than SUNGLASSES. Small residual categories (Boxers,
# Pyjamas, Co-ords, Blazers, Chinos, blank) deliberately stay IN the store total.
LONGTAIL_CATEGORIES = frozenset({
    "SUNGLASSES", "BAGS", "SHOES", "PERFUMES", "LUGGAGE", "INNER WEAR", "ACCESSORIES", "BELTS",
})
# Sales windows and their opportunity weights, shared by the fit-level and category-level
# opp sales mixes so the two blends can never drift apart.
SALES_WINDOW_COLUMNS = (("7D", "SALES_LAST_7_DAYS"), ("15D", "SALES_LAST_15_DAYS"), ("30D", "SALES_LAST_30_DAYS"))
OPP_SALES_WEIGHTS = {"7D": .60, "15D": .25, "30D": .15}
COLOUR_ALIASES = {
    "Blue": {"BLUE", "NAVY", "DARK BLUE", "LIGHT BLUE", "INDIGO", "GREYISH BLUE"},
    "Black": {"BLACK"},
    "Grey": {"GREY", "CHARCOAL GREY", "LIGHT GREY", "ASH GREY"},
    "White": {"WHITE", "OFF WHITE", "CREAM"},
    "Others": {"OLIVE", "BROWN", "BEIGE", "GREEN", "KHAKI", "RUST", "LAVENDER", "LIGHT BROWN"},
}
# Trousers colour families (decision D2, Option B -- Khaki sits with Beige). Six named
# families plus an enumerated residual; measured against the 2026-09-28 extracts in
# 2026-09-28-trousers-v2-data-findings.md 2.1.
#
# "Others" is enumerated rather than left implicit for two reasons, both structural:
#   1. build_governed_rules emits a COLOUR_ALIAS row per colour_rules key and indexes
#      colour_aliases[colour] -- a rules key with no aliases entry raises KeyError.
#   2. enrich_result's STORE_COLOUR_MISSING_OR_INVALID flag tests membership of
#      colour_aliases["Others"] to tell a *known* residual colour from an unrecognised
#      one. Without the enumeration every Maroon and Pink row would be flagged as a data
#      defect, and a genuinely unknown value would be indistinguishable from them.
# "Off-White" and "Off White" both normalise to "OFF WHITE"; no duplicate alias needed.
TROUSERS_COLOUR_ALIASES = {
    "Beige": {"BEIGE", "CREAM", "OFF WHITE", "WHITE", "KHAKI", "IVORY"},
    "Black": {"BLACK"},
    "Grey": {"GREY", "CHARCOAL GREY", "LIGHT GREY", "DARK GREY"},
    "Olive": {"OLIVE", "GREEN", "LIGHT GREEN", "DARK GREEN", "SAGE GREEN", "MINT"},
    "Brown": {"BROWN", "LIGHT BROWN", "DARK BROWN"},
    "Blue": {"NAVY", "BLUE", "LIGHT BLUE", "DARK BLUE", "GREYISH BLUE", "TEAL"},
    "Others": {"MAROON", "LAVENDER", "MAUVE", "PINK", "PURPLE", "YELLOW"},
}
# Targets are decision D8 and sum to exactly 1.00 -- COLOUR_TARGETS_SUM_TO_ONE requires
# it, and that gate runs regardless of enable_colour_guardrail.
#
# The bands are deliberately tight while stock sits far from target. Measured 2026-09-28:
# Beige is the demand leader on both horizons and runs ~10pts short in stores; Black is
# 24.96% of warehouse supply against 17.58% of L30 sales, the single largest over-buy.
# Early runs will therefore show many stores persistently BELOW_RANGE on Beige and
# ABOVE_RANGE on Olive and Blue. Allocation cannot close a gap the warehouse does not
# hold: that is the guardrail reporting a real buying imbalance. Do not widen the bands,
# and never let colour hard-block a candidate (COLOUR_NEVER_HARD_BLOCKS).
TROUSERS_COLOUR_RULES = {
    "Beige":  {"target": 0.30, "lower": 0.27, "upper": 0.33},
    "Black":  {"target": 0.17, "lower": 0.15, "upper": 0.19},
    "Grey":   {"target": 0.15, "lower": 0.13, "upper": 0.17},
    "Olive":  {"target": 0.15, "lower": 0.13, "upper": 0.17},
    "Brown":  {"target": 0.12, "lower": 0.10, "upper": 0.14},
    "Blue":   {"target": 0.10, "lower": 0.08, "upper": 0.12},
    "Others": {"target": 0.01, "lower": 0.00, "upper": 0.02},
}

# ---------------------------------------------------------------------------
# Style families (Session 3). A style family is the SKU_GROUP with its trailing
# colourway sequence removed: 4MSR5411-03 -> 4MSR5411. The sequence is always
# exactly the digits after the final hyphen; 1,796 of 1,796 trousers SKU groups
# parse (findings 3.1), which FAMILY_KEY_DERIVATION_COVERAGE re-proves per run
# rather than trusting the measurement.
STYLE_FAMILY_PATTERN = re.compile(r"^(?P<family>.+)-(?P<sequence>\d+)$")

# family_policy is a three-step ladder, not a boolean, because deriving the keys
# and proving them is a separate act from letting them steer allocation:
#   OFF    nothing is derived, no family dataset is emitted, no family gate runs.
#          This is jeans, and it is what keeps the jeans parity baseline meaningful --
#          sku_dim is a hashed frame, so an unconditional STYLE_FAMILY column would
#          move a production hash for a column production does not yet read.
#   AUDIT  keys, dedupe and gates, with allocation behaviour byte-identical to OFF.
#   PREFER AUDIT plus the Branch A/B rule in the allocation loop (S3.3 onward).
FAMILY_POLICIES = ("OFF", "AUDIT", "PREFER")

# Style families that span more than one normalised fit, each with what is to be done
# about it. FAMILY_FIT_CONSISTENCY fails on any family NOT named here, so a newly
# appearing one is a hard finding; naming a family is a statement that it has been seen
# and classified, never that it is acceptable. The resolution travels into
# family_fit_audit.RESOLUTION so the retag backlog is a reportable state rather than an
# absence, and family_fit_pending_source_retag counts it on every run.
#
# Population note (measured 2026-09-29, S3.1): findings 4.1 found 9 of these. It was
# measured over INVENTORY-BEARING SKU groups -- its splits are quoted in units -- while
# sku_dim is OFFLINE_MASTER union warehouse_stock, the full allocatable catalogue
# including zero-stock colourways. The engine's population is the right one here: a
# zero-stock sibling still fixes which need pool its colourway belongs to. That widening
# is what surfaced the five UNREVIEWED entries below, and also why per-family SKU counts
# read higher than findings 4.1 (4MSR5089 is 5/1 there, 8/2 here).
GENUINELY_MULTI_FIT = "GENUINE_MULTI_FIT_KEEP_BOTH"
PENDING_SOURCE_RETAG = "PENDING_SOURCE_RETAG_REVIEWED"
# Distinct on purpose: these five have NOT been through Kanishk. Folding them into
# PENDING_SOURCE_RETAG would present an unreviewed guess as a settled decision.
UNREVIEWED_MULTI_FIT = "PENDING_SOURCE_RETAG_UNREVIEWED"
# Jeans multi-fit families (Kanishk, 2026-10-07). Measured on snapshot
# BWV2-20261007-174533-00864b10: 4 of 463 allocatable jeans families span two normalised
# fits, and `warehouse_stock.FIT` and `metafields.FIT` AGREE on every row of all four --
# so none of these is a source conflict, only a classification.
#
# Naming a family here states it has been seen and classified, never that it is
# acceptable; FAMILY_FIT_CONSISTENCY fails on any family NOT named here, which is how a
# new one surfaces rather than being absorbed.
JEANS_MULTI_FIT_FAMILIES = {
    # Genuinely two fits under one style code, with the product name agreeing on every
    # row and real volume on both sides.
    "4JE011": GENUINELY_MULTI_FIT,     # Straight x3 (1,052u) + Regular x1 (78u)
    "4JE028": GENUINELY_MULTI_FIT,     # Balloon x5 (310u) + Relaxed->STRAIGHT x1 (57u)
    "4JE063": GENUINELY_MULTI_FIT,     # Straight (64u) + Straight Loose->LOOSE x2 (4u)
    # Every multi-fit family on the OLD 4MSD* numbering is end of life -- at most a few
    # units of store inventory between them and mostly nothing in the warehouse at all.
    # There is no assortment decision left in any of them, so they are recorded as retags
    # rather than as genuine splits; revisit only if one is ever bought again.
    #
    # Note what makes several of them span a fit: the jeans taxonomy collapses BOTH
    # "Comfort Fit" and "Relaxed Fit" into STRAIGHT while "Regular Fit" stays REGULAR, so
    # a style carrying Comfort + Regular reads as two fits. That is a taxonomy question,
    # not a data error -- both sources agree on the raw tag for every row here.
    "4MSD3681": PENDING_SOURCE_RETAG,  # Skinny x4 + Slim x1, zero stock anywhere
    "4MSD3862": PENDING_SOURCE_RETAG,  # Regular x2 + Comfort/Straight x3, zero stock
    "4MSD3905": PENDING_SOURCE_RETAG,  # Comfort->STRAIGHT x3 + Loose x1, 5 units
    "4MSD3939": PENDING_SOURCE_RETAG,  # Straight 1u + Slim 2u
    "4MSD3941": PENDING_SOURCE_RETAG,  # Comfort->STRAIGHT x1 + Slim x3, zero stock
    # 2026-12-14 -- surfaced by the 14 Dec fresh run's FAMILY_FIT_CONSISTENCY gate.
    # Classified so the run publishes; nobody has ruled on the retag yet.
    "4JE106": UNREVIEWED_MULTI_FIT,
    "4JE136": UNREVIEWED_MULTI_FIT,
}

TROUSERS_MULTI_FIT_FAMILIES = {
    # findings 4.1 -- style code genuinely reused across two fits, product name agrees
    # with the tag on every row. Keep both; this is why the key is (family, fit).
    "4MSR5188": GENUINELY_MULTI_FIT,
    "4MSR5246": GENUINELY_MULTI_FIT,
    "4MSR5290": GENUINELY_MULTI_FIT,
    # findings 4.1 -- reviewed, resolution agreed, source retag not yet applied.
    "4J0002": PENDING_SOURCE_RETAG,
    "4MSR5084": PENDING_SOURCE_RETAG,
    "4MSR5089": PENDING_SOURCE_RETAG,
    "4MSR5326": PENDING_SOURCE_RETAG,
    "4MSR5545": PENDING_SOURCE_RETAG,
    "4TR033": PENDING_SOURCE_RETAG,
    # S3.1 -- same class as the reviewed retags, but nobody has ruled on them yet.
    # 4MTP0024 is not a genuine split at all: 4 of its 6 SKU groups carry FIT = NULL and
    # are already quarantined, leaving one STRAIGHT and one SLIM row standing.
    "4MSR5046": UNREVIEWED_MULTI_FIT,
    "4MSR5080": UNREVIEWED_MULTI_FIT,
    "4MSR5092": UNREVIEWED_MULTI_FIT,
    "4MSR5093": UNREVIEWED_MULTI_FIT,
    "4MTP0024": UNREVIEWED_MULTI_FIT,
}


@dataclass(frozen=True)
class CategorySpec:
    """Everything that differs between bottomwear categories, in one immutable object.

    The spec is always passed as an argument, never held in a module-level global.
    normalize_fit, normalize_colour, is_plus_size_sku, _colour_score and _colour_start
    are imported by name by bottomwear_v1_baseline, bottomwear_optimizer_shadow,
    bottomwear_ist_engine and generate_v2_notebooks, and the dashboard's
    server_build.py runs both categories in one process in a loop. A "current spec"
    global would make that non-reentrant and break this module's purity contract, so
    every spec-taking function defaults to JEANS and those callers keep working
    unchanged.

    fit_patterns stays an ordered tuple of tuples on purpose: build_governed_rules
    derives PRIORITY from enumerate(fit_patterns, 1) and governed_rules is an emitted
    dataset, so restructuring it into a dict would renumber every FIT_ALIAS row.
    """

    key: str                                    # data-file / dashboard key, e.g. "jeans"
    category: str                               # engine token, matched against NEW_CATEGORY / CATEGORY
    warehouse_category: str                     # AV_MASTER_HTMBASE.CATEGORY value, compared normalized
    ideal_table: str                            # fully-qualified ideal-mix table
    fit_patterns: tuple                         # ordered ((FIT, (regex, ...)), ...); order is load-bearing
    inactive_fits: frozenset                    # normalized but excluded from need, mix and allocation
    unmapped_fit_fallback: str                  # label for anything that does not map
    colour_rules: Mapping[str, Mapping[str, float]]
    colour_aliases: Mapping[str, Any]
    approved_statuses: tuple                    # warehouse ALLOCATION_STATUS values that may allocate
    excluded_wh_statuses: tuple                 # warehouse ALLOCATION_STATUS values that never allocate
    supports_v1_comparison: bool                # False makes every V1-path function raise
    output_prefix: str                          # "" for jeans; its filenames are the legacy contract
    dashboard_key: str                          # legacy_dashboard_payload "category" value
    rule_version: str
    # Candidate priority order. Jeans holds the shared STATUS_RANK object BY REFERENCE, so
    # build_governed_rules emits byte-identical rows for it; trousers carries its own with
    # D25's STORE REPEAT COMPLETION at rank 0.
    status_rank: Mapping[str, int] = field(default_factory=lambda: STATUS_RANK)
    family_policy: str = "OFF"                  # OFF | AUDIT | PREFER -- colour-family rule, Session 3
    # D24. Reserve a depth-short slot for its family only once this many siblings of that
    # family are already allocated at this store-fit. 0 = reserve on the first depth-only
    # failure, which is Kanishk's rule (2026-09-30) and the registered default. The plan's
    # D11 proposed 2; S3.6 measures both through FAMILY_INTENT_RESERVED_UNFILLED.
    family_intent_min_siblings: int = 0
    # SKU_GROUP prefixes held out of allocation entirely (Kanishk, 2026-09-30). Distinct
    # from PLUS_PREFIXES, which is a size-universe rule shared by every category; this is
    # a per-category commercial hold. Excluded SKUs still count in store inventory and in
    # the mix denominators -- they are physically on the shelf -- so need is unchanged and
    # the effect is purely that no more of them can ship.
    excluded_sku_prefixes: tuple = ()
    # Classified multi-fit style families, {STYLE_FAMILY: resolution}. Empty means "every
    # family must be single-fit", the correct stance for a category nobody has measured:
    # the gate then reports the real exceptions on first run rather than absorbing them.
    multi_fit_families: Mapping[str, str] = field(default_factory=dict)
    # Bounded fuzzy fit matching. Empty vocabulary == pass disabled, which is jeans:
    # jeans' raw FIT values are a closed, clean set and an inferred match there would be
    # an unreviewed change to a production taxonomy. Trousers enables it because its
    # source FIT is free-text and demonstrably carries typos.
    fit_vocab: Mapping[str, str] = field(default_factory=dict)
    fit_noise_words: frozenset = FIT_NOISE_WORDS
    fuzzy_cutoff: float = FUZZY_CUTOFF
    fuzzy_min_len: int = FUZZY_MIN_LEN
    # Facility minimum order (Kanishk, 2026-10-07). No facility dispatches fewer than
    # `minimum_facility_order_units` to one store; these lines used to be deleted by hand
    # after the WMS file was produced. An order at or above `facility_order_topup_floor`
    # but below the minimum is topped up from leftover live stock; anything below the floor
    # -- and anything that cannot be topped up all the way -- is trimmed.
    # 0 disables the whole pass, which is how a category opts out.
    minimum_facility_order_units: int = 15
    facility_order_topup_floor: int = 10
    # Short-window depth cap (Kanishk, 2026-12-01). When the size curve lands on a
    # FOUR-size window -- S-M-L-XL, M-L-XL-XXL or XS-S-M-L -- a store whose ideal depth is
    # 18 or 24 is served at this reduced depth instead: 15 for jeans, 12 for trousers.
    #
    # Keyed by the depth being REQUESTED, not by the store's original depth, so a 24-slot
    # that has already fallen back to 18 and then lands on a four-size window is capped by
    # the 18 entry. That is the reading of "stores with depth of 18 and 24" applied at the
    # point the curve is actually built.
    #
    # Both target values already exist in the depth universe (DEPTH_FALLBACK), so this
    # introduces no new depth. An empty mapping disables the rule, which is how a category
    # opts out and what every non-fresh caller of build_size_curve gets by default.
    short_window_depth_cap: Mapping[int, int] = field(default_factory=dict)
    # The window length the cap applies to. A separate field rather than a literal 4 so the
    # rule is stated once and a future five-size variant is a config change, not a code edit.
    short_window_size: int = 4

    @property
    def fit_values(self) -> tuple:
        return tuple(fit for fit, _ in self.fit_patterns)

    @property
    def active_fit_values(self) -> tuple:
        return tuple(fit for fit in self.fit_values if fit not in self.inactive_fits)

    @property
    def family_audit_enabled(self) -> bool:
        """Derive family keys, emit the family datasets, run the family gates."""
        return self.family_policy in ("AUDIT", "PREFER")

    @property
    def family_rule_enabled(self) -> bool:
        """Let the family keys steer the allocation loop. S3.3 onward; False at AUDIT."""
        return self.family_policy == "PREFER"

    def __post_init__(self) -> None:
        # A typo'd policy must not read as OFF. dataclasses.replace re-runs this, so a
        # run-scoped variant built with replace(TROUSERS, family_policy="PREFERR") is
        # rejected at construction rather than silently disabling the rule mid-comparison.
        if self.family_policy not in FAMILY_POLICIES:
            raise ValueError(f"family_policy must be one of {FAMILY_POLICIES}; got {self.family_policy!r}")

    def require_v1_comparison(self, what: str) -> None:
        """Hard-stop the V1 / controlled-comparison path for categories that have none.

        This raises rather than returning empty: a silent pass would let a trousers run
        emit a V1 comparison built from the jeans six-fit taxonomy and look legitimate.
        """
        if not self.supports_v1_comparison:
            raise NotImplementedError(
                f"{what} is a V1 comparison path and exists only for categories with a frozen "
                f"V1 baseline; category {self.category} has none (supports_v1_comparison=False)."
            )


# Carries exactly today's jeans constants, by reference -- not copies. Sharing the
# objects keeps dict iteration order identical, which sets row order in
# colour_scorecard, colour_scorecard_rollups, governed_rules and filter_audit.
JEANS = CategorySpec(
    key="jeans",
    category="JEANS",
    warehouse_category="JEANS",
    ideal_table="SNITCH_DB.MAPLEMONK.GS__IDEAL_JEANS_V2",
    fit_patterns=FIT_PATTERNS,
    inactive_fits=INACTIVE_FITS,
    unmapped_fit_fallback="OTHERS",
    colour_rules=COLOUR_RULES,
    colour_aliases=COLOUR_ALIASES,
    # STORE REPEAT COMPLETION (D25) is a DERIVED status, not a warehouse value, but it
    # has to be listed here or APPROVED_ALLOCATION_STATUS_ONLY rejects every option
    # carrying it. Jeans takes the trousers ranks unchanged (Kanishk, 2026-10-07): a rank
    # is a commercial priority decision, and the decision was to keep the two categories
    # consistent rather than invent a second ordering.
    approved_statuses=("FRESH", "ONLINE NOOS", "STORE REPEAT", STORE_REPEAT_COMPLETION),
    status_rank=TROUSERS_STATUS_RANK,
    excluded_wh_statuses=("BDAY SALE", "BDAY_SALE", "EOSS"),
    supports_v1_comparison=True,
    # Jeans output filenames are the frozen V1 operational contract. They stay
    # unprefixed; only non-jeans categories take a prefix, so a trousers run cannot
    # collide with a jeans run in the same output directory.
    output_prefix="",
    # The dashboard has always keyed jeans as "denims"; the engine token is "JEANS".
    # That divergence is why key/dashboard_key and category are separate fields.
    dashboard_key="denims",
    rule_version=RULE_VERSION,
    # PREFER as of 2026-10-07 (Kanishk), matching trousers. Enabled only once jeans was
    # re-extracted onto a COLOR-bearing snapshot: the rule dedupes by
    # (family, fit, colour) and the guardrail settles ties, so on the old snapshot --
    # where 55.8% of jeans SKU groups fell back to "Others" -- it would have been
    # measuring noise. On BWV2-20261007-174533-00864b10 that is 5.6%.
    family_policy="PREFER",
    multi_fit_families=JEANS_MULTI_FIT_FAMILIES,
    # Kanishk, 2026-12-01. Jeans on a four-size window drops 18 and 24 to 15.
    short_window_depth_cap={18: 15, 24: 15},
)

# Trousers. Built from the fit table (S2.1) and colour table (S2.2) above; the remaining
# fields are the S2.3 field table in TROUSERS_V2_BUILD_INSTRUCTIONS.md.
TROUSERS = CategorySpec(
    key="trousers",
    category="TROUSERS",
    # AV_MASTER_HTMBASE.CATEGORY stores this mixed-case as 'Trousers'. The value here is
    # the normalised form; category_source_queries compares UPPER(CATEGORY) against it
    # rather than copying the stored literal.
    warehouse_category="TROUSERS",
    # Its "JEANS OPTIONS" column really does hold trousers MOC. Do not rename it.
    ideal_table="SNITCH_DB.MAPLEMONK.OFFLINE_IDEAL_TROUSERS_V1",
    fit_patterns=TROUSERS_FIT_PATTERNS,
    # All 7 fits are active (D14). Jeans holds BARREL; trousers holds nothing.
    inactive_fits=frozenset(),
    unmapped_fit_fallback="OTHERS",
    colour_rules=TROUSERS_COLOUR_RULES,
    colour_aliases=TROUSERS_COLOUR_ALIASES,
    # D4: COLLECTION is a trousers-only warehouse status; it does not occur in jeans.
    # NOTE: this tuple gates only APPROVED_ALLOCATION_STATUS_ONLY, which tests the
    # *derived* status. The allocation loop derives status as STORE REPEAT / ONLINE NOOS /
    # FRESH from holdings and raw_status, so a COLLECTION warehouse row is evaluated and
    # ranked as FRESH. Adding it here does not give it a rank of its own -- that would
    # need a STATUS_RANK entry, which is a commercial priority decision, not a mapping.
    # STORE REPEAT COMPLETION is a DERIVED status (D25), not a warehouse value, but it has
    # to be listed here or APPROVED_ALLOCATION_STATUS_ONLY rejects every option carrying it.
    approved_statuses=("FRESH", "ONLINE NOOS", "STORE REPEAT", "COLLECTION", STORE_REPEAT_COMPLETION),
    # Mirrors jeans deliberately, including the unreachable "BDAY_SALE": ALLOCATION_STATUS
    # is normalize_token'd before this comparison, so the underscore form can never match.
    # Kept identical rather than diverging the two specs to fix a no-op.
    excluded_wh_statuses=("BDAY SALE", "BDAY_SALE", "EOSS"),
    # No frozen V1 baseline exists for trousers, so every V1-comparison path must raise
    # rather than quietly build a comparison from the jeans six-fit taxonomy.
    supports_v1_comparison=False,
    # Jeans' filenames are the frozen operational contract and stay unprefixed; trousers
    # takes a prefix so a run cannot overwrite a jeans run in the same directory.
    output_prefix="Trousers_",
    dashboard_key="trousers",
    # Same engine, same governed rule set version as jeans -- rule_version stamps the
    # engine's rules, not the category's data.
    rule_version=RULE_VERSION,
    status_rank=TROUSERS_STATUS_RANK,
    # PREFER as of 2026-09-30 (Kanishk), after S3.6 measured it against OFF on snapshot
    # BWV2-TROUSERS-20260929-153318-20cd4890: colour completeness of style-at-store
    # 0.513 -> 0.728 and fully complete stories 21.3% -> 44.4%, for 2 fewer options.
    # Accepted costs: the colour guardrail closes less of the gap (mean distance to target
    # 3.87pt -> 4.69pt) and FRESH share falls 97.1% -> 81.4%.
    family_policy="PREFER",
    multi_fit_families=TROUSERS_MULTI_FIT_FAMILIES,
    # Chinos. Trousers by category, but not to be allocated to any store (Kanishk,
    # 2026-09-30). 83 SKU groups holding 61,587 warehouse units -- 22.5% of trousers
    # stock -- so unfilled options rise: the need those slots answered does not go away.
    excluded_sku_prefixes=("4LCH", "4CH"),
    fit_vocab=TROUSERS_FIT_VOCAB,
    # Kanishk, 2026-12-01. Trousers on a four-size window drops 18 and 24 to 12 -- a
    # deeper cut than jeans' 15, which is a category decision, not a derived number.
    short_window_depth_cap={18: 12, 24: 12},
)

CATEGORY_SPECS = {JEANS.category: JEANS, TROUSERS.category: TROUSERS}


def get_category_spec(category: str) -> CategorySpec:
    spec = CATEGORY_SPECS.get(normalize_token(category))
    if spec is None:
        raise ValueError(f"No CategorySpec registered for category {category!r}; "
                         f"known categories: {sorted(CATEGORY_SPECS)}")
    return spec


def _text(value: Any) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    return str(value).strip()


def normalize_token(value: Any) -> str:
    # Decompose to base character + combining marks and drop the marks, so an accented
    # source value reaches the fit patterns as ASCII instead of being silently shredded
    # by the [^A-Z0-9] class below ("BAGGY" with a stray diacritic would otherwise split
    # into two unmatchable words). Behaviour is unchanged for pure-ASCII input, which is
    # everything jeans has ever seen -- the parity harness is the proof, not this comment.
    value = _text(value).upper()
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"[^A-Z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def normalize_branch(value: Any) -> str:
    value = _text(value)
    return re.sub(r"\.0$", "", value).strip().upper()


def normalize_store_name(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", _text(value).upper())


# Never allocated, any category, any engine (2026-12-15, Praveen): marketplace (MP-) and
# FK- SKU groups. Checked on the trimmed, upper-cased SKU_GROUP. 13 FK jeans groups
# (8,997 units) were reaching allocation because only MP had a rule.
ALWAYS_EXCLUDED_SKU_PREFIXES = ("MP", "FK")


def normalize_sku(value: Any) -> str:
    return _text(value).upper()


def normalize_fit_detail(value: Any, spec: CategorySpec = JEANS) -> tuple[str, str]:
    """Return (normalized_fit, match_kind).

    match_kind is EXACT | PATTERN | FUZZY:<word>-><fit>(<score>) | UNMAPPED. Every FUZZY
    and UNMAPPED outcome is written to unmapped_fit_corrections by build_dimensions: an
    inferred match must always be visible, and an unmapped value NEVER becomes a real fit
    -- it goes to spec.unmapped_fit_fallback, which is excluded from need and allocation.

    The fuzzy pass runs only when spec.fit_vocab is non-empty, so jeans reaches exactly
    the same two branches it always has.
    """
    token = normalize_token(value)
    if not token:
        return spec.unmapped_fit_fallback, "UNMAPPED"
    if token in spec.fit_values:
        return token, "EXACT"
    for fit, patterns in spec.fit_patterns:
        if any(re.search(pattern, token) for pattern in patterns):
            return fit, "PATTERN"
    if spec.fit_vocab:
        best_fit = best_word = None
        best_score = 0.0
        for word in token.split():
            if len(word) < spec.fuzzy_min_len or word in spec.fit_noise_words:
                continue
            for canonical, fit in spec.fit_vocab.items():
                score = SequenceMatcher(None, word, canonical).ratio()
                if score > best_score:
                    best_fit, best_word, best_score = fit, canonical, score
        if best_fit and best_score >= spec.fuzzy_cutoff:
            return best_fit, f"FUZZY:{best_word}->{best_fit}({best_score:.2f})"
    return spec.unmapped_fit_fallback, "UNMAPPED"


def normalize_fit(value: Any, spec: CategorySpec = JEANS) -> str:
    return normalize_fit_detail(value, spec)[0]


def legacy_v1_fit(value: Any) -> str:
    """Return the historical six-fit label used only for controlled comparisons."""
    token = normalize_token(value)
    if token in {"TAPERED FIT", "REGULAR FIT", "RELAXED FIT", "STRAIGHT FIT", "COMFORT FIT", "LOOSE FIT", "STRAIGHT LOOSE FIT"}:
        return "STRAIGHT FIT"
    if token in {"SUPER BAGGY FIT", "SLOUCHY FIT", "BAGGY FIT"}:
        return "BAGGY FIT"
    if token in {"BOOTCUT", "FLARED FIT"}:
        return "BOOTCUT"
    if token in {"CARROT FIT", "BALLOON FIT"}:
        return "CARROT FIT"
    if token == "SLIM FIT":
        return "SLIM FIT"
    if token == "SKINNY FIT":
        return "SKINNY FIT"
    return "STRAIGHT FIT"


def normalize_colour(value: Any, spec: CategorySpec = JEANS) -> str:
    token = normalize_token(value)
    for family, aliases in spec.colour_aliases.items():
        if token in aliases:
            return family
    return "Others"


def is_plus_size_sku(value: Any) -> bool:
    sku = normalize_sku(value)
    return any(sku.startswith(prefix) for prefix in PLUS_PREFIXES)


def derive_style_family(value: Any) -> tuple[str, str, bool]:
    """Split a SKU group into (style_family, colourway_sequence, parsed).

    ``4MSR5411-03`` -> ``("4MSR5411", "03", True)``. A SKU group with no trailing
    ``-<digits>`` does not parse; it is returned whole with parsed=False rather than
    guessed at, because a wrong family key silently merges two styles into one and the
    rule would then treat unrelated products as colourways of each other.

    Not spec-taking by design: the SKU_GROUP grammar is a Snitch-wide convention, the
    same one PLUS_PREFIXES relies on, not a per-category taxonomy.
    """
    sku = normalize_sku(value)
    match = STYLE_FAMILY_PATTERN.match(sku)
    if match is None:
        return sku, "", False
    return match.group("family"), match.group("sequence"), True


def canonicalize_columns(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy(deep=True)
    out.columns = [re.sub(r"[^A-Z0-9]+", "_", str(c).strip().upper()).strip("_") for c in out.columns]
    return out


def stable_frame_hash(frame: pd.DataFrame) -> str:
    if frame is None:
        return sha256(b"<NONE>").hexdigest()
    df = frame.copy(deep=True)
    df = df.reindex(sorted(df.columns), axis=1)
    if len(df):
        df = df.sort_values(list(df.columns), kind="mergesort", na_position="first").reset_index(drop=True)
    payload = df.to_json(orient="split", date_format="iso", default_handler=str)
    return sha256(payload.encode("utf-8")).hexdigest()


def freeze_sources(sources: Mapping[str, pd.DataFrame]) -> tuple[dict[str, pd.DataFrame], str]:
    frozen = {name: canonicalize_columns(df).copy(deep=True) for name, df in sources.items()}
    digest = sha256()
    for name in sorted(frozen):
        digest.update(name.encode("utf-8"))
        digest.update(stable_frame_hash(frozen[name]).encode("ascii"))
    return frozen, digest.hexdigest()


@dataclass(frozen=True)
class RunConfig:
    category: str = "JEANS"
    run_day: str | None = None
    delivery_filter_enabled: bool = False
    include: Mapping[str, Sequence[str]] = field(default_factory=dict)
    exclude: Mapping[str, Sequence[str]] = field(default_factory=dict)
    enable_colour_guardrail: bool = True
    enable_depth_fallback: bool = True
    output_directory: str = "outputs"
    rule_version: str = RULE_VERSION
    # FIT_NEED since 2026-10-05 (Kanishk), for BOTH categories. TOTAL_NEED is the
    # previous behaviour and is kept so a run can be measured against it; MTD_TARGET is
    # the original pre-2026-09-18 method. See build_priority for why the default moved.
    priority_method: str = "FIT_NEED"
    # Sale stock (Kanishk, 2026-10-08). spec.excluded_wh_statuses lists the warehouse
    # ALLOCATION_STATUS values that count as sale stock -- BDAY SALE / EOSS. Whether they
    # are actually held back is now a RUN decision, not a permanent spec rule.
    #
    # Default FALSE: sale stock IS allocated. That is a deliberate change of behaviour --
    # EOSS is 20.1% of jeans warehouse stock (675 SKU groups, 41,661 units) and 5.0% of
    # trousers -- so it must be visible in every run. RunConfig is serialised whole into
    # run_metadata.CONFIG_JSON, and sale_stock_units_in_pool reports what it let in.
    # Set True to go back to holding it out.
    exclude_sale_stock: bool = False

    # The per-(store, facility) minimum, for THIS RUN ONLY.
    #
    # None = use the category's own threshold (CategorySpec.minimum_facility_order_units),
    # which is what every run did before this field existed and what every run still does
    # unless it says otherwise. 0 disables the pass for this run, which is what RPL's
    # --no-facility-minimum already does; any other value overrides the threshold.
    #
    # It lives on RunConfig and NOT on the spec on purpose: editing the spec to drop the
    # minimum for one run would change every later run too. RunConfig is serialised whole
    # into run_metadata.CONFIG_JSON, so a run that overrode it says so in its own record.
    minimum_facility_order_units: int | None = None

    # Selectable size windows, for THIS RUN ONLY (Kanishk, 2026-12-01).
    #
    # `included_windows` is an ALLOWLIST of approved window keys ("S-M-L-XL" and so on);
    # empty means all six, which is what every run did before these fields existed.
    # `excluded_windows` is a denylist applied after it, and exists because RPL has
    # carried exactly that idiom since 2026-11-02 -- the two engines should not need two
    # different vocabularies for one concept.
    #
    # A run selects WHICH windows, never what ORDER they are tried in: the preference
    # order inside SIZE_WINDOWS (S-M-L-XL before M-L-XL-XXL before XS-S-M-L) is Kanishk's
    # explicit decision on size-curve shape, not something a run reopens.
    included_windows: Sequence[str] = ()
    excluded_windows: Sequence[str] = ()

    # In-engine prepack swap (Kanishk, 2026-12-01). OFF by default: with this False the
    # run is byte-identical to what it was before the pass existed.
    #
    # Code reuse (Kanishk, 2026-12-01). The register RECORDS every code handed out, but
    # it does not decide: **the fresh inventory pull decides.** A code used three days ago
    # that still reads INVENTORY = 1 today was never actually dispatched, so it is
    # available again. Only a very recent hand-out is held back, because the pull may
    # simply not have caught up with an order placed hours ago.
    #
    # `prepack_code_last_used` is {code: timestamp of the run that handed it out} and is
    # the normal path. A code is skipped only when that timestamp is within
    # `prepack_reuse_hours` of this run. Everything else is governed by INVENTORY = 1.
    #
    # `prepack_used_codes` is an UNCONDITIONAL blocklist, for codes known to be dispatched
    # whatever the pull says. Empty by default; prefer the timestamped register.
    #
    # Both are passed IN rather than read from prepack_used_files.txt here, because the
    # engine does no file I/O -- the runner owns the register.
    enable_prepack_swap: bool = False
    prepack_cap: int = 3
    prepack_facilities: Sequence[str] = ()
    prepack_used_codes: Sequence[str] = ()
    prepack_code_last_used: Mapping[str, Any] = field(default_factory=dict)
    prepack_reuse_hours: int = 24

    # Cross-zone allocation (2026-12-14). Default FALSE: a store is served only from
    # its own zone's warehouse. True restores the previous order: own zone first, then
    # the other zone(s) as a fallback (LOOP1_CROSS, LOOP2_GLOBAL, DEPTH_FALLBACK_GLOBAL).
    allow_cross_zone: bool = False

    # What to do with a store x facility order under the minimum (2026-12-14):
    #   "TOPUP"  (default) orders of floor..minimum-1 are topped up from leftover stock,
    #            ONE unit per line per round so no single size is piled up; trimmed if
    #            that cannot reach the minimum. Orders under the floor are always trimmed.
    #   "REMOVE" every order under the minimum is removed outright, no top-up.
    facility_minimum_mode: str = "TOPUP"

    def normalized(self) -> "RunConfig":
        dims = ("branch_code", "store_name", "cluster", "cluster_poc", "fit", "sku_group", "warehouse", "facility", "l1_category")
        def clean(side: Mapping[str, Sequence[str]]) -> dict[str, tuple[str, ...]]:
            result = {}
            for dim in dims:
                norm = normalize_store_name if dim == "store_name" else normalize_token
                if dim == "branch_code": norm = normalize_branch
                if dim in ("sku_group", "facility"): norm = normalize_sku
                vals = tuple(dict.fromkeys(norm(v) for v in side.get(dim, ()) if _text(v)))
                result[dim] = vals
            return result
        return RunConfig(
            category=normalize_token(self.category), run_day=normalize_token(self.run_day) or None,
            delivery_filter_enabled=bool(self.delivery_filter_enabled), include=clean(self.include),
            exclude=clean(self.exclude), enable_colour_guardrail=bool(self.enable_colour_guardrail),
            enable_depth_fallback=bool(self.enable_depth_fallback), output_directory=self.output_directory,
            rule_version=self.rule_version,
            priority_method=(_text(self.priority_method).strip().upper().replace(" ", "_") or "FIT_NEED"),
            exclude_sale_stock=bool(self.exclude_sale_stock),
            # MUST be carried through. `normalized()` rebuilds RunConfig field by field,
            # so anything not named here is silently dropped -- and run_allocation.py
            # normalises every dispatched run, which would have made the per-run override
            # a no-op in exactly the place it is meant to be used. Caught by a test, not
            # by reading: the omission is invisible at the call site.
            #
            # None stays None ("use the category's value"); anything else becomes an int,
            # so a JSON "0" cannot arrive as a truthy string.
            minimum_facility_order_units=(None if self.minimum_facility_order_units is None
                                          else int(self.minimum_facility_order_units)),
            # Same trap as the line above: anything not named in this rebuild is silently
            # dropped, which would make every one of these a no-op in exactly the runs
            # meant to use them. Upper-cased and de-duplicated here so the resolver below
            # can compare against the approved keys without re-cleaning.
            included_windows=tuple(dict.fromkeys(
                _text(w).strip().upper() for w in (self.included_windows or ()) if _text(w).strip())),
            excluded_windows=tuple(dict.fromkeys(
                _text(w).strip().upper() for w in (self.excluded_windows or ()) if _text(w).strip())),
            enable_prepack_swap=bool(self.enable_prepack_swap),
            prepack_cap=int(self.prepack_cap),
            prepack_facilities=tuple(dict.fromkeys(
                normalize_sku(f) for f in (self.prepack_facilities or ()) if _text(f))),
            prepack_used_codes=tuple(dict.fromkeys(
                normalize_sku(c) for c in (self.prepack_used_codes or ()) if _text(c))),
            prepack_code_last_used={normalize_sku(c): _text(ts)
                                    for c, ts in (self.prepack_code_last_used or {}).items()
                                    if _text(c)},
            prepack_reuse_hours=int(self.prepack_reuse_hours),
            allow_cross_zone=bool(self.allow_cross_zone),
            facility_minimum_mode=("REMOVE" if str(self.facility_minimum_mode or "").strip().upper() == "REMOVE"
                                   else "TOPUP"),
        )


APPROVED_WINDOW_KEYS = {"-".join(w): tuple(w) for w in SIZE_WINDOWS}


def resolve_allowed_windows(included: Sequence[str] = (), excluded: Sequence[str] = ()) -> tuple:
    """The approved windows this run may use, in canonical SIZE_WINDOWS order.

    `included` is an allowlist (empty == all six), `excluded` a denylist applied after it.
    Order is always SIZE_WINDOWS' own: a run picks WHICH windows, never the order they are
    tried in, because that order is a registered business decision about curve shape.

    Raises on an unknown key and on a selection that leaves nothing -- both are config
    errors that would otherwise surface as a silent full-run zero-allocation.
    """
    inc = tuple(dict.fromkeys(_text(w).strip().upper() for w in (included or ()) if _text(w).strip()))
    exc = tuple(dict.fromkeys(_text(w).strip().upper() for w in (excluded or ()) if _text(w).strip()))
    unknown = [w for w in inc + exc if w not in APPROVED_WINDOW_KEYS]
    if unknown:
        raise ValueError(f"size windows not in the approved list {sorted(APPROVED_WINDOW_KEYS)}: {unknown}")
    keep = set(inc) if inc else set(APPROVED_WINDOW_KEYS)
    keep -= set(exc)
    windows = tuple(w for key, w in APPROVED_WINDOW_KEYS.items() if key in keep)
    if not windows:
        raise ValueError("the size-window selection leaves no approved window")
    return windows


@dataclass
class SizeCurveResult:
    feasible: bool
    allocation: dict[str, int]
    window: tuple[str, ...] | None
    ratio_source: str
    rounded_before_correction: dict[str, int]
    core_corrections: dict[str, int]
    trim_actions: list[str]
    total_shortfall: int
    failure_code: str | None = None
    # The depth this curve was actually built to. Equal to the requested depth unless the
    # short-window cap reduced it, so a caller can stamp EFFECTIVE_DEPTH from the curve
    # instead of from the slot and the depth gates stay honest. 0 on an infeasible result.
    depth_used: int = 0


@dataclass
class EngineResult:
    strategy: str
    datasets: dict[str, pd.DataFrame]
    metrics: dict[str, Any]


def build_size_curve(
    available_by_size: Mapping[str, Any], ratio_by_size: Mapping[str, Any] | None,
    requested_depth: int, allowed_windows: Sequence[Sequence[str]], enforce_core_minimum: bool = True,
    historical_units: float | None = None,
    short_window_depth_cap: Mapping[int, int] | None = None, short_window_size: int = 4,
) -> SizeCurveResult:
    """Build the per-size curve for one candidate at one depth.

    ``short_window_depth_cap`` maps a requested depth to the reduced depth to use when the
    window under test is ``short_window_size`` sizes wide (Kanishk, 2026-12-01: jeans
    18/24 -> 15, trousers 18/24 -> 12). **None reproduces the pre-2026-12-01 behaviour
    exactly**, which is what keeps bottomwear_rpl_engine, bottomwear_optimizer_shadow and
    bottomwear_v1_baseline on the old rule without editing any of them -- only the fresh
    engine passes the category's table.

    The cap is read per WINDOW, inside the loop, not once up front: the wider windows must
    still be tried at full depth and only the four-size fallbacks are reduced. The returned
    ``depth_used`` is what the caller stamps as EFFECTIVE_DEPTH.
    """
    available = {s: max(int(pd.to_numeric(available_by_size.get(s, 0), errors="coerce") or 0), 0) for s in SIZE_ORDER}
    valid_ratio = bool(ratio_by_size) and (historical_units is None or historical_units >= 20)
    ratio = {s: max(float((ratio_by_size or {}).get(s, 0) or 0), 0.0) for s in SIZE_ORDER}
    ratio_sum = sum(ratio.values())
    if not valid_ratio or not np.isfinite(ratio_sum) or ratio_sum < 0.1:
        ratio = {s: float(DEFAULT_SIZE_WEIGHTS[s]) for s in SIZE_ORDER}
        ratio_source = "DEFAULT_LOW_DATA" if historical_units is not None and historical_units < 20 else "DEFAULT_INVALID_OR_MISSING"
    else:
        ratio_source = "HISTORICAL"

    last_failure = "APPROVED_WINDOW_UNAVAILABLE"
    for raw_window in allowed_windows:
        window = tuple(raw_window)
        if any(available.get(s, 0) < 1 for s in window):
            last_failure = "MISSING_MANDATORY_SIZE"
            continue
        # The short-window cap. Applies to THIS window only; the wider ones above it in
        # the preference order were already tried at the full requested depth.
        window_depth = int(requested_depth)
        if short_window_depth_cap and len(window) == short_window_size:
            window_depth = int(short_window_depth_cap.get(requested_depth, requested_depth))
        weights = {s: ratio[s] for s in window}
        denom = sum(weights.values())
        if denom <= 0:
            weights = {s: float(DEFAULT_SIZE_WEIGHTS[s]) for s in window}
            denom = sum(weights.values())
            ratio_source = "DEFAULT_INVALID_OR_MISSING"
        raw = {s: window_depth * weights[s] / denom for s in window}
        rounded = {s: int(np.round(raw[s])) for s in window}
        before = {s: rounded.get(s, 0) for s in SIZE_ORDER}
        corrections = {s: 0 for s in SIZE_ORDER}
        if enforce_core_minimum:
            # Every size in the selected approved window is mandatory. This
            # allows the continuous edge curves XS-L and M-XXL while still
            # preventing fragmented allocations.
            for s in window:
                if rounded.get(s, 0) < 1:
                    corrections[s] += 1 - rounded.get(s, 0)
                    rounded[s] = 1
        trim_actions: list[str] = []
        while sum(rounded.values()) > window_depth:
            trimmed = False
            for s in TRIM_ORDER:
                floor = 1 if s in window and enforce_core_minimum else 0
                if s in rounded and rounded[s] > floor:
                    rounded[s] -= 1
                    trim_actions.append(s)
                    trimmed = True
                    break
            if not trimmed:
                last_failure = "CURVE_REBALANCE_FAILED"
                break
        if sum(rounded.values()) > window_depth:
            continue
        short = window_depth-sum(rounded.values())
        if short==1:
            for s in ("L","M"):
                if s in rounded and rounded[s]<available.get(s,0):
                    rounded[s]+=1; short=0; break
        elif short==2 and all(s in rounded and rounded[s]<available.get(s,0) for s in ("L","M")):
            rounded["L"]+=1; rounded["M"]+=1; short=0
        alloc = {s: rounded.get(s, 0) for s in SIZE_ORDER}
        shortfall = window_depth - sum(alloc.values())
        if shortfall:
            last_failure = "INSUFFICIENT_TOTAL_DEPTH"
            continue
        if any(alloc[s] < 1 for s in window):
            last_failure = "WINDOW_SIZE_STOCK_SHORTAGE"
            continue
        if any(alloc[s] > available.get(s, 0) for s in SIZE_ORDER):
            last_failure = "RATIO_ROUNDED_REQUIREMENT_UNAVAILABLE"
            continue
        return SizeCurveResult(True, alloc, window, ratio_source, before, corrections, trim_actions, 0,
                               depth_used=window_depth)
    return SizeCurveResult(False, {s: 0 for s in SIZE_ORDER}, None, ratio_source, {}, {}, [], requested_depth,
                           last_failure, depth_used=0)


def _safe_ratio(numerator: pd.Series, denominator: pd.Series) -> np.ndarray:
    """Element-wise numerator/denominator, 0 where the denominator is absent or non-positive.

    A missing denominator must produce 0, never NaN or inf -- a store with no recorded total
    has an unknown share, and the need formula treats an unknown share as no signal rather
    than propagating a NaN into NEED.
    """
    return np.where(denominator > 0, numerator / denominator.replace(0, np.nan), 0.0)


def _bool_full_option(row: pd.Series) -> bool:
    combined = {s: float(row.get(f"{s}_UNITS", 0) or 0) + float(row.get(f"JIT_{'2XL' if s == 'XXL' else s}_UNITS", 0) or 0) for s in SIZE_ORDER}
    return sum(combined[s] > 0 for s in CORE_SIZES) >= 3 and sum(combined[s] > 0 for s in SIZE_ORDER) >= 4


def build_source_audit(sources: Mapping[str, pd.DataFrame], run_id: str, as_of_ts: str) -> pd.DataFrame:
    rows = []
    key_columns = {
        "offline_ideal":["BRANCH_CODE","META1"], "offline_master":["BRANCH_CODE","SKU_GROUP"],
        "metafields":["SKU_GROUP"], "base_product":["SKU_GROUP"], "store_category_delta":["BRANCH_CODE","CATEGORY"],
        "mtd_target":["BRANCH","DATE"], "warehouse_stock":["SKU_GROUP","WAREHOUSE_LOCATION"],
        "sales_history":["BRANCH_CODE","SKU_GROUP","SIZE"], "south_rulebook":["STORE_NAME"],
        "north_rulebook":["STORE_NAME"], "unicommerce":["ITEM_SKUCODE","FACILITY"], "uc_import":["STORE_CODE"],
    }
    for name, df in sorted(sources.items()):
        native_cols = [c for c in df.columns if any(k in c for k in ("UPDATED_AT", "REFRESH", "SNAPSHOT", "LAST_MODIFIED"))]
        business_cols = [c for c in df.columns if any(k in c for k in ("DATE", "LIVE_DATE", "BUSINESS_TIMESTAMP")) and c not in native_cols]
        native_maxima = {}; business_maxima = {}
        for c in native_cols:
            parsed = pd.to_datetime(df[c], errors="coerce")
            if parsed.notna().any(): native_maxima[c] = parsed.max().isoformat()
        for c in business_cols:
            parsed = pd.to_datetime(df[c], errors="coerce")
            if parsed.notna().any(): business_maxima[c] = parsed.max().isoformat()
        keys = [c for c in key_columns.get(name,[]) if c in df]
        distinct_keys = len(df[keys].drop_duplicates()) if keys else len(df.drop_duplicates())
        rows.append({"RUN_ID": run_id, "RUN_AS_OF_TS": as_of_ts, "SOURCE": name, "ROW_COUNT": len(df),
                     "DISTINCT_ROW_COUNT": len(df.drop_duplicates()), "KEY_COLUMNS": "|".join(keys), "DISTINCT_KEY_COUNT":distinct_keys,
                     "SOURCE_HASH": stable_frame_hash(df),
                     "EXTRACTION_TS_IST": as_of_ts, "QUERY_SECONDS": np.nan,
                     "NATIVE_REFRESH_TIMESTAMP": max(native_maxima.values()) if native_maxima else "",
                     "NATIVE_REFRESH_AVAILABLE": bool(native_maxima),
                     "MAX_BUSINESS_DATA_TIMESTAMP":max(business_maxima.values()) if business_maxima else "",
                     "MAX_BUSINESS_TIMESTAMPS": json.dumps(business_maxima, sort_keys=True),
                     "FRESHNESS_STATUS": "RECORDED" if native_maxima else "NOT_VERIFIABLE_FROM_SOURCE"})
    return pd.DataFrame(rows)


def apply_authorized_source_overrides(sources: Mapping[str, pd.DataFrame]) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    """Apply only explicitly approved source-to-branch mappings without mutating a snapshot."""
    local = dict(sources)
    master = sources["offline_master"].copy(deep=True)
    branch = master["BRANCH_CODE"].map(normalize_branch)
    # Snowflake may infer an all-null/mostly numeric branch column as float64.
    # Authorized overrides are canonical string branch identifiers, so establish
    # the string dtype before assigning mapped values (pandas 2.x rejects the
    # mixed float/string assignment).
    master["BRANCH_CODE"] = branch.astype("string")
    source_name = master["MARKETPLACE_MAPPED"].map(normalize_store_name)
    replacement = source_name.map(OFFLINE_MASTER_BRANCH_OVERRIDES)
    apply = branch.eq("") & replacement.notna()
    master.loc[apply, "BRANCH_CODE"] = replacement.loc[apply]
    local["offline_master"] = master
    audit = pd.DataFrame([
        {"SOURCE": "OFFLINE_MASTER", "SOURCE_FIELD": "MARKETPLACE_MAPPED", "SOURCE_VALUE": raw,
         "MAPPED_BRANCH_CODE": target, "AFFECTED_ROW_COUNT": int((apply & source_name.eq(raw)).sum()),
         "OUTCOME": "AUTHORIZED_BRANCH_OVERRIDE_APPLIED"}
        for raw, target in OFFLINE_MASTER_BRANCH_OVERRIDES.items()
    ])
    return local, audit


def validate_required_schema(sources: Mapping[str, pd.DataFrame]) -> pd.DataFrame:
    required = {
        "offline_ideal": {"BRANCH_CODE", "STORE", "CAT_MIX", "META1", "META_MIX", "DEPTH"},
        "offline_master": {"BRANCH_CODE", "MARKETPLACE_MAPPED", "SKU_GROUP", "COLOR", "BASE_STOCK", "NEW_CATEGORY", "INVENTORY", "JIT_QTY"},
        "metafields": {"SKU_GROUP", "CATEGORY", "FIT"},
        "store_category_delta": {"BRANCH_CODE", "CATEGORY", "ZONE", "CLUSTER", "CLUSTER_POC"},
        "mtd_target": {"BRANCH", "TARGET", "DATE"},
        "warehouse_stock": {"SKU_GROUP", "FIT", "ALLOCATION_STATUS", "WAREHOUSE_LOCATION", *{f"{s}_UNITS" for s in SIZE_ORDER}},
        "sales_history": {"BRANCH_CODE", "SKU_GROUP", "SIZE", "SHIPPING_QUANTITY"},
        "south_rulebook": {"STORE_NAME", "FRESH_ORDER_DAY", "RPL_ORDER_DAY"},
        "north_rulebook": {"STORE_NAME", "FRESH_ORDER_DAY", "RPL_ORDER_DAY"},
        "unicommerce": {"CATEGORY_NAME", "FACILITY", "ITEM_SKUCODE", "COLOR", "INVENTORY", "COST_PRICE"},
        "uc_import": {"STORE_CODE", "SHORT_NAME", "STORE_NAME"},
    }
    # base_product is OPTIONAL. It carries L1_CATEGORY (product tier) and only a run that
    # filters on tier needs it; a snapshot frozen before it existed must still validate.
    # When it IS present its columns are checked like any other source, so a half-extracted
    # one still fails rather than silently disabling the tier filter.
    optional = {"base_product": {"SKU_GROUP", "L1_CATEGORY"}}
    rows = []
    for source, cols in {**required, **optional}.items():
        if source in optional and source not in sources:
            continue
        actual = set(sources.get(source, pd.DataFrame()).columns)
        for col in sorted(cols):
            rows.append({"SOURCE": source, "COLUMN": col, "PRESENT": col in actual,
                         "STATUS": "PASS" if col in actual else "FAIL"})
    return pd.DataFrame(rows)


def apply_delivery_scope(store_scope: pd.DataFrame, sources: Mapping[str, pd.DataFrame], config: RunConfig) -> pd.DataFrame:
    stores = store_scope.copy()
    stores["DELIVERY_STATUS"] = "DISABLED"
    if not config.delivery_filter_enabled:
        return stores
    day = normalize_token(config.run_day or datetime.now().strftime("%A"))
    combined = {}
    for source in ("south_rulebook", "north_rulebook"):
        rb = sources[source].copy()
        rb["KEY"] = rb["STORE_NAME"].map(normalize_store_name)
        rb["DAY"] = rb["FRESH_ORDER_DAY"].map(normalize_token)
        for row in rb.itertuples():
            if row.DAY:
                combined.setdefault(row.KEY, []).append(row.DAY)
    order = {d: i for i, d in enumerate(("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"), 1)}
    resolved = {k: min(days, key=lambda x: order.get(x, 99)) for k, days in combined.items()}
    explicit = set(config.include.get("branch_code", ()))
    explicit_names = set(config.include.get("store_name", ()))
    explicit_clusters = set(config.include.get("cluster", ()))
    explicit_pocs = set(config.include.get("cluster_poc", ()))
    bypass = (stores["BRANCH_CODE"].isin(explicit) | stores["STORE_NAME_NORMALIZED"].isin(explicit_names)
              | stores["CLUSTER"].isin(explicit_clusters) | stores["CLUSTER_POC"].isin(explicit_pocs))
    scheduled = stores["STORE_NAME_NORMALIZED"].map(resolved)
    missing = scheduled.isna()
    eligible = scheduled.eq(day)
    stores["DELIVERY_STATUS"] = np.select([bypass, missing, eligible], ["EXPLICIT_INCLUDE_BYPASS", "MISSING_RULEBOOK", "SCHEDULE_ELIGIBLE"], default="SCHEDULE_EXCLUDED")
    stores["IN_SCOPE"] &= bypass | eligible
    stores.loc[missing & ~bypass, "FILTER_REASON"] = "STORE_MISSING_DELIVERY_RULE"
    stores.loc[~eligible & ~missing & ~bypass, "FILTER_REASON"] = "STORE_DELIVERY_FILTER_EXCLUDED"
    return stores


def build_dimensions(sources: Mapping[str, pd.DataFrame], spec: CategorySpec = JEANS) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    om = sources["offline_master"].copy()
    mf = sources["metafields"].copy()
    delta = sources["store_category_delta"].copy()
    uni = sources["unicommerce"].copy()
    for df in (om, delta):
        df["BRANCH_CODE"] = df["BRANCH_CODE"].map(normalize_branch)
    om["SKU_GROUP"] = om["SKU_GROUP"].map(normalize_sku)
    mf["SKU_GROUP"] = mf["SKU_GROUP"].map(normalize_sku)
    mf["NORMALIZED_FIT"] = mf["FIT"].map(lambda x: normalize_fit(x, spec))
    fit_by_sku = (mf[mf["CATEGORY"].map(normalize_token).eq(spec.category)]
                  .groupby("SKU_GROUP", as_index=False)
                  .agg(RAW_FIT=("FIT", lambda s: " | ".join(sorted({_text(x) for x in s if _text(x)}))),
                       FIT_FAMILIES=("NORMALIZED_FIT", lambda s: " | ".join(sorted(set(s))))))
    fit_by_sku["NORMALIZED_FIT"] = fit_by_sku["FIT_FAMILIES"].map(lambda x: x if " | " not in x else spec.unmapped_fit_fallback)
    ideal_stores = sources["offline_ideal"][["BRANCH_CODE", "STORE"]].copy()
    ideal_stores["BRANCH_CODE"] = ideal_stores["BRANCH_CODE"].map(normalize_branch)
    target_stores = sources["mtd_target"][["BRANCH"]].copy().rename(columns={"BRANCH": "BRANCH_CODE"})
    target_stores["BRANCH_CODE"] = target_stores["BRANCH_CODE"].map(normalize_branch)
    uc_stores = sources["uc_import"][["STORE_CODE", "STORE_NAME"]].copy().rename(columns={"STORE_CODE": "BRANCH_CODE", "STORE_NAME": "UC_STORE_NAME"})
    uc_stores["BRANCH_CODE"] = uc_stores["BRANCH_CODE"].map(normalize_branch)
    om_stores = om[["BRANCH_CODE", "MARKETPLACE_MAPPED"]].copy().rename(columns={"MARKETPLACE_MAPPED": "OM_STORE_NAME"})
    def first_text(series: pd.Series) -> str:
        values = [_text(x) for x in series if _text(x)]
        return values[0] if values else ""
    om_stores = om_stores.groupby("BRANCH_CODE", as_index=False).agg(
        OM_STORE_NAME=("OM_STORE_NAME", first_text), OM_STORE_NAME_COUNT=("OM_STORE_NAME", lambda s: len({normalize_store_name(x) for x in s if _text(x)})))
    ideal_stores = ideal_stores.groupby("BRANCH_CODE", as_index=False).agg(
        IDEAL_STORE_NAME=("STORE", first_text), IDEAL_STORE_NAME_COUNT=("STORE", lambda s: len({normalize_store_name(x) for x in s if _text(x)})))
    uc_stores = uc_stores.groupby("BRANCH_CODE", as_index=False).agg(UC_STORE_NAME=("UC_STORE_NAME", first_text))
    delta_jeans = delta[delta["CATEGORY"].map(normalize_token).eq(spec.category)].copy()
    attrs = [c for c in ("BRANCH_CODE", "ZONE", "CLUSTER", "CLUSTER_POC", "NORTH_FRESH", "SOUTH_FRESH") if c in delta_jeans]
    delta_store = delta_jeans[attrs].drop_duplicates("BRANCH_CODE", keep="first")
    # Final approved rule: distinct OFFLINE_MASTER branches define the store universe.
    # Other sources are left-joined so incomplete master-defined stores remain visible.
    universe = sorted(branch for branch in set(om_stores["BRANCH_CODE"]) if branch)
    store_dim = (pd.DataFrame({"BRANCH_CODE": universe}).merge(om_stores, on="BRANCH_CODE", how="left")
                 .merge(ideal_stores, on="BRANCH_CODE", how="left").merge(delta_store, on="BRANCH_CODE", how="left")
                 .merge(uc_stores, on="BRANCH_CODE", how="left"))
    store_dim["STORE_NAME"] = store_dim["OM_STORE_NAME"].fillna("")
    store_dim.loc[store_dim["STORE_NAME"].eq(""), "STORE_NAME"] = store_dim["IDEAL_STORE_NAME"].fillna("")
    store_dim.loc[store_dim["STORE_NAME"].eq(""), "STORE_NAME"] = store_dim["UC_STORE_NAME"].fillna("")
    store_dim["HAS_OFFLINE_MASTER"] = store_dim["BRANCH_CODE"].isin(set(om_stores["BRANCH_CODE"]))
    store_dim["HAS_IDEAL"] = store_dim["BRANCH_CODE"].isin(set(ideal_stores["BRANCH_CODE"]))
    store_dim["HAS_STORE_CATEGORY_DELTA"] = store_dim["BRANCH_CODE"].isin(set(delta_store["BRANCH_CODE"]))
    store_dim["HAS_TARGET"] = store_dim["BRANCH_CODE"].isin(set(target_stores["BRANCH_CODE"]))
    store_dim["HAS_UC_MAPPING"] = store_dim["BRANCH_CODE"].isin(set(uc_stores["BRANCH_CODE"]))
    store_dim["STORE_NAME_CONFLICT"] = store_dim["OM_STORE_NAME_COUNT"].fillna(0).gt(1) | store_dim["IDEAL_STORE_NAME_COUNT"].fillna(0).gt(1)
    store_dim["STORE_NAME_NORMALIZED"] = store_dim["STORE_NAME"].map(normalize_store_name)
    for c in ("ZONE", "CLUSTER", "CLUSTER_POC"):
        if c not in store_dim: store_dim[c] = ""
        store_dim[c] = store_dim[c].map(normalize_token)
    store_dim["HARDCODED_EXCLUDED"] = store_dim["BRANCH_CODE"].isin(HARDCODED_STORE_EXCLUSIONS)
    store_dim["HARDCODED_EXCLUSION_REASON"] = np.where(store_dim["HARDCODED_EXCLUDED"], "A+B_OR_CLOSED_STORE", "")
    store_dim = store_dim.drop(columns=["OM_STORE_NAME", "IDEAL_STORE_NAME", "UC_STORE_NAME", "OM_STORE_NAME_COUNT", "IDEAL_STORE_NAME_COUNT"])

    uni["ITEM_SKUCODE"] = uni["ITEM_SKUCODE"].map(normalize_sku)
    uni["FACILITY"] = uni["FACILITY"].map(normalize_sku)
    colour_rows = []
    wh_skus = sources["warehouse_stock"][["SKU_GROUP"]].copy()
    wh_skus["SKU_GROUP"] = wh_skus["SKU_GROUP"].map(normalize_sku)
    # Governed colour source (S2.4b): METAFIELDS_DATA.COLOR, one row per SKU_GROUP with
    # clean colour names. UNICOMMERCE.COLOR -- the only source before this -- holds a
    # numeric colourway index ("01", "02", "1") for 44% of jeans and 60% of trousers item
    # rows, and every one of those normalised to "Others": measured per SKU group, it left
    # 772/1,384 jeans (55.8%) and 1,248/1,797 trousers (69.4%) colourless, so the colour
    # guardrail was steering on a minority of the catalogue. Colour never hard-blocks, so
    # the effect was on candidate ordering and the scorecard, not feasibility -- which is
    # why it read as ordinary over-range noise rather than as missing data.
    #
    # Unicommerce remains the FALLBACK, not dead code: a snapshot frozen before this change
    # has no COLOR column in its metafields frame, and must still load and reproduce its
    # original numbers. That is what keeps the jeans parity baseline meaningful.
    mf_colour: dict[str, str] = {}
    mf_conflicts: set[str] = set()
    mf_src = sources.get("metafields")
    if mf_src is not None and "COLOR" in mf_src.columns:
        mfc = mf_src[["SKU_GROUP", "COLOR"]].copy()
        mfc["SKU_GROUP"] = mfc["SKU_GROUP"].map(normalize_sku)
        mfc["COLOR"] = mfc["COLOR"].map(_text)
        mfc = mfc[mfc["COLOR"].ne("")]
        for sku_group, grp in mfc.groupby("SKU_GROUP", sort=True):
            distinct = sorted(set(grp["COLOR"]))
            # Measured grain is one row per SKU_GROUP, but do not assume it: a SKU_GROUP
            # carrying two different colours is a source defect, and must be reported
            # rather than silently resolved by row order.
            if len(distinct) == 1:
                mf_colour[sku_group] = distinct[0]
            else:
                mf_conflicts.add(sku_group)
    for sku in sorted(set(wh_skus["SKU_GROUP"])):
        metafield_colour = mf_colour.get(sku, "")
        if metafield_colour:
            raw_values = [metafield_colour]
            family, conflict, conflict_code = normalize_colour(metafield_colour, spec), False, ""
        elif sku in mf_conflicts:
            raw_values = []
            family, conflict, conflict_code = "Others", True, "SKU_COLOR_FAMILY_CONFLICT"
        else:
            item_codes = {f"{sku}-{code}" for code in SIZE_CODE.values()}
            raw_values = sorted({_text(x) for x in uni.loc[uni["ITEM_SKUCODE"].isin(item_codes), "COLOR"] if _text(x)})
            families = sorted({normalize_colour(x, spec) for x in raw_values})
            if len(families) == 1:
                family = families[0]
                conflict = len(raw_values) > 1
                conflict_code = "SKU_RAW_COLOUR_INCONSISTENT" if conflict else ""
            elif len(families) > 1:
                family, conflict, conflict_code = "Others", True, "SKU_COLOR_FAMILY_CONFLICT"
            else:
                family, conflict, conflict_code = "Others", True, "SKU_COLOUR_MISSING"
        colour_rows.append({"SKU_GROUP": sku, "RAW_COLOUR": " | ".join(raw_values), "NORMALIZED_COLOUR": family,
                            "COLOUR_CONFLICT": conflict, "COLOUR_ISSUE_CODE": conflict_code})
    colour_by_sku = pd.DataFrame(colour_rows)
    sku_dim = (pd.DataFrame({"SKU_GROUP": sorted(set(om["SKU_GROUP"]) | set(wh_skus["SKU_GROUP"]))})
               .merge(fit_by_sku[["SKU_GROUP", "RAW_FIT", "NORMALIZED_FIT", "FIT_FAMILIES"]], on="SKU_GROUP", how="left")
               .merge(colour_by_sku, on="SKU_GROUP", how="left"))
    sku_dim["NORMALIZED_FIT"] = sku_dim["NORMALIZED_FIT"].fillna(spec.unmapped_fit_fallback)
    sku_dim["NORMALIZED_COLOUR"] = sku_dim["NORMALIZED_COLOUR"].fillna("Others")
    sku_dim["IS_PLUS_SIZE"] = sku_dim["SKU_GROUP"].map(is_plus_size_sku)
    sku_dim["IS_MP"] = sku_dim["SKU_GROUP"].str.startswith("MP")
    # Family keys are added only when the category asks for them. sku_dim is a hashed
    # frame in the jeans parity baseline, so an unconditional column here would move a
    # production hash for data production does not read yet.
    if spec.family_audit_enabled:
        parsed = sku_dim["SKU_GROUP"].map(derive_style_family)
        sku_dim["STYLE_FAMILY"] = parsed.map(lambda t: t[0])
        sku_dim["FAMILY_SEQUENCE"] = parsed.map(lambda t: t[1])
        sku_dim["FAMILY_KEY_PARSED"] = parsed.map(lambda t: t[2])
    # L1_CATEGORY (product tier: luxe / plus / core / Snitch) is attached ONLY when the
    # base_product source is present, for the same reason the family keys are gated: an
    # unconditional column would move a hashed production frame. A snapshot frozen before
    # base_product existed carries no such source and must still reproduce its original
    # numbers -- that is what keeps the jeans parity baseline meaningful. Where the source
    # is absent the column is absent, and asking to filter on it raises in build_scope
    # rather than silently allocating the whole catalogue.
    bp_src = sources.get("base_product")
    if bp_src is not None and len(bp_src) and "L1_CATEGORY" in bp_src.columns:
        bp = bp_src[["SKU_GROUP", "L1_CATEGORY"]].copy()
        bp["SKU_GROUP"] = bp["SKU_GROUP"].map(normalize_sku)
        bp["L1_CATEGORY"] = bp["L1_CATEGORY"].map(lambda v: normalize_token(_text(v)))
        bp = bp[bp["L1_CATEGORY"].ne("")]
        # One row per SKU_GROUP is the measured grain, but do not assume it: a SKU_GROUP
        # carrying two tiers is a source defect and is quarantined to L1_CONFLICT rather
        # than resolved by row order, so a luxe-only run cannot silently include it.
        agg = bp.groupby("SKU_GROUP")["L1_CATEGORY"].agg(lambda s: next(iter(u)) if len(u := set(s)) == 1 else "L1_CONFLICT")
        sku_dim["L1_CATEGORY"] = sku_dim["SKU_GROUP"].map(agg).fillna("L1_UNMAPPED")
    correction_rows = []
    fit_sources = (("METAFIELDS_DATA", sources["metafields"], "FIT", "SKU_GROUP", None),
                   ("WAREHOUSE_STOCK", sources["warehouse_stock"], "FIT", "SKU_GROUP", None),
                   ("OFFLINE_IDEAL", sources["offline_ideal"], "META1", None, "BRANCH_CODE"))
    def _correction_row(source_name, raw_fit, normalized_fit, grp, sku_col, branch_col, outcome):
        return {
            "SOURCE": source_name, "RAW_FIT": _text(raw_fit), "NORMALIZED_FIT": normalized_fit,
            "AFFECTED_ROW_COUNT": len(grp),
            "AFFECTED_SKU_COUNT": grp[sku_col].map(normalize_sku).nunique() if sku_col else 0,
            "AFFECTED_BRANCH_COUNT": grp[branch_col].map(normalize_branch).nunique() if branch_col else 0,
            "SKU_GROUPS": " | ".join(sorted(set(grp[sku_col].map(normalize_sku)))) if sku_col else "",
            "OUTCOME": outcome,
        }

    for source_name, frame, fit_col, sku_col, branch_col in fit_sources:
        check = frame.copy()
        detail = check[fit_col].map(lambda x: normalize_fit_detail(x, spec))
        check["NORMALIZED_FIT"] = detail.map(lambda d: d[0])
        check["FIT_MATCH_KIND"] = detail.map(lambda d: d[1])
        unmapped_rows = check[check["NORMALIZED_FIT"].eq(spec.unmapped_fit_fallback)]
        for raw_fit, grp in unmapped_rows.groupby(fit_col, dropna=False):
            correction_rows.append(_correction_row(source_name, raw_fit, spec.unmapped_fit_fallback,
                                                   grp, sku_col, branch_col,
                                                   "QUARANTINED_FROM_NEED_AND_ALLOCATION"))
        # An inferred (fuzzy) match must never be invisible: it did allocate, under a fit
        # nothing in the source literally said. Emitted after the quarantined rows so the
        # existing row order is untouched, and empty for any category with no fuzzy
        # vocabulary -- which is jeans, so its frame is unchanged row for row.
        fuzzy_rows = check[check["FIT_MATCH_KIND"].str.startswith("FUZZY:", na=False)]
        for (raw_fit, match_kind), grp in fuzzy_rows.groupby([fit_col, "FIT_MATCH_KIND"], dropna=False):
            correction_rows.append(_correction_row(source_name, raw_fit, grp["NORMALIZED_FIT"].iloc[0],
                                                   grp, sku_col, branch_col,
                                                   f"INFERRED_BY_FUZZY_MATCH:{match_kind}"))
    conflicts = sku_dim[sku_dim["NORMALIZED_FIT"].eq(spec.unmapped_fit_fallback) & sku_dim["FIT_FAMILIES"].fillna("").str.contains(r" \| ")]
    for row in conflicts.to_dict("records"):
        correction_rows.append({"SOURCE": "SKU_DIM_CONFLICT", "RAW_FIT": row.get("RAW_FIT", ""), "NORMALIZED_FIT": spec.unmapped_fit_fallback,
                                "AFFECTED_ROW_COUNT": 1, "AFFECTED_SKU_COUNT": 1, "AFFECTED_BRANCH_COUNT": 0,
                                "SKU_GROUPS": row["SKU_GROUP"], "OUTCOME": "QUARANTINED_FROM_NEED_AND_ALLOCATION"})
    unmapped = pd.DataFrame(correction_rows, columns=["SOURCE", "RAW_FIT", "NORMALIZED_FIT", "AFFECTED_ROW_COUNT",
                                                            "AFFECTED_SKU_COUNT", "AFFECTED_BRANCH_COUNT", "SKU_GROUPS", "OUTCOME"])
    wh_rows = []
    for wh, facilities in WAREHOUSE_FACILITIES.items():
        for priority, facility in enumerate(facilities, 1):
            wh_rows.append({"WAREHOUSE_LOCATION": wh, "FACILITY": facility, "FACILITY_PRIORITY": priority})
    return store_dim, sku_dim, pd.DataFrame(wh_rows), unmapped


def build_governed_rules(spec: CategorySpec = JEANS) -> pd.DataFrame:
    rows = []
    active_fit_values = spec.active_fit_values
    for priority, (fit, patterns) in enumerate(spec.fit_patterns, 1):
        for pattern in patterns:
            rows.append({"RULE_VERSION":spec.rule_version,"RULE_TYPE":"FIT_ALIAS","RULE_KEY":fit,"RULE_VALUE":pattern,
                         "PRIORITY":priority,"ACTIVE_FLAG":True})
        rows.append({"RULE_VERSION":spec.rule_version,"RULE_TYPE":"FIT_ALLOCATION_STATUS","RULE_KEY":fit,
                     "RULE_VALUE":"ACTIVE" if fit in active_fit_values else "BUSINESS_HOLD",
                     "PRIORITY":priority,"ACTIVE_FLAG":fit in active_fit_values})
    for colour, rule in spec.colour_rules.items():
        rows.append({"RULE_VERSION":spec.rule_version,"RULE_TYPE":"COLOUR_TARGET","RULE_KEY":colour,
                     "RULE_VALUE":json.dumps(rule,sort_keys=True),"PRIORITY":0,"ACTIVE_FLAG":True})
        for alias in sorted(spec.colour_aliases[colour]):
            rows.append({"RULE_VERSION":spec.rule_version,"RULE_TYPE":"COLOUR_ALIAS","RULE_KEY":colour,
                         "RULE_VALUE":alias,"PRIORITY":0,"ACTIVE_FLAG":True})
    for branch in HARDCODED_STORE_EXCLUSIONS:
        rows.append({"RULE_VERSION":RULE_VERSION,"RULE_TYPE":"STORE_EXCLUSION","RULE_KEY":branch,
                     "RULE_VALUE":"A+B_OR_CLOSED_STORE","PRIORITY":0,"ACTIVE_FLAG":True})
    for warehouse, facilities in WAREHOUSE_FACILITIES.items():
        for priority, facility in enumerate(facilities, 1):
            rows.append({"RULE_VERSION":RULE_VERSION,"RULE_TYPE":"WAREHOUSE_FACILITY","RULE_KEY":warehouse,
                         "RULE_VALUE":facility,"PRIORITY":priority,"ACTIVE_FLAG":True})
    # spec.status_rank, not the global: jeans passes the same object so these rows are
    # byte-identical, while trousers declares its extra STORE REPEAT COMPLETION rank here
    # rather than only in the loop. governed_rules is the category's published rule set.
    for status, priority in spec.status_rank.items():
        rows.append({"RULE_VERSION":RULE_VERSION,"RULE_TYPE":"ALLOCATION_STATUS","RULE_KEY":status,
                     "RULE_VALUE":"ELIGIBLE","PRIORITY":priority,"ACTIVE_FLAG":True})
    for original, effective in DEPTH_FALLBACK.items():
        rows.append({"RULE_VERSION":RULE_VERSION,"RULE_TYPE":"DEPTH_FALLBACK","RULE_KEY":str(original),
                     "RULE_VALUE":str(effective),"PRIORITY":0,"ACTIVE_FLAG":True})
    return pd.DataFrame(rows)


def validate_config(config: RunConfig, spec: CategorySpec = JEANS) -> pd.DataFrame:
    cfg = config.normalized()
    rows = []
    allowed_dims = {"branch_code", "store_name", "cluster", "cluster_poc", "fit", "sku_group", "warehouse", "facility", "l1_category"}
    for side_name, raw_side in (("include", config.include), ("exclude", config.exclude)):
        for dim in set(raw_side) - allowed_dims:
            rows.append({"CHECK": f"{side_name}.unknown_dimension.{dim}", "STATUS": "FAIL", "DETAIL": "unrecognized selector dimension"})
    # Emitted dataset VALUE. For jeans this f-string reproduces "category.JEANS" and the
    # identical detail text byte for byte; this check -- not get_category_spec -- stays the
    # mechanism that rejects an unrecognised category.
    rows.append({"CHECK": f"category.{spec.category}", "STATUS": "PASS" if cfg.category == spec.category else "FAIL",
                 "DETAIL": f"normal-{spec.key} engine accepts {spec.category} only"})
    rows.append({"CHECK": "priority_method", "STATUS": "PASS" if cfg.priority_method in ("MTD_TARGET", "TOTAL_NEED", "FIT_NEED") else "FAIL",
                 "DETAIL": "priority_method must be MTD_TARGET, TOTAL_NEED or FIT_NEED"})
    if cfg.delivery_filter_enabled and cfg.run_day not in (None, "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"):
        rows.append({"CHECK": "delivery.run_day", "STATUS": "FAIL", "DETAIL": "run_day must be a weekday name"})
    valid_values = {
        "warehouse": set(WAREHOUSE_FACILITIES),
        "facility": {f for fs in WAREHOUSE_FACILITIES.values() for f in fs},
        "fit": set(spec.fit_values),
    }
    for side_name, side in (("include", cfg.include), ("exclude", cfg.exclude)):
        for dim, allowed in valid_values.items():
            for value in side.get(dim, ()):
                rows.append({"CHECK": f"{side_name}.{dim}.{value}", "STATUS": "PASS" if value in allowed else "FAIL",
                             "DETAIL": "recognized" if value in allowed else "unrecognized configured value"})
    explicit_south = "SOUTH" in cfg.include.get("warehouse", ())
    south_facilities = set(WAREHOUSE_FACILITIES["SOUTH"])
    included_facilities = set(cfg.include.get("facility", ()))
    if explicit_south:
        ok = bool(included_facilities & south_facilities)
        rows.append({"CHECK": "explicit_south_requires_facility", "STATUS": "PASS" if ok else "FAIL",
                     "DETAIL": "At least one SOUTH facility must be explicitly included."})
    return pd.DataFrame(rows, columns=["CHECK", "STATUS", "DETAIL"])


def validate_selector_matches(config: RunConfig, store_dim: pd.DataFrame, sku_dim: pd.DataFrame,
                              warehouse_dim: pd.DataFrame, spec: CategorySpec = JEANS) -> pd.DataFrame:
    cfg = config.normalized()
    domains = {
        "branch_code": set(store_dim["BRANCH_CODE"]), "store_name": set(store_dim["STORE_NAME_NORMALIZED"]),
        "cluster": set(store_dim["CLUSTER"]), "cluster_poc": set(store_dim["CLUSTER_POC"]),
        "fit": set(spec.fit_values), "sku_group": set(sku_dim["SKU_GROUP"]),
        "warehouse": set(warehouse_dim["WAREHOUSE_LOCATION"]), "facility": set(warehouse_dim["FACILITY"]),
    }
    # Tier values come from the data, not a fixed list, so a typo ("LUX") is caught the
    # same way an unknown branch code is -- by not matching the domain. Only offered when
    # the column exists; without it build_scope has already raised.
    if "L1_CATEGORY" in sku_dim.columns:
        domains["l1_category"] = set(sku_dim["L1_CATEGORY"])
    rows = []
    for side_name, side in (("include", cfg.include), ("exclude", cfg.exclude)):
        for dimension, values in side.items():
            for value in values:
                matched = value in domains[dimension]
                rows.append({"CHECK": f"{side_name}.{dimension}.{value}.matched", "STATUS": "PASS" if matched else "FAIL",
                             "DETAIL": "selector matched canonical dimension" if matched else "selector matched no canonical value"})
    return pd.DataFrame(rows, columns=["CHECK", "STATUS", "DETAIL"])


def validate_source_quality(sources: Mapping[str, pd.DataFrame], store_dim: pd.DataFrame,
                            sku_dim: pd.DataFrame, spec: CategorySpec = JEANS) -> pd.DataFrame:
    rows=[]
    master=sources["offline_master"].copy()
    master_branches=master["BRANCH_CODE"].map(normalize_branch)
    in_category=master["NEW_CATEGORY"].map(normalize_token).eq(spec.category)
    blank_branches=int(master_branches.eq("").sum())
    blank_in_category=int((master_branches.eq("") & in_category).sum())
    # CHECK and DETAIL are emitted dataset values; for jeans these f-strings reproduce
    # "OFFLINE_MASTER_JEANS_BRANCH_KEYS_NONBLANK" and "blank_jeans=..;blank_non_jeans=.." exactly.
    token=spec.category.lower()
    rows.append({"CHECK":f"OFFLINE_MASTER_{spec.category}_BRANCH_KEYS_NONBLANK","STATUS":"PASS" if blank_in_category==0 else "FAIL",
                 "DETAIL":f"blank_{token}={blank_in_category};blank_non_{token}={blank_branches-blank_in_category}"})
    raw_warehouses=set(sources["warehouse_stock"]["WAREHOUSE_LOCATION"].map(normalize_token))
    unknown=sorted(raw_warehouses-set(WAREHOUSE_FACILITIES))
    rows.append({"CHECK":"ALL_WAREHOUSE_VALUES_MAPPED","STATUS":"PASS" if not unknown else "FAIL","DETAIL":"|".join(unknown)})
    ideal=sources["offline_ideal"].copy()
    mix_bad=0
    for col in ("CAT_MIX","META_MIX"):
        values=pd.to_numeric(ideal[col],errors="coerce")
        mix_bad += int((values.isna()|values.lt(0)|values.gt(1)).sum())
    rows.append({"CHECK":"IDEAL_MIX_VALUES_BOUNDED","STATUS":"PASS" if mix_bad==0 else "FAIL","DETAIL":str(mix_bad)})
    store_conflicts=int(store_dim["STORE_NAME_CONFLICT"].sum())
    rows.append({"CHECK":"STORE_ATTRIBUTE_CONFLICTS_FLAGGED","STATUS":"PASS" if store_conflicts==0 else "WARN","DETAIL":str(store_conflicts)})
    fit_conflicts=int(sku_dim["FIT_FAMILIES"].fillna("").str.contains(r" \| ").sum())
    colour_conflicts=int(sku_dim["COLOUR_CONFLICT"].fillna(False).sum())
    rows.append({"CHECK":"SKU_FIT_AND_COLOUR_CONFLICTS_FLAGGED","STATUS":"PASS" if fit_conflicts+colour_conflicts==0 else "WARN",
                 "DETAIL":f"fit={fit_conflicts};colour={colour_conflicts}"})
    return pd.DataFrame(rows,columns=["CHECK","STATUS","DETAIL"])


def apply_scopes(store_dim: pd.DataFrame, sku_dim: pd.DataFrame, warehouse_dim: pd.DataFrame,
                 config: RunConfig, spec: CategorySpec = JEANS) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    cfg = config.normalized()
    active_fit_values, inactive_fits = spec.active_fit_values, spec.inactive_fits
    stores = store_dim.copy()
    includes = cfg.include
    selectors = []
    if includes.get("branch_code"): selectors.append(stores["BRANCH_CODE"].isin(includes["branch_code"]))
    if includes.get("store_name"): selectors.append(stores["STORE_NAME_NORMALIZED"].isin(includes["store_name"]))
    if includes.get("cluster"): selectors.append(stores["CLUSTER"].isin(includes["cluster"]))
    if includes.get("cluster_poc"): selectors.append(stores["CLUSTER_POC"].isin(includes["cluster_poc"]))
    included = pd.Series(True, index=stores.index) if not selectors else pd.concat(selectors, axis=1).any(axis=1)
    excluded = stores["HARDCODED_EXCLUDED"].copy()
    ex = cfg.exclude
    excluded |= stores["BRANCH_CODE"].isin(ex.get("branch_code", ()))
    excluded |= stores["STORE_NAME_NORMALIZED"].isin(ex.get("store_name", ()))
    excluded |= stores["CLUSTER"].isin(ex.get("cluster", ()))
    excluded |= stores["CLUSTER_POC"].isin(ex.get("cluster_poc", ()))
    stores["IN_SCOPE"] = included & ~excluded
    stores["FILTER_REASON"] = np.select(
        [stores["HARDCODED_EXCLUDED"], excluded, ~included],
        ["STORE_HARDCODED_EXCLUSION", "STORE_USER_EXCLUSION", "STORE_NOT_INCLUDED"], default="IN_SCOPE")

    skus = sku_dim.copy()
    sku_include = set(includes.get("sku_group", ()))
    sku_exclude = set(ex.get("sku_group", ()))
    fit_include = set(includes.get("fit", ()))
    fit_exclude = set(ex.get("fit", ()))
    # Empty tuple must not become str.startswith(()) -- that returns False for every row,
    # which would read as "nothing excluded" only by accident. Compute it explicitly.
    prefix_excluded = (skus["SKU_GROUP"].str.startswith(tuple(spec.excluded_sku_prefixes))
                       if spec.excluded_sku_prefixes else pd.Series(False, index=skus.index))
    # MP / FK: on the cleaned code, so a stray space or lower case cannot let one through.
    always_excluded = (skus["SKU_GROUP"].astype(str).str.strip().str.upper()
                       .str.startswith(ALWAYS_EXCLUDED_SKU_PREFIXES))
    skus["IN_SCOPE"] = ((~skus["IS_PLUS_SIZE"]) & (~skus["IS_MP"]) & (~prefix_excluded) & (~always_excluded)
                        & skus["NORMALIZED_FIT"].isin(active_fit_values))
    if sku_include: skus["IN_SCOPE"] &= skus["SKU_GROUP"].isin(sku_include)
    skus["IN_SCOPE"] &= ~skus["SKU_GROUP"].isin(sku_exclude)
    # Product tier (L1_CATEGORY): this is what a "luxe trousers only" run uses. It
    # filters the CATALOGUE at the start, so only those SKUs ever become candidates.
    #
    # NEED IS NOT FILTERED WITH IT, and that is not an oversight: need is computed from
    # the ideal table x base stock at store-fit grain and has no SKU dimension. A
    # tier-filtered run therefore carries the category's whole need and reports most of
    # it unfilled as WINDOW_SIZE_STOCK_SHORTAGE. Read the ALLOCATED side of such a run;
    # fill% and the unfilled reasons are not meaningful for it.
    l1_include = set(includes.get("l1_category", ()))
    l1_exclude = set(ex.get("l1_category", ()))
    if (l1_include or l1_exclude) and "L1_CATEGORY" not in skus.columns:
        # Refuse rather than ignore. Silently dropping a tier filter would allocate the
        # entire catalogue when the operator asked for one tier -- the worst failure mode
        # available here, and invisible in every output.
        raise ValueError(
            "include/exclude l1_category was requested but sku_dim has no L1_CATEGORY column. "
            "The snapshot predates the base_product source; re-extract before filtering on tier.")
    if l1_include: skus["IN_SCOPE"] &= skus["L1_CATEGORY"].isin(l1_include)
    if l1_exclude: skus["IN_SCOPE"] &= ~skus["L1_CATEGORY"].isin(l1_exclude)
    if fit_include: skus["IN_SCOPE"] &= skus["NORMALIZED_FIT"].isin(fit_include)
    skus["IN_SCOPE"] &= ~skus["NORMALIZED_FIT"].isin(fit_exclude) & skus["NORMALIZED_FIT"].ne(spec.unmapped_fit_fallback)
    l1_filtered = (((~skus["L1_CATEGORY"].isin(l1_include)) if l1_include else pd.Series(False, index=skus.index))
                   | (skus["L1_CATEGORY"].isin(l1_exclude) if l1_exclude else pd.Series(False, index=skus.index))
                   ) if "L1_CATEGORY" in skus.columns else pd.Series(False, index=skus.index)
    skus["FILTER_REASON"] = np.select(
        [skus["IS_PLUS_SIZE"], skus["IS_MP"] | always_excluded, prefix_excluded, skus["NORMALIZED_FIT"].eq(spec.unmapped_fit_fallback), skus["NORMALIZED_FIT"].isin(inactive_fits), skus["SKU_GROUP"].isin(sku_exclude), skus["NORMALIZED_FIT"].isin(fit_exclude), l1_filtered],
        ["SKU_PLUS_SIZE_EXCLUDED", "SKU_MP_PREFIX_EXCLUDED", "SKU_PREFIX_BUSINESS_HOLD", "FIT_UNMAPPED_QUARANTINED", "FIT_BUSINESS_HOLD", "SKU_USER_EXCLUSION", "FIT_USER_EXCLUSION", "SKU_L1_CATEGORY_FILTER"], default="IN_SCOPE")

    wh = warehouse_dim.copy()
    wh_inc, fac_inc = set(includes.get("warehouse", ())), set(includes.get("facility", ()))
    wh_exc, fac_exc = set(ex.get("warehouse", ())), set(ex.get("facility", ()))
    wh["IN_SCOPE"] = True
    if wh_inc: wh["IN_SCOPE"] &= wh["WAREHOUSE_LOCATION"].isin(wh_inc)
    if fac_inc: wh["IN_SCOPE"] &= wh["FACILITY"].isin(fac_inc)
    wh["IN_SCOPE"] &= ~wh["WAREHOUSE_LOCATION"].isin(wh_exc) & ~wh["FACILITY"].isin(fac_exc)
    wh["FILTER_REASON"] = np.where(wh["IN_SCOPE"], "IN_SCOPE", "WAREHOUSE_OR_FACILITY_EXCLUDED")
    fit_rows = pd.DataFrame({"VALUE": list(spec.fit_values) + [spec.unmapped_fit_fallback]})
    fit_rows["IN_SCOPE"] = fit_rows["VALUE"].isin(active_fit_values)
    if fit_include: fit_rows["IN_SCOPE"] &= fit_rows["VALUE"].isin(fit_include)
    fit_rows["IN_SCOPE"] &= ~fit_rows["VALUE"].isin(fit_exclude)
    fit_rows["FILTER_REASON"] = np.select(
        [fit_rows["VALUE"].eq(spec.unmapped_fit_fallback), fit_rows["VALUE"].isin(inactive_fits), fit_rows["VALUE"].isin(fit_exclude), ~fit_rows["IN_SCOPE"]],
        ["FIT_UNMAPPED_QUARANTINED", "FIT_BUSINESS_HOLD", "FIT_USER_EXCLUSION", "FIT_NOT_INCLUDED"], default="IN_SCOPE")
    fit_rows["DIMENSION"] = "FIT"
    wh_rows = wh.groupby("WAREHOUSE_LOCATION", as_index=False).agg(IN_SCOPE=("IN_SCOPE","any"))
    wh_rows["FILTER_REASON"] = np.where(wh_rows["IN_SCOPE"],"IN_SCOPE","WAREHOUSE_EXCLUDED_OR_NO_INCLUDED_FACILITY")
    wh_rows = wh_rows.rename(columns={"WAREHOUSE_LOCATION":"VALUE"}); wh_rows["DIMENSION"]="WAREHOUSE"
    filter_audit = pd.concat([
        stores.assign(DIMENSION="STORE", VALUE=stores["BRANCH_CODE"])[["DIMENSION", "VALUE", "IN_SCOPE", "FILTER_REASON"]],
        fit_rows[["DIMENSION", "VALUE", "IN_SCOPE", "FILTER_REASON"]],
        skus.assign(DIMENSION="SKU_GROUP", VALUE=skus["SKU_GROUP"])[["DIMENSION", "VALUE", "IN_SCOPE", "FILTER_REASON"]],
        wh_rows[["DIMENSION", "VALUE", "IN_SCOPE", "FILTER_REASON"]],
        wh.assign(DIMENSION="FACILITY", VALUE=wh["FACILITY"])[["DIMENSION", "VALUE", "IN_SCOPE", "FILTER_REASON"]],
    ], ignore_index=True)
    return stores, skus, wh, filter_audit


def _prepare_master(master: pd.DataFrame, sku_dim: pd.DataFrame, spec: CategorySpec = JEANS) -> pd.DataFrame:
    om = master.copy()
    om["BRANCH_CODE"] = om["BRANCH_CODE"].map(normalize_branch)
    om["SKU_GROUP"] = om["SKU_GROUP"].map(normalize_sku)
    om = om[om["NEW_CATEGORY"].map(normalize_token).eq(spec.category)].merge(
        sku_dim[["SKU_GROUP", "NORMALIZED_FIT", "IS_PLUS_SIZE", "IS_MP"]], on="SKU_GROUP", how="left")
    for s in SIZE_ORDER:
        for prefix in ("", "JIT_"):
            col = f"{prefix}{'2XL' if prefix and s == 'XXL' else s}_UNITS"
            if col not in om: om[col] = 0
            om[col] = pd.to_numeric(om[col], errors="coerce").fillna(0)
    om["IS_PLUS_SIZE"] = om["IS_PLUS_SIZE"].fillna(om["SKU_GROUP"].map(is_plus_size_sku))
    om["IS_MP"] = om["IS_MP"].fillna(om["SKU_GROUP"].str.startswith("MP"))
    om["IS_FULL_OPTION"] = om.apply(_bool_full_option, axis=1)
    om["FULL_OPTION_UNITS"] = 0.0
    for s in SIZE_ORDER:
        om["FULL_OPTION_UNITS"] += om[f"{s}_UNITS"] + om[f"JIT_{'2XL' if s == 'XXL' else s}_UNITS"]
    om.loc[~om["IS_FULL_OPTION"], "FULL_OPTION_UNITS"] = 0
    return om


def build_store_sku_inventory(prepared_master: pd.DataFrame, run_id: str, spec: CategorySpec = JEANS) -> pd.DataFrame:
    """Return the governed branch × SKU × size inventory eligibility snapshot."""
    rows = []
    for row in prepared_master.to_dict("records"):
        physical_by_size={s:max(float(pd.to_numeric(row.get(f"{s}_UNITS",0),errors="coerce")) if pd.notna(pd.to_numeric(row.get(f"{s}_UNITS",0),errors="coerce")) else 0,0) for s in SIZE_ORDER}
        jit_by_size={s:max(float(pd.to_numeric(row.get(f"JIT_{'2XL' if s=='XXL' else s}_UNITS",0),errors="coerce")) if pd.notna(pd.to_numeric(row.get(f"JIT_{'2XL' if s=='XXL' else s}_UNITS",0),errors="coerce")) else 0,0) for s in SIZE_ORDER}
        physical_full=sum(physical_by_size[s]>0 for s in CORE_SIZES)>=3 and sum(physical_by_size[s]>0 for s in SIZE_ORDER)>=4
        physical_total=sum(physical_by_size.values()); jit_total=sum(jit_by_size.values())
        combined_full=bool(row.get("IS_FULL_OPTION",False))
        classification=("PHYSICAL_FULL_SIZE" if physical_full else
                        "JIT_FRESH_FULL_SIZE" if physical_total==0 and jit_total>0 and combined_full else
                        "JIT_REPLENISHMENT" if physical_total>0 and jit_total>0 and combined_full else
                        "PHYSICAL_CUT_SIZE" if physical_total>0 else "NO_SELLABLE_STOCK")
        for size in SIZE_ORDER:
            jit_col = f"JIT_{'2XL' if size == 'XXL' else size}_UNITS"
            physical_raw = pd.to_numeric(row.get(f"{size}_UNITS", 0), errors="coerce")
            jit_raw = pd.to_numeric(row.get(jit_col, 0), errors="coerce")
            physical = int(max(float(physical_raw) if pd.notna(physical_raw) else 0, 0))
            jit = int(max(float(jit_raw) if pd.notna(jit_raw) else 0, 0))
            rows.append({
                "RUN_ID": run_id, "BRANCH_CODE": row["BRANCH_CODE"], "SKU_GROUP": row["SKU_GROUP"],
                "NORMALIZED_FIT": row.get("NORMALIZED_FIT", "OTHERS"), "RAW_COLOUR": row.get("COLOR", ""),
                "NORMALIZED_COLOUR": normalize_colour(row.get("COLOR"), spec), "SIZE": size,
                "PHYSICAL_UNITS": physical, "JIT_UNITS": jit, "SELLABLE_UNITS": physical + jit,
                "IS_FULL_OPTION": bool(row.get("IS_FULL_OPTION", False)),
                "PHYSICAL_FULL_OPTION":physical_full,"PHYSICAL_CUT_SIZE":physical_total>0 and not physical_full,
                "JIT_FRESH_FULL_OPTION":physical_total==0 and jit_total>0 and combined_full,
                "JIT_REPLENISHMENT":physical_total>0 and jit_total>0 and combined_full,
                "INVENTORY_CLASSIFICATION":classification,
                "FULL_OPTION_INCLUDED_UNITS": physical + jit if bool(row.get("IS_FULL_OPTION", False)) else 0,
                "IS_PLUS_SIZE": bool(row.get("IS_PLUS_SIZE", False)),
            })
    return pd.DataFrame(rows)


def build_store_totals(master: pd.DataFrame) -> pd.DataFrame:
    """Per-branch store totals with long-tail categories removed.

    These are the denominators of the two category-level share terms in the need formula
    (OPP_SALES_MIX_CAT, CAT_FULL_SIZE_INV_MIX). Deliberately computed on the *raw* master,
    before _prepare_master's JEANS filter, because a store total has to span every category
    the store actually carries -- minus long tail, which the category mix does not plan
    against (see LONGTAIL_CATEGORIES).

    No plus-size or marketplace exclusion is applied here, by standing rule: a store-level
    denominator is a genuine store total and must include everything the store holds. Only
    the numerators of these ratios are SKU-guarded. This mirrors the dashboard's STORE_TOTALS
    CTE exactly, so the engine and the dashboard produce the same category-level shares.
    """
    om = master.copy()
    om["BRANCH_CODE"] = om["BRANCH_CODE"].map(normalize_branch)
    om = om[~om["NEW_CATEGORY"].map(normalize_token).isin(LONGTAIL_CATEGORIES)].copy()
    for c in ("INVENTORY", "JIT_QTY") + tuple(col for _, col in SALES_WINDOW_COLUMNS):
        if c not in om: om[c] = 0
        om[c] = pd.to_numeric(om[c], errors="coerce").fillna(0)
    om["STORE_TOTAL_INV_EX_LONGTAIL"] = om["INVENTORY"] + om["JIT_QTY"]
    agg = {"STORE_TOTAL_INV_EX_LONGTAIL": ("STORE_TOTAL_INV_EX_LONGTAIL", "sum")}
    for label, col in SALES_WINDOW_COLUMNS:
        agg[f"STORE_TOTAL_SALES_{label}_EX_LONGTAIL"] = (col, "sum")
    return om.groupby("BRANCH_CODE", as_index=False).agg(**agg)


def build_store_totals_audit(master: pd.DataFrame) -> pd.DataFrame:
    """Per-branch proof that the long-tail exclusion partitions the store total exactly.

    Emitted as its own output so the LONGTAIL_EXCLUDED_FROM_STORE_TOTALS gate -- and anyone
    reading the run's files afterwards -- can see what was removed and confirm that
    kept + removed reconciles back to the untouched store total, branch by branch.
    """
    om = master.copy()
    om["BRANCH_CODE"] = om["BRANCH_CODE"].map(normalize_branch)
    om["IS_LONGTAIL"] = om["NEW_CATEGORY"].map(normalize_token).isin(LONGTAIL_CATEGORIES)
    for c in ("INVENTORY", "JIT_QTY") + tuple(col for _, col in SALES_WINDOW_COLUMNS):
        if c not in om: om[c] = 0
        om[c] = pd.to_numeric(om[c], errors="coerce").fillna(0)
    om["INV"] = om["INVENTORY"] + om["JIT_QTY"]
    measures = [("INV", "INV")] + [(f"SALES_{label}", col) for label, col in SALES_WINDOW_COLUMNS]
    rows = []
    for branch, grp in om.groupby("BRANCH_CODE"):
        tail = grp[grp["IS_LONGTAIL"]]
        row = {"BRANCH_CODE": branch, "LONGTAIL_ROWS": int(len(tail))}
        for name, col in measures:
            row[f"STORE_TOTAL_{name}_ALL"] = float(grp[col].sum())
            row[f"LONGTAIL_{name}"] = float(tail[col].sum())
            row[f"STORE_TOTAL_{name}_EX_LONGTAIL"] = float(grp.loc[~grp["IS_LONGTAIL"], col].sum())
        rows.append(row)
    return pd.DataFrame(rows)


def calculate_need_v2(sources: Mapping[str, pd.DataFrame], sku_dim: pd.DataFrame, spec: CategorySpec = JEANS) -> tuple[pd.DataFrame, pd.DataFrame]:
    prepared = _prepare_master(sources["offline_master"], sku_dim, spec)
    # Two populations, both plus-size- and marketplace-free (those SKUs are excluded from
    # every numerator computed below):
    #   om_cat -- the category total. Drops business-held fits (BARREL) but KEEPS the OTHERS
    #             unmapped-fit bucket, so the category total is the true total of what the
    #             store holds in this category. Mirrors the dashboard's CATEGORY_FIT_TOTALS.
    #   om     -- the need rows. Active fits only; OTHERS never earns an allocation.
    guarded = prepared[(~prepared["IS_PLUS_SIZE"]) & (~prepared["IS_MP"])]
    om_cat = guarded[~guarded["NORMALIZED_FIT"].isin(spec.inactive_fits)].copy()
    om = guarded[guarded["NORMALIZED_FIT"].isin(spec.active_fit_values)].copy()
    ideal = sources["offline_ideal"].copy()
    ideal["BRANCH_CODE"] = ideal["BRANCH_CODE"].map(normalize_branch)
    ideal["NORMALIZED_FIT"] = ideal["META1"].map(lambda x: normalize_fit(x, spec))
    for c in ("CAT_MIX", "META_MIX", "DEPTH"):
        ideal[c] = pd.to_numeric(ideal[c], errors="coerce")
    metric_rows = []
    sales_cols = tuple(col for _, col in SALES_WINDOW_COLUMNS)
    for frame in (om, om_cat):
        for c in sales_cols:
            if c not in frame: frame[c] = 0
            frame[c] = pd.to_numeric(frame[c], errors="coerce").fillna(0)
    # Category totals: numerator of the category-level mixes, denominator of the fit-level ones.
    cat_sales = om_cat.groupby("BRANCH_CODE")[list(sales_cols)].sum()
    denom_full = om_cat.groupby("BRANCH_CODE")["FULL_OPTION_UNITS"].sum()
    for (branch, fit), grp in om.groupby(["BRANCH_CODE", "NORMALIZED_FIT"], dropna=False):
        row = {"BRANCH_CODE": branch, "NORMALIZED_FIT": fit,
               "FULL_OPTION_NUMERATOR_UNITS": grp["FULL_OPTION_UNITS"].sum(),
               "FULL_OPTION_DENOMINATOR_UNITS": denom_full.get(branch, 0)}
        row["FULL_OPTION_INV_MIX"] = row["FULL_OPTION_NUMERATOR_UNITS"] / row["FULL_OPTION_DENOMINATOR_UNITS"] if row["FULL_OPTION_DENOMINATOR_UNITS"] else 0
        for c, label in zip(sales_cols, (lbl for lbl, _ in SALES_WINDOW_COLUMNS)):
            total = cat_sales.loc[branch, c] if branch in cat_sales.index else 0
            row[f"SALES_MIX_{label}"] = grp[c].sum() / total if total else 0
        row["OPP_SALES_MIX"] = sum(row[f"SALES_MIX_{label}"] * OPP_SALES_WEIGHTS[label] for label, _ in SALES_WINDOW_COLUMNS)
        metric_rows.append(row)
    metrics = pd.DataFrame(metric_rows)

    # Category-level shares of the store: how much of this store the category actually is,
    # realised, as opposed to the planned CAT_MIX from the ideal table. CAT_FULL_SIZE_INV_MIX
    # deliberately puts full-size category units over the store's *total current* inventory --
    # a mixed basis, mirroring the dashboard so Delta there reconciles against the Full Size
    # Inv % shown beside it (see server_build.py's CAT_FULL_SIZE_INV_MIX comment).
    store_totals = build_store_totals(sources["offline_master"])
    cat_totals = cat_sales.reset_index().rename(
        columns={col: f"CAT_SALES_{label}" for label, col in SALES_WINDOW_COLUMNS})
    cat_totals = cat_totals.merge(
        denom_full.reset_index().rename(columns={"FULL_OPTION_UNITS": "CAT_FULL_SIZE_INV"}),
        on="BRANCH_CODE", how="outer")
    cat_totals = cat_totals.merge(store_totals, on="BRANCH_CODE", how="left")
    for c in cat_totals.columns:
        if c != "BRANCH_CODE": cat_totals[c] = pd.to_numeric(cat_totals[c], errors="coerce").fillna(0)
    cat_totals["OPP_SALES_MIX_CAT"] = sum(
        OPP_SALES_WEIGHTS[label] * _safe_ratio(cat_totals[f"CAT_SALES_{label}"], cat_totals[f"STORE_TOTAL_SALES_{label}_EX_LONGTAIL"])
        for label, _ in SALES_WINDOW_COLUMNS)
    cat_totals["CAT_FULL_SIZE_INV_MIX"] = _safe_ratio(cat_totals["CAT_FULL_SIZE_INV"], cat_totals["STORE_TOTAL_INV_EX_LONGTAIL"])

    need = ideal.merge(metrics, on=["BRANCH_CODE", "NORMALIZED_FIT"], how="left")
    need = need.merge(cat_totals, on="BRANCH_CODE", how="left")
    base = om.groupby("BRANCH_CODE", as_index=False)["BASE_STOCK"].max() if "BASE_STOCK" in om else pd.DataFrame(columns=["BRANCH_CODE", "BASE_STOCK"])
    need = need.merge(base, on="BRANCH_CODE", how="left")
    num_cols = (["FULL_OPTION_NUMERATOR_UNITS", "FULL_OPTION_DENOMINATOR_UNITS", "FULL_OPTION_INV_MIX",
                 "OPP_SALES_MIX", "BASE_STOCK", "OPP_SALES_MIX_CAT", "CAT_FULL_SIZE_INV_MIX",
                 "CAT_FULL_SIZE_INV", "STORE_TOTAL_INV_EX_LONGTAIL"]
                + [f"SALES_MIX_{label}" for label, _ in SALES_WINDOW_COLUMNS]
                + [f"CAT_SALES_{label}" for label, _ in SALES_WINDOW_COLUMNS]
                + [f"STORE_TOTAL_SALES_{label}_EX_LONGTAIL" for label, _ in SALES_WINDOW_COLUMNS])
    for c in num_cols: need[c] = pd.to_numeric(need.get(c, 0), errors="coerce").fillna(0)
    # TARGET_MIX is expressed as a share of the WHOLE STORE, not of the category: each of the
    # three terms carries its own category share, so CAT_MIX is no longer an outer multiplier.
    # The planned side uses the ideal table's CAT_MIX; the realised sides use the store's own
    # realised category shares. Consequence, deliberate: need is now sensitive to the gap
    # between planned and realised category share, which the old outer CAT_MIX cancelled out.
    need["META_TARGET_MIX"] = need["META_MIX"] * need["CAT_MIX"]
    need["OPP_TARGET_MIX"] = need["OPP_SALES_MIX"] * need["OPP_SALES_MIX_CAT"]
    need["FULL_SIZE_INV_MIX_STORE"] = need["FULL_OPTION_INV_MIX"] * need["CAT_FULL_SIZE_INV_MIX"]
    need["TARGET_MIX"] = ((need["META_TARGET_MIX"] + need["OPP_TARGET_MIX"]) / 2) - need["FULL_SIZE_INV_MIX_STORE"]
    need["NEED_RAW"] = need["TARGET_MIX"] * need["BASE_STOCK"] / need["DEPTH"].replace(0, np.nan)
    need["NEED"] = np.ceil(need["NEED_RAW"].fillna(0)).clip(lower=0).astype(int)
    need["ELIGIBLE_FIT"] = need["NORMALIZED_FIT"].isin(spec.active_fit_values)
    need.loc[~need["ELIGIBLE_FIT"], "NEED"] = 0
    return need, om


def calculate_need_v1(sources: Mapping[str, pd.DataFrame], sku_dim: pd.DataFrame, spec: CategorySpec = JEANS) -> pd.DataFrame:
    """Frozen V1-compatible need adapter for shadow comparison only."""
    spec.require_v1_comparison("calculate_need_v1")
    om = sources["offline_master"].copy()
    om["BRANCH_CODE"] = om["BRANCH_CODE"].map(normalize_branch)
    om["SKU_GROUP"] = om["SKU_GROUP"].map(normalize_sku)
    om = om[om["NEW_CATEGORY"].map(normalize_token).eq(spec.category)]
    om = om.merge(sku_dim[["SKU_GROUP", "RAW_FIT", "NORMALIZED_FIT"]], on="SKU_GROUP", how="left")
    om = om[om["NORMALIZED_FIT"].isin(spec.active_fit_values)].copy()
    om["FIT"] = om["RAW_FIT"].map(legacy_v1_fit)
    for c in ("SALES_LAST_7_DAYS", "SALES_LAST_15_DAYS", "SALES_LAST_30_DAYS", "INVENTORY", "JIT_QTY", "BASE_STOCK"):
        if c not in om: om[c] = 0
        om[c] = pd.to_numeric(om[c], errors="coerce").fillna(0)
    grp = om.groupby(["BRANCH_CODE", "FIT"], as_index=False).agg(
        SALES_7D=("SALES_LAST_7_DAYS", "sum"), SALES_15D=("SALES_LAST_15_DAYS", "sum"),
        SALES_30D=("SALES_LAST_30_DAYS", "sum"), INV_UNITS=("INVENTORY", "sum"), JIT_UNITS=("JIT_QTY", "sum"),
        BASE_STOCK=("BASE_STOCK", "max"))
    grp["INV_UNITS"] += grp["JIT_UNITS"]
    for c, label in (("SALES_7D", "7D"), ("SALES_15D", "15D"), ("SALES_30D", "30D"), ("INV_UNITS", "INV")):
        den = grp.groupby("BRANCH_CODE")[c].transform("sum")
        grp[f"{label}_MIX"] = np.where(den > 0, grp[c] / den, 0)
    grp["OPP_SALES_MIX"] = grp["7D_MIX"] * .60 + grp["15D_MIX"] * .25 + grp["30D_MIX"] * .15
    ideal = sources["offline_ideal"].copy()
    ideal["BRANCH_CODE"] = ideal["BRANCH_CODE"].map(normalize_branch)
    ideal["FIT"] = ideal["META1"].map(lambda x: normalize_token(x))
    for c in ("CAT_MIX", "META_MIX", "DEPTH"): ideal[c] = pd.to_numeric(ideal[c], errors="coerce")
    need = ideal.merge(grp, on=["BRANCH_CODE", "FIT"], how="left")
    delta = sources["store_category_delta"].copy()
    delta["BRANCH_CODE"] = delta["BRANCH_CODE"].map(normalize_branch)
    for c in ("INVENTORY", "JIT_QTY"):
        if c not in delta: delta[c] = 0
        delta[c] = pd.to_numeric(delta[c], errors="coerce").fillna(0)
    current = delta.groupby("BRANCH_CODE", as_index=False).agg(TOTAL_CURRENT_INV=("INVENTORY", "sum"), JIT=("JIT_QTY", "sum"))
    current["TOTAL_CURRENT_INV"] += current["JIT"]
    need = need.merge(current[["BRANCH_CODE", "TOTAL_CURRENT_INV"]], on="BRANCH_CODE", how="left")
    for c in ("OPP_SALES_MIX", "INV_MIX", "BASE_STOCK", "TOTAL_CURRENT_INV"): need[c] = pd.to_numeric(need.get(c, 0), errors="coerce").fillna(0)
    scale = need[["BASE_STOCK", "TOTAL_CURRENT_INV"]].max(axis=1)
    need["NEED_RAW"] = (((need["OPP_SALES_MIX"] * .70) + (need["META_MIX"] * .30) - need["INV_MIX"])
                        * need["CAT_MIX"] * scale / need["DEPTH"].replace(0, np.nan))
    need["NEED"] = np.ceil(need["NEED_RAW"].fillna(0)).clip(lower=0).astype(int)
    return need


def build_size_ratios(sources: Mapping[str, pd.DataFrame], sku_dim: pd.DataFrame,
                      legacy_six_fit: bool = False, spec: CategorySpec = JEANS) -> pd.DataFrame:
    if legacy_six_fit:
        spec.require_v1_comparison("build_size_ratios(legacy_six_fit=True)")
    sales = sources["sales_history"].copy()
    sales["BRANCH_CODE"] = sales["BRANCH_CODE"].map(normalize_branch)
    sales["SKU_GROUP"] = sales["SKU_GROUP"].map(normalize_sku)
    numeric_map = {str(v): k for k, v in SIZE_CODE.items()}
    sales["SIZE"] = sales["SIZE"].map(lambda x: numeric_map.get(re.sub(r"\.0$", "", _text(x)), normalize_token(x)))
    sales["SHIPPING_QUANTITY"] = pd.to_numeric(sales["SHIPPING_QUANTITY"], errors="coerce").fillna(0)
    sales = sales.merge(sku_dim[["SKU_GROUP", "RAW_FIT", "NORMALIZED_FIT", "IS_PLUS_SIZE", "IS_MP"]], on="SKU_GROUP", how="left")
    if legacy_six_fit:
        sales["NORMALIZED_FIT"] = sales["RAW_FIT"].map(lambda value: normalize_fit(legacy_v1_fit(value), spec))
    sales = sales[(~sales["IS_PLUS_SIZE"].fillna(False)) & (~sales["IS_MP"].fillna(False))
                  & sales["SIZE"].isin(SIZE_ORDER) & sales["NORMALIZED_FIT"].isin(spec.active_fit_values)]
    out = sales.groupby(["BRANCH_CODE", "NORMALIZED_FIT", "SIZE"], as_index=False)["SHIPPING_QUANTITY"].sum().rename(columns={"SHIPPING_QUANTITY": "UNITS_SOLD"})
    out["TOTAL_FIT_UNITS"] = out.groupby(["BRANCH_CODE", "NORMALIZED_FIT"])["UNITS_SOLD"].transform("sum")
    out["PCT"] = np.where(out["TOTAL_FIT_UNITS"] > 0, out["UNITS_SOLD"] / out["TOTAL_FIT_UNITS"], 0)
    return out


def build_controlled_legacy_need(v1_need: pd.DataFrame, spec: CategorySpec = JEANS) -> pd.DataFrame:
    """Convert V1's evaluated six-fit requirement into a shared V2 demand contract.

    The resulting rows are intentionally limited to V1's six historical fit families.
    They are used to compare allocation behavior only, not to evaluate V2's ten-fit
    business demand model.
    """
    spec.require_v1_comparison("build_controlled_legacy_need")
    required = {"BRANCH_CODE", "FIT", "NEED", "DEPTH"}
    missing = required - set(v1_need.columns)
    if missing:
        raise ValueError(f"Controlled comparison cannot be built; V1 need columns missing: {sorted(missing)}")
    out = v1_need.copy()
    out["BRANCH_CODE"] = out["BRANCH_CODE"].map(normalize_branch)
    out["NORMALIZED_FIT"] = out["FIT"].map(lambda x: normalize_fit(x, spec))
    out["NEED"] = pd.to_numeric(out["NEED"], errors="coerce").fillna(0).clip(lower=0).astype(int)
    out["DEPTH"] = pd.to_numeric(out["DEPTH"], errors="coerce").fillna(0).astype(int)
    out = out[out["NORMALIZED_FIT"].isin(spec.active_fit_values) & out["NEED"].gt(0) & out["DEPTH"].gt(0)].copy()
    # Zone/cluster must be supplied by the governed V2 store scope below, rather
    # than duplicated from the V1 baseline work frame.
    optional = [column for column in ("BASE_STOCK", "CAT_MIX", "TARGET_NUM") if column in out]
    aggregations: dict[str, Any] = {"NEED": "sum", "DEPTH": "first"}
    aggregations.update({column: "max" for column in optional})
    out = out.groupby(["BRANCH_CODE", "NORMALIZED_FIT"], as_index=False).agg(aggregations)
    if "TARGET_NUM" in out:
        store_rank = (out[["BRANCH_CODE", "TARGET_NUM"]].drop_duplicates("BRANCH_CODE")
                      .sort_values(["TARGET_NUM", "BRANCH_CODE"], ascending=[False, True], kind="mergesort")
                      .reset_index(drop=True))
        store_rank["CONTROLLED_TARGET_RANK"] = np.arange(1, len(store_rank) + 1)
        out = out.merge(store_rank[["BRANCH_CODE", "CONTROLLED_TARGET_RANK"]], on="BRANCH_CODE", how="left")
    out["COMPARISON_DEMAND_SOURCE"] = "V1_SIX_FIT_SHARED_DEMAND"
    return out


def build_priority(sources: Mapping[str, pd.DataFrame], store_scope: pd.DataFrame, need: pd.DataFrame,
                   priority_method: str = "FIT_NEED") -> tuple[pd.DataFrame, pd.DataFrame]:
    target = sources["mtd_target"].copy()
    target["BRANCH_CODE"] = target["BRANCH"].map(normalize_branch)
    raw = target["TARGET"].astype(str).str.replace(",", "", regex=False).str.strip()
    target["TARGET_NUM"] = pd.to_numeric(raw, errors="coerce")
    target_agg = target.groupby("BRANCH_CODE", as_index=False).agg(TOTAL_TARGET=("TARGET_NUM", lambda s: s.sum(min_count=1)), TARGET_ROWS=("TARGET", "size"))
    ideal = sources["offline_ideal"].copy()
    ideal["BRANCH_CODE"] = ideal["BRANCH_CODE"].map(normalize_branch)
    ideal["CAT_MIX"] = pd.to_numeric(ideal["CAT_MIX"], errors="coerce")
    cat_mix = ideal.groupby("BRANCH_CODE", as_index=False)["CAT_MIX"].max()
    om = sources["offline_master"].copy(); om["BRANCH_CODE"] = om["BRANCH_CODE"].map(normalize_branch)
    om["BASE_STOCK"] = pd.to_numeric(om["BASE_STOCK"], errors="coerce")
    base = om.groupby("BRANCH_CODE", as_index=False)["BASE_STOCK"].max()
    total_need = need.groupby("BRANCH_CODE", as_index=False)["NEED"].sum().rename(columns={"NEED": "TOTAL_NEED"})
    # Rank only the stores in the run: an out-of-scope branch must not consume a
    # priority rank it can never allocate against.
    scoped = store_scope[store_scope["IN_SCOPE"]] if "IN_SCOPE" in store_scope else store_scope
    priority = (scoped[["BRANCH_CODE"]].drop_duplicates().merge(target_agg, on="BRANCH_CODE", how="left")
                .merge(cat_mix, on="BRANCH_CODE", how="left").merge(base, on="BRANCH_CODE", how="left")
                .merge(total_need, on="BRANCH_CODE", how="left"))
    priority["TOTAL_NEED"] = priority["TOTAL_NEED"].fillna(0)
    priority["TARGET_STATUS"] = np.select(
        [priority["TOTAL_TARGET"].isna() & priority["TARGET_ROWS"].notna(), priority["TOTAL_TARGET"].isna(), priority["TOTAL_TARGET"].eq(0)],
        ["TARGET_INVALID", "TARGET_MISSING", "TARGET_ZERO"], default="TARGET_VALID")
    priority["CALCULATED_TARGET"] = priority["TOTAL_TARGET"] * priority["CAT_MIX"]
    priority["VALID_TARGET"] = priority["TARGET_STATUS"].eq("TARGET_VALID") & priority["TOTAL_TARGET"].gt(0)
    # FIT_NEED computes TARGET_RANK exactly as TOTAL_NEED does, and deliberately so:
    # TARGET_RANK keeps meaning "the store's rank on total need" for the V1 legacy
    # column and the dashboard. FIT_NEED only ADDS the per-fit order on top of it.
    if priority_method in ("TOTAL_NEED", "FIT_NEED"):
        # Rank by how far short of ideal a store is first, MTD target
        # only as a tiebreak -- see BOTTOMWEAR/STATE.md for the 2026-09-18 decision.
        priority = priority.sort_values(["TOTAL_NEED", "CALCULATED_TARGET", "BASE_STOCK", "BRANCH_CODE"],
                                        ascending=[False, False, False, True], na_position="last", kind="mergesort").copy()
        priority["TARGET_RANK"] = np.arange(1, len(priority) + 1)
    else:
        valid = priority[priority["VALID_TARGET"]].sort_values(["CALCULATED_TARGET", "BASE_STOCK", "BRANCH_CODE"], ascending=[False, False, True]).copy()
        valid["TARGET_RANK"] = np.arange(1, len(valid) + 1)
        invalid = priority[~priority["VALID_TARGET"]].sort_values(["BASE_STOCK", "BRANCH_CODE"], ascending=[False, True]).copy()
        invalid["TARGET_RANK"] = np.arange(len(valid) + 1, len(valid) + len(invalid) + 1)
        priority = pd.concat([valid, invalid], ignore_index=True)
    if priority_method in ("TOTAL_NEED", "FIT_NEED"):
        # Target validity no longer changes how the rank is computed (TOTAL_NEED
        # is the sort key regardless), so there is no "fallback rank" to flag.
        priority["PROCESS_FLAG_CODES"] = ""
    else:
        priority["PROCESS_FLAG_CODES"] = np.where(priority["VALID_TARGET"], "", "TARGET_UNUSABLE_FALLBACK_RANK|" + priority["TARGET_STATUS"])
    priority["PRIORITY_METHOD"] = priority_method
    priority_for_work = priority[["BRANCH_CODE", "TOTAL_TARGET", "TARGET_ROWS", "TARGET_STATUS", "CALCULATED_TARGET",
                                  "VALID_TARGET", "TARGET_RANK", "PROCESS_FLAG_CODES", "TOTAL_NEED", "PRIORITY_METHOD"]]
    work = need[need["NEED"].gt(0)].merge(priority_for_work, on="BRANCH_CODE", how="left")

    # FIT_NEED (default since 2026-10-05, Kanishk). A store no longer has ONE priority.
    #
    # Why: TARGET_RANK ranks on need summed across every fit, so the majority fit sets a
    # store's position for all of them. Measured on the 2026-09-30 trousers run, the
    # global rank correlated +0.81 with STRAIGHT need and +0.07 with CARROT -- and the
    # four stores with the highest CARROT need in the country (10, 7, 5, 5 options) each
    # received ZERO, while stores needing a single CARROT option were served because
    # their STRAIGHT need carried them up the rank.
    #
    # TARGET_RANK is deliberately left ALONE and still means what it always meant: the
    # store's rank on total need. It is the V1 legacy column and the dashboard's
    # priority_rank. The fit-wise order is carried by two NEW columns, so this change is
    # additive and no output contract moves.
    #
    # Reordering fits cannot move stock between them: SKU_GROUP -> FIT is 1:1 in both
    # categories (verified 0 of 1,796 trousers and 0 of 1,378 jeans groups span fits), so
    # the per-SKU ledger and the `used` set are already effectively per-fit. The one real
    # cross-fit coupling is the colour guardrail, whose state is keyed by STORE alone --
    # whichever fit is served first at a store sets the colour position later fits are
    # scored against. That is why FIT_ORDER is chosen deliberately rather than falling
    # out of an alphabetical sort.
    # The two columns are added ONLY under FIT_NEED. A TOTAL_NEED run therefore emits
    # exactly the frames it always did, which is what lets the old jeans parity baseline
    # still pass under TOTAL_NEED and prove that the only thing FIT_NEED changes is the
    # order -- not the need, not the candidate pool, not the ledger.
    # V2 need carries NORMALIZED_FIT; the V1 adapter and some direct callers carry FIT.
    # With neither there is nothing to group by, so FIT_NEED degrades to the TOTAL_NEED
    # order rather than raising -- the fit-wise rank is an ADDITION to that order, and
    # its absence must not be able to stop a run.
    fit_col = next((c for c in ("NORMALIZED_FIT", "FIT") if c in work), None)
    if priority_method == "FIT_NEED" and len(work) and fit_col:
        # Fit groups run in descending estate-wide need (Kanishk, 2026-10-05): the fit
        # the estate is shortest of goes first. Fit name breaks a tie so the order is
        # total and the run stays reproducible.
        fit_totals = (work.groupby(fit_col, as_index=False)["NEED"].sum()
                      .sort_values(["NEED", fit_col], ascending=[False, True], kind="mergesort"))
        fit_totals["FIT_ORDER"] = np.arange(1, len(fit_totals) + 1)
        work = work.merge(fit_totals[[fit_col, "FIT_ORDER"]], on=fit_col, how="left")
        # Within a fit: that fit's need, then total need, then MTD target, then base
        # stock, then branch. The last two are determinism, not merchandising -- without
        # a total order the same snapshot would not reproduce the same allocation.
        tiebreak = [c for c in ("TOTAL_NEED", "CALCULATED_TARGET", "BASE_STOCK") if c in work]
        keys = ["FIT_ORDER", "NEED"] + tiebreak + ["BRANCH_CODE"]
        work = work.sort_values(keys, ascending=[True] + [False] * (len(keys) - 2) + [True],
                                na_position="last", kind="mergesort")
        work["FIT_TARGET_RANK"] = work.groupby("FIT_ORDER").cumcount() + 1
        work = work.reset_index(drop=True)
    return priority, work


def build_candidate_stock(sources: Mapping[str, pd.DataFrame], sku_scope: pd.DataFrame, wh_scope: pd.DataFrame,
                          spec: CategorySpec = JEANS, exclude_sale_stock: bool = True) -> pd.DataFrame:
    """Build the allocatable candidate pool.

    ``exclude_sale_stock`` defaults to True here -- the historical behaviour -- so a
    direct caller that predates the switch is unaffected. run_v2_heuristic passes
    cfg.exclude_sale_stock, which defaults to False.
    """
    wh = sources["warehouse_stock"].copy()
    wh["SKU_GROUP"] = wh["SKU_GROUP"].map(normalize_sku)
    wh["WAREHOUSE_LOCATION"] = wh["WAREHOUSE_LOCATION"].map(normalize_token)
    wh["ALLOCATION_STATUS"] = wh["ALLOCATION_STATUS"].map(normalize_token)
    wh["WAREHOUSE_NORMALIZED_FIT"] = wh["FIT"].map(lambda x: normalize_fit(x, spec))
    wh = wh.merge(sku_scope[["SKU_GROUP", "NORMALIZED_FIT", "NORMALIZED_COLOUR", "IN_SCOPE", "FILTER_REASON"]], on="SKU_GROUP", how="left")
    included_wh = set(wh_scope.loc[wh_scope["IN_SCOPE"], "WAREHOUSE_LOCATION"])
    facility_scope = (wh_scope[wh_scope["IN_SCOPE"]].groupby("WAREHOUSE_LOCATION")["FACILITY"]
                      .agg(lambda s:"|".join(s)).to_dict())
    sale_mask = wh["ALLOCATION_STATUS"].isin(spec.excluded_wh_statuses)
    keep = wh["IN_SCOPE"].fillna(False) & wh["WAREHOUSE_LOCATION"].isin(included_wh)
    if exclude_sale_stock:
        keep &= ~sale_mask
    wh = wh[keep].copy()
    wh["WAREHOUSE_FIT_MISMATCH"] = wh["WAREHOUSE_NORMALIZED_FIT"].ne(wh["NORMALIZED_FIT"])
    wh["SELECTED_FACILITIES"] = wh["WAREHOUSE_LOCATION"].map(facility_scope).fillna("")
    for s in SIZE_ORDER:
        wh[f"{s}_UNITS"] = pd.to_numeric(wh[f"{s}_UNITS"], errors="coerce").fillna(0).clip(lower=0).astype(int)
    wh["TOTAL_UNITS"] = wh[[f"{s}_UNITS" for s in SIZE_ORDER]].sum(axis=1)
    wh = wh[wh["TOTAL_UNITS"].gt(0)]
    group_cols = [
        "SKU_GROUP", "WAREHOUSE_LOCATION", "ALLOCATION_STATUS", "FIT", "WAREHOUSE_NORMALIZED_FIT",
        "NORMALIZED_FIT", "NORMALIZED_COLOUR", "IN_SCOPE", "FILTER_REASON", "WAREHOUSE_FIT_MISMATCH",
        "SELECTED_FACILITIES",
    ]
    optional_first_cols = [c for c in ("LIVE_DATE", "IMAGE_LINK") if c in wh.columns]
    def first_value(series: pd.Series) -> Any:
        for value in series:
            if _text(value):
                return value
        return series.iloc[0] if len(series) else ""

    source_row_count = wh.groupby(group_cols, as_index=False, dropna=False).size().rename(columns={"size": "SOURCE_ROW_COUNT"})
    agg = {f"{s}_UNITS": "max" for s in SIZE_ORDER}
    agg.update({c: first_value for c in optional_first_cols})
    wh = wh.groupby(group_cols, as_index=False, dropna=False).agg(agg).reset_index()
    wh = wh.merge(source_row_count, on=group_cols, how="left")
    wh["SOURCE_DUPLICATE_ROWS"] = wh["SOURCE_ROW_COUNT"].sub(1).clip(lower=0).astype(int)
    wh["TOTAL_UNITS"] = wh[[f"{s}_UNITS" for s in SIZE_ORDER]].sum(axis=1)
    return wh.sort_values(["NORMALIZED_FIT", "ALLOCATION_STATUS", "SKU_GROUP", "WAREHOUSE_LOCATION"], kind="mergesort").reset_index(drop=True)


def _live_date_sort_key(live_date: Any) -> tuple[int, str]:
    """Sort key that orders a LIVE_DATE string newest-first, blanks last.

    The allocation loop has always ordered its final tie-break this way; the family
    colour dedupe must break its ties identically, or the SKU the rule prefers and the
    SKU the loop prefers can diverge. Inverting each character rather than reversing
    the sort lets this sit inside an otherwise ascending key tuple.
    """
    text = "" if live_date is None else str(live_date)
    return (0 if text else 1, "".join(chr(255 - ord(c)) for c in text))


def _family_candidate_skus(candidates: pd.DataFrame, spec: CategorySpec) -> pd.DataFrame:
    """One row per SKU group in the candidate pool, with the fields the dedupe ranks on.

    Residual is summed across warehouses and LIVE_DATE taken as the max, matching how
    the allocation loop groups candidate rows by SKU_GROUP before evaluating them.
    """
    cols = ["SKU_GROUP", "NORMALIZED_FIT", "NORMALIZED_COLOUR", "TOTAL_UNITS"]
    if not len(candidates):
        return pd.DataFrame(columns=cols + ["LIVE_DATE", "RESIDUAL_UNITS", "STYLE_FAMILY", "FAMILY_KEY_PARSED"])
    pool = candidates[[c for c in cols if c in candidates.columns]].copy()
    pool["LIVE_DATE"] = (candidates["LIVE_DATE"].map(lambda v: "" if pd.isna(v) else str(v))
                         if "LIVE_DATE" in candidates.columns else "")
    pool = pool.groupby(["SKU_GROUP", "NORMALIZED_FIT", "NORMALIZED_COLOUR"], as_index=False, dropna=False).agg(
        RESIDUAL_UNITS=("TOTAL_UNITS", "sum"), LIVE_DATE=("LIVE_DATE", "max"))
    # The allocation loop scores any colour outside the category's own rule table as
    # "Others". The dedupe key must bucket identically, or two SKUs the loop treats as
    # one colour would survive as two separate family slots.
    pool["NORMALIZED_COLOUR"] = pool["NORMALIZED_COLOUR"].map(
        lambda c: c if c in spec.colour_rules else "Others")
    parsed = pool["SKU_GROUP"].map(derive_style_family)
    pool["STYLE_FAMILY"] = parsed.map(lambda t: t[0])
    pool["FAMILY_KEY_PARSED"] = parsed.map(lambda t: t[2])
    return pool


def build_family_colour_dedupe(candidates: pd.DataFrame, run_id: str, spec: CategorySpec = JEANS) -> pd.DataFrame:
    """Reduce the candidate pool to one SKU per (STYLE_FAMILY, NORMALIZED_FIT, colour).

    134 of 485 trousers families carry duplicate colourways -- 4MSR5411 is 9 SKU groups
    but 5 colours (findings 3.2). Without this the family rule would count Navy three
    times and believe the family can fill three need slots with one colour.

    Tie-break, in order: highest residual stock, then newest LIVE_DATE, then SKU_GROUP
    ascending. The last term is what makes the order total, so the choice is reproducible
    across runs rather than dependent on frame order.
    """
    columns = ["RUN_ID", "STYLE_FAMILY", "NORMALIZED_FIT", "NORMALIZED_COLOUR", "CANDIDATE_SKU_COUNT",
               "CHOSEN_SKU_GROUP", "CHOSEN_RESIDUAL_UNITS", "CHOSEN_LIVE_DATE", "DROPPED_SKU_GROUPS",
               "DROPPED_SKU_COUNT", "TIE_BREAK", "FAMILY_KEY_PARSED"]
    pool = _family_candidate_skus(candidates, spec)
    if not len(pool):
        return pd.DataFrame(columns=columns)
    rows = []
    for (family, fit, colour), grp in pool.groupby(["STYLE_FAMILY", "NORMALIZED_FIT", "NORMALIZED_COLOUR"], sort=True):
        ranked = sorted(grp.to_dict("records"),
                        key=lambda r: (-int(r["RESIDUAL_UNITS"]), _live_date_sort_key(r["LIVE_DATE"]), r["SKU_GROUP"]))
        chosen, dropped = ranked[0], ranked[1:]
        if not dropped:
            tie_break = "SINGLE_CANDIDATE"
        elif int(chosen["RESIDUAL_UNITS"]) != int(dropped[0]["RESIDUAL_UNITS"]):
            tie_break = "RESIDUAL_UNITS"
        elif _live_date_sort_key(chosen["LIVE_DATE"]) != _live_date_sort_key(dropped[0]["LIVE_DATE"]):
            tie_break = "LIVE_DATE"
        else:
            tie_break = "SKU_GROUP"
        rows.append({"RUN_ID": run_id, "STYLE_FAMILY": family, "NORMALIZED_FIT": fit, "NORMALIZED_COLOUR": colour,
                     "CANDIDATE_SKU_COUNT": len(ranked), "CHOSEN_SKU_GROUP": chosen["SKU_GROUP"],
                     "CHOSEN_RESIDUAL_UNITS": int(chosen["RESIDUAL_UNITS"]),
                     "CHOSEN_LIVE_DATE": chosen["LIVE_DATE"],
                     "DROPPED_SKU_GROUPS": "|".join(r["SKU_GROUP"] for r in dropped),
                     "DROPPED_SKU_COUNT": len(dropped), "TIE_BREAK": tie_break,
                     "FAMILY_KEY_PARSED": bool(grp["FAMILY_KEY_PARSED"].all())})
    return pd.DataFrame(rows, columns=columns)


def build_family_dim(candidates: pd.DataFrame, sku_dim: pd.DataFrame, dedupe: pd.DataFrame,
                     run_id: str, spec: CategorySpec = JEANS) -> pd.DataFrame:
    """One row per (STYLE_FAMILY, NORMALIZED_FIT) -- the family rule's key (D10).

    Style codes are genuinely reused across fits (4MSR5188, 4MSR5246, 4MSR5290 are real,
    not tagging errors), so STYLE_FAMILY alone is not the key: a SLIM colourway does not
    complete a STRAIGHT need slot.

    CATALOGUE_* counts the allocatable catalogue; POOL_* counts only what has warehouse
    stock in scope this run. FAMILY_POOL_RETENTION is the ratio -- how picked-over the
    family is before any ledger feasibility is considered. The ledger-feasible
    EFFECTIVE_COLOURS and FAMILY_RETENTION of findings 3.4 / 3.7 belong to S3.2 and are
    deliberately not approximated here.
    """
    columns = ["RUN_ID", "STYLE_FAMILY", "NORMALIZED_FIT", "FAMILY_KEY_PARSED", "CATALOGUE_SKUS",
               "CATALOGUE_COLOURS", "POOL_SKUS", "POOL_COLOURS", "DEDUPED_SKUS", "DROPPED_DUPLICATE_SKUS",
               "FAMILY_POOL_RETENTION", "POOL_RESIDUAL_UNITS", "POOL_COLOUR_LIST", "CHOSEN_SKU_GROUPS"]
    if "STYLE_FAMILY" not in sku_dim.columns:
        return pd.DataFrame(columns=columns)
    catalogue = (sku_dim[sku_dim["IN_SCOPE"]] if "IN_SCOPE" in sku_dim.columns else sku_dim).copy()
    catalogue["NORMALIZED_COLOUR"] = catalogue["NORMALIZED_COLOUR"].map(
        lambda c: c if c in spec.colour_rules else "Others")
    cat_agg = catalogue.groupby(["STYLE_FAMILY", "NORMALIZED_FIT"], as_index=False, dropna=False).agg(
        CATALOGUE_SKUS=("SKU_GROUP", "nunique"), CATALOGUE_COLOURS=("NORMALIZED_COLOUR", "nunique"),
        FAMILY_KEY_PARSED=("FAMILY_KEY_PARSED", "all"))
    pool = _family_candidate_skus(candidates, spec)
    if len(pool):
        pool_agg = pool.groupby(["STYLE_FAMILY", "NORMALIZED_FIT"], as_index=False, dropna=False).agg(
            POOL_SKUS=("SKU_GROUP", "nunique"), POOL_COLOURS=("NORMALIZED_COLOUR", "nunique"),
            POOL_RESIDUAL_UNITS=("RESIDUAL_UNITS", "sum"))
    else:
        pool_agg = pd.DataFrame(columns=["STYLE_FAMILY", "NORMALIZED_FIT", "POOL_SKUS", "POOL_COLOURS",
                                         "POOL_RESIDUAL_UNITS"])
    if len(dedupe):
        chosen = dedupe.groupby(["STYLE_FAMILY", "NORMALIZED_FIT"], as_index=False, dropna=False).agg(
            DEDUPED_SKUS=("CHOSEN_SKU_GROUP", "nunique"), DROPPED_DUPLICATE_SKUS=("DROPPED_SKU_COUNT", "sum"),
            POOL_COLOUR_LIST=("NORMALIZED_COLOUR", lambda s: "|".join(sorted(set(s)))),
            CHOSEN_SKU_GROUPS=("CHOSEN_SKU_GROUP", lambda s: "|".join(sorted(set(s)))))
    else:
        chosen = pd.DataFrame(columns=["STYLE_FAMILY", "NORMALIZED_FIT", "DEDUPED_SKUS",
                                       "DROPPED_DUPLICATE_SKUS", "POOL_COLOUR_LIST", "CHOSEN_SKU_GROUPS"])
    # Outer join: a family can sit in the catalogue with no warehouse stock (POOL_* = 0),
    # and the reverse -- warehouse stock whose SKU group is absent from the catalogue --
    # is a real source defect that must stay visible rather than be dropped by a left
    # join. FAMILY_KEY_DERIVATION_COVERAGE is what surfaces the latter.
    out = cat_agg.merge(pool_agg, on=["STYLE_FAMILY", "NORMALIZED_FIT"], how="outer").merge(
        chosen, on=["STYLE_FAMILY", "NORMALIZED_FIT"], how="outer")
    for col in ("CATALOGUE_SKUS", "CATALOGUE_COLOURS", "POOL_SKUS", "POOL_COLOURS",
                "POOL_RESIDUAL_UNITS", "DEDUPED_SKUS", "DROPPED_DUPLICATE_SKUS"):
        out[col] = pd.to_numeric(out[col], errors="coerce").fillna(0).astype(int)
    for col in ("POOL_COLOUR_LIST", "CHOSEN_SKU_GROUPS"):
        out[col] = out[col].fillna("")
    out["FAMILY_KEY_PARSED"] = out["FAMILY_KEY_PARSED"].fillna(False).astype(bool)
    out["RUN_ID"] = run_id
    out["FAMILY_POOL_RETENTION"] = np.where(
        out["CATALOGUE_COLOURS"].gt(0),
        out["POOL_COLOURS"] / out["CATALOGUE_COLOURS"].replace(0, np.nan), np.nan)
    return out[columns].sort_values(["STYLE_FAMILY", "NORMALIZED_FIT"], kind="mergesort").reset_index(drop=True)


def build_family_fit_audit(sku_dim: pd.DataFrame, run_id: str, spec: CategorySpec = JEANS) -> pd.DataFrame:
    """Style families spanning more than one normalised fit (findings 4.1).

    Measured over the allocatable catalogue -- plus-size, marketplace and unmapped-fit
    SKU groups are excluded, the first two because they never allocate and the third
    because a STRAIGHT/OTHERS split is a fit-mapping failure already reported by
    unmapped_fit_corrections, not a genuine multi-fit style.

    A business hold deliberately does NOT filter here: holding BELLBOTTOM must not hide
    the fact that a family straddles it. DOCUMENTED is False for anything outside
    spec.multi_fit_families, and that is what FAMILY_FIT_CONSISTENCY fails on.
    """
    columns = ["RUN_ID", "STYLE_FAMILY", "FIT_COUNT", "FITS", "SKU_COUNT", "SKU_GROUPS",
               "DOCUMENTED", "RESOLUTION"]
    if "STYLE_FAMILY" not in sku_dim.columns or not len(sku_dim):
        return pd.DataFrame(columns=columns)
    scope = sku_dim[(~sku_dim["IS_PLUS_SIZE"]) & (~sku_dim["IS_MP"])
                    & sku_dim["NORMALIZED_FIT"].ne(spec.unmapped_fit_fallback)]
    if not len(scope):
        return pd.DataFrame(columns=columns)
    grouped = scope.groupby("STYLE_FAMILY", as_index=False, dropna=False).agg(
        FIT_COUNT=("NORMALIZED_FIT", "nunique"),
        FITS=("NORMALIZED_FIT", lambda s: "|".join(sorted(set(s)))),
        SKU_COUNT=("SKU_GROUP", "nunique"),
        SKU_GROUPS=("SKU_GROUP", lambda s: "|".join(sorted(set(s)))))
    multi = grouped[grouped["FIT_COUNT"].gt(1)].copy()
    if not len(multi):
        return pd.DataFrame(columns=columns)
    multi["RUN_ID"] = run_id
    multi["RESOLUTION"] = multi["STYLE_FAMILY"].map(dict(spec.multi_fit_families)).fillna("UNCLASSIFIED")
    multi["DOCUMENTED"] = multi["RESOLUTION"].ne("UNCLASSIFIED")
    return multi[columns].sort_values("STYLE_FAMILY", kind="mergesort").reset_index(drop=True)


class FamilyIndex:
    """The (family, fit) lookups the allocation loop needs, built once per run.

    Holding this as an object rather than re-deriving inside the loop matters: attempt()
    runs once per need slot per pass -- 1.9M candidate evaluations on the 2026-09-29
    trousers snapshot -- so anything rebuilt per call is paid for a million times.
    """

    __slots__ = ("family_of_sku", "catalogue_colours", "pool_colours", "chosen_sku")

    def __init__(self, family_dim: pd.DataFrame, dedupe: pd.DataFrame, sku_dim: pd.DataFrame):
        self.family_of_sku: dict[str, str] = (
            dict(zip(sku_dim["SKU_GROUP"], sku_dim["STYLE_FAMILY"]))
            if "STYLE_FAMILY" in sku_dim.columns else {})
        self.catalogue_colours: dict[tuple[str, str], int] = {}
        self.pool_colours: dict[tuple[str, str], int] = {}
        if len(family_dim):
            for row in family_dim.itertuples(index=False):
                key = (row.STYLE_FAMILY, row.NORMALIZED_FIT)
                self.catalogue_colours[key] = int(row.CATALOGUE_COLOURS)
                self.pool_colours[key] = int(row.POOL_COLOURS)
        # The dedupe winner per (family, fit, colour). Effective size does NOT require the
        # winner to be the feasible one -- findings 3.4 counts a colour once any sibling is
        # feasible -- but S3.3 needs to know when the two differ, because that is the case
        # where the rule's preferred SKU and the loop's chosen SKU diverge.
        self.chosen_sku: dict[tuple[str, str, str], str] = (
            {(r.STYLE_FAMILY, r.NORMALIZED_FIT, r.NORMALIZED_COLOUR): r.CHOSEN_SKU_GROUP
             for r in dedupe.itertuples(index=False)} if len(dedupe) else {})

    def family_of(self, sku: str) -> str:
        return self.family_of_sku.get(sku, "")

    def retention(self, family: str, fit: str, effective: int) -> float:
        """FAMILY_RETENTION = effective / catalogue (findings 3.7).

        Among effective=1 families mean retention is 0.50 and 37% have catalogue >= 4 --
        genuine picked-over leftovers. S3.4 uses this as a tiebreak so that
        "prefer the smallest family" cannot become "prefer the colours nobody wanted".
        """
        catalogue = self.catalogue_colours.get((family, fit), 0)
        return (effective / catalogue) if catalogue else float("nan")

    def retention_or_zero(self, family: str, fit: str, effective: int) -> float:
        """Retention for sorting. NaN is unorderable, so an unknown family sorts last
        rather than making the comparison itself undefined."""
        value = self.retention(family, fit, effective)
        return 0.0 if value != value else value


def effective_family_view(evaluations: Sequence[tuple], index: FamilyIndex,
                          fit: str) -> dict[str, dict[str, tuple]]:
    """The live effective family for every family represented in ``evaluations``.

    EFFECTIVE_FAMILY at a store, for a fit, right now = siblings deduped by colour,
    size-curve feasible against the live ledger at the requested depth, not already held
    at that store, not already used this run. Every one of those conditions is already
    true of ``evaluations``: attempt() drops SKU_ALREADY_AT_STORE and
    SKU_ALREADY_ALLOCATED_TO_STORE before evaluating, and only appends a candidate whose
    curve came back feasible at this pass's depth and window. So the effective family is
    a grouping of work the loop has already done, not a second feasibility pass -- which
    is what keeps S3.3 affordable inside a loop this size.

    This is the operative number, not catalogue size: measured at depth 24, mean catalogue
    2.99 collapses to mean effective 1.23, and 223 of 455 families have zero feasible
    siblings. A rule written against catalogue size would be reasoning about stock that
    cannot ship.

    ``evaluations`` must already be sorted, so the first candidate seen for a colour is
    the one the loop itself would pick.
    """
    view: dict[str, dict[str, tuple]] = {}
    for evaluation in evaluations:
        sku, colour = evaluation[5], evaluation[6]
        family = index.family_of(sku)
        if not family:
            continue
        # One slot per colour (D6 allocates one need slot per colour), so a second
        # feasible sibling in a colour already represented adds nothing to the size.
        view.setdefault(family, {}).setdefault(colour, evaluation)
    return view


def evaluation_sort_key(evaluation: tuple, preferred_families: "frozenset | str" = frozenset(),
                        index: "FamilyIndex | None" = None) -> tuple:
    """The candidate ordering: (status_rank, family_fit_score, colour_score, residual,
    live_date desc, sku).

    ``family_fit_score`` sits BELOW ``status_rank`` and that placement is load-bearing.
    Ranked above it, the engine would start preferring Store Repeat over Fresh **because
    old stock packs better** -- a silent inversion of a commercial priority that no gate
    would catch, because every individual allocation would still look legal.

    ``colour_score`` stays above ``residual`` so a leftover Mauve cannot be forced in on
    packing grounds alone.

    With no preferred family the family term is a constant 0, so the ordering is exactly
    what it was before S3.3. That is what lets jeans and every family_policy=OFF run share
    this one code path instead of keeping a second sort alive.
    """
    family_score = 0
    if preferred_families and index is not None:
        wanted = {preferred_families} if isinstance(preferred_families, str) else preferred_families
        family_score = 0 if index.family_of(evaluation[5]) in wanted else 1
    return (evaluation[0], family_score, evaluation[2], evaluation[3],
            _live_date_sort_key(evaluation[4]), evaluation[5])


def _family_effective_row(slot: Mapping[str, Any], pass_name: str, depth: int,
                          view: Mapping[str, Mapping[str, tuple]], index: FamilyIndex,
                          run_id: str) -> dict[str, Any]:
    """One audit row per (store, fit, slot, pass): what Branch A/B would have seen here."""
    sizes = {family: len(colours) for family, colours in view.items()}
    live = {family: size for family, size in sizes.items() if size}
    need_slot = int(slot["NEED_SLOT"])
    if live:
        # Deterministic: largest effective size, then family code. Never frame order.
        top_family = min(live, key=lambda f: (-live[f], f))
        top_effective = live[top_family]
    else:
        top_family, top_effective = "", 0
    return {
        "RUN_ID": run_id, "BRANCH_CODE": slot["BRANCH_CODE"], "NORMALIZED_FIT": slot["NORMALIZED_FIT"],
        "NEED_SLOT": need_slot, "PASS": pass_name, "REQUESTED_DEPTH": int(depth),
        "FAMILIES_WITH_A_FEASIBLE_SIBLING": len(live),
        "EFFECTIVE_COLOURS_TOTAL": int(sum(live.values())),
        "MAX_EFFECTIVE_SIZE": int(top_effective),
        "TOP_FAMILY": top_family,
        "TOP_FAMILY_CATALOGUE_COLOURS": index.catalogue_colours.get((top_family, slot["NORMALIZED_FIT"]), 0),
        "TOP_FAMILY_RETENTION": index.retention(top_family, slot["NORMALIZED_FIT"], top_effective) if top_family else float("nan"),
        # Stamped after selection; a slot that allocates nothing keeps the blanks.
        "SELECTED_SKU_GROUP": "", "SELECTED_FAMILY": "", "SELECTED_FAMILY_EFFECTIVE": 0,
        "SELECTED_FAMILY_CATALOGUE_COLOURS": 0, "SELECTED_FAMILY_RETENTION": float("nan"),
        "SELECTED_IS_DEDUPE_WINNER": False,
        # Empty at AUDIT: no branch ran, so naming one would be a fiction.
        "FAMILY_REASON": "",
    }


def _stamp_selected_family(row: dict[str, Any], view: Mapping[str, Mapping[str, tuple]],
                           index: FamilyIndex, sku: str, colour: str, fit: str) -> None:
    """Record which family the loop actually took, and whether it took the dedupe winner.

    SELECTED_IS_DEDUPE_WINNER is the measurement that justifies S3.3's design: where it is
    False, the colour's highest-residual sibling was not the feasible one, so a rule that
    insisted on the dedupe winner would have discarded a shippable option.
    """
    family = index.family_of(sku)
    if not family:
        return
    effective = len(view.get(family, {}))
    row["SELECTED_SKU_GROUP"] = sku
    row["SELECTED_FAMILY"] = family
    row["SELECTED_FAMILY_EFFECTIVE"] = int(effective)
    row["SELECTED_FAMILY_CATALOGUE_COLOURS"] = index.catalogue_colours.get((family, fit), 0)
    row["SELECTED_FAMILY_RETENTION"] = index.retention(family, fit, effective)
    row["SELECTED_IS_DEDUPE_WINNER"] = index.chosen_sku.get((family, fit, colour), "") == sku


def build_family_effective_summary(audit: pd.DataFrame, run_id: str) -> pd.DataFrame:
    """Distribution of effective family size, per pass -- findings 3.4's histogram.

    Reported as a distribution, never a mean: the mean of 1.23 hides that 49% of families
    have zero feasible siblings while the live ones average 2.41. A single number would
    make a bimodal supply picture look like a uniformly thin one.
    """
    columns = ["RUN_ID", "PASS", "MAX_EFFECTIVE_SIZE", "SLOT_COUNT", "SHARE_OF_PASS"]
    if not len(audit):
        return pd.DataFrame(columns=columns)
    grouped = audit.groupby(["PASS", "MAX_EFFECTIVE_SIZE"], as_index=False).size().rename(
        columns={"size": "SLOT_COUNT"})
    totals = grouped.groupby("PASS")["SLOT_COUNT"].transform("sum")
    grouped["SHARE_OF_PASS"] = (grouped["SLOT_COUNT"] / totals.replace(0, np.nan)).fillna(0.0)
    grouped["RUN_ID"] = run_id
    return grouped[columns].sort_values(["PASS", "MAX_EFFECTIVE_SIZE"], kind="mergesort").reset_index(drop=True)


def _held_family_colours(master: pd.DataFrame, sku_dim: pd.DataFrame,
                         spec: CategorySpec) -> dict[tuple[str, str, str], set[str]]:
    """(BRANCH_CODE, NORMALIZED_FIT, STYLE_FAMILY) -> colours the store already holds.

    This is NOT the inverse of effective size, and the difference is the whole point of
    the completion bonus. Effective size asks "how many NEW colours of this family can
    ship here?", so a held colourway is correctly excluded from it -- it is not a
    shippable option. The completion bonus asks a different question, "does this store
    already own part of this family?", and that can only be answered from holdings.

    Without this lookup the rule under-completes exactly the families it should finish: a
    store holding 3 of 4 colours has effective size 1, so under plain greedy-descending it
    loses to any fresh 4-colour family and its near-complete colour story stays one short
    for good. It is also the ``held`` term in S3.6's success metric,
    (allocated + held colours) / catalogue colours.

    Within-fit by construction (D16): the key carries NORMALIZED_FIT, so colours held
    under SLIM do not count toward completing the same style code's STRAIGHT colours --
    they are separate need pools.
    """
    held: dict[tuple[str, str, str], set[str]] = {}
    if "STYLE_FAMILY" not in sku_dim.columns or not len(master):
        return held
    attrs = {r.SKU_GROUP: (r.STYLE_FAMILY, r.NORMALIZED_FIT, r.NORMALIZED_COLOUR)
             for r in sku_dim.itertuples(index=False)}
    # D22 (Kanishk, 2026-09-30): only a FULL-SIZE option counts as a family worth
    # completing -- a broken-size remnant on the shelf is not a colour story to finish.
    # IS_FULL_OPTION is >=3 of 4 core sizes and >=4 of 6 total, physical + JIT, which is
    # verified identical to the dashboard's own full_size_predicate(), so this is the
    # dashboard's rule and not a second copy of it.
    #
    # Deliberately NOT symmetric with blocking. A held colour still blocks itself from
    # re-allocation through SKU_ALREADY_AT_STORE on any quantity, full-size or not.
    # Unblocking broken-size colourways so they can be topped up is Kanishk's D22 edge
    # case, held out of S3 (2026-09-30) because it would ship a full depth on top of
    # existing units -- that is a size top-up feature, not a family rule.
    full = master[master["IS_FULL_OPTION"]] if "IS_FULL_OPTION" in master.columns else master
    for branch, sku in _store_holdings(full):
        attr = attrs.get(sku)
        if attr is None:
            continue
        family, fit, colour = attr
        if not family:
            continue
        bucket = colour if colour in spec.colour_rules else "Others"
        held.setdefault((branch, fit, family), set()).add(bucket)
    return held


# Selection reason codes (S3.6). Emitted on the allocation row so every option can be
# traced back to the branch that produced it.
FAMILY_REASONS = (
    "FAMILY_WHOLE_TAKEN",        # Branch A: family fits inside remaining need, taken entire
    "FAMILY_EXACT_FIT",          # Branch B: effective size == remaining need
    "FAMILY_GREEDY_PACKED",      # Branch B: largest family that fits, packing downward
    "FAMILY_BROKEN_FALLBACK",    # terminal: every family exceeds need; smallest one broken
    "FAMILY_SINGLE_ONLY",        # only single-colour families were feasible
    "FAMILY_NONE_FEASIBLE",      # nothing feasible at all for this slot
    "FAMILY_CONTINUATION",       # next colour of a family already started at this store-fit
    "FAMILY_INTENT_DEPTH_FALLBACK",  # S3.5: slot held open for a colour short on depth alone
)


def select_family(view: Mapping[str, Mapping[str, tuple]], remaining_need: int,
                  index: FamilyIndex, fit: str, started: Sequence[str],
                  held: Mapping[tuple[str, str, str], set[str]],
                  store: str) -> tuple[frozenset, str]:
    """Pick the families this slot may draw from. Returns (families, reason_code).

    Returns a SET, not one family (D23, Kanishk 2026-09-30). Everything that ranks equally
    is returned together and the colour guardrail -- which sits immediately below the
    family term in the candidate sort -- chooses between them. Collapsing to one family
    here would decide by style code, so with five one-colour families and two slots the
    colours that shipped would be an alphabetical accident rather than whatever moves the
    store toward its colour targets. Within a single family the guardrail already chose
    the colour; this extends the same discipline to the choice between families.

    Branch A (need >= effective size) and Branch B (need < effective size) are one rule
    seen from two sides, so they are implemented as one ordering rather than two code
    paths: take the largest family that fits inside the remaining need, preferring an
    exact fit; if nothing fits, break the smallest family that exceeds it.

    **Greedy-descending, never subset-sum.** "One 3, or a 2 + a 1" is partition
    enumeration -- exponential in need, and without a canonical tie-break it is not
    reproducible, which would break the determinism gate. Repeatedly taking the largest
    family that fits yields the identical 3 -> 2+1 -> 1+1+1 sequence at O(n log n) and is
    deterministic. The terminal fallback breaks the SMALLEST family that exceeds the
    remaining need, because that orphans the fewest colours.

    Ordering, most significant first:
      1. continuation -- a family already started here and not exhausted. Without this,
         Branch A cannot actually deliver "every feasible sibling": each slot would pick
         a fresh family and the store would end up with singles from many styles.
      2. completion -- a family the store already partly holds, within this fit (D16).
      3. branch order -- exact fit, then largest-that-fits, then smallest-that-exceeds.
      4. remnant guard -- higher FAMILY_RETENTION first. Among effective=1 families mean
         retention is 0.50 and 37% have catalogue >= 4 (findings 3.7): they are
         picked-over leftovers, and without this "prefer the smallest family" quietly
         becomes "prefer the colours nobody wanted".
      5. everything still tied is returned together, for the colour guardrail to settle.

    Determinism does not need a style-code tiebreak here, because the candidate sort below
    this is already total: colour score, then residual, then LIVE_DATE, then SKU_GROUP.

    Putting completion ABOVE branch order is a merchandising judgement, not something D16
    settles -- D16 fixes the bonus as within-fit and as a sort preference, not its
    precedence. Finishing a colour story already on the shelf is worth more than packing a
    fresh family perfectly, because the unfinished one may never be revisited. Recorded as
    proposed D21; S3.6 can measure the alternative by swapping terms 2 and 3.
    """
    empty: frozenset = frozenset()
    if not view:
        return empty, "FAMILY_NONE_FEASIBLE"
    sizes = {family: len(colours) for family, colours in view.items() if colours}
    if not sizes:
        return empty, "FAMILY_NONE_FEASIBLE"

    def tied(pool: Mapping[str, int], key) -> frozenset:
        best = min(key(f) for f in pool)
        return frozenset(f for f in pool if key(f) == best)

    # Every family already started here and still live continues together; both are being
    # finished anyway, so which colour lands next is the guardrail's call, not the order
    # they happened to open in.
    live_started = {f: sizes[f] for f in started if sizes.get(f)}
    if live_started:
        return frozenset(live_started), "FAMILY_CONTINUATION"
    within = {f: n for f, n in sizes.items() if n <= remaining_need}
    exceeds = {f: n for f, n in sizes.items() if n > remaining_need}

    def completion(family: str) -> int:
        return 0 if held.get((store, fit, family)) else 1

    def rank(family: str, size_key: tuple) -> tuple:
        # Exact fit is ranked INSIDE this tuple, never pre-filtered. Short-listing exact
        # fits first would silently promote branch order above the completion bonus --
        # which is the bug this ordering exists to avoid, and it is invisible in any run
        # where no family happens to be an exact fit.
        return (completion(family), size_key,
                -index.retention_or_zero(family, fit, sizes[family]))

    if within:
        families = tied(within, lambda f: rank(
            f, (0 if within[f] == remaining_need else 1, -within[f])))
        sample = min(families)
        if within[sample] == remaining_need and remaining_need > 1:
            reason = "FAMILY_EXACT_FIT"
        elif sizes[sample] == 1:
            reason = "FAMILY_SINGLE_ONLY"
        elif within[sample] == index.pool_colours.get((sample, fit), within[sample]):
            reason = "FAMILY_WHOLE_TAKEN"
        else:
            reason = "FAMILY_GREEDY_PACKED"
        return families, reason
    # Nothing fits inside the remaining need: break the smallest family that exceeds it.
    return tied(exceeds, lambda f: rank(f, (exceeds[f],))), "FAMILY_BROKEN_FALLBACK"


def _ratio_lookup(size_ratios: pd.DataFrame) -> dict[tuple[str, str], tuple[dict[str, float], float]]:
    result = {}
    for key, grp in size_ratios.groupby(["BRANCH_CODE", "NORMALIZED_FIT"]):
        result[key] = (dict(zip(grp["SIZE"], grp["PCT"])), float(grp["TOTAL_FIT_UNITS"].max()))
    return result


def _store_holdings(master: pd.DataFrame) -> set[tuple[str, str]]:
    qty = master.copy()
    qty["TOTAL"] = pd.to_numeric(qty.get("INVENTORY", 0), errors="coerce").fillna(0) + pd.to_numeric(qty.get("JIT_QTY", 0), errors="coerce").fillna(0)
    return set(map(tuple, qty.loc[qty["TOTAL"].gt(0), ["BRANCH_CODE", "SKU_GROUP"]].drop_duplicates().itertuples(index=False, name=None)))


def _store_seen(master: pd.DataFrame) -> set[tuple[str, str]]:
    return set(map(tuple, master[["BRANCH_CODE", "SKU_GROUP"]].drop_duplicates().itertuples(index=False, name=None)))


def _colour_start(master: pd.DataFrame, sku_dim: pd.DataFrame, spec: CategorySpec = JEANS) -> dict[str, dict[str, int]]:
    frame = master.copy()
    frame["NORMALIZED_COLOUR"] = frame["COLOR"].map(lambda x: normalize_colour(x, spec)) if "COLOR" in frame else "Others"
    frame = frame[(~frame["IS_PLUS_SIZE"]) & (~frame["IS_MP"]) & frame["IS_FULL_OPTION"]]
    result: dict[str, dict[str, int]] = {}
    for (branch, colour), grp in frame.groupby(["BRANCH_CODE", "NORMALIZED_COLOUR"], dropna=False):
        result.setdefault(branch, {c: 0 for c in spec.colour_rules})[colour if colour in spec.colour_rules else "Others"] = int(grp["FULL_OPTION_UNITS"].sum())
    return result


def _colour_score(state: Mapping[str, int], colour: str, units: int, spec: CategorySpec = JEANS) -> tuple[float, float]:
    post = {c: int(state.get(c, 0)) + (units if c == colour else 0) for c in spec.colour_rules}
    total = sum(post.values())
    if total <= 0: return (0.0, 0.0)
    breaches = 0.0
    distance = 0.0
    for c, rule in spec.colour_rules.items():
        share = post[c] / total
        breaches += max(rule["lower"] - share, 0) + max(share - rule["upper"], 0)
        distance += abs(share - rule["target"])
    return (round(breaches, 12), round(distance, 12))


def _candidate_rows(candidate_stock: pd.DataFrame, fit: str) -> pd.DataFrame:
    return candidate_stock[candidate_stock["NORMALIZED_FIT"].eq(fit)].copy()


def _stock_key(row: pd.Series, size: str) -> tuple[str, str, str]:
    return (row["SKU_GROUP"], row["WAREHOUSE_LOCATION"], size)


def _ledger_from_candidates(candidate_stock: pd.DataFrame) -> dict[tuple[str, str, str], int]:
    ledger = {}
    for _, row in candidate_stock.iterrows():
        for size in SIZE_ORDER:
            ledger[_stock_key(row, size)] = ledger.get(_stock_key(row, size), 0) + int(row[f"{size}_UNITS"])
    return ledger


def _available(ledger: Mapping[tuple[str, str, str], int], sku: str, warehouses: Sequence[str]) -> dict[str, int]:
    return {size: sum(int(ledger.get((sku, wh, size), 0)) for wh in warehouses) for size in SIZE_ORDER}


def _allocate_physical(ledger: dict[tuple[str, str, str], int], sku: str, warehouse_order: Sequence[str],
                       alloc: Mapping[str, int], event_base: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    units, events = [], []
    for size in SIZE_ORDER:
        remaining = int(alloc.get(size, 0))
        for wh in warehouse_order:
            key = (sku, wh, size)
            before = int(ledger.get(key, 0))
            take = min(before, remaining)
            if take:
                ledger[key] = before - take
                units.append({**event_base, "WAREHOUSE_LOCATION": wh, "SIZE": size, "ALLOCATED_QTY": take})
                events.append({**event_base, "EVENT": "DEDUCT", "WAREHOUSE_LOCATION": wh, "SIZE": size,
                               "QTY": take, "STOCK_BEFORE": before, "STOCK_AFTER": ledger[key]})
                remaining -= take
            if remaining == 0: break
        if remaining:
            raise RuntimeError(f"Transactional deduction failed for {sku} {size}: {remaining} units")
    return units, events


# Most specific / most actionable first. Deliberate business exclusions outrank
# data faults: if a store is out of scope, its missing zone is not the operative
# fact. Used to pick one terminal PRIMARY_REASON from INELIGIBLE_CAUSES.
INELIGIBLE_PRECEDENCE = (
    "STORE_HARDCODED_EXCLUSION", "STORE_USER_EXCLUSION", "STORE_DELIVERY_FILTER_EXCLUDED",
    "STORE_MISSING_DELIVERY_RULE", "STORE_NOT_INCLUDED", "STORE_NOT_IN_SCOPE",
    "FIT_BUSINESS_HOLD", "FIT_UNMAPPED_QUARANTINED", "FIT_USER_EXCLUSION",
    "FIT_NOT_INCLUDED", "FIT_NOT_ACTIVE",
    "STORE_ZONE_MISSING", "STORE_ZONE_UNRECOGNISED",
    "STORE_FIT_DEPTH_MISSING_OR_INVALID", "STORE_BASE_STOCK_MISSING_OR_ZERO",
)


def _ineligible_causes(work: pd.DataFrame, fit_includes: set[str], fit_excludes: set[str], spec: CategorySpec = JEANS) -> pd.Series:
    """Pipe-joined codes naming which ELIGIBLE conditions failed, per work row.

    ELIGIBLE is a six-way conjunction, so a bare False is not diagnosable. These
    codes reuse the apply_scopes / flagged_issues vocabulary rather than starting
    a parallel taxonomy, so unfulfilment reasons reconcile against filter_audit.
    """
    def causes(row: pd.Series) -> str:
        out: list[str] = []
        if not bool(row["IN_SCOPE"]):
            reason = str(row.get("STORE_FILTER_REASON") or "").strip()
            out.append(reason if reason and reason != "IN_SCOPE" else "STORE_NOT_IN_SCOPE")
        if not bool(row["FIT_IN_SCOPE"]):
            fit = row["NORMALIZED_FIT"]
            if fit == "OTHERS": out.append("FIT_UNMAPPED_QUARANTINED")
            elif fit in spec.inactive_fits: out.append("FIT_BUSINESS_HOLD")
            elif fit in fit_excludes: out.append("FIT_USER_EXCLUSION")
            elif fit_includes and fit not in fit_includes: out.append("FIT_NOT_INCLUDED")
            else: out.append("FIT_NOT_ACTIVE")
        depth = pd.to_numeric(row["DEPTH"], errors="coerce")
        if pd.isna(depth) or depth <= 0: out.append("STORE_FIT_DEPTH_MISSING_OR_INVALID")
        base_stock = pd.to_numeric(row["BASE_STOCK"], errors="coerce")
        if pd.isna(base_stock) or base_stock <= 0: out.append("STORE_BASE_STOCK_MISSING_OR_ZERO")
        zone = str(row.get("ZONE") or "").strip()
        if zone not in WAREHOUSE_FACILITIES:
            out.append("STORE_ZONE_MISSING" if not zone or zone.lower() == "nan" else "STORE_ZONE_UNRECOGNISED")
        return "|".join(out)
    if not len(work):
        return pd.Series(dtype="object")
    return work.apply(causes, axis=1)


def scope_need(need: pd.DataFrame, store_scope: pd.DataFrame,
               fit_includes: set[str], fit_excludes: set[str], spec: CategorySpec = JEANS) -> pd.DataFrame:
    """Restrict operational need to the selected stores and fits.

    Need used to be computed across the whole estate with scope applied only
    afterwards as a flag, so branches that were never in the run still generated
    need slots that could not be allocated — inflating ``need_options`` and the
    unfilled count. Operational ``NEED`` is now zero outside scope; the estate
    figure survives as ``ESTATE_NEED`` alongside ``IN_SCOPE`` and
    ``EXCLUSION_REASON`` so what excluded stores are short of stays visible.
    """
    out = need.copy()
    out["ESTATE_NEED"] = pd.to_numeric(out["NEED"], errors="coerce").fillna(0).clip(lower=0).astype(int)
    scope = (store_scope[["BRANCH_CODE", "IN_SCOPE", "FILTER_REASON"]]
             .drop_duplicates("BRANCH_CODE")
             .rename(columns={"FILTER_REASON": "STORE_FILTER_REASON"}))
    out = out.drop(columns=["IN_SCOPE", "STORE_FILTER_REASON"], errors="ignore").merge(scope, on="BRANCH_CODE", how="left")
    out["IN_SCOPE"] = out["IN_SCOPE"].fillna(False).astype(bool)
    fit_ok = out["NORMALIZED_FIT"].isin(spec.active_fit_values) & ~out["NORMALIZED_FIT"].isin(fit_excludes)
    if fit_includes: fit_ok &= out["NORMALIZED_FIT"].isin(fit_includes)
    out["FIT_IN_SCOPE"] = fit_ok
    store_reason = out["STORE_FILTER_REASON"].fillna("").astype(str)
    store_part = np.where(out["IN_SCOPE"], "",
                          np.where(store_reason.isin(("", "IN_SCOPE", "nan")), "STORE_NOT_IN_SCOPE", store_reason))
    fit_part = np.select(
        [out["NORMALIZED_FIT"].eq(spec.unmapped_fit_fallback), out["NORMALIZED_FIT"].isin(spec.inactive_fits),
         out["NORMALIZED_FIT"].isin(fit_excludes), ~fit_ok],
        ["FIT_UNMAPPED_QUARANTINED", "FIT_BUSINESS_HOLD", "FIT_USER_EXCLUSION",
         "FIT_NOT_INCLUDED" if fit_includes else "FIT_NOT_ACTIVE"], default="")
    out["EXCLUSION_REASON"] = ["|".join([p for p in pair if p]) for pair in zip(store_part, fit_part)]
    out["NEED"] = np.where(out["IN_SCOPE"] & fit_ok, out["ESTATE_NEED"], 0).astype(int)
    return out


def run_v2_heuristic(sources: Mapping[str, pd.DataFrame], config: RunConfig, run_id: str = "RUN",
                     controlled_need: pd.DataFrame | None = None,
                     legacy_six_fit_comparison: bool = False,
                     spec: CategorySpec | None = None) -> EngineResult:
    """Run the V2 heuristic allocation.

    ``spec`` overrides registry lookup, mirroring enrich_result. Without it the only way
    to run a variant of a registered spec -- a temporary business hold, or S3's
    family_policy OFF vs PREFER comparison on one snapshot -- is to mutate CATEGORY_SPECS,
    a module global, around the call. Passing it explicitly keeps a run-scoped variant
    run-scoped. When omitted, resolution is exactly as before.
    """
    started = perf_counter()
    cfg = config.normalized()
    # Resolved before any source work: an unknown window key is a config typo and should
    # cost nothing to discover. windows_loop1 is empty when the six-size window is not
    # selected, which makes build_size_curve return APPROVED_WINDOW_UNAVAILABLE for every
    # non-pooled attempt -- the correct outcome, and an audited one.
    windows_allowed = resolve_allowed_windows(cfg.included_windows, cfg.excluded_windows)
    windows_loop1 = (SIZE_ORDER,) if SIZE_ORDER in windows_allowed else ()
    # Resolve leniently and let validate_config reject the mismatch below. get_category_spec
    # would raise a different exception for an unknown category; the config gate has always
    # been the mechanism that stops one, and it emits an auditable FAIL row first.
    spec = spec or CATEGORY_SPECS.get(normalize_token(config.category), JEANS)
    if not spec.supports_v1_comparison and (controlled_need is not None or legacy_six_fit_comparison):
        spec.require_v1_comparison("run_v2_heuristic controlled/legacy-six-fit comparison")
    schema = validate_required_schema(sources)
    if (schema["STATUS"] == "FAIL").any():
        missing = schema.loc[schema["STATUS"].eq("FAIL"), ["SOURCE", "COLUMN"]].to_dict("records")
        raise ValueError(f"Required source schema missing: {missing}")
    config_checks = validate_config(config, spec)
    if len(config_checks) and config_checks["STATUS"].eq("FAIL").any():
        raise ValueError(config_checks[config_checks["STATUS"].eq("FAIL")].to_dict("records"))
    sources, source_override_audit = apply_authorized_source_overrides(sources)
    store_dim, sku_dim, warehouse_dim, unmapped = build_dimensions(sources, spec)
    source_quality = validate_source_quality(sources, store_dim, sku_dim, spec)
    if source_quality["STATUS"].eq("FAIL").any():
        raise ValueError(source_quality[source_quality["STATUS"].eq("FAIL")].to_dict("records"))
    selector_checks = validate_selector_matches(cfg, store_dim, sku_dim, warehouse_dim, spec)
    config_checks = pd.concat([config_checks, selector_checks], ignore_index=True)
    if len(config_checks) and config_checks["STATUS"].eq("FAIL").any():
        raise ValueError(config_checks[config_checks["STATUS"].eq("FAIL")].to_dict("records"))
    store_scope, sku_scope, wh_scope, filter_audit = apply_scopes(store_dim, sku_dim, warehouse_dim, cfg, spec)
    store_scope = apply_delivery_scope(store_scope, sources, cfg)
    delivery_audit = store_scope.assign(DIMENSION="DELIVERY", VALUE=store_scope["BRANCH_CODE"])[["DIMENSION", "VALUE", "IN_SCOPE", "FILTER_REASON"]]
    filter_audit = pd.concat([filter_audit, delivery_audit], ignore_index=True)
    calculated_need, prepared_master = calculate_need_v2(sources, sku_dim, spec)
    need = controlled_need.copy(deep=True) if controlled_need is not None else calculated_need
    if controlled_need is not None:
        required_controlled = {"BRANCH_CODE", "NORMALIZED_FIT", "NEED", "DEPTH"}
        missing_controlled = required_controlled - set(need.columns)
        if missing_controlled:
            raise ValueError(f"Controlled comparison need columns missing: {sorted(missing_controlled)}")
        need["BRANCH_CODE"] = need["BRANCH_CODE"].map(normalize_branch)
        need["NORMALIZED_FIT"] = need["NORMALIZED_FIT"].map(lambda x: normalize_fit(x, spec))
        need["NEED"] = pd.to_numeric(need["NEED"], errors="coerce").fillna(0).clip(lower=0).astype(int)
        need["DEPTH"] = pd.to_numeric(need["DEPTH"], errors="coerce").fillna(0).astype(int)
        base_stock = (prepared_master.groupby("BRANCH_CODE", as_index=False)["BASE_STOCK"].max()
                      if "BASE_STOCK" in prepared_master else pd.DataFrame(columns=["BRANCH_CODE", "BASE_STOCK"]))
        need = need.drop(columns=["BASE_STOCK"], errors="ignore").merge(base_stock, on="BRANCH_CODE", how="left")
    fit_includes, fit_excludes = set(cfg.include.get("fit", ())), set(cfg.exclude.get("fit", ()))
    need = scope_need(need, store_scope, fit_includes, fit_excludes, spec)
    size_ratios = build_size_ratios(sources, sku_dim, legacy_six_fit=legacy_six_fit_comparison, spec=spec)
    priority, work = build_priority(sources, store_scope, need, priority_method=cfg.priority_method)
    if controlled_need is not None and "CONTROLLED_TARGET_RANK" in work:
        work["TARGET_RANK"] = pd.to_numeric(work["CONTROLLED_TARGET_RANK"], errors="coerce").fillna(work["TARGET_RANK"])
    # Scope columns are re-derived from store_scope below; drop the copies
    # scope_need left on the need frame so the merge does not suffix them.
    work = work.drop(columns=["IN_SCOPE", "FIT_IN_SCOPE", "STORE_FILTER_REASON"], errors="ignore")
    work = work.merge(store_scope[["BRANCH_CODE", "STORE_NAME", "ZONE", "CLUSTER", "CLUSTER_POC", "IN_SCOPE", "FILTER_REASON"]]
                      .rename(columns={"FILTER_REASON": "STORE_FILTER_REASON"}), on="BRANCH_CODE", how="left")
    work["IN_SCOPE"] = work["IN_SCOPE"].fillna(False)
    work["FIT_IN_SCOPE"] = work["NORMALIZED_FIT"].isin(spec.active_fit_values) & ~work["NORMALIZED_FIT"].isin(fit_excludes)
    if fit_includes: work["FIT_IN_SCOPE"] &= work["NORMALIZED_FIT"].isin(fit_includes)
    work["ELIGIBLE"] = work["IN_SCOPE"] & work["FIT_IN_SCOPE"] & work["DEPTH"].notna() & work["DEPTH"].gt(0) & work["BASE_STOCK"].gt(0) & work["ZONE"].isin(WAREHOUSE_FACILITIES)
    work["INELIGIBLE_CAUSES"] = _ineligible_causes(work, fit_includes, fit_excludes, spec)
    # The four passes stay OUTERMOST (Kanishk, 2026-10-05): each pass still sweeps this
    # whole list before the next begins, so "reserve the SLOT, not the STOCK" and
    # full-depth-before-fallback are untouched. Only the order WITHIN a sweep changes.
    # The controlled V1 comparison keeps the legacy order -- it exists to hold demand and
    # sequence fixed while comparing allocators, so re-ranking it would defeat its purpose.
    if cfg.priority_method == "FIT_NEED" and controlled_need is None and "FIT_ORDER" in work:
        work = work.sort_values(["FIT_ORDER", "FIT_TARGET_RANK"], kind="mergesort").reset_index(drop=True)
    else:
        work = work.sort_values(["TARGET_RANK", "NORMALIZED_FIT", "BRANCH_CODE"], kind="mergesort").reset_index(drop=True)
    candidates = build_candidate_stock(sources, sku_scope, wh_scope, spec,
                                       exclude_sale_stock=cfg.exclude_sale_stock)
    # Family keys and audits (S3.1). Built here, after the candidate pool exists and
    # before the allocation loop, because S3.3's Branch A/B reads them inside the loop.
    # Nothing is emitted at family_policy=OFF, which keeps jeans' emitted dataset set --
    # and therefore its parity baseline -- unchanged.
    family_colour_dedupe = build_family_colour_dedupe(candidates, run_id, spec) if spec.family_audit_enabled else None
    family_dim = (build_family_dim(candidates, sku_scope, family_colour_dedupe, run_id, spec)
                  if spec.family_audit_enabled else None)
    family_fit_audit = build_family_fit_audit(sku_scope, run_id, spec) if spec.family_audit_enabled else None
    family_index = (FamilyIndex(family_dim, family_colour_dedupe, sku_scope)
                    if spec.family_audit_enabled else None)
    family_reason_counts: dict[str, int] = {}
    if legacy_six_fit_comparison:
        candidates["NORMALIZED_FIT"] = candidates["FIT"].map(lambda value: normalize_fit(legacy_v1_fit(value), spec))
    transformation_seconds = perf_counter() - started
    allocation_started = perf_counter()
    ledger_start = _ledger_from_candidates(candidates)
    ledger = deepcopy(ledger_start)
    holdings = _store_holdings(prepared_master)
    held_family_colours = (_held_family_colours(prepared_master, sku_scope, spec)
                           if spec.family_audit_enabled else {})
    # Families already drawn from at a store-fit this run, in the order they were started.
    # This is what lets Branch A deliver a family's colours across consecutive need slots
    # instead of each slot independently picking a fresh style.
    started_families: dict[tuple[str, str], list[str]] = {}
    # Siblings of a family already allocated at a store-fit, for D24's threshold.
    allocated_family_counts: dict[tuple[str, str, str], int] = {}
    store_seen = _store_seen(prepared_master)
    ratios = _ratio_lookup(size_ratios)
    colour_start = _colour_start(prepared_master, sku_dim, spec)
    colour_state = deepcopy(colour_start)
    used: set[tuple[str, str]] = set()
    allocations: list[dict[str, Any]] = []
    allocation_units: list[dict[str, Any]] = []
    decision_events: list[dict[str, Any]] = []
    stock_events: list[dict[str, Any]] = []
    family_effective_rows: list[dict[str, Any]] = []
    slots: list[dict[str, Any]] = []
    for _, row in work.iterrows():
        for slot_no in range(1, int(row["NEED"]) + 1):
            slots.append({"BRANCH_CODE": row["BRANCH_CODE"], "STORE_NAME": row.get("STORE_NAME", ""), "NORMALIZED_FIT": row["NORMALIZED_FIT"],
                          "NEED_SLOT": slot_no, "ORIGINAL_DEPTH": int(row["DEPTH"]), "ZONE": row.get("ZONE", ""),
                          "TARGET_RANK": row.get("TARGET_RANK", 999999), "ELIGIBLE": bool(row["ELIGIBLE"]), "ALLOCATED": False,
                          "PRIMARY_REASON": "",
                          "CONTRIBUTING_REASONS": {c for c in str(row.get("INELIGIBLE_CAUSES") or "").split("|") if c},
                          "GLOBAL_REASONS": set(), "DEPTH_ONLY_FAILURE": False})
            # unfulfilled_need is built straight from these dicts, so a key added here is
            # a COLUMN in an emitted frame. Adding the intent keys unconditionally moved
            # two jeans hashes; they exist only for a category that can reserve.
            if spec.family_audit_enabled:
                slots[-1].update({"FAMILY_INTENT_SKU": "", "FAMILY_INTENT_FAMILY": "",
                                  "FAMILY_INTENT_COLOUR": "", "FAMILY_INTENT_REASON": ""})
    # Branch A/B needs this store-fit's REMAINING need, not its original need: a family of
    # 3 is an exact fit against 3 slots left, not against the 5 the store started with.
    slots_by_store_fit: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for slot in slots:
        slots_by_store_fit.setdefault((slot["BRANCH_CODE"], slot["NORMALIZED_FIT"]), []).append(slot)

    def attempt(slot: dict[str, Any], pass_name: str, warehouses: Sequence[str], pooled: bool, depth: int) -> bool:
        fit, store = slot["NORMALIZED_FIT"], slot["BRANCH_CODE"]
        base = _candidate_rows(candidates, fit)
        if not len(base):
            slot["CONTRIBUTING_REASONS"].add("FIT_NO_CANDIDATE")
            return False
        evaluations = []
        # S3.5 reservation only applies at the normal-depth pooled pass. Loop 1 is narrower
        # by design and the slot still has loop 2 to try; the fallback pass must never
        # reserve against itself.
        reserving = (spec.family_rule_enabled and family_index is not None
                     and pass_name == "LOOP2_GLOBAL" and depth == slot["ORIGINAL_DEPTH"])
        fallback_depth = DEPTH_FALLBACK.get(depth) if (reserving and cfg.enable_depth_fallback) else None
        fallback_ready: list[tuple[str, str, str]] = []
        for sku, grp in base.groupby("SKU_GROUP", sort=True):
            raw_status = normalize_token(grp["ALLOCATION_STATUS"].iloc[0])
            status = "STORE REPEAT" if (store, sku) in store_seen else ("ONLINE NOOS" if raw_status == "ONLINE NOOS" else "FRESH")
            colour = grp["NORMALIZED_COLOUR"].iloc[0] if grp["NORMALIZED_COLOUR"].iloc[0] in spec.colour_rules else "Others"
            # D25. A store repeat that also completes a family this store already holds
            # full-size in this fit is promoted above FRESH. Only under PREFER: at OFF and
            # AUDIT the status set stays exactly what it was, which is what keeps AUDIT
            # byte-identical to OFF and leaves jeans untouched.
            if (spec.family_rule_enabled and status == "STORE REPEAT" and family_index is not None
                    and held_family_colours.get((store, fit, family_index.family_of(sku)))):
                status = STORE_REPEAT_COMPLETION
            selected_wh=[]; avail={s:0 for s in SIZE_ORDER}; curve=None; colour_score=(None,None)
            if (store, sku) in holdings:
                reason = "SKU_ALREADY_AT_STORE"
            elif (store, sku) in used:
                reason = "SKU_ALREADY_ALLOCATED_TO_STORE"
            else:
                selected_wh = [w for w in warehouses if w in set(grp["WAREHOUSE_LOCATION"])]
                avail = _available(ledger, sku, selected_wh)
                ratio, hist_units = ratios.get((store, fit), ({}, 0))
                # The run's selection, not the module constant. Loop 1 is six-size only,
                # so excluding XS-S-M-L-XL-XXL has to empty its window list rather than
                # leave SIZE_ORDER in place -- otherwise the exclusion is silently ignored
                # for every non-pooled pass.
                windows = windows_allowed if pooled else windows_loop1
                curve = build_size_curve(avail, ratio, depth, windows, historical_units=hist_units,
                                         short_window_depth_cap=spec.short_window_depth_cap,
                                         short_window_size=spec.short_window_size)
                reason = curve.failure_code or "FEASIBLE"
                if curve.feasible:
                    # Scored on what the store will ACTUALLY receive. Using the slot depth
                    # here would charge a capped four-size option 18 units of colour when
                    # it ships 15, and the guardrail reads the post-allocation store mix.
                    colour_score = _colour_score(colour_state.get(store, {}), colour, curve.depth_used, spec) if cfg.enable_colour_guardrail else (0, 0)
                    total_residual = sum(avail.values()) - curve.depth_used
                    live_raw = grp.get("LIVE_DATE", pd.Series([""])).max()
                    live_date = "" if pd.isna(live_raw) else str(live_raw)
                    evaluations.append((spec.status_rank[status], status, colour_score, total_residual, live_date, sku, colour, curve, selected_wh, avail))
                elif reason in DEPTH_ONLY_FAILURE_CODES and fallback_depth:
                    # S3.5. The colour is short on depth alone. The ledger snapshot and the
                    # size ratio are already in hand, so testing the reduced depth here
                    # costs one more curve build instead of a second candidate sweep --
                    # which is what makes reserving cheap enough to do inline.
                    fb_curve = build_size_curve(avail, ratio, fallback_depth, windows, historical_units=hist_units,
                                                short_window_depth_cap=spec.short_window_depth_cap,
                                                short_window_size=spec.short_window_size)
                    if fb_curve.feasible:
                        fallback_ready.append((sku, colour, family_index.family_of(sku)))
            decision_events.append({"RUN_ID": run_id, "BRANCH_CODE": store, "FIT": fit, "NEED_SLOT": slot["NEED_SLOT"],
                                    "PASS": pass_name, "SKU_GROUP": sku, "DECISION": "FEASIBLE" if reason == "FEASIBLE" else "REJECT",
                                    "REASON_CODE": reason, "REQUESTED_DEPTH": depth, "ALLOCATION_STATUS": status,
                                    "NORMALIZED_COLOUR": colour, "WAREHOUSES_TESTED": "|".join(selected_wh),
                                    "STOCK_BEFORE_BY_SIZE": json.dumps(avail,sort_keys=True),
                                    "REQUIRED_BY_SIZE": json.dumps(curve.allocation,sort_keys=True) if curve else "{}",
                                    "CHOSEN_WINDOW": "-".join(curve.window or ()) if curve else "",
                                    "RATIO_SOURCE": curve.ratio_source if curve else "",
                                    "ROUNDED_BEFORE_CORRECTION": json.dumps(curve.rounded_before_correction,sort_keys=True) if curve else "{}",
                                    "CORE_CORRECTIONS": json.dumps(curve.core_corrections,sort_keys=True) if curve else "{}",
                                    "TRIM_ACTIONS": "|".join(curve.trim_actions) if curve else "",
                                    "TOTAL_AVAILABLE":sum(avail.values()),"TOTAL_SHORTFALL":curve.total_shortfall if curve else depth,
                                    "COLOUR_RANGE_BREACH":colour_score[0],"COLOUR_DISTANCE":colour_score[1]})
            if reason != "FEASIBLE": slot["CONTRIBUTING_REASONS"].add(reason)
            if reason != "FEASIBLE" and pass_name == "LOOP2_GLOBAL": slot["GLOBAL_REASONS"].add(reason)
        # Base order, with no family preference yet. Sorting first (a no-op on an empty
        # list) lets the S3.2 view below see candidates in the loop's own preference order,
        # so the SKU it names for a colour is the one the loop would actually take.
        evaluations.sort(key=evaluation_sort_key)
        # S3.2. Recorded even when nothing is feasible: a slot with zero effective
        # families is exactly the FAMILY_NONE_FEASIBLE case S3.6 has to report on, and it
        # is invisible if only successful slots are logged.
        family_view: dict[str, dict[str, tuple]] = {}
        family_row = None
        family_reason = ""
        if family_index is not None:
            family_view = effective_family_view(evaluations, family_index, fit)
            family_row = _family_effective_row(slot, pass_name, depth, family_view, family_index, run_id)
            family_effective_rows.append(family_row)
        if not evaluations: return False
        # ---- S3.3 / S3.4. The rule is a sort preference layered on the existing pass,
        # never a feasibility gate: nothing below can make a feasible candidate unusable.
        if spec.family_rule_enabled and family_index is not None:
            # "Search within the top status tier first, then relax tier by tier."
            # family_fit_score sits BELOW status_rank in the key, so a better tier always
            # wins outright; choosing the family from the top tier only is what makes that
            # consistent. Ranking family above status would make the engine prefer Store
            # Repeat over Fresh because old stock packs better -- a silent inversion of a
            # commercial priority, which is the one thing S3.4 must not do.
            top_rank = evaluations[0][0]
            tier_view = effective_family_view([e for e in evaluations if e[0] == top_rank],
                                              family_index, fit)
            group = slots_by_store_fit.get((store, fit), ())
            remaining_need = sum(1 for s in group if not s["ALLOCATED"]) or 1
            started = started_families.get((store, fit), ())
            preferred, family_reason = select_family(tier_view, remaining_need, family_index,
                                                     fit, started, held_family_colours, store)
            if preferred:
                # preferred is a SET of equally-ranked families; the colour score, which
                # sits immediately below the family term, settles between them (D23).
                evaluations.sort(key=lambda x: evaluation_sort_key(x, preferred, family_index))
            family_reason_counts[family_reason] = family_reason_counts.get(family_reason, 0) + 1

            # ---- S3.5. Hold this slot for a colour that is short on depth alone.
            # Reserved only for a family the ladder is already working on -- one the store
            # holds full-size (step 1) or one started here this run -- and only when the
            # family we would otherwise allocate from is NOT one of those. That condition
            # is what keeps the trade honest: the slot is only held open for a family that
            # outranks the alternative, never in place of an equally good full-depth option.
            def _step_one(family: str) -> bool:
                return bool(family) and (bool(held_family_colours.get((store, fit, family)))
                                         or family in started)
            if fallback_ready and not any(_step_one(f) for f in preferred):
                wanted = [(s, c, f) for s, c, f in fallback_ready
                          if _step_one(f)
                          and allocated_family_counts.get((store, fit, f), 0) >= spec.family_intent_min_siblings]
                if wanted:
                    # The guardrail picks which colour is worth holding the slot for, at the
                    # depth it would actually ship at.
                    intent_sku, intent_colour, intent_family = min(
                        wanted, key=lambda t: (_colour_score(colour_state.get(store, {}), t[1], fallback_depth, spec)
                                               if cfg.enable_colour_guardrail else (0, 0), t[0]))
                    slot["FAMILY_INTENT_SKU"] = intent_sku
                    slot["FAMILY_INTENT_FAMILY"] = intent_family
                    slot["FAMILY_INTENT_COLOUR"] = intent_colour
                    slot["FAMILY_INTENT_REASON"] = "FAMILY_INTENT_DEPTH_FALLBACK"
                    slot["CONTRIBUTING_REASONS"].add("FAMILY_INTENT_DEPTH_FALLBACK")
                    family_reason_counts["FAMILY_INTENT_DEPTH_FALLBACK"] = \
                        family_reason_counts.get("FAMILY_INTENT_DEPTH_FALLBACK", 0) + 1
                    if family_row is not None:
                        family_row["FAMILY_REASON"] = "FAMILY_INTENT_DEPTH_FALLBACK"
                    return False
        # In the fallback pass, the reserved SKU is tried before the general pool. It is a
        # preference on the existing pass, not a new pass: if it is no longer feasible --
        # another store may have taken its units at full depth in between -- the pooled
        # search below proceeds exactly as it would have.
        intent_sku_held = slot.get("FAMILY_INTENT_SKU", "")
        if intent_sku_held and pass_name == "DEPTH_FALLBACK_GLOBAL":
            intent = [e for e in evaluations if e[5] == intent_sku_held]
            if intent:
                evaluations = intent + [e for e in evaluations if e[5] != intent_sku_held]
        _, allocation_status, selected_colour_score, _, _, sku, colour, curve, selected_wh, selected_available = evaluations[0]
        if family_row is not None:
            _stamp_selected_family(family_row, family_view, family_index, sku, colour, fit)
            family_row["FAMILY_REASON"] = family_reason
        if spec.family_rule_enabled and family_index is not None:
            chosen_family = family_index.family_of(sku)
            if chosen_family:
                order = started_families.setdefault((store, fit), [])
                if chosen_family not in order:
                    order.append(chosen_family)
                key = (store, fit, chosen_family)
                allocated_family_counts[key] = allocated_family_counts.get(key, 0) + 1
        wh_order = list(selected_wh)
        # EFFECTIVE_DEPTH is the depth the CURVE was built to, which is the depth the
        # store actually receives. It differs from `depth` only when the short-window cap
        # fired; SHORT_WINDOW_DEPTH_DELTA records by how much, so NORMAL_DEPTH_UNCHANGED
        # and the fallback gate can account for an audited reduction instead of reading
        # it as a silent depth change.
        served_depth = curve.depth_used or depth
        short_window_delta = served_depth - depth
        event_base = {"RUN_ID": run_id, "BRANCH_CODE": store, "FIT": fit, "NEED_SLOT": slot["NEED_SLOT"],
                      "SKU_GROUP": sku, "PASS": pass_name, "ORIGINAL_DEPTH": slot["ORIGINAL_DEPTH"], "EFFECTIVE_DEPTH": served_depth}
        units, events = _allocate_physical(ledger, sku, wh_order, curve.allocation, event_base)
        decision_events.append({**event_base,"DECISION":"SELECTED","REASON_CODE":"ACCEPTED","REQUESTED_DEPTH":depth,
                                "ALLOCATION_STATUS":allocation_status,"NORMALIZED_COLOUR":colour,"WAREHOUSES_TESTED":"|".join(selected_wh),
                                "STOCK_BEFORE_BY_SIZE":json.dumps(selected_available,sort_keys=True),
                                "REQUIRED_BY_SIZE":json.dumps(curve.allocation,sort_keys=True),"CHOSEN_WINDOW":"-".join(curve.window or ()),
                                "RATIO_SOURCE":curve.ratio_source,
                                "ROUNDED_BEFORE_CORRECTION":json.dumps(curve.rounded_before_correction,sort_keys=True),
                                "CORE_CORRECTIONS":json.dumps(curve.core_corrections,sort_keys=True),
                                "TRIM_ACTIONS":"|".join(curve.trim_actions),"TOTAL_AVAILABLE":sum(selected_available.values()),
                                "TOTAL_SHORTFALL":curve.total_shortfall,"COLOUR_RANGE_BREACH":selected_colour_score[0],
                                "COLOUR_DISTANCE":selected_colour_score[1],"STOCK_AFTER_BY_SIZE":json.dumps(_available(ledger,sku,selected_wh),sort_keys=True)})
        allocation_units.extend(units); stock_events.extend(events)
        allocations.append({**event_base, "ALLOCATION_STATUS": allocation_status, "NORMALIZED_COLOUR": colour, "WINDOW": "-".join(curve.window or ()),
                            "RATIO_SOURCE": curve.ratio_source, "TOTAL_UNITS": served_depth, **{f"UNITS_{s}": curve.allocation[s] for s in SIZE_ORDER},
                            "ROUNDED_BEFORE_CORRECTION": json.dumps(curve.rounded_before_correction, sort_keys=True),
                            "CORE_CORRECTIONS": json.dumps(curve.core_corrections, sort_keys=True), "TRIM_ACTIONS": "|".join(curve.trim_actions),
                            "SHORT_WINDOW_DEPTH_DELTA": short_window_delta,
                            # Still keyed on the PASS depth, not the served one: the
                            # fallback flag means "this slot was retried a step down",
                            # which the short-window cap is not.
                            "DEPTH_FALLBACK_USED": depth != slot["ORIGINAL_DEPTH"]})
        used.add((store, sku))
        colour_state.setdefault(store, {c: 0 for c in spec.colour_rules})[colour] += served_depth
        slot["ALLOCATED"] = True
        slot["ALLOCATED_PASS"] = pass_name
        return True

    eligible_slots = [s for s in slots if s["ELIGIBLE"]]
    for slot in eligible_slots:
        same = [slot["ZONE"]]
        cross = [w for w in WAREHOUSE_FACILITIES if w != slot["ZONE"]] if cfg.allow_cross_zone else []
        if attempt(slot, "LOOP1_SAME", same, False, slot["ORIGINAL_DEPTH"]): continue
        if cross and attempt(slot, "LOOP1_CROSS", cross, False, slot["ORIGINAL_DEPTH"]): continue
    for slot in eligible_slots:
        if slot["ALLOCATED"]: continue
        wh_order = [slot["ZONE"]] + ([w for w in WAREHOUSE_FACILITIES if w != slot["ZONE"]] if cfg.allow_cross_zone else [])
        if attempt(slot, "LOOP2_GLOBAL", wh_order, True, slot["ORIGINAL_DEPTH"]): continue
        non_depth = {r for r in slot["GLOBAL_REASONS"] if r not in {"INSUFFICIENT_TOTAL_DEPTH", "RATIO_ROUNDED_REQUIREMENT_UNAVAILABLE"}}
        slot["DEPTH_ONLY_FAILURE"] = bool(slot["GLOBAL_REASONS"]) and not non_depth
    allocation_loop_seconds = perf_counter() - allocation_started
    fallback_started = perf_counter()
    fallback_audit = []
    if cfg.enable_depth_fallback:
        for slot in eligible_slots:
            if slot["ALLOCATED"]: continue
            original, effective = slot["ORIGINAL_DEPTH"], DEPTH_FALLBACK.get(slot["ORIGINAL_DEPTH"])
            # A reserved slot is eligible by virtue of its intent. DEPTH_ONLY_FAILURE reads
            # every candidate's reason, so one unrelated SKU_ALREADY_AT_STORE would make it
            # False and the slot we deliberately held open would never reach this pass.
            eligible = bool(effective and (slot["DEPTH_ONLY_FAILURE"] or slot.get("FAMILY_INTENT_SKU", "")))
            prior_events = [e for e in decision_events if e.get("BRANCH_CODE")==slot["BRANCH_CODE"] and e.get("FIT")==slot["NORMALIZED_FIT"]
                            and e.get("NEED_SLOT")==slot["NEED_SLOT"] and e.get("REQUESTED_DEPTH")==original]
            total_candidate_stock = max((int(e.get("TOTAL_AVAILABLE",0) or 0) for e in prior_events), default=0)
            max_feasible_curve_units = max((max(original-int(e.get("TOTAL_SHORTFALL",original) or original),0) for e in prior_events), default=0)
            fallback_audit.append({"RUN_ID": run_id, "BRANCH_CODE": slot["BRANCH_CODE"], "FIT": slot["NORMALIZED_FIT"],
                                    "NEED_SLOT": slot["NEED_SLOT"], "ORIGINAL_DEPTH": original, "EFFECTIVE_DEPTH": effective,
                                    "ELIGIBLE": eligible, "DEPTH_REDUCTION": original - effective if effective else 0,
                                    "ORIGINAL_ATTEMPTS_EXHAUSTED":True,"SAME_REGION_TESTED":True,"CROSS_REGION_TESTED":True,"GLOBAL_POOLED_TESTED":True,
                                    "ORIGINAL_FAILURE_CODES":"|".join(sorted(slot["GLOBAL_REASONS"])),
                                    "TOTAL_CANDIDATE_STOCK":total_candidate_stock,"MAX_FEASIBLE_CURVE_UNITS":max_feasible_curve_units,
                                    "FALLBACK_ATTEMPTED":eligible,"NORMAL_DEPTH_PRESERVED_PRIORITY":True,"RESULT": "NOT_ELIGIBLE",
                                    **({"FAMILY_INTENT_SKU":slot["FAMILY_INTENT_SKU"],
                                        "FAMILY_INTENT_FAMILY":slot["FAMILY_INTENT_FAMILY"],
                                        "FAMILY_INTENT_COLOUR":slot["FAMILY_INTENT_COLOUR"]}
                                       if spec.family_audit_enabled else {})})
            if eligible:
                wh_order = [slot["ZONE"]] + ([w for w in WAREHOUSE_FACILITIES if w != slot["ZONE"]] if cfg.allow_cross_zone else [])
                ok = attempt(slot, "DEPTH_FALLBACK_GLOBAL", wh_order, True, effective)
                fallback_audit[-1]["RESULT"] = "SUCCEEDED" if ok else "FAILED"
    fallback_seconds = perf_counter() - fallback_started
    for slot in slots:
        if slot["ALLOCATED"]: continue
        if not slot["ELIGIBLE"]:
            slot["PRIMARY_REASON"] = next((code for code in INELIGIBLE_PRECEDENCE
                                           if code in slot["CONTRIBUTING_REASONS"]), "STORE_OR_FIT_INELIGIBLE")
        elif "FIT_NO_CANDIDATE" in slot["CONTRIBUTING_REASONS"]:
            slot["PRIMARY_REASON"] = "FIT_NO_CANDIDATE"
        elif "SKU_ALREADY_AT_STORE" in slot["CONTRIBUTING_REASONS"] and len(slot["CONTRIBUTING_REASONS"]) == 1:
            slot["PRIMARY_REASON"] = "SKU_ALREADY_AT_STORE"
        elif "WINDOW_SIZE_STOCK_SHORTAGE" in slot["CONTRIBUTING_REASONS"] or "MISSING_MANDATORY_SIZE" in slot["CONTRIBUTING_REASONS"]:
            slot["PRIMARY_REASON"] = "WINDOW_SIZE_STOCK_SHORTAGE"
        elif "INSUFFICIENT_TOTAL_DEPTH" in slot["CONTRIBUTING_REASONS"]:
            slot["PRIMARY_REASON"] = "INSUFFICIENT_TOTAL_DEPTH"
        else:
            slot["PRIMARY_REASON"] = "NO_ELIGIBLE_FEASIBLE_CANDIDATE"
    unfulfilled = pd.DataFrame([{**{k: v for k, v in s.items() if k not in ("CONTRIBUTING_REASONS", "GLOBAL_REASONS")},
                                 "CONTRIBUTING_REASONS": "|".join(sorted(s["CONTRIBUTING_REASONS"]))} for s in slots if not s["ALLOCATED"]])
    allocation_options = pd.DataFrame(allocations)
    allocation_units_df = pd.DataFrame(allocation_units)
    selected_facilities = candidates.groupby("WAREHOUSE_LOCATION")["SELECTED_FACILITIES"].first().to_dict() if len(candidates) else {}
    stock_start = pd.DataFrame([{"SKU_GROUP": k[0], "WAREHOUSE_LOCATION": k[1], "SELECTED_FACILITIES":selected_facilities.get(k[1],""), "SIZE": k[2], "START_QTY": v} for k, v in sorted(ledger_start.items())])
    stock_end = pd.DataFrame([{"SKU_GROUP": k[0], "WAREHOUSE_LOCATION": k[1], "SELECTED_FACILITIES":selected_facilities.get(k[1],""), "SIZE": k[2], "END_QTY": v} for k, v in sorted(ledger.items())])
    # What the sale-stock switch let in. Reported every run, including when it is 0, so
    # the number is always on the face of the output rather than inferred from config.
    sale_units = (int(candidates.loc[candidates["ALLOCATION_STATUS"].isin(spec.excluded_wh_statuses),
                                     "TOTAL_UNITS"].sum())
                  if len(candidates) and not cfg.exclude_sale_stock else 0)
    metrics_out = {"need_options": len(slots), "allocated_options": len(allocation_options), "unfilled_options": len(unfulfilled),
                   "sale_stock_units_in_pool": sale_units,
                    "allocated_units": int(allocation_units_df["ALLOCATED_QTY"].sum()) if len(allocation_units_df) else 0,
                    "runtime_seconds": perf_counter() - started, "transformation_seconds": transformation_seconds,
                    "allocation_loop_seconds": allocation_loop_seconds, "fallback_seconds": fallback_seconds,
                    "candidate_evaluations": len(decision_events),
                    # Read back by enrich_result and the gates, so a run's own record says
                    # which windows it was allowed to use and how much depth the
                    # short-window cap removed.
                    "allowed_size_windows": "|".join("-".join(w) for w in windows_allowed),
                    "excluded_size_windows": "|".join(
                        k for k in APPROVED_WINDOW_KEYS if APPROVED_WINDOW_KEYS[k] not in windows_allowed),
                    "short_window_depth_cap": "|".join(
                        f"{k}->{v}" for k, v in sorted((spec.short_window_depth_cap or {}).items())),
                    "options_capped_by_short_window": int(
                        (allocation_options["SHORT_WINDOW_DEPTH_DELTA"] != 0).sum())
                        if len(allocation_options) and "SHORT_WINDOW_DEPTH_DELTA" in allocation_options else 0,
                    "units_removed_by_short_window_cap": int(
                        -allocation_options["SHORT_WINDOW_DEPTH_DELTA"].clip(upper=0).sum())
                        if len(allocation_options) and "SHORT_WINDOW_DEPTH_DELTA" in allocation_options else 0,
                    "peak_row_count": max([len(frame) for frame in sources.values()] + [len(candidates), len(prepared_master), len(work)])}
    datasets = {"schema_validation": schema, "source_quality":source_quality, "config_validation": config_checks, "governed_rules": build_governed_rules(spec),
                 "store_dim": store_scope, "sku_dim": sku_scope,
                 "warehouse_dim": wh_scope, "filter_audit": filter_audit, "need_components": need, "size_ratio": size_ratios,
                 "store_totals_audit": build_store_totals_audit(sources["offline_master"]),
                 "store_sku_inventory": build_store_sku_inventory(
                     prepared_master[(~prepared_master["IS_PLUS_SIZE"]) & (~prepared_master["IS_MP"])].copy(), run_id, spec),
                "priority": priority, "work_queue": work, "candidate_base": candidates, "allocation_options": allocation_options,
                "allocation_units": allocation_units_df, "candidate_evaluations": pd.DataFrame(decision_events),
                 "stock_ledger_events": pd.DataFrame(stock_events), "stock_ledger_start": stock_start, "stock_ledger_end": stock_end,
                 "stock_ledger_current": stock_end.rename(columns={"END_QTY":"CURRENT_QTY"}).copy(),
                "unfulfilled_need": unfulfilled, "depth_fallback_audit": pd.DataFrame(fallback_audit),
                 "unmapped_fit_corrections": unmapped, "source_override_audit": source_override_audit,
                 "controlled_comparison_demand": need.copy() if controlled_need is not None else pd.DataFrame()}
    if spec.family_audit_enabled:
        datasets["family_dim"] = family_dim
        datasets["family_colour_dedupe"] = family_colour_dedupe
        datasets["family_fit_audit"] = family_fit_audit
        metrics_out["family_keys"] = int(len(family_dim))
        metrics_out["family_duplicate_colourway_skus_dropped"] = int(family_dim["DROPPED_DUPLICATE_SKUS"].sum()) if len(family_dim) else 0
        # A passing FAMILY_FIT_CONSISTENCY means "every split is classified", not "every
        # split is fine". These two counts are what stop the retag backlog going quiet.
        metrics_out["family_fit_pending_source_retag"] = int(
            family_fit_audit["RESOLUTION"].str.startswith("PENDING_SOURCE_RETAG").sum()) if len(family_fit_audit) else 0
        metrics_out["family_fit_unreviewed"] = int(
            family_fit_audit["RESOLUTION"].eq(UNREVIEWED_MULTI_FIT).sum()) if len(family_fit_audit) else 0
        family_effective = pd.DataFrame(family_effective_rows) if family_effective_rows else pd.DataFrame(
            columns=["RUN_ID", "BRANCH_CODE", "NORMALIZED_FIT", "NEED_SLOT", "PASS", "REQUESTED_DEPTH",
                     "FAMILIES_WITH_A_FEASIBLE_SIBLING", "EFFECTIVE_COLOURS_TOTAL", "MAX_EFFECTIVE_SIZE",
                     "TOP_FAMILY", "TOP_FAMILY_CATALOGUE_COLOURS", "TOP_FAMILY_RETENTION",
                     "SELECTED_SKU_GROUP", "SELECTED_FAMILY", "SELECTED_FAMILY_EFFECTIVE",
                     "SELECTED_FAMILY_CATALOGUE_COLOURS", "SELECTED_FAMILY_RETENTION",
                     "SELECTED_IS_DEDUPE_WINNER", "FAMILY_REASON"])
        datasets["family_effective_audit"] = family_effective
        datasets["family_effective_summary"] = build_family_effective_summary(family_effective, run_id)
        # Reported off the first normal-depth pooled pass only. Mixing passes would blend
        # a fallback-depth measurement into a depth-24 one and make the number unreadable.
        first_pass = family_effective[family_effective["PASS"].eq("LOOP2_GLOBAL")] if len(family_effective) else family_effective
        metrics_out["slots_with_no_effective_family"] = int(first_pass["FAMILIES_WITH_A_FEASIBLE_SIBLING"].eq(0).sum()) if len(first_pass) else 0
        metrics_out["mean_max_effective_family_size"] = float(first_pass["MAX_EFFECTIVE_SIZE"].mean()) if len(first_pass) else 0.0
        metrics_out["selected_was_dedupe_winner"] = int(first_pass["SELECTED_IS_DEDUPE_WINNER"].sum()) if len(first_pass) else 0
        # Every reason code is listed even at zero, so a branch that stopped firing is
        # visible as a zero rather than as a missing row.
        datasets["family_branch_summary"] = pd.DataFrame(
            [{"RUN_ID": run_id, "FAMILY_REASON": reason, "SLOT_COUNT": family_reason_counts.get(reason, 0)}
             for reason in FAMILY_REASONS])
        metrics_out["family_rule_slots_decided"] = int(sum(family_reason_counts.values()))
        # D24's cost, measured rather than assumed: slots held open for a fallback-depth
        # colour that then failed at fallback depth too, and ended empty having refused a
        # full-depth option they could have taken. If this is small, reserving on the first
        # depth-only failure is right; if it is large, the plan's >=2-sibling threshold
        # earns its caution. One run answers it.
        reserved = [s for s in slots if s.get("FAMILY_INTENT_SKU", "")]
        metrics_out["family_intent_reserved"] = len(reserved)
        metrics_out["family_intent_reserved_unfilled"] = sum(1 for s in reserved if not s["ALLOCATED"])
        metrics_out["family_intent_min_siblings"] = int(spec.family_intent_min_siblings)
    return EngineResult("V2_HEURISTIC", datasets, metrics_out)


def map_wms_feasibility(result: EngineResult, sources: Mapping[str, pd.DataFrame], config: RunConfig,
                        run_id: str, live_ledger_out: dict | None = None) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Source each allocated unit from a physical facility against LIVE Unicommerce stock.

    ``live_ledger_out``, when supplied, is filled in place with the POST-MAPPING live
    balance per ``(ITEM_SKUCODE, FACILITY)``. It is an out-parameter rather than a fourth
    return value so the arity stays as it was -- the generated validation notebook and
    bottomwear_v1_baseline both unpack exactly three frames from this call.

    Why carry it at all (Kanishk, 2026-10-07): the facility-minimum pass needs to know how
    many units are still free at a facility before it tops an order up, and this ledger is
    the only place that is ever known. ``stock_ledger_end`` is NOT a substitute -- that is
    the planning catalogue keyed by REGION, and it can read positive while both facilities
    in that region hold zero live units, which is precisely what produces
    WMS_FACILITY_INVENTORY_SHORTFALL.
    """
    units = result.datasets["allocation_units"].copy()
    if units.empty:
        if live_ledger_out is not None:
            live_ledger_out.clear()
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    uni = sources["unicommerce"].copy()
    uni["ITEM_SKUCODE"] = uni["ITEM_SKUCODE"].map(normalize_sku)
    uni["FACILITY"] = uni["FACILITY"].map(normalize_sku)
    uni["INVENTORY"] = pd.to_numeric(uni["INVENTORY"], errors="coerce").fillna(0).clip(lower=0).astype(int)
    uni["COST_PRICE"] = pd.to_numeric(uni["COST_PRICE"], errors="coerce")
    inventory = uni.groupby(["ITEM_SKUCODE", "FACILITY"], as_index=False).agg(INVENTORY=("INVENTORY", "sum"), COST_PRICE=("COST_PRICE", "max"))
    inv_ledger = {(r.ITEM_SKUCODE, r.FACILITY): int(r.INVENTORY) for r in inventory.itertuples()}
    prices = {r.ITEM_SKUCODE: r.COST_PRICE for r in inventory.groupby("ITEM_SKUCODE", as_index=False)["COST_PRICE"].max().itertuples()}
    stores = sources["uc_import"].copy()
    stores["STORE_CODE"] = stores["STORE_CODE"].map(normalize_branch)
    store_map = stores.drop_duplicates("STORE_CODE").set_index("STORE_CODE").to_dict("index")
    cfg = config.normalized()
    included_facilities = set(cfg.include.get("facility", ())) or {f for fs in WAREHOUSE_FACILITIES.values() for f in fs}
    included_facilities -= set(cfg.exclude.get("facility", ()))
    mapped, blocked, flags = [], [], []
    for column, default in (("NEED_SLOT", 0), ("PASS", result.strategy), ("ORIGINAL_DEPTH", 0), ("EFFECTIVE_DEPTH", 0)):
        if column not in units:
            units[column] = default
    units = units.sort_values(["BRANCH_CODE", "FIT", "NEED_SLOT", "SKU_GROUP", "SIZE", "WAREHOUSE_LOCATION"], kind="mergesort")
    for row in units.to_dict("records"):
        item = f"{normalize_sku(row['SKU_GROUP'])}-{SIZE_CODE[row['SIZE']]}"
        qty = int(row["ALLOCATED_QTY"])
        facilities = [f for f in WAREHOUSE_FACILITIES.get(row["WAREHOUSE_LOCATION"], ()) if f in included_facilities]
        store_rec = store_map.get(normalize_branch(row["BRANCH_CODE"]))
        base = {**row, "ITEM_SKUCODE": item, "PLANNED_QTY": qty}
        row_flags = []
        if not store_rec or not _text(store_rec.get("SHORT_NAME")):
            row_flags.append("WMS_STORE_CODE_UNMAPPED")
        if not facilities:
            row_flags.append("WMS_FACILITY_UNMAPPED")
        if item not in prices:
            row_flags.append("WMS_ITEM_CODE_UNMAPPED")
        elif pd.isna(prices[item]):
            row_flags.append("WMS_COST_PRICE_MISSING")
        remaining = qty
        if not row_flags:
            for facility in facilities:
                key = (item, facility)
                available = inv_ledger.get(key, 0)
                take = min(available, remaining)
                if take:
                    inv_ledger[key] = available - take
                    full_name = _text(store_rec.get("STORE_NAME"))
                    cost = float(prices[item])
                    sp = cost * 1.25 if "FOCO" in full_name.upper() else cost
                    mapped.append({**base, "FACILITY": facility, "WMS_FEASIBLE_QTY": take, "BLOCKED_QTY": 0,
                                   "WMS_STATUS": "FEASIBLE", "STORE_SHORT_NAME": store_rec.get("SHORT_NAME"),
                                   "COST_PRICE": cost, "SP": round(sp, 2), "LIVE_INVENTORY_BEFORE": available})
                    remaining -= take
                if remaining == 0: break
            if remaining:
                row_flags.append("WMS_FACILITY_INVENTORY_SHORTFALL")
        if row_flags or remaining:
            blocked_qty = remaining if remaining else qty
            blocked.append({**base, "FACILITY": "", "WMS_FEASIBLE_QTY": 0, "BLOCKED_QTY": blocked_qty,
                            "WMS_STATUS": "BLOCKED_ROW", "WMS_REASON_CODES": "|".join(sorted(set(row_flags)))})
            for code in sorted(set(row_flags)):
                flags.append({"RUN_ID": run_id, "STAGE": "WMS", "ENTITY_TYPE": "ALLOCATION_UNIT", "ENTITY_KEY": f"{row['BRANCH_CODE']}|{item}",
                              "ISSUE_CODE": code, "SEVERITY": "BLOCKED_ROW", "DETAILS": f"Blocked {blocked_qty} planned units",
                              "PROCESSING_OUTCOME": "EXCLUDED_FROM_WMS_ORDER"})
    if live_ledger_out is not None:
        live_ledger_out.clear()
        live_ledger_out.update(inv_ledger)
    return pd.DataFrame(mapped), pd.DataFrame(blocked), pd.DataFrame(flags)


FACILITY_MINIMUM_TRIM_REASON = "FACILITY_MINIMUM_ORDER_TRIM"
WMS_SHORTFALL_REASON = "WMS_LIVE_STOCK_SHORTFALL"


def drop_wms_blocked_options(result: EngineResult, wms: pd.DataFrame, blocked: pd.DataFrame,
                             live_ledger: dict, run_id: str,
                             allowed_windows: Sequence[Sequence[str]] = SIZE_WINDOWS) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Drop every option that has a unit WMS cannot fulfil (2026-12-14).

    Live Unicommerce stock can lag the planning catalogue by a few units, and one short
    unit used to block the whole run (WMS_100_PERCENT_FEASIBLE). The option is dropped
    WHOLE -- not just the short unit -- so the store never gets a broken size curve. Its
    feasible units go back to the live ledger, its catalogue units go back to the
    closing ledger, and the slot becomes unfilled need with WMS_LIVE_STOCK_SHORTFALL.
    The rows are kept in `wms_dropped` so nothing disappears silently.
    """
    if not len(blocked):
        return wms, blocked
    opt = ["BRANCH_CODE", "SKU_GROUP"]
    bad = set(map(tuple, blocked[opt].astype(str).values.tolist()))
    def hit(frame):
        return frame[opt].astype(str).apply(tuple, axis=1).isin(bad) if len(frame) else pd.Series([], dtype=bool)
    if len(wms):
        gone = wms[hit(wms)]
        for r in gone.to_dict("records"):
            k = (r["ITEM_SKUCODE"], r["FACILITY"])
            live_ledger[k] = live_ledger.get(k, 0) + int(r["WMS_FEASIBLE_QTY"])
        wms = wms[~hit(wms)].reset_index(drop=True)
    units = result.datasets["allocation_units"]
    kept = units[~hit(units)].reset_index(drop=True) if len(units) else units
    _apply_ledger_delta(result, units, kept)
    result.datasets["allocation_units"] = kept
    _resync_allocation_options(result, kept, run_id, allowed_windows=allowed_windows, reason=WMS_SHORTFALL_REASON)
    dropped = blocked.copy()
    dropped["WMS_STATUS"] = "DROPPED_OPTION"
    result.datasets["wms_dropped"] = dropped
    result.metrics["wms_dropped_options"] = len(bad)
    result.metrics["wms_dropped_units"] = int(dropped["BLOCKED_QTY"].sum())
    return wms, blocked.iloc[0:0]
_SIZE_BY_CODE = {code: size for size, code in SIZE_CODE.items()}

# ---------------------------------------------------------------------------
# Prepack swap (Kanishk, 2026-12-01; rules unchanged from run_prepack_swap.py and
# HOW_TO_RUN_PREPACK_ALLOCATION.md, which this pass supersedes for in-engine runs).
# ---------------------------------------------------------------------------
# One prepack is SIX units in a fixed ratio. This is a physical property of the box, not
# a size curve: it is never rebalanced, never partially shipped, never trimmed.
PREPACK_RATIO = {"S": 1, "M": 2, "L": 2, "XL": 1}
PREPACK_UNITS_PER_PACK = sum(PREPACK_RATIO.values())
# Pack contents by DEPTH, the <n> in a PP<n>- code (topwear / SnitchAllocEngine rule,
# 2026-12-17). Only depths listed here are ever shipped; a PP4 or PP16 code is skipped
# and counted in prepack_codes_unknown_depth, never sent as if it held S1 M2 L2 XL1.
PREPACK_RATIOS = {6: PREPACK_RATIO}
# Fresh: exactly this many packs per store x style, or none (topwear "strictly 2").
PREPACK_FRESH_PACKS = 2
# Fresh pack lines carry one loose XS and one loose XXL to complete the set.
PREPACK_FRESH_EDGE_UNITS = {"XS": 1, "XXL": 1}
# RPL (store_replen_prepack rule): at most this many packs, and no size above its cap.
PREPACK_RPL_MAX = 2
PREPACK_RPL_SIZE_CAP = {"XS": 3, "S": 6, "M": 6, "L": 6, "XL": 6, "XXL": 3}
PREPACK_CORE = tuple(PREPACK_RATIO)
# XS and XXL are never packed and never removed from a swapped line.
PREPACK_EDGE = tuple(s for s in SIZE_ORDER if s not in PREPACK_RATIO)
# Facility preference by store zone, as run_prepack_swap.py has used since 2026-11-18.
# OWN ZONE ONLY since 2026-12-17 (topwear rule): a pack from the other zone's warehouse
# landed on its own tiny SO next to the store's loose order and was dropped or rejected.
PREPACK_ZONE_PREFERENCE = {
    "NORTH": ("SAPL-NORTH-TAURU",),
    "SOUTH": ("SAPL-WH2", "SAPL-WH1"),
}
PREPACK_FACILITY_ZONE = {"SAPL-NORTH-TAURU": "NORTH", "SAPL-WH2": "SOUTH", "SAPL-WH1": "SOUTH"}
PREPACK_ALL_FACILITIES = ("SAPL-NORTH-TAURU", "SAPL-WH2", "SAPL-WH1")
PREPACK_CODE_PREFIX = "PP"
# A prepack code is PP<n>-<SKU_GROUP>-<suffix>.
#
# run_prepack_swap.py extracted the SKU group with the regex ^PP\d+-([A-Z0-9]+-\d+)-,
# which hard-codes the shape of a SKU group (alphanumeric, one dash, digits). That holds
# for today's codes and silently yields NOTHING for any group shaped differently -- a
# whole SKU dropping out of the swap with no error. Matching against the run's OWN SKU
# groups instead removes the assumption: a code belongs to group G when it begins
# "PP<digits>-G-". Same answer on current data, no format dependency.
_PREPACK_CODE_RE = re.compile(r"^PP(?P<depth>\d+)-(?P<rest>.+)$")


def prepack_depth_of(code: str) -> int:
    """The <n> in PP<n>-..., 0 when the code has none."""
    m = _PREPACK_CODE_RE.match(_text(code).upper())
    return int(m.group("depth")) if m else 0


def rpl_pack_count(core: Mapping[str, int], ratio: Mapping[str, int], available: int, depth: int) -> int:
    """Packs for an RPL line (topwear store_replen_prepack rule).

    max over sizes of ceil(need / units of that size in a pack); 1 for packs of 10+ units,
    else 2; +1 when any size needs 5+; never above PREPACK_RPL_MAX or what is available;
    dropped one at a time while any size would exceed its cap.
    """
    need = {sz: int(core.get(sz, 0)) for sz in ratio}
    if sum(need.values()) <= 0 or available <= 0:
        return 0
    n = max(math.ceil(need[sz] / ratio[sz]) for sz in ratio if ratio[sz])
    n = min(n, 1 if depth >= 10 else 2)
    if any(v >= 5 for v in need.values()):
        n += 1
    n = min(n, PREPACK_RPL_MAX, available)
    while n > 0 and any(ratio[sz] * n > PREPACK_RPL_SIZE_CAP.get(sz, 6) for sz in ratio):
        n -= 1
    return max(n, 0)


def _prepack_sku_of(code: str, known_skus: Mapping[str, str]) -> str:
    """The SKU group a prepack code belongs to, or "" when it belongs to none here.

    `known_skus` is keyed by group with the group as value; the longest matching group
    wins so "4BJE1-01" cannot shadow "4BJE1-01-SLIM" if both ever exist.
    """
    m = _PREPACK_CODE_RE.match(code)
    if not m:
        return ""
    rest = m.group("rest")
    best = ""
    for sku in known_skus:
        if rest.startswith(sku + "-") and len(sku) > len(best):
            best = sku
    return best


def _prepack_pack_count(core_units: int, cap: int) -> int:
    """Packs for a line holding `core_units` S+M+L+XL units.

    Closest whole multiple of six with TIES ROUNDING UP -- 9 units becomes 2 packs, not 1.
    That is Kanishk's rule and it is why the swap can ship more units than were allocated;
    the overshoot is reconciled against the ledger by the caller.
    """
    packs = int(math.floor(core_units / PREPACK_UNITS_PER_PACK + 0.5))
    return min(packs, cap) if cap > 0 else packs


def apply_prepack_swap(
    wms_mapping: pd.DataFrame, allocation_units: pd.DataFrame, sources: Mapping[str, pd.DataFrame],
    config: RunConfig, run_id: str, spec: CategorySpec = JEANS,
    store_info: pd.DataFrame | None = None, run_as_of_ts: Any = None, mode: str = "FRESH",
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame], dict, dict, dict]:
    """Replace the loose S/M/L/XL of every (store, prepack-SKU) line with prepacks.

    TOPWEAR RULES since 2026-12-17 (SnitchAllocEngine web/template.html buildLine /
    freshPool, engine/sql/pp_codes.sql). These supersede the bullets further down where
    they disagree:
      * a code is sendable when Unicommerce shows INVENTORY >= 1 (its free quantity), its
        PP<n> depth has known contents (PREPACK_RATIOS), and its facility is in the
        store's OWN zone (North: SAPL-NORTH-TAURU; South: SAPL-WH2 then SAPL-WH1);
      * packs per style x zone are capped at AV_MASTER_HTMBASE.PREPACK_SETS when the
        snapshot carries it, and only codes at that style's PREPACK_DEPTH are used;
      * FRESH (mode="FRESH"): exactly PREPACK_FRESH_PACKS packs, or none -- and only when
        the line already has a loose XS and XXL, which are cut to 1 each (2 x S1 M2 L2 XL1
        + XS1 + XXL1 = 14 units). All loose S/M/L/XL of a served line is replaced;
      * RPL (mode="RPL"): rpl_pack_count(); the loose S/M/L/XL above the packs stays.

    Returns (wms_mapping, allocation_units, frames, metrics, prepack_sizes, prepack_units).

    This is `run_prepack_swap.py` moved inside the engine so it runs BEFORE the facility
    minimum instead of after the CSVs are written. The business rules are unchanged:

      * 1 pack = 6 units, S1 M2 L2 XL1; packs = closest multiple of 6, ties UP;
      * at most `config.prepack_cap` packs per SKU per store (default 3);
      * XS and XXL are never removed -- they stay loose on the same line;
      * codes come from the run's own Unicommerce snapshot, INVENTORY == 1, inside the
        allowed facilities. **The fresh pull is what decides reuse** (Kanishk,
        2026-12-01): a code handed out days ago that still reads INVENTORY = 1 was never
        actually dispatched and is available again. Only codes handed out within
        `config.prepack_reuse_hours` (default 24) are held back, because the pull may not
        yet reflect an order placed hours ago; `config.prepack_used_codes` is a separate
        unconditional blocklist;
      * when stock is short the lines are served in TARGET_RANK order and the unserved
        part of a line stays loose;
      * cp per pack = the line's loose SP x 6.

    Pack rows do NOT enter `wms_mapping`. They are returned in the `prepack_allocation`
    frame -- the separate sheet Kanishk asked for -- which is also what makes the facility
    minimum downstream see loose units only, with no special case of its own.

    `prepack_sizes` maps (BRANCH_CODE, SKU_GROUP) -> the sizes a pack delivers, so the
    window tests downstream can count them; `prepack_units` maps the same key to the pack
    unit count, so EFFECTIVE_DEPTH keeps meaning what the store receives.

    `store_info` carries BRANCH_CODE, STORE_NAME, ZONE and TARGET_RANK. It is a separate
    argument because `allocation_units` -- and therefore `wms_mapping`, which is built
    from it -- carries NEITHER zone nor target rank: the unit rows are
    `{**event_base, WAREHOUSE_LOCATION, SIZE, ALLOCATED_QTY}` and event_base stops at the
    depth columns. Without it the service order and the facility preference would both be
    silently arbitrary, which is the kind of defect that produces a plausible-looking
    wrong answer rather than an error.
    """
    empty_metrics = {"prepack_lines_considered": 0, "prepack_lines_served": 0,
                     "prepack_lines_short": 0, "prepack_lines_capped": 0,
                     "prepack_packs_allocated": 0, "prepack_units_allocated": 0,
                     "prepack_loose_units_released": 0, "prepack_rounding_overshoot_units": 0,
                     "prepack_skus_in_scope": 0, "prepack_codes_usable": 0,
                     "prepack_codes_unknown_depth": 0}
    if not len(wms_mapping) or "unicommerce" not in sources:
        return wms_mapping, allocation_units, {}, empty_metrics, {}, {}

    cap = int(config.prepack_cap or 0)
    allowed_facilities = (tuple(config.prepack_facilities) if config.prepack_facilities
                          else PREPACK_ALL_FACILITIES)
    blocked_codes = {normalize_sku(c) for c in (config.prepack_used_codes or ())}
    # Codes handed out too recently for the inventory pull to be trusted about them.
    # Everything older is decided by INVENTORY = 1 alone, which is the point of the rule:
    # a code that is still in stock was never dispatched, so it is free again.
    reuse_hours = int(getattr(config, "prepack_reuse_hours", 24) or 0)
    now_ts = pd.Timestamp(run_as_of_ts) if run_as_of_ts is not None else pd.Timestamp.now(tz="Asia/Kolkata")
    recent_codes: set[str] = set()
    if reuse_hours > 0:
        cutoff = now_ts - pd.Timedelta(hours=reuse_hours)
        for code, stamp in (getattr(config, "prepack_code_last_used", None) or {}).items():
            when = pd.to_datetime(stamp, errors="coerce", utc=False)
            if pd.isna(when):
                # An unparseable timestamp is treated as "just used". Reusing a code we
                # cannot date is the expensive mistake here: the box is either already on
                # a truck or it is not, and guessing wrong double-allocates it.
                recent_codes.add(normalize_sku(code))
                continue
            if when.tzinfo is None and cutoff.tzinfo is not None:
                when = when.tz_localize(cutoff.tz)
            elif when.tzinfo is not None and cutoff.tzinfo is None:
                when = when.tz_localize(None)
            if when >= cutoff:
                recent_codes.add(normalize_sku(code))
    held_back = blocked_codes | recent_codes

    wms = wms_mapping.copy().reset_index(drop=True)
    wms["SKU_GROUP"] = wms["SKU_GROUP"].map(normalize_sku)

    # ---- the code pool, from this run's own snapshot
    #
    # Built AFTER the WMS frame because a code's SKU group is resolved by matching the
    # run's own groups, not by assuming the code's shape (see _prepack_sku_of). Only
    # groups this run is actually shipping can be prepacked, so nothing is lost by it.
    allocation_skus = {s: s for s in set(wms["SKU_GROUP"]) if s}
    uni = sources["unicommerce"].copy()
    uni["ITEM_SKUCODE"] = uni["ITEM_SKUCODE"].map(normalize_sku)
    uni["FACILITY"] = uni["FACILITY"].map(normalize_sku)
    uni["INVENTORY"] = pd.to_numeric(uni["INVENTORY"], errors="coerce").fillna(0).astype(int)
    packs = uni[uni["ITEM_SKUCODE"].str.startswith(PREPACK_CODE_PREFIX)].copy()
    if not len(packs):
        return wms_mapping, allocation_units, {}, empty_metrics, {}, {}
    packs["SKU_GROUP"] = packs["ITEM_SKUCODE"].map(lambda c: _prepack_sku_of(c, allocation_skus))
    packs = packs[packs["SKU_GROUP"].astype(bool)]
    if not len(packs):
        return wms_mapping, allocation_units, {}, empty_metrics, {}, {}
    # INVENTORY is Unicommerce's FREE quantity (blocked / open-sale stock is already out
    # of it), so >= 1 is "can be ordered". It was == 1, which skipped a code reading 2.
    packs["DEPTH"] = packs["ITEM_SKUCODE"].map(prepack_depth_of)
    unknown_depth = int(((packs["INVENTORY"] >= 1) & ~packs["DEPTH"].isin(list(PREPACK_RATIOS))).sum())
    in_stock = packs[(packs["INVENTORY"] >= 1) & packs["DEPTH"].isin(list(PREPACK_RATIOS))]
    pool = in_stock[in_stock["FACILITY"].isin(allowed_facilities)].drop_duplicates("ITEM_SKUCODE").copy()
    pool["ZONE"] = pool["FACILITY"].map(PREPACK_FACILITY_ZONE).fillna("")
    # The warehouse master's own count of sendable packs, per style x zone, at the style's
    # pack depth (topwear: min(PREPACK_SETS, live codes)). Absent on older snapshots: no cap.
    wh_src = sources.get("warehouse_stock")
    sets_cap: dict[tuple, int] = {}
    depth_of_style: dict[tuple, int] = {}
    if wh_src is not None and len(wh_src) and "PREPACK_SETS" in wh_src.columns:
        w = wh_src.assign(SKU_GROUP=wh_src["SKU_GROUP"].map(normalize_sku),
                          ZONE=wh_src["WAREHOUSE_LOCATION"].map(normalize_token),
                          SETS=pd.to_numeric(wh_src["PREPACK_SETS"], errors="coerce").fillna(0),
                          DEP=pd.to_numeric(wh_src.get("PREPACK_DEPTH", 0), errors="coerce").fillna(0))
        for r in w.groupby(["SKU_GROUP", "ZONE"]).agg(SETS=("SETS", "sum"), DEP=("DEP", "max")).reset_index().itertuples():
            sets_cap[(r.SKU_GROUP, r.ZONE)] = int(r.SETS)
            depth_of_style[(r.SKU_GROUP, r.ZONE)] = int(r.DEP)
        def _keep(row) -> bool:
            k = (row["SKU_GROUP"], row["ZONE"])
            dep = depth_of_style.get(k, 0)
            return k in sets_cap and sets_cap[k] > 0 and (dep == 0 or dep == int(row["DEPTH"]))
        pool = pool[pool.apply(_keep, axis=1)] if len(pool) else pool
    usable = pool[~pool["ITEM_SKUCODE"].isin(held_back)]

    # Zone, rank and store name come from store_info, never from the WMS frame -- see the
    # docstring. Missing values are tolerated and fall back to a neutral order rather than
    # raising: a store the priority frame does not rank still ships, just last.
    info = (store_info.copy() if store_info is not None and len(store_info)
            else pd.DataFrame(columns=["BRANCH_CODE", "STORE_NAME", "ZONE", "TARGET_RANK"]))
    for col, default in (("STORE_NAME", ""), ("ZONE", ""), ("TARGET_RANK", 999999)):
        if col not in info.columns:
            info[col] = default
    info["BRANCH_CODE"] = info["BRANCH_CODE"].map(normalize_branch) if len(info) else info.get("BRANCH_CODE")
    info = info.drop_duplicates("BRANCH_CODE").set_index("BRANCH_CODE")
    zone_of = info["ZONE"].to_dict()
    rank_of = info["TARGET_RANK"].to_dict()
    name_of = info["STORE_NAME"].to_dict()
    prepack_skus = sorted(set(wms["SKU_GROUP"]) & set(usable["SKU_GROUP"]))
    if not prepack_skus:
        return (wms_mapping, allocation_units, {},
                {**empty_metrics, "prepack_codes_unknown_depth": unknown_depth}, {}, {})
    # Codes per (SKU, facility), handed out in sorted order so a re-run of the same
    # snapshot produces the same codes -- the register depends on that being stable.
    stock: dict[str, dict[str, list[str]]] = {
        sku: {fac: sorted(usable.loc[(usable["SKU_GROUP"] == sku) & (usable["FACILITY"] == fac),
                                     "ITEM_SKUCODE"]) for fac in allowed_facilities}
        for sku in prepack_skus}
    if sets_cap:
        for sku in prepack_skus:
            for zone, facs in PREPACK_ZONE_PREFERENCE.items():
                cap_left = sets_cap.get((sku, zone), 0)
                for fac in facs:
                    keep_n = max(0, min(len(stock[sku].get(fac, [])), cap_left))
                    if fac in stock[sku]:
                        stock[sku][fac] = stock[sku][fac][:keep_n]
                    cap_left -= keep_n
    codes_at_start = {sku: sum(len(v) for v in stock[sku].values()) for sku in prepack_skus}

    def available_in(sku: str, preference: Sequence[str]) -> int:
        return sum(len(stock.get(sku, {}).get(f, [])) for f in preference)

    def take_code(sku: str, preference: Sequence[str]) -> tuple[str, str] | None:
        for fac in preference:
            if stock.get(sku, {}).get(fac):
                return stock[sku][fac].pop(0), fac
        return None

    # ---- one line = (store, prepack SKU), served in TARGET_RANK order
    scope = wms[wms["SKU_GROUP"].isin(prepack_skus)]
    qty_by_size = (scope.pivot_table(index=["BRANCH_CODE", "SKU_GROUP"], columns="SIZE",
                                     values="WMS_FEASIBLE_QTY", aggfunc="sum", fill_value=0)
                   .reindex(columns=list(SIZE_ORDER), fill_value=0))
    meta = scope.groupby(["BRANCH_CODE", "SKU_GROUP"]).agg(
        SHORT_NAME=("STORE_SHORT_NAME", "first"), SP=("SP", "first"))
    branches = meta.index.get_level_values("BRANCH_CODE")
    meta["STORE_NAME"] = [_text(name_of.get(b, "")) or _text(s)
                          for b, s in zip(branches, meta["SHORT_NAME"])]
    meta["ZONE"] = [_text(zone_of.get(b, "")) for b in branches]
    meta["TARGET_RANK"] = [pd.to_numeric(rank_of.get(b, 999999), errors="coerce") for b in branches]
    meta["TARGET_RANK"] = meta["TARGET_RANK"].fillna(999999).astype(int)
    meta = meta.drop(columns=["SHORT_NAME"])
    # A line can be sourced from several facilities; prefer the one holding most of its
    # units so the pack ships with the bulk of the order.
    facility_units = (scope.groupby(["BRANCH_CODE", "SKU_GROUP", "FACILITY"])["WMS_FEASIBLE_QTY"].sum()
                      .reset_index()
                      .sort_values(["BRANCH_CODE", "SKU_GROUP", "WMS_FEASIBLE_QTY", "FACILITY"],
                                   ascending=[True, True, False, True]))
    meta["MAIN_FACILITY"] = facility_units.drop_duplicates(["BRANCH_CODE", "SKU_GROUP"]).set_index(
        ["BRANCH_CODE", "SKU_GROUP"])["FACILITY"]
    lines = qty_by_size.join(meta).reset_index()
    lines["CORE_UNITS"] = lines[list(PREPACK_CORE)].sum(axis=1).astype(int)
    is_rpl = str(mode).upper() == "RPL"
    lines["PACKS_BY_ROUNDING"] = lines["CORE_UNITS"].map(lambda u: _prepack_pack_count(int(u), 0))
    if is_rpl:
        # Availability is applied per line below; this is the need-only figure.
        lines["PACKS_WANTED"] = [rpl_pack_count({s: int(getattr(r, s)) for s in PREPACK_CORE}, PREPACK_RATIO,
                                                PREPACK_RPL_MAX, PREPACK_UNITS_PER_PACK) for r in lines.itertuples()]
    else:
        # Topwear fresh: 2 packs or none, and only for a line that already carries the
        # loose XS and XXL the pack lacks ("complete set or no line").
        lines["PACKS_WANTED"] = [PREPACK_FRESH_PACKS if (int(r.CORE_UNITS) > 0 and int(r.XS) >= 1 and int(r.XXL) >= 1)
                                 else 0 for r in lines.itertuples()]
    lines["CAPPED"] = lines["PACKS_BY_ROUNDING"] > lines["PACKS_WANTED"]
    lines["ROUNDING_TIE"] = (lines["CORE_UNITS"] % PREPACK_UNITS_PER_PACK) == (PREPACK_UNITS_PER_PACK // 2)
    lines = lines.sort_values(["TARGET_RANK", "BRANCH_CODE", "SKU_GROUP"], kind="mergesort")

    allocated_rows: list[dict] = []
    served: dict[tuple, int] = {}
    remainder: dict[tuple, dict[str, int]] = {}
    for line in lines.itertuples():
        key = (line.BRANCH_CODE, line.SKU_GROUP)
        zone_order = PREPACK_ZONE_PREFERENCE.get(_text(line.ZONE).upper(), ())
        preference = [f for f in zone_order if f in allowed_facilities]
        if line.MAIN_FACILITY in preference:
            preference = [line.MAIN_FACILITY] + [f for f in preference if f != line.MAIN_FACILITY]
        given = 0
        wanted = int(line.PACKS_WANTED)
        have = available_in(line.SKU_GROUP, preference)
        if is_rpl:
            wanted = min(wanted, have)
        elif have < wanted:
            wanted = 0                     # fresh: strictly 2, never 1
        for _ in range(wanted):
            got = take_code(line.SKU_GROUP, preference)
            if got is None:
                break
            code, facility = got
            allocated_rows.append({
                "RUN_ID": run_id, "BRANCH_CODE": line.BRANCH_CODE, "STORE_NAME": line.STORE_NAME,
                "SKU_GROUP": line.SKU_GROUP, "ITEM_SKUCODE": code, "QTY": 1,
                "UNITS": PREPACK_UNITS_PER_PACK, "CP": round(float(line.SP or 0) * PREPACK_UNITS_PER_PACK, 2),
                "FACILITY": facility, "TARGET_RANK": line.TARGET_RANK,
                "PACK_SIZES": "-".join(s for s in SIZE_ORDER if s in PREPACK_RATIO),
                # The register is built from this column: it is what lets the NEXT run
                # decide whether this code is old enough to hand out again.
                "USED_AT": now_ts.isoformat()})
            given += 1
        served[key] = given
        if is_rpl:
            # RPL keeps the loose S/M/L/XL the packs did not cover; XS/XXL untouched.
            remainder[key] = {s: max(0, int(getattr(line, s)) - given * PREPACK_RATIO[s]) for s in PREPACK_CORE}
        else:
            # Fresh: the packs replace every loose S/M/L/XL; XS and XXL are cut to 1 each.
            remainder[key] = {s: 0 for s in PREPACK_CORE}
            if given:
                remainder[key].update(PREPACK_FRESH_EDGE_UNITS)
    lines["PACKS_GIVEN"] = [served.get((b, s), 0) for b, s in zip(lines["BRANCH_CODE"], lines["SKU_GROUP"])]
    lines["SHORT"] = lines["PACKS_GIVEN"] < lines["PACKS_WANTED"]

    # ---- rewrite the WMS frame: swapped core rows go, remainders shrink, edges stay
    keep = np.ones(len(wms), dtype=bool)
    new_qty = wms["WMS_FEASIBLE_QTY"].astype(int).copy()
    remainder_left: dict[tuple, int] = {}
    # Units taken off the WMS frame, by (store, sku, size). Accumulated HERE, as each row
    # is cut, rather than by diffing the before and after frames afterwards: the after
    # frame has had rows removed, so position no longer lines up with the input and a
    # positional re-read would attribute one row's loss to another row's key.
    released_by_key: dict[tuple, int] = {}

    def release(store: str, sku: str, size: str, qty: int) -> None:
        if qty > 0:
            released_by_key[(store, sku, size)] = released_by_key.get((store, sku, size), 0) + qty

    for idx, row in enumerate(wms.to_dict("records")):
        sku = row["SKU_GROUP"]
        if sku not in prepack_skus:
            continue
        key = (row["BRANCH_CODE"], sku)
        if served.get(key, 0) == 0:
            continue                       # no pack available: the line is left as it was
        if row["SIZE"] in PREPACK_EDGE and (is_rpl or row["SIZE"] not in remainder[key]):
            continue                       # RPL never touches XS/XXL
        before = int(row["WMS_FEASIBLE_QTY"])
        rem_key = (row["BRANCH_CODE"], sku, row["SIZE"])
        left = remainder_left.setdefault(rem_key, int(remainder[key].get(row["SIZE"], 0)))
        take = min(before, left)
        if take > 0:
            new_qty.iloc[idx] = take
            remainder_left[rem_key] = left - take
            release(row["BRANCH_CODE"], sku, row["SIZE"], before - take)
        else:
            keep[idx] = False
            release(row["BRANCH_CODE"], sku, row["SIZE"], before)
    wms["WMS_FEASIBLE_QTY"] = new_qty
    swapped_wms = wms[keep].copy()

    # ---- the same cut applied to allocation_units, so the two frames agree

    units = allocation_units.copy()
    if len(units):
        units["SKU_GROUP"] = units["SKU_GROUP"].map(normalize_sku)
        remaining = dict(released_by_key)
        new_alloc = units["ALLOCATED_QTY"].astype(int).copy()
        unit_keep = np.ones(len(units), dtype=bool)
        for idx, row in enumerate(units.to_dict("records")):
            key = (row["BRANCH_CODE"], row["SKU_GROUP"], row["SIZE"])
            owed = remaining.get(key, 0)
            if owed <= 0:
                continue
            cut = min(owed, int(row["ALLOCATED_QTY"]))
            remaining[key] = owed - cut
            new_alloc.iloc[idx] = int(row["ALLOCATED_QTY"]) - cut
            if new_alloc.iloc[idx] <= 0:
                unit_keep[idx] = False
        units["ALLOCATED_QTY"] = new_alloc
        units = units[unit_keep].copy()

    # ---- frames and metrics
    allocation_frame = pd.DataFrame(allocated_rows, columns=[
        "RUN_ID", "BRANCH_CODE", "STORE_NAME", "SKU_GROUP", "ITEM_SKUCODE", "QTY", "UNITS",
        "CP", "FACILITY", "TARGET_RANK", "PACK_SIZES", "USED_AT"])
    audit = lines.rename(columns={"SP": "LOOSE_SP"}).copy()
    audit["RUN_ID"] = run_id
    audit["PREPACK_UNITS"] = audit["PACKS_GIVEN"] * PREPACK_UNITS_PER_PACK
    audit["LOOSE_REMAINDER_UNITS"] = [sum(remainder.get((b, s), {}).values())
                                      for b, s in zip(audit["BRANCH_CODE"], audit["SKU_GROUP"])]
    audit["CP_PER_PACK"] = (audit["LOOSE_SP"].astype(float) * PREPACK_UNITS_PER_PACK).round(2)
    given_by_sku = allocation_frame.groupby("SKU_GROUP").size().to_dict() if len(allocation_frame) else {}
    stock_frame = pd.DataFrame([{
        "RUN_ID": run_id, "SKU_GROUP": sku,
        "CODES_IN_STOCK_ALLOWED_FACILITIES": int((pool["SKU_GROUP"] == sku).sum()),
        # Split, because the two reasons mean different things operationally: a blocked
        # code is gone for good, a recently-used one comes back tomorrow.
        "CODES_HELD_BACK_RECENTLY_USED": int(pool.loc[pool["SKU_GROUP"] == sku, "ITEM_SKUCODE"].isin(recent_codes).sum()),
        "CODES_REMOVED_BLOCKLISTED": int(pool.loc[pool["SKU_GROUP"] == sku, "ITEM_SKUCODE"].isin(blocked_codes).sum()),
        "CODES_USABLE": codes_at_start[sku],
        "PACKS_WANTED": int(lines.loc[lines["SKU_GROUP"] == sku, "PACKS_WANTED"].sum()),
        "PACKS_GIVEN": int(given_by_sku.get(sku, 0)),
        "CODES_LEFT": sum(len(v) for v in stock[sku].values()),
        "UNITS_IN_PACKS": int(given_by_sku.get(sku, 0)) * PREPACK_UNITS_PER_PACK,
        "IN_STOCK_AT_OTHER_FACILITIES": int(((in_stock["SKU_GROUP"] == sku)
                                             & (~in_stock["FACILITY"].isin(allowed_facilities))).sum()),
    } for sku in prepack_skus])

    packs_given = int(len(allocation_frame))
    pack_units_total = packs_given * PREPACK_UNITS_PER_PACK
    loose_released = int(sum(released_by_key.values()))
    metrics = {
        "prepack_lines_considered": int(len(lines)),
        "prepack_lines_served": int((lines["PACKS_GIVEN"] > 0).sum()),
        "prepack_lines_short": int(lines["SHORT"].sum()),
        "prepack_lines_capped": int(lines["CAPPED"].sum()),
        "prepack_packs_allocated": packs_given,
        "prepack_units_allocated": pack_units_total,
        "prepack_loose_units_released": loose_released,
        # Ties round UP, so the packs can carry more units than the loose curve held. This
        # is the figure to watch: it is stock leaving the warehouse that the allocation
        # loop never planned, and it is why the swap cannot be a pure relabelling.
        "prepack_rounding_overshoot_units": pack_units_total - loose_released,
        "prepack_skus_in_scope": len(prepack_skus),
        "prepack_codes_usable": int(len(usable)),
        # In stock but a pack size whose contents are not defined (PP4, PP16, ...): skipped.
        "prepack_codes_unknown_depth": unknown_depth,
        "prepack_mode": "RPL" if is_rpl else "FRESH",
        # Split so a run can see how much of the pool the 24-hour guard cost it, as
        # against codes that are gone for good.
        "prepack_codes_held_back_recent": int(pool["ITEM_SKUCODE"].isin(recent_codes).sum()),
        "prepack_codes_blocklisted": int(pool["ITEM_SKUCODE"].isin(blocked_codes).sum()),
        # Codes handed out by an earlier run that are back in stock today and were reused.
        # The whole point of the rule: that order was never placed, so the box is free.
        "prepack_codes_reused_still_in_stock": int(
            pool.loc[~pool["ITEM_SKUCODE"].isin(held_back), "ITEM_SKUCODE"]
            .isin(set(getattr(config, "prepack_code_last_used", None) or {})).sum()),
        "prepack_reuse_hours": reuse_hours,
        "prepack_cap": cap,
        "prepack_facilities": "|".join(allowed_facilities),
    }
    sizes_map = {(r["BRANCH_CODE"], r["SKU_GROUP"]): PREPACK_CORE for r in allocated_rows}
    units_map: dict[tuple, int] = {}
    for r in allocated_rows:
        k = (r["BRANCH_CODE"], r["SKU_GROUP"])
        units_map[k] = units_map.get(k, 0) + PREPACK_UNITS_PER_PACK
    frames = {"prepack_allocation": allocation_frame, "prepack_line_audit": audit,
              "prepack_sku_stock": stock_frame}
    return swapped_wms, units, frames, metrics, sizes_map, units_map


def _pack_units_by_facility(packs: pd.DataFrame | None) -> dict[tuple, int]:
    """{(BRANCH_CODE, FACILITY): units shipped in packs}, from prepack_allocation."""
    if packs is None or not len(packs):
        return {}
    units = pd.to_numeric(packs.get("UNITS", PREPACK_UNITS_PER_PACK), errors="coerce").fillna(0)
    grouped = units.groupby([packs["BRANCH_CODE"].map(normalize_branch), packs["FACILITY"].map(normalize_sku)]).sum()
    return {k: int(v) for k, v in grouped.items()}


def _window_survives(sizes: Iterable[str], allowed_windows: Sequence[Sequence[str]] = SIZE_WINDOWS) -> bool:
    """Do these sizes still contain a complete approved window?

    The allocation loop judged the size curve at REGION level and never saw facilities,
    so a curve that was valid when it was built can be split across two facilities. This
    is the test that did not exist before: after removing one facility's lines, do the
    sizes still reaching the store from everywhere else cover one of the six approved
    windows end to end? A window needs every one of its sizes present -- the same >=1 rule
    build_size_curve applies -- so a gap anywhere inside it disqualifies it.

    ``allowed_windows`` is the run's selection, not the module constant: a run that
    excluded a window must not be rescued by it here, or the facility-minimum cascade
    would keep an order the allocation loop was never allowed to build.
    """
    present = {s for s in sizes}
    return any(all(size in present for size in window) for window in allowed_windows)


# A top-up adds at most this many units to any one WMS line (one SKU-size at one
# facility). It used to put the whole shortfall on the first line with stock, which is how
# one size reached 13 units at a store (2026-12-14).
TOPUP_MAX_PER_LINE = 1


def spread_topup_plan(lines, need: int, headroom, max_per_line: int = TOPUP_MAX_PER_LINE) -> tuple[list, int]:
    """Round-robin top-up: one unit per line per round, each line capped at +max_per_line.

    `lines` is [(idx, key, cat_key)], `headroom(key, cat_key)` the units still free.
    -> ([(idx, key, cat_key, take)], need_left). Nothing is applied here.
    """
    added = {i: 0 for i, _, _ in lines}
    free = {(k, c): int(headroom(k, c)) for _, k, c in lines}
    for _ in range(max_per_line):
        for idx, key, cat_key in lines:
            if need <= 0:
                break
            if added[idx] < max_per_line and free[(key, cat_key)] > 0:
                added[idx] += 1; free[(key, cat_key)] -= 1; need -= 1
        if need <= 0:
            break
    plan = [(i, k, c, added[i]) for i, k, c in lines if added[i] > 0]
    return plan, need


def apply_facility_minimum_order(
    wms_mapping: pd.DataFrame, allocation_units: pd.DataFrame, live_ledger: Mapping[tuple, int],
    run_id: str, spec: CategorySpec = JEANS, max_iterations: int = 5,
    catalogue_ledger: Mapping[tuple, int] | None = None,
    minimum_units: int | None = None,
    allowed_windows: Sequence[Sequence[str]] = SIZE_WINDOWS,
    prepack_sizes: Mapping[tuple, Sequence[str]] | None = None,
    mode: str = "TOPUP",
    prepack_units_by_facility: Mapping[tuple, int] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    """Enforce the per-(store, facility) minimum order, after WMS mapping.

    Returns (wms_mapping, allocation_units, audit, metrics). Both frames come back
    adjusted so every downstream artefact and every reconciliation gate agrees -- adjusting
    only the WMS frame would break WMS_PLANNED_RECONCILIATION and the legacy order check,
    and hard rule 4 would then block all operational output.

    Order of operations is deliberate and is NOT the order the rule was described in:
    trims run before top-ups, because a trim releases live units that a later top-up can
    then consume. Topping up first spends stock that the trim would have freed anyway.

    The cascade is real but shallow: trimming one facility's order can pull a SKU group
    out of another facility, which can drop THAT order below the minimum. Measured on the
    2026-10-01 trousers run it settles in 3 passes, so the loop runs to a fixed point with
    a cap rather than assuming a single pass is enough.
    """
    # The RUN may override the category's threshold. None keeps the spec's value, which
    # is what every existing caller passes by omitting the argument.
    #
    # This read is why the gate below is not enough on its own: patching only the caller
    # would work for "off" (gate false, pass skipped) and be SILENTLY IGNORED for any
    # other value -- a run asking for 20 would get 15 and record 20 in its own
    # CONFIG_JSON. Wrong and self-certifying is the worst failure available here.
    minimum = int((minimum_units if minimum_units is not None
                   else getattr(spec, "minimum_facility_order_units", 0)) or 0)
    # Deliberately NOT overridden: the top-up floor is a different number and nothing
    # offers to change it per run.
    floor = int(getattr(spec, "facility_order_topup_floor", 0) or 0)
    if str(mode).upper() == "REMOVE":
        floor = minimum  # every order under the minimum is trimmed; nothing is topped up
    empty_audit = pd.DataFrame(columns=[
        "RUN_ID", "ITERATION", "BRANCH_CODE", "FACILITY", "ACTION", "UNITS_BEFORE",
        "UNITS_AFTER", "UNITS_DELTA", "SKU_GROUPS", "REASON"])
    # Named for WHICH UNITS they count, not which case fired, because the two do not
    # line up: a Case 2 order contributes its own units to _small_orders AND its orphaned
    # siblings to _cascade. The per-case view is wms_minimum_order_audit.ACTION; these
    # two were briefly called _case1/_case2, which read as a per-case split and was not.
    metrics = {"facility_orders_below_minimum": 0, "units_trimmed_small_orders": 0,
               "units_trimmed_cascade": 0, "units_topped_up": 0,
               "units_trimmed_failed_topup": 0, "orders_left_below_minimum": 0,
               "facility_minimum_iterations": 0}
    if minimum <= 0 or not len(wms_mapping):
        return wms_mapping, allocation_units, empty_audit, metrics

    wms = wms_mapping.copy().reset_index(drop=True)
    wms["_KEEP"] = True
    ledger = {k: int(v) for k, v in live_ledger.items()}
    # A top-up unit has to be free in BOTH systems. The live ledger says the facility
    # physically holds it; the catalogue ledger says the allocation loop has not already
    # promised it to another store. They are different systems and genuinely disagree --
    # Unicommerce can hold units AV_MASTER_HTMBASE does not know about -- so taking the
    # live figure alone drives stock_ledger_end negative and trips NO_NEGATIVE_STOCK.
    # Capping by the smaller of the two is the conservative, correct reading.
    catalogue = {k: int(v) for k, v in (catalogue_ledger or {}).items()}
    use_catalogue = bool(catalogue)
    audit_rows: list[dict] = []

    # The minimum-order test counts LOOSE UNITS ONLY (Kanishk, 2026-12-01, restated after
    # the first implementation counted packs as well).
    #
    # Prepack units play NO part in the unit total. A facility sending 15 loose units to a
    # store is fine whatever else it packs, and a facility sending fewer is trimmed or
    # topped up whatever else it packs. Packs are never rows in this frame, so they are
    # never trimmed and never topped up -- which is what makes "loose units only" the
    # whole rule here rather than half of one.
    #
    # Where packs DO count is the size question, not the unit question: `prepack_sizes`
    # below feeds the window-survival test, so a line whose S/M/L/XL ship inside a pack
    # still reads as covering those sizes. "Units in prepack will have no role in total
    # count, it will have role in total sizes gone."
    #
    # Consequence, accepted: a line whose whole core went into packs leaves 2 loose units
    # (XS and XXL), which is under the floor, so those edges are trimmed. The window
    # survives on the pack's own four sizes, so the trim stays Case 1 and does not cascade.
    # SUPERSEDED 2026-12-17 (Praveen: use the topwear rules). Topwear counts a pack at its
    # depth -- one PP6 is 6 units -- in the 15-unit store x facility test, the same as the
    # SO filter does. Counting loose only meant an order of 2 packs + 3 loose (15 units)
    # was trimmed as a 3-unit order. `prepack_units_by_facility` = {(store, facility): units}.
    pack_units = {(normalize_branch(k[0]), normalize_sku(k[1])): int(v)
                  for k, v in (prepack_units_by_facility or {}).items()}

    def order_totals(frame: pd.DataFrame) -> pd.Series:
        live = frame[frame["_KEEP"]]
        loose = (live.groupby(["BRANCH_CODE", "FACILITY"])["WMS_FEASIBLE_QTY"].sum()
                 if len(live) else pd.Series(dtype=int))
        if not pack_units:
            return loose
        out = loose.to_dict()
        # Only onto orders that have loose lines: a pack-only order has nothing here to
        # trim or top up, and the SO's own 15-unit filter (packs at depth) decides it.
        for k, u in pack_units.items():
            if k in out:
                out[k] = out[k] + u
        return pd.Series(out, dtype="int64")

    # Sizes a store is already receiving for a SKU inside a prepack. A pack is one line
    # with one PP code and never enters this frame, but it physically delivers S/M/L/XL,
    # so the window test has to count them (Kanishk, 2026-12-01). Without this every
    # pack-converted line reads as having no sizes and the cascade trims its loose
    # remainder away -- the store would lose the XS and XXL that complete its window.
    pack_sizes = {k: set(v) for k, v in (prepack_sizes or {}).items()}

    def sizes_elsewhere(store: str, sku: str, facility: str) -> set:
        m = (wms["_KEEP"] & wms["BRANCH_CODE"].eq(store) & wms["SKU_GROUP"].eq(sku)
             & wms["FACILITY"].ne(facility))
        return set(wms.loc[m, "SIZE"]) | pack_sizes.get((store, sku), set())

    def release(idx) -> None:
        """Return trimmed units to the live ledger so a later top-up can use them."""
        for row in wms.loc[idx].to_dict("records"):
            key = (row["ITEM_SKUCODE"], row["FACILITY"])
            ledger[key] = ledger.get(key, 0) + int(row["WMS_FEASIBLE_QTY"])

    for iteration in range(1, max_iterations + 1):
        totals = order_totals(wms)
        short = sorted((k for k, q in totals.items() if q < minimum), key=lambda k: (k[0], k[1]))
        if not short:
            break
        metrics["facility_minimum_iterations"] = iteration
        if iteration == 1:
            metrics["facility_orders_below_minimum"] = len(short)
        progressed = False

        # --- TRIM first: anything under the floor, so its units are freed for top-ups ---
        for store, facility in short:
            qty = int(totals.get((store, facility), 0))
            if qty >= floor or qty == 0:
                continue
            own = wms.index[wms["_KEEP"] & wms["BRANCH_CODE"].eq(store) & wms["FACILITY"].eq(facility)]
            if not len(own):
                continue
            skus = sorted(set(wms.loc[own, "SKU_GROUP"]))
            release(own); wms.loc[own, "_KEEP"] = False; progressed = True
            case2_units, case2_skus = 0, []
            for sku in skus:
                # Only the SKU GROUP whose curve broke comes out of the other facilities.
                # The rest of that store's order there is untouched.
                if _window_survives(sizes_elsewhere(store, sku, facility), allowed_windows):
                    continue
                other = wms.index[wms["_KEEP"] & wms["BRANCH_CODE"].eq(store) & wms["SKU_GROUP"].eq(sku)]
                if not len(other):
                    continue
                case2_units += int(wms.loc[other, "WMS_FEASIBLE_QTY"].sum())
                case2_skus.append(sku)
                release(other); wms.loc[other, "_KEEP"] = False
            metrics["units_trimmed_small_orders"] += qty
            metrics["units_trimmed_cascade"] += case2_units
            audit_rows.append({
                "RUN_ID": run_id, "ITERATION": iteration, "BRANCH_CODE": store, "FACILITY": facility,
                "ACTION": "TRIMMED_CASE2_CASCADE" if case2_skus else "TRIMMED_CASE1",
                "UNITS_BEFORE": qty, "UNITS_AFTER": 0, "UNITS_DELTA": -(qty + case2_units),
                "SKU_GROUPS": "|".join(skus),
                "REASON": (f"below floor {floor}; window broke for {'|'.join(case2_skus)} "
                           f"-> {case2_units} units also removed elsewhere") if case2_skus
                          else f"below floor {floor}; window survives elsewhere, depth-only loss"})

        # --- TOP UP second: the freed units above are now available to draw on ---
        totals = order_totals(wms)
        for store, facility in sorted((k for k, q in totals.items() if q < minimum),
                                      key=lambda k: (k[0], k[1])):
            qty = int(totals.get((store, facility), 0))
            if qty < floor:
                continue
            need = minimum - qty
            own = wms.index[wms["_KEEP"] & wms["BRANCH_CODE"].eq(store) & wms["FACILITY"].eq(facility)]
            if not len(own):
                # A pack-only order: every unit is in indivisible prepacks and there is no
                # loose row to top up or to trim. Left as it is and reported in
                # orders_left_below_minimum rather than looped over -- without this guard
                # the pass would log a trim of nothing on every iteration.
                continue
            # Plan the whole top-up before applying any of it: a partial top-up that cannot
            # reach the minimum must fall through to trim, not leave the order short.
            lines = [(idx, (wms.at[idx, "ITEM_SKUCODE"], facility),
                      (wms.at[idx, "SKU_GROUP"], wms.at[idx, "WAREHOUSE_LOCATION"], wms.at[idx, "SIZE"])) for idx in own]
            def headroom(key, cat_key):
                h = int(ledger.get(key, 0))
                return min(h, int(catalogue.get(cat_key, 0))) if use_catalogue else h
            # Spread, never piled: one unit per line per round (spread_topup_plan).
            plan, need = spread_topup_plan(lines, need, headroom)
            if need <= 0:
                for idx, key, cat_key, take in plan:
                    ledger[key] -= take
                    if use_catalogue:
                        catalogue[cat_key] = int(catalogue.get(cat_key, 0)) - take
                    wms.at[idx, "WMS_FEASIBLE_QTY"] = int(wms.at[idx, "WMS_FEASIBLE_QTY"]) + take
                metrics["units_topped_up"] += minimum - qty
                progressed = True
                audit_rows.append({
                    "RUN_ID": run_id, "ITERATION": iteration, "BRANCH_CODE": store, "FACILITY": facility,
                    "ACTION": "TOPPED_UP", "UNITS_BEFORE": qty, "UNITS_AFTER": minimum,
                    "UNITS_DELTA": minimum - qty,
                    "SKU_GROUPS": "|".join(sorted({wms.at[i, "SKU_GROUP"] for i, _, _, _ in plan})),
                    "REASON": f"raised to the {minimum}-unit minimum from leftover live stock"})
                continue
            # Could not reach the minimum -- fall through to trim (Kanishk, 2026-10-07),
            # so every emitted order is at or above the minimum, or absent.
            skus = sorted(set(wms.loc[own, "SKU_GROUP"]))
            release(own); wms.loc[own, "_KEEP"] = False; progressed = True
            case2_units, case2_skus = 0, []
            for sku in skus:
                if _window_survives(sizes_elsewhere(store, sku, facility), allowed_windows):
                    continue
                other = wms.index[wms["_KEEP"] & wms["BRANCH_CODE"].eq(store) & wms["SKU_GROUP"].eq(sku)]
                if not len(other):
                    continue
                case2_units += int(wms.loc[other, "WMS_FEASIBLE_QTY"].sum())
                case2_skus.append(sku)
                release(other); wms.loc[other, "_KEEP"] = False
            metrics["units_trimmed_failed_topup"] += qty
            metrics["units_trimmed_cascade"] += case2_units
            audit_rows.append({
                "RUN_ID": run_id, "ITERATION": iteration, "BRANCH_CODE": store, "FACILITY": facility,
                "ACTION": "TRIMMED_AFTER_FAILED_TOPUP", "UNITS_BEFORE": qty, "UNITS_AFTER": 0,
                "UNITS_DELTA": -(qty + case2_units), "SKU_GROUPS": "|".join(skus),
                "REASON": f"only {minimum - qty - need} of {minimum - qty} top-up units available"})
        if not progressed:
            break

    final = order_totals(wms)
    metrics["orders_left_below_minimum"] = int((final < minimum).sum()) if len(final) else 0
    kept = wms[wms["_KEEP"]].drop(columns=["_KEEP"]).reset_index(drop=True)
    audit = pd.DataFrame(audit_rows, columns=empty_audit.columns) if audit_rows else empty_audit
    adjusted_units = _rebuild_allocation_units(allocation_units, kept)
    return kept, adjusted_units, audit, metrics


def _apply_ledger_delta(result: EngineResult, before: pd.DataFrame, after: pd.DataFrame) -> None:
    """Move the net unit change into stock_ledger_end (and its _current alias)."""
    end = result.datasets.get("stock_ledger_end")
    if end is None or not len(end):
        return
    key = ["SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE"]
    def totals(frame):
        if frame is None or not len(frame):
            return pd.DataFrame(columns=key + ["Q"])
        return frame.groupby(key, as_index=False)["ALLOCATED_QTY"].sum().rename(columns={"ALLOCATED_QTY": "Q"})
    delta = totals(before).merge(totals(after), on=key, how="outer", suffixes=("_B", "_A")).fillna(0)
    # Allocated MORE than before -> that much less is left in the warehouse, and vice versa.
    delta["D"] = delta["Q_A"] - delta["Q_B"]
    delta = delta[delta["D"].ne(0)]
    if not len(delta):
        return
    merged = end.merge(delta[key + ["D"]], on=key, how="left")
    merged["D"] = merged["D"].fillna(0)
    merged["END_QTY"] = (pd.to_numeric(merged["END_QTY"], errors="coerce").fillna(0) - merged["D"]).astype(int)
    merged = merged.drop(columns=["D"])
    result.datasets["stock_ledger_end"] = merged
    result.datasets["stock_ledger_current"] = merged.rename(columns={"END_QTY": "CURRENT_QTY"}).copy()


def _resync_allocation_options(result: EngineResult, units: pd.DataFrame, run_id: str,
                               allowed_windows: Sequence[Sequence[str]] = SIZE_WINDOWS,
                               prepack_sizes: Mapping[tuple, Sequence[str]] | None = None,
                               prepack_units: Mapping[tuple, int] | None = None,
                               reason: str | None = None) -> None:
    """Restate the option-level frames after units were trimmed or topped up.

    Three things have to move together or a hard gate fails:
      * UNITS_<size> / TOTAL_UNITS / EFFECTIVE_DEPTH, else
        ALLOCATED_UNITS_EQUAL_EFFECTIVE_DEPTH breaks;
      * WINDOW, because a depth-only trim can still take the last unit of an edge size --
        an option recorded as XS-S-M-L-XL-XXL with UNITS_XS now 0 fails
        WINDOW_SIZE_COMPLIANCE. The honest restatement is the narrowest approved window
        the surviving sizes still cover;
      * options that lost every unit stop being allocations and become unfilled need,
        or STORE_FIT_NEED_RECONCILIATION and NEED_EQUALS_ALLOCATED_PLUS_UNFILLED break
        and the store is reported as having received something it did not.
    """
    options = result.datasets.get("allocation_options")
    if options is None or not len(options):
        return
    key = [c for c in ("BRANCH_CODE", "FIT", "NEED_SLOT", "SKU_GROUP") if c in options.columns]
    if not key:
        return
    by_size = (units.groupby(key + ["SIZE"], as_index=False)["ALLOCATED_QTY"].sum()
               if len(units) else pd.DataFrame(columns=key + ["SIZE", "ALLOCATED_QTY"]))
    survivor_units = {}
    for row in by_size.to_dict("records"):
        survivor_units.setdefault(tuple(row[c] for c in key), {})[row["SIZE"]] = int(row["ALLOCATED_QTY"])

    pack_sizes = {k: set(v) for k, v in (prepack_sizes or {}).items()}
    pack_units = {k: int(v) for k, v in (prepack_units or {}).items()}

    keep_rows, dropped = [], []
    for row in options.to_dict("records"):
        sizes = survivor_units.get(tuple(row[c] for c in key)) or {}
        # Prepack units are real units reaching the store but they are NOT in
        # allocation_units -- a pack is one PP code against its own inventory, not six
        # loose units. An option whose whole loose curve was swapped into packs still
        # ships; dropping it here would report the store as receiving nothing.
        store_sku = (row.get("BRANCH_CODE", ""), row.get("SKU_GROUP", ""))
        packed_units = pack_units.get(store_sku, 0)
        packed_sizes = pack_sizes.get(store_sku, set())
        if (not sizes or sum(sizes.values()) <= 0) and packed_units <= 0:
            dropped.append(row)
            continue
        total = int(sum(sizes.values()))
        for size in SIZE_ORDER:
            row[f"UNITS_{size}"] = int(sizes.get(size, 0))
        # EFFECTIVE_DEPTH becomes the depth actually dispatched, because
        # ALLOCATED_UNITS_EQUAL_EFFECTIVE_DEPTH compares it against the UNITS_* sum.
        # The signed delta is recorded alongside so NORMAL_DEPTH_UNCHANGED can tell an
        # audited facility-minimum adjustment apart from the silent depth drift it exists
        # to catch -- the gate is kept, not weakened.
        # EFFECTIVE_DEPTH keeps meaning "what the store receives", so it counts the pack
        # units too. Restating it down to the loose residue alone would make a store that
        # received a 12-unit pack plus 2 loose units look like it received 2.
        served = total + packed_units
        row["PREPACK_UNITS"] = packed_units
        # Read by WINDOW_SIZE_COMPLIANCE: these sizes reach the store inside a pack, so a
        # zero in UNITS_S is not a hole in the window when S is on this list.
        row["PREPACK_SIZES"] = "-".join(s for s in SIZE_ORDER if s in packed_sizes)
        row["FACILITY_MINIMUM_DEPTH_DELTA"] = served - int(row.get("EFFECTIVE_DEPTH", served) or 0)
        row["TOTAL_UNITS"] = served
        row["EFFECTIVE_DEPTH"] = served
        present = {s for s, q in sizes.items() if q > 0} | packed_sizes
        window = next((w for w in allowed_windows if all(s in present for s in w)), None)
        if window is None:
            # Nothing approved survives; this is not a dispatchable option any more.
            dropped.append(row)
            continue
        row["WINDOW"] = "-".join(window)
        keep_rows.append(row)

    # The delta column is NEW, so the frame cannot be rebuilt on the original column list
    # alone -- doing so silently drops it and NORMAL_DEPTH_UNCHANGED then sees an
    # unexplained depth move.
    out_cols = list(options.columns)
    for new_col in ("FACILITY_MINIMUM_DEPTH_DELTA", "PREPACK_UNITS", "PREPACK_SIZES"):
        if new_col not in out_cols:
            out_cols.append(new_col)
    if not dropped:
        result.datasets["allocation_options"] = pd.DataFrame(keep_rows, columns=out_cols)
        result.metrics["allocated_units"] = int(units["ALLOCATED_QTY"].sum()) if len(units) else 0
        return

    result.datasets["allocation_options"] = pd.DataFrame(keep_rows, columns=out_cols)
    unfulfilled = result.datasets.get("unfulfilled_need", pd.DataFrame())
    fit_col = "NORMALIZED_FIT" if "NORMALIZED_FIT" in unfulfilled.columns else "FIT"
    new_rows = []
    for row in dropped:
        new_rows.append({
            "BRANCH_CODE": row.get("BRANCH_CODE", ""), fit_col: row.get("FIT", ""),
            "NEED_SLOT": row.get("NEED_SLOT", 0), "ORIGINAL_DEPTH": row.get("ORIGINAL_DEPTH", 0),
            "ZONE": row.get("ZONE", ""), "ELIGIBLE": True, "ALLOCATED": False,
            "PRIMARY_REASON": reason or FACILITY_MINIMUM_TRIM_REASON,
            "CONTRIBUTING_REASONS": reason or FACILITY_MINIMUM_TRIM_REASON,
            "DEPTH_ONLY_FAILURE": False})
    added = pd.DataFrame(new_rows)
    if len(unfulfilled):
        added = added.reindex(columns=unfulfilled.columns)
        # reindex fills unknown columns with NaN. The FAMILY_INTENT_* columns are "" on
        # every slot the loop produced, and a NaN here reads as a non-empty intent to
        # anything testing them -- which silently inflates the reserved-slot counts.
        for col in added.columns:
            if str(col).startswith("FAMILY_INTENT_"):
                added[col] = ""
        result.datasets["unfulfilled_need"] = pd.concat([unfulfilled, added], ignore_index=True)
    else:
        result.datasets["unfulfilled_need"] = added
    result.metrics["allocated_options"] = len(keep_rows)
    result.metrics["unfilled_options"] = len(result.datasets["unfulfilled_need"])
    result.metrics["allocated_units"] = int(units["ALLOCATED_QTY"].sum()) if len(units) else 0
    if reason is None:
        result.metrics["options_trimmed_by_facility_minimum"] = len(dropped)


def _rebuild_allocation_units(allocation_units: pd.DataFrame, wms: pd.DataFrame) -> pd.DataFrame:
    """Restate allocation_units from the adjusted WMS rows.

    allocation_units is the engine's own record of what moves, and every reconciliation
    gate compares against it, so it has to carry the adjustment too. The WMS frame is the
    finer grain -- it splits each unit row across facilities -- so collapsing the facility
    axis and summing the surviving quantity gives the adjusted unit row back.
    """
    if not len(allocation_units):
        return allocation_units
    if not len(wms):
        return allocation_units.iloc[0:0].copy()
    key = ["BRANCH_CODE", "FIT", "NEED_SLOT", "SKU_GROUP", "SIZE", "WAREHOUSE_LOCATION"]
    key = [c for c in key if c in allocation_units.columns and c in wms.columns]
    survived = wms.groupby(key, as_index=False)["WMS_FEASIBLE_QTY"].sum()
    out = allocation_units.merge(survived, on=key, how="inner")
    out["ALLOCATED_QTY"] = out["WMS_FEASIBLE_QTY"].astype(int)
    return out.drop(columns=["WMS_FEASIBLE_QTY"]).reset_index(drop=True)


def build_colour_scorecard(result: EngineResult, sources: Mapping[str, pd.DataFrame], run_id: str, spec: CategorySpec = JEANS) -> pd.DataFrame:
    sku_dim = result.datasets["sku_dim"]
    master = _prepare_master(sources["offline_master"], sku_dim, spec)
    start = _colour_start(master, sku_dim, spec)
    allocations = result.datasets["allocation_options"]
    rows = []
    branches = sorted(set(start) | (set(allocations["BRANCH_CODE"]) if len(allocations) else set()))
    for branch in branches:
        alloc = allocations[allocations["BRANCH_CODE"].eq(branch)] if len(allocations) else allocations
        allocated_by_colour = alloc.groupby("NORMALIZED_COLOUR")["TOTAL_UNITS"].sum().to_dict() if len(alloc) else {}
        total = sum(start.get(branch, {}).values()) + sum(allocated_by_colour.values())
        for colour, rule in spec.colour_rules.items():
            start_units = int(start.get(branch, {}).get(colour, 0)); allocated = int(allocated_by_colour.get(colour, 0))
            share = (start_units + allocated) / total if total else 0
            status = "WITHIN_RANGE" if rule["lower"] <= share <= rule["upper"] else ("BELOW_RANGE" if share < rule["lower"] else "ABOVE_RANGE")
            rows.append({"RUN_ID": run_id, "BRANCH_CODE": branch, "NORMALIZED_COLOUR": colour, "START_UNITS": start_units,
                         "TARGET_PCT": rule["target"], "LOWER_PCT": rule["lower"], "UPPER_PCT": rule["upper"],
                         "ALLOCATED_UNITS": allocated, "POST_ALLOCATION_PCT": share, "VARIANCE_TO_TARGET": share - rule["target"],
                         "STATUS": status, "MISS_REASON": "" if status == "WITHIN_RANGE" else "FEASIBLE_STOCK_OR_HIGHER_PRIORITY_CONSTRAINT"})
    return pd.DataFrame(rows)


def build_colour_rollups(result: EngineResult, run_id: str, spec: CategorySpec = JEANS) -> pd.DataFrame:
    inventory = result.datasets.get("store_sku_inventory", pd.DataFrame()).copy()
    allocations = result.datasets.get("allocation_options", pd.DataFrame()).copy()
    stores = result.datasets.get("store_dim", pd.DataFrame())[["BRANCH_CODE","CLUSTER"]].drop_duplicates()
    if len(inventory):
        start = (inventory[(~inventory["IS_PLUS_SIZE"]) & inventory["IS_FULL_OPTION"]]
                 .groupby(["BRANCH_CODE","NORMALIZED_FIT","NORMALIZED_COLOUR"], as_index=False)["FULL_OPTION_INCLUDED_UNITS"].sum()
                 .rename(columns={"FULL_OPTION_INCLUDED_UNITS":"START_UNITS"}))
        start = start.merge(stores, on="BRANCH_CODE", how="left")
    else:
        start = pd.DataFrame(columns=["BRANCH_CODE","NORMALIZED_FIT","NORMALIZED_COLOUR","START_UNITS","CLUSTER"])
    if len(allocations):
        added = (allocations.groupby(["BRANCH_CODE","FIT","NORMALIZED_COLOUR"], as_index=False)["TOTAL_UNITS"].sum()
                 .rename(columns={"FIT":"NORMALIZED_FIT","TOTAL_UNITS":"ALLOCATED_UNITS"}).merge(stores,on="BRANCH_CODE",how="left"))
    else:
        added = pd.DataFrame(columns=["BRANCH_CODE","NORMALIZED_FIT","NORMALIZED_COLOUR","ALLOCATED_UNITS","CLUSTER"])
    rows=[]
    for grain, keys, key_name in (("COMPANY", [], "COMPANY"), ("CLUSTER", ["CLUSTER"], "CLUSTER"), ("FIT", ["NORMALIZED_FIT"], "FIT")):
        s = start.groupby(keys+["NORMALIZED_COLOUR"], dropna=False, as_index=False)["START_UNITS"].sum() if keys else start.groupby("NORMALIZED_COLOUR", as_index=False)["START_UNITS"].sum()
        a = added.groupby(keys+["NORMALIZED_COLOUR"], dropna=False, as_index=False)["ALLOCATED_UNITS"].sum() if keys else added.groupby("NORMALIZED_COLOUR", as_index=False)["ALLOCATED_UNITS"].sum()
        merged = s.merge(a, on=keys+["NORMALIZED_COLOUR"], how="outer").fillna(0)
        groups = merged.groupby(keys, dropna=False) if keys else [((),merged)]
        for group_key, grp in groups:
            total = float((grp["START_UNITS"]+grp["ALLOCATED_UNITS"]).sum())
            values = {r.NORMALIZED_COLOUR:(float(r.START_UNITS),float(r.ALLOCATED_UNITS)) for r in grp.itertuples()}
            label = "COMPANY" if not keys else str(group_key[0] if isinstance(group_key,tuple) else group_key)
            for colour, rule in spec.colour_rules.items():
                start_units, allocated_units = values.get(colour,(0,0)); share=(start_units+allocated_units)/total if total else 0
                status="WITHIN_RANGE" if rule["lower"]<=share<=rule["upper"] else ("BELOW_RANGE" if share<rule["lower"] else "ABOVE_RANGE")
                rows.append({"RUN_ID":run_id,"ROLLUP_GRAIN":grain,"ROLLUP_KEY":label,"NORMALIZED_COLOUR":colour,
                             "START_UNITS":int(start_units),"ALLOCATED_UNITS":int(allocated_units),"POST_ALLOCATION_PCT":share,
                             "TARGET_PCT":rule["target"],"LOWER_PCT":rule["lower"],"UPPER_PCT":rule["upper"],
                             "VARIANCE_TO_TARGET":share-rule["target"],"STATUS":status})
    return pd.DataFrame(rows)


def build_store_reconciliation(result: EngineResult, run_id: str) -> pd.DataFrame:
    stores = result.datasets["store_dim"].copy()
    need = result.datasets["need_components"].groupby("BRANCH_CODE", as_index=False)["NEED"].sum().rename(columns={"NEED": "NEED_OPTIONS"})
    alloc = result.datasets["allocation_options"]
    alloc_store = alloc.groupby("BRANCH_CODE", as_index=False).size().rename(columns={"size": "ALLOCATED_OPTIONS"}) if len(alloc) else pd.DataFrame(columns=["BRANCH_CODE", "ALLOCATED_OPTIONS"])
    priority_cols = ["BRANCH_CODE", "TOTAL_TARGET", "TARGET_STATUS", "VALID_TARGET", "TARGET_RANK", "BASE_STOCK",
                     "PROCESS_FLAG_CODES", "TOTAL_NEED", "PRIORITY_METHOD"]
    priority = result.datasets["priority"][[c for c in priority_cols if c in result.datasets["priority"]]].copy()
    units = result.datasets["allocation_units"]
    planned = units.groupby("BRANCH_CODE", as_index=False)["ALLOCATED_QTY"].sum().rename(columns={"ALLOCATED_QTY": "PLANNED_UNITS"}) if len(units) else pd.DataFrame(columns=["BRANCH_CODE", "PLANNED_UNITS"])
    feasible = result.datasets.get("wms_mapping", pd.DataFrame())
    feasible = feasible.groupby("BRANCH_CODE", as_index=False)["WMS_FEASIBLE_QTY"].sum() if len(feasible) else pd.DataFrame(columns=["BRANCH_CODE", "WMS_FEASIBLE_QTY"])
    blocked = result.datasets.get("wms_blocked", pd.DataFrame())
    blocked = blocked.groupby("BRANCH_CODE", as_index=False)["BLOCKED_QTY"].sum() if len(blocked) else pd.DataFrame(columns=["BRANCH_CODE", "BLOCKED_QTY"])
    out = (stores.merge(priority, on="BRANCH_CODE", how="left").merge(need, on="BRANCH_CODE", how="left")
           .merge(alloc_store, on="BRANCH_CODE", how="left").merge(planned, on="BRANCH_CODE", how="left")
           .merge(feasible, on="BRANCH_CODE", how="left").merge(blocked, on="BRANCH_CODE", how="left"))
    out[["NEED_OPTIONS", "ALLOCATED_OPTIONS"]] = out[["NEED_OPTIONS", "ALLOCATED_OPTIONS"]].fillna(0).astype(int)
    out["UNFILLED_OPTIONS"] = (out["NEED_OPTIONS"] - out["ALLOCATED_OPTIONS"]).clip(lower=0)
    out["FULFILMENT_STATUS"] = np.select(
        [out["NEED_OPTIONS"].eq(0), out["ALLOCATED_OPTIONS"].eq(out["NEED_OPTIONS"]), out["ALLOCATED_OPTIONS"].gt(0)],
        ["ZERO_NEED", "FULLY_FULFILLED", "PARTIALLY_FULFILLED"], default="COMPLETELY_UNFULFILLED")
    for col in ("PLANNED_UNITS", "WMS_FEASIBLE_QTY", "BLOCKED_QTY"):
        out[col] = out[col].fillna(0).astype(int)
    out["WMS_STATUS"] = np.select(
        [out["BLOCKED_QTY"].gt(0), out["PLANNED_UNITS"].eq(0), out["WMS_FEASIBLE_QTY"].eq(out["PLANNED_UNITS"])],
        ["BLOCKED_ROWS", "NO_ALLOCATION", "ALL_ROWS_FEASIBLE"], default="RECONCILIATION_ERROR")
    dependency_codes = []
    for row in out.to_dict("records"):
        codes = [c for c in str(row.get("PROCESS_FLAG_CODES") or "").split("|") if c and c != "nan"]
        if not row.get("HAS_OFFLINE_MASTER", False): codes.append("STORE_MASTER_MISSING")
        if not row.get("HAS_IDEAL", False): codes.append("STORE_IDEAL_MISSING")
        if not row.get("HAS_STORE_CATEGORY_DELTA", False): codes.append("STORE_DELTA_MISSING")
        if not _text(row.get("ZONE")): codes.append("STORE_ZONE_MISSING")
        if row.get("STORE_NAME_CONFLICT", False): codes.append("STORE_NAME_CONFLICT")
        dependency_codes.append("|".join(dict.fromkeys(codes)))
    out["PROCESS_FLAG_CODES"] = dependency_codes
    out["ALLOCATION_ELIGIBLE"] = out.get("IN_SCOPE", False).fillna(False) & out["HAS_IDEAL"].fillna(False) & out["BASE_STOCK"].fillna(0).gt(0) & out["ZONE"].isin(WAREHOUSE_FACILITIES)
    out["DROPPED_FROM_WORK_QUEUE_REASON"] = np.select(
        [~out.get("IN_SCOPE", False).fillna(False), ~out["HAS_IDEAL"].fillna(False), out["BASE_STOCK"].fillna(0).le(0), ~out["ZONE"].isin(WAREHOUSE_FACILITIES), out["NEED_OPTIONS"].eq(0)],
        [out.get("FILTER_REASON", "OUT_OF_SCOPE"), "STORE_IDEAL_MISSING", "STORE_BASE_STOCK_MISSING_OR_ZERO", "STORE_ZONE_MISSING_OR_INVALID", "ZERO_NEED"], default="IN_WORK_QUEUE")
    out.insert(0, "RUN_ID", run_id)
    return out


def build_allocation_overview(result: EngineResult, run_id: str) -> pd.DataFrame:
    rec=result.datasets["store_reconciliation"]
    flags=result.datasets.get("flagged_issues",pd.DataFrame())
    metrics=[]
    def add(name,value,detail=""):
        metrics.append({"RUN_ID":run_id,"METRIC":name,"VALUE":int(value) if isinstance(value,(int,np.integer)) else value,"DETAIL":detail})
    add("TOTAL_STORE_UNIVERSE",rec["BRANCH_CODE"].nunique())
    add("HARDCODED_EXCLUDED_STORES",rec["HARDCODED_EXCLUDED"].sum())
    add("ACTIVE_IN_SCOPE_STORES",rec.get("IN_SCOPE",False).fillna(False).sum())
    add("TARGET_FALLBACK_RANK_STORES",rec["PROCESS_FLAG_CODES"].str.contains("TARGET_UNUSABLE_FALLBACK_RANK",na=False).sum())
    for field in ("HAS_OFFLINE_MASTER","HAS_IDEAL","HAS_STORE_CATEGORY_DELTA","HAS_TARGET","HAS_UC_MAPPING"):
        add(f"STORES_MISSING_{field.removeprefix('HAS_')}",(~rec[field].fillna(False)).sum())
    add("ZERO_NEED_STORES",rec["NEED_OPTIONS"].eq(0).sum())
    add("POSITIVE_NEED_STORES",rec["NEED_OPTIONS"].gt(0).sum())
    add("STORES_WITH_ALLOCATION",rec["ALLOCATED_OPTIONS"].gt(0).sum())
    for status,count in rec.groupby("FULFILMENT_STATUS")["BRANCH_CODE"].nunique().items(): add(f"FULFILMENT_{status}_STORES",count)
    add("STORES_ALL_WMS_ROWS_FEASIBLE",rec["WMS_STATUS"].isin(["ALL_ROWS_FEASIBLE","NO_ALLOCATION"]).sum())
    add("DUPLICATE_BRANCH_ROWS",rec.duplicated("BRANCH_CODE",keep=False).sum())
    add("STORE_NAME_CONFLICTS",rec["STORE_NAME_CONFLICT"].sum())
    for reason,count in rec.groupby("DROPPED_FROM_WORK_QUEUE_REASON")["BRANCH_CODE"].nunique().items(): add(f"DROPPED_REASON_{reason}",count)
    if len(flags):
        for (code,severity),count in flags.groupby(["ISSUE_CODE","SEVERITY"]).size().items(): add(f"FLAGGED_{code}",count,severity)
    add("NEED_OPTIONS",result.metrics.get("need_options",0)); add("ALLOCATED_OPTIONS",result.metrics.get("allocated_options",0))
    add("UNFILLED_OPTIONS",result.metrics.get("unfilled_options",0)); add("ALLOCATED_UNITS",result.metrics.get("allocated_units",0))
    return pd.DataFrame(metrics)


def validate_result(result: EngineResult, wms_feasible: pd.DataFrame, wms_blocked: pd.DataFrame,
                    config: RunConfig, run_id: str, spec: CategorySpec = JEANS) -> pd.DataFrame:
    ds = result.datasets; alloc = ds["allocation_options"]; units = ds["allocation_units"]; unfilled = ds["unfulfilled_need"]
    checks = []
    def add(name: str, ok: bool, observed: Any, detail: str = ""):
        checks.append({"RUN_ID": run_id, "CHECK": name, "STATUS": "PASS" if ok else "FAIL", "OBSERVED": observed, "DETAIL": detail})
    add("NEED_EQUALS_ALLOCATED_PLUS_UNFILLED", result.metrics["need_options"] == len(alloc) + len(unfilled),
        f"{result.metrics['need_options']}={len(alloc)}+{len(unfilled)}")
    add("REQUIRED_SCHEMA_PRESENT", ds["schema_validation"]["STATUS"].eq("PASS").all(), int(ds["schema_validation"]["STATUS"].eq("FAIL").sum()))
    add("SOURCE_QUALITY_HAS_NO_FAILURE", not ds["source_quality"]["STATUS"].eq("FAIL").any(), int(ds["source_quality"]["STATUS"].eq("FAIL").sum()))
    add("CONFIGURATION_VALID", not ds["config_validation"]["STATUS"].eq("FAIL").any(), int(ds["config_validation"]["STATUS"].eq("FAIL").sum()))
    need_values=ds["need_components"]["NEED"]
    need_valid=need_values.ge(0).all() and (need_values.astype(float)%1==0).all()
    add("NEED_NONNEGATIVE_INTEGRAL",need_valid,int((need_values.lt(0)|(need_values.astype(float)%1!=0)).sum()))
    add("NO_NEGATIVE_STOCK", not (ds["stock_ledger_end"]["END_QTY"] < 0).any(), int((ds["stock_ledger_end"]["END_QTY"] < 0).sum()))
    stock_alloc = units.groupby(["SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE"], as_index=False)["ALLOCATED_QTY"].sum() if len(units) else pd.DataFrame(columns=["SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE", "ALLOCATED_QTY"])
    ledger_keys=["SKU_GROUP","WAREHOUSE_LOCATION","SIZE"]
    if "SELECTED_FACILITIES" in ds["stock_ledger_start"] and "SELECTED_FACILITIES" in ds["stock_ledger_end"]:
        ledger_keys.insert(2,"SELECTED_FACILITIES")
    rec = ds["stock_ledger_start"].merge(ds["stock_ledger_end"], on=ledger_keys).merge(stock_alloc, on=["SKU_GROUP", "WAREHOUSE_LOCATION", "SIZE"], how="left")
    rec["ALLOCATED_QTY"] = rec["ALLOCATED_QTY"].fillna(0)
    rec["DIFF"] = rec["START_QTY"] - rec["ALLOCATED_QTY"] - rec["END_QTY"]
    ds["stock_conservation"] = rec
    add("STOCK_CONSERVATION", rec["DIFF"].eq(0).all(), float(rec["DIFF"].abs().sum()))
    def window_sizes(value: Any) -> tuple[str, ...]:
        return tuple(str(value or "").split("-"))
    # A prepack delivers S/M/L/XL as one PP code, so those sizes are covered by the pack
    # even though the option's loose UNITS_* are 0 for them. PREPACK_SIZES is written only
    # by the prepack swap; absent column == no packs == the original test, unchanged.
    def covered_by_pack(row: Mapping[str, Any]) -> set:
        return {s for s in str(row.get("PREPACK_SIZES", "") or "").split("-") if s}
    window_ok = True
    if len(alloc):
        window_ok = all(
            all(int(row.get(f"UNITS_{size}", 0) or 0) >= 1 or size in covered_by_pack(row)
                for size in window_sizes(row.get("WINDOW")))
            for _, row in alloc.iterrows()
        )
    add("WINDOW_SIZE_COMPLIANCE", window_ok, int(len(alloc)))
    # Loose units plus pack units must equal the depth the option claims to have shipped.
    # Pack units are not in allocation_units by design -- a PP code draws on its own
    # inventory -- so they are added here rather than EFFECTIVE_DEPTH being written down.
    pack_units = (pd.to_numeric(alloc["PREPACK_UNITS"], errors="coerce").fillna(0)
                  if len(alloc) and "PREPACK_UNITS" in alloc.columns else 0)
    depth_ok = True if not len(alloc) else (alloc[[f"UNITS_{s}" for s in SIZE_ORDER]].sum(axis=1) + pack_units).eq(alloc["EFFECTIVE_DEPTH"]).all()
    add("ALLOCATED_UNITS_EQUAL_EFFECTIVE_DEPTH", depth_ok, int(len(alloc)))
    plus_leaks = int(alloc["SKU_GROUP"].map(is_plus_size_sku).sum()) if len(alloc) else 0
    add("NO_PLUS_SIZE_ALLOCATION", plus_leaks == 0, plus_leaks)
    # A non-empty PRIMARY_REASON alone lets an opaque bucket code pass. The plan's
    # hard gate wants traceable contributing reasons too, so require both.
    if not len(unfilled):
        add("TERMINAL_REASON_COVERAGE", True, "0/0")
    else:
        traced = (unfilled["PRIMARY_REASON"].astype(str).str.len().gt(0)
                  & unfilled["CONTRIBUTING_REASONS"].astype(str).str.len().gt(0))
        add("TERMINAL_REASON_COVERAGE", bool(traced.all()), f"{int(traced.sum())}/{len(unfilled)}",
            "Requires a terminal primary reason and at least one contributing reason.")
    planned_units = int(units["ALLOCATED_QTY"].sum()) if len(units) else 0
    feasible_units = int(wms_feasible["WMS_FEASIBLE_QTY"].sum()) if len(wms_feasible) else 0
    blocked_units = int(wms_blocked["BLOCKED_QTY"].sum()) if len(wms_blocked) else 0
    add("WMS_PLANNED_RECONCILIATION", planned_units == feasible_units + blocked_units, f"{planned_units}={feasible_units}+{blocked_units}")
    add("WMS_100_PERCENT_FEASIBLE", blocked_units == 0, blocked_units, "Hard production gate; blocked rows remain excluded from WMS order.")
    fallback = ds["depth_fallback_audit"]
    fallback_ok = True if not len(fallback) else (~fallback["RESULT"].eq("SUCCEEDED") | (fallback["ELIGIBLE"] & fallback["ORIGINAL_DEPTH"].map(DEPTH_FALLBACK).eq(fallback["EFFECTIVE_DEPTH"]))).all()
    add("DEPTH_FALLBACK_HIERARCHY", fallback_ok, int(len(fallback)))
    need_dupes = int(ds["need_components"].duplicated(["BRANCH_CODE", "NORMALIZED_FIT"], keep=False).sum())
    add("NEED_GRAIN_UNIQUE", need_dupes == 0, need_dupes)
    # Long-tail exclusion: the store totals the need formula divides by must be the untouched
    # store total minus exactly the long-tail volume -- nothing else dropped, nothing counted
    # twice -- and the totals that actually reached need_components must be those same numbers.
    audit = ds.get("store_totals_audit", pd.DataFrame())
    if not len(audit):
        add("LONGTAIL_EXCLUDED_FROM_STORE_TOTALS", False, "no store_totals_audit emitted")
    else:
        measures = ["INV"] + [f"SALES_{label}" for label, _ in SALES_WINDOW_COLUMNS]
        partition_breaks = int(sum(
            (audit[f"STORE_TOTAL_{m}_EX_LONGTAIL"] + audit[f"LONGTAIL_{m}"] - audit[f"STORE_TOTAL_{m}_ALL"]).abs().gt(1e-6).sum()
            for m in measures))
        used = ds["need_components"][["BRANCH_CODE", "STORE_TOTAL_INV_EX_LONGTAIL"]].drop_duplicates()
        check = used.merge(audit[["BRANCH_CODE", "STORE_TOTAL_INV_EX_LONGTAIL"]], on="BRANCH_CODE",
                           how="inner", suffixes=("_USED", "_AUDIT"))
        mismatched = int((check["STORE_TOTAL_INV_EX_LONGTAIL_USED"] - check["STORE_TOTAL_INV_EX_LONGTAIL_AUDIT"]).abs().gt(1e-6).sum())
        add("LONGTAIL_EXCLUDED_FROM_STORE_TOTALS", partition_breaks == 0 and mismatched == 0,
            f"partition_breaks={partition_breaks};denominator_mismatches={mismatched}",
            "kept + removed must reconcile to the untouched store total, per branch and measure.")
    store_dupes = int(ds["store_dim"].duplicated(["BRANCH_CODE"], keep=False).sum())
    add("STORE_DIM_GRAIN_UNIQUE", store_dupes == 0, store_dupes)
    target_sum = sum(rule["target"] for rule in spec.colour_rules.values())
    add("COLOUR_TARGETS_SUM_TO_ONE", abs(target_sum - 1.0) < 1e-9, target_sum)
    excluded_alloc = 0
    if len(alloc):
        scoped_skus = set(ds["sku_dim"].loc[ds["sku_dim"].get("IN_SCOPE", True), "SKU_GROUP"]) if "IN_SCOPE" in ds["sku_dim"] else set(ds["candidate_base"]["SKU_GROUP"])
        excluded_alloc = int((~alloc["SKU_GROUP"].isin(scoped_skus)).sum())
    add("NO_EXCLUDED_ENTITY_ALLOCATION", excluded_alloc == 0, excluded_alloc)
    if len(alloc):
        need_sf = ds["need_components"].groupby(["BRANCH_CODE", "NORMALIZED_FIT"], as_index=False)["NEED"].sum()
        allocated_sf = alloc.groupby(["BRANCH_CODE", "FIT"], as_index=False).size().rename(columns={"FIT": "NORMALIZED_FIT", "size": "ALLOCATED"})
        unfilled_sf = unfilled.groupby(["BRANCH_CODE", "NORMALIZED_FIT"], as_index=False).size().rename(columns={"size": "UNFILLED"}) if len(unfilled) else pd.DataFrame(columns=["BRANCH_CODE", "NORMALIZED_FIT", "UNFILLED"])
        sf = need_sf.merge(allocated_sf, on=["BRANCH_CODE", "NORMALIZED_FIT"], how="left").merge(unfilled_sf, on=["BRANCH_CODE", "NORMALIZED_FIT"], how="left").fillna(0)
    else:
        sf = ds["need_components"][["BRANCH_CODE", "NORMALIZED_FIT", "NEED"]].copy()
        sf["ALLOCATED"] = 0
        uf = unfilled.groupby(["BRANCH_CODE", "NORMALIZED_FIT"], as_index=False).size().rename(columns={"size": "UNFILLED"}) if len(unfilled) else pd.DataFrame(columns=["BRANCH_CODE", "NORMALIZED_FIT", "UNFILLED"])
        sf = sf.merge(uf, on=["BRANCH_CODE", "NORMALIZED_FIT"], how="left").fillna(0)
    sf_ok = (sf["NEED"] == sf["ALLOCATED"] + sf["UNFILLED"]).all()
    add("STORE_FIT_NEED_RECONCILIATION", sf_ok, int((sf["NEED"] != sf["ALLOCATED"] + sf["UNFILLED"]).sum()))
    approved_windows = {"-".join(w) for w in SIZE_WINDOWS}
    window_bad = int((~alloc["WINDOW"].isin(approved_windows)).sum()) if len(alloc) else 0
    add("APPROVED_SIZE_WINDOW_ONLY", window_bad == 0, window_bad)
    # A run may narrow the approved set (RunConfig.included_windows / excluded_windows).
    # APPROVED_SIZE_WINDOW_ONLY above still tests the full registered list, because the
    # selection is a subset of it; this gate tests the selection the run actually made.
    run_excluded = {w for w in str(result.metrics.get("excluded_size_windows", "") or "").split("|") if w}
    excluded_window_bad = int(alloc["WINDOW"].isin(run_excluded).sum()) if len(alloc) and run_excluded else 0
    add("NO_EXCLUDED_SIZE_WINDOW", excluded_window_bad == 0, excluded_window_bad,
        f"Windows not selected for this run: {sorted(run_excluded) or 'none'}.")
    duplicate_store_sku = int(alloc.duplicated(["BRANCH_CODE", "SKU_GROUP"], keep=False).sum()) if len(alloc) else 0
    add("NO_DUPLICATE_STORE_SKU", duplicate_store_sku == 0, duplicate_store_sku)
    status_bad = int((~alloc["ALLOCATION_STATUS"].isin(spec.approved_statuses)).sum()) if len(alloc) else 0
    add("APPROVED_ALLOCATION_STATUS_ONLY", status_bad == 0, status_bad)
    # A facility-minimum top-up or trim legitimately moves EFFECTIVE_DEPTH after the
    # allocation loop has finished, and records how far in FACILITY_MINIMUM_DEPTH_DELTA.
    # The gate accounts for that audited delta rather than ignoring the option, so a
    # genuinely silent depth change is still caught. Absent column == no adjustment ran.
    depth_delta = (pd.to_numeric(alloc["FACILITY_MINIMUM_DEPTH_DELTA"], errors="coerce").fillna(0)
                   if len(alloc) and "FACILITY_MINIMUM_DEPTH_DELTA" in alloc.columns else 0)
    # The short-window cap is the second audited depth change, and it moves EFFECTIVE_DEPTH
    # DOWN inside the allocation loop rather than after it. Both deltas are added for the
    # same reason: the gate must still catch an UNAUDITED depth change, so it accounts for
    # the recorded ones instead of exempting the rows that carry them.
    short_delta = (pd.to_numeric(alloc["SHORT_WINDOW_DEPTH_DELTA"], errors="coerce").fillna(0)
                   if len(alloc) and "SHORT_WINDOW_DEPTH_DELTA" in alloc.columns else 0)
    normal_depth_bad = int((~alloc["DEPTH_FALLBACK_USED"] & (alloc["ORIGINAL_DEPTH"] + depth_delta + short_delta).ne(alloc["EFFECTIVE_DEPTH"])).sum()) if len(alloc) else 0
    add("NORMAL_DEPTH_UNCHANGED", normal_depth_bad == 0, normal_depth_bad)
    colour_rejections = int(ds["candidate_evaluations"]["REASON_CODE"].astype(str).str.startswith("COLOUR_").sum()) if len(ds["candidate_evaluations"]) else 0
    add("COLOUR_NEVER_HARD_BLOCKS", colour_rejections == 0, colour_rejections)
    allowed_wh = set(ds["warehouse_dim"].loc[ds["warehouse_dim"]["IN_SCOPE"], "WAREHOUSE_LOCATION"])
    wh_bad = int((~units["WAREHOUSE_LOCATION"].isin(allowed_wh)).sum()) if len(units) else 0
    add("NO_EXCLUDED_WAREHOUSE_ALLOCATION", wh_bad == 0, wh_bad)
    allowed_fac = set(ds["warehouse_dim"].loc[ds["warehouse_dim"]["IN_SCOPE"], "FACILITY"])
    fac_bad = int((~wms_feasible["FACILITY"].isin(allowed_fac)).sum()) if len(wms_feasible) else 0
    add("NO_EXCLUDED_FACILITY_WMS_ROW", fac_bad == 0, fac_bad)
    inventory = ds.get("store_sku_inventory", pd.DataFrame())
    plus_inventory_leak = int(inventory.loc[inventory.get("IS_PLUS_SIZE", False), "FULL_OPTION_INCLUDED_UNITS"].sum()) if len(inventory) else 0
    add("NO_PLUS_SIZE_FULL_OPTION_MIX_UNITS", plus_inventory_leak == 0, plus_inventory_leak)
    if len(inventory):
        qualified=inventory.groupby(["BRANCH_CODE","NORMALIZED_FIT"],as_index=False)["FULL_OPTION_INCLUDED_UNITS"].sum()
        totals=qualified.groupby("BRANCH_CODE")["FULL_OPTION_INCLUDED_UNITS"].transform("sum")
        shares=qualified["FULL_OPTION_INCLUDED_UNITS"].div(totals.replace(0,np.nan)).fillna(0)
        share_sums=shares.groupby(qualified["BRANCH_CODE"]).sum()
        mix_bad=int((~(share_sums.eq(0)|share_sums.sub(1).abs().lt(1e-9))).sum())
    else: mix_bad=0
    add("FULL_OPTION_MIX_RECONCILIATION",mix_bad==0,mix_bad)
    # ---- Family gates (S3.1). Emitted only when the category asks for family keys, so
    # jeans' validation_results keeps its exact 30 rows and the parity baseline holds.
    if spec.family_audit_enabled:
        sku = ds["sku_dim"]
        # Scoped to the ALLOCATABLE catalogue, not to every row of sku_dim. sku_dim is
        # OFFLINE_MASTER union warehouse_stock and therefore spans every category the
        # master carries: on the 2026-09-29 trousers snapshot 183 shirt and other-category
        # SKU groups (4MSFR0906...) do not carry a -<digits> sequence, and all 183 are
        # already IN_SCOPE=False / FIT_UNMAPPED_QUARANTINED. Failing the run on SKU groups
        # the family rule will never touch is a false alarm; the out-of-scope count still
        # travels in DETAIL so a real change there is not invisible.
        if "FAMILY_KEY_PARSED" in sku:
            scoped = sku[sku["IN_SCOPE"]] if "IN_SCOPE" in sku else sku
            unparsed = int((~scoped["FAMILY_KEY_PARSED"]).sum())
            out_of_scope_unparsed = int((~sku["FAMILY_KEY_PARSED"]).sum()) - unparsed
            observed, detail_n = f"{len(scoped) - unparsed}/{len(scoped)}", out_of_scope_unparsed
        else:
            unparsed, observed, detail_n = len(sku), f"0/{len(sku)}", 0
        add("FAMILY_KEY_DERIVATION_COVERAGE", unparsed == 0, observed,
            f"In-scope SKU groups must end in -<digits>; an unparsed one merges two styles "
            f"under one key. out_of_scope_unparsed={detail_n} (not allocatable, not gated).")
        fit_audit = ds.get("family_fit_audit", pd.DataFrame())
        undocumented = fit_audit[~fit_audit["DOCUMENTED"]] if len(fit_audit) else fit_audit
        add("FAMILY_FIT_CONSISTENCY", not len(undocumented),
            f"{len(undocumented)} unclassified / {len(fit_audit)} multi-fit families",
            "|".join(sorted(undocumented["STYLE_FAMILY"])) if len(undocumented)
            else "Every multi-fit family is classified in spec.multi_fit_families; "
                 "see family_fit_audit.RESOLUTION for the retag backlog.")
        dedupe = ds.get("family_colour_dedupe", pd.DataFrame())
        fam = ds.get("family_dim", pd.DataFrame())
        if not len(dedupe):
            # An empty dedupe frame is only correct when the candidate pool is empty too.
            add("FAMILY_COLOUR_DEDUPE_APPLIED", not len(ds["candidate_base"]), f"0 rows / candidates={len(ds['candidate_base'])}")
        else:
            grain_dupes = int(dedupe.duplicated(["STYLE_FAMILY", "NORMALIZED_FIT", "NORMALIZED_COLOUR"], keep=False).sum())
            chosen_reused = int(dedupe["CHOSEN_SKU_GROUP"].duplicated(keep=False).sum())
            pool_skus = set(ds["candidate_base"]["SKU_GROUP"]) if len(ds["candidate_base"]) else set()
            accounted = set(dedupe["CHOSEN_SKU_GROUP"]) | {s for row in dedupe["DROPPED_SKU_GROUPS"] for s in str(row).split("|") if s}
            unaccounted = len(pool_skus - accounted)
            slots_ok = bool((fam["DEDUPED_SKUS"] == fam["POOL_COLOURS"]).all()) if len(fam) else True
            add("FAMILY_COLOUR_DEDUPE_APPLIED",
                grain_dupes == 0 and chosen_reused == 0 and unaccounted == 0 and slots_ok,
                f"grain_dupes={grain_dupes};chosen_reused={chosen_reused};unaccounted_pool_skus={unaccounted};slots_match_colours={slots_ok}",
                "One chosen SKU per (family, fit, colour); every pool SKU either chosen or recorded as dropped.")
        # The family rule must never let one family deliver more options to a store-fit
        # than that store-fit's own NEED. Branch A takes a whole family uncapped (D12),
        # which is safe only because it fires when need >= effective size -- this gate is
        # what proves that holds run after run, not just in the branch's own arithmetic.
        if len(alloc) and "STYLE_FAMILY" in sku.columns:
            fam_map = dict(zip(sku["SKU_GROUP"], sku["STYLE_FAMILY"]))
            per_family = alloc.assign(STYLE_FAMILY=alloc["SKU_GROUP"].map(fam_map)).groupby(
                ["BRANCH_CODE", "FIT", "STYLE_FAMILY"], as_index=False).size().rename(columns={"size": "FAMILY_OPTIONS"})
            need_sf_family = ds["need_components"].groupby(["BRANCH_CODE", "NORMALIZED_FIT"], as_index=False)["NEED"].sum()
            merged = per_family.merge(need_sf_family, left_on=["BRANCH_CODE", "FIT"],
                                      right_on=["BRANCH_CODE", "NORMALIZED_FIT"], how="left")
            over = int(merged["FAMILY_OPTIONS"].gt(merged["NEED"].fillna(0)).sum())
        else:
            over = 0
        add("FAMILY_NO_OVER_ALLOCATION", over == 0, over,
            "Options from one style family at a store-fit must not exceed that store-fit's NEED.")
    event_keys = set(map(tuple, ds["candidate_evaluations"][["BRANCH_CODE", "FIT", "NEED_SLOT"]].drop_duplicates().itertuples(index=False, name=None))) if len(ds["candidate_evaluations"]) else set()
    # FIT_NO_CANDIDATE is itself complete evidence. attempt() returns before logging a
    # decision event when the fit has NO candidate rows at all -- there was nothing to
    # evaluate, so an empty evaluation list is the correct record, not a missing one.
    # Without this the gate fires on any run whose catalogue is deliberately narrowed
    # (an l1_category or sku_group filter), where whole fits legitimately have no
    # candidates: a luxe-only trousers run reported 385 such slots, every one of them
    # CARROT/BELLBOTTOM/CUSTOM, the three fits with no luxe stock in the country.
    missing_evidence = sum(
        1 for row in unfilled.to_dict("records")
        if row.get("ELIGIBLE")
        and (row["BRANCH_CODE"], row["NORMALIZED_FIT"], row["NEED_SLOT"]) not in event_keys
        and "FIT_NO_CANDIDATE" not in str(row.get("CONTRIBUTING_REASONS") or ""))
    add("UNFULFILLED_DECISION_EVIDENCE", missing_evidence == 0, missing_evidence,
        "An eligible unfilled slot must carry either a candidate evaluation or FIT_NO_CANDIDATE.")
    ds["validation_results"] = pd.DataFrame(checks)
    return ds["validation_results"]


def enrich_result(result: EngineResult, sources: Mapping[str, pd.DataFrame], config: RunConfig,
                  run_id: str, run_as_of_ts: str, extraction_audit: pd.DataFrame | None = None,
                  spec: CategorySpec | None = None) -> EngineResult:
    # Resolved the same way run_v2_heuristic resolves it, so an enrich call cannot silently
    # score a trousers result against the jeans colour table.
    spec = spec or CATEGORY_SPECS.get(normalize_token(config.category), JEANS)
    live_ledger: dict = {}
    wms, blocked, flags = map_wms_feasibility(result, sources, config, run_id, live_ledger_out=live_ledger)
    wms, blocked = drop_wms_blocked_options(
        result, wms, blocked, live_ledger, run_id,
        allowed_windows=resolve_allowed_windows(config.normalized().included_windows,
                                                config.normalized().excluded_windows))
    # Facility minimum order. Runs HERE -- after mapping, before store_reconciliation and
    # validate_result below -- so every rollup and every gate sees the adjusted frames
    # rather than the pre-adjustment ones. It is a no-op when the spec sets the minimum
    # to 0, which is how a category opts out, and the datasets it adds are only emitted
    # when it actually did something.
    cfg_enrich = config.normalized()
    windows_allowed = resolve_allowed_windows(cfg_enrich.included_windows, cfg_enrich.excluded_windows)
    # Prepack swap. Runs HERE -- after WMS mapping, BEFORE the facility minimum below
    # (Kanishk, 2026-12-01) -- so the minimum is measured on the LOOSE units that remain
    # once the packs have been taken out. Packs are indivisible and are never trimmed or
    # topped up; they leave this pass in their own dataset and never enter wms_mapping,
    # which is what makes "the minimum applies to loose units only" fall out of the data
    # model rather than needing a special case inside the minimum itself.
    prepack_sizes: dict[tuple, tuple] = {}
    prepack_units_by_option: dict[tuple, int] = {}
    swap_ran = False
    if cfg_enrich.enable_prepack_swap and len(wms):
        # store_dim carries zone and name, priority carries the rank; the unit frames
        # carry neither, so the swap is handed them explicitly.
        _sd = result.datasets.get("store_dim", pd.DataFrame())
        _pr = result.datasets.get("priority", pd.DataFrame())
        _store_info = (_sd[[c for c in ("BRANCH_CODE", "STORE_NAME", "ZONE") if c in _sd.columns]].copy()
                       if len(_sd) else pd.DataFrame(columns=["BRANCH_CODE", "STORE_NAME", "ZONE"]))
        if len(_pr) and "TARGET_RANK" in _pr.columns:
            _store_info = _store_info.merge(
                _pr[["BRANCH_CODE", "TARGET_RANK"]].drop_duplicates("BRANCH_CODE"),
                on="BRANCH_CODE", how="left")
        (wms, swapped_units, prepack_frames, prepack_metrics,
         prepack_sizes, prepack_units_by_option) = apply_prepack_swap(
            wms, result.datasets["allocation_units"], sources, cfg_enrich, run_id, spec,
            store_info=_store_info, run_as_of_ts=run_as_of_ts)
        # Loose units pulled out of a line really do stay in the warehouse, so the closing
        # ledger has to absorb them or STOCK_CONSERVATION reports a phantom imbalance.
        # Pack consumption is NOT a ledger movement here: a PP code is its own inventory
        # row in Unicommerce, not six loose units out of the planning catalogue.
        _apply_ledger_delta(result, result.datasets["allocation_units"], swapped_units)
        result.datasets["allocation_units"] = swapped_units
        result.metrics.update(prepack_metrics)
        for name, frame in prepack_frames.items():
            if len(frame):
                result.datasets[name] = frame
        swap_ran = True

    minimum_audit = pd.DataFrame()
    _min_units = (config.minimum_facility_order_units
                  if config.minimum_facility_order_units is not None
                  else getattr(spec, "minimum_facility_order_units", 0))
    if int(_min_units or 0) > 0 and len(wms):
        end_ledger = result.datasets.get("stock_ledger_end", pd.DataFrame())
        catalogue_ledger = ({(r["SKU_GROUP"], r["WAREHOUSE_LOCATION"], r["SIZE"]): int(r["END_QTY"])
                             for r in end_ledger.to_dict("records")} if len(end_ledger) else {})
        wms, adjusted_units, minimum_audit, minimum_metrics = apply_facility_minimum_order(
            wms, result.datasets["allocation_units"], live_ledger, run_id, spec,
            minimum_units=_min_units,
            catalogue_ledger=catalogue_ledger,
            allowed_windows=windows_allowed,
            prepack_sizes=prepack_sizes,
            mode=cfg_enrich.facility_minimum_mode,
            prepack_units_by_facility=_pack_units_by_facility(result.datasets.get("prepack_allocation")))
        # STOCK_CONSERVATION asserts START - ALLOCATED - END == 0 against the catalogue
        # ledger. Topped-up units really do leave the warehouse and trimmed units really
        # do stay in it, so the closing ledger has to absorb the net change or the gate
        # reports a phantom imbalance for stock that is genuinely accounted for.
        _apply_ledger_delta(result, result.datasets["allocation_units"], adjusted_units)
        result.datasets["allocation_units"] = adjusted_units
        result.metrics.update(minimum_metrics)
    # The option-level frames have to follow the unit-level ones: an option whose every
    # unit was trimmed is no longer allocated, and leaving it in allocation_options would
    # overstate what the store receives in every downstream count.
    #
    # Outside the minimum's branch, because the prepack swap also rewrites allocation_units
    # and a run with the swap on and the minimum off (minimum_facility_order_units=0) would
    # otherwise never resync -- every swapped option would keep the loose curve it no longer
    # ships, and ALLOCATED_UNITS_EQUAL_EFFECTIVE_DEPTH would fail on all of them.
    if swap_ran or int(_min_units or 0) > 0:
        _resync_allocation_options(result, result.datasets["allocation_units"], run_id,
                                   allowed_windows=windows_allowed,
                                   prepack_sizes=prepack_sizes,
                                   prepack_units=prepack_units_by_option)
    result.datasets["wms_mapping"] = wms
    result.datasets["wms_blocked"] = blocked
    if len(minimum_audit):
        result.datasets["wms_minimum_order_audit"] = minimum_audit
    if live_ledger:
        result.datasets["wms_live_inventory_end"] = pd.DataFrame(
            [{"ITEM_SKUCODE": k[0], "FACILITY": k[1], "LIVE_QTY_REMAINING": int(v)}
             for k, v in sorted(live_ledger.items())])
    base_flags = []
    for row in result.datasets["sku_dim"].to_dict("records"):
        if _text(row.get("COLOUR_ISSUE_CODE")):
            base_flags.append({"RUN_ID": run_id, "STAGE": "SKU_DIM", "ENTITY_TYPE": "SKU_GROUP", "ENTITY_KEY": row["SKU_GROUP"],
                               "ISSUE_CODE": row["COLOUR_ISSUE_CODE"], "SEVERITY": "WARNING", "DETAILS": row.get("RAW_COLOUR", ""),
                               "PROCESSING_OUTCOME": "COLOUR_SCORED_AS_OTHERS" if row["NORMALIZED_COLOUR"] == "Others" else "RETAINED"})
        if row.get("NORMALIZED_FIT") == "OTHERS":
            base_flags.append({"RUN_ID": run_id, "STAGE": "FIT_NORMALIZATION", "ENTITY_TYPE": "SKU_GROUP", "ENTITY_KEY": row["SKU_GROUP"],
                               "ISSUE_CODE": "FIT_UNMAPPED_QUARANTINED", "SEVERITY": "BLOCKED_ROW", "DETAILS": row.get("RAW_FIT", ""),
                               "PROCESSING_OUTCOME": "EXCLUDED_FROM_NEED_AND_ALLOCATION"})
    for row in result.datasets["store_dim"].to_dict("records"):
        if row.get("HARDCODED_EXCLUDED"):
            base_flags.append({"RUN_ID": run_id, "STAGE": "STORE_SCOPE", "ENTITY_TYPE": "BRANCH_CODE", "ENTITY_KEY": row["BRANCH_CODE"],
                               "ISSUE_CODE": "STORE_HARDCODED_EXCLUSION", "SEVERITY": "BLOCKED_ROW", "DETAILS": f"{row.get('STORE_NAME','')} | {row.get('HARDCODED_EXCLUSION_REASON','A+B_OR_CLOSED_STORE')}",
                               "PROCESSING_OUTCOME": "EXCLUDED_FROM_RUN"})
        if not _text(row.get("ZONE")):
            base_flags.append({"RUN_ID": run_id, "STAGE": "STORE_DIM", "ENTITY_TYPE": "BRANCH_CODE", "ENTITY_KEY": row["BRANCH_CODE"],
                               "ISSUE_CODE": "STORE_ZONE_MISSING", "SEVERITY": "BLOCKED_ROW", "DETAILS": row.get("STORE_NAME", ""),
                               "PROCESSING_OUTCOME": "EXCLUDED_FROM_ALLOCATION"})
        dependency_flags = {
            "HAS_OFFLINE_MASTER": ("STORE_MASTER_MISSING", "EXCLUDED_IF_DEPENDENCY_REQUIRED"),
            "HAS_IDEAL": ("STORE_IDEAL_MISSING", "EXCLUDED_FROM_ALLOCATION"),
            "HAS_STORE_CATEGORY_DELTA": ("STORE_DELTA_MISSING", "EXCLUDED_IF_ZONE_UNAVAILABLE"),
            "HAS_TARGET": ("STORE_TARGET_SOURCE_ROW_MISSING", "FALLBACK_RANK_ASSIGNED_IF_POSITIVE_NEED"),
            "HAS_UC_MAPPING": ("WMS_STORE_CODE_UNMAPPED", "AFFECTED_WMS_ROWS_BLOCKED"),
        }
        for field, (code, outcome) in dependency_flags.items():
            if not bool(row.get(field, False)):
                base_flags.append({"RUN_ID": run_id, "STAGE": "STORE_DEPENDENCY", "ENTITY_TYPE": "BRANCH_CODE", "ENTITY_KEY": row["BRANCH_CODE"],
                                   "ISSUE_CODE": code, "SEVERITY": "WARNING" if code != "STORE_IDEAL_MISSING" else "BLOCKED_ROW",
                                   "DETAILS": row.get("STORE_NAME", ""), "PROCESSING_OUTCOME": outcome})
        if row.get("FILTER_REASON") == "STORE_MISSING_DELIVERY_RULE":
            base_flags.append({"RUN_ID": run_id, "STAGE": "DELIVERY_FILTER", "ENTITY_TYPE": "BRANCH_CODE", "ENTITY_KEY": row["BRANCH_CODE"],
                               "ISSUE_CODE": "STORE_MISSING_DELIVERY_RULE", "SEVERITY": "BLOCKED_ROW", "DETAILS": row.get("STORE_NAME", ""),
                               "PROCESSING_OUTCOME": "EXCLUDED_FROM_ALLOCATION"})
        if row.get("STORE_NAME_CONFLICT"):
            base_flags.append({"RUN_ID": run_id, "STAGE": "STORE_DIM", "ENTITY_TYPE": "BRANCH_CODE", "ENTITY_KEY": row["BRANCH_CODE"],
                               "ISSUE_CODE": "STORE_NAME_CONFLICT", "SEVERITY": "WARNING", "DETAILS": row.get("STORE_NAME", ""),
                               "PROCESSING_OUTCOME": "FIRST_NONEMPTY_NAME_RETAINED"})
    for row in result.datasets["priority"].to_dict("records"):
        if _text(row.get("PROCESS_FLAG_CODES")):
            for code in row["PROCESS_FLAG_CODES"].split("|"):
                base_flags.append({"RUN_ID": run_id, "STAGE": "PRIORITY", "ENTITY_TYPE": "BRANCH_CODE", "ENTITY_KEY": row["BRANCH_CODE"],
                                    "ISSUE_CODE": code, "SEVERITY": "WARNING", "DETAILS": row.get("TARGET_STATUS", ""),
                                    "PROCESSING_OUTCOME": "FALLBACK_RANK_ASSIGNED"})
        base_stock=pd.to_numeric(row.get("BASE_STOCK"),errors="coerce")
        if pd.isna(base_stock) or base_stock<=0:
            base_flags.append({"RUN_ID":run_id,"STAGE":"STORE_DEPENDENCY","ENTITY_TYPE":"BRANCH_CODE","ENTITY_KEY":row["BRANCH_CODE"],
                               "ISSUE_CODE":"STORE_BASE_STOCK_MISSING_OR_ZERO","SEVERITY":"BLOCKED_ROW","DETAILS":_text(row.get("BASE_STOCK")),
                               "PROCESSING_OUTCOME":"EXCLUDED_FROM_ALLOCATION"})
    for row in result.datasets["need_components"].to_dict("records"):
        depth=pd.to_numeric(row.get("DEPTH"),errors="coerce")
        if pd.isna(depth) or depth<=0:
            base_flags.append({"RUN_ID":run_id,"STAGE":"STORE_FIT_DEPENDENCY","ENTITY_TYPE":"BRANCH_FIT",
                               "ENTITY_KEY":f"{row['BRANCH_CODE']}|{row.get('NORMALIZED_FIT','')}","ISSUE_CODE":"STORE_FIT_DEPTH_MISSING_OR_INVALID",
                               "SEVERITY":"BLOCKED_ROW","DETAILS":_text(row.get("DEPTH")),"PROCESSING_OUTCOME":"EXCLUDED_FROM_ALLOCATION"})
    for row in result.datasets["unmapped_fit_corrections"].to_dict("records"):
        base_flags.append({"RUN_ID": run_id, "STAGE": "FIT_NORMALIZATION", "ENTITY_TYPE": "RAW_FIT",
                           "ENTITY_KEY": f"{row.get('SOURCE', '')}|{row.get('RAW_FIT', '')}",
                           "ISSUE_CODE": "FIT_UNMAPPED_QUARANTINED", "SEVERITY": "BLOCKED_ROW",
                           "DETAILS": f"rows={row.get('AFFECTED_ROW_COUNT', 0)} skus={row.get('AFFECTED_SKU_COUNT', 0)} branches={row.get('AFFECTED_BRANCH_COUNT', 0)}",
                           "PROCESSING_OUTCOME": "EXCLUDED_FROM_NEED_AND_ALLOCATION"})
    master_colours = sources["offline_master"].copy()
    master_colours["BRANCH_CODE"] = master_colours["BRANCH_CODE"].map(normalize_branch)
    master_colours["SKU_GROUP"] = master_colours["SKU_GROUP"].map(normalize_sku)
    master_colours["NORMALIZED_COLOUR"] = master_colours["COLOR"].map(lambda x: normalize_colour(x, spec))
    for row in master_colours[master_colours["NORMALIZED_COLOUR"].eq("Others") & master_colours["COLOR"].map(lambda x: not _text(x) or normalize_token(x) not in spec.colour_aliases["Others"])].drop_duplicates(["BRANCH_CODE","SKU_GROUP"]).to_dict("records"):
        base_flags.append({"RUN_ID": run_id, "STAGE": "STORE_COLOUR", "ENTITY_TYPE": "STORE_SKU", "ENTITY_KEY": f"{row['BRANCH_CODE']}|{row['SKU_GROUP']}",
                           "ISSUE_CODE": "STORE_COLOUR_MISSING_OR_INVALID", "SEVERITY": "WARNING", "DETAILS": _text(row.get("COLOR")),
                           "PROCESSING_OUTCOME": "COLOUR_SCORED_AS_OTHERS"})
    mismatch = result.datasets["candidate_base"]
    for row in mismatch[mismatch.get("WAREHOUSE_FIT_MISMATCH", False)].to_dict("records") if len(mismatch) else []:
        base_flags.append({"RUN_ID": run_id, "STAGE": "CANDIDATE_DIM", "ENTITY_TYPE": "SKU_GROUP", "ENTITY_KEY": row["SKU_GROUP"],
                           "ISSUE_CODE": "SKU_WAREHOUSE_FIT_MISMATCH", "SEVERITY": "WARNING",
                           "DETAILS": f"catalogue={row.get('NORMALIZED_FIT')} warehouse={row.get('WAREHOUSE_NORMALIZED_FIT')}",
                           "PROCESSING_OUTCOME": "CATALOGUE_FIT_USED"})
    result.datasets["flagged_issues"] = pd.concat([pd.DataFrame(base_flags), flags], ignore_index=True) if base_flags or len(flags) else pd.DataFrame(columns=["RUN_ID","STAGE","ENTITY_TYPE","ENTITY_KEY","ISSUE_CODE","SEVERITY","DETAILS","PROCESSING_OUTCOME"])
    reason_codes = set()
    events = result.datasets.get("candidate_evaluations", pd.DataFrame())
    if len(events): reason_codes |= {x for x in events["REASON_CODE"].astype(str) if x and x != "FEASIBLE"}
    unfilled = result.datasets.get("unfulfilled_need", pd.DataFrame())
    if len(unfilled):
        reason_codes |= {x for x in unfilled["PRIMARY_REASON"].astype(str) if x}
        for value in unfilled["CONTRIBUTING_REASONS"].astype(str): reason_codes |= {x for x in value.split("|") if x}
    if len(result.datasets["flagged_issues"]): reason_codes |= set(result.datasets["flagged_issues"]["ISSUE_CODE"].astype(str))
    result.datasets["reason_code_catalogue"] = pd.DataFrame([
        {"RULE_VERSION":spec.rule_version,"REASON_CODE":code,"CATEGORY":code.split("_")[0],
         "BUSINESS_WORDING":code.replace("_"," ").title(),"ACTIVE_FLAG":True}
        for code in sorted(reason_codes)])
    result.datasets["decision_events_summary"] = (events.groupby(["PASS","DECISION","REASON_CODE"], dropna=False, as_index=False).size().rename(columns={"size":"EVENT_COUNT"})
                                                    if len(events) else pd.DataFrame(columns=["PASS","DECISION","REASON_CODE","EVENT_COUNT"]))
    if len(unfilled):
        result.datasets["reason_summary"] = unfilled.groupby(["PRIMARY_REASON"], dropna=False, as_index=False).size().rename(columns={"size":"UNFILLED_OPTION_COUNT"})
    else:
        result.datasets["reason_summary"] = pd.DataFrame(columns=["PRIMARY_REASON","UNFILLED_OPTION_COUNT"])
    fallback = result.datasets.get("depth_fallback_audit", pd.DataFrame())
    result.datasets["depth_fallback_summary"] = (fallback.groupby(["ORIGINAL_DEPTH","EFFECTIVE_DEPTH","RESULT"], dropna=False, as_index=False)
                                                   .agg(OPTION_COUNT=("NEED_SLOT","size"),UNITS_REDUCED=("DEPTH_REDUCTION","sum"))
                                                   if len(fallback) else pd.DataFrame(columns=["ORIGINAL_DEPTH","EFFECTIVE_DEPTH","RESULT","OPTION_COUNT","UNITS_REDUCED"]))
    result.datasets["colour_scorecard"] = build_colour_scorecard(result, sources, run_id, spec)
    result.datasets["colour_scorecard_rollups"] = build_colour_rollups(result, run_id, spec)
    result.datasets["store_reconciliation"] = build_store_reconciliation(result, run_id)
    result.datasets["allocation_overview"] = build_allocation_overview(result, run_id)
    source_audit = build_source_audit(sources, run_id, run_as_of_ts)
    if extraction_audit is not None and len(extraction_audit):
        ext = extraction_audit.copy()
        keep = [c for c in ("SOURCE", "QUERY_SECONDS", "EXTRACTION_TS_IST") if c in ext]
        source_audit = source_audit.drop(columns=[c for c in keep if c != "SOURCE"], errors="ignore").merge(ext[keep], on="SOURCE", how="left")
    result.datasets["source_audit"] = source_audit
    validate_result(result, wms, blocked, config, run_id, spec)
    result.datasets["validation_summary"] = result.datasets["validation_results"].groupby("STATUS", as_index=False).size().rename(columns={"size":"CHECK_COUNT"})
    result.metrics["wms_feasible_units"] = int(wms["WMS_FEASIBLE_QTY"].sum()) if len(wms) else 0
    result.metrics["wms_blocked_units"] = int(blocked["BLOCKED_QTY"].sum()) if len(blocked) else 0
    return result
