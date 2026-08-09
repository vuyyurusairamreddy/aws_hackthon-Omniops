#!/usr/bin/env python3
import os
import aws_cdk as cdk

from omniops.data_stack import DataStack
from omniops.secure_architect_stack import SecureArchitectStack
from omniops.accountant_stack import AccountantStack
from omniops.fire_fighter_stack import FireFighterStack
from omniops.orchestrator_stack import OrchestratorStack
from omniops.dashboard_stack import DashboardStack

app = cdk.App()

env = cdk.Environment(
    account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
    region=os.environ.get("CDK_DEFAULT_REGION", "us-east-1"),
)

# Shared reports table — created first, passed into every agent stack and
# the dashboard so they all read/write the same feed.
data_stack = DataStack(app, "OmniOpsDataStack", env=env)

secure_architect = SecureArchitectStack(
    app, "OmniOpsSecureArchitectStack",
    reports_table=data_stack.reports_table,
    env=env,
)
accountant = AccountantStack(
    app, "OmniOpsAccountantStack",
    reports_table=data_stack.reports_table,
    env=env,
)
fire_fighter = FireFighterStack(
    app, "OmniOpsFireFighterStack",
    reports_table=data_stack.reports_table,
    env=env,
)

# Orchestrator depends on the Lambda ARNs from the three agent stacks
orchestrator = OrchestratorStack(
    app,
    "OmniOpsOrchestratorStack",
    secure_architect_fn=secure_architect.agent_function,
    metrics_seeder_fn=accountant.metrics_seeder_function,
    accountant_fn=accountant.rightsizing_function,
    fire_fighter_state_machine=fire_fighter.state_machine,
    env=env,
)

dashboard = DashboardStack(
    app,
    "OmniOpsDashboardStack",
    reports_table=data_stack.reports_table,
    orchestrator_state_machine=orchestrator.state_machine,
    env=env,
)


app.synth()
