"""
OmniOps Dashboard Analyze API

POST /analyze
    Starts the existing OmniOps orchestrator.

GET /analyze/status?executionArn=...
    Polls the Step Functions execution.

The API does NOT invoke individual agents directly.

Workflow:

    Observe
        ->
    Secure Architect
        ->
    Accountant
        ->
    Fire Fighter
        ->
    Build Agent Response
        ->
    Dashboard

The API normalizes the Step Functions output into a
dashboard-friendly structure.
"""

import json
import os
from typing import Any, Dict

import boto3


# ============================================================
# CONFIGURATION
# ============================================================

STATE_MACHINE_ARN = os.environ["STATE_MACHINE_ARN"]

EXECUTION_ARN_PREFIX = (
    STATE_MACHINE_ARN.replace(
        ":stateMachine:",
        ":execution:",
    )
    + ":"
)


CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
}


sfn = boto3.client("stepfunctions")


ORCHESTRATION_STEPS = [
    "Step0_ObserveMetrics",
    "Step1_SecureArchitect",
    "Step2_Accountant",
    "Step3_FireFighter",
    "Step4_BuildAgentResponse",
]


# ============================================================
# HTTP RESPONSE
# ============================================================

def _resp(code: int, body: Dict[str, Any]):
    return {
        "statusCode": code,
        "headers": {
            **CORS,
            "Content-Type": "application/json",
        },
        "body": json.dumps(
            body,
            default=str,
            ensure_ascii=False,
        ),
    }


# ============================================================
# MAIN HANDLER
# ============================================================

def handler(event, context):

    method = (
        event.get("httpMethod")
        or event.get("requestContext", {})
        .get("http", {})
        .get("method")
        or ""
    ).upper()

    try:

        if method == "OPTIONS":
            return _resp(
                200,
                {"status": "OK"},
            )

        if method == "POST":
            return _start()

        if method == "GET":
            return _status(event)

        return _resp(
            405,
            {
                "error": "method not allowed",
                "method": method,
            },
        )

    except Exception as exc:

        print(
            json.dumps(
                {
                    "event": "dashboard_api_error",
                    "error": str(exc),
                },
                default=str,
            )
        )

        return _resp(
            500,
            {
                "error": str(exc),
            },
        )


# ============================================================
# START ORCHESTRATION
# ============================================================

def _start():

    execution_input = {
        "trigger": "dashboard_analyze",
        "source": "omniops_dashboard",
        "simulate_disaster": True,
    }

    response = sfn.start_execution(
        stateMachineArn=STATE_MACHINE_ARN,
        input=json.dumps(execution_input),
    )

    execution_arn = response["executionArn"]

    print(
        json.dumps(
            {
                "event": "orchestration_started",
                "executionArn": execution_arn,
            }
        )
    )

    return _resp(
        200,
        {
            "status": "STARTED",
            "executionArn": execution_arn,
            "message": (
                "OmniOps multi-agent analysis started"
            ),
        },
    )


# ============================================================
# STATUS
# ============================================================

def _status(event):

    params = (
        event.get("queryStringParameters")
        or {}
    )

    execution_arn = params.get(
        "executionArn"
    )

    if not execution_arn:
        return _resp(
            400,
            {
                "error": (
                    "executionArn is required"
                ),
            },
        )

    if not execution_arn.startswith(
        EXECUTION_ARN_PREFIX
    ):
        return _resp(
            403,
            {
                "error": (
                    "executionArn does not belong "
                    "to the OmniOps orchestrator"
                ),
            },
        )

    desc = sfn.describe_execution(
        executionArn=execution_arn
    )

    status = desc["status"]

    # --------------------------------------------------------
    # RUNNING
    # --------------------------------------------------------

    if status == "RUNNING":

        return _resp(
            200,
            {
                "status": "RUNNING",
                "executionArn": execution_arn,
                "currentStep": _current_step(
                    execution_arn
                ),
                "message": (
                    "OmniOps agents are analyzing "
                    "the workload"
                ),
            },
        )

    # --------------------------------------------------------
    # SUCCEEDED
    # --------------------------------------------------------

    if status == "SUCCEEDED":

        raw_output = (
            desc.get("output")
            or "{}"
        )

        try:

            execution_output = json.loads(
                raw_output
            )

        except json.JSONDecodeError:

            print(
                "Invalid Step Functions output:",
                raw_output,
            )

            return _resp(
                500,
                {
                    "status": "FAILED",
                    "error": (
                        "Step Functions returned "
                        "invalid JSON output"
                    ),
                },
            )

        normalized = (
            _normalize_execution_output(
                execution_output,
                execution_arn,
            )
        )

        return _resp(
            200,
            normalized,
        )

    # --------------------------------------------------------
    # FAILED / TIMED_OUT / ABORTED
    # --------------------------------------------------------

    return _resp(
        200,
        {
            "status": status,
            "executionArn": execution_arn,
            "error": (
                desc.get("error")
                or status
            ),
            "cause": desc.get("cause"),
        },
    )


