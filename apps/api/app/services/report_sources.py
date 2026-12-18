from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx

from app.services.weekly_report import Period, ReportConfig, utc


def cloudflare_totals(periods: tuple[Period, Period], cfg: ReportConfig) -> dict[str, list[int]]:
    if not all((cfg.cf_token, cfg.cf_account, cfg.cf_site)):
        raise ValueError("Cloudflare credentials are not configured")
    query = '''query($account: string!, $previous: AccountRumPageloadEventsAdaptiveGroupsFilter_InputObject!,
        $current: AccountRumPageloadEventsAdaptiveGroupsFilter_InputObject!) {
        viewer { accounts(filter: {accountTag: $account}) {
            previous: rumPageloadEventsAdaptiveGroups(limit: 1, filter: $previous) { count sum { visits } }
            current: rumPageloadEventsAdaptiveGroups(limit: 1, filter: $current) { count sum { visits } }
        } }
    }'''
    variables = {"account": cfg.cf_account}
    for name, p in zip(("previous", "current"), periods, strict=True):
        variables[name] = {"siteTag": cfg.cf_site, "bot": 0,
                           "datetime_geq": utc(p.start).isoformat(), "datetime_lt": utc(p.end).isoformat()}
    with httpx.Client(timeout=30, headers={"Authorization": f"Bearer {cfg.cf_token}"}) as client:
        response = client.post(
            "https://api.cloudflare.com/client/v4/graphql", json={"query": query, "variables": variables},
        )
        response.raise_for_status()
        body = response.json()
    if body.get("errors"):
        raise ValueError("Cloudflare rejected the analytics query")
    accounts = body["data"]["viewer"]["accounts"]
    if len(accounts) != 1:
        raise ValueError("Cloudflare account data is missing")
    groups = [accounts[0][name] for name in ("previous", "current")]
    return {"visits": [sum(g["sum"]["visits"] for g in group) for group in groups],
            "pageviews": [sum(g["count"] for g in group) for group in groups]}


class LogRocketClient:
    def __init__(self, cfg: ReportConfig):
        if not cfg.lr_token or not cfg.lr_project:
            raise ValueError("LogRocket credentials are not configured")
        self.url = f"https://mcp.logrocket.com/mcp/{cfg.lr_project}?toolsets=metrics&timezone={cfg.timezone}"
        self.client = httpx.Client(timeout=90, headers={
            "Authorization": f"Bearer {cfg.lr_token}", "Accept": "application/json, text/event-stream",
        })
        self.ident = 0

    def call(self, method: str, params: dict, *, notification: bool = False) -> dict:
        self.ident += 1
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            payload["id"] = self.ident
        for attempt in range(2):
            try:
                response = self.client.post(self.url, json=payload)
                break
            except (httpx.TransportError, httpx.TimeoutException):
                if attempt:
                    raise
        response.raise_for_status()
        if session := response.headers.get("mcp-session-id"):
            self.client.headers["mcp-session-id"] = session
        if notification:
            return {}
        if response.headers.get("content-type", "").startswith("text/event-stream"):
            messages = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
            body = next(m for m in messages if m.get("id") == self.ident)
        else:
            body = response.json()
        if body.get("error") or body.get("result", {}).get("isError"):
            raise ValueError("LogRocket query failed")
        return body["result"]


