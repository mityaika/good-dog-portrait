from __future__ import annotations

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Base, PreviewSet, Upload, User
from app.services.report_sources import validate_logrocket_metric
from app.services.weekly_report import (
    ReportConfig,
    change,
    collect_funnel,
    deliver_once,
    order_kind,
    render_report,
    report_periods,
    scheduled_end,
    summarize_payments,
    utc,
)


@pytest.fixture
def cfg():
    return ReportConfig("owner@example.com", "owner@example.com", "owner",
                        frozenset({"qa"}), frozenset({"uncertain"}))


def test_calendar_windows_and_dst():
    previous, current = report_periods(date(2026, 11, 5))
    assert current.start.date() == date(2026, 10, 29)
    assert (utc(current.end) - utc(current.start)).total_seconds() == 169 * 3600
    assert previous.end == current.start
    _, spring = report_periods(date(2026, 3, 12))
    assert (utc(spring.end) - utc(spring.start)).total_seconds() == 167 * 3600
    assert scheduled_end(datetime(2026, 10, 15, 12, 59, tzinfo=UTC)) == date(2026, 10, 8)
    assert scheduled_end(datetime(2026, 10, 15, 13, 0, tzinfo=UTC)) == date(2026, 10, 15)
    assert scheduled_end(datetime(2026, 10, 17, 18, 0, tzinfo=UTC)) == date(2026, 10, 15)


def test_database_funnel_exclusions_and_half_open_bounds(cfg):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    periods = report_periods(date(2026, 10, 15))
    with Session(engine) as db:
        db.add(User(id="owner", email="owner@example.com"))
        for ident, is_test, user, at in (
            ("old", False, None, periods[0].start), ("customer", False, None, periods[1].start),
            ("marked", True, None, periods[1].start), ("qa", False, None, periods[1].start),
            ("owner-upload", False, "owner", periods[1].start),
            ("uncertain", False, None, periods[1].start), ("outside", False, None, periods[1].end),
        ):
            db.add(Upload(id=ident, source_path="test", is_test=is_test, user_id=user,
                          validation_status="accepted", validation_payload={}, created_at=utc(at)))
        db.flush()
        for ident, upload, marked in (("p1", "customer", False), ("p2", "customer", True),
                                      ("p3", "marked", False), ("p4", "uncertain", False)):
            db.add(PreviewSet(id=ident, upload_id=upload, is_test=marked, selected_style="test",
                              created_at=utc(periods[1].start)))
        db.commit()
        counts = collect_funnel(db, periods, cfg)
        assert counts == {"uploads": [1, 1], "accepted": [1, 1], "previews": [0, 1],
                          "excluded_uploads": [0, 3], "uncertain_uploads": [0, 1], "uncertain_previews": [0, 1]}


def test_order_excludes_marked_selected_preview_and_owner_email(cfg):
    order = SimpleNamespace(user_id=None, user=None, customer_email=None,
                            preview_image=SimpleNamespace(preview_set=SimpleNamespace(is_test=True)))
    assert order_kind(order, cfg) == "test"
    order.preview_image.preview_set.is_test = False
    order.customer_email = "OWNER@example.com"
    assert order_kind(order, cfg) == "test"
    assert order_kind(None, cfg) == "unmatched"


def test_payments_success_time_duplicates_free_orders_refunds_and_tests():
    periods = report_periods(date(2026, 10, 15))
    old = int(utc(periods[0].start).timestamp())
    now = int(utc(periods[1].start).timestamp())
    def event(ident, typ, at, order="customer", **extra):
        return {"type": typ, "created": at, "livemode": True, "data": {"object": {
            "id": ident, "metadata": {"order_id": order}, "amount_received": 900,
            "currency": "usd", "created": old - 86400, **extra,
        }}}
    events = [event("pi1", "payment_intent.succeeded", old),
              event("pi2", "payment_intent.succeeded", now),
              event("pi2", "payment_intent.succeeded", now + 1),
              event("pi_test", "payment_intent.succeeded", now, "test"),
              event("pi_uncertain", "payment_intent.succeeded", now, "uncertain"),
              event("pi_missing", "payment_intent.succeeded", now, "unmatched"),
              event("pi_outside", "payment_intent.succeeded", int(utc(periods[1].end).timestamp())),
              event("cs_free", "checkout.session.completed", now, payment_status="no_payment_required"),
              event("re1", "refund.created", old, amount=200, payment_intent="pi1", status="succeeded"),
              event("re1", "refund.updated", now, amount=200, payment_intent="pi1", status="succeeded")]
    data = summarize_payments(events, periods, lambda ident: ident,
                              lambda ident: {"metadata": {"order_id": "customer"}})
    assert data["sales"] == [1, 1]
    assert data["revenue"] == {"USD": [900, 900]}
    assert data["refunds"] == {"USD": [200, 0]}
    assert data["complimentary"] == [0, 1]
    assert data["excluded_sales"] == [0, 1]
    assert data["uncertain_sales"] == [0, 1]
    assert data["unmatched"] == [0, 1]


