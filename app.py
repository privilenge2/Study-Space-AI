import base64
import json
import os
import re
import threading
import urllib.error
import urllib.request
import uuid
from datetime import date, datetime as dt, timedelta, timezone
from pathlib import Path

from flask import Flask, jsonify, render_template, request, session
import pymupdf
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / "api.env")
DATA_DIR = BASE_DIR / "data"
USERS_DIR = DATA_DIR / "users"
SAMPLE_FILE = DATA_DIR / "sample_data.json"
QUESTIONS_FILE = DATA_DIR / "questions.json"
BOOKS_DIR = DATA_DIR / "books"

app = Flask(__name__)

app.secret_key = os.environ.get("SECRET_KEY", "study-space-local-secret-change-me")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)

MIN_QUESTIONS = 5

# Quizzes in progress live in memory; finished scores are saved to user data JSON.
STATE_LOCK = threading.Lock()
ACTIVE_QUIZZES = {}
ACTIVE_BOOK_QUIZZES = {}
ACTIVE_TIMER = {}   # (browser_id, "study") -> { subject_id, started_at }
OCR_PROGRESS = {}   # (browser_id, book_id) -> {"done": pages, "total": pages, ...} | {"error": msg}

COLORS = ["blue", "green", "orange", "purple", "red", "teal"]
PRIORITIES = ["high", "medium", "low"]
PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
TASK_TYPES = ["Homework", "Test", "Project", "Revision"]
GRADE_BANDS = [(90, "A*"), (80, "A"), (70, "B"), (60, "C"), (50, "D"), (40, "E"), (0, "U")]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
STOPWORDS = set(
    """a an the and or but if then than that this these those of to in on at by for with from as is are was
    were be been being it its it's their there here what which who whom whose when where why how not no yes do does did
    done can could should would will shall may might must have has had you your yours we our ours they them he she his
    her him i me my mine into about over under between among during before after above below up down out off again very
    too also just some any many much more most other another each every all both few own same so only such get got make
    made use used using find found know known think said says say one two three also may many mr mrs ms dr chapter unit
    page pages figure table example examples exercise exercises question questions answer answers""".split()
)


# ---------- storage helpers ----------

def _new_id(prefix):
    return prefix + "_" + uuid.uuid4().hex[:8]


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def fresh_sample_data():
    if SAMPLE_FILE.exists():
        return _read_json(SAMPLE_FILE)

    return {
        "student_name": "Student",
        "daily_minutes": 60,
        "subjects": [],
        "tasks": [],
        "notes": [],
        "marks": [],
        "quiz_levels": {},
        "quiz_history": [],
        "study_sessions": [],
        "subject_prefs": [],
        "textbooks": [],
    }


def get_browser_id():
    browser_id = session.get("browser_id")
    if not browser_id:
        browser_id = uuid.uuid4().hex
        session["browser_id"] = browser_id
        session.permanent = True
    return browser_id


def get_user_data_file():
    USERS_DIR.mkdir(parents=True, exist_ok=True)
    return USERS_DIR / f"{get_browser_id()}.json"


def load_data():
    user_file = get_user_data_file()
    if user_file.exists():
        return _read_json(user_file)
    data = fresh_sample_data()
    save_data(data)
    return data


def save_data(data):
    _write_json(get_user_data_file(), data)


def reset_data():
    data = fresh_sample_data()
    save_data(data)
    browser_id = get_browser_id()
    with STATE_LOCK:
        for key in [k for k in ACTIVE_QUIZZES if k[0] == browser_id]:
            ACTIVE_QUIZZES.pop(key, None)
        for key in [k for k in ACTIVE_BOOK_QUIZZES if k[0] == browser_id]:
            ACTIVE_BOOK_QUIZZES.pop(key, None)
    return data


def load_questions():
    return _read_json(QUESTIONS_FILE)


