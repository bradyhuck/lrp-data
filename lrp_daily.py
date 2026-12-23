#!/usr/bin/env python3
"""EmpowerAg LRP daily data builder.

Downloads USDA RMA's daily LRP file (A00630), pulls out the seven cattle types the
LRP Calculator uses, checks the numbers, and writes data/latest.json.
If anything fails a check, nothing is written and the program exits with an error,
so the website keeps showing the last good day.
Only the Python standard library is used.
"""
import argparse, datetime as dt, io, json, os, re, sys, time, urllib.request, zipfile
from zoneinfo import ZoneInfo

BASE = "https://pubfs-rma.fpac.usda.gov/pub/References/adm_livestock/{cy}/"
ZIP_NAME = "{cy}_ADMLivestockLrp_Daily_{ymd}.zip"
RATE_NAME = "{cy}_A00630_LrpRate_Daily_{ymd}.txt"
UA = "EmpowerAg-LRP-Calculator/1.0 (daily data build; contact bhuck@empoweragtrading.com)"

# page type -> (commodity code, type code, label)
TYPES = [
    (0, "0801", "809", "Steers Wt 1"),
    (1, "0801", "810", "Steers Wt 2"),
    (2, "0801", "811", "Heifers Wt 1"),
    (3, "0801", "812", "Heifers Wt 2"),
    (4, "0801", "817", "Unborn Bulls & Heifers Wt 1"),
    (5, "0801", "820", "Unborn Bulls & Heifers Wt 2"),
    (6, "0802", "820", "Fed Cattle Steers & Heifers"),
]
COVERAGE = ["75", "80", "85", "87.5", "90", "92.5", "95", "96", "97", "98", "99", "100"]
ALL_WEEKS = [13, 17, 21, 26, 30, 34, 39, 43, 47, 52]
WEEKS_5 = [30, 34, 39, 43, 47, 52]
STATE = "20"  # Kansas. Prices and rates are identical in every state.

# 1-based field numbers in A00630 (35 fields, pipe separated, header row first)
F = dict(plan=6, state=7, county=8, comm=5, typ=9, sdate=11, weeks=12, cprice=13,
         eev=25, cov=26, rate=27, cost=28, end=30, deleted=34)


class CheckFailed(Exception):
    pass


def http_get(url, binary=True, timeout=180):
    """Download with curl (retries built in). Returns bytes, or None if the server says 404."""
    import subprocess, tempfile
    with tempfile.NamedTemporaryFile(delete=False) as tf:
        path = tf.name
    try:
        r = subprocess.run(
            ["curl", "-sS", "--retry", "4", "--retry-delay", "5", "--retry-all-errors", "--connect-timeout", "30",
             "--max-time", str(timeout), "-A", UA, "-H", "Accept: */*", "-o", path, "-w", "%{http_code}", url],
            capture_output=True, text=True)
        code = r.stdout.strip()
        if r.returncode != 0:
            raise RuntimeError("download failed (curl exit %d): %s" % (r.returncode, r.stderr.strip()[:300]))
        if code == "404":
            return None
        if code != "200":
            raise RuntimeError("download failed: HTTP %s for %s" % (code, url))
        return open(path, "rb").read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def crop_year(d):
    """Crop (commodity) year for a sales date: July 1 starts the next year."""
    return d.year + 1 if d.month >= 7 else d.year


def fetch_zip(d):
    cy = crop_year(d)
    ymd = d.strftime("%Y%m%d")
    name = ZIP_NAME.format(cy=cy, ymd=ymd)
    url = BASE.format(cy=cy) + name
    return http_get(url), name


def read_rate_rows(zbytes, d):
    """Yield split rows of the A00630 file for sales date d. Returns None if the ZIP has no A00630."""
    z = zipfile.ZipFile(io.BytesIO(zbytes))
    want = RATE_NAME.format(cy=crop_year(d), ymd=d.strftime("%Y%m%d"))
    names = [n for n in z.namelist() if n.endswith(want) or re.search(r"A00630.*" + d.strftime("%Y%m%d"), n)]
    if not names:
        return None
    rows = []
    with z.open(names[0]) as fh:
        header = fh.readline().decode("ascii", "replace").rstrip("\r\n").split("|")
        if len(header) != 35 or not header[0].startswith("Record Type"):
            raise CheckFailed("A00630 header is not what we expect (%d fields): %r" % (len(header), header[:3]))
        for line in fh:
            p = line.decode("ascii", "replace").rstrip("\r\n").split("|")
            if len(p) != 35:
                raise CheckFailed("a row has %d fields instead of 35" % len(p))
            rows.append(p)
    return rows


