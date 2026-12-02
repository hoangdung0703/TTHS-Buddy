"""GET /api/public/legal/articles/{dieu} - the landing page's anonymous article lookup. Fake Qdrant
client, no network, no LLM."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

try:
    from fastapi.testclient import TestClient

    from app.api.legal import PUBLIC_LAW_VERSIONS
    from app.core.rate_limit import limiter
    from app.main import app
except Exception as error:  # no .env in a fresh clone: app.main cannot build its settings
    raise unittest.SkipTest(f"app not importable here: {type(error).__name__}")

BLHS = PUBLIC_LAW_VERSIONS["blhs"]
BLTTHS = PUBLIC_LAW_VERSIONS["bltths"]


class FakeQdrant:
    """Answers scroll() from a fixed set of chunks with the same payload-equality filter semantics."""

    def __init__(self, chunks):
        self.chunks = chunks
        self.calls = []

    def scroll(self, collection_name, scroll_filter, limit, with_payload):
        self.calls.append(collection_name)
        wanted = {cond.key: cond.match.value for cond in scroll_filter.must}
        hits = [SimpleNamespace(payload=c) for c in self.chunks
                if all(c.get(key) == value for key, value in wanted.items())]
        return hits[:limit], None


def chunk(dieu, law_version, text, title="Tiêu đề", source_type="legal_text", khoan=None):
    return {"source_type": source_type, "dieu_number": dieu, "law_version": law_version, "khoan_number": khoan,
            "dieu_title": title, "source_document": "Bộ luật TTHS.pdf", "chunk_text": text}


class PublicLegalRouteTest(unittest.TestCase):
    def setUp(self):
        self.qdrant = FakeQdrant([
            chunk("173", BLHS, "Điều 173. Tội trộm cắp tài sản\n1. Người nào trộm cắp tài sản...",
                  title="Tội trộm cắp tài sản"),
            chunk("61", BLTTHS, "Điều 61. Bị cáo\n1. Bị cáo là người...", title="Bị cáo"),
            chunk("217a", BLHS, "Điều 217a. Tội vi phạm quy định...", title="Tội vi phạm quy định"),
            chunk("1", "Nghị định 250/2025/NĐ-CP", "Điều 1. Phạm vi điều chỉnh", title="Phạm vi"),
            chunk("173", None, "Giáo trình bàn về Điều 173", source_type="academic_reference"),
        ])
        self.saved_state = {key: getattr(app.state, key, None) for key in ("qdrant_client", "settings")}
        app.state.qdrant_client = self.qdrant
        app.state.settings = SimpleNamespace(qdrant_collection="test-collection")
        limiter.reset()
        limiter.enabled = True
        self.client = TestClient(app)

    def tearDown(self):
        for key, value in self.saved_state.items():
            setattr(app.state, key, value)
        limiter.reset()

    def get(self, path, ip="198.51.100.7"):
        return self.client.get(path, headers={"X-Forwarded-For": ip})

    def test_found_without_auth_returns_only_the_article(self):
        response = self.get("/api/public/legal/articles/173?code=blhs")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), {"dieu_number", "dieu_title", "law_version", "source_document", "full_text"})
        self.assertEqual(body["dieu_number"], "173")
        self.assertEqual(body["dieu_title"], "Tội trộm cắp tài sản")
        self.assertEqual(body["law_version"], BLHS)

    def test_code_selects_the_statute(self):
        self.assertEqual(self.get("/api/public/legal/articles/61?code=bltths").json()["law_version"], BLTTHS)
        self.assertEqual(self.get("/api/public/legal/articles/61?code=blhs").status_code, 404)

    def test_letter_suffix_is_accepted(self):
        self.assertEqual(self.get("/api/public/legal/articles/217a?code=blhs").status_code, 200)

    def test_missing_article_is_a_clear_404(self):
        response = self.get("/api/public/legal/articles/999?code=bltths")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "article_not_found")

    def test_only_bltths_and_blhs_are_reachable(self):
        # Other documents in the corpus (here Nghị định 250) and academic text are never returned.
        for path in ("/api/public/legal/articles/1?code=nd250", "/api/public/legal/articles/1",
                     "/api/public/legal/articles/173?code=BLHS-%20V%C4%83n"):
            response = self.get(path)
            self.assertEqual(response.status_code, 422, path)
            self.assertEqual(response.json()["error"]["code"], "invalid_article_reference")

    def test_strict_parse_rejects_before_any_lookup(self):
        for dieu in ("0", "012", "1734", "17a3", "173A", "abc", "173%20", "-1", "173.1"):
            response = self.get(f"/api/public/legal/articles/{dieu}?code=blhs")
            self.assertEqual(response.status_code, 422, dieu)
        self.assertEqual(self.qdrant.calls, [])

    def test_rate_limited_per_ip(self):
        statuses = [self.get("/api/public/legal/articles/173?code=blhs").status_code for _ in range(21)]
        self.assertEqual(statuses[:20], [200] * 20)
        self.assertEqual(statuses[20], 429)
        self.assertEqual(self.get("/api/public/legal/articles/173?code=blhs").json()["error"]["code"],
                         "rate_limit_exceeded")
        # Another client is not affected.
        self.assertEqual(self.get("/api/public/legal/articles/173?code=blhs", ip="203.0.113.9").status_code, 200)

    def test_rate_limit_key_uses_the_proxy_appended_address(self):
        # A client-forged leftmost X-Forwarded-For entry does not buy a fresh bucket.
        for index in range(20):
            self.get("/api/public/legal/articles/173?code=blhs", ip=f"10.0.0.{index}, 198.51.100.7")
        self.assertEqual(self.get("/api/public/legal/articles/173?code=blhs", ip="10.9.9.9, 198.51.100.7")
                         .status_code, 429)

    def test_shared_ceiling_across_ips(self):
        statuses = [self.get("/api/public/legal/articles/61?code=bltths", ip=f"192.0.2.{i % 250}.{i // 250}")
                    .status_code for i in range(301)]
        self.assertEqual(statuses[:300], [200] * 300)
        self.assertEqual(statuses[300], 429)

    def test_authenticated_route_still_requires_auth(self):
        response = self.client.get("/api/legal/articles/173", params={"law_version": BLHS})
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