def _parse_date(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _subject_map(data):
    return {s["id"]: s for s in data.get("subjects", [])}


def _subject_key(name):
    return (name or "").strip().lower()


def _day_label(offset, day):
    if offset == 0:
        return "Today"
    if offset == 1:
        return "Tomorrow"
    return f"{WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}"


def _due_label(due, today):
    if due is None:
        return "No date"
    diff = (due - today).days
    if diff == 0:
        return "Today"
    if diff == 1:
        return "Tomorrow"
    if diff == -1:
        return "Yesterday"
    return f"{WEEKDAYS[due.weekday()]} {due.day} {MONTHS[due.month - 1]}"


def _error(message, code=400):
    return jsonify({"error": message}), code


# ---------- tasks ----------

def _enrich_task(task, today):
    due = _parse_date(task.get("due"))
    days_left = (due - today).days if due else None
    if task.get("done"):
        status = "done"
    elif days_left is None:
        status = "later"
    elif days_left < 0:
        status = "overdue"
    elif days_left == 0:
        status = "today"
    elif days_left <= 2:
        status = "soon"
    else:
        status = "later"
    enriched = dict(task)
    enriched["days_left"] = days_left
    enriched["due_label"] = _due_label(due, today)
    enriched["status"] = status
    return enriched


# ---------- AI Helper 1: study planner (rule based) ----------

def build_plan(data, today=None, days=7):
    today = today or date.today()
    try:
        daily = int(data.get("daily_minutes") or 0)
    except (TypeError, ValueError):
        daily = 0
    daily = max(0, min(daily, 600))
    subs = _subject_map(data)

    pending = [t for t in data.get("tasks", []) if not t.get("done")]
    pending.sort(key=lambda t: (
        _parse_date(t.get("due")) or date.max,
        PRIORITY_RANK.get(t.get("priority"), 1),
        t.get("title", ""),
    ))
    remaining = {t["id"]: max(0, int(t.get("minutes") or 0)) for t in pending}

    plan_days = []
    for offset in range(days):
        day = today + timedelta(days=offset)
        budget = daily
        sessions = []
        for t in pending:
            if budget <= 0:
                break
            left = remaining[t["id"]]
            if left <= 0:
                continue
            length = min(left, budget, 45)
            remaining[t["id"]] -= length
            budget -= length
            sub = subs.get(t.get("subject_id"))
            due = _parse_date(t.get("due"))
            sessions.append({
                "task_id": t["id"],
                "title": t.get("title", "Task"),
                "subject_name": sub["name"] if sub else "No subject",
                "subject_color": sub.get("color", "blue") if sub else "blue",
                "due": t.get("due"),
                "due_label": _due_label(due, today),
                "priority": t.get("priority", "medium"),
                "minutes": length,
                "overdue": bool(due and due < today),
            })
        plan_days.append({
            "date": day.isoformat(),
            "label": _day_label(offset, day),
            "sessions": sessions,
            "total_minutes": daily - budget,
        })

    study_next = None
    for d in plan_days:
        if d["sessions"]:
            study_next = dict(d["sessions"][0])
            study_next["day_label"] = d["label"]
            break

    return {
        "daily_minutes": daily,
        "days": plan_days,
        "study_next": study_next,
        "unscheduled_minutes": sum(remaining.values()),
        "total_planned_minutes": sum(d["total_minutes"] for d in plan_days),
    }


# ---------- grade tracker ----------

def grade_band(percent):
    for cut, band in GRADE_BANDS:
        if percent >= cut:
            return band
    return "U"


def grade_summary(data):
    result = []
    for s in data.get("subjects", []):
        marks = [m for m in data.get("marks", []) if m.get("subject_id") == s["id"]]
        marks.sort(key=lambda m: (m.get("date") or "", m.get("id", "")))
        enriched = []
        for m in marks:
            try:
                out_of = float(m.get("out_of") or 0)
                score = float(m.get("score") or 0)
            except (TypeError, ValueError):
                out_of, score = 0.0, 0.0
            pct = (score / out_of * 100) if out_of > 0 else 0.0
            enriched.append({**m, "percent": round(pct, 1)})
        avg = round(sum(m["percent"] for m in enriched) / len(enriched), 1) if enriched else None
        result.append({
            "subject_id": s["id"],
            "name": s["name"],
            "color": s.get("color", "blue"),
            "marks": enriched,
            "average": avg,
            "band": grade_band(avg) if avg is not None else None,
        })
    all_pcts = [m["percent"] for r in result for m in r["marks"]]
    overall_avg = round(sum(all_pcts) / len(all_pcts), 1) if all_pcts else None
    return {
        "subjects": result,
        "overall_average": overall_avg,
        "overall_band": grade_band(overall_avg) if overall_avg is not None else None,
    }


# ---------- AI Helper 2: quiz maker (question bank + rules) ----------

def _public_question(q):
    return {
        "id": q["id"],
        "topic": q["topic"],
        "level": q["level"],
        "question": q["question"],
        "options": q["options"],
    }


def quiz_catalog(data, questions=None):
    questions = questions if questions is not None else load_questions()
    levels = data.get("quiz_levels", {})
    catalog = []
    for s in data.get("subjects", []):
        key = _subject_key(s["name"])
        qs = [q for q in questions if q["subject"] == key]
        topics = []
        for topic in sorted({q["topic"] for q in qs}):
            tqs = [q for q in qs if q["topic"] == topic]
            topics.append({
                "topic": topic,
                "count": len(tqs),
                "level": max(1, min(3, int(levels.get(f"{key}:{topic}", 1)))),
            })
        catalog.append({"id": s["id"], "name": s["name"], "color": s.get("color", "blue"), "topics": topics})
    return catalog


def _topic_questions(questions, subject_key, topic):
    return [q for q in questions if q["subject"] == subject_key and q["topic"] == topic]


def _next_question(state, questions):
    left = [q for q in _topic_questions(questions, state["subject_key"], state["topic"]) if q["id"] not in state["asked"]]
    if not left:
        return None
    left.sort(key=lambda q: (abs(q["level"] - state["level"]), q["level"], q["id"]))
    return left[0]


def start_quiz(data, subject_id, topic):
    questions = load_questions()
    sub = _subject_map(data).get(subject_id)
    if not sub:
        return None, "Subject not found."
    key = _subject_key(sub["name"])
    topic_qs = _topic_questions(questions, key, topic)
    if not topic_qs:
        return None, "There are no quiz questions for that topic yet."
    try:
        start_level = int(data.get("quiz_levels", {}).get(f"{key}:{topic}", 1))
    except (TypeError, ValueError):
        start_level = 1
    start_level = max(1, min(3, start_level))
    state = {
        "id": _new_id("q"),
        "subject": sub["name"],
        "subject_id": subject_id,
        "subject_key": key,
        "topic": topic,
        "level": start_level,
        "start_level": start_level,
        "asked": [],
        "correct": 0,
        "wrong": 0,
        "results": [],
        "current": None,
    }
    q = _next_question(state, questions)
    state["asked"].append(q["id"])
    state["current"] = q["id"]
    browser_id = get_browser_id()
    with STATE_LOCK:
        ACTIVE_QUIZZES[(browser_id, state["id"])] = state
    return {
        "quiz_id": state["id"],
        "subject": sub["name"],
        "topic": topic,
        "start_level": start_level,
        "total": len(topic_qs),
        "question": _public_question(q),
        "number": 1,
    }, None


def answer_quiz(data, quiz_id, choice):
    browser_id = get_browser_id()
    with STATE_LOCK:
        state = ACTIVE_QUIZZES.get((browser_id, quiz_id))
    if not state:
        return None, "That quiz is no longer active. Please start a new one."
    questions = load_questions()
    q = next((x for x in questions if x["id"] == state["current"]), None)
    if q is None:
        return None, "Question not found."
    try:
        choice = int(choice)
    except (TypeError, ValueError):
        return None, "Pick an answer first."
    if choice < 0 or choice >= len(q["options"]):
        return None, "Pick an answer first."

    was_correct = choice == q["answer"]
    if was_correct:
        state["correct"] += 1
        new_level = min(3, q["level"] + 1)
    else:
        state["wrong"] += 1
        new_level = max(1, q["level"] - 1)
    state["level"] = new_level
    state["results"].append({
        "question": q["question"],
        "chosen": q["options"][choice],
        "correct_answer": q["options"][q["answer"]],
        "was_correct": was_correct,
        "explanation": q["explanation"],
    })

    result = {
        "was_correct": was_correct,
        "correct_index": q["answer"],
        "correct_answer": q["options"][q["answer"]],
        "explanation": q["explanation"],
        "score": state["correct"],
        "wrong": state["wrong"],
        "next_level": new_level,
    }

    nxt = _next_question(state, questions)
    if nxt is None:
        total = state["correct"] + state["wrong"]
        data.setdefault("quiz_levels", {})[f"{state['subject_key']}:{state['topic']}"] = state["level"]
        history = data.setdefault("quiz_history", [])
        history.append({
            "subject": state["subject"],
            "topic": state["topic"],
            "score": state["correct"],
            "total": total,
            "level_reached": state["level"],
            "date": date.today().isoformat(),
        })
        data["quiz_history"] = history[-20:]
        save_data(data)
        with STATE_LOCK:
            ACTIVE_QUIZZES.pop((browser_id, quiz_id), None)
        result.update({
            "done": True,
            "total": total,
            "summary": {
                "score": state["correct"],
                "total": total,
                "level_reached": state["level"],
                "results": state["results"],
            },
        })
    else:
        state["asked"].append(nxt["id"])
        state["current"] = nxt["id"]
        result.update({
            "done": False,
            "question": _public_question(nxt),
            "number": len(state["asked"]),
            "total": len(_topic_questions(questions, state["subject_key"], state["topic"])),
        })
    return result, None


# ---------- Miraai + Claude API client ----------

def _ai_api_key():
    return os.environ.get("ANTHROPIC_API_KEY", "").strip()


def _claude_model():
    return os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-5").strip()


def _claude_messages_url():
    base = os.environ.get(
        "MIRAI_BASE_URL",
        os.environ.get("ANTHROPIC_BASE_URL", "https://api.miraiapi.com"),
    ).strip().rstrip("/")
    if base.endswith("/v1"):
        return f"{base}/messages"
    if base.endswith("/messages"):
        return base
    return f"{base}/v1/messages"


def _post_claude_messages(api_key, payload, timeout=180):
    key = (api_key or _ai_api_key()).strip()
    if not key:
        raise RuntimeError("Claude API key is not configured.")

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "x-api-key": key,
        "Authorization": f"Bearer {key}",
        "anthropic-version": os.environ.get("ANTHROPIC_VERSION", "2023-06-01"),
        "User-Agent": "StudySpace/1.0",
    }

    req = urllib.request.Request(
        _claude_messages_url(),
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        details = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Claude API error ({exc.code}): {details[:500]}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not connect to Claude: {exc}") from None

    content = result.get("content", [])
    text = "\n".join(
        item.get("text", "")
        for item in content
        if isinstance(item, dict) and item.get("type") == "text"
    ).strip()
    if not text:
        raise RuntimeError("Claude returned an empty response.")
    return text


def _call_claude(api_key, prompt, max_output_tokens=700):
    payload = {
        "model": _claude_model(),
        "max_tokens": max_output_tokens,
        "temperature": 0.4,
        "messages": [{"role": "user", "content": prompt}],
    }
    return _post_claude_messages(api_key, payload, timeout=180)


def _claude_read_page_image(page, page_number):
    api_key = _ai_api_key()
    if not api_key:
        raise RuntimeError("Claude API key is missing.")

    pix = page.get_pixmap(dpi=120, alpha=False)
    image_data = base64.b64encode(pix.tobytes("png")).decode("ascii")

    prompt = (
        f"Carefully transcribe this scanned textbook page (PDF page {page_number}).\n\n"
        "Rules:\n"
        "- Preserve the original wording.\n"
        "- Read English and Bengali text.\n"
        "- Include headings, paragraphs, definitions and examples.\n"
        "- Preserve mathematical formulas and symbols as accurately as possible.\n"
        "- Describe important tables, diagrams and charts briefly.\n"
        "- Do not summarize or invent missing information.\n"
        "- Mark genuinely unreadable text as [unreadable].\n\n"
        "Return only the extracted textbook content."
    )

    payload = {
        "model": _claude_model(),
        "max_tokens": 5000,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": image_data,
                        },
                    },
                ],
            }
        ],
    }
    return _post_claude_messages(api_key, payload, timeout=180)


