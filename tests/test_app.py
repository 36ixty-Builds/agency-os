from __future__ import annotations

from fastapi.testclient import TestClient

from agencyos.app import app
from agencyos.scoring import score_lead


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
