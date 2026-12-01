# ai_insights/services/reports.py
import io
import re
from xml.sax.saxutils import escape

from django.utils import timezone

from evaluation.models import Evaluation

from .. import selectors
from ..models import Alert, FeedbackSummary, ForecastResult
from .data import CATEGORIES, analyse_history, period_label, sort_key


class ReportLibraryMissing(Exception):
    """reportlab or openpyxl is not installed."""


def _stamp():
    release = selectors.latest_release()
    now = timezone.localtime().strftime('%b %d, %Y %H:%M')
    if release is None:
        return f"Made {now}. No official AI analysis has been generated yet."
    return (f"Made {now}. AI analysis: version {release.version} of {period_label(release.period)}, "
            f"finished {timezone.localtime(release.finished_at).strftime('%b %d, %Y %H:%M')}.")


def _num(v, digits=2):
    return '' if v is None else f"{v:.{digits}f}"


# ─────────────────────────────────────────────
# Builders
# ─────────────────────────────────────────────
INDICATOR_TEXT = {'improving': 'Improving', 'declining': 'Declining', 'stable': 'Stable', None: 'No earlier period to compare'}


def instructor_report(teacher, cutoff=None, admin=True, period=None):
   
    name = f"{teacher.last_name}, {teacher.first_name}"
    series_all, quality = analyse_history(teacher)
    from .data import finished_periods, period_snapshot, sort_key

    rated = [p for p in finished_periods() if Evaluation.objects.filter(teacher=teacher, period=p).exists()]
    if period is None and rated:
        period = rated[-1]
    snap = period_snapshot(teacher, period) if period else None
    series = [x for x in series_all if period is None or sort_key(x['period']) <= sort_key(period)]
    is_latest = bool(rated) and period is not None and rated[-1].pk == period.pk
    sections = []

    if snap and snap['has_data']:
        prev = snap['previous']
        change = snap['change']
        text = (f"{snap['label']}: {snap['responses']} of {snap['expected']} students answered"
                if snap['expected'] else f"{snap['label']}: {snap['responses']} students answered")
        text += f", and the overall score is {snap['overall']:.2f} out of 5."
        if prev:
            text += (f" Compared with {prev['label']} ({prev['overall']:.2f}) the change is {change:+.2f} "
                     f"({INDICATOR_TEXT[snap['indicator']].lower()}).")
        if snap['low_sample']:
            text += " Fewer than 3 students answered, so read the numbers with care."
        attention = ', '.join(f"{r['label']} ({r['score']:.2f})" for r in snap['attention']) or 'None'
        findings = [f"Strongest area: {snap['strongest']['label']} ({snap['strongest']['score']:.2f}).",
                    f"Weakest area: {snap['weakest']['label']} ({snap['weakest']['score']:.2f})."]
        if snap['attention']:
            findings.append(f"Needs attention (below the good level): {attention}.")
        else:
            findings.append("No category needs special attention in this period.")
        kpis = [['Overall score', f"{snap['overall']:.2f} / 5"], ['Responses', str(snap['responses'])],
                ['Change', f"{change:+.2f}" if change is not None else 'n/a'],
                ['Trend', INDICATOR_TEXT[snap['indicator']] if snap['indicator'] else 'n/a']]
        if snap['expected']:
            kpis.insert(2, ['Response rate', f"{snap['percent']}%"])
        sections.append({
            'heading': 'Summary', 'text': text, 'kpis': kpis, 'bullets': findings, 'headers': ['Item', 'Result'],
            'rows': [['Period', snap['label']],
                     ['Students who answered', f"{snap['responses']} of {snap['expected']} ({snap['percent']}%)"
                      if snap['expected'] else str(snap['responses'])],
                     ['Overall score', _num(snap['overall'])],
                     ['Previous period', f"{prev['label']}: {_num(prev['overall'])}" if prev else 'None'],
                     ['Change', f"{change:+.2f}" if change is not None else ''],
                     ['Indicator', INDICATOR_TEXT[snap['indicator']]],
                     ['Strongest area', f"{snap['strongest']['label']} ({_num(snap['strongest']['score'])})"],
                     ['Weakest area', f"{snap['weakest']['label']} ({_num(snap['weakest']['score'])})"],
                     ['Needs attention', attention]],
        })
        bar = {'type': 'bar', 'title': 'Score in each category (out of 5)',
               'labels': [r['label'] for r in snap['categories']], 'values': [r['score'] for r in snap['categories']],
               'colors': [{'high': '#2f7d4f', 'mid': '#1f3b8a', 'low': '#b4532a'}[r['level']] for r in snap['categories']]}
        sections.append({
            'heading': 'Category scores', 'text': '', 'charts': [bar],
            'headers': ['Category', 'Score', 'Previous period', 'Change', 'Level'],
            'rows': [[r['label'], _num(r['score']), _num(r['previous']) if r['previous'] is not None else '',
                      f"{r['diff']:+.2f}" if r['diff'] is not None else '',
                      {'high': 'Excellent', 'mid': 'Good', 'low': 'Needs improvement'}[r['level']]]
                     for r in snap['categories']],
        })
    else:
        sections.append({'heading': 'Summary', 'headers': [], 'rows': [],
                         'text': 'No finished evaluation period with answers was found, so there is nothing to report yet.'})

    forecast = selectors._forecast_block(teacher, cutoff)
    chart_labels = [selectors._short_label(x['label']) for x in series]
    chart_series = [{'name': 'Real score', 'values': [x['overall'] for x in series], 'dashed': False}]
    if is_latest and forecast.get('state') == 'ok' and series:
        row = forecast['row']
        chart_labels.append(selectors._short_label(row.target_label or 'Next period'))
        chart_series[0]['values'].append(None)
        chart_series.append({'name': 'AI forecast', 'dashed': True,
                             'values': [None] * (len(series) - 1) + [series[-1]['overall'], row.predicted_overall]})
    history = {'type': 'line', 'title': 'Real score over time', 'labels': chart_labels, 'series': chart_series}
    sections.append({
        'heading': 'Real scores by period',
        'text': '' if series else 'No finished evaluation has enough responses yet.',
        'charts': [history] if series else [],
        'headers': ['Period', 'Responses', 'Overall'] + [label for _, label in CATEGORIES],
        'rows': [[x['label'], x['responses'], _num(x['overall'])] + [_num(x['categories'][f]) for f, _ in CATEGORIES]
                 for x in reversed(series)],
    })

    if is_latest and forecast.get('state') == 'ok':
        row = forecast['row']
        sections.append({
            'heading': 'AI forecast (a prediction, not a fact)',
            'text': f"The forecast learned from {row.periods_used} finished periods. "
                    f"{'It beat' if forecast.get('beats_baseline') else 'It did not beat'} the simple guess "
                    f"\"same as last period\" in past tests.",
            'headers': ['Next period', 'Predicted', 'Range', 'Last real score', 'Change', 'Reliability'],
            'rows': [[row.target_label or 'Next period', _num(row.predicted_overall),
                      f"{_num(row.range_low)} to {_num(row.range_high)}", _num(forecast['last_actual']),
                      _num(forecast['change']), row.reliability or '']],
        })
    else:
        if not is_latest and period is not None:
            message = 'A forecast is shown only in the report of your newest finished period.'
        else:
            message = forecast.get('message') or (
                f"No forecast yet. It needs at least 4 finished periods with enough responses "
                f"(you have {quality['periods_used']}).")
        sections.append({'heading': 'AI forecast', 'text': message, 'headers': [], 'rows': []})

    feedback = selectors._feedback_block(teacher, period, cutoff) if period else {'state': 'no_period'}
    if feedback.get('state') == 'ok':
        row = feedback['row']
        source = f"AI summary ({row.llm_model})" if feedback['ai'] else 'Rule-based summary'
        total = row.positive + row.neutral + row.negative
        sections.append({
            'heading': f'Student feedback summary · {period_label(period)}',
            'text': f"{source}: {row.summary_text}",
            'headers': ['Sentiment', 'Comments', 'Share'],
            'rows': [[b['label'], b['count'], f"{b['percent']}%"] for b in feedback['bars']] +
                    [['Total analysed', total, '']],
        })
        points = ([['Liked', p] for p in feedback['positive_points']] +
                  [['To improve', p] for p in feedback['negative_points']])
        if points:
            sections.append({'heading': 'What students liked and want improved', 'text': '',
                             'headers': ['Type', 'Point'], 'rows': points})
        topics = ([['To improve', t['label'], t['mentions']] for t in feedback['problems']] +
                  [['Liked', t['label'], t['mentions']] for t in feedback['praise']])
        if topics:
            sections.append({'heading': 'Topics students mention', 'text': '',
                             'headers': ['Type', 'Topic', 'Comments'], 'rows': topics})
    else:
        sections.append({'heading': 'Student feedback summary', 'headers': [], 'rows': [],
                         'text': 'No comment summary is available (not generated yet, or too few comments to protect privacy).'})

    # sentiment chart for the selected period
    if feedback.get('state') == 'ok' and feedback.get('bars'):
        for s in sections:
            if s['heading'].startswith('Student feedback summary'):
                s['charts'] = [{'type': 'bar', 'title': 'Comments by sentiment', 'format': '%.0f', 'max': None,
                                'labels': [b['label'] for b in feedback['bars']], 'values': [b['count'] for b in feedback['bars']],
                                'colors': ['#2f7d4f', '#9aa3b5', '#b4532a'][:len(feedback['bars'])]}]

    suggestions = selectors._suggestion_block(teacher, period, cutoff) if period else {'state': 'no_period'}
    if suggestions.get('state') == 'ok':
        sections.append({
            'heading': 'Recommendations', 'text': '',
            'headers': ['Category', 'Priority', 'Score', 'Written by', 'Recommendation'],
            'rows': [[i['label'], i['priority_text'], _num(i['score']), 'AI' if i['ai'] else 'Rules', i['text']]
                     for i in suggestions['items']],
        })
    else:
        sections.append({'heading': 'Recommendations', 'headers': [], 'rows': [],
                         'text': 'No recommendations were saved for this period.'})

    # every finished term up to the chosen period: scores, feedback summary and recommendations
    try:
        terms = [t for t in selectors._terms_block(teacher, cutoff)
                 if period is None or sort_key(t['period']) <= sort_key(period)]
    except Exception:
        terms = []
    if len(terms) > 1:
        term_rows = []
        for t in terms:
            fb = t['feedback']
            summary = fb['row'].summary_text if fb.get('state') == 'ok' else 'No summary for this term.'
            sg = t['suggestions']
            advice = ' | '.join(i['text'] for i in sg['items'][:3]) if sg.get('state') == 'ok' else 'No recommendations saved.'
            term_rows.append([t['label'], t['responses'], _num(t['overall']),
                              f"{t['change']:+.2f}" if t['change'] is not None else '', summary, advice])
        sections.append({'heading': 'Term-by-term analysis',
                         'text': 'Scores, student feedback summary and recommendations for each finished term (newest first).',
                         'headers': ['Term', 'Responses', 'Overall', 'Change', 'Student feedback summary', 'Top recommendations'],
                         'rows': term_rows})

    if admin:
        alerts = Alert.objects.filter(instructor=teacher).select_related('period').order_by('status', 'severity')
        sections.append({
            'heading': 'Alerts', 'text': '' if alerts else 'No alert.',
            'headers': ['Period', 'Alert', 'Severity', 'Status', 'Details'] if alerts else [],
            'rows': [[period_label(a.period), a.get_kind_display(), a.get_severity_display(),
                      a.get_status_display(), a.message] for a in alerts],
        })

    notes = [f"Scores are the average of five categories from student ratings (1 to 5).",
             "Student names and single comments are never included. Comments are summarised only when "
             "enough students answered.",
             "The forecast is a prediction made from past scores. It is not a real score."]
    if quality['skipped']:
        notes.append("Left out of the forecast (too few responses): " +
                     '; '.join(f"{x['label']} ({x['responses']})" for x in quality['skipped']) + '.')
    sections.append({'heading': 'Data notes', 'text': '', 'headers': ['Note'], 'rows': [[n] for n in notes]})

    department = teacher.department.name if teacher.department_id else 'No department'
    return {'title': f"Evaluation report · {name}", 'subtitle': f"{department}. {_stamp()}",
            'landscape': True, 'sections': sections,
            'signatures': ['Prepared by', 'Noted by (Department Head)'] if admin else [],
            'meta': [['Instructor', name], ['Department', department],
                     ['Period', period_label(period) if period else 'None'],
                     ['Report generated', timezone.localtime().strftime('%b %d, %Y %H:%M')]]}


