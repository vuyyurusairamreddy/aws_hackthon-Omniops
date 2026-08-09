"""
Writes synthetic CPU/memory utilization metrics into CloudWatch under a
custom namespace, so the rightsizing logic can be developed and tested
without paying for a live EKS cluster to sit idle generating real load.
Swap this out for real EKS/Container Insights metrics only during your
final rehearsal and live demo.
"""
import json
import random
import time
import boto3

cloudwatch = boto3.client("cloudwatch")
NAMESPACE = "OmniOps/Accountant/Demo"


def handler(event, context):
    workload_name = event.get("workload_name", "demo-workload")
    # Simulate an under-utilized workload: low CPU, moderate memory
    cpu_util = round(random.uniform(5, 18), 2)
    mem_util = round(random.uniform(30, 45), 2)
    now = time.time()

    cloudwatch.put_metric_data(
        Namespace=NAMESPACE,
        MetricData=[
            {
                "MetricName": "CPUUtilization",
                "Dimensions": [{"Name": "Workload", "Value": workload_name}],
                "Value": cpu_util,
                "Unit": "Percent",
                "Timestamp": now,
            },
            {
                "MetricName": "MemoryUtilization",
                "Dimensions": [{"Name": "Workload", "Value": workload_name}],
                "Value": mem_util,
                "Unit": "Percent",
                "Timestamp": now,
            },
        ],
    )

    return {
        "statusCode": 200,
        "body": json.dumps({"workload_name": workload_name, "cpu": cpu_util, "memory": mem_util}),
    }
