"""Build the learning database once, or refresh its offline viewer. Standard Python only."""
import argparse
import csv
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

CODE = Path(__file__).resolve().parent
ROOT = CODE.parent
DATA = ROOT / "data"
DATABASE = DATA / "MarketMind.sqlite"
SOURCE = ROOT / "dataset"

# These signals are deliberately conservative. They do not establish that a case is solvable.
REVIEW = {
    "Experiment or test design": r"\b(?:a/b|test(?:ing)?|experiment|variation|treatment|holdout|causal|randomi[sz]\w*|control arm|isolat\w*)\b|credit.*(?:edit|change)|held fixed",
    "Visual or creative review": r"\b(?:media|photos?|image\w*|footage|video\w*|artwork|caption\w*|render\w*|clips?|frames?|crop\w*|scenes?|visible|visibility|visual\w*|storyboard|logo|thumbnail|on.screen|opening|redesign)\b|placement review|revise the next creative|creative edit|what exactly should|creative brief",
    "Brief required": r"\bbriefs?\b",
}


def campaign_fields(path):
    """Keep the client, goal and business terms, without storing the brief."""
    text = path.read_text(encoding="utf-8-sig")
    campaign_id, = set(re.findall(r"campaign_[0-9]+", text))
    client, goal = text.splitlines()[0].lstrip("# ").split(" · ", 1)

    def field(name):
        return text.split(f"**{name}**", 1)[1].splitlines()[0].strip()

    audience = text.split("## What the campaign is about", 1)[1].split("##", 1)[0].strip()
    return (campaign_id, client, goal, audience, field("Primary metric"),
            field("Qualifying outcome"), float(field("Total budget").split()[1]),
            field("Decision deadline"))


def csv_rows(path, fields):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        if not set(fields).issubset(rows.fieldnames or []):
            raise ValueError(f"Missing columns in {path.name}")
        for row in rows:
            yield tuple(row[name] or None for name in fields)


