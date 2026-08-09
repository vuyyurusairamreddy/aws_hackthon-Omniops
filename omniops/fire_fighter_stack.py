from aws_cdk import (
    Stack,
    Duration,
    CfnOutput,
    RemovalPolicy,
    aws_lambda as _lambda,
    aws_iam as iam,
    aws_dynamodb as dynamodb,
    aws_stepfunctions as sfn,
    aws_stepfunctions_tasks as tasks,
)
from constructs import Construct


class FireFighterStack(Stack):
    """
    OmniOps Fire Fighter Agent - low-cost disaster recovery architecture.

    Architecture:

        Step Functions
              |
              v
        DR Measurement Lambda
              |
              +----------------------+
              |                      |
              v                      v
        DynamoDB Global Table    Amazon Nova 2 Lite
              |
        +-----+------+
        |            |
        v            v
     us-east-1    us-west-2
      PRIMARY        DR
        |
        v
    Recovery Verification
        |
        v
    DynamoDB Evidence
        |
        v
    OmniOps Dashboard

    Disaster Recovery model:

        1. Agent receives a controlled disaster signal.
        2. Agent checks primary Region health.
        3. Nova 2 Lite classifies the event.
        4. Agent checks DR replica health.
        5. Agent switches the application target Region.
        6. Agent performs read/write verification.
        7. Agent measures RTO/RPO.
        8. Evidence is stored in OmniOpsReports.

    Database:

        DynamoDB Global Tables
        us-east-1 -> primary
        us-west-2 -> DR replica

    Model:

        Amazon Nova 2 Lite
        us.amazon.nova-2-lite-v1:0
    """

    PRIMARY_REGION = "us-east-1"
    DR_REGION = "us-west-2"

    BEDROCK_MODEL_ID = "us.amazon.nova-2-lite-v1:0"

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        reports_table: dynamodb.Table,
        **kwargs,
    ) -> None:

        super().__init__(
            scope,
            construct_id,
            **kwargs,
        )

        self.reports_table = reports_table

        # ============================================================
        # 1. LOW-COST DYNAMODB GLOBAL TABLE
        # ============================================================

        #
        # TableV2 is the current CDK construct for Global Tables.
        #
        # Primary:
        #   us-east-1
        #
        # DR replica:
        #   us-west-2
        #
        # Billing:
        #   PAY_PER_REQUEST
        #
        # This avoids running an EC2/RDS/Aurora database continuously.
        #

        self.dr_table = dynamodb.TableV2(
            self,
            "FireFighterDRTable",

            table_name="OmniOpsFireFighterDR",

            partition_key=dynamodb.Attribute(
                name="record_id",
                type=dynamodb.AttributeType.STRING,
            ),

            billing=dynamodb.Billing.on_demand(),

            replicas=[
                dynamodb.ReplicaTableProps(
                    region=self.DR_REGION,
                )
            ],

            multi_region_consistency=(
                dynamodb.MultiRegionConsistency.EVENTUAL
            ),

            removal_policy=RemovalPolicy.DESTROY,

            point_in_time_recovery_specification=(
                dynamodb.PointInTimeRecoverySpecification(
                    point_in_time_recovery_enabled=False,
                )
            ),

            tags=[
                {
                    "key": "Project",
                    "value": "OmniOps",
                },
                {
                    "key": "Agent",
                    "value": "FireFighter",
                },
                {
                    "key": "Purpose",
                    "value": "DisasterRecoveryDemo",
                },
            ],
        )

        # ============================================================
        # 2. FIRE FIGHTER LAMBDA ROLE
        # ============================================================

        firefighter_role = iam.Role(
            self,
            "FireFighterLambdaRole",

            assumed_by=iam.ServicePrincipal(
                "lambda.amazonaws.com"
            ),

            description=(
                "Execution role for the OmniOps "
                "low-cost disaster recovery agent."
            ),
        )

        firefighter_role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AWSLambdaBasicExecutionRole"
            )
        )

        # ============================================================
        # 3. DYNAMODB GLOBAL TABLE PERMISSIONS
        # ============================================================

        # Read/write permissions for the Global Table.
        #
        # This allows the Fire Fighter Lambda to:
        #   - write DR evidence
        #   - read replicated evidence
        #   - perform the DR verification operation
        #

        self.dr_table.grant_read_write_data(
            firefighter_role
        )

        # Existing OmniOps evidence table.
        self.reports_table.grant_write_data(
            firefighter_role
        )

        # ============================================================
        # 4. DYNAMODB CONTROL-PLANE PERMISSIONS
        # ============================================================

        #
        # IMPORTANT:
        #
        # A DynamoDB Global Table has a physical table ARN in each
        # participating Region.
        #
        # The Lambda runs in us-east-1 but explicitly checks:
        #
        #     us-west-2
        #
        # Therefore DescribeTable must be allowed for BOTH:
        #
        #     us-east-1
        #     us-west-2
        #

        primary_table_arn = self.dr_table.table_arn

        dr_replica_table_arn = self.format_arn(
            service="dynamodb",
            region=self.DR_REGION,
            resource=f"table/{self.dr_table.table_name}",
        )

        firefighter_role.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,

                actions=[
                    "dynamodb:DescribeTable",
                ],

                resources=[
                    primary_table_arn,
                    dr_replica_table_arn,
                ],
            )
        )

        # ============================================================
        # EXPLICIT GLOBAL TABLE PERMISSIONS
        # ============================================================
        #
        # DynamoDB Global Tables expose regional ARNs.
        # grant_read_write_data() above (section 3) only scopes its
        # policy to self.dr_table.table_arn, which resolves to the
        # ARN in this stack's own Region (us-east-1). It does NOT
        # cover the replica's physical table in us-west-2.
        #
        # rto_handler.py explicitly opens a boto3 resource against
        # DR_REGION (us-west-2) and calls PutItem/GetItem there, so
        # the Lambda must be able to read/write the DR replica in
        # us-west-2 explicitly.
        #

        firefighter_role.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,

                actions=[
                    "dynamodb:BatchGetItem",
                    "dynamodb:BatchWriteItem",
                    "dynamodb:ConditionCheckItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:DescribeTable",
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:Query",
                    "dynamodb:Scan",
                    "dynamodb:UpdateItem",
                ],

                resources=[
                    primary_table_arn,
                    dr_replica_table_arn,
                ],
            )
        )

        #
        # DescribeLimits is an account-level DynamoDB API.
        # It should use "*" rather than a table ARN.
        #

        firefighter_role.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,

                actions=[
                    "dynamodb:DescribeLimits",
                ],

                resources=[
                    "*",
                ],
            )
        )

        # ============================================================
        # 5. BEDROCK - AMAZON NOVA 2 LITE
        # ============================================================

        firefighter_role.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,

                actions=[
                    "bedrock:InvokeModel",
                ],

                resources=[
                    "*",
                ],
            )
        )

        # ============================================================
        # 6. FIRE FIGHTER DR LAMBDA
        # ============================================================

        self.dr_measurement_function = _lambda.Function(
            self,
            "DrMeasurementFunction",

            runtime=_lambda.Runtime.PYTHON_3_12,

            handler="rto_handler.handler",

            code=_lambda.Code.from_asset(
                "lambda/fire_fighter"
            ),

            role=firefighter_role,

            timeout=Duration.minutes(5),

            memory_size=256,

            environment={

                # Existing evidence table
                "REPORTS_TABLE": (
                    self.reports_table.table_name
                ),

                # New DR Global Table
                "DR_TABLE": (
                    self.dr_table.table_name
                ),

                # Primary Region
                "PRIMARY_REGION": (
                    self.PRIMARY_REGION
                ),

                # DR Region
                "DR_REGION": (
                    self.DR_REGION
                ),

                # Bedrock
                "BEDROCK_MODEL_ID": (
                    self.BEDROCK_MODEL_ID
                ),

                # Controlled demo mode
                "DEMO_MODE": "true",

                # Expected DR replica status
                "DR_REPLICA_REQUIRED": "ACTIVE",
            },
        )

        # ============================================================
        # 7. STEP FUNCTIONS ROLE
        # ============================================================

        state_machine_role = iam.Role(
            self,
            "FireFighterStateMachineRole",

            assumed_by=iam.ServicePrincipal(
                "states.amazonaws.com"
            ),

            description=(
                "Allows Step Functions to invoke "
                "the OmniOps Fire Fighter DR Lambda."
            ),
        )

        state_machine_role.add_to_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,

                actions=[
                    "lambda:InvokeFunction",
                ],

                resources=[
                    self.dr_measurement_function.function_arn,
                ],
            )
        )

        # ============================================================
        # 8. STEP FUNCTIONS TASK
        # ============================================================

        dr_task = tasks.LambdaInvoke(
            self,
            "MeasureDisasterRecovery",

            lambda_function=(
                self.dr_measurement_function
            ),

            payload=sfn.TaskInput.from_object(
                {
                    "agent": "fire_fighter",

                    "primary_region": (
                        self.PRIMARY_REGION
                    ),

                    "dr_region": (
                        self.DR_REGION
                    ),

                    "dr_table": (
                        self.dr_table.table_name
                    ),

                    "bedrock_model_id": (
                        self.BEDROCK_MODEL_ID
                    ),

                    # Controlled disaster for demo.
                    #
                    # This lets you demonstrate the Fire Fighter
                    # agent detecting a simulated regional failure
                    # without destroying real infrastructure.
                    #
                    "simulate_disaster": True,
                }
            ),

            result_path="$.dr_result",
        )

        # ============================================================
        # 9. STEP FUNCTIONS STATE MACHINE
        # ============================================================

        self.state_machine = sfn.StateMachine(
            self,
            "FireFighterStateMachine",

            definition_body=(
                sfn.DefinitionBody.from_chainable(
                    dr_task
                )
            ),

            role=state_machine_role,

            timeout=Duration.minutes(10),
        )

        # ============================================================
        # 10. OUTPUTS
        # ============================================================

        CfnOutput(
            self,
            "DrTableName",

            value=self.dr_table.table_name,

            description=(
                "DynamoDB Global Table used for "
                "Fire Fighter disaster recovery."
            ),
        )

        CfnOutput(
            self,
            "DrPrimaryRegion",

            value=self.PRIMARY_REGION,

            description=(
                "Primary disaster recovery Region."
            ),
        )

        CfnOutput(
            self,
            "DrSecondaryRegion",

            value=self.DR_REGION,

            description=(
                "Secondary disaster recovery Region."
            ),
        )

        CfnOutput(
            self,
            "DrMeasurementFunctionName",

            value=(
                self.dr_measurement_function.function_name
            ),

            description=(
                "Fire Fighter disaster recovery "
                "measurement Lambda."
            ),
        )

        CfnOutput(
            self,
            "FireFighterStateMachineArn",

            value=(
                self.state_machine.state_machine_arn
            ),

            description=(
                "Fire Fighter Step Functions "
                "state machine ARN."
            ),
        )

        CfnOutput(
            self,
            "BedrockModelId",

            value=self.BEDROCK_MODEL_ID,

            description=(
                "Amazon Nova 2 Lite model used "
                "for disaster reasoning."
            ),
        )