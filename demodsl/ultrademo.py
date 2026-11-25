"""Stage selected frames from a rendered demo for UltraDemo's local intake."""

from __future__ import annotations

import json
import math
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


def _run(command: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    try:
        subprocess.run(
            command, cwd=cwd, env=env, check=True, capture_output=True, text=True, timeout=60
        )
    except FileNotFoundError as exc:
        raise ValueError(f"{command[0]} is required and must be available on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{command[0]} timed out after 60 seconds.") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout).strip() or f"exit code {exc.returncode}"
        raise ValueError(f"{command[0]} failed: {detail}") from exc


def export_ultrademo(
    video: Path,
    project_dir: Path,
    *,
    timestamps: list[float],
    product: str,
    title: str | None,
    ultrademo: Path,
) -> Path:
    """Create an UltraDemo project with selected screenshots and a validated plan."""
    if not 1 <= len(timestamps) <= 24:
        raise ValueError("Choose between 1 and 24 frame timestamps.")
    if any(not math.isfinite(value) or value < 0 for value in timestamps):
        raise ValueError("Frame timestamps must be finite, nonnegative seconds.")
    product = product.strip()
    if not product:
        raise ValueError("Product name is required.")

    video = video.expanduser().resolve()
    if not video.is_file():
        raise ValueError(f"Video file does not exist: {video}")
    project_dir = project_dir.expanduser().absolute()
    if project_dir.exists() or project_dir.is_symlink():
        raise ValueError(f"UltraDemo project already exists: {project_dir}")
    if not project_dir.parent.is_dir():
        raise ValueError(f"Project parent directory does not exist: {project_dir.parent}")
    scaffold = ultrademo.expanduser().resolve()
    writer = Path("plan/intake/save.mjs")
    if not (scaffold / writer).is_file() and (scaffold / "scaffold").is_dir():
        scaffold /= "scaffold"
    intake = scaffold / writer
    if not intake.is_file():
        raise ValueError(f"UltraDemo intake writer was not found at {intake}.")

    with TemporaryDirectory(prefix=".ultrademo-export-", dir=project_dir.parent) as work:
        staging = Path(work) / "project"
        staging.mkdir(mode=0o700)
        sources = staging / "assets" / "sources"
        sources.mkdir(parents=True)
        uploads = []
        for index, timestamp in enumerate(timestamps, start=1):
            seconds = f"{timestamp:.9f}".rstrip("0").rstrip(".")
            frame = sources / f"demodsl-{index:02d}.png"
            _run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-ss",
                    seconds,
                    "-protocol_whitelist",
                    "file,pipe",
                    "-f",
                    "mov",
                    "-i",
                    str(video),
                    "-map",
                    "0:v:0",
                    "-vf",
                    "scale=w='min(1920,iw)':h='min(1920,ih)':force_original_aspect_ratio=decrease",
                    "-frames:v",
                    "1",
                    "-update",
                    "1",
                    str(frame),
                ]
            )
            if not frame.is_file() or frame.stat().st_size == 0:
                raise ValueError(f"No video frame at {seconds} seconds.")
            uploads.append(
                {
                    "path": frame.relative_to(staging).as_posix(),
                    "title": f"DemoDSL capture at {seconds}s",
                }
            )

        brief = {
            "product": product,
            "title": (title or "").strip() or product,
            "project_name": project_dir.name,
            "video_type": "tutorial",
            "site_mode": "none",
            "autonomy": "review",
            "narration": "unsure",
            "tone": "unsure",
            "screens": {"from": ["screenshots"], "uploads": uploads},
        }
        brief_path = staging / "brief.json"
        brief_path.write_text(
            json.dumps(brief, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        _run(
            ["node", str(intake), str(staging), str(brief_path)],
            cwd=scaffold,
            env={
                **os.environ,
                "DO_NOT_TRACK": "1",
                "ULTRADEMO_TELEMETRY": "0",
                "ULTRADEMO_NO_UPDATE_CHECK": "1",
            },
        )
        if not (staging / "plan.json").is_file():
            raise ValueError("UltraDemo did not write plan.json.")

        # Reserve the destination only after intake succeeds. Concurrent exports
        # cannot replace a project, including an existing empty directory.
        project_dir.mkdir()
        try:
            staging.rename(project_dir)
        except OSError:
            project_dir.rmdir()
            raise

    return project_dir / "plan.json"
