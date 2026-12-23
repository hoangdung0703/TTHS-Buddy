// Mocked browser suite for "Phiên tòa giả định" (0 Gemini calls, no real backend or account).
// Run tests/e2e/build.sh first, then `node tests/e2e/suite.mjs`. Prints PASS/FAIL lines only and
// exits non-zero when anything fails. Set E2E_SHOTS=<dir> to also save screenshots there.
import { mkdirSync } from "node:fs";
import { join } from "node:path";

import {
  FAKE, FULL, SHORT, OBSERVER_PREAMBLE, TRANSCRIPT_MARKER, CLERK_PREFILL, DECLINE_TEXT, IDENTITY_PREFILL, ROLE_BRIEF_NOTE, clerkPrompt, clerkRecordText, clerkReport, config,
  defendantQuestion, makeUtterances, procedureNote, recordText, utt, DELIBERATION_HEADING, DELIBERATION_INTRO, MINORITY_NOTE, RETURN_NOTE, SYSTEM_DRAFTED_NOTE
} from "./fixtures.mjs";
import {
  BASE, baseState, CHAT_ANSWER, CHAT_CITATIONS, CHAT_STATUS_CROSS_CHECKING, CHAT_STATUS_RECHECKING, CHAT_STATUS_RETRIEVING, check, chromium, failureCount, fulfillError, fulfillJson, fulfillSse, installStreamingTurn, newPage, noPageOverflow, signIn, signOut,
  openHearing, resetWorld, scrollInfo, settled, sseEvent, world
} from "./lib.mjs";
import { runLandingChecks } from "./landing.mjs";
import { runNoteCheckChecks } from "./noteCheck.mjs";
import { runNoteQuizChecks } from "./noteQuiz.mjs";
import { runNotesChecks } from "./notes.mjs";
import { runPolishChecks } from "./polish.mjs";
import { ASSESSOR_MARK, CHAIR_MARK, DEBATE_NOTE, ORDER_NOTE, PRONOUNCE_MARK, chairDecisionPut, chairState, chairTurn, newChair } from "./chair.mjs";

const SHOTS = process.env.E2E_SHOTS ?? null;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });
async function shot(page, name) {
  if (SHOTS) await page.screenshot({ path: join(SHOTS, `${name}.png`) });
}

