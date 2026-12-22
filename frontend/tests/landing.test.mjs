// Unit tests for the landing page's pure modules: the article lookup parser, the post-sign-in
// redirect guard and the ?role= preselection. Node's built-in runner loads the .ts files directly.
import assert from "node:assert/strict";
import { test } from "node:test";

import { OAUTH_NEXT_STORAGE_KEY, safeNextPath, signInPath } from "../src/lib/authRedirect.ts";
import { parseArticleQuery, PUBLIC_STATUTES, publicStatuteCode } from "../src/lib/publicLegal.ts";
import { ROLE_CARDS, roleFromQuery } from "../src/lib/trialRoles.ts";

test("parseArticleQuery reads the usual ways of writing an article", () => {
  assert.deepEqual(parseArticleQuery("Điều 173 BLHS"), { dieu: "173", code: "blhs" });
  assert.deepEqual(parseArticleQuery("  điều   61   bltths "), { dieu: "61", code: "bltths" });
  assert.deepEqual(parseArticleQuery("Điều 61"), { dieu: "61", code: "bltths" });
  assert.deepEqual(parseArticleQuery("173 blhs"), { dieu: "173", code: "blhs" });
  assert.deepEqual(parseArticleQuery("Đ.217a BLHS"), { dieu: "217a", code: "blhs" });
  assert.deepEqual(parseArticleQuery("Điều 309 Bộ luật Tố tụng hình sự"), { dieu: "309", code: "bltths" });
  assert.deepEqual(parseArticleQuery("Điều 51 Bộ luật Hình sự 2015"), { dieu: "51", code: "blhs" });
  assert.deepEqual(parseArticleQuery("Điều 61 TTHS"), { dieu: "61", code: "bltths" });
  // Decomposed Vietnamese (NFD, as some keyboards send it) is normalised first.
  assert.deepEqual(parseArticleQuery("Điều 173 BLHS".normalize("NFD")), { dieu: "173", code: "blhs" });
});

test("parseArticleQuery rejects what the backend would reject", () => {
  for (const input of ["", "Điều", "Điều 0 BLHS", "Điều 012 BLHS", "Điều 1734 BLHS", "Điều 173 Nghị định 250", "Điều 173 BLDS", "abc", "Điều 17a3", "Điều 173đ BLHS", "khoản 2 Điều 61"]) {
    assert.equal(parseArticleQuery(input), null, input);
  }
});

test("public statutes map to their corpus law_version and back", () => {
  for (const code of Object.keys(PUBLIC_STATUTES)) {
    assert.equal(publicStatuteCode(PUBLIC_STATUTES[code].lawVersion), code);
  }
  assert.equal(publicStatuteCode("Nghị định 250/2025/NĐ-CP"), null);
});

test("safeNextPath keeps same-origin paths only", () => {
  assert.equal(safeNextPath("/trial/new?role=ksv"), "/trial/new?role=ksv");
  for (const bad of [null, undefined, "", "https://evil.example", "//evil.example", "/\\evil.example", "javascript:alert(1)", "/a\nb", "trial", "/" + "a".repeat(600)]) {
    assert.equal(safeNextPath(bad), "/dashboard", String(bad));
  }
});

test("signInPath carries the target page", () => {
  assert.equal(signInPath("/trial/new?role=ksv"), "/login?next=%2Ftrial%2Fnew%3Frole%3Dksv");
  assert.equal(signInPath("/quiz", "/register"), "/register?next=%2Fquiz");
  assert.equal(signInPath("/dashboard"), "/login");
  assert.equal(signInPath("//evil.example"), "/login");
  assert.ok(!/trial/i.test(OAUTH_NEXT_STORAGE_KEY));
});

test("roleFromQuery accepts the six role keys only", () => {
  assert.equal(ROLE_CARDS.length, 6);
  for (const card of ROLE_CARDS) {
    assert.equal(roleFromQuery(`?role=${card.key}`), card.key);
  }
  assert.equal(roleFromQuery("?role=admin"), null);
  assert.equal(roleFromQuery(""), null);
});
