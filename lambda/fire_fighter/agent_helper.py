"""
Shared Amazon Bedrock helper for OmniOps Fire Fighter.

Uses Amazon Nova 2 Lite through the Bedrock inference profile:

    us.amazon.nova-2-lite-v1:0

The helper:
- invokes Nova 2 Lite using the Bedrock Converse API
- expects JSON-only model output
- records input/output token usage
- estimates inference cost
- converts Python floats to Decimal for DynamoDB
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

# USD per 1,000 tokens.
#
# Keep this table configurable because AWS pricing can change.

PRICE_PER_1K = {
    "us.amazon.nova-2-lite-v1:0": {
        "input": 0.00006,
        "output": 0.00024,
    },
    "amazon.nova-2-lite-v1:0": {
        "input": 0.00006,
        "output": 0.00024,
    },
    "amazon.nova-lite-v1:0": {
        "input": 0.00006,
        "output": 0.00024,
    },
    "amazon.nova-micro-v1:0": {
        "input": 0.000035,
        "output": 0.00014,
    },
}


# ============================================================
# BEDROCK INVOCATION
# ============================================================

def invoke_agent(
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 512,
) -> dict:
    """
    Invoke Amazon Nova 2 Lite using the Bedrock Converse API.

    The model is instructed to return JSON only.

    Args:
        system_prompt: Instructions for the model.
        user_prompt: User/task input for the model.
        max_tokens: Maximum number of output tokens.

    Returns:
        Parsed model response with an additional "_tokenomics" object.

    Raises:
        RuntimeError: If Bedrock returns an empty response.
        ValueError: If the model does not return valid JSON.
        Exception: If the Bedrock API call fails.
    """

    response = _bedrock.converse(
        modelId=MODEL_ID,
        system=[
            {
                "text": (
                    system_prompt
                    + "\n\n"
                    + "Respond with JSON only. "
                    + "Do not use markdown fences. "
                    + "Do not include explanatory prose outside "
                    + "the JSON object."
                )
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
            "temperature": 0.0,
        },
    )

    # ========================================================
    # EXTRACT NOVA RESPONSE
    # ========================================================

    output = response.get("output", {})
    message = output.get("message", {})
    content = message.get("content", [])

    if not content:
        raise RuntimeError(
            "Bedrock returned an empty response."
        )

    text_parts = []

    for content_block in content:
        if "text" in content_block:
            text_parts.append(
                content_block["text"]
            )

    text = "".join(text_parts).strip()

    if not text:
        raise RuntimeError(
            "Bedrock returned no text content."
        )

    # ========================================================
    # CLEAN JSON RESPONSE
    # ========================================================

    # Normally Nova should return plain JSON because of the
    # system instruction. This also safely handles accidental
    # markdown code fences.

    if text.startswith("```"):
        lines = text.splitlines()

        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]

        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]

        text = "\n".join(lines).strip()

        if text.lower().startswith("json"):
            text = text[4:].strip()

    try:
        result = json.loads(text)

    except json.JSONDecodeError as exc:
        raise ValueError(
            "Nova 2 Lite did not return valid JSON. "
            f"Raw response: {text}"
        ) from exc

    if not isinstance(result, dict):
        raise ValueError(
            "Nova 2 Lite response must be a JSON object."
        )

    # ========================================================
    # TOKEN USAGE
    # ========================================================

    usage = response.get(
        "usage",
        {},
    )

    input_tokens = int(
        usage.get(
            "inputTokens",
            0,
        )
        or 0
    )

    output_tokens = int(
        usage.get(
            "outputTokens",
            0,
        )
        or 0
    )

    total_tokens = int(
        usage.get(
            "totalTokens",
            input_tokens + output_tokens,
        )
        or 0
    )

    # ========================================================
    # COST ESTIMATION
    # ========================================================

    prices = PRICE_PER_1K.get(
        MODEL_ID,
        {
            "input": 0.0,
            "output": 0.0,
        },
    )

    input_cost = (
        input_tokens / 1000
    ) * prices["input"]

    output_cost = (
        output_tokens / 1000
    ) * prices["output"]

    estimated_cost = (
        input_cost
        + output_cost
    )

    # ========================================================
    # TOKENOMICS
    # ========================================================

    result["_tokenomics"] = {
        "model_id": MODEL_ID,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "estimated_cost_usd": round(
            estimated_cost,
            8,
        ),
    }

    return result


# ============================================================
# DYNAMODB DECIMAL SAFETY
# ============================================================

def to_dynamo_safe(obj):
    """
    Recursively convert Python floats to Decimal.

    boto3 DynamoDB resource APIs do not accept native Python
    floats.

    Args:
        obj: Python object to convert.

    Returns:
        Object with all float values converted to Decimal.
    """

    if isinstance(obj, float):
        return Decimal(str(obj))

    if isinstance(obj, dict):
        return {
            key: to_dynamo_safe(value)
            for key, value in obj.items()
        }

    if isinstance(obj, list):
        return [
            to_dynamo_safe(value)
            for value in obj
        ]

    if isinstance(obj, tuple):
        return tuple(
            to_dynamo_safe(value)
            for value in obj
        )

    return obj