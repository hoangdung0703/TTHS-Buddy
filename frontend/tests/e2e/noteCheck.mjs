// B7 Note Contradiction Check e2e checks (docs/vo-ghi/API-CONTRACT.md 11). Called from suite.mjs.
// Covers:
//   1. features.note_check: true (full lifecycle: none -> POST fresh w/ flags -> CitationPill/ArticleModal
//      z-index & Esc -> "Hỏi AI đối chiếu" opens NotesAskPanel with note_excerpt -> revisit shows cached
//      fresh via GET /check -> edit hides old flags + switches to stale + locks button until 2s autosave
//      completes + autosave NEVER calls POST /check -> re-check returns 0 flags clean state -> errors
//      422 note_no_articles, 422 note_too_long, 429, 503 note_check_unavailable)
//   2. Backward compatibility: features.note_check: false, missing field (pre-B7), legacy backend
//      (hidden cleanly, 0 /check requests)
//   3. Mobile 390x844 layout & screenshots (flagged, ask panel, stale, clean)
import { BASE, check, noPageOverflow, resetWorld, settled, world } from "./lib.mjs";
import { baseNotes, NOTE_MARK } from "./notesBackend.mjs";

export async function runNoteCheckChecks({ open, shot, waitUntil }) {
  const log = (method, pattern) => world.notes.log.filter((entry) => entry.method === method && pattern.test(entry.path));
  const checkRequests = () => world.notes.log.filter((entry) => /\/check$/.test(entry.path));
  const shows = (locator, timeout = 5000) => locator.first().waitFor({ timeout }).then(() => true, () => false);
  const idOf = (index) => world.notes.items[index].id;

  // ================================================================== 1. Full lifecycle on 1440x900
  resetWorld();
  world.notes = baseNotes("v2", { seed: true, noteQuiz: true, noteCheck: true });
  // Give note 0 a contradiction excerpt ("05 ngày") so the fake B7 backend emits a high-confidence flag.
  world.notes.items[0].content = `${NOTE_MARK} 1. Tạm giữ theo Điều 117 BLTTHS, thời hạn tạm giữ ban đầu không quá 05 ngày theo Điều 118 BLTTHS.`;
  // Add a >6,000-char note for testing 422 note_too_long.
  world.notes.items.push({
    id: "6f1c0000-0000-4000-8000-000000009999",
    title: "Ghi chú quá dài B7",
    tag: null,
    chapter: "VII",
    content: `${NOTE_MARK} ${"Tạm giữ theo Điều 117 và Điều 118 BLTTHS. ".repeat(170)}`,
    cited_articles: world.notes.items[0].cited_articles,
    created_at: "2026-12-04T08:10:00+00:00",
    updated_at: "2026-12-04T08:10:00+00:00",
    is_pinned: false,
    pinned_at: null
  });

  let { context, page } = await open();
  await page.goto(`${BASE}/notes?id=${idOf(0)}`);
  await page.getByTestId("note-content").waitFor({ timeout: 20000 });
  await settled(page);

  // Single /api/notes/config call (no duplicate fetch for note_quiz + note_check).
  const configCalls = log("GET", /^\/api\/notes\/config$/).length;
  check("note-check /notes: single /api/notes/config call (no duplicate for note_quiz + note_check)", configCalls === 1);

  // Opening note calls GET /check (0 POST) and renders "none" state.
  check("note-check /notes: opens with GET /check -> status 'none' and 0 POST /check",
    (await shows(page.getByTestId("note-check-section")))
    && (await shows(page.getByTestId("note-check-none")))
    && log("GET", /\/check$/).length === 1
    && log("POST", /\/check$/).length === 0);

  // Creating a new unsaved note disables button with hint and fires no GET /check.
  const getsBeforeNew = log("GET", /\/check$/).length;
  await page.getByRole("button", { name: "Ghi chú mới" }).click();
  await page.getByTestId("note-form").waitFor({ timeout: 5000 });
  check("note-check /notes: new unsaved note locks button with hint and fires no GET /check",
    (await page.getByTestId("note-check-run").isDisabled())
    && (await page.getByTestId("note-check-unsaved-hint").innerText()).includes("Lưu ghi chú")
    && log("GET", /\/check$/).length === getsBeforeNew);
  await page.getByRole("button", { name: "Hủy" }).click();
  await page.locator(`[data-testid="note-list-item"][data-note-id="${idOf(0)}"]`).click();
  await page.getByTestId("note-content").waitFor({ timeout: 10000 });
  await settled(page);

  // Click "Kiểm tra với luật" with delay -> button locks, running status shown, then 1 soft flag card appears.
  world.notes.checkDelay = 400;
  const runBtn = page.getByTestId("note-check-run");
  await runBtn.click();
  check("note-check /notes: running locks button and shows status",
    (await runBtn.isDisabled()) && (await shows(page.getByTestId("note-check-running"))));
  world.notes.checkDelay = 0;

  check("note-check /notes: POST /check returns fresh flag with soft tone",
    (await shows(page.getByTestId("note-check-flag"), 8000))
    && log("POST", /\/check$/).length === 1
    && (await page.getByTestId("note-check-flag-heading").first().innerText()).trim() === "Nên đối chiếu Điều 118 BLTTHS"
    && (await page.getByTestId("note-check-excerpt").first().innerText()).includes("không quá 05 ngày")
    && (await page.getByTestId("note-check-reason").first().innerText()).includes("Điều 118 BLTTHS")
    && !/bạn viết sai/i.test(await page.getByTestId("note-check-section").innerText()));

  await shot(page, "note-check-desktop-flagged");

  // Clicking CitationPill on flag card opens ArticleModal (portalled to body, z-index 60); Esc closes & restores focus.
  const flagPill = page.getByTestId("note-check-flag").first().getByRole("button", { name: /^Điều 118 BLTTHS$/ });
  check("note-check flag: clickable CitationPill present", (await flagPill.count()) === 1);
  await flagPill.click();
  const articleModal = page.getByTestId("article-modal");
  check("note-check flag: CitationPill opens ArticleModal portalled to body at z-index 60",
    (await shows(articleModal))
    && (await page.evaluate(() => {
      const overlay = document.querySelector('[data-testid="article-modal-overlay"]');
      return overlay?.parentElement === document.body && getComputedStyle(overlay).zIndex === "60";
    })));
  await page.keyboard.press("Escape");
  check("note-check flag: Esc closes ArticleModal and returns focus to pill",
    (await articleModal.waitFor({ state: "detached", timeout: 5000 }).then(() => true, () => false))
    && (await page.evaluate(() => document.activeElement?.textContent?.includes("Điều 118 BLTTHS") === true)));

  // Click "Hỏi AI đối chiếu" -> opens NotesAskPanel with scope="selection", passage=note_excerpt, suggested question.
  await page.getByTestId("note-check-ask").first().click();
  await page.getByTestId("notes-ask-passage").waitFor({ timeout: 5000 });
  const askPassageVal = await page.getByTestId("notes-ask-passage").inputValue();
  const askQuestionVal = await page.getByTestId("notes-ask-question").inputValue();
  check("note-check flag: 'Hỏi AI đối chiếu' opens NotesAskPanel with exact note_excerpt & suggested question",
    (await page.getByTestId("notes-ask-panel").getAttribute("data-expanded")) === "true"
    && askPassageVal === "thời hạn tạm giữ ban đầu không quá 05 ngày"
    && askQuestionVal.includes("Điều 118 BLTTHS"));
  await shot(page, "note-check-desktop-ask");

  // Re-opening note 0 loads cached fresh flag via GET /check (no new POST /check).
  const postsBeforeRevisit = log("POST", /\/check$/).length;
  await page.locator(`[data-testid="note-list-item"][data-note-id="${idOf(1)}"]`).click();
  await page.getByTestId("note-content").waitFor({ timeout: 10000 });
  await settled(page);
  await page.locator(`[data-testid="note-list-item"][data-note-id="${idOf(0)}"]`).click();
  await page.getByTestId("note-check-flag").waitFor({ timeout: 10000 });
  await settled(page);
  check("note-check revisit: cached fresh flag shown from GET /check without new POST",
    (await page.getByTestId("note-check-flag").count()) === 1
    && log("POST", /\/check$/).length === postsBeforeRevisit);

  // Edit note 0 -> old flags hide immediately, switches to stale, button locks until 2s autosave finishes,
  // and autosave NEVER calls POST /check.
  const postsBeforeEdit = log("POST", /\/check$/).length;
  await page.getByRole("button", { name: "Sửa ghi chú" }).click();
  await page.getByTestId("note-form").waitFor({ timeout: 5000 });
  const updatedContent = `${NOTE_MARK} 1. Tạm giữ theo Điều 117 BLTTHS, thời hạn tạm giữ ban đầu không quá 03 ngày theo Điều 118 BLTTHS.`;
  await page.getByTestId("note-form-content").fill(updatedContent);

  check("note-check edit: typing immediately hides old flags, switches to stale, and locks button",
    (await page.getByTestId("note-check-flag").count()) === 0
    && (await shows(page.getByTestId("note-check-stale")))
    && (await runBtn.isDisabled())
    && (await shows(page.getByTestId("note-check-unsaved-hint"))));
  await shot(page, "note-check-desktop-stale");

  // Wait for 2s autosave PUT to finish.
  await waitUntil(() => log("PUT", new RegExp(`/api/notes/${idOf(0)}$`)).length >= 1, 6000);
  await waitUntil(async () => await runBtn.isEnabled(), 5000);
  // Kept: short observation window after autosave completes to prove autosave NEVER triggers POST /check.
  await page.waitForTimeout(400);
  check("note-check autosave: button re-enables after autosave, status stays stale, 0 POST /check fired",
    (await runBtn.isEnabled())
    && (await page.getByTestId("note-check-stale").isVisible())
    && (await page.getByTestId("note-check-flag").count()) === 0
    && log("POST", /\/check$/).length === postsBeforeEdit);

  // Re-check updated note -> returns 0 flags (clean state).
  await runBtn.click();
  check("note-check clean: re-check after fixing content returns 0 flags and shows soft clean state",
    (await shows(page.getByTestId("note-check-clean"), 8000))
    && (await page.getByTestId("note-check-clean").innerText()).includes("Chưa phát hiện điểm mâu thuẫn rõ ràng")
    && (await page.getByTestId("note-check-clean").innerText()).includes("Kiểm tra lúc")
    && log("POST", /\/check$/).length === postsBeforeEdit + 1);
  await shot(page, "note-check-desktop-clean");

  // Exit edit mode before testing error states.
  await page.getByRole("button", { name: "Hủy" }).click();
  await page.getByTestId("note-content").waitFor({ timeout: 5000 });

  // Error states: 429 daily limit, 503 unavailable.
  world.notes.checkError = { status: 429, code: "note_check_daily_limit" };
  await runBtn.click();
  check("note-check error: 429 note_check_daily_limit shows daily limit message",
    await waitUntil(async () => (await page.getByTestId("note-check-error").innerText().catch(() => "")).includes("hạn mức")));

  world.notes.checkError = { status: 503, code: "note_check_unavailable" };
  await runBtn.click();
  check("note-check error: 503 note_check_unavailable shows unavailable message",
    await waitUntil(async () => (await page.getByTestId("note-check-error").innerText().catch(() => "")).includes("chưa sẵn sàng")));

  // 422 note_no_articles on note 2 ("Chứng cứ" — no articles cited).
  await page.locator(`[data-testid="note-list-item"][data-note-id="${idOf(2)}"]`).click();
  await page.getByTestId("note-content").waitFor({ timeout: 10000 });
  await settled(page);
  await page.getByTestId("note-check-run").click();
  check("note-check error: 422 note_no_articles prompts citing at least 1 Điều",
    await waitUntil(async () => (await page.getByTestId("note-check-error").innerText().catch(() => "")).includes("ít nhất 1 Điều luật")));

  // 422 note_too_long on >6,000-char note.
  const tooLongId = "6f1c0000-0000-4000-8000-000000009999";
  await page.locator(`[data-testid="note-list-item"][data-note-id="${tooLongId}"]`).click();
  await page.getByTestId("note-content").waitFor({ timeout: 10000 });
  await settled(page);
  await page.getByTestId("note-check-run").click();
  check("note-check error: 422 note_too_long shows 6.000 char guidance",
    await waitUntil(async () => (await page.getByTestId("note-check-error").innerText().catch(() => "")).includes("6.000 ký tự")));

  await context.close();

  // ================================================================== 2. Backward compatibility: false / omit / legacy
  for (const [label, opts] of [
    ["flag-false", { mode: "v2", noteCheck: false }],
    ["flag-missing", { mode: "v2", noteCheck: "omit" }],
    ["legacy-backend", { mode: "legacy", noteCheck: false }]
  ]) {
    resetWorld();
    world.notes = baseNotes(opts.mode, { seed: true, noteCheck: opts.noteCheck });
    ({ context, page } = await open());

    await page.goto(`${BASE}/notes?id=${idOf(0)}`);
    await page.getByTestId("note-content").waitFor({ timeout: 20000 });
    await settled(page);
    // Kept: observation window ensuring no delayed /check request fires when feature is off.
    await page.waitForTimeout(300);
    check(`note-check compat (${label}): UI completely hidden, zero /check requests`,
      (await page.getByTestId("note-check-section").count()) === 0
      && (await page.getByTestId("note-check-run").count()) === 0
      && checkRequests().length === 0);
    await context.close();
  }

  // ================================================================== 3. Mobile 390x844 layout & screenshots
  resetWorld();
  world.notes = baseNotes("v2", { seed: true, noteCheck: true });
  world.notes.items[0].content = `${NOTE_MARK} 1. Tạm giữ theo Điều 117 BLTTHS, thời hạn tạm giữ ban đầu không quá 05 ngày theo Điều 118 BLTTHS.`;
  ({ context, page } = await open({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true }));

  await page.goto(`${BASE}/notes?id=${idOf(0)}`);
  await page.getByTestId("note-check-section").waitFor({ timeout: 20000 });
  await settled(page);

  // Trigger flagged state on 390px.
  await page.getByTestId("note-check-run").tap();
  await page.getByTestId("note-check-flag").waitFor({ timeout: 8000 });
  await settled(page);
  const mobileFlagLayout = await page.evaluate(() => ({
    pageScroll: document.documentElement.scrollHeight - window.innerHeight
  }));
  check(`note-check 390 flagged: no horizontal overflow, no extra page scroll (${mobileFlagLayout.pageScroll}px)`,
    (await noPageOverflow(page)) && mobileFlagLayout.pageScroll <= 0);
  await page.getByTestId("note-check-section").scrollIntoViewIfNeeded();
  await shot(page, "note-check-mobile-flagged");

  // Tap "Hỏi AI đối chiếu" on 390px -> panel expands with note_excerpt and no overflow.
  await page.getByTestId("note-check-ask").first().tap();
  await page.getByTestId("notes-ask-passage").waitFor({ timeout: 5000 });
  await settled(page);
  check("note-check 390 ask panel: expanded with note_excerpt and no horizontal overflow",
    (await page.getByTestId("notes-ask-passage").inputValue()) === "thời hạn tạm giữ ban đầu không quá 05 ngày"
    && (await noPageOverflow(page)));
  await shot(page, "note-check-mobile-ask");

  // Edit note on 390px -> stale state, autosave, then clean 0-flag state.
  await page.getByRole("button", { name: "Sửa ghi chú" }).tap();
  await page.getByTestId("note-form-content").waitFor({ timeout: 5000 });
  await page.getByTestId("note-form-content").fill(
    `${NOTE_MARK} 1. Tạm giữ theo Điều 117 BLTTHS, thời hạn tạm giữ ban đầu không quá 03 ngày theo Điều 118 BLTTHS.`
  );
  await page.getByTestId("note-check-stale").waitFor({ timeout: 5000 });
  check("note-check 390 stale: no horizontal overflow", await noPageOverflow(page));
  await page.getByTestId("note-check-section").scrollIntoViewIfNeeded();
  await shot(page, "note-check-mobile-stale");

  await waitUntil(() => log("PUT", new RegExp(`/api/notes/${idOf(0)}$`)).length >= 1, 6000);
  await waitUntil(async () => await page.getByTestId("note-check-run").isEnabled(), 5000);
  await page.getByTestId("note-check-run").tap();
  await page.getByTestId("note-check-clean").waitFor({ timeout: 8000 });
  await settled(page);
  check("note-check 390 clean: no horizontal overflow", await noPageOverflow(page));
  await page.getByTestId("note-check-section").scrollIntoViewIfNeeded();
  await shot(page, "note-check-mobile-clean");

  await context.close();
}
