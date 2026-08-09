from aws_cdk import Stack, RemovalPolicy, aws_dynamodb as dynamodb
from constructs import Construct


class DataStack(Stack):
    """
    Single shared table every agent writes decisions to, and the dashboard
    API reads from. Kept as its own stack (rather than living inside
    AccountantStack) so Secure Architect and Fire Fighter can write to the
    same feed without a circular dependency between agent stacks.
    """

    def __init__(self, scope: Construct, construct_id: str, **kwargs):
        super().__init__(scope, construct_id, **kwargs)

        self.reports_table = dynamodb.Table(
            self, "ReportsTable",
            table_name="OmniOpsReports",
            partition_key=dynamodb.Attribute(name="report_id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.DESTROY,
        )
