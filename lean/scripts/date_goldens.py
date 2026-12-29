"""Write the golden of the Lean tests on dates from Python, the oracle (D67):

    python3.12 lean/scripts/date_goldens.py [--check]

tests/fixtures/lean/dates.txt has a line `NAME<TAB>ARGUMENTS<TAB>ANSWER` for each call of FUNCTIONS, in the
form of quoting.txt (quoting_goldens.py says how), which can write U+0000 and half a surrogate pair. A moment
is its microseconds since 0001-01-01T00:00:00Z, a span its microseconds, and `null` stands for None, or for
an error where FUNCTIONS says so. The rows of `parse_iso` are the texts of D67's rules with their
neighbours, then random ones from a fixed seed, more than a third of which are read. Then come the days, and
each operation at both ends of the years 1 to 9999 and one past them.

Python 3.12 only, whose `fromisoformat` the Lean code follows, and only with the `datetime` in C, which is
what the hourly job runs: the one in Python (`_pydatetime`) reads some texts differently. `--check` writes
nothing and exits 1 if the file differs or is missing (the test suite runs it).
"""

from __future__ import annotations

import calendar
import itertools
import random
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

import generated_files  # noqa: E402
from news import eval as driver  # noqa: E402
from news import util  # noqa: E402
from quoting_goldens import form, values  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "lean"

# ---------- what Python gives ----------

UTC = timezone.utc
START, SINCE_1970 = datetime(1, 1, 1, tzinfo=UTC), datetime(1970, 1, 1, tzinfo=UTC)
MICRO = timedelta(microseconds=1)
END = (date.max.toordinal() * 86400) * 10**6  # the microseconds from the beginning of year 1 to the end of 9999
EPOCH = (SINCE_1970 - START) // MICRO


def at(micros: int) -> datetime:
    return START + micros * MICRO


def count(moment: datetime | None) -> int | None:
    return None if moment is None else (moment - START) // MICRO


def or_null(make: Callable[[], int | None], *errors: type[Exception]) -> int | None:
    try:
        return make()
    except errors:
        return None


def parse_iso(text: str) -> int | None:
    return or_null(lambda: count(util.parse_iso(text)), OverflowError)  # until-R4 (#56): then `return count(util.parse_iso(text))`


def parse_iso_run(before: str, character: str, size: int, after: str) -> int | None:
    """`parse_iso` of a text too long to write in a row: `character` `size` times, between two texts."""
    return parse_iso(before + character * size + after)


def fields(micros: int) -> list[int]:
    """The day's number, its year, month, day and weekday, the seconds since it began, and the microseconds."""
    t = at(micros)
    return [t.toordinal() - 1, t.year, t.month, t.day, t.weekday(), t.hour * 3600 + t.minute * 60 + t.second, t.microsecond]


def iso_years(first: int, last: int) -> str:
    """For each year a hexadecimal digit: 3 and the days from 1 January to the Monday of its first ISO week
    (-3 to 3), and 8 more where it has a week 53."""
    def digit(year: int) -> str:
        offset = date.fromisocalendar(year, 1, 1).toordinal() - date(year, 1, 1).toordinal()
        return f"{3 + offset + 8 * (date(year, 12, 28).isocalendar().week == 53):x}"  # 28 December is in the last week
    return "".join(map(digit, range(first, last + 1)))


def order(a: int, b: int) -> list[Any]:
    x, y = at(a), at(b)
    return [x < y, x <= y, x == y, count(min(x, y)), count(max(x, y)), "lt" if x < y else "gt" if x > y else "eq"]


def span_order(a: int, b: int) -> list[Any]:
    x, y = a * MICRO, b * MICRO
    return [x < y, x <= y, x == y, "lt" if x < y else "gt" if x > y else "eq"]


