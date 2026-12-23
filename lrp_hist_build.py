#!/usr/bin/env python3
"""EmpowerAg LRP history builder.

Reads the dated daily files in data/history/ (one per sales date, written by lrp_daily.py)
and writes the small files the website's LRP Cost History section loads:

  data/hist/index.json        how many days, first and last sales date
  data/hist/type0.json ... type6.json   one file per cattle type, arrays lined up by date

Each type file:
  {"type": N, "dates": [...], "weeks": [...],
   "eev":  {"26": [expected end value per date]},
   "rate": {"100": {"26": [premium rate per date]}}}
A missing value for a date is null. Subsidy is NOT stored here; the website applies it.

If any check fails, nothing is written and the program exits with an error, so the website
keeps showing the last good files. Only the Python standard library is used.
"""
import datetime as dt, glob, json, os, sys
from zoneinfo import ZoneInfo

MAX_DAYS = 400          # keep at most this many sales dates in the history files
OUT = "data"


class CheckFailed(Exception):
    pass


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)


def load_days(out):
    days = []
    for path in sorted(glob.glob(os.path.join(out, "history", "????-??-??.json"))):
        name = os.path.basename(path)[:-5]
        try:
            j = json.load(open(path, encoding="utf-8"))
        except Exception as e:
            raise CheckFailed("%s cannot be read: %s" % (path, e))
        if j.get("salesDate") != name:
            raise CheckFailed("%s: salesDate %r does not match the file name" % (path, j.get("salesDate")))
        if not isinstance(j.get("types"), list) or len(j["types"]) != 7:
            raise CheckFailed("%s: expected 7 cattle types" % path)
        days.append(j)
    return days[-MAX_DAYS:]


def build(days):
    if not days:
        raise CheckFailed("no daily files found in data/history/")
    dates = [d["salesDate"] for d in days]
    if dates != sorted(set(dates)):
        raise CheckFailed("dates are not unique and in order")
    types = {}
    for ptype in range(7):
        per_day = []
        for d in days:
            m = {t["pageType"]: t for t in d["types"]}
            if ptype not in m:
                raise CheckFailed("%s: cattle type %d missing" % (d["salesDate"], ptype))
            per_day.append(m[ptype])
        weeks = sorted({int(w) for t in per_day for w in t["weeks"]})
        covs = sorted({c for t in per_day for c in t["rate"]}, key=float)
        n = len(per_day)
        eev = {str(w): [None] * n for w in weeks}
        rate = {c: {str(w): [None] * n for w in weeks} for c in covs}
        for i, t in enumerate(per_day):
            for w, v in t["eev"].items():
                if not isinstance(v, (int, float)) or not (10 < v < 1000):
                    raise CheckFailed("%s type %d: expected end value %r out of range" % (dates[i], ptype, v))
                eev[w][i] = v
            for c, byw in t["rate"].items():
                for w, v in byw.items():
                    if not isinstance(v, (int, float)) or not (0 < v < 1):
                        raise CheckFailed("%s type %d: rate %r out of range" % (dates[i], ptype, v))
                    rate[c][w][i] = v
        types[ptype] = {"type": ptype, "dates": dates, "weeks": weeks, "eev": eev, "rate": rate}
    return types


def main():
    out = OUT
    if len(sys.argv) > 1:
        out = sys.argv[1]
    days = load_days(out)
    types = build(days)
    os.makedirs(os.path.join(out, "hist"), exist_ok=True)
    for ptype, obj in types.items():
        write_json(os.path.join(out, "hist", "type%d.json" % ptype), obj)
    idx = {"days": len(days), "first": days[0]["salesDate"], "last": days[-1]["salesDate"],
           "generatedCentral": dt.datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d %H:%M")}
    write_json(os.path.join(out, "hist", "index.json"), idx)   # written last: the site shows the section only when this exists
    print("History built: %d days, %s to %s" % (idx["days"], idx["first"], idx["last"]))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except CheckFailed as e:
        print("CHECK FAILED, history files not changed:", e, file=sys.stderr)
        sys.exit(2)
