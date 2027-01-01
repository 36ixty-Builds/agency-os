from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from fastapi.testclient import TestClient

from agencyos.app import app
from agencyos.scoring import score_lead
from agencyos.store import Database


def test_score_prioritises_business_without_website() -> None:
    score, temperature, signals = score_lead({
        "website_status": "NO_WEBSITE",
        "email": "owner@example.com",
        "phone": "+1 555 0100",
        "company": "Example Co",
        "category": "retail",
        "city": "Cape Town",
        "country": "South Africa",
    })
    assert score == 85
    assert temperature == "HOT"
    assert any("No business website" in item for item in signals)


def test_health_is_public() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_privacy_notice_is_public() -> None:
    with TestClient(app) as client:
        response = client.get("/privacy")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "gmail.send" in response.text
    assert response.headers["cache-control"] == "no-store"


def test_workspace_requires_auth(monkeypatch) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    with TestClient(app) as client:
        response = client.get("/api/dashboard")
    assert response.status_code == 401


def test_lead_create_dashboard_and_project_flow(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    auth = ("admin", "test-password")
    with TestClient(app) as client:
        created = client.post("/api/leads", auth=auth, json={
            "name": "Cape Town Studio",
            "company": "Cape Town Studio",
            "email": "hello@example.com",
            "city": "Cape Town",
            "country": "South Africa",
        })
        assert created.status_code == 201
        lead = created.json()
        assert lead["website_status"] == "NO_WEBSITE"
        assert lead["temperature"] == "HOT"

        dashboard = client.get("/api/dashboard", auth=auth)
        assert dashboard.status_code == 200
        assert dashboard.json()["leads"] == 1
        assert dashboard.json()["hot_leads"] == 1

        client_result = client.post("/api/clients", auth=auth, json={"name": "Test Client"})
        assert client_result.status_code == 201
        client_id = client_result.json()["id"]

        project_result = client.post("/api/projects", auth=auth, json={
            "name": "Client Website",
            "client_id": client_id,
            "status": "discovery",
        })
        assert project_result.status_code == 201
        assert project_result.json()["client_id"] == client_id


def test_outreach_requires_approval_before_send(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    with TestClient(app) as client:
        auth = ("admin", "test-password")
        lead = client.post("/api/leads", auth=auth, json={
            "name": "Test Prospect",
            "email": "prospect@example.com",
        }).json()
        draft = client.post(
            "/api/outreach/drafts",
            auth=auth,
            params={"lead_id": lead["id"]},
        )
        assert draft.status_code == 201
        message_id = draft.json()["id"]

        # A pending draft cannot be sent.
        send = client.post(f"/api/outreach/{message_id}/send", auth=auth)
        assert send.status_code == 409

        approved = client.post(f"/api/outreach/{message_id}/approve", auth=auth)
        assert approved.status_code == 200
        assert approved.json()["status"] == "approved"


def test_srs_generator_returns_markdown(monkeypatch) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    with TestClient(app) as client:
        response = client.post("/api/srs/generate", auth=("admin", "test-password"), json={
            "project_name": "Booking Portal",
            "problem": "Customers currently book by phone and lose track of confirmations.",
            "features": ["Create bookings", "Send confirmations"],
            "users": ["customers", "staff"],
        })
    assert response.status_code == 200
    assert "# Software Requirements Specification" in response.json()["markdown"]



def test_support_ticket_create_and_list(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    auth = ("admin", "test-password")
    with TestClient(app) as client:
        created_client = client.post("/api/clients", auth=auth, json={"name": "Support Customer"})
        assert created_client.status_code == 201
        client_id = created_client.json()["id"]

        created_ticket = client.post("/api/tickets", auth=auth, json={
            "client_id": client_id,
            "title": "Website contact form is not working",
            "body": "The contact form fails to submit on mobile.",
            "priority": "high",
        })
        assert created_ticket.status_code == 201
        ticket = created_ticket.json()
        assert ticket["client_id"] == client_id
        assert ticket["status"] == "open"
        assert ticket["priority"] == "high"

        listed = client.get("/api/tickets", auth=auth)
        assert listed.status_code == 200
        assert any(item["id"] == ticket["id"] for item in listed.json())


def test_archive_guards_preserve_client_links_and_outreach_history(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    auth = ("admin", "test-password")

    with TestClient(app) as client:
        customer = client.post("/api/clients", auth=auth, json={"name": "Linked Customer"}).json()
        project = client.post("/api/projects", auth=auth, json={
            "name": "Active customer project", "client_id": customer["id"]
        })
        assert project.status_code == 201
        protected = client.post(f"/api/clients/{customer['id']}/archive", auth=auth)
        assert protected.status_code == 409

        archived_project = client.post(f"/api/projects/{project.json()['id']}/archive", auth=auth)
        assert archived_project.status_code == 200
        archived_client = client.post(f"/api/clients/{customer['id']}/archive", auth=auth)
        assert archived_client.status_code == 200

        lead = client.post("/api/leads", auth=auth, json={
            "name": "History Test", "email": "history@example.com"
        }).json()
        draft = client.post("/api/outreach/drafts", auth=auth, params={"lead_id": lead["id"]}).json()
        approved = client.post(f"/api/outreach/{draft['id']}/approve", auth=auth)
        assert approved.status_code == 200
        protected_draft = client.post(f"/api/outreach/{draft['id']}/archive", auth=auth)
        assert protected_draft.status_code == 409
        assert client.get("/api/outreach", auth=auth).json()[0]["status"] == "approved"


def test_sidebar_items_have_matching_views(monkeypatch) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    with TestClient(app) as client:
        response = client.get("/", auth=("admin", "test-password"))
    assert response.status_code == 200
    page = response.text
    for view in ("overview", "leads", "clients", "projects", "proposals", "outreach", "srs", "tickets"):
        assert f'data-view="{view}"' in page
        assert f'id="view-{view}"' in page
    for collection in ("leads", "clients", "projects", "proposals", "outreach", "tickets"):
        assert f'id="search-{collection}"' in page
        assert f'id="archive-{collection}"' in page
    assert 'data-status-change=' in page
    assert 'id="record-detail"' in page



def test_managed_records_support_edit_search_archive_and_restore(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    auth = ("admin", "test-password")

    with TestClient(app) as client:
        lead = client.post("/api/leads", auth=auth, json={
            "name": "Alpha Studio", "company": "Alpha", "city": "Johannesburg"
        }).json()
        updated_lead = client.patch(f"/api/leads/{lead['id']}", auth=auth, json={
            "website": "https://alpha.example", "notes": "Follow up next week"
        })
        assert updated_lead.status_code == 200
        assert updated_lead.json()["website"] == "https://alpha.example"
        assert updated_lead.json()["score"] >= 0

        search = client.get("/api/leads", auth=auth, params={"q": "Alpha"})
        assert search.status_code == 200
        assert [row["id"] for row in search.json()] == [lead["id"]]

        archived = client.post(f"/api/leads/{lead['id']}/archive", auth=auth)
        assert archived.status_code == 200
        assert archived.json()["archived_at"]
        assert client.get("/api/leads", auth=auth).json() == []
        archived_rows = client.get("/api/leads", auth=auth, params={"archived": "true"})
        assert archived_rows.status_code == 200
        assert archived_rows.json()[0]["id"] == lead["id"]

        restored = client.post(f"/api/leads/{lead['id']}/restore", auth=auth)
        assert restored.status_code == 200
        assert restored.json()["archived_at"] is None

        customer = client.post("/api/clients", auth=auth, json={
            "name": "Example Client", "status": "prospect"
        }).json()
        client_update = client.patch(f"/api/clients/{customer['id']}", auth=auth, json={
            "status": "active", "email": "ops@example.com"
        })
        assert client_update.status_code == 200
        assert client_update.json()["status"] == "active"

        project = client.post("/api/projects", auth=auth, json={
            "name": "Portal", "client_id": customer["id"]
        }).json()
        project_update = client.patch(f"/api/projects/{project['id']}", auth=auth, json={
            "status": "in_progress", "due_date": "2027-02-15"
        })
        assert project_update.status_code == 200
        assert project_update.json()["status"] == "in_progress"

        proposal = client.post("/api/proposals", auth=auth, json={
            "title": "Portal proposal", "client_id": customer["id"], "amount_cents": 250000
        }).json()
        proposal_update = client.patch(f"/api/proposals/{proposal['id']}", auth=auth, json={
            "status": "sent", "currency": "zar"
        })
        assert proposal_update.status_code == 200
        assert proposal_update.json()["status"] == "sent"
        assert proposal_update.json()["currency"] == "ZAR"

        ticket = client.post("/api/tickets", auth=auth, json={
            "client_id": customer["id"], "title": "Fix login"
        }).json()
        ticket_update = client.patch(f"/api/tickets/{ticket['id']}", auth=auth, json={
            "status": "resolved", "priority": "urgent"
        })
        assert ticket_update.status_code == 200
        assert ticket_update.json()["status"] == "resolved"
        assert ticket_update.json()["priority"] == "urgent"

        invalid = client.patch(f"/api/projects/{project['id']}", auth=auth, json={
            "status": "not-a-real-status"
        })
        assert invalid.status_code == 422

        forbidden = client.patch(f"/api/leads/{lead['id']}", auth=("wrong", "wrong"), json={
            "name": "No access"
        })
        assert forbidden.status_code == 401



def test_security_headers_and_api_docs_are_disabled(monkeypatch) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    with TestClient(app) as client:
        health = client.get("/health")
        docs = client.get("/docs")
        schema = client.get("/openapi.json")
    assert health.status_code == 200
    assert health.headers["x-content-type-options"] == "nosniff"
    assert health.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in health.headers["content-security-policy"]
    assert health.headers["cache-control"] == "no-store"
    assert docs.status_code == 404
    assert schema.status_code == 404


def test_email_health_never_returns_secret_values(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.delenv("EMAIL_FROM", raising=False)
    with TestClient(app) as client:
        response = client.get("/api/email/health", auth=("admin", "test-password"))
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "not_configured"
    assert result["api_key_configured"] is False
    assert "api_key" not in result


def test_gmail_api_sends_approved_outreach_and_health_hides_secrets(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.setenv("GMAIL_CLIENT_ID", "test-client-id")
    monkeypatch.setenv("GMAIL_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("GMAIL_REFRESH_TOKEN", "test-refresh-token")
    monkeypatch.setenv("EMAIL_FROM", "AgencyOS <thatkat6ixty@gmail.com>")
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)

    class FakeResponse:
        def __init__(self, status_code: int, data: dict | None = None):
            self.status_code = status_code
            self._data = data or {}

        def json(self):
            return self._data

        def raise_for_status(self):
            if self.status_code >= 400:
                import httpx
                raise httpx.HTTPStatusError("provider error", request=None, response=None)

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, *args, **kwargs):
            if url == "https://oauth2.googleapis.com/token":
                assert kwargs["data"]["client_id"] == "test-client-id"
                assert kwargs["data"]["client_secret"] == "test-client-secret"
                assert kwargs["data"]["refresh_token"] == "test-refresh-token"
                return FakeResponse(200, {"access_token": "short-lived-access-token"})
            assert url == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
            assert kwargs["headers"]["Authorization"] == "Bearer short-lived-access-token"
            raw = kwargs["json"]["raw"]
            decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
            assert b"From: AgencyOS <thatkat6ixty@gmail.com>" in decoded
            assert b"To: prospect@example.test" in decoded
            assert b"Subject:" in decoded
            assert b"Would it be useful" in decoded
            return FakeResponse(200, {"id": "gmail-message-123", "threadId": "gmail-thread-123"})

    monkeypatch.setattr("agencyos.app.httpx.AsyncClient", FakeAsyncClient)
    auth = ("admin", "test-password")

    with TestClient(app) as client:
        lead = client.post("/api/leads", auth=auth, json={
            "name": "Gmail Prospect", "email": "prospect@example.test"
        }).json()
        draft = client.post("/api/outreach/drafts", auth=auth, params={"lead_id": lead["id"]}).json()
        assert client.post(f"/api/outreach/{draft['id']}/approve", auth=auth).status_code == 200
        health = client.get("/api/email/health", auth=auth)
        sent = client.post(f"/api/outreach/{draft['id']}/send", auth=auth)

    assert health.status_code == 200
    assert health.json()["provider"] == "gmail"
    assert health.json()["status"] == "connected"
    assert "test-client-secret" not in health.text
    assert "test-refresh-token" not in health.text
    assert sent.status_code == 200
    assert sent.json()["provider_message_id"] == "gmail-message-123"
    assert sent.json()["status"] == "sent"
    assert sent.json()["delivery_status"] == "sent"


def test_gmail_partial_configuration_blocks_sending(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.setenv("GMAIL_CLIENT_ID", "test-client-id")
    monkeypatch.delenv("GMAIL_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("GMAIL_REFRESH_TOKEN", raising=False)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)

    with TestClient(app) as client:
        lead = client.post("/api/leads", auth=("admin", "test-password"), json={
            "name": "Incomplete Gmail Prospect", "email": "prospect@example.test"
        }).json()
        draft = client.post("/api/outreach/drafts", auth=("admin", "test-password"),
                            params={"lead_id": lead["id"]}).json()
        client.post(f"/api/outreach/{draft['id']}/approve", auth=("admin", "test-password"))
        response = client.post(f"/api/outreach/{draft['id']}/send", auth=("admin", "test-password"))

    assert response.status_code == 503
    assert "GMAIL_CLIENT_SECRET" in response.json()["detail"]


def test_resend_webhook_signature_dedupes_and_updates_delivery(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", "whsec_" + base64.b64encode(b"local-test-secret").decode())
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    auth = ("admin", "test-password")

    with TestClient(app) as client:
        lead = client.post("/api/leads", auth=auth, json={
            "name": "Webhook Prospect", "email": "owner@example.test"
        }).json()
        draft = client.post("/api/outreach/drafts", auth=auth, params={"lead_id": lead["id"]}).json()
        Database().update("outreach_messages", draft["id"], {
            "status": "sent",
            "provider_message_id": "resend-message-123",
            "delivery_status": "sent",
            "sent_at": "2027-01-01T00:00:00+00:00",
        })

        event_body = json.dumps({
            "type": "email.delivered",
            "data": {"email_id": "resend-message-123"},
        }, separators=(",", ":")).encode()
        event_id = "evt_test_delivery_123"
        timestamp = str(int(time.time()))
        secret_bytes = b"local-test-secret"
        signed = f"{event_id}.{timestamp}.".encode() + event_body
        signature = base64.b64encode(
            hmac.new(secret_bytes, signed, hashlib.sha256).digest()
        ).decode()
        headers = {
            "svix-id": event_id,
            "svix-timestamp": timestamp,
            "svix-signature": "v1," + signature,
        }

        accepted = client.post("/api/webhooks/resend", content=event_body, headers=headers)
        duplicate = client.post("/api/webhooks/resend", content=event_body, headers=headers)
        stored = Database().get("outreach_messages", draft["id"])

    assert accepted.status_code == 200
    assert accepted.json()["matched"] is True
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert stored["delivery_status"] == "delivered"


def test_outreach_send_claim_is_single_use(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)

    with TestClient(app) as client:
        lead = client.post("/api/leads", auth=("admin", "test-password"), json={
            "name": "Atomic Send Prospect", "email": "owner@example.test"
        }).json()
        draft = client.post("/api/outreach/drafts", auth=("admin", "test-password"),
                            params={"lead_id": lead["id"]}).json()
        approved = client.post(f"/api/outreach/{draft['id']}/approve",
                               auth=("admin", "test-password"))
        assert approved.status_code == 200

    db = Database()
    first = db.claim_outreach_send(draft["id"])
    second = db.claim_outreach_send(draft["id"])
    assert first is not None
    assert first["status"] == "sending"
    assert second is None



def test_resend_send_blocks_public_mailbox_sender(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.setenv("RESEND_API_KEY", "test-send-key")
    monkeypatch.setenv("EMAIL_FROM", "AgencyOS <agencyos.example@gmail.com>")
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
    auth = ("admin", "test-password")

    with TestClient(app) as client:
        lead = client.post("/api/leads", auth=auth, json={
            "name": "Sender Policy Prospect", "email": "prospect@example.test"
        }).json()
        draft = client.post("/api/outreach/drafts", auth=auth, params={"lead_id": lead["id"]}).json()
        approved = client.post(f"/api/outreach/{draft['id']}/approve", auth=auth)
        assert approved.status_code == 200
        blocked = client.post(f"/api/outreach/{draft['id']}/send", auth=auth)
        current = Database().get("outreach_messages", draft["id"])

    assert blocked.status_code == 503
    assert "domain you control" in blocked.json()["detail"]
    assert current["status"] == "approved"



def test_sending_only_resend_key_uses_explicit_domain_approval(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("AGENCYOS_PASSWORD", "test-password")
    monkeypatch.setenv("AGENCYOS_USERNAME", "admin")
    monkeypatch.setenv("AGENCYOS_DB_PATH", str(tmp_path / "agencyos.db"))
    monkeypatch.setenv("RESEND_API_KEY", "sending-only-key")
    monkeypatch.setenv("EMAIL_FROM", "AgencyOS <hello@verified.example>")
    monkeypatch.setenv("RESEND_VERIFIED_DOMAIN", "verified.example")
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)

    class FakeResponse:
        def __init__(self, status_code: int, data: dict | None = None):
            self.status_code = status_code
            self._data = data or {}

        def json(self):
            return self._data

        def raise_for_status(self):
            if self.status_code >= 400:
                import httpx
                raise httpx.HTTPStatusError("provider error", request=None, response=None)

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, *args, **kwargs):
            return FakeResponse(401, {"message": "restricted_api_key"})

        async def post(self, *args, **kwargs):
            assert kwargs["headers"]["Idempotency-Key"].startswith("agencyos-outreach-")
            return FakeResponse(200, {"id": "resend-message-sending-only"})

    monkeypatch.setattr("agencyos.app.httpx.AsyncClient", FakeAsyncClient)
    auth = ("admin", "test-password")

    with TestClient(app) as client:
        lead = client.post("/api/leads", auth=auth, json={
            "name": "Verified Sender Prospect", "email": "prospect@example.test"
        }).json()
        draft = client.post("/api/outreach/drafts", auth=auth, params={"lead_id": lead["id"]}).json()
        assert client.post(f"/api/outreach/{draft['id']}/approve", auth=auth).status_code == 200
        health = client.get("/api/email/health", auth=auth)
        sent = client.post(f"/api/outreach/{draft['id']}/send", auth=auth)

    assert health.status_code == 200
    assert health.json()["status"] == "verified_by_configuration"
    assert sent.status_code == 200
    assert sent.json()["provider_message_id"] == "resend-message-sending-only"
    assert sent.json()["delivery_status"] == "sent"
