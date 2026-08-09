"""
Shared Bedrock helper for the OmniOps Account Agent.

Uses Amazon Nova 2 Lite through the Bedrock Converse API.

Features:

* Nova 2 Lite inference profile
* JSON-only agent responses
* Defensive JSON parsing
* Token usage tracking
* Estimated token cost
* DynamoDB Decimal conversion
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

# NOVA 2 LITE PRICING

# ============================================================

#

# Application-side estimate for tokenomics.

# Verify current AWS pricing before presenting exact

# costs in the final demo.

#

PRICE_PER_1K = {
    "us.amazon.nova-2-lite-v1:0": {
        "input": 0.00006,
        "output": 0.00024,
    },
    # Included in case the environment uses the base model ID.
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
    # Retained for compatibility/history.
    "anthropic.claude-haiku-4-5-20251001-v1:0": {
        "input": 0.001,
        "output": 0.005,
    },
    "anthropic.claude-3-5-sonnet-20241022-v2:0": {
        "input": 0.006,
        "output": 0.03,
    },
}

# ============================================================

# JSON PARSER

# ============================================================

def _extract_json(text: str) -> dict:
    """
    Parse JSON returned by Nova.

    Handles:
        - normal JSON
        - ```json fenced JSON
        - JSON surrounded by explanatory text
    """

    if not text:
        raise ValueError("Bedrock returned an empty response.")

    cleaned = text.strip()

    # --------------------------------------------------------
    # Remove markdown code fences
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
    # Direct JSON parsing
    # --------------------------------------------------------
    try:
        result = json.loads(cleaned)

        if not isinstance(result, dict):
            raise ValueError("Bedrock response must be a JSON object.")

        return result

    except json.JSONDecodeError:
        pass

    # --------------------------------------------------------
    # Extract JSON object from surrounding text
    # --------------------------------------------------------
    start = cleaned.find("{")
    end = cleaned.rfind("}")

    if start >= 0 and end > start:
        candidate = cleaned[start:end + 1]
        result = json.loads(candidate)

        if not isinstance(result, dict):
            raise ValueError("Extracted Bedrock response is not a JSON object.")

        return result

    raise ValueError("Bedrock response was not valid JSON.")

# ============================================================

# NOVA RESPONSE EXTRACTION

# ============================================================

def _extract_response_text(response: dict) -> str:
    """
    Extract text from Bedrock Converse response.
    """

    output = response.get("output", {})
    message = output.get("message", {})
    content = message.get("content", [])

    texts = []
    for item in content:
        if not isinstance(item, dict):
            continue

        text = item.get("text")
        if text:
            texts.append(str(text))

    return "\n".join(texts).strip()

# ============================================================

# TOKENOMICS

# ============================================================

def _build_tokenomics(response: dict) -> dict:
    """
    Extract Nova Converse token usage and calculate
    an application-side estimated cost.
    """

    usage = response.get("usage", {})

    input_tokens = int(usage.get("inputTokens", 0) or 0)
    output_tokens = int(usage.get("outputTokens", 0) or 0)

    total_tokens = int(usage.get("totalTokens", input_tokens + output_tokens) or 0)

    prices = PRICE_PER_1K.get(
        MODEL_ID,
        {"input": 0.0, "output": 0.0},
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
    Invoke Amazon Nova 2 Lite using Bedrock Converse.

    The model is used for reasoning/recommendation.

    The Account Agent's deterministic code should remain
    responsible for deciding whether an AWS action is
    actually permitted.
    """

    system_instruction = (
        system_prompt
        + "\n\n"
        + "IMPORTANT: Respond with ONLY valid JSON."
        + " Do not use markdown."
        + " Do not wrap the JSON in code fences."
        + " Do not include explanatory prose outside JSON."
    )

    # --------------------------------------------------------
    # Amazon Nova Converse API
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
    # Extract generated text
    # --------------------------------------------------------
    text = _extract_response_text(response)

    # --------------------------------------------------------
    # Parse model JSON
    # --------------------------------------------------------
    result = _extract_json(text)

    # --------------------------------------------------------
    # Attach tokenomics
    # --------------------------------------------------------
    result["_tokenomics"] = _build_tokenomics(response)

    return result

# ============================================================

# DYNAMODB DECIMAL SAFETY

# ============================================================

def to_dynamo_safe(obj):
    """
    Recursively convert Python floats to Decimal so that
    boto3 DynamoDB resource.put_item() accepts the object.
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