def metric_payload(period, cfg):
    return {"metricDefinition": {
        "filters": [{"type": key, "operator": "IS_NOT", "strings": [value]} for key, value in
                    (("userID", cfg.owner_id), ("email", cfg.owner_email))],
        "compoundFilters": [{"type": "timeOnPage", "params": {
            "url": {"strings": [cfg.site_url + "/"], "operator": "STARTS_WITH"},
            "time": {"operator": "COUNT_GT", "num": 0}}}],
        "metricDetails": {"metricType": "CHART", "timeConfig": {"timeRange": {
            "start": utc(period.start).isoformat(),
            "end": (utc(period.end) - timedelta(milliseconds=1)).isoformat()}},
            "timeseriesDetails": {"timeseriesType": "SessionCount", "aggregations": [
                {"filters": [], "compoundFilters": [], "type": "SESSION_COUNT"}]}}},
        "metricQueryResult": {"buckets": [{"bucketStartTime": utc(period.start).isoformat(), "docCounts": [24]}]}}


def test_logrocket_refuses_changed_filters_boundaries_or_incomplete_buckets(cfg):
    period = report_periods(date(2026, 10, 15))[1]
    payload = metric_payload(period, cfg)
    assert validate_logrocket_metric(payload, period, cfg) == 24
    invalid = deepcopy(payload)
    invalid["metricDefinition"]["filters"] = []
    with pytest.raises(ValueError):
        validate_logrocket_metric(invalid, period, cfg)
    invalid = deepcopy(payload)
    invalid["metricDefinition"]["metricDetails"]["timeConfig"]["timeRange"]["end"] = utc(period.end).isoformat()
    with pytest.raises(ValueError):
        validate_logrocket_metric(invalid, period, cfg)
    invalid = deepcopy(payload)
    invalid["metricQueryResult"]["buckets"].append({
        "bucketStartTime": (utc(period.start) + timedelta(hours=1)).isoformat(), "docCounts": [2]})
    with pytest.raises(ValueError):
        validate_logrocket_metric(invalid, period, cfg)


def test_missing_zero_and_safe_rendering():
    assert change(None, 2) == "Unavailable"
    assert change(0, 0) == "No change"
    assert change(0, 2) == "+2 (from 0)"
    assert change(20, 33) == "+13 (+65%)"
    report = {"periods": ["A", "B"], "rows": [{"label": "<script>", "values": [None, 2]}], "notes": []}
    _, plain, html = render_report(report)
    assert "Unavailable" in plain
    assert "<script>" not in html


def test_delivery_deduplication_and_ambiguous_outcome(tmp_path):
    report = {"periods": ["A", "B"], "rows": [], "notes": []}
    sent = []
    def send(**kwargs):
        sent.append(kwargs)
    assert deliver_once(tmp_path, date(2026, 10, 15), "owner@example.com", report, send) == "accepted"
    assert deliver_once(tmp_path, date(2026, 10, 15), "owner@example.com", report, send) == "already_accepted"
    assert len(sent) == 1
    def fail(**kwargs):
        raise TimeoutError("SMTP outcome unknown")
    with pytest.raises(TimeoutError):
        deliver_once(tmp_path, date(2026, 10, 22), "owner@example.com", report, fail)
    with pytest.raises(RuntimeError, match="needs review"):
        deliver_once(tmp_path, date(2026, 10, 22), "owner@example.com", report, send)
    assert len(sent) == 1
