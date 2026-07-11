from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.db.models import ApexDomain, CrawlerScript, FullDomain, GetCapture, PostCapture, GetUrl
from webarchiver.scheduler.url_identity import public_suffix_identity_profile

router = APIRouter(prefix="/api/domains", tags=["domains"])


@router.get("")
def list_apex_domains(db: Session = Depends(db_session)) -> dict[str, list]:
    items = db.query(ApexDomain).order_by(ApexDomain.apex_hostname.asc()).all()
    return {
        "items": [
            {
                "id": item.id,
                "apex_hostname": item.apex_hostname,
                "status": item.status,
                "seen_http": item.seen_http,
                "seen_https": item.seen_https,
                "crawl_count": item.crawl_count,
                "success_count": item.success_count,
                "failure_count": item.failure_count,
                "route_script_id": item.route_script_id,
            }
            for item in items
        ]
    }


@router.get("/public-suffix/identity-profile")
def domain_public_suffix_identity_profile() -> dict[str, object]:
    return public_suffix_identity_profile()


@router.post("/{apex_domain_id}/status")
def update_domain_status(
    apex_domain_id: int,
    payload: dict[str, str],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    apex = db.query(ApexDomain).filter(ApexDomain.id == apex_domain_id).one_or_none()
    if apex is None:
        raise HTTPException(status_code=404, detail="apex domain not found")
    status = str(payload.get("status", "")).strip().lower()
    if status not in {"active", "paused", "banned"}:
        raise HTTPException(status_code=400, detail="invalid status")
    apex.status = status
    db.commit()
    return {"id": apex.id, "apex_hostname": apex.apex_hostname, "status": apex.status}


@router.get("/{apex_domain_id}/captures")
def list_domain_captures(apex_domain_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    apex = db.query(ApexDomain).filter(ApexDomain.id == apex_domain_id).one_or_none()
    if apex is None:
        raise HTTPException(status_code=404, detail="apex domain not found")
    full_domain_ids = [row.id for row in db.query(FullDomain).filter(FullDomain.apex_domain_id == apex_domain_id).all()]
    url_ids = [row.id for row in db.query(GetUrl).filter(GetUrl.full_domain_id.in_(full_domain_ids)).all()] if full_domain_ids else []
    get_captures = db.query(GetCapture).filter(GetCapture.url_id.in_(url_ids)).order_by(GetCapture.id.desc()).limit(50).all() if url_ids else []
    post_captures = db.query(PostCapture).filter(PostCapture.url_id.in_(url_ids)).order_by(PostCapture.id.desc()).limit(50).all() if url_ids else []
    script_ids = sorted({item.script_id for item in get_captures} | {item.script_id for item in post_captures})
    scripts = {row.id: row.script_path for row in db.query(CrawlerScript).filter(CrawlerScript.id.in_(script_ids)).all()} if script_ids else {}
    return {
        "domain": {
            "id": apex.id,
            "apex_hostname": apex.apex_hostname,
            "crawl_count": apex.crawl_count,
            "success_count": apex.success_count,
            "failure_count": apex.failure_count,
            "route_script_id": apex.route_script_id,
        },
        "captures": {
            "get": [
                {
                    "id": item.id,
                    "final_url": item.final_url,
                    "http_status": item.http_status,
                    "script_id": item.script_id,
                    "script_path": scripts.get(item.script_id),
                }
                for item in get_captures
            ],
            "post": [
                {
                    "id": item.id,
                    "final_url": item.final_url,
                    "http_status": item.http_status,
                    "script_id": item.script_id,
                    "script_path": scripts.get(item.script_id),
                }
                for item in post_captures
            ],
        },
    }
