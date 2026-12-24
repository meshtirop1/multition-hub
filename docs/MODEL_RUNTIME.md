# Model runtime

`model_runtime/` runs one ONNX model at a time in a place without internet, database, secrets or a folder to write to. It opens the model files of the [AI releases](AI_RELEASES.md). It is a package of its own with its own `pyproject.toml` and `uv.lock`. The website never installs its packages, and it never uses code of the website.

## How it works

- A small parent process takes one call at a time and passes it to a child process that holds the model. ONNX Runtime has no time limit, so the parent ends the child when the time is up and starts a new one.
- The website sends a model file over the socket and names its SHA-256. The runtime compares it before it opens the file. There is no folder with model files.
- Before ONNX Runtime sees a file, `onnx_file.py` counts everything in it and refuses what it does not know: other operators, data in other files, inner graphs, functions, wrong sizes. All limits are in `limits.py`.
- A process that looked at a new file never sees the input of a client. It is replaced after each look.
- Answers carry error words from a short list. Texts of the libraries never leave the child process.
- The runtime tries to get out of its own walls when it starts, and tells the website what it found.

## On a server

Linux with systemd. The two example units are in `docker/systemd/`. The service has its own user, the website's user is a member of the group `model-callers`.

1. Copy `model_runtime/` into the folder that the unit names.
2. In it: `uv sync --frozen --managed-python`, with `UV_PROJECT_ENVIRONMENT` set to the environment that the unit names. The exact versions and hashes come from `uv.lock`.
3. Install the units and start the socket unit.
4. Set `AI_RUNTIME=unix:/run/model-runtime/runtime.sock` for the website. In production `manage.py check --deploy` refuses anything but a Unix socket.

## On your own computer

```
cd model_runtime
uv sync
cd ..
model_runtime/.venv/bin/python -m model_runtime --development
```

It prints the line for `AI_RUNTIME`, with a word that is valid for this one start. The time limit works, but nothing shuts the process in.

## Checks

| Command, in the environment of the runtime | What it shows |
| --- | --- |
| `python -m unittest model_runtime.tests_file` | What a model file may contain |
| `python -m unittest model_runtime.check_process` | Runs, refusals, time limit, with the real library |
| `sudo python -m unittest model_runtime.check_shut_in` | Nothing gets out. Linux, root and the installed units are needed; without them it fails |
| `sudo python -m model_runtime.measure_memory` | How much memory the unit needs |

The CI job "Model runtime is shut in" runs all four and prints the memory numbers. Then it runs the site against the same service:

```
AI_RUNTIME=unix:/run/model-runtime/runtime.sock python manage.py test ai_cloud --pattern real_runtime_check.py
```