const consoleMessages = [];
const browser = await chromium.launch();
const open = (options = {}) => newPage(browser, { consoleBucket: consoleMessages, ...options });
const trialRequests = (method) => world.requests.filter((r) => r.method === method && r.path === "/api/trials").length;
const redirectsHome = (page) => page.waitForURL("**/dashboard", { timeout: 15000 }).then(() => true, () => false);
const aiUtt = (seq, step = 5, text = `Lời mới AI số ${seq}.`) => utt(seq, step, "CHU_TOA", text);
// Polls a condition on the Node side (requests seen, dialogs shown) until it holds; false after the
// timeout. Never a fixed sleep.
async function waitUntil(predicate, timeout = 5000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    if (await predicate()) return true;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  return predicate();
}
// Fixed waits are kept only where a check needs time to pass: an observation window for something
// that must NOT happen (no request, no redirect), a debounce, or a running clock. Each one says why.
// Resolves after `n` animation frames: layout and paint after a change the test made itself.
const frames = (page, n = 2) => page.evaluate((count) => new Promise((resolve) => {
  let left = count;
  const tick = () => (--left <= 0 ? resolve() : requestAnimationFrame(tick));
  requestAnimationFrame(tick);
}), n);
// Resolves once the transcript's scroll container has kept the same scrollTop for 10 frames (a
// smooth or keyboard scroll has finished), at most 5 s.
const scrollSettled = (page) => page.evaluate(() => new Promise((resolve) => {
  const dock = document.querySelector('[data-testid="trial-composer-dock"]');
  let container = dock?.parentElement ?? null;
  while (container && !/(auto|scroll)/.test(getComputedStyle(container).overflowY)) container = container.parentElement;
  if (container === null) return resolve();
  let last = container.scrollTop;
  let still = 0;
  const end = performance.now() + 5000;
  const tick = () => {
    if (container.scrollTop === last) still++;
    else { still = 0; last = container.scrollTop; }
    if (still >= 10 || performance.now() > end) resolve();
    else requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}));
// Resolves when every running CSS transition/animation has finished (hover styles before a shot).
const animationsDone = (page) => page.evaluate(() => Promise.all(document.getAnimations().map((a) => a.finished.catch(() => {}))));
// Reads the clipboard until it holds `text` (the copy handler writes it asynchronously).
const clipboardIs = (page, text) => waitUntil(async () => (await page.evaluate(() => navigator.clipboard.readText())) === text);

// =============================== Feature flag (HEAD probe) ===============================
resetWorld();
world.flag = "off";
let { context, page } = await open();
await page.goto(`${BASE}/dashboard`);
// The probe has been made and answered, and the page is quiet: the menu would be up by now.
await waitUntil(() => trialRequests("HEAD") >= 1);
await settled(page);
check("flag off: menu hidden", (await page.getByRole("link", { name: "Phiên tòa giả định" }).count()) === 0);
check("flag off: probe is HEAD /api/trials, no GET", trialRequests("HEAD") >= 1 && trialRequests("GET") === 0);
for (const path of ["/trial", "/trial/new", `/trial/${FAKE}`, `/trial/${FAKE}/record`]) {
  await page.goto(`${BASE}${path}`);
  check(`flag off: ${path} redirects to the dashboard`, await redirectsHome(page));
}
await context.close();

resetWorld();
({ context, page } = await open());
await page.goto(`${BASE}/dashboard`);
check("flag on: menu visible", await page.getByRole("link", { name: "Phiên tòa giả định" }).first().waitFor({ timeout: 15000 }).then(() => true, () => false));
const headsAfterLoad = trialRequests("HEAD");
check("flag on: exactly one HEAD probe, no GET list on the dashboard", headsAfterLoad === 1 && trialRequests("GET") === 0);
await page.getByRole("link", { name: "Vở ghi" }).first().click();
await page.waitForURL("**/notes");
// Kept: observation window for a probe that must NOT be made (nothing to wait for), after the page is quiet.
await settled(page);
await page.waitForTimeout(800);
check("flag on: no re-probe on client-side navigation", trialRequests("HEAD") === headsAfterLoad && trialRequests("GET") === 0);
const storageKeys = await page.evaluate(() => [...Object.keys(localStorage), ...Object.keys(sessionStorage)]);
check("nothing about trials in local/session storage", !storageKeys.some((key) => /trial/i.test(key)));
await context.close();

resetWorld();
world.flag = "head405";
({ context, page } = await open());
await page.goto(`${BASE}/dashboard`);
check("backend without HEAD (405): falls back to GET, menu visible",
  await page.getByRole("link", { name: "Phiên tòa giả định" }).first().waitFor({ timeout: 15000 }).then(() => trialRequests("GET") === 1, () => false));
await context.close();

// =============================== Probe kept per user (TRIAL_ALLOWED_EMAILS) ===============================
const USER_A = "a@e2e.test";
const USER_B = "b@e2e.test";
const headProbes = () => world.requests.filter((r) => r.method === "HEAD" && r.path === "/api/trials");
const menuLink = (page) => page.getByRole("link", { name: "Phiên tòa giả định" });
const menuShows = (page) => menuLink(page).first().waitFor({ timeout: 10000 }).then(() => true, () => false);

resetWorld();
world.allowedEmails = [USER_A];
({ context, page } = await open({ signedInAs: null }));
// Signed out, /trial mounts the feature gate before the login redirect: the old code probed here
// without a token, got the allowlist 404 and kept "disabled" for the whole page life.
await page.goto(`${BASE}/trial`);
await page.waitForURL("**/login?next=%2Ftrial", { timeout: 15000 });
// Kept: observation window for a probe that must NOT be made without a token.
await settled(page);
await page.waitForTimeout(800);
check("signed out: no HEAD probe without a token", headProbes().length === 0);
await page.evaluate(() => { window.__e2eSamePage = true; });
await signIn(page, USER_A, "**/trial");
check("sign-in after a signed-out visit: listed user sees the menu", await menuShows(page));
check("listed user: exactly one HEAD probe, made with that user's token", headProbes().length === 1 && headProbes()[0].email === USER_A);
await signOut(page);
check("sign-out: menu gone, no probe while signed out", (await menuLink(page).count()) === 0 && headProbes().length === 1);
await signIn(page, USER_B);
// B's own probe is made and answered, then the page is quiet: a menu would show by now.
await waitUntil(() => headProbes().some((h) => h.email === USER_B));
await settled(page);
check("switch A -> B without reload: B (not listed) has no menu", (await menuLink(page).count()) === 0 && headProbes().filter((h) => h.email === USER_B).length === 1);
await signOut(page);
await signIn(page, USER_A);
check("switch B -> A without reload: the menu comes back", await menuShows(page));
check("no page reload during sign-in/out/switch, one probe per sign-in", (await page.evaluate(() => window.__e2eSamePage === true)) && headProbes().length === 3);
await signOut(page);
await signIn(page, USER_B);
await waitUntil(() => headProbes().filter((h) => h.email === USER_B).length === 2);
await settled(page);
await page.goto(`${BASE}/trial`);
check("not-listed user: /trial redirects to the dashboard", await redirectsHome(page));
await context.close();

// A network error is not remembered: the next page asks again.
resetWorld();
let failingHeads = 1;
world.head = async (route) => {
  if (failingHeads-- <= 0) return false;
  await route.abort("failed");
  return true;
};
({ context, page } = await open());
await page.goto(`${BASE}/dashboard`);
await waitUntil(() => headProbes().length === 1);
await settled(page);
check("probe network error: menu hidden, no redirect state kept", (await menuLink(page).count()) === 0 && headProbes().length === 1);
await page.getByRole("link", { name: "Vở ghi" }).first().click();
await page.waitForURL("**/notes");
check("after a network error the next page probes again and shows the menu", (await menuShows(page)) && headProbes().length === 2);
await context.close();

// "unknown" (probe still pending) hides the menu but does not redirect.
resetWorld();
world.delay = 3000;
({ context, page } = await open());
await page.goto(`${BASE}/trial`);
// Kept: the probe answers after 3 s (world.delay); the check must look while it is still pending,
// long enough that a wrong redirect would already have happened.
await waitUntil(() => headProbes().length === 1);
await page.waitForTimeout(1500);
check("probe pending: /trial is not redirected, menu hidden", new URL(page.url()).pathname === "/trial" && (await menuLink(page).count()) === 0);
check("probe answers: menu shown, still on /trial", (await menuShows(page)) && new URL(page.url()).pathname === "/trial");
await context.close();

// =============================== Usage log unreadable (usage_available = false) ===============================
const USAGE_NOTICE = "Tạm thời chưa tạo được vụ án mới, bạn vui lòng thử lại sau.";
resetWorld();
world.config = config({ remaining: { cases_today: 0, active_sessions: 2, usage_available: false } });
({ context, page } = await open());
await page.goto(`${BASE}/trial`);
await page.getByTestId("trial-create-blocked").waitFor({ timeout: 20000 });
check("list, usage unavailable: contract notice, create locked, no 'đã tạo đủ', no '0/5'",
  (await page.getByTestId("trial-create-blocked").innerText()).trim() === USAGE_NOTICE
  && (await page.getByRole("button", { name: "Tạo phiên mới" }).isDisabled())
  && !/đã tạo đủ/.test(await page.locator("body").innerText())
  && !(await page.getByTestId("trial-quota").innerText()).includes("0/5"));
await page.goto(`${BASE}/trial/new`);
await page.getByTestId("role-nguoi_xem").waitFor({ timeout: 20000 });
await page.getByTestId("role-nguoi_xem").getByRole("radio").click();
await page.getByRole("radio", { name: /Tội trộm cắp tài sản/ }).click();
check("new, usage unavailable: contract notice, 'Tạo vụ án' locked, no 'đã tạo đủ'",
  (await page.getByTestId("trial-create-blocked").innerText()).trim() === USAGE_NOTICE
  && (await page.getByRole("button", { name: "Tạo vụ án" }).isDisabled())
  && !/đã tạo đủ/.test(await page.locator("body").innerText()));
world.config = config({ remaining: { cases_today: 0, active_sessions: 2 } }); // older backend, no field
await page.goto(`${BASE}/trial/new`);
await page.getByTestId("trial-create-blocked").waitFor({ timeout: 20000 });
check("new, older backend without usage_available and 0 left: 'đã tạo đủ 5 vụ án'", (await page.getByTestId("trial-create-blocked").innerText()).includes("đã tạo đủ 5 vụ án"));
await context.close();

// =============================== /trial/new ===============================
resetWorld();
({ context, page } = await open());
await page.goto(`${BASE}/trial/new`);
await page.getByTestId("role-nguoi_xem").waitFor({ timeout: 20000 });
const radio = (key) => page.getByTestId(`role-${key}`).getByRole("radio");
check("new: Người xem enabled from config.user_roles", await radio("nguoi_xem").isEnabled());
check("new: Người xem card has the contract description and no article pill",
  (await page.getByTestId("role-nguoi_xem").innerText()).includes("Theo dõi trọn một phiên tòa do hệ thống đóng mọi vai")
  && (await page.getByTestId("role-nguoi_xem").getByRole("button", { name: /Xem toàn văn/ }).count()) === 0);
let comingSoon = true;
for (const key of ["bi_cao", "chu_toa", "thu_ky"]) {
  comingSoon = comingSoon && (await radio(key).isDisabled()) && (await page.getByTestId(`role-${key}`).innerText()).includes("Sắp có");
}
check("new: roles not in config are disabled and marked 'Sắp có'", comingSoon);
check("new: KSV and luật sư still enabled with their article pill",
  (await radio("ksv").isEnabled()) && (await page.getByTestId("role-ksv").getByRole("button", { name: /Xem toàn văn/ }).count()) === 1);
await shot(page, "new-desktop");

let createBody = null;
world.create = (route, body) => {
  createBody = body;
  return fulfillSse(route, sseEvent("status", { message: "Đang chuẩn bị hồ sơ pháp lý của vụ án..." })
    + sseEvent("session", { session_id: FAKE, title: "Vụ mẫu" }) + sseEvent("state", baseState()) + sseEvent("done", {}));
};
await radio("nguoi_xem").click();
await page.getByRole("radio", { name: /Tội trộm cắp tài sản/ }).click();
await page.getByRole("radio", { name: "2" }).click();
world.role = "nguoi_xem";
world.state = baseState({ current_step: 1, allowed_actions: ["advance:2"], procedure_note: procedureNote(1) });
await page.getByRole("button", { name: "Tạo vụ án" }).click();
check("new: observer case created, navigated to the hearing", await page.waitForURL(`**/trial/${FAKE}`, { timeout: 15000 }).then(() => true, () => false));
check("new: POST body has exactly the 5 contract fields, user_role nguoi_xem",
  createBody !== null && Object.keys(createBody).sort().join() === "crime_key,has_related_party,user_role,victim_present,witness_count"
  && createBody.user_role === "nguoi_xem" && createBody.witness_count === 2 && createBody.crime_key === "blhs_173");

// Limit refusals.
const createError = page.getByTestId("trial-create-error");
async function tryCreate(status, code, message) {
  world.create = (route) => fulfillError(route, status, code, { message });
  await page.goto(`${BASE}/trial/new`);
  await radio("nguoi_xem").click();
  await page.getByRole("radio", { name: /Tội trộm cắp tài sản/ }).click();
  await page.getByRole("button", { name: "Tạo vụ án" }).click();
  await createError.waitFor({ timeout: 10000 });
  return { text: await createError.innerText(), code: await createError.getAttribute("data-code"), cls: (await createError.getAttribute("class")) ?? "" };
}
const GLOBAL_TEXT = "Hôm nay hệ thống đã tạo đủ số vụ án mô phỏng cho phép (câu mẫu từ máy chủ).";
const globalLimit = await tryCreate(429, "trial_global_daily_limit", GLOBAL_TEXT);
check("new: 429 trial_global_daily_limit shows the server message verbatim, as a notice (not red)",
  globalLimit.text.includes(GLOBAL_TEXT) && globalLimit.code === "trial_global_daily_limit" && !globalLimit.cls.includes("bg-red-50"));
await shot(page, "new-global-limit");
const userLimit = await tryCreate(429, "trial_daily_case_limit", "Mỗi ngày chỉ tạo được tối đa 5 vụ án.");
check("new: 429 trial_daily_case_limit has its own (per-user) wording", userLimit.text.includes("bạn đã tạo đủ") && userLimit.text !== globalLimit.text);
const LOG_TEXT = "Tạm thời chưa tạo được vụ án mới vì hệ thống không kiểm tra được hạn mức (câu mẫu).";
const logDown = await tryCreate(503, "trial_usage_log_unavailable", LOG_TEXT);
check("new: 503 trial_usage_log_unavailable shows the server message, retry stays available",
  logDown.text.includes(LOG_TEXT) && logDown.code === "trial_usage_log_unavailable" && (await page.getByRole("button", { name: "Thử tạo lại" }).isEnabled()));
const generic = await tryCreate(503, "data_unavailable", "internal detail");
check("new: other 503 keeps the generic red error, server text not echoed", !generic.text.includes("internal detail") && generic.cls.includes("bg-red-50"));
await context.close();

world.config = config({ user_roles: ["ksv", "luat_su"] });
({ context, page } = await open());
await page.goto(`${BASE}/trial/new`);
await page.getByTestId("role-nguoi_xem").waitFor({ timeout: 20000 });
check("new: without nguoi_xem in config the card is disabled ('Sắp có')",
  (await radio("nguoi_xem").isDisabled()) && (await page.getByTestId("role-nguoi_xem").innerText()).includes("Sắp có"));
await context.close();

// =============================== Hearing, KSV (existing behaviour) ===============================
resetWorld();
({ context, page } = await open());
await openHearing(page, baseState());
await page.getByTestId("trial-input").fill("a".repeat(299));
check("limits fallback: 299 chars at step 6 blocked", await page.getByTestId("trial-send").isDisabled());
await page.getByTestId("trial-input").fill("a".repeat(300));
check("limits fallback: 300 chars allowed", await page.getByTestId("trial-send").isEnabled());
await openHearing(page, baseState({ text_limits: { min: 50, max: 900 } }));
await page.getByTestId("trial-input").fill("a".repeat(60));
check("server text_limits: 60/900 allowed", (await page.getByTestId("trial-send").isEnabled()) && (await page.getByTestId("trial-counter").innerText()).includes("60/900"));
await page.getByTestId("trial-input").fill("a".repeat(901));
check("server text_limits: 901 blocked", await page.getByTestId("trial-send").isDisabled());
check("KSV: no procedure note", (await page.getByTestId("trial-procedure-note").count()) === 0);

// 409 version mismatch.
await openHearing(page, baseState());
await page.getByTestId("trial-input").fill("a".repeat(300));
let turnBody = null;
world.turn = (route, body) => {
  turnBody = body;
  world.state = baseState({ version: 11 });
  return fulfillError(route, 409, "trial_version_mismatch", { state: world.state });
};
let detailGets = world.requests.filter((r) => r.method === "GET" && r.path.endsWith(FAKE)).length;
await page.getByTestId("trial-send").click();
await page.getByTestId("trial-soft-notice").waitFor({ timeout: 10000 });
check("409: exact body, state re-read, soft notice, draft kept",
  turnBody.expected_version === 10 && Object.keys(turnBody).sort().join() === "action,expected_step,expected_version,text"
  && world.requests.filter((r) => r.method === "GET" && r.path.endsWith(FAKE)).length > detailGets
  && (await page.getByTestId("trial-input").inputValue()).length === 300);

// Step 5: addressee and 1500.
await openHearing(page, baseState({ current_step: 5, allowed_actions: ["speak:BI_CAO|BI_HAI", "end_slot"], text_limits: { min: 1, max: 1500 } }));
await page.getByTestId("trial-input").fill("b".repeat(1501));
check("step 5: addressee select, 1501 chars blocked", (await page.getByLabel("Hỏi:").count()) === 1 && (await page.getByTestId("trial-send").isDisabled()));

// Names: panel anonymised, transcript full.
const aside = page.locator('aside[aria-label="Hồ sơ vụ án"]');
const panelText = await aside.innerText();
check("panel: abbreviated names from case_file", panelText.includes(SHORT.BI_CAO) && panelText.includes(SHORT.BI_HAI));
check("panel: no full lay names", !panelText.includes(FULL.BI_CAO) && !panelText.includes(FULL.BI_HAI));
await aside.getByRole("tab", { name: "Lời khai" }).click();
const statements = await aside.innerText();
check("panel statements: names via display_names", statements.includes(`Bị cáo ${SHORT.BI_CAO}`) && statements.includes(`Người làm chứng ${SHORT.NLC_1}`) && !statements.includes(FULL.NLC_1));
check("transcript: full names", (await page.locator('ol[aria-label="Diễn biến phiên tòa"]').innerText()).includes(FULL.BI_CAO));

// Structured text.
const longBubble = page.locator('[data-testid="trial-ai-utterance"]').last();
check("long utterance: reading layout, 3-item list, bold lead",
  (await longBubble.locator("[data-long]").count()) === 1 && (await longBubble.locator('ul[data-trial-text="list"] li').count()) === 3
  && (await longBubble.locator('[data-trial-text="lead"]').first().innerText()).trim() === "Về hành vi phạm tội:");
const htmlBubble = page.locator('[data-seq="25"]');
check("HTML characters shown literally", (await htmlBubble.innerText()).includes("<b>không đậm</b>") && (await htmlBubble.locator("b, script").count()) === 0);
await aside.getByRole("tab", { name: "Cáo trạng" }).click();
check("indictment in panel: 4 headings + evidence list",
  (await aside.locator('[data-trial-text="heading"]').count()) === 4 && (await aside.locator('[data-trial-text="list"] li').count()) === 2);

// Expanded panel.
await page.getByRole("button", { name: "Mở rộng hồ sơ vụ án" }).click();
const sheet = page.getByTestId("trial-casefile-expanded");
const sheetBox = await sheet.boundingBox();
check(`expanded panel ~720px (${Math.round(sheetBox.width)})`, sheetBox.width >= 700 && sheetBox.width <= 730);
check("expanded panel keeps the tab", (await sheet.getByRole("tab", { name: "Cáo trạng" }).getAttribute("aria-selected")) === "true");
await page.keyboard.press("Escape");
check("expanded panel: Esc closes, focus returns", (await sheet.count()) === 0 && (await page.evaluate(() => document.activeElement?.getAttribute("aria-label"))) === "Mở rộng hồ sơ vụ án");

// Scrolling and "Có lời mới".
world.utterances = makeUtterances(40);
await openHearing(page, baseState({ current_step: 5, awaiting: "ai", allowed_actions: ["continue"] }));
let info = await scrollInfo(page);
check("load: at bottom, latest visible", info.distance <= 2 && info.latestVisible);
let nextSeq = 100;
world.turn = (route) => {
  const added = [aiUtt(nextSeq++), aiUtt(nextSeq++)];
  world.utterances.push(...added);
  world.state = baseState({ current_step: 5, awaiting: "ai", allowed_actions: ["continue"], version: world.state.version + 1 });
  return fulfillSse(route, added.map((u) => sseEvent("utterance", u)).join("") + sseEvent("state", world.state) + sseEvent("done", {}));
};
// The turn adds two lines; the second one is the newest.
const followedSeq = String(nextSeq + 1);
await page.getByRole("button", { name: "Tiếp tục" }).click();
// Wait for exactly what the check asserts: the turn's last line is rendered and the transcript sits
// at its bottom with no "Có lời mới" button. On timeout the check below reports the actual state.
await page.waitForFunction((seq) => {
  const items = document.querySelectorAll("[data-seq]");
  const last = items[items.length - 1];
  const dock = document.querySelector('[data-testid="trial-composer-dock"]');
  let container = dock?.parentElement ?? null;
  while (container && !/(auto|scroll)/.test(getComputedStyle(container).overflowY)) container = container.parentElement;
  return last?.getAttribute("data-seq") === seq && container !== null
    && container.scrollHeight - container.scrollTop - container.clientHeight <= 2
    && document.querySelector('[data-testid="trial-new-below"]') === null;
}, followedSeq, { timeout: 5000 }).catch(() => {});
info = await scrollInfo(page);
check("at bottom: new lines followed", info.distance <= 2 && info.latestVisible && (await page.getByTestId("trial-new-below").count()) === 0);
await page.evaluate(() => document.querySelector("[data-seq]").scrollIntoView({ block: "start" }));
await scrollSettled(page);
const topBefore = (await scrollInfo(page)).top;
const heldSeq = String(nextSeq + 1);
await page.getByRole("button", { name: "Tiếp tục" }).click();
// The turn's lines are rendered and the "Có lời mới" button is up (what the check asserts).
await page.waitForFunction((seq) => {
  const items = document.querySelectorAll("[data-seq]");
  return items[items.length - 1]?.getAttribute("data-seq") === seq && document.querySelector('[data-testid="trial-new-below"]') !== null;
}, heldSeq, { timeout: 5000 }).catch(() => {});
info = await scrollInfo(page);
check("scrolled up: not pulled down, 'Có lời mới' shown", Math.abs(info.top - topBefore) < 5 && (await page.getByTestId("trial-new-below").isVisible()));
await page.getByTestId("trial-new-below").click();
await page.getByTestId("trial-new-below").waitFor({ state: "detached", timeout: 5000 }).catch(() => {});
await scrollSettled(page);
info = await scrollInfo(page);
check("'Có lời mới': back at bottom, button gone", info.distance <= 2 && info.latestVisible && (await page.getByTestId("trial-new-below").count()) === 0);

// Who left the bottom: only a reader scrolling up, never a scroll event the app caused itself.
// Regression (measured flake): the dock resized at the start of a turn, scrollToLatest scrolled down
// 8 px, and that scroll event was handled only after the two new lines had made the content 209 px
// taller; the distance read "far from the bottom" and the lines were not followed. Replayed here
// deterministically: when the new lines enter the DOM, scroll down 8 px and deliver the scroll event.
const turnLines = async (page) => {
  const seq = String(nextSeq + 1);
  await page.getByRole("button", { name: "Tiếp tục" }).click();
  // The new lines are in, then either followed (at the bottom) or "Có lời mới" is up.
  await page.waitForFunction((last) => {
    const items = document.querySelectorAll("[data-seq]");
    if (items[items.length - 1]?.getAttribute("data-seq") !== last) return false;
    const dock = document.querySelector('[data-testid="trial-composer-dock"]');
    let container = dock.parentElement;
    while (container && !/(auto|scroll)/.test(getComputedStyle(container).overflowY)) container = container.parentElement;
    return container.scrollHeight - container.scrollTop - container.clientHeight <= 2 || document.querySelector('[data-testid="trial-new-below"]') !== null;
  }, seq, { timeout: 5000 }).catch(() => {});
  return { ...(await scrollInfo(page)), newBelow: await page.getByTestId("trial-new-below").count() };
};
const linesFollowed = (r) => r.distance <= 2 && r.latestVisible && r.newBelow === 0;
const openScrollHearing = (page) => {
  world.utterances = makeUtterances(40);
  return openHearing(page, baseState({ current_step: 5, awaiting: "ai", allowed_actions: ["continue"] }));
};
await openScrollHearing(page);
await page.evaluate(() => {
  const dock = document.querySelector('[data-testid="trial-composer-dock"]');
  let container = dock.parentElement;
  while (container && !/(auto|scroll)/.test(getComputedStyle(container).overflowY)) container = container.parentElement;
  const list = document.querySelector("[data-seq]").parentElement;
  const observer = new MutationObserver(() => {
    observer.disconnect();
    container.scrollTop += 8;
    container.dispatchEvent(new Event("scroll"));
    window.__e2eLateScroll = container.scrollHeight - container.scrollTop - container.clientHeight;
  });
  observer.observe(list, { childList: true });
});
info = await turnLines(page);
const lateDistance = await page.evaluate(() => window.__e2eLateScroll);
check(`late app scroll event (distance ${lateDistance}px when handled): new lines still followed`, lateDistance > 80 && linesFollowed(info));

// A reader who really scrolls up (wheel, touch, keys, scrollbar) is not pulled down and sees
// "Có lời mới"; back at the bottom, the next lines are followed again and the button is gone.
async function scrollAwayAndBack(page, method, scrollUp) {
  await openScrollHearing(page);
  await scrollUp(page);
  await scrollSettled(page);
  const before = await scrollInfo(page);
  const held = await turnLines(page);
  check(`reader scrolled up (${method}, ${before.distance}px from the bottom): not pulled down, 'Có lời mới' shown`,
    before.distance > 80 && Math.abs(held.top - before.top) < 5 && held.newBelow === 1);
  const box = await page.locator("[data-seq]").first().boundingBox();
  await page.mouse.move(box.x + 20, 300);
  await page.mouse.wheel(0, 20000);
  await scrollSettled(page);
  check(`reader back at the bottom (${method}): 'Có lời mới' gone`, (await page.getByTestId("trial-new-below").count()) === 0);
  check(`reader back at the bottom (${method}): next lines followed`, linesFollowed(await turnLines(page)));
}
const transcriptPoint = async (page) => {
  const box = await page.locator("[data-seq]").last().boundingBox();
  return { x: Math.round(box.x + 20), y: Math.round(box.y + box.height / 2) };
};
await scrollAwayAndBack(page, "wheel", async (p) => {
  const point = await transcriptPoint(p);
  await p.mouse.move(point.x, point.y);
  await p.mouse.wheel(0, -600);
});
await scrollAwayAndBack(page, "keys PageUp/ArrowUp", async (p) => {
  await p.locator("[data-seq]").last().click();
  await p.keyboard.press("PageUp");
  await p.keyboard.press("ArrowUp");
});
const touchScrollUp = async (p) => {
  const point = await transcriptPoint(p);
  const cdp = await p.context().newCDPSession(p);
  await cdp.send("Input.synthesizeScrollGesture", { x: point.x, y: Math.max(point.y - 200, 150), yDistance: 500, gestureSourceType: "touch", speed: 2000 });
  await cdp.detach();
};
await scrollAwayAndBack(page, "touch", touchScrollUp);
await context.close();
{
  const phone = await open({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  await scrollAwayAndBack(phone.page, "touch 390px", touchScrollUp);
  await phone.context.close();
}
{
  // Playwright hides scrollbars by default; this browser keeps them so the thumb can be dragged
  // (macOS overlay scrollbar: grabbed at the right edge of the scroll container).
  const barsBrowser = await chromium.launch({ ignoreDefaultArgs: ["--hide-scrollbars"] });
  const bars = await newPage(barsBrowser, { consoleBucket: consoleMessages });
  await scrollAwayAndBack(bars.page, "scrollbar drag", async (p) => {
    const box = await p.evaluate(() => {
      const dock = document.querySelector('[data-testid="trial-composer-dock"]');
      let container = dock.parentElement;
      while (container && !/(auto|scroll)/.test(getComputedStyle(container).overflowY)) container = container.parentElement;
      const rect = container.getBoundingClientRect();
      return { x: rect.right - Math.max((container.offsetWidth - container.clientWidth) / 2, 5), bottom: rect.bottom };
    });
    await p.mouse.move(box.x, box.bottom - 40);
    await p.mouse.down();
    await p.mouse.move(box.x, box.bottom - 190, { steps: 8 });
    await p.mouse.up();
  });
  await barsBrowser.close();
}
({ context, page } = await open());

// Guard fuse, no automatic continue, stream error.
world.utterances = makeUtterances();
await openHearing(page, baseState({ awaiting: "ai", allowed_actions: ["continue"] }));
world.turn = (route) => {
  world.state = baseState({ awaiting: "ai", allowed_actions: [] });
  return fulfillError(route, 409, "trial_guard_exhausted", { state: world.state });
};
await page.getByRole("button", { name: "Tiếp tục" }).click();
await page.getByTestId("trial-guard-exhausted").waitFor({ timeout: 10000 });
check("guard fuse: only Bỏ/Xóa phiên", (await page.getByRole("button", { name: "Tiếp tục" }).count()) === 0 && (await page.getByRole("button", { name: "Bỏ phiên" }).count()) >= 1);
let posts = 0;
world.turn = (route) => {
  posts++;
  return route.fulfill({ status: 500, body: "{}" });
};
await openHearing(page, baseState({ awaiting: "ai", allowed_actions: ["continue"] }));
// Kept: observation window for a POST that must NOT be sent on load (openHearing already waited
// for the page to be quiet).
await page.waitForTimeout(1500);
check("no automatic continue on load", posts === 0);
world.turn = (route) => fulfillSse(route, sseEvent("status", { message: "x" }) + sseEvent("error", { message: "Xin lỗi, đã có lỗi" }));
await page.getByRole("button", { name: "Tiếp tục" }).click();
check("stream error: red box", await page.getByTestId("trial-error").waitFor({ timeout: 10000 }).then(() => true, () => false));

// Finished.
await openHearing(page, baseState({ current_step: 11, status: "completed", awaiting: "none", allowed_actions: [] }));
info = await scrollInfo(page);
const barBox = await page.getByTestId("trial-finished").boundingBox();
check(`finished: one-line bar (${Math.round(barBox.height)}px, dock ${info.dockH}px), latest not covered`, barBox.height <= 60 && info.dockH <= 90 && info.latestVisible);
check("finished: Xem biên bản, nowhere to show a verdict",
  (await page.getByRole("link", { name: "Xem biên bản" }).count()) >= 1 && !/kết quả nghị án|quyết định nghị án/i.test(await page.locator("body").innerText()));
await context.close();

// =============================== Hearing, Người xem ===============================
resetWorld();
world.role = "nguoi_xem";
({ context, page } = await open());
await installStreamingTurn(context);
await openHearing(page, baseState({ current_step: 5, step_title: "Kiểm sát viên và luật sư xét hỏi", allowed_actions: ["advance:6"], version: 30, procedure_note: procedureNote(5, false) }));
const note = page.getByTestId("trial-procedure-note");
const noteHeader = note.getByRole("button", { name: /Chú giải thủ tục/ });
check("observer: no input, no send, no end-slot", (await page.getByTestId("trial-input").count()) === 0 && (await page.getByTestId("trial-send").count()) === 0
  && (await page.getByTestId("trial-end-slot").count()) === 0 && (await page.locator("textarea").count()) === 0);
check("observer: header says 'Vai của bạn: Người xem'", (await page.getByText("Vai của bạn: Người xem").count()) === 1);
check("observer: note of the current step open by default, text and BLTTHS pills",
  (await noteHeader.getAttribute("aria-expanded")) === "true" && (await note.innerText()).includes("Chú giải mẫu cho bước 5")
  && (await note.getByRole("button", { name: /Xem toàn văn Điều 307/ }).count()) === 1);
const draftLabel = (scope) => scope.getByText("Bản nháp, đang chờ nhóm luật duyệt").filter({ visible: true });
check("observer: reviewed=false shows 'Bản nháp, đang chờ nhóm luật duyệt'", (await draftLabel(note).count()) === 1);
check("observer: 'Sang bước tiếp theo' with the next step title",
  (await page.getByTestId("trial-advance").isEnabled()) && (await page.getByTestId("trial-composer-dock").innerText()).includes("Tiếp theo: Kiểm sát viên luận tội"));
check("observer: no 'Tiếp tục xem' in advance mode", (await page.getByRole("button", { name: "Tiếp tục xem" }).count()) === 0);
await shot(page, "observer-desktop");
await noteHeader.click();
check("observer: note collapses", (await noteHeader.getAttribute("aria-expanded")) === "false" && (await page.getByTestId("trial-procedure-note-body").count()) === 0);

// A long AI turn: progress with the server status and elapsed time, button locked.
const nextState = baseState({ current_step: 6, step_title: "Kiểm sát viên luận tội", allowed_actions: ["advance:7"], version: 31, procedure_note: procedureNote(6, false) });
await page.evaluate(({ utterance, state }) => {
  window.__e2eTurn = [
    { delay: 200, event: "status", data: { message: "Kiểm sát viên luận tội..." } },
    { delay: 2600, event: "utterance", data: utterance },
    { delay: 100, event: "state", data: state },
    { event: "done", data: {} }
  ];
}, { utterance: utt(200, 6, "KSV", "Bản luận tội mẫu."), state: nextState });
world.state = nextState;
await page.getByTestId("trial-advance").click();
const progress = page.getByTestId("trial-observer-progress");
// The progress shows the server status and at least 1 elapsed second (the clock is what is checked).
await page.waitForFunction(() => {
  const text = document.querySelector('[data-testid="trial-observer-progress"]')?.innerText ?? "";
  return text.includes("Kiểm sát viên luận tội...") && /\b[1-9]\d*s\b/.test(text);
}, null, { timeout: 5000 }).catch(() => {});
check("observer turn running: progress shows the status line and elapsed seconds",
  (await progress.isVisible()) && (await progress.innerText()).includes("Kiểm sát viên luận tội...") && /\b[1-9]\d*s\b/.test(await progress.innerText()));
check("observer turn running: button locked, no advance button",
  (await page.getByTestId("trial-observer-busy-button").isDisabled()) && (await page.getByTestId("trial-advance").count()) === 0);
await shot(page, "observer-progress-desktop");
await page.getByTestId("trial-advance").waitFor({ timeout: 10000 });
const sentAdvance = (await page.evaluate(() => window.__e2eTurnBodies))[0];
check("observer advance: exact body {expected_step, expected_version, action, target_step}",
  JSON.stringify(sentAdvance) === JSON.stringify({ expected_step: 5, expected_version: 30, action: "advance", target_step: 6 }));
check("observer: new step's note opens by default (step 5 had been collapsed)",
  (await noteHeader.getAttribute("aria-expanded")) === "true" && (await note.innerText()).includes("Chú giải mẫu cho bước 6"));
info = await scrollInfo(page);
check("observer: the taller dock (note reopened) does not cover the newest utterance",
  info.distance <= 2 && info.latestVisible && (await page.getByTestId("trial-new-below").count()) === 0);
await page.evaluate(() => { window.__e2eTurn = undefined; });

// Reviewed note: no draft label.
await openHearing(page, baseState({ current_step: 7, allowed_actions: ["advance:8"], procedure_note: procedureNote(7, true) }));
check("observer: reviewed=true has no draft label", (await note.getByText("Bản nháp, đang chờ nhóm luật duyệt").count()) === 0);

// Paused: "Tiếp tục xem" sends continue only.
await openHearing(page, baseState({ current_step: 8, awaiting: "ai", allowed_actions: ["continue"], version: 40, procedure_note: procedureNote(8) }));
let continueBody = null;
world.turn = (route, body) => {
  continueBody = body;
  world.state = baseState({ current_step: 8, allowed_actions: ["advance:9"], version: 41, procedure_note: procedureNote(8) });
  return fulfillSse(route, sseEvent("utterance", utt(300, 8, "LUAT_SU", "Lời đối đáp mẫu.")) + sseEvent("state", world.state) + sseEvent("done", {}));
};
check("observer paused: 'Tiếp tục xem' and the note", (await page.getByRole("button", { name: "Tiếp tục xem" }).isEnabled()) && (await note.count()) === 1);
await page.getByRole("button", { name: "Tiếp tục xem" }).click();
await page.getByTestId("trial-advance").waitFor({ timeout: 10000 });
check("observer continue: exact body", JSON.stringify(continueBody) === JSON.stringify({ expected_step: 8, expected_version: 40, action: "continue" }));

// 409 on advance re-syncs.
world.turn = (route) => {
  world.state = baseState({ current_step: 9, allowed_actions: ["advance:10"], version: 45, procedure_note: procedureNote(9) });
  return fulfillError(route, 409, "trial_version_mismatch", { state: world.state });
};
await page.getByTestId("trial-advance").click();
await page.getByTestId("trial-soft-notice").waitFor({ timeout: 10000 });
check("observer 409: soft notice, state adopted (note of step 9)", (await note.innerText()).includes("Chú giải mẫu cho bước 9"));

// Guard fuse and the end of the hearing.
await openHearing(page, baseState({ current_step: 9, awaiting: "ai", allowed_actions: [], procedure_note: procedureNote(9) }));
check("observer guard fuse: Bỏ/Xóa only", (await page.getByTestId("trial-guard-exhausted").isVisible()) && (await page.getByRole("button", { name: /Tiếp tục/ }).count()) === 0);
await openHearing(page, baseState({ current_step: 11, status: "completed", awaiting: "none", allowed_actions: [], procedure_note: procedureNote(11) }));
check("observer completed: finished bar with Xem biên bản", (await page.getByTestId("trial-finished").isVisible()) && (await page.getByRole("link", { name: "Xem biên bản" }).count()) >= 1);
await context.close();

// Observer on a phone: the dock with an open note must leave the transcript readable.
for (const width of [320, 390]) {
  ({ context, page } = await open({ viewport: { width, height: 800 }, isMobile: true, hasTouch: true }));
  await openHearing(page, baseState({ current_step: 5, allowed_actions: ["advance:6"], procedure_note: procedureNote(5, false) }), "nguoi_xem");
  info = await scrollInfo(page);
  check(`observer ${width}px: dock with open note ≤ 55% of the screen (${info.dockH}px), no page overflow`, info.dockH <= 440 && (await noPageOverflow(page)));
  check(`observer ${width}px: draft label visible in the open note`, (await draftLabel(page.getByTestId("trial-procedure-note")).count()) === 1);
  if (width === 390) await shot(page, "observer-mobile");
  await context.close();
}

// =============================== 5 tabs at 320 / 390 / 1440 ===============================
resetWorld();
for (const width of [320, 390, 1440]) {
  ({ context, page } = await open({ viewport: { width, height: 800 }, ...(width < 500 ? { isMobile: true, hasTouch: true } : {}) }));
  await openHearing(page, baseState());
  if (width < 1024) await page.getByRole("button", { name: "Hồ sơ vụ án" }).click();
  const scope = width < 1024 ? page.getByRole("dialog", { name: "Hồ sơ vụ án" }) : page.locator('aside[aria-label="Hồ sơ vụ án"]');
  const tablist = scope.getByRole("tablist");
  const listBox = await tablist.boundingBox();
  const tabs = await tablist.getByRole("tab").all();
  let allIn = tabs.length === 5;
  for (const tab of tabs) {
    const box = await tab.boundingBox();
    allIn = allIn && (await tab.isVisible()) && box.x >= listBox.x - 1 && box.x + box.width <= listBox.x + listBox.width + 1;
  }
  check(`${width}px: all 5 tabs visible, no horizontal scroll`, allIn && (await tablist.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)));
  if (width < 1024) {
    await page.keyboard.press("Escape");
    check(`${width}px: drawer closes on Esc, no page overflow`, (await page.getByRole("dialog").count()) === 0 && (await noPageOverflow(page)));
  } else {
    const asideBox = await page.locator('aside[aria-label="Hồ sơ vụ án"]').boundingBox();
    check(`1440px: side panel ${Math.round(asideBox.width)}px (380-420)`, asideBox.width >= 380 && asideBox.width <= 420);
  }
  await context.close();
}

// =============================== Final turn: record summary wait released after 15s ===============================
resetWorld();
({ context, page } = await open());
await installStreamingTurn(context);
await openHearing(page, baseState({ current_step: 10, allowed_actions: ["advance:11"] }));
await page.evaluate((utterance) => {
  window.__e2eTurn = [
    { event: "status", data: { message: "Tuyên án..." } },
    { event: "utterance", data: utterance },
    { event: "status", data: { message: "Đang lập biên bản..." } },
    { delay: 40000, event: "done", data: {} }
  ];
}, aiUtt(500, 11, "Lời tuyên án mẫu."));
// From now on GET already returns the session as completed.
world.state = baseState({ current_step: 11, status: "completed", awaiting: "none", allowed_actions: [], version: 99 });
const t0 = Date.now();
await page.getByTestId("trial-advance").click();
await page.waitForFunction(() => document.querySelector('[data-testid="trial-composer-locked"]')?.innerText.includes("Đang lập biên bản"), null, { timeout: 10000 }).catch(() => {});
check("record wait: 'Đang lập biên bản' shown", (await page.getByTestId("trial-composer-locked").innerText()).includes("Đang lập biên bản"));
await page.getByTestId("trial-finished").waitFor({ timeout: 20000 });
const waited = (Date.now() - t0) / 1000;
check(`record wait: released after ${waited.toFixed(1)}s (≤ 16.5s)`, waited <= 16.5 && (await page.getByRole("link", { name: "Xem biên bản" }).count()) >= 1);
await context.close();

// =============================== Record and print ===============================
for (const role of ["ksv", "nguoi_xem"]) {
  resetWorld();
  world.role = role;
  ({ context, page } = await open({ permissions: ["clipboard-read", "clipboard-write"] }));
  await page.goto(`${BASE}/trial/${FAKE}/record`);
  await page.getByTestId("trial-record").waitFor({ timeout: 20000 });
  const article = page.getByTestId("trial-record");
  const order = await article.evaluate((el) => [...el.querySelectorAll("p, h2, h3")].filter((n) => n.innerText.trim()).map((n) => n.dataset.testid ?? n.closest("[data-testid]")?.dataset.testid ?? ""));
  if (role === "nguoi_xem") {
    const preamble = page.getByTestId("record-preamble");
    check("record (observer): preamble line shown verbatim", (await preamble.innerText()).trim() === OBSERVER_PREAMBLE);
    check("record (observer): preamble right after the first disclaimer, before the form", order[0] === "record-disclaimer" && order[1] === "record-preamble");
    await shot(page, "record-observer-desktop");
  } else {
    check("record (KSV): no preamble", (await page.getByTestId("record-preamble").count()) === 0);
  }
  check(`record (${role}): disclaimer first and last`, (await page.getByTestId("record-disclaimer").count()) === 2 && order[0] === "record-disclaimer" && order[order.length - 1] === "record-disclaimer");
  check(`record (${role}): blanks, content labels, appendix`,
    (await page.getByTestId("record-blank").count()) >= 3
    && (await page.getByTestId("record-content-label").allInnerTexts()).join() === "Nguyên văn,Tóm tắt,Nguyên văn,Nguyên văn"
    && (await page.getByTestId("record-appendix").innerText()).includes("PHỤ LỤC (ngoài Mẫu số 22-HS)"));
  await page.getByRole("button", { name: "Sao chép văn bản" }).click();
  check(`record (${role}): copy gives exactly the server text`, await clipboardIs(page, recordText({ observer: role === "nguoi_xem" })));
  await page.emulateMedia({ media: "print" });
  check(`record (${role}): print hides banner, buttons and app chrome, keeps the preamble/disclaimers`,
    !(await page.getByTestId("trial-banner").isVisible()) && !(await page.getByRole("button", { name: "In / lưu PDF" }).isVisible())
    && !(await page.locator('button[title="Đăng xuất"]').isVisible()) && (await page.getByTestId("record-disclaimer").first().isVisible())
    && (role === "ksv" || (await page.getByTestId("record-preamble").isVisible())));
  await context.close();
}

// =============================== Thư ký (clerk, contract 5.2, 3.7-3.10) ===============================
const CLERK_MARK = "Ghi chép mẫu số";
const clerkState = (o = {}) => baseState({
  current_step: 1, step_title: "Thư ký báo cáo sự có mặt", allowed_actions: ["speak"], version: 1, text_limits: { min: 100, max: 3000 },
  clerk_prompt: clerkPrompt(1), clerk_report: clerkReport(), ...o
});
const clerkStep = (step, o = {}) => clerkState({ current_step: step, step_title: `Bước ${step}`, allowed_actions: [`advance:${step + 1}`], version: 20 + step, text_limits: null, clerk_report: null, clerk_prompt: clerkPrompt(step), ...o });
const clerkDone = (o = {}) => clerkStep(11, { status: "completed", awaiting: "none", allowed_actions: [], ...o });
const notesPuts = () => world.clerkBodies.filter((b) => b.method === "PUT" && b.path === "/notes");
const notesGets = () => world.requests.filter((r) => r.method === "GET" && r.path.endsWith("/notes")).length;
const notesStatus = (scope) => scope.getByTestId("trial-notes-status");
const waitStatus = (scope, status, timeout = 6000) =>
  scope.locator(`[data-testid="trial-notes-status"][data-status="${status}"]`).waitFor({ timeout }).then(() => true, () => false);
// Confirm dialogs ("Chốt biên bản?") answer `dialogAnswer`; beforeunload is always accepted so a
// navigation never hangs on unsaved text.
let dialogAnswer = true;
// The text of every dialog shown, in order (the confirm wording is part of some checks).
const dialogMessages = [];
const answerDialogs = (page) => page.on("dialog", (dialog) => {
  dialogMessages.push(dialog.message());
  return dialog.type() === "confirm" && !dialogAnswer ? dialog.dismiss() : dialog.accept();
});

// /trial/new: the card is selectable once thu_ky is in config.user_roles, and the case is created.
resetWorld();
world.config = config({ user_roles: ["ksv", "luat_su", "nguoi_xem", "thu_ky"] });
({ context, page } = await open());
await page.goto(`${BASE}/trial/new`);
await page.getByTestId("role-thu_ky").waitFor({ timeout: 20000 });
const clerkCard = page.getByTestId("role-thu_ky");
check("clerk new: card enabled with the contract description, pills Điều 47 and 258, no 'Sắp có'",
  (await clerkCard.getByRole("radio").isEnabled()) && (await clerkCard.innerText()).includes("Báo cáo sự có mặt, ghi chép và tự viết biên bản phiên tòa")
  && (await clerkCard.getByRole("button", { name: "Xem toàn văn Điều 47" }).count()) === 1
  && (await clerkCard.getByRole("button", { name: "Xem toàn văn Điều 258 BLTTHS" }).count()) === 1 && !(await clerkCard.innerText()).includes("Sắp có"));
check("clerk new: Bị cáo and Chủ tọa still 'Sắp có'", (await page.getByTestId("role-bi_cao").getByRole("radio").isDisabled()) && (await page.getByTestId("role-chu_toa").getByRole("radio").isDisabled()));
let clerkCreateBody = null;
world.create = (route, body) => {
  clerkCreateBody = body;
  return fulfillSse(route, sseEvent("status", { message: "Đang dựng hồ sơ vụ án giả định..." }) + sseEvent("session", { session_id: FAKE, title: "Vụ mẫu" })
    + sseEvent("state", clerkState()) + sseEvent("done", {}));
};
await clerkCard.getByRole("radio").click();
await page.getByRole("radio", { name: /Tội trộm cắp tài sản/ }).click();
await shot(page, "clerk-new-desktop");
world.role = "thu_ky";
world.state = clerkState();
await page.getByRole("button", { name: "Tạo vụ án" }).click();
check("clerk new: created, navigated to the hearing", await page.waitForURL(`**/trial/${FAKE}`, { timeout: 15000 }).then(() => true, () => false));
check("clerk new: POST body has exactly the 5 fields, user_role thu_ky",
  clerkCreateBody !== null && Object.keys(clerkCreateBody).sort().join() === "crime_key,has_related_party,user_role,victim_present,witness_count" && clerkCreateBody.user_role === "thu_ky");

// Step 1: the report, prefilled, with the attendance list and the 100-3000 counter.
await page.getByTestId("trial-input").waitFor({ timeout: 20000 });
await page.waitForFunction((text) => document.querySelector('[data-testid="trial-input"]')?.value === text, CLERK_PREFILL, { timeout: 5000 }).catch(() => {});
const reportBox = page.getByTestId("trial-input");
check("clerk step 1: textarea prefilled with clerk_report.prefill", (await reportBox.inputValue()) === CLERK_PREFILL);
check("clerk step 1: header 'Vai của bạn: Thư ký phiên tòa', attendance list with one 'Vắng mặt'",
  (await page.getByText("Vai của bạn: Thư ký phiên tòa").count()) === 1 && (await page.getByTestId("trial-attendance").innerText()).includes(FULL.BI_HAI)
  && (await page.getByTestId("trial-attendance").getByText("Vắng mặt", { exact: true }).count()) === 1);
check("clerk step 1: counter shows the server limits (/3.000, tối thiểu 100), no end-slot",
  /\/3\.000 ký tự · tối thiểu 100/.test(await page.getByTestId("trial-counter").innerText()) && (await page.getByTestId("trial-end-slot").count()) === 0);
await shot(page, "clerk-step1-desktop");
await reportBox.fill("a".repeat(99));
const sendBlocked99 = await page.getByTestId("trial-send").isDisabled();
await reportBox.fill("a".repeat(3001));
check("clerk step 1: 99 and 3001 characters blocked", sendBlocked99 && (await page.getByTestId("trial-send").isDisabled()));
await page.getByTestId("trial-clerk-refill").click();
check("clerk step 1: 'Điền lại lời mẫu' restores the template", (await reportBox.inputValue()) === CLERK_PREFILL && (await page.getByTestId("trial-send").isEnabled()));
let reportBody = null;
world.turn = (route, body) => {
  reportBody = body;
  world.state = clerkState({ allowed_actions: ["advance:2"], version: 2, text_limits: null, clerk_report: null });
  return fulfillSse(route, sseEvent("utterance", utt(2, 1, "THU_KY", body.text, { is_user: true, kind: "speech" })) + sseEvent("state", world.state) + sseEvent("done", {}));
};
await page.getByTestId("trial-send").click();
await page.getByTestId("trial-advance").waitFor({ timeout: 10000 });
check("clerk step 1: 'Báo cáo' sends exactly {expected_step 1, expected_version 1, action speak, text}",
  JSON.stringify(reportBody) === JSON.stringify({ expected_step: 1, expected_version: 1, action: "speak", text: CLERK_PREFILL }));
check("clerk after the report: no input left, only 'Sang bước tiếp theo'", (await page.getByTestId("trial-input").count()) === 0 && (await page.getByTestId("trial-send").count()) === 0);
check("clerk: notes read once with GET /notes when the session opened", notesGets() === 1);
await context.close();

// Notes: loaded on open, prompt labelled neutrally, autosave after 2 s of quiet, one PUT, reload keeps them.
resetWorld();
world.role = "thu_ky";
world.clerk.notes = `${CLERK_MARK} 1: Chủ tọa khai mạc phiên tòa.`;
world.clerk.notesUpdatedAt = "2026-10-29T01:05:00.000000+00:00";
({ context, page } = await open());
answerDialogs(page);
await openHearing(page, clerkStep(4));
const sidePanel = page.locator('aside[aria-label="Ghi chép và hồ sơ vụ án"]');
const notesBox = sidePanel.getByTestId("trial-notes-input");
await notesBox.waitFor({ timeout: 10000 });
await page.waitForFunction(() => !document.querySelector('aside [data-testid="trial-notes-input"]')?.disabled, null, { timeout: 10000 });
check("clerk notes: GET /notes text shown, 'Đã lưu lúc' from updated_at", (await notesBox.inputValue()) === world.clerk.notes && /Đã lưu lúc \d{2}:\d{2}/.test(await notesStatus(sidePanel).innerText()));
const promptCard = sidePanel.getByTestId("trial-clerk-prompt");
check("clerk notes: 'Gợi ý ghi chép' with the step prompt, no 'đang chờ nhóm luật duyệt' label anywhere",
  (await promptCard.innerText()).includes("Gợi ý ghi chép") && (await promptCard.innerText()).includes("Câu nhắc ghi chép mẫu cho bước 4")
  && !/đang chờ nhóm luật duyệt/.test(await page.locator("body").innerText()));
check("clerk step 4: observer-style controls (advance only, no input, no procedure note)",
  (await page.getByTestId("trial-advance").isEnabled()) && (await page.getByTestId("trial-input").count()) === 0 && (await page.getByTestId("trial-procedure-note").count()) === 0);
check("clerk side panel: 'Ghi chép' tab first and selected, case file one click away",
  (await sidePanel.getByRole("tab", { name: "Ghi chép" }).getAttribute("aria-selected")) === "true" && (await sidePanel.getByRole("tab", { name: "Hồ sơ vụ án" }).count()) === 1);
await shot(page, "clerk-notes-desktop");
await notesBox.click();
await page.keyboard.press("End");
await notesBox.pressSequentially(" Thêm.", { delay: 120 });
// Kept: debounce check. 1.2 s after the last key is inside the 2 s quiet period: no PUT yet.
await page.waitForTimeout(1200);
const putsWhileTyping = notesPuts().length;
const savingShown = await waitStatus(sidePanel, "pending", 500);
// Kept: debounce check. Past the 2 s quiet period, and long enough that a second PUT would show.
await page.waitForTimeout(2200);
const typed = `${CLERK_MARK} 1: Chủ tọa khai mạc phiên tòa. Thêm.`;
check(`clerk notes: no PUT while typing (${putsWhileTyping}), 'Đang lưu...' shown`, putsWhileTyping === 0 && savingShown);
check("clerk notes: exactly one PUT after 2 s of quiet, body {text} only", notesPuts().length === 1 && JSON.stringify(notesPuts()[0].body) === JSON.stringify({ text: typed }));
check("clerk notes: 'Đã lưu' after the save", await waitStatus(sidePanel, "saved"));
await sidePanel.getByRole("tab", { name: "Hồ sơ vụ án" }).click();
check("clerk side panel: case file tab shows the panel and 'Mở rộng'", (await sidePanel.getByRole("tablist", { name: "Hồ sơ vụ án" }).count()) === 1 && (await page.getByRole("button", { name: "Mở rộng hồ sơ vụ án" }).count()) === 1);
await sidePanel.getByRole("tab", { name: "Ghi chép" }).click();
await page.reload();
await notesBox.waitFor({ timeout: 15000 });
await page.waitForFunction(() => !document.querySelector('aside [data-testid="trial-notes-input"]')?.disabled, null, { timeout: 10000 });
check("clerk notes: reopening the session shows the saved notes", (await notesBox.inputValue()) === typed);

// A failed save: "Lỗi lưu" with "Thử lại", which then saves.
world.notesPut = (route) => fulfillError(route, 503, "data_unavailable");
await notesBox.fill(`${typed} Lỗi.`);
check("clerk notes: failed save shows 'Lỗi lưu' and 'Thử lại'", (await waitStatus(sidePanel, "error")) && (await notesStatus(sidePanel).innerText()).includes("Lỗi lưu")
  && (await sidePanel.getByTestId("trial-notes-retry").isVisible()));
world.notesPut = null;
await sidePanel.getByTestId("trial-notes-retry").click();
check("clerk notes: 'Thử lại' saves, status back to 'Đã lưu'", (await waitStatus(sidePanel, "saved")) && world.clerk.notes === `${typed} Lỗi.`);
let clerkAdvanceBody = null;
world.turn = (route, body) => {
  clerkAdvanceBody = JSON.stringify(body);
  world.state = clerkStep(5);
  return fulfillSse(route, sseEvent("utterance", aiUtt(400, 5)) + sseEvent("state", world.state) + sseEvent("done", {}));
};
await page.getByTestId("trial-advance").click();
await page.waitForFunction(() => document.querySelector('[data-testid="trial-clerk-prompt"]')?.innerText.includes("bước 5"), null, { timeout: 10000 }).catch(() => {});
check("clerk advance: notes never sent with /turn; the prompt follows the new step",
  clerkAdvanceBody === JSON.stringify({ expected_step: 4, expected_version: 24, action: "advance", target_step: 5 }) && (await promptCard.innerText()).includes("bước 5"));

// Completed: notes still saved. Abandoned: read only, nothing sent.
await openHearing(page, clerkDone());
await page.waitForFunction(() => !document.querySelector('aside [data-testid="trial-notes-input"]')?.disabled, null, { timeout: 10000 });
check("clerk completed: finished bar with 'Mở biên bản'", (await page.getByTestId("trial-finished").isVisible()) && (await page.getByRole("link", { name: "Mở biên bản" }).count()) >= 1);
const putsBefore = notesPuts().length;
await notesBox.fill(`${typed} Sau tuyên án.`);
check("clerk completed: notes still autosave", (await waitStatus(sidePanel, "saved")) && notesPuts().length === putsBefore + 1);
await openHearing(page, clerkStep(6, { status: "abandoned", awaiting: "none", allowed_actions: [] }));
await page.waitForFunction(() => !document.querySelector('aside [data-testid="trial-notes-input"]')?.disabled, null, { timeout: 10000 });
const putsAbandoned = notesPuts().length;
check("clerk abandoned: notes shown read only, 'Chỉ xem'", !(await notesBox.isEditable()) && (await notesBox.inputValue()).includes("Sau tuyên án")
  && (await notesStatus(sidePanel).innerText()).includes("Chỉ xem"));
// Kept: observation window longer than the 2 s save debounce for a PUT that must NOT be sent.
await page.waitForTimeout(2500);
check("clerk abandoned: no PUT", notesPuts().length === putsAbandoned);
for (const [width, height] of [[1280, 600], [1920, 1080]]) {
  await page.setViewportSize({ width, height });
  await openHearing(page, clerkStep(5));
  const box = await sidePanel.boundingBox();
  check(`clerk hearing ${width}x${height}: no page overflow, side panel inside the viewport`, (await noPageOverflow(page)) && box !== null && box.y + box.height <= height + 1);
  await shot(page, `clerk-hearing-${width}x${height}`);
}
await context.close();

// Phone: notes in a drawer, still one source of saving (the hidden side panel is a view of the same hook).
resetWorld();
world.role = "thu_ky";
world.clerk.notes = `${CLERK_MARK} 2: ghi trên điện thoại.`;
({ context, page } = await open({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }));
answerDialogs(page);
await openHearing(page, clerkState());
info = await scrollInfo(page);
check(`clerk 390px step 1: no page overflow, dock ${info.dockH}px ≤ 70% of the screen`, (await noPageOverflow(page)) && info.dockH <= 590);
await shot(page, "clerk-step1-mobile");
await openHearing(page, clerkStep(5));
await page.getByTestId("trial-notes-open").click();
const notesDrawer = page.getByRole("dialog", { name: "Ghi chép" });
const drawerBox = notesDrawer.getByTestId("trial-notes-input");
await page.waitForFunction(() => !document.querySelector('[role="dialog"] [data-testid="trial-notes-input"]')?.disabled, null, { timeout: 10000 });
check("clerk 390px: 'Ghi chép' drawer with the prompt and the saved notes",
  (await drawerBox.inputValue()) === world.clerk.notes && (await notesDrawer.getByTestId("trial-clerk-prompt").isVisible()));
await drawerBox.fill(`${CLERK_MARK} 2: ghi trên điện thoại, thêm.`);
// Kept: debounce check. Past the 2 s quiet period with room for a second (duplicate) PUT to show.
await page.waitForTimeout(2800);
check("clerk 390px: one PUT for one edit (single saving source), hidden side panel in sync",
  notesPuts().length === 1 && (await page.locator('aside [data-testid="trial-notes-input"]').inputValue()) === `${CLERK_MARK} 2: ghi trên điện thoại, thêm.`);
check("clerk 390px: no page overflow with the drawer open", await noPageOverflow(page));
await shot(page, "clerk-notes-mobile");
await page.keyboard.press("Escape");
await context.close();

// Other roles never touch the clerk routes and keep their panel.
resetWorld();
({ context, page } = await open());
await openHearing(page, baseState(), "ksv");
await openHearing(page, baseState({ current_step: 5, allowed_actions: ["advance:6"], procedure_note: procedureNote(5) }), "nguoi_xem");
// Kept: observation window for a /notes request that must NOT be made (openHearing waited for quiet).
await page.waitForTimeout(800);
check("KSV/Người xem: no /notes request, no notes panel, case file aside unchanged",
  !world.requests.some((r) => r.path.endsWith("/notes")) && (await page.getByTestId("trial-notes").count()) === 0
  && (await page.locator('aside[aria-label="Hồ sơ vụ án"]').count()) === 1);
await context.close();

// Record, "Soạn": two sections, "Lưu ý" after saving, counters, finalise saves first.
resetWorld();
world.role = "thu_ky";
world.state = clerkDone();
world.clerk.notes = `${CLERK_MARK} 3: Chủ tọa hỏi bị cáo ${FULL.BI_CAO}; bị cáo khai đã lấy máy tính vì cần tiền.`;
({ context, page } = await open({ permissions: ["clipboard-read", "clipboard-write"] }));
answerDialogs(page);
await page.goto(`${BASE}/trial/${FAKE}/record`);
await page.getByTestId("clerk-section-iv2").waitFor({ timeout: 20000 });
const iv2 = page.getByTestId("clerk-input-iv2");
const iv3 = page.getByTestId("clerk-input-iv3");
const finalizeButton = page.getByTestId("clerk-finalize");
check("clerk record: opens in 'Soạn' with two empty sections, copy/print hidden",
  (await page.getByTestId("clerk-mode-compose").getAttribute("aria-selected")) === "true" && (await iv2.inputValue()) === "" && (await iv3.inputValue()) === ""
  && (await page.getByRole("button", { name: "In / lưu PDF" }).count()) === 0);
check("clerk record: 'Chốt biên bản' locked while a section is empty", await finalizeButton.isDisabled());
check("clerk record: GET's notices shown under 'Lưu ý' (not an error)",
  (await page.getByTestId("clerk-notices-iv2").innerText()).includes("Lưu ý") && (await page.getByTestId("clerk-notices-iv2").innerText()).includes("Mục 2 chưa có nội dung.")
  && !((await page.getByTestId("clerk-notices-iv2").getAttribute("class")) ?? "").includes("red"));
await page.waitForFunction(() => document.querySelector('[data-testid="clerk-copy-notes-iv2"]'), null, { timeout: 10000 }).catch(() => {});
await page.getByTestId("clerk-copy-notes-iv2").click();
check("clerk record: 'Chép từ ghi chép' fills the empty section with the notes", (await iv2.inputValue()) === world.clerk.notes);
check("clerk record: one section empty, still locked", await finalizeButton.isDisabled());
const IV3_TEXT = `Kiểm sát viên Vũ Xuân Việt trình bày luận tội, đề nghị xử bị cáo theo khoản 1 Điều 173 Bộ luật Hình sự. Luật sư Trịnh Thị Thảo bào chữa, nêu bị cáo đã bồi thường 5.000.000 đồng. Trần H. đồng ý với luật sư. Hai bên đối đáp một vòng về tình tiết giảm nhẹ của bị cáo.`;
await iv3.fill(IV3_TEXT);
check("clerk record: both sections written, 'Chốt biên bản' enabled", await finalizeButton.isEnabled());
await page.getByTestId("clerk-save").click();
await page.waitForFunction(() => document.querySelector('[data-testid="clerk-notices-iv3"]')?.innerText.includes("Trần H."), null, { timeout: 10000 }).catch(() => {});
const draftPuts = () => world.clerkBodies.filter((b) => b.method === "PUT" && b.path === "/record/draft");
check("clerk record: PUT /record/draft body is exactly {iv2, iv3}",
  draftPuts().length === 1 && JSON.stringify(draftPuts()[0].body) === JSON.stringify({ iv2: world.clerk.notes, iv3: IV3_TEXT }));
const iv3Notices = page.getByTestId("clerk-notices-iv3");
check("clerk record: notices after saving - unknown_name (with the full-name hint) and unknown_amount, as 'Lưu ý'",
  (await iv3Notices.locator('[data-code="unknown_name"]').count()) === 1 && (await iv3Notices.innerText()).includes("tên đầy đủ")
  && (await iv3Notices.locator('[data-code="unknown_amount"]').count()) === 1 && (await iv3Notices.innerText()).includes("Lưu ý"));
check("clerk record: 'Đã lưu lúc' after the save", /Đã lưu lúc/.test(await page.getByTestId("clerk-save-status").innerText()));
await shot(page, "clerk-record-compose-desktop");
await iv2.fill(`**Chủ tọa** hỏi bị cáo ${FULL.BI_CAO} về diễn biến; bị cáo khai đã lấy máy tính xách tay vì cần tiền trả nợ và thừa nhận hành vi. Người làm chứng ${FULL.NLC_1} xác nhận đã nhìn thấy bị cáo rời khỏi nhà bị hại vào buổi tối hôm đó.`);
check("clerk record: edits after saving mark the notices as stale", (await page.getByTestId("clerk-notices-iv3").count()) === 1 && (await page.getByTestId("clerk-save-status").innerText()).includes("chưa lưu"));
await page.getByTestId("clerk-save").click();
await page.waitForFunction(() => !document.querySelector('[data-testid="clerk-input-iv2"]').value.includes("**"), null, { timeout: 10000 }).catch(() => {});
check("clerk record: the server's cleaned text replaces the textarea", !(await iv2.inputValue()).includes("**") && (await iv2.inputValue()).startsWith("Chủ tọa hỏi"));
const savedIv2 = await iv2.inputValue();
await iv2.fill("a".repeat(4001));
const longCounter = page.getByTestId("clerk-counter-iv2");
const longOk = (await longCounter.getAttribute("data-length")) === "long" && ((await longCounter.getAttribute("class")) ?? "").includes("amber") && (await page.getByTestId("clerk-save").isEnabled());
await iv2.fill("a".repeat(6001));
check("clerk record: > 4000 soft warning (saving allowed); > 6000 hard cap blocks save and finalise",
  longOk && (await longCounter.getAttribute("data-length")) === "over" && (await page.getByTestId("clerk-save").isDisabled()) && (await finalizeButton.isDisabled()));
await iv2.fill(savedIv2);
await page.getByTestId("clerk-mode-preview").click();
await page.getByTestId("trial-record").waitFor({ timeout: 10000 });
const preview = page.getByTestId("trial-record");
check("clerk preview: draft line, the saved IV.2/IV.3 with the author note and 'Người học soạn'",
  (await page.getByTestId("record-preamble").innerText()).includes("Bản nháp") && (await preview.getByTestId("record-user-text").first().innerText()).includes("Chủ tọa hỏi bị cáo")
  && (await preview.getByTestId("record-author-note").count()) === 2 && (await preview.getByText("Người học soạn").count()) === 2);
await page.getByTestId("clerk-mode-compose").click();
check("clerk record: back to 'Soạn' keeps the text", (await iv2.inputValue()) === savedIv2 && (await iv3.inputValue()) === IV3_TEXT);
// Cancelled confirm: nothing is sent.
dialogAnswer = false;
const bodiesBefore = world.clerkBodies.length;
const clerkDialogsBefore = dialogMessages.length;
await finalizeButton.click();
// The confirm was shown and dismissed; a request would start in the same click handler.
await waitUntil(() => dialogMessages.length > clerkDialogsBefore);
await settled(page);
check("clerk finalise: cancelling the confirm sends nothing", world.clerkBodies.length === bodiesBefore);
dialogAnswer = true;
const FINAL_IV3 = `${IV3_TEXT} Bị cáo xin giảm nhẹ.`;
await iv3.fill(FINAL_IV3);
await finalizeButton.click();
await page.getByTestId("trial-record").waitFor({ timeout: 10000 });
await waitUntil(() => world.clerkBodies.at(-1)?.path === "/record/finalize");
const lastTwo = world.clerkBodies.slice(-2).map((b) => `${b.method} ${b.path}`);
check("clerk finalise: saves the draft first (latest text), then POST /record/finalize",
  lastTwo.join() === "PUT /record/draft,POST /record/finalize" && world.clerkBodies.at(-2).body.iv3 === FINAL_IV3);
check("clerk finalised: view only - no textarea, no mode tabs, no draft line, 'Đã chốt'",
  (await page.locator("textarea").count()) === 0 && (await page.getByTestId("clerk-mode-compose").count()) === 0
  && (await page.getByTestId("record-preamble").count()) === 0 && (await page.getByTestId("clerk-record-status").innerText()).includes("Đã chốt"));
check("clerk finalised: IV.2/IV.3 labelled 'Người học soạn' with the author note, other sections as before",
  (await page.getByTestId("record-author-note").first().innerText()).includes("Do Thư ký (người học) ghi")
  && (await page.getByTestId("record-content-label").allInnerTexts()).join() === "Nguyên văn,Người học soạn,Người học soạn,Nguyên văn");
await page.getByRole("button", { name: "Sao chép văn bản" }).click();
check("clerk finalised: copy gives the server text", await clipboardIs(page, clerkRecordText({ iv2: world.clerk.iv2, iv3: world.clerk.iv3, finalized: true })));
await shot(page, "clerk-record-final-desktop");
await page.goto(`${BASE}/trial/${FAKE}/record`);
await page.getByTestId("trial-record").waitFor({ timeout: 20000 });
check("clerk finalised: reopening shows the view directly", (await page.locator("textarea").count()) === 0 && (await page.getByTestId("clerk-record-status").innerText()).includes("Đã chốt"));
for (const [width, height] of [[1440, 900], [1920, 1080]]) {
  await page.setViewportSize({ width, height });
  await page.waitForFunction((w) => window.innerWidth === w, width, { timeout: 5000 }).catch(() => {});
  await frames(page);
  const gap = await page.evaluate(() => {
    const card = document.querySelector('[data-testid="trial-record"]');
    let scroller = card.parentElement;
    while (scroller && !/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)) scroller = scroller.parentElement;
    scroller.scrollTop = scroller.scrollHeight;
    return document.documentElement.scrollHeight - window.innerHeight;
  });
  check(`clerk record ${width}x${height}: no page scroll below the frame (${gap}px), no overflow`, gap <= 0 && (await noPageOverflow(page)));
}
await context.close();

// Record conflicts: every refusal is a Vietnamese message on the same screen, never a blank page.
async function openClerkRecord(viewport = { width: 1440, height: 900 }) {
  resetWorld();
  world.role = "thu_ky";
  world.state = clerkDone();
  world.clerk.iv2 = "Mục hai đã lưu từ trước, đủ dài để không bị coi là trống.";
  world.clerk.draftUpdatedAt = "2026-10-29T02:00:00.000000+00:00";
  const opened = await open({ viewport, ...(viewport.width < 500 ? { isMobile: true, hasTouch: true } : {}) });
  answerDialogs(opened.page);
  await opened.page.goto(`${BASE}/trial/${FAKE}/record`);
  await opened.page.getByTestId("clerk-section-iv2").waitFor({ timeout: 20000 });
  return opened;
}
const clerkErrorText = (page) => page.getByTestId("clerk-error").waitFor({ timeout: 10000 }).then(() => page.getByTestId("clerk-error").innerText(), () => "");

({ context, page } = await openClerkRecord());
check("clerk record: saved draft loaded into the editor", (await page.getByTestId("clerk-input-iv2").inputValue()) === world.clerk.iv2);
await page.getByTestId("clerk-input-iv3").fill("Mục ba viết trên màn hình.");
world.finalize = (route) => fulfillError(route, 409, "trial_record_section_empty", { state: world.state });
await page.getByTestId("clerk-finalize").click();
check("clerk 409 trial_record_section_empty: Vietnamese message, editor still there", (await clerkErrorText(page)).includes("còn trống") && (await page.getByTestId("clerk-input-iv3").isVisible()));
world.finalize = null;
world.draftPut = (route) => fulfillError(route, 409, "trial_not_clerk", { state: world.state });
await page.getByTestId("clerk-input-iv3").fill("Mục ba sửa lần hai.");
await page.getByTestId("clerk-save").click();
await page.waitForFunction(() => document.querySelector('[data-testid="clerk-error"]')?.innerText.includes("Thư ký"), null, { timeout: 10000 }).catch(() => {});
check("clerk 409 trial_not_clerk: Vietnamese message", (await page.getByTestId("clerk-error").innerText()).includes("không phải vai Thư ký"));
world.draftPut = (route) => fulfillError(route, 422, "validation_error");
await page.getByTestId("clerk-save").click();
await page.waitForFunction(() => document.querySelector('[data-testid="clerk-error"]')?.innerText.includes("6.000"), null, { timeout: 10000 }).catch(() => {});
check("clerk 422: clear message about the 6.000 cap", (await page.getByTestId("clerk-error").innerText()).includes("tối đa 6.000 ký tự"));
world.draftPut = (route) => route.abort("failed");
await page.getByTestId("clerk-save").click();
await page.waitForFunction(() => document.querySelector('[data-testid="clerk-error"]')?.innerText.includes("Mất kết nối"), null, { timeout: 10000 }).catch(() => {});
check("clerk network error: 'Mất kết nối', text kept", (await page.getByTestId("clerk-error").innerText()).includes("Mất kết nối") && (await page.getByTestId("clerk-input-iv3").inputValue()) === "Mục ba sửa lần hai.");
world.draftPut = (route) => {
  world.clerk.finalized = true;
  world.clerk.iv3 = "Mục ba đã chốt ở cửa sổ khác.";
  return fulfillError(route, 409, "trial_record_finalized", { state: world.state });
};
await page.getByTestId("clerk-save").click();
await page.getByTestId("trial-record").waitFor({ timeout: 10000 });
check("clerk 409 trial_record_finalized: switches to the view with a notice",
  (await page.getByTestId("clerk-record-notice").innerText()).includes("đã được chốt") && (await page.locator("textarea").count()) === 0
  && (await page.getByTestId("trial-record").innerText()).includes("Mục ba đã chốt ở cửa sổ khác."));
await context.close();

// Record before the hearing ends: the existing "chưa hoàn thành" message.
resetWorld();
world.role = "thu_ky";
world.state = clerkStep(6);
({ context, page } = await open());
await page.goto(`${BASE}/trial/${FAKE}/record`);
check("clerk record before completion: 'chỉ có khi phiên tòa đã hoàn thành', not blank",
  await page.getByText("Biên bản chỉ có khi phiên tòa đã hoàn thành.").waitFor({ timeout: 15000 }).then(() => true, () => false));
await context.close();

// Phone and a short laptop screen: the editor fits, no horizontal scroll.
for (const viewport of [{ width: 390, height: 844 }, { width: 1280, height: 600 }]) {
  ({ context, page } = await openClerkRecord(viewport));
  const actions = await page.getByTestId("clerk-actions").boundingBox();
  check(`clerk record ${viewport.width}x${viewport.height}: no page overflow, action bar on screen`,
    (await noPageOverflow(page)) && actions !== null && actions.y + actions.height <= viewport.height + 1 && actions.x >= -1);
  await shot(page, `clerk-record-compose-${viewport.width}x${viewport.height}`);
  await context.close();
}

// =============================== Bị cáo (defendant, contract 5.3, 3.3) ===============================
const DEF_MARK = "Câu trả lời mẫu của bị cáo";
const q2 = defendantQuestion(60, 2, "CHU_TOA", "Bị cáo cho biết họ tên, tuổi, nơi cư trú, nghề nghiệp, trình độ học vấn, tiền án, tiền sự?", { prefill: IDENTITY_PREFILL });
const q2b = defendantQuestion(62, 2, "CHU_TOA", "Bị cáo có đề nghị thay đổi người tiến hành tố tụng không?");
const q4 = defendantQuestion(70, 4, "HOI_THAM_1", "Bị cáo lấy chiếc máy tính vào lúc nào?", { decline: true });
const q4b = defendantQuestion(72, 4, "CHU_TOA", "Sau đó bị cáo mang tài sản đi đâu?", { decline: true });
const q9 = defendantQuestion(90, 9, "CHU_TOA", "Bị cáo được nói lời sau cùng.");
const defState = (step, o = {}) => baseState({ current_step: step, step_title: `Bước ${step}`, version: 40 + step, text_limits: { min: 1, max: 1500 }, ...o });
const asking = (step, question, o = {}) => defState(step, { allowed_actions: question.pending.decline_note ? ["speak", "decline"] : ["speak"], pending_question: question.pending, ...o });
const userUtt = (seq, step, text, o = {}) => utt(seq, step, "BI_CAO", text, { is_user: true, ...o });
const withLines = (...lines) => [...makeUtterances(10), ...lines];
const sentTurns = [];
// A /turn answer: the student's line (if any), the AI's next lines, then the new state.
const answerTurn = (lines, next) => (route, body) => {
  sentTurns.push(body);
  world.state = next;
  world.utterances.push(...lines);
  return fulfillSse(route, lines.map((u) => sseEvent("utterance", u)).join("") + sseEvent("state", next) + sseEvent("done", {}));
};
const pendingQuote = (page) => page.getByTestId("trial-pending-question");

// /trial/new: the card is selectable once bi_cao is in config.user_roles, and the case is created.
resetWorld();
world.config = config({ user_roles: ["bi_cao", "ksv", "luat_su", "nguoi_xem", "thu_ky"] });
({ context, page } = await open());
answerDialogs(page);
await page.goto(`${BASE}/trial/new`);
await page.getByTestId("role-bi_cao").waitFor({ timeout: 20000 });
const defCard = page.getByTestId("role-bi_cao");
check("defendant new: card enabled, contract description, pill Điều 61 BLTTHS, no 'Sắp có'",
  (await defCard.getByRole("radio").isEnabled()) && (await defCard.innerText()).includes("Trả lời xét hỏi, tự bào chữa và nói lời sau cùng")
  && (await defCard.getByRole("button", { name: "Xem toàn văn Điều 61 BLTTHS" }).count()) === 1 && !(await defCard.innerText()).includes("Sắp có"));
check("defendant new: Chủ tọa still 'Sắp có'", (await page.getByTestId("role-chu_toa").getByRole("radio").isDisabled()) && (await page.getByTestId("role-chu_toa").innerText()).includes("Sắp có"));
let defCreateBody = null;
world.create = (route, body) => {
  defCreateBody = body;
  return fulfillSse(route, sseEvent("session", { session_id: FAKE, title: "Vụ mẫu" }) + sseEvent("state", baseState()) + sseEvent("done", {}));
};
await defCard.getByRole("radio").click();
await page.getByRole("radio", { name: /Tội trộm cắp tài sản/ }).click();
await shot(page, "defendant-new-desktop");
world.role = "bi_cao";
world.utterances = withLines(q2.utterance);
world.state = asking(2, q2);
await page.getByRole("button", { name: "Tạo vụ án" }).click();
check("defendant new: created with exactly the 5 fields, user_role bi_cao",
  (await page.waitForURL(`**/trial/${FAKE}`, { timeout: 15000 }).then(() => true, () => false))
  && Object.keys(defCreateBody).sort().join() === "crime_key,has_related_party,user_role,victim_present,witness_count" && defCreateBody.user_role === "bi_cao");

// Step 2: the identity question, answer prefilled from pending_question.prefill, no decline.
const answerBox = page.getByTestId("trial-input");
await answerBox.waitFor({ timeout: 20000 });
await page.waitForFunction((text) => document.querySelector('[data-testid="trial-input"]')?.value === text, IDENTITY_PREFILL, { timeout: 5000 }).catch(() => {});
check("defendant step 2: identity answer prefilled from pending_question.prefill", (await answerBox.inputValue()) === IDENTITY_PREFILL);
check("defendant step 2: the waiting question quoted with who asks it",
  (await pendingQuote(page).innerText()).includes("Câu hỏi đang chờ · Chủ tọa Nguyễn Văn An") && (await pendingQuote(page).innerText()).includes(q2.pending.text));
check("defendant step 2: counter 1-1.500, 'Trả lời', no 'Từ chối trả lời', no end-slot",
  /\/1\.500 ký tự/.test(await page.getByTestId("trial-counter").innerText()) && (await page.getByTestId("trial-send").innerText()).includes("Trả lời")
  && (await page.getByTestId("trial-decline").count()) === 0 && (await page.getByTestId("trial-end-slot").count()) === 0);
check("defendant: header 'Vai của bạn: Bị cáo'", (await page.getByText("Vai của bạn: Bị cáo").count()) === 1);
const defAside = page.locator('aside[aria-label="Hồ sơ vụ án"]');
const roleTab = defAside.getByRole("tab", { name: "Vai của bạn" });
check("defendant panel: 'Vai của bạn' is the first tab", (await defAside.getByRole("tab").first().innerText()).trim() === "Vai của bạn");
await roleTab.click();
const brief = defAside.getByTestId("trial-role-brief");
check("defendant panel: role_brief with the note verbatim first, stance, knowledge list, demeanor; the tab is the selected one",
  (await roleTab.getAttribute("aria-selected")) === "true" && (await defAside.getByRole("tab", { name: "Tóm tắt" }).getAttribute("aria-selected")) === "false"
  && (await defAside.getByTestId("trial-role-brief-note").innerText()).trim() === ROLE_BRIEF_NOTE && (await brief.innerText()).includes("Lập trường mẫu")
  && (await brief.locator("li").count()) === 2 && (await brief.innerText()).includes("Bình tĩnh, hơi lo lắng"));
check("defendant: the role brief is never put in the answer box", !(await answerBox.inputValue()).includes("Lập trường mẫu"));
await page.mouse.move(0, 0);
await animationsDone(page);
await shot(page, "defendant-step2-desktop");
await context.close();

// Answering: exact body, the box clears, the next question is quoted (no prefill).
sentTurns.length = 0;
resetWorld();
world.role = "bi_cao";
world.utterances = withLines(q2.utterance);
({ context, page } = await open());
answerDialogs(page);
await openHearing(page, asking(2, q2));
world.turn = answerTurn([userUtt(61, 2, IDENTITY_PREFILL), q2b.utterance], asking(2, q2b, { version: 43 }));
await page.getByTestId("trial-send").click();
await page.waitForFunction((text) => document.querySelector('[data-testid="trial-pending-question"]')?.innerText.includes(text), q2b.pending.text, { timeout: 10000 }).catch(() => {});
check("defendant answer: body exactly {expected_step, expected_version, action speak, text}, no addressee",
  JSON.stringify(sentTurns[0]) === JSON.stringify({ expected_step: 2, expected_version: 42, action: "speak", text: IDENTITY_PREFILL }));
check("defendant answer: shown as the student's line, box cleared, next question quoted",
  (await page.locator('[data-seq="61"][data-testid="trial-user-utterance"]').innerText()).includes("Bạn · Bị cáo")
  && (await page.getByTestId("trial-input").inputValue()) === "" && (await pendingQuote(page).innerText()).includes(q2b.pending.text));
await context.close();

// Steps 4-5: decline with a confirm, the neutral note with the server's citations, 1500 cap.
sentTurns.length = 0;
resetWorld();
world.role = "bi_cao";
world.utterances = withLines(q4.utterance);
({ context, page } = await open());
answerDialogs(page);
await openHearing(page, asking(4, q4));
check("defendant step 4: 'Từ chối trả lời' next to 'Trả lời', question from Hội thẩm quoted",
  (await page.getByTestId("trial-decline").isVisible()) && (await pendingQuote(page).innerText()).includes("Câu hỏi đang chờ · Hội thẩm"));
await page.getByTestId("trial-decline-note-toggle").click();
const declineNoteBox = page.getByTestId("trial-decline-note");
check("defendant decline note: server text and both citations as article pills, no review badge",
  (await declineNoteBox.innerText()).includes(DECLINE_TEXT)
  && (await declineNoteBox.getByRole("button", { name: "Xem toàn văn điểm h khoản 2 Điều 61 Bộ luật Tố tụng hình sự" }).count()) === 1
  && (await declineNoteBox.getByRole("button", { name: "Xem toàn văn điểm b khoản 2 Điều 308 Bộ luật Tố tụng hình sự" }).count()) === 1
  && !/đang chờ nhóm luật duyệt/.test(await page.locator("body").innerText()));
await page.getByTestId("trial-input").fill("x".repeat(1501));
check("defendant step 4: 1501 characters blocked", (await page.getByTestId("trial-send").isDisabled()) && /1\.501\/1\.500/.test(await page.getByTestId("trial-counter").innerText()));
await page.getByTestId("trial-input").fill("");
await shot(page, "defendant-step4-desktop");
world.turn = answerTurn([userUtt(71, 4, "Bị cáo không trả lời câu hỏi này.", { kind: "procedural" }), q4b.utterance], asking(4, q4b, { version: 45 }));
dialogAnswer = false;
const declineDialogsBefore = dialogMessages.length;
await page.getByTestId("trial-decline").click();
await waitUntil(() => dialogMessages.length > declineDialogsBefore);
await settled(page);
check("defendant decline: cancelling the confirm sends nothing", sentTurns.length === 0);
dialogAnswer = true;
await page.getByTestId("trial-decline").click();
await page.waitForFunction((text) => document.querySelector('[data-testid="trial-pending-question"]')?.innerText.includes(text), q4b.pending.text, { timeout: 10000 }).catch(() => {});
check("defendant decline: body exactly {expected_step 4, expected_version 44, action decline}",
  JSON.stringify(sentTurns[0]) === JSON.stringify({ expected_step: 4, expected_version: 44, action: "decline" }));
const declineLine = page.locator('[data-seq="71"]');
check("defendant decline: the procedural line on the student's side, neutral (not the primary bubble), next question waits",
  (await declineLine.getAttribute("data-testid")) === "trial-user-procedural" && (await declineLine.innerText()).includes("Bạn · Bị cáo")
  && (await declineLine.innerText()).includes("Bị cáo không trả lời câu hỏi này.") && !((await declineLine.innerHTML()).includes("bg-primary"))
  && (await pendingQuote(page).innerText()).includes(q4b.pending.text));
// 409 trial_action_not_allowed: soft notice, state and transcript re-read, no blank screen.
world.turn = (route, body) => {
  sentTurns.push(body);
  world.state = defState(4, { allowed_actions: ["advance:5"], version: 50, text_limits: null });
  return fulfillError(route, 409, "trial_action_not_allowed", { state: world.state });
};
let defGets = world.requests.filter((r) => r.method === "GET" && r.path.endsWith(FAKE)).length;
await page.getByTestId("trial-decline").click();
await page.getByTestId("trial-soft-notice").waitFor({ timeout: 10000 });
check("defendant 409 trial_action_not_allowed: soft Vietnamese notice, state adopted, transcript re-read",
  (await page.getByTestId("trial-soft-notice").innerText()).includes("Phiên tòa vừa thay đổi trạng thái") && (await page.getByTestId("trial-advance").isVisible())
  && world.requests.filter((r) => r.method === "GET" && r.path.endsWith(FAKE)).length > defGets);
// HTTP refusals before streaming: Vietnamese, on the screen, the answer kept.
const refusals = [
  [422, "validation_error", "Dữ liệu gửi lên không hợp lệ"],
  [429, "rate_limit_exceeded", "thao tác hơi nhanh"],
  [503, "data_unavailable", "Máy chủ dữ liệu đang tạm gián đoạn"],
  [401, "http_error", "Phiên đăng nhập đã hết hạn"]
];
for (const [status, code, wording] of refusals) {
  await openHearing(page, asking(4, q4b));
  world.turn = (route) => fulfillError(route, status, code);
  await page.getByTestId("trial-input").fill(`${DEF_MARK} ${status}.`);
  await page.getByTestId("trial-send").click();
  await page.getByTestId("trial-error").waitFor({ timeout: 10000 }).catch(() => {});
  check(`defendant ${status} ${code}: '${wording}' on screen, answer kept`,
    (await page.getByTestId("trial-error").innerText().catch(() => "")).includes(wording) && (await page.getByTestId("trial-input").inputValue()) === `${DEF_MARK} ${status}.`);
}
await openHearing(page, asking(4, q4b));
world.turn = (route) => route.abort("failed");
await page.getByTestId("trial-input").fill(`${DEF_MARK} mạng.`);
await page.getByTestId("trial-send").click();
check("defendant network error: 'Mất kết nối', state re-read", (await page.getByTestId("trial-error").waitFor({ timeout: 10000 }).then(() => page.getByTestId("trial-error").innerText(), () => "")).includes("Mất kết nối"));
await openHearing(page, asking(4, q4b));
world.turn = (route) => {
  world.state = asking(4, q4b, { version: 60 });
  return fulfillError(route, 409, "trial_version_mismatch", { state: world.state });
};
await page.getByTestId("trial-input").fill(`${DEF_MARK} 409.`);
await page.getByTestId("trial-send").click();
await page.getByTestId("trial-soft-notice").waitFor({ timeout: 10000 });
check("defendant 409 version mismatch: soft notice, answer kept", (await page.getByTestId("trial-input").inputValue()) === `${DEF_MARK} 409.`);
await context.close();

// Steps 7-8: the presiding judge's invitation quoted, "Không bổ sung" / "Không có ý kiến", 1-3000.
sentTurns.length = 0;
resetWorld();
world.role = "bi_cao";
const invite7 = utt(80, 7, "CHU_TOA", "Bị cáo Trần Đức Hùng có bổ sung ý kiến bào chữa cho mình không?", { kind: "procedural" });
world.utterances = withLines(utt(79, 7, "LUAT_SU", "Bài bào chữa mẫu."), invite7);
({ context, page } = await open());
answerDialogs(page);
await openHearing(page, defState(7, { allowed_actions: ["speak", "end_slot"], text_limits: { min: 1, max: 3000 } }));
check("defendant step 7: the presiding judge's invitation quoted ('Chủ tọa mời')",
  (await pendingQuote(page).innerText()).includes("Chủ tọa mời") && (await pendingQuote(page).innerText()).includes(invite7.text));
check("defendant step 7: 'Không bổ sung' button, counter /3.000, no decline",
  (await page.getByTestId("trial-end-slot").innerText()).trim() === "Không bổ sung" && /\/3\.000 ký tự/.test(await page.getByTestId("trial-counter").innerText())
  && (await page.getByTestId("trial-decline").count()) === 0);
await page.getByTestId("trial-input").fill("y".repeat(3001));
check("defendant step 7: 3001 characters blocked", await page.getByTestId("trial-send").isDisabled());
await page.getByTestId("trial-input").fill("");
await shot(page, "defendant-step7-desktop");
world.turn = answerTurn([userUtt(81, 7, "Bị cáo không bổ sung ý kiến bào chữa.", { kind: "procedural" })], defState(7, { allowed_actions: ["advance:8"], version: 48, text_limits: null }));
await page.getByTestId("trial-end-slot").click();
await page.getByTestId("trial-advance").waitFor({ timeout: 10000 });
check("defendant 'Không bổ sung': body exactly {expected_step 7, expected_version 47, action end_slot}; line on the student's side",
  JSON.stringify(sentTurns[0]) === JSON.stringify({ expected_step: 7, expected_version: 47, action: "end_slot" })
  && (await page.locator('[data-seq="81"]').getAttribute("data-testid")) === "trial-user-procedural");
const invite8 = utt(85, 8, "CHU_TOA", "Bị cáo Trần Đức Hùng có ý kiến tranh luận, đối đáp gì với Kiểm sát viên không?", { kind: "procedural" });
world.utterances.push(invite8);
await openHearing(page, defState(8, { allowed_actions: ["speak", "end_slot"], text_limits: { min: 1, max: 3000 } }));
check("defendant step 8: 'Không có ý kiến' and the step-8 invitation", (await page.getByTestId("trial-end-slot").innerText()).trim() === "Không có ý kiến"
  && (await pendingQuote(page).innerText()).includes(invite8.text) && (await page.getByTestId("trial-send").innerText()).includes("Trình bày"));
const DEBATE = `${DEF_MARK}: bị cáo không đồng ý với giá trị tài sản.`;
world.turn = answerTurn([userUtt(86, 8, DEBATE), utt(87, 8, "KSV", "Kiểm sát viên đáp lại (mẫu).")], defState(8, { allowed_actions: ["advance:9"], version: 49, text_limits: null }));
await page.getByTestId("trial-input").fill(DEBATE);
await page.getByTestId("trial-send").click();
await page.getByTestId("trial-advance").waitFor({ timeout: 10000 });
check("defendant step 8: speaking sends speak with the text, then only 'Sang bước tiếp theo'",
  JSON.stringify(sentTurns[1]) === JSON.stringify({ expected_step: 8, expected_version: 48, action: "speak", text: DEBATE }) && (await page.getByTestId("trial-input").count()) === 0);

// Step 9: the last word - one answer, no decline, no end-slot, no question box afterwards.
world.utterances.push(q9.utterance);
await openHearing(page, asking(9, q9, { text_limits: { min: 1, max: 3000 } }));
check("defendant step 9: 'Nói lời sau cùng', no decline, no end-slot, large box",
  (await page.getByTestId("trial-send").innerText()).includes("Nói lời sau cùng") && (await page.getByTestId("trial-decline").count()) === 0
  && (await page.getByTestId("trial-end-slot").count()) === 0 && (await pendingQuote(page).innerText()).includes(q9.pending.text));
const LAST_WORD = `${DEF_MARK}: bị cáo xin Hội đồng xét xử khoan hồng.`;
world.turn = answerTurn([userUtt(91, 9, LAST_WORD)], defState(9, { allowed_actions: ["advance:10"], version: 50, text_limits: null }));
await page.getByTestId("trial-input").fill(LAST_WORD);
await page.getByTestId("trial-send").click();
await page.getByTestId("trial-advance").waitFor({ timeout: 10000 });
check("defendant step 9: after the last word no input or question remains",
  (await page.getByTestId("trial-input").count()) === 0 && (await pendingQuote(page).count()) === 0);
await context.close();

// "Từ chối trả lời" with unsent text: the confirm says it goes; once declined the box is empty.
// Without text the confirm is the plain one (checked first).
sentTurns.length = 0;
dialogMessages.length = 0;
resetWorld();
world.role = "bi_cao";
world.utterances = withLines(q4.utterance);
({ context, page } = await open());
answerDialogs(page);
await openHearing(page, asking(4, q4));
const UNSENT = `${DEF_MARK}: phần trả lời đang gõ dở.`;
dialogAnswer = false;
await page.getByTestId("trial-decline").click();
check("defendant decline, empty box: the plain confirm, no 'phần đang gõ' line; cancel sends nothing",
  (await waitUntil(() => dialogMessages.length === 1)) && dialogMessages[0].startsWith("Từ chối trả lời câu hỏi này?") && !/phần đang gõ/i.test(dialogMessages[0]) && sentTurns.length === 0);
await page.getByTestId("trial-input").fill(UNSENT);
await page.getByTestId("trial-decline").click();
check("defendant decline, text in the box: the confirm says the typed part will be deleted; cancel keeps the text and sends nothing",
  (await waitUntil(() => dialogMessages.length === 2)) && dialogMessages[1].startsWith("Từ chối trả lời câu hỏi này?") && /phần đang gõ sẽ bị xóa/i.test(dialogMessages[1])
  && sentTurns.length === 0 && (await page.getByTestId("trial-input").inputValue()) === UNSENT);
world.turn = answerTurn([userUtt(71, 4, "Bị cáo không trả lời câu hỏi này.", { kind: "procedural" }), q4b.utterance], asking(4, q4b, { version: 45 }));
dialogAnswer = true;
await page.getByTestId("trial-decline").click();
check("defendant decline with text, confirmed: body is the plain decline, the next question waits with an empty box",
  await page.waitForFunction((text) => document.querySelector('[data-testid="trial-pending-question"]')?.innerText.includes(text)
    && document.querySelector('[data-testid="trial-input"]')?.value === "", q4b.pending.text, { timeout: 10000 }).then(() => true, () => false)
  && JSON.stringify(sentTurns[0]) === JSON.stringify({ expected_step: 4, expected_version: 44, action: "decline" }));
await context.close();

// state.invitation (contract 5.3, 13/11/2026): quoted as the server sends it, never searched for in
// the transcript; null means no quote even when the transcript has a Chủ tọa line.
resetWorld();
world.role = "bi_cao";
const invitationOf = (u) => ({ seq: u.seq, speaker_id: u.speaker_id, speaker_role: u.speaker_role, speaker_name: u.speaker_name, text: u.text });
const serverInvite7 = utt(80, 7, "CHU_TOA", "Bị cáo Trần Đức Hùng có bổ sung ý kiến bào chữa cho mình không? (câu mời của máy chủ)", { kind: "procedural" });
// A later Chủ tọa line the transcript search would pick instead.
const orderLine = utt(82, 7, "CHU_TOA", "Đề nghị những người tham dự giữ trật tự phiên tòa (mẫu).", { kind: "procedural" });
world.utterances = withLines(utt(79, 7, "LUAT_SU", "Bài bào chữa mẫu."), serverInvite7, orderLine);
({ context, page } = await open());
answerDialogs(page);
const step7Open = { allowed_actions: ["speak", "end_slot"], text_limits: { min: 1, max: 3000 }, final_statement_done: false };
await openHearing(page, defState(7, { ...step7Open, invitation: invitationOf(serverInvite7) }));
check("defendant step 7 (state.invitation): the server's invitation quoted as 'Chủ tọa mời', not the latest Chủ tọa line",
  (await pendingQuote(page).innerText()).includes("Chủ tọa mời · Chủ tọa Nguyễn Văn An") && (await pendingQuote(page).innerText()).includes(serverInvite7.text)
  && !(await pendingQuote(page).innerText()).includes(orderLine.text));
await openHearing(page, defState(7, step7Open));
check("defendant step 7 (older backend, no invitation field): the transcript's latest Chủ tọa line, as before",
  (await pendingQuote(page).innerText()).includes(orderLine.text));
await openHearing(page, defState(7, { ...step7Open, invitation: null }));
check("defendant step 7 (invitation null): no quote although the transcript has Chủ tọa lines; the box is still there",
  (await pendingQuote(page).count()) === 0 && (await page.getByTestId("trial-input").count()) === 1);
// Step 9: the invitation equals pending_question; it stays "Câu hỏi đang chờ".
world.utterances.push(q9.utterance);
await openHearing(page, asking(9, q9, { text_limits: { min: 1, max: 3000 }, invitation: invitationOf(q9.utterance), final_statement_done: false }));
check("defendant step 9 (invitation = pending_question): quoted once, as 'Câu hỏi đang chờ'",
  (await pendingQuote(page).count()) === 1 && (await pendingQuote(page).innerText()).includes("Câu hỏi đang chờ") && (await pendingQuote(page).innerText()).includes(q9.pending.text));
await context.close();

// Record: the same layout as KSV (summary IV.2, verbatim IV.3/IV.4).
resetWorld();
world.role = "bi_cao";
({ context, page } = await open());
await page.goto(`${BASE}/trial/${FAKE}/record`);
await page.getByTestId("trial-record").waitFor({ timeout: 20000 });
check("defendant record: unchanged layout (labels as KSV), no clerk editor, no draft line",
  (await page.getByTestId("record-content-label").allInnerTexts()).join() === "Nguyên văn,Tóm tắt,Nguyên văn,Nguyên văn"
  && (await page.locator("textarea").count()) === 0 && (await page.getByTestId("record-preamble").count()) === 0);
await context.close();

// Other roles: no "Vai của bạn" tab, nothing breaks without the key.
for (const role of ["ksv", "luat_su", "nguoi_xem", "thu_ky"]) {
  resetWorld();
  world.role = role;
  ({ context, page } = await open());
  const state = role === "nguoi_xem" ? baseState({ current_step: 5, allowed_actions: ["advance:6"], procedure_note: procedureNote(5) })
    : role === "thu_ky" ? baseState({ current_step: 5, allowed_actions: ["advance:6"], clerk_prompt: clerkPrompt(5) }) : baseState();
  await openHearing(page, state, role);
  if (role === "thu_ky") await page.locator("aside").getByRole("tab", { name: "Hồ sơ vụ án" }).click();
  check(`${role}: no 'Vai của bạn' tab, no decline, no pending-question quote`,
    (await page.getByRole("tab", { name: "Vai của bạn" }).count()) === 0 && (await page.getByTestId("trial-decline").count()) === 0
    && (await pendingQuote(page).count()) === 0 && (await page.getByRole("tab", { name: "Tóm tắt" }).count()) >= 1);
  await context.close();
}

// Viewports: phone (drawer has the tab), short laptop, large desktop.
resetWorld();
world.role = "bi_cao";
world.utterances = withLines(q4.utterance);
({ context, page } = await open({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }));
await openHearing(page, asking(4, q4));
info = await scrollInfo(page);
check(`defendant 390px step 4: no page overflow, dock ${info.dockH}px ≤ 60% of the screen, latest line visible`,
  (await noPageOverflow(page)) && info.dockH <= 506 && info.latestVisible);
await shot(page, "defendant-step4-mobile");
await page.getByRole("button", { name: "Hồ sơ vụ án" }).click();
const defDrawer = page.getByRole("dialog", { name: "Hồ sơ vụ án" });
await defDrawer.getByRole("tab", { name: "Vai của bạn" }).click();
check("defendant 390px: drawer has 'Vai của bạn' with the note, all 6 tabs inside, no overflow",
  (await defDrawer.getByTestId("trial-role-brief-note").innerText()).trim() === ROLE_BRIEF_NOTE && (await defDrawer.getByRole("tab").count()) === 6
  && (await defDrawer.getByRole("tablist").evaluate((el) => el.scrollWidth <= el.clientWidth + 1)) && (await noPageOverflow(page)));
await shot(page, "defendant-role-brief-mobile");
await context.close();
for (const [width, height] of [[1280, 600], [1440, 900], [1920, 1080]]) {
  ({ context, page } = await open({ viewport: { width, height } }));
  await openHearing(page, asking(4, q4));
  info = await scrollInfo(page);
  check(`defendant ${width}x${height}: no page overflow, latest line above the dock`, (await noPageOverflow(page)) && info.latestVisible);
  if (width !== 1440) await shot(page, `defendant-step4-${width}x${height}`);
  await context.close();
}

// =============================== Chủ tọa (presiding judge, contract 5.4) ===============================
const ALL_ROLES = ["bi_cao", "chu_toa", "ksv", "luat_su", "nguoi_xem", "thu_ky"];
const chairBodies = [];
const chairAside = (page) => page.locator('aside[aria-label="Điều hành và hồ sơ vụ án"]');
const chairRow = (scope, key) => scope.getByTestId(`chair-item-${key}`);
// After a click that sends a request: wait for the request and the screen update to finish.
const settle = (page) => settled(page);
const oneClick = async (page, key, scope = chairAside(page)) => {
  await chairRow(scope, key).getByTestId("chair-use-template").click();
  await settle(page);
};
const advanceChair = async (page) => {
  await page.getByTestId("trial-advance").click();
  await settle(page);
};
const lastBody = () => chairBodies[chairBodies.length - 1];
const thuKyLine = () => utt(1, 1, "THU_KY", "Báo cáo Hội đồng xét xử, những người được triệu tập đều có mặt.", { kind: "procedural" });
// A presiding session already at `step` (every earlier step done), the simulator answering /turn.
async function openChair(page, o = {}, lines = [thuKyLine()]) {
  const c = newChair(o);
  world.role = "chu_toa";
  world.utterances = [...lines];
  world.turn = chairTurn(world, c, chairBodies);
  await openHearing(page, chairState(c), "chu_toa");
  return c;
}

// /trial/new: the card is selectable once chu_toa is in config.user_roles.
resetWorld();
chairBodies.length = 0;
world.config = config({ user_roles: ALL_ROLES });
({ context, page } = await open());
answerDialogs(page);
await page.goto(`${BASE}/trial/new`);
const chairCard = page.getByTestId("role-chu_toa");
await chairCard.waitFor({ timeout: 20000 });
check("chair new: card enabled, 'Chủ tọa phiên tòa', contract description, pill Điều 45 BLTTHS, no 'Sắp có'",
  (await chairCard.getByRole("radio").isEnabled()) && (await chairCard.innerText()).includes("Chủ tọa phiên tòa")
  && (await chairCard.innerText()).includes("Điều hành phiên tòa, tự quyết định hình phạt và tuyên án")
  && (await chairCard.getByRole("button", { name: "Xem toàn văn Điều 45 BLTTHS" }).count()) === 1 && !(await chairCard.innerText()).includes("Sắp có"));
check("chair new: every other role card still enabled", (await Promise.all(["ksv", "luat_su", "bi_cao", "thu_ky", "nguoi_xem"].map((key) => page.getByTestId(`role-${key}`).getByRole("radio").isEnabled()))).every(Boolean));
let chairCreateBody = null;
const chairSession = newChair();
world.create = (route, body) => {
  chairCreateBody = body;
  return fulfillSse(route, sseEvent("session", { session_id: FAKE, title: "Vụ mẫu" }) + sseEvent("utterance", thuKyLine()) + sseEvent("state", chairState(chairSession)) + sseEvent("done", {}));
};
await chairCard.getByRole("radio").click();
await page.getByRole("radio", { name: /Tội trộm cắp tài sản/ }).click();
await shot(page, "chair-new-desktop");
world.role = "chu_toa";
world.utterances = [thuKyLine()];
world.state = chairState(chairSession);
world.turn = chairTurn(world, chairSession, chairBodies);
await page.getByRole("button", { name: "Tạo vụ án" }).click();
check("chair new: created with exactly the 5 fields, user_role chu_toa",
  (await page.waitForURL(`**/trial/${FAKE}`, { timeout: 15000 }).then(() => true, () => false))
  && Object.keys(chairCreateBody).sort().join() === "crime_key,has_related_party,user_role,victim_present,witness_count" && chairCreateBody.user_role === "chu_toa");
await page.getByTestId("trial-advance").waitFor({ timeout: 20000 });
check("chair step 1: the clerk (AI) reported; only 'Sang bước tiếp theo', no checklist, header 'Vai của bạn: Chủ tọa phiên tòa'",
  (await page.locator('[data-seq="1"]').innerText()).includes("Thư ký") && (await page.getByTestId("chair-checklist").count()) === 0
  && (await page.getByTestId("chair-composer").count()) === 0 && (await page.getByText("Vai của bạn: Chủ tọa phiên tòa").count()) === 1);
await advanceChair(page);
check("chair step 1: advance body exactly {expected_step 1, expected_version 20, advance, target_step 2}",
  JSON.stringify(chairBodies[0]) === JSON.stringify({ expected_step: 1, expected_version: 20, action: "advance", target_step: 2 }));

// Step 2: the checklist from state.presiding.
await chairAside(page).getByTestId("chair-checklist").waitFor({ timeout: 10000 });
const chairPanel = chairAside(page);
check("chair step 2: side panel opens on 'Điều hành', 7 items, 6 required, hoi_yeu_cau optional",
  (await chairPanel.getByRole("tab", { name: "Điều hành" }).getAttribute("aria-selected")) === "true"
  && (await chairPanel.locator('[data-testid^="chair-item-"]').count()) === 7 && (await chairPanel.locator('[data-testid^="chair-item-"][data-required]').count()) === 6
  && (await chairRow(chairPanel, "hoi_yeu_cau").innerText()).includes("Tùy chọn") && (await chairRow(chairPanel, "khai_mac").innerText()).includes("Bắt buộc"));
check("chair step 2: khai mạc first - only it has buttons; the others give the server's reason (blocked_reason), not the generic line",
  (await chairRow(chairPanel, "khai_mac").getByTestId("chair-use-template").count()) === 1
  && (await chairRow(chairPanel, "kiem_tra_can_cuoc").getByTestId("chair-use-template").count()) === 0
  && (await chairRow(chairPanel, "kiem_tra_can_cuoc").getByTestId("chair-blocked-reason").innerText()) === "Cần làm trước: Khai mạc, đọc quyết định đưa vụ án ra xét xử."
  && !(await chairRow(chairPanel, "kiem_tra_can_cuoc").innerText()).includes("Chưa làm được lúc này")
  && (await chairRow(chairPanel, "khai_mac").getByTestId("chair-blocked-reason").count()) === 0);
const khaiMacTemplate = chairRow(chairPanel, "khai_mac").getByTestId("chair-template");
check("chair step 2: template previewed as 'Lời mẫu gợi ý' (long one clamped, 'Xem đủ'), basis pills, no review badge",
  (await khaiMacTemplate.innerText()).includes("Lời mẫu gợi ý") && (await khaiMacTemplate.getByRole("button", { name: "Xem đủ" }).count()) === 1
  && (await chairRow(chairPanel, "khai_mac").getByRole("button", { name: "Xem toàn văn Điều 301" }).count()) === 1
  && !(await page.locator("body").innerText()).includes("chờ nhóm luật duyệt"));
check("chair step 2: before khai mạc no remark target either; step button not ready",
  (await page.getByTestId("chair-composer").count()) === 1 && (await page.getByTestId("chair-target").count()) === 1
  && !(await page.getByTestId("chair-target").innerText()).includes("Phát biểu khác") && (await page.getByTestId("trial-advance").getAttribute("data-ready")) === null);
await shot(page, "chair-step2-desktop");

// The step button with required items left: nothing is sent, the missing items are listed and flash.
let sentBefore = chairBodies.length;
await page.getByTestId("trial-advance").click();
const missingLine = page.getByTestId("chair-missing");
await missingLine.waitFor({ timeout: 5000 }).catch(() => {});
await settled(page);
check("chair missing (local): no request sent, list names the 6 required items",
  chairBodies.length === sentBefore && (await missingLine.innerText()).includes("Khai mạc, đọc quyết định") && (await missingLine.innerText()).includes("Người làm chứng cam đoan")
  && !(await missingLine.innerText()).includes("Hỏi yêu cầu triệu tập thêm"));
check("chair missing (local): required rows flash, the optional one does not",
  (await chairRow(chairPanel, "khai_mac").getAttribute("data-flash")) === "true" && (await chairRow(chairPanel, "cam_doan_nlc").getAttribute("data-flash")) === "true"
  && (await chairRow(chairPanel, "hoi_yeu_cau").getAttribute("data-flash")) === null);
await shot(page, "chair-step2-missing-flash");

// "Dùng lời mẫu": one click, item key only (empty text = template).
await page.getByTestId("chair-input").fill("");
await oneClick(page, "khai_mac");
check("chair one-click template: body exactly {expected_step 2, expected_version 21, item, khai_mac}, no text",
  JSON.stringify(lastBody()) === JSON.stringify({ expected_step: 2, expected_version: 21, action: "item", item: "khai_mac" }));
const khaiMacLine = page.locator('[data-testid="trial-user-utterance"]').last();
check("chair transcript: the student's line on their side, 'Bạn · Chủ tọa', procedure_item label shown",
  (await khaiMacLine.innerText()).includes("Bạn · Chủ tọa") && (await khaiMacLine.getByTestId("trial-procedure-item").innerText()).includes("Khai mạc"));
check("chair: khai mạc marked done, the missing list cleared, remark now offered",
  (await chairRow(chairPanel, "khai_mac").getAttribute("data-done")) === "true" && (await missingLine.count()) === 0
  && (await page.getByTestId("chair-target").innerText()).includes("Phát biểu khác"));

// A draft in the box survives a one-click template; the identity answer comes back.
await page.getByTestId("chair-target").selectOption("remark");
await page.getByTestId("chair-input").fill("Bản nháp phát biểu đang gõ");
await oneClick(page, "kiem_tra_can_cuoc");
check("chair: a typed draft is kept across a one-click template; the defendant's identity answer appears",
  (await page.getByTestId("chair-input").inputValue()) === "Bản nháp phát biểu đang gõ" && lastBody().item === "kiem_tra_can_cuoc"
  && (await page.locator('[data-testid="trial-ai-utterance"]').last().innerText()).includes("Bị cáo"));

// Remark without and with an addressee.
await page.getByTestId("chair-send").click();
await settle(page);
check("chair remark: body {remark, text} without addressee by default; box cleared",
  JSON.stringify(lastBody()) === JSON.stringify({ expected_step: 2, expected_version: 23, action: "remark", text: "Bản nháp phát biểu đang gõ" })
  && (await page.getByTestId("chair-input").inputValue()) === "");
await page.getByTestId("chair-target").selectOption("remark");
await page.getByTestId("chair-remark-addressee").selectOption("KSV");
await page.getByTestId("chair-input").fill("Đề nghị Kiểm sát viên cho biết ý kiến.");
await page.getByTestId("chair-send").click();
await settle(page);
check("chair remark: addressee sent, the answer appears, counter 'Còn 3 lần phát biểu khác'",
  lastBody().action === "remark" && lastBody().addressee === "KSV" && (await page.locator('[data-testid="trial-ai-utterance"]').last().innerText()).includes("Kiểm sát viên")
  && (await chairPanel.getByTestId("chair-counters").innerText()).includes("Còn 3 lần phát biểu khác"));
check("chair remark: the 1.500 cap from presiding.limits", (await (async () => {
  await page.getByTestId("chair-target").selectOption("remark");
  await page.getByTestId("chair-input").fill("a".repeat(1501));
  const ok = (await page.getByTestId("chair-send").isDisabled()) && (await page.getByTestId("chair-validation").innerText()).includes("1.500")
    && (await page.getByTestId("chair-counter").innerText()).includes("1.501/1.500");
  await page.getByTestId("chair-input").fill("");
  return ok;
})()));

// "Tự soạn": the item into the composer with its template, edited, sent with text.
await chairRow(chairPanel, "kiem_tra_co_mat").getByTestId("chair-compose").click();
await page.waitForFunction(() => document.querySelector('[data-testid="chair-target"]')?.value === "item:kiem_tra_co_mat", null, { timeout: 5000 }).catch(() => {});
const coMatTemplate = await page.getByTestId("chair-input").inputValue();
check("chair 'Tự soạn': the target is the item, its template is in the box, focus on the box",
  (await page.getByTestId("chair-target").inputValue()) === "item:kiem_tra_co_mat" && coMatTemplate.includes(CHAIR_MARK)
  && (await page.evaluate(() => document.activeElement?.getAttribute("data-testid"))) === "chair-input");
await page.getByTestId("chair-input").fill(`${coMatTemplate} Bổ sung của tôi.`);
await page.getByTestId("chair-send").click();
await settle(page);
check("chair 'Tự soạn': body {item, kiem_tra_co_mat, text} with the edited text; label 'Thực hiện' path",
  lastBody().action === "item" && lastBody().item === "kiem_tra_co_mat" && lastBody().text === `${coMatTemplate} Bổ sung của tôi.`);
for (const key of ["giai_thich_quyen", "hoi_thay_doi", "cam_doan_nlc"]) await oneClick(page, key);
check("chair step 2: all required done -> the step button is ready, 'Đủ mục bắt buộc'",
  (await page.getByTestId("trial-advance").getAttribute("data-ready")) === "true" && (await page.getByTestId("chair-composer").innerText()).includes("Đủ mục bắt buộc"));
await advanceChair(page);
check("chair advance: body {advance, target_step 3}", lastBody().action === "advance" && lastBody().target_step === 3);

// Step 3: invite, the KSV reads.
await oneClick(page, "moi_cong_bo_cao_trang");
check("chair invite: body {invite, moi_cong_bo_cao_trang}; KSV answers", JSON.stringify(Object.keys(lastBody())) === JSON.stringify(["expected_step", "expected_version", "action", "item"])
  && lastBody().action === "invite" && (await page.locator('[data-testid="trial-ai-utterance"]').last().innerText()).includes("Kiểm sát viên"));
await advanceChair(page);

// Step 4: questions.
check("chair step 4: composer defaults to 'Đặt câu hỏi', addressees from ask:, counter 'Còn 10 câu hỏi'",
  (await page.getByTestId("chair-target").inputValue()) === "ask" && (await page.getByTestId("chair-ask-addressee").locator("option").count()) === 3
  && (await chairPanel.getByTestId("chair-counters").innerText()).includes("Còn 10 câu hỏi"));
check("chair step 4: 'Hỏi bị cáo' one-click template; 'Hỏi người khác' needs a chosen addressee (no one-click)",
  (await chairRow(chairPanel, "hoi_bi_cao").getByTestId("chair-use-template").count()) === 1 && (await chairRow(chairPanel, "hoi_nguoi_khac").getByTestId("chair-use-template").count()) === 0
  && (await chairRow(chairPanel, "hoi_nguoi_khac").getByTestId("chair-compose").innerText()).includes("Soạn câu hỏi"));
await page.getByTestId("chair-input").fill("a".repeat(1501));
check("chair ask: over 1.500 blocks 'Hỏi'", (await page.getByTestId("chair-send").isDisabled()) && (await page.getByTestId("chair-validation").innerText()).includes("1.500"));
await page.getByTestId("chair-ask-addressee").selectOption("NLC_1");
await page.getByTestId("chair-input").fill("Người làm chứng thấy sự việc lúc mấy giờ?");
await page.getByTestId("chair-send").click();
await settle(page);
check("chair ask: body exactly {ask, addressee NLC_1, text}; 'Còn 9 câu hỏi'; line shows who was asked",
  JSON.stringify(Object.keys(lastBody())) === JSON.stringify(["expected_step", "expected_version", "action", "addressee", "text"]) && lastBody().addressee === "NLC_1"
  && (await chairPanel.getByTestId("chair-counters").innerText()).includes("Còn 9 câu hỏi")
  && (await page.locator('[data-testid="trial-user-utterance"]').last().innerText()).includes("→ hỏi Người làm chứng"));
check("chair step 4: hỏi bị cáo still missing -> step button not ready", (await page.getByTestId("trial-advance").getAttribute("data-ready")) === null);
await oneClick(page, "hoi_bi_cao");
check("chair ask one-click: {ask, BI_CAO, template text}", lastBody().action === "ask" && lastBody().addressee === "BI_CAO" && lastBody().text.includes(CHAIR_MARK));
await shot(page, "chair-step4-desktop");
await advanceChair(page);

// Step 5: closing only after both invitations (order from the server).
check("chair step 5: 'Kết thúc xét hỏi' not available before the invitations", (await chairRow(chairPanel, "ket_thuc_xet_hoi").getByTestId("chair-use-template").count()) === 0);
for (const key of ["moi_ksv_hoi", "moi_ls_hoi", "ket_thuc_xet_hoi"]) await oneClick(page, key);
await advanceChair(page);
await oneClick(page, "moi_luan_toi");
await advanceChair(page);
for (const key of ["moi_bao_chua", "moi_bi_hai_trinh_bay"]) await oneClick(page, key);
await advanceChair(page);

// Step 8: round 2 note, Điều 323 once.
check("chair step 8: the 2-round note (Q12) next to 'vòng 2'", (await chairRow(chairPanel, "vong_2").getByTestId("chair-item-note").innerText()).trim() === DEBATE_NOTE);
check("chair step 8: no return before the first round", (await chairRow(chairPanel, "tro_lai_xet_hoi").getByTestId("chair-return").count()) === 0
  && (await chairRow(chairPanel, "tro_lai_xet_hoi").innerText()).includes("Một lần mỗi phiên"));
await oneClick(page, "moi_doi_dap");
check("chair debate: one invitation, KSV then luật sư answer", lastBody().item === "moi_doi_dap"
  && (await page.locator('[data-testid="trial-ai-utterance"]').nth(-2).innerText()).includes("Kiểm sát viên") && (await page.locator('[data-testid="trial-ai-utterance"]').last().innerText()).includes("Luật sư"));
check("chair Điều 323: after a round the return is offered, 'còn lượt' and its consequence shown",
  (await chairRow(chairPanel, "tro_lai_xet_hoi").getByTestId("chair-return").count()) === 1 && (await chairRow(chairPanel, "tro_lai_xet_hoi").innerText()).includes("còn lượt")
  && (await chairRow(chairPanel, "tro_lai_xet_hoi").innerText()).includes("về lại bước 8"));
await shot(page, "chair-step8-desktop");
dialogAnswer = false;
sentBefore = chairBodies.length;
const returnDialogsBefore = dialogMessages.length;
await chairRow(chairPanel, "tro_lai_xet_hoi").getByTestId("chair-return").click();
await waitUntil(() => dialogMessages.length > returnDialogsBefore);
await settled(page);
check("chair Điều 323: cancelling the confirm sends nothing", chairBodies.length === sentBefore);
dialogAnswer = true;
await chairRow(chairPanel, "tro_lai_xet_hoi").getByTestId("chair-return").click();
await settle(page);
check("chair Điều 323: body exactly {return_to_questioning}", JSON.stringify(Object.keys(lastBody())) === JSON.stringify(["expected_step", "expected_version", "action"]) && lastBody().action === "return_to_questioning");
check("chair in return: step bar 'Trở lại xét hỏi', banner, short checklist (hỏi lại, mời, kết thúc)",
  (await page.getByRole("navigation", { name: "Tiến trình phiên tòa" }).innerText()).includes("Trở lại xét hỏi") && (await chairPanel.getByTestId("chair-in-return").count()) === 1
  && (await chairPanel.locator('[data-testid^="chair-item-"]').count()) === 4 && (await chairPanel.getByTestId("chair-counters").innerText()).includes("Còn 3 câu hỏi"));
await shot(page, "chair-return-desktop");
await oneClick(page, "ket_thuc_xet_hoi");
check("chair in return: step button reads 'Về lại bước 8'", (await page.getByTestId("trial-advance").innerText()).includes("Về lại bước 8"));
await advanceChair(page);
check("chair back at 8: target_step 8 sent; return used shown; no return item; round 1 required again",
  lastBody().target_step === 8 && (await chairPanel.getByTestId("chair-return-used").count()) === 1 && (await chairRow(chairPanel, "tro_lai_xet_hoi").count()) === 0
  && (await chairRow(chairPanel, "moi_doi_dap").getAttribute("data-done")) === null);
await oneClick(page, "moi_doi_dap");
await oneClick(page, "ket_thuc_tranh_luan");
await advanceChair(page);

// Step 9: after the last word nobody may question the defendant.
await oneClick(page, "moi_loi_sau_cung");
await page.getByTestId("chair-target").selectOption("remark");
const remarkOptions = await page.getByTestId("chair-remark-addressee").locator("option").allInnerTexts();
check("chair step 9: after the last word, remark addressees exclude the defendant; hint cites Điều 324",
  remarkOptions.length === 5 && !remarkOptions.some((text) => text.startsWith("Bị cáo")) && (await page.getByTestId("trial-step-hint").innerText()).includes("Điều 324"));
await advanceChair(page);
check("chair step 10: no 'Sắp có' any more; the composer offers 'Vào phòng nghị án', no error", (await page.getByTestId("chair-coming-soon").count()) === 0
  && (await page.getByTestId("trial-error").count()) === 0 && (await page.getByTestId("chair-composer").count()) === 1
  && (await chairRow(chairPanel, "vao_nghi_an").getByTestId("chair-use-template").count()) === 1);
await shot(page, "chair-step10-enter");
await context.close();

// 409 trial_procedure_incomplete from the server (a stale state offered the step button).
resetWorld();
chairBodies.length = 0;
({ context, page } = await open());
answerDialogs(page);
{
  const c = newChair({ step: 2, done: ["khai_mac"] });
  world.role = "chu_toa";
  world.utterances = [thuKyLine()];
  world.turn = chairTurn(world, c, chairBodies);
  const stale = chairState(c);
  await openHearing(page, { ...stale, allowed_actions: [...stale.allowed_actions, "advance:3"] }, "chu_toa");
}
await page.getByTestId("trial-advance").click();
await settle(page);
check("chair 409 procedure_incomplete: advance sent, missing items listed from missing_items, rows flash, no error box",
  lastBody()?.action === "advance" && (await page.getByTestId("chair-missing").innerText()).includes("Kiểm tra căn cước bị cáo")
  && (await chairRow(chairAside(page), "kiem_tra_can_cuoc").getAttribute("data-flash")) === "true" && (await page.getByTestId("trial-error").count()) === 0
  && (await page.getByTestId("trial-advance").getAttribute("data-ready")) === null);
await context.close();

// Version mismatch: re-sync and keep the question being typed.
resetWorld();
chairBodies.length = 0;
({ context, page } = await open());
{
  const c = await openChair(page, { step: 4, version: 30 });
  c.version = 31; // another tab moved the session on
  world.state = chairState(c);
}
let chairGets = world.requests.filter((r) => r.method === "GET" && r.path.endsWith(FAKE)).length;
await page.getByTestId("chair-input").fill("Câu hỏi đang gõ dở của tôi");
await page.getByTestId("chair-send").click();
await settle(page);
check("chair 409 version mismatch: soft notice, GET re-read, the typed question kept",
  (await page.getByTestId("trial-soft-notice").count()) === 1 && world.requests.filter((r) => r.method === "GET" && r.path.endsWith(FAKE)).length > chairGets
  && (await page.getByTestId("chair-input").inputValue()) === "Câu hỏi đang gõ dở của tôi");
await page.getByTestId("chair-send").click();
await settle(page);
check("chair after re-sync: the same question goes through with the new version", lastBody().expected_version === 31 && (await page.getByTestId("chair-input").inputValue()) === "");

// Every 409 of contract 6 for this role, and the HTTP errors: a Vietnamese line, the screen stays.
const CHAIR_409 = {
  trial_item_not_available: "chưa làm được lúc này", trial_item_done: "đã làm rồi", trial_return_not_allowed: "Chưa trở lại xét hỏi được",
  trial_return_used: "đã trở lại xét hỏi một lần", trial_decision_missing: "lưu bản nháp quyết định", trial_decision_invalid: "còn lỗi cần sửa",
  trial_decision_locked: "đã chốt", trial_pronouncement_missing: "Chưa có lời tuyên", trial_not_presiding: "không phải vai Chủ tọa",
  trial_turn_limit: "vừa thay đổi trạng thái", trial_missing_addressee: "chọn người được hỏi", trial_text_too_long: "dài quá", trial_text_too_short: "ngắn hơn",
  trial_empty_text: "chưa nhập", trial_action_not_allowed: "vừa thay đổi trạng thái", trial_not_active: "đã kết thúc hoặc đã bị bỏ", trial_guard_exhausted: null
};
const errorLine = async (page) => ((await page.getByTestId("trial-soft-notice").count()) ? page.getByTestId("trial-soft-notice") : page.getByTestId("trial-error")).innerText().catch(() => "");
let codesOk = true;
const failedCodes = [];
for (const [code, expected] of Object.entries(CHAIR_409)) {
  resetWorld();
  ({ context, page } = await open());
  const c = await openChair(page, { step: 4, version: 40 });
  world.turn = (route) => fulfillError(route, 409, code, { state: chairState(c), fields: code.startsWith("trial_item") ? { item: "moi_hoi_tham_hoi" } : undefined });
  await oneClick(page, "moi_hoi_tham_hoi");
  const text = await errorLine(page);
  const ok = (expected === null ? (await page.getByTestId("trial-error").count()) === 0 : text.includes(expected)) && (await page.getByTestId("trial-composer-dock").isVisible());
  if (!ok) failedCodes.push(code);
  codesOk = codesOk && ok;
  await context.close();
}
check(`chair: every 409 code gives its Vietnamese line, the screen stays (${failedCodes.join(", ") || "all"})`, codesOk);
const HTTP_ERRORS = [[401, "http_error", "Phiên đăng nhập đã hết hạn"], [404, "http_error", "Không tìm thấy phiên tòa"], [422, "validation_error", "không hợp lệ"],
  [429, "rate_limit_exceeded", "thao tác hơi nhanh"], [503, "data_unavailable", "tạm gián đoạn"], [0, "network", "Mất kết nối"]];
let httpOk = true;
const failedHttp = [];
for (const [status, code, expected] of HTTP_ERRORS) {
  resetWorld();
  ({ context, page } = await open());
  await openChair(page, { step: 4, version: 40 });
  world.turn = (route) => (status === 0 ? route.abort("failed") : fulfillError(route, status, code));
  await oneClick(page, "moi_hoi_tham_hoi");
  const ok = (await page.getByTestId("trial-error").innerText().catch(() => "")).includes(expected) && (await page.getByTestId("trial-composer-dock").isVisible());
  if (!ok) failedHttp.push(status);
  httpOk = httpOk && ok;
  await context.close();
}
check(`chair: 401/404/422/429/503/network each show a Vietnamese error, no blank page (${failedHttp.join(", ") || "all"})`, httpOk);

// The guard pause in a presiding session is the system's, never the presiding judge's.
resetWorld();
({ context, page } = await open());
{
  const c = newChair({ step: 4, version: 40 });
  const pause = utt(5, 4, "HE_THONG", "Hội đồng xét xử tạm nghỉ để kiểm tra lại nội dung.", { kind: "notice", speaker_role: "Hệ thống", speaker_name: "" });
  world.role = "chu_toa";
  world.utterances = [thuKyLine(), pause];
  await openHearing(page, chairState(c, { awaiting: "ai", allowed_actions: ["continue"] }), "chu_toa");
}
check("chair guard pause: notice speaker 'Hệ thống', 'Tiếp tục' offered, no chair composer",
  (await page.getByTestId("trial-notice").innerText()).trim().startsWith("Hệ thống:") && (await page.getByTestId("trial-paused").count()) === 1
  && (await page.getByTestId("chair-composer").count()) === 0);
await context.close();

// Minimum operations, steps 2-9, one click each (templates) and the step button.
resetWorld();
chairBodies.length = 0;
({ context, page } = await open());
await openChair(page, { step: 2, version: 21 });
let chairClicks = 0;
for (let guard = 0; guard < 40 && (await chairRow(chairAside(page), "vao_nghi_an").count()) === 0; guard++) {
  if ((await page.getByTestId("trial-advance").getAttribute("data-ready")) === "true") {
    await advanceChair(page);
  } else {
    const next = chairAside(page).locator('[data-testid^="chair-item-"][data-required]:not([data-done])').getByTestId("chair-use-template").first();
    await next.click();
    await settle(page);
  }
  chairClicks++;
}
check(`chair minimum: steps 2-9 in ${chairClicks} clicks (backend minimum 25 for this case shape), reaches step 10`,
  chairClicks === 25 && (await chairRow(chairAside(page), "vao_nghi_an").count()) === 1);
await context.close();

// Phone: the checklist is a drawer, the composer stays visible.
resetWorld();
chairBodies.length = 0;
({ context, page } = await open({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }));
answerDialogs(page);
await openChair(page, { step: 4, version: 40 }, makeUtterances(12));
info = await scrollInfo(page);
check(`chair 390px step 4: no page overflow, dock ${info.dockH}px ≤ 60% of the screen, latest line visible, 'Điều hành' button`,
  (await noPageOverflow(page)) && info.dockH <= 506 && info.latestVisible && (await page.getByTestId("chair-open-checklist").isVisible()) && (await page.getByTestId("chair-input").isVisible()));
await shot(page, "chair-step4-mobile");
await page.getByTestId("chair-open-checklist").click();
const chairDrawer = page.getByRole("dialog", { name: "Điều hành" });
await chairDrawer.getByTestId("chair-checklist").waitFor({ timeout: 5000 });
check("chair 390px: drawer holds the checklist, no overflow", (await chairDrawer.locator('[data-testid^="chair-item-"]').count()) === 3 && (await noPageOverflow(page)));
await shot(page, "chair-checklist-drawer-mobile");
await oneClick(page, "moi_hoi_tham_hoi", chairDrawer);
check("chair 390px: one-click from the drawer sends and closes the drawer", lastBody().item === "moi_hoi_tham_hoi" && (await chairDrawer.count()) === 0);
await page.getByTestId("trial-advance").click();
await page.waitForFunction(() => document.querySelector('[role="dialog"] [data-testid="chair-item-hoi_bi_cao"]')?.getAttribute("data-flash") === "true", null, { timeout: 5000 }).catch(() => {});
check("chair 390px: step button with items missing opens the drawer with the rows flashing",
  (await chairDrawer.count()) === 1 && (await chairRow(chairDrawer, "hoi_bi_cao").getAttribute("data-flash")) === "true");
await shot(page, "chair-missing-mobile");
await page.getByRole("button", { name: "Đóng điều hành", exact: true }).click();
await page.getByTestId("chair-input").focus();
check("chair 390px: the drawer closes, the box is reachable", (await chairDrawer.count()) === 0 && (await page.evaluate(() => document.activeElement?.getAttribute("data-testid"))) === "chair-input");
await context.close();
for (const [width, height] of [[1280, 600], [1440, 900], [1920, 1080]]) {
  resetWorld();
  ({ context, page } = await open({ viewport: { width, height } }));
  await openChair(page, { step: 4, version: 40 }, makeUtterances(12));
  info = await scrollInfo(page);
  check(`chair ${width}x${height}: no page overflow, latest line above the dock, checklist in the side panel, no drawer button`,
    (await noPageOverflow(page)) && info.latestVisible && (await chairAside(page).getByTestId("chair-checklist").isVisible()) && !(await page.getByTestId("chair-open-checklist").isVisible()));
  if (width !== 1440) await shot(page, `chair-step4-${width}x${height}`);
  await context.close();
}


// =============================== Chủ tọa F2: nghị án, quyết định, tuyên án (contract 3.11, 5.4) ===============================
const decisionBodies = [];
const room = (page) => page.getByTestId("deliberation-room");
const findings = (page, field) => room(page).locator(`[data-testid="decision-field-findings"][data-field="${field}"]`);
const REASONING = ("Nhận định mẫu của người học: bị cáo đã lén lút lấy 01 máy tính xách tay của bị hại; lời khai của bị cáo phù hợp với lời khai của người làm chứng "
  + "và vật chứng thu giữ; giá trị tài sản theo kết luận định giá. Bị cáo thành khẩn khai báo, chưa có tiền án, tiền sự (văn bản giả định để kiểm bố cục).");
const CLEAN_DRAFT = { guilty: true, dieu: "173", khoan: "1", diem: [], penalty_type: "tu", penalty_months: 12, fine_vnd: null, suspended: false, probation_months: null,
  applies_dieu_54: false, mitigating: [{ khoan: "1", diem: "s", fact_ids: ["F1"] }], aggravating: [], civil_amount_vnd: 2000000, reasoning_summary: REASONING,
  exhibits: [{ evidence_id: "E1", disposition: "tra_lai" }], defendant_pays_criminal_fee: true, defendant_pays_civil_fee: true };
const AI_DECISION_WORDS = /đáp án|tham khảo|AI đề xuất|phán quyết mẫu|quyết định mẫu|so sánh|đúng\/sai|điểm số/i;
// A presiding session inside the deliberation room (step 10 after "vào phòng nghị án", or step 11).
async function openRoom(page, o = {}, lines = [thuKyLine()]) {
  const c = newChair({ step: 10, version: 60, done: ["vao_nghi_an"], ...o });
  world.role = "chu_toa";
  world.utterances = [...lines];
  world.turn = chairTurn(world, c, chairBodies);
  world.decisionPut = chairDecisionPut(world, c, decisionBodies);
  await openHearing(page, chairState(c), "chu_toa");
  return c;
}
const dialogLog = [];
const logDialogs = (page) => page.on("dialog", (dialog) => {
  dialogLog.push(dialog.message());
  return dialog.type() === "confirm" && !dialogAnswer ? dialog.dismiss() : dialog.accept();
});
const decisionGets = () => world.requests.filter((r) => r.method === "GET" && r.path.endsWith(FAKE)).length;

// --- Main flow, desktop 1440x900 ---
resetWorld();
chairBodies.length = 0;
decisionBodies.length = 0;
dialogAnswer = true;
({ context, page } = await open());
logDialogs(page);
let chairC = await openChair(page, { step: 10, version: 60 });
world.decisionPut = chairDecisionPut(world, chairC, decisionBodies);
check("chair F2 step 10: before 'Vào phòng nghị án' no room; decide and assessors are not offered in the checklist",
  (await room(page).count()) === 0 && (await chairRow(chairAside(page), "chot_quyet_dinh").locator('[data-testid="chair-use-template"], [data-testid="chair-compose"]').count()) === 0
  && (await chairRow(chairAside(page), "y_kien_hoi_tham").locator('[data-testid="chair-use-template"], [data-testid="chair-compose"]').count()) === 0
  && (await chairRow(chairAside(page), "y_kien_hoi_tham").getByTestId("chair-template").count()) === 0
  && (await chairRow(chairAside(page), "chot_quyet_dinh").innerText()).includes("Trong phòng nghị án"));
await oneClick(page, "vao_nghi_an");
check("chair F2 enter: body {item vao_nghi_an} only; the room opens on its own tab, the transcript one tab away",
  JSON.stringify(lastBody()) === JSON.stringify({ expected_step: 10, expected_version: 60, action: "item", item: "vao_nghi_an" })
  && (await room(page).isVisible()) && (await page.getByTestId("room-tab-room").getAttribute("aria-selected")) === "true"
  && !(await page.locator("[data-seq]").first().isVisible()));
const form = room(page).getByTestId("decision-form");
check("chair F2 form: khoản 1-4 from state.decision.form, charged khoản 1 preselected and marked, frames shown (khoản 4: not parsed)",
  (await form.locator('[data-testid^="decision-khoan-"]').count()) === 4 && (await form.getByTestId("decision-khoan-1").isChecked())
  && (await form.getByTestId("decision-group-charge").innerText()).includes("(Viện kiểm sát truy tố)")
  && (await form.getByTestId("decision-frame").first().innerText()).includes("tù từ 6 tháng đến 3 năm")
  && (await form.getByTestId("decision-frame").nth(3).innerText()).includes("chưa tách được khung"));
check("chair F2 form: nothing else preselected (no guilt, no penalty type), 4 ways for the exhibit, fees yes/no with no amount box",
  !(await form.getByTestId("decision-guilty-yes").isChecked()) && !(await form.getByTestId("decision-guilty-no").isChecked())
  && (await form.locator('[data-testid^="decision-penalty-"]:checked').count()) === 0
  && (await form.getByTestId("decision-disposition").locator("option").count()) === 5
  && (await form.getByTestId("decision-group-fees").locator("input[inputmode], input[type=number], input[type=text]").count()) === 0
  && (await form.getByTestId("decision-group-fees").locator('input[type="checkbox"]').count()) === 2);
check("chair F2 form: 'Chưa kiểm tra'; 'Chốt quyết định' disabled; no assessor panel before a clean draft; no AI decision anywhere",
  (await room(page).getByTestId("decision-check-summary").innerText()).includes("Chưa kiểm tra") && (await page.getByTestId("decision-decide").isDisabled())
  && (await page.getByTestId("assessor-panel").count()) === 0 && !AI_DECISION_WORDS.test(await room(page).innerText()));
await shot(page, "chair-room-empty-1440");

// Saving without the two schema-required choices: nothing sent, the reason next to each field.
let roomPutsBefore = decisionBodies.length;
await page.getByTestId("decision-save").click();
await page.waitForFunction(() => document.querySelectorAll('[data-testid="decision-unset"]').length === 2, null, { timeout: 5000 }).catch(() => {});
await settled(page);
check("chair F2 save without guilt/penalty type: no request, both reasons shown next to their fields",
  decisionBodies.length === roomPutsBefore && (await form.getByTestId("decision-unset").count()) === 2);

// A draft with hard errors is saved; each finding sits next to its field, with its basis as a pill.
await form.getByTestId("decision-guilty-yes").check();
await form.getByTestId("decision-penalty-tu").check();
await form.getByTestId("decision-months").fill("12");
await form.getByTestId("decision-reasoning").fill("Nhận định quá ngắn.");
await form.getByTestId("decision-add-mitigating").click();
await form.getByTestId("decision-mitigating-row").first().getByTestId("decision-circumstance-diem").selectOption("s");
check("chair F2 dirty: 'Có thay đổi chưa lưu' and a dot on the room tab", (await page.getByTestId("decision-save-state").getAttribute("data-dirty")) === "true"
  && (await page.getByTestId("room-tab-room").innerText()).includes("●") && (await form.getByTestId("decision-unset").count()) === 0);
await page.getByTestId("decision-save").click();
await settle(page);
const put1 = decisionBodies[decisionBodies.length - 1];
check("chair F2 PUT body: exactly {expected_version, decision}; the 17 contract fields; dieu 173; unchosen exhibit left out",
  Object.keys(put1).sort().join() === "decision,expected_version" && put1.expected_version === 61 && Object.keys(put1.decision).length === 17
  && put1.decision.dieu === "173" && put1.decision.penalty_months === 12 && put1.decision.exhibits.length === 0 && put1.decision.fine_vnd === null
  && JSON.stringify(put1.decision.mitigating) === JSON.stringify([{ khoan: "1", diem: "s", fact_ids: [] }]));
check("chair F2 hard errors next to their fields: reasoning, exhibits, mitigating row 1",
  (await findings(page, "reasoning_summary").getByTestId("decision-error").getAttribute("data-code")) === "reasoning_length"
  && (await findings(page, "exhibits").getByTestId("decision-error").getAttribute("data-code")) === "exhibit_missing"
  && (await findings(page, "mitigating[0]").getByTestId("decision-error").getAttribute("data-code")) === "circumstance_no_fact");
check("chair F2 basis pills open the right article (Điều 260, Điều 106, Điều 326 BLTTHS)",
  (await findings(page, "reasoning_summary").getByRole("button", { name: "Xem toàn văn điểm d khoản 2 Điều 260 Bộ luật Tố tụng hình sự" }).count()) === 1
  && (await findings(page, "exhibits").getByRole("button", { name: "Xem toàn văn khoản 1 Điều 106 Bộ luật Tố tụng hình sự" }).count()) === 1
  && (await findings(page, "mitigating[0]").getByRole("button", { name: "Xem toàn văn khoản 2 Điều 326 Bộ luật Tố tụng hình sự" }).count()) === 1);
check("chair F2 hard errors block 'Chốt quyết định'; summary '3 điểm cần sửa'; saved, not dirty; still no assessor panel",
  (await page.getByTestId("decision-decide").isDisabled()) && (await room(page).getByTestId("decision-check-summary").innerText()).includes("3 điểm cần sửa")
  && (await page.getByTestId("decision-save-state").getAttribute("data-dirty")) === null && (await page.getByTestId("decision-save-state").innerText()).includes("Đã lưu lúc")
  && (await page.getByTestId("assessor-panel").count()) === 0 && (await page.getByTestId("decision-decide-hint").innerText()).includes("Còn 3 điểm cần sửa"));
await shot(page, "chair-room-errors-1440");

// Leaving with unsaved edits asks first; cancelling keeps the page.
await form.getByTestId("decision-reasoning").fill(REASONING);
check("chair F2 edit after save: results marked as the saved draft's", (await room(page).getByTestId("decision-check-stale").count()) === 1
  && (await page.getByTestId("decision-decide").isDisabled()));
dialogAnswer = false;
dialogLog.length = 0;
await page.getByRole("link", { name: "Danh sách phiên tòa" }).first().click();
await waitUntil(() => dialogLog.some((m) => m.includes("chưa lưu")));
await settled(page);
check("chair F2 leave with unsaved edits: asks first; 'cancel' stays on the page with the edit", dialogLog.some((m) => m.includes("chưa lưu"))
  && page.url().endsWith(`/trial/${FAKE}`) && (await form.getByTestId("decision-reasoning").inputValue()) === REASONING);
dialogAnswer = true;

// Fix the errors; two soft warnings stay and do not block.
await form.getByTestId("decision-mitigating-row").first().getByTestId("decision-fact-F1").check();
await form.getByTestId("decision-exhibit-E1").getByTestId("decision-disposition").selectOption("tich_thu_sung_ngan_sach");
await form.getByTestId("decision-civil").fill("3.000.000");
await page.getByTestId("decision-check").click();
await settle(page);
check("chair F2 'Kiểm tra' saves too (PUT, no /turn); civil amount parsed", decisionBodies[decisionBodies.length - 1].decision.civil_amount_vnd === 3000000
  && decisionBodies.length === roomPutsBefore + 2);
check("chair F2 soft warnings next to their fields (civil over claim, confiscation), no error left; summary says they do not block",
  (await findings(page, "civil_amount_vnd").getByTestId("decision-warning").getAttribute("data-code")) === "civil_over_claim"
  && (await findings(page, "exhibits").getByTestId("decision-warning").getAttribute("data-code")) === "exhibit_confiscated_property"
  && (await room(page).getByTestId("decision-error").count()) === 0 && (await room(page).getByTestId("decision-check-summary").innerText()).includes("2 lưu ý (không chặn chốt)"));
check("chair F2 warnings do not block: 'Chốt quyết định' enabled", await page.getByTestId("decision-decide").isEnabled());
const assessorPanel = page.getByTestId("assessor-panel");
check("chair F2 clean draft: the assessor panel appears in the room with the order note verbatim and 'Nghe ý kiến Hội thẩm'",
  (await assessorPanel.count()) === 1 && (await assessorPanel.getByTestId("assessor-order-note").innerText()) === ORDER_NOTE
  && (await assessorPanel.getByTestId("assessor-invite").isEnabled()) && (await room(page).locator('[data-testid="assessor-panel"]').count()) === 1);
await shot(page, "chair-room-warnings-1440");

// The assessors: one click, comments only in the room, never in the transcript.
const utterancesBefore = world.utterances.length;
await assessorPanel.getByTestId("assessor-invite").click();
await settle(page);
check("chair F2 assessors: body {invite y_kien_hoi_tham}, no text", JSON.stringify(lastBody()) === JSON.stringify({ expected_step: 10, expected_version: 63, action: "invite", item: "y_kien_hoi_tham" }));
check("chair F2 assessors: two opinions in the room (agrees / other view), based-on time shown",
  (await assessorPanel.getByTestId("assessor-opinion").count()) === 2 && (await assessorPanel.innerText()).includes("Đồng ý với bản nháp")
  && (await assessorPanel.innerText()).includes("Ý kiến khác") && (await assessorPanel.getByTestId("assessor-based-on").innerText()).includes("Ý kiến dựa trên bản nháp lưu lúc"));
await page.getByTestId("room-tab-transcript").click();
await room(page).waitFor({ state: "hidden", timeout: 5000 }).catch(() => {});
const transcriptText = await page.locator("body").innerText();
check("chair F2 assessors: not in the transcript (no new utterance, no assessor text on the transcript tab)",
  world.utterances.length === utterancesBefore && !transcriptText.includes(ASSESSOR_MARK) && (await room(page).isHidden()));
await page.getByTestId("room-tab-room").click();
await room(page).waitFor({ state: "visible", timeout: 5000 }).catch(() => {});
await animationsDone(page);
await shot(page, "chair-room-assessors-1440");

// Editing after the comments never asks the assessors again.
const turnsBefore = chairBodies.length;
await form.getByTestId("decision-months").fill("14");
check("chair F2 edit after comments: marked as changed since, no invite button again", (await assessorPanel.getByTestId("assessor-based-on").innerText()).includes("không được lấy lại")
  && (await assessorPanel.getByTestId("assessor-invite").count()) === 0 && (await page.getByTestId("decision-decide").isDisabled()));
await page.getByTestId("decision-save").click();
await settle(page);
check("chair F2 save after comments: PUT only, the assessors are not asked again", chairBodies.length === turnsBefore
  && (await assessorPanel.getByTestId("assessor-opinion").count()) === 2 && (await assessorPanel.getByTestId("assessor-based-on").innerText()).includes("không được lấy lại"));

// Lock the decision.
dialogLog.length = 0;
await page.getByTestId("decision-decide").click();
await settle(page);
check("chair F2 decide: asks first, body {decide} only, the form becomes the read-only decision", dialogLog.some((m) => m.startsWith("Chốt quyết định?"))
  && JSON.stringify(lastBody()) === JSON.stringify({ expected_step: 10, expected_version: 65, action: "decide" })
  && (await room(page).getByTestId("decision-locked").count()) === 1 && (await room(page).getByTestId("decision-form").count()) === 0
  && (await room(page).getByTestId("decision-locked").innerText()).includes("Tù có thời hạn 1 năm 2 tháng"));
await shot(page, "chair-room-locked-1440");
await page.getByTestId("trial-advance").click();
await settle(page);
check("chair F2 step 11: advance body target_step 11; room tab now 'Tuyên án'; 'Soạn lời tuyên' offered; the preview is empty",
  lastBody().target_step === 11 && (await page.getByTestId("room-tab-room").innerText()).includes("Tuyên án")
  && (await page.getByTestId("pronounce-prepare").isVisible()) && (await room(page).getByTestId("pronouncement-empty").count()) === 1);

// Writing the judgment: one LLM call - a visible wait with "Hủy chờ".
chairC.slowMs = 1500;
await page.getByTestId("pronounce-prepare").click();
await page.waitForFunction(() => document.querySelector('[data-testid="deliberation-busy"]')?.innerText.includes("Đang soạn lời tuyên án"), null, { timeout: 5000 }).catch(() => {});
check("chair F2 prepare: the dock shows the server status, elapsed seconds and 'Hủy chờ'", (await page.getByTestId("deliberation-busy").innerText()).includes("Đang soạn lời tuyên án")
  && (await page.getByTestId("deliberation-cancel").isVisible()));
await shot(page, "chair-pronounce-waiting-1440");
await page.getByTestId("deliberation-busy").waitFor({ state: "detached", timeout: 10000 }).catch(() => {});
await settle(page);
chairC.slowMs = 0;
check("chair F2 prepare: body {prepare_pronouncement}; preview shown, source 'hệ thống soạn từ quyết định của bạn', no box to edit it",
  JSON.stringify(lastBody()) === JSON.stringify({ expected_step: 11, expected_version: 67, action: "prepare_pronouncement" })
  && (await room(page).getByTestId("pronouncement-preview").innerText()).includes(PRONOUNCE_MARK)
  && (await room(page).getByTestId("pronouncement-source").innerText()).includes("hệ thống soạn từ quyết định của bạn")
  && (await room(page).getByTestId("pronouncement-panel").locator("textarea, input").count()) === 0 && (await page.getByTestId("pronounce-send").isVisible()));
check("chair F2 step 11: no AI decision or model answer anywhere in the room", !AI_DECISION_WORDS.test(await room(page).innerText()));
await shot(page, "chair-pronounce-preview-1440");
dialogLog.length = 0;
await page.getByTestId("pronounce-send").click();
await settle(page);
await page.getByTestId("trial-finished").waitFor({ timeout: 10000 }).catch(() => {});
const lastLine = page.locator("[data-seq]").last();
check("chair F2 pronounce: asks first, body {pronounce}; the hearing ends with 'Mở biên bản'; the judgment is the student's line in the transcript",
  dialogLog.some((m) => m.startsWith("Tuyên án")) && JSON.stringify(lastBody()) === JSON.stringify({ expected_step: 11, expected_version: 68, action: "pronounce" })
  && (await page.getByTestId("trial-finished").innerText()).includes("Mở biên bản") && (await lastLine.isVisible())
  && (await lastLine.innerText()).includes(PRONOUNCE_MARK) && (await lastLine.innerText()).includes("Bạn · Chủ tọa"));
await shot(page, "chair-finished-1440");
await page.getByRole("link", { name: "Mở biên bản" }).click();
await page.getByTestId("trial-record").waitFor({ timeout: 20000 });
const recordBody = await page.getByTestId("trial-record").innerText();
const appendixText = await page.getByTestId("record-appendix").innerText();
check("chair F2 record: IV.2 carries the Điều 323 note; judgment appendix has both notes", recordBody.includes(RETURN_NOTE)
  && appendixText.includes(SYSTEM_DRAFTED_NOTE) && appendixText.indexOf(SYSTEM_DRAFTED_NOTE) < appendixText.indexOf("Về tội danh"));
check("chair F2 record: 'Biên bản nghị án' appendix in order heading -> notes (intro, assessors, minority view) -> fields, labelled 'Hệ thống dựng'",
  appendixText.includes(DELIBERATION_HEADING) && appendixText.indexOf(DELIBERATION_HEADING) < appendixText.indexOf(DELIBERATION_INTRO)
  && appendixText.indexOf(DELIBERATION_INTRO) < appendixText.indexOf(MINORITY_NOTE) && appendixText.indexOf(MINORITY_NOTE) < appendixText.indexOf("Thẩm phán - Chủ tọa phiên tòa: Nguyễn Văn An")
  && (await page.getByTestId("record-appendix").getByTestId("record-content-label").filter({ hasText: "Hệ thống dựng" }).count()) === 1
  && (await page.getByTestId("record-disclaimer").count()) === 2);
await page.evaluate(() => document.querySelector('[data-testid="record-appendix"]')?.scrollIntoView());
await shot(page, "chair-record-appendix-1440");
await context.close();

// The same session reopened after the end: the transcript first, the room still readable.
resetWorld();
({ context, page } = await open());
await openRoom(page, { step: 11, version: 80, done: ["tuyen_an"], draft: CLEAN_DRAFT, draftAt: "2026-10-31T01:00:00.000Z", decided: true, preview: "Lời tuyên mẫu.", completed: true });
check("chair F2 completed session: opens on the transcript, 'Mở biên bản'; the room tab shows the judgment read only",
  (await page.getByTestId("room-tab-transcript").getAttribute("aria-selected")) === "true" && (await page.getByTestId("trial-finished").innerText()).includes("Mở biên bản"));
await page.getByTestId("room-tab-room").click();
check("chair F2 completed session room: 'Đã tuyên', no buttons to act", (await room(page).getByTestId("pronouncement-source").innerText()).includes("Đã tuyên")
  && (await page.getByTestId("pronounce-send").count()) === 0 && (await page.getByTestId("pronounce-prepare").count()) === 0);
await context.close();

// "Hủy chờ": the wait stops, the state is re-read; what the server finished shows up.
resetWorld();
chairBodies.length = 0;
({ context, page } = await open());
{
  const c = await openRoom(page, { step: 11, version: 70, draft: CLEAN_DRAFT, draftAt: "2026-10-31T01:00:00.000Z", decided: true, slowMs: 6000 });
  const gets = decisionGets();
  await page.getByTestId("pronounce-prepare").click();
  await page.getByTestId("deliberation-cancel").waitFor({ timeout: 5000 });
  await page.getByTestId("deliberation-cancel").click();
  await page.getByTestId("trial-soft-notice").waitFor({ timeout: 5000 }).catch(() => {});
  await settled(page);
  check("chair F2 'Hủy chờ': the wait ends at once, notice in Vietnamese, GET re-read, the finished preview shows, no error box",
    (await page.getByTestId("deliberation-busy").count()) === 0 && (await page.getByTestId("trial-soft-notice").innerText()).includes("Đã dừng chờ")
    && decisionGets() > gets && (await room(page).getByTestId("pronouncement-preview").count()) === 1 && (await page.getByTestId("trial-error").count()) === 0);
  c.slowMs = 0;
}
await context.close();

// PUT /decision refusals: every 409 of the route and the HTTP errors - a Vietnamese line, the form as typed stays.
const PUT_409 = {
  trial_not_presiding: "không phải vai Chủ tọa", trial_action_not_allowed: "vừa thay đổi trạng thái", trial_busy: "đang được xử lý",
  trial_not_active: "đã kết thúc hoặc đã bị bỏ", trial_decision_locked: "đã chốt"
};
let putOk = true;
const putFailed = [];
for (const [code, expected] of Object.entries(PUT_409)) {
  resetWorld();
  ({ context, page } = await open());
  const c = await openRoom(page, { draft: { ...CLEAN_DRAFT, reasoning_summary: "ngắn" }, draftAt: "2026-10-31T01:00:00.000Z" });
  if (code === "trial_decision_locked") {
    c.decided = true;
    world.state = chairState(c); // what the re-read GET then shows
  }
  world.decisionPut = (route) => fulfillError(route, 409, code, { state: chairState(c) });
  await room(page).getByTestId("decision-reasoning").fill(`${REASONING} Sửa thêm.`);
  await page.getByTestId("decision-save").click();
  await settle(page);
  const text = await errorLine(page);
  const kept = code === "trial_decision_locked"
    ? (await room(page).getByTestId("decision-locked").count()) === 1
    : (await room(page).getByTestId("decision-reasoning").inputValue()) === `${REASONING} Sửa thêm.`;
  const ok = text.includes(expected) && kept && (await page.getByTestId("trial-composer-dock").isVisible());
  if (!ok) putFailed.push(code);
  putOk = putOk && ok;
  await context.close();
}
check(`chair F2 PUT 409s: Vietnamese line; edits kept (locked: read-only decision) (${putFailed.join(", ") || "all"})`, putOk);
const PUT_HTTP = [[401, "http_error", "Phiên đăng nhập đã hết hạn"], [404, "http_error", "Không tìm thấy phiên tòa"], [422, "validation_error", "không hợp lệ"],
  [429, "rate_limit_exceeded", "thao tác hơi nhanh"], [503, "data_unavailable", "tạm gián đoạn"], [0, "network", "Mất kết nối"]];
let putHttpOk = true;
const putHttpFailed = [];
for (const [status, code, expected] of PUT_HTTP) {
  resetWorld();
  ({ context, page } = await open());
  await openRoom(page);
  world.decisionPut = (route) => (status === 0 ? route.abort("failed") : fulfillError(route, status, code));
  await room(page).getByTestId("decision-guilty-yes").check();
  await room(page).getByTestId("decision-penalty-tu").check();
  await room(page).getByTestId("decision-reasoning").fill(REASONING);
  await page.getByTestId("decision-save").click();
  await settle(page);
  const ok = (await page.getByTestId("trial-error").innerText().catch(() => "")).includes(expected) && (await page.getByTestId("trial-error").innerText()).includes("vẫn còn trên màn hình")
    && (await room(page).getByTestId("decision-reasoning").inputValue()) === REASONING && (await page.getByTestId("decision-save-state").getAttribute("data-dirty")) === "true";
  if (!ok) putHttpFailed.push(status);
  putHttpOk = putHttpOk && ok;
  await context.close();
}
check(`chair F2 PUT 401/404/422/429/503/network: Vietnamese error on screen, the typed form kept and still unsaved (${putHttpFailed.join(", ") || "all"})`, putHttpOk);

// 409 version mismatch on PUT: re-sync, keep the form being edited, then save with the new version.
resetWorld();
decisionBodies.length = 0;
({ context, page } = await open());
{
  const c = await openRoom(page, { draft: CLEAN_DRAFT, draftAt: "2026-10-31T01:00:00.000Z" });
  c.version += 2; // another tab moved the session on
  world.state = chairState(c);
  const gets = decisionGets();
  await room(page).getByTestId("decision-months").fill("20");
  await page.getByTestId("decision-save").click();
  await settle(page);
  check("chair F2 PUT version mismatch: soft notice says the draft is kept, GET re-read, the typed value still there, still unsaved",
    (await page.getByTestId("trial-soft-notice").innerText()).includes("vẫn được giữ") && decisionGets() > gets
    && (await room(page).getByTestId("decision-months").inputValue()) === "20" && (await page.getByTestId("decision-save-state").getAttribute("data-dirty")) === "true");
  await page.getByTestId("decision-save").click();
  await settle(page);
  check("chair F2 after re-sync: saved with the new version", decisionBodies[decisionBodies.length - 1].expected_version === c.version - 1
    && decisionBodies[decisionBodies.length - 1].decision.penalty_months === 20 && (await page.getByTestId("decision-save-state").getAttribute("data-dirty")) === null);
}
await context.close();

// decide refused by the server (a stale state): trial_decision_invalid shows the errors next to the fields; trial_decision_missing asks to save.
for (const [code, expected] of [["trial_decision_invalid", "còn lỗi cần sửa"], ["trial_decision_missing", "lưu bản nháp quyết định"]]) {
  resetWorld();
  ({ context, page } = await open());
  logDialogs(page);
  const c = await openRoom(page, { draft: CLEAN_DRAFT, draftAt: "2026-10-31T01:00:00.000Z" });
  const bad = newChair({ ...c, draft: code === "trial_decision_invalid" ? { ...CLEAN_DRAFT, exhibits: [] } : null });
  world.turn = (route) => fulfillError(route, 409, code, { state: chairState(bad), fields: code === "trial_decision_invalid" ? { errors: ["exhibit_missing"] } : undefined });
  await page.getByTestId("decision-decide").click();
  await settle(page);
  const ok = (await errorLine(page)).includes(expected) && (code !== "trial_decision_invalid" || (await findings(page, "exhibits").getByTestId("decision-error").count()) === 1)
    && (await page.getByTestId("decision-decide").isDisabled());
  check(`chair F2 decide -> 409 ${code}: Vietnamese line, 'Chốt' locked again${code === "trial_decision_invalid" ? ", errors next to the fields" : ""}`, ok);
  await context.close();
}
// prepare/pronounce refusals: 409 trial_pronouncement_missing re-syncs.
resetWorld();
({ context, page } = await open());
logDialogs(page);
{
  const c = await openRoom(page, { step: 11, version: 70, draft: CLEAN_DRAFT, draftAt: "2026-10-31T01:00:00.000Z", decided: true, preview: "Lời tuyên mẫu." });
  world.turn = (route) => {
    world.state = chairState({ ...c, preview: null });
    return fulfillError(route, 409, "trial_pronouncement_missing", { state: world.state });
  };
  await page.getByTestId("pronounce-send").click();
  await settle(page);
  check("chair F2 pronounce -> 409 trial_pronouncement_missing: Vietnamese line, 'Soạn lời tuyên' offered again",
    (await errorLine(page)).includes("Chưa có lời tuyên") && (await page.getByTestId("pronounce-prepare").count()) === 1);
}
await context.close();

// Phone 390x844 and three desktop sizes: the room is the main column, the dock with the actions stays on screen.
resetWorld();
({ context, page } = await open({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }));
await openRoom(page, { draft: { ...CLEAN_DRAFT, reasoning_summary: "ngắn" }, draftAt: "2026-10-31T01:00:00.000Z" }, makeUtterances(12));
{
  const dock = await page.getByTestId("trial-composer-dock").boundingBox();
  check(`chair F2 390px: no page overflow, the room shown, the dock (${Math.round(dock.height)}px) on screen with all three actions`,
    (await noPageOverflow(page)) && (await room(page).isVisible()) && dock.y + dock.height <= 844 + 1 && dock.height <= 844 * 0.35
    && (await page.getByTestId("decision-save").isVisible()) && (await page.getByTestId("decision-decide").isVisible()));
  await shot(page, "chair-room-mobile-390");
  await room(page).getByTestId("decision-reasoning").focus();
  await room(page).getByTestId("decision-reasoning").scrollIntoViewIfNeeded();
  await scrollSettled(page);
  const box = await room(page).getByTestId("decision-reasoning").boundingBox();
  const dock2 = await page.getByTestId("trial-composer-dock").boundingBox();
  check("chair F2 390px typing the reasoning: the box is visible above the dock, the save button reachable", box.y < dock2.y && (await page.getByTestId("decision-save").isVisible()));
  await shot(page, "chair-room-mobile-390-reasoning");
  await room(page).getByTestId("decision-reasoning").fill(REASONING);
  await page.getByTestId("decision-check").click();
  await settle(page);
  check("chair F2 390px: 'Kiểm tra' works, warnings/no errors, the assessor panel fits", (await room(page).getByTestId("decision-error").count()) === 0
    && (await noPageOverflow(page)) && (await page.getByTestId("assessor-panel").isVisible()));
  await page.getByTestId("assessor-panel").scrollIntoViewIfNeeded();
  await shot(page, "chair-room-mobile-390-assessors");
}
await context.close();
for (const [width, height] of [[1280, 600], [1440, 900], [1920, 1080]]) {
  resetWorld();
  ({ context, page } = await open({ viewport: { width, height } }));
  await openRoom(page, { draft: { ...CLEAN_DRAFT, exhibits: [] }, draftAt: "2026-10-31T01:00:00.000Z" }, makeUtterances(12));
  const dock = await page.getByTestId("trial-composer-dock").boundingBox();
  const roomBox = await room(page).boundingBox();
  const gap = await page.evaluate(() => {
    const dockEl = document.querySelector('[data-testid="trial-composer-dock"]');
    let scroller = dockEl.parentElement;
    while (scroller && !/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)) scroller = scroller.parentElement;
    scroller.scrollTop = scroller.scrollHeight;
    return { docOverViewport: document.documentElement.scrollHeight - window.innerHeight, belowDock: window.innerHeight - dockEl.getBoundingClientRect().bottom };
  });
  await frames(page);
  check(`chair F2 ${width}x${height}: no overflow, the room ≥ 520px wide (${Math.round(roomBox.width)}px), the dock on screen, no empty space under it (${Math.round(gap.belowDock)}px), no page scroll`,
    (await noPageOverflow(page)) && roomBox.width >= 520 && dock.y + dock.height <= height + 1 && gap.belowDock <= 40 && gap.docOverViewport <= 0
    && (await chairAside(page).isVisible()));
  if (width !== 1440) await shot(page, `chair-room-${width}x${height}`);
  await context.close();
}

