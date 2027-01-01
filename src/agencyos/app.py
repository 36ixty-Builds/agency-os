"""AgencyOS FastAPI application."""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import smtplib
import time
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from agencyos.scoring import score_lead
from agencyos.store import Database, log_activity, utc_now

app = FastAPI(
    title="AgencyOS",
    version="1.0.0",
    description="Open-source software agency CRM, prospecting and delivery workspace.",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Cross-Origin-Opener-Policy": "same-origin",
        "Content-Security-Policy": (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
            "form-action 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'"
        ),
    }
    for name, value in headers.items():
        response.headers.setdefault(name, value)
    if request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").lower() == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    if request.url.path in {"/", "/health", "/privacy"} or request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response
basic_auth = HTTPBasic(auto_error=False)


def runtime_value(name: str, default: str = "") -> str:
    """Read Cloudflare Worker secrets/bindings or fall back to local process env."""
    try:
        from workers import env as worker_env  # type: ignore[import-not-found]

        value = getattr(worker_env, name, None)
        if value is not None:
            return str(value)
    except (ImportError, AttributeError, RuntimeError):
        pass
    return os.getenv(name, default)


def database() -> Database:
    return Database()


def require_auth(credentials: HTTPBasicCredentials | None = Depends(basic_auth)) -> str:
    import secrets

    expected_user = runtime_value("AGENCYOS_USERNAME", "admin")
    expected_password = runtime_value("AGENCYOS_PASSWORD")
    if not expected_password:
        raise HTTPException(status_code=503, detail="Admin password is not configured.")
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Basic"},
        )
    valid_user = secrets.compare_digest(credentials.username, expected_user)
    valid_password = secrets.compare_digest(credentials.password, expected_password)
    if not (valid_user and valid_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials.",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


class LeadCreate(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    company: str | None = Field(default=None, max_length=180)
    website: str | None = Field(default=None, max_length=500)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=80)
    address: str | None = Field(default=None, max_length=300)
    city: str | None = Field(default=None, max_length=120)
    country: str | None = Field(default=None, max_length=120)
    category: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=4000)


class DiscoveryRequest(BaseModel):
    city: str = Field(min_length=2, max_length=120)
    country: str = Field(min_length=2, max_length=120)
    category: str = Field(default="business", max_length=80)
    max_results: int = Field(default=25, ge=1, le=50)


class ClientCreate(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    company: str | None = None
    email: str | None = None
    phone: str | None = None
    status: str = "prospect"
    notes: str | None = None


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=180)
    client_id: str | None = None
    description: str | None = None
    status: str = "discovery"
    due_date: str | None = None


class ProposalCreate(BaseModel):
    title: str = Field(min_length=1, max_length=180)
    client_id: str | None = None
    amount_cents: int = Field(default=0, ge=0)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    scope: str = Field(default="", max_length=12000)
    content: str = Field(default="", max_length=20000)


class UpdateBase(BaseModel):
    model_config = {"extra": "forbid"}

class LeadUpdate(UpdateBase):
    name: str | None = Field(default=None, min_length=1, max_length=180)
    company: str | None = Field(default=None, max_length=180)
    website: str | None = Field(default=None, max_length=500)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=80)
    address: str | None = Field(default=None, max_length=300)
    city: str | None = Field(default=None, max_length=120)
    country: str | None = Field(default=None, max_length=120)
    category: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=4000)
    website_status: Literal["UNKNOWN", "NO_WEBSITE", "BROKEN", "WEAK", "OK"] | None = None

class ClientUpdate(UpdateBase):
    name: str | None = Field(default=None, min_length=1, max_length=180)
    company: str | None = None
    email: str | None = None
    phone: str | None = None
    status: Literal["prospect", "active", "inactive", "former"] | None = None
    notes: str | None = None

class ProjectUpdate(UpdateBase):
    name: str | None = Field(default=None, min_length=1, max_length=180)
    client_id: str | None = None
    description: str | None = None
    status: Literal["discovery", "planning", "in_progress", "on_hold", "completed", "cancelled"] | None = None
    due_date: str | None = None

class ProposalUpdate(UpdateBase):
    title: str | None = Field(default=None, min_length=1, max_length=180)
    client_id: str | None = None
    amount_cents: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    scope: str | None = Field(default=None, max_length=12000)
    content: str | None = Field(default=None, max_length=20000)
    status: Literal["draft", "sent", "accepted", "rejected"] | None = None

class OutreachUpdate(UpdateBase):
    subject: str | None = Field(default=None, min_length=1, max_length=500)
    recipient: str | None = Field(default=None, max_length=254)
    body: str | None = Field(default=None, min_length=1, max_length=20000)

class TicketUpdate(UpdateBase):
    client_id: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=180)
    body: str | None = Field(default=None, max_length=10000)
    status: Literal["open", "in_progress", "resolved", "closed"] | None = None
    priority: Literal["low", "normal", "high", "urgent"] | None = None

class SRSRequest(BaseModel):
    project_name: str = Field(min_length=1, max_length=180)
    problem: str = Field(min_length=10, max_length=5000)
    users: list[str] = Field(default_factory=list, max_length=30)
    features: list[str] = Field(min_length=1, max_length=60)
    constraints: list[str] = Field(default_factory=list, max_length=40)
    integrations: list[str] = Field(default_factory=list, max_length=30)


class TicketCreate(BaseModel):
    client_id: str | None = None
    title: str = Field(min_length=1, max_length=180)
    body: str = Field(default="", max_length=10000)
    status: str = "open"
    priority: str = "normal"


