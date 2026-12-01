# ai_insights/models.py
from django.conf import settings
from django.db import models
from django.utils import timezone

from evaluation.models import Evaluation, EvaluationPeriod


class ForecastResult(models.Model):

    STATUS_OK = 'ok'
    STATUS_BASELINE = 'baseline' 
    STATUS_INSUFFICIENT = 'insufficient'
    STATUS_UNRELIABLE = 'unreliable'     
    STATUS_ERROR = 'error'
    STATUS_CHOICES = (
        (STATUS_OK, 'Forecast made'),
        (STATUS_BASELINE, 'Baseline only'),
        (STATUS_INSUFFICIENT, 'Not enough data'),
        (STATUS_UNRELIABLE, 'Not reliable enough'),
        (STATUS_ERROR, 'Error'),
    )

    instructor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='ai_forecasts', limit_choices_to={'role': 'instructor'},
    )
   
    based_on_period = models.ForeignKey(
        EvaluationPeriod, on_delete=models.CASCADE,
        null=True, blank=True, related_name='ai_forecasts',
    )
    target_label = models.CharField(max_length=120, blank=True)

    target = models.JSONField(default=dict, blank=True)

    data_quality = models.JSONField(default=dict, blank=True)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES)
    message = models.TextField(blank=True)

    predicted_overall = models.FloatField(null=True, blank=True)
    range_low = models.FloatField(null=True, blank=True)
    range_high = models.FloatField(null=True, blank=True)

    predicted_categories = models.JSONField(default=dict, blank=True)

    history = models.JSONField(default=list, blank=True)
    periods_used = models.PositiveSmallIntegerField(default=0)

    model_name = models.CharField(max_length=60, blank=True)  
    validation_mae = models.FloatField(null=True, blank=True)
    baseline_mae = models.FloatField(null=True, blank=True)   
    validation_steps = models.PositiveSmallIntegerField(default=0)
    reliability = models.CharField(max_length=20, blank=True)    
    library_version = models.CharField(max_length=60, blank=True)
 
    model_version = models.CharField(max_length=30, blank=True)
 
    backtest = models.JSONField(default=list, blank=True)

    input_hash = models.CharField(max_length=64, blank=True)
    generated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-generated_at']
        constraints = [
            models.UniqueConstraint(
                fields=['instructor', 'based_on_period'],
                name='ai_one_forecast_per_instructor_period',
            ),
        ]

    def __str__(self):
        return f"Forecast {self.instructor} ({self.status})"


class CommentSentiment(models.Model):

    LABEL_CHOICES = (
        ('positive', 'Positive'),
        ('neutral', 'Neutral'),
        ('negative', 'Negative'),
    )

    evaluation = models.OneToOneField(
        Evaluation, on_delete=models.CASCADE, related_name='ai_sentiment',
    )
    label = models.CharField(max_length=10, choices=LABEL_CHOICES)
    confidence = models.FloatField()
    model_name = models.CharField(max_length=120)
    analyzed_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"{self.label} ({self.confidence:.2f})"