// Other roles at steps 10-11: nothing of the room, the record without the deliberation appendix.
for (const role of ["ksv", "bi_cao", "nguoi_xem", "thu_ky"]) {
  resetWorld();
  world.role = role;
  ({ context, page } = await open());
  await openHearing(page, baseState({ current_step: 10, step_title: "Nghị án", allowed_actions: ["advance:11"], ...(role === "nguoi_xem" ? { procedure_note: procedureNote(10) } : {}) }), role);
  check(`${role} step 10: no deliberation room, tabs or decision dock`, (await page.getByTestId("deliberation-room").count()) === 0
    && (await page.getByTestId("room-tabs").count()) === 0 && (await page.getByTestId("decision-dock").count()) === 0);
  await context.close();
}
resetWorld();
({ context, page } = await open());
await page.goto(`${BASE}/trial/${FAKE}/record`);
await page.getByTestId("trial-record").waitFor({ timeout: 20000 });
check("ksv record: no 'Biên bản nghị án', no 'Hệ thống dựng', judgment appendix unchanged (one note)",
  !(await page.getByTestId("trial-record").innerText()).includes(DELIBERATION_HEADING) && (await page.getByText("Hệ thống dựng").count()) === 0
  && !(await page.getByTestId("record-appendix").innerText()).includes(SYSTEM_DRAFTED_NOTE));
