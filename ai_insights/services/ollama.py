# ai_insights/services/ollama.py
#
# Small client that asks an AI to WRITE text. Two writers are supported (see conf.text_provider):
#   ollama  a LOCAL Ollama server (https://ollama.com). The text never leaves your computer.
#   groq    the Groq web service (used on Render, where Ollama cannot run). The scrubbed comment
#           text is sent to Groq over the internet.
# The names ollama.* and 'ollama' (saved in the database) are kept so nothing else has to change,
# even when Groq writes the text.
#
# The AI WRITES text only. It never decides scores, forecasts or sentiment.
#   1. summarize_comments()  -> a detailed summary of what students wrote + liked + want improved
#   2. recommend()           -> a short recommendation for each category
#
# What changed in this version:
#   * Summaries are longer and more detailed (4 to 7 sentences) and use the real score facts.
#   * Each comment is sent WITH its sentiment label, so the AI does not have to guess the mood.
#   * When there are more comments than the limit, a fair spread is chosen (not just A-to-M).
#   * New check: a summary that says the opposite of the real counts is rejected.
#   * One retry when the first answer fails a quality check (not when Ollama is down).
#
# Safety, in this order:
#   * Comments are cleaned first (e-mails, web links, phone numbers removed), put in a fixed order
#     (so the order of sending says nothing) and never saved by this file.
#   * The answer must be JSON in a fixed shape. Anything else is rejected.
#   * Every number in the answer must exist in the facts we gave.
#   * An answer that copies a long piece of one comment is rejected (keeps students anonymous).
#   * A rejected answer is never shown. The caller uses the rule-based text instead.

import hashlib
import json
import re
import time
import urllib.error
import urllib.request

import requests

from .. import conf
from .data import CATEGORIES


class OllamaUnavailable(Exception):
    """Ollama is off, slow, or answered badly. The caller falls back to rule text."""


class OllamaRejected(OllamaUnavailable):
    """Ollama answered, but the answer failed a quality check. Safe to try once more."""


# ─────────────────────────────────────────────
# Low level: talk to Ollama
# ─────────────────────────────────────────────
def _post(path, payload, timeout=None):
    request = urllib.request.Request(
        conf.ollama_url().rstrip('/') + path,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout or conf.ollama_timeout()) as response:
            return json.loads(response.read().decode('utf-8'))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise OllamaUnavailable(f"Ollama could not be reached ({type(exc).__name__}).") from exc


def generate(prompt, system=None, as_json=False, max_tokens=300):
    """Send one prompt, return the text. Raises OllamaUnavailable on any problem."""
    if not conf.ollama_enabled():
        raise OllamaUnavailable("Ollama is switched off in settings.")
    if conf.text_provider() == 'groq':
        return _groq_generate(prompt, system, as_json, max_tokens)

    payload = {
        'model': conf.ollama_model(),
        'prompt': prompt,
        'stream': False,
        'options': {'temperature': 0.2, 'num_predict': max_tokens},
    }
    if system:
        payload['system'] = system
    if as_json:
        payload['format'] = 'json'

    body = _post('/api/generate', payload)
    text = str(body.get('response', '')).strip()
    if not text:
        raise OllamaUnavailable("Ollama returned an empty answer.")
    return text


GROQ_URL = 'https://api.groq.com/openai/v1/chat/completions'
GROQ_TIMEOUT = (10, 90)         # seconds: (to connect, to wait for the answer)
GROQ_RETRY_WAITS = (5, 15)      # seconds to wait before trying again when Groq is busy
GROQ_MIN_TOKENS = 4096          # "thinking" models use part of this before they write the answer


