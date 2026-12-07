# ai_insights/services/pipeline.py
#
# What changed in this version (v4):
#   * Feedback summary AND recommendations are now made for EVERY term (period) that has
#     at least conf.MIN_RESPONSES student responses, not only the latest one.
#   * AI-written text (Ollama) is now made for every term, not only the latest one.
#   * Each summary now also receives the real score facts of that term (overall, change,
#     best and weakest category), so the text is more detailed and can be checked.
#   * FEEDBACK_ENGINE / SUGGESTION_ENGINE were raised to v4. This changes the "fingerprint",
#     so the old saved results are treated as out of date and are REGENERATED over the same
#     rows. No data is deleted and no migration is needed.
import logging

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from evaluation.models import Evaluation

from .. import conf
from ..models import CommentSentiment, FeedbackSummary, ForecastResult, Suggestion
from . import alerts, forecasting, notices, ollama, sentiment, themes
from .data import (CATEGORIES, analyse_history, finished_periods, hash_of,
                   instructor_series, period_label)
from .suggestions import build_rule_suggestions

log = logging.getLogger(__name__)

FEEDBACK_ENGINE = 'feedback-v4'
SUGGESTION_ENGINE = 'suggest-v4'


# ─────────────────────────────────────────────
# 1. FORECAST  (unchanged)
# ─────────────────────────────────────────────
def run_forecast(instructor, series, quality=None, target_period=None, force=False):

    quality = quality or {}
    key_period = target_period or (series[-1]["period"] if series else None)
    mismatch = bool(target_period) and (not series or series[-1]["period"].pk != target_period.pk)
    fingerprint = hash_of(
        forecasting.forecast_fingerprint(series), quality.get('skipped', []),
        key_period.pk if key_period else None, mismatch,
    )

    existing = ForecastResult.objects.filter(instructor=instructor, based_on_period=key_period).first()
    if existing and not force and existing.input_hash == fingerprint and existing.status != 'error':
        return 'skipped'

    try:
        if mismatch:
            result = forecasting.blocked_result(
                series, quality,
                f"The selected period ({period_label(target_period)}) has fewer than {conf.MIN_RESPONSES} "
                f"responses for this instructor, so it cannot be used. No forecast was made from it.")
        else:
            result = forecasting.make_forecast(series, quality)
    except Exception as exc:
        log.exception("Forecast failed for instructor %s", instructor.pk)
        result = dict(status='error', message=f"The forecast could not be made ({type(exc).__name__}).",
                      history=[], periods_used=len(series), library_version='', data_quality=quality)

    fields = dict(
        status=result['status'],
        message=result.get('message', ''),
        target_label=result.get('target_label', ''),
        target=result.get('target', {}),
        data_quality=result.get('data_quality', {}),
        predicted_overall=result.get('predicted_overall'),
        range_low=result.get('range_low'),
        range_high=result.get('range_high'),
        predicted_categories=result.get('predicted_categories', {}),
        history=result.get('history', []),
        periods_used=result.get('periods_used', 0),
        model_name=result.get('model_name', ''),
        model_version=result.get('model_version', forecasting.MODEL_VERSION),
        backtest=result.get('backtest', []),
        validation_mae=result.get('validation_mae'),
        baseline_mae=result.get('baseline_mae'),
        validation_steps=result.get('validation_steps', 0),
        reliability=result.get('reliability', ''),
        library_version=result.get('library_version', ''),
        input_hash=fingerprint,
        generated_at=timezone.now(),
    )
    with transaction.atomic():
        if key_period is None:
            ForecastResult.objects.filter(instructor=instructor, based_on_period=None).delete()
            ForecastResult.objects.create(instructor=instructor, based_on_period=None, **fields)
        else:
            ForecastResult.objects.update_or_create(
                instructor=instructor, based_on_period=key_period, defaults=fields)
    return 'error' if result['status'] == 'error' else 'created'