async def discover_businesses(payload: DiscoveryRequest) -> list[dict[str, Any]]:
    """Find public business listings in an OSM city bounding box."""
    user_agent = runtime_value("AGENCYOS_USER_AGENT", "AgencyOS/1.0 (self-hosted agency CRM)")
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": user_agent}) as client:
        geo = await client.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": f"{payload.city}, {payload.country}", "format": "json", "limit": "1"},
        )
        geo.raise_for_status()
        places = geo.json()
        if not places:
            raise HTTPException(status_code=404, detail="Could not find that city or region.")
        south, north, west, east = [float(value) for value in places[0]["boundingbox"]]
        category = payload.category.lower()
        allowed_tags = {
            "business": ["shop", "office", "craft", "amenity"],
            "retail": ["shop"],
            "professional": ["office"],
            "hospitality": ["tourism", "amenity"],
            "restaurant": ["amenity"],
            "health": ["healthcare"],
        }
        tags = allowed_tags.get(category, ["shop", "office", "craft"])
        selectors: list[str] = []
        for key in tags:
            if key == "amenity" and category == "business":
                values = ["restaurant", "cafe", "bank", "pharmacy", "clinic"]
                for value in values:
                    selectors.append(
                        f'node["amenity"="{value}"]({south},{west},{north},{east});'
                        f'way["amenity"="{value}"]({south},{west},{north},{east});'
                    )
            else:
                selectors.append(
                    f'node["{key}"]({south},{west},{north},{east});'
                    f'way["{key}"]({south},{west},{north},{east});'
                )
        query = (
            "[out:json][timeout:20];("
            + "".join(selectors)
            + ");out center tags "
            + str(payload.max_results)
            + ";"
        )
        response = await client.post(
            "https://overpass-api.de/api/interpreter",
            content=query,
            headers={"Content-Type": "text/plain"},
        )
        response.raise_for_status()
        elements = response.json().get("elements", [])

    leads: list[dict[str, Any]] = []
    seen: set[str] = set()
    for element in elements:
        tags_data = element.get("tags") or {}
        name = tags_data.get("name")
        if not name:
            continue
        dedupe = re.sub(r"\W+", "", name.lower())
        if dedupe in seen:
            continue
        seen.add(dedupe)
        website = tags_data.get("website") or tags_data.get("contact:website")
        leads.append({
            "name": name,
            "company": name,
            "website": website,
            "website_status": "UNKNOWN" if website else "NO_WEBSITE",
            "email": tags_data.get("email") or tags_data.get("contact:email"),
            "phone": tags_data.get("phone") or tags_data.get("contact:phone"),
            "address": ", ".join(filter(None, [
                tags_data.get("addr:housenumber"),
                tags_data.get("addr:street"),
                tags_data.get("addr:suburb"),
            ])),
            "city": tags_data.get("addr:city") or payload.city,
            "country": payload.country,
            "category": (
                tags_data.get("shop")
                or tags_data.get("office")
                or tags_data.get("amenity")
                or tags_data.get("craft")
                or category
            ),
            "source": "openstreetmap",
            "notes": "Discovered from OpenStreetMap. Verify details and contact permissions before outreach.",
        })
        if len(leads) >= payload.max_results:
            break
    return leads


async def research_website(website: str | None) -> str:
    if not website or not website.strip():
        return "NO_WEBSITE"
    target = website.strip()
    if not urlparse(target).scheme:
        target = "https://" + target
    try:
        async with httpx.AsyncClient(
            timeout=8.0,
            follow_redirects=True,
            headers={"User-Agent": runtime_value("AGENCYOS_USER_AGENT", "AgencyOS/1.0")},
        ) as client:
            response = await client.get(target)
        if response.status_code >= 400:
            return "BROKEN"
        content = response.text[:150_000].lower()
        if len(content.strip()) < 250 or any(marker in content for marker in (
            "domain for sale",
            "website coming soon",
            "under construction",
            "index of /",
        )):
            return "WEAK"
        return "OK"
    except (httpx.HTTPError, ValueError):
        return "BROKEN"


def outreach_copy(lead: dict[str, Any]) -> tuple[str, str]:
    name = lead.get("name") or "there"
    company = lead.get("company") or name
    website_status = lead.get("website_status", "UNKNOWN")
    subjects = {
        "NO_WEBSITE": f"A website idea for {company}",
        "BROKEN": f"Quick note about {company}'s website",
        "WEAK": f"A few ideas for improving {company}'s website",
        "OK": f"An idea for {company}",
    }
    observation = {
        "NO_WEBSITE": "I couldn't find a website for your business",
        "BROKEN": "I had trouble reaching the website listed for your business",
        "WEAK": "I noticed a few opportunities to make the website clearer and easier to use",
        "OK": "I took a look at your online presence",
    }.get(website_status, "I was looking at businesses in your area")
    body = (
        f"Hi {name},\n\n"
        f"{observation}. I work with businesses on practical software and web improvements. "
        "I have a couple of ideas that could help make it easier for prospective customers to "
        "understand your services and get in touch.\n\n"
        "Would it be useful if I sent over a short, no-obligation outline tailored to your business?\n\n"
        "Best,\n[Your name]\n[Agency name]\n\n"
        "Please reply if you would prefer not to receive further messages."
    )
    return subjects.get(website_status, f"A quick idea for {company}"), body


