import weakref
import gc
import numpy as np
import pytest
from local_avatar_runtime.avatar_memory import compact_stable_pose_cache


def test_only_actual_neutral_pose_is_kept_when_motion_library_is_empty():
    avatar = tuple([[np.ones((8, 8), dtype=np.uint8) * i for i in range(4)] for _ in range(5)])
    alpha = [np.ones((8, 8), dtype=np.uint8) for _ in range(4)]
    discarded = weakref.ref(avatar[0][0])
    neutral = avatar[0][2]
    avatar, alpha, metadata = compact_stable_pose_cache(avatar, alpha, 2, [])
    gc.collect()
    assert discarded() is None
    assert len(avatar[0]) == len(alpha) == 4
    assert all(part is neutral for part in avatar[0])
    assert len({id(x) for x in alpha}) == 1
    assert metadata == {'mode': 'single-neutral-frame', 'unique_pose_frames': 1}


def test_reviewed_motion_keeps_all_original_pose_objects():
    avatar = tuple([[object() for _ in range(4)] for _ in range(5)])
    alpha = [object() for _ in range(4)]
    actual, matte, metadata = compact_stable_pose_cache(avatar, alpha, 2, ['explain'])
    assert actual is avatar and matte is alpha
    assert metadata['unique_pose_frames'] == 4


@pytest.mark.parametrize('neutral', [-1, 4, True])
def test_invalid_neutral_index_is_rejected(neutral):
    with pytest.raises(ValueError):
        compact_stable_pose_cache(([object()] * 4,) * 5, [], neutral, [])
