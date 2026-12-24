# AI releases

A release is one exact version of an AI model: its file, what goes in, what comes out, its limits and its intended use. The app `ai_cloud` keeps the releases, who signed what for them, and the contracts and calls of clients. The pages are in the workspace under **AI Releases**.

Nothing can go live yet. The stages "runs beside the live one", "limited use" and "live" exist, but the code refuses them for every release until there is a trained and approved model. No release makes a package sellable. Clients can call only the technical test model, and only when somebody switched that on.

## The gates

| Gate | Signed by | Never the same person as |
| --- | --- | --- |
| Registered | AI model engineer `ai-model-engineer`, who brought the file | |
| Tested, also for each group | AI model tester `ai-model-tester` | who registered it, and who owns or trained the model version |
| Approved | AI research lead `ai-research-lead` | the same people, and the tester |
| Approved, clinical part. Only in a regulated division or for medical data | AI clinical signer `ai-clinical-signer` | everybody above |
| Beside the live one, limited, live | Division manager | who registered it |
| Stop, at any time, with a reason | Anybody with one of these roles | |

- The rule about different people also counts for superusers, and for a second account with the same email address.
- The division manager appoints the engineer, the tester and the research lead. A superuser appoints the clinical signer.
- A refusal or a stop ends the release for good. A correction is a new release with a new label.
- Releases, signatures and checks are only added. Nobody changes or deletes them, also not in the admin.
- Every signature compares the checksum of the file with that of its model version in the AI model registry. "Approved" also needs that version to be approved there.
- Who can sign the open gate gets an email and a notification, and sees the release under **My Open Tasks** on the dashboard. The mail names the release and links to it, nothing more. The list does not depend on the mail (`gates.waiting_for`).

## Kinds of data

`deployments/kinds.py` lists every kind of data and says which are medical. Nothing else in the code decides that.

| Division | What its packages may work on |
| --- | --- |
| Regulated, such as Health | Medical kinds, or the technical test |
| Every other one | Any kind that is not medical, or the technical test |

- The rule is asked each time a package is saved, when a release is registered and at each signature. A kind that nobody knows counts as medical.
- "Regulated" cannot be switched while a division has packages that would not fit any more, or a signed release that is not stopped.
- A package that is not medical never gets an analysis by the medical rules, a FHIR report or a licence for the edge program. Nothing answers for it until it has a release of its own.
- All other gates are the same for every kind. The approval in the AI model registry, with its leakage check and signed evaluation, is needed for all of them.
- Releases take numbers, choices and tables. A model that reads pictures or comments can be listed as a package, but it cannot have a release yet.

To add a kind, add it to `Kind` and to one group in `GROUPS`, and make a migration.

## What stays after the first signature

| Record | What cannot change any more | Way out |
| --- | --- | --- |
| Release | Everything but its stage | A new release |
| Package | Division, code, name, kind of data, file format | A new package |
| Package | The linked model version and checksum can only become those of a release of this package that passed every gate | |
| Model version | ID, version, architecture, training run, owner, file, checksum, intended and prohibited use, limits. The leakage check stays open until the version is approved | A new version |
| Training run of the version | Everything | |

A refusal or a stop counts as a signature here. The rules are in `deployments/package_rules.py` and `research/release_rules.py`, and hold for forms, the admin, the API and code, also for superusers. The audit log records an attempt to change a signed package, model version or training run on a page, in the admin or through the API, and every change of these fields of a package that is still allowed in the admin.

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

## Contracts and calls of clients

`AI_GATEWAY_ENABLED` is off when it is not set. Then `/api/v1/ai/` answers 404 and the pages say so. What a client sends and gets is in [AI_CLIENT_API.md](AI_CLIENT_API.md).

- A contract lets one client call one release: first day, last day, and calls in each month. The pages are under **AI Releases**, **Contracts of clients**.
- The division manager or the AI research lead proposes it, and another one of them approves it. That also counts for superusers and for a second account with the same email address. The proposer can take it back, and one person can end it.
- The terms never change. New terms are a new contract. Two contracts of one client for one release never share a day. Each contract has its own count, so a new one in the same month starts at 0.
- Only an approved release of the technical test model can be named. The code checks that at the proposal, at the approval and at each call. The database takes no contract that is not a test.
- Test releases answer only test keys. The key, its network list, scopes and limit in a minute are those of the client's page. The monthly quota on that page is for the older addresses and does not count here.

What is written down:

| Record | Holds | Changes |
| --- | --- | --- |
| `Call` | The request number, a keyed mark of the input, state, key prefix, times | Until the call is answered. A failed call can run again |
| `UsageRecord` | One answered call | Only added |
| `CallAnswer` | The encrypted answer | Deleted after "Hours to keep an answer" of the release. In no backup |
| `ContractMonth` | How many calls run and are used | Each call locks it, so two calls never take one place |

- The answer, the usage record and the count are saved together or not at all. No transaction is open while the model runs.
- No table, log or error holds an input. The firewall does not search the body of `/api/v1/ai/run`, because harmless numbers could lock a client out. Instead the key is checked first, and everything that is not declared is refused.
- `ai_cloud.tasks.look_after_calls` runs each minute. It deletes old answers, and ends calls whose process died, so that they do not count.
- At most two calls wait for the runtime at a time, for at most 6 seconds each. The web server has few threads for the whole site.
- When a release or a contract is stopped, also a call that is running gives no answer.

## Try it

1. Start the runtime on your computer as in [MODEL_RUNTIME.md](MODEL_RUNTIME.md) and set `AI_RUNTIME` to the line that it prints.
2. Open **AI Releases**, **Register a release**, and register the test model. It orders a small table by a fixed formula. It is not medical and learned from no data.
3. Sign each gate with an account that has the role.
4. To call it, set `AI_GATEWAY_ENABLED=true`, give a client a test key, and propose and approve a contract with two accounts.
