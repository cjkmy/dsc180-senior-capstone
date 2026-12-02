"""Scrape instructors' teaching pages for course syllabi.

Usage (run from syllabus-pipeline/):
    python src/scrape_sites.py                       # every site in scrape/sites.csv
    python src/scrape_sites.py --url https://danielgrier.com/teaching.html \
        --instructor "Grier, Daniel"                 # one site
    python src/scrape_sites.py --years 2022-2025     # term range (default 2022-2025)
    python src/scrape_sites.py --ingest              # also register found syllabi in the manifest

How it works:
  Only instructors on the outreach list (../outreach_courses_2022_2025.csv:
  same course taught in 2+ years, 2022-2025) are scraped, and only their
  repeated courses are collected. The grades data says which terms they taught
  each one, so no guessing is needed about which offerings exist.

  1. Fetch the page in sites.csv (a homepage or teaching page) and any
     Teaching / Courses / Classes page it links to on the same site.
  2. Find links whose text, list item, or URL names one of the instructor's
     repeated courses (subject codes come from data/ucsd_all_grades.csv, so
     "APM 5402", a room, is not mistaken for a course).
       - Link names a term in range (".../CSE291/Fa22", "Winter 2024"):
         fetch that page.
       - Link has no term in its URL (a course site reused every quarter,
         e.g. ~gptesler/20c): fetch the Internet Archive (Wayback) copy
         captured during each term they taught it.
  3. On each course page, also follow links labelled syllabus / course info /
     policies / logistics.
  4. Dead links and unreachable hosts (mathweb.ucsd.edu is campus/VPN-only)
     fall back to Wayback. term_verified=True only when the URL, the page text,
     or a snapshot within 75 days of mid-term confirms the term; --ingest only
     registers verified rows that look like syllabi.
  5. Flag each document: has_grading, has_policy (integrity/collaboration),
     mentions_ai. Stub pages that point to Canvas usually have none of these.

Outputs:
  data/scraped/files/<instructor>/<COURSE>_<TERM>[_n].<ext>
  data/scraped/candidates.csv   one row per URL tried (re-runs skip URLs already fetched)

Login-only hosts (Canvas, Piazza, Gradescope, Ed, ...) are recorded with
status=login_required and never fetched. robots.txt is respected, and each
host is contacted at most once every --delay seconds.
"""
import argparse
import csv
import re
import time
from pathlib import Path
from urllib import robotparser
from urllib.parse import urldefrag, urljoin, urlparse

import pandas as pd
import requests
from bs4 import BeautifulSoup

from ingest import ingest, load_manifest, write_manifest

ROOT = Path(__file__).resolve().parent.parent
SITES = ROOT / "scrape" / "sites.csv"
GRADES = ROOT.parent / "data" / "ucsd_all_grades.csv"
OUTREACH = ROOT.parent / "outreach_courses_2022_2025.csv"
OUT = ROOT / "data" / "scraped"
FILES = OUT / "files"
CANDIDATES = OUT / "candidates.csv"

UA = "syllabus-research-crawler/0.1 (academic research; respects robots.txt)"
MAX_BYTES = 25 * 1024 * 1024
LOGIN_HOSTS = ("canvas.ucsd.edu", "piazza.com", "gradescope.com", "edstem.org",
               "campuswire.com", "drive.google.com", "docs.google.com", "tritoned.ucsd.edu")
SKIP_HOSTS = ("youtube.com", "youtu.be", "amazon.com", "map.concept3d.com", "zoom.us")
SYLLABUS_LINK = re.compile(r"syllab|course\s*info|courseinfo|polic|logistic|administrivia|"
                           r"about\s+(this|the)\s+course|course\s+overview", re.I)
NOT_SYLLABUS = re.compile(r"privacy|cookie|terms\s*(of|&)\s*(use|service)|accessibility|"
                          r"nondiscrimination|title\s*ix|student.conduct", re.I)
# middle of each quarter, for picking the Wayback snapshot of a term
TERM_MID = {"FA": "1101", "WI": "0215", "SP": "0501", "SU": "0801", "S1": "0715", "S2": "0815"}
SNAPSHOT_WINDOW_DAYS = 75

