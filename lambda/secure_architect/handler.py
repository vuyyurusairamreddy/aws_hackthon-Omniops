"""
Secure Architect agent.

Reads AWS Config compliance state AND the real S3 Block Public Access
configuration for the OmniOps demo bucket.

The agent:
1. Reads AWS Config posture.
2. Reads the real S3 security configuration.
3. Uses Bedrock for security reasoning.
4. Applies a deterministic safety guardrail.
5. Remediates the demo bucket when a real gap exists.
6. Verifies the remediation.
7. Writes the evidence to DynamoDB.

The remediation is intentionally bounded to ONE known demo bucket.
"""

import json
import os
import time

import boto3

from agent_helper import invoke_agent, to_dynamo_safe

# ============================================================

# AWS CLIENTS

# ============================================================

config_client = boto3.client("config")
s3 = boto3.client("s3")
dynamodb = boto3.resource("dynamodb")

# ============================================================

# ENVIRONMENT

# ============================================================

TABLE_NAME = os.environ.get(
"REPORTS_TABLE",
"OmniOpsReports",
)

BUCKET_NAME = os.environ.get(
"DEMO_BUCKET_NAME"
)

# ============================================================

# BEDROCK SYSTEM PROMPT

# ============================================================

SYSTEM_PROMPT = """
You are the Secure Architect agent in Project OmniOps,
an autonomous AWS cloud governance platform.

Analyze:

1. AWS Config compliance information.
2. The actual S3 Block Public Access configuration
   for the specific demo bucket.

Return ONLY valid JSON with these keys:

{
"posture_summary": "2-3 sentences",
"risk_level": "LOW|MEDIUM|HIGH",
"next_guardrail_recommendation": "1 sentence",
"remediate_bucket_public_access": true|false
}

The field "remediate_bucket_public_access" must be true
when any of these S3 Block Public Access controls are false:

* BlockPublicAcls
* IgnorePublicAcls
* BlockPublicPolicy
* RestrictPublicBuckets

Do not recommend remediation outside the supplied bucket.
"""

# ============================================================

# HELPERS

# ============================================================

def _normalize_count(value):
    """
    Normalize an AWS API count.

    Normally AWS returns an integer, but this function also
    handles dictionaries and strings so the agent cannot crash
    because of an unexpected response representation.

    Supported examples:

        5
        "5"
        {"value": 5}
        {"Value": 5}
        {"count": 5}
        {"Count": 5}
    """

    if value is None:
        return 0

    if isinstance(value, bool):
        return int(value)

    if isinstance(value, (int, float)):
        return int(value)

    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0

    if isinstance(value, dict):

        for key in (
            "value",
            "Value",
            "count",
            "Count",
            "number",
            "Number",
        ):

            if key in value:
                return _normalize_count(
                    value[key]
                )

        # Last-resort handling for nested structures.
        for nested_value in value.values():

            if isinstance(
                nested_value,
                (int, float),
            ):
                return int(nested_value)

        return 0

    return 0


def _get_public_access_block():
    """
    Read the actual S3 Public Access Block configuration.

    If no Public Access Block configuration exists,
    treat all four controls as disabled.
    """

    if not BUCKET_NAME:
        return None

    try:

        response = s3.get_public_access_block(
            Bucket=BUCKET_NAME
        )

        configuration = response.get(
            "PublicAccessBlockConfiguration",
            {},
        )

        return {
            "BlockPublicAcls": bool(
                configuration.get(
                    "BlockPublicAcls",
                    False,
                )
            ),
            "IgnorePublicAcls": bool(
                configuration.get(
                    "IgnorePublicAcls",
                    False,
                )
            ),
            "BlockPublicPolicy": bool(
                configuration.get(
                    "BlockPublicPolicy",
                    False,
                )
            ),
            "RestrictPublicBuckets": bool(
                configuration.get(
                    "RestrictPublicBuckets",
                    False,
                )
            ),
        }

    except s3.exceptions.NoSuchPublicAccessBlockConfiguration:

        return {
            "BlockPublicAcls": False,
            "IgnorePublicAcls": False,
            "BlockPublicPolicy": False,
            "RestrictPublicBuckets": False,
        }

    except s3.exceptions.ClientError as exc:

        error_code = (
            exc.response
            .get("Error", {})
            .get("Code", "")
        )

        if error_code == (
            "NoSuchPublicAccessBlockConfiguration"
        ):

            return {
                "BlockPublicAcls": False,
                "IgnorePublicAcls": False,
                "BlockPublicPolicy": False,
                "RestrictPublicBuckets": False,
            }

        raise


