"""Model transfer tests use in-memory HTTP substitutes; never contact a model host."""
import hashlib
import io
import re
import threading
import urllib.error

import pytest

from local_avatar_runtime import download_models as downloader


class Response(io.BytesIO):
    def __init__(self, data, *, start=0, end=None, total=None, status=206, headers=None):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Length": str(len(data))}
        if status == 206:
            self.headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        if headers is not None:
            self.headers.update(headers)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(downloader, "PARALLEL_THRESHOLD", 1)
    monkeypatch.setattr(downloader, "RANGE_SIZE", 8)
    monkeypatch.setattr(downloader, "READ_SIZE", 4)
    monkeypatch.setattr(downloader.time, "sleep", lambda delay: None)
    monkeypatch.setattr(downloader.urllib.request, "urlopen", lambda *a, **k: pytest.fail("Unexpected HTTP request"))
    content = bytes(range(64))
    entry = {"repo": "TMElyralab/MuseTalk", "revision": "a" * 40,
             "file": "musetalkV15/unet.pth", "destination": "ignored-lock-destination",
             "size": len(content), "sha256": hashlib.sha256(content).hexdigest(), "git_blob": "b" * 40}
    target = tmp_path / "models" / "musetalkV15" / "unet.pth"
    target.parent.mkdir(parents=True)
    partial = target.with_name(target.name + ".part")
    return tmp_path / "models", target, partial, entry, content


def request_range(request):
    match = re.fullmatch(r"bytes=(\d+)-(\d+)", request.get_header("Range") or "")
    assert match, "Every parallel request must be a bounded Range"
    assert request.get_header("Accept-encoding") == "identity"
    return tuple(map(int, match.groups()))


def normal_opener(content, calls):
    def open_response(request, **kwargs):
        start, end = request_range(request)
        calls.append((start, end))
        return Response(content[start:end+1], start=start, end=end, total=len(content))
    return open_response


def test_four_parallel_lanes_reuse_existing_prefix_and_assemble_in_order(fixture, monkeypatch):
    models, target, partial, entry, content = fixture
    partial.write_bytes(content[:11])
    calls, guard = [], threading.Lock()
    first_four = threading.Barrier(4)

    def open_response(request, **kwargs):
        start, end = request_range(request)
        with guard:
            calls.append((start, end))
            number = len(calls)
        if number <= 4:
            first_four.wait(timeout=5)
        return Response(content[start:end+1], start=start, end=end, total=len(content))

    monkeypatch.setattr(downloader.urllib.request, "urlopen", open_response)
    downloader.transfer(models, entry)
    assert target.read_bytes() == content
    assert downloader.valid(target, entry)
    assert min(start for start, end in calls) == 11
    assert len(calls) == 7
    assert not partial.exists()
    assert not partial.with_name(partial.name + ".ranges").exists()


def test_previous_complete_and_partial_ranges_resume_without_redownloading(fixture, monkeypatch):
    models, target, partial, entry, content = fixture
    partial.write_bytes(content[:11])
    directory = partial.with_name(partial.name + ".ranges")
    directory.mkdir()
    (directory / "000000000008-000000000015.part").write_bytes(content[8:16])
    (directory / "000000000016-000000000023.part").write_bytes(content[16:21])
    calls = []
    monkeypatch.setattr(downloader.urllib.request, "urlopen", normal_opener(content,calls))
    downloader.transfer(models, entry)
    assert target.read_bytes() == content
    assert (21, 23) in calls
    assert not any(start < 21 for start,end in calls)


def test_interrupted_ordered_assembly_reuses_absolute_grid(fixture, monkeypatch):
    models, target, partial, entry, content = fixture
    partial.write_bytes(content[:29])
    directory = partial.with_name(partial.name + ".ranges")
    directory.mkdir()
    for start in range(8,64,8):
        (directory / f"{start:012d}-{start+7:012d}.part").write_bytes(content[start:start+8])
    downloader.transfer(models, entry)
    assert target.read_bytes() == content


