"""When reviews open next, computed locally from each definition's recurrence."""

import calendar
from datetime import date, timedelta


def parse_day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def add_months(start, months, day):
    index = start.year * 12 + start.month - 1 + months
    year, month = divmod(index, 12)
    if year > 9998:
        raise OverflowError
    # Entra skips nothing: a day missing from a short month falls on its last day.
    return date(year, month + 1, min(day, calendar.monthrange(year, month + 1)[1]))


def whole(value):
    """An int that is not a bool, else None. Remote JSON may carry anything."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def occurrences(review, first, last):
    """Start dates of instances opening in [first, last]. Unknown patterns yield nothing."""
    settings = review.get("settings")
    recurrence = settings.get("recurrence") if isinstance(settings, dict) else None
    if not isinstance(recurrence, dict):
        return []
    span = recurrence.get("range") if isinstance(recurrence.get("range"), dict) else {}
    start = parse_day(span.get("startDate"))
    if start is None:
        return []
    pattern = recurrence.get("pattern")
    if not isinstance(pattern, dict):
        return [start] if first <= start <= last else []
    end = parse_day(span.get("endDate")) if span.get("type") == "endDate" else None
    stop = min(last, end) if end else last
    # A numbered range ends after a fixed count of instances, not on a date.
    count = whole(span.get("numberOfOccurrences")) if span.get("type") == "numbered" else None
    if count is not None and count < 1:
        return []
    interval = whole(pattern.get("interval"))
    if interval is None or interval < 1:
        return []
    kind, found = pattern.get("type"), []
    day = whole(pattern.get("dayOfMonth"))
    day = day if day is not None and 1 <= day <= 31 else start.day
    # Jump close to the window instead of walking from a start date that may be decades back.
    gap = max(0, (first - start).days)
    if kind == "weekly":
        step = gap // (7 * interval)
    elif kind == "absoluteMonthly":
        step = max(0, (first.year - start.year) * 12 + first.month - start.month - 1) // interval
    else:
        return []
    while len(found) < 400 and (count is None or step < count):
        try:
            if kind == "weekly":
                current = start + timedelta(weeks=interval * step)
            else:
                current = add_months(start, interval * step, day)
        except OverflowError:
            break
        if current > stop:
            break
        if current >= first:
            found.append(current)
        step += 1
    return found


# Longer instance durations are treated as unknown: they are not real and would
# overflow date arithmetic or stall the timeline.
LONGEST_DURATION = 3650


def upcoming(reviews, today, days):
    """One row per instance opening within the window, soonest first."""
    first = date.fromisoformat(today)
    last = first + timedelta(days=days)
    rows = []
    for review in reviews:
        settings = review.get("settings") if isinstance(review.get("settings"), dict) else {}
        duration = whole(settings.get("instanceDurationInDays"))
        duration = duration if duration is not None and 1 <= duration <= LONGEST_DURATION else 0
        for opens in occurrences(review, first, last):
            rows.append(
                {
                    "review": review,
                    "opens": opens.isoformat(),
                    "closes": (opens + timedelta(days=duration)).isoformat() if duration else "-",
                    "inDays": (opens - first).days,
                    "duration": duration,
                }
            )
    rows.sort(key=lambda row: row["opens"])
    return rows


def lane(rows, days, width, marks=("█", "·")):
    """A fixed-width strip of the window: filled where an instance of this review is open."""
    cells = [False] * width
    for row in rows:
        begin = row["inDays"]
        for offset in range(max(begin, 0), min(begin + max(row["duration"], 1), days + 1)):
            cells[min(width - 1, offset * width // (days + 1))] = True
    return "".join(marks[0] if cell else marks[1] for cell in cells)


def ruler(today, days, width):
    """Month names placed above the lane at the cell where each month begins."""
    first = date.fromisoformat(today)
    line = [" "] * width
    cursor = first
    while cursor <= first + timedelta(days=days):
        offset = (cursor - first).days
        position = min(width - 1, offset * width // (days + 1))
        label = cursor.strftime("%b") if cursor.day == 1 or cursor == first else ""
        if label and all(c == " " for c in line[position : position + 4]):
            line[position : position + 3] = label
        cursor = add_months(cursor, 1, 1)
    return "".join(line[:width]).rstrip()