def _has_public_access_gap(bucket_state):
    """
    Return True when any S3 Public Access Block control
    is disabled.
    """

    if not bucket_state:
        return False

    required_controls = [
        "BlockPublicAcls",
        "IgnorePublicAcls",
        "BlockPublicPolicy",
        "RestrictPublicBuckets",
    ]

    return any(
        bucket_state.get(
            control,
            False,
        ) is not True
        for control in required_controls
    )


def _remediate_public_access():
    """
    Enable all four S3 Public Access Block controls.

    This is intentionally restricted to BUCKET_NAME.
    """

    if not BUCKET_NAME:
        raise RuntimeError(
            "DEMO_BUCKET_NAME environment variable is missing."
        )

    s3.put_public_access_block(
        Bucket=BUCKET_NAME,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )


def _verify_remediation(bucket_state):
    """
    Verify that every Public Access Block control
    is enabled.
    """

    if not bucket_state:
        return False

    required_controls = [
        "BlockPublicAcls",
        "IgnorePublicAcls",
        "BlockPublicPolicy",
        "RestrictPublicBuckets",
    ]

    return all(
        bucket_state.get(
            control,
            False,
        ) is True
        for control in required_controls
    )


def _safe_json(value):
    """
    Convert arbitrary values into JSON-safe data.
    """

    try:
        json.dumps(value)
        return value

    except TypeError:
        return str(value)
# ============================================================

# HANDLER

# ============================================================