@pytest.mark.parametrize("invalid", ["", "bytes 1-7/64", "bytes 0-6/64", "bytes 0-7/65", "bytes 0-7/*", "bytes 0-7/64 garbage"])
def test_invalid_content_range_is_rejected_before_any_write(fixture, monkeypatch, invalid):
    _, _, partial, _, content = fixture
    monkeypatch.setattr(downloader.urllib.request, "urlopen", lambda *a, **k: Response(content[:8],start=0,end=7,total=64,headers={"Content-Range":invalid}))
    with pytest.raises(downloader.RangeProtocolError,match="Content-Range"):
        downloader._download_range("https://synthetic.invalid/model",partial,0,7,64,"safe-asset")
    assert not partial.exists()


def test_ignored_range_preserves_existing_prefix(fixture, monkeypatch):
    models, _, partial, entry, content = fixture
    partial.write_bytes(content[:11])
    monkeypatch.setattr(downloader.urllib.request, "urlopen", lambda *a, **k: Response(content,status=200))
    with pytest.raises(downloader.RangeProtocolError,match="honor"):
        downloader.transfer(models, entry)
    assert partial.read_bytes() == content[:11]


@pytest.mark.parametrize("headers", [{"Content-Encoding":"gzip"},{"Content-Length":"9"},{"Content-Length":"wrong"}])
def test_encoded_or_wrong_length_range_cannot_be_written(fixture, monkeypatch, headers):
    _, _, partial, _, content = fixture
    monkeypatch.setattr(downloader.urllib.request, "urlopen", lambda *a, **k: Response(content[:8],start=0,end=7,total=64,headers=headers))
    with pytest.raises(downloader.RangeProtocolError):
        downloader._download_range("https://synthetic.invalid/model",partial,0,7,64,"safe-asset")
    assert not partial.exists()


def test_truncated_range_resumes_from_last_written_byte(fixture, monkeypatch):
    models, target, partial, entry, content = fixture
    monkeypatch.setattr(downloader,"RANGE_SIZE",64)
    partial.write_bytes(content[:4])
    calls = []

    def open_response(request, **kwargs):
        start,end = request_range(request)
        calls.append((start,end))
        if len(calls)==1:
            return Response(content[start:10],start=start,end=end,total=64,headers={"Content-Length":str(end-start+1)})
        return Response(content[start:end+1],start=start,end=end,total=64)

    monkeypatch.setattr(downloader.urllib.request,"urlopen",open_response)
    downloader.transfer(models,entry)
    assert calls == [(4,63),(10,63)]
    assert target.read_bytes() == content


def test_oversized_body_fails_and_does_not_extend_beyond_requested_range(fixture, monkeypatch):
    _, _, partial, _, content = fixture
    monkeypatch.setattr(downloader.urllib.request,"urlopen",lambda *a,**k:Response(content[:9],start=0,end=7,total=64,headers={"Content-Length":"8"}))
    with pytest.raises(downloader.RangeProtocolError,match="Oversized range body"):
        downloader._download_range("https://synthetic.invalid/model",partial,0,7,64,"safe-asset")
    assert partial.stat().st_size <= 8


def test_checksum_failure_preserves_complete_partial_and_never_overwrites_it(fixture, monkeypatch):
    models, target, partial, entry, content = fixture
    entry["sha256"] = "0"*64
    calls = []
    monkeypatch.setattr(downloader.urllib.request,"urlopen",normal_opener(content,calls))
    with pytest.raises(RuntimeError,match="Incomplete or invalid"):
        downloader.transfer(models,entry)
    assert partial.read_bytes() == content
    assert not target.exists()
    original_calls = len(calls)
    with pytest.raises(RuntimeError,match="Incomplete or invalid"):
        downloader.transfer(models,entry)
    assert len(calls)==original_calls
    assert partial.read_bytes() == content


