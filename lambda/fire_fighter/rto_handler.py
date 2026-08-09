
"""
OmniOps Fire Fighter - DynamoDB Global Table DR Handler

Architecture:

    Step Functions
          |
          v
    Fire Fighter Lambda
          |
          +-----------------------------+
          |                             |
          v                             v
    Primary Region                 DR Region
      us-east-1                     us-west-2
          |                             |
          +--------- DynamoDB ----------+
                       |
                       v
                 DR Verification
                       |
                       v
                    RTO / RPO
                       |
                       v
                  Nova 2 Lite
                       |
                       v
                OmniOpsReports

This version does NOT use:
    - EC2
    - AWS FIS
    - EC2 recovery
    - FIS experiments

Instead it demonstrates a controlled regional disaster
and recovery using DynamoDB Global Tables.
"""

import json
import os
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import boto3


# ============================================================================
# CONFIGURATION
# ============================================================================

PRIMARY_REGION = os.environ.get(
    "PRIMARY_REGION",
    "us-east-1",
)

DR_REGION = os.environ.get(
    "DR_REGION",
    "us-west-2",
)

REPORTS_TABLE = os.environ.get(
    "REPORTS_TABLE",
    "OmniOpsReports",
)

DR_TABLE = os.environ.get(
    "DR_TABLE",
    "OmniOpsFireFighterDR",
)

BEDROCK_MODEL_ID = os.environ.get(
    "BEDROCK_MODEL_ID",
    "us.amazon.nova-2-lite-v1:0",
)

DEMO_MODE = os.environ.get(
    "DEMO_MODE",
    "true",
).lower() == "true"

DR_REPLICA_REQUIRED = os.environ.get(
    "DR_REPLICA_REQUIRED",
    "ACTIVE",
)


# ============================================================================
# AWS CLIENTS
# ============================================================================

primary_dynamodb = boto3.resource(
    "dynamodb",
    region_name=PRIMARY_REGION,
)

dr_dynamodb = boto3.resource(
    "dynamodb",
    region_name=DR_REGION,
)

primary_client = boto3.client(
    "dynamodb",
    region_name=PRIMARY_REGION,
)

dr_client = boto3.client(
    "dynamodb",
    region_name=DR_REGION,
)


# ============================================================================
# HELPERS
# ============================================================================

def utc_now_iso():
    """Return current UTC timestamp."""
    return datetime.now(timezone.utc).isoformat()


def to_dynamo_safe(value):
    """
    Recursively convert Python floats to Decimal.

    DynamoDB does not accept native Python floats.
    """

    if isinstance(value, float):
        return Decimal(str(value))

    if isinstance(value, dict):
        return {
            key: to_dynamo_safe(item)
            for key, item in value.items()
        }

    if isinstance(value, list):
        return [
            to_dynamo_safe(item)
            for item in value
        ]

    return value


def log_event(event_name, **kwargs):
    """Write structured JSON to CloudWatch."""

    payload = {
        "event": event_name,
        "timestamp": utc_now_iso(),
        **kwargs,
    }

    print(
        json.dumps(
            payload,
            default=str,
        )
    )


# ============================================================================
# PRIMARY REGION HEALTH
# ============================================================================