# ============================================================
# NORMALIZE EXECUTION
# ============================================================

def _normalize_execution_output(
    execution_output: Dict[str, Any],
    execution_arn: str,
):

    if not isinstance(
        execution_output,
        dict,
    ):
        return {
            "status": "FAILED",
            "executionArn": execution_arn,
            "error": (
                "Execution output was not "
                "a JSON object"
            ),
        }

    # --------------------------------------------------------
    # Find final response
    # --------------------------------------------------------

    agent_response = execution_output.get(
        "agent_response"
    )

    agent_response = _unwrap_lambda_result(
        agent_response
    )

    if not isinstance(
        agent_response,
        dict,
    ):
        agent_response = {}

    # --------------------------------------------------------
    # Agents
    # --------------------------------------------------------

    agents = agent_response.get(
        "agents"
    )

    if not isinstance(
        agents,
        dict,
    ):
        agents = {}

    secure_architect = _normalize_agent(
        agents.get(
            "secure_architect"
        )
    )

    accountant = _normalize_agent(
        agents.get(
            "accountant"
        )
    )

    fire_fighter = _normalize_agent(
        agents.get(
            "fire_fighter"
        )
    )

    normalized_agents = {
        "secure_architect": secure_architect,
        "accountant": accountant,
        "fire_fighter": fire_fighter,
    }

    # --------------------------------------------------------
    # AI INSIGHT
    # --------------------------------------------------------

    ai_insight = agent_response.get(
        "ai_insight"
    )

    if not isinstance(
        ai_insight,
        dict,
    ):
        ai_insight = {}

    # --------------------------------------------------------
    # SUMMARY
    # --------------------------------------------------------

    agent_summary = agent_response.get(
        "agent_summary"
    )

    if not isinstance(
        agent_summary,
        dict,
    ):
        agent_summary = (
            _build_agent_summary(
                normalized_agents
            )
        )

    # --------------------------------------------------------
    # KEY FINDINGS
    # --------------------------------------------------------

    key_findings = agent_response.get(
        "key_findings"
    )

    if not isinstance(
        key_findings,
        list,
    ):
        key_findings = ai_insight.get(
            "key_findings",
            [],
        )

    if not isinstance(
        key_findings,
        list,
    ):
        key_findings = []

    # --------------------------------------------------------
    # RECOMMENDED ACTIONS
    # --------------------------------------------------------

    recommended_actions = (
        agent_response.get(
            "recommended_actions"
        )
    )

    if not isinstance(
        recommended_actions,
        list,
    ):
        recommended_actions = (
            ai_insight.get(
                "recommended_actions",
                [],
            )
        )

    if not isinstance(
        recommended_actions,
        list,
    ):
        recommended_actions = []

    # --------------------------------------------------------
    # KPIs
    # --------------------------------------------------------

    kpis = _build_kpis(
        normalized_agents
    )

    # --------------------------------------------------------
    # DR
    # --------------------------------------------------------

    disaster_recovery = (
        _build_disaster_recovery(
            fire_fighter
        )
    )

    # --------------------------------------------------------
    # FINAL DASHBOARD RESPONSE
    # --------------------------------------------------------

    result = {
        "status": "SUCCEEDED",
        "executionArn": execution_arn,

        "agents": normalized_agents,

        "agent_summary": agent_summary,

        "ai_insight": ai_insight,

        "key_findings": key_findings,

        "recommended_actions": (
            recommended_actions
        ),

        "kpis": kpis,

        "disaster_recovery": (
            disaster_recovery
        ),
    }

    # --------------------------------------------------------
    # Top-level AI fields
    # --------------------------------------------------------

    for field in [
        "overall_risk",
        "risk_level",
        "executive_summary",
        "timestamp",
    ]:

        if field in agent_response:
            result[field] = agent_response[
                field
            ]

    print(
        json.dumps(
            {
                "event": (
                    "dashboard_analysis_completed"
                ),
                "executionArn": execution_arn,
                "agents": {
                    name: data["status"]
                    for name, data
                    in normalized_agents.items()
                },
                "ai_insight_present": bool(
                    ai_insight
                ),
                "kpis": kpis,
                "disaster_recovery": (
                    disaster_recovery
                ),
            },
            default=str,
            ensure_ascii=False,
        )
    )

    return result


# ============================================================
# LAMBDA / STEP FUNCTIONS UNWRAPPER
# ============================================================

