"""Build the syllabus-collection outreach list.

Criteria: an instructor qualifies if they taught the same course (Subject + Course)
in at least two distinct years between 2022 and 2025 (inclusive), per
data/ucsd_all_grades.csv. Note: the source data has no Winter 2022 records.

Emails are matched from professor_directory_emails.pdf using the same
"last|first" name key as professor_courses.ipynb; names that map to more than
one directory email are left blank rather than guessed.

Outputs:
  outreach_instructors_2022_2025.csv  one row per instructor (for emailing)
  outreach_courses_2022_2025.csv      one row per instructor x course
"""
import re
from collections import defaultdict

import fitz  # PyMuPDF
import pandas as pd

YEAR_MIN, YEAR_MAX = 22, 25
MIN_YEARS = 2

df = pd.read_csv("data/ucsd_all_grades.csv", encoding="utf-8-sig", dtype={"Course": str})
df.columns = df.columns.str.strip()
df["Instructor"] = df["Instructor"].str.strip()
df = df[df["Year"].between(YEAR_MIN, YEAR_MAX) & df["Instructor"].notna() & (df["Instructor"] != "")]
df["Term"] = df["Quarter"] + df["Year"].astype(str)

courses = (
    df.groupby(["Instructor", "Subject", "Course"])
    .agg(
        Title=("Title", "first"),
        Years_Taught=("Year", "nunique"),
        Sections=("Term", "size"),
        Terms=("Term", lambda t: ", ".join(sorted(set(t), key=lambda x: (x[2:], ["WI", "SP", "FA"].index(x[:2]))))),
    )
    .reset_index()
)
courses = courses[courses["Years_Taught"] >= MIN_YEARS]


# --- email lookup from directory PDF (logic from professor_courses.ipynb) ---
def prof_name(name):
    if pd.isna(name):
        return ""
    name = str(name).strip().lower()
    if "," not in name:
        return ""
    last, first = name.split(",", 1)
    first = first.strip().split()
    if not first:
        return ""
    clean = lambda s: re.sub(r"[^a-z]", "", s)
    return clean(last) + "|" + clean(first[0])


records = []
with fitz.open("professor_directory_emails.pdf") as pdf:
    for page in pdf:
        rows = defaultdict(lambda: {"name": [], "email": []})
        for x0, y0, x1, y1, text, *_ in page.get_text("words"):
            if y0 < 70:
                continue
            row = rows[round(y0, 1)]
            if x0 < 165:
                row["name"].append((x0, text))
            elif x0 >= 668:
                row["email"].append((x0, text))
        for row in rows.values():
            name = " ".join(t for _, t in sorted(row["name"]))
            email = "".join(t for _, t in sorted(row["email"]))
            if re.fullmatch(r"[\w.+-]+@ucsd\.edu", email, re.I):
                records.append({"match_key": prof_name(name), "Email": email.lower()})

directory = pd.DataFrame(records)
directory = directory[directory["match_key"] != ""]
n_emails = directory.groupby("match_key")["Email"].nunique()
email_lookup = (
    directory[directory["match_key"].isin(n_emails[n_emails == 1].index)]
    .drop_duplicates("match_key")
)

courses["match_key"] = courses["Instructor"].apply(prof_name)
courses = courses.merge(email_lookup, on="match_key", how="left").drop(columns="match_key")
courses = courses.sort_values(["Instructor", "Years_Taught", "Subject", "Course"], ascending=[True, False, True, True])
courses = courses[["Instructor", "Email", "Subject", "Course", "Title", "Years_Taught", "Sections", "Terms"]]
courses.to_csv("outreach_courses_2022_2025.csv", index=False)

instructors = (
    courses.assign(Label=courses["Subject"] + " " + courses["Course"] + " (" + courses["Title"] + ")")
    .groupby("Instructor")
    .agg(
        Email=("Email", "first"),
        Department=("Subject", lambda s: ", ".join(sorted(set(s)))),
        Num_Qualifying_Courses=("Label", "size"),
        Max_Years_Same_Course=("Years_Taught", "max"),
        Qualifying_Courses=("Label", "; ".join),
    )
    .reset_index()
    .sort_values(["Department", "Instructor"])
)
instructors.to_csv("outreach_instructors_2022_2025.csv", index=False)

print(f"Qualifying instructor-course pairs: {len(courses)}")
print(f"Unique instructors: {len(instructors)}")
print(f"  with email: {instructors['Email'].notna().sum()}")
print(f"  without email: {instructors['Email'].isna().sum()}")
print(f"Directory entries parsed: {len(directory)}  (ambiguous names dropped: {(n_emails > 1).sum()})")
