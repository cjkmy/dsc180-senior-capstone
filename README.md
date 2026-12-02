# From Policy to Performance: Exploring Generative AI in Higher Education

## Project Overview

This project investigates how Generative AI (GenAI) policies have evolved and how those policies may relate to student academic performance. The team will examine differences in how instructors regulate AI use and explore patterns across UC San Diego course grades.

This repository contains UCSD grade-distribution data, exploratory notebooks, and a syllabus collection pipeline that goes from the grades data to coded AI policies for each course offering (see [Syllabus Collection Pipeline](#syllabus-collection-pipeline)).

## Repository Contents

- `data/ucsd_grades.csv` — a subset of UCSD grade-distribution records.
- `data/ucsd_all_grades.csv` — the larger UCSD grade-distribution data file.
- `data-processing.ipynb` — a Jupyter notebook that loads the larger grades file and lists the unique values in selected columns.
- `professor_courses.ipynb`, `professor_directory_emails.pdf` — exploration of instructors who repeat courses, and the UCSD directory used to look up their emails.
- On the [`syllabus-pipeline`](https://github.com/cjkmy/dsc180-senior-capstone/tree/syllabus-pipeline) branch: `build_outreach_list.py` (stage 1 of the syllabus pipeline below) and `syllabus-pipeline/` (stages 2–4: website discovery, scraping, and syllabus classification).
- `README.md` — setup and reproducibility instructions.

## Data

The CSV files are committed to this GitHub repository, so no separate download is required. Clone the repository and keep the files in the `data/` directory to match the notebook's relative file paths.

Each CSV includes course and instructor fields, such as `Subject`, `Course`, `Year`, `Quarter`, `Title`, and `Instructor`, as well as `GPA` and grade-distribution fields. The files contain 171 and 30,146 data rows respectively, excluding their headers.

### Obtaining the data

If the repository is already cloned, the data is available under `data/`. To obtain a fresh copy from GitHub:

```bash
git clone https://github.com/cjkmy/dsc180-senior-capstone.git
cd dsc180-senior-capstone
```

Do not rename or move the CSV files unless you update the corresponding paths in the notebook. The data can be regenerated or replaced by another script only if that script documents its source and writes the resulting file to `data/ucsd_all_grades.csv` or `data/ucsd_grades.csv`.

## Software Requirements

- Git
- Python 3.10 or newer
- Jupyter Notebook or JupyterLab
- pandas

An isolated virtual environment is recommended.

## Environment Setup

From the repository root, create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install pandas jupyter
```

On Windows PowerShell, activate the environment with:

```powershell
.venv\Scripts\Activate.ps1
```

## Reproducing the Current Analysis

With the virtual environment active, start Jupyter from the repository root:

```bash
jupyter notebook
```

Then open `data-processing.ipynb` and run all cells in order. The first code cell imports pandas, and the second loads `data/ucsd_all_grades.csv` and prints all unique values for:

- `Subject`
- `Course`
- `Year`
- `Quarter`
- `Title`
- `Instructor`
- `GPA`

You can also execute the notebook from the command line:

```bash
jupyter nbconvert --execute --inplace data-processing.ipynb
```

The notebook should be run from the repository root because it uses the relative path `data/ucsd_all_grades.csv`.

## Verifying the Setup

Run:

```bash
python -c "import pandas as pd; print(pd.__version__)"
python -c "import pandas as pd; df = pd.read_csv('data/ucsd_all_grades.csv'); print(df.shape)"
```

A successful setup will print the installed pandas version and a two-dimensional table size in the format `(rows, columns)`.

## Syllabus Collection Pipeline

> **Where the code is:** the scripts described in this section live on the [`syllabus-pipeline`](https://github.com/cjkmy/dsc180-senior-capstone/tree/syllabus-pipeline) branch. Run `git checkout syllabus-pipeline` before following the commands below.

The research design is a panel: the **same instructor teaching the same course** before and after ChatGPT's release (Nov 2022). Collection runs in four stages, each narrowing the previous one:

```
 grades data ──► 1. course directory ──► 2. professor websites ──► 3. syllabus extraction ──► 4. syllabus pipeline
 (who taught      (who repeated a        (where each instructor      (course pages and          (text → sections →
  what, when)      course 2022–2025)      posts course materials)     syllabi, per term)         coded AI policy)
```

All commands below run from the repository root unless noted. Stages 2–4 need the pipeline dependencies:

```bash
python -m pip install -r syllabus-pipeline/requirements.txt
```

### Stage 1 — Course directory: who to collect from

`build_outreach_list.py` reads `data/ucsd_all_grades.csv` and keeps every instructor who taught the **same course (Subject + Course number) in at least two different years from 2022 through 2025**. These instructor–course pairs are the panel: each has a known list of terms, so later stages know exactly which offerings to look for.

```bash
python build_outreach_list.py
```

| Output | Contents |
|---|---|
| `outreach_instructors_2022_2025.csv` | One row per instructor: email, department, qualifying courses |
| `outreach_courses_2022_2025.csv` | One row per instructor × course: years taught and the exact terms (e.g. `SP23, SP24, FA25`) |

Details:
- `Year` in the grades data is a calendar year (Fall 2025 counts as 2025). The source has no Winter 2022 records.
- Emails come from `professor_directory_emails.pdf`, matched on last name + first name. A name that matches more than one directory entry gets no email, rather than a guess.
- Course codes with suffixes (e.g. `AAS 10` vs. `AAS 10R`) are treated as different courses.

These lists contain email addresses and are gitignored; regenerate them with the command above.

**Email outreach (optional).** `syllabus-pipeline/src/send_outreach.py` emails instructors on this list to ask for syllabi through the team's Google Form. It only previews by default; see the script's header for test and send modes. Every send is logged, so no instructor is emailed twice.

### Stage 2 — Professor websites: where materials are posted

`syllabus-pipeline/src/find_sites.py` reads a department's people directory and matches the stage 1 instructors to their personal websites.

```bash
cd syllabus-pipeline
python src/find_sites.py --subject MATH --directory https://math.ucsd.edu/people/directory
```

- Works with directory pages that have a table with **Email** and **Website** columns, the layout UCSD department sites use.
- Matches by **email first**, then by last name + first name (only when the name identifies one person).
- Only instructors on the stage 1 list are kept.

| Output | Contents |
|---|---|
| `scrape/sites.csv` | `instructor, url, email, subject, matched_by, directory`, one row per instructor. Rows you add by hand are kept on re-runs. |
| `scrape/unmatched_<SUBJECT>.csv` | Stage 1 instructors with no website in the directory, to fill in manually |

For Math, 37 of the 95 instructors on the list have a website in the directory. Most of the rest are lecturers and graduate instructors.

### Stage 3 — Syllabus extraction: find each offering's syllabus

`syllabus-pipeline/src/scrape_sites.py` visits each site in `scrape/sites.csv` and collects syllabi for that instructor's repeated courses.

```bash
python src/scrape_sites.py                 # crawl and save
python src/scrape_sites.py --ingest        # same, then hand verified syllabi to stage 4
```

For each instructor it:

1. **Finds the teaching page.** It loads the homepage and follows any same-site link labelled *Teaching*, *Courses* or *Classes*.
2. **Finds course links.** A link counts when its text or URL names one of the instructor's stage 1 courses. Subject codes are checked against the grades data, so `APM 5402` (a room) is not read as a course. The course is taken from the link text first, then the URL, then the surrounding list entry.
3. **Matches links to terms.**
   - The URL names a term (`.../CSE291/Fa22`, `3c_winter2024`): fetch that page if the term falls in 2022–2025. Summer sessions (`ss1_2023`) are recognized.
   - The URL has no term (a course site reused every quarter, like `~instructor/154`): fetch an [Internet Archive](https://web.archive.org/) snapshot from **each term the grades data says they taught it**. Use the live page only if it names that term.
4. **Follows syllabus links.** On each course page, it follows same-site links labelled *syllabus*, *course info*, *policies* or *logistics*.
5. **Confirms the term.** A document is `term_verified` only if its URL names the term, its text names the term (and its heading names no other term), or its archive snapshot is within 75 days of mid-term.
6. **Flags the content:** `has_grading` (a grade breakdown), `has_policy` (academic integrity or collaboration rules), and `mentions_ai` (ChatGPT, generative AI, LLMs, …).

| Output | Contents |
|---|---|
| `data/scraped/candidates.csv` | One row per document tried: course, term, URL, live or Wayback source, snapshot date, status, the flags above |
| `data/scraped/files/<instructor>/` | Saved pages, PDFs and DOCX files |

Crawling behavior:
- Re-runs skip anything already fetched.
- The scraper follows each site's robots.txt and waits between requests to the same host (`--delay`, default 2 s).
- It never tries sites that require a login (Canvas, Piazza, Gradescope, Ed, Google Drive). Those are recorded as `login_required`.
- **Run it on the UCSD VPN.** `mathweb.ucsd.edu`, which hosts most Math faculty pages, is only reachable from the campus network. Off campus, the scraper falls back to archived copies and finds much less.

### Stage 4 — Syllabus pipeline: from documents to coded policies

`--ingest` registers every document that is `term_verified` **and** looks like a syllabus (`has_grading` or `has_policy`) in `syllabus-pipeline/data/manifest.csv`. Live pages get source `instructor`; archived ones get `wayback`. Unverified copies stay in `candidates.csv` for manual review. Files from other sources (Google Form uploads, emailed syllabi) enter here too, through `ingest.py`.

```bash
python src/extract.py            # PDF/HTML/DOCX → plain text
python src/segment.py            # split into sections; flag AI, integrity and grading sections
python src/classify.py --dry-run # write the model prompts without calling the API (free)
export ANTHROPIC_API_KEY=...     # never commit this
python src/classify.py           # code each syllabus with Claude
python src/validate.py llm       # compare against hand-coded gold labels
```

`classify.py` sends only the flagged sections to the model. It codes each syllabus into a fixed schema: overall AI policy (`none` / `prohibited` / `permission_required` / `partial` / `permitted`), policy by assessment type, citation and detection rules, and the grade breakdown. Every label comes with an evidence quote. The codebook is `syllabus-pipeline/labels/codebook.md`; the full step list is in `syllabus-pipeline/README.md`.

**Before analysis:**
- **One row per offering.** A single offering can produce several documents, such as a course page plus a separate syllabus, or a live and an archived copy. Collapse to one row per instructor × course × term.
- **Leave out summer sessions.** Summer-session documents (`S1`, `S2`) are kept, but leave them out of anything joined to the grades data, which only covers Fall, Winter and Spring.
- **Expect gaps.** Many courses post syllabi only on Canvas, and the Internet Archive saves small course pages sporadically. Combine scraping with the email outreach and Google Form responses.

## Future Reproducibility

The following artifacts should be added as the project progresses:

- A pinned dependency file for the notebooks (the syllabus pipeline has `syllabus-pipeline/requirements.txt`).
- Website discovery for departments beyond Math.
- Commands that produce cleaned datasets and final figures or tables.
- Random seeds and any model/checkpoint information needed to reproduce results.

No external syllabus or model data should be required to run the current grade-data notebook.
