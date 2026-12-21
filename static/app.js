/* Study Space front-end. Plain JavaScript, one file, shared by all pages. */

const PAGE = document.body.dataset.page;

const $ = (sel) => document.querySelector(sel);

function esc(value) {
  return String(value).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

function flash(message, isError) {
  const box = $("#flash");
  if (!box) return;
  box.textContent = message;
  box.hidden = false;
  box.className = "flash" + (isError ? " error" : "");
  clearTimeout(flash.timer);
  flash.timer = setTimeout(() => { box.hidden = true; }, 4000);
}

async function api(url, options) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });

  let body = {};
  try {
    body = await res.json();
  } catch (e) {
    /* empty body */
  }

  if (!res.ok) {
    throw new Error(body.error || "Something went wrong. Try again.");
  }

  return body;
}

function formData(form) {
  const out = {};
  new FormData(form).forEach((value, key) => {
    out[key] = value.trim();
  });
  return out;
}

function colorTag(color, text) {
  return `<span class="tag tag-${esc(color)}">${esc(text)}</span>`;
}

function todayISO() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}


/* ---------- home page ---------- */

function renderBooks(books) {
  const list = $("#book-list");

  if (!books.length) {
    list.innerHTML = '<p class="empty">No books yet. Add your first textbook below.</p>';
    return;
  }

  list.innerHTML = books.map((b) => {
    let statusLine;

    if (b.status === "reading") {
      statusLine = '<p class="small muted" data-progress="' + esc(b.id) + '">Reading the book... this can take a few minutes.</p>';
    } else if (b.chars < 200) {
      statusLine = '<p class="small muted">Still being read or empty.</p>';
    } else {
      statusLine = `<p class="small muted">${b.chars.toLocaleString()} characters scanned${b.pages ? " · " + b.pages + " pages" : ""}</p>`;
    }

    return `
      <div class="book-card ${b.status === "reading" ? "book-reading" : ""}">
        <div class="book-top">
          <h3>${esc(b.name)}</h3>
          <button type="button" class="link-btn" data-del-book="${esc(b.id)}">remove</button>
        </div>
        ${statusLine}
      </div>`;
  }).join("");

  pollReadingBooks(books);
}

function pollReadingBooks(books) {
  const reading = books.filter((b) => b.status === "reading");

  reading.forEach((b) => {
    const tick = async () => {
      try {
        const p = await api(`/api/textbooks/${b.id}/progress`);
        const el = document.querySelector(`[data-progress="${b.id}"]`);

        if (!el) return;

        if (p.error) {
          el.textContent = "Reading failed: " + p.error;
          return;
        }

        if (p.ready) {
          el.textContent = "Book read. Ready for quizzes.";
          setTimeout(() => {
            if (PAGE === "home") loadHome().catch(() => {});
          }, 1200);
          return;
        }

        el.textContent = `Reading the book... ${p.done} of ${p.total} pages.`;
        setTimeout(tick, 3000);

      } catch (e) {
        /* stop polling on error */
      }
    };

    tick();
  });
}

async function loadHome() {
  const data = await api("/api/overview");

  if (data.student_name) {
    $("#student-name").textContent = data.student_name;
  } else {
    $("#student-name").textContent = "friend";
  }

  const books = await api("/api/textbooks");
  renderBooks(books.textbooks);

  const taskSelect = $("#task-subject");

  taskSelect.innerHTML = data.subjects.map((s) =>
    `<option value="${esc(s.id)}">${esc(s.name)}</option>`
  ).join("");

  renderTasks(data.tasks);
  renderStudyNext(data.study_next, data.daily_minutes);

  const dueInput = $("#task-form").elements.due;

  if (!dueInput.value) {
    dueInput.value = todayISO();
  }
}

function taskMeta(t) {
  const bits = [
    colorTag(t.subject_color, t.subject_name),
    esc(t.type)
  ];

  if (t.days_left !== null && !t.done) {
    if (t.status === "overdue") {
      bits.push(`<span class="badge badge-overdue">${t.days_left === -1 ? "1 day late" : Math.abs(t.days_left) + " days late"}</span>`);
    } else if (t.status === "today") {
      bits.push('<span class="badge badge-today">due today</span>');
    }
  }

  bits.push(
    esc(t.due_label) + " · " +
    t.minutes + " min · " +
    esc(t.priority) + " priority"
  );

  return bits.join(" ");
}