FUNCTIONS: dict[str, Callable[..., Any]] = {
    "parse_iso": parse_iso,
    "parse_iso_run": parse_iso_run,
    "iso": lambda t: util.iso(at(t)),
    "iso_day": lambda t: at(t).date().isoformat(),
    "iso_micros": lambda t: driver._instant(at(t)),
    "fields": fields,
    "iso_years": iso_years,
    "span": lambda unit, n: timedelta(**{unit: n}) // MICRO,
    "span_order": span_order,
    "abs": lambda d: abs(d * MICRO) // MICRO,
    "add": lambda t, d: or_null(lambda: count(at(t) + d * MICRO), OverflowError),
    "sub": lambda t, d: or_null(lambda: count(at(t) - d * MICRO), OverflowError),
    "since": lambda t, earlier: (at(t) - at(earlier)) // MICRO,
    "order": order,
    "epoch_micros": lambda t: (at(t) - SINCE_1970) // MICRO,
    "epoch_seconds": lambda t: (at(t) - SINCE_1970) // timedelta(seconds=1),
    "of_epoch_micros": lambda n: or_null(lambda: count(SINCE_1970 + n * MICRO), OverflowError),
    "of_epoch_seconds": lambda n: or_null(lambda: count(datetime.fromtimestamp(n, tz=UTC)), OverflowError, ValueError, OSError),
    "timegm": lambda *parts: or_null(lambda: calendar.timegm(parts), OverflowError, ValueError),
}
Call = tuple[Any, ...]

# ---------- texts that are nearly dates ----------

DAYS = ["2026-11-23", "20261123", "2026-W48-1", "2026W481", "2026-W48", "2026W48"]  # all the same day
DAY_T = "2026-11-23T"
HIGH, LOW = "\ud800", "\udfff"
WIDE = "\uff13"  # a digit 3, but not an ASCII one


def rule_texts() -> Iterator[str]:
    """The texts of the rules in D67 that nothing below makes; `T...` is a time on 2026-11-23."""
    # 1: Z.  4 and 5: the weekday after a week.  6: what separates.
    yield from ["", "Z", "2026-11-23Z", "2026-11-23ZZ", "2026-11-23Z+01:00", "2026-11-23Z03:17:00", "2026-W48-1T03:17", "2026-W48-12",
                "2026-W48-12:30", "2026-W48-01", "2026-W48-0T03", "2026-W48-9T03", "2026-W48-91", "2026-W48-103", "2026-W48-1103:17",
                "2026-W48-x03", "2026-W48--03", f"2026-W48-{WIDE}", f"2026-W48-1{WIDE}03", "2026W48103", "2026W48303", "2026W481103",
                "2026W4811030", "2026W48110305", "2026W48310305", "2026W48T03", "2026W4803", "2026W48003", "2026W48-103",
                f"2026W481{WIDE}03", f"2026W48{WIDE}03", "20261123012", "2026112301", "20261123T", "2026-11-23T",
                "2026-11-23\u00e903:17", "2025-W53-1"]
    for rest in ["03.5Z", "03:17:00.1234569", "03:1700", "0317:00", "03:17:0055", "03:17:00:5", "03:17:00:5Z", "03:17:00:Z",
                 "03170055", "0317005", "0317005Z",
                 # 10: before an offset only.
                 "03:17:00.Z", "03:17:00.", "03:17:00 +0530", "03:17:00  +0530", "03:17:00 UTC", "03:17:00 Z", "03:17:00\u00e9Z",
                 "03:17:00.12345 Z", "03:17:00.123456 any Z", "03:17:00.123456 any", "03:17:00.123456\u00e9Z", "03:17:00.1234567x+05:30",
                 "03:17:00.123456 a+b", "03:17:00.123456 any+05:30 any",
                 # 11: U+0000.
                 "03:17:00\0", "03:17:00Z\0", "03:17:00\0Z", "03:17:00\0\0", "03:17:00\0 any", "03:17:00.5\0", "03:17:00.12345\0",
                 "03:17:00.123456\0", "03:17:00.1234567\0 any", "03:17:00.1234567\0+05:30", "03:17:00.123456x\0", "03:17:00.123456\0\u00e9",
                 "03:17:00+05:30:00.123456\0any", "03:17:00+05:30:00.123456\0+01:00", "03:17:00+05:30:00.123456x", "03:17:00+05:30\0x",
                 # 7: the first sign cuts.
                 "03:17:00+05:30+01:00", "03:17:00+05:30-01:00", "03:17:00+-05:30", "03:17:00-+05:30", "03:17:00\u221205:30",
                 "+03:17", "-03:17", "03-05:30", "03:17-05:30", "03:17:00.5-05:30",
                 "03:17:00z", "03:17:00ZZ", "03:17:00Z ", "03:17:00Z\n", "03:17:00+05:30 "]:
        yield DAY_T + rest
    yield from ["2026-11-23 03:17:00 +0530", "20261123121200Z", "20261123121200", "202611231212Z", "20261123012Z", "2026-11-23-08:00",
                "2026-11-23+08:00", "2026-11-23-0800", "2026-11-23--08:00", " 2026-11-23", "2026-11-23 ", "+2026-11-23", "12026-11-23",
                "2026-1-23", "\uff12026-11-23", "2026-1123", "202611-23", "2026/11/23", "2026-11/23", "2026-327", "2026327",
                "2026-w48", "garbage", "1234567"]