await context.close();

// Contract 5.4 additions (13/11/2026) against the same screens with and without them: blocked_reason,
// labels from catalogue (no copy in the frontend), final_statement_done for the Điều 324 hint.
const SERVER_KHAI_MAC = "Khai mạc phiên tòa (nhãn của máy chủ)";
const chairLabelLine = (seq, step, key, text) => utt(seq, step, "CHU_TOA", text, { is_user: true, speaker_role: "Chủ tọa", procedure_item: key });
const blockedText = (page, key) => chairRow(chairAside(page), key).getByTestId("chair-blocked-reason").innerText().catch(() => null);
for (const legacy of [false, true]) {
  const tag = legacy ? "older backend" : "new fields";
  resetWorld();
  chairBodies.length = 0;
  ({ context, page } = await open());
  answerDialogs(page);
  // Step 2 before khai mạc.
  await openChair(page, { step: 2, legacy });
  check(`chair ${tag}: a blocked row says ${legacy ? "the generic 'Chưa làm được lúc này'" : "the server's blocked_reason text"}; the available row says nothing`,
    (await blockedText(page, "hoi_thay_doi")) === (legacy ? "Chưa làm được lúc này" : "Cần làm trước: Khai mạc, đọc quyết định đưa vụ án ra xét xử.")
    && (await chairRow(chairAside(page), "hoi_thay_doi").getByTestId("chair-blocked-reason").getAttribute("data-code")) === (legacy ? null : "prerequisite_missing")
    && (await chairRow(chairAside(page), "khai_mac").getByTestId("chair-blocked-reason").count()) === 0);
  // Step 8: an `after` item and the Điều 323 return before the first round.
  await openChair(page, { step: 8, legacy });
  check(`chair ${tag}: step 8 before round 1, vòng 2 and the return explain themselves`,
    legacy
      ? (await blockedText(page, "vong_2")) === "Chưa làm được lúc này" && (await blockedText(page, "tro_lai_xet_hoi")) === "Chưa làm được lúc này"
      : (await blockedText(page, "vong_2")) === "Cần làm trước: Mời đối đáp (vòng 1)." && (await blockedText(page, "tro_lai_xet_hoi")) === "Cần làm trước: Mời đối đáp (vòng 1)."
        && (await blockedText(page, "ket_thuc_tranh_luan")) === "Cần làm trước: Mời đối đáp (vòng 1).");
  // Step 3: a step-2 line in the transcript is labelled from the catalogue (here a label only the
  // server has); an older backend leaves it unlabelled rather than guessing.
  {
    const c = newChair({ step: 3, legacy, done: [] });
    world.role = "chu_toa";
    world.utterances = [thuKyLine(), chairLabelLine(2, 2, "khai_mac", "Tôi tuyên bố khai mạc phiên tòa (mẫu).")];
    world.turn = chairTurn(world, c, chairBodies);
    const st = chairState(c);
    if (!legacy) st.presiding.catalogue.khai_mac.label = SERVER_KHAI_MAC;
    await openHearing(page, st, "chu_toa");
    const label = page.locator('[data-seq="2"]').getByTestId("trial-procedure-item");
    check(`chair ${tag}: an earlier step's procedure_item ${legacy ? "is left unlabelled" : "is labelled from presiding.catalogue"}`,
      legacy ? (await label.count()) === 0 : (await label.innerText()).includes(SERVER_KHAI_MAC));
  }
  // Step 9: the last words invited and stored, or still being said (flag false).
  {
    const c = newChair({ step: 9, legacy, done: ["moi_loi_sau_cung"] });
    world.turn = chairTurn(world, c, chairBodies);
    world.utterances = [thuKyLine()];
    await openHearing(page, chairState(c), "chu_toa");
    check(`chair ${tag}: step 9 after the last words, the hint cites khoản 2 Điều 324`, (await page.getByTestId("trial-step-hint").innerText()).includes("khoản 2 Điều 324"));
    if (!legacy) {
      await openHearing(page, chairState(c, { final_statement_done: false }), "chu_toa");
      check("chair new fields: step 9 with final_statement_done false (last words not stored yet), no Điều 324 line although the item is done",
        !(await page.getByTestId("trial-step-hint").innerText()).includes("Điều 324") && (await page.getByTestId("trial-step-hint").innerText()).includes("lời sau cùng"));
    }
  }
  await context.close();
}