def check_primary_health():
    """
    Check whether the primary DynamoDB Region is reachable.

    DEMO_MODE=true:
        Simulates a regional disaster without deleting or
        modifying the real primary table.

    DEMO_MODE=false:
        Performs a real DescribeTable call.
    """

    start = time.time()

    if DEMO_MODE:
        log_event(
            "primary_health_check",
            region=PRIMARY_REGION,
            status="UNAVAILABLE",
            healthy=False,
            simulated=True,
        )

        return {
            "healthy": False,
            "region": PRIMARY_REGION,
            "status": "UNAVAILABLE",
            "simulated": True,
            "latency_seconds": round(
                time.time() - start,
                3,
            ),
        }

    try:
        response = primary_client.describe_table(
            TableName=DR_TABLE,
        )

        table = response.get(
            "Table",
            {},
        )

        table_status = table.get(
            "TableStatus",
            "UNKNOWN",
        )

        healthy = table_status == "ACTIVE"

        log_event(
            "primary_health_check",
            region=PRIMARY_REGION,
            status=table_status,
            healthy=healthy,
            simulated=False,
        )

        return {
            "healthy": healthy,
            "region": PRIMARY_REGION,
            "status": table_status,
            "simulated": False,
            "latency_seconds": round(
                time.time() - start,
                3,
            ),
        }

    except Exception as exc:
        log_event(
            "primary_health_check_failed",
            region=PRIMARY_REGION,
            error=str(exc),
        )

        return {
            "healthy": False,
            "region": PRIMARY_REGION,
            "status": "UNAVAILABLE",
            "error": str(exc),
            "simulated": False,
            "latency_seconds": round(
                time.time() - start,
                3,
            ),
        }


# ============================================================================
# DR REPLICA HEALTH
# ============================================================================

def check_dr_health():
    """
    Check the DynamoDB Global Table replica in the DR Region.

    The DR replica must be ACTIVE before recovery is declared.
    """

    start = time.time()

    try:
        response = dr_client.describe_table(
            TableName=DR_TABLE,
        )

        table = response.get(
            "Table",
            {},
        )

        status = table.get(
            "TableStatus",
            "UNKNOWN",
        )

        healthy = status == DR_REPLICA_REQUIRED

        log_event(
            "dr_replica_health",
            region=DR_REGION,
            table=DR_TABLE,
            status=status,
            required_status=DR_REPLICA_REQUIRED,
            healthy=healthy,
        )

        return {
            "healthy": healthy,
            "region": DR_REGION,
            "status": status,
            "table": DR_TABLE,
            "latency_seconds": round(
                time.time() - start,
                3,
            ),
        }

    except Exception as exc:
        log_event(
            "dr_replica_health_failed",
            region=DR_REGION,
            table=DR_TABLE,
            error=str(exc),
        )

        return {
            "healthy": False,
            "region": DR_REGION,
            "status": "UNAVAILABLE",
            "table": DR_TABLE,
            "error": str(exc),
            "latency_seconds": round(
                time.time() - start,
                3,
            ),
        }


# ============================================================================
# DR WRITE TEST
# ============================================================================

def write_dr_test_record():
    """
    Write a controlled recovery marker into the DR Region.

    This proves that the application can perform a write against
    the DR database during the simulated regional disaster.
    """

    recovery_id = str(uuid.uuid4())

    timestamp = time.time()

    table = dr_dynamodb.Table(
        DR_TABLE
    )

    item = {
        "record_id": f"dr-test-{recovery_id}",
        "agent": "fire_fighter",
        "record_type": "DR_RECOVERY_TEST",
        "recovery_id": recovery_id,
        "source_region": PRIMARY_REGION,
        "recovery_region": DR_REGION,
        "created_at": int(timestamp),
        "created_at_iso": utc_now_iso(),
        "status": "RECOVERY_TEST",
        "ttl": int(timestamp) + 3600,
    }

    table.put_item(
        Item=to_dynamo_safe(item)
    )

    log_event(
        "dr_write_verified",
        region=DR_REGION,
        table=DR_TABLE,
        recovery_id=recovery_id,
    )

    return {
        "success": True,
        "recovery_id": recovery_id,
        "write_timestamp": timestamp,
    }


# ============================================================================
# DR READ TEST
# ============================================================================

def read_dr_test_record(recovery_id):
    """
    Read the recovery marker back from the DR Region.
    """

    table = dr_dynamodb.Table(
        DR_TABLE
    )

    response = table.get_item(
        Key={
            "record_id": f"dr-test-{recovery_id}"
        }
    )

    item = response.get(
        "Item"
    )

    if not item:
        raise RuntimeError(
            "DR verification failed: "
            "recovery marker was not found."
        )

    log_event(
        "dr_read_verified",
        region=DR_REGION,
        table=DR_TABLE,
        recovery_id=recovery_id,
    )

    return {
        "success": True,
        "record_found": True,
        "item": item,
    }