function renderTasks(tasks) {
  const list = $("#task-list");

  const open = tasks.filter((t) => !t.done);
  const finished = tasks.filter((t) => t.done);

  const row = (t) => `
    <li class="task status-${esc(t.status)} ${t.done ? "done" : ""}">
      <button
        type="button"
        class="task-check"
        title="Mark done or not done"
        data-toggle="${esc(t.id)}"
        aria-label="Mark '${esc(t.title)}' ${t.done ? "not done" : "done"}"
      >${t.done ? "OK" : ""}</button>

      <div class="task-body">
        <p class="task-title">${esc(t.title)}</p>
        <div class="task-meta">${taskMeta(t)}</div>
      </div>

      <button type="button" class="link-btn" data-del-task="${esc(t.id)}">
        delete
      </button>
    </li>`;

  list.innerHTML =
    (open.length
      ? open.map(row).join("")
      : '<li class="empty">Nothing to do. Add some work above.</li>') +

    (finished.length
      ? `<li class="empty">Finished (${finished.length})</li>` + finished.map(row).join("")
      : "");
}

function renderStudyNext(next, daily) {
  const box = $("#study-next");

  if (!box) return;

  if (!next) {
    box.className = "next-box empty";
    box.innerHTML = `
      <p class="eyebrow">Study this next</p>
      <p>Nothing to plan yet. Add a task, or enjoy the free time.</p>`;
    return;
  }

  box.className = "next-box";

  box.innerHTML = `
    <p class="eyebrow">Study this next · ${esc(next.day_label)}</p>
    <h3>${esc(next.title)}</h3>
    <div class="task-meta">
      ${colorTag(next.subject_color, next.subject_name)}
      ${esc(next.due_label)} · ${next.minutes} min
      ${next.overdue ? '<span class="badge badge-overdue">overdue</span>' : ""}
    </div>
    <p class="small muted">Based on ${daily} min/day. See the full plan on My Progress.</p>`;
}

function startNameEdit() {
  const span = $("#student-name");

  if (span.querySelector("input")) return;

  const current = span.textContent.trim();
  const form = document.createElement("form");

  form.className = "edit-name-form";

  form.innerHTML = `
    <input
      type="text"
      maxlength="40"
      value="${esc(current === "friend" ? "" : current)}"
      placeholder="Your name"
      required
      aria-label="Your name"
    >
    <button type="submit" class="btn">Save</button>`;

  span.textContent = "";
  span.appendChild(form);

  form.querySelector("input").focus();
  form.querySelector("input").select();

  form.addEventListener("submit", async (e) => {
    e.preventDefault();

    const name = form.querySelector("input").value.trim();

    if (!name) {
      renderNameBack(current);
      return;
    }

    try {
      const result = await api("/api/name", {
        method: "POST",
        body: JSON.stringify({ name })
      });

      renderNameBack(result.student_name);
      flash("Name saved.");

    } catch (err) {
      flash(err.message, true);
      renderNameBack(current);
    }
  });

  form.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      renderNameBack(current);
    }
  });

  function renderNameBack(value) {
    span.textContent = value || "friend";
  }
}

function bindHome() {
  $("#student-name").addEventListener("click", startNameEdit);

  /* Add textbook */

  $("#book-form").addEventListener("submit", async (e) => {
    e.preventDefault();

    const form = e.target;
    const body = new FormData(form);
    const btn = form.querySelector('button[type="submit"]');

    btn.disabled = true;
    btn.textContent = "Reading book...";

    try {
      const res = await fetch("/api/textbooks", {
        method: "POST",
        body
      });

      const data = await res.json().catch(() => ({}));

      if (!res.ok) {
        throw new Error(data.error || "Upload failed. Try again.");
      }

      form.reset();

      await loadHome();

      flash("Book added. It is now available in Quiz Maker and Simple Explainer.");

    } catch (err) {
      flash(err.message, true);

    } finally {
      btn.disabled = false;
      btn.textContent = "Add book";
    }
  });

  /* Remove textbook */

  $("#book-list").addEventListener("click", async (e) => {
    const del = e.target.closest("[data-del-book]");

    if (!del) return;

    if (!confirm("Remove this book? Quizzes made from it will stop working.")) {
      return;
    }

    try {
      await api(`/api/textbooks/${del.dataset.delBook}`, {
        method: "DELETE"
      });

      await loadHome();

    } catch (err) {
      flash(err.message, true);
    }
  });

  /* Add task */

  $("#task-form").addEventListener("submit", async (e) => {
    e.preventDefault();

    const body = formData(e.target);

    try {
      await api("/api/tasks", {
        method: "POST",
        body: JSON.stringify(body)
      });

      e.target.reset();
      e.target.elements.due.value = todayISO();

      await loadHome();

    } catch (err) {
      flash(err.message, true);
    }
  });

  /* Toggle or delete tasks */

  $("#task-list").addEventListener("click", async (e) => {
    const toggle = e.target.closest("[data-toggle]");
    const del = e.target.closest("[data-del-task]");

    if (!toggle && !del) return;

    try {
      if (toggle) {
        await api(`/api/tasks/${toggle.dataset.toggle}/toggle`, {
          method: "POST",
          body: "{}"
        });
      } else {
        await api(`/api/tasks/${del.dataset.delTask}`, {
          method: "DELETE"
        });
      }

      await loadHome();

    } catch (err) {
      flash(err.message, true);
    }
  });
}


