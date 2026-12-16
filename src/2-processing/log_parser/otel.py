"""Logs in OpenTelemetry (OTel) format: they are turned into the same columns as the project format.

parse_logs (parser.py) uses this function with the lines that have "attributes" (OTel format);
the other lines are read with the JSON format agreed with input.
"""
import json
from datetime import datetime, timezone
from log_parser.headers import normalize_headers

def normalize_attributes(attributes):
    """Normalises the OpenTelemetry attributes into a dictionary."""

    if isinstance(attributes, dict):
        return attributes

    if not isinstance(attributes, list):
        return {}

    result = {}

    for attribute in attributes:

        if not isinstance(attribute, dict):
            continue

        key = attribute.get("key")
        value = attribute.get("value", {})

        if not key or not isinstance(value, dict):
            continue

        # Normalise string arrays (HTTP headers)
        if "arrayValue" in value:
            items = value["arrayValue"].get("values", [])

            result[key] = [
                item["stringValue"]
                for item in items
                if isinstance(item, dict)
                and "stringValue" in item
            ]
            continue

        for value_type in (
            "stringValue",
            "intValue",
            "doubleValue",
            "boolValue",
        ):
            if value_type in value:
                result[key] = value[value_type]
                break

    return result

def parse_otel_record(record):
    """An OTel record (already read as a dictionary) -> row with our columns, or None if it is not valid."""
    attributes = normalize_attributes(record.get("attributes", {}))

    # 1. HTTP method
    method = (
        attributes.get("http.request.method")
        or attributes.get("http.method")
        or record.get("method")
    )

    # 2. Path / Endpoint
    endpoint = (
        attributes.get("http.route")
        or attributes.get("url.path")
        or attributes.get("http.target")
        or record.get("endpoint")
    )

    # Validate the required fields
    if not isinstance(method, str) or not method.strip():
        return None

    if not isinstance(endpoint, str) or not endpoint.strip():
        return None

    row = {}

    # 3. Identifiers (project agreement + standard OTel fallback)
    row["request_id"] = attributes.get("request.id") or record.get("spanId")
    # A trace is not the same as a user session.
    row["session_id"] = attributes.get("session.id")
    row["user_id"] = attributes.get("user.id")

    row["method"] = method
    row["endpoint"] = endpoint.split("?", 1)[0]

    # Path and query parameters
    path = attributes.get("url.path") or attributes.get("http.target") or endpoint

    # If the path is not valid, use the endpoint
    if not isinstance(path, str) or not path.strip():
        path = endpoint

    query = attributes.get("url.query")

    # Compatibility with the old OpenTelemetry format
    if "?" in path:
        path, legacy_query = path.split("?", 1)
        if query is None:
            query = legacy_query

    row["path"] = path
    row["query"] = query
    # Extract the HTTP headers of the request
    headers = {}
    prefix = "http.request.header."

    for key, value in attributes.items():
        if key.startswith(prefix):
            name = key[len(prefix):].lower()
            headers[name] = value

    row["headers"] = normalize_headers(headers)
    row["status"] = attributes.get("http.response.status_code") or attributes.get("http.status_code")
    # Duration of the HTTP request in milliseconds
    row["duration_ms"] = attributes.get("app.request.duration_ms")

    # If the custom attribute does not exist, compute
    # the duration from the timestamps of the OTLP span.
    if row["duration_ms"] is None:
        start = record.get("startTimeUnixNano")
        end = record.get("endTimeUnixNano")

        if start is not None and end is not None:
            try:
                duration = (int(end) - int(start)) / 1_000_000

                if duration >= 0:
                    row["duration_ms"] = duration

            except (ValueError, TypeError, OverflowError):
                pass
    row["request_size_bytes"] = attributes.get("app.request.size_bytes")
    row["response_size_bytes"] = attributes.get("app.response.size_bytes")

    # 4. Body (JSON): it is only useful to us if it is an object
    row["body"] = None
    body = attributes.get("app.request.body") or attributes.get("http.request.body")
    if body:
        try:
            body = json.loads(body) if isinstance(body, str) else body
        except (ValueError, TypeError):
            body = None
        if isinstance(body, dict):
            row["body"] = body

    # 5. Timestamp (formato ISO8601 o nanosegundos Unix)
    row["timestamp"] = None
    raw_ts = record.get("timestamp") or record.get("Timestamp") or attributes.get("timestamp")
    if raw_ts:
        row["timestamp"] = str(raw_ts)
    else:
        nano_ts = (
            record.get("startTimeUnixNano")
            or record.get("TimestampUnixNano")
            or record.get("timeUnixNano")
        )
        if nano_ts:
            try:
                dt = datetime.fromtimestamp(int(nano_ts) / 1_000_000_000, tz=timezone.utc)
                row["timestamp"] = dt.isoformat()
                if record.get("startTimeUnixNano") is not None:
                    row["timestamp_kind"] = "start"
            except (ValueError, TypeError, OverflowError):
                row["timestamp"] = None
                row["timestamp_kind"] = "unknown"

    if not row["timestamp"]:
        return None

    return row

def parse_otlp_export(record):
    """Extracts the HTTP requests from an OTLP export."""

    rows = []

    resources = record.get("resourceSpans")

    if not isinstance(resources, list):
        return rows

    for resource in resources:

        if not isinstance(resource, dict):
            continue

        scopes = resource.get("scopeSpans")

        if not isinstance(scopes, list):
            continue

        for scope in scopes:

            if not isinstance(scope, dict):
                continue

            spans = scope.get("spans")

            if not isinstance(spans, list):
                continue

            for span in spans:

                if not isinstance(span, dict):
                    continue

                # Only server spans are processed
                if span.get("kind") not in (2, "SPAN_KIND_SERVER"):
                    continue

                row = parse_otel_record(span)

                if row is not None:
                    rows.append(row)

    return rows