# ─────────────────────────────────────────────
# 2. FEEDBACK SUMMARY  (one per instructor per term)
# ─────────────────────────────────────────────
def _comments_of(instructor, period):

    rows = (
        Evaluation.objects.filter(teacher=instructor, period=period)
        .exclude(comment='').values_list('id', 'comment')
    )
    usable, skipped = [], 0
    for eval_id, text in rows:
        cleaned = sentiment.clean_comment(text)
        if cleaned is None:
            skipped += 1
        else:
            usable.append((eval_id, cleaned))
    return usable, skipped


def score_sentence(scores):
    """One plain sentence about the real score of this term (used in the rule-based text)."""
    if not scores or not scores.get('current'):
        return ''
    cur, prev = scores['current'], scores.get('previous')
    text = f"The overall score for this term was {cur['overall']:.2f} out of 5"
    if prev:
        diff = cur['overall'] - prev['overall']
        if abs(diff) < 0.005:
            text += f", the same as the term before ({prev['overall']:.2f})"
        else:
            word = 'up' if diff > 0 else 'down'
            text += f", {word} {abs(diff):.2f} from the term before ({prev['overall']:.2f})"
    return text + "."


def score_lines(scores):
    """Fact lines about the real scores of this term. They are given to the AI and to the checker."""
    if not scores or not scores.get('current'):
        return []
    cur, prev = scores['current'], scores.get('previous')
    lines = [f"Overall score this term: {cur['overall']:.2f} out of 5."]
    if prev:
        diff = cur['overall'] - prev['overall']
        lines.append(f"Overall score in the term before ({prev['label']}): {prev['overall']:.2f}.")
        if abs(diff) < 0.005:
            lines.append("The overall score did not change from the term before.")
        else:
            lines.append(f"The overall score went {'up' if diff > 0 else 'down'} by {abs(diff):.2f} points.")

    rated = []
    for field, label in CATEGORIES:
        value = (cur.get('categories') or {}).get(field)
        if value is None:
            continue
        rated.append((label, value))
        line = f"Category score '{label}': {value:.2f}."
        if prev and (prev.get('categories') or {}).get(field) is not None:
            d = value - prev['categories'][field]
            if abs(d) >= 0.005:
                line += f" {'Up' if d > 0 else 'Down'} {abs(d):.2f} from the term before."
        lines.append(line)
    if rated:
        best = max(rated, key=lambda r: r[1])
        weakest = min(rated, key=lambda r: r[1])
        lines.append(f"Highest rated category: '{best[0]}' ({best[1]:.2f}).")
        if weakest[0] != best[0]:
            lines.append(f"Lowest rated category: '{weakest[0]}' ({weakest[1]:.2f}).")
    return lines


def _score_key(scores):
    """Small value used in the fingerprint, so a changed score regenerates the summary."""
    if not scores or not scores.get('current'):
        return None
    cur, prev = scores['current'], scores.get('previous')
    return [round(cur['overall'], 3), round(prev['overall'], 3) if prev else None]


