"""Sample: Set TUNRAI_PLANS_DIR to a folder. Call plans_dir. Get that folder. Leave it unset. Get the folder that holds the checkout."""
import os
from pathlib import Path
from tunrai.db import env_get

ROOT = Path(__file__).resolve().parents[1]


def plans_dir():
    # Sample: Env TUNRAI_PLANS_DIR is /work/plans. Return /work/plans. The env is unset and the checkout is /work/plans/tunrai-x/tunrai. Return /work/plans.
    return Path(env_get(None, 'TUNRAI_PLANS_DIR') or ROOT.parent.parent)


def human_reviewers():
    # Sample: Env TUNRAI_HUMAN_REVIEWERS is "Ana, Bo". Return tunrai-human-lead, operator, ana, bo. The env is unset. Return the first two.
    extra = [name.strip().lower() for name in env_get(None, 'TUNRAI_HUMAN_REVIEWERS', '').split(',') if name.strip()]
    return ('tunrai-human-lead', 'operator') + tuple(extra)