def day_texts() -> Iterator[str]:
    """2 and 3: each form of a day at each length and with a digit that is not ASCII in each place; each number
    at both limits and past them."""
    for day in DAYS:
        for n in range(len(day) + 1):
            yield day[:n]
            yield day[:n] + WIDE + day[n + 1:]
    for year, month in itertools.product(["1900", "2000", "2024", "2026"], range(14)):
        for day in [0, 1, 28, 29, 30, 31, 32] if month in (2, 11, 12) else [0, 31]:
            yield f"{year}-{month:02d}-{day:02d}"
    for year in ["0000", "0001", "0002", "9998", "9999"]:
        for rest in ["-01-01", "0101", "-12-31", "1231", "-W01-1", "W017", "-W52-5", "W525", "-W52-6", "-W53-1"]:
            yield year + rest
    # 2020 and 2026 have a week 53, by the two ways a year can; 2024 and 2025 have none.
    for year, week in itertools.product(["2020", "2024", "2025", "2026"], ["00", "01", "52", "53", "54", "99"]):
        yield f"{year}-W{week}"
        yield f"{year}W{week}7"
    for weekday in range(10):
        yield f"2026-W53-{weekday}"
        yield f"2026W53{weekday}"


def separator_texts() -> Iterator[str]:
    """6 and 15: after each form of a day, characters of one to four bytes, halves of a pair, and what a day, a
    time or an offset is made of; then half a pair in each place of a text."""
    for day, separator, time in itertools.product(DAYS, ["T", " ", "", "t", "\0", "\n", "\x7f", "\x80", "\u00e9", "\u5b9a", "\U0001f9ee",
                                                         HIGH, LOW, HIGH + LOW, "0", "5", "-", "+", ":", ".", "W"], ["03", "03:17+05:30"]):
        yield day + separator + time
    for text in ["2026-11-23T03:17:00+05:30", "20261123T031700+0530", "2026W48T031700+0530", "2026W48T03 +05:30"]:
        for n in range(len(text)):
            yield text[:n] + HIGH + text[n + 1:]
    yield from [f"2026W48Z{HIGH}+05:30", f"2026W48{HIGH}03{HIGH}+05:30", f"2026W48{HIGH}03{LOW}", f"2026W48T03{HIGH}+05:30",
                f"2026W48T03:{HIGH}+05:30", f"20261123{LOW}03", f"Z026-11-{HIGH}", f"{HIGH}026-11-23", f"2026-W4{HIGH}", f"{DAY_T}03:17:00.123456{HIGH}Z"]


