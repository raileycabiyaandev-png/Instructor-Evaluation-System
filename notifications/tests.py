"""
Run:  python manage.py test notifications -v 2

No real email is sent: Brevo is replaced by FakeEmailClient (records who
"got" an email) or by a mocked HTTP session.
Django makes a separate, empty TEST database, so your real data is untouched.
"""
from datetime import timedelta
from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from academics.models import Department, Section, Subject, TeachingAssignment
from evaluation.models import EvaluationPeriod

from .brevo import BrevoClient, BrevoError
from .email_client import EmailSendError, get_email_client
from .mailjet import MailjetClient
from .models import EvaluationNotification
from .services import NotificationResult, get_eligible_students, notify_period_start
from .validation import check_email

User = get_user_model()
Status = EvaluationNotification.Status
SY, SEM = "2026-2027", "2nd"


# ---------- helpers that build a tiny school ----------
def make_user(email, role, section=None, **extra):
    return User.objects.create_user(
        username=email.split("@")[0], email=email, password="pass12345",
        role=role, section=section, must_change_password=False,
        first_name="Test", last_name=email.split("@")[0], **extra,
    )


def make_school():
    dept = Department.objects.create(code="CCS", name="College of Computer Studies")
    subject = Subject.objects.create(code="IT301", name="Web Systems", department=dept)
    section = Section.objects.create(name="BSIT 3A", program="it", department=dept)
    teacher = make_user("teacher@test.com", "instructor")
    TeachingAssignment.objects.create(teacher=teacher, subject=subject, section=section,
                                      school_year=SY, semester=SEM)
    return dept, section, teacher


def make_period(**extra):
    today = timezone.localdate()
    fields = dict(school_year=SY, semester=SEM, term="midterm",
                  start_date=today, end_date=today + timedelta(days=14), is_active=True)
    fields.update(extra)
    return EvaluationPeriod.objects.create(**fields)


class FakeEmailClient:
    """Pretends to be Mailjet or Brevo. fail_for = emails that should fail."""

    def __init__(self, fail_for=(), fatal=False):
        self.sent_to = []
        self.fail_for = set(fail_for)
        self.fatal = fatal

    def send_email(self, *, to_email, **kwargs):
        if to_email in self.fail_for:
            if self.fatal:
                raise EmailSendError("Mailjet 401 mj-0015: bad credentials", status_code=401, code="mj-0015")
            raise EmailSendError("Mailjet 500: server error", status_code=500)
        self.sent_to.append(to_email)
        return f"<msg-{to_email}>"

    def close(self):
        pass


# ---------- 1. WHO is eligible ----------
class EligibilityTests(TestCase):
    def test_only_students_with_matching_assignments(self):
        dept, section, teacher = make_school()
        other_section = Section.objects.create(name="BSIT 3B", program="it", department=dept)  # no assignment
        closed_section = Section.objects.create(name="BSIT 3C", program="it", department=dept, is_active=False)
        TeachingAssignment.objects.create(teacher=teacher, subject=Subject.objects.get(code="IT301"),
                                          section=closed_section, school_year=SY, semester=SEM)

        ok = make_user("ok@test.com", "student", section)
        make_user("nosection@test.com", "student", None)
        make_user("othersection@test.com", "student", other_section)
        make_user("inactive@test.com", "student", section, is_active=False)
        make_user("closedsection@test.com", "student", closed_section)
        make_user("admin@test.com", "admin")

        eligible = list(get_eligible_students(make_period()))
        self.assertEqual(eligible, [ok])  # teacher, admin and all others excluded

    def test_other_semester_is_not_eligible(self):
        _, section, _ = make_school()
        make_user("s1@test.com", "student", section)
        self.assertEqual(list(get_eligible_students(make_period(semester="1st"))), [])

    def test_student_listed_once_even_with_many_subjects(self):
        dept, section, teacher = make_school()
        s2 = Subject.objects.create(code="IT302", name="Networking", department=dept)
        TeachingAssignment.objects.create(teacher=teacher, subject=s2, section=section,
                                          school_year=SY, semester=SEM)
        make_user("s1@test.com", "student", section)
        self.assertEqual(get_eligible_students(make_period()).count(), 1)