class FeedbackSummary(models.Model):

    SOURCE_RULE = 'rule'
    SOURCE_OLLAMA = 'ollama'
    SOURCE_CHOICES = (
        (SOURCE_RULE, 'Rule-based text'),
        (SOURCE_OLLAMA, 'AI-written text (Ollama)'),
    )

    instructor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='ai_feedback_summaries', limit_choices_to={'role': 'instructor'},
    )
    period = models.ForeignKey(
        EvaluationPeriod, on_delete=models.CASCADE, related_name='ai_feedback_summaries',
    )

    n_responses = models.PositiveIntegerField(default=0)
    n_comments = models.PositiveIntegerField(default=0) 
    n_analyzed = models.PositiveIntegerField(default=0)
    n_skipped = models.PositiveIntegerField(default=0)    
    positive = models.PositiveIntegerField(default=0)
    neutral = models.PositiveIntegerField(default=0)
    negative = models.PositiveIntegerField(default=0)

    hidden = models.BooleanField(default=True)
    hidden_reason = models.CharField(max_length=200, blank=True)

    themes = models.JSONField(default=list, blank=True)

    subthemes = models.JSONField(default=list, blank=True)

    positive_points = models.JSONField(default=list, blank=True)
    negative_points = models.JSONField(default=list, blank=True)

    summary_text = models.TextField(blank=True)
    summary_source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default=SOURCE_RULE)
    llm_model = models.CharField(max_length=120, blank=True)
    sentiment_model = models.CharField(max_length=120, blank=True)

    input_hash = models.CharField(max_length=64, blank=True)
    generated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-generated_at']
        constraints = [
            models.UniqueConstraint(
                fields=['instructor', 'period'], name='ai_one_summary_per_instructor_period',
            ),
        ]

    def __str__(self):
        return f"Feedback summary {self.instructor} / {self.period}"


class Suggestion(models.Model):

    SOURCE_CHOICES = FeedbackSummary.SOURCE_CHOICES
    PRIORITY_CHOICES = (
        ('high', 'Needs attention'),
        ('medium', 'Can improve'),
        ('low', 'Small idea'),
        ('strength', 'Strength'),
    )

    instructor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='ai_suggestions', limit_choices_to={'role': 'instructor'},
    )
    period = models.ForeignKey(
        EvaluationPeriod, on_delete=models.CASCADE, related_name='ai_suggestions',
    )
    category = models.CharField(max_length=40)     
    category_label = models.CharField(max_length=60)
    priority = models.CharField(max_length=10, choices=PRIORITY_CHOICES)
    text = models.TextField()
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES)
    
    evidence = models.JSONField(default=dict, blank=True)
    llm_model = models.CharField(max_length=120, blank=True)
    generated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['source', 'id']

    def __str__(self):
        return f"{self.category_label}: {self.priority}"


class AnalysisRun(models.Model):

    STATUS_RUNNING = 'running'
    STATUS_COMPLETED = 'completed'
    STATUS_COMPLETED_ERRORS = 'completed_errors'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = (
        (STATUS_RUNNING, 'Running'),
        (STATUS_COMPLETED, 'Completed'),
        (STATUS_COMPLETED_ERRORS, 'Completed with some errors'),
        (STATUS_FAILED, 'Failed'),
    )
    RELEASED = (STATUS_COMPLETED, STATUS_COMPLETED_ERRORS)

    TRIGGER_CHOICES = (
        ('manual', 'Administrator pressed the button'),
        ('command', 'Terminal command'),
        ('auto', 'Automatic (scheduled command)'),
    )

    period = models.ForeignKey(EvaluationPeriod, on_delete=models.CASCADE, related_name='ai_runs')
    version = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_RUNNING)
    trigger = models.CharField(max_length=10, choices=TRIGGER_CHOICES, default='manual')
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='ai_runs_started',
    )
    regenerate = models.BooleanField(default=False)
    use_llm = models.BooleanField(default=False)

    engine_version = models.CharField(max_length=30, blank=True)  
    data_fingerprint = models.CharField(max_length=64, blank=True)   

    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    total_instructors = models.PositiveIntegerField(default=0)
    processed = models.PositiveIntegerField(default=0)
    failed = models.PositiveIntegerField(default=0)
    skipped = models.PositiveIntegerField(default=0)
    message = models.TextField(blank=True)

    errors = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ['-started_at']
        constraints = [
            models.UniqueConstraint(fields=['period', 'version'], name='ai_run_version_per_period'),
  
            models.UniqueConstraint(
                fields=['status'], condition=models.Q(status='running'),
                name='ai_only_one_running_run',
            ),
        ]

    def __str__(self):
        return f"Analysis v{self.version} of {self.period} ({self.status})"

    @property
    def is_running(self):
        return self.status == self.STATUS_RUNNING

    @property
    def is_released(self):
        return self.status in self.RELEASED

    @property
    def percent(self):
        if not self.total_instructors:
            return 100 if not self.is_running else 0
        return min(100, round((self.processed + self.failed) / self.total_instructors * 100))

