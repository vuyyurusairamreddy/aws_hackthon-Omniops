import json
import os
from decimal import Decimal

import boto3
from botocore.config import Config


MODEL_ID = os.environ.get(
    "BEDROCK_MODEL_ID",
    "us.amazon.nova-2-lite-v1:0",
)

REGION = os.environ.get("AWS_REGION", "us-east-1")


_bedrock = boto3.client(
    "bedrock-runtime",
    region_name=REGION,
    config=Config(
        read_timeout=300,
        connect_timeout=10,
        retries={"max_attempts": 3},
    ),
)


# Amazon Nova 2 Lite pricing should be kept configurable.
# Update these values against the AWS Bedrock pricing page
# before the final presentation if required.
PRICE_PER_1K = {
    "us.amazon.nova-2-lite-v1:0": {
        "input": 0.00030,
        "output": 0.00250,
    },
    "amazon.nova-2-lite-v1:0": {
        "input": 0.00030,
        "output": 0.00250,
    },
}


def invoke_agent(
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 512,
) -> dict:
    """
    Invoke Amazon Nova 2 Lite and expect JSON output.

    Returns:
        Parsed model response plus _tokenomics metadata.
    """

    response = _bedrock.converse(
        modelId=MODEL_ID,
        system=[
            {
                "text": (
                    system_prompt
                    + "\n\n"
                    "Respond with valid JSON only. "
                    "Do not use markdown fences. "
                    "Do not include explanatory prose outside JSON."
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
            "Nova 2 Lite returned no text content."
        )

    text = text.strip()

    # Defensive cleanup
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

    prices = PRICE_PER_1K.get(
        MODEL_ID,
        {
            "input": 0.0,
            "output": 0.0,
        },
    )

    estimated_cost = (
        (input_tokens / 1000)
        * prices["input"]
        +
        (output_tokens / 1000)
        * prices["output"]
    )

    result["_tokenomics"] = {
        "model_id": MODEL_ID,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": (
            input_tokens + output_tokens
        ),
        "estimated_cost_usd": round(
            estimated_cost,
            7,
        ),
    }

    return result


def to_dynamo_safe(obj):
    """
    Convert Python floats recursively to Decimal
    for DynamoDB compatibility.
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

    return obj