# ---------- 2. SENDING + no double emails ----------
@override_settings(EMAIL_CHECK_MX=False)  # no internet DNS lookups inside tests
class NotifyPeriodStartTests(TestCase):
    def setUp(self):
        _, section, _ = make_school()
        self.students = [make_user(f"student{i}@test.com", "student", section) for i in (1, 2, 3)]
        self.period = make_period()

    def test_sends_to_every_eligible_student_and_records_it(self):
        fake = FakeEmailClient()
        result = notify_period_start(self.period, client=fake)
        self.assertEqual(result.sent_now, 3)
        self.assertEqual(sorted(fake.sent_to), ["student1@test.com", "student2@test.com", "student3@test.com"])
        self.assertNotIn("teacher@test.com", fake.sent_to)
        row = EvaluationNotification.objects.get(student=self.students[0])
        self.assertEqual(row.status, Status.SENT)
        self.assertEqual(row.brevo_message_id, "<msg-student1@test.com>")
        self.assertIsNotNone(row.sent_at)

    def test_second_run_sends_nothing(self):
        notify_period_start(self.period, client=FakeEmailClient())
        fake2 = FakeEmailClient()
        result = notify_period_start(self.period, client=fake2)
        self.assertEqual(fake2.sent_to, [])
        self.assertEqual((result.sent_now, result.total_sent), (0, 3))

    def test_retry_only_emails_students_that_failed(self):
        r1 = notify_period_start(self.period, client=FakeEmailClient(fail_for={"student2@test.com"}))
        self.assertEqual((r1.sent_now, r1.failed_now), (2, 1))
        failed = EvaluationNotification.objects.get(email="student2@test.com")
        self.assertEqual(failed.status, Status.FAILED)
        self.assertIn("500", failed.last_error)

        retry = FakeEmailClient()
        r2 = notify_period_start(self.period, client=retry)
        self.assertEqual(retry.sent_to, ["student2@test.com"])  # ONLY the failed one
        self.assertEqual(r2.total_sent, 3)
        self.assertEqual(EvaluationNotification.objects.get(email="student2@test.com").attempts, 2)

    def test_new_student_added_later_gets_email_on_retry(self):
        notify_period_start(self.period, client=FakeEmailClient())
        make_user("late@test.com", "student", self.students[0].section)
        fake = FakeEmailClient()
        notify_period_start(self.period, client=fake)
        self.assertEqual(fake.sent_to, ["late@test.com"])

    def test_fatal_error_stops_the_batch(self):
        fake = FakeEmailClient(fail_for={"student1@test.com"}, fatal=True)
        result = notify_period_start(self.period, client=fake)
        self.assertTrue(result.stopped_early)
        self.assertEqual(fake.sent_to, [])
        self.assertEqual(result.total_pending, 2)  # students 2 and 3 not attempted

    def test_time_budget_leaves_rest_pending(self):
        result = notify_period_start(self.period, client=FakeEmailClient(), time_budget=0)
        self.assertTrue(result.stopped_early)
        self.assertEqual(result.total_pending, 3)

    def test_row_stuck_in_sending_is_retried_but_fresh_one_is_not(self):
        notify_period_start(self.period, client=FakeEmailClient(), time_budget=0)  # creates rows only
        EvaluationNotification.objects.filter(email="student1@test.com").update(
            status=Status.SENDING, updated_at=timezone.now() - timedelta(minutes=30))
        EvaluationNotification.objects.filter(email="student2@test.com").update(
            status=Status.SENDING, updated_at=timezone.now())
        fake = FakeEmailClient()
        notify_period_start(self.period, client=fake)
        self.assertIn("student1@test.com", fake.sent_to)
        self.assertNotIn("student2@test.com", fake.sent_to)

    def test_no_duplicate_rows(self):
        notify_period_start(self.period, client=FakeEmailClient(fail_for={"student3@test.com"}))
        notify_period_start(self.period, client=FakeEmailClient())
        self.assertEqual(EvaluationNotification.objects.count(), 3)


# ---------- 3. The Brevo messenger (HTTP is faked) ----------
@override_settings(BREVO_API_KEY="test-key", BREVO_SENDER_EMAIL="noreply@test.com",
                   BREVO_SENDER_NAME="Test", BREVO_SANDBOX=True)
