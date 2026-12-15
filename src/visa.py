"""Visa / work-authorization info for a job.

Two signals:
1. What the posting itself says (sponsorship offered, not offered,
   citizenship or clearance required, E-Verify for STEM OPT).
2. The employer's H-1B history from USCIS data (data/h1b_sponsors.json,
   built with build_h1b_table.py). Shown when the posting says nothing.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from common import ROOT

F = re.I

NO_SPONSOR = [re.compile(p, F) for p in [
    r"\b(not|unable to|cannot|can't|won't|will not|do not|does not|don't|are not able to|is not able to)\s+"
    r"(be able to\s+)?(currently\s+)?(provide|offer|support|consider|sponsor)\w*\s*(any\s+)?(\w+\s+){0,3}(visa|sponsor|immigration)",
    r"\bwithout\s+(the\s+)?(need\s+for\s+|requiring\s+)?(current\s+or\s+future\s+|future\s+|any\s+)?(employer\s+|employment\s+|visa\s+)?sponsorship",
    r"\bno\s+(visa\s+|h-?1b\s+)?sponsorship",
    r"\bsponsorship\s+(is\s+)?not\s+(available|offered|provided|possible)",
    r"\bnot\s+eligible\s+for\s+(visa\s+)?sponsorship",
]]
CITIZEN_ONLY = [re.compile(p, F) for p in [
    r"\b(must\s+be\s+(a\s+)?|requires?\s+(being\s+)?(a\s+)?)u\.?s\.?\s+citizen",
    r"\bu\.?s\.?\s+citizenship\s+(is\s+)?(required|mandatory)",
    r"\b(only\s+)?u\.?s\.?\s+citizens\s+(only|are\s+eligible)",
    r"\b(active\s+)?(secret|top\s+secret|ts/sci|security)\s+clearance\s+(is\s+)?(required|needed|must)",
    r"\b(must|able\s+to)\s+(obtain|hold|maintain)\s+(an?\s+)?(active\s+)?(u\.?s\.?\s+)?(government\s+)?security\s+clearance",
    r"\bitar\b",
    r"\bgreen\s+card\s+holders?\s+(or\s+u\.?s\.?\s+citizens\s+)?only",
]]
YES_SPONSOR = [re.compile(p, F) for p in [
    r"\b(visa|h-?1b|immigration)\s+sponsorship\s+(is\s+)?(available|provided|offered|supported|possible)",
    r"\b(we|will|can|able\s+to|happy\s+to|open\s+to)\s+(also\s+)?(provide\s+|offer\s+)?sponsor\w*\s+(\w+\s+){0,2}(visa|h-?1b|work\s+authori)",
    r"\bsponsorship\s+(is\s+)?available",
    r"\bh-?1b\s+(transfers?|sponsorship)\s+(are\s+|is\s+)?(welcome|available|supported|considered)",
    r"\b(offer|provide)s?\s+(visa|h-?1b|immigration)\s+(sponsorship|support)",
]]
E_VERIFY = re.compile(r"\be-?\s?verify\b", F)
HN_VISA = re.compile(r"\|\s*VISA\b|\bVISA\s*(\||$)|\bVisa sponsorship\b", re.I)

SUFFIXES = re.compile(r"\b(inc|incorporated|llc|l\.l\.c|corp|corporation|co|company|ltd|limited|lp|llp|plc|pbc|"
                      r"holdings?|usa|us|america|technologies|technology|labs?)\b\.?", F)


def norm_company(name: str) -> str:
    n = re.sub(r"\(.*?\)", " ", (name or "").lower())
    n = re.sub(r"[^a-z0-9& ]", " ", n)
    n = SUFFIXES.sub(" ", n)
    return re.sub(r"\s+", " ", n).strip()


_table: dict | None = None


def sponsor_table() -> dict:
    global _table
    if _table is None:
        p = ROOT / "data" / "h1b_sponsors.json"
        _table = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return _table


@dataclass
class VisaInfo:
    status: str          # "yes" | "no" | "citizen" | "mixed" | "unknown"
    label: str           # one line for Discord / email
    h1b: int | None = None


def h1b_line(company: str, h1b_name: str | None = None) -> tuple[str | None, int | None]:
    rec = sponsor_table().get(norm_company(h1b_name or company))
    if not rec or not rec.get("approvals"):
        return None, None
    n, fy = int(rec["approvals"]), rec.get("fy")
    return f"{n:,} H-1B approvals{f' in FY{fy}' if fy else ''} (USCIS)", n


def classify(text: str, company: str, h1b_name: str | None = None, hn: bool = False) -> VisaInfo:
    text = re.sub(r"\s+", " ", text or "")
    no = any(p.search(text) for p in NO_SPONSOR)
    citizen = any(p.search(text) for p in CITIZEN_ONLY)
    rest = text
    for p in NO_SPONSOR:          # so "no sponsorship available" doesn't also count as a yes
        rest = p.sub(" ", rest)
    yes = any(p.search(rest) for p in YES_SPONSOR) or (hn and bool(HN_VISA.search(text[:300])))
    everify = bool(E_VERIFY.search(text))
    hist, n = h1b_line(company, h1b_name)

    if citizen:
        info = VisaInfo("citizen", "🇺🇸 US citizens / clearance only")
    elif yes and no:
        info = VisaInfo("mixed", "⚠️ Posting is unclear on sponsorship. Ask the recruiter")
    elif no:
        info = VisaInfo("no", "❌ No visa sponsorship (stated in posting)")
    elif yes:
        info = VisaInfo("yes", "✅ Visa sponsorship mentioned in posting")
    else:
        info = VisaInfo("unknown", "❔ Sponsorship not stated")
    extras = []
    if hist and info.status in ("unknown", "yes", "mixed"):
        extras.append(f"employer had {hist}")
    if everify and info.status != "citizen":
        extras.append("E-Verify employer (needed for STEM OPT)")
    if extras:
        info.label += " · " + " · ".join(extras)
    info.h1b = n
    return info
