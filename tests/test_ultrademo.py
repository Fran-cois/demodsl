"""Exercise the local DemoDSL to UltraDemo handoff from the CLI."""

import json
import shutil
import subprocess

import pytest
from typer.testing import CliRunner

from demodsl.cli import app


@pytest.fixture
def handoff(tmp_path):
    if not (shutil.which("ffmpeg") and shutil.which("node")):
        pytest.skip("UltraDemo handoff needs FFmpeg and Node.js")
    video = tmp_path / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x54:rate=10:duration=2",
            "-c:v",
            "mpeg4",
            str(video),
        ],
        check=True,
        capture_output=True,
    )
    scaffold = tmp_path / "checkout" / "scaffold"
    intake = scaffold / "plan" / "intake" / "save.mjs"
    intake.parent.mkdir(parents=True)
    intake.write_text(
        """import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
const [project, briefFile] = process.argv.slice(2);
const brief = JSON.parse(fs.readFileSync(briefFile, 'utf8'));
assert.equal(process.env.ULTRADEMO_TELEMETRY, '0');
assert.equal(process.env.ULTRADEMO_NO_UPDATE_CHECK, '1');
assert.equal(brief.site_mode, 'none');
assert.deepEqual(brief.screens.from, ['screenshots']);
for (const { path: frame } of brief.screens.uploads) {
  assert.match(frame, /^assets\\/sources\\/[a-z0-9-]+\\.png$/);
  assert.equal(fs.readFileSync(path.join(project, frame)).subarray(1, 4).toString(), 'PNG');
}
fs.writeFileSync(path.join(project, 'plan.json'), JSON.stringify({ video: brief }));
""",
        encoding="utf-8",
    )
    destination = tmp_path / "new project"
    arguments = [
        "export-ultrademo",
        str(video),
        str(destination),
        "--ultrademo",
        str(scaffold.parent),
        "--product",
        "Example",
        "--title",
        "Example tour",
    ]
    return destination, arguments


def test_export_ultrademo_stages_frames_and_invokes_intake(handoff):
    destination, arguments = handoff
    result = CliRunner().invoke(app, [*arguments, "--at", "0", "--at", "1.4"])
    assert result.exit_code == 0, result.output
    brief = json.loads((destination / "brief.json").read_text())
    assert brief["title"] == "Example tour"
    assert brief["product"] == "Example"
    assert brief["project_name"] == destination.name
    first, second = brief["screens"]["uploads"]
    assert first["title"] == "DemoDSL capture at 0s"
    assert second["title"] == "DemoDSL capture at 1.4s"
    assert (destination / first["path"]).read_bytes() != (destination / second["path"]).read_bytes()
    assert json.loads((destination / "plan.json").read_text())["video"] == brief


def test_export_ultrademo_preserves_an_existing_project(handoff):
    destination, arguments = handoff
    destination.mkdir()
    result = CliRunner().invoke(app, [*arguments, "--at", "0"])
    assert result.exit_code != 0
    assert "already exists" in result.output
    assert list(destination.iterdir()) == []


def test_export_ultrademo_discards_staged_frames_when_a_timestamp_is_out_of_range(handoff):
    destination, arguments = handoff
    result = CliRunner().invoke(app, [*arguments, "--at", "0", "--at", "9"])
    assert result.exit_code != 0
    assert "No video frame at 9 seconds" in result.output
    assert not destination.exists()
    assert list(destination.parent.glob(".ultrademo-export-*")) == []