def _unwrap_lambda_result(value: Any):

    if value is None:
        return None

    # Already a dictionary.
    if isinstance(
        value,
        dict,
    ):

        # LambdaInvoke Payload.
        if "Payload" in value:

            payload = value.get(
                "Payload"
            )

            return _unwrap_lambda_result(
                payload
            )

        # API Gateway Lambda response.
        if (
            "statusCode" in value
            and "body" in value
        ):

            body = value.get(
                "body"
            )

            parsed = _safe_json(
                body
            )

            if parsed is not None:
                return parsed

        return value

    # JSON string.
    if isinstance(
        value,
        str,
    ):

        parsed = _safe_json(
            value
        )

        if parsed is not None:
            return _unwrap_lambda_result(
                parsed
            )

    return value


# ============================================================
# AGENT NORMALIZATION
# ============================================================

def _normalize_agent(
    agent: Any,
):

    if not isinstance(
        agent,
        dict,
    ):
        return {
            "status": "UNKNOWN",
            "result": {},
        }

    status = agent.get(
        "status",
        "SUCCEEDED",
    )

    result = agent.get(
        "result"
    )

    result = _unwrap_lambda_result(
        result
    )

    if not isinstance(
        result,
        dict,
    ):

        result = {
            key: value
            for key, value
            in agent.items()
            if key != "status"
        }

    if status in (
        None,
        "",
        "UNKNOWN",
    ):
        status = "SUCCEEDED"

    return {
        "status": status,
        "result": result,
    }


# ============================================================
# SUMMARY
# ============================================================

def _build_agent_summary(
    agents: Dict[str, Any],
):

    total = len(
        agents
    )

    successful = sum(
        1
        for agent in agents.values()
        if agent.get("status")
        == "SUCCEEDED"
    )

    failed = total - successful

    return {
        "total_agents": total,
        "successful_agents": successful,
        "failed_agents": failed,
        "completion_percent": (
            round(
                successful / total * 100,
                1,
            )
            if total
            else 0
        ),
    }


# ============================================================
# KPI BUILDER
# ============================================================

def _build_kpis(
    agents: Dict[str, Any],
):

    kpis = {}

    # ========================================================
    # SECURE ARCHITECT
    # ========================================================

    secure = (
        agents.get(
            "secure_architect",
            {},
        ).get(
            "result",
            {},
        )
    )

    if isinstance(
        secure,
        dict,
    ):

        mappings = {
            "config_compliance_percent":
                "compliance_percent",

            "config_evaluated_resources":
                "evaluated_resources",

            "config_compliant_resources":
                "compliant_resources",

            "config_non_compliant_resources":
                "non_compliant_resources",
        }

        for source, target in mappings.items():

            if source in secure:

                kpis[target] = secure[
                    source
                ]

    # ========================================================
    # ACCOUNTANT
    # ========================================================

    accountant = (
        agents.get(
            "accountant",
            {},
        ).get(
            "result",
            {},
        )
    )

    if isinstance(
        accountant,
        dict,
    ):

        mappings = {
            "cpu_avg":
                "cpu_avg",

            "mem_avg":
                "memory_avg",

            "estimated_monthly_savings_usd":
                "monthly_savings_usd",

            "estimated_savings_usd_per_day":
                "daily_savings_usd",

            "confidence":
                "rightsizing_confidence",

            "instance_type_before":
                "instance_type_before",

            "instance_type_after":
                "instance_type_after",

            "is_underutilized":
                "is_underutilized",
        }

        for source, target in mappings.items():

            if source in accountant:

                kpis[target] = accountant[
                    source
                ]

    # ========================================================
    # FIRE FIGHTER
    # ========================================================

    fire = (
        agents.get(
            "fire_fighter",
            {},
        ).get(
            "result",
            {},
        )
    )

    fire = _extract_fire_fighter_result(
        fire
    )

    if isinstance(
        fire,
        dict,
    ):

        mappings = {
            "disaster_detected":
                "disaster_detected",

            "recovery_status":
                "recovery_status",

            "active_region":
                "active_region",

            "recovery_region":
                "recovery_region",

            "rto_seconds":
                "rto_seconds",

            "rpo_seconds":
                "rpo_seconds",

            "recovery_seconds":
                "recovery_seconds",

            "recovery_verified":
                "recovery_verified",

            "recovery_action":
                "recovery_action",
        }

        for source, target in mappings.items():

            if source in fire:

                kpis[target] = fire[
                    source
                ]

    # ========================================================
    # AGENT COUNTS
    # ========================================================

    summary = _build_agent_summary(
        agents
    )

    kpis["agents_total"] = summary[
        "total_agents"
    ]

    kpis["agents_succeeded"] = summary[
        "successful_agents"
    ]

    kpis["agents_failed"] = summary[
        "failed_agents"
    ]

    kpis["agents_completion_percent"] = (
        summary[
            "completion_percent"
        ]
    )

    return kpis


