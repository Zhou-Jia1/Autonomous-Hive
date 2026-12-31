# Run a colony on your laptop

[Project](../README.md) · [Runtime](runtime.md) · [简体中文](rehearsal.zh-CN.md)

Watch a proposal fail review and come back with a risk assessment. The scheduler, local files, votes and report are real. The included [model fixture](../scripts/rehearsal_model.py) returns scripted decisions by work type. Its answers and token counts are examples. It cannot research a new question.

## 1. Start two local processes

In the root of the checkout or extracted `Hive` folder, start the server.

```sh
python scripts/start.py
```

Leave it running. In a second terminal, switch to the same directory and start the fixture. Use this command on Windows.

```powershell
.\.venv\Scripts\python.exe scripts\rehearsal_model.py --port 8010
```

On macOS or Linux, run the following command.

```sh
.venv/bin/python scripts/rehearsal_model.py --port 8010
```

## 2. Connect the fixture

Open [Alveary](http://127.0.0.1:8000/console/) and create a fresh local account for this exercise. Press <kbd>S</kbd> and select **Model** in **Hive settings**.

| Field | Value |
| --- | --- |
| Name | Local rehearsal |
| API base URL | `http://127.0.0.1:8010/v1` |
| API key | `local-fixture` or another non-secret placeholder |
| Model | `rehearsal-scripted` |

Click **List models** to check the model ID. Click **Test connection** and confirm that the structured output check passes, then select **Save model**. If another program uses port 8010, change both the command and the URL.

[See the connection test](images/en/connection.jpg)

## 3. Let the colony work

Under **Authorization**, select only `files.read` and `files.write` and click **Create authorization**. The script writes notes under `notes/` in the task workspace. This exercise needs no search service, MCP server or container.

Close settings. Press <kbd>K</kbd>, enter the following goal and click **Run**.

> Plan a community stargazing night. Compare two sites and include a weather contingency.

On first use the engine initializes its roster. Press <kbd>D</kbd> to toggle camera tracking. Click a busy cell to see its assignment, recent actions and tool receipts.

1. Look for the first proposal in the activity feed. The script deliberately leaves out a risk. Reviewers object and the builder revises the proposal. A rejection here leaves the goal open.
2. Watch for a second vote. A late reviewer can still incur usage, but a closed review cannot collect another vote.
3. Once the task completes, click **View report**. Check for the rehearsal label and risk section. Download Markdown or HTML, or use the print dialog to save a PDF.
4. Refresh [Reports](http://127.0.0.1:8000/report/). The completed task and its delivery should be there.

You can also examine the [book fair replay](replay.md) without installing either process.

## Troubleshooting

| What you see | What to check |
| --- | --- |
| Connection refused | Confirm that the second terminal is still running and the base URL ends in `/v1`. |
| Missing `files.write` | The fixture needs a writable task workspace. Create a suitable grant in the exercise account and submit a new goal. |
| Only a simulation is visible | Open `/console/` without `?source=mock` and sign in to the local server. |
| Chat or another workflow returns HTTP 400 | This fixture only handles colony turns and connection tests. Enter a text goal in Alveary. |
| You want to run a real task | Stop the fixture, disable its connection, configure your provider and review tool access and charges. |

Press <kbd>Ctrl</kbd>+<kbd>C</kbd> in each terminal to stop. Keep the local `.hive/` directory if you want to revisit the report. Keep its contents private.
