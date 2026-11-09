"""One explicitly verified legacy checkpoint conversion, not a Torch policy override."""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path


RESNET_SHA256 = "5c106cde386e87d4033832f2996f5493238eda96ccf559d1d62760c4de0613f8"


def convert_resnet(root, torch_module):
    """Rebuild an atomic modern ZIP copy of the one allowed legacy ResNet18.

    The original remains untouched. No user checkpoint path is accepted and no
    generated cache is trusted without rereading the verified original asset.
    """
    root = Path(root).resolve()
    original = root / "LiveTalking/models/face-parse-bisent/resnet18-5c106cde.pth"
    try:
        with original.open("rb") as source:
            digest = hashlib.sha256()
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
            if digest.hexdigest() != RESNET_SHA256:
                raise RuntimeError("ResNet18 原始权重校验失败，未加载或转换；请重新获取已验证的官方资产。")
            source.seek(0)
            # This fixed, SHA256-allowlisted legacy tar is the sole exception.
            # Use the same open original rather than reopening a path after hash.
            weights = torch_module.load(source, map_location="cpu", weights_only=False)
    except OSError:
        raise RuntimeError("无法读取固定的 ResNet18 原始权重；未修改原件。") from None
    if (not isinstance(weights, dict) or not weights
            or not all(isinstance(key, str) and isinstance(value, torch_module.Tensor)
                       for key, value in weights.items())):
        raise RuntimeError("ResNet18 权重内容不是非空的字符串到 Tensor 映射，未保存转换副本。")
    directory = root / "cache/prepared_weights"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "resnet18-verified-modern.pt"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, prefix="resnet18-verified-", suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
        torch_module.save(weights, str(temporary), _use_new_zipfile_serialization=True)
        temporary.replace(target)
        return target
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