def handler(event, context):
    invocation_timestamp = int(time.time())

    # ========================================================
    # 1. GET AWS CONFIG COMPLIANCE SUMMARY
    # ========================================================

    config_summary = {}

    try:
        evaluations = config_client.get_compliance_summary_by_config_rule()
        config_summary = evaluations.get("ComplianceSummary", {})

        if not isinstance(config_summary, dict):
            config_summary = {"raw_summary": config_summary}

    except Exception as exc:
        config_summary = {
            "note": "Config summary unavailable.",
            "error": str(exc),
        }

    # ========================================================
    # 2. NORMALIZE CONFIG COUNTS
    # ========================================================

    compliant = _normalize_count(
        config_summary.get("CompliantResourceCount", 0)
    )

    non_compliant = _normalize_count(
        config_summary.get("NonCompliantResourceCount", 0)
    )

    evaluated = compliant + non_compliant

    compliance_percent = (
        round((compliant / evaluated) * 100, 1)
        if evaluated
        else None
    )

    # ========================================================
    # 3. READ REAL S3 SECURITY POSTURE
    # ========================================================

    bucket_state_before = None

    if BUCKET_NAME:
        try:
            bucket_state_before = _get_public_access_block()
        except Exception as exc:
            bucket_state_before = {"error": str(exc)}

    bucket_has_security_gap = _has_public_access_gap(bucket_state_before)

    # ========================================================
    # 4. PREPARE BEDROCK INPUT
    # ========================================================

    user_prompt = (
        "AWS Config compliance summary:\n"
        f"{json.dumps(config_summary, default=str)}\n\n"
        "Normalized compliance metrics:\n"
        f"Compliant resources: {compliant}\n"
        f"Non-compliant resources: {non_compliant}\n"
        f"Evaluated resources: {evaluated}\n"
        f"Compliance percentage: {compliance_percent}\n\n"
        f"S3 Block Public Access configuration for bucket '{BUCKET_NAME}':\n"
        f"{json.dumps(bucket_state_before, default=str)}\n\n"
        f"Deterministic S3 security gap detected: {bucket_has_security_gap}"
    )

    # ========================================================
    # 5. BEDROCK REASONING
    # ========================================================

    try:
        result = invoke_agent(SYSTEM_PROMPT, user_prompt)

        if not isinstance(result, dict):
            result = {
                "posture_summary": str(result),
                "risk_level": "MEDIUM",
                "next_guardrail_recommendation": (
                    "Review the detected AWS security posture."
                ),
                "remediate_bucket_public_access": bucket_has_security_gap,
            }

    except Exception as exc:
        result = {
            "posture_summary": (
                "Bedrock reasoning failed; deterministic security guardrail "
                "was used."
            ),
            "risk_level": "HIGH" if bucket_has_security_gap else "MEDIUM",
            "next_guardrail_recommendation": (
                "Enable all S3 Block Public Access controls when a gap is detected."
            ),
            "remediate_bucket_public_access": bucket_has_security_gap,
            "bedrock_error": str(exc),
            "_tokenomics": {
                "model_id": "n/a",
                "input_tokens": 0,
                "output_tokens": 0,
                "estimated_cost_usd": 0,
            },
        }

    # ========================================================
    # 6. DETERMINISTIC SAFETY GUARDRAIL
    # ========================================================

    model_requested_remediation = bool(
        result.get("remediate_bucket_public_access", False)
    )

    remediation_allowed = (
        bool(BUCKET_NAME)
        and bucket_has_security_gap
        and os.environ.get("REMEDIATION_MODE", "BOUNDED") == "BOUNDED"
    )

    remediation_decision = remediation_allowed

    # ========================================================
    # 7. APPLY REMEDIATION
    # ========================================================

    action_taken = "none"
    bucket_state_after = bucket_state_before
    remediation_verified = False

    if remediation_decision:
        try:
            _remediate_public_access()
            bucket_state_after = _get_public_access_block()
            remediation_verified = _verify_remediation(bucket_state_after)

            if remediation_verified:
                action_taken = (
                    "enabled and verified all four "
                    f"S3 Block Public Access controls on {BUCKET_NAME}"
                )
            else:
                action_taken = (
                    "remediation API call succeeded but verification failed"
                )

        except Exception as exc:
            action_taken = f"remediation failed: {exc}"
            remediation_verified = False

    else:
        if bucket_has_security_gap:
            action_taken = (
                "security gap detected but remediation was not allowed by the bounded guardrail"
            )
        else:
            action_taken = "no S3 Public Access Block remediation required"

    # ========================================================
    # 8. BUILD EVIDENCE RESULT
    # ========================================================

    result["config_compliant_resources"] = compliant
    result["config_non_compliant_resources"] = non_compliant
    result["config_evaluated_resources"] = evaluated
    result["config_compliance_percent"] = compliance_percent
    result["bucket_name"] = BUCKET_NAME
    result["bucket_security_gap_detected"] = bucket_has_security_gap
    result["bucket_public_access_before"] = bucket_state_before
    result["bucket_public_access_after"] = bucket_state_after
    result["model_requested_remediation"] = model_requested_remediation
    result["remediation_allowed"] = remediation_allowed
    result["remediation_verified"] = remediation_verified
    result["action_taken"] = action_taken
    result["agent"] = "secure_architect"
    result["timestamp"] = invocation_timestamp

    # ========================================================
    # 9. DYNAMODB EVIDENCE
    # ========================================================

    try:
        table = dynamodb.Table(TABLE_NAME)
        item = {
            "report_id": f"secure-architect-{invocation_timestamp}",
            "agent": "secure_architect",
            "timestamp": invocation_timestamp,
            **result,
        }
        table.put_item(Item=to_dynamo_safe(item))
        result["dynamodb_write"] = "success"

    except Exception as exc:
        result["dynamodb_write"] = "failed"
        result["dynamodb_error"] = str(exc)

    # ========================================================
    # 10. RETURN API RESPONSE
    # ========================================================

    return {
        "statusCode": 200,
        "body": json.dumps(_safe_json(result), default=str),
    }