def generate_srs(payload: SRSRequest) -> str:
    def bullets(items: list[str]) -> str:
        return "\n".join(f"- {item}" for item in items) if items else "- To be confirmed"

    functional = "\n".join(
        f"### FR-{index:03d}: {feature}\nThe system shall support {feature.rstrip('.')}."
        for index, feature in enumerate(payload.features, 1)
    )
    return f"""# Software Requirements Specification: {payload.project_name}

## 1. Purpose and scope

{payload.problem}

## 2. Intended users

{bullets(payload.users)}

## 3. Functional requirements

{functional}

## 4. External integrations

{bullets(payload.integrations)}

## 5. Constraints and assumptions

{bullets(payload.constraints)}

## 6. Non-functional requirements

- Security: authenticate users and apply least-privilege access controls.
- Privacy: collect only information necessary for the stated purpose.
- Reliability: validate inputs and return actionable errors.
- Accessibility: support keyboard navigation and responsive layouts.
- Maintainability: document interfaces and automate tests.

## 7. Acceptance criteria

- Each functional requirement can be demonstrated and tested.
- Validation, authorization and error states are covered.
- Stakeholders review and approve this specification before implementation.

## 8. Open questions

- What are the launch date, budget and delivery milestones?
- Which user roles and permission levels are required?
- What are the retention, backup and data residency requirements?
"""


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "agencyos", "version": "1.0.0"}


@app.get("/privacy", response_class=HTMLResponse)
def privacy_page() -> HTMLResponse:
    """Serve the public privacy notice linked from the OAuth consent screen."""
    page = Path(__file__).parent / "static" / "privacy.html"
    return HTMLResponse(page.read_text(encoding="utf-8"))


@app.get("/", response_class=HTMLResponse)
def dashboard_page(_: str = Depends(require_auth)) -> HTMLResponse:
    page = Path(__file__).parent / "static" / "index.html"
    return HTMLResponse(page.read_text(encoding="utf-8"))


@app.get("/static/styles.css")
def stylesheet(_: str = Depends(require_auth)) -> Response:
    css = Path(__file__).parent / "static" / "styles.css"
    return Response(css.read_text(encoding="utf-8"), media_type="text/css")


ARCHIVABLE_TABLES = {
    "leads", "clients", "projects", "proposals", "outreach_messages", "support_tickets"
}


def update_managed_record(
    db: Database, table: str, record_id: str, changes: dict[str, Any],
    *, required_fields: tuple[str, ...], activity_kind: str, label: str,
) -> dict[str, Any]:
    if not changes:
        raise HTTPException(status_code=400, detail="Provide at least one field to update.")
    non_nullable = {
        "leads": {"name", "website_status"},
        "clients": {"name", "status"},
        "projects": {"name", "status"},
        "proposals": {"title", "amount_cents", "currency", "status", "scope", "content"},
        "outreach_messages": {"subject", "body", "channel", "status"},
        "support_tickets": {"title", "body", "status", "priority"},
    }
    for field in non_nullable.get(table, set()):
        if field in changes and changes[field] is None:
            raise HTTPException(status_code=422, detail=f"{field.replace('_', ' ').title()} cannot be empty.")
    for field in required_fields:
        if field in changes and changes[field] is None:
            raise HTTPException(status_code=422, detail=f"{field.replace('_', ' ').title()} cannot be empty.")
    current = db.get(table, record_id)
    if not current:
        raise HTTPException(status_code=404, detail="Record not found.")
    if current.get("archived_at"):
        raise HTTPException(status_code=409, detail="Restore this archived record before editing it.")
    if "client_id" in changes and changes["client_id"]:
        client = db.get("clients", changes["client_id"])
        if not client or client.get("archived_at"):
            raise HTTPException(status_code=404, detail="Active client not found.")
    if table == "leads":
        merged = {**current, **changes}
        score, temperature, signals = score_lead(merged)
        changes.update({"score": score, "temperature": temperature, "signals": signals})
    updated = db.update(table, record_id, changes)
    if not updated:
        raise HTTPException(status_code=404, detail="Record not found.")
    log_activity(db, activity_kind, f"Updated {label}.", record_id)
    return updated


def set_record_archived(db: Database, table: str, record_id: str, archived: bool) -> dict[str, Any]:
    if table not in ARCHIVABLE_TABLES:
        raise HTTPException(status_code=404, detail="Record collection not found.")
    record = db.get(table, record_id)
    if not record:
        raise HTTPException(status_code=404, detail="Record not found.")
    if bool(record.get("archived_at")) == archived:
        state = "already archived" if archived else "already active"
        raise HTTPException(status_code=409, detail=f"Record is {state}.")
    if archived and table == "clients":
        references = (
            ("projects", "client_id"),
            ("proposals", "client_id"),
            ("support_tickets", "client_id"),
        )
        for dependent_table, field in references:
            linked = [item for item in db.list(dependent_table, limit=250) if item.get(field) == record_id]
            if linked:
                raise HTTPException(
                    status_code=409,
                    detail="Archive or reassign this client's projects, proposals and support tickets first.",
                )
    if archived and table == "outreach_messages" and record.get("status") != "pending_review":
        raise HTTPException(status_code=409, detail="Only unsent drafts awaiting review can be archived.")
    updated = db.update(table, record_id, {"archived_at": utc_now() if archived else None})
    if not updated:
        raise HTTPException(status_code=404, detail="Record not found.")
    action = "archived" if archived else "restored"
    log_activity(db, f"{table}_{action}", f"{action.title()} {table.replace('_', ' ')} record.", record_id)
    return updated

