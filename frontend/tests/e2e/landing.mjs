// Landing page checks (route "/", signed out by default). Called from suite.mjs with its helpers.
// The page is static: the only backend routes it may touch are the health wake-up ping and the
// anonymous article lookup (GET /api/public/legal/articles/{dieu}?code=...), answered by lib.mjs.
import { readFileSync } from "node:fs";

import { BASE, check, noPageOverflow, resetWorld, signIn, world } from "./lib.mjs";

const STEPS = JSON.parse(readFileSync(new URL("../../src/lib/trialSteps.generated.json", import.meta.url), "utf8")).steps;
const ROLE_KEYS = ["ksv", "luat_su", "bi_cao", "chu_toa", "thu_ky", "nguoi_xem"];
const chipFor = (page, dieu) => page.getByTestId("landing-citations").getByRole("button", { name: `Điều ${dieu} BLTTHS`, exact: true });
const NEXT = (path) => `/login?next=${encodeURIComponent(path)}`;

export async function runLandingChecks({ open, shot: rawShot, waitUntil }) {
  // Screenshots wait for running transitions to end (a condition, not a fixed sleep), so a shot taken
  // right after a hover, tap or key press shows the settled colours rather than a frame mid-way.
  const shot = async (page, name) => {
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => null))));
    await rawShot(page, name);
  };
  const modal = (page) => page.getByTestId("article-modal");
  const modalText = (page) => modal(page).innerText().catch(() => "");
  // Signs in through the form without assuming where it lands.
  async function submitSignIn(page) {
    await page.fill('input[type="email"]', "sinhvien@e2e.test");
    await page.fill('input[type="password"]', "e2e-placeholder-password");
    await page.click('button[type="submit"]');
  }

  // ------------------------------------------------------------------ sections, signed out, 1440x900
  resetWorld();
  let { context, page } = await open({ signedInAs: null });
  await page.goto(`${BASE}/`);
  await page.getByTestId("landing-chat-card").waitFor({ timeout: 20000 });
  const header = await page.locator("header").innerText();
  check("landing: top bar has logo, subtitle, Đăng nhập and Vào học thử",
    header.includes("TTHS Buddy") && header.includes("Học tập · BLTTHS 2015") && header.includes("Đăng nhập") && header.includes("Vào học thử"));
  check("landing: hero heading and description",
    (await page.getByRole("heading", { level: 1 }).innerText()) === "Học Tố tụng hình sự bằng cách hỏi, ghi chép và đứng vào phiên tòa" &&
      (await page.getByText("Trợ lý AI trả lời có dẫn điều luật, vở ghi thông minh và phiên tòa giả định nhiều vai.").count()) === 1);
  const card = await page.getByTestId("landing-chat-card").innerText();
  check("landing: static chat card with the question and two article chips",
    card.includes("Bị cáo có quyền từ chối trả lời câu hỏi không?") && (await chipFor(page, "61").count()) === 1 && (await chipFor(page, "309").count()) === 1);
  // The chips are Chat's own CitationPill: one text run "Điều N BLTTHS", spaces included.
  const chipTexts = await page.getByTestId("landing-citations").locator("button").allTextContents();
  check(`landing: chip labels read "Điều 61 BLTTHS" and "Điều 309 BLTTHS" with their spaces (${chipTexts.join(" | ")})`,
    chipTexts.length === 2 && chipTexts[0] === "Điều 61 BLTTHS" && chipTexts[1] === "Điều 309 BLTTHS" &&
      (await chipFor(page, "61").getAttribute("class")) === (await chipFor(page, "309").getAttribute("class")));
  const chipGaps = await page.getByTestId("landing-citations").evaluate((row) => {
    const boxes = [...row.children].filter((el) => el.matches("span, button")).map((el) => el.getBoundingClientRect());
    return boxes.slice(1).map((box, i) => Math.round(box.left - boxes[i].right));
  });
  check(`landing: even spacing between "Căn cứ:" and the chips (${chipGaps.join(", ")}px)`, chipGaps.length === 2 && chipGaps[0] === chipGaps[1] && chipGaps[0] > 0);
  // Data sources and the legal-advice disclaimer are stated once, in the honesty strip; the logo
  // subtitle keeps "BLTTHS 2015". Metadata does not repeat them.
  const sources = await page.evaluate(() => {
    const strip = document.querySelector('[data-testid="landing-honesty"]');
    const subtitle = [...document.querySelectorAll("header span")].find((el) => el.textContent === "Học tập · BLTTHS 2015");
    const outside = (needle) => {
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      const hits = [];
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        if (node.parentElement.closest("script, style, template, noscript")) continue;
        if (node.textContent.includes(needle) && !strip.contains(node) && !subtitle?.contains(node)) hits.push(node.textContent.slice(0, 60));
      }
      return hits;
    };
    const meta = [...document.querySelectorAll('meta[name="description"], meta[property^="og:"], meta[name^="twitter:"]')].map((m) => m.content).join(" ") + document.title;
    return { bltths2015: outside("BLTTHS 2015"), advice: outside("tư vấn pháp lý"), sourceData: outside("Dữ liệu:"), subtitle: Boolean(subtitle),
      metaSources: /BLTTHS|BLHS|tư vấn pháp lý/.test(meta) };
  });
  check(`landing: "BLTTHS 2015" only in the logo subtitle and the honesty strip (${sources.bltths2015.join(" | ") || "none elsewhere"})`,
    sources.subtitle && sources.bltths2015.length === 0);
  check(`landing: "tư vấn pháp lý" and the data-source line only in the honesty strip (${[...sources.advice, ...sources.sourceData].join(" | ") || "none elsewhere"})`,
    sources.advice.length === 0 && sources.sourceData.length === 0);
  check("landing: title, description, Open Graph and Twitter metadata name no data source", !sources.metaSources);
  // No glued words in any link or button name (a flex box drops the whitespace between its items).
  const glued = (await page.locator("body").ariaSnapshot()).split("\n")
    .filter((line) => /^\s*- '?(link|button) /.test(line) && /\p{Ll}\p{Lu}|\d\p{L}/u.test(line));
  const named = (await page.locator("body").ariaSnapshot()).split("\n").filter((line) => /^\s*- '?(link|button) /.test(line)).length;
  check(`landing: every link and button name has its spaces, ${named} names read (${glued.map((l) => l.trim().slice(0, 60)).join(" | ") || "none glued"})`, glued.length === 0 && named >= 28);
  check("landing: lookup box with the no-sign-in note",
    (await page.getByTestId("landing-lookup").innerText()).includes("Không cần đăng nhập") && (await page.getByPlaceholder("Ví dụ: Điều 173 BLHS").count()) === 1);
  const flow = await page.getByTestId("landing-check-flow").innerText();
  check("landing: 4-step citation check flow with the reject branch",
    ["Câu hỏi", "Tra văn bản luật", "Kiểm tra trích dẫn", "Câu trả lời"].every((t) => flow.includes(t)) && (await page.getByTestId("landing-check-reject").innerText()).includes("Dẫn sai → loại"));
  check("landing: six role cards and a 4-line static preview",
    (await page.getByTestId("landing-roles").locator("a").count()) === 6 && (await page.getByTestId("landing-preview").locator("ol > li").count()) === 4);
  const stepButtons = await page.getByTestId("landing-timeline").locator("ol button").allInnerTexts();
  check("landing: timeline has the 11 step titles of the state machine, in order",
    stepButtons.length === 11 && stepButtons.every((text, i) => text.includes(STEPS[i].title)));
  const preselected = await page.getByTestId("landing-timeline").evaluate((root) => ({
    current: [...root.querySelectorAll('[aria-current="step"]')].map((el) => el.dataset.testid),
    note: root.querySelector('[data-testid="landing-step-note"]')?.innerText ?? "",
    hint: root.querySelector("p")?.textContent
  }));
  check("timeline: step 1 is chosen on load, its note fills the panel, the hint line sits above the steps",
    preselected.current.join() === "landing-step-1" && preselected.note.includes(STEPS[0].title) && preselected.note.includes(STEPS[0].note.slice(0, 60)) &&
      preselected.hint === "Chọn một bước để xem chú giải" && !(await page.getByTestId("landing-step-panel").innerText()).includes("Chọn một bước"));
  check("landing: Vở ghi and Trắc nghiệm cards",
    (await page.getByTestId("landing-feature-notes").innerText()).includes("Ghi chép và hỏi lại ngay trong ghi chú của bạn") &&
      (await page.getByTestId("landing-feature-quiz").innerText()).includes("Ôn tập theo chương"));
  check("landing: honesty strip, final CTA and footer",
    (await page.getByTestId("landing-honesty").innerText()).includes("không phải tư vấn pháp lý") &&
      (await page.getByRole("heading", { name: "Bắt đầu học miễn phí" }).count()) === 1 && (await page.locator("footer").innerText()).includes("TTHS Buddy · Dự án học tập"));
  // Honesty strip text: computed contrast against its own background (WCAG AA, 4.5:1 for small text).
  const contrast = await page.getByTestId("landing-honesty").evaluate((el) => {
    const rgb = (value) => value.match(/[\d.]+/g).slice(0, 3).map(Number);
    const lum = ([r, g, b]) => [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }).reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
    const fg = lum(rgb(getComputedStyle(el).color));
    const bg = lum(rgb(getComputedStyle(el.parentElement).backgroundColor));
    return (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05);
  });
  check(`landing: honesty strip contrast ≥ 4.5 (${contrast.toFixed(2)})`, contrast >= 4.5);
  check("landing: no user data loaded (no request with a token, only the health ping)",
    world.requests.every((r) => r.email === null) && world.requests.every((r) => r.path === "/api/health"));

  await page.getByRole("link", { name: "Xem phiên tòa giả định" }).click();
  check("landing: 'Xem phiên tòa giả định' scrolls to the trial section",
    await waitUntil(() => page.evaluate(() => { const top = document.getElementById("phien-toa").getBoundingClientRect().top; return top >= 0 && top < 200; })));

  // ------------------------------------------------------------------ chips open the real ArticleModal
  for (const dieu of ["61", "309"]) {
    world.publicLegalRequests = [];
    const chip = chipFor(page, dieu);
    await chip.click();
    await modal(page).waitFor({ timeout: 5000 });
    const loaded = await waitUntil(async () => (await modalText(page)).includes(`Tiêu đề giả định ${dieu}`));
    const request = world.publicLegalRequests[0];
    check(`landing chip Điều ${dieu}: ArticleModal shows the full text from the public route (code=bltths, no token)`,
      loaded && request?.dieu === dieu && request?.code === "bltths" && request?.authorized === false);
    await page.keyboard.press("Escape");
    const closed = await waitUntil(async () => (await modal(page).count()) === 0);
    check(`landing chip Điều ${dieu}: Esc closes and focus returns to the chip`,
      closed && (await chip.evaluate((el) => document.activeElement === el)));
  }
  await shot(page, "landing-chip-modal-closed");

  // ------------------------------------------------------------------ quick lookup
  const input = page.getByPlaceholder("Ví dụ: Điều 173 BLHS");
  const lookup = async (text) => {
    world.publicLegalRequests = [];
    await input.fill(text);
    await page.getByRole("button", { name: "Tra", exact: true }).click();
  };
  await lookup("Điều 173 BLHS");
  await modal(page).waitFor({ timeout: 5000 });
  check("lookup: 'Điều 173 BLHS' opens ArticleModal with Điều 173 of BLHS",
    (await waitUntil(async () => (await modalText(page)).includes("Điều 173 — Tiêu đề giả định 173"))) &&
      (await modalText(page)).includes("BLHS - Văn bản hợp nhất năm 2025") && world.publicLegalRequests[0]?.code === "blhs");
  await shot(page, "landing-lookup-found");
  await page.keyboard.press("Escape");
  await waitUntil(async () => (await modal(page).count()) === 0);

  await lookup("abc");
  check("lookup: malformed input shows a format hint, sends nothing, opens no dialog",
    (await waitUntil(async () => (await page.getByTestId("landing-lookup-error").innerText()).includes("Điều 173 BLHS"))) &&
      world.publicLegalRequests.length === 0 && (await modal(page).count()) === 0);

  world.publicLegal = "404";
  await lookup("Điều 999 BLTTHS");
  await modal(page).waitFor({ timeout: 5000 });
  check("lookup: not found shows the 404 message in the dialog",
    await waitUntil(async () => (await modalText(page)).includes("Không tìm thấy toàn văn Điều này trong dữ liệu đã nạp.")));
  await page.keyboard.press("Escape");
  await waitUntil(async () => (await modal(page).count()) === 0);

  world.publicLegal = "429";
  await lookup("Điều 61 BLTTHS");
  await modal(page).waitFor({ timeout: 5000 });
  check("lookup: rate limited (429) shows the slow-down message in the dialog",
    await waitUntil(async () => (await modalText(page)).includes("Bạn tra hơi nhanh. Vui lòng thử lại sau một phút.")));
  await shot(page, "landing-lookup-429");
  await page.keyboard.press("Escape");
  await waitUntil(async () => (await modal(page).count()) === 0);
  world.publicLegal = "ok";

  // ------------------------------------------------------------------ timeline notes (desktop hover)
  const panel = page.getByTestId("landing-step-panel");
  const panelHeights = [Math.round((await panel.boundingBox()).height)];
  await page.getByTestId("landing-step-4").hover();
  check("timeline 1440: hovering step 4 shows its title and procedure note in the panel",
    await waitUntil(async () => { const text = await panel.innerText(); return text.includes(STEPS[3].title) && text.includes(STEPS[3].note.slice(0, 60)); }));
  await page.getByTestId("landing-step-11").hover();
  check("timeline 1440: moving to step 11 switches the note",
    await waitUntil(async () => (await panel.innerText()).includes(STEPS[10].note.slice(0, 60))));
  panelHeights.push(Math.round((await panel.boundingBox()).height));
  await page.getByTestId("landing-step-11").focus();
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("ArrowLeft");
  check("timeline 1440: arrow keys move the chosen step (11 → 9) and the focus with it",
    (await waitUntil(async () => (await page.getByTestId("landing-step-9").getAttribute("aria-current")) === "step")) &&
      (await page.getByTestId("landing-step-9").evaluate((el) => el === document.activeElement)) && (await panel.innerText()).includes(STEPS[8].note.slice(0, 60)));
  panelHeights.push(Math.round((await panel.boundingBox()).height));
  check(`timeline 1440: the note panel keeps one height whatever the step (${panelHeights.join(", ")}px)`, new Set(panelHeights).size === 1);
  await page.getByTestId("landing-step-9").scrollIntoViewIfNeeded();
  await shot(page, "landing-timeline-1440x900");

  // ------------------------------------------------------------------ role cards link to /trial/new
  const hrefs = await Promise.all(ROLE_KEYS.map((key) => page.getByTestId(`landing-role-${key}`).getAttribute("href")));
  check("roles: each card links to sign-in, then /trial/new with its role",
    hrefs.every((href, i) => href === NEXT(`/trial/new?role=${ROLE_KEYS[i]}`)));
  check("features: Vở ghi and Trắc nghiệm link to their pages through sign-in",
    (await page.getByTestId("landing-feature-notes").getAttribute("href")) === NEXT("/notes") &&
      (await page.getByTestId("landing-feature-quiz").getAttribute("href")) === NEXT("/quiz"));
  await page.getByTestId("landing-role-ksv").click();
  await page.waitForURL("**/login?next=*", { timeout: 15000 });
  await submitSignIn(page);
  const landed = await page.waitForURL((url) => url.pathname === "/trial/new" && url.search === "?role=ksv", { timeout: 20000 }).then(() => true, () => false);
  await page.getByTestId("role-ksv").waitFor({ timeout: 20000 });
  check("roles (signed out): KSV card → sign in → back on /trial/new with Kiểm sát viên selected",
    landed && (await waitUntil(async () => (await page.getByTestId("role-ksv").getByRole("radio").getAttribute("aria-checked")) === "true")));
  await context.close();

  // Signed in: the same link goes straight through; a role the server has not enabled stays unselected.
  resetWorld();
  ({ context, page } = await open());
  await page.goto(`${BASE}${NEXT("/trial/new?role=luat_su")}`);
  await page.waitForURL((url) => url.pathname === "/trial/new", { timeout: 20000 });
  await page.getByTestId("role-luat_su").waitFor({ timeout: 20000 });
  check("roles (signed in): Luật sư card goes straight to /trial/new with Luật sư bào chữa selected",
    await waitUntil(async () => (await page.getByTestId("role-luat_su").getByRole("radio").getAttribute("aria-checked")) === "true"));
  await page.goto(`${BASE}/trial/new?role=chu_toa`);
  await page.getByTestId("role-chu_toa").waitFor({ timeout: 20000 });
  await page.getByTestId("role-ksv").getByRole("radio").waitFor({ timeout: 5000 });
  const anyChecked = await page.getByRole("radiogroup", { name: "Vai của bạn" }).locator('[role="radio"][aria-checked="true"]').count();
  check("roles: a role the server has not enabled (chu_toa here) is not preselected", anyChecked === 0);

  // ------------------------------------------------------------------ signed-in redirects as before
  await page.goto(`${BASE}/`);
  await page.getByTestId("landing-chat-card").waitFor({ timeout: 20000 });
  check("signed in: / still shows the landing page (it never redirected)", new URL(page.url()).pathname === "/");
  await page.locator("header").getByRole("link", { name: "Đăng nhập" }).click();
  check("signed in: Đăng nhập → /login → /dashboard", await page.waitForURL("**/dashboard", { timeout: 20000 }).then(() => true, () => false));
  await page.goto(`${BASE}/`);
  await page.locator("header").getByRole("link", { name: "Vào học thử" }).click();
  check("signed in: Vào học thử → /register → /dashboard", await page.waitForURL("**/dashboard", { timeout: 20000 }).then(() => true, () => false));
  await page.goto(`${BASE}/login?next=${encodeURIComponent("//evil.example/x")}`);
  check("signed in: an off-site next falls back to /dashboard", await page.waitForURL("**/dashboard", { timeout: 20000 }).then(() => true, () => false));
  await context.close();

  // Signed out, plain /login: signing in still lands on /dashboard.
  resetWorld();
  ({ context, page } = await open({ signedInAs: null }));
  await page.goto(`${BASE}/login`);
  await signIn(page, "sinhvien@e2e.test");
  check("signed out: plain /login still lands on /dashboard after sign-in", new URL(page.url()).pathname === "/dashboard");
  await context.close();

  // ------------------------------------------------------------------ viewports
  for (const [width, height] of [[390, 844], [1280, 600], [1440, 900], [1920, 1080]]) {
    resetWorld();
    ({ context, page } = await open({ signedInAs: null, viewport: { width, height } }));
    await page.goto(`${BASE}/`);
    await page.getByTestId("landing-chat-card").waitFor({ timeout: 20000 });
    const wide = await page.evaluate(() => [...document.querySelectorAll("body *")].filter((el) => {
      const box = el.getBoundingClientRect();
      return box.width > 0 && (box.right > window.innerWidth + 0.5 || box.left < -0.5);
    }).length);
    check(`landing ${width}x${height}: no horizontal scroll, nothing outside the viewport (${wide})`, (await noPageOverflow(page)) && wide === 0);
    if (width === 390) {
      const mobilePanel = page.getByTestId("landing-step-panel");
      const before = Math.round((await mobilePanel.boundingBox()).height);
      await page.getByTestId("landing-step-9").scrollIntoViewIfNeeded();
      await page.getByTestId("landing-step-9").click();
      const inView = () => mobilePanel.evaluate((el) => { const box = el.getBoundingClientRect(); return box.top >= 0 && box.bottom <= window.innerHeight; });
      check("timeline 390: tapping step 9 shows its note in the panel right under the list, in view",
        (await waitUntil(async () => (await mobilePanel.innerText()).includes(STEPS[8].note.slice(0, 60)))) && (await waitUntil(inView)));
      await page.getByTestId("landing-step-2").scrollIntoViewIfNeeded();
      await page.getByTestId("landing-step-2").click();
      check("timeline 390: tapping another step brings the panel back into view with its note",
        (await waitUntil(async () => (await mobilePanel.innerText()).includes(STEPS[1].note.slice(0, 60)))) && (await waitUntil(inView)));
      const after = Math.round((await mobilePanel.boundingBox()).height);
      check(`timeline 390: the panel height does not change between steps (${before} → ${after}px)`, before === after);
      await shot(page, "landing-timeline-390x844");
      const firstTwo = await Promise.all([1, 2].map((n) => page.getByTestId(`landing-step-${n}`).boundingBox()));
      check("timeline 390: steps stack vertically", firstTwo[1].y > firstTwo[0].y + firstTwo[0].height - 1 && Math.abs(firstTwo[1].x - firstTwo[0].x) < 1);
    }
    await page.evaluate(() => window.scrollTo(0, 0));
    await shot(page, `landing-${width}x${height}`);
    if (process.env.E2E_SHOTS) await page.screenshot({ path: `${process.env.E2E_SHOTS}/landing-${width}x${height}-full.png`, fullPage: true });
    await context.close();
  }
}
