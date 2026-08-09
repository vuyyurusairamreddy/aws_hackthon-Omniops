
from aws_cdk import (
    Stack,
    Duration,
    CfnOutput,
    aws_lambda as _lambda,
    aws_iam as iam,
    aws_dynamodb as dynamodb,
    aws_ec2 as ec2,
)
from constructs import Construct


class AccountantStack(Stack):
    """
    Stage 2: FinOps rightsizing agent.

    Architecture:

        CloudWatch telemetry
                |
                v
        Rightsizing Lambda
                |
                v
        Amazon Nova 2 Lite
                |
                v
        Underutilization decision
                |
                v
        Deterministic guardrail
                |
                v
        EC2 stop -> resize -> start
                |
                v
            Verification
                |
                v
        DynamoDB evidence

    The EC2 instance is a controlled demo workload.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        reports_table: dynamodb.Table,
        **kwargs,
    ):
        super().__init__(
            scope,
            construct_id,
            **kwargs,
        )

        self.reports_table = reports_table

        # ========================================================
        # 1. DEMO VPC
        # ========================================================

        vpc = ec2.Vpc(
            self,
            "AccountantVpc",
            max_azs=1,
            nat_gateways=0,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="public",
                    subnet_type=ec2.SubnetType.PUBLIC,
                    cidr_mask=24,
                )
            ],
        )

        # ========================================================
        # 2. REAL DEMO EC2 WORKLOAD
        # ========================================================

        self.workload_instance = ec2.Instance(
            self,
            "DemoWorkload",
            vpc=vpc,
            vpc_subnets=ec2.SubnetSelection(
                subnet_type=ec2.SubnetType.PUBLIC,
            ),
            instance_type=ec2.InstanceType.of(
                ec2.InstanceClass.T3,
                ec2.InstanceSize.MICRO,
            ),
            machine_image=ec2.MachineImage.latest_amazon_linux2023(),
        )

        # Tag the instance so it can be identified as the
        # controlled OmniOps Accountant demo workload.
        self.workload_instance.node.default_child.cfn_options.metadata = {
            "OmniOps": "accountant-demo-workload",
        }

        # ========================================================
        # 3. ACCOUNTANT LAMBDA IAM ROLE
        # ========================================================

        shared_role = iam.Role(
            self,
            "AccountantLambdaRole",
            assumed_by=iam.ServicePrincipal(
                "lambda.amazonaws.com"
            ),
            description=(
                "Execution role for the OmniOps "
                "FinOps rightsizing agent."
            ),
        )

        # ========================================================
        # 4. BASIC LAMBDA EXECUTION
        # ========================================================

        shared_role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AWSLambdaBasicExecutionRole"
            )
        )

        # ========================================================
        # 5. CLOUDWATCH TELEMETRY
        # ========================================================

        shared_role.add_to_policy(
            iam.PolicyStatement(
                sid="CloudWatchTelemetry",
                effect=iam.Effect.ALLOW,
                actions=[
                    "cloudwatch:PutMetricData",
                    "cloudwatch:GetMetricStatistics",
                    "cloudwatch:GetMetricData",
                    "cloudwatch:ListMetrics",
                ],
                resources=["*"],
            )
        )

        # ========================================================
        # 6. AMAZON BEDROCK - NOVA 2 LITE
        # ========================================================

        shared_role.add_to_policy(
            iam.PolicyStatement(
                sid="BedrockNovaReasoning",
                effect=iam.Effect.ALLOW,
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:InvokeModelWithResponseStream",
                ],
                resources=["*"],
            )
        )

        # ========================================================
        # 7. EC2 READ PERMISSIONS
        # ========================================================
        #
        # EC2 Describe* APIs require "*" because they do not
        # support resource-level permissions in the usual way.
        #

        shared_role.add_to_policy(
            iam.PolicyStatement(
                sid="EC2ReadPermissions",
                effect=iam.Effect.ALLOW,
                actions=[
                    "ec2:DescribeInstances",
                    "ec2:DescribeInstanceStatus",
                    "ec2:DescribeTags",
                ],
                resources=["*"],
            )
        )

        # ========================================================
        # 8. CONTROLLED DEMO INSTANCE ARN
        # ========================================================

        demo_instance_arn = (
            f"arn:{self.partition}:ec2:"
            f"{self.region}:"
            f"{self.account}:"
            f"instance/"
            f"{self.workload_instance.instance_id}"
        )

        # ========================================================
        # 9. EC2 STOP / START
        # ========================================================

        shared_role.add_to_policy(
            iam.PolicyStatement(
                sid="EC2LifecycleRemediation",
                effect=iam.Effect.ALLOW,
                actions=[
                    "ec2:StopInstances",
                    "ec2:StartInstances",
                ],
                resources=[
                    demo_instance_arn,
                ],
            )
        )

        # ========================================================
        # 10. EC2 RIGHTSIZING
        # ========================================================

        shared_role.add_to_policy(
            iam.PolicyStatement(
                sid="EC2RightsizingRemediation",
                effect=iam.Effect.ALLOW,
                actions=[
                    "ec2:ModifyInstanceAttribute",
                ],
                resources=[
                    demo_instance_arn,
                ],
            )
        )

        # ========================================================
        # 11. EC2 TAGGING
        # ========================================================

        shared_role.add_to_policy(
            iam.PolicyStatement(
                sid="EC2DemoTagging",
                effect=iam.Effect.ALLOW,
                actions=[
                    "ec2:CreateTags",
                ],
                resources=[
                    demo_instance_arn,
                ],
            )
        )

        # ========================================================
        # 12. DYNAMODB REPORTING
        # ========================================================

        self.reports_table.grant_write_data(
            shared_role
        )

        # ========================================================
        # 13. METRICS SEEDER LAMBDA
        # ========================================================

        self.metrics_seeder_function = _lambda.Function(
            self,
            "MetricsSeederFunction",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="metrics_seeder.handler",
            code=_lambda.Code.from_asset(
                "lambda/accountant"
            ),
            role=shared_role,
            timeout=Duration.seconds(30),
            environment={
                "INSTANCE_ID": (
                    self.workload_instance.instance_id
                ),
                "WORKLOAD_NAME": "demo-workload",
            },
        )

        # ========================================================
        # 14. RIGHTSIZING AGENT LAMBDA
        # ========================================================

        self.rightsizing_function = _lambda.Function(
            self,
            "RightsizingFunction",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="rightsizing_handler.handler",
            code=_lambda.Code.from_asset(
                "lambda/accountant"
            ),
            role=shared_role,
            timeout=Duration.minutes(5),
            environment={
                "REPORTS_TABLE": (
                    self.reports_table.table_name
                ),
                "INSTANCE_ID": (
                    self.workload_instance.instance_id
                ),
                "BEDROCK_MODEL_ID": (
                    "us.amazon.nova-2-lite-v1:0"
                ),
                "WORKLOAD_NAME": "demo-workload",
                "MAX_REMEDIATIONS_PER_RUN": "1",
            },
        )

        # ========================================================
        # 15. CLOUDFORMATION OUTPUTS
        # ========================================================

        CfnOutput(
            self,
            "WorkloadInstanceId",
            value=self.workload_instance.instance_id,
            description=(
                "Controlled EC2 workload used by "
                "the OmniOps Accountant agent."
            ),
        )

        CfnOutput(
            self,
            "WorkloadInstanceArn",
            value=demo_instance_arn,
            description=(
                "ARN of the controlled EC2 workload."
            ),
        )

        CfnOutput(
            self,
            "MetricsSeederFunctionName",
            value=(
                self.metrics_seeder_function.function_name
            ),
            description=(
                "Lambda used to seed demo CloudWatch telemetry."
            ),
        )

        CfnOutput(
            self,
            "RightsizingFunctionName",
            value=(
                self.rightsizing_function.function_name
            ),
            description=(
                "Nova 2 Lite FinOps rightsizing agent."
            ),
        )

        CfnOutput(
            self,
            "BedrockModelId",
            value="us.amazon.nova-2-lite-v1:0",
            description=(
                "Amazon Bedrock inference profile "
                "used by the Accountant Agent."
            ),
        )