@app.get("/api/dashboard")
def dashboard(_: str = Depends(require_auth), db: Database = Depends(database)):
    leads = db.list("leads")
    outreach = db.list("outreach_messages")
    return {
        "leads": db.count("leads"),
        "hot_leads": sum(1 for lead in leads if lead.get("temperature") == "HOT"),
        "clients": db.count("clients"),
        "projects": db.count("projects"),
        "proposals": db.count("proposals"),
        "pending_outreach": sum(1 for message in outreach if message.get("status") == "pending_review"),
    }


@app.get("/api/leads")
def list_leads(limit: int = 100, q: str | None = None, archived: bool = False,
               _: str = Depends(require_auth), db: Database = Depends(database)):
    return db.list("leads", limit=limit, query=q, archived=archived)


@app.post("/api/leads", status_code=201)
def create_lead(payload: LeadCreate, _: str = Depends(require_auth), db: Database = Depends(database)):
    lead = payload.model_dump()
    lead["website_status"] = "UNKNOWN" if lead.get("website") else "NO_WEBSITE"
    score, temperature, signals = score_lead(lead)
    lead.update({"source": "manual", "score": score, "temperature": temperature, "signals": signals})
    saved = db.insert("leads", lead)
    log_activity(db, "lead_created", f"Added lead: {saved['name']}", saved["id"])
    return saved


@app.post("/api/leads/discover", status_code=201)
async def discover_leads(
    payload: DiscoveryRequest, _: str = Depends(require_auth), db: Database = Depends(database)
):
    try:
        prospects = await discover_businesses(payload)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="OpenStreetMap discovery is temporarily unavailable.") from exc
    saved = []
    for prospect in prospects:
        score, temperature, signals = score_lead(prospect)
        prospect.update({"score": score, "temperature": temperature, "signals": signals})
        saved.append(db.insert("leads", prospect))
    log_activity(db, "leads_discovered", f"Imported {len(saved)} OSM prospects for {payload.city}.")
    return {"count": len(saved), "leads": saved}


@app.patch("/api/leads/{lead_id}")
def update_lead(lead_id: str, payload: LeadUpdate, _: str = Depends(require_auth),
                db: Database = Depends(database)):
    return update_managed_record(db, "leads", lead_id, payload.model_dump(exclude_unset=True),
                                 required_fields=("name",), activity_kind="lead_updated", label="lead")


@app.post("/api/leads/{lead_id}/archive")
def archive_lead(lead_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "leads", lead_id, True)


@app.post("/api/leads/{lead_id}/restore")
def restore_lead(lead_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "leads", lead_id, False)

