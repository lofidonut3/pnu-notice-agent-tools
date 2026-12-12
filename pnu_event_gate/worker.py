from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .ai import AIClient
from .analysis import DEFAULT_MAX_VISUAL_PAGES, run_ai_analysis
from .gemini import DEFAULT_CHAT_MODEL, DEFAULT_EMBEDDING_MODEL
from .content import (
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_TEXT_CHARS,
    DEFAULT_MAX_TOTAL_BYTES,
    resolve_notice_materials,
)
from .evidence import evidence_from_materials
from .events import now_iso
from .scan import run_scan
from .store import NoticeStore, dumps_json


AnalysisClientFactory = Callable[[], AIClient]
NotificationSender = Callable[[str, dict[str, Any]], dict[str, Any]]


def run_watch_cycle(
    *,
    store: NoticeStore,
    events_url: str,
    cache_dir: Path,
    client_factory: AnalysisClientFactory,
    notification_sender: NotificationSender | None,
    default_email_to: str | None = None,
    include_baseline: bool = False,
    process_limit: int = 20,
    send_limit: int = 20,
    max_attempts: int = 5,
    use_embeddings: bool = True,
    max_visual_pages: int = DEFAULT_MAX_VISUAL_PAGES,
    chat_model: str = DEFAULT_CHAT_MODEL,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
) -> dict[str, Any]:
    if process_limit <= 0 or send_limit <= 0:
        raise ValueError("process and send limits must be greater than zero")

    started_at = now_iso()
    run_id = store.start_run(command="run-watch-cycle", started_at=started_at)
    store.commit()
    scan_payload = None
    try:
        scan_payload = run_scan(
            store=store,
            events_url=events_url,
            include_baseline=include_baseline,
            report_empty=True,
        )
        candidates = _pending_candidates(store, max_attempts, process_limit)
        client: AIClient | None = None
        processed: list[dict[str, Any]] = []
        for candidate in candidates:
            if client is None:
                client = client_factory()
            processed.append(
                process_candidate(
                    store=store,
                    candidate=candidate,
                    client=client,
                    cache_dir=cache_dir,
                    default_email_to=default_email_to,
                    max_attempts=max_attempts,
                    use_embeddings=use_embeddings,
                    max_visual_pages=max_visual_pages,
                    chat_model=chat_model,
                    embedding_model=embedding_model,
                )
            )

        deliveries = deliver_due_notifications(
            store=store,
            sender=notification_sender,
            limit=send_limit,
            max_attempts=max_attempts,
        )
        warnings = list((scan_payload or {}).get("warnings") or [])
        warnings.extend(
            str(item["error"])
            for item in [*processed, *deliveries]
            if item.get("error")
        )
        store.finish_run(
            run_id,
            finished_at=now_iso(),
            status="degraded" if warnings else "ok",
            input_event_count=int((scan_payload or {}).get("input_event_count") or 0),
            candidate_count=len(candidates),
            warnings=warnings,
        )
        store.commit()
        return {
            "type": "pnu_notice_watch_cycle",
            "completed_at": now_iso(),
            "scan": scan_payload,
            "candidate_count": len(candidates),
            "processed": processed,
            "deliveries": deliveries,
            "status": store.status_summary(),
        }
    except Exception as error:
        store.rollback()
        store.finish_run(
            run_id,
            finished_at=now_iso(),
            status="failed",
            input_event_count=int((scan_payload or {}).get("input_event_count") or 0),
            warnings=[*((scan_payload or {}).get("warnings") or []), f"{type(error).__name__}: {error}"],
        )
        store.commit()
        raise


