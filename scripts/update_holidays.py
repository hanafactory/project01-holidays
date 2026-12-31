#!/usr/bin/env python3
"""Fetch KR/JP holidays from official sources, compute US federal holidays.

All sources are fetched and validated first; files are written only when
every source succeeded, so a failure leaves existing files untouched and
lastChecked is never bumped without a real fetch.
"""
import csv
import datetime
import io
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
YEARS = list(range(2027, 2036))
TODAY = datetime.date.today().isoformat()

# Election days are public holidays in KR; the API may lag in adding them.
KR_ELECTIONS = {
    2028: [("2028-04-12", "국회의원선거일")],
    2030: [("2030-03-27", "대통령선거일"), ("2030-06-12", "지방선거일")],
    2032: [("2032-04-14", "국회의원선거일")],
    2034: [("2034-06-07", "지방선거일")],
    2035: [("2035-03-28", "대통령선거일")],
}


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "project01-holidays"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def kr_year(key, year):
    params = {
        "serviceKey": key,
        "solYear": str(year),
        "numOfRows": "100",
        "pageNo": "1",
        "_type": "json",
    }
    url = ("https://apis.data.go.kr/B090041/openapi/service/"
           "SpcdeInfoService/getRestDeInfo?" + urllib.parse.urlencode(params))
    data = json.loads(fetch(url).decode("utf-8"))
    items = data["response"]["body"]["items"]["item"]
    if isinstance(items, dict):
        items = [items]
    out = []
    for it in items:
        if str(it.get("isHoliday", "")).upper() != "Y":
            continue
        loc = str(it["locdate"])
        out.append({"date": f"{loc[:4]}-{loc[4:6]}-{loc[6:]}",
                    "name": it["dateName"]})
    for date, name in KR_ELECTIONS.get(year, []):
        if not any(h["date"] == date for h in out):
            out.append({"date": date, "name": name})
    out.sort(key=lambda h: (h["date"], h["name"]))
    if len(out) < 10:
        raise ValueError(f"KR {year}: only {len(out)} holidays from API")
    return {"country": "KR", "year": year, "lastChecked": TODAY,
            "note": "공공데이터포털 한국천문연구원 특일 정보 API(getRestDeInfo).",
            "holidays": out}


def jp_all():
    raw = fetch("https://www8.cao.go.jp/chosei/shukujitsu/syukujitsu.csv")
    text = raw.decode("shift_jis")
    by_year = {}
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 2:
            continue
        try:
            d = datetime.date.fromisoformat(row[0].strip().replace("/", "-"))
        except ValueError:
            continue
        by_year.setdefault(d.year, []).append(
            {"date": d.isoformat(), "name": row[1].strip()})
    if not by_year:
        raise ValueError("JP: no rows parsed from Cabinet Office CSV")
    return by_year


def nth_weekday(year, month, weekday, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(weekday - d.weekday()) % 7 + 7 * (n - 1))
    return d


def last_weekday(year, month, weekday):
    d = datetime.date(year, month + 1, 1) - datetime.timedelta(days=1) \
        if month < 12 else datetime.date(year, 12, 31)
    return d - datetime.timedelta(days=(d.weekday() - weekday) % 7)


def us_year(year):
    fixed = [(1, 1, "New Year's Day"), (6, 19, "Juneteenth"),
             (7, 4, "Independence Day"), (11, 11, "Veterans Day"),
             (12, 25, "Christmas Day")]
    out = []
    for m, day, name in fixed:
        d = datetime.date(year, m, day)
        out.append({"date": d.isoformat(), "name": name})
        if d.weekday() == 5:  # Saturday -> observed Friday before
            out.append({"date": (d - datetime.timedelta(days=1)).isoformat(),
                        "name": name + " (observed)"})
        elif d.weekday() == 6:  # Sunday -> observed Monday after
            out.append({"date": (d + datetime.timedelta(days=1)).isoformat(),
                        "name": name + " (observed)"})
    # Next New Year's Day on Saturday is observed this Dec 31.
    if datetime.date(year + 1, 1, 1).weekday() == 5:
        out.append({"date": f"{year}-12-31",
                    "name": "New Year's Day (observed)"})
    floating = [
        (nth_weekday(year, 1, 0, 3), "Martin Luther King Jr. Day"),
        (nth_weekday(year, 2, 0, 3), "Presidents' Day"),
        (last_weekday(year, 5, 0), "Memorial Day"),
        (nth_weekday(year, 9, 0, 1), "Labor Day"),
        (nth_weekday(year, 10, 0, 2), "Columbus Day"),
        (nth_weekday(year, 11, 3, 4), "Thanksgiving"),
    ]
    out += [{"date": d.isoformat(), "name": n} for d, n in floating]
    out = [h for h in out if h["date"].startswith(str(year))]
    out.sort(key=lambda h: (h["date"], h["name"]))
    return {"country": "US", "year": year, "lastChecked": TODAY,
            "note": "연방 공휴일 규칙 계산(주말 observed 포함). 주별 공휴일 미포함.",
            "holidays": out}


def main():
    key = os.environ.get("HOLIDAY_API_KEY", "").strip()
    if not key:
        print("::error::HOLIDAY_API_KEY secret is not set; "
              "existing files left untouched.", file=sys.stderr)
        return 1
    # Fetch/compute everything before writing anything.
    results = {}
    # KR API only publishes near years; fetch current/next, keep far years.
    this_year = datetime.date.today().year
    for y in YEARS:
        if y <= this_year + 1:
            results[("kr", y)] = kr_year(key, y)
    jp = jp_all()
    for y in YEARS:
        if y in jp:  # CSV only covers through next year; keep others as-is.
            holidays = sorted(jp[y], key=lambda h: (h["date"], h["name"]))
            if len(holidays) < 10:
                raise ValueError(f"JP {y}: only {len(holidays)} holidays")
            results[("jp", y)] = {
                "country": "JP", "year": y, "lastChecked": TODAY,
                "note": "内閣府「国民の祝日」CSV(syukujitsu.csv).",
                "holidays": holidays}
    for y in YEARS:
        results[("us", y)] = us_year(y)
    for (country, y), data in results.items():
        path = ROOT / "holidays" / country / f"{y}.json"
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n",
                        encoding="utf-8")
    print(f"updated {len(results)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