def cov_key(x):
    v = round(float(x) * 100, 1)
    return ("%g" % v)


def build(rows, d, lenient=False):
    """Return the data dict. Raises CheckFailed on any problem."""
    ymd = d.strftime("%Y%m%d")
    out = {"salesDate": d.isoformat(), "label": "%d/%d/%d" % (d.month, d.day, d.year), "types": []}
    for ptype, comm, typ, label in TYPES:
        sel = [p for p in rows if p[F["state"] - 1] == STATE and p[F["comm"] - 1] == comm and p[F["typ"] - 1] == typ
               and p[F["plan"] - 1] == "81" and p[F["county"] - 1] == "998" and p[F["deleted"] - 1] == ""]
        weeks = WEEKS_5 if (comm == "0801" and typ == "820") else ALL_WEEKS
        need = len(weeks) * len(COVERAGE)
        if lenient:
            # backfill only: some past files are missing a few coverage/length rows; accept 80% or more
            if len(sel) < 0.8 * need or len(sel) > need:
                raise CheckFailed("%s (%s-%s): found %d rows, expected %d" % (label, comm, typ, len(sel), need))
        elif len(sel) != need:
            raise CheckFailed("%s (%s-%s): found %d rows, expected %d" % (label, comm, typ, len(sel), need))
        eev, rate, end, seen = {}, {}, {}, set()
        for p in sel:
            if p[F["sdate"] - 1] != ymd:
                raise CheckFailed("%s: a row has sales date %s, not %s" % (label, p[F["sdate"] - 1], ymd))
            w = int(p[F["weeks"] - 1])
            c = cov_key(p[F["cov"] - 1])
            if c not in COVERAGE or w not in weeks:
                raise CheckFailed("%s: unexpected coverage %s or weeks %s" % (label, c, w))
            if (c, w) in seen:
                raise CheckFailed("%s: duplicate row %s/%s" % (label, c, w))
            seen.add((c, w))
            e = round(float(p[F["eev"] - 1]), 3)
            if w in eev and abs(eev[w] - e) > 1e-9:
                raise CheckFailed("%s: expected value differs inside %d weeks" % (label, w))
            eev[w] = e
            r = float(p[F["rate"] - 1])
            if not (0 < r < 1):
                raise CheckFailed("%s: rate %s out of range" % (label, r))
            rate.setdefault(c, {})[w] = round(r, 6)
            cp = float(p[F["cprice"] - 1])
            if abs(cp - round(e * float(c) / 100 + 1e-9, 2)) > 0.0051:
                raise CheckFailed("%s %s%% %dwk: coverage price %.3f is not expected value x level" % (label, c, w, cp))
            cost = float(p[F["cost"] - 1])
            if abs(cost - cp * r) > 0.0021:
                raise CheckFailed("%s %s%% %dwk: cost per cwt does not match price x rate" % (label, c, w))
            ed = dt.datetime.strptime(p[F["end"] - 1], "%Y%m%d").date()
            if ed != d + dt.timedelta(days=7 * w):
                raise CheckFailed("%s %dwk: end date %s is not sales date + weeks x 7" % (label, w, ed))
            end[w] = ed.isoformat()
        # rates must not fall as coverage or length rises
        have_w = [w for w in weeks if w in eev]
        if not have_w:
            raise CheckFailed("%s: no rows" % label)
        for w in have_w:
            col = [rate[c][w] for c in COVERAGE if c in rate and w in rate[c]]
            if any(b < a for a, b in zip(col, col[1:])):
                raise CheckFailed("%s %dwk: rate falls as coverage rises" % (label, w))
        for c in COVERAGE:
            if lenient:
                break   # backfill only: past files can have rates that dip with length; price, cost and date checks above still apply
            row = [rate[c][w] for w in weeks]
            if any(b < a for a, b in zip(row, row[1:])):
                raise CheckFailed("%s %s%%: rate falls as length rises" % (label, c))
        out["types"].append({
            "pageType": ptype, "commodity": comm, "typeCode": typ, "label": label, "weeks": have_w,
            "eev": {str(w): eev[w] for w in have_w},
            "end": {str(w): end[w] for w in have_w},
            "rate": {c: {str(w): rate[c][w] for w in have_w if w in rate.get(c, {})} for c in COVERAGE if c in rate},
        })
    return out


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)


