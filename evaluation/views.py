from django.shortcuts import render
from django.db.models import Avg
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required

from django.db import transaction
from django.conf import settings

from evaluation.test_monitoring import period
from .models import EvaluationPeriod, Evaluation
from .forms import EvaluationPeriodForm
from django.http import HttpResponse
from users.models import User
from django.db.models import Avg
from .models import QRCode
from evaluation.models import EvaluationPeriod
import qrcode
from io import BytesIO
from django.core.files import File
from django.contrib import messages
from django.utils import timezone
from django.db.models import Avg, Count
from django.db.models import Q
from collections import defaultdict
import json
from django.views.decorators.cache import never_cache
from django.utils.decorators import method_decorator
from django.db import IntegrityError
from django.core.exceptions import ValidationError
from academics.utils import get_open_period, subjects_taught_to_student
from . import scoring, submission
from .questionnaire_data import CATEGORIES, LIKERT
from notifications.views import send_and_flash

def no_cache(view_func): # prevent caching 
    def wrapper(request, *args, **kwargs):
        response = view_func(request, *args, **kwargs)
        response['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response['Pragma'] = 'no-cache'
        response['Expires'] = '0'
        return response
    return wrapper

def get_active_period():
    return EvaluationPeriod.objects.filter(is_active=True).first()


def set_active_period(period):
    EvaluationPeriod.objects.update(is_active=False)
    period.is_active = True
    period.save()

def auto_close_expired_periods():
    today = timezone.now().date()

    EvaluationPeriod.objects.filter(
        end_date__lt=today,
        is_active=True
    ).update(is_active=False)


def admin_required(view_func):
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated or request.user.role != 'admin':
            return redirect('login')
        return view_func(request, *args, **kwargs)
    return wrapper

def student_required(view_func):
    """Blocks everyone except students from the student pages."""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated or request.user.role != 'student':
            return redirect('login')
        return view_func(request, *args, **kwargs)
    return wrapper


def student_notice(request, kind, **extra):
    """
    One friendly full-page message for students.
    kind: closed | already | no_section | not_assigned
    """
    notices = {
        'closed': {
            'icon': 'bi-calendar-x',
            'tone': 'danger',
            'title': 'Evaluation Closed',
            'message': 'There is no open evaluation period right now. Please check back when your administrator opens the next one.',
        },
        'already': {
            'icon': 'bi-check-circle-fill',
            'tone': 'success',
            'title': 'Already Submitted',
            'message': 'You already evaluated this instructor for the current evaluation period. Thank you!',
        },
        'no_section': {
            'icon': 'bi-person-lines-fill',
            'tone': 'warning',
            'title': 'No Section Assigned Yet',
            'message': 'Your account is not assigned to a section yet, so we cannot tell which instructors you may evaluate. Please contact your administrator.',
        },
        'not_assigned': {
            'icon': 'bi-shield-exclamation',
            'tone': 'warning',
            'title': 'Instructor Not In Your Section',
            'message': 'This instructor is not assigned to your section for the current semester, so you cannot evaluate them. If you think this is a mistake, contact your administrator.',
        },
    }
    context = dict(notices[kind])
    context.update(extra)
    return render(request, 'evaluation/student_notice.html', context)


def start_if_current(period):
    """
    Turn a period ON if today is inside its dates (not future, not finished).
    Returns True if it was started.
    """
    today = timezone.localdate()

    if period.start_date <= today < period.end_date:
        set_active_period(period)   # your function: only one active period
        return True

    return False


def auto_start_current_period():
    """
    If no period is active right now, start the one whose dates include today.
    """
    today = timezone.localdate()

    already_active = EvaluationPeriod.objects.filter(
        is_active=True,
        end_date__gt=today
    ).exists()

    if already_active:
        return None

    period = EvaluationPeriod.objects.filter(
        start_date__lte=today,
        end_date__gt=today
    ).order_by('-start_date').first()

    if period:
        set_active_period(period)

    return period


@login_required
@no_cache
@admin_required
def manage_evaluations(request):

    # AUTO CLOSE EXPIRED PERIODS
    auto_close_expired_periods()

    today = timezone.localdate()

    # FORCE EXPIRED ACTIVE PERIODS TO CLOSE
    EvaluationPeriod.objects.filter(
        end_date__lte=today,
        is_active=True
    ).update(is_active=False)

    # AUTO START THE PERIOD WHOSE DATES ARE "NOW"
    auto_start_current_period()

    if request.method == 'POST':

        form = EvaluationPeriodForm(request.POST)

        if form.is_valid():

            period = form.save()

            # ONLY ONE ACTIVE PERIOD
            if period.is_active:
                set_active_period(period)
                started = True
            else:
                started = start_if_current(period)

            if started:
                messages.success(
                    request,
                    "Evaluation period created and started automatically."
                )
                send_and_flash(request, period)  
            else:
                messages.success(
                    request,
                    "Evaluation period created successfully."
                )

            return redirect('manage_evaluations')

        messages.error(
            request,
            "Please correct the errors below."
        )

    else:
        form = EvaluationPeriodForm()

    # SHOW ONLY ACTIVE AND DRAFT (HIDE CLOSED)
    periods = EvaluationPeriod.objects.filter(
        end_date__gt=today
    ).order_by('-start_date')

    return render(request, 'evaluation/manage_evaluations.html', {
        'form': form,
        'periods': periods,
    })


@login_required
@no_cache
@admin_required
def toggle_active(request, pk):
    # Only the switch form (POST) may change a period. A pasted link (GET) does nothing.
    if request.method != 'POST':
        return redirect('manage_evaluations')

    period = get_object_or_404(EvaluationPeriod, pk=pk)

    if period.is_active:
        period.is_active = False
        period.save()
    else:
        set_active_period(period)
        send_and_flash(request, period)   # email the eligible students

    return redirect('manage_evaluations')


def safe_rating(value):
    try:
        value = int(value)

        if 1 <= value <= 5:
            return value

    except (TypeError, ValueError):
        pass

    return None

@login_required
@no_cache
@admin_required
def update_evaluation(request, pk):

    period = get_object_or_404(EvaluationPeriod, pk=pk)
    was_active = period.is_active

    if request.method == 'POST':
        form = EvaluationPeriodForm(request.POST, instance=period)

        if form.is_valid():
            updated = form.save()

            if updated.is_active:
                # Admin switched it on: make it the only active period
                set_active_period(updated)
                started = True
            else:
                started = start_if_current(updated)

            messages.success(request, "Evaluation updated successfully.")
            if started and not was_active:    
                send_and_flash(request, updated)
            return redirect('manage_evaluations')
    else:
        form = EvaluationPeriodForm(instance=period)

    return render(request, 'evaluation/update_evaluation.html', {
        'form': form
    })

@login_required
@no_cache
@admin_required
def delete_evaluation(request, pk):
    period = get_object_or_404(EvaluationPeriod, pk=pk)

    if request.method == 'POST':
        period.delete()
        messages.success(request, "Evaluation deleted successfully.")
        return redirect('manage_evaluations')

    return render(request, 'evaluation/confirm_delete.html', {
        'period': period
    })

def _check_student_may_evaluate(request, teacher_id, period_id):
    """
    The 4 safety checks used by every student evaluation page.
    Returns (teacher, period, subjects, None) when allowed,
    or (None, None, None, response) with the page to show when NOT allowed.
    """
    student = request.user
    teacher = get_object_or_404(User, id=teacher_id, role='instructor')

    # 1. Is an evaluation period open (and is it the one in the address)?
    period = get_open_period()
    if period is None or period.pk != period_id:
        return None, None, None, student_notice(request, 'closed')

    # 2. Does the student have a section?
    if not student.section_id:
        return None, None, None, student_notice(request, 'no_section')

    # 3. Does this instructor teach the student's section this semester?
    subjects = subjects_taught_to_student(student, teacher, period)
    if not subjects:
        return None, None, None, student_notice(
            request, 'not_assigned', teacher_name=teacher.get_full_name()
        )

    return teacher, period, subjects, None


@login_required
@student_required
def submit_evaluation(request, teacher_id, pk):

    if request.method != 'POST':
        return HttpResponse("Invalid request", status=405)

    teacher, period, subjects, blocked = _check_student_may_evaluate(request, teacher_id, pk)
    if blocked:
        return blocked

    # Read the 15 ratings of the period's questionnaire (every statement must have a rating of 1-5)
    try:
        ratings = submission.read_ratings(request.POST, period)
    except submission.SubmissionError as exc:
        messages.error(request, str(exc))
        return redirect('evaluate_teacher_page', teacher_id=teacher.id, pk=period.id)

    # Saves the evaluation and its answers in one transaction. Duplicates are blocked here AND by the database
    # (two clicks at the same moment cannot create two copies).
    try:
        submission.save_evaluation(
            request.user, teacher, period, ratings, request.POST.get('comment', ''))
    except submission.AlreadySubmitted:
        return student_notice(request, 'already')
    except submission.SubmissionError as exc:
        messages.error(request, str(exc))
        return redirect('evaluate_teacher_page', teacher_id=teacher.id, pk=period.id)

    messages.success(
        request,
        f"Thank you! Your evaluation of {teacher.get_full_name()} was submitted."
    )
    return redirect('student_dashboard')

@login_required
@student_required
@no_cache
def evaluate_teacher_page(request, teacher_id, pk):
    """
    Displays the star-rating evaluation form for a specific teacher
    and period.  Access is blocked if the period is closed, the instructor
    does not teach the student's section, or the student already submitted.
    """
    teacher, period, subjects, blocked = _check_student_may_evaluate(request, teacher_id, pk)
    if blocked:
        return blocked

    already_evaluated = Evaluation.objects.filter(
        student=request.user,
        teacher=teacher,
        period=period,
    ).exists()

    groups = submission.build_form(period)

    return render(request, 'evaluation/evaluate_teacher.html', {
        'teacher':           teacher,
        'period':            period,
        'subjects':          subjects,
        'groups':            groups,
        'total_statements':  sum(len(g['questions']) for g in groups),
        'scale':             LIKERT,
        'already_evaluated': already_evaluated,
    })


import logging
from django.core.files.storage import default_storage

logger = logging.getLogger(__name__)

@login_required
@no_cache
@admin_required
def qr_list(request):

    if request.method == 'POST':

        instructor_id = request.POST.get('instructor')

        instructor = get_object_or_404(
            User,
            id=instructor_id,
            role='instructor'
        )

        # Build the evaluation URL using the configured website URL.
        evaluation_url = (
            f"{settings.SITE_URL}/evaluation/qr/"
            f"?teacher={instructor.pk}"
        )

        # Generate the QR image in memory.
        qr = qrcode.make(evaluation_url)

        buffer = BytesIO()
        qr.save(buffer, format='PNG')
        buffer.seek(0)

        file_name = f'qr_instructor_{instructor.pk}.png'

        try:
            with transaction.atomic():

                # Reuse the existing record if one exists.
                qr_code, created = QRCode.objects.get_or_create(
                    instructor=instructor
                )

                # Replace the old image without deleting the database record.
                qr_code.qr_image.save(
                    file_name,
                    File(buffer),
                    save=True
                )

            if created:
                messages.success(
                    request,
                    "Permanent QR Code generated successfully."
                )
            else:
                messages.success(
                    request,
                    "Instructor QR Code regenerated successfully."
                )

        except Exception:
            messages.error(
                request,
                "QR Code generation failed. Please try again later."
            )

        return redirect('qr_list')

    qr_codes = QRCode.objects.all().order_by('-updated_at')

    # TEMPORARY: remove after debugging
    try:
        logger.warning("QR COUNT: %s", QRCode.objects.count())
        first = QRCode.objects.first()
        if first:
            logger.warning("FIRST QR NAME: %s", first.qr_image.name)
            logger.warning("FIRST QR URL: %s", first.qr_image.url)
    except Exception:
        logger.exception("QR DEBUG FAILED")

    return render(request, 'evaluation/qr_list.html', {
        'qr_codes': qr_codes,
        'instructors': User.objects.filter(role='instructor'),
    })


@login_required
@no_cache
@admin_required
def delete_qr(request, qr_id):
    qr = get_object_or_404(QRCode, id=qr_id)

    if request.method == "POST":
        qr.delete()
        messages.success(request, "QR Code deleted successfully.")
        return redirect('qr_list')

    return redirect('qr_list')

@login_required
@student_required
def evaluation_closed_page(request):
    return student_notice(request, 'closed')

@login_required
@student_required
@no_cache
def scan_qr_page(request):
    """
    The camera page. When the student arrives from an instructor card
    (?teacher=ID) we show that instructor's name and the page warns if a
    different instructor's QR code is scanned.
    """
    period = get_open_period()

    if period is None:
        return student_notice(request, 'closed')

    if not request.user.section_id:
        return student_notice(request, 'no_section')

    expected_teacher = None
    teacher_id = request.GET.get('teacher', '')

    if teacher_id.isdigit():
        candidate = User.objects.filter(id=int(teacher_id), role='instructor').first()
        if candidate and subjects_taught_to_student(request.user, candidate, period):
            expected_teacher = candidate

    return render(request, 'evaluation/scan_qr.html', {
        'expected_teacher': expected_teacher,
    })

@login_required
@student_required
def qr_redirect_handler(request):

    teacher_id = request.GET.get('teacher', '')

    if not teacher_id.isdigit():
        messages.error(request, "Invalid QR code.")
        return redirect('student_dashboard')

    teacher = get_object_or_404(
        User,
        id=int(teacher_id),
        role='instructor'
    )

    # NO ACTIVE PERIOD
    period = get_open_period()
    if not period:
        return student_notice(request, 'closed')

    # NO SECTION YET
    if not request.user.section_id:
        return student_notice(request, 'no_section')

    # INSTRUCTOR DOES NOT TEACH THIS STUDENT'S SECTION
    if not subjects_taught_to_student(request.user, teacher, period):
        return student_notice(
            request, 'not_assigned', teacher_name=teacher.get_full_name()
        )

    # ALREADY EVALUATED
    already = Evaluation.objects.filter(
        student=request.user,
        teacher=teacher,
        period=period
    ).exists()

    if already:
        return student_notice(request, 'already')

    return redirect(
        'evaluate_teacher_page',
        teacher_id=teacher.id,
        pk=period.id
    )

@login_required
@never_cache
@admin_required
def evaluation_archive(request):

    auto_close_expired_periods()

    today = timezone.now().date()

    archived_periods = EvaluationPeriod.objects.filter(
        end_date__lte=today
    ).order_by(
        '-school_year',
        '-semester',
        '-term'
    )

    return render(
        request,
        "evaluation/evaluation_archive.html",
        {
            "archived_periods": archived_periods
        }
    )

@login_required
@never_cache
@admin_required
def evaluation_term_detail(request, pk):

    period = get_object_or_404(EvaluationPeriod, pk=pk)

    evaluations = Evaluation.objects.filter(period=period)

    total_submissions = evaluations.count()

    instructors = User.objects.filter(role='instructor')

    # one set of queries for every instructor (no query inside the loop); see evaluation/scoring.py
    scores = scoring.grouped(evaluations, 'teacher_id')

    instructor_data = []

    for instructor in instructors:

        found = scores.get((instructor.pk,))

        if found:

            instructor_data.append({
                "instructor": instructor,
                "avg": found['categories'],
                "count": found['responses'],
                "overall": round(found['overall'], 2),
            })

    # =========================
    # RANKING (HIGHEST FIRST)
    # =========================
    instructor_data = sorted(
        instructor_data,
        key=lambda x: x["overall"],
        reverse=True
    )

    # =========================
    # BEST / WORST
    # =========================
    best_teacher = instructor_data[0] if instructor_data else None
    worst_teacher = instructor_data[-1] if instructor_data else None

    # =========================
    # CATEGORY AVERAGES (SYSTEM-WIDE)
    # =========================
    overall_scores = scoring.summary(evaluations)
    bar_colors = ['cat-bar--navy', 'cat-bar--gold', 'cat-bar--green', 'cat-bar--slate', 'cat-bar--mid']
    category_rows = [
        {
            'label': label,
            'score': overall_scores['categories'][key] or 0,
            'width': round((overall_scores['categories'][key] or 0) / 5 * 100),
            'bar': bar_colors[i % len(bar_colors)],
        }
        for i, (key, label) in enumerate(CATEGORIES)
    ]

    comments = evaluations.exclude(comment="").values_list("comment", flat=True)

    return render(request, "evaluation/evaluation_term_detail.html", {
        "period": period,
        "instructor_data": instructor_data,
        "total_submissions": total_submissions,
        "best_teacher": best_teacher,
        "worst_teacher": worst_teacher,
        "category_rows": category_rows,
        "comments": comments,
    })

def instructor_required(view_func):
    """Blocks non-instructors from reaching these views."""
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated or request.user.role != 'instructor':
            return redirect('login')
        return view_func(request, *args, **kwargs)
    return wrapper

def compute_averages(qs):
    """
    Given an Evaluation queryset, return:
      {
        'category_averages': {'Teaching Effectiveness': 4.25, ...},
        'overall_average': 4.10,
        'total_responses': 12,
      }
    """
    found = scoring.summary(qs)

    # Each dimension rounded to 2 decimals (0 when nobody has answered yet)
    category_averages = {label: round(found['categories'][key] or 0, 2) for key, label in CATEGORIES}

    total = found['responses']
    overall = round(found['overall'], 2) if total else 0

    return {
        'category_averages': category_averages,
        'overall_average':   overall,
        'total_responses':   total,
    }

@login_required
@instructor_required
def faculty_history(request):
    """
    Organises ALL closed periods the instructor has been
    evaluated in by:  School Year → Semester → Term
    Returns structured data for the accordion UI + a flat
    dict (history_detail_data) serialised to JSON so the
    template can show per-period detail without extra AJAX.
    """
    instructor = request.user
    today      = timezone.now().date()
 
    # Only closed periods where this instructor has at least one evaluation
    closed_periods = (
        EvaluationPeriod.objects
        .filter(
            end_date__lt=today,
            evaluations__teacher=instructor,
        )
        .distinct()
        .order_by('school_year', 'semester', 'term')
    )
 
    # ── Build nested structure ──────────────────────────────
    # {school_year: {semester: [period, ...]}}
    nested = defaultdict(lambda: defaultdict(list))
 
    for p in closed_periods:
        nested[p.school_year][p.get_semester_display()].append(p)
 
    history_by_year = []
    detail_data     = {}          # period.pk → stats + comments (for JS)
 
    for sy in sorted(nested.keys(), reverse=True):
        year_block = {'school_year': sy, 'semesters': []}
 
        for sem_label in sorted(nested[sy].keys()):
            sem_block = {'semester': sem_label, 'terms': []}
 
            for period in nested[sy][sem_label]:
                qs    = Evaluation.objects.filter(teacher=instructor, period=period)
                stats = compute_averages(qs)
 
                term_entry = {
                    'period_id':      period.pk,
                    'term':           period.get_term_display(),
                    'overall_avg':    stats['overall_average'],
                    'response_count': stats['total_responses'],
                }
                sem_block['terms'].append(term_entry)
 
                # Detail data for JS drawer
                comments_qs = (
                    qs.exclude(comment='')
                      .values_list('comment', 'created_at')
                      .order_by('-created_at')
                )
                detail_data[str(period.pk)] = {
                    'name':         str(period),
                    'period_label': f"{period.get_term_display()} — {period.school_year}",
                    'categories':   [
                        {'name': k, 'avg': v}
                        for k, v in stats['category_averages'].items()
                    ],
                    'comments': [
                        {
                            'text': c[0],
                            'date': c[1].strftime('%b %d, %Y') if c[1] else '',
                        }
                        for c in comments_qs
                    ],
                    'overall_avg':    stats['overall_average'],
                    'total_responses': stats['total_responses'],
                }
 
            year_block['semesters'].append(sem_block)
        history_by_year.append(year_block)
 
    return render(request, 'evaluation/faculty_dashboard.html', {
        'active_tab':          'history',
        'history_by_year':     history_by_year,
        'history_detail_data': json.dumps(detail_data),
    })

@login_required
@instructor_required
def faculty_results(request):
    """
    Full breakdown for the active period:
      • category scores
      • total evaluations
      • anonymous comments
    """
    instructor     = request.user
    current_period = EvaluationPeriod.objects.filter(is_active=True).first()
 
    if current_period:
        qs = Evaluation.objects.filter(
            teacher=instructor,
            period=current_period,
        )
    else:
        qs = Evaluation.objects.none()
 
    stats    = compute_averages(qs)
    comments = (
        qs.exclude(comment='')
          .values_list('comment', 'created_at')
          .order_by('-created_at')
    )
 
    return render(request, 'evaluation/faculty_dashboard.html', {
        'active_tab':        'results',
        'current_period':    current_period,
        'overall_average':   stats['overall_average'],
        'total_responses':   stats['total_responses'],
        'category_averages': stats['category_averages'],
        'comments':          comments,
    })

# ═════════════════════════════════════════════
# EVALUATION MONITORING (Admin only)
# All the counting lives in evaluation/monitoring.py. This view only reads the filters,
# asks that file for the numbers, cuts the long tables into pages and shows the template.
# ═════════════════════════════════════════════
from urllib.parse import urlencode

from django.core.paginator import Paginator

from academics.models import Department, Section
from . import monitoring

MONITOR_INSTRUCTORS_PER_PAGE = 10
MONITOR_SECTIONS_PER_PAGE = 10
MONITOR_STUDENTS_PER_PAGE = 15

# every filter the page understands (page numbers are NOT in this list on purpose: a new filter starts at page 1)
MONITOR_KEYS = ('school_year', 'semester', 'term', 'department', 'section', 'instructor',
                'status', 'ssection', 'q', 'ssort')


def _monitor_query(request, drop=()):
    """The current filters as a query string (so the page links and the export keep them)."""
    return urlencode([(k, request.GET[k]) for k in MONITOR_KEYS if request.GET.get(k) and k not in drop])


def _monitor_hidden(request, drop=()):
    """The same filters as (name, value) pairs, for the hidden fields of the search form."""
    return [(k, request.GET[k]) for k in MONITOR_KEYS if request.GET.get(k) and k not in drop]


@login_required
@no_cache
@admin_required
def evaluation_monitoring(request):
    filters = monitoring.parse_filters(request.GET)
    try:
        data = monitoring.build(filters)
    except Exception:                                   # never show a crash page to the admin
        import logging
        logging.getLogger(__name__).exception("Evaluation monitoring could not be built")
        messages.error(request, "The monitoring numbers could not be loaded. Please try again, or tell the developer.")
        data = {'filters': filters, 'options': monitoring.period_options(), 'period': None,
                'stats': None, 'has_periods': True, 'is_default': False, 'uncounted': None, 'failed': True}

    stats = data.get('stats')
    instructors_page = sections_page = students_page = None
    student_rows, student_counts, student_scope_total = [], None, 0
    if stats:
        instructors_page = Paginator(stats['instructors'], MONITOR_INSTRUCTORS_PER_PAGE).get_page(request.GET.get('ipage'))
        sections_page = Paginator(monitoring.sort_sections(stats['sections'], filters.section_sort),
                                  MONITOR_SECTIONS_PER_PAGE).get_page(request.GET.get('secpage'))
        # Students: first the section + name search, then count each status, then the status tab
        in_scope = monitoring.students_in_scope(
            stats['students'], filters.student_section.pk if filters.student_section else None, filters.q)
        student_counts = monitoring.count_statuses(in_scope)
        student_scope_total = len(in_scope)
        student_rows = monitoring.apply_student_filter(in_scope, filters.status)
        students_page = Paginator(student_rows, MONITOR_STUDENTS_PER_PAGE).get_page(request.GET.get('spage'))

    period = data.get('period')
    # The drop-downs show the period that was really found (so the page never says one thing and shows another)
    chosen = {
        'school_year': period['school_year'] if period else filters.school_year,
        'semester': period['semester_key'] if period else filters.semester,
        'term': period['term_key'] if period else filters.term,
    }

    return render(request, 'evaluation/evaluation_monitoring.html', {
        'data': data,
        'stats': stats,
        'period': period,
        'chosen': chosen,
        'instructors_page': instructors_page,
        'sections_page': sections_page,
        'students_page': students_page,
        'student_counts': student_counts,
        'student_scope_total': student_scope_total,
        'student_filtered_count': len(student_rows),
        'status_labels': monitoring.STUDENT_STATUS_LABELS,
        'section_sorts': monitoring.SECTION_SORTS,
        'departments': Department.objects.order_by('name'),
        'sections': Section.objects.order_by('name'),
        'section_choices': ([{'pk': x['pk'], 'name': x['name']} for x in monitoring.sort_sections(stats['sections'], 'name')]
                            if stats else []),
        'instructor_choices': User.objects.filter(role='instructor', is_active=True)
                                  .order_by('last_name', 'first_name').only('id', 'first_name', 'last_name'),
        'query_keep': _monitor_query(request),
        'query_no_status': _monitor_query(request, drop=('status',)),
        'query_no_ssort': _monitor_query(request, drop=('ssort',)),
        'query_no_ssection': _monitor_query(request, drop=('ssection',)),
        'query_students_only_reset': _monitor_query(request, drop=('ssection', 'q', 'status')),
        'hidden_for_search': _monitor_hidden(request, drop=('q',)),
    })


@login_required
@no_cache
@admin_required
def evaluation_monitoring_export(request):
    """Download the numbers of the page as PDF or Excel (follows the same filters)."""
    from ai_insights.services import reports

    fmt = request.GET.get('fmt', '')
    if fmt not in ('pdf', 'xlsx'):
        messages.error(request, "Please choose PDF or Excel.")
        return redirect('evaluation_monitoring')

    data = monitoring.build(monitoring.parse_filters(request.GET))
    report = monitoring.report_dict(data)
    try:
        content = reports.to_pdf(report) if fmt == 'pdf' else reports.to_xlsx(report)
    except reports.ReportLibraryMissing as exc:
        messages.error(request, str(exc))
        return redirect('evaluation_monitoring')

    mime = 'application/pdf' if fmt == 'pdf' else 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    response = HttpResponse(content, content_type=mime)
    response['Content-Disposition'] = f'attachment; filename="{reports.file_name(report, fmt)}"'
    response['Cache-Control'] = 'no-store'
    return response