LEVELS = {'school': 'School report', 'department': 'Department report', 'instructor': 'Instructor report'}
TREND_WORD = {'improving': 'Improving', 'declining': 'Declining', 'stable': 'Stable'}


def _line_spec(chart, title):
   
    if not chart:
        return None
    dashed = {l['name']: l['dashed'] for l in chart['lines']}
    return {'type': 'line', 'title': title, 'labels': chart['labels'],
            'series': [{'name': r['name'], 'values': r['values'], 'dashed': dashed.get(r['name'], False)}
                       for r in chart['table']]}


def analytics_report(filters, level='school'):
   
    from dataclasses import replace

    from ..models import SchoolInsight

    if level not in LEVELS:
        level = 'school'
    f = filters
    if level == 'school':
        f = replace(f, department=None, instructor=None)
    elif level == 'department':
        f = replace(f, instructor=None)
    period = selectors.scope_period(f)
    scope = {'school': 'Whole school', 'department': f.department.name if f.department else 'All departments',
             'instructor': f"{f.instructor.last_name}, {f.instructor.first_name}" if f.instructor else ''}[level]
    title = f"AI evaluation report · {scope}"
    if period is None:
        return {'title': title, 'subtitle': _stamp(), 'landscape': True,
                'meta': [['Report level', LEVELS[level]], ['Report generated', timezone.localtime().strftime('%b %d, %Y %H:%M')]],
                'sections': [{'heading': 'Executive Summary', 'headers': [], 'rows': [],
                              'text': 'There is no finished evaluation period with answers for these filters, so there is nothing to report.'}]}

    fp = replace(f, period=period)
    trends = selectors.trends_page(fp)
    feedback = selectors.feedback_page(fp)
    alerts_data = selectors.alerts_page(fp)
    recs = selectors.recommendations_page(fp)
    rows = trends['all_rows']
    stats = trends['stats']
    state = selectors.analysis_state(period)
    insight = SchoolInsight.objects.filter(period=period).first() if level == 'school' else None
    min_p, min_r = trends['min_periods'], trends['min_responses']
    # No period chosen = the admin picked "All periods": show every finished period in the chosen year/semester.
    all_mode = filters.period is None
    scope_periods = []
    if all_mode:
        from .data import finished_periods
        scope_periods = [x for x in finished_periods()
                         if (not f.school_year or x.school_year == f.school_year)
                         and (not f.semester or x.semester == f.semester)]

    meta = [
        ['Report level', LEVELS[level]], ['Scope', scope],
        ['Academic year', period.school_year], ['Semester', period.get_semester_display()],
        ['Evaluation period', (f"All periods ({len(scope_periods)}): {period_label(scope_periods[0])} to {period_label(scope_periods[-1])}"
                               if all_mode and scope_periods else period.get_term_display())],
        ['Selected filters', _filter_text(filters)],
        ['Evaluations received (this period)', stats['shown_evaluations']],
        ['Report generated', timezone.localtime().strftime('%b %d, %Y %H:%M')],
        ['AI analysis status', state['text'] + (f" ({timezone.localtime(state['at']).strftime('%b %d, %Y %H:%M')})" if state.get('at') else '')],
    ]
    sections = []

    forecasts_ok = stats['with_forecast']
    lines = [
        f"In {trends['shown_label']}, {stats['shown_evaluations']} evaluations were received for {len(rows)} instructor(s) with enough answers.",
        (f"The average real score is {stats['latest']:.2f} out of 5"
         + (f", {stats['change']:+.2f} compared with the period before." if stats['change'] is not None else ".")
         if stats['latest'] is not None else "No average score is available."),
        (f"{forecasts_ok} instructor(s) have an AI forecast for the next period (a prediction, not a fact)."
         if forecasts_ok else f"No AI forecast is available. A forecast needs at least {min_p} finished periods with {min_r} or more evaluations each."),
        f"{alerts_data['counts']['new']} new and {alerts_data['counts']['reviewed']} reviewed performance alert(s).",
    ]
    comment_total = feedback['stats']['comments']
    pos_total = sum(v['row'].positive for v in feedback['all_items'])
    neg_total = sum(v['row'].negative for v in feedback['all_items'])
    neu_total = sum(v['row'].neutral for v in feedback['all_items'])
    best = max(rows, key=lambda r: r['overall']) if rows else None
    lowest = min(rows, key=lambda r: r['overall']) if rows else None
    kpis = [['Average score', f"{stats['latest']:.2f} / 5" if stats['latest'] is not None else 'n/a'],
            ['Change', f"{stats['change']:+.2f}" if stats['change'] is not None else 'n/a'],
            ['Evaluations', str(stats['shown_evaluations'])], ['Instructors', str(len(rows))],
            ['With AI forecast', str(forecasts_ok)],
            ['Improved / declined', f"{stats['improved']} / {stats['declined']}"]]
    findings = []
    if best:
        findings.append(f"Highest real average: {best['name']} ({best['overall']:.2f}).")
    if lowest and lowest is not best:
        findings.append(f"Lowest real average: {lowest['name']} ({lowest['overall']:.2f}).")
    if comment_total:
        findings.append(f"Student comments analysed: {comment_total} "
                        f"({pos_total} positive, {neu_total} neutral, {neg_total} negative).")
    findings.append(f"Performance alerts: {alerts_data['counts']['new']} new, {alerts_data['counts']['reviewed']} reviewed.")
    findings.append("Forecasts are predictions made from past scores. They are shown apart from real scores.")
    sections.append({'heading': 'Executive Summary', 'text': ' '.join(lines), 'kpis': kpis, 'bullets': findings,
                     'headers': ['Item', 'Value'], 'rows': [
        ['Evaluations in all periods shown', stats['total_evaluations']],
    ] + ([['AI summary (' + ('Ollama' if insight.summary_source == 'ollama' else 'rules') + ')', insight.summary_text]] if insight else [])})

    if all_mode and scope_periods:
        def _count(x):
            qs = Evaluation.objects.filter(period=x)
            if level == 'instructor' and f.instructor:
                qs = qs.filter(teacher=f.instructor)
            elif level != 'school' and f.department:
                qs = qs.filter(teacher__department=f.department)
            return qs.count()
        counts = [(period_label(x), _count(x)) for x in scope_periods]
        sections.append({
            'heading': 'Results of All Evaluation Periods',
            'text': (f"This report covers all {len(scope_periods)} finished evaluation period(s) in the chosen school year and semester. "
                     f"The year-by-year numbers are in this section and in section 3. Sections about instructors, feedback, "
                     f"alerts and recommendations describe the latest period ({period_label(period)}), because only that one is current."),
            'headers': ['Period', 'Evaluations received'], 'rows': [[lab, n] for lab, n in counts],
            'charts': [{'type': 'bar', 'title': 'Evaluations received in each period', 'format': '%.0f', 'max': None,
                        'labels': [lab[:22] for lab, _ in counts], 'values': [n for _, n in counts]}] if len(counts) >= 2 else []})

    hist = trends['history_chart']
    real_row = next((r for r in hist['table'] if not r['name'].startswith('AI')), None) if hist else None
    perf_rows = []
    if hist and real_row:
        pairs = [(lab, v) for lab, v in zip(hist['labels'], real_row['values']) if v is not None]
        perf_rows = [[lab, _num(v), (f"{v - pairs[i - 1][1]:+.2f}" if i else '')] for i, (lab, v) in enumerate(pairs)]
    sections.append({
        'heading': 'School Performance' if level == 'school' else 'Performance of the scope',
        'text': '' if perf_rows else 'No finished period has enough evaluations.',
        'headers': ['Period', 'Average real score', 'Change from the period before'] if perf_rows else [], 'rows': perf_rows,
        'charts': [c for c in [_line_spec(hist, 'Real score by period (solid) and AI forecast (dashed)')] if c]})

    dept_rows = [[d['label'], d['instructors'], _num(d['value'])] for d in trends['dept_bars']]
    outlook = selectors.department_outlook(upto=period) if level != 'instructor' else None
    forecast_rows = [[b['name'], _num(b['avg_last']), _num(b['avg_pred']), _num(b['change']), f"{b['forecasts']} of {b['teachers']}"]
                     for b in (outlook['bars'] if outlook else [])]
    sections.append({
        'heading': 'Department Performance', 'text': '' if dept_rows else 'No department has an instructor with enough evaluations.',
        'headers': ['Department', 'Instructors', 'Average real score'] if dept_rows else [], 'rows': dept_rows,
        'charts': [{'type': 'bar', 'title': 'Average real score by department', 'labels': [d['label'] for d in trends['dept_bars']],
                    'values': [d['value'] for d in trends['dept_bars']]}] if len(dept_rows) >= 2 else []})
    if level != 'instructor':
        sections.append({
            'heading': 'Department forecast (AI prediction, shown apart from real scores)',
            'text': '' if forecast_rows else f"No department forecast is available. It needs at least {min_p} finished periods per instructor and an analysis run.",
            'headers': ['Department', 'Last real average', 'AI forecast average', 'Change', 'Instructors with a forecast'] if forecast_rows else [],
            'rows': forecast_rows,
            'charts': [c for c in [_line_spec(outlook['line_chart'], 'Department averages by period (dashed = AI forecast)')] if c] if outlook else []})

    ranked = sorted(rows, key=lambda r: -r['overall'])[:15]
    trend_counts = [sum(1 for r in rows if r['trend'] == k) for k in ('improving', 'stable', 'declining')]
    perf_charts = []
    if len(ranked) >= 2:
        perf_charts.append({'type': 'bar', 'title': 'Real average score by instructor (top 15)',
                            'labels': [r['name'] for r in ranked], 'values': [r['overall'] for r in ranked]})
    if ranked:
        perf_charts.append({'type': 'bar', 'title': 'Instructors by trend', 'format': '%.0f', 'max': None,
                            'labels': ['Improving', 'Stable', 'Declining'], 'values': trend_counts,
                            'colors': ['#2f7d4f', '#9aa3b5', '#b4532a']})
    sections.append({
        'heading': 'Instructor Performance', 'charts': perf_charts,
        'text': '' if rows else 'No instructor has enough evaluations in this period.',
        'headers': ['Instructor', 'Department', 'Evaluations', 'Real average', 'Change', 'Trend'] if rows else [],
        'rows': [[r['name'], r['department'], r['responses'], _num(r['overall']), _num(r['change']),
                  TREND_WORD.get(r['trend'], 'First period')] for r in rows]})

    cat_labels = trends['category_labels']
    cat_rows = [[r['name']] + [_num(c['score']) for c in r['categories']] for r in rows]
    if rows:
        avg = [sum(r['categories'][i]['score'] for r in rows) / len(rows) for i in range(len(cat_labels))]
        cat_rows.append(['Average of the instructors above'] + [_num(v) for v in avg])
    radar = trends['radar']
    sections.append({
        'heading': 'Evaluation Category Scores', 'text': '' if rows else 'No category scores yet.',
        'headers': ['Instructor'] + cat_labels if rows else [], 'rows': cat_rows,
        'charts': [{'type': 'radar', 'title': 'Average score in the five categories', 'axes': radar['axes'],
                    'series': [{'name': r['name'], 'values': r['values']} for r in radar['table']]}] if radar else []})

    cat_chart = trends['cat_chart']
    hist_rows = []
    if cat_chart:
        for i, lab in enumerate(cat_chart['labels']):
            hist_rows.append([lab] + [_num(r['values'][i]) for r in cat_chart['table']])
    sections.append({
        'heading': 'Historical Trends', 'text': '' if hist_rows else 'Not enough finished periods.',
        'headers': ['Period'] + [r['name'] for r in cat_chart['table']] if hist_rows else [], 'rows': hist_rows,
        'charts': [c for c in [_line_spec(cat_chart, 'Real average score of each category by period')] if c]})

    fc_rows = []
    for r in rows:
        fc = r['forecast']
        if fc and fc['state'] == 'ok':
            fc_rows.append([r['name'], _num(fc['last_actual']), _num(fc['predicted']), f"{_num(fc['low'])} to {_num(fc['high'])}",
                            _num(fc['change']), fc.get('target_label', ''), fc.get('reliability') or ''])
        else:
            why = (fc or {}).get('message') or r['forecast_text']
            fc_rows.append([r['name'], '', '', '', '', '', why])
    sections.append({
        'heading': 'AI Forecasting Results (a prediction, not a fact)',
        'text': ("Actual (real) scores and AI forecasts are in separate columns. Where there is no forecast, the last column says why."
                 if fc_rows else 'No instructor to forecast.'),
        'headers': ['Instructor', 'Last real score', 'AI forecast', 'Typical range', 'Change', 'Forecast for', 'Reliability / reason'] if fc_rows else [],
        'rows': fc_rows})

    items = feedback['all_items']
    senti_chart = [{'type': 'bar', 'title': 'All analysed comments by sentiment', 'format': '%.0f', 'max': None,
                    'labels': ['Positive', 'Neutral', 'Negative'], 'values': [pos_total, neu_total, neg_total],
                    'colors': ['#2f7d4f', '#9aa3b5', '#b4532a']}] if (pos_total + neu_total + neg_total) else []
    sections.append({
        'heading': 'AI Student Feedback Summaries', 'charts': senti_chart,
        'text': (f"{feedback['stats']['written']} student comments were written; {feedback['stats']['comments']} were analysed. "
                 "Only summaries are shown. Single comments and student names are never included."
                 if items or feedback['stats']['written'] else
                 'No comment summary is available (not generated yet, or too few comments to protect students).'),
        'headers': ['Instructor', 'Comments analysed', 'Positive', 'Neutral', 'Negative', 'Written by', 'Summary'] if items else [],
        'rows': [[v['name'], v['row'].n_analyzed, v['row'].positive, v['row'].neutral, v['row'].negative,
                  'AI (Ollama)' if v['ai'] else 'Rules', v['row'].summary_text] for v in items]})

    strengths = [['School', x['text'], 'AI' if x['source'] == 'ollama' else 'Rules'] for x in (insight.strengths if insight else [])]
    weaknesses = [['School', x['text'], 'AI' if x['source'] == 'ollama' else 'Rules'] for x in (insight.weaknesses if insight else [])]
    for r in rows:
        if r['strongest']:
            strengths.append([r['name'], f"Highest category: {r['strongest']}", 'Real scores'])
        if r['weakest']:
            weaknesses.append([r['name'], f"Lowest category: {r['weakest']}", 'Real scores'])
    for v in items:
        for t in v['praise']:
            strengths.append([v['name'], f"Students like: {t['label']} ({t['mentions']} comments)", 'Comment themes'])
        for t in v['problems']:
            weaknesses.append([v['name'], f"Students want improved: {t['label']} ({t['mentions']} comments)", 'Comment themes'])
    sections.append({'heading': 'Strengths', 'text': '' if strengths else 'No clear strength found.',
                     'headers': ['Who', 'Strength', 'Based on'] if strengths else [], 'rows': strengths})
    sections.append({'heading': 'Weaknesses', 'text': '' if weaknesses else 'No clear weakness found.',
                     'headers': ['Who', 'Weakness', 'Based on'] if weaknesses else [], 'rows': weaknesses})

    alert_list = alerts_data['all_alerts']
    sev = {}
    for a in alert_list:
        sev[a.get_severity_display()] = sev.get(a.get_severity_display(), 0) + 1
    sections.append({
        'heading': 'Performance Alerts', 'text': '' if alert_list else 'No performance alert for these filters.',
        'charts': [{'type': 'bar', 'title': 'Alerts by severity', 'format': '%.0f', 'max': None,
                    'labels': list(sev), 'values': list(sev.values())}] if sev else [],
        'headers': ['Instructor', 'Department', 'Period', 'Alert', 'Severity', 'Status', 'Reason'] if alert_list else [],
        'rows': [[a.name, a.department, a.period_text, a.get_kind_display(), a.get_severity_display(),
                  a.get_status_display(), a.message] for a in alert_list]})

    rec_rows = [['School', x.get('label', ''), x['text'], 'AI' if x['source'] == 'ollama' else 'Rules']
                for x in (insight.suggestions if insight else [])]
    rec_rows += [[c['name'], c['label'], c['text'], 'AI' if c['ai'] else 'Rules']
                 for c in recs['all_cards'] if c['priority'] in ('high', 'medium')]
    sections.append({
        'heading': 'AI-Generated Recommendations', 'text': 'Advice written from real scores and comment themes. It is guidance, not a fact.' if rec_rows else 'No recommendation yet. Generate the AI analysis first.',
        'headers': ['For', 'Area', 'Recommendation', 'Written by'] if rec_rows else [], 'rows': rec_rows})


    no_fc = [r for r in rows if not (r['forecast'] and r['forecast']['state'] == 'ok')]
    limits = [
        ['Scores', f"Only instructors with at least {min_r} evaluations in the period are scored. {trends['skipped']} instructor(s) were left out for this reason."],
        ['Forecasts', f"A forecast needs at least {min_p} finished periods with {min_r}+ evaluations each. {len(no_fc)} of {len(rows)} instructor(s) have no usable forecast."
                      " A forecast is a prediction, not a fact, and is shown apart from real scores."],
        ['Student comments', f"{feedback['stats']['hidden']} instructor(s) have comment summaries hidden to protect students (too few students or comments)."
                             " Only summaries are used; single comments are never included."],
        ['AI analysis', 'Not generated yet for this period.' if state['key'] == 'not_generated' else
                        ('The last analysis failed.' if state['key'] == 'failed' else
                         ('New evaluations came in after the last analysis.' if state.get('stale') else 'Up to date.'))],
        ['AI text', 'Summaries and suggestions are written by a local AI (Ollama) or by plain rules, from the scores and comment themes above. Each item is labelled.'],
    ]
    sections.append({'heading': 'Data Limitations', 'text': '', 'headers': ['Topic', 'Note'], 'rows': limits})

    return {'title': title, 'subtitle': _stamp(), 'landscape': True, 'meta': meta, 'sections': sections,
            'signatures': ['Prepared by', 'Reviewed by', 'Approved by']}