def backfill(days, out, today):
    """One-time fill of data/history/ for past sales dates. Never touches latest.json or status.json.
    A day that has no file, no cattle rows, or fails a check is skipped and listed in the report."""
    hist = os.path.join(out, "history")
    os.makedirs(hist, exist_ok=True)
    os.makedirs(os.path.join(out, "hist"), exist_ok=True)
    rep = {"requested": days, "ranFromCentral": dt.datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d %H:%M"),
           "saved": [], "alreadyHad": 0, "noFile": [], "noCattleRows": [], "failed": []}
    for k in range(1, days + 1):
        d = today - dt.timedelta(days=k)
        if d.weekday() >= 5:
            continue
        path = os.path.join(hist, d.isoformat() + ".json")
        if os.path.exists(path):
            rep["alreadyHad"] += 1
            continue
        try:
            zbytes, name = fetch_zip(d)
            if zbytes is None:
                rep["noFile"].append(d.isoformat())
                continue
            rows = read_rate_rows(zbytes, d)
            if rows is None or not any(p[F["comm"] - 1] in ("0801", "0802") for p in rows):
                rep["noCattleRows"].append(d.isoformat())
                continue
            data = build(rows, d, lenient=True)
            data["generatedCentral"] = rep["ranFromCentral"]
            data["source"] = "USDA RMA ADM Livestock A00630 LRP rates, file " + name + " (backfill)"
            write_json(path, data)
            rep["saved"].append(d.isoformat())
        except CheckFailed as e:
            rep["failed"].append({"date": d.isoformat(), "why": str(e)[:200]})
        except Exception as e:  # a download problem on one day must not stop the rest
            rep["failed"].append({"date": d.isoformat(), "why": ("%s: %s" % (type(e).__name__, e))[:200]})
        time.sleep(0.4)
    write_json(os.path.join(out, "hist", "backfill_report.json"), rep)
    print("Backfill: saved %d, already had %d, no file %d, no cattle rows %d, failed %d" % (
        len(rep["saved"]), rep["alreadyHad"], len(rep["noFile"]), len(rep["noCattleRows"]), len(rep["failed"])))
    if rep["failed"]:
        print("Failed days:", rep["failed"])
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="sales date YYYY-MM-DD (default: today, Central Time)")
    ap.add_argument("--out", default="data")
    ap.add_argument("--local-zip", help="test mode: use this ZIP instead of downloading")
    ap.add_argument("--backfill-days", type=int, help="one-time: save history files for this many past calendar days (does not change latest.json)")
    a = ap.parse_args()
    today = dt.datetime.now(ZoneInfo("America/Chicago")).date()
    d = dt.date.fromisoformat(a.date) if a.date else today
    if a.backfill_days:
        return backfill(a.backfill_days, a.out, today)
    os.makedirs(os.path.join(a.out, "history"), exist_ok=True)
    status = {"checkedCentral": dt.datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d %H:%M"), "date": d.isoformat()}
    latest_path = os.path.join(a.out, "latest.json")
    cur = None
    if os.path.exists(latest_path):
        cur = json.load(open(latest_path)).get("salesDate")
    if cur == d.isoformat():
        status["result"] = "already up to date"
        write_json(os.path.join(a.out, "status.json"), status)
        print("Already have", d)
        return 0
    if a.local_zip:
        zbytes, name = open(a.local_zip, "rb").read(), os.path.basename(a.local_zip)
    else:
        zbytes, name = fetch_zip(d)
    if zbytes is None:
        status["result"] = "no file posted yet or market closed (%s)" % name
        write_json(os.path.join(a.out, "status.json"), status)
        print(status["result"])
        return 0
    rows = read_rate_rows(zbytes, d)
    if rows is None or not any(p[F["comm"] - 1] in ("0801", "0802") for p in rows):
        status["result"] = "cattle sales suspended or no cattle rows (%s)" % name
        write_json(os.path.join(a.out, "status.json"), status)
        print(status["result"])
        return 0
    data = build(rows, d)
    data["generatedCentral"] = status["checkedCentral"]
    data["source"] = "USDA RMA ADM Livestock A00630 LRP rates, file " + name
    write_json(os.path.join(a.out, "history", d.isoformat() + ".json"), data)
    write_json(latest_path, data)
    status["result"] = "published " + d.isoformat()
    write_json(os.path.join(a.out, "status.json"), status)
    print(status["result"])
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except CheckFailed as e:
        print("CHECK FAILED, nothing was published:", e, file=sys.stderr)
        sys.exit(2)