/* ---------- Claude-powered quiz maker ---------- */

let BOOKQUIZ = null;

async function loadBookQuizBooks() {
  const data = await api("/api/textbooks");
  const sel = $("#bookquiz-book");

  if (!data.textbooks.length) {
    sel.innerHTML = '<option value="">No textbooks yet — add one on the Home page</option>';
    return;
  }

  sel.innerHTML = data.textbooks.map((b) =>
    `<option value="${esc(b.id)}">${esc(b.name)}</option>`
  ).join("");
}

function renderBookQuizQuestion(q) {
  const area = $("#bookquiz-area");
  const number = Math.min(Math.max(Number(q.number) || 1, 1), Number(q.total) || 5);
  const total = Number(q.total) || 5;

  if (BOOKQUIZ && BOOKQUIZ.id === q.id && BOOKQUIZ.number === number && area.dataset.renderedQid === q.id) {
    return;
  }

  BOOKQUIZ = { ...q, number, total };
  area.hidden = false;
  area.dataset.renderedQid = q.id;

  area.innerHTML = `
    <div class="quiz-meta">
      <span>Question ${number} of ${total}</span>
      <span>Generated by Claude from your textbook</span>
    </div>

    <p class="quiz-q">${esc(q.question)}</p>

    <div class="quiz-options">
      ${q.options.map((opt, i) => `
        <button
          type="button"
          class="quiz-option"
          data-choice="${i}"
          data-qid="${esc(q.id)}"
        >${esc(opt)}</button>
      `).join("")}
    </div>`;
}

function renderBookQuizFeedback(result) {
  const area = $("#bookquiz-area");
  const chosenIndex = result.chosen_index ?? result.chosenIndex;

  area.querySelectorAll(".quiz-option").forEach((b, i) => {
    b.disabled = true;

    if (i === result.correct_index) {
      b.classList.add("correct");
    } else if (Number(b.dataset.choice) === Number(chosenIndex)) {
      b.classList.add("wrong");
    }
  });

  const div = document.createElement("div");
  div.className = "quiz-feedback" + (result.was_correct ? "" : " bad");
  div.innerHTML = `
    <p>
      <strong>
        ${result.was_correct
          ? "Correct."
          : "Not quite. The answer is " + esc(result.correct_answer) + "."}
      </strong>
    </p>
    <p>${esc(result.explanation)}</p>`;

  area.appendChild(div);

  clearTimeout(BOOKQUIZ_TIMER);
  if (result.done) {
    BOOKQUIZ = null;
    area.dataset.renderedQid = "";
    renderBookQuizSummary(result.summary);
  } else {
    const nextNumber = Math.min(
      Number(result.number) || ((BOOKQUIZ ? BOOKQUIZ.number : 1) + 1),
      Number(result.total) || 5
    );
    const total = Number(result.total) || 5;

    BOOKQUIZ_TIMER = setTimeout(() => {
      renderBookQuizQuestion({
        ...result.question,
        number: nextNumber,
        total,
      });
    }, 1800);
  }
}
function renderBookQuizSummary(summary) {
  const area = $("#bookquiz-area");

  const rows = summary.results.map((r) => `
    <li class="${r.was_correct ? "" : "wrong"}">
      <p><strong>${esc(r.question)}</strong></p>

      <p>
        Your answer: ${esc(r.chosen)}
        ${r.was_correct ? "" : " — correct answer: " + esc(r.correct_answer)}
      </p>

      <p class="small muted">${esc(r.explanation)}</p>
    </li>
  `).join("");

  const weakNote =
    summary.total > 0 && (summary.score / summary.total) < 0.6
      ? '<p class="warn-line">Score under 3 — this topic has been added to your weak topics on My Progress.</p>'
      : "";

  const div = document.createElement("div");

  div.innerHTML = `
    <h3 class="summary-title">
      Quiz finished: ${summary.score} of ${summary.total} correct.
    </h3>

    ${weakNote}

    <ul class="results">${rows}</ul>

    <p class="button-row">
      <button type="button" class="btn" id="bookquiz-again">
        Generate another quiz
      </button>
    </p>`;

  area.appendChild(div);

  $("#bookquiz-again").addEventListener("click", () => {
    BOOKQUIZ = null;
    $("#bookquiz-area").hidden = true;
    $("#bookquiz-area").innerHTML = "";
    $("#bookquiz-start").disabled = false;
  });
}