def import_rows(db, source):
    """Read original inputs directly. Source databases are always opened read-only."""
    db.executescript((CODE / "schema.sql").read_text(encoding="utf-8"))
    briefs = sorted((source / "campaign_briefs").glob("*.md"))
    db.executemany("INSERT INTO campaigns VALUES(?,?,?,?,?,?,?,?)", map(campaign_fields, briefs))

    def columns(table):
        return [row[1] for row in db.execute(f"PRAGMA main.table_info({table})")]

    fields = columns("marketing_requests")[:-2]
    for group, filename in [("scored", "marketing_requests.csv"), ("sample", "sample_marketing_requests.csv")]:
        db.executemany("INSERT INTO marketing_requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       ((*row, group, None) for row in csv_rows(source / filename, fields)))

    db.executemany("INSERT INTO campaign_outputs VALUES(?,?,?,?)",
                   csv_rows(source / "sample_output.csv", columns("campaign_outputs")))

    def attach(table):
        uri = (source / f"{table}.sqlite").resolve().as_uri() + "?mode=ro"
        db.execute(f"ATTACH DATABASE ? AS src_{table}", (uri,))

    # Copy only the columns in our smaller schema, in foreign-key order.
    for table in ("ads", "case_scopes", "delivery_report", "ad_limits",
                  "outcome_reports", "secondary_reports"):
        attach(table)
        fields = ", ".join(columns(table))
        db.execute(f"INSERT INTO main.{table} SELECT {fields} FROM src_{table}.{table}")

    # Keep only a flag for questions that depend on experiments or video.
    def linked(table):
        attach(table)
        return {row[0] for row in db.execute(f"""
            SELECT DISTINCT s.case_id FROM case_scopes s
            JOIN marketing_requests r USING(case_id)
            JOIN delivery_report d USING(scope_id)
            JOIN src_{table}.{table} t USING(delivery_id)
            WHERE t.reported_on <= r.as_of""")}

    tests = linked("ab_tests")
    videos = linked("video_segment_metrics")
    instructions = dict(db.execute("""
        SELECT s.case_id, group_concat(l.reason, ' ')
        FROM ad_limits l JOIN case_scopes s USING(scope_id)
        JOIN marketing_requests r USING(case_id)
        WHERE l.reported_on <= r.as_of AND l.effective_on <= r.as_of
        GROUP BY s.case_id"""))
    cases = db.execute("SELECT case_id, question FROM marketing_requests").fetchall()
    for key, question in cases:
        flags = []
        if key in tests:
            flags.append("Linked A/B records")
        if key in videos:
            flags.append("Linked video segments")
        text = question + " " + instructions.get(key, "")
        flags.extend(name for name, pattern in REVIEW.items() if re.search(pattern, text, re.I))
        if flags:
            db.execute("UPDATE marketing_requests SET review_reason=? WHERE case_id=?",
                       (", ".join(flags), key))


def check(db):
    def number(sql):
        return db.execute(sql).fetchone()[0]
    if number("PRAGMA main.integrity_check") != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Integrity or foreign key failure")
    for table in ("delivery_report","ad_limits"):
        if number(f"""SELECT COUNT(*) FROM {table} d JOIN case_scopes s USING(scope_id)
            JOIN marketing_requests r USING(case_id) JOIN ads a USING(ad_id)
            WHERE a.campaign_id<>r.campaign_id"""):
            raise ValueError(f"Campaign mismatch in {table}")
    expected = number("""SELECT count(*) FROM delivery_report d JOIN case_scopes s USING(scope_id)
        JOIN marketing_requests r USING(case_id) WHERE d.delivery_date<=r.as_of""")
    if number("SELECT count(*) FROM request_performance") != expected or number(
            "SELECT count(distinct delivery_id) FROM request_performance") != expected:
        raise ValueError("Unexpected missing or duplicate deliveries")
    if number("""SELECT count(*) FROM request_performance p
        LEFT JOIN outcome_reports o ON p.outcome_report=o.report_id
        LEFT JOIN secondary_reports q ON p.secondary_report=q.report_id
        LEFT JOIN ad_limits l ON p.limit_id=l.limit_id
        WHERE o.reported_on>p.as_of OR q.reported_on>p.as_of OR l.reported_on>p.as_of
           OR l.effective_on>p.as_of"""):
        raise ValueError("Future evidence")
    print("Integrity, foreign keys, campaign links, dates and delivery counts passed")
    for r in db.execute("""SELECT request_set, count(*), count(review_reason)
                        FROM marketing_requests GROUP BY request_set"""):
        print(r[0],r[1],"flagged",r[2])


def build(source=SOURCE, output=DATABASE):
    if output.exists():
        raise FileExistsError(f"Preserving existing {output}. Use --viewer to refresh the browser.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as folder:
        temp = Path(folder) / "build.sqlite"
        with closing(sqlite3.connect(temp.as_uri(), uri=True)) as db:
            with db:
                import_rows(db, source)
                for name, count in [("campaigns",30), ("marketing_requests",537), ("campaign_outputs",37)]:
                    if db.execute(f"SELECT count(*) FROM main.{name}").fetchone()[0] != count:
                        raise ValueError(f"Unexpected {name} count")
                check(db)
        temp.rename(output)


def viewer():
    data = {}
    with closing(sqlite3.connect(DATABASE.as_uri()+"?mode=ro", uri=True)) as db:
        check(db)
        for name, kind in db.execute("""SELECT name,type FROM sqlite_master
                WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY rowid"""):
            cols = [r[1] for r in db.execute(f"PRAGMA table_info({name})")]
            links = {r[3]:[r[2],r[4]] for r in db.execute(f"PRAGMA foreign_key_list({name})")}
            rows = db.execute(f"SELECT * FROM {name}").fetchall()
            data[name] = dict(kind=kind, cols=cols, links=links, rows=rows)
            print(name,len(rows))
    template = (CODE/"viewer.html").read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",",":")).replace("<",r"\u003c")
    (DATA/"Open tables.html").write_text(template.replace("/*DATA*/null",payload),encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--viewer",action="store_true",help="Only refresh Open tables.html")
    args = parser.parse_args()
    if not args.viewer:
        build(args.source)
    viewer()