class AlertSettings(models.Model):

    low_score = models.FloatField(default=3.5)          
    score_drop = models.FloatField(default=0.3)       
    falling_periods = models.PositiveSmallIntegerField(default=2)
    forecast_low = models.FloatField(default=3.5)       
    forecast_drop = models.FloatField(default=0.3)       
    negative_share = models.PositiveSmallIntegerField(default=40)  
    category_low = models.FloatField(default=3.0)     
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name='+')

    @classmethod
    def get(cls):
        row, _ = cls.objects.get_or_create(pk=1)
        return row

    def __str__(self):
        return "Alert thresholds"


class Alert(models.Model):
    KIND_CHOICES = (
        ('low_score', 'Low score'),
        ('score_drop', 'Score dropped'),
        ('falling', 'Falling for several periods'),
        ('forecast_low', 'Low forecast'),
        ('forecast_drop', 'Forecast drop'),
        ('negative_feedback', 'Many negative comments'),
        ('category_low', 'Low category'),
    )
    SEVERITY_CHOICES = (('high', 'High'), ('medium', 'Medium'), ('low', 'Low'))
    STATUS_CHOICES = (('new', 'New'), ('reviewed', 'Reviewed'), ('resolved', 'Resolved'))

    instructor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                   related_name='ai_alerts', limit_choices_to={'role': 'instructor'})
    period = models.ForeignKey(EvaluationPeriod, on_delete=models.CASCADE, related_name='ai_alerts')
    kind = models.CharField(max_length=24, choices=KIND_CHOICES)
    severity = models.CharField(max_length=8, choices=SEVERITY_CHOICES, default='medium')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='new')
    title = models.CharField(max_length=160)
    message = models.TextField()
    evidence = models.JSONField(default=dict, blank=True)   
    note = models.TextField(blank=True)                     
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name='+')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    run = models.ForeignKey(AnalysisRun, null=True, blank=True, on_delete=models.SET_NULL, related_name='alerts')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['instructor', 'period', 'kind'], name='ai_alert_once')]
        indexes = [models.Index(fields=['status', 'severity'])]
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.get_kind_display()} · {self.instructor_id} · {self.period_id}"


class InstructorNotice(models.Model):
    KIND_CHOICES = (('ready', 'Analysis ready'), ('up', 'Score went up'), ('down', 'Score went down'))

    instructor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                   related_name='ai_notices', limit_choices_to={'role': 'instructor'})
    period = models.ForeignKey(EvaluationPeriod, on_delete=models.CASCADE, related_name='ai_notices')
    kind = models.CharField(max_length=8, choices=KIND_CHOICES)
    title = models.CharField(max_length=160)
    message = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['instructor', 'period', 'kind'], name='ai_notice_once')]
        ordering = ['-created_at', '-id']

class ReportLog(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='+')
    kind = models.CharField(max_length=20)  
    fmt = models.CharField(max_length=4)     
    title = models.CharField(max_length=200)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at', '-id']


class SchoolInsight(models.Model):
    
    SOURCE_CHOICES = (('ollama', 'AI (Ollama)'), ('rule', 'Rule-based'))

    period = models.OneToOneField(EvaluationPeriod, on_delete=models.CASCADE, related_name='ai_school_insight')
    run = models.ForeignKey(AnalysisRun, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    summary_text = models.TextField(blank=True)
    summary_source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default='rule')
    strengths = models.JSONField(default=list, blank=True)    
    weaknesses = models.JSONField(default=list, blank=True)   
    suggestions = models.JSONField(default=list, blank=True)  
    facts = models.JSONField(default=dict, blank=True)    
    llm_model = models.CharField(max_length=120, blank=True)
    generated_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"School insight {self.period}"