async function startBookQuiz() {
  const book_id = $("#bookquiz-book").value;
  const query = $("#bookquiz-query").value.trim();

  const button = $("#bookquiz-start");
  const area = $("#bookquiz-area");

  if (!book_id) {
    flash("Add a textbook on the Home page before generating a quiz.", true);
    return;
  }

  if (!query) {
    flash("Enter a topic for your quiz.", true);
    return;
  }

  button.disabled = true;
  button.textContent = "Generating...";

  area.hidden = false;

  area.innerHTML = `
    <p class="empty">
      Claude is reading the relevant textbook passages and preparing five questions.
      This may take a little while.
    </p>`;

  try {
    const data = await api("/api/book-quiz/start", {
      method: "POST",
      body: JSON.stringify({ book_id, query })
    });

    BOOKQUIZ = {
      id: data.quiz_id,
      total: data.total
    };

    renderBookQuizQuestion({
      ...data.question,
      number: data.number,
      total: data.total
    });

  } catch (err) {
    area.innerHTML = `<p class="warn-line">${esc(err.message)}</p>`;
    BOOKQUIZ = null;

  } finally {
    button.disabled = false;
    button.textContent = "Generate";
  }
}

async function answerBookQuiz(choice, qid) {
  if (!BOOKQUIZ) return;

  try {
    const result = await api("/api/book-quiz/answer", {
      method: "POST",
      body: JSON.stringify({
        quiz_id: BOOKQUIZ.id,
        question_id: qid,
        choice
      })
    });

    result.chosenIndex = choice;

    renderBookQuizFeedback(result);

  } catch (err) {
    flash(err.message, true);

    BOOKQUIZ = null;
    $("#bookquiz-area").hidden = true;
    $("#bookquiz-start").disabled = false;
  }
}


/* ---------- Claude-powered simple explainer ---------- */

async function runExplain() {
  const subject_id = $("#explain-subject").value;
  const topic = $("#explain-topic").value.trim();

  if (!topic) {
    flash("Type the name of the topic you find hard.", true);
    return;
  }

  const area = $("#explain-area");

  area.hidden = false;
  area.innerHTML = '<p class="empty">Preparing your explanation...</p>';

  const button = $("#explain-go");

  button.disabled = true;
  button.textContent = "Explaining...";

  try {
    const result = await api("/api/explain", {
      method: "POST",
      body: JSON.stringify({ subject_id, topic })
    });

    if (result.ai) {
      const booksLine =
        result.used_books && result.used_books.length
          ? `<p class="small muted">Textbook context: ${esc(result.used_books.join(", "))}</p>`
          : "";

      area.innerHTML = `
        <div class="explain-box ai">
          <h3>${esc(result.topic)} — explained simply</h3>

          <p class="explain-ai-text">
            ${esc(result.steps?.[0]?.text || "No explanation was returned.")}
          </p>

          ${booksLine}

          ${result.note
            ? `<p class="small muted">${esc(result.note)}</p>`
            : ""}
        </div>`;

    } else {
      const steps = (result.steps || []).map((s) => {
        if (s.kind === "imagine") {
          return `<p class="explain-imagine">${esc(s.text)}</p>`;
        }

        if (s.kind === "book") {
          return `<p class="explain-book">${esc(s.text)}</p>`;
        }

        if (s.kind === "check") {
          return `<p class="explain-check">${esc(s.text)}</p>`;
        }

        return `<p>${esc(s.text)}</p>`;
      }).join("");

      area.innerHTML = `
        <div class="explain-box">
          <h3>${esc(result.topic)} — explained simply</h3>
          ${steps}
        </div>`;
    }

  } catch (err) {
    area.innerHTML = `
      <div class="explain-box">
        <p class="warn-line">${esc(err.message)}</p>
      </div>`;

  } finally {
    button.disabled = false;
    button.textContent = "Explain it simply";
  }
}


/* ---------- learning page ---------- */

let LEARNING = null;