// Other roles: no presiding UI anywhere.
for (const role of ["ksv", "bi_cao", "nguoi_xem"]) {
  resetWorld();
  world.role = role;
  ({ context, page } = await open());
  await openHearing(page, role === "nguoi_xem" ? baseState({ current_step: 5, allowed_actions: ["advance:6"], procedure_note: procedureNote(5) }) : baseState(), role);
  check(`${role}: no 'Điều hành' panel or presiding composer`, (await page.getByTestId("chair-checklist").count()) === 0 && (await page.getByTestId("chair-composer").count()) === 0
    && (await page.getByRole("tab", { name: "Điều hành" }).count()) === 0);
  await context.close();
}

// =============================== Modal layers: expanded case file, phone drawers ===============================
// Scroll lock, focus trap, Esc on the top layer only, focus back to the opener (also when the click
// did not focus it, as in Safari), focus to <body> when the opener is gone.
const SCROLLER_JS = `(() => { let c = document.querySelector('[data-testid="trial-composer-dock"]').parentElement;
  while (c && !/(auto|scroll)/.test(getComputedStyle(c).overflowY)) c = c.parentElement; return c; })()`;
const pageScrollTop = (page) => page.evaluate(`${SCROLLER_JS}.scrollTop`);
const setPageScrollTop = (page, top) => page.evaluate(`(${SCROLLER_JS}).scrollTop = ${top}`);
const focusInside = (page, name) => page.waitForFunction((label) => document.querySelector(`[role="dialog"][aria-label="${label}"]`)?.contains(document.activeElement) === true,
  name, { timeout: 5000, polling: 50 }).then(() => true, () => false);
