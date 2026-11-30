"""Route declared attention profiles to independent operation components."""

from functools import lru_cache
from importlib import import_module
from types import ModuleType

from ..catalog_sources import load_family_fragment


PROFILES = {
    "integer_qk_score": "qk_score",
    "fixed_point_attention_scale": "fixed_point_scale.attention_profile",
    "binary_attention_mask": "binary_mask.attention_profile",
    "integer_sparse_attention": "sparse_attention",
}


def profile_module(profile: str, part: str) -> ModuleType:
    return import_module(f"..components.{PROFILES[profile]}.{part}", __package__)


@lru_cache(maxsize=len(PROFILES))
def feature_concepts(profile: str) -> frozenset[str]:
    package = PROFILES[profile].replace(".", "/")
    spec = load_family_fragment(f"components/{package}/features.yaml")
    return frozenset(spec["baseline_concepts"])