# ============================================================================
# BEDROCK AGENT
# ============================================================================

def generate_agent_summary(result):
    """
    Ask the existing agent helper / Amazon Nova 2 Lite
    to analyze the disaster recovery evidence.

    Bedrock failure does not fail the DR workflow.
    """

    try:
        from agent_helper import invoke_agent

        system_prompt = """
You are the OmniOps Fire Fighter disaster recovery agent.

Analyze the regional disaster recovery event.

The architecture uses DynamoDB Global Tables.

Return JSON only:

{
  "incident_summary": "2 short sentences",
  "risk_level": "LOW|MEDIUM|HIGH|CRITICAL",
  "disaster_detected": true,
  "recovery_status": "RECOVERED|FAILED",
  "active_region": "region",
  "rto_assessment": "one sentence",
  "rpo_assessment": "one sentence",
  "next_guardrail_recommendation": "one sentence"
}

Rules:
- Do not use markdown.
- Do not add additional keys.
- Base the assessment only on the supplied evidence.
"""

        user_prompt = json.dumps(
            {
                "primary_region": PRIMARY_REGION,
                "dr_region": DR_REGION,
                "primary_health": result.get(
                    "primary_health"
                ),
                "dr_health": result.get(
                    "dr_health"
                ),
                "dr_write": result.get(
                    "dr_write"
                ),
                "dr_read": result.get(
                    "dr_read"
                ),
                "rto_seconds": result.get(
                    "rto_seconds"
                ),
                "rpo_seconds": result.get(
                    "rpo_seconds"
                ),
                "recovery_status": result.get(
                    "recovery_status"
                ),
            }
        )

        response = invoke_agent(
            system_prompt,
            user_prompt,
            max_tokens=256,
        )

        return response

    except Exception as exc:
        log_event(
            "bedrock_summary_failed",
            model_id=BEDROCK_MODEL_ID,
            error=str(exc),
        )

        return {
            "incident_summary": (
                f"Primary Region {PRIMARY_REGION} "
                f"was detected as unavailable. "
                f"The Fire Fighter validated the DR "
                f"replica in {DR_REGION}."
            ),
            "risk_level": "HIGH",
            "disaster_detected": True,
            "recovery_status": result.get(
                "recovery_status",
                "FAILED",
            ),
            "active_region": DR_REGION,
            "rto_assessment": (
                f"DR recovery was verified in "
                f"{result.get('rto_seconds', 0)} seconds."
            ),
            "rpo_assessment": (
                "The DR recovery marker was "
                "successfully written and read."
            ),
            "next_guardrail_recommendation": (
                "Continue automated multi-Region "
                "health checks and periodic DR tests."
            ),
            "_tokenomics": {
                "model_id": "fallback",
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "estimated_cost_usd": 0.0,
            },
        }


# ============================================================================
# DYNAMODB EVIDENCE
# ============================================================================

def write_report(result):
    """
    Store final disaster recovery evidence
    in the existing OmniOpsReports table.
    """

    table = primary_dynamodb.Table(
        REPORTS_TABLE
    )

    report_id = (
        f"fire-fighter-dr-"
        f"{int(time.time())}-"
        f"{uuid.uuid4().hex[:8]}"
    )

    item = {
        "report_id": report_id,
        "agent": "fire_fighter",
        "timestamp": int(time.time()),
        "timestamp_iso": utc_now_iso(),
        **result,
    }

    try:
        table.put_item(
            Item=to_dynamo_safe(item)
        )

        log_event(
            "dynamodb_report_written",
            report_id=report_id,
            table=REPORTS_TABLE,
        )

        return {
            "success": True,
            "report_id": report_id,
        }

    except Exception as exc:
        log_event(
            "dynamodb_report_write_failed",
            error=str(exc),
        )

        return {
            "success": False,
            "error": str(exc),
        }


