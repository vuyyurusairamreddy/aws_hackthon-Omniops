"""Read-only operations copilot backed by real OmniOps reports and Bedrock.

Uses the Bedrock Converse API so the same code works across model
providers; the model in use is Amazon Nova 2 Lite via BEDROCK_MODEL_ID.
"""
import json
import os
import boto3
from decimal import Decimal

TABLE_NAME = os.environ.get("REPORTS_TABLE", "OmniOpsReports")
MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "us.amazon.nova-2-lite-v1:0")
SYSTEM_PROMPT = (
    "You are the read-only OmniOps Operations Copilot. Answer only from the supplied live "
    "report context. Never invent metrics, actions, savings, compliance results, or RTO. "
    "Clearly label projected/illustrative values. Do not recommend destructive actions. "
    "If the data is unavailable, say so. Respond in 1-3 short plain-text sentences. "
    "Do not use markdown formatting of any kind: no asterisks, no bold, no bullet points, "
    "no headers, no tables. Write numbers plainly, e.g. 0.775 seconds, not **0.775 seconds**. "
    "Round timestamps to a relative or short human form (e.g. 'the most recent run') rather "
    "than printing raw ISO timestamps."
)

table = boto3.resource("dynamodb").Table(TABLE_NAME)
bedrock = boto3.client("bedrock-runtime", region_name=os.environ.get("AWS_REGION", "us-east-1"))


def _json_default(value):
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError


def handler(event, context):
    try:
        body = json.loads(event.get("body") or "{}")
        question = str(body.get("question", "")).strip()
        if not question:
            return {"statusCode": 400, "headers": {"Access-Control-Allow-Origin": "*"}, "body": json.dumps({"error": "question is required"})}

        items = table.scan().get("Items", [])
        items.sort(key=lambda x: int(x.get("timestamp", 0)), reverse=True)
        context_items = items[:20]
        prompt = (
            f"User question: {question}\n\nLive reports:\n"
            f"{json.dumps(context_items, default=_json_default)}"
        )

        response = bedrock.converse(
            modelId=MODEL_ID,
            system=[{"text": SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 350, "temperature": 0.2},
        )
        answer = response["output"]["message"]["content"][0]["text"].strip()
        return {"statusCode": 200, "headers": {"Access-Control-Allow-Origin": "*", "Content-Type": "application/json"}, "body": json.dumps({"answer": answer})}
    except Exception as exc:
        return {"statusCode": 500, "headers": {"Access-Control-Allow-Origin": "*", "Content-Type": "application/json"}, "body": json.dumps({"error": str(exc)})}