function renderNotes() {
  const filter = $("#note-filter").value;

  const notes = LEARNING.notes.filter((n) =>
    !filter || n.subject_id === filter
  );

  const list = $("#note-list");

  if (!notes.length) {
    list.innerHTML = '<p class="empty">No notes here yet. Add one below.</p>';
    return;
  }

  list.innerHTML = notes.map((n) => {
    const cards = (n.cards || []).map((c, i) => `
      <details class="flash">
        <summary>Card ${i + 1}: ${esc(c.front)}</summary>
        <p>${esc(c.back)}</p>
      </details>
    `).join("");

    return `
      <article class="note-card edge-${esc(n.subject_color)}">
        <div class="note-head">
          <h3>${esc(n.title)}</h3>

          <div class="task-meta">
            ${colorTag(n.subject_color, n.subject_name)}

            <button
              type="button"
              class="link-btn"
              data-del-note="${esc(n.id)}"
            >delete</button>
          </div>
        </div>

        <p class="note-text">${esc(n.text)}</p>

        ${cards ? `<div class="flashcards">${cards}</div>` : ""}
      </article>`;
  }).join("");
}

async function loadLearning() {
  LEARNING = await api("/api/learning");

  const filter = $("#note-filter");

  filter.innerHTML =
    '<option value="">All subjects</option>' +
    LEARNING.subjects.map((s) =>
      `<option value="${esc(s.id)}">${esc(s.name)}</option>`
    ).join("");

  const noteSub = $("#note-subject");

  noteSub.innerHTML = LEARNING.subjects.map((s) =>
    `<option value="${esc(s.id)}">${esc(s.name)}</option>`
  ).join("");

  $("#explain-subject").innerHTML = LEARNING.subjects.map((s) =>
    `<option value="${esc(s.id)}">${esc(s.name)}</option>`
  ).join("");

  renderNotes();

  loadBookQuizBooks().catch((err) => flash(err.message, true));
}

function bindLearning() {
  $("#note-filter").addEventListener("change", renderNotes);

  $("#bookquiz-start").addEventListener("click", startBookQuiz);

  $("#bookquiz-area").addEventListener("click", (e) => {
    const opt = e.target.closest(".quiz-option");

    if (opt && !opt.disabled) {
      answerBookQuiz(Number(opt.dataset.choice), opt.dataset.qid);
    }
  });

  $("#explain-go").addEventListener("click", runExplain);

  $("#explain-topic").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runExplain();
    }
  });

  /* Add note */

  $("#note-form").addEventListener("submit", async (e) => {
    e.preventDefault();

    const body = formData(e.target);

    try {
      await api("/api/notes", {
        method: "POST",
        body: JSON.stringify(body)
      });

      e.target.reset();

      LEARNING = await api("/api/learning");

      $("#note-filter").value = body.subject_id;

      renderNotes();

      flash("Note saved.");

    } catch (err) {
      flash(err.message, true);
    }
  });

  /* Delete note */

  $("#note-list").addEventListener("click", async (e) => {
    const del = e.target.closest("[data-del-note]");

    if (!del) return;

    try {
      await api(`/api/notes/${del.dataset.delNote}`, {
        method: "DELETE"
      });

      LEARNING = await api("/api/learning");

      renderNotes();

    } catch (err) {
      flash(err.message, true);
    }
  });
}


/* ---------- progress page ---------- */

let TIMER_INTERVAL = null;

function renderProgress(data) {
  const box = $("#progress-summary");
  const overall = data.tasks;

  const subjectRows = data.per_subject.map((s) => `
    <div class="progress-block">
      <div class="progress-line">
        <span>${colorTag(s.color, s.name)}</span>
        <span>${s.done}/${s.total} done</span>
      </div>

      <div class="bar">
        <div style="width:${s.percent}%"></div>
      </div>
    </div>
  `).join("");

  const quizzes = data.quiz_history.length
    ? `<ul class="plain-list">
        ${data.quiz_history.map((q) =>
          `<li>${esc(q.subject)} — ${esc(q.topic)}: ${q.score}/${q.total} (level ${q.level_reached})</li>`
        ).join("")}
      </ul>`
    : '<p class="empty">No quizzes taken yet. Try the Quiz Maker on My Learning.</p>';

  const studyLine = data.study_today
    ? `<p class="small muted">Study time today: ${data.study_today} minutes.</p>`
    : '<p class="small muted">No study sessions recorded today yet. Use the timer below.</p>';

  box.innerHTML = `
    <p>
      <strong>${overall.done} of ${overall.total}</strong>
      tasks finished (${overall.percent}%).
    </p>

    <div class="bar">
      <div style="width:${overall.percent}%"></div>
    </div>

    <h3>Per subject</h3>

    ${subjectRows || '<p class="empty">No subjects yet.</p>'}

    <h3>Recent quizzes</h3>

    ${quizzes}

    ${studyLine}

    <p class="small muted">
      Study time planned for the next 7 days:
      ${data.planner.total_planned_minutes} minutes.
    </p>`;
}

