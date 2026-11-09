"""CPU-only synthetic checkpoint conversion contracts; Torch is never imported."""
import hashlib
from collections import UserDict
from pathlib import Path

import pytest

from local_avatar_runtime import verified_weights as converter


class Tensor:
    pass


class FakeTorch:
    Tensor = Tensor

    def __init__(self, weights=None, save_error=None):
        self.weights = weights if weights is not None else {"conv1.weight": Tensor()}
        self.save_error = save_error
        self.loads, self.saves = [], []

    def load(self, source, **kwargs):
        self.loads.append({"path": Path(source.name), "position": source.tell(), "kwargs": kwargs,
                           "bytes": source.read()})
        return self.weights

    def save(self, weights, filename, **kwargs):
        self.saves.append({"weights": weights, "path": Path(filename), "kwargs": kwargs})
        if self.save_error:
            raise self.save_error
        Path(filename).write_bytes(b"synthetic-modern-zip-copy")


@pytest.fixture
def verified_asset(tmp_path, monkeypatch):
    original = tmp_path / "LiveTalking/models/face-parse-bisent/resnet18-5c106cde.pth"
    original.parent.mkdir(parents=True)
    content = b"synthetic-test-legacy-tar; not real weights"
    original.write_bytes(content)
    monkeypatch.setattr(converter, "RESNET_SHA256", hashlib.sha256(content).hexdigest())
    return tmp_path, original, content


def test_production_asset_checksum_allowlist_is_exact():
    assert converter.RESNET_SHA256 == "5c106cde386e87d4033832f2996f5493238eda96ccf559d1d62760c4de0613f8"


def test_wrong_hash_never_calls_torch_load_or_save(verified_asset):
    root, original, _ = verified_asset
    original.write_bytes(b"tampered-synthetic-checkpoint")
    torch = FakeTorch()
    with pytest.raises(RuntimeError, match="校验失败"):
        converter.convert_resnet(root, torch)
    assert torch.loads == [] and torch.saves == []
    assert not (root / "cache/prepared_weights").exists()


def test_only_fixed_verified_asset_uses_explicit_legacy_load_and_modern_save(verified_asset):
    root, original, content = verified_asset
    torch = FakeTorch()
    target = converter.convert_resnet(root, torch)
    assert target == root / "cache/prepared_weights/resnet18-verified-modern.pt"
    assert torch.loads == [{"path": original, "position": 0, "kwargs": {"map_location": "cpu", "weights_only": False},
                            "bytes": content}]
    assert len(torch.saves) == 1 and torch.saves[0]["weights"] is torch.weights
    assert torch.saves[0]["kwargs"] == {"_use_new_zipfile_serialization": True}
    assert torch.saves[0]["path"].parent == target.parent and torch.saves[0]["path"].suffix == ".tmp"
    assert target.read_bytes() == b"synthetic-modern-zip-copy" and original.read_bytes() == content
    assert not list(target.parent.glob("*.tmp"))


@pytest.mark.parametrize("weights", [{}, {123: Tensor()}, {"weight": "not-a-tensor"},
                                     {"weight": Tensor(), "metadata": {}}, [Tensor()],
                                     UserDict({"weight": Tensor()})])
def test_unknown_or_invalid_mapping_is_never_saved(verified_asset, weights):
    root, original, content = verified_asset
    torch = FakeTorch(weights=weights)
    with pytest.raises(RuntimeError, match="不是非空"):
        converter.convert_resnet(root, torch)
    assert len(torch.loads) == 1 and torch.saves == []
    assert original.read_bytes() == content and not (root / "cache/prepared_weights").exists()


def test_untrusted_generated_cache_is_always_rebuilt_from_original(verified_asset):
    root, original, content = verified_asset
    target = root / "cache/prepared_weights/resnet18-verified-modern.pt"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"do-not-trust-existing-generated-copy")
    torch = FakeTorch()
    assert converter.convert_resnet(root, torch) == target
    assert target.read_bytes() == b"synthetic-modern-zip-copy"
    assert torch.loads[0]["path"] == original and original.read_bytes() == content


def test_conversion_failure_preserves_previous_copy_and_removes_only_own_temporary(verified_asset):
    root, original, content = verified_asset
    target = root / "cache/prepared_weights/resnet18-verified-modern.pt"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"previous-copy")
    unrelated = target.parent / "unrelated-file.tmp"
    unrelated.write_bytes(b"preserve")
    torch = FakeTorch(save_error=RuntimeError("synthetic-save-failure"))
    with pytest.raises(RuntimeError, match="synthetic-save-failure"):
        converter.convert_resnet(root, torch)
    assert target.read_bytes() == b"previous-copy" and unrelated.read_bytes() == b"preserve"
    assert original.read_bytes() == content
    assert list(target.parent.glob("resnet18-verified-*.tmp")) == []


def test_missing_fixed_asset_cannot_fall_back_to_other_checkpoint(tmp_path):
    other = tmp_path / "other-unverified.pth"
    other.write_bytes(b"synthetic-other")
    torch = FakeTorch()
    with pytest.raises(RuntimeError, match="无法读取固定"):
        converter.convert_resnet(tmp_path, torch)
    assert torch.loads == [] and torch.saves == []