def test_existing_invalid_complete_target_is_preserved_without_network(fixture):
    models,target,_,entry,_ = fixture
    target.write_bytes(b"incorrect-existing-model")
    with pytest.raises(RuntimeError,match="Existing asset failed verification"):
        downloader.transfer(models,entry)
    assert target.read_bytes() == b"incorrect-existing-model"


def test_oversized_existing_partial_is_preserved_without_network(fixture):
    models,_,partial,entry,content = fixture
    partial.write_bytes(content+b"excess")
    with pytest.raises(RuntimeError,match="Oversized partial"):
        downloader.transfer(models,entry)
    assert partial.read_bytes()==content+b"excess"


def test_network_error_does_not_print_or_raise_signed_url(fixture, monkeypatch, capsys):
    _,_,partial,_,_ = fixture
    synthetic_secret = "https://synthetic.invalid/cdn?signature=DO-NOT-LOG"
    def fail(*args,**kwargs):
        raise urllib.error.URLError(synthetic_secret)
    monkeypatch.setattr(downloader.urllib.request,"urlopen",fail)
    with pytest.raises(RuntimeError,match="retries exhausted") as error:
        downloader._download_range("https://synthetic.invalid/model",partial,0,7,64,"safe-asset")
    captured=capsys.readouterr()
    assert synthetic_secret not in captured.out+captured.err+str(error.value)
    assert "network/read" in captured.out
    assert error.value.__suppress_context__


@pytest.mark.parametrize("code", [403, 429, 503])
def test_http_retry_reports_only_status_not_signed_url_or_response(fixture, monkeypatch, capsys, code):
    _, _, partial, _, _ = fixture
    private_url = "https://synthetic.invalid/cdn?signature=DO-NOT-LOG"
    def fail(*args, **kwargs):
        raise urllib.error.HTTPError(private_url, code, "synthetic-private-response", {}, None)
    monkeypatch.setattr(downloader.urllib.request, "urlopen", fail)
    with pytest.raises(RuntimeError, match="retries exhausted") as error:
        downloader._download_range("https://synthetic.invalid/model", partial, 0, 7, 64, "safe-asset")
    output = capsys.readouterr()
    assert f"HTTP {code}" in output.out
    assert private_url not in output.out + output.err + str(error.value)
    assert "synthetic-private-response" not in output.out + output.err + str(error.value)


def test_small_fresh_download_allows_200_and_keeps_git_blob_verification(fixture,monkeypatch):
    models,target,_,entry,content=fixture
    monkeypatch.setattr(downloader,"PARALLEL_THRESHOLD",512)
    entry["sha256"]=None
    entry["git_blob"]=hashlib.sha1(f"blob {len(content)}\0".encode()+content).hexdigest()
    monkeypatch.setattr(downloader.urllib.request,"urlopen",lambda *a,**k:Response(content,status=200))
    downloader.transfer(models,entry)
    assert target.read_bytes()==content
    assert downloader.valid(target,entry)


def test_small_resume_validates_range_and_does_not_reset_on_200(fixture,monkeypatch):
    models,_,partial,entry,content=fixture
    monkeypatch.setattr(downloader,"PARALLEL_THRESHOLD",512)
    partial.write_bytes(content[:11])
    monkeypatch.setattr(downloader.urllib.request,"urlopen",lambda *a,**k:Response(content,status=200))
    with pytest.raises(downloader.RangeProtocolError):
        downloader.transfer(models,entry)
    assert partial.read_bytes()==content[:11]


def test_large_asset_requires_pinned_sha256(fixture):
    models,_,_,entry,_=fixture
    entry["sha256"]=None
    with pytest.raises(ValueError,match="SHA256"):
        downloader.transfer(models,entry)


def test_unknown_asset_or_revision_is_rejected_before_network(fixture):
    models,_,_,entry,_=fixture
    with pytest.raises(ValueError,match="Unknown model"):
        downloader.transfer(models,{**entry,"repo":"unexpected/repo"})
    with pytest.raises(ValueError,match="revision"):
        downloader.transfer(models,{**entry,"revision":"not-a-pinned-commit"})