@app.post("/api/leads/{lead_id}/research")
async def research_lead(
    lead_id: str, _: str = Depends(require_auth), db: Database = Depends(database)
):
    lead = db.get("leads", lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found.")
    website_status = await research_website(lead.get("website"))
    lead["website_status"] = website_status
    score, temperature, signals = score_lead(lead)
    updated = db.update("leads", lead_id, {
        "website_status": website_status,
        "score": score,
        "temperature": temperature,
        "signals": signals,
    })
    log_activity(db, "lead_researched", f"Researched {lead['name']}: {website_status}", lead_id)
    return updated


@app.post("/api/outreach/drafts", status_code=201)
def create_outreach_draft(
    lead_id: str, _: str = Depends(require_auth), db: Database = Depends(database)
):
    lead = db.get("leads", lead_id)
    if not lead:
        raise HTTPException(status_code=404, detail="Lead not found.")
    subject, body = outreach_copy(lead)
    message = db.insert("outreach_messages", {
        "lead_id": lead_id,
        "channel": "email",
        "recipient": lead.get("email"),
        "subject": subject,
        "body": body,
        "status": "pending_review",
        "scheduled_for": (datetime.now(UTC) + timedelta(days=3)).isoformat(),
    })
    log_activity(db, "outreach_drafted", f"Created an unsent outreach draft for {lead['name']}.",
                 message["id"])
    return message


@app.get("/api/outreach")
def list_outreach(limit: int = 100, q: str | None = None, archived: bool = False,
                  _: str = Depends(require_auth), db: Database = Depends(database)):
    return db.list("outreach_messages", limit=limit, query=q, archived=archived)


@app.patch("/api/outreach/{message_id}")
def update_outreach(message_id: str, payload: OutreachUpdate, _: str = Depends(require_auth),
                    db: Database = Depends(database)):
    message = db.get("outreach_messages", message_id)
    if not message or message.get("archived_at"):
        raise HTTPException(status_code=404, detail="Active draft not found.")
    if message.get("status") != "pending_review":
        raise HTTPException(status_code=409, detail="Only drafts awaiting review can be edited.")
    return update_managed_record(db, "outreach_messages", message_id, payload.model_dump(exclude_unset=True),
                                 required_fields=("subject", "body"),
                                 activity_kind="outreach_updated", label="outreach draft")


@app.post("/api/outreach/{message_id}/archive")
def archive_outreach(message_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    message = db.get("outreach_messages", message_id)
    if message and message.get("status") == "sent":
        raise HTTPException(status_code=409, detail="Sent messages cannot be archived from this screen.")
    return set_record_archived(db, "outreach_messages", message_id, True)


@app.post("/api/outreach/{message_id}/restore")
def restore_outreach(message_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "outreach_messages", message_id, False)


@app.post("/api/outreach/{message_id}/approve")
def approve_outreach(message_id: str, _: str = Depends(require_auth),
                     db: Database = Depends(database)):
    message = db.get("outreach_messages", message_id)
    if not message:
        raise HTTPException(status_code=404, detail="Outreach message not found.")
    if message["status"] != "pending_review" or message.get("archived_at"):
        raise HTTPException(status_code=409, detail="Only active drafts awaiting review can be approved.")
    updated = db.update("outreach_messages", message_id, {"status": "approved"})
    log_activity(db, "outreach_approved", "Approved an outreach message.", message_id)
    return updated


DELIVERY_STATES = {
    "email.sent": "sent",
    "email.delivery_delayed": "delivery_delayed",
    "email.delivered": "delivered",
    "email.opened": "opened",
    "email.clicked": "clicked",
    "email.bounced": "bounced",
    "email.complained": "complained",
    "email.failed": "failed",
    "email.suppressed": "suppressed",
}


def apply_delivery_status(db: Database, message_id: str, delivery_state: str) -> None:
    message = db.get("outreach_messages", message_id)
    if not message:
        return
    current_state = message.get("delivery_status") or "not_tracked"
    terminal_states = {"bounced", "complained", "failed", "suppressed"}
    ranks = {"not_tracked": 0, "sent": 1, "delivery_delayed": 2, "delivered": 3, "opened": 4, "clicked": 5}
    should_update = current_state not in terminal_states and (
        delivery_state in terminal_states or ranks.get(delivery_state, 0) >= ranks.get(current_state, 0)
    )
    if should_update:
        db.update(
            "outreach_messages", message_id,
            {
                "delivery_status": delivery_state,
                "delivery_updated_at": utc_now(),
                "delivery_error": delivery_state if delivery_state in terminal_states else None,
            },
        )

GMAIL_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GMAIL_SEND_ENDPOINT = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
GMAIL_SECRET_NAMES = ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN")


class GmailAuthorizationError(ValueError):
    """Safe-to-display Gmail OAuth configuration or authorization error."""


def gmail_configuration_state() -> tuple[bool, bool, list[str]]:
    values = {name: runtime_value(name) for name in GMAIL_SECRET_NAMES}
    present = any(values.values())
    missing = [name for name, value in values.items() if not value]
    return present, not missing, missing


async def gmail_access_token() -> str:
    present, complete, missing = gmail_configuration_state()
    if not present or not complete:
        missing_text = ", ".join(missing or GMAIL_SECRET_NAMES)
        raise GmailAuthorizationError(
            "Gmail is not fully configured. Add these Worker secrets: " + missing_text + "."
        )

    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            GMAIL_TOKEN_ENDPOINT,
            data={
                "client_id": runtime_value("GMAIL_CLIENT_ID"),
                "client_secret": runtime_value("GMAIL_CLIENT_SECRET"),
                "refresh_token": runtime_value("GMAIL_REFRESH_TOKEN"),
                "grant_type": "refresh_token",
            },
        )
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code >= 400:
        error = str(payload.get("error", ""))
        if error == "invalid_grant":
            raise GmailAuthorizationError(
                "Google rejected the Gmail refresh token. Re-authorize AgencyOS and replace GMAIL_REFRESH_TOKEN."
            )
        if error == "invalid_client":
            raise GmailAuthorizationError(
                "Google rejected the OAuth client credentials. Check GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET."
            )
        raise GmailAuthorizationError(
            "Google could not authorize Gmail sending. Check the OAuth credentials and gmail.send permission."
        )
    token = payload.get("access_token")
    if not token:
        raise GmailAuthorizationError("Google returned no Gmail access token.")
    return str(token)


async def inspect_gmail_sender(sender: str) -> dict[str, Any]:
    present, complete, missing = gmail_configuration_state()
    _, sender_address = parseaddr(sender)
    base = {
        "provider": "gmail",
        "client_id_configured": bool(runtime_value("GMAIL_CLIENT_ID")),
        "client_secret_configured": bool(runtime_value("GMAIL_CLIENT_SECRET")),
        "refresh_token_configured": bool(runtime_value("GMAIL_REFRESH_TOKEN")),
        "sender_configured": bool(sender_address),
        "sender_address": sender_address or None,
        "domain_verified": False,
        "webhook_configured": False,
    }
    if not present:
        return {**base, "status": "not_configured", "message": "Add the Gmail OAuth credentials to enable email sending."}
    if not complete:
        return {
            **base,
            "status": "incomplete_configuration",
            "message": "Gmail setup is incomplete. Missing: " + ", ".join(missing) + ".",
        }
    if not sender_address:
        return {**base, "status": "invalid_sender", "message": "Set EMAIL_FROM to your authorized Gmail address."}
    try:
        await gmail_access_token()
    except GmailAuthorizationError as exc:
        return {**base, "status": "authorization_failed", "message": str(exc)}
    except httpx.HTTPError:
        return {
            **base,
            "status": "provider_unavailable",
            "message": "Google's authorization service could not be reached. Try again shortly.",
        }
    return {
        **base,
        "status": "connected",
        "message": (
            f"Gmail authorization is working for AgencyOS. Messages will be sent as {sender_address}. "
            "Gmail delivery and bounce events are not tracked by this integration."
        ),
    }


@app.post("/api/outreach/{message_id}/send")
async def send_outreach(message_id: str, _: str = Depends(require_auth),
                        db: Database = Depends(database)):
    message = db.get("outreach_messages", message_id)
    if not message:
        raise HTTPException(status_code=404, detail="Outreach message not found.")
    if message["status"] not in {"approved", "send_failed"} or message.get("archived_at"):
        raise HTTPException(status_code=409, detail="Only active, approved or failed messages can be sent.")
    if not message.get("recipient"):
        raise HTTPException(status_code=422, detail="The lead has no email address.")

    gmail_present, gmail_configured, gmail_missing = gmail_configuration_state()
    api_key = runtime_value("RESEND_API_KEY")
    sender = runtime_value("EMAIL_FROM", "AgencyOS <thatkat6ixty@gmail.com>")
    host = runtime_value("SMTP_HOST")
    access_token = None

    if gmail_present and not gmail_configured:
        raise HTTPException(
            status_code=503,
            detail="Gmail setup is incomplete. Add: " + ", ".join(gmail_missing) + ".",
        )
    if gmail_configured:
        _, sender_address = parseaddr(sender)
        if not sender_address:
            raise HTTPException(status_code=503, detail="Set EMAIL_FROM to your authorized Gmail address.")
        try:
            access_token = await gmail_access_token()
        except GmailAuthorizationError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        except httpx.HTTPError:
            raise HTTPException(status_code=503, detail="Google's authorization service is unavailable.")
    elif api_key:
        sender_health = await inspect_resend_sender(api_key, sender)
        if sender_health["status"] not in {"verified", "verified_by_configuration"}:
            raise HTTPException(
                status_code=503,
                detail="Email sender is not ready: " + sender_health["message"],
            )
    elif not host or runtime_value("CLOUDFLARE_WORKER", "").lower() == "true":
        raise HTTPException(
            status_code=503,
            detail="Configure Gmail OAuth credentials before sending from the Cloudflare Worker.",
        )

    claimed = db.claim_outreach_send(message_id)
    if not claimed:
        raise HTTPException(status_code=409, detail="This message is already being sent or is no longer eligible.")

    provider_message_id = None
    try:
        if gmail_configured:
            email = EmailMessage()
            email["From"] = sender
            email["To"] = claimed["recipient"]
            email["Subject"] = claimed["subject"]
            email.set_content(claimed["body"])
            raw_message = base64.urlsafe_b64encode(email.as_bytes()).decode("ascii").rstrip("=")
            async with httpx.AsyncClient(timeout=25) as client:
                response = await client.post(
                    GMAIL_SEND_ENDPOINT,
                    headers={"Authorization": f"Bearer {access_token}"},
                    json={"raw": raw_message},
                )
            response.raise_for_status()
            provider_message_id = response.json().get("id")
            if not provider_message_id:
                raise HTTPException(status_code=502, detail="Gmail returned no message ID.")
        elif api_key:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(
                    "https://api.resend.com/emails",
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                        "Idempotency-Key": f"agencyos-outreach-{message_id}",
                    },
                    json={
                        "from": sender,
                        "to": [claimed["recipient"]],
                        "subject": claimed["subject"],
                        "text": claimed["body"],
                    },
                )
            response.raise_for_status()
            provider_message_id = response.json().get("id")
            if not provider_message_id:
                raise HTTPException(status_code=502, detail="Email provider returned no message ID.")
        else:
            email = EmailMessage()
            email["From"] = sender
            email["To"] = claimed["recipient"]
            email["Subject"] = claimed["subject"]
            email.set_content(claimed["body"])
            port = int(runtime_value("SMTP_PORT", "587"))
            with smtplib.SMTP(host, port, timeout=15) as smtp:
                if runtime_value("SMTP_USE_TLS", "true").lower() == "true":
                    smtp.starttls()
                username = runtime_value("SMTP_USERNAME")
                if username:
                    smtp.login(username, runtime_value("SMTP_PASSWORD"))
                smtp.send_message(email)
    except HTTPException:
        db.update("outreach_messages", message_id, {
            "status": "send_failed",
            "delivery_error": "The provider response was incomplete. Check the provider dashboard before retrying.",
        })
        raise
    except (httpx.HTTPError, smtplib.SMTPException, OSError, ValueError):
        db.update("outreach_messages", message_id, {
            "status": "send_failed",
            "delivery_error": "The send attempt failed. Check provider activity before retrying.",
        })
        raise HTTPException(status_code=502, detail="The email send attempt failed. Check provider activity before retrying.")

    sent_at = utc_now()
    updated = db.update("outreach_messages", message_id, {
        "status": "sent",
        "sent_at": sent_at,
        "provider_message_id": provider_message_id,
        "delivery_status": "sent",
        "delivery_updated_at": sent_at,
        "delivery_error": None,
    })
    if provider_message_id:
        # Reconcile a provider event that arrived before its message ID was saved.
        pending_events = db.list("email_events", limit=250, query=provider_message_id)
        for event in reversed(pending_events):
            if event.get("outreach_message_id") != message_id:
                db.update("email_events", event["id"], {"outreach_message_id": message_id})
            delivery_state = DELIVERY_STATES.get(event.get("event_type", ""))
            if delivery_state:
                apply_delivery_status(db, message_id, delivery_state)
    log_activity(db, "outreach_sent", f"Sent approved email to {claimed['recipient']}.", message_id)
    return db.get("outreach_messages", message_id) or updated