def clocks() -> Iterator[str]:
    """7 to 11: what may stand for a time or an offset. Each length, each number at its limits, each count of a
    fraction's digits after each pair and each mark, and what can be left over."""
    for clock in ["03:17:00", "031700"]:
        for n in range(len(clock) + 1):
            yield clock[:n]
            yield clock[:n] + WIDE + clock[n + 1:]
    for number in ["00", "01", "23", "24", "59", "60", "99"]:
        yield from [number, f"{number}:00", f"00:{number}", f"00{number}", f"00:00:{number}", f"0000{number}", f"23:59:{number}"]
    for whole, mark, digits in itertools.product(["03", "03:17", "03:17:00", "0317", "031700"], [".", ",", ":", ""],
                                                 ["", "1", "12", "123", "1234", "12345", "123456", "1234567", "1234569999"]):
        yield whole + mark + digits
    for whole, left in itertools.product(["03", "03:17", "03:17:00", "0317", "031700", "03.5", "03:17:00.123456", "031700.1234567"],
                                         ["\0", " ", "x", ":", ".", "\x7f", "\x80", "\u5b9a", "xy", "\0x"]):
        yield whole + left
    yield from ["5", "05", "05:3", "0530", "05:30:15", "01.5", "01000055", "00:00:00.5", "00:00:01.5", "00.5", "00:99", "22:99:99",
                "23:59:59.999999", "23:60"]


def clock_texts() -> Iterator[str]:
    """Each of them as a time without an offset and before one, and as an offset."""
    for clock in dict.fromkeys(clocks()):
        yield DAY_T + clock
        yield DAY_T + clock + "Z"
        yield DAY_T + "03:17:00+" + clock
    for clock in ["05", "0530", "05:30:15", "053015.123456", "01.5", "01:00:00:5", "00:00:00.5", "00:00:01.5", "23:59:59.999999", "24:00"]:
        yield DAY_T + "03:17:00-" + clock
        yield DAY_T + "03:17:00.25-" + clock


def edge_texts() -> Iterator[str]:
    """14: the first and the last moment, with an offset to either side."""
    for text in ["0001-01-01T00:00:00", "0001-01-01T05:30:00", "0001-01-01T05:29:59.999999", "0000-12-31T23:59:59",
                 "9999-12-31T23:59:59.999999", "9999-12-31T18:30:00", "9999-12-31T18:29:59.999999", "9999-W52-5T23:59:59",
                 "9999-W52-6T00:00:00"]:
        for offset in ["", "Z", "+00:01", "-00:01", "+05:30", "-05:30", "+00:00:01.000001", "-00:00:00.000001", "+00:00:00.000001"]:
            yield text + offset


# ---------- random texts ----------

DIGITS = "0123456789"
PIECES = [*DIGITS, *"-+:.,WTZ x", "\0", "\u00e9", "\u5b9a", "\U0001f9ee", HIGH, LOW, WIDE]


def random_clock(r: random.Random, limits: list[int]) -> str:
    """One to three pairs of digits below `limits`, and sometimes a fraction."""
    colon, pairs = r.choice([":", ""]), r.randrange(1, 4)
    text = colon.join(f"{r.randrange(limit):02d}" for limit in limits[:pairs])
    if r.random() < 0.4:
        text += r.choice([".", ",", colon if pairs == 3 else "."]) + "".join(r.choices(DIGITS, k=r.choice([1, 2, 5, 6, 6, 7, 9])))
    return text


def random_text(r: random.Random) -> str:
    """A day in one of its forms, mostly with a time, and half of the times with an offset; then, in two of
    five, one to three characters put in, taken out or changed."""
    day = date.fromordinal(r.choice([1, 2, 3652058, 3652059]) if r.random() < 0.05 else r.randrange(1, 3652060))
    year, week, weekday = day.isocalendar()
    text = r.choice([f"{day.year:04d}-{day:%m-%d}", f"{day.year:04d}{day:%m%d}", f"{year:04d}-W{week:02d}", f"{year:04d}W{week:02d}",
                     f"{year:04d}-W{week:02d}-{weekday}", f"{year:04d}W{week:02d}{weekday}"])
    if r.random() < 0.9:
        text += r.choice(["T", "T", " ", "", *PIECES]) + random_clock(r, [24, 60, 60])
        if r.random() < 0.15:
            text += r.choice(["\0", " ", "x", "5", ".", ":"])
        if r.random() < 0.6:
            text += r.choice(["Z", "+", "-"])
            text += "" if text[-1] == "Z" else random_clock(r, [25, 100, 100])
    if r.random() < 0.4:
        for _ in range(r.randrange(1, 4)):
            n = r.randrange(len(text) + 1)
            text = text[:n] + r.choice(["", *PIECES]) + text[n + r.randrange(2):]
    return text