def run_feedback(instructor, period, n_responses, use_llm=False, force=False, scores=None):

    model_name = conf.sentiment_model_name()
    base = dict(instructor=instructor, period=period)
    values = dict(n_responses=n_responses, generated_at=timezone.now(), sentiment_model=model_name)

    # Rule: fewer than MIN_FEEDBACK_RESPONSES students -> nothing is analysed or shown.
    if n_responses < conf.MIN_FEEDBACK_RESPONSES:
        FeedbackSummary.objects.update_or_create(**base, defaults=dict(
            **values, hidden=True, n_comments=0, n_analyzed=0, n_skipped=0,
            positive=0, neutral=0, negative=0, themes=[], subthemes=[], positive_points=[], negative_points=[],
            summary_text='', summary_source='rule', llm_model='',
            hidden_reason=f"Fewer than {conf.MIN_FEEDBACK_RESPONSES} students evaluated, so comment analysis stays hidden.",
            input_hash='',
        ))
        return 'too_few_students'

    usable, skipped = _comments_of(instructor, period)
    n_comments = len(usable) + skipped
    fingerprint = hash_of([e for e, _ in usable], skipped, model_name, n_responses,
                          use_llm, conf.ollama_model() if use_llm else '', FEEDBACK_ENGINE,
                          _score_key(scores))

    existing = FeedbackSummary.objects.filter(**base).first()
    llm_done = (not use_llm) or (existing is not None and existing.summary_source == 'ollama')
    if existing and existing.input_hash == fingerprint and llm_done and not force:
        return 'skipped'

    if len(usable) < conf.MIN_COMMENTS:
        FeedbackSummary.objects.update_or_create(**base, defaults=dict(
            **values, hidden=True, n_comments=n_comments, n_analyzed=0, n_skipped=skipped,
            positive=0, neutral=0, negative=0, themes=[], subthemes=[], positive_points=[], negative_points=[],
            summary_text='', summary_source='rule', llm_model='',
            hidden_reason=f"Fewer than {conf.MIN_COMMENTS} usable comments, so no summary is shown.",
            input_hash=fingerprint,
        ))
        return 'too_few_comments'

    saved = {s.evaluation_id: s for s in CommentSentiment.objects.filter(
        evaluation_id__in=[e for e, _ in usable], model_name=model_name)}
    todo = [(e, t) for e, t in usable if e not in saved]

    try:
        if todo:
            predictions = sentiment.classify([t for _, t in todo], model_name)
            with transaction.atomic():
                for (eval_id, _), (label, confidence) in zip(todo, predictions):
                    obj, _ = CommentSentiment.objects.update_or_create(
                        evaluation_id=eval_id,
                        defaults=dict(label=label, confidence=confidence, model_name=model_name,
                                      analyzed_at=timezone.now()),
                    )
                    saved[eval_id] = obj
    except sentiment.SentimentUnavailable as exc:
        if existing is not None and not existing.hidden:
            # Gemini failed this time (no key, limit reached, no internet...). Keep the summary
            # that is already shown to the teacher. Its fingerprint stays old, so the next run
            # tries again. We never replace good saved results with an empty "hidden" one.
            log.warning("Comment sentiment unavailable, saved summary kept: %s", exc)
            return 'model_unavailable'
        FeedbackSummary.objects.update_or_create(**base, defaults=dict(
            **values, hidden=True, n_comments=n_comments, n_analyzed=0, n_skipped=skipped,
            positive=0, neutral=0, negative=0, themes=[], subthemes=[], positive_points=[], negative_points=[],
            summary_text='', summary_source='rule', llm_model='',
            hidden_reason=str(exc), input_hash='',
        ))
        return 'model_unavailable'

    labels = [saved[e].label for e, _ in usable]
    pairs = [(t, saved[e].label) for e, t in usable]
    found = themes.find_themes(pairs)
    subs = themes.find_subtopics(pairs)
    counts = {k: labels.count(k) for k in ('positive', 'neutral', 'negative')}

    text, source, llm_model = rule_summary_text(
        len(usable), counts, found, subs, seed=f"{instructor.pk}-{period.pk}",
        score_line=score_sentence(scores)), 'rule', ''
    positive_points, negative_points = rule_points(subs)
    if use_llm:
        facts = summary_facts(period_label(period), n_responses, len(usable), counts, found, subs,
                              extra_lines=score_lines(scores))
        try:
            written = ollama.summarize_comments([t for _, t in usable], facts, labels=labels)
            text, source, llm_model = written['summary'], 'ollama', conf.ollama_model()
            positive_points, negative_points = written['positive_points'], written['negative_points']
        except ollama.OllamaUnavailable as exc:
            log.info("Ollama summary skipped: %s", exc)

    FeedbackSummary.objects.update_or_create(**base, defaults=dict(
        **values, hidden=False, hidden_reason='', n_comments=n_comments, n_analyzed=len(usable),
        n_skipped=skipped, themes=found, subthemes=subs, summary_text=text, summary_source=source,
        positive_points=positive_points, negative_points=negative_points,
        llm_model=llm_model, input_hash=fingerprint, **counts,
    ))
    return 'created'