def verify_resend_signature(
    body: bytes, event_id: str, timestamp: str, signature: str, secret: str,
    *, now: int | None = None,
) -> bool:
    if not (event_id and timestamp and signature and secret.startswith("whsec_")):
        return False
    try:
        timestamp_value = int(timestamp)
        encoded_secret = secret.removeprefix("whsec_")
        secret_bytes = base64.b64decode(encoded_secret + "=" * (-len(encoded_secret) % 4))
    except (ValueError, TypeError):
        return False
    current_time = int(time.time()) if now is None else now
    if abs(current_time - timestamp_value) > 300:
        return False
    signed_content = f"{event_id}.{timestamp}.".encode("utf-8") + body
    expected = base64.b64encode(hmac.new(secret_bytes, signed_content, "sha256").digest()).decode("ascii")
    for item in signature.split():
        version, separator, value = item.partition(",")
        if separator and version == "v1" and hmac.compare_digest(value, expected):
            return True
    return False


async def inspect_resend_sender(api_key: str, sender: str) -> dict[str, Any]:
    _, sender_address = parseaddr(sender)
    sender_domain = sender_address.rsplit("@", 1)[-1].lower() if "@" in sender_address else ""
    webhook_configured = bool(runtime_value("RESEND_WEBHOOK_SECRET"))
    base = {
        "api_key_configured": bool(api_key),
        "sender_configured": bool(sender),
        "sender_domain": sender_domain or None,
        "domain_verified": False,
        "webhook_configured": webhook_configured,
    }
    if not api_key:
        return {**base, "status": "not_configured", "message": "Add a Resend API key to the Worker secrets."}
    if not sender_domain:
        return {**base, "status": "invalid_sender", "message": "Set EMAIL_FROM to a valid sender address."}
    if sender_domain in {
        "gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com",
        "live.com", "icloud.com", "me.com", "aol.com",
    }:
        return {
            **base, "status": "public_mailbox_domain",
            "message": "Use an address on a domain you control, then verify that domain in Resend.",
        }
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.get(
                "https://api.resend.com/domains",
                headers={"Authorization": f"Bearer {api_key}"},
            )
        if response.status_code in {401, 403}:
            configured_domain = runtime_value("RESEND_VERIFIED_DOMAIN").strip().lower()
            if configured_domain == sender_domain:
                return {
                    **base,
                    "domain_verified": True,
                    "status": "verified_by_configuration",
                    "message": (
                        "Sender domain is approved in AgencyOS configuration. "
                        "Keep the Resend sending-only key restricted to this exact domain."
                        + (" Delivery webhook is configured." if webhook_configured else " Delivery webhook is not configured yet.")
                    ),
                }
            return {
                **base, "status": "permission_limited",
                "message": (
                    "The Resend key cannot read domain status. Verify the domain in Resend, "
                    "restrict the sending-only key to it, and set RESEND_VERIFIED_DOMAIN to the exact domain."
                ),
            }
        response.raise_for_status()
        domains = response.json().get("data", [])
        match = next(
            (item for item in domains if str(item.get("name", "")).lower() == sender_domain),
            None,
        )
        if not match:
            return {
                **base, "status": "domain_not_found",
                "message": "Add this sender domain in Resend and publish its SPF and DKIM DNS records.",
            }
        verified = match.get("status") == "verified"
        return {
            **base, "domain_verified": verified,
            "status": "verified" if verified else "domain_pending",
            "message": (
                ("Sender domain is verified." if verified else "Resend still reports this sender domain as unverified.")
                + (" Delivery webhook is configured." if webhook_configured else " Delivery webhook is not configured yet.")
            ),
        }
    except httpx.HTTPError:
        return {
            **base, "status": "provider_unavailable",
            "message": "Could not check Resend right now. Review the Domains page in Resend.",
        }