# ---------- the calls ----------

RANDOM_TEXTS = 1500


def written_texts() -> dict[str, None]:
    """The texts that are not random, each once."""
    return dict.fromkeys(itertools.chain(rule_texts(), day_texts(), separator_texts(), clock_texts(), edge_texts()))


def random_texts(written: dict[str, None]) -> list[str]:
    """RANDOM_TEXTS random texts, each once and none of them written above. The script stops if so many do not
    come out of twice as many draws: then `random_text` makes too few different ones."""
    r, texts = random.Random(67), {}
    for _ in range(2 * RANDOM_TEXTS):
        text = random_text(r)
        if text not in written:
            texts[text] = None
        if len(texts) == RANDOM_TEXTS:
            return list(texts)
    raise SystemExit(f"date_goldens: {2 * RANDOM_TEXTS} draws gave only {len(texts)} new random texts, not {RANDOM_TEXTS}")


def text_calls() -> Iterator[Call]:
    written = written_texts()
    for text in [*written, *random_texts(written)]:
        yield "parse_iso", text


def run_calls() -> Iterator[Call]:
    """A million characters that are refused by the first ones, found out only at the end, or read."""
    second = DAY_T + "03:17:00"
    for before, character, after in [
            ("", "Z", ""), ("", "2", ""), ("2026", "Z", ""), (DAY_T, "Z", ""), (second, "Z", ""), ("2026W48", "1", ""), ("2026W48", "1", "T03"),
            ("2026-11-23", " ", ""), (second + ".", "1", ""), (second + ".", "1", "+00:01"), (second + ".", "1", "x"),
            (second + ".123456", "x", "Z"), (second + ".123456\0", "x", ""), (second + ".123456\0", "Z", ""), (second + ".123456", HIGH, "Z"),
            (second + "+00:01:00.", "9", ""), (second + "+00:01:00.", "9", "x")]:
        yield "parse_iso_run", before, character, 10**6, after


def moments() -> Iterator[int]:
    """The first and the last day of each month in years of every kind, at the ends of a day, with fractions of
    each length; and the last moment there is."""
    times = itertools.cycle([0, 86399 * 10**6 + 999999, 3661 * 10**6 + 1, 86399 * 10**6, 45296 * 10**6 + 100000, 10])
    for year, month in itertools.product([1, 4, 100, 400, 1900, 2000, 2024, 2026, 9999], range(1, 13)):
        for day in (1, calendar.monthrange(year, month)[1]):
            yield count(datetime(year, month, day, tzinfo=UTC)) + next(times)
    yield END - 1


def day_calls() -> Iterator[Call]:
    for name, moment in itertools.product(["iso", "iso_day", "iso_micros", "fields"], list(moments())):
        yield name, moment
    for first in range(1, 10000, 100):
        yield "iso_years", first, min(first + 99, 9999)