SEASONS = {"fall": "FA", "autumn": "FA", "winter": "WI", "spring": "SP", "summer": "SU"}
TERM_LONG = re.compile(r"\b(fall|autumn|winter|spring|summer)\s*(?:quarter|term)?\s*,?\s*(20\d{2}|'\d{2})\b", re.I)
TERM_SHORT = re.compile(r"(?<![A-Za-z])(fa|wi|sp|su|ss1|ss2|s1|s2)[-_ ]?'?(20\d{2}|\d{2})(?!\d)", re.I)
YEAR_IN_PATH = re.compile(r"(?<!\d)20[0-3]\d(?!\d)")

FIELDS = ["instructor", "course", "all_courses", "term", "term_verified", "url", "final_url",
          "found_on", "kind", "source", "snapshot_date", "status", "content_type", "local_path",
          "chars", "has_grading", "has_policy", "mentions_ai"]

GRADING = re.compile(r"\bgrad(e|es|ed|ing)\b.{0,80}\d{1,3}\s*%|\d{1,3}\s*%.{0,80}\bgrad(e|es|ed|ing)\b|grading\s+(policy|breakdown|scheme)", re.I | re.S)
POLICY = re.compile(r"academic\s+integrity|collaboration\s+policy|cheating|plagiari|honor\s+code", re.I)
AI = re.compile(r"chat\s?gpt|generative\s+ai|\bgen\s?ai\b|large\s+language\s+model|\bLLMs?\b|copilot|"
                r"\bAI\b\s+(tool|assist|use|policy|model)|artificial\s+intelligence|claude|gemini", re.I)


# ---------- parsing ----------

def load_subjects() -> set[str]:
    return set(pd.read_csv(GRADES, encoding="utf-8-sig", usecols=["Subject"])["Subject"].str.upper())


def course_regex(subjects: set[str]) -> re.Pattern:
    alt = "|".join(sorted((re.escape(s) for s in subjects), key=len, reverse=True))
    return re.compile(rf"(?<![A-Za-z])({alt})\s*-?\s*(\d{{1,3}}[A-Z]{{0,2}})(?![\dA-Za-z])", re.I)


def find_courses(text: str, rx: re.Pattern) -> list[str]:
    out = []
    for subj, num in rx.findall(text):
        c = f"{subj.upper()} {num.upper()}"
        if c not in out:
            out.append(c)
    return out


def find_term(text: str) -> str | None:
    m = TERM_LONG.search(text)
    if m:
        season, yr = m.groups()
        return SEASONS[season.lower()] + yr[-2:]
    m = TERM_SHORT.search(text)
    if m:
        season, yr = m.groups()
        return season.upper().replace("SS", "S") + yr[-2:]
    return None


def term_named(text: str, term: str) -> bool:
    """Does the text name this exact term (e.g. 'Spring 2023', 'SP23')?"""
    return any(find_term(m.group(0)) == term
               for rx in (TERM_LONG, TERM_SHORT) for m in rx.finditer(text))


def term_timestamp(term: str) -> str:
    return f"20{term[2:]}{TERM_MID.get(term[:2], '0101')}"


def days_apart(ts1: str, ts2: str) -> int:
    from datetime import date
    d = lambda t: date(int(t[:4]), int(t[4:6]), int(t[6:8]))
    return abs((d(ts1) - d(ts2)).days)


def link_context(a) -> str:
    """Text of the smallest enclosing block that still looks like one list entry."""
    node, best = a, a.get_text(" ", strip=True)
    for _ in range(4):
        node = node.parent
        if node is None or node.name in ("body", "html"):
            break
        t = node.get_text(" ", strip=True)
        if len(t) > 400:
            break
        best = t
        if node.name in ("li", "tr", "p", "dd", "h1", "h2", "h3", "h4", "h5", "h6"):
            break
    return best


def classify(text: str) -> dict:
    return {"has_grading": bool(GRADING.search(text)), "has_policy": bool(POLICY.search(text)),
            "mentions_ai": bool(AI.search(text))}


# ---------- fetching ----------

