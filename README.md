# Project OmniOps — Prototype (CDK / Python)

. Every stack is destroy-friendly — don't
leave anything running between work sessions. AWS-native only: no
non-AWS services or frameworks anywhere in this project (dashboard
included — no Streamlit, no third-party hosting).

## Structure

```
omniops/
  app.py                        # CDK app entry — wires up all stacks
  omniops/
    data_stack.py                # Shared DynamoDB reports table
    secure_architect_stack.py    # Stage 1: guardrails + Bedrock compliance agent
    accountant_stack.py          # Stage 2: rightsizing + Bedrock FinOps agent
    fire_fighter_stack.py        # Stage 3: disaster recovery agent + Step Functions
    orchestrator_stack.py        # Orchestrator stack module (currently expected to wire the multi-agent workflow)
    dashboard_stack.py           # API Gateway + Lambda + S3 static dashboard
  lambda/
    secure_architect/handler.py
    accountant/metrics_seeder.py
    accountant/rightsizing_handler.py
    fire_fighter/rto_handler.py
    orchestrator_response/handler.py # multi-agent response builder
    dashboard_api/get_reports.py     # dashboard's data API
    dashboard_api/chat.py           # read-only Bedrock Operations Copilot
    bedrock_agent/agent_helper.py    # shared Bedrock invoke helper + tokenomics tracking
  dashboard/
    index.html / style.css / main.js # AWS-themed CloudFront dashboard, polls the API every 5s
```

Every agent Lambda writes its decision to one shared DynamoDB table
(`OmniOpsReports`, created in `DataStack`). The dashboard reads from that
same table — that's the whole data path, no separate database per agent.

## Tokenomics — how it's tracked

`agent_helper.invoke_agent()` captures input/output token counts from every
Bedrock response and calculates an estimated USD cost using a pricing table
in that file. Every agent decision written to DynamoDB includes a
`_tokenomics` block. The dashboard sums these live into a running token/cost
counter — this is what makes your tokenomics story visible on screen during
the demo, not just a claim in the pitch.

Default model: **Claude Haiku 4.5** (`anthropic.claude-haiku-4-5-20251001-v1:0`). Claude 3.5 Haiku reached EOL on June 19, 2026, so the project no longer defaults to that retired model. Claude Haiku 4.5 is the current lightweight Bedrock choice for fast reasoning and agent-style workloads. Change `BEDROCK_MODEL_ID` env var per-stack if
you want to show model tiering (e.g. Nova Micro for simple checks, Haiku
for reasoning-heavy ones) — update the `PRICE_PER_1K` table in
`agent_helper.py` to match whatever you switch to.

## Setup (one time)

```bash
python3 -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
npm install -g aws-cdk          # if you don't already have the CDK CLI
cdk bootstrap                   # only needed once per account/region
```

Set your region to one with Bedrock model access (us-east-1 recommended):
```bash
export CDK_DEFAULT_REGION=us-east-1
```

Request access to **Claude Haiku 4.5** (or switch to **Amazon Nova Micro** for lower-cost classification) in the Bedrock console before deploying — model access approval
isn't always instant, so do this first.

## Build order (deploy → test → destroy)

```bash
# 1. Shared data table — everything else depends on this
cdk deploy OmniOpsDataStack

# 2. Agents — deploy and smoke-test each independently
cdk deploy OmniOpsSecureArchitectStack
cdk deploy OmniOpsAccountantStack
cdk deploy OmniOpsFireFighterStack

# 3. Orchestrator — chains all three via Step Functions
cdk deploy OmniOpsOrchestratorStack

# 4. Dashboard — reads whatever's in the table so far
cdk deploy OmniOpsDashboardStack
```

Grab the dashboard URL from the `DashboardUrl` output and open it — it'll
show "waiting for agent activity" until you invoke an agent at least once.

For a full rehearsal:
```bash
cdk deploy --all
# trigger the orchestrator / invoke agents manually, watch the dashboard update
cdk destroy --all    # do this every time, no exceptions
```

## Quick manual test (Accountant only)

```bash
aws lambda invoke --function-name <MetricsSeederFunction from output> seed_out.json
aws lambda invoke --function-name <RightsizingFunction from output> agent_out.json
cat agent_out.json
```
Then refresh the dashboard URL — the decision should appear in the feed
within ~5 seconds, and the tokenomics/savings counters should update.

## Cost discipline checklist

- [ ] AWS Budget alert set at $10 / $25 / $40
- [ ] Single region only (no cross-region traffic)
- [ ] No NAT Gateway anywhere (Fire Fighter's VPC and the Accountant
      workload are public-subnet-only by default to avoid the ~$0.045/hr
      NAT charge)
- [ ] `cdk destroy --all` run after every test session — never left running
      overnight
- [ ] Bedrock calls use Haiku/Nova Micro, not Sonnet, unless you
      deliberately want to show a cost/quality tradeoff on the dashboard

## What was verified before this zip was built

- `cdk synth` run successfully against all 6 stacks (Data, Secure Architect,
  Accountant, Fire Fighter, Orchestrator, Dashboard) — no construct errors,
  no circular dependencies
- Confirmed exactly one DynamoDB table exists across the whole app (shared
  correctly, not duplicated per stack)
- Fixed a real bug: `rightsizing_handler.py` was writing raw Python floats
  to DynamoDB, which boto3's resource API rejects at runtime — now routed
  through a `to_dynamo_safe()` Decimal conversion in `agent_helper.py`
- Added the same DynamoDB write pattern to Secure Architect and Fire
  Fighter, which previously discarded their results after each Lambda run


## Award-demo hardening included in this revision

- Fire Fighter now demonstrates a controlled regional disaster using DynamoDB Global Tables instead of EC2/FIS. The Lambda simulates primary-region unavailability in demo mode, verifies the DR replica in `us-west-2`, and writes evidence to `OmniOpsReports` for the dashboard.
- Accountant orchestration now seeds controlled CloudWatch demo telemetry before the rightsizing decision, so a clean end-to-end rehearsal is deterministic.
- FinOps savings are labeled **projected monthly run-rate** and the dashboard deduplicates repeated evaluations of the same workload instead of summing the same resource multiple times.
- Security KPIs use actual AWS Config compliant/non-compliant resource counts instead of a hand-written risk-to-percentage mapping.
- Dashboard hosting is now **private S3 + CloudFront Origin Access Control**; S3 is not publicly readable.
- The dashboard assistant is now a real **read-only Bedrock Operations Copilot** backed by the latest DynamoDB reports; it no longer pretends pattern-matched answers are AI.
- Default Bedrock model updated to active Claude Haiku 4.5 because Claude 3.5 Haiku reached EOL on June 19, 2026.
- All demo claims distinguish measured results from illustrative assumptions.
