from django.conf import settings

from .models import Application, Document

DOC_LABELS = {k: label for k, label in Document.Kind.choices}


def required_kinds(profile):
    kinds = {"citizenship_front", "citizenship_back"}
    if profile and profile.business_registered:
        kinds.add("business_registration")
    if profile and profile.has_pan:
        kinds.add("pan_certificate")
    return kinds


def checklist(app):
    """Everything the owner must finish before submitting. Returns (items, percent complete)."""
    org, owner = app.organization, app.owner
    hp = getattr(org, "hostel_profile", None)
    op = getattr(owner, "owner_profile", None)
    contacts = {c.channel: c for c in owner.contact_verifications.all()}
    uploaded = {d.kind for d in org.documents.all()}
    items = []

    def add(key, label, done):
        items.append({"key": key, "label": label, "done": bool(done)})

    if settings.REQUIRE_CONTACT_VERIFICATION:  # off by default: owners can then submit without verifying
        add("mobile", "Mobile number verified", contacts.get("phone") and contacts["phone"].verified_at)
        add("email", "Email verified", contacts.get("email") and contacts["email"].verified_at)
    add("hostel", "Hostel details", hp and org.name and all([hp.hostel_type, hp.province, hp.district, hp.municipality, hp.address]))
    add("location", "Hostel location", hp and hp.latitude is not None and hp.longitude is not None)
    registered, has_pan = (op.business_registered, op.has_pan) if op else (None, None)
    add("business", "Business details", op and op.role and registered is not None and has_pan is not None
        and (not registered or all([op.registration_number, op.issuing_authority, op.registration_date]))
        and (not has_pan or op.pan_number))
    for kind in ("citizenship_front", "citizenship_back"):
        add(kind, DOC_LABELS[kind], kind in uploaded)
    if registered:
        add("business_registration", DOC_LABELS["business_registration"], "business_registration" in uploaded)
    if has_pan:
        add("pan_certificate", DOC_LABELS["pan_certificate"], "pan_certificate" in uploaded)
    add("terms", "Declaration accepted", app.terms_accepted_at)
    return items, round(100 * sum(i["done"] for i in items) / len(items))


def approval_blockers(app):
    """Reasons an application can't be approved yet."""
    items, _ = checklist(app)
    blockers = [i["label"] for i in items if not i["done"] and i["key"] != "terms"]
    required = required_kinds(getattr(app.owner, "owner_profile", None))
    for doc in app.organization.documents.all():
        if doc.kind in required and doc.status != Document.Status.APPROVED:
            blockers.append(f"{DOC_LABELS[doc.kind]} is {doc.get_status_display().lower()}")
    return blockers
