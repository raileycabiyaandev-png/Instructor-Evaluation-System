# ai_insights/conf.py
#
# ALL the AI settings in ONE place.
# These can be changed in project/settings.py by adding the setting with the
# name shown in each function below (AI_GEMINI_MODEL, AI_SENTIMENT_NOTE,
# AI_OLLAMA_URL, AI_OLLAMA_MODEL, AI_OLLAMA_TIMEOUT, AI_OLLAMA_ENABLED).
# If you add nothing, the defaults below are used.
#
# Secret and server values come from ENVIRONMENT VARIABLES (never write them in a file):
#   AI_SENTIMENT_PROVIDER which AI labels the comments: gemini (default) or groq
#   GEMINI_API_KEY        the Google Gemini key (when the provider is gemini)
#   GEMINI_MODEL          optional: which Gemini model to use (see DEFAULT_GEMINI_MODEL below)
#   GROQ_API_KEY          the Groq key (when the provider is groq)
#   GROQ_MODEL            optional: which Groq model to use (see DEFAULT_GROQ_MODEL below)
#   AI_TEXT_PROVIDER      who WRITES the summaries: ollama or groq (see text_provider() below)
#   GROQ_TEXT_MODEL       optional: a different Groq model for writing (default: GROQ_MODEL)
#   AI_SUMMARY_LANGUAGE   optional: english (default) or tagalog, for the comment summary text
#   AI_MIN_COMMENTS       optional: fewest usable comments for a summary (default 3)
#   AI_MIN_FEEDBACK_RESPONSES  optional: fewest student responses for a comment summary (default 3)
#   AI_SENTIMENT_ENABLED  optional: set to false to skip the AI and keep the saved comment results
# The number rules at the top (MIN_RESPONSES ...) are changed here in this file.

import os

from django.conf import settings


def _get(name, default):
    return getattr(settings, name, default)


def _int_env(name, default, minimum=1):
    # A whole number from an environment variable. A missing or bad value gives the default.
    try:
        value = int(os.environ.get(name, '').strip() or default)
    except ValueError:
        value = default
    return max(minimum, value)


# --- Privacy / data rules (same idea as MIN_RESPONSES in users/views.py) ---
MIN_RESPONSES = 3          # fewer student responses than this -> nothing about comments is shown
MIN_COMMENTS = _int_env('AI_MIN_COMMENTS', 3)   # fewer usable comments than this -> no summary is shown
# Fewer student responses than this -> the comment summary stays hidden (anonymity). This is only for
# the comment summary. The forecast keeps using MIN_RESPONSES above. Set AI_MIN_FEEDBACK_RESPONSES=1
# on the server to summarise even a single response (a teacher could then guess who wrote it).
MIN_FEEDBACK_RESPONSES = _int_env('AI_MIN_FEEDBACK_RESPONSES', 3)
MIN_THEME_MENTIONS = 2     # a theme must come from at least this many comments

# --- Forecast rules ---
MIN_PERIODS = 4            # finished periods needed (3 to learn from + at least 1 to test on)
MIN_TRAIN = 3              # smallest number of past periods a test model may learn from
LOW_RELIABILITY_BELOW = 6  # fewer periods than this -> forecast is marked "low reliability"
STEADY_BAND = 0.05         # predicted change smaller than this is called "steady"

# A forecast is shown only if its OWN test error (average miss in the walk-forward test)
# is not bigger than this many points (on the 1-5 scale). Above it, no prediction is shown.
# Can be changed in settings.py with AI_MAX_VALIDATION_MAE.
DEFAULT_MAX_VALIDATION_MAE = 0.6

# Version of the forecasting method. Change it when the method changes, so old saved
# forecasts are recomputed and every page can say which version made them.
FORECAST_MODEL_VERSION = 'forecast-v3'

# Gemini model used to label comments. "-latest" names follow Google's newest small model, so
# the name keeps working when Google retires an old one. If Google refuses this name (error 404),
# set the environment variable GEMINI_MODEL to a name that sentiment.list_models() prints.
DEFAULT_GEMINI_MODEL = 'gemini-flash-lite-latest'

# Groq model used when AI_SENTIMENT_PROVIDER=groq. If Groq says it does not know the name,
# set GROQ_MODEL to a name that sentiment.list_models() prints.
DEFAULT_GROQ_MODEL = 'openai/gpt-oss-20b'

