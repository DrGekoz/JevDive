import hashlib
import io

import pytest

from jevdive import parakeet


@pytest.fixture
def files(monkeypatch, tmp_path):
    """Two small stand-in model files, served by a fake opener."""
    served = {"a.json": b"{}", "b.onnx": b"weights"}
    monkeypatch.setenv("JEVDIVE_MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(parakeet, "FILES", {n: (len(d), hashlib.sha256(d).hexdigest()) for n, d in served.items()})
    return served


def opener(served, asked=None):
    def open_(url):
        name = url.rsplit("/", 1)[1]
        if asked is not None:
            asked.append(name)
        return io.BytesIO(served[name])
    return open_


def test_install_fetches_the_pinned_files_once(files):
    asked = []
    assert not parakeet.installed()
    parakeet.install(opener(files, asked))
    assert parakeet.installed()
    parakeet.install(opener(files, asked))
    assert asked == ["a.json", "b.onnx"]  # nothing fetched the second time


def test_the_pinned_files_are_the_ones_this_onnx_asr_release_loads():
    # A stale pin once made the first download 404 for every user: keep the names that
    # onnx-asr's "nemo-conformer-tdt" layout resolves, so a rename here fails a test.
    assert set(parakeet.FILES) == {"config.json", "vocab.txt", "decoder_joint-model.int8.onnx",
                                   "encoder-model.int8.onnx"}
    assert parakeet.FILES["config.json"][0] == 221  # the v3 export's own config, not a placeholder


def test_the_revision_is_a_full_commit_sha():
    assert len(parakeet.REVISION) == 40 and all(c in "0123456789abcdef" for c in parakeet.REVISION)


def test_a_file_that_fails_its_checksum_is_never_kept(files):
    tampered = {**files, "b.onnx": b"tampered"}
    with pytest.raises(RuntimeError, match="checksum"):
        parakeet.install(opener(tampered))
    assert not parakeet.installed()
    assert not list(parakeet.folder().glob("*.part"))
