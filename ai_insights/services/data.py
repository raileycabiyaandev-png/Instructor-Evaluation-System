# ai_insights/services/data.py
import hashlib
import json

from django.db.models import Avg, Count
from django.utils import timezone

from evaluation import scoring
from evaluation.models import Evaluation, EvaluationPeriod

from .. import conf

from evaluation.questionnaire_data import CATEGORIES 
CATEGORY_LABELS = dict(CATEGORIES)

TERM_POSITION = {'prelims': 1, 'midterm': 2, 'prefinals': 3, 'finals': 4}

MODEL_TEXT = {
    'last': 'Same as the last period',
    'mean': 'Average of all past periods',
    'trend': 'Straight-line trend over time (Ridge regression)',
    'trend_term': 'Trend over time + which term of the semester (Ridge regression)',
}


def period_label(period):
    return f"{period.get_term_display()} · {period.get_semester_display()}, S.Y. {period.school_year}"


def finished_periods():

    from users.views import _finished_q, period_sort_key  

    today = timezone.now().date()
    return sorted(EvaluationPeriod.objects.filter(_finished_q(today)), key=period_sort_key)


def sort_key(period):

    from users.views import period_sort_key
    return period_sort_key(period)


def periods_up_to(period):

    return [p for p in finished_periods() if sort_key(p) <= sort_key(period)]


def analyse_history(instructor, periods=None):
   
    periods = finished_periods() if periods is None else periods
    by_id = {p.pk: p for p in periods}

    found = scoring.grouped(
        Evaluation.objects.filter(teacher=instructor, period_id__in=by_id.keys()), 'period_id')

    series, skipped = [], []
    for period in periods:               
        r = found.get((period.pk,))
        if not r:
            continue                         
        if r['responses'] < conf.MIN_RESPONSES:
            skipped.append({"label": period_label(period), "responses": r['responses'],
                            "reason": f"fewer than {conf.MIN_RESPONSES} responses"})
            continue
        if any(r['categories'][f] is None for f, _ in CATEGORIES):
            skipped.append({"label": period_label(period), "responses": r['responses'],
                            "reason": "missing scores"})
            continue
        cats = {f: round(float(r['categories'][f]), 4) for f, _ in CATEGORIES}
        series.append({
            "period": period,
            "label": period_label(period),
            "responses": r['responses'],
            "overall": round(float(r['overall']), 4),
            "categories": cats,
        })
    quality = {
        "periods_found": len(series) + len(skipped),
        "periods_used": len(series),
        "total_responses": sum(s["responses"] for s in series),
        "skipped": skipped,
    }
    return series, quality


ATTENTION_BELOW = 3.5    
ATTENTION_DROP = 0.2      


def score_level(value):
  
    return 'high' if value >= 4.5 else 'mid' if value >= 3.5 else 'low'


def indicator_for(diff):

    if diff is None:
        return None
    if diff >= conf.STEADY_BAND:
        return 'improving'
    if diff <= -conf.STEADY_BAND:
        return 'declining'
    return 'stable'


def expected_students(instructor, period):
   
    from academics.models import TeachingAssignment
    from users.models import User

    section_ids = TeachingAssignment.objects.filter(
        teacher=instructor, school_year=period.school_year, semester=period.semester,
    ).values_list('section_id', flat=True)
    return User.objects.filter(role='student', is_active=True, section_id__in=list(section_ids)).count()


def _period_scores(instructor, period):
    found = scoring.period_summary(instructor, period)
    if not found:
        return None
    cats = {f: round(float(found['categories'][f]), 2) for f, _ in CATEGORIES}
    return {'responses': found['responses'], 'categories': cats, 'overall': round(float(found['overall']), 2)}


def period_snapshot(instructor, period):

    scores = _period_scores(instructor, period)
    expected = expected_students(instructor, period)
    responses = scores['responses'] if scores else 0
    snap = {
        'period': period, 'label': period_label(period), 'has_data': scores is not None,
        'responses': responses, 'expected': expected,
        'percent': min(100, round(responses / expected * 100)) if expected else 0,
        'low_sample': 0 < responses < conf.MIN_RESPONSES,
        'overall': scores['overall'] if scores else None,
        'previous': None, 'change': None, 'indicator': None,
        'categories': [], 'strongest': None, 'weakest': None, 'attention': [],
    }
    if not scores:
        return snap

    previous = None
    for p in reversed([x for x in finished_periods() if sort_key(x) < sort_key(period)]):
        found = _period_scores(instructor, p)
        if found:
            previous = {'period': p, 'label': period_label(p), **found}
            break
    if previous:
        snap['previous'] = previous
        snap['change'] = round(scores['overall'] - previous['overall'], 2)
        snap['indicator'] = indicator_for(snap['change'])

    rows = []
    for field, label in CATEGORIES:
        score = scores['categories'][field]
        row = {'key': field, 'label': label, 'score': score, 'percent': round(score / 5 * 100),
               'level': score_level(score), 'previous': None, 'previous_percent': 0, 'diff': None}
        if previous:
            row['previous'] = previous['categories'][field]
            row['previous_percent'] = round(row['previous'] / 5 * 100)
            row['diff'] = round(score - row['previous'], 2)
        rows.append(row)
    snap['categories'] = rows
    snap['strongest'] = max(rows, key=lambda r: r['score'])
    snap['weakest'] = min(rows, key=lambda r: r['score'])
   
    snap['attention'] = sorted(
        [r for r in rows if r['score'] < ATTENTION_BELOW or (r['diff'] is not None and r['diff'] <= -ATTENTION_DROP)],
        key=lambda r: r['score'])
    return snap


def history_rows(instructor, upto=None):
   
    rows, before = [], None
    for p in finished_periods():
        if upto is not None and sort_key(p) > sort_key(upto):
            continue
        found = _period_scores(instructor, p)
        if not found:
            continue
        diff = None if before is None else round(found['overall'] - before, 2)
        rows.append({'period': p, 'label': period_label(p), 'responses': found['responses'],
                     'overall': found['overall'], 'categories': found['categories'],
                     'diff': diff, 'indicator': indicator_for(diff), 'low_sample': found['responses'] < conf.MIN_RESPONSES})
        before = found['overall']
    return rows


def instructor_series(instructor, periods=None):

    return analyse_history(instructor, periods)[0]


def hash_of(*parts):
    
    raw = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()