def _groq_generate(prompt, system, as_json, max_tokens):
    """Same job as generate(), but asks Groq. Raises OllamaUnavailable on any problem.
    The message never contains the API key."""
    key = conf.groq_api_key()
    if not key:
        raise OllamaUnavailable("The Groq API key is not set (GROQ_API_KEY).")
    messages = ([{'role': 'system', 'content': system}] if system else [])
    messages.append({'role': 'user', 'content': prompt})
    body = {'model': conf.ollama_model(), 'messages': messages, 'temperature': 0.2,
            'max_tokens': max(max_tokens, GROQ_MIN_TOKENS)}
    if as_json:
        body['response_format'] = {'type': 'json_object'}
    headers = {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json',
               'User-Agent': 'TeacherEvaluationSystem/1.0'}

    waits = list(GROQ_RETRY_WAITS)
    while True:
        try:
            response = requests.post(GROQ_URL, headers=headers, json=body, timeout=GROQ_TIMEOUT)
        except requests.RequestException as exc:
            if waits:
                time.sleep(waits.pop(0))
                continue
            raise OllamaUnavailable(f"Groq could not be reached ({type(exc).__name__}).") from exc
        if response.status_code == 200:
            break
        if response.status_code in (429, 500, 502, 503, 504) and waits:
            time.sleep(waits.pop(0))
            continue
        raise OllamaUnavailable(f"Groq did not accept the request (HTTP {response.status_code}).")

    try:
        choice = response.json()['choices'][0]
        text = str(choice['message']['content'] or '').strip()
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise OllamaUnavailable("Groq sent an answer that could not be read.") from exc
    if choice.get('finish_reason') == 'length':
        raise OllamaRejected("Groq's answer was cut short.")       # safe to try once more
    if not text:
        raise OllamaUnavailable("Groq returned an empty answer.")
    return text


def status():

    model = conf.ollama_model()
    if conf.text_provider() == 'groq':
        if not conf.groq_api_key():
            return {'state': 'no_model', 'model': model, 'text': 'Groq key is not set (GROQ_API_KEY)'}
        return {'state': 'ready', 'model': model, 'text': f'Groq AI ready ({model})'}
    if not conf.ollama_enabled():
        return {'state': 'off', 'model': model, 'text': 'Ollama is switched off'}
    try:
        request = urllib.request.Request(conf.ollama_url().rstrip('/') + '/api/tags', method='GET')
        with urllib.request.urlopen(request, timeout=2) as response:
            body = json.loads(response.read().decode('utf-8'))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return {'state': 'down', 'model': model, 'text': 'Ollama is not running'}
    names = [str(m.get('name', '')) for m in body.get('models', []) if isinstance(m, dict)]
    wanted = model.split(':')[0]
    if not any(n == model or n.split(':')[0] == wanted for n in names):
        return {'state': 'no_model', 'model': model, 'text': f'Model "{model}" is not installed'}
    return {'state': 'ready', 'model': model, 'text': f'Ollama ready ({model})'}


def numbers_are_supported(text, facts):

    allowed = set(re.findall(r'\d+(?:\.\d+)?', facts)) | {'1', '2', '3', '4', '5'}
    return all(found in allowed for found in re.findall(r'\d+(?:\.\d+)?', text))


_EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
_URL = re.compile(r'(?:https?://|www\.)\S+', re.IGNORECASE)
_PHONE = re.compile(r'\+?\d[\d\s().-]{6,}\d')
_HANDLE = re.compile(r'(?<!\w)@\w+')


