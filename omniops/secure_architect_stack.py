from aws_cdk import (
    Stack,
    Duration,
    RemovalPolicy,
    CfnOutput,
    CustomResource,
    aws_lambda as _lambda,
    aws_iam as iam,
    aws_config as config,
    aws_cloudtrail as cloudtrail,
    aws_s3 as s3,
    aws_dynamodb as dynamodb,
)
from constructs import Construct


class SecureArchitectStack(Stack):
    """
    OmniOps Secure Architect

    Closed-loop AWS security posture architecture:

        AWS Config
            |
            v
        Compliance Finding
            |
            v
        Secure Architect Agent
            |
            v
        Bedrock Reasoning
            |
            v
        Deterministic Safety Guardrail
            |
            v
        Bounded S3 Remediation
            |
            v
        Verification
            |
            v
        DynamoDB Evidence

    AWS Config lifecycle is handled by a dedicated
    Python Lambda-backed CloudFormation custom resource.

    Bootstrap order:

        1. PutConfigurationRecorder
        2. PutDeliveryChannel
        3. StartConfigurationRecorder
        4. Verify recording
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        reports_table: dynamodb.Table,
        **kwargs,
    ):
        super().__init__(scope, construct_id, **kwargs)

        self.reports_table = reports_table

        # =========================================================
        # 1. INTENTIONALLY IMPERFECT DEMO BUCKET
        # =========================================================

        self.demo_data_bucket = s3.Bucket(
            self,
            "DemoWorkloadDataBucket",
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            block_public_access=s3.BlockPublicAccess(
                block_public_acls=False,
                block_public_policy=False,
                ignore_public_acls=False,
                restrict_public_buckets=False,
            ),
        )

        # =========================================================
        # 2. CLOUDTRAIL
        # =========================================================

        trail_bucket = s3.Bucket(
            self,
            "TrailBucket",
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
        )

        cloudtrail.Trail(
            self,
            "OmniOpsTrail",
            bucket=trail_bucket,
            is_multi_region_trail=False,
        )

        # =========================================================
        # 3. AWS CONFIG DELIVERY BUCKET
        # =========================================================

        config_bucket = s3.Bucket(
            self,
            "ConfigDeliveryBucket",
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
        )

        # AWS Config bucket validation permissions.
        config_bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="AWSConfigBucketPermissionsCheck",
                effect=iam.Effect.ALLOW,
                principals=[
                    iam.ServicePrincipal("config.amazonaws.com")
                ],
                actions=[
                    "s3:GetBucketAcl",
                    "s3:ListBucket",
                ],
                resources=[
                    config_bucket.bucket_arn,
                ],
                conditions={
                    "StringEquals": {
                        "AWS:SourceAccount": self.account,
                    },
                },
            )
        )

        # AWS Config delivery permissions.
        config_bucket.add_to_resource_policy(
            iam.PolicyStatement(
                sid="AWSConfigBucketDelivery",
                effect=iam.Effect.ALLOW,
                principals=[
                    iam.ServicePrincipal("config.amazonaws.com")
                ],
                actions=[
                    "s3:PutObject",
                ],
                resources=[
                    (
                        f"{config_bucket.bucket_arn}/"
                        f"AWSLogs/{self.account}/Config/*"
                    ),
                ],
                conditions={
                    "StringEquals": {
                        "AWS:SourceAccount": self.account,
                    },
                    "ArnLike": {
                        "AWS:SourceArn": (
                            f"arn:aws:config:{self.region}:"
                            f"{self.account}:*"
                        ),
                    },
                },
            )
        )

        # =========================================================
        # 4. AWS CONFIG SERVICE ROLE
        # =========================================================

        config_role = iam.Role(
            self,
            "ConfigRecorderRole",
            assumed_by=iam.ServicePrincipal(
                "config.amazonaws.com"
            ),
            description=(
                "Allows AWS Config to record resource "
                "configuration for OmniOps."
            ),
        )

        config_role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AWS_ConfigRole"
            )
        )

        # =========================================================
        # 5. CONFIG BOOTSTRAP LAMBDA ROLE
        # =========================================================

        bootstrap_role = iam.Role(
            self,
            "ConfigBootstrapRole",
            assumed_by=iam.ServicePrincipal(
                "lambda.amazonaws.com"
            ),
            description=(
                "Least-privilege role used to bootstrap "
                "AWS Config for OmniOps."
            ),
        )

        bootstrap_role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AWSLambdaBasicExecutionRole"
            )
        )

        bootstrap_role.add_to_policy(
            iam.PolicyStatement(
                sid="ConfigBootstrapPermissions",
                effect=iam.Effect.ALLOW,
                actions=[
                    "config:PutConfigurationRecorder",
                    "config:DescribeConfigurationRecorders",
                    "config:DescribeConfigurationRecorderStatus",
                    "config:PutDeliveryChannel",
                    "config:DescribeDeliveryChannels",
                    "config:StartConfigurationRecorder",
                    "config:StopConfigurationRecorder",
                    "config:DeleteConfigurationRecorder",
                    "config:DeleteDeliveryChannel",
                ],
                resources=["*"],
            )
        )

        bootstrap_role.add_to_policy(
            iam.PolicyStatement(
                sid="AllowPassConfigRecorderRole",
                effect=iam.Effect.ALLOW,
                actions=[
                    "iam:PassRole",
                ],
                resources=[
                    config_role.role_arn,
                ],
            )
        )

        # =========================================================
        # 6. CONFIG BOOTSTRAP LAMBDA
        # =========================================================

        bootstrap_code = r'''
import json
import logging
import time
import urllib.request

import boto3


logger = logging.getLogger()
logger.setLevel(logging.INFO)

config_client = boto3.client("config")


def send_response(
    event,
    context,
    response_status,
    response_data,
    physical_resource_id,
    reason=None,
):
    """
    Send CloudFormation custom-resource response.
    """

    response_url = event["ResponseURL"]

    response_body = {
        "Status": response_status,
        "Reason": (
            reason
            or f"See CloudWatch logs: {context.log_stream_name}"
        ),
        "PhysicalResourceId": physical_resource_id,
        "StackId": event["StackId"],
        "RequestId": event["RequestId"],
        "LogicalResourceId": event["LogicalResourceId"],
        "NoEcho": False,
        "Data": response_data or {},
    }

    body = json.dumps(response_body).encode("utf-8")

    request = urllib.request.Request(
        response_url,
        data=body,
        method="PUT",
        headers={
            "content-type": "",
            "content-length": str(len(body)),
        },
    )

    with urllib.request.urlopen(
        request,
        timeout=30,
    ) as response:

        logger.info(
            "CloudFormation response status: %s",
            response.status,
        )


def get_recording_status():
    """
    Return True when the default AWS Config recorder
    is actively recording.
    """

    try:

        response = (
            config_client
            .describe_configuration_recorder_status(
                ConfigurationRecorderNames=["default"]
            )
        )

        statuses = response.get(
            "ConfigurationRecordersStatus",
            [],
        )

        if not statuses:
            return False

        return bool(
            statuses[0].get(
                "recording",
                False,
            )
        )

    except Exception as exc:

        logger.warning(
            "Unable to read recorder status: %s",
            exc,
        )

        return False


def wait_for_recording(
    max_attempts=10,
    delay_seconds=3,
):
    """
    AWS Config can take several seconds to become active.
    """

    for attempt in range(
        1,
        max_attempts + 1,
    ):

        recording = get_recording_status()

        logger.info(
            "Recorder verification attempt %s/%s: recording=%s",
            attempt,
            max_attempts,
            recording,
        )

        if recording:
            return True

        if attempt < max_attempts:
            time.sleep(delay_seconds)

    return False


def delete_config_resources():

    # ---------------------------------------------------------
    # STOP RECORDER
    # ---------------------------------------------------------

    logger.info(
        "Stopping AWS Config recorder."
    )

    try:

        config_client.stop_configuration_recorder(
            ConfigurationRecorderName="default"
        )

    except config_client.exceptions.NoSuchConfigurationRecorderException:

        logger.info(
            "Configuration recorder does not exist."
        )

    except Exception as exc:

        logger.warning(
            "Stop recorder skipped: %s",
            exc,
        )

    # ---------------------------------------------------------
    # DELETE DELIVERY CHANNEL
    # ---------------------------------------------------------

    logger.info(
        "Deleting AWS Config delivery channel."
    )

    try:

        config_client.delete_delivery_channel(
            DeliveryChannelName="default"
        )

    except config_client.exceptions.NoSuchDeliveryChannelException:

        logger.info(
            "Delivery channel does not exist."
        )

    except Exception as exc:

        logger.warning(
            "Delete delivery channel skipped: %s",
            exc,
        )

    # ---------------------------------------------------------
    # DELETE RECORDER
    # ---------------------------------------------------------

    logger.info(
        "Deleting AWS Config recorder."
    )

    try:

        config_client.delete_configuration_recorder(
            ConfigurationRecorderName="default"
        )

    except config_client.exceptions.NoSuchConfigurationRecorderException:

        logger.info(
            "Configuration recorder does not exist."
        )

    except Exception as exc:

        logger.warning(
            "Delete recorder skipped: %s",
            exc,
        )


def handler(event, context):

    logger.info(
        "Received event: %s",
        json.dumps(event),
    )

    request_type = event["RequestType"]

    properties = event.get(
        "ResourceProperties",
        {},
    )

    bucket_name = properties.get(
        "ConfigBucketName"
    )

    role_arn = properties.get(
        "ConfigRoleArn"
    )

    physical_id = "OmniOpsConfigBootstrap"

    logger.info(
        "Request type: %s",
        request_type,
    )

    logger.info(
        "Config bucket: %s",
        bucket_name,
    )

    logger.info(
        "Config role: %s",
        role_arn,
    )

    # =========================================================
    # CREATE / UPDATE
    # =========================================================

    if request_type in (
        "Create",
        "Update",
    ):

        try:

            # -------------------------------------------------
            # STEP 1
            # CONFIGURATION RECORDER
            # -------------------------------------------------

            logger.info(
                "STEP 1: Creating/updating "
                "AWS Config configuration recorder."
            )

            config_client.put_configuration_recorder(
                ConfigurationRecorder={
                    "name": "default",
                    "roleARN": role_arn,
                    "recordingGroup": {
                        "allSupported": False,
                        "includeGlobalResourceTypes": False,
                        "resourceTypes": [
                            "AWS::S3::Bucket",
                            "AWS::CloudTrail::Trail",
                            "AWS::Lambda::Function",
                        ],
                    },
                    "recordingMode": {
                        "recordingFrequency": "CONTINUOUS",
                    },
                }
            )

            logger.info(
                "Configuration recorder created/updated."
            )

            # -------------------------------------------------
            # STEP 2
            # DELIVERY CHANNEL
            # -------------------------------------------------

            logger.info(
                "STEP 2: Creating/updating "
                "AWS Config delivery channel."
            )

            config_client.put_delivery_channel(
                DeliveryChannel={
                    "name": "default",
                    "s3BucketName": bucket_name,
                }
            )

            logger.info(
                "Delivery channel created/updated."
            )

            # -------------------------------------------------
            # STEP 3
            # START RECORDER
            # -------------------------------------------------

            logger.info(
                "STEP 3: Starting AWS Config recorder."
            )

            config_client.start_configuration_recorder(
                ConfigurationRecorderName="default"
            )

            logger.info(
                "Start request completed."
            )

            # -------------------------------------------------
            # STEP 4
            # VERIFY
            # -------------------------------------------------

            logger.info(
                "STEP 4: Verifying recorder state."
            )

            recording = wait_for_recording(
                max_attempts=10,
                delay_seconds=3,
            )

            if not recording:

                raise RuntimeError(
                    "AWS Config recorder did not become "
                    "active after 30 seconds."
                )

            logger.info(
                "AWS Config recorder is ACTIVE."
            )

            # -------------------------------------------------
            # STEP 5
            # SUCCESS
            # -------------------------------------------------

            send_response(
                event,
                context,
                "SUCCESS",
                {
                    "RecorderName": "default",
                    "Recording": "true",
                    "ConfigBucket": bucket_name,
                },
                physical_id,
            )

            return

        except Exception as exc:

            logger.exception(
                "AWS Config bootstrap failed."
            )

            send_response(
                event,
                context,
                "FAILED",
                {
                    "Error": str(exc),
                },
                physical_id,
                reason=str(exc),
            )

            return

    # =========================================================
    # DELETE
    # =========================================================

    if request_type == "Delete":

        try:

            delete_config_resources()

            send_response(
                event,
                context,
                "SUCCESS",
                {
                    "Message": (
                        "AWS Config resources "
                        "cleaned up."
                    )
                },
                physical_id,
            )

            return

        except Exception as exc:

            logger.exception(
                "AWS Config cleanup encountered an error."
            )

            # Cleanup is intentionally idempotent.
            # Do not block CloudFormation deletion
            # because a resource is already absent.

            send_response(
                event,
                context,
                "SUCCESS",
                {
                    "Message": (
                        "Cleanup completed."
                    ),
                    "CleanupWarning": str(exc),
                },
                physical_id,
            )

            return
'''

        bootstrap_function = _lambda.Function(
            self,
            "ConfigBootstrapFunction",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="index.handler",
            code=_lambda.InlineCode(
                bootstrap_code
            ),
            role=bootstrap_role,
            timeout=Duration.minutes(2),
            description=(
                "Bootstraps AWS Config recorder, "
                "delivery channel and recording state."
            ),
        )

        # =========================================================
        # 7. CLOUDFORMATION CUSTOM RESOURCE
        # =========================================================
        #
        # IMPORTANT:
        #
        # CustomResource comes from aws_cdk.
        # It is NOT part of aws_lambda.
        #

        config_bootstrap = CustomResource(
            self,
            "OmniOpsConfigBootstrap",
            service_token=(
                bootstrap_function.function_arn
            ),
            properties={
                "ConfigRoleArn": (
                    config_role.role_arn
                ),
                "ConfigBucketName": (
                    config_bucket.bucket_name
                ),
            },
        )

        # Ensure the service role exists.
        config_bootstrap.node.add_dependency(
            config_role
        )

        # Ensure bootstrap Lambda role exists.
        config_bootstrap.node.add_dependency(
            bootstrap_role
        )

        # Ensure delivery bucket exists.
        config_bootstrap.node.add_dependency(
            config_bucket
        )

        # Ensure the bootstrap Lambda exists.
        config_bootstrap.node.add_dependency(
            bootstrap_function
        )

        # =========================================================
        # 8. AWS CONFIG RULE — ROOT MFA
        # =========================================================

        root_mfa_rule = config.ManagedRule(
            self,
            "RootAccountMfaEnabled",
            identifier=(
                config.ManagedRuleIdentifiers
                .ROOT_ACCOUNT_MFA_ENABLED
            ),
            config_rule_name=(
                "omniops-root-account-mfa-enabled"
            ),
            description=(
                "Checks whether MFA is enabled "
                "for the AWS root account."
            ),
        )

        # =========================================================
        # 9. AWS CONFIG RULE — S3 PUBLIC READ
        # =========================================================

        s3_public_rule = config.ManagedRule(
            self,
            "S3BucketPublicReadProhibited",
            identifier=(
                config.ManagedRuleIdentifiers
                .S3_BUCKET_PUBLIC_READ_PROHIBITED
            ),
            config_rule_name=(
                "omniops-s3-public-read-prohibited"
            ),
            description=(
                "Checks whether S3 buckets "
                "allow public read access."
            ),
        )

        # Config rules are created after the recorder has
        # successfully started.

        root_mfa_rule.node.add_dependency(
            config_bootstrap
        )

        s3_public_rule.node.add_dependency(
            config_bootstrap
        )

        # =========================================================
        # 10. BASELINE IAM ROLE
        # =========================================================

        iam.Role(
            self,
            "OmniOpsBaselineRole",
            assumed_by=iam.ServicePrincipal(
                "lambda.amazonaws.com"
            ),
            description=(
                "Represents the IAM security baseline "
                "applied to new workloads."
            ),
        )

        # =========================================================
        # 11. SECURE ARCHITECT AGENT ROLE
        # =========================================================

        agent_role = iam.Role(
            self,
            "SecureArchitectAgentRole",
            assumed_by=iam.ServicePrincipal(
                "lambda.amazonaws.com"
            ),
            description=(
                "Least-privilege execution role for "
                "the OmniOps Secure Architect agent."
            ),
        )

        agent_role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AWSLambdaBasicExecutionRole"
            )
        )

        # ---------------------------------------------------------
        # BEDROCK
        # ---------------------------------------------------------

        agent_role.add_to_policy(
            iam.PolicyStatement(
                sid="BedrockReasoning",
                effect=iam.Effect.ALLOW,
                actions=[
                    "bedrock:InvokeModel",
                ],
                resources=["*"],
            )
        )

        # ---------------------------------------------------------
        # AWS CONFIG READ
        # ---------------------------------------------------------

        agent_role.add_to_policy(
            iam.PolicyStatement(
                sid="ConfigReadOnly",
                effect=iam.Effect.ALLOW,
                actions=[
                    "config:GetComplianceDetailsByConfigRule",
                    "config:GetComplianceSummaryByConfigRule",
                    "config:GetResourceConfigHistory",
                    "config:DescribeConfigRules",
                    "config:DescribeConfigurationRecorders",
                    "config:DescribeConfigurationRecorderStatus",
                ],
                resources=["*"],
            )
        )

        # ---------------------------------------------------------
        # BOUNDED S3 REMEDIATION
        # ---------------------------------------------------------
        #
        # The agent can only modify the intentionally
        # imperfect demo bucket.
        #

        agent_role.add_to_policy(
            iam.PolicyStatement(
                sid="BoundedS3Remediation",
                effect=iam.Effect.ALLOW,
                actions=[
                    "s3:GetBucketPublicAccessBlock",
                    "s3:PutBucketPublicAccessBlock",
                ],
                resources=[
                    self.demo_data_bucket.bucket_arn
                ],
            )
        )

        # ---------------------------------------------------------
        # DYNAMODB EVIDENCE
        # ---------------------------------------------------------

        self.reports_table.grant_write_data(
            agent_role
        )

        # =========================================================
        # 12. SECURE ARCHITECT AGENT LAMBDA
        # =========================================================

        self.agent_function = _lambda.Function(
            self,
            "SecureArchitectAgentFunction",
            runtime=_lambda.Runtime.PYTHON_3_12,
            handler="handler.handler",
            code=_lambda.Code.from_asset(
                "lambda/secure_architect"
            ),
            role=agent_role,
            timeout=Duration.seconds(60),
            environment={
                "REPORTS_TABLE": (
                    self.reports_table.table_name
                ),
                "DEMO_BUCKET_NAME": (
                    self.demo_data_bucket.bucket_name
                ),
                "CONFIG_RULE_NAME": (
                    "omniops-s3-public-read-prohibited"
                ),
                "REMEDIATION_MODE": "BOUNDED",
                "MAX_REMEDIATIONS_PER_RUN": "1",
            },
        )

        # =========================================================
        # 13. OUTPUTS
        # =========================================================

        CfnOutput(
            self,
            "DemoBucketName",
            value=self.demo_data_bucket.bucket_name,
            description=(
                "Intentionally imperfect demo bucket "
                "used by Secure Architect."
            ),
        )

        CfnOutput(
            self,
            "ConfigBucketName",
            value=config_bucket.bucket_name,
            description=(
                "AWS Config delivery bucket."
            ),
        )

        CfnOutput(
            self,
            "ConfigBootstrapFunctionName",
            value=(
                bootstrap_function.function_name
            ),
            description=(
                "Lambda used to bootstrap AWS Config."
            ),
        )

        CfnOutput(
            self,
            "SecureArchitectAgentFunctionName",
            value=(
                self.agent_function.function_name
            ),
            description=(
                "Secure Architect agent Lambda."
            ),
        )

        CfnOutput(
            self,
            "S3SecurityRuleName",
            value=(
                "omniops-s3-public-read-prohibited"
            ),
            description=(
                "AWS Config managed rule used "
                "by Secure Architect."
            ),
        )

        CfnOutput(
            self,
            "ConfigRecorderName",
            value="default",
            description=(
                "AWS Config customer-managed "
                "configuration recorder."
            ),
        )