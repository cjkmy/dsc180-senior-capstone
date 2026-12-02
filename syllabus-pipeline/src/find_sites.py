"""Find personal websites for outreach-list instructors from a department directory.

Usage (run from syllabus-pipeline/):
    python src/find_sites.py --subject MATH --directory https://math.ucsd.edu/people/directory

Only instructors on the outreach list (taught the same course in 2+ years,
2022-2025, per ../outreach_courses_2022_2025.csv) for that subject are kept.
Directory rows are matched by email first, then by last name + first name.

Reads any directory page with a table that has Email and Website columns
(the format used by UCSD's Drupal department sites). Writes/updates:
    scrape/sites.csv                    instructor,url,email,subject,matched_by,directory
    scrape/unmatched_<SUBJECT>.csv      outreach instructors with no site found (fill by hand)
Rows already in sites.csv are kept, so hand-added URLs survive re-runs.
"""
import argparse
import re
from pathlib import Path
from urllib.parse import urljoin

import pandas as pd
import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
OUTREACH = ROOT.parent / "outreach_courses_2022_2025.csv"
SITES = ROOT / "scrape" / "sites.csv"
UA = "syllabus-research-crawler/0.1 (academic research; respects robots.txt)"
SITE_FIELDS = ["instructor", "url", "email", "subject", "matched_by", "directory"]


def name_key(last: str, first: str) -> str:
    clean = lambda s: re.sub(r"[^a-z]", "", s.lower())
    first = first.strip().split()
    return f"{clean(last)}|{clean(first[0]) if first else ''}"


def key_from_outreach(name: str) -> str:
    if "," not in name:
        return ""
    last, first = name.split(",", 1)
    return name_key(last, first)


def parse_directory(url: str) -> pd.DataFrame:
    r = requests.get(url, headers={"User-Agent": UA}, timeout=60)
    r.raise_for_status()
    soup = BeautifulSoup(r.content, "html.parser")
    rows = []
    for table in soup.find_all("table"):
        hdr = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
        col = lambda *names: next((i for i, h in enumerate(hdr) if any(n in h for n in names)), None)
        i_first, i_last, i_email = col("first"), col("last"), col("email")
        i_site = col("website", "homepage", "web page")
        if i_email is None or i_site is None:
            continue
        for tr in table.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) <= max(i_email, i_site):
                continue
            a = tds[i_site].find("a", href=True)
            site = urljoin(url, a["href"]) if a else ""
            email = tds[i_email].get_text(" ", strip=True).lower()
            first = tds[i_first].get_text(" ", strip=True) if i_first is not None else ""
            last = tds[i_last].get_text(" ", strip=True) if i_last is not None else ""
            rows.append({"first": first, "last": last, "email": email, "url": site,
                         "key": name_key(last, first)})
    if not rows:
        raise SystemExit(f"No table with Email and Website columns found at {url}")
    return pd.DataFrame(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--subject", required=True, help="department code in the grades data, e.g. MATH")
    ap.add_argument("--directory", required=True, action="append", help="directory page URL (repeatable)")
    ap.add_argument("--outreach", type=Path, default=OUTREACH)
    a = ap.parse_args()
    subject = a.subject.upper()

    o = pd.read_csv(a.outreach, dtype={"Course": str})
    people = o[o["Subject"] == subject].drop_duplicates("Instructor")[["Instructor", "Email"]]
    people["key"] = people["Instructor"].map(key_from_outreach)
    people["email_l"] = people["Email"].str.lower()

    d = pd.concat([parse_directory(u).assign(directory=u) for u in a.directory])
    d = d[d["url"] != ""].drop_duplicates("email")
    by_email = d.set_index("email")
    # only use name keys that identify one person
    uniq = d.groupby("key").filter(lambda g: len(g) == 1).set_index("key")

    found, missing = [], []
    for p in people.itertuples():
        if isinstance(p.email_l, str) and p.email_l in by_email.index:
            hit, how = by_email.loc[p.email_l], "email"
        elif p.key and p.key in uniq.index:
            hit, how = uniq.loc[p.key], "name"
        else:
            missing.append({"instructor": p.Instructor, "email": p.Email if isinstance(p.Email, str) else ""})
            continue
        found.append({"instructor": p.Instructor, "url": hit["url"],
                      "email": p.Email if isinstance(p.Email, str) else hit.name if how == "email" else "",
                      "subject": subject, "matched_by": how, "directory": hit["directory"]})

    SITES.parent.mkdir(parents=True, exist_ok=True)
    old = pd.read_csv(SITES, dtype=str).fillna("") if SITES.exists() else pd.DataFrame(columns=SITE_FIELDS)
    for c in SITE_FIELDS:
        if c not in old.columns:
            old[c] = ""
    new = pd.DataFrame(found, columns=SITE_FIELDS)
    merged = pd.concat([old[SITE_FIELDS], new[~new["instructor"].isin(old["instructor"])]])
    merged.to_csv(SITES, index=False)
    pd.DataFrame(missing, columns=["instructor", "email"]).assign(url="").to_csv(
        SITES.parent / f"unmatched_{subject}.csv", index=False)

    print(f"{subject} outreach instructors: {len(people)}")
    print(f"  website found: {len(found)}  (by email {sum(f['matched_by'] == 'email' for f in found)}, "
          f"by name {sum(f['matched_by'] == 'name' for f in found)})")
    print(f"  no website in directory: {len(missing)}  -> scrape/unmatched_{subject}.csv")
    print(f"  sites.csv now has {len(merged)} rows")


if __name__ == "__main__":
    main()