function renderTimer(data) {
  const sel = $("#timer-subject-select");

  if (data.running) {
    if (sel && data.subject_id) {
      sel.value = data.subject_id;
    }

    if (sel) {
      sel.disabled = true;
    }

    const label = sel?.selectedOptions[0]?.textContent || "studying";

    $("#timer-subject").textContent =
      `Timer running: ${label} since ${
        data.started_at
          ? new Date(data.started_at).toLocaleTimeString([], {
              hour: "2-digit",
              minute: "2-digit"
            })
          : ""
      }`;

    $("#timer-toggle").textContent = "Stop timer";
    $("#timer-display").hidden = false;

    startTimerTick(data.started_at);

  } else {
    if (sel) {
      sel.disabled = false;
    }

    $("#timer-subject").textContent =
      "Choose a subject and press Start.";

    $("#timer-toggle").textContent = "Start timer";
    $("#timer-display").hidden = true;

    if (TIMER_INTERVAL) {
      clearInterval(TIMER_INTERVAL);
      TIMER_INTERVAL = null;
    }
  }
}

function startTimerTick(startedAt) {
  if (TIMER_INTERVAL) {
    clearInterval(TIMER_INTERVAL);
  }

  const display = $("#timer-display");

  const update = () => {
    if (!startedAt) return;

    const start = new Date(startedAt);
    const diff = Math.max(
      0,
      Math.floor((Date.now() - start.getTime()) / 1000)
    );

    const m = String(Math.floor(diff / 60)).padStart(2, "0");
    const s = String(diff % 60).padStart(2, "0");

    if (display) {
      display.textContent = `${m}:${s}`;
    }
  };

  update();

  TIMER_INTERVAL = setInterval(update, 1000);
}

function renderStudyBySubject(breakdown) {
  const box = $("#study-breakdown");

  if (!box) return;

  if (!breakdown.length) {
    box.innerHTML = "";
    return;
  }

  box.innerHTML = `
    <h3 class="study-breakdown-title">
      Study time by subject today
    </h3>

    <ul class="plain-list">
      ${breakdown.map((s) =>
        `<li>${colorTag(s.color, s.name)} — ${s.minutes} min</li>`
      ).join("")}
    </ul>`;
}

function renderWeakTopics(topics) {
  const box = $("#weak-topics");

  if (!topics.length) {
    box.innerHTML =
      '<p class="empty">No weak topics yet. Take a few quizzes to see where you can improve.</p>';
    return;
  }

  box.innerHTML = `
    <ul class="plain-list">
      ${topics.map((t) =>
        `<li>
          <strong>${esc(t.topic)}</strong> —
          average ${t.avg_pct}% across ${t.quizzes}
          quiz${t.quizzes > 1 ? "zes" : "z"}
        </li>`
      ).join("")}
    </ul>`;
}

function renderGrades(data) {
  const box = $("#grade-summary");

  const blocks = data.grades.subjects.map((g) => {
    const rows = g.marks.map((m) => `
      <tr>
        <td>${esc(m.name)}</td>
        <td>${m.score} / ${m.out_of}</td>
        <td>${m.percent}%</td>
        <td>
          <button
            type="button"
            class="link-btn"
            data-del-mark="${esc(m.id)}"
          >remove</button>
        </td>
      </tr>
    `).join("");

    const avgLine = g.average !== null
      ? `<p class="grade-line">Average: ${g.average}% — grade ${esc(g.band)}.</p>`
      : "";

    return `
      <div class="grade-block edge-${esc(g.color)}">
        <h3>${esc(g.name)}</h3>

        ${g.marks.length
          ? `<table class="marks">
              <tr>
                <th>Assessment</th>
                <th>Score</th>
                <th>Percent</th>
                <th></th>
              </tr>
              ${rows}
            </table>`
          : ""}

        ${avgLine}
      </div>`;
  }).join("");

  const overallLine = data.grades.overall_average !== null
    ? `<p class="grade-line">
        <strong>
          All subjects: average ${data.grades.overall_average}%
          — grade ${esc(data.grades.overall_band)}.
        </strong>
      </p>`
    : "";

  box.innerHTML =
    (blocks || '<p class="empty">Add a subject first, then add marks.</p>') +
    overallLine;
}