def _filter_text(f):
    parts = [f"School year: {f.school_year or 'All'}", f"Semester: {f.semester or 'All'}",
             f"Period: {f.period.get_term_display() if f.period else 'Latest in scope'}",
             f"Department: {f.department.name if f.department else 'All'}",
             f"Instructor: {(f.instructor.last_name + ', ' + f.instructor.first_name) if f.instructor else 'All'}"]
    return ' · '.join(parts)


def file_name(report, fmt):
    base = re.sub(r'[^A-Za-z0-9]+', '-', report['title']).strip('-').lower()[:60] or 'report'
    return f"{base}-{timezone.localdate().isoformat()}.{fmt}"


# ─────────────────────────────────────────────
# Branding (ACLC)
# ─────────────────────────────────────────────
ORG_NAME = 'ACLC'
SYSTEM_NAME = 'AI-Driven Teacher Evaluation System'
LOGO_STATIC = 'ai_insights/img/aclc_logo.png'     # ai_insights/static/ai_insights/img/aclc_logo.png
NAVY = '#1f3b8a'
GOLD = '#c9a227'
CONFIDENTIAL = 'Confidential: for authorized school use only. Student names and single comments are never included.'


def logo_path():
    """Full path of the ACLC logo file, or None (then the report is made without a logo).

    Put the logo at  ai_insights/static/ai_insights/img/aclc_logo.png
    or set REPORT_LOGO_PATH = "/full/path/to/logo.png" in settings.py.
    """
    import os

    from django.conf import settings
    custom = getattr(settings, 'REPORT_LOGO_PATH', '')
    if custom and os.path.exists(custom):
        return custom
    try:
        from django.contrib.staticfiles import finders
        found = finders.find(LOGO_STATIC)
        if isinstance(found, (list, tuple)):
            found = found[0] if found else None
        if found and os.path.exists(found):
            return found
    except Exception:
        pass
    return None