@app.get("/api/email/health")
async def email_health(_: str = Depends(require_auth)):
    gmail_present, _, _ = gmail_configuration_state()
    if gmail_present:
        return await inspect_gmail_sender(
            runtime_value("EMAIL_FROM", "AgencyOS <thatkat6ixty@gmail.com>"),
        )
    return await inspect_resend_sender(
        runtime_value("RESEND_API_KEY"),
        runtime_value("EMAIL_FROM"),
    )


@app.post("/api/webhooks/resend")
async def resend_webhook(request: Request, db: Database = Depends(database)):
    webhook_secret = runtime_value("RESEND_WEBHOOK_SECRET")
    if not webhook_secret:
        raise HTTPException(status_code=503, detail="Resend webhook verification is not configured.")
    body = await request.body()
    if len(body) > 262144:
        raise HTTPException(status_code=413, detail="Webhook payload is too large.")
    event_id = request.headers.get("svix-id", "")
    timestamp = request.headers.get("svix-timestamp", "")
    signature = request.headers.get("svix-signature", "")
    if not verify_resend_signature(body, event_id, timestamp, signature, webhook_secret):
        raise HTTPException(status_code=401, detail="Invalid webhook signature.")
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(status_code=400, detail="Invalid webhook JSON.")
    event_type = str(payload.get("type", ""))
    data = payload.get("data") or {}
    provider_message_id = str(data.get("email_id") or data.get("id") or "")
    if not event_type.startswith("email.") or not provider_message_id:
        return {"received": True, "ignored": True}
    if db.get("email_events", event_id):
        return {"received": True, "duplicate": True}

    message = db.find_outreach_by_provider_id(provider_message_id)
    db.insert("email_events", {
        "id": event_id,
        "outreach_message_id": message["id"] if message else None,
        "provider_message_id": provider_message_id,
        "event_type": event_type,
        "payload": payload,
        "received_at": utc_now(),
    })
    delivery_state = DELIVERY_STATES.get(event_type)
    if message and delivery_state:
        apply_delivery_status(db, message["id"], delivery_state)
        log_activity(db, "email_delivery_event", f"Email delivery event: {event_type}.", message["id"])
    return {"received": True, "matched": bool(message)}


@app.get("/api/clients")
def list_clients(limit: int = 100, q: str | None = None, archived: bool = False,
                 _: str = Depends(require_auth), db: Database = Depends(database)):
    return db.list("clients", limit=limit, query=q, archived=archived)


