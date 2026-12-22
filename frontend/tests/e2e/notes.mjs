// Vở ghi v2 checks (docs/vo-ghi/API-CONTRACT.md, frontend F1-F6). Called from suite.mjs with its
// helpers. The backend is notesBackend.mjs in three modes: v2, v2 before migration 0015, pre-v2.
import { BASE, check, noPageOverflow, resetWorld, settled, world } from "./lib.mjs";
import { baseNotes, NOTE_MARK } from "./notesBackend.mjs";

const VII_LABEL = "Chương VII · Biện pháp ngăn chặn, biện pháp cưỡng chế (Điều 109–130)";
const NOTE_TOO_LONG = "Ghi chú dài quá 3.000 ký tự. Hãy bôi đen phần muốn kiểm tra.";

export async function runNotesChecks({ open, shot, waitUntil, consoleMessages }) {
  const log = (method, pattern) => world.notes.log.filter((entry) => entry.method === method && pattern.test(entry.path));
  const listGets = () => log("GET", /^\/api\/notes$/);
  const items = (page) => page.getByTestId("note-list-item");
  const listTitles = (page) => page.getByTestId("note-list-title").allInnerTexts();
  const shows = (locator, timeout = 5000) => locator.first().waitFor({ timeout }).then(() => true, () => false);
  const idOf = (index) => world.notes.items[index].id;
  const urlId = (page) => new URL(page.url()).searchParams.get("id");
  // Selects the first `length` characters of the note text, as a student dragging over it would.
  const selectInNote = (page, length = 40) => page.evaluate((count) => {
    const node = document.querySelector('[data-testid="note-content"]').firstChild;
    const range = document.createRange();
    range.setStart(node, 0);
    range.setEnd(node, Math.min(count, node.textContent.length));
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }, length);
  async function openNotes(page, query = "") {
    await page.goto(`${BASE}/notes${query}`);
    // Attached, not visible: on a phone the list is hidden while a note is open.
    await page.getByTestId("notes-list-pane").waitFor({ state: "attached", timeout: 20000 });
    await waitUntil(() => listGets().length >= 1, 10000);
    await settled(page);
  }
  async function pick(page, index) {
    await page.locator(`[data-testid="note-list-item"][data-note-id="${idOf(index)}"]`).click();
    await page.waitForURL((url) => url.searchParams.get("id") === idOf(index), { timeout: 10000 });
    await settled(page);
  }

  // ================================================================== v2 (migration applied), 1440x900
  resetWorld();
  world.notes = baseNotes("v2", { seed: true });
  let { context, page } = await open();
  await openNotes(page);

  // F1: automatic title for the note without one.
  check("notes list: one row per note, newest first", (await items(page).count()) === 4);
  const titles = await listTitles(page);
  const untitled = world.notes.items[1];
  const autoText = titles[1];
  check(`notes F1: untitled note shows its first words, cut between words, ≤ 60 chars + … ("${autoText.length}")`,
    autoText.endsWith("…") && autoText.length <= 61 && untitled.content.startsWith(autoText.slice(0, -1)) && untitled.content[autoText.length - 1] === " ");
  const colors = await page.evaluate(() => [...document.querySelectorAll('[data-testid="note-list-title"]')].map((el) => [el.dataset.auto, getComputedStyle(el).color]));
  check("notes F1: automatic title marked and lighter than a real title",
    colors[1][0] === "true" && colors[0][0] === "false" && colors[1][1] !== colors[0][1]);

  // F2 list rows: chương label, date, number of Điều.
  const firstRow = items(page).first();
  check("notes F2: row shows chương and Điều count", (await firstRow.getByTestId("note-list-chapter").innerText()) === "Ch. VII"
    && (await firstRow.getByTestId("note-list-cited").innerText()).trim() === "2 Điều" && /04\/12\/2026/.test(await firstRow.innerText()));
  check("notes F2: a note citing nothing has no Điều count", (await items(page).nth(2).getByTestId("note-list-cited").count()) === 0);
  check("notes F2: nothing selected yet, placeholder on the right", await shows(page.getByTestId("notes-pick")));

  // F6: no Chat history in the sidebar on Vở ghi, and it is not fetched.
  const sidebarText = await page.locator("aside").first().innerText();
  check("notes F6: sidebar has no Chat history block (Hội thoại mới, search, Lịch sử)",
    !sidebarText.includes("Hội thoại mới") && !sidebarText.includes("Lịch sử") && (await page.getByPlaceholder("Tìm hội thoại...").count()) === 0
    && sidebarText.includes("Vở ghi") && sidebarText.includes("Trợ lý AI"));
  check("notes F6: GET /api/chat/conversations not called on Vở ghi", !world.requests.some((r) => r.path === "/api/chat/conversations"));

  // F2: select -> URL ?id=, content and chips on the right.
  await pick(page, 1);
  check("notes F2: selecting a note puts its id in the URL", urlId(page) === idOf(1));
  check("notes F2: selected note shown on the right, automatic title marked",
    (await page.getByTestId("note-content").innerText()) === untitled.content && (await page.getByTestId("note-title").getAttribute("data-auto")) === "true");
  check("notes F2: the row is marked current", (await page.locator('[data-testid="note-list-item"][aria-current="page"]').getAttribute("data-note-id")) === idOf(1));
  check("notes F1: no note write when showing the automatic title", log("PUT", /./).length === 0 && log("POST", /^\/api\/notes$/).length === 0);

  // F4: chips from cited_articles open the shared ArticleModal.
  const chip = page.getByTestId("note-cited").getByRole("button", { name: "Điều 173 BLHS", exact: true });
  check("notes F4: chips 'Điều 119 BLTTHS' and 'Điều 173 BLHS' in the note",
    (await page.getByTestId("note-cited").getByRole("button", { name: "Điều 119 BLTTHS", exact: true }).count()) === 1 && (await chip.count()) === 1);
  await chip.click();
  const modal = page.getByTestId("article-modal");
  check("notes F4: chip opens ArticleModal with the full text of that Điều",
    (await shows(modal)) && (await waitUntil(() => world.requests.some((r) => r.path === "/api/legal/articles/173"))) && (await modal.innerText()).includes("Điều 173"));
  check("notes F4: modal is portalled to body", await page.evaluate(() => document.querySelector('[data-testid="article-modal-overlay"]').parentElement === document.body));
  await page.keyboard.press("Escape");
  check("notes F4: Esc closes it and focus goes back to the chip",
    (await modal.waitFor({ state: "detached", timeout: 5000 }).then(() => true, () => false))
    && (await page.evaluate(() => document.activeElement?.textContent?.includes("Điều 173 BLHS") === true)));

  // F2: reload keeps the selection.
  await page.reload();
  await page.getByTestId("note-content").waitFor({ timeout: 20000 });
  check("notes F2: reload with ?id= shows the same note", (await page.getByTestId("note-content").innerText()) === untitled.content);
  await settled(page);

  // F5: panel open on a wide screen, ask about a selection, with note_id.
  check("notes F5: AI panel open by default at 1440", (await page.getByTestId("notes-ask-panel").getAttribute("data-expanded")) === "true");
  check("notes F5: history section shown (available), empty", await shows(page.getByTestId("notes-history-empty")));
  await selectInNote(page, 40);
  const askButton = page.getByTestId("ask-about-selection");
  check("notes F5: selecting note text offers 'Hỏi AI về đoạn này'", await shows(askButton));
  await askButton.click();
  check("notes F5: the selection lands in the panel", (await page.getByTestId("notes-ask-passage").inputValue()) === untitled.content.slice(0, 40));
  await page.getByTestId("notes-ask-question").fill("Đoạn này đúng không?");
  await page.getByRole("button", { name: "Hỏi AI", exact: true }).click();
  check("notes F5: answer shown", await shows(page.getByTestId("notes-ask-turn")));
  await settled(page);
  const selectionAsk = log("POST", /\/ask$/).at(-1)?.body;
  check("notes F5: selection ask body = question + passage + note_id, no scope",
    selectionAsk?.note_id === idOf(1) && selectionAsk.passage === untitled.content.slice(0, 40) && selectionAsk.question === "Đoạn này đúng không?" && !("scope" in selectionAsk));
  check("notes F5: history re-read after done, one entry", (await page.getByTestId("notes-history-item").count()) === 1
    && log("GET", /\/ai-history$/).length >= 2);

  // F5: whole note.
  await page.getByTestId("notes-ask-whole-note").click();
  await waitUntil(() => log("POST", /\/ask$/).length === 2);
  await settled(page);
  const wholeAsk = log("POST", /\/ask$/).at(-1).body;
  check("notes F5: 'Đối chiếu cả ghi chú' sends scope note + note_id, no passage",
    wholeAsk.scope === "note" && wholeAsk.note_id === idOf(1) && !("passage" in wholeAsk) && wholeAsk.conversation_id === undefined);
  check("notes F5: whole-note turn shown as 'Cả ghi chú'",
    (await page.locator('[data-testid="notes-ask-turn"][data-scope="note"]').count()) === 1
    && (await page.locator('[data-testid="notes-ask-turn"][data-scope="note"]').innerText()).includes("Cả ghi chú"));
  check("notes F5: history now has two entries", (await page.getByTestId("notes-history-item").count()) === 2);
  check("notes F5: follow-up label is about the whole note", await shows(page.getByText("Hỏi tiếp về ghi chú này")));

  // F5: history, view and delete one entry (cancel first).
  const historyItem = page.getByTestId("notes-history-item").first();
  await historyItem.getByRole("button", { expanded: false }).click();
  check("notes F5: a history entry opens to the answer and its chips",
    (await shows(historyItem.getByTestId("notes-history-answer"))) && (await historyItem.getByRole("button", { name: /Điều 118/ }).count()) === 1);
  page.once("dialog", (dialog) => dialog.dismiss());
  await historyItem.getByRole("button", { name: "Xóa mục lịch sử" }).click();
  // Kept: observation window for a DELETE that must NOT be sent after the confirm is cancelled.
  await page.waitForTimeout(400);
  check("notes F5: cancelling the confirm sends nothing", log("DELETE", /ai-history/).length === 0 && (await page.getByTestId("notes-history-item").count()) === 2);
  page.once("dialog", (dialog) => dialog.accept());
  await historyItem.getByRole("button", { name: "Xóa mục lịch sử" }).click();
  check("notes F5: deleting sends DELETE …/ai-history/{item}, the entry goes",
    (await waitUntil(() => log("DELETE", /\/ai-history\/[^/]+$/).length === 1)) && (await waitUntil(async () => (await page.getByTestId("notes-history-item").count()) === 1))
    && world.notes.history[idOf(1)].length === 1);

  // F5: note_too_long, server side (the saved note is longer than the page's copy).
  world.notes.forceTooLong = true;
  await page.getByTestId("notes-ask-whole-note").click();
  check("notes F5: 422 note_too_long asks to select a part", await waitUntil(async () => (await page.getByTestId("notes-ask-error").innerText().catch(() => "")).includes(NOTE_TOO_LONG)));
  await settled(page);

  // F5: note_too_long, client side: the button is off and says why, nothing is sent.
  await pick(page, 3);
  const asksBefore = log("POST", /\/ask$/).length;
  check("notes F5: note over 3000 chars: whole-note button disabled with the hint",
    (await page.getByTestId("notes-ask-whole-note").isDisabled()) && (await page.getByTestId("notes-ask-note-too-long").innerText()) === NOTE_TOO_LONG);
  check("notes F5: no ask sent for the long note", log("POST", /\/ask$/).length === asksBefore);
  check("notes F5: panel reset for the other note (no earlier turns)", (await page.getByTestId("notes-ask-turn").count()) === 0);

  // F3: editor, chương suggestion as a one-tap hint; the automatic title is not saved.
  await pick(page, 1);
  await page.getByRole("button", { name: "Sửa ghi chú" }).click();
  await page.getByTestId("note-form").waitFor({ timeout: 5000 });
  const suggestion = page.getByTestId("note-chapter-suggestion");
  check(`notes F3: suggested chương shown as a hint ("${VII_LABEL}")`, (await shows(suggestion)) && (await suggestion.innerText()).includes(VII_LABEL));
  check("notes F3: suggestion is not applied by itself", (await page.getByLabel("Chương BLTTHS").inputValue()) === "");
  await suggestion.click();
  check("notes F5: whole-note check off while editing has unsaved changes", await page.getByTestId("notes-ask-whole-note").isDisabled());
  check("notes F3: one tap applies it, hint goes", (await page.getByLabel("Chương BLTTHS").inputValue()) === "VII" && (await suggestion.count()) === 0);
  await page.getByRole("button", { name: "Lưu thay đổi" }).click();
  await waitUntil(() => log("PUT", /^\/api\/notes\/[^/]+$/).length === 1);
  await settled(page);
  const put = log("PUT", /^\/api\/notes\/[^/]+$/)[0].body;
  check("notes F1/F3: PUT keeps title null (automatic title not written) and sends chapter VII",
    put.title === null && put.chapter === "VII" && put.content === untitled.content);
  check("notes F3: saved note shows its chương", (await page.getByTestId("note-chapter").innerText()) === VII_LABEL);

  // F3: search, accent-insensitive, debounced, sent as q.
  await page.getByTestId("notes-search").fill("tam giu");
  check("notes F3: search sends q once typing stops", await waitUntil(() => listGets().some((entry) => entry.query.q === "tam giu")));
  await settled(page);
  check("notes F3: 'tam giu' (no accents) finds the notes with 'Tạm giữ'",
    JSON.stringify(await page.locator('[data-testid="note-list-item"]').evaluateAll((els) => els.map((el) => el.dataset.noteId)).then((ids) => ids.sort()))
      === JSON.stringify([idOf(0), idOf(3)].sort()));
  check("notes F3: the open note stays open while the list is filtered", (await page.getByTestId("note-content").innerText()) === untitled.content);
  await page.getByTestId("notes-search").fill("khong co tu nay");
  check("notes F3: no match -> 'Không có ghi chú nào khớp.'", await shows(page.getByTestId("notes-no-match")));
  await page.getByTestId("notes-search").fill("");
  await waitUntil(() => listGets().at(-1).query.q === undefined);
  await settled(page);

  // F3: chương filter, labels with number and range.
  const filter = page.getByLabel("Lọc theo chương");
  const options = await filter.locator("option").allInnerTexts();
  check("notes F3: filter lists 'Tất cả', 'Chưa xếp chương' and each chương as 'Chương N · tên (Điều a–b)'",
    options[0] === "Tất cả chương" && options[1] === "Chưa xếp chương" && options.includes(VII_LABEL)
    && options.includes("Chương XVIII · Những quy định chung (Điều 236–242)") && options.includes("Chương XX · Những quy định chung (Điều 250–267)")
    && options.includes("Chương XXXV · Những quy định chung (Điều 491–496)"));
  await filter.selectOption("VII");
  await waitUntil(() => listGets().at(-1).query.chapter === "VII");
  await settled(page);
  check("notes F3: filter VII sends chapter=VII and shows only those notes",
    (await items(page).count()) === 3 && (await page.getByTestId("note-list-chapter").allInnerTexts()).every((text) => text === "Ch. VII"));
  await filter.selectOption("none");
  await waitUntil(() => listGets().at(-1).query.chapter === "none");
  await settled(page);
  check("notes F3: 'Chưa xếp chương' sends chapter=none", (await items(page).count()) === 1 && (await page.getByTestId("note-list-chapter").count()) === 0);
  await filter.selectOption("");
  await waitUntil(() => listGets().at(-1).query.chapter === undefined);
  await settled(page);

  // F3/F4: new note, the editor shows the Điều of the unsaved text (POST /analyze, debounced).
  await page.getByRole("button", { name: "Ghi chú mới" }).click();
  await page.getByTestId("note-form").waitFor({ timeout: 5000 });
  check("notes: 'Ghi chú mới' clears ?id=", await waitUntil(() => urlId(page) === null));
  await page.getByTestId("note-form-content").fill(`${NOTE_MARK} mới. Tạm giam theo Điều 119.`);
  check("notes F4: unsaved text analysed once typing stops", await waitUntil(() => log("POST", /\/analyze$/).length >= 1, 5000));
  check("notes F4: editor shows the chip of the Điều just typed",
    await shows(page.getByTestId("note-form-cited").getByRole("button", { name: "Điều 119 BLTTHS", exact: true })));
  check("notes F3: suggestion from the unsaved text", (await page.getByTestId("note-chapter-suggestion").innerText()).includes(VII_LABEL));
  await page.getByRole("button", { name: "Thêm ghi chú" }).click();
  await waitUntil(() => log("POST", /^\/api\/notes$/).length === 1);
  await settled(page);
  const created = world.notes.items.at(-1);
  check("notes: create posts title null and chapter null (none picked), opens the new note in the URL",
    log("POST", /^\/api\/notes$/)[0].body.title === null && log("POST", /^\/api\/notes$/)[0].body.chapter === null && urlId(page) === created.id);
  check("notes F1: new untitled note listed with an automatic title",
    (await page.locator(`[data-note-id="${created.id}"] [data-testid="note-list-title"]`).getAttribute("data-auto")) === "true");

  // Delete the open note.
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "Xóa ghi chú" }).click();
  check("notes: deleting the open note removes it and clears ?id=",
    (await waitUntil(() => urlId(page) === null)) && (await waitUntil(async () => (await page.locator(`[data-note-id="${created.id}"]`).count()) === 0)));
  await settled(page);
  check("notes: no 'not found' flash after deleting", (await page.getByTestId("note-missing").count()) === 0);

  // Unknown id.
  await openNotes(page, "?id=00000000-0000-4000-8000-00000000dead");
  check("notes: unknown ?id= says the note is not found", await shows(page.getByTestId("note-missing"), 10000));

  // F6 regression: Chat and dashboard keep the history block.
  await page.getByRole("link", { name: "Trợ lý AI" }).first().click();
  await page.waitForURL("**/chat");
  check("notes F6: on /chat the sidebar has 'Hội thoại mới' and loads conversations",
    (await shows(page.locator("aside").first().getByText("Hội thoại mới"))) && (await waitUntil(() => world.requests.some((r) => r.path === "/api/chat/conversations"))));
  await page.getByRole("link", { name: "Tổng quan" }).first().click();
  await page.waitForURL("**/dashboard");
  check("notes F6: on /dashboard the sidebar still has the search box", await shows(page.getByPlaceholder("Tìm hội thoại...")));
  await context.close();

  // ================================================================== v2 before migration 0015
  resetWorld();
  world.notes = baseNotes("nomigration", { seed: true });
  ({ context, page } = await open());
  await openNotes(page, `?id=${idOf(0)}`);
  await page.getByTestId("note-content").waitFor({ timeout: 10000 });
  await settled(page);
  check("notes no-migration: no chương labels, no Điều counts, no chips",
    (await page.getByTestId("note-list-chapter").count()) === 0 && (await page.getByTestId("note-list-cited").count()) === 0 && (await page.getByTestId("note-cited").count()) === 0);
  check("notes no-migration: no chương filter", (await page.getByLabel("Lọc theo chương").count()) === 0);
  check("notes no-migration: history hidden, no error", (await page.getByTestId("notes-history").count()) === 0 && (await page.getByTestId("notes-history-error").count()) === 0);
  check("notes no-migration: whole-note check still offered", await page.getByTestId("notes-ask-whole-note").isEnabled());
  await page.getByTestId("notes-ask-whole-note").click();
  check("notes no-migration: whole-note answer shown", await shows(page.getByTestId("notes-ask-turn")));
  await settled(page);
  check("notes no-migration: still no history after an answer", (await page.getByTestId("notes-history").count()) === 0 && (await page.getByTestId("notes-history-error").count()) === 0);
  await page.getByRole("button", { name: "Sửa ghi chú" }).click();
  await page.getByTestId("note-form").waitFor({ timeout: 5000 });
  check("notes no-migration: no chương picker in the editor", (await page.getByLabel("Chương BLTTHS").count()) === 0);
  await page.getByRole("button", { name: "Lưu thay đổi" }).click();
  await waitUntil(() => log("PUT", /./).length === 1);
  check("notes no-migration: PUT leaves chapter out", !("chapter" in log("PUT", /./)[0].body));
  await page.getByTestId("notes-search").fill("giu khan");
  await waitUntil(() => listGets().some((entry) => entry.query.q === "giu khan"));
  await settled(page);
  check("notes no-migration: search still works ('giu khan' -> 2 notes)", (await items(page).count()) === 2);
  await context.close();

  // ================================================================== backend older than v2
  resetWorld();
  world.notes = baseNotes("legacy", { seed: true });
  ({ context, page } = await open());
  await openNotes(page);
  check("notes legacy: list shows every note", (await items(page).count()) === 4);
  check("notes legacy: no chương filter, no counts", (await page.getByLabel("Lọc theo chương").count()) === 0 && (await page.getByTestId("note-list-cited").count()) === 0);
  await page.getByTestId("notes-search").fill("tam giu");
  await waitUntil(() => listGets().some((entry) => entry.query.q === "tam giu"));
  await settled(page);
  check("notes legacy: backend ignores q, the page filters without accents (2 notes)", (await items(page).count()) === 2);
  await page.getByTestId("notes-search").fill("");
  await settled(page);
  await pick(page, 1);
  check("notes legacy: no whole-note button, no history", (await page.getByTestId("notes-ask-whole-note").count()) === 0 && (await page.getByTestId("notes-history").count()) === 0
    && (await page.getByTestId("notes-history-error").count()) === 0 && log("GET", /ai-history/).length === 0);
  await page.reload();
  check("notes legacy: reload with ?id= finds the note in the list", await shows(page.getByTestId("note-content"), 20000));
  await settled(page);
  await selectInNote(page, 30);
  await page.getByTestId("ask-about-selection").click();
  await page.getByTestId("notes-ask-question").fill("Đúng không?");
  await page.getByRole("button", { name: "Hỏi AI", exact: true }).click();
  await shows(page.getByTestId("notes-ask-turn"));
  const legacyAsk = log("POST", /\/ask$/).at(-1)?.body;
  check("notes legacy: selection ask body is the v1 one (no note_id, no scope)",
    legacyAsk !== undefined && !("note_id" in legacyAsk) && !("scope" in legacyAsk) && typeof legacyAsk.passage === "string");
  await page.getByRole("button", { name: "Sửa ghi chú" }).click();
  await page.getByTestId("note-form-content").fill(`${NOTE_MARK} sửa. Điều 117.`);
  // Kept: observation window longer than the analyze debounce, for a request that must NOT be made.
  await page.waitForTimeout(1200);
  check("notes legacy: no /analyze call, no chương picker", log("POST", /\/analyze$/).length === 0 && (await page.getByLabel("Chương BLTTHS").count()) === 0);
  await context.close();

  // ================================================================== phone 390x844: two screens
  resetWorld();
  world.notes = baseNotes("v2", { seed: true });
  ({ context, page } = await open({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true }));
  await openNotes(page);
  const paneShown = (testId) => page.evaluate((id) => getComputedStyle(document.querySelector(`[data-testid="${id}"]`)).display !== "none", testId);
  check("notes 390: list screen only", (await paneShown("notes-list-pane")) && !(await paneShown("notes-detail-pane")));
  check("notes 390: list, no horizontal scroll", await noPageOverflow(page));
  await shot(page, "notes-390-list");
  await items(page).nth(1).tap();
  await page.waitForURL((url) => url.searchParams.get("id") === idOf(1), { timeout: 10000 });
  await page.getByTestId("note-content").waitFor({ timeout: 10000 });
  await settled(page);
  check("notes 390: note screen replaces the list, back button shown",
    !(await paneShown("notes-list-pane")) && (await paneShown("notes-detail-pane")) && (await page.getByTestId("notes-back").isVisible()));
  check("notes 390: AI panel folded by default", (await page.getByTestId("notes-ask-panel").getAttribute("data-expanded")) === "false"
    && !(await page.getByTestId("notes-ask-body").isVisible()));
  check("notes 390: note screen, no horizontal scroll", await noPageOverflow(page));
  await shot(page, "notes-390-detail");
  await page.getByTestId("notes-ask-toggle").tap();
  check("notes 390: panel opens on tap", (await page.getByTestId("notes-ask-panel").getAttribute("data-expanded")) === "true"
    && (await page.getByTestId("notes-ask-whole-note").isVisible()));
  await shot(page, "notes-390-ai-open");
  await page.getByTestId("notes-back").tap();
  check("notes 390: back returns to the list, ?id= gone",
    (await waitUntil(() => urlId(page) === null)) && (await waitUntil(() => paneShown("notes-list-pane"))) && !(await paneShown("notes-detail-pane")));
  await page.goto(`${BASE}/notes?id=${idOf(0)}`);
  await page.getByTestId("note-content").waitFor({ timeout: 20000 });
  check("notes 390: opening ?id= directly shows the note screen", !(await paneShown("notes-list-pane")));
  await context.close();

  // ================================================================== viewports
  for (const [width, height] of [[1280, 600], [1440, 900], [1920, 1080], [390, 844]]) {
    resetWorld();
    world.notes = baseNotes("v2", { seed: true });
    ({ context, page } = await open({ viewport: { width, height } }));
    await openNotes(page, `?id=${idOf(0)}`);
    await page.getByTestId("note-content").waitFor({ timeout: 10000 });
    await settled(page);
    const layout = await page.evaluate(() => {
      const box = (id) => document.querySelector(`[data-testid="${id}"]`).getBoundingClientRect();
      const note = box("notes-note-column");
      const panel = box("notes-ask-panel");
      return { pageScroll: document.documentElement.scrollHeight - window.innerHeight, panelRight: panel.left >= note.right - 1, panelBelow: panel.top >= note.bottom - 1 };
    });
    check(`notes ${width}x${height}: no horizontal scroll, no page scroll under the frame (${layout.pageScroll}px)`, (await noPageOverflow(page)) && layout.pageScroll <= 0);
    if (width >= 1536) check(`notes ${width}x${height}: AI panel beside the note`, layout.panelRight);
    else check(`notes ${width}x${height}: AI panel under the note`, layout.panelBelow);
    if (width === 1440 || width === 1920) await shot(page, `notes-${width}`);
    await context.close();
  }

  check("notes: console has no note text", !consoleMessages.some((message) => message.includes(NOTE_MARK)));
}
