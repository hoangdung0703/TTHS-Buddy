// Polish frontend e2e checks (0 Gemini calls, mocked backend):
//   1. Presiding judge additional fine (Điều 173, Điều 134, omitted legacy field, DecisionSummary)
//   2. Notes: 2s autosave unlocking B8-1 + whole-note check + no duplicate /analyze, pin/unpin,
//      3 sort modes, re-filtering after save, 503 notes_pin_unavailable, omitted is_pinned
//   3. TopBar 390px single-line regression across shared pages
//   4. Google OAuth /auth/callback & useAuthSession preserving /trial/new?role=ksv
//   5. Chat AbortSignal (conversation switch & stop button, no phantom error or late router.replace)
//   6. Layout regression measurements: Trial 1280x600 and Record 390x844 (+ sm/print 2-column)
import {
  BASE, baseState, check, fakeSession, noPageOverflow, openHearing, resetWorld, settled, signOut, SUPABASE_ORIGIN, world
} from "./lib.mjs";
import { chairDecisionPut, chairState, chairTurn, newChair } from "./chair.mjs";
import { FAKE, makeUtterances } from "./fixtures.mjs";
import { baseNotes, NOTE_MARK } from "./notesBackend.mjs";

const OAUTH_NEXT_KEY = "tths.auth.oauth_next";
const REASONING_OK = `${"Nhận định mẫu đầy đủ của Chủ tọa phiên tòa về chứng cứ, hành vi, tình tiết giảm nhẹ và mức hình phạt áp dụng. ".repeat(3)}`;