def scrub(text):

    for pattern in (_EMAIL, _URL, _PHONE, _HANDLE):
        text = pattern.sub(' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def _words(text):
    return re.findall(r"[a-z0-9']+", text.lower())


def copies_a_comment(answer, comments, window=7):

    grams = set()
    for c in comments:
        w = _words(c)
        for i in range(len(w) - window + 1):
            grams.add(tuple(w[i:i + window]))
    a = _words(answer)
    return any(tuple(a[i:i + window]) in grams for i in range(len(a) - window + 1))


def _parse_json(text):
    try:
        data = json.loads(text)
    except ValueError:
        match = re.search(r'\{.*\}', text, re.DOTALL)
        if not match:
            raise OllamaRejected("The AI answer was not JSON.")
        try:
            data = json.loads(match.group(0))
        except ValueError as exc:
            raise OllamaRejected("The AI answer was not valid JSON.") from exc
    if not isinstance(data, dict):
        raise OllamaRejected("The AI answer had the wrong shape.")
    return data


def _clean_text(value, limit):
    if not isinstance(value, str):
        raise OllamaRejected("The AI answer had a field of the wrong type.")
    return re.sub(r'\s+', ' ', value).strip()[:limit]


def _clean_points(value, limit_each=200, limit_count=6):
    if value in (None, ''):
        return []
    if not isinstance(value, list):
        raise OllamaRejected("The AI answer had a list of the wrong type.")
    out = []
    for item in value:
        if isinstance(item, str) and item.strip():
            out.append(_clean_text(item, limit_each))
    return out[:limit_count]


# ─────────────────────────────────────────────
# 1. Feedback summary
# ─────────────────────────────────────────────
def _summary_system(n_comments):
    """The instructions for the summary. Few comments -> a short summary (we never pad it)."""
    if conf.summary_language() == 'tagalog':
        language = ("Write the summary and the points in simple, natural Filipino (Tagalog). "
                    "Everyday school words such as 'score' may stay in English. ")
    else:
        language = "Write in simple English, even if comments are in Filipino. "
    if n_comments >= 5:
        shape = ("The summary must have 5 to 7 sentences: (1) the general mood with the comment counts, "
                 "(2) the overall score and how it changed, if the facts give it, (3) what students liked, "
                 "(4) what students want improved, (5) how this fits the strongest and weakest categories, if the facts give them, "
                 "and (6) one closing sentence with a practical next step. Skip a part when the facts have nothing for it. ")
    else:
        shape = ("There are only a few comments, so the summary must have 2 or 3 sentences: "
                 "the general mood with the comment counts, what students liked or want improved, "
                 "and one practical next step. Say only what the comments say. Do not add anything to make it longer. ")
    return (
        "You summarise anonymous student comments about a teacher, for the teacher and the school administrator. "
        "Use ONLY what the comments and the facts say. Never invent anything. Never guess who wrote a comment. "
        "Never quote a comment word for word. "
        "Comments may be written in English, in Filipino (Tagalog), or in a mix of both (Taglish). "
        "Understand all of them. "
        + language +
        "Each comment starts with a label in brackets: [positive], [neutral] or [negative]. Trust the facts for counts. "
        "Use only numbers that appear in the facts. Do not calculate percentages or new numbers. "
        + shape +
        "Answer with JSON only, in this exact shape: "
        '{"summary": "the summary", "positive_points": ["..."], "negative_points": ["..."]}. '
        "positive_points are things students liked. negative_points are things students want improved. "
        "Each point is one short sentence. Use an empty list when there is nothing for it."
    )


SUMMARY_SYSTEM = _summary_system(10)        # kept for anything that still imports it

MAX_COMMENTS = 80
GROQ_MAX_COMMENTS = 50          # a web service has a limit on tokens per minute, so send fewer
MAX_COMMENT_CHARS = 300
MIN_SENTENCES = 4
SUMMARY_LIMIT = 1600


def _max_comments():
    return GROQ_MAX_COMMENTS if conf.text_provider() == 'groq' else MAX_COMMENTS


def _pick_comments(comments, labels):
    """Clean the comments, remove duplicates, choose a fair spread, then put them in a fixed order."""
    unique = {}
    for i, raw in enumerate(comments):
        text = scrub(raw)[:MAX_COMMENT_CHARS]
        if text:
            label = labels[i] if labels is not None and i < len(labels) else None
            unique[text] = label
    items = list(unique.items())
    limit = _max_comments()
    if len(items) > limit:
        # Not "the first N in alphabetical order": pick by a stable hash so every letter has a chance.
        items.sort(key=lambda kv: hashlib.md5(kv[0].encode('utf-8')).hexdigest())
        items = items[:limit]
    items.sort(key=lambda kv: kv[0])
    return items


def _counts_in(facts):
    out = {}
    for key in ('positive', 'neutral', 'negative'):
        m = re.search(rf'{key} comments?: (\d+)', facts, re.IGNORECASE)
        if m:
            out[key] = int(m.group(1))
    return out


_SAYS_NEGATIVE = re.compile(r'(mostly|largely|overwhelmingly|mainly)\s+(negative|critical|unfavou?rable)', re.I)
_SAYS_POSITIVE = re.compile(r'(mostly|largely|overwhelmingly|mainly)\s+(positive|favou?rable|encouraging)', re.I)


def _contradicts_counts(text, facts):
    """True when the text describes the mood the opposite way from the real counts."""
    c = _counts_in(facts)
    total = c.get('positive', 0) + c.get('neutral', 0) + c.get('negative', 0)
    if total == 0:
        return False
    pos, neg = c.get('positive', 0), c.get('negative', 0)
    if pos / total >= 0.6 and _SAYS_NEGATIVE.search(text):
        return True
    if neg / total >= 0.5 and neg > pos and _SAYS_POSITIVE.search(text):
        return True
    return False


def _check_text(text, facts, cleaned):
    if not numbers_are_supported(text, facts):
        raise OllamaRejected("The AI text had numbers that are not in the facts, so it was rejected.")
    if copies_a_comment(text, cleaned):
        raise OllamaRejected("The AI text copied a comment, so it was rejected.")
    if _EMAIL.search(text) or _URL.search(text):
        raise OllamaRejected("The AI text had a link or e-mail, so it was rejected.")


def _summary_once(prompt, facts, cleaned, system, min_sentences):
    data = _parse_json(generate(prompt, system=system, as_json=True, max_tokens=900))

    summary = _clean_text(data.get('summary', ''), SUMMARY_LIMIT)
    positive = _clean_points(data.get('positive_points'))
    negative = _clean_points(data.get('negative_points'))
    if len(summary) < 25:
        raise OllamaRejected("The AI summary was empty or too short.")
    if len(re.findall(r'[.!?](?:\s|$)', summary)) < min_sentences:
        raise OllamaRejected(f"The AI summary had fewer than {min_sentences} sentences.")
    if _contradicts_counts(summary, facts):
        raise OllamaRejected("The AI summary described the mood the opposite way from the real counts.")

    counts = _counts_in(facts)
    if counts.get('positive') == 0:
        positive = []
    if counts.get('negative') == 0:
        negative = []

    for text in [summary, *positive, *negative]:
        _check_text(text, facts, cleaned)
    return {'summary': summary, 'positive_points': positive, 'negative_points': negative}


def summarize_comments(comments, facts, labels=None):
    """comments: list of comment texts. labels: optional list of 'positive'/'neutral'/'negative',
    in the same order as comments."""
    items = _pick_comments(comments, labels)
    if not items:
        raise OllamaUnavailable("No comment was left after cleaning.")
    cleaned = [text for text, _ in items]

    listing = "\n".join(f"- [{label}] {text}" if label else f"- {text}" for text, label in items)
    prompt = (
        f"Facts (computed by the system, they are correct):\n{facts}\n\n"
        f"Anonymous student comments:\n{listing}\n\n"
        "Write the JSON now."
    )

    system = _summary_system(len(items))
    min_sentences = MIN_SENTENCES if len(items) >= 5 else 2
    last_error = None
    for _attempt in range(2):                 # one retry, only for quality failures
        try:
            return _summary_once(prompt, facts, cleaned, system, min_sentences)
        except OllamaRejected as exc:
            last_error = exc
    raise last_error


# ─────────────────────────────────────────────
# 2. Recommendations per category
# ─────────────────────────────────────────────
RECOMMEND_SYSTEM = (
    "You are a helpful teaching coach. Write short, kind, practical advice for a teacher. "
    "Use ONLY the facts you are given for each category. Never invent numbers or events. "
    "Each category text is 2 to 4 sentences. Speak about that category only. "
    "Every category text must be different: name that category's own score, change or topics, and never reuse a sentence. "
    "If the facts list student topics, base the advice on those topics and give one concrete action. "
    "If a category is a strength, congratulate briefly and do not suggest a fix. "
    "Answer with JSON only, in this exact shape: "
    '{"overall": "2 to 3 sentences", "categories": {"<key>": "advice", ...}}. '
    "Use the exact keys you are given."
)


_SHORT_NAMES = {
    'teaching_competence': ('teaching competence',),
    'communication_clarity': ('communication skills',),
    'classroom_management': (),
    'student_engagement_support': ('student engagement',),
    'professionalism_reliability': ('punctuality', 'professionalism'),
}


def recommend(facts, category_keys):

    prompt = (
        f"Facts (the only information you may use):\n{facts}\n\n"
        f"Write advice for these keys: {', '.join(category_keys)}.\nWrite the JSON now."
    )
    data = _parse_json(generate(prompt, system=RECOMMEND_SYSTEM, as_json=True, max_tokens=900))

    labels = dict(CATEGORIES)
    result, seen = {}, set()
    raw = data.get('categories')
    if not isinstance(raw, dict):
        raise OllamaRejected("The AI answer had no categories.")
    for key in category_keys:
        value = raw.get(key)
        if not isinstance(value, str):
            continue
        text = _clean_text(value, 600)
        if len(text) < 20 or not numbers_are_supported(text, facts):
            continue

        others = [name for k, lab in labels.items() if k != key for name in (lab, *_SHORT_NAMES.get(k, ()))]
        if any(name.lower() in text.lower() for name in others):
            continue
        norm = re.sub(r'\W+', ' ', text.lower()).strip()
        if norm in seen:
            continue
        seen.add(norm)
        result[key] = text

    overall = ''
    if isinstance(data.get('overall'), str):
        candidate = _clean_text(data['overall'], 600)
        if len(candidate) >= 20 and numbers_are_supported(candidate, facts):
            overall = candidate
    if not result and not overall:
        raise OllamaRejected("None of the AI texts passed the safety checks.")
    return {'overall': overall, 'categories': result}


# ─────────────────────────────────────────────
# 3. School-wide overview  (unchanged)
# ─────────────────────────────────────────────
SCHOOL_SYSTEM = (
    "You write a short school-wide report about teaching evaluations for the school administrator. "
    "Use ONLY the facts you are given. Never invent numbers, names or events. Never mention a single instructor. "
    "Write in simple English. Answer with JSON only, in this exact shape: "
    '{"summary": "3 to 4 short sentences", "strengths": ["..."], "weaknesses": ["..."], "suggestions": ["..."]}. '
    "strengths: what is going well. weaknesses: what is weaker. suggestions: practical school-wide actions "
    "that match the weaknesses. Each item is one short sentence. Use an empty list when the facts have nothing for it."
)


def school_overview(facts):

    prompt = f"Facts (the only information you may use):\n{facts}\n\nWrite the JSON now."
    data = _parse_json(generate(prompt, system=SCHOOL_SYSTEM, as_json=True, max_tokens=700))
    summary = _clean_text(data.get('summary', ''), 800)
    result = {
        'summary': summary,
        'strengths': _clean_points(data.get('strengths')),
        'weaknesses': _clean_points(data.get('weaknesses')),
        'suggestions': _clean_points(data.get('suggestions')),
    }
    if len(summary) < 20:
        raise OllamaRejected("The AI summary was empty or too short.")
    if len(re.findall(r'[.!?](?:\s|$)', summary)) < 3:
        raise OllamaRejected("The AI summary had fewer than 3 sentences, so the rule-based summary is used.")
    for text in [summary, *result['strengths'], *result['weaknesses'], *result['suggestions']]:
        if not numbers_are_supported(text, facts):
            raise OllamaRejected("The AI text had numbers that are not in the facts, so it was rejected.")
        if _EMAIL.search(text) or _URL.search(text):
            raise OllamaRejected("The AI text had a link or e-mail, so it was rejected.")
    return result


SYSTEM_PROMPT = (
    "You write short, kind, plain-English notes for a teacher. "
    "Use ONLY the facts you are given. Never invent numbers, names or events. "
    "Do not guess who wrote anything. Write at most 90 words. No lists, no headings."
)


def write_text(facts):

    prompt = (
        "Facts (the only information you may use):\n"
        f"{facts}\n\n"
        "Write the short note for the teacher now."
    )
    text = generate(prompt, system=SYSTEM_PROMPT)
    text = re.sub(r'\s+', ' ', text).strip()[:900]
    if not numbers_are_supported(text, facts):
        raise OllamaRejected("The AI text had numbers that are not in the facts, so it was rejected.")
    return text