def process_candidate(
    *,
    store: NoticeStore,
    candidate: dict[str, Any],
    client: AIClient,
    cache_dir: Path,
    default_email_to: str | None,
    max_attempts: int,
    use_embeddings: bool,
    max_visual_pages: int,
    chat_model: str = DEFAULT_CHAT_MODEL,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
) -> dict[str, Any]:
    started_at = now_iso()
    store.update_candidate(candidate["candidate_id"], status="processing", now=started_at)
    store.commit()
    try:
        stored_profile = store.get_profile(
            candidate["watch_id"], candidate.get("profile_revision")
        )
        profile = stored_profile["profile"]
        request = str(profile.get("request") or "").strip()
        intent = profile.get("compiled_intent")
        if not request or not isinstance(intent, dict):
            raise ValueError("candidate watch profile requires request and compiled_intent")

        materials = resolve_notice_materials(
            candidate["event"],
            override_url=None,
            download_attachments=False,
            cache_dir=cache_dir,
            max_text_chars=DEFAULT_MAX_TEXT_CHARS,
            max_file_bytes=DEFAULT_MAX_FILE_BYTES,
            max_total_bytes=DEFAULT_MAX_TOTAL_BYTES,
            attachment_policy="relevant",
            watch_request=request,
        )
        store.update_candidate(
            candidate["candidate_id"],
            status="analyzing",
            now=now_iso(),
            materials=materials,
        )
        store.commit()

        evidence = evidence_from_materials(materials)
        analysis = run_ai_analysis(
            client=client,
            request=request,
            evidence=evidence,
            notice=materials.get("notice") or candidate["event"],
            use_embeddings=use_embeddings,
            max_visual_pages=max_visual_pages,
            compiled_intent=intent,
            chat_model=chat_model,
            embedding_model=embedding_model,
        )
        classification = analysis["decision"]["classification"]
        recipient = profile_email(profile) or default_email_to
        queued = False
        if classification == "matched":
            if not recipient:
                store.update_candidate(
                    candidate["candidate_id"],
                    status="needs_attention",
                    now=now_iso(),
                    result=analysis,
                    error="matched decision has no email recipient",
                )
                persist_user_notification(
                    store=store,
                    profile=profile,
                    candidate=candidate,
                    analysis=analysis,
                    delivery_status="needs_attention",
                    error="matched decision has no email recipient",
                    now=now_iso(),
                )
            else:
                notification = build_notification(
                    candidate=candidate,
                    analysis=analysis,
                    recipient=recipient,
                    now=now_iso(),
                )
                queued = store.enqueue_notification(notification)
                outbox = store.get_notification(notification["outbox_id"])
                persist_user_notification(
                    store=store,
                    profile=profile,
                    candidate=candidate,
                    analysis=analysis,
                    outbox_id=notification["outbox_id"],
                    delivery_status=(
                        "queued" if outbox["status"] == "pending" else str(outbox["status"])
                    ),
                    error=outbox.get("last_error"),
                    now=now_iso(),
                )
                store.update_candidate(
                    candidate["candidate_id"],
                    status="completed",
                    now=now_iso(),
                    result=analysis,
                )
        elif classification == "uncertain":
            store.update_candidate(
                candidate["candidate_id"],
                status="needs_attention",
                now=now_iso(),
                result=analysis,
                error="analysis remained uncertain",
            )
            persist_user_notification(
                store=store,
                profile=profile,
                candidate=candidate,
                analysis=analysis,
                delivery_status="not_applicable",
                error="analysis remained uncertain",
                now=now_iso(),
            )
        else:
            store.update_candidate(
                candidate["candidate_id"],
                status="completed",
                now=now_iso(),
                result=analysis,
            )
        store.commit()
        return {
            "candidate_id": candidate["candidate_id"],
            "classification": classification,
            "notification_queued": queued,
            "status": store.get_candidate(candidate["candidate_id"])["status"],
        }
    except Exception as error:  # noqa: BLE001 - candidate remains durable for retry/review.
        attempts = int(candidate.get("attempts") or 0) + 1
        status = "needs_attention" if attempts >= max_attempts else "failed_retryable"
        updated = store.update_candidate(
            candidate["candidate_id"],
            status=status,
            now=now_iso(),
            error=f"{type(error).__name__}: {error}",
            increment_attempts=True,
        )
        store.commit()
        return {
            "candidate_id": candidate["candidate_id"],
            "classification": None,
            "notification_queued": False,
            "status": updated["status"],
            "error": updated["last_error"],
        }


def build_notification(
    *,
    candidate: dict[str, Any],
    analysis: dict[str, Any],
    recipient: str,
    now: str,
) -> dict[str, Any]:
    decision_hash = hashlib.sha256(
        dumps_json(
            {
                "decision": analysis["decision"],
                "email": analysis["email"],
            }
        ).encode("utf-8")
    ).hexdigest()
    identity = (
        f"{candidate['watch_id']}:{candidate['event_id']}:"
        f"{decision_hash}:email:{recipient}"
    )
    outbox_id = "notif_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    payload = {
        **analysis["email"],
        "message_id": f"<{outbox_id}@pnu-notice-agent.local>",
    }
    return {
        "outbox_id": outbox_id,
        "candidate_id": candidate["candidate_id"],
        "watch_id": candidate["watch_id"],
        "event_id": candidate["event_id"],
        "decision_hash": decision_hash,
        "channel": "email",
        "recipient": recipient,
        "payload": payload,
        "status": "pending",
        "attempts": 0,
        "created_at": now,
        "updated_at": now,
    }


