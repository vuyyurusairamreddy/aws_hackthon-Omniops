from aws_cdk import (
    Aws,
    Stack,
    Duration,
    RemovalPolicy,
    Arn,
    
    ArnComponents,
    Fn,
    aws_lambda as _lambda,
    aws_apigateway as apigw,
    aws_s3 as s3,
    aws_s3_deployment as s3deploy,
    aws_dynamodb as dynamodb,
    aws_iam as iam,
    aws_cloudfront as cloudfront,
    aws_cloudfront_origins as origins,
    aws_stepfunctions as sfn,
    CfnOutput,
)
from constructs import Construct


class DashboardStack(Stack):
    """
    OmniOps Dashboard

    Provides:
      - Dashboard API
      - Chat API
      - Analyze API
      - Step Functions orchestration trigger
      - Step Functions execution polling
      - CloudFront dashboard
      - DynamoDB report access

    Analyze flow:

        Dashboard
            |
            | POST /analyze
            v
        Analyze Lambda
            |
            v
        OmniOps Orchestrator
            |
            +--> Observe Metrics
            |
            +--> Secure Architect
            |
            +--> Accountant
            |
            +--> Fire Fighter
            |
            +--> AI Response Builder
            |
            v
        Dashboard polls /analyze/status
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        reports_table: dynamodb.Table,
        orchestrator_state_machine: sfn.StateMachine,
        **kwargs,
    ):
        super().__init__(
            scope,
            construct_id,
            **kwargs,
        )

        # ============================================================
        # 1. DASHBOARD REPORT API
        # ============================================================

        api_fn = _lambda.Function(
            self,
            "DashboardApiFunction",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="get_reports.handler",
            code=_lambda.Code.from_asset(
                "lambda/dashboard_api"
            ),
            timeout=Duration.seconds(15),
            memory_size=256,
            environment={
                "REPORTS_TABLE": reports_table.table_name,
            },
        )

        reports_table.grant_read_data(api_fn)

        # ============================================================
        # 2. OPERATIONS COPILOT / CHAT
        # ============================================================

        chat_fn = _lambda.Function(
            self,
            "OperationsCopilotFunction",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="chat.handler",
            code=_lambda.Code.from_asset(
                "lambda/dashboard_api"
            ),
            timeout=Duration.seconds(30),
            memory_size=256,
            environment={
                "REPORTS_TABLE": reports_table.table_name,
                "BEDROCK_MODEL_ID": "us.amazon.nova-2-lite-v1:0",
            },
        )

        reports_table.grant_read_data(chat_fn)

        chat_fn.add_to_role_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:GetInferenceProfile",
                    "bedrock:ListInferenceProfiles",
                ],
                resources=["*"],
            )
        )

        # ============================================================
        # 3. ANALYZE ORCHESTRATOR LAMBDA
        # ============================================================
        #
        # IMPORTANT:
        # Pass the actual StepFunctions StateMachine construct.
        #
        # DO NOT build the execution ARN using:
        #
        # state_machine_arn.replace(":stateMachine:", ":execution:")
        #
        # because state_machine_arn is a CDK token during synthesis.
        #

        analyze_fn = _lambda.Function(
            self,
            "AnalyzeOrchestratorFunction",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="analyze.handler",
            code=_lambda.Code.from_asset(
                "lambda/dashboard_api"
            ),
            timeout=Duration.seconds(15),
            memory_size=256,
            environment={
                "STATE_MACHINE_ARN": (
                    orchestrator_state_machine.state_machine_arn
                ),
            },
            description=(
                "Starts and monitors the OmniOps autonomous "
                "multi-agent orchestration workflow."
            ),
        )

        # ============================================================
        # 4. START EXECUTION PERMISSION
        # ============================================================
        #
        # CDK handles the token correctly.
        #

        orchestrator_state_machine.grant_start_execution(
            analyze_fn
        )

        # ============================================================
        # 5. DESCRIBE EXECUTION / HISTORY PERMISSION
        # ============================================================
        #
        # Step Functions uses:
        #
        # arn:aws:states:<region>:<account>:execution:
        #     <state-machine-name>:<execution-id>
        #
        # We construct that ARN using CDK tokens instead of doing
        # Python string replacement.
        #

        state_machine_name = Fn.select(
            6,
            Fn.split(
                ":",
                orchestrator_state_machine.state_machine_arn,
            ),
        )

        execution_resource_name = Fn.join(
            ":",
            [
                state_machine_name,
                "*",
            ],
        )

        execution_arn_pattern = Arn.format(
            ArnComponents(
                partition=Aws.PARTITION,
                service="states",
                region=Aws.REGION,
                account=Aws.ACCOUNT_ID,
                resource="execution",
                resource_name=execution_resource_name,
            ),
            self,
        )

        analyze_fn.add_to_role_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,
                actions=[
                    "states:DescribeExecution",
                    "states:GetExecutionHistory",
                ],
                resources=[
                    execution_arn_pattern,
                ],
            )
        )

        # ============================================================
        # 6. API GATEWAY
        # ============================================================

        api = apigw.LambdaRestApi(
            self,
            "DashboardApi",
            handler=api_fn,
            proxy=False,
            default_cors_preflight_options=apigw.CorsOptions(
                allow_origins=apigw.Cors.ALL_ORIGINS,
                allow_methods=[
                    "GET",
                    "POST",
                    "OPTIONS",
                ],
                allow_headers=[
                    "Content-Type",
                    "Authorization",
                ],
            ),
        )

        # ------------------------------------------------------------
        # /reports
        # ------------------------------------------------------------

        reports_resource = api.root.add_resource(
            "reports"
        )

        reports_resource.add_method(
            "GET"
        )

        # ------------------------------------------------------------
        # /chat
        # ------------------------------------------------------------

        chat_resource = api.root.add_resource(
            "chat"
        )

        chat_resource.add_method(
            "POST",
            integration=apigw.LambdaIntegration(
                chat_fn
            ),
        )

        # ------------------------------------------------------------
        # /analyze
        # ------------------------------------------------------------

        analyze_resource = api.root.add_resource(
            "analyze"
        )

        analyze_resource.add_method(
            "POST",
            integration=apigw.LambdaIntegration(
                analyze_fn
            ),
        )

        # ------------------------------------------------------------
        # /analyze/status
        # ------------------------------------------------------------

        analyze_status_resource = (
            analyze_resource.add_resource(
                "status"
            )
        )

        analyze_status_resource.add_method(
            "GET",
            integration=apigw.LambdaIntegration(
                analyze_fn
            ),
        )

        # ============================================================
        # 7. DASHBOARD S3 BUCKET
        # ============================================================

        site_bucket = s3.Bucket(
            self,
            "DashboardSiteBucket",
            block_public_access=(
                s3.BlockPublicAccess.BLOCK_ALL
            ),
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        # ============================================================
        # 8. CLOUDFRONT
        # ============================================================

        distribution = cloudfront.Distribution(
            self,
            "DashboardDistribution",
            default_root_object="index.html",
            default_behavior=cloudfront.BehaviorOptions(
                origin=(
                    origins.S3BucketOrigin.with_origin_access_control(
                        site_bucket
                    )
                ),
                viewer_protocol_policy=(
                    cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS
                ),
            ),
            comment=(
                "OmniOps private S3 dashboard via CloudFront"
            ),
        )

        # ============================================================
        # 9. DEPLOY DASHBOARD
        # ============================================================

        s3deploy.BucketDeployment(
            self,
            "DeployDashboard",
            sources=[
                s3deploy.Source.asset(
                    "dashboard"
                ),

                s3deploy.Source.data(
                    "config.js",
                    "\n".join(
                        [
                            (
                                f"window.OMNIOPS_API_URL = "
                                f"'{api.url}';"
                            ),
                            (
                                f"window.OMNIOPS_REPORTS_URL = "
                                f"'{api.url}reports';"
                            ),
                            (
                                f"window.OMNIOPS_CHAT_URL = "
                                f"'{api.url}chat';"
                            ),
                            (
                                f"window.OMNIOPS_ANALYZE_URL = "
                                f"'{api.url}analyze';"
                            ),
                            (
                                f"window.OMNIOPS_ANALYZE_STATUS_URL = "
                                f"'{api.url}analyze/status';"
                            ),
                        ]
                    ),
                ),
            ],
            destination_bucket=site_bucket,
            distribution=distribution,
            distribution_paths=["/*"],
        )

        # ============================================================
        # 10. OUTPUTS
        # ============================================================

        CfnOutput(
            self,
            "DashboardUrl",
            value=(
                f"https://{distribution.domain_name}"
            ),
        )

        CfnOutput(
            self,
            "ApiUrl",
            value=f"{api.url}reports",
        )

        CfnOutput(
            self,
            "ChatApiUrl",
            value=f"{api.url}chat",
        )

        CfnOutput(
            self,
            "AnalyzeApiUrl",
            value=f"{api.url}analyze",
        )

        CfnOutput(
            self,
            "AnalyzeStatusApiUrl",
            value=f"{api.url}analyze/status",
        )

        CfnOutput(
            self,
            "OrchestratorStateMachineArn",
            value=(
                orchestrator_state_machine.state_machine_arn
            ),
        )