class BrevoClientTests(TestCase):
    def _response(self, status, json_data=None):
        resp = mock.Mock(status_code=status, text=str(json_data))
        resp.json.return_value = json_data or {}
        return resp

    def test_success_returns_message_id_and_uses_sandbox(self):
        client = BrevoClient()
        with mock.patch.object(client.session, "post",
                               return_value=self._response(201, {"messageId": "<abc>"})) as post:
            mid = client.send_email(to_email="a@test.com", to_name="A", subject="S", html="<p>x</p>")
        self.assertEqual(mid, "<abc>")
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["headers"], {"X-Sib-Sandbox": "drop"})
        self.assertEqual(payload["to"], [{"email": "a@test.com", "name": "A"}])

    def test_bad_key_is_fatal(self):
        client = BrevoClient()
        with mock.patch.object(client.session, "post",
                               return_value=self._response(401, {"code": "unauthorized", "message": "Key not found"})):
            with self.assertRaises(BrevoError) as ctx:
                client.send_email(to_email="a@test.com", to_name="A", subject="S", html="x")
        self.assertTrue(ctx.exception.is_fatal)

    def test_network_error_is_not_fatal(self):
        client = BrevoClient()
        with mock.patch.object(client.session, "post", side_effect=requests.Timeout()):
            with self.assertRaises(BrevoError) as ctx:
                client.send_email(to_email="a@test.com", to_name="A", subject="S", html="x")
        self.assertFalse(ctx.exception.is_fatal)

    @override_settings(BREVO_API_KEY="")
    def test_missing_key_raises(self):
        with self.assertRaises(ImproperlyConfigured):
            BrevoClient()


# ---------- 4. Who may press the button ----------
class SendNotificationsViewTests(TestCase):
    def setUp(self):
        self.period = make_period()
        self.url = reverse("notifications:send_period_notifications", args=[self.period.pk])
        self.admin = make_user("admin@test.com", "admin")

    def test_get_is_not_allowed(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_student_cannot_send(self):
        self.client.force_login(make_user("s99@test.com", "student"))
        with mock.patch("notifications.views.notify_period_start") as job:
            response = self.client.post(self.url)
        job.assert_not_called()
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)

    def test_admin_can_send(self):
        self.client.force_login(self.admin)
        with mock.patch("notifications.views.notify_period_start") as job:
            # Use the REAL result class (not a Mock), so every field the view reads exists
            # with a correct default (e.g. invalid_now=0, invalid_students=[]).
            job.return_value = NotificationResult(eligible=1, sent_now=1, total_sent=1)
            response = self.client.post(self.url)
        job.assert_called_once()
        self.assertRedirects(response, reverse("manage_evaluations"), fetch_redirect_response=False)

    def test_admin_sees_invalid_email_message(self):
        from django.contrib.messages import get_messages
        self.client.force_login(self.admin)
        with mock.patch("notifications.views.notify_period_start") as job:
            job.return_value = NotificationResult(
                eligible=2, sent_now=1, total_sent=1, invalid_now=1, total_invalid=1,
                invalid_students=[("Juan Dela Cruz", "juan@example.com", "Placeholder email domain")])
            response = self.client.post(self.url)
        msgs = list(get_messages(response.wsgi_request))
        self.assertEqual(len(msgs), 1)                       # ONE short message, not three
        text = str(msgs[0])
        self.assertIn("1 of 2 students notified", text)
        self.assertIn("1 invalid email", text)
        self.assertIn(reverse("notifications:period_email_report", args=[self.period.pk]), text)

    def test_all_notified_shows_green_message(self):
        from django.contrib.messages import constants, get_messages
        self.client.force_login(self.admin)
        with mock.patch("notifications.views.notify_period_start") as job:
            job.return_value = NotificationResult(eligible=2, sent_now=2, total_sent=2)
            response = self.client.post(self.url)
        msgs = list(get_messages(response.wsgi_request))
        self.assertEqual([m.level for m in msgs], [constants.SUCCESS])

    def test_retry_from_report_returns_to_report(self):
        self.client.force_login(self.admin)
        with mock.patch("notifications.views.notify_period_start") as job:
            job.return_value = NotificationResult(eligible=1, sent_now=1, total_sent=1)
            response = self.client.post(self.url, {"return_to": "report"})
        self.assertRedirects(response, reverse("notifications:period_email_report", args=[self.period.pk]),
                             fetch_redirect_response=False)

    def test_inactive_period_is_refused(self):
        self.period.is_active = False
        self.period.save()
        self.client.force_login(self.admin)
        with mock.patch("notifications.views.notify_period_start") as job:
            self.client.post(self.url)
        job.assert_not_called()


