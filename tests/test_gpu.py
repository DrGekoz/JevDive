"""GPU-only rule: local models run on CUDA, never on the CPU."""

import hashlib
import subprocess
import sys

import pytest

from jevdive import gpu
from jevdive.setup import MANIFEST, Component, Setup

from test_setup import FileServer, make_zip


def fake_run(stdout="", returncode=0, missing=False, seen=None):
    def run(argv, timeout=20.0):
        if seen is not None:
            seen.append(argv)
        if missing:
            raise FileNotFoundError(argv[0])
        return subprocess.CompletedProcess(argv, returncode, stdout, "")

    return run


NVIDIA_SMI = "NVIDIA GeForce RTX 3070, 8192, 616.92\n"
LIST_DEVICES = "Available devices:\n  CUDA0: NVIDIA GeForce RTX 3070 (8192 MiB, 7800 MiB free)\n"
LIST_DEVICES_NONE = "Available devices:\n  (none)\n"


# -- launch arguments ---------------------------------------------------------


def test_llama_args_always_put_every_layer_on_cuda0():
    args = gpu.llama_args("F:/models/kev.gguf", port=8010, context=8192, batch=4096, ubatch=4096)
    assert args[args.index("--device") + 1] == "CUDA0"
    assert args[args.index("--gpu-layers") + 1] == "99"
    assert args[args.index("-m") + 1] == "F:/models/kev.gguf"
    assert args[args.index("--port") + 1] == "8010"
    assert args[args.index("-c") + 1] == "8192"
    assert args[args.index("-b") + 1] == "4096" and args[args.index("-ub") + 1] == "4096"


def test_llama_args_never_ask_for_cpu_offload():
    args = gpu.llama_args("m.gguf")
    assert "none" not in [a.lower() for a in args if a != "m.gguf"]
    assert args.count("--gpu-layers") == 1 and args.count("--device") == 1


# -- GPU detection ------------------------------------------------------------


def test_detect_gpu_reads_nvidia_smi(monkeypatch):
    monkeypatch.setattr(gpu, "_run", fake_run(NVIDIA_SMI))
    found = gpu.detect_gpu()
    assert found == gpu.Gpu("NVIDIA GeForce RTX 3070", 8192, "616.92")


def test_detect_gpu_without_nvidia_smi_is_none(monkeypatch):
    monkeypatch.setattr(gpu, "_run", fake_run(missing=True))
    assert gpu.detect_gpu() is None


def test_detect_gpu_with_a_failing_smi_is_none(monkeypatch):
    monkeypatch.setattr(gpu, "_run", fake_run("", returncode=9))
    assert gpu.detect_gpu() is None


def test_require_gpu_fails_closed_without_a_gpu(monkeypatch):
    monkeypatch.setattr(gpu, "_run", fake_run(missing=True))
    with pytest.raises(gpu.GpuError) as caught:
        gpu.require_gpu()
    assert "GPU only" in str(caught.value) and "CPU" in str(caught.value)


def test_require_gpu_returns_the_gpu(monkeypatch):
    monkeypatch.setattr(gpu, "_run", fake_run(NVIDIA_SMI))
    assert gpu.require_gpu().name == "NVIDIA GeForce RTX 3070"


# -- the installed llama-server ----------------------------------------------


def test_is_cuda_build_looks_for_the_cuda_backend(tmp_path):
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ")
    assert gpu.is_cuda_build(exe) is False
    (tmp_path / "ggml-cpu-x64.dll").write_bytes(b"")
    assert gpu.is_cuda_build(exe) is False
    (tmp_path / "ggml-cuda.dll").write_bytes(b"")
    assert gpu.is_cuda_build(exe) is True


def test_llama_devices_parses_the_device_list(monkeypatch, tmp_path):
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(gpu, "_run", fake_run(LIST_DEVICES))
    assert gpu.llama_devices(exe) == ("CUDA0: NVIDIA GeForce RTX 3070 (8192 MiB, 7800 MiB free)",)
    monkeypatch.setattr(gpu, "_run", fake_run(LIST_DEVICES_NONE))
    assert gpu.llama_devices(exe) == ()


