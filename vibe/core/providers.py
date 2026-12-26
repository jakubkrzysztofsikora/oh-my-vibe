"""Model roles and provider registry — omp parity.

omp has 9 model roles and 60+ providers in three classes:
- Frontier APIs (OpenAI, Anthropic, Google, Mistral, xAI, DeepSeek...)
- Subscription coding plans (OAuth: Copilot, Claude Max, Codex...)
- Local OpenAI-compatible (Ollama, LM Studio, vLLM...)

Model roles:
    default, smol, slow, plan, commit, vision, task, advisor, tiny

This module provides:
- ``ModelRole``: the 9 canonical roles
- ``ProviderClass``: the 3 provider classes
- ``ProviderInfo``: metadata for a known provider
- ``KNOWN_PROVIDERS``: registry of omp-compatible providers
- ``DEFAULT_ROLE_MODELS``: default model mapping per role
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class ModelRole(Enum):
    """The 9 canonical model roles (omp parity)."""

    DEFAULT = "default"
    SMOL = "smol"
    SLOW = "slow"
    PLAN = "plan"
    COMMIT = "commit"
    VISION = "vision"
    TASK = "task"
    ADVISOR = "advisor"
    TINY = "tiny"

    @classmethod
    def all_roles(cls) -> list[str]:
        return [r.value for r in cls]


class ProviderClass(Enum):
    """Provider classification (omp parity)."""

    FRONTIER_API = "frontier_api"
    SUBSCRIPTION_OAUTH = "subscription_oauth"
    LOCAL_OPENAI_COMPAT = "local_openai_compat"


@dataclass
class ProviderInfo:
    """Metadata for a known provider."""

    id: str
    name: str
    provider_class: ProviderClass
    api_format: str  # "openai", "anthropic", "google", "mistral", "bedrock", "vertex", "openrouter"
    base_url: str | None = None
    env_var: str | None = None
    docs_url: str | None = None
    supports_oauth: bool = False
    supports_streaming: bool = True


# Known providers (omp parity — subset of omp's 60+).
KNOWN_PROVIDERS: list[ProviderInfo] = [
    # Frontier APIs
    ProviderInfo("mistral", "Mistral AI", ProviderClass.FRONTIER_API, "mistral",
                  "https://api.mistral.ai/v1", "MISTRAL_API_KEY",
                  "https://docs.mistral.ai"),
    ProviderInfo("openai", "OpenAI", ProviderClass.FRONTIER_API, "openai",
                  "https://api.openai.com/v1", "OPENAI_API_KEY",
                  "https://platform.openai.com/docs"),
    ProviderInfo("anthropic", "Anthropic", ProviderClass.FRONTIER_API, "anthropic",
                  "https://api.anthropic.com", "ANTHROPIC_API_KEY",
                  "https://docs.anthropic.com"),
    ProviderInfo("google", "Google AI", ProviderClass.FRONTIER_API, "google",
                  "https://generativelanguage.googleapis.com", "GOOGLE_API_KEY",
                  "https://ai.google.dev/docs"),
    ProviderInfo("xai", "xAI", ProviderClass.FRONTIER_API, "openai",
                  "https://api.x.ai/v1", "XAI_API_KEY",
                  "https://docs.x.ai"),
    ProviderInfo("deepseek", "DeepSeek", ProviderClass.FRONTIER_API, "openai",
                  "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY",
                  "https://platform.deepseek.com/docs"),
    ProviderInfo("groq", "Groq", ProviderClass.FRONTIER_API, "openai",
                  "https://api.groq.com/openai/v1", "GROQ_API_KEY",
                  "https://console.groq.com/docs"),
    ProviderInfo("together", "Together AI", ProviderClass.FRONTIER_API, "openai",
                  "https://api.together.xyz/v1", "TOGETHER_API_KEY",
                  "https://docs.together.ai"),
    ProviderInfo("fireworks", "Fireworks", ProviderClass.FRONTIER_API, "openai",
                  "https://api.fireworks.ai/inference/v1", "FIREWORKS_API_KEY",
                  "https://docs.fireworks.ai"),
    ProviderInfo("openrouter", "OpenRouter", ProviderClass.FRONTIER_API, "openrouter",
                  "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
                  "https://openrouter.ai/docs"),
    ProviderInfo("bedrock", "AWS Bedrock", ProviderClass.FRONTIER_API, "bedrock",
                  None, "AWS_ACCESS_KEY_ID",
                  "https://docs.aws.amazon.com/bedrock"),
    ProviderInfo("vertex", "Google Vertex AI", ProviderClass.FRONTIER_API, "vertex",
                  None, "GOOGLE_APPLICATION_CREDENTIALS",
                  "https://cloud.google.com/vertex-ai/docs"),
    # Subscription OAuth plans
    ProviderInfo("copilot", "GitHub Copilot", ProviderClass.SUBSCRIPTION_OAUTH, "openai",
                  None, None, "https://docs.github.com/copilot",
                  supports_oauth=True),
    ProviderInfo("claude-max", "Claude Max", ProviderClass.SUBSCRIPTION_OAUTH, "anthropic",
                  None, None, "https://claude.ai/max",
                  supports_oauth=True),
    ProviderInfo("codex", "OpenAI Codex", ProviderClass.SUBSCRIPTION_OAUTH, "openai",
                  None, None, "https://openai.com/codex",
                  supports_oauth=True),
    # Local OpenAI-compatible
    ProviderInfo("ollama", "Ollama", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:11434/v1", None,
                  "https://ollama.ai/docs"),
    ProviderInfo("lmstudio", "LM Studio", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:1234/v1", None,
                  "https://lmstudio.ai/docs"),
    ProviderInfo("vllm", "vLLM", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:8000/v1", None,
                  "https://docs.vllm.ai"),
    ProviderInfo("llamacpp", "llama.cpp", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:8080/v1", None,
                  "https://github.com/ggerganov/llama.cpp"),
    ProviderInfo("localai", "LocalAI", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:8080/v1", None,
                  "https://localai.io/docs"),
    # Additional frontier APIs
    ProviderInfo("cohere", "Cohere", ProviderClass.FRONTIER_API, "openai",
                  "https://api.cohere.ai/v1", "COHERE_API_KEY",
                  "https://docs.cohere.com"),
    ProviderInfo("mistral-codestral", "Codestral", ProviderClass.FRONTIER_API, "mistral",
                  "https://codestral.mistral.ai/v1", "MISTRAL_API_KEY",
                  "https://docs.mistral.ai/codestral"),
    ProviderInfo("perplexity", "Perplexity", ProviderClass.FRONTIER_API, "openai",
                  "https://api.perplexity.ai", "PERPLEXITY_API_KEY",
                  "https://docs.perplexity.ai"),
    ProviderInfo("ai21", "AI21 Labs", ProviderClass.FRONTIER_API, "openai",
                  "https://api.ai21.com/studio/v1", "AI21_API_KEY",
                  "https://docs.ai21.com"),
    ProviderInfo("replicate", "Replicate", ProviderClass.FRONTIER_API, "openai",
                  "https://api.replicate.com/v1", "REPLICATE_API_TOKEN",
                  "https://replicate.com/docs"),
    ProviderInfo("huggingface", "HuggingFace", ProviderClass.FRONTIER_API, "openai",
                  "https://api-inference.huggingface.co/v1", "HF_TOKEN",
                  "https://huggingface.co/docs/api-inference"),
    ProviderInfo("nvidia", "NVIDIA NIM", ProviderClass.FRONTIER_API, "openai",
                  "https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY",
                  "https://docs.api.nvidia.com"),
    ProviderInfo("sambanova", "SambaNova", ProviderClass.FRONTIER_API, "openai",
                  "https://api.sambanova.ai/v1", "SAMBANOVA_API_KEY",
                  "https://docs.sambanova.ai"),
    ProviderInfo("cerebras", "Cerebras", ProviderClass.FRONTIER_API, "openai",
                  "https://api.cerebras.ai/v1", "CEREBRAS_API_KEY",
                  "https://inference-docs.cerebras.ai"),
    ProviderInfo("venice", "Venice AI", ProviderClass.FRONTIER_API, "openai",
                  "https://api.venice.ai/api/v1", "VENICE_API_KEY",
                  "https://docs.venice.ai"),
    ProviderInfo("alibaba", "Alibaba Bailian", ProviderClass.FRONTIER_API, "openai",
                  "https://dashscope.aliyuncs.com/compatible-mode/v1", "DASHSCOPE_API_KEY",
                  "https://www.alibabacloud.com/help/en/dashscope"),
    ProviderInfo("moonshot", "Moonshot AI", ProviderClass.FRONTIER_API, "openai",
                  "https://api.moonshot.cn/v1", "MOONSHOT_API_KEY",
                  "https://platform.moonshot.cn/docs"),
    ProviderInfo("zhipu", "Zhipu AI", ProviderClass.FRONTIER_API, "openai",
                  "https://open.bigmodel.cn/api/paas/v4", "ZHIPU_API_KEY",
                  "https://open.bigmodel.cn/dev/api"),
    ProviderInfo("minimax", "MiniMax", ProviderClass.FRONTIER_API, "openai",
                  "https://api.minimax.chat/v1", "MINIMAX_API_KEY",
                  "https://platform.minimaxi.com/document"),
    ProviderInfo("stepfun", "StepFun", ProviderClass.FRONTIER_API, "openai",
                  "https://api.stepfun.com/v1", "STEPFUN_API_KEY",
                  "https://platform.stepfun.com/docs"),
    ProviderInfo("baichuan", "Baichuan", ProviderClass.FRONTIER_API, "openai",
                  "https://api.baichuan-ai.com/v1", "BAICHUAN_API_KEY",
                  "https://platform.baichuan-ai.com/docs"),
    # Additional local providers
    ProviderInfo("jan", "Jan", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:1337/v1", None,
                  "https://jan.ai/docs"),
    ProviderInfo("koboldcpp", "KoboldCpp", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:5001/v1", None,
                  "https://github.com/LostRuins/koboldcpp"),
    ProviderInfo("textgen", "Text Generation WebUI", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:5000/v1", None,
                  "https://github.com/oobabooga/text-generation-webui"),
    ProviderInfo("tabbyapi", "TabbyAPI", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:5000/v1", None,
                  "https://github.com/theroyallab/tabbyAPI"),
    ProviderInfo("mlx-lm", "MLX LM", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:8080/v1", None,
                  "https://github.com/ml-explore/mlx-lm"),
    ProviderInfo("affine", "Affine", ProviderClass.LOCAL_OPENAI_COMPAT, "openai",
                  "http://localhost:8000/v1", None,
                  "https://github.com/affine-ai/affine"),
]


# Default model mapping per role (omp parity).
# These are sensible defaults; users override via model_roles config.
DEFAULT_ROLE_MODELS: dict[str, str] = {
    "default": "mistral-large",
    "smol": "mistral-small",
    "slow": "mistral-large",
    "plan": "mistral-large",
    "commit": "mistral-small",
    "vision": "pixtral-large",
    "task": "mistral-small",
    "advisor": "mistral-large",
    "tiny": "mistral-tiny",
}


def get_provider(provider_id: str) -> ProviderInfo | None:
    """Look up a provider by ID."""
    for p in KNOWN_PROVIDERS:
        if p.id == provider_id:
            return p
    return None


def providers_by_class(cls: ProviderClass) -> list[ProviderInfo]:
    """List providers in a class."""
    return [p for p in KNOWN_PROVIDERS if p.provider_class == cls]


def format_provider_list() -> str:
    """Format all known providers for display."""
    lines: list[str] = []
    for cls in ProviderClass:
        providers = providers_by_class(cls)
        if not providers:
            continue
        lines.append(f"{cls.value} ({len(providers)}):")
        for p in providers:
            lines.append(f"  {p.id:<20} {p.name}")
    return "\n".join(lines)


def format_role_list(model_roles: dict[str, str] | None = None) -> str:
    """Format all model roles with their current model mapping."""
    roles = model_roles or DEFAULT_ROLE_MODELS
    lines = []
    for role in ModelRole:
        model = roles.get(role.value, "(unassigned)")
        lines.append(f"  {role.value:<10} → {model}")
    return "\n".join(lines)
