"""Read-only business reporting; no customer records are relabeled or changed."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Order, PreviewSet, Upload


@dataclass(frozen=True)
class ReportConfig:
    recipient: str
    owner_email: str
    owner_id: str
    excluded_uploads: frozenset[str] = frozenset()
    uncertain_uploads: frozenset[str] = frozenset()
    timezone: str = "America/New_York"
    marker_since: date = date(2026, 10, 16)  # First full day after browser activation.
    cf_account: str = ""
    cf_site: str = ""
    cf_token: str = field(default="", repr=False)
    lr_project: str = ""
    lr_token: str = field(default="", repr=False)
    site_url: str = "https://portrait.example.com"


@dataclass(frozen=True)
class Period:
    start: datetime
    end: datetime

    @property
    def label(self) -> str:
        return f"{self.start:%b %d}–{self.end - timedelta(days=1):%b %d, %Y}"


def report_periods(end: date, timezone: str = "America/New_York") -> tuple[Period, Period]:
    tz = ZoneInfo(timezone)
    boundaries = [datetime.combine(end - timedelta(days=d), time(), tz) for d in (14, 7, 0)]
    return Period(*boundaries[:2]), Period(*boundaries[1:])


def scheduled_end(now: datetime, timezone: str = "America/New_York") -> date:
    local = now.astimezone(ZoneInfo(timezone))
    end = local.date() - timedelta(days=(local.weekday() - 3) % 7)
    if local.weekday() == 3 and local.hour < 9:
        end -= timedelta(days=7)
    return end


def utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def bucket_for(value: datetime, periods: tuple[Period, Period]) -> int | None:
    return next((i for i, p in enumerate(periods) if utc(p.start) <= utc(value) < utc(p.end)), None)


def upload_kind(upload: Upload, cfg: ReportConfig) -> str:
    if (upload.is_test or upload.id in cfg.excluded_uploads or upload.user_id == cfg.owner_id
            or (upload.user and upload.user.email.lower() == cfg.owner_email)):
        return "test"
    return "uncertain" if upload.id in cfg.uncertain_uploads else "customer"


def order_kind(order: Order | None, cfg: ReportConfig) -> str:
    if order is None:
        return "unmatched"
    if (order.user_id == cfg.owner_id or (order.customer_email or "").lower() == cfg.owner_email
            or (order.user and order.user.email.lower() == cfg.owner_email)
            or order.preview_image.preview_set.is_test):
        return "test"
    return upload_kind(order.upload, cfg)


def collect_funnel(db: Session, periods: tuple[Period, Period], cfg: ReportConfig) -> dict[str, list[int]]:
    result = {name: [0, 0] for name in (
        "uploads", "accepted", "previews", "excluded_uploads", "uncertain_uploads", "uncertain_previews",
    )}
    start, end = utc(periods[0].start), utc(periods[1].end)
    for upload in db.scalars(select(Upload).where(Upload.created_at >= start, Upload.created_at < end)):
        i = bucket_for(upload.created_at, periods)
        if i is None:
            continue
        kind = upload_kind(upload, cfg)
        if kind == "test":
            result["excluded_uploads"][i] += 1
        elif kind == "uncertain":
            result["uncertain_uploads"][i] += 1
        else:
            result["uploads"][i] += 1
            result["accepted"][i] += int(upload.validation_status == "accepted")
    for preview in db.scalars(select(PreviewSet).where(PreviewSet.created_at >= start, PreviewSet.created_at < end)):
        i = bucket_for(preview.created_at, periods)
        kind = "test" if preview.is_test else upload_kind(preview.upload, cfg)
        if i is not None and kind != "test":
            result["uncertain_previews" if kind == "uncertain" else "previews"][i] += 1
    return result


def summarize_payments(events: list[dict], periods: tuple[Period, Period], classify, retrieve_intent) -> dict:
    """Count each successful live PaymentIntent once at its success event time.

    A print package has one intent even though it has Order and PrintOrder rows.
    A separately paid print upgrade has its own intent and is a separate sale.
    Successful refunds are reported separately, including refunds of older sales.
    """
    result = {name: [0, 0] for name in ("sales", "complimentary", "excluded_sales", "uncertain_sales", "unmatched")}
    result.update(revenue={}, refunds={})
    seen: set[tuple[str, str]] = set()
    for event in sorted(events, key=lambda e: e["created"]):
        if not event.get("livemode"):
            continue
        obj = event["data"]["object"]
        typ = event["type"]
        if typ == "payment_intent.succeeded":
            category, amount, metadata = "payment", obj["amount_received"], obj.get("metadata", {})
        elif typ in {"refund.created", "refund.updated"} and obj.get("status") == "succeeded":
            if typ == "refund.updated" and event["data"].get("previous_attributes", {}).get("status") not in {
                "pending", "requires_action",
            }:
                continue
            category, amount = "refund", obj["amount"]
            intent = retrieve_intent(obj.get("payment_intent"))
            metadata = intent.get("metadata", {})
        elif typ == "checkout.session.completed" and obj.get("payment_status") == "no_payment_required":
            category, amount, metadata = "complimentary", 0, obj.get("metadata", {})
        else:
            continue
        key = category, obj["id"]
        if key in seen:
            continue
        seen.add(key)
        i = bucket_for(datetime.fromtimestamp(event["created"], UTC), periods)
        if i is None:
            continue
        kind = classify(metadata.get("order_id"))
        if kind != "customer":
            result[{"test": "excluded_sales", "uncertain": "uncertain_sales", "unmatched": "unmatched"}[kind]][i] += 1
            continue
        if category == "complimentary":
            result["complimentary"][i] += 1
        elif category == "payment":
            if amount > 0:
                result["sales"][i] += 1
                result["revenue"].setdefault(obj["currency"].upper(), [0, 0])[i] += amount
        else:
            result["refunds"].setdefault(obj["currency"].upper(), [0, 0])[i] += amount
    return result


def change(previous: int | float | None, current: int | float | None) -> str:
    if previous is None or current is None:
        return "Unavailable"
    delta = current - previous
    if delta == 0:
        return "No change"
    absolute = f"{delta:+g}"
    return f"{absolute} ({delta / previous:+.0%})" if previous else f"{absolute} (from 0)"


def render_report(report: dict) -> tuple[str, str, str]:
    title = "Good Dog Portrait weekly report"
    previous, current = report["periods"]
    lines = [title, f"{current} compared with {previous} (New York time).", ""]
    html_rows = []
    for row in report["rows"]:
        values = row["values"]
        def display(value, row=row):
            if value is None:
                return "Unavailable"
            return f"{row['currency']} {value / 100:,.2f}" if row.get("currency") else str(value)
        delta = change(*[v / 100 if row.get("currency") and v is not None else v for v in values])
        cells = [row["label"], display(values[0]), display(values[1]), delta]
        lines.append(f"{cells[0]}: {cells[1]} → {cells[2]}; {cells[3]}")
        html_rows.append("<tr>" + "".join(
            f'<td style="padding:10px 8px;border-bottom:1px solid #e3e6e3">{escape(c)}</td>' for c in cells
        ) + "</tr>")
    lines += ["", *report["notes"]]
    notes = "".join(f"<p>{escape(note)}</p>" for note in report["notes"])
    markup = (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{title}</title></head>'
        '<body style="margin:0;background:#f4f6f2;color:#20392c;font-family:Arial,sans-serif">'
        '<div style="max-width:760px;margin:24px auto;padding:24px;background:white;border-radius:12px">'
        f'<h1 style="font-size:24px">{title}</h1><p>{escape(current)} compared with {escape(previous)}.</p>'
        '<p>Two complete weeks, using New York time. Known tests are excluded where identifiable.</p>'
        '<table style="width:100%;border-collapse:collapse;font-size:14px;text-align:left">'
        '<thead><tr><th>Metric</th><th>Previous 7 days</th><th>Last 7 days</th><th>Change</th></tr></thead>'
        f'<tbody>{"".join(html_rows)}</tbody></table><div style="font-size:14px;line-height:1.5">{notes}</div>'
        '</div></body></html>'
    )
    return f"Good Dog weekly report | {current}", "\n".join(lines), markup


def deliver_once(directory: Path, end: date, recipient: str, report: dict, send) -> str:
    """Reserve before SMTP. Ambiguous sends require review, never blind retries."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = hashlib.sha256(recipient.lower().encode()).hexdigest()[:16]
    path = directory / f"{end.isoformat()}-{key}.json"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        existing = json.loads(path.read_text())
        if existing.get("status") == "accepted":
            return "already_accepted"
        raise RuntimeError("Previous send outcome needs review; delivery was not repeated") from None
    state = {"status": "sending", "created_at": datetime.now(UTC).isoformat(), "report": report}
    with os.fdopen(fd, "w") as handle:
        json.dump(state, handle)
        handle.flush()
        os.fsync(handle.fileno())
    subject, plain, html = render_report(report)
    send(email=recipient, subject=subject, plain=plain, html=html, message_id=f"{end}-{key}")
    state["status"] = "accepted"
    state["accepted_at"] = datetime.now(UTC).isoformat()
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as handle:
        json.dump(state, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    return "accepted"
