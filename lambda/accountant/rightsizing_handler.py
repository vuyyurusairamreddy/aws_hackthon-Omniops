"""
Accountant agent.

Reads recent CPU/memory utilization for the demo workload from CloudWatch,
asks Bedrock for a rightsizing decision, and — when the agent recommends
downsizing — actually performs it: stop the instance, change its instance
type, start it back up. This is a real action against a real (tiny, owned)
EC2 instance, not a simulation.

Savings are calculated from a real, hardcoded on-demand EC2 pricing table
(us-east-1, checked Aug 2026) — not invented numbers.
"""
import json
import os
import time
import boto3
from datetime import datetime, timedelta

from agent_helper import invoke_agent, to_dynamo_safe

cloudwatch = boto3.client("cloudwatch")
ec2 = boto3.client("ec2")
dynamodb = boto3.resource("dynamodb")
TABLE_NAME = os.environ.get("REPORTS_TABLE", "OmniOpsReports")
INSTANCE_ID = os.environ.get("INSTANCE_ID")
NAMESPACE = "OmniOps/Accountant/Demo"

# On-demand Linux pricing, us-east-1, USD/hour — verified against
# aws.amazon.com/ec2/pricing/on-demand as of Aug 2026. Update if your
# region or the underlying prices differ.
EC2_HOURLY_USD = {
    "t3.nano": 0.0052,
    "t3.micro": 0.0104,
    "t3.small": 0.0208,
    "t3.medium": 0.0416,
}
# Rightsizing always steps down one tier from the current type.
DOWNSIZE_MAP = {"t3.medium": "t3.small", "t3.small": "t3.micro", "t3.micro": "t3.nano"}

SYSTEM_PROMPT = """You are the Accountant agent in Project OmniOps, a FinOps
automation platform. Given recent CPU and memory utilization for a workload,
produce a JSON object with keys: "is_underutilized" (true/false),
"recommended_action" (1 sentence, e.g. downsize instance class or reduce
replica count), "confidence" (LOW|MEDIUM|HIGH)."""


def _get_recent_metric(workload_name: str, metric_name: str) -> float:
    end = datetime.utcnow()
    start = end - timedelta(minutes=15)
    resp = cloudwatch.get_metric_statistics(
        Namespace=NAMESPACE,
        MetricName=metric_name,
        Dimensions=[{"Name": "Workload", "Value": workload_name}],
        StartTime=start,
        EndTime=end,
        Period=300,
        Statistics=["Average"],
    )
    points = resp.get("Datapoints", [])
    if not points:
        return 0.0
    return round(sum(p["Average"] for p in points) / len(points), 2)


def _current_instance_type():
    desc = ec2.describe_instances(InstanceIds=[INSTANCE_ID])
    return desc["Reservations"][0]["Instances"][0]["InstanceType"]


def _resize_instance(from_type, to_type):
    """Real action: stop -> modify instance type -> start. Blocks until the
    instance reports 'running' again, so the caller gets a true before/after
    state — no fire-and-forget."""
    ec2.stop_instances(InstanceIds=[INSTANCE_ID])
    ec2.get_waiter("instance_stopped").wait(InstanceIds=[INSTANCE_ID], WaiterConfig={"Delay": 5, "MaxAttempts": 40})

    ec2.modify_instance_attribute(InstanceId=INSTANCE_ID, InstanceType={"Value": to_type})

    ec2.start_instances(InstanceIds=[INSTANCE_ID])
    ec2.get_waiter("instance_running").wait(InstanceIds=[INSTANCE_ID], WaiterConfig={"Delay": 5, "MaxAttempts": 40})

    ec2.create_tags(
        Resources=[INSTANCE_ID],
        Tags=[
            {"Key": "omniops-last-action", "Value": f"resized {from_type} -> {to_type}"},
            {"Key": "omniops-resized-at", "Value": str(int(time.time()))},
        ],
    )


def handler(event, context):
    workload_name = event.get("workload_name", "demo-workload")
    cpu = _get_recent_metric(workload_name, "CPUUtilization")
    mem = _get_recent_metric(workload_name, "MemoryUtilization")

    user_prompt = (
        f"Workload '{workload_name}' — average CPU utilization: {cpu}%, "
        f"average memory utilization: {mem}% over the last 15 minutes."
    )

    try:
        result = invoke_agent(SYSTEM_PROMPT, user_prompt)
    except Exception as e:
        result = {
            "is_underutilized": None,
            "recommended_action": "Bedrock call failed.",
            "confidence": "LOW",
            "error": str(e),
            "_tokenomics": {"model_id": "n/a", "input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": 0},
        }

    result["workload_name"] = workload_name
    result["instance_id"] = INSTANCE_ID
    result["telemetry_source"] = "controlled CloudWatch demo telemetry"
    result["savings_label"] = "projected monthly run-rate based on current on-demand price assumptions"
    result["cpu_avg"] = cpu
    result["mem_avg"] = mem

    action_taken = "none"
    from_type = to_type = None
    daily_savings = monthly_savings = 0.0

    if result.get("is_underutilized") and INSTANCE_ID:
        try:
            from_type = _current_instance_type()
            to_type = DOWNSIZE_MAP.get(from_type)
            if to_type and from_type in EC2_HOURLY_USD and to_type in EC2_HOURLY_USD:
                _resize_instance(from_type, to_type)
                hourly_delta = EC2_HOURLY_USD[from_type] - EC2_HOURLY_USD[to_type]
                daily_savings = round(hourly_delta * 24, 4)
                monthly_savings = round(hourly_delta * 24 * 30, 2)
                action_taken = f"resized {from_type} -> {to_type}"
            else:
                action_taken = f"no smaller tier available below {from_type}"
        except Exception as e:
            action_taken = f"resize failed: {e}"

    result["action_taken"] = action_taken
    result["instance_type_before"] = from_type
    result["instance_type_after"] = to_type
    result["estimated_savings_usd_per_day"] = daily_savings
    result["estimated_monthly_savings_usd"] = monthly_savings

    try:
        table = dynamodb.Table(TABLE_NAME)
        item = {
            "report_id": f"accountant-{workload_name}-{int(time.time())}",
            "agent": "accountant",
            "timestamp": int(time.time()),
            **result,
        }
        table.put_item(Item=to_dynamo_safe(item))
    except Exception as e:
        result["dynamodb_error"] = str(e)

    return {"statusCode": 200, "body": json.dumps(result)}