# ============================================================
# FIRE FIGHTER EXTRACTION
# ============================================================

def _extract_fire_fighter_result(
    fire: Any,
):

    if not isinstance(
        fire,
        dict,
    ):
        return {}

    # --------------------------------------------------------
    # CASE 1
    #
    # Already contains the actual DR fields.
    # --------------------------------------------------------

    if (
        "rto_seconds" in fire
        or "recovery_status" in fire
        or "active_region" in fire
    ):
        return fire

    # --------------------------------------------------------
    # CASE 2
    #
    # Actual structure from your current execution:
    #
    # fire
    #   -> dr_result
    #       -> Payload
    #           -> body
    #               -> JSON
    # --------------------------------------------------------

    dr_result = fire.get(
        "dr_result"
    )

    if dr_result is not None:

        unwrapped = _unwrap_lambda_result(
            dr_result
        )

        if isinstance(
            unwrapped,
            dict,
        ):

            return _find_dr_fields(
                unwrapped
            )

    # --------------------------------------------------------
    # CASE 3
    #
    # Search recursively for the DR object.
    # --------------------------------------------------------

    found = _find_dr_fields(
        fire
    )

    if found:
        return found

    return {}


# ============================================================
# RECURSIVE DR SEARCH
# ============================================================

def _find_dr_fields(
    value: Any,
):

    if isinstance(
        value,
        dict,
    ):

        # Strong signal that this is the Fire Fighter
        # result.
        if (
            "rto_seconds" in value
            or "recovery_status" in value
            or "recovery_verified" in value
            or (
                "active_region" in value
                and "primary_region" in value
            )
        ):
            return value

        for child in value.values():

            found = _find_dr_fields(
                child
            )

            if found:
                return found

    elif isinstance(
        value,
        list,
    ):

        for child in value:

            found = _find_dr_fields(
                child
            )

            if found:
                return found

    elif isinstance(
        value,
        str,
    ):

        parsed = _safe_json(
            value
        )

        if parsed is not None:

            return _find_dr_fields(
                parsed
            )

    return {}


# ============================================================
# DISASTER RECOVERY OBJECT
# ============================================================

def _build_disaster_recovery(
    fire_fighter: Dict[str, Any],
):

    fire = (
        fire_fighter.get(
            "result",
            {},
        )
    )

    fire = _extract_fire_fighter_result(
        fire
    )

    return {
        "disaster_detected": fire.get(
            "disaster_detected"
        ),

        "recovery_status": fire.get(
            "recovery_status"
        ),

        "active_region": fire.get(
            "active_region"
        ),

        "recovery_region": fire.get(
            "recovery_region"
        ),

        "rto_seconds": fire.get(
            "rto_seconds"
        ),

        "rpo_seconds": fire.get(
            "rpo_seconds"
        ),

        "recovery_seconds": fire.get(
            "recovery_seconds"
        ),

        "recovery_verified": fire.get(
            "recovery_verified"
        ),

        "recovery_action": fire.get(
            "recovery_action"
        ),

        "primary_region": fire.get(
            "primary_region"
        ),

        "primary_health": fire.get(
            "primary_health"
        ),

        "dr_health": fire.get(
            "dr_health"
        ),
    }


# ============================================================
# SAFE JSON
# ============================================================

def _safe_json(
    value: Any,
):

    if not isinstance(
        value,
        str,
    ):
        return None

    try:

        return json.loads(
            value
        )

    except (
        json.JSONDecodeError,
        TypeError,
    ):

        return None


# ============================================================
# CURRENT STEP
# ============================================================

def _current_step(
    execution_arn: str,
):

    try:

        history = (
            sfn.get_execution_history(
                executionArn=execution_arn,
                maxResults=40,
                reverseOrder=True,
            )
        )

        for event in history.get(
            "events",
            [],
        ):

            event_type = event.get(
                "type"
            )

            if event_type in (
                "TaskStateEntered",
                "PassStateEntered",
                "ChoiceStateEntered",
            ):

                details = event.get(
                    "stateEnteredEventDetails",
                    {},
                )

                name = details.get(
                    "name"
                )

                if name in (
                    ORCHESTRATION_STEPS
                ):
                    return name

    except Exception as exc:

        print(
            json.dumps(
                {
                    "event": (
                        "current_step_lookup_failed"
                    ),
                    "error": str(exc),
                },
                default=str,
            )
        )

    return None