def rule_points(subs):

    liked = [f"{s['label']} ({s['mentions']} comments)" for s in subs if s['tone'] == 'praise'][:5]
    improve = [f"{s['label']} ({s['mentions']} comments)" for s in subs if s['tone'] == 'problem'][:5]
    return liked, improve


def _pick(seed, key, options):

    return options[int(hash_of(str(seed), key)[:8], 16) % len(options)]


def _join(items):
    items = list(items)
    return items[0] if len(items) == 1 else ', '.join(items[:-1]) + ' and ' + items[-1]


def rule_summary_text(n_analyzed, counts, found, subs=None, seed='', score_line=''):

    pos, neu, neg = counts['positive'], counts['neutral'], counts['negative']
    total = max(1, pos + neu + neg)
    problems = [s for s in (subs or []) if s['tone'] == 'problem']
    praise = [s for s in (subs or []) if s['tone'] == 'praise']

    if pos / total >= 0.6:
        tone = _pick(seed, 'tone-pos', [
            "Overall, the students' comments are mostly positive.",
            "Most students wrote kind and encouraging comments about your class.",
            "The general mood in the comments is favourable."])
    elif neg / total >= 0.5 and neg > pos:
        tone = _pick(seed, 'tone-neg', [
            "Overall, many comments point to things that need work.",
            "Most students wrote about problems they would like you to fix.",
            "The general mood in the comments is critical."])
    else:
        tone = _pick(seed, 'tone-mix', [
            "Overall, the comments are mixed: some praise and some requests for change.",
            "Students shared both good experiences and concerns about the class.",
            "The comments are balanced between what works and what could be better."])

    parts = [tone, f"Of {n_analyzed} usable comments, {pos} were positive, {neu} neutral and {neg} negative."]
    if score_line:
        parts.append(score_line)

    if praise:
        names = _join(f"{s['label'].lower()} ({s['mentions']})" for s in praise[:3])
        parts.append(_pick(seed, 'liked', [f"Students liked: {names}.", f"What students appreciated most: {names}.",
                                           f"Strong points that students named: {names}."]))
    if problems:
        names = _join(f"{s['label'].lower()} ({s['mentions']})" for s in problems[:3])
        parts.append(_pick(seed, 'improve', [f"Students want improved: {names}.",
                                             f"Topics students asked you to work on: {names}.",
                                             f"Concerns that came up more than once: {names}."]))
    if not praise and not problems:
        if found:
            top = _join(f"{t['label'].lower()} ({t['mentions']} comments)" for t in found[:3])
            parts.append(f"Students wrote most about: {top}.")
        else:
            parts.append("No single topic was mentioned often enough to be listed, which also protects privacy.")

    if problems and praise:
        parts.append(_pick(seed, 'close-both', [
            "Keep what students like and start with the first topic they asked you to improve.",
            "Build on your strong points while you work on one requested change at a time."]))
    elif problems:
        parts.append(_pick(seed, 'close-prob', [
            "Choosing one of these topics to improve first is a good next step.",
            "Small, visible changes in these topics will show up in your next evaluation."]))
    elif praise:
        parts.append(_pick(seed, 'close-good', [
            "Keep doing what works and share these practices with colleagues.",
            "These strengths are worth keeping as you plan your next lessons."]))
    else:
        parts.append("Read the comments in the Evaluation Results page for the full picture.")
    return " ".join(parts)


def summary_facts(label, n_responses, n_analyzed, counts, found, subs=None, extra_lines=None):
    lines = [
        f"Period: {label}.",
        f"Students who evaluated: {n_responses}.",
        f"Usable comments: {n_analyzed}.",
        f"Positive comments: {counts['positive']}.",
        f"Neutral comments: {counts['neutral']}.",
        f"Negative comments: {counts['negative']}.",
    ]
    lines.extend(extra_lines or [])
    for t in found[:5]:
        lines.append(f"Category '{t['label']}': {t['mentions']} comments "
                     f"({t['positive']} positive, {t['negative']} negative).")
    for s in (subs or [])[:8]:
        kind = 'students want this improved' if s['tone'] == 'problem' else 'students like this'
        lines.append(f"Topic '{s['label']}' ({kind}): {s['mentions']} comments.")
    lines.append("Task: write a detailed summary of what students said: the general mood, what they liked, "
                 "what they want improved, and how this fits the scores. No names.")
    return "\n".join(lines)