function renderPlan(planner) {
  const box = $("#plan-list");

  if (!box) return;

  if (!planner.days) {
    box.innerHTML = '<p class="empty">No plan yet.</p>';
    return;
  }

  const days = planner.days.map((d) => {
    if (!d.sessions.length) {
      return `
        <div class="plan-day">
          <h4>
            <span>${esc(d.label)}</span>
            <span>0 min</span>
          </h4>

          <p class="empty-day">Free — nothing left to schedule.</p>
        </div>`;
    }

    const rows = d.sessions.map((s) => `
      <li>
        ${colorTag(s.subject_color, s.subject_name)}
        <span>${esc(s.title)}</span>

        <span class="small muted">
          ${esc(s.due_label)}
          ${s.overdue ? " · overdue" : ""}
          · ${s.minutes} min
        </span>
      </li>
    `).join("");

    return `
      <div class="plan-day">
        <h4>
          <span>${esc(d.label)}</span>
          <span>${d.total_minutes} min</span>
        </h4>

        <ul>${rows}</ul>
      </div>`;
  }).join("");

  const warn = planner.unscheduled_minutes > 0
    ? `<p class="warn-line">
        About ${planner.unscheduled_minutes} minutes of work did not fit
        into the next 7 days. Add more minutes per day, finish some tasks,
        or accept some late nights.
      </p>`
    : "";

  const next = planner.study_next
    ? `<p>
        <strong>Start with:</strong>
        ${esc(planner.study_next.title)}
        (${esc(planner.study_next.day_label.toLowerCase())}).
      </p>`
    : '<p class="empty">Nothing to plan. Add tasks on the Home page first.</p>';

  box.innerHTML = next + days + warn;
}

function renderSubjectPrefs(data) {
  const box = $("#subject-prefs");

  if (!box) return;

  const prefs = {};

  (data.subject_prefs || []).forEach((p) => {
    prefs[p.subject_id] = p;
  });

  if (!data.per_subject.length) {
    box.innerHTML = '<p class="empty">Add subjects on the Home page first.</p>';
    return;
  }

  box.innerHTML = data.per_subject.map((s) => {
    const p = prefs[s.subject_id] || {};
    const importance = p.importance || 0;

    return `
      <div class="subject-plan-row">
        <label class="pref-pick">
          <input
            type="checkbox"
            class="pref-on"
            data-subject="${esc(s.subject_id)}"
            ${p.importance ? "checked" : ""}
          >

          ${colorTag(s.color, s.name)}
        </label>

        <span class="importance-bar">
          <div style="width:${importance * 20}%"></div>
        </span>

        <input
          type="range"
          class="pref-imp"
          data-subject="${esc(s.subject_id)}"
          min="0"
          max="5"
          step="1"
          value="${importance}"
          aria-label="Importance of ${esc(s.name)}"
        >
      </div>`;
  }).join("");
}

function renderSubjectPlan(split, minutes) {
  const box = $("#subject-plan-result");

  if (!box) return;

  if (!split.length) {
    box.innerHTML =
      '<p class="empty">Tick a subject first and enter your minutes.</p>';
    return;
  }

  const total = split.reduce((sum, s) => sum + s.minutes, 0);

  const rows = split.map((s) => `
    <li>
      ${colorTag(s.color, s.name)} —
      <strong>${s.minutes} min</strong>

      <span class="small muted">
        (importance ${s.importance}
        ${s.pending_tasks
          ? `, ${s.pending_tasks} task${s.pending_tasks > 1 ? "s" : ""} to do`
          : ""})
      </span>
    </li>
  `).join("");

  box.innerHTML = `
    <h3 class="study-breakdown-title">Your plan for today</h3>

    <ul class="plain-list">${rows}</ul>

    <p class="plan-summary-line">
      ${total} of ${minutes} minutes used.
    </p>`;
}

function collectPrefs() {
  const out = [];

  document.querySelectorAll("#subject-prefs .subject-plan-row").forEach((row) => {
    const on = row.querySelector(".pref-on");
    const imp = row.querySelector(".pref-imp");
    const value = Number(imp.value);

    out.push({
      subject_id: on.dataset.subject,
      importance: on.checked && value > 0 ? value : 0
    });
  });

  return out;
}

