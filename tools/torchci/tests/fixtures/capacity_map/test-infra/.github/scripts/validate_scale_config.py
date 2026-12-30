# The constants tools/torchci/ci_cost/buckets.py reads from test-infra's
# .github/scripts/validate_scale_config.py: each scale config and its prefix.
META_SCALE_CONFIG_PATH = ".github/scale-config.yml"
META_CANARY_SCALE_CONFIG_PATH = ".github/canary-scale-config.yml"
LF_SCALE_CONFIG_PATH = ".github/lf-scale-config.yml"
LF_CANARY_SCALE_CONFIG_PATH = ".github/lf-canary-scale-config.yml"

PREFIX_META = ""
PREFIX_META_CANARY = "c."
PREFIX_LF = "lf."
PREFIX_LF_CANARY = "lf.c."
