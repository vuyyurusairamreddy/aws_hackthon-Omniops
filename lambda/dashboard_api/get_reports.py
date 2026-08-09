"""
Dashboard API.
Reads the shared OmniOps reports table, returns recent decisions plus
aggregate KPIs (tokenomics totals, projected savings, latest RTO, latest
security posture) for the dashboard front-end to render.
"""
import json
import os
from decimal import Decimal

import boto3

dynamodb = boto3.resource("dynamodb")
TABLE_NAME = os.environ.get("REPORTS_TABLE", "OmniOpsReports")
table = dynamodb.Table(TABLE_NAME)

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Allow-Methods": "GET,OPTIONS",
}


def _decimal_default(o):
    if isinstance(o, Decimal):
        return float(o)
    raise TypeError(f"Object of type {type(o)} is not JSON serializable")


def _num(item, key, default=0):
    val = item.get(key, default)
    return float(val) if val is not None else default


def handler(event, context):
    try:
        resp = table.scan()
        items = resp.get("Items", [])
        while "LastEvaluatedKey" in resp:
            resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
    except Exception as e:
        return {
            "statusCode": 500,
            "headers": {**CORS_HEADERS, "Content-Type": "application/json"},
            "body": json.dumps({"error": str(e)}),
        }

    items.sort(key=lambda x: int(x.get("timestamp", 0)), reverse=True)

    total_input_tokens = 0
    total_output_tokens = 0
    total_cost = 0.0
    for i in items:
        tok = i.get("_tokenomics", {})
        total_input_tokens += int(tok.get("input_tokens", 0))
        total_output_tokens += int(tok.get("output_tokens", 0))
        total_cost += _num(tok, "estimated_cost_usd")

    accountant_items = [i for i in items if i.get("agent") == "accountant"]
    # Do not sum repeated runs: the same demo instance can be evaluated many times.
    # Report the latest projected monthly run-rate for each distinct workload.
    latest_by_workload = {}
    for item in accountant_items:
        key = item.get("workload_name") or item.get("instance_id") or item.get("report_id")
        if key not in latest_by_workload:
            latest_by_workload[key] = item
    total_savings = sum(
        _num(i, "estimated_monthly_savings_usd")
        for i in latest_by_workload.values()
        if str(i.get("action_taken", "")).startswith("resized ")
    )

    fire_fighter_items = [i for i in items if i.get("agent") == "fire_fighter"]
    latest_rto = _num(fire_fighter_items[0], "rto_seconds") if fire_fighter_items else None

    secure_items = [i for i in items if i.get("agent") == "secure_architect"]
    latest_posture = secure_items[0] if secure_items else None
    config_compliant = int(latest_posture.get("config_compliant_resources", 0)) if latest_posture else 0
    config_non_compliant = int(latest_posture.get("config_non_compliant_resources", 0)) if latest_posture else 0

    body = {
        "reports": items[:50],
        "summary": {
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "total_estimated_cost_usd": round(total_cost, 6),
            "total_estimated_monthly_savings_usd": round(total_savings, 2),
            "savings_label": "projected monthly run-rate; deduplicated by workload",
            "latest_rto_seconds": latest_rto,
            "latest_security_posture": latest_posture,
            "config_compliant_resources": config_compliant,
            "config_non_compliant_resources": config_non_compliant,
            "config_evaluated_resources": config_compliant + config_non_compliant,
            "report_count": len(items),
        },
    }

    return {
        "statusCode": 200,
        "headers": {**CORS_HEADERS, "Content-Type": "application/json"},
        "body": json.dumps(body, default=_decimal_default),
    }