# ---------- AI Helper 3: textbook scanner (quiz from a real book) ----------

def _book_text_path(book_id, browser_id=None):
    if browser_id is None:
        browser_id = get_browser_id()
    user_books_dir = BOOKS_DIR / browser_id
    user_books_dir.mkdir(parents=True, exist_ok=True)
    return user_books_dir / f"{book_id}.txt"


def _load_book_text(book_id):
    path = _book_text_path(book_id)
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8")


def _extract_pdf_text_from_bytes(pdf_bytes):
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    pages = []
    try:
        for page in doc:
            try:
                text = page.get_text("text", sort=True)
                if not text.strip():
                    blocks = page.get_text("blocks", sort=True)
                    text = "\n".join(
                        block[4] for block in blocks
                        if len(block) > 4 and isinstance(block[4], str)
                    )
                pages.append(text)
            except Exception:
                pages.append("")
    finally:
        doc.close()
    return pages


def _set_ocr_progress(browser_id, book_id, value):
    with STATE_LOCK:
        OCR_PROGRESS[(browser_id, book_id)] = value


def _claude_read_book_task(book_id, pdf_bytes, browser_id):
    doc = None
    try:
        if not _ai_api_key():
            raise RuntimeError("Claude API key is missing.")

        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        total = doc.page_count
        chunks = []
        failed_pages = []
        successful_pages = 0
        claude_success = 0

        _set_ocr_progress(browser_id, book_id, {"done": 0, "total": total})

        for index in range(total):
            page = doc[index]
            page_number = index + 1
            try:
                page_text = page.get_text("text", sort=True).strip()
                if len(page_text) < 40:
                    page_text = _claude_read_page_image(page, page_number).strip()
                    if len(page_text) >= 40:
                        claude_success += 1
                if len(page_text) >= 40:
                    chunks.append(f"[PAGE {page_number}]\n{page_text}")
                    successful_pages += 1
                else:
                    chunks.append("")
                    failed_pages.append(page_number)
            except Exception as exc:
                app.logger.exception("Page %s failed: %s", page_number, str(exc)[:300])
                chunks.append("")
                failed_pages.append(page_number)

            _set_ocr_progress(browser_id, book_id, {"done": page_number, "total": total})

        extracted_text = _clean_text("\n\n".join(chunks))
        minimum_pages = max(1, (total + 1) // 2)

        if len(extracted_text) < 200 or successful_pages < minimum_pages:
            _set_ocr_progress(browser_id, book_id, {
                "error": (
                    f"Textbook extraction incomplete. Successfully read {successful_pages} of {total} pages. "
                    f"Claude Vision read {claude_success} scanned pages. Failed pages: {len(failed_pages)}."
                )
            })
            return

        _book_text_path(book_id, browser_id).write_text(extracted_text, encoding="utf-8")
        warnings = [f"Could not read {len(failed_pages)} pages."] if failed_pages else []
        _set_ocr_progress(browser_id, book_id, {
            "done": total,
            "total": total,
            "ready": True,
            "warning": "; ".join(warnings) if warnings else None,
        })
    except Exception as exc:
        app.logger.exception("Claude PDF processing failed")
        _set_ocr_progress(browser_id, book_id, {"error": f"Reading the book failed: {str(exc)[:300]}"})
    finally:
        if doc is not None:
            doc.close()


def _clean_text(raw):
    text = re.sub(r"\r", "\n", raw)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return text.strip()


def _split_sentences(text):
    parts = re.split(r"(?<=[.!?])\s+", text.replace("\n", " "))
    return [s.strip() for s in parts if s and s.strip()]


def _content_words(sentence):
    words = re.findall(r"[\u0980-\u09FFa-zA-Z][\u0980-\u09FFa-zA-Z'-]*", sentence.lower())
    return [w for w in words if w not in STOPWORDS and len(w) > 2]


def _scan_book(text, query):
    sentences = _split_sentences(text)
    query_words = set(_content_words(query))
    if not query_words or not sentences:
        return []

    scored = []
    for i, sentence in enumerate(sentences):
        words = set(_content_words(sentence))
        if not words:
            continue
        exact_matches = query_words.intersection(words)
        related_matches = {
            q for q in query_words
            if len(q) >= 5 and any(w.startswith(q) or q.startswith(w) for w in words if len(w) >= 5)
        }
        matches = exact_matches | related_matches
        if not matches:
            continue
        score = len(exact_matches) * 2 + len(related_matches)
        if query.lower() in sentence.lower():
            score += 5
        scored.append((score, i))

    if not scored:
        return []

    scored.sort(key=lambda item: (-item[0], item[1]))
    selected_indices = set()
    for _, index in scored[:30]:
        for nearby in range(max(0, index - 2), min(len(sentences), index + 3)):
            selected_indices.add(nearby)

    passages = []
    current_passage = []
    previous_index = -2
    for index in sorted(selected_indices):
        if index > previous_index + 1 and current_passage:
            passages.append(" ".join(current_passage))
            current_passage = []
        current_passage.append(sentences[index])
        previous_index = index
    if current_passage:
        passages.append(" ".join(current_passage))

    result = []
    total_length = 0
    max_length = 18000
    for passage in passages:
        if total_length + len(passage) > max_length:
            remaining = max_length - total_length
            if remaining > 300:
                result.append(passage[:remaining])
            break
        result.append(passage)
        total_length += len(passage)
    return result


def _parse_claude_json(raw):
    cleaned = (raw or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise RuntimeError("Claude did not return quiz data in the expected format. Please try again.")
    try:
        parsed = json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError:
        raise RuntimeError("Claude returned invalid quiz data. Please try again.") from None
    if not isinstance(parsed, dict):
        raise RuntimeError("Claude returned invalid quiz data. Please try again.")
    return parsed


def _normalize_quote(text):
    text = re.sub(r"[^\w\s]", " ", str(text).lower())
    return re.sub(r"\s+", " ", text).strip()


def _book_subject_name(book_id):
    data = load_data()
    book = next((b for b in data.get("textbooks", []) if b.get("id") == book_id), None)
    if not book:
        return ""
    subject = next((s for s in data.get("subjects", []) if s.get("id") == book.get("subject_id")), None)
    return subject.get("name", "") if subject else book.get("name", "")

def _build_book_overview_sample(text, max_chars=9000):
    book = text or ""
    if len(book) <= max_chars:
        return book
    chunk = max_chars // 3
    mid_start = max(0, (len(book) // 2) - (chunk // 2))
    tail_start = max(0, len(book) - chunk)
    return (
        "[START OF BOOK]\n"
        + book[:chunk]
        + "\n\n[MIDDLE OF BOOK]\n"
        + book[mid_start:mid_start + chunk]
        + "\n\n[END OF BOOK]\n"
        + book[tail_start:]
    )


def _generate_claude_book_questions(text, query, subject_name=""):
    extract = _scan_book(text, query)
    source_text = "\n".join(extract).strip() if extract else ""
    has_excerpts = len(source_text) >= 100

    whole_book_sample = _build_book_overview_sample(text, max_chars=9000)
    matched_excerpts = source_text[:18000] if has_excerpts else "(No direct keyword matches found.)"

    prompt = (
        "You are creating a school quiz for a student.\n\n"
        f"STUDENT'S TOPIC: {query[:120]}\n"
        f"SUBJECT: {subject_name[:80]}\n\n"
        "INSTRUCTIONS (FOLLOW IN ORDER):\n"
        "1. CHECK THE WHOLE BOOK FIRST: Inspect BOTH WHOLE BOOK SAMPLE and MATCHED EXCERPTS.\n"
        "2. TOPIC AVAILABILITY: Determine if the student's topic is actually covered in the book. "
        "If it is NOT found in the book, set topic_status='not_found' and include the exact phrase "
        "'not found in the book' in book_note. If it IS covered, set topic_status='found'.\n"
        "3. DETECT READING LEVEL FROM THE BOOK: Infer the book's actual grade/reading level "
        "from its vocabulary, sentence length, and examples ('kids_elementary', 'middle_school', "
        "or 'high_school'). Override subject-name bias: if the book is for kids, write simple, "
        "kid-friendly questions with NO formulas, jargon, or 11th-grade complexity.\n"
        "4. GENERATE QUESTIONS: Aim for up to "
        f"{MIN_QUESTIONS} multiple-choice questions (4 distinct options each, answer_index 0-3). "
        "Use source='textbook' with an exact source_excerpt only when supported by the book. "
        "If the book lacks enough info on the topic, STILL generate questions at that reading "
        "level with source='general_knowledge' and source_excerpt=''.\n\n"
        "Return ONLY valid JSON (no Markdown):\n"
        '{"topic_status":"found","book_note":"",'
        '"detected_level":"kids_elementary",'
        '"questions":[{"question":"...","options":["...","...","...","..."],'
        '"answer_index":0,"explanation":"...","source":"textbook",'
        '"source_excerpt":"","interpreted_content":"","visual_description":""}]}\n\n'
        "WHOLE BOOK SAMPLE (start, middle, end):\n"
        + whole_book_sample
        + "\n\nMATCHED EXCERPTS:\n"
        + matched_excerpts
    )
    
    raw = _call_claude(_ai_api_key(), prompt, max_output_tokens=4000)
    payload = _parse_claude_json(raw)
    generated = payload.get("questions", [])
    if not isinstance(generated, list):
        return None, "Claude returned an invalid question list. Please try again."

    normalized_book = _normalize_quote(text or "")
    normalized_extract = _normalize_quote(source_text)

    questions = []
    for item in generated:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question", "")).strip()[:500]
        options = item.get("options", [])
        explanation = str(item.get("explanation", "")).strip()[:1000]
        quote = str(item.get("source_excerpt", "")).strip()[:500]
        try:
            answer_index = int(item.get("answer_index", -1))
        except (TypeError, ValueError):
            continue
        if not question or not explanation or not isinstance(options, list):
            continue
        options = [str(o).strip()[:250] for o in options if str(o).strip()]
        if len(options) != 4 or len({o.lower() for o in options}) != 4 or answer_index not in range(4):
            continue

        source = str(item.get("source", "general_knowledge")).strip().lower()
        if source not in ("textbook", "general_knowledge"):
            source = "general_knowledge"

        norm_quote = _normalize_quote(quote)
        in_book = bool(norm_quote) and (
            norm_quote in normalized_extract or norm_quote in normalized_book
        )
        if source == "textbook" and not in_book:
            source = "general_knowledge"
            quote = ""

        questions.append({
            "source": source,
            "id": _new_id("bq"),
            "type": "claude",
            "question": question,
            "options": options,
            "answer": answer_index,
            "explanation": explanation,
            "source_excerpt": quote,
            "interpreted_content": str(item.get("interpreted_content", "")).strip(),
            "visual_description": str(item.get("visual_description", "")).strip(),
        })
        if len(questions) >= MIN_QUESTIONS:
            break

    questions = questions[:MIN_QUESTIONS]
    if not questions:
        return None, "Claude could not generate usable questions. Please try again."
    return questions, None



def start_book_quiz(book_id, query):
    browser_id = get_browser_id()
    text = _load_book_text(book_id)
    if text is None:
        return None, "This book is still being read, or its text is missing. Check the Home page."
    if not query:
        return None, "Enter a topic for your quiz."
    if not _ai_api_key():
        return None, "Claude is not configured. Add ANTHROPIC_API_KEY to your environment."

    subject_name = _book_subject_name(book_id) or ""
    try:
        qs, err = _generate_claude_book_questions(text, query, subject_name)
    except Exception:
        app.logger.exception("Claude Quiz Maker request failed")
        return None, f"Claude Quiz Maker failed ({type(exc).__name__}): {exc}"

    if err:
        return None, err
    if not qs:
        return None, "No questions were generated. Please try again."

    state = {
        "id": _new_id("bk"),
        "browser_id": browser_id,
        "book_id": book_id,
        "query": query,
        "subject_name": subject_name,
        "questions": {q["id"]: q for q in qs},
        "order": [q["id"] for q in qs],
        "index": 0,
        "correct": 0,
        "results": [],
    }
    with STATE_LOCK:
        ACTIVE_BOOK_QUIZZES[(browser_id, state["id"])] = state

    first = {k: v for k, v in qs[0].items() if k != "answer"}
    return {
        "quiz_id": state["id"],
        "total": len(qs),
        "number": 1,
        "provider": "Claude",
        "question": first,
    }, None


def answer_book_quiz(quiz_id, question_id, choice):
    browser_id = get_browser_id()
    key = (browser_id, quiz_id)

    with STATE_LOCK:
        state = ACTIVE_BOOK_QUIZZES.get(key)
        if not state:
            return None, "This quiz has expired or was not found. Start a new one."

        order = state["order"]
        idx = state["index"]
        if idx >= len(order):
            return None, "This quiz is already finished."

        expected_qid = order[idx]
        if question_id and question_id != expected_qid:
            return None, "That question is out of sync. Refresh or start a new quiz."

        question = state["questions"][expected_qid]
        try:
            chosen_index = int(choice)
        except (TypeError, ValueError):
            return None, "Pick one of the four answer choices."

        if chosen_index not in range(len(question["options"])):
            return None, "Pick one of the four answer choices."

        correct_index = int(question["answer"])
        was_correct = chosen_index == correct_index
        if was_correct:
            state["correct"] += 1

        record = {
            "question_id": expected_qid,
            "question": question["question"],
            "chosen": question["options"][chosen_index],
            "chosen_index": chosen_index,
            "correct_answer": question["options"][correct_index],
            "correct_index": correct_index,
            "was_correct": was_correct,
            "explanation": question["explanation"],
            "source": question.get("source", "textbook"),
            "source_excerpt": question.get("source_excerpt", ""),
        }
        state["results"].append(record)

        state["index"] += 1
        done = state["index"] >= len(order)
        total = len(order)

        response = {
            "done": done,
            "number": state["index"] if not done else total,
            "total": total,
            "was_correct": was_correct,
            "chosen_index": chosen_index,
            "correct_index": correct_index,
            "correct_answer": question["options"][correct_index],
            "explanation": question["explanation"],
        }

        if done:
            score = state["correct"]
            summary = {
                "score": score,
                "total": total,
                "topic": state["query"],
                "subject": state.get("subject_name") or "General",
                "results": list(state["results"]),
            }
            response["summary"] = summary

            data = load_data()
            history = data.setdefault("quiz_history", [])
            history.append({
                "subject": state.get("subject_name") or "General",
                "topic": state["query"],
                "score": score,
                "total": total,
                "level_reached": 1,
                "source": "book_quiz",
            })
            save_data(data)

            ACTIVE_BOOK_QUIZZES.pop(key, None)
        else:
            next_q = state["questions"][order[state["index"]]]
            response["question"] = {k: v for k, v in next_q.items() if k != "answer"}

        return response, None

# ---------- AI Helper 4: kid-mode explainer ----------

KID_ANALOGIES = {
    "cell": "a tiny room in a huge LEGO castle — every room has a job",
    "cells": "tiny rooms in a huge LEGO castle — every room has a job",
    "equation": "a see-saw that must stay balanced; whatever you do to one side you must do to the other",
    "equations": "see-saws that must stay balanced; whatever you do to one side you must do to the other",
    "fraction": "a cake cut into equal slices — the bottom number says how many slices, the top says how many you took",
    "fractions": "cakes cut into equal slices — the bottom number says how many slices, the top says how many you took",
    "gravity": "an invisible hand always pulling everything down towards the ground",
    "atom": "a tiny solar system, with the nucleus as the sun and electrons as planets",
    "atoms": "tiny solar systems, with the nucleus as the sun and electrons as planets",
    "energy": "the power-up tokens in a game — they get spent to make things happen",
    "photosynthesis": "the plant's kitchen: sunlight is the cooker, water and air are the ingredients",
    "ecosystem": "a neighbourhood where every animal and plant has a job that helps the others",
    "paragraph": "a little train: the engine is your point, the carriages are your evidence and explanation",
    "grammar": "the traffic rules of a language — they keep sentences from crashing",
}


def _pick_analogy(topic_words):
    for w in topic_words:
        if w in KID_ANALOGIES:
            return KID_ANALOGIES[w]
    return None


def _ai_explain(api_key, subject_name, topic, extract):
    book_context = "\n\n".join(extract)[:6000].strip()
    source_section = (
        "Use these uploaded textbook excerpts as your primary source.\n\n" + book_context
        if book_context
        else "No matching textbook excerpt was found. Explain using general educational knowledge."
    )
    prompt = (
        f"You are a friendly tutor for a school student. Explain '{topic}' in '{subject_name}' "
        "using very simple words and short sentences.\n\n"
        f"{source_section}\n\n"
        "Format:\n"
        "1. One simple sentence explaining the idea.\n"
        "2. One short analogy beginning with 'Imagine...'.\n"
        "3. Up to three short key points.\n"
        "4. One quick question to check understanding.\n"
        "Keep the whole answer under 180 words."
    )
    return _call_claude(api_key, prompt, max_output_tokens=900)


def explain_like_kid(data, subject_id, topic, query):
    subject = _subject_map(data).get(subject_id)
    subject_name = subject["name"] if subject else "your subject"
    search_text = (topic + " " + query).strip()
    topic_words = _content_words(search_text)

    book_lines = []
    used_books = []
    for book in data.get("textbooks", []):
        text = _load_book_text(book["id"])
        if not text:
            continue
        lines = _scan_book(text, search_text)
        if lines:
            used_books.append(book["name"])
        book_lines.extend(lines[:4])

    api_key = _ai_api_key()
    if api_key:
        try:
            reply = _ai_explain(api_key, subject_name, topic, book_lines)
            return {
                "subject": subject_name,
                "topic": topic,
                "ai": True,
                "provider": "Claude",
                "steps": [{"kind": "ai", "text": reply}],
                "used_books": used_books,
                "note": "Generated with Claude AI via Miraai. Check important facts with your teacher.",
            }
        except Exception:
            app.logger.exception("Claude Simple Explainer request failed")
            fallback_note = "Claude could not be reached, so the offline textbook helper is being used instead."
    else:
        fallback_note = "Claude is not configured on the server. The offline textbook helper is being used."

    explanation = [{"kind": "say", "text": f"Let's talk about {topic} in {subject_name}."}]
    analogy = _pick_analogy(topic_words)
    if analogy:
        explanation.append({"kind": "imagine", "text": f"Imagine {analogy}."})
    if book_lines:
        explanation.append({"kind": "book", "text": "Your book says: " + " ".join(book_lines[:2])})
    else:
        explanation.append({"kind": "say", "text": f"I could not find {topic} in your uploaded textbooks."})
    explanation.append({"kind": "check", "text": f"Quick check: can you explain {topic} in one sentence?"})
    explanation.append({"kind": "say", "text": fallback_note})

    return {
        "subject": subject_name,
        "topic": topic,
        "ai": False,
        "steps": explanation,
        "used_books": used_books,
        "note": "Offline textbook-based helper. Check important facts with your teacher.",
    }


# ---------- textbook CRUD & routes ----------

def list_textbooks(data):
    out = []
    for b in data.get("textbooks", []):
        text = _load_book_text(b["id"])
        out.append({
            "id": b["id"],
            "name": b["name"],
            "subject_id": b.get("subject_id", ""),
            "pages": b.get("pages", 0),
            "chars": len(text) if text else 0,
            "status": b.get("status", "ready"),
        })
    return out


def overview_payload(data):
    today = date.today()
    subs = _subject_map(data)
    subjects = []
    for s in data.get("subjects", []):
        st = [t for t in data.get("tasks", []) if t.get("subject_id") == s["id"]]
        done = sum(1 for t in st if t.get("done"))
        subjects.append({**s, "total": len(st), "done": done, "pending": len(st) - done})
    tasks = []
    for t in data.get("tasks", []):
        enriched = _enrich_task(t, today)
        sub = subs.get(t.get("subject_id"))
        enriched["subject_name"] = sub["name"] if sub else "No subject"
        enriched["subject_color"] = sub.get("color", "blue") if sub else "blue"
        tasks.append(enriched)
    tasks.sort(key=lambda t: (
        bool(t.get("done")),
        _parse_date(t.get("due")) or date.max,
        PRIORITY_RANK.get(t.get("priority"), 1),
    ))
    plan = build_plan(data, today)
    return {
        "student_name": data.get("student_name", "Student"),
        "subjects": subjects,
        "tasks": tasks,
        "study_next": plan["study_next"],
        "today_minutes": plan["days"][0]["total_minutes"] if plan["days"] else 0,
        "daily_minutes": plan["daily_minutes"],
    }


def learning_payload(data):
    subs = _subject_map(data)
    notes = [
        {
            **n,
            "subject_name": subs.get(n.get("subject_id"), {}).get("name", "No subject"),
            "subject_color": subs.get(n.get("subject_id"), {}).get("color", "blue"),
        }
        for n in data.get("notes", [])
    ]
    notes.sort(key=lambda n: (n["subject_name"], n.get("title", "")))
    return {
        "subjects": [{"id": s["id"], "name": s["name"], "color": s.get("color", "blue")} for s in data.get("subjects", [])],
        "notes": notes,
        "quiz": quiz_catalog(data),
    }


def progress_payload(data):
    today = date.today()
    per_subject = []
    for s in data.get("subjects", []):
        st = [t for t in data.get("tasks", []) if t.get("subject_id") == s["id"]]
        done = sum(1 for t in st if t.get("done"))
        per_subject.append({
            "subject_id": s["id"],
            "name": s["name"],
            "color": s.get("color", "blue"),
            "total": len(st),
            "done": done,
            "percent": round(done / len(st) * 100) if st else 0,
        })
    tasks = data.get("tasks", [])
    done_total = sum(1 for t in tasks if t.get("done"))
    plan = build_plan(data, today)
    study_today = sum(s["minutes"] for s in data.get("study_sessions", []) if s.get("date") == today.isoformat())
    by_subject = {}
    for s in data.get("study_sessions", []):
        if s.get("subject_id"):
            by_subject[s["subject_id"]] = (by_subject.get(s["subject_id"]) or 0) + s["minutes"]
    sub_times = [
        {"subject_id": sub["id"], "name": sub["name"], "color": sub.get("color", "blue"), "minutes": round(by_subject[sub["id"]], 1)}
        for sub in data.get("subjects", [])
        if by_subject.get(sub["id"])
    ]
    return {
        "tasks": {"total": len(tasks), "done": done_total, "percent": round(done_total / len(tasks) * 100) if tasks else 0},
        "per_subject": per_subject,
        "quiz_history": list(reversed(data.get("quiz_history", [])))[:5],
        "grades": grade_summary(data),
        "planner": plan,
        "daily_minutes": plan["daily_minutes"],
        "study_today": round(study_today, 1),
        "study_by_subject": sub_times,
        "subject_prefs": data.get("subject_prefs", []),
    }


def subject_plan_split(data, minutes):
    subjects = data.get("subjects", [])
    if not subjects:
        return []
    prefs = {p["subject_id"]: p for p in data.get("subject_prefs", [])}
    rows = []
    for s in subjects:
        pref = prefs.get(s["id"])
        if not pref:
            continue
        try:
            imp = max(1, min(5, int(pref.get("importance", 1))))
        except (TypeError, ValueError):
            continue
        pending = [t for t in data.get("tasks", []) if t.get("subject_id") == s["id"] and not t.get("done")]
        rows.append({
            "subject_id": s["id"],
            "name": s["name"],
            "color": s.get("color", "blue"),
            "importance": imp,
            "pending_tasks": len(pending),
        })
    budget = max(0, int(minutes or 0))
    total_weight = sum(r["importance"] for r in rows)
    if not rows or total_weight <= 0 or budget <= 0:
        return []
    raw = [(budget * r["importance"]) / total_weight for r in rows]
    shares = [int(x) for x in raw]
    left = budget - sum(shares)
    order = sorted(range(len(rows)), key=lambda i: (-rows[i]["importance"], -raw[i]))
    i = 0
    while left > 0:
        shares[order[i % len(order)]] += 1
        left -= 1
        i += 1
    plan = [{**r, "minutes": n} for r, n in zip(rows, shares) if n > 0]
    plan.sort(key=lambda r: (-r["importance"], r["name"]))
    return plan


@app.get("/")
def page_home():
    return render_template("index.html")


@app.get("/learning")
def page_learning():
    return render_template("learning.html")


@app.get("/progress")
def page_progress():
    return render_template("progress.html")


@app.get("/api/overview")
def api_overview():
    return jsonify(overview_payload(load_data()))


@app.get("/api/textbooks")
def api_textbooks():
    data = load_data()
    return jsonify({
        "textbooks": list_textbooks(data),
        "subjects": [{"id": s["id"], "name": s["name"]} for s in data.get("subjects", [])],
    })


@app.post("/api/textbooks")
def api_upload_textbook():
    subject_name = (request.form.get("subject_name") or "").strip()
    if not subject_name:
        return _error("Give the subject a name.")
    if len(subject_name) > 40:
        return _error("Keep the subject name under 40 characters.")
    file = request.files.get("file")
    if file is None or not file.filename:
        return _error("Choose a PDF file of your book.")
    if not file.filename.lower().endswith(".pdf"):
        return _error("The book must be a PDF file.")

    pdf_bytes = file.read()
    data = load_data()
    browser_id = get_browser_id()
    subject = next((s for s in data.get("subjects", []) if _subject_key(s["name"]) == _subject_key(subject_name)), None)
    if subject is None:
        subject = {"id": _new_id("s"), "name": subject_name[:40], "color": COLORS[len(data.get("subjects", [])) % len(COLORS)]}
        data.setdefault("subjects", []).append(subject)

    try:
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        page_count = doc.page_count
        sample = "".join(doc[i].get_text() for i in range(min(5, page_count)))
        doc.close()
    except Exception:
        return _error("Could not read that PDF. Is it a valid PDF file?")

    if len(_clean_text(sample)) >= 200:
        text = _clean_text("\n".join(_extract_pdf_text_from_bytes(pdf_bytes)))
        if len(text) < 200:
            return _error("That PDF has too little readable text. Try a different file.")
        book = {
            "id": _new_id("tb"),
            "name": subject["name"],
            "subject_id": subject["id"],
            "pages": page_count,
            "added": date.today().isoformat(),
            "status": "ready",
        }
        data.setdefault("textbooks", []).append(book)
        save_data(data)
        _book_text_path(book["id"]).write_text(text, encoding="utf-8")
        return jsonify({"book": {**book, "chars": len(text)}, "subject": subject}), 201

    if not _ai_api_key():
        return _error("Claude is not configured. Set ANTHROPIC_API_KEY on the server.")

    book = {
        "id": _new_id("tb"),
        "name": subject["name"],
        "subject_id": subject["id"],
        "pages": page_count,
        "added": date.today().isoformat(),
        "status": "reading",
    }
    data.setdefault("textbooks", []).append(book)
    save_data(data)
    threading.Thread(target=_claude_read_book_task, args=(book["id"], pdf_bytes, browser_id), daemon=True).start()
    return jsonify({"book": {**book, "chars": 0}, "subject": subject, "reading": True}), 201


@app.get("/api/textbooks/<book_id>/progress")
def api_textbook_progress(book_id):
    data = load_data()
    book = next((b for b in data.get("textbooks", []) if b["id"] == book_id), None)
    if not book:
        return _error("Book not found.", 404)
    browser_id = get_browser_id()
    with STATE_LOCK:
        progress = OCR_PROGRESS.get((browser_id, book_id))
    if progress and progress.get("ready") and book.get("status") != "ready":
        book["status"] = "ready"
        save_data(data)
    elif progress and progress.get("error") and book.get("status") != "error":
        book["status"] = "error"
        save_data(data)
    return jsonify(progress or {"done": 0, "total": book.get("pages", 0)})


@app.delete("/api/textbooks/<book_id>")
def api_delete_textbook(book_id):
    data = load_data()
    if not any(b["id"] == book_id for b in data.get("textbooks", [])):
        return _error("Book not found.", 404)
    data["textbooks"] = [b for b in data["textbooks"] if b["id"] != book_id]
    save_data(data)
    browser_id = get_browser_id()
    with STATE_LOCK:
        OCR_PROGRESS.pop((browser_id, book_id), None)
    path = _book_text_path(book_id)
    if path.exists():
        path.unlink()
    return jsonify({"ok": True})


@app.post("/api/book-quiz/start")
def api_book_quiz_start():
    body = request.get_json(silent=True) or {}
    result, err = start_book_quiz(body.get("book_id", ""), str(body.get("query", "")).strip())
    if err:
        return _error(err)
    return jsonify(result)


@app.post("/api/book-quiz/answer")
def api_book_quiz_answer():
    body = request.get_json(silent=True) or {}
    result, err = answer_book_quiz(body.get("quiz_id", ""), body.get("question_id", ""), body.get("choice"))
    if err:
        return _error(err)
    return jsonify(result)


@app.post("/api/explain")
def api_explain():
    body = request.get_json(silent=True) or {}
    topic = str(body.get("topic", "")).strip()
    if not topic:
        return _error("Type the name of the topic you find hard.")
    result = explain_like_kid(load_data(), body.get("subject_id", ""), topic[:80], str(body.get("query", "")).strip()[:200])
    return jsonify(result)


@app.post("/api/subjects")
def api_add_subject():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name", "")).strip()
    color = body.get("color", "blue")
    if not name or len(name) > 40:
        return _error("Give the subject a name under 40 characters.")
    data = load_data()
    if any(_subject_key(s["name"]) == _subject_key(name) for s in data["subjects"]):
        return _error("You already have a subject called that.")
    subject = {"id": _new_id("s"), "name": name, "color": color if color in COLORS else "blue"}
    data["subjects"].append(subject)
    save_data(data)
    return jsonify({"subject": subject}), 201


@app.delete("/api/subjects/<subject_id>")
def api_delete_subject(subject_id):
    data = load_data()
    if not any(s["id"] == subject_id for s in data["subjects"]):
        return _error("Subject not found.", 404)
    data["subjects"] = [s for s in data["subjects"] if s["id"] != subject_id]
    data["tasks"] = [t for t in data["tasks"] if t.get("subject_id") != subject_id]
    data["notes"] = [n for n in data["notes"] if n.get("subject_id") != subject_id]
    data["marks"] = [m for m in data["marks"] if m.get("subject_id") != subject_id]
    save_data(data)
    return jsonify({"ok": True})


@app.post("/api/tasks")
def api_add_task():
    body = request.get_json(silent=True) or {}
    data = load_data()
    title = str(body.get("title", "")).strip()
    subject_id = body.get("subject_id", "")
    due = _parse_date(body.get("due"))
    try:
        minutes = int(body.get("minutes", 30))
    except (TypeError, ValueError):
        minutes = -1
    if not title or len(title) > 120:
        return _error("Give the task a title under 120 characters.")
    if subject_id not in _subject_map(data):
        return _error("Pick a subject for this task.")
    if due is None:
        return _error("Pick a due date.")
    if minutes < 5 or minutes > 240:
        return _error("Minutes should be between 5 and 240.")
    task = {
        "id": _new_id("t"),
        "title": title,
        "subject_id": subject_id,
        "type": body.get("type") if body.get("type") in TASK_TYPES else "Homework",
        "due": due.isoformat(),
        "minutes": minutes,
        "priority": body.get("priority") if body.get("priority") in PRIORITIES else "medium",
        "done": False,
    }
    data["tasks"].append(task)
    save_data(data)
    return jsonify({"task": task}), 201


@app.post("/api/tasks/<task_id>/toggle")
def api_toggle_task(task_id):
    data = load_data()
    task = next((t for t in data["tasks"] if t["id"] == task_id), None)
    if not task:
        return _error("Task not found.", 404)
    task["done"] = not task.get("done")
    save_data(data)
    return jsonify({"ok": True, "done": task["done"]})


@app.delete("/api/tasks/<task_id>")
def api_delete_task(task_id):
    data = load_data()
    if not any(t["id"] == task_id for t in data["tasks"]):
        return _error("Task not found.", 404)
    data["tasks"] = [t for t in data["tasks"] if t["id"] != task_id]
    save_data(data)
    return jsonify({"ok": True})


@app.get("/api/learning")
def api_learning():
    return jsonify(learning_payload(load_data()))


@app.post("/api/notes")
def api_add_note():
    body = request.get_json(silent=True) or {}
    data = load_data()
    subject_id = body.get("subject_id", "")
    title = str(body.get("title", "")).strip()
    text = str(body.get("text", "")).strip()
    if subject_id not in _subject_map(data):
        return _error("Pick a subject for this note.")
    if not title or not text:
        return _error("Give the note a title and some text.")
    note = {"id": _new_id("n"), "subject_id": subject_id, "title": title[:100], "text": text[:3000], "cards": []}
    data["notes"].append(note)
    save_data(data)
    return jsonify({"note": note}), 201


@app.delete("/api/notes/<note_id>")
def api_delete_note(note_id):
    data = load_data()
    if not any(n["id"] == note_id for n in data["notes"]):
        return _error("Note not found.", 404)
    data["notes"] = [n for n in data["notes"] if n["id"] != note_id]
    save_data(data)
    return jsonify({"ok": True})


@app.post("/api/quiz/start")
def api_quiz_start():
    body = request.get_json(silent=True) or {}
    result, err = start_quiz(load_data(), body.get("subject_id", ""), body.get("topic", ""))
    if err:
        return _error(err)
    return jsonify(result)


@app.post("/api/quiz/answer")
def api_quiz_answer():
    body = request.get_json(silent=True) or {}
    result, err = answer_quiz(load_data(), body.get("quiz_id", ""), body.get("choice"))
    if err:
        return _error(err)
    return jsonify(result)


@app.get("/api/progress")
def api_progress():
    data = load_data()
    _prune_sessions(data)
    save_data(data)
    payload = progress_payload(data)
    payload["timer"] = _timer_status(data)
    payload["weak_topics"] = _weak_topics(data)
    return jsonify(payload)


@app.post("/api/planner")
def api_planner():
    body = request.get_json(silent=True) or {}
    try:
        minutes = int(body.get("daily_minutes"))
    except (TypeError, ValueError):
        return _error("Enter the number of minutes you can study each day.")
    if minutes < 0 or minutes > 600:
        return _error("Minutes should be between 0 and 600.")
    data = load_data()
    data["daily_minutes"] = minutes
    save_data(data)
    return jsonify({"planner": build_plan(data), "daily_minutes": minutes})


@app.post("/api/subject-prefs")
def api_subject_prefs():
    body = request.get_json(silent=True) or {}
    prefs = body.get("prefs")
    if not isinstance(prefs, list):
        return _error("Send the subject preferences as a list.")
    data = load_data()
    valid = {s["id"] for s in data.get("subjects", [])}
    cleaned = []
    for p in prefs:
        if not isinstance(p, dict) or p.get("subject_id") not in valid:
            continue
        try:
            importance = max(0, min(5, int(p.get("importance", 0))))
        except (TypeError, ValueError):
            importance = 0
        if importance > 0:
            cleaned.append({"subject_id": p["subject_id"], "importance": importance})
    data["subject_prefs"] = cleaned
    save_data(data)
    return jsonify({"prefs": cleaned, "split": subject_plan_split(data, data.get("daily_minutes", 0))})


@app.post("/api/subject-plan")
def api_subject_plan():
    body = request.get_json(silent=True) or {}
    try:
        minutes = int(body.get("minutes"))
    except (TypeError, ValueError):
        return _error("Enter the number of minutes you can study today.")
    if minutes < 0 or minutes > 600:
        return _error("Minutes should be between 0 and 600.")
    return jsonify({"split": subject_plan_split(load_data(), minutes), "minutes": minutes})


@app.post("/api/marks")
def api_add_mark():
    body = request.get_json(silent=True) or {}
    data = load_data()
    subject_id = body.get("subject_id", "")
    name = str(body.get("name", "")).strip()
    if subject_id not in _subject_map(data):
        return _error("Pick a subject for this mark.")
    if not name:
        return _error("Give the assessment a name.")
    try:
        score = float(body.get("score"))
        out_of = float(body.get("out_of"))
    except (TypeError, ValueError):
        return _error("Score and total must be numbers.")
    if out_of <= 0 or out_of > 1000 or score < 0 or score > out_of:
        return _error("Check that score and total are within valid bounds.")
    mark_date = _parse_date(body.get("date")) if body.get("date") else date.today()
    if mark_date is None:
        return _error("That date is not valid.")
    mark = {
        "id": _new_id("m"),
        "subject_id": subject_id,
        "name": name[:80],
        "score": round(score, 2),
        "out_of": round(out_of, 2),
        "date": mark_date.isoformat(),
    }
    data["marks"].append(mark)
    save_data(data)
    return jsonify({"mark": mark}), 201


@app.delete("/api/marks/<mark_id>")
def api_delete_mark(mark_id):
    data = load_data()
    if not any(m["id"] == mark_id for m in data["marks"]):
        return _error("Mark not found.", 404)
    data["marks"] = [m for m in data["marks"] if m["id"] != mark_id]
    save_data(data)
    return jsonify({"ok": True})


@app.post("/api/reset")
def api_reset():
    reset_data()
    return jsonify({"ok": True})


def _prune_sessions(data):
    today = date.today().isoformat()
    data["study_sessions"] = [s for s in data.get("study_sessions", []) if s.get("date") == today]


def _weak_topics(data):
    history = data.get("quiz_history", [])
    if not history:
        return []
    by_topic = {}
    for h in history:
        key = f"{h.get('subject', '')}: {h.get('topic', '')}"
        by_topic.setdefault(key, []).append(h["score"] / h["total"] if h["total"] else 0)
    weak = [
        {"topic": key, "avg_pct": round(sum(scores) / len(scores) * 100), "quizzes": len(scores)}
        for key, scores in by_topic.items()
        if (sum(scores) / len(scores)) < 0.6
    ]
    weak.sort(key=lambda w: w["avg_pct"])
    return weak


def _timer_status(_data=None):
    browser_id = get_browser_id()
    with STATE_LOCK:
        timer = ACTIVE_TIMER.get((browser_id, "study"))
    if not timer:
        return {"running": False}
    return {"running": True, "subject_id": timer["subject_id"], "started_at": timer["started_at"]}


@app.get("/api/timer")
def api_timer_status():
    return jsonify(_timer_status())


@app.post("/api/timer/start")
def api_timer_start():
    body = request.get_json(silent=True) or {}
    subject_id = body.get("subject_id", "")
    data = load_data()
    if not any(s["id"] == subject_id for s in data.get("subjects", [])):
        return _error("Pick a subject first.")
    _prune_sessions(data)
    save_data(data)
    browser_id = get_browser_id()
    with STATE_LOCK:
        ACTIVE_TIMER[(browser_id, "study")] = {"subject_id": subject_id, "started_at": dt.now(timezone.utc).isoformat()}
    return jsonify({"ok": True, **_timer_status()})


@app.post("/api/timer/stop")
def api_timer_stop():
    browser_id = get_browser_id()
    with STATE_LOCK:
        timer = ACTIVE_TIMER.pop((browser_id, "study"), None)
    if not timer:
        return _error("No timer is running.")
    data = load_data()
    start = dt.fromisoformat(timer["started_at"])
    minutes = round((dt.now(timezone.utc) - start).total_seconds() / 60, 1)
    _prune_sessions(data)
    sessions = data.setdefault("study_sessions", [])
    sessions.append({
        "subject_id": timer["subject_id"],
        "minutes": minutes,
        "date": date.today().isoformat(),
        "started_at": timer["started_at"],
    })
    data["study_sessions"] = sessions[-100:]
    save_data(data)
    return jsonify({"ok": True, "minutes": minutes, **_timer_status()})


@app.post("/api/name")
def api_set_name():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name", "")).strip()
    if not name or len(name) > 40:
        return _error("Enter a name under 40 characters.")
    data = load_data()
    data["student_name"] = name
    save_data(data)
    return jsonify({"student_name": name})


if __name__ == "__main__":
    app.run(debug=True)