def _logo_size(path, height):
    """(width, height) of the logo scaled to the wanted height, or None if it cannot be read."""
    try:
        from reportlab.lib.utils import ImageReader
        iw, ih = ImageReader(path).getSize()
        return height * iw / ih, height
    except Exception:
        return None


# ─────────────────────────────────────────────
# Excel
# ─────────────────────────────────────────────
def to_xlsx(report):
    try:
        from openpyxl import Workbook
        from openpyxl.chart import BarChart, LineChart, RadarChart, Reference
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter
    except ImportError as exc:
        raise ReportLibraryMissing("Excel export needs the openpyxl package. Run: pip install openpyxl") from exc

    navy = NAVY.lstrip('#').upper()
    thin = Side(style='thin', color='C9D0E6')
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    head_fill = PatternFill('solid', fgColor=navy)
    band_fill = PatternFill('solid', fgColor='F3F5FB')

    def put(ws, row, col, value, **style):
        cell = ws.cell(row=row, column=col, value=value)
        if isinstance(value, str):
            cell.data_type = 's'
        for k, v in style.items():
            setattr(cell, k, v)
        return cell

    def paragraph(ws, row, text, span, width_chars):
        """A wrapped text line merged across `span` columns, tall enough to show all the text."""
        put(ws, row, 1, text, alignment=Alignment(wrap_text=True, vertical='top'))
        if span > 1:
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=span)
        lines = max(1, -(-len(text) // max(30, width_chars)))
        ws.row_dimensions[row].height = min(400, 15 * lines)

    wb = Workbook()
    cover = wb.active
    cover.title = 'Report'
    cover.sheet_view.showGridLines = False
    cover.column_dimensions['A'].width = 38
    cover.column_dimensions['B'].width = 90

    row = 1
    logo = logo_path()
    if logo:
        try:
            from openpyxl.drawing.image import Image as XLImage
            img = XLImage(logo)
            ratio = 70 / float(img.height)
            img.height, img.width = 70, int(img.width * ratio)
            cover.add_image(img, 'A1')
            row = 6
        except Exception:
            row = 1
    put(cover, row, 1, ORG_NAME, font=Font(bold=True, size=11, color=GOLD.lstrip('#')))
    put(cover, row + 1, 1, report['title'], font=Font(bold=True, size=16, color=navy))
    put(cover, row + 2, 1, report['subtitle'], font=Font(italic=True, color='555555'))
    row += 4
    for label, value in report.get('meta', []):
        put(cover, row, 1, label, font=Font(bold=True, color='FFFFFF'), fill=head_fill, border=box,
            alignment=Alignment(vertical='top', wrap_text=True))
        put(cover, row, 2, value if isinstance(value, (int, float)) else str(value), border=box,
            alignment=Alignment(vertical='top', wrap_text=True, horizontal='left'))
        row += 1
    first_kpis = next((s['kpis'] for s in report['sections'] if s.get('kpis')), None)
    if first_kpis:
        row += 1
        put(cover, row, 1, 'Key figures', font=Font(bold=True, size=12, color=navy))
        row += 1
        for label, value in first_kpis:
            put(cover, row, 1, label, border=box, fill=band_fill)
            put(cover, row, 2, str(value), border=box, font=Font(bold=True), alignment=Alignment(horizontal='left'))
            row += 1
    row += 1
    put(cover, row, 1, 'Contents (one sheet per section)', font=Font(bold=True, size=12, color=navy))
    contents_row = row + 1
    row = contents_row
    put(cover, row + len(report['sections']) + 1, 1, CONFIDENTIAL, font=Font(italic=True, size=9, color='777777'))

    used = {'Report'}
    for i, section in enumerate(report['sections'], start=1):
        name = re.sub(r'[\[\]:*?/\\]', ' ', f"{i} {section['heading']}")[:31].strip()
        while name in used:
            name = name[:28] + f"~{i}"
        used.add(name)
        put(cover, contents_row + i - 1, 1, f"{i}. {section['heading']}")
        sheet = wb.create_sheet(name)
        sheet.sheet_view.showGridLines = False
        headers = section['headers']
        ncols = max(len(headers), 6)

        # column widths from the data
        for c in range(1, ncols + 1):
            if headers and c <= len(headers):
                longest = max([len(str(headers[c - 1]))] +
                              [len(str(v[c - 1])) for v in section['rows'] if len(v) >= c])
                sheet.column_dimensions[get_column_letter(c)].width = min(60, max(12, longest + 2))
            else:
                sheet.column_dimensions[get_column_letter(c)].width = 14
        width_chars = int(sum(sheet.column_dimensions[get_column_letter(c)].width for c in range(1, ncols + 1)))

        put(sheet, 1, 1, f"{i}. {section['heading']}", font=Font(bold=True, size=13, color=navy))
        r = 2
        if section.get('text'):
            paragraph(sheet, r, section['text'], ncols, width_chars)
            r += 1
        for label, value in section.get('kpis', []):
            put(sheet, r, 1, label, border=box, fill=band_fill)
            put(sheet, r, 2, str(value), border=box, font=Font(bold=True), alignment=Alignment(horizontal='left'))
            r += 1
        for bullet in section.get('bullets', []):
            paragraph(sheet, r, '•  ' + bullet, ncols, width_chars)
            r += 1
        r += 1
        if headers:
            for c, head in enumerate(headers, start=1):
                put(sheet, r, c, head, font=Font(bold=True, color='FFFFFF'), fill=head_fill, border=box,
                    alignment=Alignment(wrap_text=True, vertical='center'))
            header_row = r
            for r_i, values in enumerate(section['rows'], start=r + 1):
                for c, v in enumerate(values, start=1):
                    put(sheet, r_i, c, v, border=box, fill=band_fill if (r_i - r) % 2 == 0 else PatternFill(),
                        alignment=Alignment(wrap_text=True, vertical='top'))
            r += len(section['rows']) + 1
            if header_row <= 8:
                sheet.freeze_panes = sheet.cell(row=header_row + 1, column=1)
        r += 1

        # charts: the numbers are written under the table, the chart sits under the numbers
        for spec in section.get('charts', []):
            start = r
            put(sheet, r, 1, spec['title'], font=Font(bold=True, color=navy))
            r += 1
            if spec['type'] == 'bar' and spec['values']:
                put(sheet, r, 1, 'Item', font=Font(bold=True)); put(sheet, r, 2, 'Value', font=Font(bold=True))
                for lab, val in zip(spec['labels'], spec['values']):
                    r += 1
                    put(sheet, r, 1, str(lab)); put(sheet, r, 2, val)
                chart = BarChart()
                chart.type = 'col'
                chart.add_data(Reference(sheet, min_col=2, min_row=start + 1, max_row=r), titles_from_data=True)
                chart.set_categories(Reference(sheet, min_col=1, min_row=start + 2, max_row=r))
                chart.legend = None
                if spec.get('max', 5) is not None:
                    chart.y_axis.scaling.min, chart.y_axis.scaling.max = 0, spec.get('max', 5)
            elif spec['type'] == 'line' and any(s['values'] for s in spec['series']):
                put(sheet, r, 1, 'Period', font=Font(bold=True))
                for c, s in enumerate(spec['series'], start=2):
                    put(sheet, r, c, s['name'], font=Font(bold=True))
                for k, lab in enumerate(spec['labels']):
                    r += 1
                    put(sheet, r, 1, str(lab))
                    for c, s in enumerate(spec['series'], start=2):
                        v = s['values'][k] if k < len(s['values']) else None
                        if v is not None:
                            put(sheet, r, c, v)
                chart = LineChart()
                chart.add_data(Reference(sheet, min_col=2, max_col=1 + len(spec['series']), min_row=start + 1, max_row=r),
                               titles_from_data=True)
                chart.set_categories(Reference(sheet, min_col=1, min_row=start + 2, max_row=r))
                chart.y_axis.scaling.min, chart.y_axis.scaling.max = 1, 5
                for s_obj, s in zip(chart.series, spec['series']):
                    s_obj.smooth = False
                    if s.get('dashed'):
                        s_obj.graphicalProperties.line.dashStyle = 'dash'
            elif spec['type'] == 'radar' and spec['series']:
                put(sheet, r, 1, 'Category', font=Font(bold=True))
                for c, s in enumerate(spec['series'], start=2):
                    put(sheet, r, c, s['name'], font=Font(bold=True))
                for k, axis in enumerate(spec['axes']):
                    r += 1
                    put(sheet, r, 1, str(axis))
                    for c, s in enumerate(spec['series'], start=2):
                        put(sheet, r, c, s['values'][k] if k < len(s['values']) else None)
                chart = RadarChart()
                chart.type = 'marker'
                chart.add_data(Reference(sheet, min_col=2, max_col=1 + len(spec['series']), min_row=start + 1, max_row=r),
                               titles_from_data=True)
                chart.set_categories(Reference(sheet, min_col=1, min_row=start + 2, max_row=r))
                chart.y_axis.scaling.min, chart.y_axis.scaling.max = 0, 5
            else:
                r = start
                continue
            chart.title = None
            chart.width, chart.height = 22, 9
            sheet.add_chart(chart, f"A{r + 2}")
            r += 21
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


# ─────────────────────────────────────────────
# PDF charts
# ─────────────────────────────────────────────
CHART_COLORS = ['#1f3b8a', '#c9a227', '#2f7d4f', '#b4532a', '#6b4fa3', '#2a8c9a']


def _draw_chart(spec, width):

    from reportlab.graphics.charts.barcharts import VerticalBarChart
    from reportlab.graphics.charts.legends import Legend
    from reportlab.graphics.charts.linecharts import HorizontalLineChart
    from reportlab.graphics.charts.spider import SpiderChart
    from reportlab.graphics.shapes import Drawing
    from reportlab.lib import colors

    height = (160 if width < 500 else 190) if spec['type'] != 'radar' else 230
    d = Drawing(width, height)
    palette = [colors.HexColor(c) for c in CHART_COLORS]

    if spec['type'] == 'line':
        series = [s for s in spec['series'] if any(v is not None for v in s['values'])]
        if not series:
            return None
        values = [v for s in series for v in s['values'] if v is not None]
        import math
        lo, hi = max(1.0, math.floor(min(values) * 2) / 2), min(5.0, math.ceil(max(values) * 2) / 2)
        if hi - lo < 1:
            hi = min(5.0, lo + 1)
            lo = max(1.0, hi - 1)
        chart = HorizontalLineChart()
        chart.x, chart.y, chart.width, chart.height = 40, 75, width - 250, height - 95
        chart.data = [[None if v is None else float(v) for v in s['values']] for s in series]
        chart.categoryAxis.categoryNames = [str(l)[:30] for l in spec['labels']]
        chart.categoryAxis.labels.angle = 30
        chart.categoryAxis.labels.boxAnchor = 'ne'
        chart.categoryAxis.labels.fontSize = 6
        chart.valueAxis.valueMin, chart.valueAxis.valueMax = lo, hi
        chart.valueAxis.valueStep = 0.5
        chart.valueAxis.labels.fontSize = 7
        chart.valueAxis.labelTextFormat = '%.1f'
        chart.valueAxis.visibleGrid = True
        chart.valueAxis.gridStrokeColor = colors.HexColor('#e3e7f3')
        chart.valueAxis.gridStrokeWidth = 0.4
        for i, s in enumerate(series):
            chart.lines[i].strokeColor = palette[i % len(palette)]
            chart.lines[i].strokeWidth = 1.8
            chart.lines[i].symbol = None
            if s.get('dashed'):
                chart.lines[i].strokeDashArray = [4, 3]
        d.add(chart)
        legend = Legend()
        legend.x, legend.y, legend.fontSize = width - 195, height - 20, 7
        legend.dy = legend.dx = 7
        legend.colorNamePairs = [(palette[i % len(palette)], s['name'][:26] + (' (forecast)' if s.get('dashed') and 'forecast' not in s['name'].lower() else ''))
                                 for i, s in enumerate(series)]
        d.add(legend)
        return d

    if spec['type'] == 'bar':
        if not spec['values']:
            return None
        chart = VerticalBarChart()
        chart.x, chart.y, chart.width, chart.height = 40, 50, width - 60, height - 70
        chart.data = [[float(v) for v in spec['values']]]
        many = len(spec['labels']) > 6
        chart.categoryAxis.categoryNames = [str(l)[:24] for l in spec['labels']]
        chart.categoryAxis.labels.fontSize = 6 if many else 7
        if many:
            chart.categoryAxis.labels.angle = 25
            chart.categoryAxis.labels.boxAnchor = 'ne'
            chart.y = 62
            chart.height = height - 82
        top = spec.get('max', 5)
        if top is None:                                   # counts: choose a clean upper limit
            biggest = max(float(v) for v in spec['values']) or 1.0
            step = max(1, round(biggest / 5))
            top = (int(biggest // step) + 1) * step
            chart.valueAxis.valueStep = step
        else:
            chart.valueAxis.valueStep = 1
        chart.valueAxis.valueMin, chart.valueAxis.valueMax = 0, top
        chart.valueAxis.labels.fontSize = 7
        chart.valueAxis.visibleGrid = True
        chart.valueAxis.gridStrokeColor = colors.HexColor('#e3e7f3')
        chart.valueAxis.gridStrokeWidth = 0.4
        chart.bars[0].fillColor = palette[0]
        for k, hex_color in enumerate(spec.get('colors') or []):
            chart.bars[(0, k)].fillColor = colors.HexColor(hex_color)
        chart.barLabelFormat = spec.get('format', '%.2f')
        chart.barLabels.fontSize = 7
        chart.barLabels.nudge = 6
        d.add(chart)
        return d

    if spec['type'] == 'radar':
        series = [s for s in spec['series'] if any(v is not None for v in s['values'])]
        if not series:
            return None
        chart = SpiderChart()
        chart.x, chart.y, chart.width, chart.height = width / 2 - 70, 45, 140, 140
        chart.data = [[0 if v is None else float(v) for v in s['values']] for s in series]
        chart.data.append([5.0] * len(spec['axes']))
        chart.labels = [(str(a) if len(str(a)) <= 16 else ' '.join(str(a).split()[:2]) + '...') for a in spec['axes']]
        chart.spokes.labelRadius = 1.12
        chart.strands.strokeWidth = 1.5
        for i in range(len(series)):
            chart.strands[i].strokeColor = palette[i % len(palette)]
        chart.strands[len(series)].strokeColor = colors.HexColor('#d5daea')
        chart.strands[len(series)].strokeWidth = 0.5
        chart.spokes.strokeWidth = 0.4
        d.add(chart)
        legend = Legend()
        legend.x, legend.y, legend.fontSize = width - 150, height - 20, 7
        legend.colorNamePairs = [(palette[i % len(palette)], s['name'][:28]) for i, s in enumerate(series)]
        d.add(legend)
        return d
    return None


# ─────────────────────────────────────────────
# PDF
# ─────────────────────────────────────────────
def to_pdf(report):
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.pdfgen import canvas as rl_canvas
        from reportlab.platypus import (CondPageBreak, HRFlowable, Image, KeepTogether, Paragraph, SimpleDocTemplate,
                                        Spacer, Table, TableStyle)
    except ImportError as exc:
        raise ReportLibraryMissing("PDF export needs the reportlab package. Run: pip install reportlab") from exc

    navy, gold = colors.HexColor(NAVY), colors.HexColor(GOLD)
    grey, line = colors.HexColor('#6b7280'), colors.HexColor('#c9d0e6')
    page = landscape(A4) if report.get('landscape') else A4
    logo = logo_path()
    small_logo = _logo_size(logo, 8 * mm) if logo else None
    big_logo = _logo_size(logo, 20 * mm) if logo else None
    buffer = io.BytesIO()
    margin = 14 * mm
    doc = SimpleDocTemplate(buffer, pagesize=page, leftMargin=margin, rightMargin=margin,
                            topMargin=22 * mm, bottomMargin=18 * mm, title=report['title'],
                            author=f"{ORG_NAME} {SYSTEM_NAME}", subject='AI evaluation report')

    class NumberedCanvas(rl_canvas.Canvas):
        """Draws the header (pages 2+) and the footer with 'Page x of y' on every page."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._saved = []

        def showPage(self):
            self._saved.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._saved)
            for state in self._saved:
                self.__dict__.update(state)
                self._chrome(total)
                super().showPage()
            super().save()

        def _chrome(self, total):
            w, h = page
            self.saveState()
            if self._pageNumber > 1:
                x = margin
                if small_logo:
                    self.drawImage(logo, x, h - 15 * mm, width=small_logo[0], height=small_logo[1],
                                   mask='auto', preserveAspectRatio=True)
                    x += small_logo[0] + 3 * mm
                self.setFillColor(navy)
                self.setFont('Helvetica-Bold', 10)
                self.drawString(x, h - 11.5 * mm, ORG_NAME)
                self.setFillColor(grey)
                self.setFont('Helvetica', 8)
                self.drawRightString(w - margin, h - 11.5 * mm, report['title'][:110])
                self.setStrokeColor(gold)
                self.setLineWidth(1)
                self.line(margin, h - 17 * mm, w - margin, h - 17 * mm)
            self.setStrokeColor(line)
            self.setLineWidth(0.5)
            self.line(margin, 13 * mm, w - margin, 13 * mm)
            self.setFillColor(grey)
            self.setFont('Helvetica', 7)
            self.drawString(margin, 9 * mm, f"{ORG_NAME} · {SYSTEM_NAME} · Confidential")
            self.drawRightString(w - margin, 9 * mm, f"Page {self._pageNumber} of {total}")
            self.restoreState()

    styles = getSampleStyleSheet()
    org = ParagraphStyle('org', parent=styles['Normal'], fontSize=10, textColor=gold, fontName='Helvetica-Bold', leading=12)
    h1 = ParagraphStyle('h1', parent=styles['Title'], fontSize=19, alignment=0, textColor=navy, leading=23, spaceAfter=2)
    sub = ParagraphStyle('sub', parent=styles['BodyText'], fontSize=8.5, leading=11, textColor=grey)
    h2 = ParagraphStyle('h2', parent=styles['Heading2'], fontSize=13, textColor=navy, spaceBefore=12, spaceAfter=2)
    body = ParagraphStyle('b', parent=styles['BodyText'], fontSize=9.5, leading=13)
    bullet = ParagraphStyle('bl', parent=body, leftIndent=12, bulletIndent=2, spaceAfter=2)
    cell = ParagraphStyle('c', parent=body, fontSize=8, leading=10)
    head = ParagraphStyle('hc', parent=cell, textColor=colors.white, fontName='Helvetica-Bold')
    kpi_value = ParagraphStyle('kv', parent=body, fontSize=16, leading=19, textColor=navy, fontName='Helvetica-Bold', alignment=1)
    kpi_label = ParagraphStyle('kl', parent=body, fontSize=7.5, leading=9, textColor=grey, alignment=1)
    small = ParagraphStyle('sm', parent=body, fontSize=8, leading=10, textColor=grey)

    def p(text, style):
        return Paragraph(escape(str(text)), style)

    width = page[0] - 2 * margin
    story = []

    # ---- title block (logo + name of the report)
    text_cell = [p(ORG_NAME + ' · ' + SYSTEM_NAME, org), p(report['title'], h1), p(report['subtitle'], sub)]
    if logo and big_logo:
        try:
            title_row = [[Image(logo, width=big_logo[0], height=big_logo[1]), text_cell]]
            title_table = Table(title_row, colWidths=[big_logo[0] + 6 * mm, width - big_logo[0] - 6 * mm])
        except Exception:
            title_table = Table([[text_cell]], colWidths=[width])
    else:
        title_table = Table([[text_cell]], colWidths=[width])
    title_table.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('LEFTPADDING', (0, 0), (-1, -1), 0),
                                     ('BOTTOMPADDING', (0, 0), (-1, -1), 2)]))
    story += [title_table, HRFlowable(width='100%', thickness=1.6, color=gold, spaceBefore=3, spaceAfter=6)]

    # ---- report details, two label/value pairs per row
    meta = report.get('meta') or []
    if meta:
        rows = []
        for k in range(0, len(meta), 2):
            pair = meta[k:k + 2]
            row = []
            for label, value in pair:
                row += [p(label, head), p(value, cell)]
            while len(row) < 4:
                row += [p('', cell), p('', cell)]
            rows.append(row)
        w1, w2 = width * .15, width * .35
        meta_table = Table(rows, colWidths=[w1, w2, w1, w2])
        style = [('GRID', (0, 0), (-1, -1), 0.3, line), ('VALIGN', (0, 0), (-1, -1), 'TOP')]
        for r_i, row in enumerate(rows):
            style.append(('BACKGROUND', (0, r_i), (0, r_i), navy))
            if len(meta[r_i * 2:r_i * 2 + 2]) == 2:
                style.append(('BACKGROUND', (2, r_i), (2, r_i), navy))
        meta_table.setStyle(TableStyle(style))
        story += [meta_table, Spacer(1, 3 * mm)]

    def kpi_tiles(items):
        out = []
        for k in range(0, len(items), 6):
            chunk = items[k:k + 6]
            tiles = [[[p(v, kpi_value), p(l, kpi_label)] for l, v in chunk]]
            t = Table(tiles, colWidths=[width / 6] * len(chunk))
            t.setStyle(TableStyle([('BOX', (0, 0), (-1, -1), 0.6, line), ('INNERGRID', (0, 0), (-1, -1), 0.6, line),
                                   ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f3f5fb')),
                                   ('LINEABOVE', (0, 0), (-1, 0), 2, gold), ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                                   ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 6)]))
            out += [t, Spacer(1, 2 * mm)]
        return out

    # ---- sections
    for number, section in enumerate(report['sections'], start=1):
        top = [p(f"{number}. {section['heading']}", h2),
               HRFlowable(width='100%', thickness=0.8, color=navy, spaceBefore=0, spaceAfter=4)]
        if section.get('text'):
            top.append(p(section['text'], body))
            top.append(Spacer(1, 2 * mm))
        if section.get('kpis'):
            top += kpi_tiles(section['kpis'])
        for b in section.get('bullets', []):
            top.append(Paragraph(escape(str(b)), bullet, bulletText='•'))
        top[0].keepWithNext = top[1].keepWithNext = True
        lead = top if len(top) == 2 else []        # heading alone: travel with the first chart
        if not lead:
            story += top
        specs = [sp for sp in section.get('charts', [])]
        half = len(specs) >= 2 and all(sp['type'] == 'bar' for sp in specs[:2])
        drawn = [(sp, _draw_chart(sp, width / 2 - 4 if (half and k < 2) else width)) for k, sp in enumerate(specs)]
        drawn = [(sp, d) for sp, d in drawn if d is not None]
        if half and len(drawn) >= 2:
            pair = Table([[[p(drawn[0][0]['title'], small), drawn[0][1]], [p(drawn[1][0]['title'], small), drawn[1][1]]]],
                         colWidths=[width / 2, width / 2])
            pair.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
            story += [KeepTogether(lead + [Spacer(1, 2 * mm), pair]), Spacer(1, 2 * mm)]
            lead = []
            drawn = drawn[2:]
            drawn = [(sp, _draw_chart(sp, width)) for sp, _ in drawn]
        for sp, drawing in drawn:
            story += [KeepTogether(lead + [Spacer(1, 2 * mm), p(sp['title'], small), drawing]), Spacer(1, 2 * mm)]
            lead = []
        story += lead
        if section['headers'] and section['rows']:
            data = [[p(h, head) for h in section['headers']]] + [[p(v, cell) for v in row] for row in section['rows']]
            n = len(section['headers'])
            longest = [max([len(str(section['headers'][c]))] + [len(str(r[c])) for r in section['rows'] if len(r) > c])
                       for c in range(n)]
            weights = [min(max(l, 10), 70) for l in longest]
            widths = [width * w / sum(weights) for w in weights]
            table = Table(data, colWidths=widths, repeatRows=1)
            table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), navy),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f3f5fb')]),
                ('GRID', (0, 0), (-1, -1), 0.3, line),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ]))
            story.append(table)
        story.append(Spacer(1, 3 * mm))

    # ---- sign-off block (formal reports)
    if report.get('signatures'):
        names = report['signatures']
        cells = [[p('', cell) for _ in names],
                 [Paragraph('<b>' + escape(n) + '</b><br/>Name, signature and date', small) for n in names]]
        sign = Table(cells, colWidths=[width / len(names)] * len(names), rowHeights=[16 * mm, None])
        sign.setStyle(TableStyle([('LINEABOVE', (0, 1), (-1, 1), 0.6, navy), ('LEFTPADDING', (0, 0), (-1, -1), 6),
                                  ('RIGHTPADDING', (0, 0), (-1, -1), 18)]))
        story += [KeepTogether([Spacer(1, 4 * mm), sign])]
    story += [Spacer(1, 4 * mm), HRFlowable(width='100%', thickness=0.5, color=line),
              p(CONFIDENTIAL + ' · End of report.', small)]
    doc.build(story, canvasmaker=NumberedCanvas)
    return buffer.getvalue()