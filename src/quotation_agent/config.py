"""Runtime configuration and commercial policy constants."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    execution_mode: str = os.getenv("EXECUTION_MODE", "local").strip().lower()
    aws_region: str = os.getenv("AWS_REGION", "ap-southeast-1").strip()
    data_residency_region: str = os.getenv("DATA_RESIDENCY_REGION", "ap-southeast-5").strip()
    bedrock_model_id: str = os.getenv("BEDROCK_MODEL_ID", "amazon.nova-lite-v1:0").strip()

    agentcore_gateway_target: str = os.getenv("AGENTCORE_GATEWAY_TARGET", "").strip()
    agentcore_gateway_url: str = os.getenv("AGENTCORE_GATEWAY_URL", "").strip()
    agentcore_memory_id: str = os.getenv("AGENTCORE_MEMORY_ID", "").strip()
    agentcore_runtime_arn: str = os.getenv("AGENTCORE_RUNTIME_ARN", "").strip()

    target_gross_margin: float = float(os.getenv("TARGET_GROSS_MARGIN", "0.25"))
    high_value_approval_threshold_myr: float = float(
        os.getenv("HIGH_VALUE_APPROVAL_THRESHOLD_MYR", "50000.0")
    )
    local_memory_path: str = os.getenv("LOCAL_MEMORY_PATH", ".data/memory_store.json")
    pi_ssh_host: str = os.getenv("PI_SSH_HOST", "").strip()
    pi_ssh_key: str = os.getenv("PI_SSH_KEY", "").strip()
    pi_model: str = os.getenv("PI_MODEL", "").strip()


def get_settings() -> Settings:
    return Settings(
        execution_mode=os.getenv("EXECUTION_MODE", "local").strip().lower(),
        aws_region=os.getenv("AWS_REGION", "ap-southeast-1").strip(),
        data_residency_region=os.getenv("DATA_RESIDENCY_REGION", "ap-southeast-5").strip(),
        bedrock_model_id=os.getenv("BEDROCK_MODEL_ID", "amazon.nova-lite-v1:0").strip(),
        agentcore_gateway_target=os.getenv("AGENTCORE_GATEWAY_TARGET", "").strip(),
        agentcore_gateway_url=os.getenv("AGENTCORE_GATEWAY_URL", "").strip(),
        agentcore_memory_id=os.getenv("AGENTCORE_MEMORY_ID", "").strip(),
        agentcore_runtime_arn=os.getenv("AGENTCORE_RUNTIME_ARN", "").strip(),
        target_gross_margin=float(os.getenv("TARGET_GROSS_MARGIN", "0.25")),
        high_value_approval_threshold_myr=float(
            os.getenv("HIGH_VALUE_APPROVAL_THRESHOLD_MYR", "50000.0")
        ),
        local_memory_path=os.getenv("LOCAL_MEMORY_PATH", ".data/memory_store.json"),
        pi_ssh_host=os.getenv("PI_SSH_HOST", "").strip(),
        pi_ssh_key=os.getenv("PI_SSH_KEY", "").strip(),
        pi_model=os.getenv("PI_MODEL", "").strip(),
    )