# ─────────────────────────────────────────────
# 3. SUGGESTIONS  (one set per instructor per term)
# ─────────────────────────────────────────────
def run_suggestions(instructor, series, forecast_row, summary, use_llm=False, force=False, index=None):
    """Make the recommendations for ONE term of the series.

    index = position of the term inside `series` (default: the latest term).
    forecast_row should be given only for the latest term (a forecast looks to the NEXT term).
    """
    index = len(series) - 1 if index is None else index
    latest = series[index]
    previous = series[index - 1] if index >= 1 else None

    forecast_dict = None
    if forecast_row is not None and forecast_row.status == 'ok':
        forecast_dict = {'status': 'ok', 'predicted_categories': forecast_row.predicted_categories}
    shown = summary is not None and not summary.hidden
    found = summary.themes if shown else []
    subs = summary.subthemes if shown else []

    rules = build_rule_suggestions(latest, previous, forecast_dict, found, subs,
                                   seed=f"{instructor.pk}-{latest['period'].pk}")
    period = latest["period"]

    with transaction.atomic():
        Suggestion.objects.filter(instructor=instructor, period=period, source='rule').delete()
        Suggestion.objects.bulk_create([
            Suggestion(instructor=instructor, period=period, category=r['category'],
                       category_label=r['category_label'], priority=r['priority'], text=r['text'],
                       source='rule', evidence=r['evidence'])
            for r in rules
        ])

    facts = coaching_facts(latest, previous, rules, forecast_row)
    facts_hash = hash_of(facts, conf.ollama_model(), SUGGESTION_ENGINE)
    already = Suggestion.objects.filter(instructor=instructor, period=period, source='ollama')

    if not use_llm:
        for old in already:
            if old.evidence.get('facts_hash') != facts_hash:
                old.delete()
        return 'rules_only'

    if already.exists() and all(a.evidence.get('facts_hash') == facts_hash for a in already) and not force:
        return 'rules_and_llm'

    keys = [r['category'] for r in rules]
    try:
        written = ollama.recommend(facts, keys)
    except ollama.OllamaUnavailable as exc:
        log.info("Ollama recommendations skipped: %s", exc)
        already.delete()
        return 'rules_only'

    by_key = {r['category']: r for r in rules}
    with transaction.atomic():
        Suggestion.objects.filter(instructor=instructor, period=period, source='ollama').delete()
        for key, text in written['categories'].items():
            r = by_key[key]
            Suggestion.objects.create(
                instructor=instructor, period=period, category=key, category_label=r['category_label'],
                priority=r['priority'], text=text, source='ollama', llm_model=conf.ollama_model(),
                evidence={**r['evidence'], 'facts_hash': facts_hash},
            )
        if written['overall']:
            Suggestion.objects.create(
                instructor=instructor, period=period, category='overall', category_label='Overall',
                priority='low', text=written['overall'], source='ollama', llm_model=conf.ollama_model(),
                evidence={'overall': round(latest['overall'], 2), 'responses': latest['responses'],
                          'period': latest['label'], 'facts_hash': facts_hash},
            )
    return 'rules_and_llm'


def coaching_facts(latest, previous, rules, forecast_row):

    lines = [
        f"Period: {latest['label']}. Responses: {latest['responses']}.",
        f"Overall score: {latest['overall']:.2f} out of 5.",
    ]
    if previous:
        lines.append(f"Overall score in the period before: {previous['overall']:.2f}.")
    for r in rules:
        e = r['evidence']
        line = f"[{r['category']}] {r['category_label']}: score {e['score']}, priority {r['priority']}."
        if e.get('change') is not None:
            line += f" Change since the last period: {e['change']}."
        for a in e.get('actions', []):
            if a['mentions']:
                line += f" Students want improved: {a['topic']} ({a['mentions']} comments)."
        for p in e.get('praise', []):
            line += f" Students like: {p['topic']} ({p['mentions']} comments)."
        lines.append(line)
    if forecast_row is not None and forecast_row.status == 'ok':
        lines.append(f"Forecast for next period: about {forecast_row.predicted_overall:.2f} "
                     f"(typical error {forecast_row.validation_mae}). This is a prediction, not a fact.")
    lines.append("Task: for each key, write short advice that matches ONLY that category's facts.")
    return "\n".join(lines)


