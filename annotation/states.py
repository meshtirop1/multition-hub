"""Which status can follow which. ``move`` of the services app checks and changes them in one statement."""

from __future__ import annotations

from annotation.models import Batch, LabelGuide, Result
from services.states import STEPS, StepRefused, move

__all__ = ['StepRefused', 'move']

_G, _B, _R = LabelGuide.Status, Batch.Status, Result.Status

# Items and labels are not here: ``annotation.work`` and ``annotation.checking`` change them under a row lock.
STEPS.update({
    LabelGuide: {
        _G.WAITING: (_G.DRAFT,),
        _G.AGREED: (_G.WAITING,),
        _G.RETURNED: (_G.WAITING,),
        _G.REPLACED: (_G.WAITING, _G.AGREED),
    },
    Batch: {
        _B.OPEN: (_B.PREPARING,),
        _B.DONE: (_B.OPEN,),
    },
    Result: {
        _R.READY: (_R.MAKING,),
        _R.FAILED: (_R.MAKING,),
        _R.REMOVED: (_R.READY,),
        _R.MAKING: (_R.FAILED, _R.REMOVED),
    },
})