export async function runPolishChecks({ open, shot, waitUntil }) {
  const shows = (locator, timeout = 5000) => locator.first().waitFor({ timeout }).then(() => true, () => false);

  // ================================================================== 1. Chair additional fine
  {
    resetWorld();
    const c = newChair({ step: 10, done: ["vao_nghi_an"] });
    const putBodies = [];
    const turnBodies = [];
    world.role = "chu_toa";
    world.decisionPut = chairDecisionPut(world, c, putBodies);
    world.turn = chairTurn(world, c, turnBodies);
    const { context, page } = await open();
    await openHearing(page, chairState(c), "chu_toa");
    await page.getByTestId("decision-form").waitFor({ timeout: 15000 });

    check("chair additional_fine (173): hidden before guilty is selected",
      (await page.getByTestId("decision-additional-fine").count()) === 0);

    await page.getByTestId("decision-guilty-yes").click();
    await page.getByTestId("decision-penalty-tu").click();
    check("chair additional_fine (173): visible for guilty + tu with khoản 5 hint",
      (await shows(page.getByTestId("decision-additional-fine")))
      && (await page.getByTestId("decision-additional-fine-group").innerText()).includes("5.000.000 – 50.000.000 đ"));

    await page.getByTestId("decision-penalty-phat_tien").click();
    check("chair additional_fine (173): hidden when penalty_type is phat_tien (main fine shown)",
      (await page.getByTestId("decision-additional-fine").count()) === 0 && (await page.getByTestId("decision-fine").count()) === 1);

    await page.getByTestId("decision-penalty-khong").click();
    check("chair additional_fine (173): hidden when penalty_type is khong",
      (await page.getByTestId("decision-additional-fine").count()) === 0 && (await page.getByTestId("decision-fine").count()) === 0);

    await page.getByTestId("decision-penalty-tu").click();
    await page.getByTestId("decision-guilty-no").click();
    check("chair additional_fine (173): hidden when guilty is false",
      (await page.getByTestId("decision-additional-fine").count()) === 0);

    // Out-of-range additional fine -> server returns fine_additional_range under fine_vnd.
    await page.getByTestId("decision-guilty-yes").click();
    await page.getByTestId("decision-months").fill("12");
    await page.getByTestId("decision-additional-fine").fill("1000000");
    await page.getByTestId("decision-disposition").selectOption("tra_lai");
    await page.getByTestId("decision-reasoning").fill(REASONING_OK);
    await page.getByTestId("decision-save").click();
    await waitUntil(() => putBodies.length === 1);
    await settled(page);
    check("chair additional_fine (173): out-of-range sends fine_vnd and shows fine_additional_range error",
      putBodies[0].decision.fine_vnd === 1000000
      && (await page.locator('[data-testid="decision-error"][data-code="fine_additional_range"]').count()) === 1);

    // Valid additional fine -> clean draft, lock decision, DecisionSummary displays additional fine.
    await page.getByTestId("decision-additional-fine").fill("10000000");
    await page.getByTestId("decision-save").click();
    await waitUntil(() => putBodies.length === 2);
    await settled(page);
    check("chair additional_fine (173): valid amount saves cleanly and unlocks Chốt quyết định",
      putBodies[1].decision.fine_vnd === 10000000
      && (await page.getByTestId("decision-error").count()) === 0
      && (await page.getByTestId("decision-decide").isEnabled()));
    await page.getByTestId("decision-additional-fine-group").scrollIntoViewIfNeeded();
    await shot(page, "chair-additional-fine");

    page.once("dialog", (dialog) => dialog.accept());
    await page.getByTestId("decision-decide").click();
    await page.getByTestId("decision-locked").waitFor({ timeout: 10000 });
    await settled(page);
    const lockedText = await page.getByTestId("decision-locked").innerText();
    check("chair additional_fine (173): DecisionSummary displays 'Hình phạt bổ sung' and formatted VND",
      lockedText.includes("Hình phạt bổ sung") && lockedText.includes("Phạt tiền 10.000.000 đồng."));
    await context.close();

    // Điều 134 (additional_fine: null) and older backend (additional_fine omitted): input hidden, fine_vnd null.
    for (const [label, mode] of [["Điều 134 (null)", "none"], ["legacy backend (omitted)", "omit"]]) {
      resetWorld();
      const c2 = newChair({ step: 10, done: ["vao_nghi_an"], additionalFineMode: mode });
      const bodies2 = [];
      world.role = "chu_toa";
      world.decisionPut = chairDecisionPut(world, c2, bodies2);
      const { context: ctx2, page: p2 } = await open();
      await openHearing(p2, chairState(c2), "chu_toa");
      await p2.getByTestId("decision-form").waitFor({ timeout: 15000 });
      await p2.getByTestId("decision-guilty-yes").click();
      await p2.getByTestId("decision-penalty-tu").click();
      await p2.getByTestId("decision-months").fill("12");
      await p2.getByTestId("decision-disposition").selectOption("tra_lai");
      await p2.getByTestId("decision-reasoning").fill(REASONING_OK);
      check(`chair additional_fine (${label}): input hidden`, (await p2.getByTestId("decision-additional-fine").count()) === 0);
      await p2.getByTestId("decision-save").click();
      await waitUntil(() => bodies2.length === 1);
      check(`chair additional_fine (${label}): PUT sends fine_vnd = null`, bodies2[0].decision.fine_vnd === null);
      await ctx2.close();
    }
  }

  // ================================================================== 2. Notes: autosave, pin, sort, re-filter, 503
  {
    const log = (method, pattern) => world.notes.log.filter((entry) => entry.method === method && pattern.test(entry.path));

    // 2a. Autosave (2s debounce) + unlocking B8-1 & whole-note check + no duplicate /analyze.
    resetWorld();
    world.notes = baseNotes("v2", { seed: true, noteQuiz: true });
    const note0Id = world.notes.items[0].id;
    let { context, page } = await open();
    await page.goto(`${BASE}/notes?id=${note0Id}`);
    await page.getByTestId("note-content").waitFor({ timeout: 20000 });
    await settled(page);

    await page.getByRole("button", { name: "Sửa ghi chú" }).click();
    await page.getByTestId("note-form").waitFor({ timeout: 5000 });
    check("notes autosave: clean editor keeps B8-1 and whole-note buttons enabled",
      (await page.getByTestId("note-quiz-create").isEnabled()) && (await page.getByTestId("notes-ask-whole-note").isEnabled()));

    const putsBefore = log("PUT", /^\/api\/notes\/[^/]+$/).length;
    await page.getByTestId("note-form-content").fill(`${NOTE_MARK} autosave test: Điều 117 và Điều 119.`);
    check("notes autosave: dirty edit locks B8-1 and whole-note buttons immediately",
      (await page.getByTestId("note-quiz-create").isDisabled())
      && (await page.getByTestId("notes-ask-whole-note").isDisabled())
      && (await page.getByTestId("note-autosave-status").getAttribute("data-state")) === "dirty");

    // Wait for the 2s debounced autosave PUT.
    const saved = await waitUntil(() => log("PUT", /^\/api\/notes\/[^/]+$/).length === putsBefore + 1, 5000);
    await settled(page);
    const analyzesAtSave = log("POST", /\/analyze$/).length;
    check("notes autosave: PUT fires after 2s without leaving edit mode, unlocks both buttons",
      saved
      && (await page.getByTestId("note-form").isVisible())
      && (await page.getByTestId("note-autosave-status").getAttribute("data-state")) === "saved"
      && (await page.getByTestId("note-autosave-status").innerText()).includes("Đã tự lưu lúc")
      && (await page.getByTestId("note-quiz-create").isEnabled())
      && (await page.getByTestId("notes-ask-whole-note").isEnabled()));
    // Kept: observation window > ANALYZE_DEBOUNCE_MS (800ms) confirming no duplicate /analyze after autosave.
    await page.waitForTimeout(1000);
    check("notes autosave: no duplicate POST /api/notes/analyze after autosave returns cited_articles",
      log("POST", /\/analyze$/).length === analyzesAtSave);
    await context.close();

    // 2b. Pin & 3 sort modes + re-filtering after save.
    resetWorld();
    world.notes = baseNotes("v2", { seed: false });
    world.notes.items = [
      { id: "6f1c0000-0000-4000-8000-000000000101", title: "Zeta", content: `${NOTE_MARK} nội dung một Điều 117`, tag: null, chapter: "VII",
        cited_articles: [], created_at: "2026-12-04T08:50:00+00:00", updated_at: "2026-12-04T08:10:00+00:00", is_pinned: false, pinned_at: null },
      { id: "6f1c0000-0000-4000-8000-000000000102", title: "Alpha", content: `${NOTE_MARK} tạm giữ theo Điều 118`, tag: null, chapter: "VII",
        cited_articles: [], created_at: "2026-12-04T08:20:00+00:00", updated_at: "2026-12-04T08:30:00+00:00", is_pinned: false, pinned_at: null },
      { id: "6f1c0000-0000-4000-8000-000000000103", title: "Beta", content: `${NOTE_MARK} phạm vi Điều 1`, tag: null, chapter: "I",
        cited_articles: [], created_at: "2026-12-04T08:10:00+00:00", updated_at: "2026-12-04T08:50:00+00:00", is_pinned: false, pinned_at: null }
    ];
    ({ context, page } = await open());
    await page.goto(`${BASE}/notes`);
    await page.getByTestId("notes-list").waitFor({ timeout: 20000 });
    await settled(page);

    const listOrder = () => page.getByTestId("note-list-title").allInnerTexts();
    check("notes sort: default updated_at order is Beta, Alpha, Zeta", JSON.stringify(await listOrder()) === JSON.stringify(["Beta", "Alpha", "Zeta"]));

    await page.getByTestId("notes-sort").selectOption("created_at");
    await waitUntil(() => log("GET", /^\/api\/notes$/).at(-1)?.query.sort === "created_at");
    await settled(page);
    check("notes sort: created_at sends sort=created_at and orders Zeta, Alpha, Beta",
      JSON.stringify(await listOrder()) === JSON.stringify(["Zeta", "Alpha", "Beta"]));

    await page.getByTestId("notes-sort").selectOption("title");
    await waitUntil(() => log("GET", /^\/api\/notes$/).at(-1)?.query.sort === "title");
    await settled(page);
    check("notes sort: title sends sort=title and orders Alpha, Beta, Zeta",
      JSON.stringify(await listOrder()) === JSON.stringify(["Alpha", "Beta", "Zeta"]));

    // Pin Zeta via list button -> PATCH { is_pinned: true } -> Zeta moves to top and stays on top across sort modes.
    await page.locator('[data-testid="note-list-pin"][data-note-id="6f1c0000-0000-4000-8000-000000000101"]').click();
    await waitUntil(() => log("PATCH", /000000000101$/).length === 1);
    await settled(page);
    const patchBody = log("PATCH", /000000000101$/)[0].body;
    check("notes pin: PATCH sends { is_pinned: true } and pinned note moves to top",
      JSON.stringify(patchBody) === JSON.stringify({ is_pinned: true })
      && (await listOrder())[0] === "Zeta"
      && (await page.locator('[data-testid="note-list-item"][data-note-id="6f1c0000-0000-4000-8000-000000000101"]').getAttribute("data-pinned")) === "true");

    await page.getByTestId("notes-sort").selectOption("updated_at");
    await waitUntil(() => log("GET", /^\/api\/notes$/).at(-1)?.query.sort === "updated_at");
    await settled(page);
    check("notes pin: pinned note stays first under updated_at sort (Zeta, Beta, Alpha)",
      JSON.stringify(await listOrder()) === JSON.stringify(["Zeta", "Beta", "Alpha"]));
    await page.locator('[data-testid="note-list-item"][data-note-id="6f1c0000-0000-4000-8000-000000000101"]').click();
    await page.getByTestId("note-pinned-badge").waitFor({ timeout: 5000 });
    await shot(page, "notes-pin-sort-autosave");

    // Unpin from NoteView.
    await page.getByTestId("note-pin-toggle").click();
    await waitUntil(() => log("PATCH", /000000000101$/).length === 2);
    await settled(page);
    check("notes unpin: PATCH sends { is_pinned: false } and order returns to Beta, Alpha, Zeta",
      JSON.stringify(log("PATCH", /000000000101$/)[1].body) === JSON.stringify({ is_pinned: false })
      && JSON.stringify(await listOrder()) === JSON.stringify(["Beta", "Alpha", "Zeta"]));

    // Re-filter after save: with chapterFilter=VII active, change Alpha's chapter to I -> Alpha leaves the filtered list.
    await page.getByLabel("Lọc theo chương").selectOption("VII");
    await waitUntil(() => log("GET", /^\/api\/notes$/).at(-1)?.query.chapter === "VII");
    await settled(page);
    check("notes re-filter setup: chapter VII lists Alpha and Zeta", (await listOrder()).length === 2);
    await page.locator('[data-testid="note-list-item"][data-note-id="6f1c0000-0000-4000-8000-000000000102"]').click();
    await page.getByTestId("note-content").waitFor({ timeout: 5000 });
    await page.getByRole("button", { name: "Sửa ghi chú" }).click();
    await page.getByLabel("Chương BLTTHS").selectOption("I");
    await page.getByRole("button", { name: "Lưu thay đổi" }).click();
    await waitUntil(async () => (await listOrder()).length === 1);
    await settled(page);
    check("notes re-filter (chapter): saved note no longer matching chapter VII is removed from list",
      JSON.stringify(await listOrder()) === JSON.stringify(["Zeta"]));

    // Re-filter after save: with search q="tam giu", remove term from Alpha -> list shows no match.
    await page.getByLabel("Lọc theo chương").selectOption("");
    await waitUntil(() => log("GET", /^\/api\/notes$/).at(-1)?.query.chapter === undefined);
    await page.getByTestId("notes-search").fill("tam giu");
    await waitUntil(() => log("GET", /^\/api\/notes$/).at(-1)?.query.q === "tam giu");
    await settled(page);
    check("notes re-filter (search setup): q='tam giu' matches Alpha only", JSON.stringify(await listOrder()) === JSON.stringify(["Alpha"]));
    await page.getByRole("button", { name: "Sửa ghi chú" }).click();
    await page.getByTestId("note-form-content").fill(`${NOTE_MARK} nội dung đã đổi hoàn toàn.`);
    await page.getByRole("button", { name: "Lưu thay đổi" }).click();
    check("notes re-filter (search): saved note no longer matching q leaves list instead of upsertInList",
      await shows(page.getByTestId("notes-no-match"), 5000));
    await context.close();

    // 2c. 503 notes_pin_unavailable (migration 0018 not applied) & omitted is_pinned backward compat.
    for (const [label, pinMode] of [["503 notes_pin_unavailable", "no_pin_migration"], ["omitted is_pinned", "omit_pin"]]) {
      resetWorld();
      world.notes = baseNotes("v2", { seed: true, pinMode });
      ({ context, page } = await open());
      await page.goto(`${BASE}/notes`);
      await page.getByTestId("notes-list").waitFor({ timeout: 20000 });
      await settled(page);
      await page.getByTestId("note-list-pin").first().click();
      check(`notes pin compat (${label}): shows Vietnamese error notice and keeps list intact`,
        (await shows(page.getByTestId("notes-pin-error")))
        && (await page.getByTestId("notes-pin-error").innerText()).includes("ghim")
        && (await page.getByTestId("note-list-item").count()) === 4);
      await context.close();
    }
  }

  // ================================================================== 3. TopBar 390px regression
  {
    resetWorld();
    world.notes = baseNotes("v2", { seed: true });
    world.state = baseState({ current_step: 11, status: "completed", awaiting: "none", allowed_actions: [] });
    const { context, page } = await open({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
    let allOk = true;
    const summary = [];
    for (const route of ["/notes", "/dashboard", "/chat", "/quiz", "/trial", "/trial/new", `/trial/${FAKE}/record`]) {
      await page.goto(`${BASE}${route}`);
      await page.locator("header").first().waitFor({ timeout: 20000 });
      await settled(page);
      const m = await page.evaluate(() => {
        const header = document.querySelector("header");
        const h1 = header?.querySelector("h1");
        const dateSpan = header?.children[1]?.querySelector("span");
        const range = document.createRange();
        if (h1?.firstChild) range.selectNodeContents(h1);
        return {
          h1Lines: h1?.firstChild ? range.getClientRects().length : 0,
          h1H: Math.round(h1?.getBoundingClientRect().height ?? 0),
          dateHidden: dateSpan ? getComputedStyle(dateSpan).display === "none" : true,
          headerOverflow: header ? header.scrollWidth - header.clientWidth : 0,
          pageOverflow: document.documentElement.scrollWidth - window.innerWidth
        };
      });
      const ok = m.h1Lines === 1 && m.h1H <= 32 && m.dateHidden && m.headerOverflow <= 0 && m.pageOverflow <= 0;
      if (!ok) allOk = false;
      summary.push(`${route}:${m.h1Lines}L/${m.dateHidden ? "noDate" : "DATE"}/ov${m.headerOverflow}`);
    }
    check(`topbar 390px: single-line title, date hidden, no overflow across all 7 screens (${summary.join(", ")})`, allOk);
    await context.close();
  }

  // ================================================================== 4. /auth/callback & ?role=ksv
  {
    resetWorld();
    const { context, page } = await open({ signedInAs: null });
    let oauthRedirectTo = null;
    await context.route(`${SUPABASE_ORIGIN}/auth/v1/authorize*`, async (route) => {
      const url = new URL(route.request().url());
      oauthRedirectTo = url.searchParams.get("redirect_to");
      // Redirect back to redirect_to (/auth/callback) with Supabase implicit OAuth tokens in the hash.
      const session = fakeSession("oauth@e2e.test");
      const hash = `access_token=${encodeURIComponent(session.access_token)}&refresh_token=${encodeURIComponent(session.refresh_token)}&expires_in=3600&token_type=bearer`;
      await route.fulfill({ status: 302, headers: { location: `${oauthRedirectTo}#${hash}` } });
    });

    // Direct visit to /trial/new?role=ksv while signed out preserves query in /login?next=...
    await page.goto(`${BASE}/trial/new?role=ksv`);
    await page.waitForURL((url) => url.pathname === "/login" && url.searchParams.get("next") === "/trial/new?role=ksv", { timeout: 15000 });
    check("useAuthSession: unauthenticated /trial/new?role=ksv redirects to /login with next preserved",
      new URL(page.url()).searchParams.get("next") === "/trial/new?role=ksv");

    // Click Google sign-in -> saves next in sessionStorage, redirects via /auth/callback back to /trial/new?role=ksv.
    await page.getByRole("button", { name: "Tiếp tục với Google" }).click();
    const landed = await page.waitForURL((url) => url.pathname === "/trial/new" && url.search === "?role=ksv", { timeout: 20000 }).then(() => true, () => false);
    await page.getByTestId("role-ksv").waitFor({ timeout: 20000 });
    const ksvSelected = await waitUntil(async () => (await page.getByTestId("role-ksv").getByRole("radio").getAttribute("aria-checked")) === "true");
    const leftoverKey = await page.evaluate((key) => window.sessionStorage.getItem(key), OAUTH_NEXT_KEY);
    check("auth callback (Google): redirectTo=/auth/callback, lands on /trial/new?role=ksv with KSV selected, clears storage",
      oauthRedirectTo === `${BASE}/auth/callback` && landed && ksvSelected && leftoverKey === null);

    // Off-site next in sessionStorage falls back to /dashboard.
    await page.evaluate((key) => window.sessionStorage.setItem(key, "//evil.example/phish"), OAUTH_NEXT_KEY);
    await page.goto(`${BASE}/auth/callback`);
    const safeFallback = await page.waitForURL("**/dashboard", { timeout: 15000 }).then(() => true, () => false);
    check("auth callback: unsafe next in sessionStorage falls back to /dashboard", safeFallback);

    // Explicit sign-out lands on plain /login (no ?next=).
    await signOut(page);
    check("useAuthSession: explicit sign-out lands on plain /login without ?next=", new URL(page.url()).search === "");
    await context.close();
  }

  // ================================================================== 5. Chat AbortSignal
  {
    resetWorld();
    const now = new Date().toISOString();
    world.chat.conversations = {
      "conv-a": { title: "Hội thoại A", updated_at: now, turns: [{ question: "Câu A1", answer: "Đáp A1", created_at: now }] },
      "conv-b": { title: "Hội thoại B", updated_at: now, turns: [{ question: "Câu B1", answer: "Đáp B1", created_at: now }] }
    };
    world.chat.queryDelay = 1200;
    const { context, page } = await open();
    await page.goto(`${BASE}/chat/conv-a`);
    await page.getByText("Đáp A1").waitFor({ timeout: 20000 });
    await settled(page);

    const chatBox = page.getByPlaceholder("Hỏi về Luật Tố tụng Hình sự...");
    await chatBox.fill("Câu hỏi chậm sẽ bị hủy");
    await chatBox.press("Enter");
    await page.getByTestId("chat-stop").waitFor({ timeout: 5000 });
    // Switch to conv-b mid-flight.
    await page.getByRole("link", { name: "Hội thoại B" }).first().click();
    await page.waitForURL("**/chat/conv-b", { timeout: 10000 });
    await page.getByText("Đáp B1").waitFor({ timeout: 10000 });
    // Kept: observation window > queryDelay (1200ms) verifying aborted request shows no error and does not overwrite conv-b.
    await page.waitForTimeout(1500);
    const bodyText = await page.locator("body").innerText();
    check("chat AbortSignal (switch conversation): no phantom error, stays on conv-b with conv-b messages",
      new URL(page.url()).pathname === "/chat/conv-b"
      && !bodyText.includes("Không thể lấy câu trả lời")
      && bodyText.includes("Đáp B1")
      && !bodyText.includes("Câu hỏi chậm sẽ bị hủy"));

    // Stop button on bare /chat aborts cleanly without error or router.replace.
    await page.goto(`${BASE}/chat`);
    await chatBox.waitFor({ timeout: 15000 });
    await chatBox.fill("Câu hỏi bấm dừng");
    await chatBox.press("Enter");
    await page.getByTestId("chat-stop").waitFor({ timeout: 5000 });
    await page.getByTestId("chat-stop").click();
    await waitUntil(async () => (await page.getByTestId("chat-stop").count()) === 0);
    // Kept: observation window > queryDelay (1200ms) verifying stopped request does not trigger router.replace or error.
    await page.waitForTimeout(1400);
    check("chat AbortSignal (stop button): stops cleanly, stays on /chat, no error banner",
      new URL(page.url()).pathname === "/chat"
      && !(await page.locator("body").innerText()).includes("Không thể lấy câu trả lời"));
    await context.close();
  }

  // ================================================================== 6. Layout regressions: Trial 1280x600 & Record 390x844
  {
    // Trial 1280x600 regression (old code: trialHeaderH=188, stepBarH=86, transcriptWindowAtTop=71, asideBottomAtTop=593).
    resetWorld();
    world.utterances = makeUtterances(40);
    const { context, page } = await open({ viewport: { width: 1280, height: 600 } });
    await openHearing(page, baseState({ current_step: 6, awaiting: "user", allowed_actions: ["speak"] }));
    await page.evaluate(() => {
      const dock = document.querySelector('[data-testid="trial-composer-dock"]');
      let c = dock?.parentElement;
      while (c && !/(auto|scroll)/.test(getComputedStyle(c).overflowY)) c = c.parentElement;
      if (c) c.scrollTop = 0;
    });
    await settled(page);
    const t = await page.evaluate(() => {
      const topBar = document.querySelector("header");
      const mainScroll = topBar?.parentElement?.nextElementSibling;
      const trialHeader = mainScroll?.querySelector("header");
      const stepBar = trialHeader?.querySelector('nav[aria-label="Tiến trình phiên tòa"]');
      const dock = document.querySelector('[data-testid="trial-composer-dock"]');
      const aside = document.querySelector('aside[aria-label="Hồ sơ vụ án"]');
      const thRect = trialHeader.getBoundingClientRect();
      const dockRect = dock.getBoundingClientRect();
      const asideRect = aside.getBoundingClientRect();
      return {
        trialHeaderH: Math.round(thRect.height),
        stepBarH: Math.round(stepBar.getBoundingClientRect().height),
        transcriptWindowAtTop: Math.round(dockRect.top - thRect.bottom),
        asideBottom: Math.round(asideRect.bottom),
        viewportH: window.innerHeight
      };
    });
    check(`trial 1280x600 regression: compact header (${t.trialHeaderH}px), StepBar (${t.stepBarH}px), readable transcript (${t.transcriptWindowAtTop}px), aside fits (${t.asideBottom}/${t.viewportH}px)`,
      t.trialHeaderH <= 140 && t.stepBarH <= 60 && t.transcriptWindowAtTop >= 140 && t.asideBottom <= t.viewportH - 8 && (await noPageOverflow(page)));
    await context.close();
  }

  {
    // Record 390x844 regression (old code: headerStacked=false, natTitleLines=3, sigStacked=false).
    resetWorld();
    world.state = baseState({ current_step: 11, status: "completed", awaiting: "none", allowed_actions: [] });
    const measureRecord = (page) => page.evaluate(() => {
      const header = document.querySelector('[data-testid="record-header"]');
      const sig = document.querySelector('[data-testid="record-signatures"]');
      const courtCol = header.children[0];
      const natCol = header.children[1];
      const sig0 = sig.children[0];
      const sig1 = sig.children[1];
      const lines = (el) => {
        const r = document.createRange();
        r.selectNodeContents(el);
        return r.getClientRects().length;
      };
      return {
        headerStacked: natCol.getBoundingClientRect().top >= courtCol.getBoundingClientRect().bottom - 1,
        sigStacked: sig1.getBoundingClientRect().top >= sig0.getBoundingClientRect().bottom - 1,
        courtLines: lines(courtCol.querySelector("p")),
        natTitleLines: lines(natCol.querySelectorAll("p")[0]),
        sig0TitleLines: lines(sig0.querySelector("p"))
      };
    });

    let { context, page } = await open({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
    await page.goto(`${BASE}/trial/${FAKE}/record`);
    await page.getByTestId("trial-record").waitFor({ timeout: 20000 });
    await settled(page);
    const r390 = await measureRecord(page);
    check(`record 390x844 regression: header & signatures stack cleanly (${r390.natTitleLines}L nat, ${r390.sig0TitleLines}L sig), no overflow`,
      r390.headerStacked && r390.sigStacked && r390.natTitleLines <= 2 && r390.courtLines <= 2 && r390.sig0TitleLines <= 2 && (await noPageOverflow(page)));

    await page.emulateMedia({ media: "print" });
    const rPrint = await measureRecord(page);
    check("record print regression: header & signatures stay 2-column in print media",
      !rPrint.headerStacked && !rPrint.sigStacked);
    await context.close();

    ({ context, page } = await open({ viewport: { width: 1440, height: 900 } }));
    await page.goto(`${BASE}/trial/${FAKE}/record`);
    await page.getByTestId("trial-record").waitFor({ timeout: 20000 });
    await settled(page);
    const r1440 = await measureRecord(page);
    check("record 1440x900 regression: header & signatures stay 2-column on sm+",
      !r1440.headerStacked && !r1440.sigStacked && (await noPageOverflow(page)));
    await context.close();
  }
}
