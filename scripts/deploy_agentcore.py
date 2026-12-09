"""Print a runnable Bash deployment plan. Run from the repository root.

--dry-run is offline. Save its stdout and run it with Bash to provision.
--check performs the account preflight, including one billable one-token
Converse request. Without flags, check access and then print the plan.
Provisioning requires AWS CLI v2, Docker Buildx, and permission to deploy
CloudFormation, IAM roles, ECR, AgentCore, S3 and Secrets Manager resources.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from shlex import quote

import boto3
from botocore.exceptions import BotoCoreError, ClientError

REGION = "ap-southeast-1"
DATA_REGION = "ap-southeast-5"
MODEL = "apac.amazon.nova-lite-v1:0"
ROOT = Path(__file__).resolve().parents[1]


def check_access() -> None:
    session = boto3.Session(region_name=REGION)
    account = session.client("sts").get_caller_identity()["Account"]
    control = session.client("bedrock-agentcore-control")
    control.list_memories(maxResults=1)
    control.list_gateways(maxResults=1)
    control.list_agent_runtimes(maxResults=1)
    for region, template in [(REGION, "agentcore.yaml"), (DATA_REGION, "agentcore-data.yaml")]:
        session.client("cloudformation", region_name=region).validate_template(
            TemplateBody=(ROOT / "scripts" / template).read_text()
        )
    # Metadata access alone cannot verify InvokeModel or the profile's destination-region policies.
    session.client("bedrock-runtime").converse(
        modelId=MODEL,
        messages=[{"role": "user", "content": [{"text": "Reply OK."}]}],
        inferenceConfig={"maxTokens": 1},
    )
    print(f"Account {account}: AgentCore discovery, template validation and Bedrock Converse passed.", file=sys.stderr)


def plan(*, include_check: bool) -> str:
    script = f"""#!/usr/bin/env bash
set -euo pipefail
cd {quote(str(ROOT))}
"""
    if include_check:
        script += f"{quote(sys.executable)} scripts/deploy_agentcore.py --check\n"
    return script + f"""
export AWS_PAGER=""
region={REGION}
data_region={DATA_REGION}
repository=axrail-quotation
account=$(aws sts get-caller-identity --query Account --output text --region "$region")
registry="$account.dkr.ecr.$region.amazonaws.com"

# Bootstrap the image repository. Propagate authorization and network failures.
existing=$(aws ecr describe-repositories --region "$region" --query "repositories[?repositoryName=='$repository'].repositoryName" --output text)
if [[ -z "$existing" ]]; then
  aws ecr create-repository --region "$region" --repository-name "$repository" --image-tag-mutability IMMUTABLE
fi
aws ecr get-login-password --region "$region" | docker login --username AWS --password-stdin "$registry"
tag=$({quote(sys.executable)} -c 'from uuid import uuid4; print(uuid4().hex)')
for target in gateway runtime; do
  docker buildx build --platform linux/arm64 --provenance=false --target "$target" --push -t "$registry/$repository:$target-$tag" .
done

# Keep the regional customer store and its stable reference key across stack updates.
aws cloudformation deploy --region "$data_region" --stack-name quotation-data --template-file scripts/agentcore-data.yaml --no-fail-on-empty-changeset
data_output() {{
  aws cloudformation describe-stacks --region "$data_region" --stack-name quotation-data --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" --output text
}}
bucket=$(data_output Bucket)
secret=$(data_output ReferenceKeyArn)

aws cloudformation deploy --region "$region" --stack-name quotation-agentcore --template-file scripts/agentcore.yaml \\
  --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset --parameter-overrides \\
  RuntimeImage="$registry/$repository:runtime-$tag" GatewayImage="$registry/$repository:gateway-$tag" \\
  RepositoryArn="arn:aws:ecr:$region:$account:repository/$repository" DataBucket="$bucket" ReferenceKeyArn="$secret" ModelId={MODEL}
aws cloudformation describe-stacks --region "$region" --stack-name quotation-agentcore --query 'Stacks[0].Outputs' --output table
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the deployment commands without contacting AWS")
    mode.add_argument("--check", action="store_true", help="only check access, including one billable Converse request")
    args = parser.parse_args()
    if not args.dry_run:
        try:
            check_access()
        except (BotoCoreError, ClientError) as exc:
            parser.exit(1, f"AWS preflight failed: {exc}\n")
    if not args.check:
        print(plan(include_check=args.dry_run), end="")


if __name__ == "__main__":
    main()
