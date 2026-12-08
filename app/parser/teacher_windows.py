"""Поиск преподавателей и окон по опубликованному расписанию УрГПУ."""
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from time import monotonic

import requests
from bs4 import BeautifulSoup

from app.parser.schedule import SCHEDULE_MAIN_URL, _split_subject_type, parse_schedule_html

TEACHER_URL = 'https://uspu.ru/ajax/rasp_teacher.php'
CAMPUS_TZ = timezone(timedelta(hours=5))  # Екатеринбург; не часовой пояс сервера
HEADERS = {'Referer': SCHEDULE_MAIN_URL, 'X-Requested-With': 'XMLHttpRequest'}
DAY_LIMIT = 14
MIN_WINDOW = 20


def key(value):
    return ' '.join((value or '').casefold().replace('ё', 'е').split())


@lru_cache(maxsize=1)
def _teacher_directory(_cache_period):
    res = requests.get(SCHEDULE_MAIN_URL, timeout=8, headers=HEADERS)
    res.raise_for_status()
    select = BeautifulSoup(res.text, 'html.parser').select_one('select[name="teacher_search"]')
    entries = {} if select is None else {
        opt['value']: ' '.join(opt.stripped_strings)
        for opt in select.select('option[value]:not([disabled])')
        if opt['value'].isascii() and opt['value'].isdigit() and opt.get_text(strip=True)
    }
    if not entries:
        raise ValueError('УрГПУ не вернул список преподавателей')
    return entries


def find_teachers(query):
    q = key(query)
    if len(q) < 2:
        return []
    entries = _teacher_directory(int(monotonic() // 3600))
    return sorted(((ident, name) for ident, name in entries.items() if key(name).startswith(q)),
                  key=lambda item: (key(item[1]).split()[0] != q, key(item[1])))


@lru_cache(maxsize=64)
def _schedule(teacher_id, today, _cache_period):
    res = requests.post(TEACHER_URL, data={'teacher_name': teacher_id},
                        timeout=8, headers=HEADERS)
    res.raise_for_status()
    return parse_schedule_html(res.text, reference_date=today, include_group=True)


def teacher_schedule(teacher_id, today):
    return _schedule(teacher_id, today, int(monotonic() // 600))


def minutes(label):
    m = re.fullmatch(r'\s*(\d{1,2})[:.](\d{2})\s*[-–—−]\s*(\d{1,2})[:.](\d{2})\s*', label or '')
    if not m:
        return None
    h1, m1, h2, m2 = map(int, m.groups())
    a, b = 60 * h1 + m1, 60 * h2 + m2
    return (a, b) if h1 < 24 and h2 < 24 and m1 < 60 and m2 < 60 and a < b else None


def _index(days):
    by_day, unsafe = defaultdict(list), set()
    for day in days:
        d = day['date']
        if d is None:
            continue
        by_day.setdefault(d, [])  # also record explicitly listed empty days
        for row in day['lessons']:
            bounds = minutes(row.get('time'))
            if bounds is None:
                unsafe.add(d)
            else:
                by_day[d].append((*bounds, row))
    return by_day, unsafe


def subject_name(row):
    # Existing parser's trailing parentheses are normally an activity type (Лекции, Пр., ...).
    return _split_subject_type(row.get('subject', ''))[0]


def subjects(days, now):
    by_day, unsafe = _index(days)
    result = {}
    for d, lessons in sorted(by_day.items()):
        cutoff = _cutoff(d, now)
        if cutoff is None or d in unsafe:
            continue
        for a, _b, row in lessons:
            name = subject_name(row)
            if a >= cutoff and name and row.get('group'):
                result.setdefault(key(name), name)
    return sorted(result.values(), key=lambda s: ('физическ' not in key(s), key(s)))


def _cutoff(d, now):
    ahead = (d - now.date()).days
    if not 0 <= ahead < DAY_LIMIT:
        return None
    return now.hour * 60 + now.minute + bool(now.second or now.microsecond) if ahead == 0 else 0


def _campus(room):
    room = key(room)
    m = re.search(r'\bук\s+([а-яa-z0-9-]+)', room)
    return m.group(1).translate(str.maketrans('acekmoptxy', 'асекмортху')) if m else ''


def _travel(first, second):
    a, b = first.get('classroom', ''), second.get('classroom', '')
    if a and key(a) == key(b):
        return 0
    x, y = _campus(a), _campus(b)
    if x and y:
        return 10 if x == y else 35
    return 15


def _own_group(groups, current):
    normalize = lambda s: re.sub(r'\s+', '', key(s)).translate(str.maketrans('−–—', '---'))
    ours = normalize(current)
    return any(normalize(part) == ours for part in re.split(r'[,;/\n]+', groups))


def makeups(student_days, teacher_days, group, subject, now):
    students, s_bad = _index(student_days)
    teachers, t_bad = _index(teacher_days)
    result = []
    for d, lessons in sorted(teachers.items()):
        cutoff = _cutoff(d, now)
        # A missing date in the group response is not evidence that the student is free.
        if cutoff is None or d in s_bad or d in t_bad or d not in students:
            continue
        own = students[d]
        if not own:
            continue
        first = min(a for a, _, _ in own)
        last = max(b for _, b, _ in own)
        for a, b, row in sorted(lessons, key=lambda x: x[:2]):
            if a < first or b > last:
                continue
            groups = row.get('group', '')
            if (a < cutoff or not groups or _own_group(groups, group)
                    or key(subject_name(row)) != key(subject)):
                continue
            if any(not (a >= y + _travel(own, row) or x >= b + _travel(row, own))
                   for x, y, own in students[d]):
                continue
            entry = (d, a, b, row)
            if entry not in result:
                result.append(entry)
    return result


def shared_windows(student_days, teacher_days, now):
    students, s_bad = _index(student_days)
    teachers, t_bad = _index(teacher_days)
    result = []
    for d in sorted(students.keys() & teachers.keys()):
        cutoff = _cutoff(d, now)
        student, teacher = students[d], teachers[d]
        if cutoff is None or d in s_bad or d in t_bad or not student or not teacher:
            continue
        # Both are on campus according to their respective teaching-day bounds.
        # Neither an unlisted day nor time before/after teaching is a common window.
        lo = max(cutoff, min(a for a, _, _ in student), min(a for a, _, _ in teacher))
        hi = min(max(b for _, b, _ in student), max(b for _, b, _ in teacher))
        cursor = lo
        for a, b in sorted((a, b) for a, b, _ in student + teacher):
            if a >= hi:
                break
            if a - cursor >= MIN_WINDOW:
                result.append((d, cursor, a))
            cursor = max(cursor, b)
            if cursor >= hi:
                break
        if hi - cursor >= MIN_WINDOW:
            result.append((d, cursor, hi))
    return result


def campus_now():
    return datetime.now(CAMPUS_TZ)