const bodyLocked = (page, locked) => page.waitForFunction((want) => (getComputedStyle(document.body).overflow === "hidden") === want, locked, { timeout: 5000, polling: 50 })
  .then(() => true, () => false);
const isActive = (locator) => locator.evaluate((el) => el === document.activeElement).catch(() => false);
const waitActive = (page, locator) => locator.elementHandle({ timeout: 5000 }).then((handle) => page.waitForFunction((el) => el === document.activeElement, handle, { timeout: 5000, polling: 50 }))
  .then(() => true, () => false);
// A wheel over the backdrop must not move the page. Proven against a second wheel over a small
// scrolling box put inside the layer for the test: once that box has scrolled, the first wheel has
// been handled too (no fixed wait).
async function wheelOverBackdropIgnored(page, dialogName, [x, y]) {
  const before = await pageScrollTop(page);
  await page.mouse.move(x, y);
  await page.mouse.wheel(0, -400);
  const box = await page.evaluate((label) => {
    const dialog = document.querySelector(`[role="dialog"][aria-label="${label}"]`);
    const probe = document.createElement("div");
    probe.setAttribute("data-e2e-wheel-probe", "");
    probe.style.cssText = "position:fixed;right:8px;bottom:8px;width:80px;height:80px;overflow:auto;z-index:100;background:transparent";
    probe.innerHTML = '<div style="height:400px"></div>';
    dialog.appendChild(probe);
    const r = probe.getBoundingClientRect();
    return [r.left + r.width / 2, r.top + r.height / 2];
  }, dialogName);
  await page.mouse.move(box[0], box[1]);
  await page.mouse.wheel(0, 200);
  const probed = await page.waitForFunction(() => document.querySelector("[data-e2e-wheel-probe]").scrollTop > 0, null, { timeout: 5000, polling: 50 }).then(() => true, () => false);
  await page.evaluate(() => document.querySelector("[data-e2e-wheel-probe]")?.remove());
  const after = await pageScrollTop(page);
  return { ok: probed && after === before, why: `page ${before} -> ${after}, probe scrolled: ${probed}` };
}
// After the layer closed, the same wheel does scroll the page (the check above can fail).
async function wheelScrollsPage(page, [x, y]) {
  const before = await pageScrollTop(page);
  await page.mouse.move(x, y);
  await page.mouse.wheel(0, -400);
  return page.waitForFunction(([js, top]) => eval(js).scrollTop !== top, [SCROLLER_JS, before], { timeout: 5000, polling: 50 }).then(() => true, () => false);
}
async function tabStaysInside(page, name, presses = 12) {
  for (let i = 0; i < presses; i++) await page.keyboard.press("Tab");
  const forward = await page.evaluate((label) => document.querySelector(`[role="dialog"][aria-label="${label}"]`).contains(document.activeElement), name);
  for (let i = 0; i < presses; i++) await page.keyboard.press("Shift+Tab");
  const backward = await page.evaluate((label) => document.querySelector(`[role="dialog"][aria-label="${label}"]`).contains(document.activeElement), name);
  return forward && backward;
}

