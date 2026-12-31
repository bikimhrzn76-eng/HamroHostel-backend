from django.conf import settings

from .otp import cooldown_left
from .rules import DOC_LABELS, approval_blockers, checklist, required_kinds


def application_state(app, admin=False):
    org, owner = app.organization, app.owner
    hp = getattr(org, "hostel_profile", None)
    op = getattr(owner, "owner_profile", None)
    items, percent = checklist(app)
    required = required_kinds(op)
    docs = {d.kind: d for d in org.documents.all()}
    contacts = {c.channel: c for c in owner.contact_verifications.all()}

    def contact(channel, target):
        c = contacts.get(channel)
        return {"target": target, "verified": bool(c and c.verified_at), "verified_at": c.verified_at if c else None, "resend_in": cooldown_left(c)}

    data = {
        "id": app.id, "status": app.status, "reference_id": app.reference_id, "submitted_at": app.submitted_at, "decided_at": app.decided_at,
        "decision_note": app.decision_note, "editable": app.editable, "percent": percent, "checklist": items,
        "owner": {
            "full_name": owner.full_name, "phone": owner.phone, "email": owner.email,
            "role": getattr(op, "role", ""), "business_registered": getattr(op, "business_registered", None),
            "registration_number": getattr(op, "registration_number", ""), "issuing_authority": getattr(op, "issuing_authority", ""),
            "registration_date": getattr(op, "registration_date", None), "has_pan": getattr(op, "has_pan", None),
            "pan_number": getattr(op, "pan_number", ""), "business_phone": getattr(op, "business_phone", ""), "business_email": getattr(op, "business_email", ""),
        },
        "hostel": {
            "id": org.id, "name": org.name, "hostel_type": getattr(hp, "hostel_type", ""), "province": getattr(hp, "province", ""),
            "district": getattr(hp, "district", ""), "municipality": getattr(hp, "municipality", ""), "ward": getattr(hp, "ward", None),
            "address": getattr(hp, "address", ""), "latitude": getattr(hp, "latitude", None), "longitude": getattr(hp, "longitude", None),
            "maps_url": getattr(hp, "maps_url", ""), "contact_phone": getattr(hp, "contact_phone", ""), "capacity": getattr(hp, "capacity", None),
            "has_logo": bool(hp and hp.logo),
        },
        "documents": [{
            "kind": kind, "label": label, "required": kind in required, "id": docs[kind].id if kind in docs else None,
            "status": docs[kind].status if kind in docs else "not_uploaded", "comment": docs[kind].comment if kind in docs else "",
            "filename": docs[kind].original_name if kind in docs else "", "size": docs[kind].size if kind in docs else 0,
            "content_type": docs[kind].content_type if kind in docs else "", "uploaded_at": docs[kind].uploaded_at if kind in docs else None,
        } for kind, label in DOC_LABELS.items()],
        "photos": [{"id": p.id, "category": p.category, "filename": p.original_name, "size": p.size} for p in org.photos.all()],
        "contacts": {"phone": contact("phone", owner.phone), "email": contact("email", owner.email)},
        "contact_verification_required": settings.REQUIRE_CONTACT_VERIFICATION,
    }
    if admin:
        blockers = approval_blockers(app)
        data["blockers"] = blockers
        data["can_approve"] = app.status in ("pending", "under_review") and not blockers
        data["history"] = [{"action": h.action, "detail": h.detail, "actor": h.actor.full_name if h.actor else "System", "created_at": h.created_at}
                           for h in org.verification_history.select_related("actor")[:60]]
    return data