async function loadProgress() {
  const data = await api("/api/progress");

  renderProgress(data);
  renderGrades(data);
  renderPlan(data.planner);

  const timerSel = $("#timer-subject-select");
  const timerPrev = timerSel ? timerSel.value : "";

  if (timerSel) {
    timerSel.innerHTML = data.per_subject.map((s) =>
      `<option value="${esc(s.subject_id)}">${esc(s.name)}</option>`
    ).join("");

    const runningSubject =
      data.timer && data.timer.running
        ? data.timer.subject_id
        : null;

    timerSel.value =
      runningSubject ||
      (data.per_subject.some((s) => s.subject_id === timerPrev)
        ? timerPrev
        : (data.per_subject[0]?.subject_id || ""));
  }

  renderTimer(data.timer);
  renderStudyBySubject(data.study_by_subject);
  renderWeakTopics(data.weak_topics);

  const subjectSel = $("#mark-subject");

  subjectSel.innerHTML = data.per_subject.map((s) =>
    `<option value="${esc(s.subject_id)}">${esc(s.name)}</option>`
  ).join("");

  renderSubjectPrefs(data);
}

function bindProgress() {
  /* Add marks */

  $("#mark-form").addEventListener("submit", async (e) => {
    e.preventDefault();

    const body = formData(e.target);

    try {
      await api("/api/marks", {
        method: "POST",
        body: JSON.stringify(body)
      });

      e.target.reset();
      e.target.elements.out_of.value = "100";

      await loadProgress();

      flash("Mark added.");

    } catch (err) {
      flash(err.message, true);
    }
  });

  /* Remove marks */

  $("#grade-summary").addEventListener("click", async (e) => {
    const del = e.target.closest("[data-del-mark]");

    if (!del) return;

    try {
      await api(`/api/marks/${del.dataset.delMark}`, {
        method: "DELETE"
      });

      await loadProgress();

    } catch (err) {
      flash(err.message, true);
    }
  });

  /* Subject preferences */

  $("#subject-prefs").addEventListener("input", (e) => {
    const slider = e.target.closest(".pref-imp");

    if (!slider) return;

    const row = slider.closest(".subject-plan-row");
    const value = Number(slider.value);

    row.querySelector(".pref-on").checked = value > 0;

    row.querySelector(".importance-bar > div").style.width =
      (value * 20) + "%";
  });

  $("#subject-prefs").addEventListener("change", (e) => {
    const check = e.target.closest(".pref-on");

    if (!check) return;

    const row = check.closest(".subject-plan-row");
    const slider = row.querySelector(".pref-imp");

    if (check.checked && Number(slider.value) === 0) {
      slider.value = 3;
      row.querySelector(".importance-bar > div").style.width = "60%";
    }

    if (!check.checked) {
      slider.value = 0;
      row.querySelector(".importance-bar > div").style.width = "0%";
    }
  });

  /* Subject study plan */

  $("#subject-plan-form").addEventListener("submit", async (e) => {
    e.preventDefault();

    const minutes = $("#plan-minutes").value;

    try {
      await api("/api/subject-prefs", {
        method: "POST",
        body: JSON.stringify({ prefs: collectPrefs() })
      });

      const data = await api("/api/subject-plan", {
        method: "POST",
        body: JSON.stringify({ minutes })
      });

      renderSubjectPlan(data.split, data.minutes);

      flash("Plan updated.");

    } catch (err) {
      flash(err.message, true);
    }
  });

  /* Study timer */

  $("#timer-toggle").addEventListener("click", async () => {
    try {
      const data = await api("/api/timer");

      if (data.running) {
        const result = await api("/api/timer/stop", {
          method: "POST",
          body: "{}"
        });

        flash(`Timer stopped. You studied for ${result.minutes} minutes.`);

      } else {
        const subject_id =
          $("#timer-subject-select")?.value || "";

        if (!subject_id) {
          flash("Pick a subject first.", true);
          return;
        }

        await api("/api/timer/start", {
          method: "POST",
          body: JSON.stringify({ subject_id })
        });

        flash("Timer started.");
      }

      await loadProgress();

    } catch (err) {
      flash(err.message, true);
    }
  });

  /* Reset data */

  $("#reset-data").addEventListener("click", async () => {
    if (!confirm("Reset everything back to the sample data? Your added subjects, tasks and marks will be removed.")) {
      return;
    }

    await api("/api/reset", {
      method: "POST",
      body: "{}"
    });

    await loadProgress();

    flash("Sample data restored.");
  });
}


/* ---------- boot ---------- */

document.addEventListener("DOMContentLoaded", () => {
  if (PAGE === "home") {
    loadHome().catch((e) => flash(e.message, true));
    bindHome();
  }

  if (PAGE === "learning") {
    loadLearning().catch((e) => flash(e.message, true));
    bindLearning();
  }

  if (PAGE === "progress") {
    loadProgress().catch((e) => flash(e.message, true));
    bindProgress();
  }
});
