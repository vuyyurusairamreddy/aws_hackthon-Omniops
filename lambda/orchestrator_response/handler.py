import json
import os
from decimal import Decimal

import boto3
from botocore.config import Config


# ============================================================
# CONFIGURATION
# ============================================================

MODEL_ID = os.environ.get(
    "BEDROCK_MODEL_ID",
    "us.amazon.nova-2-lite-v1:0",
)

REGION = os.environ.get(
    "AWS_REGION_NAME",
    os.environ.get("AWS_REGION", "us-east-1"),
)


bedrock = boto3.client(
    "bedrock-runtime",
    region_name=REGION,
    config=Config(
        connect_timeout=10,
        read_timeout=60,
        retries={"max_attempts": 3},
    ),
)


# ============================================================
# HELPERS
# ============================================================

def json_safe(value):
    """
    Convert Decimal and other values into JSON-safe objects.
    """

    if isinstance(value, Decimal):
        if value % 1 == 0:
            return int(value)

        return float(value)

    if isinstance(value, dict):
        return {
            key: json_safe(val)
            for key, val in value.items()
        }

    if isinstance(value, list):
        return [
            json_safe(item)
            for item in value
        ]

    return value


def unwrap_lambda_result(value):
    """
    LambdaInvoke normally returns:

        {
            "Payload": {...}
        }

    Handle that structure safely.
    """

    if not isinstance(value, dict):
        return value

    payload = value.get("Payload")

    if payload is not None:
        return unwrap_lambda_result(payload)

    return value


def unwrap_stepfunctions_result(value):
    """
    StepFunctionsStartExecution can return the nested execution
    output as a JSON string.

    Handle both string and dictionary forms.
    """

    if value is None:
        return {}

    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return unwrap_stepfunctions_result(parsed)
        except Exception:
            return {
                "raw_output": value
            }

    if not isinstance(value, dict):
        return value

    # Some integrations return Output.
    if "Output" in value:
        return unwrap_stepfunctions_result(
            value["Output"]
        )

    # Some integrations return Payload.
    if "Payload" in value:
        return unwrap_stepfunctions_result(
            value["Payload"]
        )

    return value


def extract_agent_result(raw_result):
    """
    Normalize Lambda and Step Functions output.
    """

    result = unwrap_lambda_result(raw_result)

    if isinstance(result, dict):

        # Common Lambda response shape:
        # {
        #   "statusCode": 200,
        #   "body": "..."
        # }

        body = result.get("body")

        if body is not None:

            if isinstance(body, str):
                try:
                    return json.loads(body)
                except Exception:
                    return {
                        "body": body
                    }

            return body

    return result


# ============================================================
# AGENT STATUS
# ============================================================

def agent_status(result):
    """
    Since the response-builder only executes after the previous
    Step Functions states succeed, execution itself proves the
    agent completed.

    Still inspect explicit status fields when available.
    """

    if not isinstance(result, dict):
        return "SUCCEEDED"

    explicit_status = result.get("status")

    if explicit_status:
        normalized = str(explicit_status).upper()

        if normalized in {
            "FAILED",
            "ERROR",
            "FAILURE",
        }:
            return "FAILED"

        if normalized in {
            "SUCCESS",
            "SUCCEEDED",
            "RECOVERED",
            "COMPLETED",
        }:
            return "SUCCEEDED"

    return "SUCCEEDED"


# ============================================================
# NOVA 2 LITE
# ============================================================

def invoke_nova(prompt):
    """
    Ask Amazon Nova 2 Lite to synthesize the three-agent evidence.

    The model is explicitly instructed to:
      - not invent facts
      - use only supplied evidence
      - explain why the result matters
      - produce actionable recommendations
    """

    system_prompt = """
You are the OmniOps senior cloud operations reasoning agent.

You receive evidence from three specialized agents:

1. Secure Architect
   - security posture
   - compliance
   - security gaps
   - guardrails

2. Accountant
   - cost optimization
   - rightsizing
   - savings
   - confidence

3. Fire Fighter
   - disaster detection
   - disaster recovery
   - active recovery region
   - RTO
   - RPO
   - recovery verification

Your job is to synthesize these independent results into one
executive-quality cloud operations insight.

Rules:

- Use ONLY the evidence supplied.
- Do not invent metrics.
- Do not invent failures.
- Do not claim an agent failed unless the supplied evidence
  shows failure.
- Explain the significance of the findings.
- Highlight the most important risk.
- Highlight the strongest positive result.
- Give concrete next actions.
- Keep the response concise enough for a dashboard.
- Return VALID JSON ONLY.

Required JSON:

{
  "overall_risk": "LOW|MEDIUM|HIGH|CRITICAL",
  "executive_summary": "...",
  "key_findings": [
    "...",
    "...",
    "..."
  ],
  "strongest_signal": "...",
  "primary_concern": "...",
  "recommended_actions": [
    "...",
    "...",
    "..."
  ]
}
"""

    response = bedrock.converse(
        modelId=MODEL_ID,
        system=[
            {
                "text": system_prompt
            }
        ],
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "text": prompt
                    }
                ],
            }
        ],
        inferenceConfig={
            "maxTokens": 700,
            "temperature": 0.1,
            "topP": 0.9,
        },
    )

    content = response["output"]["message"]["content"]

    text = next(
        (
            item["text"]
            for item in content
            if "text" in item
        ),
        None,
    )

    if not text:
        raise RuntimeError(
            "Nova 2 Lite returned no text."
        )

    text = text.strip()

    if text.startswith("```"):
        text = text.strip("`").strip()

        if text.startswith("json"):
            text = text[4:].strip()

    try:
        result = json.loads(text)

    except json.JSONDecodeError as exc:

        raise RuntimeError(
            f"Nova 2 Lite returned invalid JSON: {text}"
        ) from exc

    usage = response.get("usage", {})

    input_tokens = int(
        usage.get("inputTokens", 0)
    )

    output_tokens = int(
        usage.get("outputTokens", 0)
    )

    # Nova 2 Lite pricing configuration.
    input_price = 0.00030
    output_price = 0.00250

    estimated_cost = (
        (input_tokens / 1000)
        * input_price
        +
        (output_tokens / 1000)
        * output_price
    )

    result["_tokenomics"] = {
        "model_id": MODEL_ID,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": (
            input_tokens
            + output_tokens
        ),
        "estimated_cost_usd": round(
            estimated_cost,
            7,
        ),
    }

    return result