def deliver_due_notifications(
    *,
    store: NoticeStore,
    sender: NotificationSender | None,
    limit: int,
    max_attempts: int,
) -> list[dict[str, Any]]:
    due = store.list_due_notifications(now=now_iso(), limit=limit)
    if sender is None:
        return [
            {"outbox_id": item["outbox_id"], "status": "queued"}
            for item in due
        ]

    results = []
    for item in due:
        attempted_at = now_iso()
        try:
            metadata = sender(item["recipient"], item["payload"])
            sent = store.mark_notification_sent(item["outbox_id"], now=attempted_at)
            store.update_user_notification_delivery(
                item["outbox_id"],
                status="sent",
                now=attempted_at,
                sent_at=attempted_at,
            )
            store.record_receipt(
                {
                    "receipt_id": "receipt_" + item["outbox_id"],
                    "candidate_id": item["candidate_id"],
                    "watch_id": item["watch_id"],
                    "event_id": item["event_id"],
                    "channel": item["channel"],
                    "payload_hash": item["decision_hash"],
                    "status": "sent",
                    "created_at": attempted_at,
                    "sent_at": attempted_at,
                    "metadata": metadata,
                }
            )
            store.commit()
            results.append({"outbox_id": item["outbox_id"], "status": sent["status"]})
        except Exception as error:  # noqa: BLE001 - outbox retry is the reliability boundary.
            failed = store.mark_notification_failed(
                item["outbox_id"],
                now=attempted_at,
                error=f"{type(error).__name__}: {error}",
                max_attempts=max_attempts,
            )
            store.update_user_notification_delivery(
                item["outbox_id"],
                status=failed["status"],
                now=attempted_at,
                error=failed["last_error"],
            )
            store.commit()
            results.append(
                {
                    "outbox_id": item["outbox_id"],
                    "status": failed["status"],
                    "error": failed["last_error"],
                }
            )
    return results


def profile_email(profile: dict[str, Any]) -> str | None:
    delivery = profile.get("delivery") or {}
    if not isinstance(delivery, dict):
        return None
    value = str(delivery.get("email_to") or "").strip()
    return value or None


def persist_user_notification(
    *,
    store: NoticeStore,
    profile: dict[str, Any],
    candidate: dict[str, Any],
    analysis: dict[str, Any],
    delivery_status: str,
    now: str,
    outbox_id: str | None = None,
    error: str | None = None,
) -> dict[str, Any] | None:
    owner = profile.get("owner") or {}
    if not isinstance(owner, dict) or owner.get("type") != "web_request":
        return None
    user_id = str(owner.get("user_id") or "").strip()
    request_id = str(owner.get("request_id") or "").strip()
    if not user_id or not request_id:
        return None

    decision = analysis.get("decision") or {}
    classification = str(decision.get("classification") or "uncertain")
    if classification not in {"matched", "uncertain"}:
        return None
    notice = candidate.get("event") or {}
    selected = (analysis.get("retrieval") or {}).get("selected") or []
    evidence = []
    for item in selected:
        if not isinstance(item, dict):
            continue
        evidence.append(
            {
                "id": str(item.get("id") or ""),
                "source_name": str(item.get("source_name") or "공지 본문"),
                "kind": str(item.get("kind") or "text"),
                "page": item.get("page"),
                "row": item.get("row"),
            }
        )
    identity = "alert_" + hashlib.sha256(
        str(candidate["candidate_id"]).encode("utf-8")
    ).hexdigest()[:24]
    return store.upsert_user_notification(
        {
            "id": identity,
            "outbox_id": outbox_id,
            "user_id": user_id,
            "watch_request_id": request_id,
            "watch_id": candidate["watch_id"],
            "candidate_id": candidate["candidate_id"],
            "event_id": candidate["event_id"],
            "notice_id": candidate.get("notice_id"),
            "classification": classification,
            "delivery_status": delivery_status,
            "title": str(notice.get("title") or "부산대학교 공지 판정 결과"),
            "summary": str(decision.get("summary") or "판정 결과를 확인해 주세요."),
            "notice_url": notice.get("url") or notice.get("detail_url"),
            "facts": decision.get("facts") or [],
            "evidence": evidence,
            "last_error": error,
            "created_at": now,
            "updated_at": now,
            "sent_at": now if delivery_status == "sent" else None,
        }
    )


def _pending_candidates(
    store: NoticeStore, max_attempts: int = 5, process_limit: int = 20,
) -> list[dict[str, Any]]:
    now = datetime.fromisoformat(now_iso())
    stale_before = now - timedelta(minutes=30)
    stale = []
    for status in ("processing", "analyzing", "resolving"):
        for candidate in store.list_candidates(status=status):
            try:
                updated_at = datetime.fromisoformat(candidate["updated_at"])
            except (TypeError, ValueError):
                updated_at = stale_before
            if updated_at <= stale_before:
                stale.append(candidate)
    candidates = [
        *store.list_candidates(status="pending"),
        *store.list_candidates(status="failed_retryable"),
        *stale,
    ]
    candidates.sort(key=lambda item: (item["created_at"], item["candidate_id"]))
    if process_limit == 1 and candidates:
        return candidates[:1]
    # Reserve at most one slot for recovery so both queues advance under load.
    recovery = store.deferred_analysis_retry(max_attempts, now)
    return candidates[:process_limit - len(recovery)] + recovery