SECOND = 10**6
WEEK = 7 * 86400 * SECOND
EDGES = [0, 1, SECOND - 1, SECOND, EPOCH - SECOND, EPOCH - SECOND // 2, EPOCH - 1, EPOCH, EPOCH + 1, END - SECOND, END - 2, END - 1]


def operation_calls(r: random.Random) -> Iterator[Call]:
    for unit, n in itertools.product(["seconds", "minutes", "hours", "days"], [0, 1, -1, 7, -7, 50, 3650, -8760]):
        yield "span", unit, n
    spans = [0, 1, -1, WEEK - 1, WEEK, WEEK + 1, -WEEK, END, -END]
    for d in spans:
        yield "abs", d
    for a, b in itertools.product(spans, spans):
        yield "span_order", a, b
    some = [r.randrange(END) for _ in range(20)]
    yield "epoch_seconds", count(datetime(3000, 1, 1, 0, 0, 0, 999999, tzinfo=UTC))  # `timestamp()` rounds this up
    for t in EDGES + some:
        for d in [0, 1, -1, WEEK, -WEEK, END - 1, 1 - END, END - 1 - t, END - t, -t, -t - 1]:  # to each end and one past it
            yield "add", t, d
            yield "sub", t, -d
        yield "epoch_micros", t
        yield "epoch_seconds", t
    for a, b in [*itertools.product(EDGES, EDGES), *itertools.pairwise(some)]:
        yield "since", a, b
        yield "order", a, b
    for n in [-EPOCH, -EPOCH - 1, END - 1 - EPOCH, END - EPOCH, 0, 1, -1, *(t - EPOCH for t in some)]:
        yield "of_epoch_micros", n
    for n in [-EPOCH // SECOND, -EPOCH // SECOND - 1, (END - EPOCH) // SECOND - 1, (END - EPOCH) // SECOND, 0, 1, -1, 10**18, 10**30,
              -10**30, *((t - EPOCH) // SECOND for t in some)]:
        yield "of_epoch_seconds", n
    for parts in [(1970, 1, 1, 0, 0, 0), (2026, 2, 30, 0, 0, 0), (2024, 2, 30, 0, 0, 0), (2026, 2, 0, 0, 0, 0), (2026, 1, 0, 0, 0, 0),
                  (2026, 12, 32, 0, 0, 0), (2026, 11, 23, 25, 61, 61), (2026, 11, 23, -1, -1, -1), (1, 1, 1, 0, 0, 0), (1, 1, 0, 0, 0, 0),
                  (1, 1, -400, -5, -61, -61), (9999, 12, 31, 23, 59, 59), (9999, 12, 31, 24, 0, 0), (9999, 12, 400, 0, 0, 0),
                  *((year, 6, 1, 0, 0, 0) for year in (-2026, -1, 0, 1, 9999, 10000)), *((2026, month, 1, 0, 0, 0) for month in range(-1, 15))]:
        yield "timegm", *parts
    for _ in range(60):
        yield "timegm", r.randrange(1, 10000), r.randrange(1, 13), *(r.randrange(-n, 2 * n) for n in (31, 24, 60, 60))


# ---------- the file ----------

def line(name: str, *args: Any) -> str:
    """A row; Python makes its call from the arguments as they are written, which is what Lean reads."""
    arguments = " ".join(map(form, args))
    return f"{name}\t{arguments}\t{form(FUNCTIONS[name](*values(arguments)))}\n"


def contents() -> dict[str, bytes]:
    calls = [*text_calls(), *run_calls(), *day_calls(), *operation_calls(random.Random(73))]
    lines = dict.fromkeys(line(*call) for call in calls)  # each once, in this order
    return {"dates.txt": "".join(lines).encode("ascii")}


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print("usage: python3.12 lean/scripts/date_goldens.py [--check]", file=sys.stderr)
        return 2
    if sys.version_info[:2] != (3, 12):
        print(f"date_goldens: Python 3.12 only (this is {sys.version.split()[0]})", file=sys.stderr)
        return 2
    if util.datetime is not getattr(sys.modules.get("_datetime"), "datetime", None):
        print("date_goldens: Python must have its datetime in C (_datetime), as the hourly job's has: the one in Python "
              "(_pydatetime) reads some dates differently", file=sys.stderr)
        return 2
    files = contents()
    if not argv:
        generated_files.save(OUT, files)
        return 0
    stale, remove = generated_files.differences(OUT, files, alone=False)  # other scripts' goldens are there too
    if remove:
        print(f"date_goldens: remove from tests/fixtures/lean/: {', '.join(remove)}", file=sys.stderr)
    if stale:
        print(f"date_goldens: missing or stale: {', '.join(stale)} (run python3.12 lean/scripts/date_goldens.py)",
              file=sys.stderr)
    return 1 if stale or remove else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