# A run that says "running" for longer than this is treated as stopped (server restart, crash).
STALE_RUN_MINUTES = 30


def max_validation_mae():
    return _get('AI_MAX_VALIDATION_MAE', DEFAULT_MAX_VALIDATION_MAE)


def run_in_background():
    # True: the "Generate AI Analysis" button starts the work in a background thread and the page
    # shows progress. False: it runs inside the request (used by the tests and the command).
    return _get('AI_RUN_IN_BACKGROUND', True)


def sentiment_provider():
    # Which outside AI labels the comments. "gemini" (Google) or "groq".
    return os.environ.get('AI_SENTIMENT_PROVIDER', 'gemini').strip().lower() or 'gemini'


def gemini_api_key():
    # Secret. Only from the environment (Render > Environment, or your terminal). Never commit it.
    return os.environ.get('GEMINI_API_KEY', '').strip()


def groq_api_key():
    # Secret. Only from the environment. Never commit it.
    return os.environ.get('GROQ_API_KEY', '').strip()


def sentiment_api_key():
    return groq_api_key() if sentiment_provider() == 'groq' else gemini_api_key()


def sentiment_model_name():
    # The model that labels comments positive / neutral / negative.
    # This name is saved with every result, so changing the model re-labels the comments next run.
    if sentiment_provider() == 'groq':
        return os.environ.get('GROQ_MODEL', '').strip() or _get('AI_GROQ_MODEL', DEFAULT_GROQ_MODEL)
    return os.environ.get('GEMINI_MODEL', '').strip() or _get('AI_GEMINI_MODEL', DEFAULT_GEMINI_MODEL)


def sentiment_enabled():
    # Set the environment variable AI_SENTIMENT_ENABLED=false to skip the AI (saved comment
    # results are kept). Leave it out, or set it to true, to let the AI label new comments.
    return os.environ.get('AI_SENTIMENT_ENABLED', 'true').strip().lower() not in ('0', 'false', 'no', 'off')


def sentiment_note():
    # Shown to teachers under the comment summary. If you change the model, change this note too.
    who = "Groq's Llama AI" if sentiment_provider() == 'groq' else "Google's Gemini AI"
    return _get(
        'AI_SENTIMENT_NOTE',
        f"Each comment is labelled positive, neutral or negative by {who}. "
        "It can make mistakes, especially with sarcasm, very short comments, or mixed "
        "Tagalog-English slang, so treat the counts as a guide, not an exact measure.",
    )


def text_provider():
    # Who WRITES the summaries and advice (the labels come from sentiment_provider() above).
    #   "ollama": a local Ollama server (your laptop).  "groq": the Groq web service (Render).
    # If AI_TEXT_PROVIDER is not set, Groq is used when Groq labels the comments and its key is set.
    chosen = os.environ.get('AI_TEXT_PROVIDER', '').strip().lower()
    if chosen in ('ollama', 'groq'):
        return chosen
    return 'groq' if sentiment_provider() == 'groq' and groq_api_key() else 'ollama'


def summary_language():
    # Language of the AI-written comment summary. Comments are understood in English, Filipino
    # (Tagalog) and Taglish whatever this is set to.
    return 'tagalog' if os.environ.get('AI_SUMMARY_LANGUAGE', '').strip().lower() in ('tagalog', 'filipino', 'fil') else 'english'


def ollama_url():
    return _get('AI_OLLAMA_URL', 'http://localhost:11434')


def ollama_model():
    # The name of the model that WRITES text. Kept as "ollama_model" so other files need no change,
    # but it is the Groq model when text_provider() is "groq".
    if text_provider() == 'groq':
        return (os.environ.get('GROQ_TEXT_MODEL', '').strip() or os.environ.get('GROQ_MODEL', '').strip()
                or _get('AI_GROQ_MODEL', DEFAULT_GROQ_MODEL))
    return _get('AI_OLLAMA_MODEL', 'llama3.2')


def ollama_timeout():
    return _get('AI_OLLAMA_TIMEOUT', 180)   # seconds (a local model on a CPU can be slow)


def ollama_enabled():
    # Groq has no on/off switch here: it works when its key is set (see ollama.status()).
    return True if text_provider() == 'groq' else _get('AI_OLLAMA_ENABLED', True)