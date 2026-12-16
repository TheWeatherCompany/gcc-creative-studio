# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The smoke script's argument handling and result printing, with a fake
adapter. Nothing here calls Vertex."""

from types import SimpleNamespace

import pytest

import nb3_adapter_smoke as smoke


class FakeAdapter:
    """Records calls; fails the ones named in `fail`."""

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.generate_calls = []
        self.upscale_calls = []

    async def generate_content(self, **kwargs):
        self.generate_calls.append(kwargs)
        if kwargs["image_size"] in self.fail:
            return SimpleNamespace(images=[])
        return SimpleNamespace(
            images=[SimpleNamespace(data=b"png", mime_type="image/png")]
        )

    async def upscale_images(self, images, target_resolution):
        self.upscale_calls.append((images, target_resolution))
        if "upscale" in self.fail:
            raise RuntimeError("quota")
        return [(b"png", "image/png") for _ in images]


def test_refuses_to_run_without_an_explicit_project(capsys):
    """No default project and no environment fallback."""
    built = []

    with pytest.raises(SystemExit) as exit_info:
        smoke.main([], adapter_factory=lambda *a: built.append(a))

    assert exit_info.value.code == 2
    assert "--project" in capsys.readouterr().err
    assert built == []


def test_refuses_a_blank_project():
    built = []

    code = smoke.main(["--project", "  "], adapter_factory=lambda *a: built.append(a))

    assert code == 2
    assert built == []


def test_passes_project_and_global_location_to_the_adapter():
    seen = []

    def factory(project, location):
        seen.append((project, location))
        return FakeAdapter()

    assert smoke.main(["--project", "twco-creative-studio"], factory) == 0
    assert seen == [("twco-creative-studio", "global")]


def test_runs_the_five_cases_and_prints_pass_for_each(capsys):
    adapter = FakeAdapter()

    code = smoke.main(["--project", "p"], lambda *_: adapter)

    out = capsys.readouterr().out.splitlines()
    assert code == 0
    assert out[:5] == [
        "PASS  1K text-to-image",
        "PASS  edit with a reference image",
        "PASS  4K image",
        "PASS  batch of two",
        "PASS  2K clean upscale",
    ]
    assert out[5] == "5 passed, 0 failed"
    sizes = [c["image_size"] for c in adapter.generate_calls]
    assert sizes == ["1K", "1K", "4K", "1K", "1K"]
    assert adapter.generate_calls[1]["reference_images"][0][1] == "image/png"
    assert adapter.upscale_calls[0][1] == "2K"


def test_a_failing_case_is_printed_and_does_not_stop_the_rest(capsys):
    code = smoke.main(["--project", "p"], lambda *_: FakeAdapter(fail={"4K"}))

    out = capsys.readouterr().out
    assert code == 1
    assert "FAIL  4K image: AssertionError: expected 1 image(s), got 0" in out
    assert "PASS  2K clean upscale" in out
    assert "4 passed, 1 failed" in out


def test_an_adapter_error_is_reported_as_a_failure(capsys):
    code = smoke.main(["--project", "p"], lambda *_: FakeAdapter(fail={"upscale"}))

    assert code == 1
    assert "FAIL  2K clean upscale: RuntimeError: quota" in capsys.readouterr().out


def test_tiny_png_is_a_valid_png():
    data = smoke.tiny_png(8)

    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert data.endswith(b"IEND\xaeB`\x82")