def test_require_llama_server_refuses_the_cpu_build(monkeypatch, tmp_path):
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(gpu, "_run", fake_run(NVIDIA_SMI))
    with pytest.raises(gpu.GpuError) as caught:
        gpu.require_llama_server(exe)
    assert "CPU build" in str(caught.value)


def test_require_llama_server_refuses_a_build_that_lists_no_cuda_device(monkeypatch, tmp_path):
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ")
    (tmp_path / "ggml-cuda.dll").write_bytes(b"")
    monkeypatch.setattr(gpu, "_run", fake_run(LIST_DEVICES_NONE))
    with pytest.raises(gpu.GpuError) as caught:
        gpu.require_llama_server(exe)
    assert "no CUDA device" in str(caught.value)


def test_require_llama_server_accepts_a_cuda_build_with_a_device(monkeypatch, tmp_path):
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ")
    (tmp_path / "ggml-cuda.dll").write_bytes(b"")
    calls = []

    def run(argv, timeout=20.0):
        calls.append(argv)
        if argv[0] == "nvidia-smi":
            return subprocess.CompletedProcess(argv, 0, NVIDIA_SMI, "")
        return subprocess.CompletedProcess(argv, 0, LIST_DEVICES, "")

    monkeypatch.setattr(gpu, "_run", run)
    assert gpu.require_llama_server(exe) == exe
    assert any("--list-devices" in c for c in calls) and any(c[0] == "nvidia-smi" for c in calls)


def test_status_says_why_the_cpu_build_is_unusable(monkeypatch, tmp_path):
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(gpu, "_run", fake_run(NVIDIA_SMI))
    state = gpu.status(exe)
    assert state.available is False and state.cpu_fallback is False
    assert "CPU build" in state.reason
    assert state.gpu.name == "NVIDIA GeForce RTX 3070"
    assert "CPU fallback off" in gpu.describe(state)


def test_status_without_a_gpu_reports_it(monkeypatch, tmp_path):
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"MZ")
    (tmp_path / "ggml-cuda.dll").write_bytes(b"")
    monkeypatch.setattr(gpu, "_run", fake_run(missing=True))
    state = gpu.status(exe)
    assert state.available is False and "no NVIDIA GPU" in state.reason
    assert state.cpu_fallback is False


def test_status_with_nothing_installed(monkeypatch, tmp_path):
    monkeypatch.setattr(gpu, "_run", fake_run(NVIDIA_SMI))
    monkeypatch.setattr(gpu, "llama_server_exe", lambda: None)
    state = gpu.status()
    assert state.available is False and "not installed" in state.reason


# -- the manifest -------------------------------------------------------------


def test_the_manifest_pins_the_cuda_llama_server_not_the_cpu_one():
    component = next(c for c in MANIFEST if c.id == "llama-server")
    assert "cuda-12.4-x64.zip" in component.url
    assert "-cpu-" not in component.url
    assert len(component.sha256) == 64 and all(ch in "0123456789abcdef" for ch in component.sha256)
    assert component.binary == "llama-server.exe"
    # the CUDA runtime DLLs ship as a companion archive unpacked into the same folder
    assert len(component.extra) == 1
    url, sha256, size = component.extra[0]
    assert "cudart" in url and "cuda-12.4" in url
    assert len(sha256) == 64 and size > 0


def test_installing_a_component_unpacks_its_companion_archive(tmp_path):
    server = FileServer()
    try:
        main = make_zip("llama-server.exe", b"MZ server")
        dlls = make_zip("ggml-cuda.dll", b"MZ cuda")
        server.files["/main.zip"] = main
        server.files["/dlls.zip"] = dlls
        component = Component(
            "llama-server",
            "llama-server",
            "test",
            url=server.url("/main.zip"),
            sha256=hashlib.sha256(main).hexdigest(),
            size=len(main),
            binary="llama-server.exe",
            extra=((server.url("/dlls.zip"), hashlib.sha256(dlls).hexdigest(), len(dlls)),),
        )
        setup = Setup(tmp_path, manifest=[component])
        results = setup.install(["llama-server"])
        assert results[0]["ok"] is True
        folder = tmp_path / "tools" / "llama-server"
        assert (folder / "llama-server.exe").exists()
        assert (folder / "ggml-cuda.dll").exists()
        assert gpu.is_cuda_build(folder / "llama-server.exe") is True
    finally:
        server.close()


