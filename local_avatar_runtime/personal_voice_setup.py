"""Fetch a bounded official zero-shot voice runtime; never send a user asset."""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from download_models import _download_range, download_parallel, valid

SOURCE_REVISION = "a3035089c65ca63eb7777a4b0dafd198ebe36cda"
MODELS = {
    "lj1995/GPT-SoVITS": ("8f8857563c040d542de108a2c18b0425abd6c9c5", {
        "chinese-hubert-base/config.json": "gpt/chinese-hubert-base/config.json",
        "chinese-hubert-base/preprocessor_config.json": "gpt/chinese-hubert-base/preprocessor_config.json",
        "chinese-hubert-base/pytorch_model.bin": "gpt/chinese-hubert-base/pytorch_model.bin",
        "chinese-roberta-wwm-ext-large/config.json": "gpt/chinese-roberta-wwm-ext-large/config.json",
        "chinese-roberta-wwm-ext-large/pytorch_model.bin": "gpt/chinese-roberta-wwm-ext-large/pytorch_model.bin",
        "chinese-roberta-wwm-ext-large/tokenizer.json": "gpt/chinese-roberta-wwm-ext-large/tokenizer.json",
        "gsv-v2final-pretrained/s1bert25hz-5kh-longer-epoch=12-step=369668.ckpt": "gpt/gpt.ckpt",
        "gsv-v2final-pretrained/s2G2333k.pth": "gpt/sovits.pth",
    }),
    "openai/whisper-base": ("e37978b90ca9030d5170a5c07aadb050351a65bb", {
        filename: "asr/" + filename for filename in (
            "config.json", "generation_config.json", "model.safetensors", "merges.txt",
            "normalizer.json", "preprocessor_config.json", "special_tokens_map.json",
            "tokenizer.json", "tokenizer_config.json", "vocab.json", "added_tokens.json")
    }),
}
WEIGHT_DIGESTS = {
    "gpt/chinese-hubert-base/pytorch_model.bin": "24164f129c66499d1346e2aa55f183250c223161ec2770c0da3d3b08cf432d3c",
    "gpt/chinese-roberta-wwm-ext-large/pytorch_model.bin": "e53a693acc59ace251d143d068096ae0d7b79e4b1b503fa84c9dcf576448c1d8",
    "gpt/gpt.ckpt": "732f94e63b148066e24c7f9d2637f3374083e637635f07fbdb695dee20ddbe1f",
    "gpt/sovits.pth": "924fdccaa3c574bf139c25c9759aa1ed3b3f99e19a7c529ee996c2bc17663695",
    "asr/model.safetensors": "07cadb9f25677c8d50df603e66a98fbd842cce45047139baeb16e6219a1e807b",
}
NLTK_REVISION = "550b6625bcef1f2abff2ff770a5a0d272c9c6b2a"
NLTK_ASSETS = (
    ("corpora/cmudict.zip", 896069, "48f1d64a431c474142969a793dfcffe3a2fc877b"),
    ("taggers/averaged_perceptron_tagger.zip", 2526731, "d5bfb6852aa5d288c8f33b3f0ef0fde343afa405"),
    ("taggers/averaged_perceptron_tagger_eng.zip", 1539115, "b792e19546a5711218a05f4029ef17c8d62cd839"),
)


def prepare_nltk(root):
    directory = root / "resources/nltk_data"
    for filename, size, git_blob in NLTK_ASSETS:
        target = directory / filename
        entry = {"size": size, "sha256": None, "git_blob": git_blob}
        if target.exists():
            if not valid(target, entry):
                raise RuntimeError("Existing pronunciation asset failed verification")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_name(target.name + ".part")
            url = f"https://raw.githubusercontent.com/nltk/nltk_data/{NLTK_REVISION}/packages/{filename}"
            _download_range(url, partial, 0, size - 1, size, filename, force_range=False)
            if not valid(partial, entry):
                raise RuntimeError("Pronunciation asset verification failed")
            partial.replace(target)
        # The old tagger ZIP is retained only to satisfy g2p_en's presence check;
        # NLTK 3.9 uses the new JSON-based English tagger, not the legacy pickle.
        if "averaged_perceptron_tagger.zip" == Path(filename).name:
            continue
        with zipfile.ZipFile(target) as archive:
            for info in archive.infolist():
                output = (target.parent / info.filename).resolve()
                if not output.is_relative_to(target.parent.resolve()) or info.file_size > 20_000_000:
                    raise RuntimeError("Unsafe pronunciation archive entry")
                if info.is_dir():
                    output.mkdir(parents=True, exist_ok=True)
                else:
                    payload = archive.read(info)
                    if output.exists() and output.read_bytes() != payload:
                        raise RuntimeError("Existing pronunciation asset differs; preserved")
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_bytes(payload)