@app.patch("/api/clients/{client_id}")
def update_client(client_id: str, payload: ClientUpdate, _: str = Depends(require_auth),
                  db: Database = Depends(database)):
    return update_managed_record(db, "clients", client_id, payload.model_dump(exclude_unset=True),
                                 required_fields=("name",), activity_kind="client_updated", label="client")


@app.post("/api/clients/{client_id}/archive")
def archive_client(client_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "clients", client_id, True)


@app.post("/api/clients/{client_id}/restore")
def restore_client(client_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "clients", client_id, False)


@app.post("/api/clients", status_code=201)
def create_client(payload: ClientCreate, _: str = Depends(require_auth), db: Database = Depends(database)):
    saved = db.insert("clients", payload.model_dump())
    log_activity(db, "client_created", f"Added client: {saved['name']}", saved["id"])
    return saved


@app.get("/api/projects")
def list_projects(limit: int = 100, q: str | None = None, archived: bool = False,
                  _: str = Depends(require_auth), db: Database = Depends(database)):
    return db.list("projects", limit=limit, query=q, archived=archived)


@app.patch("/api/projects/{project_id}")
def update_project(project_id: str, payload: ProjectUpdate, _: str = Depends(require_auth),
                   db: Database = Depends(database)):
    return update_managed_record(db, "projects", project_id, payload.model_dump(exclude_unset=True),
                                 required_fields=("name",), activity_kind="project_updated", label="project")


@app.post("/api/projects/{project_id}/archive")
def archive_project(project_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "projects", project_id, True)


@app.post("/api/projects/{project_id}/restore")
def restore_project(project_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "projects", project_id, False)


@app.post("/api/projects", status_code=201)
def create_project(payload: ProjectCreate, _: str = Depends(require_auth), db: Database = Depends(database)):
    if payload.client_id:
        client = db.get("clients", payload.client_id)
        if not client or client.get("archived_at"):
            raise HTTPException(status_code=404, detail="Active client not found.")
    saved = db.insert("projects", payload.model_dump())
    log_activity(db, "project_created", f"Created project: {saved['name']}", saved["id"])
    return saved


@app.get("/api/proposals")
def list_proposals(limit: int = 100, q: str | None = None, archived: bool = False,
                   _: str = Depends(require_auth), db: Database = Depends(database)):
    return db.list("proposals", limit=limit, query=q, archived=archived)


@app.patch("/api/proposals/{proposal_id}")
def update_proposal(proposal_id: str, payload: ProposalUpdate, _: str = Depends(require_auth),
                    db: Database = Depends(database)):
    changes = payload.model_dump(exclude_unset=True)
    if "currency" in changes and changes["currency"] is not None:
        changes["currency"] = changes["currency"].upper()
    return update_managed_record(db, "proposals", proposal_id, changes,
                                 required_fields=("title",), activity_kind="proposal_updated", label="proposal")


@app.post("/api/proposals/{proposal_id}/archive")
def archive_proposal(proposal_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "proposals", proposal_id, True)


@app.post("/api/proposals/{proposal_id}/restore")
def restore_proposal(proposal_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "proposals", proposal_id, False)


@app.post("/api/proposals", status_code=201)
def create_proposal(payload: ProposalCreate, _: str = Depends(require_auth),
                    db: Database = Depends(database)):
    if payload.client_id:
        client = db.get("clients", payload.client_id)
        if not client or client.get("archived_at"):
            raise HTTPException(status_code=404, detail="Active client not found.")
    saved = db.insert("proposals", payload.model_dump())
    log_activity(db, "proposal_created", f"Created proposal: {saved['title']}", saved["id"])
    return saved


@app.post("/api/srs/generate")
def srs(payload: SRSRequest, _: str = Depends(require_auth)):
    filename = re.sub(r"[^a-z0-9]+", "-", payload.project_name.lower()).strip("-") or "project"
    return {"filename": f"{filename}-srs.md", "markdown": generate_srs(payload)}


@app.get("/api/activity")
def list_activities(limit: int = 100, q: str | None = None,
                    _: str = Depends(require_auth), db: Database = Depends(database)):
    return db.list("activities", limit=limit, query=q)


@app.get("/api/tickets")
def list_tickets(limit: int = 100, q: str | None = None, archived: bool = False,
                 _: str = Depends(require_auth), db: Database = Depends(database)):
    return db.list("support_tickets", limit=limit, query=q, archived=archived)


@app.patch("/api/tickets/{ticket_id}")
def update_ticket(ticket_id: str, payload: TicketUpdate, _: str = Depends(require_auth),
                  db: Database = Depends(database)):
    return update_managed_record(db, "support_tickets", ticket_id, payload.model_dump(exclude_unset=True),
                                 required_fields=("title",), activity_kind="ticket_updated", label="support ticket")


@app.post("/api/tickets/{ticket_id}/archive")
def archive_ticket(ticket_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "support_tickets", ticket_id, True)


@app.post("/api/tickets/{ticket_id}/restore")
def restore_ticket(ticket_id: str, _: str = Depends(require_auth), db: Database = Depends(database)):
    return set_record_archived(db, "support_tickets", ticket_id, False)


@app.post("/api/tickets", status_code=201)
def create_ticket(payload: TicketCreate, _: str = Depends(require_auth),
                  db: Database = Depends(database)):
    if payload.client_id:
        client = db.get("clients", payload.client_id)
        if not client or client.get("archived_at"):
            raise HTTPException(status_code=404, detail="Active client not found.")
    saved = db.insert("support_tickets", payload.model_dump())
    log_activity(db, "ticket_created", f"Created support ticket: {saved['title']}", saved["id"])
    return saved
