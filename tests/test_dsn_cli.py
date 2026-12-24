"""CLI 后端：capture-dsn bom-set 不能覆盖已有输出，且 sidecar 只能看见共享目录。"""

import json
import os
import tempfile

from app.dsn import DsnError, apply_overlay


def _arg(args, flag):
    return args[args.index(flag) + 1]


def _cli_env(monkeypatch):
    monkeypatch.setenv("REFLOW_DSN_BACKEND", "cli")


def test_cli_overlay_regenerates_existing_target(tmp_path, monkeypatch):
    """目标 .dsn 已存在时，--output 必须是同目录下尚不存在的临时路径，
    --changes 必须落在共享目录（不能用 /tmp），成功后原子替换目标文件。"""
    _cli_env(monkeypatch)
    src = tmp_path / "src.dsn"
    dst = tmp_path / "out.dsn"
    src.write_bytes(b"REAL-SOURCE-DSN")
    dst.write_bytes(b"EXISTING-TARGET")

    seen = {}

    def fake_run_cli(args):
        output = _arg(args, "--output")
        changes = _arg(args, "--changes")
        seen["output"] = output
        seen["changes"] = changes
        seen["output_existed"] = os.path.exists(output)
        seen["changes_existed"] = os.path.exists(changes)
        assert os.path.dirname(os.path.abspath(output)) == os.path.abspath(str(tmp_path))
        assert os.path.dirname(os.path.abspath(changes)) == os.path.abspath(str(tmp_path))
        assert os.path.abspath(output) != os.path.abspath(str(dst))
        # pytest 的 tmp_path 本身在 /tmp 下，这里核对的是没有落到系统临时目录根
        assert os.path.dirname(os.path.abspath(changes)) != os.path.abspath(tempfile.gettempdir())
        with open(changes, encoding="utf-8") as fh:
            payload = json.load(fh)
        assert payload["changes"][0]["refdes"] == "R1"
        with open(output, "wb") as fh:
            fh.write(b"NEW-DSN-BYTES")
        return {}

    monkeypatch.setattr("app.dsn._run_cli", fake_run_cli)
    apply_overlay(str(src), str(dst), [{"refdes": "R1", "value": "10k", "model": "RC0603"}])

    assert seen["output_existed"] is False
    assert seen["changes_existed"] is True
    assert dst.read_bytes() == b"NEW-DSN-BYTES"
    leftovers = sorted(p.name for p in tmp_path.iterdir() if p.name not in {"src.dsn", "out.dsn"})
    assert leftovers == []


def test_cli_overlay_failure_cleans_temps_and_keeps_target(tmp_path, monkeypatch):
    """capture-dsn 非零退出时清掉临时文件，已有目标 .dsn 保持原样。"""
    _cli_env(monkeypatch)
    src = tmp_path / "src.dsn"
    dst = tmp_path / "out.dsn"
    src.write_bytes(b"REAL-SOURCE-DSN")
    dst.write_bytes(b"EXISTING-TARGET")

    seen = {}

    def fake_run_cli(args):
        output = _arg(args, "--output")
        changes = _arg(args, "--changes")
        seen["output"] = output
        seen["changes"] = changes
        with open(output, "wb") as fh:
            fh.write(b"PARTIAL-OUTPUT")
        raise DsnError("capture-dsn 失败：boom")

    monkeypatch.setattr("app.dsn._run_cli", fake_run_cli)
    try:
        apply_overlay(str(src), str(dst), [{"refdes": "R1", "value": "10k", "model": ""}])
        assert False, "should fail"
    except DsnError as exc:
        assert "boom" in str(exc)

    assert dst.read_bytes() == b"EXISTING-TARGET"
    assert not os.path.exists(seen["output"])
    assert not os.path.exists(seen["changes"])
    leftovers = sorted(p.name for p in tmp_path.iterdir() if p.name not in {"src.dsn", "out.dsn"})
    assert leftovers == []
