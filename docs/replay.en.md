# Watch a proposal change after review

[Project](../README.md) · [简体中文](replay.zh-CN.md) · [Download the offline example](https://github.com/Zhou-Jia1/Autonomous-Hive/releases/download/v0.3.0/Hive-replay.zip)

A book fair needs 600 guides delivered within 48 hours for at most ¥2,000. The first proposal picks the cheaper printer. Two reviewers notice that delivery takes 72 hours. The second proposal spends ¥180 more and gives the team 12 hours to spare.

[![Export from step 13 showing both proposals and an excerpt from the second review](images/replay-en.png)](images/replay-en.png)

## Try the 13-step example

Unzip `Hive-replay.zip` and open `Hive-replay.html` in a browser. The file contains the whole example. It runs offline without Python, a login or an API key. Use a regular browser if your file preview blocks JavaScript.

If Hive is already running, open [step 9 in English](http://127.0.0.1:8000/report/?demo=replay&step=9&lang=en) or choose the example link on the sign-in screen. Adjust the port if needed.

| Steps | What to look for |
| --- | --- |
| 1–5 | The orchestrator separates price from delivery. Two scouts each post a finding with a local operation receipt. |
| 6–9 | The first proposal favors printer A. Choose **Next verdict** to inspect the two objections and the recorded rejection. |
| 10 | Choose **View revision**. Compare the two drafts and check that the new version starts with zero votes. |
| 11–13 | The reviewers check cost and timing independently. Step 12 shows two votes of support. The recorded approval arrives at step 13. |

A local script supplies quotes and model replies. The regression test runs real worker turns, workspace writes, evidence checks, reviews and publication. It compares the recorded sequence and content with the bundled example after replacing IDs and timestamps. The 48-second timeline is illustrative. It cannot establish provider speed or cost. The player starts in English. You can also read the example in Chinese.

## Inspect your own mission

After signing in, click **Replay** on an Alveary mission card or open the replay from the task details. For a completed colony mission, choose **Mission replay** in the report library. The player starts in English. Use the language button to switch between English and Chinese. Playback reads the records available to the current account without scheduling workers, invoking tools or sending model requests.

- Seek with the slider, or step forward and back. Playback uses equal intervals at 0.5×, 1×, 1.5×, 2× or 3×. The timeline shows elapsed time from the first recorded step.
- Filter by worker or event type. Filters apply to the list only. Click a node to revisit its last contribution so far. The map shows up to seven recent workers. The list can filter on all loaded handles.
- Outside interactive controls, use Space to play or pause, the left and right arrows to step, and Home or End to seek to the first or last loaded step. Playback pauses in a hidden tab.
- Choose **Load more steps** to continue a pinned snapshot or **Refresh** to fetch new work. Records from prior goals or policies are counted separately. Tasks without verifiable handoffs show an empty state.
- Choose **Save PNG** to export a 1600 × 900 card locally. It includes the mission title, worker handles, excerpts and visible vote counts at the selected step. Check for sensitive text before sharing. The task retains the underlying detail.

## Read a vote correctly

A proposal needs its original quorum of independent supporters. Weighted support must be at least twice the weighted opposition, with no critical objections. Each review retains its original weight. Severity affects the opposition score. The player associates reviews with the exact proposal and revision and waits for a recorded verdict before displaying approval or rejection.

Replay covers `colony` missions. Other execution modes retain their existing task views. Language switching changes the interface and bundled example. Your own task text stays in its original language.

## API and development

`GET /api/tasks/{task_id}/replay` uses the existing login and task permissions. The response schema is `hive.replay.v1`. The first page scans 60 records by default. Set `limit` to 1 through 100. For the next page, send the previous `next_after` as `after` together with the original `through` and `snapshot`. Stop at `next_after: null`. A page can contain no visible frames. This cursor is specific to replay. On HTTP 409, discard the old pages and restart.

| Symptom | Check |
| --- | --- |
| The mission is missing | Verify the account and team access. |
| The timeline is empty | Check the task mode, goal version and availability of witnessed comb records. |
| A link returns to the workspace | Update both backend and UI to v0.3.0, or use `/legacy/report.html?demo=replay&lang=en`. |
| Recent work is missing | Choose **Refresh** to start a new snapshot. |

In a configured development environment, run the checks below. Pick a fresh output directory when rebuilding the offline example.

```sh
python -m pytest tests/test_mission_replay.py
cd web
npm test
npm run build
npm run build:replay
```

[Read model](../hive/mission_replay.py) · [Consensus rules](../hive/comb.py) · [Timeline and branches](../web/src/replay/model.ts) · [Runtime fixture](../tests/test_mission_replay.py) · [Player tests](../web/src/replay/model.test.ts)
