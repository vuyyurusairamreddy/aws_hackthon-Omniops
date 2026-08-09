"""
Shared helper for invoking Amazon Bedrock from OmniOps agents.

Uses Amazon Nova 2 Lite through the Bedrock Converse API.

The helper:
- Calls Nova 2 Lite using the supported Converse API.
- Requests JSON-only responses.
- Parses defensive JSON responses.
- Tracks input/output tokens.
- Estimates invocation cost.
- Converts floats to Decimal for DynamoDB safety.
"""

import json
import os
from decimal import Decimal

import boto3

# ============================================================

# BEDROCK CONFIGURATION

# ============================================================

MODEL_ID = os.environ.get(
"BEDROCK_MODEL_ID",
"us.amazon.nova-2-lite-v1:0",
)

REGION = os.environ.get(
"AWS_REGION",
"us-east-1",
)

_bedrock = boto3.client(
"bedrock-runtime",
region_name=REGION,
)

# ============================================================

# TOKENOMICS

# ============================================================

#

# Application-side estimate only.

# Verify current AWS pricing before presenting exact

# dollar amounts in the final hackathon demo.

#

# Keys include the exact inference-profile ID used

# by this application.

#

PRICE_PER_1K = {
    "us.amazon.nova-2-lite-v1:0": {
        "input": 0.00006,
        "output": 0.00024,
    },
    # Optional fallback/base model identifiers.
    "amazon.nova-2-lite-v1:0": {
        "input": 0.00006,
        "output": 0.00024,
    },
    "amazon.nova-2-micro-v1:0": {
        "input": 0.00005,
        "output": 0.00020,
    },
    "amazon.nova-lite-v1:0": {
        "input": 0.00006,
        "output": 0.00024,
    },
    "amazon.nova-micro-v1:0": {
        "input": 0.000035,
        "output": 0.00014,
    },
    # Retained only for historical/tokenomics compatibility.
    "anthropic.claude-haiku-4-5-20251001-v1:0": {
        "input": 0.0008,
        "output": 0.004,
    },
    "anthropic.claude-3-5-sonnet-20241022-v2:0": {
        "input": 0.006,
        "output": 0.03,
    },
}

# ============================================================

# JSON PARSING

# ============================================================

def _extract_json(text: str) -> dict:
    """
    Parse JSON returned by Nova.

    Handles:
        1. Normal JSON
        2. ```json ... ``` fenced JSON
        3. JSON surrounded by explanatory text
    """

    if not text:
        raise ValueError("Bedrock returned an empty response.")

    cleaned = text.strip()

    # --------------------------------------------------------
    # Remove markdown fences
    # --------------------------------------------------------

    if cleaned.startswith("```"):
        lines = cleaned.splitlines()

        if lines:
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        cleaned = "\n".join(lines).strip()

        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()

    # --------------------------------------------------------
    # First attempt: direct JSON
    # --------------------------------------------------------
    try:
        parsed = json.loads(cleaned)

        if not isinstance(parsed, dict):
            raise ValueError("Bedrock response JSON must be an object.")

        return parsed

    except json.JSONDecodeError:
        pass

    # --------------------------------------------------------
    # Second attempt: extract first {...} object
    # --------------------------------------------------------
    start = cleaned.find("{")
    end = cleaned.rfind("}")

    if start >= 0 and end > start:
        candidate = cleaned[start:end + 1]
        parsed = json.loads(candidate)

        if not isinstance(parsed, dict):
            raise ValueError("Extracted Bedrock JSON is not an object.")

        return parsed

    raise ValueError("Bedrock response was not valid JSON.")

# ============================================================

# NOVA RESPONSE TEXT EXTRACTION

# ============================================================

def _extract_nova_text(response: dict) -> str:
    """
    Extract assistant text from the Bedrock Converse response.
    """

    output = response.get("output", {})
    message = output.get("message", {})
    content = message.get("content", [])

    texts = []
    for item in content:
        if isinstance(item, dict):
            text = item.get("text")
            if text:
                texts.append(str(text))

    return "\n".join(texts).strip()

# ============================================================

# TOKENOMICS

# ============================================================

def _build_tokenomics(
    response: dict,
) -> dict:
    """
    Build token/cost information from the Nova Converse response.
    """

    usage = response.get("usage", {})

    # Nova Converse uses camelCase fields.
    input_tokens = int(usage.get("inputTokens", 0) or 0)
    output_tokens = int(usage.get("outputTokens", 0) or 0)

    total_tokens = int(usage.get("totalTokens", input_tokens + output_tokens) or 0)

    prices = PRICE_PER_1K.get(
        MODEL_ID,
        {
            "input": 0.0,
            "output": 0.0,
        },
    )

    estimated_cost = (
        (input_tokens / 1000) * prices["input"]
    ) + ((output_tokens / 1000) * prices["output"])

    return {
        "model_id": MODEL_ID,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "estimated_cost_usd": round(estimated_cost, 8),
    }

# ============================================================

# BEDROCK AGENT INVOCATION

# ============================================================

def invoke_agent(
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 512,
) -> dict:
    """
    Invoke Amazon Nova 2 Lite through the Bedrock Converse API.

    Nova receives:
        - system instructions
        - user compliance/security context

    Nova is responsible for reasoning and recommendation.

    The calling handler remains responsible for the
    deterministic remediation guardrail.
    """

    # --------------------------------------------------------
    # Force JSON-only behavior in the prompt.
    # --------------------------------------------------------

    system_instruction = (
        system_prompt
        + "\n\n"
        + "IMPORTANT: Respond with ONLY valid JSON."
        + " Do not use markdown."
        + " Do not wrap the JSON in ``` fences."
        + " Do not include explanatory prose outside JSON."
    )

    # --------------------------------------------------------
    # Converse API
    # --------------------------------------------------------

    response = _bedrock.converse(
        modelId=MODEL_ID,
        system=[
            {
                "text": system_instruction,
            }
        ],
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "text": user_prompt,
                    }
                ],
            }
        ],
        inferenceConfig={
            "maxTokens": max_tokens,
            "temperature": 0.1,
            "topP": 0.9,
        },
    )

    # --------------------------------------------------------
    # Extract Nova response
    # --------------------------------------------------------

    text = _extract_nova_text(response)

    # --------------------------------------------------------
    # Parse JSON
    # --------------------------------------------------------

    result = _extract_json(text)

    # --------------------------------------------------------
    # Attach tokenomics
    # --------------------------------------------------------

    result["_tokenomics"] = _build_tokenomics(response)

    return result
# ============================================================

# DYNAMODB SAFETY

# ============================================================

def to_dynamo_safe(obj):
    """
    Recursively convert Python floats to Decimal.

    boto3 DynamoDB resource APIs do not accept native Python
    floats.

    Example:

        50.5

    becomes:

        Decimal("50.5")
    """

    if isinstance(obj, float):
        return Decimal(str(obj))

    if isinstance(obj, dict):
        return {key: to_dynamo_safe(value) for key, value in obj.items()}

    if isinstance(obj, list):
        return [to_dynamo_safe(value) for value in obj]

    if isinstance(obj, tuple):
        return [to_dynamo_safe(value) for value in obj]

    return obj