# ---------- 5. The Mailjet messenger (HTTP is faked) ----------
MJ = dict(MAILJET_API_KEY="pub", MAILJET_SECRET_KEY="priv",
          MAILJET_SENDER_EMAIL="noreply@test.com", MAILJET_SENDER_NAME="Test", MAILJET_SANDBOX=True)


@override_settings(**MJ)
class MailjetClientTests(TestCase):
    def _response(self, status, json_data):
        resp = mock.Mock(status_code=status, text=str(json_data))
        resp.json.return_value = json_data
        return resp

    def test_success_returns_uuid_and_uses_sandbox(self):
        client = MailjetClient()
        ok = {"Messages": [{"Status": "success", "To": [{"Email": "a@test.com", "MessageUUID": "uuid-1", "MessageID": 7}]}]}
        with mock.patch.object(client.session, "post", return_value=self._response(200, ok)) as post:
            mid = client.send_email(to_email="a@test.com", to_name="A", subject="S", html="<p>x</p>", text="x")
        self.assertEqual(mid, "uuid-1")
        payload = post.call_args.kwargs["json"]
        self.assertIs(payload["SandboxMode"], True)
        self.assertEqual(payload["Messages"][0]["To"], [{"Email": "a@test.com", "Name": "A"}])
        self.assertEqual(client.session.auth, ("pub", "priv"))

    def test_bad_keys_are_fatal(self):
        client = MailjetClient()
        body = {"ErrorCode": "mj-0015", "ErrorMessage": "no valid credentials", "StatusCode": 401}
        with mock.patch.object(client.session, "post", return_value=self._response(401, body)):
            with self.assertRaises(EmailSendError) as ctx:
                client.send_email(to_email="a@test.com", to_name="A", subject="S", html="x")
        self.assertTrue(ctx.exception.is_fatal)

    def test_unverified_sender_is_fatal(self):
        client = MailjetClient()
        body = {"Messages": [{"Status": "error", "Errors": [
            {"ErrorCode": "send-0008", "StatusCode": 403, "ErrorMessage": "sender not authorized"}]}]}
        with mock.patch.object(client.session, "post", return_value=self._response(403, body)):
            with self.assertRaises(EmailSendError) as ctx:
                client.send_email(to_email="a@test.com", to_name="A", subject="S", html="x")
        self.assertTrue(ctx.exception.is_fatal)
        self.assertIn("send-0008", str(ctx.exception))

    def test_bad_recipient_is_not_fatal(self):
        client = MailjetClient()
        body = {"Messages": [{"Status": "error", "Errors": [
            {"ErrorCode": "mj-0013", "StatusCode": 400, "ErrorMessage": "not a valid email"}]}]}
        with mock.patch.object(client.session, "post", return_value=self._response(400, body)):
            with self.assertRaises(EmailSendError) as ctx:
                client.send_email(to_email="bad", to_name="A", subject="S", html="x")
        self.assertFalse(ctx.exception.is_fatal)

    @override_settings(MAILJET_SECRET_KEY="")
    def test_missing_secret_raises(self):
        with self.assertRaises(ImproperlyConfigured):
            MailjetClient()


@override_settings(**MJ, BREVO_API_KEY="k", BREVO_SENDER_EMAIL="noreply@test.com")
class ProviderSwitchTests(TestCase):
    @override_settings(EMAIL_PROVIDER="mailjet")
    def test_mailjet(self):
        self.assertIsInstance(get_email_client(), MailjetClient)

    @override_settings(EMAIL_PROVIDER="brevo")
    def test_brevo(self):
        self.assertIsInstance(get_email_client(), BrevoClient)

    @override_settings(EMAIL_PROVIDER="pigeon")
    def test_unknown(self):
        with self.assertRaises(ImproperlyConfigured):
            get_email_client()