def validate_logrocket_metric(payload: dict, period: Period, cfg: ReportConfig) -> int:
    """Never trust the natural-language translator without verifying its filters."""
    definition = payload["metricDefinition"]
    expected = {("userID", cfg.owner_id), ("email", cfg.owner_email)}
    filters = definition["filters"]
    if len(filters) != 2 or {
        (f["type"], f["strings"][0]) for f in filters
        if f.get("operator") == "IS_NOT" and len(f.get("strings", [])) == 1
    } != expected:
        raise ValueError("LogRocket owner exclusions did not match")
    compound = definition["compoundFilters"]
    if len(compound) != 1 or compound[0]["type"] != "timeOnPage":
        raise ValueError("LogRocket production URL filter did not match")
    params = compound[0]["params"]
    if params["url"] != {"strings": [cfg.site_url + "/"], "operator": "STARTS_WITH"}:
        raise ValueError("LogRocket URL scope did not match")
    if params["time"] != {"operator": "COUNT_GT", "num": 0}:
        raise ValueError("LogRocket added a duration restriction")
    details = definition["metricDetails"]
    times = details["timeConfig"]["timeRange"]
    if (datetime.fromisoformat(times["start"]) != utc(period.start)
            or datetime.fromisoformat(times["end"]) != utc(period.end) - timedelta(milliseconds=1)):
        raise ValueError("LogRocket date boundaries did not match")
    series = details["timeseriesDetails"]
    if (details["metricType"] != "CHART" or series["timeseriesType"] != "SessionCount"
            or series["aggregations"] != [{"filters": [], "compoundFilters": [], "type": "SESSION_COUNT"}]):
        raise ValueError("LogRocket returned a different metric")
    total = 0
    seen = set()
    buckets = payload["metricQueryResult"]["buckets"]
    if not buckets:
        raise ValueError("LogRocket returned no time buckets")
    for bucket in buckets:
        timestamp = datetime.fromisoformat(bucket["bucketStartTime"])
        values = bucket["docCounts"]
        if timestamp in seen or len(values) != 1 or type(values[0]) is not int or values[0] < 0:
            raise ValueError("Invalid LogRocket bucket")
        seen.add(timestamp)
        if not utc(period.start) <= timestamp < utc(period.end):
            raise ValueError("LogRocket returned a bucket outside the requested period")
        total += values[0]
    if len(buckets) > 1:
        expected = set()
        cursor = utc(period.start)
        while cursor < utc(period.end):
            expected.add(cursor)
            cursor += timedelta(hours=1)
        if seen != expected:
            raise ValueError("LogRocket hourly buckets are incomplete")
    return total


def logrocket_totals(periods: tuple[Period, Period], cfg: ReportConfig) -> list[int]:
    client = LogRocketClient(cfg)
    try:
        client.call("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                  "clientInfo": {"name": "good-dog-weekly-report", "version": "1.0"}})
        client.call("notifications/initialized", {}, notification=True)
        totals = []
        for period in periods:
            start = utc(period.start).isoformat()
            end = (utc(period.end) - timedelta(milliseconds=1)).isoformat()
            query = (
                f"Return SessionCount as a CHART with one SESSION_COUNT aggregation, no breakdown. "
                f"Use explicit timeRange start {start} and end {end}. "
                f"Use exactly two global filters: userID IS_NOT {cfg.owner_id}; email IS_NOT {cfg.owner_email}. "
                f"Include anonymous sessions. Use exactly one compound timeOnPage filter: "
                f"url STARTS_WITH {cfg.site_url}/, time COUNT_GT 0. No other filters. "
                "Use ENTIRE_RANGE aggregationInterval. Return the metric definition and query result."
            )
            result = client.call("tools/call", {"name": "build_metric", "arguments": {
                "query": query, "timezone": cfg.timezone,
            }})
            payload = next(json.loads(c["text"]) for c in result["content"] if c["type"] == "text")
            totals.append(validate_logrocket_metric(payload, period, cfg))
        return totals
    finally:
        client.client.close()


def stripe_events(periods: tuple[Period, Period], api_key: str) -> tuple[list[dict], dict]:
    if not api_key:
        raise ValueError("Stripe credentials are not configured")
    # Stripe only retains events for 30 days. Refuse incomplete historical reports.
    start = utc(periods[0].start)
    if start < datetime.now(UTC) - timedelta(days=29):
        raise ValueError("Requested period exceeds Stripe event retention")
    params = {"limit": 100, "created[gte]": int(start.timestamp()),
              "created[lt]": int(utc(periods[1].end).timestamp())}
    types = ["payment_intent.succeeded", "checkout.session.completed", "refund.created", "refund.updated"]
    params.update({f"types[{i}]": value for i, value in enumerate(types)})
    events, intents = [], {}
    with httpx.Client(base_url="https://api.stripe.com/v1/", auth=(api_key, ""), timeout=30) as client:
        for _ in range(100):
            response = client.get("events", params=params)
            response.raise_for_status()
            page = response.json()
            events.extend(page["data"])
            if not page["has_more"]:
                break
            if not page["data"]:
                raise ValueError("Stripe pagination returned an empty page")
            params["starting_after"] = page["data"][-1]["id"]
        else:
            raise ValueError("Stripe reporting pagination limit exceeded")
        for event in events:
            obj = event["data"]["object"]
            if event["type"] in {"refund.created", "refund.updated"} and obj.get("payment_intent"):
                intent_id = obj["payment_intent"]
                if intent_id not in intents:
                    response = client.get(f"payment_intents/{intent_id}")
                    response.raise_for_status()
                    intents[intent_id] = response.json()
    return events, intents