def test_a_bad_companion_checksum_leaves_the_previous_install_alone(tmp_path):
    server = FileServer()
    try:
        main = make_zip("llama-server.exe", b"MZ server")
        dlls = make_zip("ggml-cuda.dll", b"MZ cuda")
        server.files["/main.zip"] = main
        server.files["/dlls.zip"] = dlls
        good = Component(
            "llama-server",
            "llama-server",
            "v1",
            url=server.url("/main.zip"),
            sha256=hashlib.sha256(main).hexdigest(),
            size=len(main),
            binary="llama-server.exe",
        )
        setup = Setup(tmp_path, manifest=[good])
        assert setup.install(["llama-server"])[0]["ok"] is True
        installed = tmp_path / "tools" / "llama-server" / "llama-server.exe"
        before = installed.read_bytes()
        broken = Component(
            "llama-server",
            "llama-server",
            "v2",
            url=server.url("/main.zip"),
            sha256=hashlib.sha256(main).hexdigest(),
            size=len(main),
            binary="llama-server.exe",
            extra=((server.url("/dlls.zip"), "0" * 64, len(dlls)),),
        )
        result = Setup(tmp_path, manifest=[broken]).install(["llama-server"])[0]
        assert result["ok"] is False
        assert installed.read_bytes() == before  # the working copy is still there
        assert not (tmp_path / "tools" / "llama-server" / "ggml-cuda.dll").exists()
    finally:
        server.close()


# -- the speed flags Magnitude's llama.cpp adapter uses ------------------------


def test_llama_args_turn_on_flash_attention_and_continuous_batching():
    args = gpu.llama_args("m.gguf")
    assert args[args.index("--flash-attn") + 1] == "on"
    assert "--cont-batching" in args
    assert args[args.index("--cache-type-k") + 1] == "f16"
    assert args[args.index("--cache-type-v") + 1] == "f16"


def test_llama_args_with_a_drafter_use_speculative_decoding():
    args = gpu.llama_args("m.gguf", draft="drafter.gguf", spec_type="dflash", draft_proposals=5)
    assert args[args.index("--spec-type") + 1] == "draft-dflash"
    assert args[args.index("--spec-draft-n-max") + 1] == "5"
    assert args[args.index("--model-draft") + 1] == "drafter.gguf"
    assert args[args.index("--n-gpu-layers-draft") + 1] == "99"


def test_every_magnitude_method_maps_to_a_llama_cpp_spec_type():
    assert gpu.SPECULATION == {
        "mtp": "draft-mtp",
        "dflash": "draft-dflash",
        "dflash2": "draft-dflash2",
        "dspark": "draft-dspark",
        "lilicorr": "draft-lilicorr",
    }
    assert gpu.speculation_args(spec_type="mtp") == ["--spec-type", "draft-mtp", "--spec-draft-n-max", "3"]


def test_no_drafter_means_no_speculation_flags():
    args = gpu.llama_args("m.gguf")
    assert "--spec-type" not in args and "--model-draft" not in args


def test_an_unknown_speculative_method_is_refused():
    with pytest.raises(gpu.GpuError):
        gpu.speculation_args(draft="d.gguf", spec_type="warp-speed")


def test_the_gpu_is_only_required_when_local_models_are_in_use():
    from jevdive.cli import _uses_local_models
    from jevdive.config import Config

    assert _uses_local_models(Config(provider="magnitude")) is True
    assert _uses_local_models(Config(decision_provider="kev")) is True
    assert _uses_local_models(Config(decision_provider="kev", decision_base_url="http://127.0.0.1:8010")) is True
    assert _uses_local_models(Config(decision_provider="openjev", decision_base_url="https://api.example.com")) is False
    assert _uses_local_models(Config(provider="openai", decision_provider="mock")) is False
