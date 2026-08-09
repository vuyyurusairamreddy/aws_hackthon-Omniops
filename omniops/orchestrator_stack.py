from aws_cdk import (
    Stack,
    Duration,
    aws_stepfunctions as sfn,
    aws_stepfunctions_tasks as tasks,
    aws_events as events,
    aws_events_targets as targets,
    aws_lambda as _lambda,
    aws_iam as iam,
)
from constructs import Construct


class OrchestratorStack(Stack):
    """
    OmniOps Multi-Agent Orchestrator

    Workflow:

        Observe Metrics
              ↓
        Secure Architect
              ↓
        Accountant
              ↓
        Fire Fighter / DR
              ↓
        AI Response Builder
              ↓
        Final Multi-Agent Response

    Final response contains:
        - overall status
        - status of all 3 agents
        - individual agent results
        - disaster recovery information
        - AI-generated insights
        - recommendations
        - Nova 2 Lite tokenomics
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        secure_architect_fn: _lambda.Function,
        metrics_seeder_fn: _lambda.Function,
        accountant_fn: _lambda.Function,
        fire_fighter_state_machine: sfn.StateMachine,
        **kwargs,
    ):
        super().__init__(
            scope,
            construct_id,
            **kwargs,
        )

        # ============================================================
        # 1. OBSERVE
        # ============================================================

        seed_metrics = tasks.LambdaInvoke(
            self,
            "Step0_ObserveMetrics",
            lambda_function=metrics_seeder_fn,

            # Keep the complete Lambda result.
            result_path="$.observed_metrics",
        )

        # ============================================================
        # 2. SECURE ARCHITECT
        # ============================================================

        step1_secure_architect = tasks.LambdaInvoke(
            self,
            "Step1_SecureArchitect",
            lambda_function=secure_architect_fn,

            # Keep Secure Architect result.
            result_path="$.secure_architect_result",
        )

        # ============================================================
        # 3. ACCOUNTANT
        # ============================================================

        step2_accountant = tasks.LambdaInvoke(
            self,
            "Step2_Accountant",
            lambda_function=accountant_fn,

            # Keep Accountant result.
            result_path="$.accountant_result",
        )

        # ============================================================
        # 4. FIRE FIGHTER / DISASTER RECOVERY
        # ============================================================

        step3_fire_fighter = tasks.StepFunctionsStartExecution(
            self,
            "Step3_FireFighter",

            state_machine=fire_fighter_state_machine,

            # Wait until Fire Fighter finishes.
            integration_pattern=sfn.IntegrationPattern.RUN_JOB,

            # Keep Fire Fighter result.
            result_path="$.fire_fighter_result",
        )

        # ============================================================
        # 5. FINAL AI RESPONSE BUILDER
        # ============================================================

        response_builder_fn = _lambda.Function(
            self,
            "AgentResponseBuilderFunction",

            runtime=_lambda.Runtime.PYTHON_3_12,

            handler="handler.lambda_handler",

            code=_lambda.Code.from_asset(
                "lambda/orchestrator_response"
            ),

            timeout=Duration.seconds(60),

            memory_size=256,

            environment={
                "BEDROCK_MODEL_ID": "us.amazon.nova-2-lite-v1:0",
                "AWS_REGION_NAME": self.region,
            },

            description=(
                "Builds the final OmniOps multi-agent response "
                "and generates AI insights using Amazon Nova 2 Lite."
            ),
        )

        # ============================================================
        # 6. BEDROCK PERMISSIONS
        # ============================================================

        response_builder_fn.add_to_role_policy(
            iam.PolicyStatement(
                effect=iam.Effect.ALLOW,

                actions=[
                    "bedrock:InvokeModel",
                    "bedrock:Converse",
                ],

                resources=[
                    "*",
                ],
            )
        )

        # ============================================================
        # 7. FINAL RESPONSE BUILDER TASK
        # ============================================================

        build_final_response = tasks.LambdaInvoke(
            self,
            "Step4_BuildAgentResponse",

            lambda_function=response_builder_fn,

            # IMPORTANT:
            # Do NOT set an explicit `payload` here. When combined with
            # payload_response_only=True, CDK has a known bug where the
            # JsonPath given to `payload` is never resolved — the literal
            # path string (e.g. "$") gets sent as the Lambda event instead
            # of the resolved state object. See:
            #   https://github.com/aws/aws-cdk/issues/23996
            #   https://github.com/aws/aws-cdk/issues/22390
            #
            # Leaving `payload` unset causes the entire current
            # orchestration state to be sent as input automatically,
            # which is exactly what we want here.

            # Store the final AI response.
            result_path="$.agent_response",

            # Only return Lambda payload instead of Lambda metadata.
            payload_response_only=True,
        )

        # ============================================================
        # 8. COMPLETE ORCHESTRATION
        # ============================================================

        definition = (
            seed_metrics
            .next(step1_secure_architect)
            .next(step2_accountant)
            .next(step3_fire_fighter)
            .next(build_final_response)
        )

        # ============================================================
        # 9. STEP FUNCTIONS STATE MACHINE
        # ============================================================

        state_machine = sfn.StateMachine(
            self,
            "OmniOpsOrchestratorStateMachine",

            definition_body=sfn.DefinitionBody.from_chainable(
                definition
            ),

            timeout=Duration.minutes(30),

            tracing_enabled=True,
        )

        # ============================================================
        # 10. EVENTBRIDGE TRIGGER
        # ============================================================

        rule = events.Rule(
            self,
            "NewWorkloadRequestRule",

            event_pattern=events.EventPattern(
                source=[
                    "omniops.demo",
                ],

                detail_type=[
                    "NewWorkloadRequest",
                ],
            ),
        )

        rule.add_target(
            targets.SfnStateMachine(
                state_machine
            )
        )

        # ============================================================
        # 11. EXPOSE RESOURCES
        # ============================================================

        self.state_machine = state_machine

        self.response_builder_fn = response_builder_fn