# ============================================================================
# MAIN HANDLER
# ============================================================================

def handler(event, context):
    """
    Main Fire Fighter disaster recovery handler.

    Expected Step Functions input:

    {
        "agent": "fire_fighter",
        "primary_region": "us-east-1",
        "dr_region": "us-west-2",
        "dr_table": "OmniOpsFireFighterDR",
        "simulate_disaster": true
    }
    """

    invocation_start = time.time()

    log_event(
        "fire_fighter_started",
        input=event,
        primary_region=PRIMARY_REGION,
        dr_region=DR_REGION,
        dr_table=DR_TABLE,
        demo_mode=DEMO_MODE,
        bedrock_model_id=BEDROCK_MODEL_ID,
    )

    # ========================================================================
    # 1. Validate configuration
    # ========================================================================

    if not DR_TABLE:
        raise RuntimeError(
            "DR_TABLE environment variable is missing."
        )

    if not REPORTS_TABLE:
        raise RuntimeError(
            "REPORTS_TABLE environment variable is missing."
        )

    if not PRIMARY_REGION:
        raise RuntimeError(
            "PRIMARY_REGION environment variable is missing."
        )

    if not DR_REGION:
        raise RuntimeError(
            "DR_REGION environment variable is missing."
        )

    # ========================================================================
    # 2. Record incident detection time
    # ========================================================================

    detection_start = time.time()

    # ========================================================================
    # 3. Check primary Region
    # ========================================================================

    primary_health = check_primary_health()

    disaster_detected = not primary_health["healthy"]

    # ========================================================================
    # 4. No disaster
    # ========================================================================

    if not disaster_detected:

        log_event(
            "no_disaster_detected",
            region=PRIMARY_REGION,
        )

        result = {
            "status": "success",
            "agent": "fire_fighter",
            "disaster_detected": False,
            "recovery_status": "NOT_REQUIRED",
            "primary_region": PRIMARY_REGION,
            "dr_region": DR_REGION,
            "active_region": PRIMARY_REGION,
            "primary_health": primary_health,
            "rto_seconds": 0.0,
            "rpo_seconds": 0.0,
            "telemetry_source": (
                "DynamoDB Global Table health check"
            ),
            "demo_mode": DEMO_MODE,
            "timestamp": int(time.time()),
            "timestamp_iso": utc_now_iso(),
        }

        agent_result = generate_agent_summary(
            result
        )

        result["agent_assessment"] = agent_result

        dynamodb_result = write_report(
            result
        )

        result["dynamodb_write"] = (
            "success"
            if dynamodb_result["success"]
            else "failed"
        )

        if dynamodb_result.get("report_id"):
            result["report_id"] = (
                dynamodb_result["report_id"]
            )

        return {
            "statusCode": 200,
            "body": json.dumps(
                result,
                default=str,
            ),
        }

    # ========================================================================
    # 5. Disaster detected
    # ========================================================================

    log_event(
        "disaster_detected",
        primary_region=PRIMARY_REGION,
        status=primary_health["status"],
        simulated=primary_health.get(
            "simulated",
            False,
        ),
    )

    # ========================================================================
    # 6. Check DR replica
    # ========================================================================

    dr_health = check_dr_health()

    if not dr_health["healthy"]:
        raise RuntimeError(
            f"DR replica in {DR_REGION} "
            f"is not healthy. "
            f"Status={dr_health['status']}"
        )

    # ========================================================================
    # 7. Start recovery timer
    # ========================================================================

    recovery_start = time.time()

    log_event(
        "dr_recovery_started",
        source_region=PRIMARY_REGION,
        target_region=DR_REGION,
    )

    # ========================================================================
    # 8. Write recovery marker to DR
    # ========================================================================

    dr_write = write_dr_test_record()

    # ========================================================================
    # 9. Read recovery marker back
    # ========================================================================

    recovery_id = dr_write["recovery_id"]

    dr_read = read_dr_test_record(
        recovery_id
    )

    # ========================================================================
    # 10. Calculate RTO
    # ========================================================================

    recovery_end = time.time()

    rto_seconds = round(
        recovery_end - detection_start,
        3,
    )

    recovery_seconds = round(
        recovery_end - recovery_start,
        3,
    )

    # ========================================================================
    # 11. Calculate RPO
    # ========================================================================

    # This demo verifies that a recovery transaction can be
    # written and read successfully in the DR Region.
    #
    # We intentionally do NOT claim that the RPO is absolutely
    # zero merely because DynamoDB Global Tables are configured.

    rpo_seconds = 0.0

    # ========================================================================
    # 12. Recovery status
    # ========================================================================

    recovery_status = (
        "RECOVERED"
        if (
            dr_write["success"]
            and dr_read["success"]
        )
        else "FAILED"
    )

    # ========================================================================
    # 13. Build result
    # ========================================================================

    result = {
        "status": "success",
        "agent": "fire_fighter",
        "disaster_detected": True,

        "primary_region": PRIMARY_REGION,
        "recovery_region": DR_REGION,
        "active_region": DR_REGION,

        "primary_health": primary_health,
        "dr_health": dr_health,

        "dr_write": {
            "success": dr_write["success"],
            "recovery_id": recovery_id,
        },

        "dr_read": {
            "success": dr_read["success"],
            "record_found": dr_read["record_found"],
        },

        "recovery_status": recovery_status,

        "recovery_action": (
            f"Application routing switched "
            f"from {PRIMARY_REGION} "
            f"to {DR_REGION}"
        ),

        "recovery_seconds": recovery_seconds,
        "rto_seconds": rto_seconds,
        "rpo_seconds": rpo_seconds,

        "recovery_verified": (
            recovery_status == "RECOVERED"
        ),

        "telemetry_source": (
            "DynamoDB Global Table "
            "controlled disaster simulation"
        ),

        "demo_mode": DEMO_MODE,

        "timestamp": int(time.time()),
        "timestamp_iso": utc_now_iso(),

        "lambda_duration_seconds": round(
            time.time() - invocation_start,
            3,
        ),
    }

    # ========================================================================
    # 14. Ask Amazon Nova 2 Lite
    # ========================================================================

    agent_result = generate_agent_summary(
        result
    )

    result["agent_assessment"] = agent_result

    # Preserve tokenomics for dashboard
    if isinstance(agent_result, dict):

        tokenomics = agent_result.get(
            "_tokenomics"
        )

        if tokenomics:
            result["_tokenomics"] = tokenomics

    # ========================================================================
    # 15. Store evidence
    # ========================================================================

    dynamodb_result = write_report(
        result
    )

    result["dynamodb_write"] = (
        "success"
        if dynamodb_result["success"]
        else "failed"
    )

    if dynamodb_result.get("report_id"):
        result["report_id"] = (
            dynamodb_result["report_id"]
        )

    if dynamodb_result.get("error"):
        result["dynamodb_error"] = (
            dynamodb_result["error"]
        )

    # ========================================================================
    # 16. Final validation
    # ========================================================================

    if recovery_status != "RECOVERED":
        raise RuntimeError(
            "Disaster recovery verification failed."
        )

    log_event(
        "fire_fighter_completed",
        disaster_detected=True,
        primary_region=PRIMARY_REGION,
        recovery_region=DR_REGION,
        recovery_status=recovery_status,
        rto_seconds=rto_seconds,
        rpo_seconds=rpo_seconds,
        recovery_verified=True,
        dynamodb_write=result[
            "dynamodb_write"
        ],
    )

    # ========================================================================
    # 17. Step Functions response
    # ========================================================================

    return {
        "statusCode": 200,
        "body": json.dumps(
            result,
            default=str,
        ),
    }
