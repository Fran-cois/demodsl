---
name: demodsl
description: Create, revise, or review product demo videos and runnable DemoDSL YAML from a website, app, or existing scenario. Use for product launches, feature teasers, explainers, tutorials, video walkthroughs, and requests to turn a real workflow into a demo with visible proof. Use for « fais une vidéo de démo », « montre cette fonctionnalité » with a video deliverable, or explicit $demodsl requests.
---

# DemoDSL product demos

Turn a product brief into a short story with visible evidence. Keep the executable scenario in DemoDSL YAML and use the installed CLI to capture and render it.

## Establish the story

- Match the requested deliverable. For a new video, identify the viewer, the outcome to show, the product source, the language, and the format. Infer ordinary presentation choices from context. If a requested outcome depends on missing access, evidence, or authorization, ask only for that dependency. For an existing YAML, MP4, or timecoded revision, preserve the author’s intent and start at the relevant stage below.
- Choose a simple sequence. A launch can open on the result, show why it matters, then reveal how to get it. A tutorial should show the starting state, each necessary action, and the expected final state. Leave time to read the result. Use a clear next action when the brief calls for one.
- When producing a storyboard or a full video, keep a compact `storyboard.md`. For each scene, record the intended duration, what the viewer sees, the action or evidence source, and any narration. Tie product claims to an observed screen, documentation, or facts the user confirms as true. Mark numbers from sample data as examples. Treat suggested claims as hypotheses until supported.

## Observe and author

- Use the authorized app, a demo account, or user-provided material. For a local HTML fixture, use its dev server or serve its directory on loopback. Inspect the relevant states and use stable locators from the actual page or app. Put an explicit `wait_for` on the visible result when the flow depends on it. Use `on_error: fail` on steps whose failure invalidates the proof. When the source is unavailable, deliver the part you can and identify any placeholders before calling the scenario runnable.
- Note which actions change persistent data. Replay them only in an authorized demo or test context with known starting state. If repeating an action would create duplicates or affect other users, use a resettable fixture, a supplied recording, or an authorized read-only route that shows the result. Keep credentials in the existing local configuration or secret reference.
- Treat `demodsl capabilities` as machine-readable authoring guidance. Use `demodsl capabilities --schema` if you need the full installed schema. In the DemoDSL checkout, the generated [schema reference](../../../.github/skills/demodsl-generate/references/schema-reference.md) and [examples](../../../.github/skills/demodsl-generate/references/examples.md) are useful for unfamiliar fields. Check the installed CLI before using an option from a different version. From a source checkout you can use `python -m demodsl.cli` with the project’s Python environment.

## Validate and preview

```bash
demodsl validate demo.yaml --json
demodsl probe demo.yaml --json
demodsl estimate demo.yaml --json
demodsl storyboard demo.yaml --out output/storyboard --width 1280 --height 720
```

Use `validate` for every complete config, including a YAML-only delivery. Use live checks when they fit the requested scope and the source is authorized. For a browser demo, `probe` helps resolve locators on the starting pages. A locator that appears only after an interaction needs to be checked in that later state. Use `estimate` when narration needs to fit the shot timings.

Use the storyboard preview when framing changes the outcome. Pass the actual output dimensions. Review `storyboard.png` and `storyboard.json` for layout and legibility. The browser preview can navigate and type. Its click step hovers, so verify post-click states in a real run. Use the authorized device or emulator for mobile checks.

## Render, watch, revise

For a video request, render locally when the dependencies and source are available. Use a fresh output directory. Use a short draft if the visuals need iteration, then render with the requested narration and settings.

```bash
demodsl run demo.yaml --output-dir output/demo --skip-deploy
demodsl qa output/demo/demo.mp4 --manifest output/demo/run.json --json output/demo/qa.json
```

Use the MP4 path reported by `run` in the QA command. For drafts, `--turbo` or `--skip-voice` can speed up a visual check. Reuse capture for editorial changes where the relevant states still match. Re-record when the interaction or source state changed and replay is safe.

Read any QA findings and checks that were skipped. Inspect the actual MP4 at the opening, each important action and result, and the ending. Use manifest timestamps as a starting point and confirm them against the export. Check readable text, framing, transitions, and narration against what appears on screen. Verify the requested duration, aspect ratio, and audio tracks with `ffprobe` when they matter to the brief. Fix the scene with the defect, rerender, and verify that moment again. If the runtime or review tools are unavailable, report the exact limitation and mark the artifact at its actual stage.

Deliver the editable YAML and tested MP4 for a full video. Include the storyboard or relevant timecodes when they help the user review the work. Keep the run manifest and QA report with the video. Submit or publish only when the user has authorized that action.