# ---------- 6. Email address check (only valid emails are sent) ----------
@override_settings(EMAIL_CHECK_MX=False)
class CheckEmailTests(TestCase):
    def test_good_address(self):
        self.assertEqual(check_email("juan.delacruz@gmail.com"), (True, ""))

    def test_bad_formats(self):
        for bad in ["", None, "juan", "juan@", "@gmail.com", "juan@gmail", "juan @gmail.com", "juan@@gmail.com"]:
            ok, reason = check_email(bad)
            self.assertFalse(ok, bad)
            self.assertTrue(reason)

    def test_placeholder_domains(self):
        for bad in ["a@example.com", "a@school.test", "a@foo.invalid", "a@localhost"]:
            self.assertFalse(check_email(bad)[0], bad)

    @override_settings(EMAIL_CHECK_MX=True)
    def test_domain_without_mail_server(self):
        with mock.patch("notifications.validation.domain_accepts_mail", return_value=False):
            ok, reason = check_email("juan@gmial.co")
        self.assertFalse(ok)
        self.assertIn("gmial.co", reason)


@override_settings(EMAIL_CHECK_MX=False)
class InvalidEmailFlowTests(TestCase):
    def setUp(self):
        _, self.section, _ = make_school()
        self.good = make_user("good@test.com", "student", self.section)
        self.bad = make_user("bad@example.com", "student", self.section)  # placeholder domain
        self.period = make_period()

    def test_invalid_address_is_never_sent(self):
        fake = FakeEmailClient()
        result = notify_period_start(self.period, client=fake)
        self.assertEqual(fake.sent_to, ["good@test.com"])
        self.assertEqual((result.sent_now, result.invalid_now, result.total_invalid), (1, 1, 1))
        row = EvaluationNotification.objects.get(student=self.bad)
        self.assertEqual(row.status, Status.INVALID)
        self.assertEqual(row.attempts, 0)          # no API call was made
        self.assertIn("Placeholder", row.last_error)
        self.assertEqual(result.invalid_students[0][1], "bad@example.com")

    def test_fixed_address_is_sent_on_retry(self):
        notify_period_start(self.period, client=FakeEmailClient())
        self.bad.email = "fixed@test.com"           # admin corrects it in User Management
        self.bad.save()
        fake = FakeEmailClient()
        result = notify_period_start(self.period, client=fake)
        self.assertEqual(fake.sent_to, ["fixed@test.com"])   # good@ NOT emailed again
        self.assertEqual(result.total_invalid, 0)
        self.assertEqual(EvaluationNotification.objects.get(student=self.bad).status, Status.SENT)

    def test_still_invalid_stays_invalid_without_api_call(self):
        notify_period_start(self.period, client=FakeEmailClient())
        fake = FakeEmailClient()
        notify_period_start(self.period, client=fake)
        self.assertEqual(fake.sent_to, [])
        self.assertEqual(EvaluationNotification.objects.get(student=self.bad).status, Status.INVALID)

    def test_provider_says_invalid_recipient(self):
        class RejectsGood(FakeEmailClient):
            def send_email(self, *, to_email, **kw):
                raise EmailSendError("Mailjet 400 mj-0013: not a valid email", status_code=400, code="mj-0013")
        result = notify_period_start(self.period, client=RejectsGood())
        self.assertEqual(result.failed_now, 0)
        self.assertEqual(result.total_invalid, 2)   # bad@ by our check, good@ by the provider
        self.assertFalse(result.stopped_early)


# ---------- 7. Email Delivery Report page ----------
@override_settings(EMAIL_CHECK_MX=False)
class EmailReportTests(TestCase):
    def setUp(self):
        _, self.section, _ = make_school()
        self.good = make_user("good@test.com", "student", self.section)
        self.bad = make_user("bad@example.com", "student", self.section)
        self.period = make_period()
        notify_period_start(self.period, client=FakeEmailClient())
        self.late = make_user("late@test.com", "student", self.section)  # joined after the send
        self.admin = make_user("admin@test.com", "admin")
        self.url = reverse("notifications:period_email_report", args=[self.period.pk])

    def test_report_rows_and_counts(self):
        from .services import build_report
        report = build_report(self.period)
        self.assertEqual(report["counts"], {"invalid": 1, "failed": 0, "waiting": 1, "sent": 1})
        self.assertEqual([r["group"] for r in report["rows"]], ["invalid", "waiting", "sent"])  # problems first
        self.assertEqual(report["rows"][1]["email"], "late@test.com")

    def test_admin_sees_report(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "bad@example.com")
        self.assertContains(response, "late@test.com")
        self.assertContains(response, "Retry 2 students")

    def test_filter_by_status(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url + "?status=sent")
        self.assertContains(response, "good@test.com")
        self.assertNotContains(response, "bad@example.com")

    def test_student_cannot_see_report(self):
        self.client.force_login(self.good)
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)