# ─────────────────────────────────────────────
# 4. RUN FOR ONE / ALL INSTRUCTORS
# ─────────────────────────────────────────────
def _forecast_for(instructor, series):

    if not series:
        return None
    return ForecastResult.objects.filter(instructor=instructor, based_on_period=series[-1]['period']).first()


def run_for_instructor(instructor, use_sentiment=True, use_llm=False, force=False, periods=None,
                       target_period=None, run=None):

    report = {'instructor': str(instructor), 'forecast': None, 'feedback': {}, 'suggestions': None,
              'suggestions_by_period': {}}
    periods = finished_periods() if periods is None else periods
    series, quality = analyse_history(instructor, periods)

    report['forecast'] = run_forecast(instructor, series, quality=quality,
                                      target_period=target_period, force=force)
    on_target = bool(series) and (target_period is None or series[-1]['period'].pk == target_period.pk)
    index_of = {s['period'].pk: i for i, s in enumerate(series)}

    # Feedback summary: one per term. A term with fewer than MIN_RESPONSES stays hidden.
    summaries = {}
    if use_sentiment:
        every = dict(
            Evaluation.objects.filter(teacher=instructor, period__in=periods)
            .values_list('period_id').annotate(c=Count('id'))
        )
        for period in periods:
            n = every.get(period.pk, 0)
            if n == 0:
                continue
            i = index_of.get(period.pk)
            scores = None
            if i is not None:
                scores = {'current': series[i], 'previous': series[i - 1] if i >= 1 else None}
            report['feedback'][period.pk] = run_feedback(
                instructor, period, n, use_llm=use_llm, force=force, scores=scores)
    # Always read the saved summaries (even when sentiment is not re-run), so recommendations
    # and alerts still use the comment results that were saved earlier.
    if series:
        rows = FeedbackSummary.objects.filter(
            instructor=instructor, period__in=[s['period'] for s in series])
        summaries = {row.period_id: row for row in rows}

    # Recommendations: one set per term that is in the series (3+ responses).
    forecast_row = None
    if series and on_target:
        forecast_row = ForecastResult.objects.filter(
            instructor=instructor, based_on_period=series[-1]['period']).first()
    for i, entry in enumerate(series):
        is_latest = i == len(series) - 1
        pk = entry['period'].pk
        try:
            report['suggestions_by_period'][pk] = run_suggestions(
                instructor, series, forecast_row if is_latest else None, summaries.get(pk),
                use_llm=use_llm, force=force, index=i)
        except Exception:
            log.exception("Suggestions failed for instructor %s, period %s", instructor.pk, pk)
            report['suggestions_by_period'][pk] = 'error'
    report['suggestions'] = (
        report['suggestions_by_period'].get(series[-1]['period'].pk) if series else 'no_data')

    summary = summaries.get(series[-1]['period'].pk) if series else None
    report['alerts'] = alerts.sync(instructor, series, _forecast_for(instructor, series), summary, run=run)
    report['notices'] = notices.sync(instructor, series)
    report['llm'] = {'summary': bool(summary is not None and summary.summary_source == 'ollama'),
                     'suggestions': report['suggestions'] == 'rules_and_llm'}
    return report


def run_for_all(**kwargs):
    from users.models import User
    periods = finished_periods()
    reports = []
    for teacher in User.objects.filter(role='instructor', is_active=True).order_by('id'):
        try:
            reports.append(run_for_instructor(teacher, periods=periods, **kwargs))
        except Exception:
            log.exception("AI run failed for instructor %s", teacher.pk)
            reports.append({'instructor': str(teacher), 'error': True})
    return reports