def manifest():
    entries = []
    for repo, (revision, files) in MODELS.items():
        with urllib.request.urlopen(
                f"https://huggingface.co/api/models/{repo}/revision/{revision}?blobs=true", timeout=60) as response:
            metadata = json.load(response)
        if metadata["sha"] != revision:
            raise RuntimeError("Pinned model source revision did not match")
        siblings = {entry["rfilename"]: entry for entry in metadata["siblings"]}
        for filename, destination in files.items():
            info = siblings[filename]
            sha256 = info.get("lfs", {}).get("sha256")
            if destination in WEIGHT_DIGESTS and sha256 != WEIGHT_DIGESTS[destination]:
                raise RuntimeError("Official weight digest did not match the allowlist")
            entries.append({"repo": repo, "revision": revision, "file": filename,
                            "destination": destination, "size": info["size"],
                            "sha256": sha256, "git_blob": info["blobId"]})
    if sum(entry["size"] for entry in entries) > 1_500_000_000:
        raise RuntimeError("Selected voice assets exceeded the approved bound")
    return entries


def transfer(root, entry):
    repo = entry["repo"]
    revision, files = MODELS[repo]
    if entry["revision"] != revision or files.get(entry["file"]) != entry["destination"]:
        raise RuntimeError("Unexpected persisted asset")
    target = root / "models" / entry["destination"]
    if not target.resolve().is_relative_to((root / "models").resolve()):
        raise RuntimeError("Invalid asset destination")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if not valid(target, entry):
            raise RuntimeError("Existing voice asset failed verification; preserved")
        return
    partial = target.with_name(target.name + ".part")
    url = (f"https://huggingface.co/{repo}/resolve/{revision}/"
           f"{urllib.parse.quote(entry['file'])}?download=true")
    if entry["size"] >= 64 * 1024 * 1024:
        download_parallel(url, partial, entry["size"], entry["destination"])
    else:
        _download_range(url, partial, 0, entry["size"] - 1, entry["size"], entry["destination"], force_range=False)
    if not valid(partial, entry):
        raise RuntimeError("Voice asset verification failed; partial preserved")
    partial.replace(target)
    print("verified " + entry["destination"], flush=True)


def verify(root):
    root = Path(root).resolve()
    entries = json.loads((root / "models.lock.json").read_text(encoding="utf-8"))
    expected = {(repo, revision, filename, destination)
                for repo, (revision, files) in MODELS.items() for filename, destination in files.items()}
    actual = {(entry["repo"], entry["revision"], entry["file"], entry["destination"]) for entry in entries}
    if actual != expected or len(entries) != len(expected):
        raise RuntimeError("Voice model manifest differs from fixed sources")
    for entry in entries:
        if entry["destination"] in WEIGHT_DIGESTS and entry["sha256"] != WEIGHT_DIGESTS[entry["destination"]]:
            raise RuntimeError("Voice weight hash differs from the allowlist")
        if not valid(root / "models" / entry["destination"], entry):
            raise RuntimeError("A local voice model failed its checksum")
    return entries


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("D:/数字人/personal-voice"))
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--nltk-only", action="store_true")
    args = parser.parse_args()
    args.root.mkdir(parents=True, exist_ok=True)
    if args.nltk_only:
        prepare_nltk(args.root)
        print(json.dumps({"pronunciation_assets": len(NLTK_ASSETS), "uploads": False}))
        return
    if args.verify_only:
        entries = verify(args.root)
    else:
        entries = manifest()
        lock = args.root / "models.lock.json"
        if lock.exists() and json.loads(lock.read_text(encoding="utf-8")) != entries:
            raise RuntimeError("Existing lock differs; preserved")
        lock.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(lambda entry: transfer(args.root, entry), entries))
        verify(args.root)
        prepare_nltk(args.root)
    print(json.dumps({"verified": True, "assets": len(entries),
                      "bytes": sum(entry["size"] for entry in entries), "uploads": False}))


if __name__ == "__main__":
    main()
