// B8-1 Note Quizzes checks (docs/vo-ghi/API-CONTRACT.md 10). Called from suite.mjs.
// Covers both /notes and /quiz across:
//   1. features.note_quiz: true (full lifecycle, errors 422/429/502/503, focus/portal/z-index, 390px)
//   2. Per-user feature cache isolation across account switches without page reload
//   3. features.note_quiz: false, missing field (pre-B8-1), and legacy backend (hidden cleanly, 0 /quizzes requests)
//   4. Static quiz set (/quiz/1) regression
import { BASE, check, noPageOverflow, resetWorld, settled, signIn, signOut, world } from "./lib.mjs";
import { baseNotes, makeFakeNoteQuiz } from "./notesBackend.mjs";

const AI_LABEL = "Câu hỏi ôn tập do AI tạo từ văn bản luật";

export async function runNoteQuizChecks({ open, shot, waitUntil }) {
  const log = (method, pattern) => world.notes.log.filter((entry) => entry.method === method && pattern.test(entry.path));
  const quizRequests = () => world.notes.log.filter((entry) => /\/quizzes/.test(entry.path));
  const shows = (locator, timeout = 5000) => locator.first().waitFor({ timeout }).then(() => true, () => false);
  const idOf = (index) => world.notes.items[index].id;

  // ================================================================== 1. /notes with note_quiz: true (1440x900)
  resetWorld();
  world.notes = baseNotes("v2", { seed: true, noteQuiz: true });
  let { context, page } = await open();

  await page.goto(`${BASE}/notes?id=${idOf(0)}`);
  await page.getByTestId("note-content").waitFor({ timeout: 20000 });
  await settled(page);

  check("note-quiz /notes: section shown with AI label and empty state",
    (await shows(page.getByTestId("note-quiz-section")))
    && (await page.getByTestId("note-quiz-section").innerText()).includes(AI_LABEL)
    && (await shows(page.getByTestId("note-quiz-empty"))));

  // Unsaved state: editing existing note with unsaved changes locks "Tạo trắc nghiệm" with a clear hint.
  await page.getByRole("button", { name: "Sửa ghi chú" }).click();
  await page.getByTestId("note-form").waitFor({ timeout: 5000 });
  await page.getByTestId("note-form-content").fill(`${world.notes.items[0].content} (đang sửa)`);
  check("note-quiz /notes: unsaved edit disables create button with hint",
    (await page.getByTestId("note-quiz-create").isDisabled()) && (await shows(page.getByTestId("note-quiz-unsaved-hint"))));
  await page.getByRole("button", { name: "Hủy" }).click();
  await page.getByTestId("note-content").waitFor({ timeout: 5000 });

  // Unsaved state: creating a brand-new note disables create button and sends no GET /quizzes.
  const quizGetsBeforeNew = log("GET", /\/quizzes/).length;
  await page.getByRole("button", { name: "Ghi chú mới" }).click();
  await page.getByTestId("note-form").waitFor({ timeout: 5000 });
  check("note-quiz /notes: new unsaved note disables create button with hint and fires no GET /quizzes",
    (await page.getByTestId("note-quiz-create").isDisabled())
    && (await page.getByTestId("note-quiz-unsaved-hint").innerText()).includes("Lưu ghi chú")
    && log("GET", /\/quizzes/).length === quizGetsBeforeNew);
  await page.getByRole("button", { name: "Hủy" }).click();

  // Pick note 0 (cites Điều 117 & Điều 118 BLTTHS) and generate with delay to check busy state + double-click lock.
  await page.locator(`[data-testid="note-list-item"][data-note-id="${idOf(0)}"]`).click();
  await page.getByTestId("note-content").waitFor({ timeout: 10000 });
  await settled(page);
  world.notes.quizCreateDelay = 500;
  const createBtn = page.getByTestId("note-quiz-create");
  await createBtn.click();
  check("note-quiz /notes: generating disables button and shows status",
    (await createBtn.isDisabled()) && (await shows(page.getByTestId("note-quiz-generating"))));
  // Wait for modal to open automatically on 201 Created.
  const modal = page.getByTestId("note-quiz-modal");
  check("note-quiz /notes: POST creates quiz (only once) and opens modal",
    (await shows(modal, 8000)) && log("POST", /\/quizzes$/).length === 1);
  world.notes.quizCreateDelay = 0;

  // Verify portal to document.body, z-index = 60, AI label, and no answer key leaked before submit.
  const modalMeta = await page.evaluate(() => {
    const overlay = document.querySelector('[data-testid="note-quiz-modal-overlay"]');
    const text = document.querySelector('[data-testid="note-quiz-modal"]')?.innerText ?? "";
    return {
      portalled: overlay?.parentElement === document.body,
      zIndex: overlay ? getComputedStyle(overlay).zIndex : null,
      hasAiLabel: text.includes("Câu hỏi ôn tập do AI tạo từ văn bản luật"),
      leaksExplanation: text.includes("Giải thích giả định")
    };
  });
  check("note-quiz modal: portalled to body, z-index 60, AI label visible, no pre-submit answer leak",
    modalMeta.portalled && modalMeta.zIndex === "60" && modalMeta.hasAiLabel && !modalMeta.leaksExplanation);
  check("note-quiz modal: submit disabled until all 3 questions answered",
    (await modal.getByTestId("quiz-question-card").count()) === 3
    && (await modal.getByTestId("quiz-submit-button").isDisabled()));

  await shot(page, "note-quiz-desktop-taking");

  // Answer 2 right, 1 wrong -> submit -> server grades 2/3.
  const cards = modal.getByTestId("quiz-question-card");
  await cards.nth(0).getByText("Phương án A đúng").click();
  await cards.nth(1).getByText("Nhận định 1 sai").click();
  await cards.nth(2).getByText("Mốc 3 đúng").click();
  check("note-quiz modal: submit enabled once all answered", await modal.getByTestId("quiz-submit-button").isEnabled());
  await modal.getByTestId("quiz-submit-button").click();

  check("note-quiz modal: server grades 2/3 and shows green/red cards + explanation + correct answer",
    (await shows(modal.getByTestId("quiz-result-summary")))
    && (await modal.getByTestId("quiz-result-score").innerText()) === "2/3"
    && (await modal.locator('[data-testid="quiz-result-card"][data-correct="true"]').count()) === 2
    && (await modal.locator('[data-testid="quiz-result-card"][data-correct="false"]').count()) === 1
    && (await modal.innerText()).includes("Đáp án đúng: Nhận định 2 đúng")
    && (await modal.innerText()).includes("Giải thích giả định"));

  await shot(page, "note-quiz-desktop-result");

  // Clicking CitationPill inside result opens ArticleModal ON TOP; Esc closes ArticleModal first.
  const citationChip = modal.getByRole("button", { name: /^Điều 117 BLTTHS$/ }).first();
  check("note-quiz result: clickable CitationPill present", (await citationChip.count()) === 1);
  await citationChip.click();
  const articleModal = page.getByTestId("article-modal");
  check("note-quiz result: CitationPill opens ArticleModal on top of quiz modal",
    (await shows(articleModal)) && (await modal.isVisible()));
  await page.keyboard.press("Escape");
  check("note-quiz result: Esc closes ArticleModal only, keeps quiz modal open and returns focus to chip",
    (await articleModal.waitFor({ state: "detached", timeout: 5000 }).then(() => true, () => false))
    && (await modal.isVisible())
    && (await page.evaluate(() => document.activeElement?.textContent?.includes("Điều 117 BLTTHS") === true)));

  // Retry button re-fetches GET /api/notes/{note_id}/quizzes/{quiz_id} and resets to unanswered questions.
  const getsBeforeRetry = log("GET", /\/quizzes\/[^/]+$/).length;
  await modal.getByRole("button", { name: "Làm lại" }).click();
  check("note-quiz modal: 'Làm lại' re-fetches quiz and resets answers",
    (await waitUntil(() => log("GET", /\/quizzes\/[^/]+$/).length === getsBeforeRetry + 1))
    && (await shows(modal.getByTestId("quiz-submit-button")))
    && (await modal.getByTestId("quiz-submit-button").isDisabled()));

  // Esc closes NoteQuizModal and returns focus to opener ("Tạo trắc nghiệm").
  await page.keyboard.press("Escape");
  check("note-quiz modal: Esc closes quiz modal and returns focus to opener",
    (await modal.waitFor({ state: "detached", timeout: 5000 }).then(() => true, () => false))
    && (await page.evaluate(() => document.activeElement?.getAttribute("data-testid") === "note-quiz-create")));

  // List on /notes shows updated score 2/3 and button "Làm lại".
  const firstQuizItem = page.getByTestId("note-quiz-item").first();
  check("note-quiz /notes: list updated with score 2/3 and 'Làm lại'",
    (await firstQuizItem.innerText()).includes("2/3")
    && (await firstQuizItem.getByTestId("note-quiz-start").innerText()) === "Làm lại");

  await shot(page, "note-quiz-desktop-notes");

  // Error states: 429 daily limit, 502 generation failed, 503 unavailable, 422 note_no_articles.
  world.notes.quizCreateError = { status: 429, code: "note_quiz_daily_limit" };
  await createBtn.click();
  check("note-quiz /notes: 429 note_quiz_daily_limit shows daily limit message",
    await waitUntil(async () => (await page.getByTestId("note-quiz-error").innerText().catch(() => "")).includes("hạn mức")));

  world.notes.quizCreateError = { status: 502, code: "note_quiz_generation_failed" };
  await createBtn.click();
  check("note-quiz /notes: 502 note_quiz_generation_failed shows retry guidance",
    await waitUntil(async () => (await page.getByTestId("note-quiz-error").innerText().catch(() => "")).includes("đạt chuẩn")));

  world.notes.quizCreateError = { status: 503, code: "note_quiz_unavailable" };
  await createBtn.click();
  check("note-quiz /notes: 503 note_quiz_unavailable shows unavailable message",
    await waitUntil(async () => (await page.getByTestId("note-quiz-error").innerText().catch(() => "")).includes("chưa sẵn sàng")));

  // Delete quiz (cancel first, then accept).
  page.once("dialog", (dialog) => dialog.dismiss());
  await firstQuizItem.getByTestId("note-quiz-delete").click();
  // Kept: observation window ensuring DELETE is NOT sent after cancelling confirm.
  await page.waitForTimeout(300);
  check("note-quiz /notes: cancelling delete confirm sends nothing",
    log("DELETE", /\/quizzes\/[^/]+$/).length === 0 && (await page.getByTestId("note-quiz-item").count()) === 1);
  page.once("dialog", (dialog) => dialog.accept());
  await firstQuizItem.getByTestId("note-quiz-delete").click();
  check("note-quiz /notes: accepting delete removes quiz via DELETE",
    (await waitUntil(() => log("DELETE", /\/quizzes\/[^/]+$/).length === 1))
    && (await shows(page.getByTestId("note-quiz-empty"))));

  // Pick note 2 ("Chứng cứ" — cites no articles) -> 422 note_no_articles.
  await page.locator(`[data-testid="note-list-item"][data-note-id="${idOf(2)}"]`).click();
  await page.getByTestId("note-content").waitFor({ timeout: 10000 });
  await settled(page);
  await page.getByTestId("note-quiz-create").click();
  check("note-quiz /notes: 422 note_no_articles prompts citing at least 1 Điều",
    await waitUntil(async () => (await page.getByTestId("note-quiz-error").innerText().catch(() => "")).includes("ít nhất 1 Điều luật")));

  await context.close();

  // ================================================================== 2. /quiz with note_quiz: true (empty + populated)
  resetWorld();
  world.notes = baseNotes("v2", { seed: true, noteQuiz: true });
  ({ context, page } = await open());

  await page.goto(`${BASE}/quiz`);
  await page.getByTestId("quiz-note-section").waitFor({ timeout: 20000 });
  await settled(page);

  check("note-quiz /quiz: EmptyBank stays visible alongside 'Ôn tập từ Vở ghi' empty state",
    (await page.getByText("Ngân hàng đề đang được cập nhật").isVisible())
    && (await page.getByRole("heading", { name: "Ôn tập từ Vở ghi" }).isVisible())
    && (await page.getByTestId("quiz-note-section").innerText()).includes(AI_LABEL)
    && (await shows(page.getByTestId("quiz-note-empty")))
    && (await page.getByTestId("quiz-note-empty").getByRole("link", { name: /Vở ghi/ }).getAttribute("href")) === "/notes");
  await context.close();

  // Populated /quiz: seed two note quizzes, take one, verify score updates, delete the other.
  resetWorld();
  world.notes = baseNotes("v2", { seed: true, noteQuiz: true });
  const seededQ1 = makeFakeNoteQuiz(world.notes.items[0], { createdAt: "2026-12-22T10:20:00+00:00" });
  const seededQ2 = makeFakeNoteQuiz(world.notes.items[1], { createdAt: "2026-12-21T09:10:00+00:00" });
  seededQ2.last_score = 3;
  seededQ2.last_total = 3;
  seededQ2.last_submitted_at = "2026-12-21T09:15:00+00:00";
  world.notes.quizzes = [seededQ1, seededQ2];

  ({ context, page } = await open());
  await page.goto(`${BASE}/quiz`);
  await page.getByTestId("quiz-note-list").waitFor({ timeout: 20000 });
  await settled(page);

  check("note-quiz /quiz: renders note quiz cards with title, count, score/status, actions",
    (await page.getByTestId("quiz-note-item").count()) === 2
    && (await page.getByTestId("quiz-note-item").first().innerText()).includes("Biện pháp ngăn chặn")
    && (await page.getByTestId("quiz-note-item").first().innerText()).includes("Chưa làm")
    && (await page.getByTestId("quiz-note-item").nth(1).innerText()).includes("Ghi chú không tiêu đề")
    && (await page.getByTestId("quiz-note-item").nth(1).innerText()).includes("3/3"));

  await shot(page, "note-quiz-desktop-quiz");

  const startBtn = page.getByTestId("quiz-note-item").first().getByTestId("quiz-note-start");
  await startBtn.click();
  const quizModal = page.getByTestId("note-quiz-modal");
  await quizModal.waitFor({ timeout: 10000 });
  await settled(page);
  const qCards = quizModal.getByTestId("quiz-question-card");
  await qCards.nth(0).getByText("Phương án A đúng").click();
  await qCards.nth(1).getByText("Nhận định 2 đúng").click();
  await qCards.nth(2).getByText("Mốc 3 đúng").click();
  await quizModal.getByTestId("quiz-submit-button").click();
  check("note-quiz /quiz: submit grades 3/3 via POST .../submit",
    (await shows(quizModal.getByTestId("quiz-result-summary")))
    && (await quizModal.getByTestId("quiz-result-score").innerText()) === "3/3"
    && log("POST", /\/submit$/).length === 1);
  await page.keyboard.press("Escape");
  await quizModal.waitFor({ state: "detached", timeout: 5000 });
  check("note-quiz /quiz: closing modal returns focus to card button and updates score to 3/3",
    (await page.evaluate(() => document.activeElement?.getAttribute("data-testid") === "quiz-note-start"))
    && (await page.getByTestId("quiz-note-item").first().innerText()).includes("3/3")
    && (await page.getByTestId("quiz-note-item").first().getByTestId("quiz-note-start").innerText()) === "Làm lại");

  // Delete second quiz from /quiz.
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("quiz-note-item").nth(1).getByTestId("quiz-note-delete").click();
  check("note-quiz /quiz: deleting a quiz removes it from list",
    await waitUntil(async () => (await page.getByTestId("quiz-note-item").count()) === 1));
  await context.close();

  // ================================================================== 3. Static quiz set regression (/quiz/1)
  resetWorld();
  world.notes = baseNotes("v2", { seed: false, noteQuiz: false });
  world.quizSets = [{ quiz_set_id: 1, total_questions: 1, status: { kind: "untouched", correct_count: 0 } }];
  ({ context, page } = await open());
  await page.goto(`${BASE}/quiz`);
  await page.getByText("Bộ đề 01").waitFor({ timeout: 20000 });
  await settled(page);
  await page.getByRole("link", { name: /Bộ đề 01/ }).click();
  await page.waitForURL("**/quiz/1", { timeout: 10000 });
  await page.getByTestId("quiz-question-card").waitFor({ timeout: 10000 });
  await page.getByText("Đáp án A").click();
  await page.getByTestId("quiz-submit-button").click();
  check("note-quiz regression: static /quiz/1 still submits and renders 1/1 result",
    (await shows(page.getByTestId("quiz-result-summary")))
    && (await page.getByTestId("quiz-result-score").innerText()) === "1/1"
    && world.requests.some((r) => r.method === "POST" && r.path === "/api/quiz/submit"));
  await context.close();

  // ================================================================== 4. Per-user feature cache across account switch
  resetWorld();
  world.notes = baseNotes("v2", { seed: true, noteQuiz: true, noteQuizAllowedEmails: ["allowed@e2e.test"] });
  ({ context, page } = await open({ signedInAs: "allowed@e2e.test" }));
  await page.goto(`${BASE}/quiz`);
  await page.getByTestId("quiz-note-section").waitFor({ timeout: 20000 });
  await settled(page);
  check("note-quiz cache: allowed user sees 'Ôn tập từ Vở ghi'", await page.getByTestId("quiz-note-section").isVisible());
  await signOut(page);
  await signIn(page, "other@e2e.test");
  const quizReqsBeforeOther = quizRequests().length;
  await page.goto(`${BASE}/quiz`);
  await page.getByText("Ngân hàng đề đang được cập nhật").waitFor({ timeout: 20000 });
  await settled(page);
  check("note-quiz cache: after switching to non-allowed user, section hidden and zero /quizzes requests fired",
    (await page.getByTestId("quiz-note-section").count()) === 0
    && quizRequests().length === quizReqsBeforeOther);
  await context.close();

  // ================================================================== 5. Backward compatibility: false / omit / legacy
  for (const [label, opts] of [
    ["flag-false", { mode: "v2", noteQuiz: false }],
    ["flag-missing", { mode: "v2", noteQuiz: "omit" }],
    ["legacy-backend", { mode: "legacy", noteQuiz: false }]
  ]) {
    resetWorld();
    world.notes = baseNotes(opts.mode, { seed: true, noteQuiz: opts.noteQuiz });
    ({ context, page } = await open());

    await page.goto(`${BASE}/notes?id=${idOf(0)}`);
    await page.getByTestId("note-content").waitFor({ timeout: 20000 });
    await settled(page);
    check(`note-quiz compat (${label}): hidden on /notes, zero /quizzes calls`,
      (await page.getByTestId("note-quiz-section").count()) === 0
      && (await page.getByTestId("note-quiz-create").count()) === 0
      && quizRequests().length === 0);

    await page.goto(`${BASE}/quiz`);
    await page.getByText("Ngân hàng đề đang được cập nhật").waitFor({ timeout: 20000 });
    await settled(page);
    check(`note-quiz compat (${label}): EmptyBank shown, hidden on /quiz, zero /quizzes calls`,
      (await page.getByTestId("quiz-note-section").count()) === 0
      && quizRequests().length === 0);

    await context.close();
  }

  // ================================================================== 6. Mobile 390x844 layout & screenshots
  resetWorld();
  world.notes = baseNotes("v2", { seed: true, noteQuiz: true });
  const mobileQuiz = makeFakeNoteQuiz(world.notes.items[0], { createdAt: "2026-12-22T10:20:00+00:00" });
  world.notes.quizzes = [mobileQuiz];
  ({ context, page } = await open({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true }));

  await page.goto(`${BASE}/notes?id=${idOf(0)}`);
  await page.getByTestId("note-quiz-section").waitFor({ timeout: 20000 });
  await settled(page);
  const mobileNotesLayout = await page.evaluate(() => ({
    pageScroll: document.documentElement.scrollHeight - window.innerHeight
  }));
  check(`note-quiz 390 /notes: no horizontal scroll, no extra page scroll (${mobileNotesLayout.pageScroll}px)`,
    (await noPageOverflow(page)) && mobileNotesLayout.pageScroll <= 0);
  await shot(page, "note-quiz-390-notes");

  // Open modal on 390px, check taking + result screens.
  await page.getByTestId("note-quiz-start").first().tap();
  const mModal = page.getByTestId("note-quiz-modal");
  await mModal.waitFor({ timeout: 10000 });
  await settled(page);
  check("note-quiz 390 modal taking: no horizontal scroll", await noPageOverflow(page));
  await shot(page, "note-quiz-390-taking");

  const mCards = mModal.getByTestId("quiz-question-card");
  await mCards.nth(0).getByText("Phương án A đúng").tap();
  await mCards.nth(1).getByText("Nhận định 1 sai").tap();
  await mCards.nth(2).getByText("Mốc 3 đúng").tap();
  await mModal.getByTestId("quiz-submit-button").tap();
  await mModal.getByTestId("quiz-result-summary").waitFor({ timeout: 10000 });
  await settled(page);
  check("note-quiz 390 modal result: no horizontal scroll", await noPageOverflow(page));
  await shot(page, "note-quiz-390-result");
  await mModal.getByRole("button", { name: "Đóng" }).first().tap();
  await mModal.waitFor({ state: "detached", timeout: 5000 });

  // Mobile /quiz screen.
  await page.goto(`${BASE}/quiz`);
  await page.getByTestId("quiz-note-list").waitFor({ timeout: 20000 });
  await settled(page);
  const mobileQuizLayout = await page.evaluate(() => ({
    pageScroll: document.documentElement.scrollHeight - window.innerHeight
  }));
  check(`note-quiz 390 /quiz: no horizontal scroll, no extra page scroll (${mobileQuizLayout.pageScroll}px)`,
    (await noPageOverflow(page)) && mobileQuizLayout.pageScroll <= 0);
  await shot(page, "note-quiz-390-quiz");
  await context.close();
}
