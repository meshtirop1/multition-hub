# AI releases

A release is one exact version of an AI model: its file, what goes in, what comes out, its limits and its intended use. The app `ai_cloud` keeps the releases and who signed what for them. The pages are in the workspace under **AI Releases**.

Nothing can go live yet. The stages "runs beside the live one", "limited use" and "live" exist, but the code refuses them for every release until there is a trained and approved model. No release makes a package sellable.

## The gates

| Gate | Signed by | Never the same person as |
| --- | --- | --- |
| Registered | AI model engineer `ai-model-engineer`, who brought the file | |
| Tested, also for each group | AI model tester `ai-model-tester` | who registered it, and who owns or trained the model version |
| Approved | AI research lead `ai-research-lead` | the same people, and the tester |
| Approved, clinical part. Only in a regulated division | AI clinical signer `ai-clinical-signer` | everybody above |
| Beside the live one, limited, live | Division manager | who registered it |
| Stop, at any time, with a reason | Anybody with one of these roles | |

- The rule about different people also counts for superusers, and for a second account with the same email address.
- The division manager appoints the engineer, the tester and the research lead. A superuser appoints the clinical signer.
- A refusal or a stop ends the release for good. A correction is a new release with a new label.
- Releases, signatures and checks are only added. Nobody changes or deletes them, also not in the admin.
- "Approved" also needs an approved model version in the AI model registry with the checksum of this file.

## The file

- One `.onnx` file of at most 25 MB. The site looks at its name, size and SHA-256 and stores it encrypted. It never opens it.
- The [model runtime](MODEL_RUNTIME.md) opens it, compares it with the declared input and output, and tries it once.
- A gate counts only on the answer of a runtime that showed that it is shut in. A runtime on a developer's computer counts only there, when `DEBUG` is on.
- `AI_RUNTIME=stand-in` lets you try the pages without a runtime. It opens no file, the pages say so, and no gate can be passed on it.

## Input and output

A list of fields. Everything that is not declared is refused. There is no field for free text, and an output may not repeat the name of an input.

| Type | Needs | In the model file |
| --- | --- | --- |
| `number`, `whole` | `min`, `max`. May have a `unit` | one number, `[1]` |
| `yes_no` | | 1 or 0 |
| `choice` | `choices`, a list of short words | the position in the list, from 0 |
| `table` | `columns`, a list of the types above | `[rows, columns]` |

An input may have `"required": false` with a `default`.

```json
[
  {"name": "age", "type": "whole", "min": 18, "max": 110, "unit": "years"},
  {"name": "visits", "type": "table", "columns": [{"name": "level", "type": "number", "min": 0, "max": 50}]}
]
```

## Try it

1. Start the runtime on your computer as in [MODEL_RUNTIME.md](MODEL_RUNTIME.md) and set `AI_RUNTIME` to the line that it prints.
2. Open **AI Releases**, **Register a release**, and register the test model. It orders a small table by a fixed formula. It is not medical and learned from no data.
3. Sign each gate with an account that has the role.
