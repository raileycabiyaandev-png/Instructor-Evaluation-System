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
#   AI_SENTIMENT_ENABLED  optional: set to false to skip the AI and keep the saved comment results
# The number rules at the top (MIN_RESPONSES ...) are changed here in this file.

import os

from django.conf import settings


def _get(name, default):
    return getattr(settings, name, default)


# --- Privacy / data rules (same idea as MIN_RESPONSES in users/views.py) ---
MIN_RESPONSES = 3          # fewer student responses than this -> nothing about comments is shown
MIN_COMMENTS = 3           # fewer usable comments than this -> no sentiment summary is shown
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


def ollama_url():
    return _get('AI_OLLAMA_URL', 'http://localhost:11434')


def ollama_model():
    return _get('AI_OLLAMA_MODEL', 'llama3.2')


def ollama_timeout():
    return _get('AI_OLLAMA_TIMEOUT', 180)   # seconds (a local model on a CPU can be slow)


def ollama_enabled():
    return _get('AI_OLLAMA_ENABLED', True)