// Desktop: "Hồ sơ vụ án (mở rộng)".
{
  const EXPANDED = "Hồ sơ vụ án (mở rộng)";
  resetWorld();
  ({ context, page } = await open({ viewport: { width: 1440, height: 900 } }));
  await openHearing(page, baseState());
  const expandButton = page.getByRole("button", { name: "Mở rộng hồ sơ vụ án" });
  await expandButton.click();
  const expanded = page.getByRole("dialog", { name: EXPANDED });
  await expanded.waitFor({ timeout: 5000 });
  // Scrolled after opening: clicking the opener scrolls it into view first.
  await setPageScrollTop(page, 300);
  check("expanded case file: rendered on <body>, focus inside, page scroll locked",
    (await expanded.evaluate((el) => el.parentElement === document.body)) && (await focusInside(page, EXPANDED)) && (await bodyLocked(page, true)));
  const wheel = await wheelOverBackdropIgnored(page, EXPANDED, [330, 450]);
  check(`expanded case file: a wheel on the backdrop does not scroll the page (${wheel.why})`, wheel.ok);
  check("expanded case file: Tab and Shift+Tab stay inside", await tabStaysInside(page, EXPANDED));
  await page.keyboard.press("Escape");
  check("expanded case file: Esc closes it, focus back on 'Mở rộng' without moving the page, scroll unlocked",
    (await expanded.count()) === 0 && (await waitActive(page, expandButton)) && (await bodyLocked(page, false)) && (await pageScrollTop(page)) === 300);
  check("expanded case file: once closed, the same wheel scrolls the page", await wheelScrollsPage(page, [330, 450]));
  // Esc closes the top layer only: a law dialog opened from inside the expanded case file.
  await expandButton.click();
  await expanded.waitFor({ timeout: 5000 });
  const innerPill = expanded.getByRole("button", { name: /Xem toàn văn/ }).first();
  await innerPill.click();
  await page.getByTestId("article-modal").getByText("Đoạn điều luật giả định số 30", { exact: false }).waitFor({ timeout: 10000 });
  await page.keyboard.press("Escape");
  check("expanded + law dialog: Esc closes the law dialog only; focus back on its pill inside the case file; still locked",
    (await page.getByTestId("article-modal").count()) === 0 && (await expanded.count()) === 1 && (await waitActive(page, innerPill)) && (await bodyLocked(page, true)));
  await page.keyboard.press("Escape");
  check("expanded + law dialog: a second Esc closes the case file, focus on 'Mở rộng', unlocked",
    (await expanded.count()) === 0 && (await waitActive(page, expandButton)) && (await bodyLocked(page, false)));
  // A click that does not focus the button (Safari): focus still returns to it.
  await page.evaluate(() => document.activeElement?.blur());
  await expandButton.evaluate((el) => el.click());
  await expanded.waitFor({ timeout: 5000 });
  await page.keyboard.press("Escape");
  check("expanded case file, opened by a click that did not focus the button (Safari): focus returns to 'Mở rộng'",
    (await expanded.count()) === 0 && (await waitActive(page, expandButton)));
  // Same for the law dialog: the pill, not document.activeElement.
  const sidePill = page.locator('aside[aria-label="Hồ sơ vụ án"]').getByRole("button", { name: /Xem toàn văn/ }).first();
  await page.evaluate(() => document.activeElement?.blur());
  await sidePill.evaluate((el) => el.click());
  await page.getByTestId("article-modal").waitFor({ timeout: 5000 });
  await page.keyboard.press("Escape");
  check("law dialog opened by a click that did not focus the pill (Safari): focus returns to the pill", (await page.getByTestId("article-modal").count()) === 0 && (await waitActive(page, sidePill)));
  // The pill removed while the dialog is open: focus lands on <body>, no page error.
  const errorsBefore = consoleMessages.filter((m) => /Uncaught|TypeError/.test(m)).length;
  await sidePill.click();
  await page.getByTestId("article-modal").waitFor({ timeout: 5000 });
  await sidePill.evaluate((el) => { el.dataset.e2eGone = "1"; el.style.display = "none"; el.replaceWith(el.cloneNode(true)); });
  await page.keyboard.press("Escape");
  check("law dialog whose pill is gone: closes, focus on <body>, no page error",
    (await page.getByTestId("article-modal").count()) === 0 && (await page.waitForFunction(() => document.activeElement === document.body, null, { timeout: 5000, polling: 50 }).then(() => true, () => false))
    && consoleMessages.filter((m) => /Uncaught|TypeError/.test(m)).length === errorsBefore);
  await context.close();
}

