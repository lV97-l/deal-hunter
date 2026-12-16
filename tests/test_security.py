"""Security hardening tests for public Deal Hunter deployment."""

from __future__ import annotations

from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient

from web.app import create_app
from web.engine import SearchEngine
from web.security import is_safe_http_url


def _make_empty_engine(tmp_path: Path) -> SearchEngine:
    db = tmp_path / "test.db"
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE products (
            id INTEGER PRIMARY KEY,
            site TEXT, external_id TEXT, title TEXT, url TEXT,
            image_url TEXT, category TEXT, current_price REAL,
            in_stock INTEGER, last_seen_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE price_history (
            id INTEGER PRIMARY KEY,
            product_id INTEGER, price REAL, in_stock INTEGER, recorded_at TEXT
        )
        """
    )
    conn.commit()
    conn.close()
    return SearchEngine(
        local_db=db,
        github_db=tmp_path / "gh.db",
        watchlist_db=tmp_path / "wl.db",
    )


def test_is_safe_http_url():
    assert is_safe_http_url("https://www.zara.com/tr/tr/item.html")
    assert is_safe_http_url("http://example.com/p")
    assert is_safe_http_url("")
    assert not is_safe_http_url("javascript:alert(1)")
    assert not is_safe_http_url("JAVASCRIPT:alert(1)")
    assert not is_safe_http_url("data:text/html,<script>alert(1)</script>")
    assert not is_safe_http_url("vbscript:msgbox(1)")


def test_security_headers_and_hsts(tmp_path: Path):
    eng = _make_empty_engine(tmp_path)
    app = create_app(engine=eng, enable_background_sync=False, cloud_mode=True, app_password="")
    client = TestClient(app)

    r_html = client.get("/", headers={"X-Forwarded-Proto": "https"})
    assert r_html.status_code == 200
    assert r_html.headers["x-content-type-options"] == "nosniff"
    assert r_html.headers["x-frame-options"] == "DENY"
    assert r_html.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in r_html.headers["permissions-policy"]
    assert "frame-ancestors 'none'" in r_html.headers["content-security-policy"]
    assert "max-age=31536000" in r_html.headers["strict-transport-security"]

    r_api = client.get("/api/health")
    assert r_api.status_code == 200
    assert r_api.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none';"


def test_cloud_mode_disables_docs_and_server_watchlist_writes(tmp_path: Path):
    eng = _make_empty_engine(tmp_path)
    app = create_app(engine=eng, enable_background_sync=False, cloud_mode=True, app_password="")
    client = TestClient(app)

    assert client.get("/docs").status_code == 404
    assert client.get("/redoc").status_code == 404
    assert client.get("/openapi.json").status_code == 404

    assert client.get("/api/watchlist").status_code == 403
    assert (
        client.post(
            "/api/watchlist",
            json={
                "site": "itopya",
                "external_id": "1",
                "title": "Test",
                "url": "https://example.com/1",
            },
        ).status_code
        == 403
    )
    assert client.delete("/api/watchlist?site=itopya&external_id=1").status_code == 403

    meta = client.get("/api/meta").json()
    assert meta["can_sync"] is False
    assert meta["watchlist_mode"] == "localstorage"


def test_cloud_sync_requires_admin_key(tmp_path: Path, monkeypatch):
    eng = _make_empty_engine(tmp_path)
    monkeypatch.setattr(eng, "sync_github_db", lambda: {"ok": True, "synced": True})

    # Fail-closed when ADMIN_API_KEY is not set
    app_no_key = create_app(
        engine=eng, enable_background_sync=False, cloud_mode=True, app_password="", admin_api_key=""
    )
    c1 = TestClient(app_no_key)
    assert c1.post("/api/sync").status_code == 403

    # Enforces exact X-Admin-Key when configured
    app_key = create_app(
        engine=eng,
        enable_background_sync=False,
        cloud_mode=True,
        app_password="",
        admin_api_key="super-secret-admin-key",
    )
    c2 = TestClient(app_key)
    assert c2.post("/api/sync").status_code == 403
    assert c2.post("/api/sync", headers={"X-Admin-Key": "wrong"}).status_code == 403
    r_ok = c2.post("/api/sync", headers={"X-Admin-Key": "super-secret-admin-key"})
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is True


def test_watchlist_lookup_rejects_bad_urls_and_excessive_items(tmp_path: Path):
    eng = _make_empty_engine(tmp_path)
    app = create_app(engine=eng, enable_background_sync=False, cloud_mode=True, app_password="")
    client = TestClient(app)

    r_xss = client.post(
        "/api/watchlist/lookup",
        json={
            "items": [
                {
                    "site": "itopya",
                    "external_id": "1",
                    "title": "XSS",
                    "url": "javascript:alert(1)",
                }
            ]
        },
    )
    assert r_xss.status_code == 422

    too_many = [
        {"site": "itopya", "external_id": str(i), "url": f"https://example.com/{i}"}
        for i in range(105)
    ]
    r_cap = client.post("/api/watchlist/lookup", json={"items": too_many})
    assert r_cap.status_code == 422


def test_rate_limiting_and_payload_size_cap(tmp_path: Path):
    eng = _make_empty_engine(tmp_path)
    app = create_app(
        engine=eng,
        enable_background_sync=False,
        cloud_mode=True,
        app_password="TestPassword123!",
        enable_rate_limit=True,
    )
    client = TestClient(app)

    # 5 login attempts allowed per minute per IP; 6th returns 429
    for _ in range(5):
        r = client.post(
            "/api/auth/login",
            json={"password": "wrong"},
            headers={"CF-Connecting-IP": "203.0.113.10"},
        )
        assert r.status_code == 401

    r6 = client.post(
        "/api/auth/login",
        json={"password": "wrong"},
        headers={"CF-Connecting-IP": "203.0.113.10"},
    )
    assert r6.status_code == 429
    assert "retry-after" in r6.headers

    # Different IP is unaffected
    r_other = client.post(
        "/api/auth/login",
        json={"password": "wrong"},
        headers={"CF-Connecting-IP": "203.0.113.11"},
    )
    assert r_other.status_code == 401

    # Oversized POST payload (>64 KB) rejected with 413
    r_big = client.post(
        "/api/watchlist/lookup",
        content=b"a" * (70 * 1024),
        headers={"Content-Type": "application/json", "Content-Length": str(70 * 1024)},
    )
    assert r_big.status_code == 413


def test_robots_and_security_txt(tmp_path: Path):
    eng = _make_empty_engine(tmp_path)
    app = create_app(engine=eng, enable_background_sync=False, cloud_mode=True, app_password="")
    client = TestClient(app)

    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert "Disallow: /api/" in robots.text
    assert "GPTBot" in robots.text

    sec = client.get("/.well-known/security.txt")
    assert sec.status_code == 200
    assert "Contact:" in sec.text


def test_pwa_manifest_icons_and_mobile_viewport(tmp_path: Path):
    from web.site_config import SiteConfigStore

    eng = _make_empty_engine(tmp_path)
    store = SiteConfigStore(local_dir=tmp_path / "assets", gcs_bucket="")
    app = create_app(
        engine=eng,
        enable_background_sync=False,
        cloud_mode=True,
        app_password="",
        admin_api_key="AdminSecret123!",
        site_config_store=store,
    )
    client = TestClient(app)

    html = client.get("/").text
    assert "user-scalable=no" in html
    assert "apple-touch-icon" in html
    assert '/manifest.json' in html

    m = client.get("/manifest.json")
    assert m.status_code == 200
    mdata = m.json()
    assert mdata["display"] == "standalone"
    assert len(mdata["icons"]) == 2

    assert client.get("/apple-touch-icon.png").status_code == 200
    assert client.get("/static/pwa/icon-192.png").status_code == 200
    assert client.get("/static/pwa/icon-512.png").status_code == 200


def test_admin_studio_auth_theme_and_logo_upload(tmp_path: Path):
    import io
    from PIL import Image
    from web.site_config import SiteConfigStore

    eng = _make_empty_engine(tmp_path)
    store = SiteConfigStore(local_dir=tmp_path / "assets", gcs_bucket="")
    app = create_app(
        engine=eng,
        enable_background_sync=False,
        cloud_mode=True,
        app_password="",
        admin_api_key="SuperAdmin99!",
        site_config_store=store,
    )
    client = TestClient(app)

    # Admin page served with noindex
    r_page = client.get("/admin")
    assert r_page.status_code == 200
    assert "noindex" in r_page.headers.get("x-robots-tag", "")

    # Unauthenticated writes blocked
    assert client.post("/api/admin/site-config", json={"site_name": "Hacked"}).status_code == 403
    assert client.post("/api/admin/logo", content=b"fake").status_code == 403

    # Wrong password rejected
    assert client.post("/api/admin/login", json={"password": "wrong"}).status_code == 401

    # Valid admin login sets HttpOnly cookie
    r_login = client.post("/api/admin/login", json={"password": "SuperAdmin99!"})
    assert r_login.status_code == 200
    assert r_login.json()["authenticated"] is True

    # Update theme settings
    r_upd = client.post(
        "/api/admin/site-config",
        json={
            "site_name": "Fiyat Radar",
            "accent_color": "#38bdf8",
            "card_radius": 16,
        },
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["config"]["site_name"] == "Fiyat Radar"
    assert r_upd.json()["config"]["accent_color"] == "#38bdf8"
    assert r_upd.json()["config"]["card_radius"] == 16

    # Invalid image upload rejected
    assert client.post("/api/admin/logo", content=b"not-an-image").status_code == 400

    # Valid PNG upload generates custom logo + PWA icons
    buf = io.BytesIO()
    Image.new("RGBA", (128, 128), (34, 197, 94, 255)).save(buf, format="PNG")
    r_logo = client.post("/api/admin/logo", content=buf.getvalue())
    assert r_logo.status_code == 200
    assert r_logo.json()["config"]["has_custom_logo"] is True

    # Apple touch icon now returns 180x180 generated PNG
    icon_bytes = client.get("/apple-touch-icon.png").content
    with Image.open(io.BytesIO(icon_bytes)) as im:
        assert im.size == (180, 180)

    # Reset reverts to defaults
    r_rst = client.post("/api/admin/site-config/reset")
    assert r_rst.status_code == 200
    assert r_rst.json()["config"]["site_name"] == "Deal Hunter"
    assert r_rst.json()["config"]["has_custom_logo"] is False


def test_img_proxy_blocks_ssrf_and_arbitrary_urls(tmp_path: Path):
    eng = _make_empty_engine(tmp_path)
    app = create_app(engine=eng, enable_background_sync=False, cloud_mode=True, app_password="")
    client = TestClient(app)

    # AWS/GCP metadata SSRF attempt must be blocked (403)
    assert client.get("/api/img-proxy?url=http://169.254.169.254/latest/meta-data/").status_code == 403
    # Arbitrary external URL not in DB must be blocked (403)
    assert client.get("/api/img-proxy?url=https://evil.example.com/pixel.png").status_code == 403
    # Non-http scheme must be blocked (403)
    assert client.get("/api/img-proxy?url=file:///etc/passwd").status_code == 403


def test_gzip_etag_read_cache_and_immutable_assets(tmp_path: Path):
    eng = _make_empty_engine(tmp_path)
    app = create_app(engine=eng, enable_background_sync=False, cloud_mode=True, app_password="")
    client = TestClient(app)

    # 1) GZip compression active on HTML > 500 bytes
    r_html = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert r_html.status_code == 200
    assert r_html.headers.get("content-encoding") == "gzip"

    # 2) /api/meta returns weak ETag + Cache-Control and honors If-None-Match -> 304
    r_meta = client.get("/api/meta")
    assert r_meta.status_code == 200
    etag = r_meta.headers.get("etag")
    assert etag and etag.startswith('W/"')
    assert "stale-while-revalidate" in r_meta.headers.get("cache-control", "")

    r_304 = client.get("/api/meta", headers={"If-None-Match": etag})
    assert r_304.status_code == 304

    # 3) /api/search returns ETag + honors 304
    r_s = client.get("/api/search?domain=pc")
    assert r_s.status_code == 200
    s_etag = r_s.headers.get("etag")
    assert s_etag
    assert client.get("/api/search?domain=pc", headers={"If-None-Match": s_etag}).status_code == 304

    # 4) Versioned PWA assets are immutable, unversioned are not
    r_imm = client.get("/static/pwa/logo.png?v=12345")
    assert r_imm.status_code == 200
    assert "immutable" in r_imm.headers.get("cache-control", "")

    r_imm2 = client.get("/static/pwa/apple-touch-icon-12345.png")
    assert r_imm2.status_code == 200
    assert "immutable" in r_imm2.headers.get("cache-control", "")

    r_unver = client.get("/apple-touch-icon.png")
    assert r_unver.status_code == 200
    assert "immutable" not in r_unver.headers.get("cache-control", "")


def test_inditex_swatch_filter_does_not_reject_gamegaraj_r_suffix():
    from web.engine import _is_bad_product_image

    # GameGaraj real laptop photo ending with -r.jpg MUST be allowed
    assert _is_bad_product_image(
        "https://gamegaraj.mncdn.com/mnresize/300/300/Products%2FLaptop%2FGamegaraj%2FNTBGRJUN456S0019%2FNTBGRJUN456S0019-cantali-r.jpg"
    ) is False
    # Inditex (Bershka / Zara) flat color swatch ending with -r.jpg MUST still be rejected
    assert _is_bad_product_image(
        "https://static.bershka.net/assets/public/1234/5678/02011234800-r.jpg"
    ) is True


def test_csrf_protection_blocks_cross_site_mutations(tmp_path: Path):
    eng = _make_empty_engine(tmp_path)
    app = create_app(
        engine=eng,
        enable_background_sync=False,
        cloud_mode=True,
        app_password="",
        admin_api_key="AdminSecret99!",
    )
    client = TestClient(app)

    # Cross-site Origin on state-changing POST is rejected with 403
    r_origin = client.post(
        "/api/admin/login",
        json={"password": "AdminSecret99!"},
        headers={"Origin": "https://evil.example.com"},
    )
    assert r_origin.status_code == 403

    # Sec-Fetch-Site: cross-site is rejected with 403
    r_sfs = client.post(
        "/api/admin/site-config/reset",
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert r_sfs.status_code == 403

    # Origin: null is rejected with 403
    r_null = client.post(
        "/api/admin/login",
        json={"password": "AdminSecret99!"},
        headers={"Origin": "null"},
    )
    assert r_null.status_code == 403

    # Same-origin request succeeds
    r_ok = client.post(
        "/api/admin/login",
        json={"password": "AdminSecret99!"},
        headers={"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"},
    )
    assert r_ok.status_code == 200
    assert "samesite=strict" in r_ok.headers.get("set-cookie", "").lower()
    assert "httponly" in r_ok.headers.get("set-cookie", "").lower()
    assert r_ok.headers.get("cache-control") == "no-store"


def test_scrypt_hashing_and_signed_expiring_tokens(tmp_path: Path):
    from web.security import create_signed_token, hash_secret, verify_secret, verify_signed_token

    hashed = hash_secret("MyUltraSecret!42")
    assert hashed.startswith("scrypt$")
    assert verify_secret("MyUltraSecret!42", hashed)
    assert not verify_secret("WrongSecret", hashed)

    # App accepts scrypt-hashed password and issues expiring signed tokens
    eng = _make_empty_engine(tmp_path)
    app = create_app(
        engine=eng,
        enable_background_sync=False,
        cloud_mode=True,
        app_password=hashed,
    )
    client = TestClient(app)
    assert client.get("/api/meta").status_code == 401
    r_login = client.post("/api/auth/login", json={"password": "MyUltraSecret!42"})
    assert r_login.status_code == 200
    assert client.get("/api/meta").status_code == 200

    # Signed token verification rejects tampering and expiration
    tok = create_signed_token(hashed, "test-purpose", ttl_seconds=60)
    assert verify_signed_token(tok, hashed, "test-purpose")
    assert not verify_signed_token(tok + "0", hashed, "test-purpose")
    assert not verify_signed_token(tok, hashed, "test-purpose", now=9_999_999_999)


def test_https_redirect_suspicious_paths_and_headers(tmp_path: Path, caplog):
    import logging

    eng = _make_empty_engine(tmp_path)
    app = create_app(engine=eng, enable_background_sync=False, cloud_mode=True, app_password="")
    client = TestClient(app, follow_redirects=False)

    # HTTP behind reverse proxy in cloud mode redirects 308 -> HTTPS
    r_redir = client.get("/", headers={"X-Forwarded-Proto": "http"})
    assert r_redir.status_code == 308
    assert r_redir.headers["location"].startswith("https://")

    # /api/health stays 200 for internal platform healthchecks
    assert client.get("/api/health", headers={"X-Forwarded-Proto": "http"}).status_code == 200

    # Extra security headers present on HTTPS
    r_https = client.get("/", headers={"X-Forwarded-Proto": "https"})
    assert r_https.headers["cross-origin-resource-policy"] == "same-origin"
    assert r_https.headers["x-permitted-cross-domain-policies"] == "none"
    assert "preload" in r_https.headers["strict-transport-security"]
    assert "upgrade-insecure-requests" in r_https.headers["content-security-policy"]

    # Suspicious path probing returns 404 and emits security audit log
    with caplog.at_level(logging.WARNING, logger="deal_hunter.security"):
        r_probe = client.get("/.env")
    assert r_probe.status_code == 404
    assert any("suspicious_path" in rec.message for rec in caplog.records)


def test_ssrf_public_url_validator_and_upload_format_restriction(tmp_path: Path):
    import io
    from PIL import Image
    from web.security import is_safe_public_url
    from web.site_config import build_logo_variants

    # SSRF private/loopback/metadata/internal host checks
    assert is_safe_public_url("https://cdn.example.com/img.jpg")
    assert not is_safe_public_url("http://127.0.0.1/admin")
    assert not is_safe_public_url("http://10.0.0.1/secret")
    assert not is_safe_public_url("http://192.168.1.1/")
    assert not is_safe_public_url("http://169.254.169.254/latest/meta-data/")
    assert not is_safe_public_url("http://localhost:8000/")
    assert not is_safe_public_url("http://metadata.google.internal/")
    assert not is_safe_public_url("https://user:pass@example.com/a.png")

    # Upload validation blocks disallowed formats like BMP/GIF
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (255, 0, 0)).save(buf, format="BMP")
    try:
        build_logo_variants(buf.getvalue())
        assert False, "BMP upload should be rejected"
    except ValueError as exc:
        assert "PNG" in str(exc)


def test_cloud_run_ip_spoofing_cannot_bypass_rate_limit(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("K_SERVICE", "deal-hunter")
    monkeypatch.delenv("TRUST_CF_HEADER", raising=False)
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "1")

    eng = _make_empty_engine(tmp_path)
    app = create_app(engine=eng, app_password="SecretPassword123!", enable_rate_limit=True)
    client = TestClient(app)

    # Attacker rotates fake leftmost XFF and fake CF-Connecting-IP while real rightmost GFE IP is constant
    for i in range(5):
        r = client.post(
            "/api/auth/login",
            json={"password": "wrong"},
            headers={
                "CF-Connecting-IP": f"198.51.100.{i + 1}",
                "X-Forwarded-For": f"198.51.100.{i + 10}, 203.0.113.77",
            },
        )
        assert r.status_code == 401

    r6 = client.post(
        "/api/auth/login",
        json={"password": "wrong"},
        headers={
            "CF-Connecting-IP": "198.51.100.99",
            "X-Forwarded-For": "198.51.100.99, 203.0.113.77",
        },
    )
    assert r6.status_code == 429


def test_seo_og_meta_and_legal_pages(tmp_path: Path):
    eng = _make_empty_engine(tmp_path)
    app = create_app(engine=eng, enable_rate_limit=False)
    client = TestClient(app)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert 'name="description"' in r_home.text
    assert 'property="og:title"' in r_home.text
    assert 'property="og:image"' in r_home.text
    assert 'href="/gizlilik"' in r_home.text
    assert 'href="/kullanim-kosullari"' in r_home.text

    r_priv = client.get("/gizlilik")
    assert r_priv.status_code == 200
    assert "Gizlilik" in r_priv.text

    r_terms = client.get("/kullanim-kosullari")
    assert r_terms.status_code == 200
    assert "Kullanım Koşulları" in r_terms.text