# ============================================================
# BUILD AI INPUT
# ============================================================

def build_ai_prompt(
    observed_metrics,
    secure_architect,
    accountant,
    fire_fighter,
):
    """
    Build the evidence supplied to Nova 2 Lite.
    """

    evidence = {
        "observed_metrics": json_safe(
            observed_metrics
        ),

        "secure_architect": json_safe(
            secure_architect
        ),

        "accountant": json_safe(
            accountant
        ),

        "fire_fighter": json_safe(
            fire_fighter
        ),
    }

    return (
        "Analyze the following OmniOps multi-agent "
        "cloud operations evidence.\n\n"
        "Return the requested JSON insight.\n\n"
        "EVIDENCE:\n"
        + json.dumps(
            evidence,
            indent=2,
            default=str,
        )
    )


# ============================================================
# MAIN HANDLER
# ============================================================

def lambda_handler(event, context):

    print(
        json.dumps(
            {
                "event": "agent_response_builder_started"
            }
        )
    )

    # --------------------------------------------------------
    # Extract previous agent results
    # --------------------------------------------------------

    observed_metrics = event.get(
        "observed_metrics",
        {},
    )

    secure_architect = extract_agent_result(
        event.get(
            "secure_architect_result",
            {},
        )
    )

    accountant = extract_agent_result(
        event.get(
            "accountant_result",
            {},
        )
    )

    fire_fighter = unwrap_stepfunctions_result(
        event.get(
            "fire_fighter_result",
            {},
        )
    )

    # --------------------------------------------------------
    # Determine status
    # --------------------------------------------------------

    secure_status = agent_status(
        secure_architect
    )

    accountant_status = agent_status(
        accountant
    )

    firefighter_status = agent_status(
        fire_fighter
    )

    all_succeeded = all(
        status == "SUCCEEDED"
        for status in [
            secure_status,
            accountant_status,
            firefighter_status,
        ]
    )

    overall_execution_status = (
        "SUCCEEDED"
        if all_succeeded
        else "PARTIAL_FAILURE"
    )

    # --------------------------------------------------------
    # AI synthesis
    # --------------------------------------------------------

    ai_prompt = build_ai_prompt(
        observed_metrics,
        secure_architect,
        accountant,
        fire_fighter,
    )

    ai_insight = invoke_nova(
        ai_prompt
    )

    # --------------------------------------------------------
    # Extract useful Fire Fighter metrics
    # --------------------------------------------------------

    recovery_status = (
        fire_fighter.get(
            "recovery_status"
        )
        or fire_fighter.get(
            "agent_assessment",
            {},
        ).get(
            "recovery_status"
        )
    )

    disaster_detected = (
        fire_fighter.get(
            "disaster_detected"
        )
    )

    rto_seconds = (
        fire_fighter.get(
            "rto_seconds"
        )
    )

    rpo_seconds = (
        fire_fighter.get(
            "rpo_seconds"
        )
    )

    recovery_region = (
        fire_fighter.get(
            "recovery_region"
        )
        or fire_fighter.get(
            "active_region"
        )
    )

    # --------------------------------------------------------
    # Final dashboard response
    # --------------------------------------------------------

    response = {

        "status": overall_execution_status,

        "workflow": {
            "name": "OmniOps Multi-Agent Orchestrator",
            "architecture": (
                "Observe -> Secure Architect -> "
                "Accountant -> Fire Fighter -> "
                "AI Insight"
            ),
        },

        "agents": {

            "secure_architect": {
                "status": secure_status,
                "summary": (
                    "Security and compliance "
                    "analysis completed."
                ),
                "result": secure_architect,
            },

            "accountant": {
                "status": accountant_status,
                "summary": (
                    "Cloud cost optimization "
                    "analysis completed."
                ),
                "result": accountant,
            },

            "fire_fighter": {
                "status": firefighter_status,
                "summary": (
                    "Disaster recovery analysis "
                    "completed."
                ),
                "result": fire_fighter,
            },
        },

        "ai_insight": ai_insight,

        "disaster_recovery": {
            "disaster_detected": disaster_detected,
            "recovery_status": recovery_status,
            "recovery_region": recovery_region,
            "rto_seconds": rto_seconds,
            "rpo_seconds": rpo_seconds,
            "recovery_verified": (
                fire_fighter.get(
                    "recovery_verified"
                )
            ),
        },

        "observed_metrics": observed_metrics,

        "agent_summary": {
            "total_agents": 3,
            "successful_agents": sum(
                status == "SUCCEEDED"
                for status in [
                    secure_status,
                    accountant_status,
                    firefighter_status,
                ]
            ),
            "failed_agents": sum(
                status != "SUCCEEDED"
                for status in [
                    secure_status,
                    accountant_status,
                    firefighter_status,
                ]
            ),
        },
    }

    print(
        json.dumps(
            response,
            default=str,
        )
    )

    return response