class Fetcher:
    def __init__(self, delay: float):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self.delay = delay
        self.last: dict[str, float] = {}
        self.robots: dict[str, robotparser.RobotFileParser | None] = {}
        self.dead: set[str] = set()  # hosts that refused/timed out: go straight to Wayback
        self.cache: dict[str, requests.Response] = {}

    def allowed(self, url: str) -> bool:
        p = urlparse(url)
        base = f"{p.scheme}://{p.netloc}"
        if p.netloc in self.dead:
            return True  # we'll only read the archive.org copy
        if base not in self.robots:
            rp = robotparser.RobotFileParser()
            try:
                r = self.s.get(base + "/robots.txt", timeout=15)
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
            except (requests.ConnectionError, requests.Timeout):
                self.dead.add(p.netloc)
                print(f"   ! {p.netloc} unreachable (off-campus? try UCSD VPN); using Wayback copies")
                rp.parse([])
            except requests.RequestException:
                rp.parse([])
            self.robots[base] = rp
        return self.robots[base].can_fetch(UA, url)

    def get(self, url: str) -> requests.Response | None:
        host = urlparse(url).netloc
        if host in self.dead:
            return None
        if url in self.cache:
            return self.cache[url]
        wait = self.delay - (time.time() - self.last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        self.last[host] = time.time()
        try:
            r = self.s.get(url, timeout=30, stream=True)
            body = r.raw.read(MAX_BYTES + 1, decode_content=True)
            r._content = body[:MAX_BYTES]
            if r.status_code == 200:
                self.cache[url] = r
            return r
        except (requests.ConnectionError, requests.Timeout) as e:
            failed = urlparse(e.request.url).netloc if getattr(e, "request", None) is not None else host
            if "archive.org" not in failed and failed not in self.dead:
                self.dead.add(failed)
                print(f"   ! {failed} unreachable (off-campus? try UCSD VPN); using Wayback copies")
            return None
        except requests.RequestException:
            return None

    def page(self, url: str) -> requests.Response | None:
        """Live page, else the latest Wayback copy."""
        r = self.get(url) if self.allowed(url) else None
        if r is None or r.status_code >= 400:
            r, _ = self.wayback(url)
        return r

    def snapshot(self, url: str, timestamp: str | None) -> dict | None:
        q = "https://archive.org/wayback/available?url=" + requests.utils.quote(url, safe="")
        if timestamp:
            q += "&timestamp=" + timestamp
        r = self.get(q)
        try:
            snap = r.json()["archived_snapshots"]["closest"]
        except (AttributeError, ValueError, KeyError, TypeError):
            return None
        return snap if snap.get("available") and snap.get("status", "200") == "200" else None

    def wayback(self, url: str, timestamp: str | None = None) -> tuple[requests.Response | None, str]:
        """Closest archived copy (to `timestamp`, else the newest) across the URL's
        known host aliases. Returns (response, snapshot yyyymmdd)."""
        snaps = [s for u in host_aliases(url) if (s := self.snapshot(u, timestamp))]
        if not snaps:
            return None, ""
        if timestamp:
            snap = min(snaps, key=lambda s: days_apart(s["timestamp"][:8], timestamp))
        else:
            snap = max(snaps, key=lambda s: s["timestamp"])
        # id_ returns the original bytes without the Wayback toolbar
        raw = re.sub(r"/web/(\d+)/", r"/web/\1id_/", snap["url"], count=1)
        r = self.get(raw)
        ok = r is not None and r.status_code == 200
        return (r, snap["timestamp"][:8]) if ok else (None, "")


WAYBACK_PREFIX = re.compile(r"^https?://web\.archive\.org/web/\d+(?:[a-z]{2}_)?/", re.I)


def unwayback(url: str) -> str:
    """Links resolved against an archived page point into archive.org; map back to the original."""
    u = WAYBACK_PREFIX.sub("", url)
    u = re.sub(r"^(https?):/+", r"\1://", u)  # urljoin collapses the embedded "//"
    return u if u.startswith("http") else "http://" + u


# The same personal pages have lived under several hosts; Wayback indexes each separately.
HOST_ALIASES = [{"www.math.ucsd.edu", "math.ucsd.edu", "mathweb.ucsd.edu"}]


def host_aliases(url: str) -> list[str]:
    p = urlparse(url)
    out = [url]
    for group in HOST_ALIASES:
        if p.netloc in group and p.path.startswith("/~"):
            out += [p._replace(netloc=h, scheme="https").geturl() for h in sorted(group - {p.netloc})]
    return out


def ext_for(resp: requests.Response, url: str) -> str:
    ct = resp.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if "pdf" in ct or url.lower().endswith(".pdf"):
        return ".pdf"
    if "wordprocessingml" in ct or url.lower().endswith(".docx"):
        return ".docx"
    if "html" in ct or "xml" in ct or ct == "" or url.lower().endswith((".html", ".htm", "/")):
        return ".html"
    if ct.startswith("text/"):
        return ".txt"
    return ""


def doc_text(content: bytes, ext: str) -> str:
    if ext == ".html":
        soup = BeautifulSoup(content, "html.parser")
        for t in soup(["script", "style", "nav"]):
            t.decompose()
        return soup.get_text(" ", strip=True)
    if ext == ".pdf":
        import pymupdf
        with pymupdf.open(stream=content, filetype="pdf") as d:
            return " ".join(p.get_text() for p in d)
    if ext == ".docx":
        import io
        import docx
        return " ".join(p.text for p in docx.Document(io.BytesIO(content)).paragraphs)
    return content.decode("utf-8", "replace")


def content_of(r: requests.Response) -> bytes:
    return r.content


def slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_") or "unknown"


# ---------- crawl ----------

def fetch_doc(f: Fetcher, url: str, base_row: dict, at_term: bool = False) -> tuple[dict, bytes | None, str]:
    """Fetch url (live, falling back to Wayback). at_term=True is for a URL reused
    every quarter: use the live page only if it names the row's term, otherwise
    the Wayback snapshot nearest that term."""
    if at_term:
        row, content, ext = fetch_doc(f, url, base_row)
        if row["status"] == "ok" and row["source"] != "wayback" and row["term_verified"]:
            return row, content, ext
    row = {**base_row, "url": url, "final_url": "", "source": "instructor", "snapshot_date": "",
           "status": "", "content_type": "", "local_path": "", "chars": 0, "term_verified": False,
           "has_grading": False, "has_policy": False, "mentions_ai": False}
    ts = term_timestamp(row["term"])
    host = urlparse(url).netloc.lower()
    if any(host == h or host.endswith("." + h) for h in LOGIN_HOSTS):
        row["status"] = "login_required"
        return row, None, ""
    if not f.allowed(url):
        row["status"] = "robots_disallowed"
        return row, None, ""
    r = None if at_term else f.get(url)
    if r is None or r.status_code >= 400:
        wb, snap = f.wayback(url, ts)
        if wb is None:
            row["status"] = ("no_snapshot" if at_term else
                             f"error_{r.status_code}" if r is not None else "error_network")
            return row, None, ""
        r, row["source"], row["snapshot_date"] = wb, "wayback", snap
    ext = ext_for(r, r.url)
    row["final_url"], row["content_type"] = r.url, r.headers.get("Content-Type", "")
    if not ext:
        row["status"] = "unsupported_type"
        return row, None, ""
    try:
        text = doc_text(r.content, ext)
    except Exception as e:  # malformed PDF/DOCX
        row["status"] = f"parse_error: {type(e).__name__}"
        return row, None, ""
    row.update(classify(text), status="ok", chars=len(text))
    head = text[:300]
    if ext == ".html":
        t = BeautifulSoup(content_of(r), "html.parser").title
        head = (t.get_text(" ", strip=True) if t else "") + " " + head
    head_term = find_term(head)
    row["term_verified"] = head_term in (None, row["term"]) and bool(
        find_term(re.sub(r"[_/.-]", " ", urlparse(url).path)) == row["term"]
        or (row["snapshot_date"] and days_apart(row["snapshot_date"], ts) <= SNAPSHOT_WINDOW_DAYS)
        or term_named(text, row["term"]))
    return row, r.content, ext


def save(content: bytes, ext: str, row: dict) -> str:
    d = FILES / slug(row["instructor"])
    d.mkdir(parents=True, exist_ok=True)
    stem = (f"{slug(row['course'])}_{row['term']}" + ("" if row["kind"] == "course_page" else "_syllabus")
            + (f"_wb{row['snapshot_date']}" if row["source"] == "wayback" else ""))
    path, n = d / f"{stem}{ext}", 2
    while path.exists() and path.read_bytes() != content:
        path, n = d / f"{stem}_{n}{ext}", n + 1
    path.write_bytes(content)
    return str(path.relative_to(ROOT))


TEACHING_LINK = re.compile(r"\bteach|\bcourses?\b|\bclasses\b", re.I)


def row_key(r: dict) -> str:
    return f"{r['url']}|{r['term']}|{'wb' if r['source'] == 'wayback' else 'live'}"


def crawl_site(f: Fetcher, instructor: str, url: str, rx: re.Pattern, years: range,
               done: set[str], known: dict[str, list[str]]) -> list[dict]:
    """known: this instructor's repeated courses -> terms taught (from the outreach list).
    Only those courses are collected. A course link with no term in it (a persistent
    course site) is fetched from Wayback once for every known term."""
    print(f"\n== {instructor}: {url}")
    print("   repeated courses: " + "; ".join(f"{c} ({', '.join(t)})" for c, t in known.items()))
    r = f.page(url)
    if r is None or r.status_code >= 400:
        print("   could not fetch page (live or Wayback)")
        return []
    base = unwayback(r.url)
    pages = [(base, BeautifulSoup(r.content, "html.parser"))]
    # homepage -> Teaching / Courses pages on the same site
    seen = {base}
    for a in pages[0][1].find_all("a", href=True):
        link = urldefrag(unwayback(urljoin(r.url, a["href"])))[0]
        if (link in seen or urlparse(link).netloc != urlparse(base).netloc
                or not TEACHING_LINK.search(a.get_text(" ", strip=True)) or len(pages) > 4):
            continue
        seen.add(link)
        tr = f.page(link)
        if tr is not None and tr.status_code < 400 and "html" in tr.headers.get("Content-Type", "html"):
            pages.append((link, BeautifulSoup(tr.content, "html.parser")))
            print(f"   + teaching page {link}")

    targets: dict[tuple[str, str], dict] = {}  # (url, term) -> meta
    for page_url, soup in pages:
        for a in soup.find_all("a", href=True):
            href = urldefrag(unwayback(urljoin(page_url, a["href"])))[0]
            if not href.startswith("http") or any(h in urlparse(href).netloc for h in SKIP_HOSTS):
                continue
            text = a.get_text(" ", strip=True)
            ctx = link_context(a)
            path = urlparse(href).path
            # most specific source first: the link's own text, then its URL, then the
            # surrounding list entry (which may name other courses too)
            courses = (find_courses(text, rx) or find_courses(path.replace("_", " "), rx)
                       or find_courses(ctx, rx))
            if not courses:
                continue
            # a bare course number in the URL (".../153_winter_2022/") that isn't this course
            nums = {n.lower() for n in re.findall(r"(?<![a-z0-9])(\d{1,3}[a-z]{0,2})(?=[_/-])", path.lower())}
            if nums and not any(c.split()[1].lower() in nums for c in courses):
                continue
            mine = [c for c in courses if c in known]
            if not mine:
                continue
            meta = {"instructor": instructor, "course": mine[0], "all_courses": "; ".join(courses),
                    "found_on": page_url, "kind": "course_page"}
            path_term = find_term(re.sub(r"[_/.-]", " ", path))
            term = find_term(text) or find_term(ctx) or path_term
            if term and 2000 + int(term[2:]) in years:
                targets.setdefault((href, term), {**meta, "term": term, "at_term": False})
            elif path_term is None and not YEAR_IN_PATH.search(path):
                # persistent course URL: one archived copy per term they taught it
                for t in known[mine[0]]:
                    targets.setdefault((href, t), {**meta, "term": t, "at_term": True})
    print(f"   {len(targets)} (course page, term) pairs to fetch")

    rows = []

    def record(row, content, ext, indent="   "):
        if content:
            row["local_path"] = save(content, ext, row)
        rows.append(row)
        done.add(row_key(row))
        label = "-> " + row["kind"] if row["kind"] != "course_page" else f"{row['course']:9} {row['term']}"
        print(f"{indent}{label}  {row['status']:14} {row['source']:10} verified={row['term_verified']!s:5} "
              f"grading={row['has_grading']!s:5} policy={row['has_policy']!s:5} "
              f"ai={row['mentions_ai']!s:5} {row['url']}")

    def fetch(url, meta, at_term, indent="   "):
        key = f"{url}|{meta['term']}|"
        if key + "live" in done or key + "wb" in done:
            return None, None, ""
        row, content, ext = fetch_doc(f, url, meta, at_term=at_term)
        record(row, content, ext, indent)
        if row["status"] == "ok" and not row["term_verified"] and row["source"] != "wayback":
            wrow, wcontent, wext = fetch_doc(f, url, meta, at_term=True)
            record(wrow, wcontent, wext, indent + "  ")
        return row, content, ext

    for (href, term), meta in targets.items():
        at_term = meta.pop("at_term")
        row, content, ext = fetch(href, meta, at_term)
        if not content or ext != ".html":
            continue
        sub = BeautifulSoup(content, "html.parser")
        page_url = row["final_url"] or href
        for a in sub.find_all("a", href=True):
            link = urldefrag(unwayback(urljoin(page_url, a["href"])))[0]
            label = f"{a.get_text(' ', strip=True)} {urlparse(link).path}"
            same_site = (urlparse(link).netloc in {urlparse(u).netloc for u in host_aliases(href)}
                         or urlparse(link).netloc == urlparse(unwayback(page_url)).netloc)
            if (not link.startswith("http") or link == href or not same_site
                    or not SYLLABUS_LINK.search(label) or NOT_SYLLABUS.search(label)):
                continue
            fetch(link, {**meta, "found_on": href, "kind": "syllabus_link"},
                  at_term or row["source"] == "wayback", "     ")
    return rows


def load_outreach(path: Path) -> dict[str, dict[str, list[str]]]:
    """instructor -> {course: [terms]} for courses taught in 2+ years."""
    o = pd.read_csv(path, dtype={"Course": str})
    out: dict[str, dict[str, list[str]]] = {}
    for r in o.itertuples():
        out.setdefault(r.Instructor, {})[f"{r.Subject} {r.Course}"] = [t.strip() for t in r.Terms.split(",")]
    return out


def load_candidates() -> list[dict]:
    if not CANDIDATES.exists():
        return []
    with open(CANDIDATES, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def write_candidates(rows: list[dict]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with open(CANDIDATES, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def ingest_rows(rows: list[dict]) -> None:
    manifest = load_manifest()
    for r in rows:
        if r["status"] != "ok" or not r["local_path"]:
            continue
        if str(r["has_grading"]) != "True" and str(r["has_policy"]) != "True":
            continue  # stub page, not a syllabus
        if str(r["term_verified"]) != "True":
            continue  # can't confirm which term this copy is from
        meta = {"course": r["course"], "term": r["term"], "instructor": r["instructor"],
                "source": "wayback" if r["source"] == "wayback" else "instructor",
                "url": r["final_url"] or r["url"]}
        print("  ", ingest(ROOT / r["local_path"], meta, manifest))
    write_manifest(manifest)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sites", type=Path, default=SITES, help="CSV with columns instructor,url")
    ap.add_argument("--url", help="scrape a single teaching page instead of --sites")
    ap.add_argument("--instructor", default="", help="instructor name for --url ('Last, First')")
    ap.add_argument("--years", default="2022-2025", help="inclusive year range of terms to keep")
    ap.add_argument("--delay", type=float, default=2.0, help="seconds between requests to one host")
    ap.add_argument("--force", action="store_true", help="re-fetch URLs already in candidates.csv")
    ap.add_argument("--ingest", action="store_true", help="register likely syllabi via ingest.py")
    ap.add_argument("--outreach", type=Path, default=OUTREACH,
                    help="instructor-course-terms list; only these instructors/courses are scraped")
    args = ap.parse_args()

    y0, y1 = (int(y) for y in args.years.split("-"))
    years = range(y0, y1 + 1)
    if args.url:
        sites = [{"instructor": args.instructor or urlparse(args.url).netloc, "url": args.url}]
    else:
        with open(args.sites, newline="", encoding="utf-8") as fh:
            sites = [s for s in csv.DictReader(fh) if s.get("url", "").strip()]

    existing = [] if args.force else load_candidates()
    keep = [r for r in existing if r["status"] == "ok"]
    done = {row_key(r) for r in keep}
    outreach = load_outreach(args.outreach)
    rx = course_regex(load_subjects())
    f = Fetcher(args.delay)

    new = []
    for s in sites:
        name = s["instructor"].strip()
        known = outreach.get(name)
        if not known:
            print(f"\n== {name}: not on the outreach list (no course taught in 2+ years); skipping")
            continue
        new += crawl_site(f, name, s["url"].strip(), rx, years, done, known)
    new_keys = {row_key(r) for r in new}
    all_rows = [r for r in keep if row_key(r) not in new_keys] + new
    write_candidates(all_rows)

    ok = [r for r in new if r["status"] == "ok"]
    likely = [r for r in ok if r["has_grading"] or r["has_policy"]]
    print(f"\nNew URLs tried: {len(new)}  fetched: {len(ok)}  look like syllabi: {len(likely)}  "
          f"term-verified syllabi: {sum(r['term_verified'] for r in likely)}  "
          f"mention AI: {sum(r['mentions_ai'] for r in ok)}  "
          f"login-only: {sum(r['status'] == 'login_required' for r in new)}")
    print(f"Results: {CANDIDATES.relative_to(ROOT)}")
    if args.ingest:
        print("\nIngesting likely syllabi:")
        ingest_rows(all_rows)


if __name__ == "__main__":
    main()