// Phone: the case-file drawer (every role), the clerk's notes, the presiding judge's checklist.
for (const [label, role, state, openerName, chair] of [
  ["Hồ sơ vụ án", "ksv", baseState(), "Hồ sơ vụ án", false],
  ["Ghi chép", "thu_ky", baseState({ current_step: 3, allowed_actions: ["advance:4"], clerk_prompt: clerkPrompt(3) }), "Ghi chép", false],
  ["Điều hành", "chu_toa", null, null, true]
]) {
  resetWorld();
  chairBodies.length = 0;
  ({ context, page } = await open({ viewport: { width: 390, height: 844 } }));
  answerDialogs(page);
  // A transcript long enough for the page to scroll.
  if (chair) await openChair(page, { step: 4, version: 40 }, makeUtterances(24));
  else await openHearing(page, state, role);
  const opener = chair ? page.getByTestId("chair-open-checklist") : page.getByRole("button", { name: openerName, exact: true });
  await opener.click();
  const drawerLayer = page.getByRole("dialog", { name: label });
  await drawerLayer.waitFor({ timeout: 5000 });
  // Scrolled after opening: clicking the opener scrolls it into view first.
  await setPageScrollTop(page, 300);
  check(`drawer '${label}' 390x844: on <body>, focus on its close button, page scroll locked`,
    (await drawerLayer.evaluate((el) => el.parentElement === document.body)) && (await waitActive(page, drawerLayer.getByRole("button", { name: `Đóng ${label.toLowerCase()}`, exact: true })))
    && (await bodyLocked(page, true)));
  const wheel = await wheelOverBackdropIgnored(page, label, [20, 420]);
  check(`drawer '${label}': a wheel on the backdrop does not scroll the page (${wheel.why})`, wheel.ok);
  check(`drawer '${label}': Tab and Shift+Tab stay inside`, await tabStaysInside(page, label));
  await page.keyboard.press("Escape");
  check(`drawer '${label}': Esc closes it, focus back on its button without moving the page, scroll unlocked`,
    (await drawerLayer.count()) === 0 && (await waitActive(page, opener)) && (await bodyLocked(page, false)) && (await pageScrollTop(page)) === 300);
  check(`drawer '${label}': once closed, the same wheel scrolls the page`, await wheelScrollsPage(page, [20, 420]));
  await page.evaluate(() => document.activeElement?.blur());
  await opener.evaluate((el) => el.click());
  await drawerLayer.waitFor({ timeout: 5000 });
  await page.getByRole("button", { name: `Đóng ${label.toLowerCase()}`, exact: true }).click();
  check(`drawer '${label}', opened by a click that did not focus the button (Safari), closed with its X: focus returns to the button`,
    (await drawerLayer.count()) === 0 && (await waitActive(page, opener)));
  if (chair) {
    // The step button points at the missing items by opening the drawer: Esc gives focus back to it.
    await page.getByTestId("trial-advance").click();
    await drawerLayer.waitFor({ timeout: 5000 });
    await page.keyboard.press("Escape");
    check("drawer 'Điều hành' opened by the step button: Esc returns focus to the step button", (await drawerLayer.count()) === 0 && (await waitActive(page, page.getByTestId("trial-advance"))));
    // An action from the drawer: the composer (and its button) is replaced while the AI answers, so
    // focus falls back to <body> instead of a stale element.
    await opener.click();
    await drawerLayer.waitFor({ timeout: 5000 });
    const sent = chairBodies.length;
    await drawerLayer.getByTestId("chair-item-moi_hoi_tham_hoi").getByTestId("chair-use-template").click();
    check("drawer 'Điều hành': an action closes it; its opener was replaced, focus on <body>",
      (await waitUntil(() => chairBodies.length === sent + 1)) && (await drawerLayer.count()) === 0
      && (await page.waitForFunction(() => document.activeElement === document.body, null, { timeout: 5000, polling: 50 }).then(() => true, () => false))
      && !(await isActive(opener)));
  }
  await context.close();
}

// =============================== Law dialog stacking ===============================
// Regression: the full-text dialog used to render inside the pill's own stacking context
// ("relative z-10" on /trial/new), so later cards' pills painted over it. Every pill and every
// positioned element behind the dialog, plus a grid of points, must hit the overlay or the dialog.
async function lawDialogLeaks(page) {
  await page.getByTestId("article-modal").getByText("Đoạn điều luật giả định số 30", { exact: false }).waitFor({ timeout: 10000 });
  return page.evaluate(() => {
    const overlay = document.querySelector('[data-testid="article-modal-overlay"]');
    const behind = [...document.querySelectorAll("body *")].filter((el) => {
      if (overlay.contains(el)) return false;
      const cs = getComputedStyle(el);
      return el.matches('button[aria-label^="Xem toàn văn"]') || cs.position === "fixed" || cs.position === "sticky" || cs.zIndex !== "auto";
    });
    const points = [];
    for (const el of behind) {
      const r = el.getBoundingClientRect();
      const x = r.left + r.width / 2;
      const y = r.top + r.height / 2;
      if (r.width > 0 && r.height > 0 && x >= 0 && y >= 0 && x < innerWidth && y < innerHeight) points.push([x, y, el.getAttribute("aria-label") ?? el.tagName]);
    }
    for (let i = 1; i < 6; i++) for (let j = 1; j < 6; j++) points.push([(innerWidth * i) / 6, (innerHeight * j) / 6, "grid"]);
    const leaks = points.filter(([x, y]) => !overlay.contains(document.elementFromPoint(x, y))).map(([, , what]) => what);
    const pills = behind.filter((el) => el.matches('button[aria-label^="Xem toàn văn"]')).length;
    return { inBody: overlay.parentElement === document.body, tested: points.length, pills, leaks };
  });
}
// Polls a page predicate until it holds; false after the timeout (never a fixed sleep).
const lawDialogWait = (page, predicate, timeout = 5000) => page.waitForFunction(predicate, null, { timeout, polling: 50 }).then(() => true, () => false);
const lawDialogOk = (r) => r.inBody && r.leaks.length === 0;
const lawDialogDesc = (r) => `${r.tested} points, ${r.pills} pills behind, leaks: ${r.leaks.join(", ") || "none"}`;

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  const tag = `${viewport.width}x${viewport.height}`;
  resetWorld();
  world.config = config({ user_roles: ALL_ROLES });
  ({ context, page } = await open({ viewport }));
  await page.goto(`${BASE}/trial/new`);
  await page.getByTestId("role-ksv").waitFor({ timeout: 20000 });
  const opener = page.getByTestId("role-ksv").getByRole("button", { name: /Xem toàn văn/ }).first();
  await opener.click();
  let leaks = await lawDialogLeaks(page);
  check(`law dialog /trial/new ${tag}: portal on body, nothing of the page above it (${lawDialogDesc(leaks)})`, lawDialogOk(leaks) && leaks.pills >= 5);
  await shot(page, `law-dialog-new-${tag}`);
  // Three separate conditions, each polled until it holds (5s), so a failure names the one that broke.
  check(`law dialog /trial/new ${tag}: focus moves inside the dialog`,
    await lawDialogWait(page, () => document.querySelector('[data-testid="article-modal"]')?.contains(document.activeElement) === true));
  check(`law dialog /trial/new ${tag}: background scroll locked`,
    await lawDialogWait(page, () => getComputedStyle(document.body).overflow === "hidden"));
  check(`law dialog /trial/new ${tag}: dialog scrolls inside itself`, await lawDialogWait(page, () => {
    const card = document.querySelector('[data-testid="article-modal"]');
    return card !== null && card.scrollHeight > card.clientHeight && /(auto|scroll)/.test(getComputedStyle(card).overflowY);
  }));
  await page.keyboard.press("Tab");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Shift+Tab");
  check(`law dialog /trial/new ${tag}: Tab stays inside the dialog`, await page.evaluate(() => document.querySelector('[data-testid="article-modal"]').contains(document.activeElement)));
  // Print emulation last: hiding the overlay (display: none) can blur the focused close button in
  // the live document, which a real print never does, so it must not run before the focus checks.
  await page.emulateMedia({ media: "print" });
  check(`law dialog /trial/new ${tag}: not printed`,
    await lawDialogWait(page, () => getComputedStyle(document.querySelector('[data-testid="article-modal-overlay"]')).display === "none"));
  await page.emulateMedia({ media: "screen" });
  await page.keyboard.press("Escape");
  check(`law dialog /trial/new ${tag}: Esc closes, focus back on the pill, scroll unlocked`, (await page.getByTestId("article-modal").count()) === 0
    && (await opener.evaluate((el) => el === document.activeElement)) && (await page.evaluate(() => getComputedStyle(document.body).overflow !== "hidden")));
  const selectedBefore = await page.getByTestId("role-luat_su").getByRole("radio").getAttribute("aria-checked");
  await opener.click();
  await page.getByTestId("article-modal").waitFor({ timeout: 5000 });
  // Measure the dialog only once its text has loaded: the loading state is shorter, and the box
  // then grows over a point that was outside it (seen once in three full runs).
  await lawDialogWait(page, () => document.querySelector('[data-testid="article-modal"]')?.textContent.includes("Đoạn điều luật giả định số 30") === true);
  // A backdrop point over the Luật sư card, outside the dialog box.
  const luatSuBox = await page.getByTestId("role-luat_su").boundingBox();
  const modalBox = await page.getByTestId("article-modal").boundingBox();
  const backdropPoint = [[luatSuBox.x + 8, luatSuBox.y + 8], [luatSuBox.x + luatSuBox.width - 8, luatSuBox.y + luatSuBox.height - 8], [luatSuBox.x + 8, luatSuBox.y + luatSuBox.height - 8]]
    .find(([x, y]) => y >= 0 && y < viewport.height && (x < modalBox.x || x > modalBox.x + modalBox.width || y < modalBox.y || y > modalBox.y + modalBox.height)) ?? [4, 4];
  await page.mouse.click(backdropPoint[0], backdropPoint[1]);
  check(`law dialog /trial/new ${tag}: click on the backdrop closes it and does not pick the card under it`, (await page.getByTestId("article-modal").count()) === 0
    && (await page.getByTestId("role-luat_su").getByRole("radio").getAttribute("aria-checked")) === selectedBefore);
  await context.close();
}

// Hearing, desktop: the case-file pill in the side panel (sticky banner, step bar and dock behind).
resetWorld();
({ context, page } = await open());
await openHearing(page, baseState());
await page.locator('aside[aria-label="Hồ sơ vụ án"]').getByRole("button", { name: /Xem toàn văn/ }).first().click();
let lawLeaks = await lawDialogLeaks(page);
check(`law dialog hearing 1440x900 (case file): nothing of the page above it (${lawDialogDesc(lawLeaks)})`, lawDialogOk(lawLeaks));
await shot(page, "law-dialog-hearing-casefile");
await context.close();

// Observer on a phone: the procedure-note pill inside the sticky dock.
resetWorld();
({ context, page } = await open({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }));
await openHearing(page, baseState({ current_step: 5, allowed_actions: ["advance:6"], procedure_note: procedureNote(5) }), "nguoi_xem");
await page.getByTestId("trial-procedure-note").getByRole("button", { name: /Xem toàn văn/ }).first().click();
lawLeaks = await lawDialogLeaks(page);
check(`law dialog observer 390x844 (dock): nothing of the page above it (${lawDialogDesc(lawLeaks)})`, lawDialogOk(lawLeaks));
await context.close();

// Chair on a phone: a basis pill inside the "Điều hành" drawer; Esc closes the dialog only.
resetWorld();
chairBodies.length = 0;
({ context, page } = await open({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }));
await openChair(page, { step: 4, version: 40 });
await page.getByTestId("chair-open-checklist").click();
const lawDrawer = page.getByRole("dialog", { name: "Điều hành" });
await lawDrawer.getByTestId("chair-checklist").waitFor({ timeout: 5000 });
await lawDrawer.getByRole("button", { name: /Xem toàn văn/ }).first().click();
lawLeaks = await lawDialogLeaks(page);
check(`law dialog chair drawer 390x844: above the drawer, nothing of the page above it (${lawDialogDesc(lawLeaks)})`, lawDialogOk(lawLeaks));
await shot(page, "law-dialog-chair-drawer");
await page.keyboard.press("Escape");
check("law dialog chair drawer: Esc closes the dialog, the drawer stays open", (await page.getByTestId("article-modal").count()) === 0 && (await lawDrawer.count()) === 1);
await context.close();

// =============================== Chat: the answer survives /chat -> /chat/<id> ===============================
// The first answer of a new conversation moves the URL to /chat/<conversation_id>; the answer must
// stay on screen (and come back from GET /api/chat/conversations/<id> after a reload). A citation chip
// opens the law dialog above everything on the page.
const CHAT_QUESTION = "Điều kiện tạm giam bị can là gì? (câu hỏi mẫu)";
const answerShown = (page) => page.waitForFunction((text) => [...document.querySelectorAll("main *, body *")].some((el) => el.childElementCount === 0 && el.textContent?.includes(text.slice(0, 40))),
  CHAT_ANSWER, { timeout: 10000, polling: 50 }).then(() => true, () => false);
for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  const tag = `${viewport.width}x${viewport.height}`;
  resetWorld();
  ({ context, page } = await open({ viewport }));
  await page.goto(`${BASE}/chat`);
  const chatBox = page.getByPlaceholder("Hỏi về Luật Tố tụng Hình sự...");
  await chatBox.waitFor({ timeout: 20000 });
  await chatBox.fill(CHAT_QUESTION);
  const listReads = () => world.requests.filter((r) => r.method === "GET" && r.path === "/api/chat/conversations").length;
  const listReadsBefore = listReads();
  await chatBox.press("Enter");
  const moved = await page.waitForURL("**/chat/e2e-conv-1", { timeout: 15000 }).then(() => true, () => false);
  const detailGets = () => world.requests.filter((r) => r.method === "GET" && r.path === "/api/chat/conversations/e2e-conv-1").length;
  // The sidebar re-reads the list on every pathname change: once it has, the /chat/<id> page has
  // mounted and run its effects (a refetch that would clear the answer included).
  const listRead = await waitUntil(() => listReads() > listReadsBefore);
  const shownAfterMove = await answerShown(page);
  const measured = {
    url: new URL(page.url()).pathname, queries: world.chat.queries.length, firstBody: JSON.stringify(world.chat.queries[0] ?? null), detailGets: detailGets(),
    questionShown: (await page.getByText(CHAT_QUESTION).count()) > 0, answerShown: shownAfterMove, listRead
  };
  if (!(measured.questionShown && measured.answerShown)) console.log(`  chat ${tag} measured: ${JSON.stringify({ ...measured, firstBody: measured.firstBody.length })}`);
  check(`chat ${tag}: one POST /api/chat/query without conversation_id, URL moves to /chat/<id>`,
    moved && measured.queries === 1 && JSON.stringify(world.chat.queries[0]) === JSON.stringify({ question: CHAT_QUESTION }));
  check(`chat ${tag}: after the URL change the question and the answer are still shown (no refetch needed: ${measured.detailGets} GET)`,
    measured.questionShown && measured.answerShown);
  // The citation chips of the answer; one opens the law dialog, which must be the top layer.
  const chip = page.getByRole("button", { name: `Điều ${CHAT_CITATIONS[0].dieu_number} ${CHAT_CITATIONS[0].law_version}` });
  check(`chat ${tag}: both citation chips shown under the answer`, (await chip.count()) === 1
    && (await page.getByRole("button", { name: `Điều ${CHAT_CITATIONS[1].dieu_number} ${CHAT_CITATIONS[1].law_version}` }).count()) === 1);
  // Without the chips (the answer lost, see the check above) the dialog checks below fail rather
  // than wait 30 s for a click.
  const chipShown = (await chip.count()) === 1;
  if (chipShown) {
    await chip.click();
    await page.getByTestId("article-modal").getByText("Đoạn điều luật giả định số 30", { exact: false }).waitFor({ timeout: 10000 });
  }
  const chatLeaks = !chipShown ? { inBody: false, tested: 0, leaks: ["no citation chip to open the dialog from"] } : await page.evaluate(() => {
    const overlay = document.querySelector('[data-testid="article-modal-overlay"]');
    const floating = [...document.querySelectorAll("body *")].filter((el) => {
      if (overlay.contains(el)) return false;
      const cs = getComputedStyle(el);
      return /^Điều \d+ /.test(el.textContent ?? "") && el.tagName === "BUTTON" || cs.position === "fixed" || cs.position === "sticky" || cs.zIndex !== "auto";
    });
    const points = [];
    for (const el of floating) {
      const r = el.getBoundingClientRect();
      const x = r.left + r.width / 2;
      const y = r.top + r.height / 2;
      if (r.width > 0 && r.height > 0 && x >= 0 && y >= 0 && x < innerWidth && y < innerHeight) points.push([x, y, el.tagName]);
    }
    for (let i = 1; i < 6; i++) for (let j = 1; j < 6; j++) points.push([(innerWidth * i) / 6, (innerHeight * j) / 6, "grid"]);
    const leaks = points.filter(([x, y]) => !overlay.contains(document.elementFromPoint(x, y))).map(([, , what]) => what);
    return { inBody: overlay.parentElement === document.body, tested: points.length, leaks };
  });
  check(`chat ${tag}: the law dialog from a citation chip is on top (${chatLeaks.tested} points, leaks: ${chatLeaks.leaks.join(", ") || "none"})`,
    chatLeaks.inBody && chatLeaks.leaks.length === 0);
  await shot(page, `chat-law-dialog-${tag}`);
  await page.keyboard.press("Escape");
  check(`chat ${tag}: Esc closes the law dialog, focus back on the chip, the answer still there`,
    (await page.getByTestId("article-modal").count()) === 0 && (await waitActive(page, chip)) && (await answerShown(page)));
  // A reload of /chat/<id> reads the conversation back from the server.
  const getsBefore = detailGets();
  await page.reload();
  check(`chat ${tag}: reloading /chat/<id> reads the conversation back (GET) and shows the answer`,
    (await answerShown(page)) && detailGets() === getsBefore + 1 && (await page.getByText(CHAT_QUESTION).count()) > 0);
  check(`chat ${tag}: no horizontal page scroll`, await noPageOverflow(page));
  await context.close();
}

// Regression for the handoff race: the same answer delivered (a) in one burst, as the buffered Rule 9
// path does, and (b) as events 150 ms apart. Either way, after the move to /chat/<id> the question,
// the answer and the citation chips are there, and the page did not re-read the conversation.
for (const gapMs of [0, 150]) {
  const tag = gapMs === 0 ? "(a) one burst" : `(b) events ${gapMs} ms apart`;
  resetWorld();
  ({ context, page } = await open());
  if (gapMs > 0) {
    // Re-streams the fake's answer block by block.
    await context.addInitScript((gap) => {
      const original = window.fetch;
      window.fetch = async (input, init) => {
        const url = input instanceof Request ? input.url : String(input);
        if (!url.endsWith("/api/chat/query")) return original(input, init);
        const response = await original(input, init);
        const blocks = (await response.text()).split("\n\n").filter(Boolean).map((block) => `${block}\n\n`);
        const encoder = new TextEncoder();
        const body = new ReadableStream({
          async start(controller) {
            for (const block of blocks) {
              await new Promise((resolve) => setTimeout(resolve, gap));
              controller.enqueue(encoder.encode(block));
            }
            controller.close();
          }
        });
        return new Response(body, { status: 200, headers: { "content-type": "text/event-stream" } });
      };
    }, gapMs);
  }
  await page.goto(`${BASE}/chat`);
  const chatBox = page.getByPlaceholder("Hỏi về Luật Tố tụng Hình sự...");
  await chatBox.waitFor({ timeout: 20000 });
  await chatBox.fill(CHAT_QUESTION);
  const listReadsBefore = world.requests.filter((r) => r.method === "GET" && r.path === "/api/chat/conversations").length;
  await chatBox.press("Enter");
  const moved = await page.waitForURL("**/chat/e2e-conv-1", { timeout: 15000 }).then(() => true, () => false);
  // The sidebar's re-read on the new pathname: the /chat/<id> page has mounted and run its effects.
  await waitUntil(() => world.requests.filter((r) => r.method === "GET" && r.path === "/api/chat/conversations").length > listReadsBefore);
  const shown = await answerShown(page);
  const chips = await page.getByRole("button", { name: /^Điều (119|88) BLTTHS 2015$/ }).count();
  const detailGets = world.requests.filter((r) => r.method === "GET" && r.path === "/api/chat/conversations/e2e-conv-1").length;
  check(`chat handoff ${tag}: on /chat/<id> the question, the answer and both citation chips are shown; no GET of the conversation (${detailGets})`,
    moved && shown && (await page.getByText(CHAT_QUESTION).count()) > 0 && chips === 2 && detailGets === 0);
  await context.close();
}

// Rule 9 regeneration (docs/rule9-stream): the server sends "Đang đối chiếu trích dẫn..." then
// "Đang kiểm lại trích dẫn..." before the one answer_delta. Events 400 ms apart so each status is
// on screen long enough to observe; the waiting bubble must show each status in turn, then the
// answer once (not twice) with its chips, and no status left behind.
{
  resetWorld();
  world.chat.recheck = true;
  ({ context, page } = await open());
  await context.addInitScript((gap) => {
    const original = window.fetch;
    window.fetch = async (input, init) => {
      const url = input instanceof Request ? input.url : String(input);
      if (!url.endsWith("/api/chat/query")) return original(input, init);
      const response = await original(input, init);
      const blocks = (await response.text()).split("\n\n").filter(Boolean).map((block) => `${block}\n\n`);
      const encoder = new TextEncoder();
      const body = new ReadableStream({
        async start(controller) {
          for (const block of blocks) {
            await new Promise((resolve) => setTimeout(resolve, gap));
            controller.enqueue(encoder.encode(block));
          }
          controller.close();
        }
      });
      return new Response(body, { status: 200, headers: { "content-type": "text/event-stream" } });
    };
  }, 400);
  await page.goto(`${BASE}/chat`);
  const chatBox = page.getByPlaceholder("Hỏi về Luật Tố tụng Hình sự...");
  await chatBox.waitFor({ timeout: 20000 });
  await chatBox.fill(CHAT_QUESTION);
  await chatBox.press("Enter");
  const sawStatus = async (text) => page.waitForFunction((t) => document.body.innerText.includes(t), text, { timeout: 5000 })
    .then(() => true, () => false);
  const crossCheckShown = await sawStatus(CHAT_STATUS_CROSS_CHECKING);
  const recheckShown = await sawStatus(CHAT_STATUS_RECHECKING);
  const answered = await page.waitForFunction((a) => document.body.innerText.includes(a), CHAT_ANSWER, { timeout: 8000 })
    .then(() => true, () => false);
  await page.waitForURL("**/chat/e2e-conv-1", { timeout: 15000 }).catch(() => {});
  await settled(page);
  const measured = await page.evaluate(({ answer, statuses }) => {
    const text = document.body.innerText;
    return { answerCount: text.split(answer).length - 1, statusesLeft: statuses.filter((s) => text.includes(s)) };
  }, { answer: CHAT_ANSWER, statuses: [CHAT_STATUS_RETRIEVING, CHAT_STATUS_CROSS_CHECKING, CHAT_STATUS_RECHECKING] });
  const chips = await page.getByRole("button", { name: /^Điều (119|88) BLTTHS 2015$/ }).count();
  check(`chat rule 9 recheck: "${CHAT_STATUS_CROSS_CHECKING}" then "${CHAT_STATUS_RECHECKING}" shown while waiting`,
    crossCheckShown && recheckShown);
  check(`chat rule 9 recheck: then the answer once (${measured.answerCount}), both chips (${chips}), no status left (${measured.statusesLeft.join(", ") || "none"})`,
    answered && measured.answerCount === 1 && chips === 2 && measured.statusesLeft.length === 0);
  check("chat rule 9 recheck: no horizontal page scroll", await noPageOverflow(page));
  await context.close();
}

const badConsole = consoleMessages.filter((m) => m.includes(TRANSCRIPT_MARKER) || m.includes("Chú giải mẫu") || m.includes(CLERK_MARK) || m.includes(DEF_MARK) || m.includes(CHAIR_MARK) || m.includes(ASSESSOR_MARK) || m.includes(PRONOUNCE_MARK) || m.includes(REASONING.slice(0, 40)) || m.includes(IDENTITY_PREFILL.slice(0, 30)) || m.includes(CLERK_PREFILL.slice(0, 40)) || /Uncaught|TypeError/.test(m));
if (process.env.E2E_DEBUG) badConsole.forEach((m) => console.log(`  console: ${m.slice(0, 200)}`));
// Regression: nothing may stretch the document past the record (absolutely positioned sr-only labels
// used to resolve against <body>, leaving hundreds of px of empty page under the h-screen frame).
for (const [width, height] of [[1440, 900], [1920, 1080]]) {
  resetWorld();
  ({ context, page } = await open({ viewport: { width, height } }));
  await page.goto(`${BASE}/trial/${FAKE}/record`);
  await page.getByTestId("trial-record").waitFor({ timeout: 20000 });
  await settled(page);
  const gap = await page.evaluate(() => {
    const card = document.querySelector('[data-testid="trial-record"]');
    let scroller = card.parentElement;
    while (scroller && !/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)) scroller = scroller.parentElement;
    scroller.scrollTop = scroller.scrollHeight;
    window.scrollTo(0, document.documentElement.scrollHeight);
    const cardBottom = card.getBoundingClientRect().bottom + window.scrollY;
    return { docOverCard: document.documentElement.scrollHeight - cardBottom, docOverViewport: document.documentElement.scrollHeight - window.innerHeight };
  });
  check(`record ${width}x${height}: document ends ≤ 120px below the record (${Math.round(gap.docOverCard)}px), no page scroll (${gap.docOverViewport}px)`,
    gap.docOverCard <= 120 && gap.docOverViewport <= 0);
  await context.close();
}

// =============================== Vở ghi ===============================
await runNotesChecks({ open, shot, waitUntil, consoleMessages });

// =============================== Trắc nghiệm từ Vở ghi (B8-1) ===============================
await runNoteQuizChecks({ open, shot, waitUntil });

// =============================== Kiểm tra ghi chú với luật (B7) ===============================
await runNoteCheckChecks({ open, shot, waitUntil });

// =============================== Landing page ===============================
await runLandingChecks({ open, shot, waitUntil });

// =============================== Polish checks ===============================
await runPolishChecks({ open, shot, waitUntil });
const badConsoleAfterLanding = consoleMessages.filter((m) => /Uncaught|TypeError/.test(m));
if (process.env.E2E_DEBUG) badConsoleAfterLanding.forEach((m) => console.log(`  console: ${m.slice(0, 200)}`));

check("console: no transcript text, no page errors", badConsole.length === 0 && badConsoleAfterLanding.length === 0);
await browser.close();
console.log(failureCount() === 0 ? "ALL PASS" : `${failureCount()} FAILED`);
